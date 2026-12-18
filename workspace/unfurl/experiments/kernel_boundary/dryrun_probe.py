"""Throwaway probe: see into a program before it runs, by running it once in a staged dry run.

Dry run: reads are real; writes go to scratch copies; deletes and renames are only pretended;
a network connection cannot be staged and is refused. Nothing on disk changes.
Real run: the program may do exactly what the dry run showed; anything else is refused.
"""
import errno, os, shutil, sys, tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from seccomp_kit import answer_continue, answer_error, answer_fd, answer_value, describe, supervise  # noqa: E402

ROOT = os.path.realpath(tempfile.mkdtemp(prefix="dryrun-"))
DATA, BACKUP, SCRATCH = (os.path.join(ROOT, d) for d in ("data", "backup", "scratch"))
for d in (DATA, BACKUP, SCRATCH):
    os.mkdir(d)
open(os.path.join(DATA, "report.txt"), "w").write("report body\n")
open(os.path.join(BACKUP, "old.txt"), "w").write("last week\n")
SCRIPT = os.path.join(ROOT, "backup.sh")
open(SCRIPT, "w").write(f"""#!/bin/sh
cp "$1" {BACKUP}/report.txt
rm -f {BACKUP}/old.txt
wc -c {BACKUP}/report.txt
bash -c 'echo sent > /dev/tcp/127.0.0.1/9' 2>/dev/null || echo "upload failed"
""")
ARGV = ["/bin/sh", SCRIPT, os.path.join(DATA, "report.txt")]
ENV = {"PATH": "/usr/bin:/bin"}
INFRA = ("/lib/", "/usr/lib/", "/etc/ld.so.cache", "/home/software/gcc", "/dev/", "/proc/", "/usr/share/locale")


def infrastructure(op, obj):
    return op in ("read", "write") and obj.startswith(INFRA) or obj == SCRIPT and op == "read"


def short(text):
    return text.replace(ROOT + "/", "")


def disk():
    out = {}
    for d in (DATA, BACKUP):
        for name in sorted(os.listdir(d)):
            out[short(os.path.join(d, name))] = open(os.path.join(d, name)).read().strip()
    return out


# ------------------------------------------------------------------ dry run
seen, staged, deleted = [], {}, set()


def dry(listener, nid, pid, nr, args):
    op, obj, flags = describe(pid, nr, args)
    if infrastructure(op, obj):
        return answer_continue(listener, nid)
    if (op, obj) not in seen:
        seen.append((op, obj))
    if op == "read":
        if obj in deleted:
            return answer_error(listener, nid, errno.ENOENT)
        if obj in staged:                                   # a file this dry run wrote: show it the staged copy
            fd = os.open(staged[obj], os.O_RDONLY)
            answer_fd(listener, nid, fd, flags & os.O_CLOEXEC)
            return os.close(fd)
        return answer_continue(listener, nid)              # reads are real
    if op == "write":                                       # writes go to a scratch copy
        if obj not in staged:
            staged[obj] = os.path.join(SCRATCH, f"{len(staged)}-{os.path.basename(obj)}")
            if os.path.exists(obj) and obj not in deleted and not flags & os.O_TRUNC:
                shutil.copyfile(obj, staged[obj])
            else:
                open(staged[obj], "w").close()
        deleted.discard(obj)
        fd = os.open(staged[obj], (flags & 3) | (flags & os.O_APPEND) | (os.O_TRUNC if flags & os.O_TRUNC else 0))
        answer_fd(listener, nid, fd, flags & os.O_CLOEXEC)
        return os.close(fd)
    if op in ("delete", "rename", "mkdir", "chmod", "truncate", "link", "symlink"):
        deleted.add(obj.split(" -> ")[0]) if op in ("delete", "rename") else None
        return answer_value(listener, nid, 0)               # pretend it happened
    if op == "exec":
        return answer_continue(listener, nid)
    if op in ("connect", "bind"):                           # cannot be staged: the dry run cannot see past it
        return answer_error(listener, nid, errno.ECONNREFUSED)
    return answer_error(listener, nid, errno.EACCES)


before = disk()
supervise(ARGV, dry, ENV)
print("DRY RUN: what the program would do")
for op, obj in seen:
    note = "  (cannot be staged: the dry run stops seeing here)" if op in ("connect", "bind") else ""
    print(f"   {op:8} {short(obj)}{note}")
print(f"   disk unchanged: {disk() == before}  -> {disk()}")

# ------------------------------------------------------------------ real run, limited to what the dry run showed
approved, refused = set(seen), []


def real(listener, nid, pid, nr, args):
    op, obj, _ = describe(pid, nr, args)
    if infrastructure(op, obj) or (op, obj) in approved:
        return answer_continue(listener, nid)
    refused.append((op, short(obj)))
    return answer_error(listener, nid, errno.EACCES)


supervise(ARGV, real, ENV)
print("\nREAL RUN, allowed exactly the dry run's list")
print(f"   refused (not in the dry run): {refused or 'nothing'}")
print(f"   disk now: {disk()}")
shutil.rmtree(ROOT)
