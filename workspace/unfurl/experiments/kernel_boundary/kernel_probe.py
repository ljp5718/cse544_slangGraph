"""Throwaway probe: three ways to identify what a tool needs from the OS.

1. static:  the repository's analyzer (unfurl.specialize), which resolves calls to objects
2. audit:   the repository's audit-hook monitor (unfurl.monitor), in the same process
3. kernel:  a seccomp supervisor (user notification): the tool runs in a child process,
            every watched system call is held until this process answers
"""
import ctypes, errno, fcntl, os, select, socket, struct, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "lib"))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, "..", "..", "..")))
import tools_k  # noqa: E402
from unfurl.monitor import Monitor  # noqa: E402
from unfurl.specialize import _Specializer  # noqa: E402

DATA = tools_k.DATA
NAMES = ["custom_open", "builtin_open", "via_ctypes", "via_extension", "via_openssl", "via_program", "reads_env", "connects"]

# ------------------------------------------------------------------ 3. the seccomp supervisor
libc = ctypes.CDLL(None, use_errno=True)
WATCH = {2: "open", 257: "openat", 437: "openat2", 42: "connect", 49: "bind", 59: "execve", 322: "execveat",
         87: "unlink", 263: "unlinkat", 82: "rename", 264: "renameat", 316: "renameat2", 83: "mkdir", 258: "mkdirat",
         84: "rmdir", 85: "creat", 76: "truncate", 90: "chmod", 268: "fchmodat", 86: "link", 265: "linkat",
         88: "symlink", 266: "symlinkat", 62: "kill", 101: "ptrace"}
NOTIF_RECV, NOTIF_SEND = 0xC0502100, 0xC0182101
FLAG_CONTINUE = 1


class Filter(ctypes.Structure):
    _fields_ = [("code", ctypes.c_uint16), ("jt", ctypes.c_uint8), ("jf", ctypes.c_uint8), ("k", ctypes.c_uint32)]


class Prog(ctypes.Structure):
    _fields_ = [("len", ctypes.c_uint16), ("filter", ctypes.POINTER(Filter))]


def install_filter():
    """In the child: hold every watched system call for the supervisor; return the listener fd."""
    nrs = sorted(WATCH)
    n = len(nrs)
    prog = [Filter(0x20, 0, 0, 4), Filter(0x15, 1, 0, 0xC000003E), Filter(0x06, 0, 0, 0x80000000), Filter(0x20, 0, 0, 0)]
    prog += [Filter(0x15, n - i, 0, nr) for i, nr in enumerate(nrs)]
    prog += [Filter(0x06, 0, 0, 0x7FFF0000), Filter(0x06, 0, 0, 0x7FC00000)]   # allow ; user notification
    array = (Filter * len(prog))(*prog)
    if libc.prctl(38, 1, 0, 0, 0) != 0:                                      # PR_SET_NO_NEW_PRIVS
        raise OSError(ctypes.get_errno(), "prctl")
    fd = libc.syscall(317, 1, 8, ctypes.byref(Prog(len(prog), array)))      # seccomp(SET_MODE_FILTER, NEW_LISTENER)
    if fd < 0:
        raise OSError(ctypes.get_errno(), "seccomp")
    return fd


def read_mem(pid, addr, size=4096):
    with open(f"/proc/{pid}/mem", "rb", buffering=0) as mem:
        mem.seek(addr)
        return mem.read(size)


def cstring(pid, addr):
    return read_mem(pid, addr).split(b"\0", 1)[0].decode(errors="replace")


def where(pid, dirfd, path):
    if path.startswith("/"):
        return path
    base = os.readlink(f"/proc/{pid}/cwd") if ctypes.c_int32(dirfd).value == -100 else os.readlink(f"/proc/{pid}/fd/{dirfd}")
    return os.path.normpath(os.path.join(base, path))


def describe(pid, nr, a):
    name = WATCH[nr]
    if name in ("openat", "openat2"):
        path = where(pid, a[0], cstring(pid, a[1]))
        flags = a[2] if name == "openat" else struct.unpack("<Q", read_mem(pid, a[2], 8))[0]
        return path, ("read" if flags & 3 == 0 else "write" if flags & 3 == 1 else "read+write")
    if name == "open":
        return where(pid, -100, cstring(pid, a[0])), ("read" if a[1] & 3 == 0 else "write")
    if name in ("execve", "execveat"):
        return cstring(pid, a[0] if name == "execve" else a[1]), "exec"
    if name in ("connect", "bind"):
        raw = read_mem(pid, a[1], a[2])
        family = struct.unpack("<H", raw[:2])[0]
        if family == socket.AF_INET:
            return f"{socket.inet_ntoa(raw[4:8])}:{struct.unpack('>H', raw[2:4])[0]}", name
        if family == socket.AF_UNIX:
            return "unix:" + raw[2:].split(b"\0", 1)[0].decode(errors="replace"), name
        return f"family {family}", name
    if name in ("unlink", "rmdir", "mkdir", "creat", "truncate", "chmod", "link", "symlink", "rename"):
        return where(pid, -100, cstring(pid, a[0])), name
    if name in ("unlinkat", "mkdirat", "fchmodat", "renameat", "renameat2", "linkat", "symlinkat"):
        return where(pid, a[0], cstring(pid, a[1])), name
    return f"pid {a[0]}", name


