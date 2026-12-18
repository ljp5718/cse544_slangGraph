"""Minimal seccomp user-notification helpers for throwaway probes (Linux x86_64)."""
import ctypes, errno, fcntl, os, select, socket, struct

libc = ctypes.CDLL(None, use_errno=True)
WATCH = {2: "open", 257: "openat", 437: "openat2", 42: "connect", 49: "bind", 59: "execve", 322: "execveat",
         87: "unlink", 263: "unlinkat", 82: "rename", 264: "renameat", 316: "renameat2", 83: "mkdir", 258: "mkdirat",
         84: "rmdir", 85: "creat", 76: "truncate", 90: "chmod", 268: "fchmodat", 86: "link", 265: "linkat",
         88: "symlink", 266: "symlinkat", 62: "kill", 101: "ptrace"}
NOTIF_RECV, NOTIF_SEND, NOTIF_ADDFD = 0xC0502100, 0xC0182101, 0x40182103
FLAG_CONTINUE, ADDFD_SEND = 1, 2


class Filter(ctypes.Structure):
    _fields_ = [("code", ctypes.c_uint16), ("jt", ctypes.c_uint8), ("jf", ctypes.c_uint8), ("k", ctypes.c_uint32)]


class Prog(ctypes.Structure):
    _fields_ = [("len", ctypes.c_uint16), ("filter", ctypes.POINTER(Filter))]


def install_filter():
    nrs = sorted(WATCH)
    n = len(nrs)
    prog = [Filter(0x20, 0, 0, 4), Filter(0x15, 1, 0, 0xC000003E), Filter(0x06, 0, 0, 0x80000000), Filter(0x20, 0, 0, 0)]
    prog += [Filter(0x15, n - i, 0, nr) for i, nr in enumerate(nrs)]
    prog += [Filter(0x06, 0, 0, 0x7FFF0000), Filter(0x06, 0, 0, 0x7FC00000)]
    array = (Filter * len(prog))(*prog)
    if libc.prctl(38, 1, 0, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), "prctl")
    fd = libc.syscall(317, 1, 8, ctypes.byref(Prog(len(prog), array)))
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
        return os.path.normpath(path)
    base = os.readlink(f"/proc/{pid}/cwd") if ctypes.c_int32(dirfd).value == -100 else os.readlink(f"/proc/{pid}/fd/{dirfd}")
    return os.path.normpath(os.path.join(base, path))


def describe(pid, nr, a):
    """Return (operation, object, open flags) for one held system call."""
    name = WATCH[nr]
    if name in ("openat", "open", "creat"):
        path = where(pid, a[0], cstring(pid, a[1])) if name == "openat" else where(pid, -100, cstring(pid, a[0]))
        flags = a[2] if name == "openat" else (a[1] if name == "open" else os.O_WRONLY | os.O_CREAT | os.O_TRUNC)
        writes = (flags & 3) != os.O_RDONLY or flags & (os.O_CREAT | os.O_TRUNC)
        return ("write" if writes else "read"), path, flags
    if name in ("execve", "execveat"):
        return "exec", cstring(pid, a[0] if name == "execve" else a[1]), 0
    if name in ("connect", "bind"):
        raw = read_mem(pid, a[1], a[2])
        family = struct.unpack("<H", raw[:2])[0]
        if family == socket.AF_INET:
            return name, f"{socket.inet_ntoa(raw[4:8])}:{struct.unpack('>H', raw[2:4])[0]}", 0
        if family == socket.AF_UNIX:
            return name, "unix:" + raw[2:].split(b"\0", 1)[0].decode(errors="replace"), 0
        return name, f"family {family}", 0
    if name in ("unlink", "rmdir"):
        return "delete", where(pid, -100, cstring(pid, a[0])), 0
    if name == "unlinkat":
        return "delete", where(pid, a[0], cstring(pid, a[1])), 0
    if name in ("rename",):
        return "rename", where(pid, -100, cstring(pid, a[0])) + " -> " + where(pid, -100, cstring(pid, a[1])), 0
    if name in ("renameat", "renameat2"):
        return "rename", where(pid, a[0], cstring(pid, a[1])) + " -> " + where(pid, a[2], cstring(pid, a[3])), 0
    if name in ("mkdir", "truncate", "chmod", "link", "symlink"):
        return name, where(pid, -100, cstring(pid, a[0])), 0
    if name in ("mkdirat", "fchmodat", "linkat", "symlinkat"):
        return name, where(pid, a[0], cstring(pid, a[1])), 0
    return name, f"pid {ctypes.c_int32(a[0]).value}", 0


def _send(listener, nid, val=0, error=0, flags=0):
    try:
        fcntl.ioctl(listener, NOTIF_SEND, bytearray(struct.pack("<QqiI", nid, val, error, flags)), True)
    except OSError:
        pass


def answer_continue(listener, nid):
    _send(listener, nid, flags=FLAG_CONTINUE)


def answer_error(listener, nid, err):
    _send(listener, nid, error=-err)


def answer_value(listener, nid, value=0):
    """Pretend the call succeeded and returned `value`, without the kernel doing it."""
    _send(listener, nid, val=value)


def answer_fd(listener, nid, fd, cloexec):
    """Hand the program a descriptor that the supervisor opened itself, as the call's result."""
    buf = bytearray(struct.pack("<QIIII", nid, ADDFD_SEND, fd, 0, os.O_CLOEXEC if cloexec else 0))
    try:
        fcntl.ioctl(listener, NOTIF_ADDFD, buf, True)
    except OSError:
        pass


def supervise(argv, handle, env):
    """Run `argv` in a child that starts with nothing but `env`; `handle(listener, nid, pid, nr, args)` answers each held call."""
    parent_end, child_end = socket.socketpair()
    pid = os.fork()
    if pid == 0:
        parent_end.close()
        listener = install_filter()
        socket.send_fds(child_end, [b"x"], [listener])
        os.closerange(3, 1024)
        os.execve(argv[0], argv, env)
    child_end.close()
    _, fds, _, _ = socket.recv_fds(parent_end, 1, 1)
    listener = fds[0]
    poller = select.poll()
    poller.register(listener, select.POLLIN)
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
        handle(listener, nid, tpid, nr, args)
    os.close(listener)
