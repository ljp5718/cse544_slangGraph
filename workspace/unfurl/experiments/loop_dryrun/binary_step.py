"""Step a compiled program with seccomp user notification, as the loop does for binaries (loop.md §10).

The user's example (2026-12-07), compiled from reader.c:
    open("abc.txt"); read env["DEBUG"]; if DEBUG == false then exit

What the stepping does (the "smart" part):
- at exec: the program starts with an empty environment. Variables that the binary names
  (found in its strings) and that the tool's environment has are asked about, and only
  those approved are passed;
- the loader's own reads (cache, libc) fall under a fixed base policy and are not asked;
- a read-only open gets a stand-in descriptor (/dev/null) and is not asked about. The
  first `read` on it is held: it is asked then, and on yes the real file is swapped in
  at the same descriptor number (SECCOMP_ADDFD_FLAG_SETFD), and the read goes on;
- anything else that names a resource is asked when it is held.

Cedar is real (the session's permits); the answers come from always-yes.
Run: python3 -I binary_step.py false|true [session]
"""

from __future__ import annotations

import fcntl
import os
import re
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "kernel_boundary"))
import seccomp_kit as kit  # noqa: E402
from algorithm import Rec, C, Store, always_yes, cedar_check, permit_text  # noqa: E402

READ_NR = 0
kit.WATCH[READ_NR] = "read"   # also hold read(2): needed to see the first use of a stand-in
BASE = ("/etc/ld.so.cache", "/lib/x86_64-linux-gnu/", "/usr/lib/x86_64-linux-gnu/", "/lib64/")
TOOL, USER = "reader", "alice"
BIN = os.path.join(HERE, "out", "bin", "reader")
WORK = os.path.join(HERE, "out", "bin", "work")


class Stepper:
    def __init__(self, session: str) -> None:
        self.session = session
        self.store = Store(os.path.join(HERE, "out", TOOL))
        self.n = 0                     # held system calls
        self.questions = 0
        self.standins: dict[int, str] = {}   # descriptor number in the program -> deferred path
        self.started = False

    def record(self, nr_name: str, action: str, resource: str, context: str = "", when: str = "always") -> Rec:
        rec = Rec(f"@{self.n}", f"reader: {nr_name} #{self.n}", action, C(resource))
        ctx = f", {context}" if context else ""
        print(f"  record  ⟨{rec.where}, {action}, {resource}{ctx}, {when}⟩")
        return rec

    def decide(self, rec: Rec) -> bool:
        policy = self.store.permits_path(USER, self.session)
        sel = rec.resource.text
        verdict = cedar_check(policy, "", USER, TOOL, rec.action, sel)
        if verdict == "allow":
            print(f"  cedar   allow (stored permit)")
            return True
        if verdict == "forbid":
            print(f"  cedar   forbid: refused")
            return False
        self.questions += 1
        question = f"{TOOL} wants {rec.action} {sel} ({rec.where}). Allow for session {self.session}? [y/N]"
        reply = always_yes(question, rec)
        print(f"  ask Q{self.questions}   {question} -> {reply}")
        if reply == "yes":
            open(policy, "a").write(permit_text(USER, self.session, TOOL, rec, sel))
            self.store.add_manifest_line(TOOL, f"{rec.action.replace('::', ' ')} {sel} need")
        return reply == "yes"

    def handle(self, listener, nid, pid, nr, args) -> None:
        self.n += 1
        if nr == READ_NR:
            fd = args[0] & 0xFFFFFFFF
            path = self.standins.pop(fd, None)
            if path is None:
                kit.answer_continue(listener, nid)   # a read through a descriptor already granted
                self.n -= 1
                return
            print(f"  held    read(fd {fd}): first use of the stand-in for {path}")
            rec = self.record("read", "file::read", path)
            if not self.decide(rec):
                kit.answer_error(listener, nid, 13)
                return
            real = os.open(path, os.O_RDONLY)
            buf = bytearray(struct.pack("<QIIII", nid, 1, real, fd, 0))   # SECCOMP_ADDFD_FLAG_SETFD
            fcntl.ioctl(listener, kit.NOTIF_ADDFD, buf, True)
            os.close(real)
            print(f"  swap    the real {path} now sits at fd {fd}; the read goes on")
            kit.answer_continue(listener, nid)
            return
        op, obj, flags = kit.describe(pid, nr, args)
        name = kit.WATCH[nr]
        print(f"  held    {name} {obj}" + (f" flags={oct(flags)}" if name in ("open", "openat") else ""))
        if op == "exec" and obj == BIN and not self.started:
            self.started = True
            print("  start   the exec answered before starting; it goes on")
            kit.answer_continue(listener, nid)
            return
        if op == "exec":
            rec = self.record(name, "proc::exec", obj)
            ok = self.decide(rec)
            (kit.answer_continue if ok else lambda l, i: kit.answer_error(l, i, 13))(listener, nid)
            return
        if op == "read" and obj.startswith(BASE):
            print(f"  base    the loader's read: base policy, not asked")
            kit.answer_continue(listener, nid)
            return
        if op == "read":
            stand_in = os.open("/dev/null", os.O_RDONLY)
            buf = bytearray(struct.pack("<QIIII", nid, kit.ADDFD_SEND, stand_in, 0, 0))
            fd = fcntl.ioctl(listener, kit.NOTIF_ADDFD, buf, True)
            os.close(stand_in)
            self.standins[fd] = obj
            print(f"  defer   read-only open of {obj}: stand-in at fd {fd}; asked at its first read, if any")
            return
        rec = self.record(name, f"file::{op}" if op in ("write", "delete") else f"unknown::{op}", obj)
        ok = self.decide(rec)
        (kit.answer_continue if ok else lambda l, i: kit.answer_error(l, i, 13))(listener, nid)


def main() -> None:
    debug = sys.argv[1] if len(sys.argv) > 1 else "false"
    session = sys.argv[2] if len(sys.argv) > 2 else "s-0001"
    tool_env = {"DEBUG": debug, "HOME": "/home/alice", "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}
    step = Stepper(session)
    print(f"call {TOOL} as {USER}, session {session}; the tool's environment has DEBUG={debug}")
    step.n += 1
    exec_rec = step.record("exec", "proc::exec", BIN, "asked before it starts")
    if not step.decide(exec_rec):
        print("  end: refused before running")
        return
    named = sorted({m.decode() for m in re.findall(rb"[A-Z_][A-Z0-9_]{2,}", open(BIN, "rb").read())})
    wanted = [v for v in named if v in tool_env]
    print(f"  exec    names in the binary's strings that the environment has: {wanted}")
    env = {}
    for var in wanted:
        step.n += 1
        rec = step.record("exec", "env::read", var, f"value {tool_env[var]!r}")
        if step.decide(rec):
            env[var] = tool_env[var]
    print(f"  exec    the program starts with the environment {env}")
    os.chdir(WORK)
    kit.supervise([BIN], step.handle, env)
    left = [p for p in step.standins.values()]
    print(f"  end: the program exited; questions: {step.questions}; never asked (stand-in never read): {left or 'none'}")


if __name__ == "__main__":
    main()