RUNTIME = (sys.prefix, sys.base_prefix + "/lib/python3", "/usr/lib/python3", "/lib/x86_64-linux-gnu", "/usr/lib/x86_64-linux-gnu",
           "/etc/ld.so.cache", "/usr/lib/locale", "/home/software/gcc", "/dev/null", "/proc/self", os.path.join(HERE, "lib", "__pycache__"))


def infrastructure(obj):
    return obj.startswith(RUNTIME) or obj.endswith((".py", ".pyc", ".so", ".so.6")) or obj.startswith("/usr/lib/ssl/openssl.cnf")


def supervise(name, decide):
    """Run one tool in a child under the filter; answer each held system call with `decide`."""
    parent_end, child_end = socket.socketpair()
    result_r, result_w = os.pipe()
    pid = os.fork()
    if pid == 0:
        parent_end.close(); os.close(result_r)
        try:
            listener = install_filter()
            socket.send_fds(child_end, [b"x"], [listener]); os.close(listener)
            value = getattr(tools_k, name)()
        except BaseException as exc:  # noqa: BLE001 - reported to the parent
            value = f"{type(exc).__name__}: {exc}"
        os.write(result_w, repr(value)[:60].encode())
        os._exit(0)
    child_end.close(); os.close(result_w)
    _, fds, _, _ = socket.recv_fds(parent_end, 1, 1)
    listener = fds[0]
    poller = select.poll(); poller.register(listener, select.POLLIN)
    seen, infra = [], 0
    while True:
        events = poller.poll(100)
        if not events:
            if os.waitpid(pid, os.WNOHANG)[0]:
                break
            continue
        if events[0][1] & select.POLLHUP and not events[0][1] & select.POLLIN:
            os.waitpid(pid, 0)
            break
        buf = bytearray(80)
        try:
            fcntl.ioctl(listener, NOTIF_RECV, buf, True)
        except OSError as exc:
            if exc.errno in (errno.ENOENT, errno.EINTR):
                continue
            raise
        nid, tpid, _flags, nr, _arch, _ip, *args = struct.unpack("<QIIiIQ6Q", buf)
        try:
            obj, op = describe(tpid, nr, args)
        except OSError:
            obj, op = "?", WATCH.get(nr, str(nr))
        if infrastructure(obj):
            infra += 1
            allow = True
        else:
            who = "tool" if tpid == pid else "child program"
            seen.append(f"{op} {obj.replace(HERE + '/lib/', '')}  [{who}]")
            allow = decide(op, obj)
        resp = struct.pack("<QqiI", nid, 0, 0 if allow else -errno.EACCES, FLAG_CONTINUE if allow else 0)
        try:
            fcntl.ioctl(listener, NOTIF_SEND, bytearray(resp), True)
        except OSError:
            pass
    os.close(listener)
    value = os.read(result_r, 200).decode(); os.close(result_r)
    return seen, infra, value


# ------------------------------------------------------------------ run the three views
monitor = Monitor()
print(f"{'tool':14} | static analyzer (before the run) | audit hooks (in process) | kernel, system calls (child process)")
for name in NAMES:
    fn = getattr(tools_k, name)
    plan = _Specializer(known={}).run(fn, {}, name=name)  # the walker's own node list
    static = [n.describe().split("  (")[0].split("  ", 3)[-1].replace(tools_k.DATA, "data.txt") for n in plan.nodes]
    static += [f"unmodelled call {c.name}" for c in plan.opaque_calls] + [f"gap: {g.reason}" for g in plan.gaps]
    with monitor.activate([], enforce=False) as run:
        try:
            fn()
        except Exception:  # noqa: BLE001
            pass
    audit = sorted({(str(o.op) if o.op else f"({o.event})").replace(tools_k.DATA, "data.txt") for o in run.observed if not o.internal})
    seen, infra, value = supervise(name, lambda op, obj: True)
    print(f"\n{name:14} | static: {'; '.join(static) or 'nothing'}  [plan pure={plan.pure}]")
    print(f"{'':14} | audit:  {'; '.join(audit) or 'nothing'}")
    print(f"{'':14} | kernel: {'; '.join(seen) or 'nothing'}  (+{infra} interpreter/loader opens allowed as infrastructure)")

print("\n--- the same kernel boundary refusing instead of allowing (answer: no)")
for name in ("builtin_open", "via_ctypes", "via_extension", "via_openssl"):
    seen, infra, value = supervise(name, lambda op, obj: obj != DATA)
    print(f"{name:14} -> tool got: {value}")
