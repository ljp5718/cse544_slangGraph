"""Step a compiled program, one held system call at a time (docs/loop.md §10; Linux x86_64 only).

A compiled program has no source to analyse: stepping it is the analysis. `step` runs it under a seccomp filter
with user notification. Every system call that names something outside the process is held (`syscalls.WATCH`),
decoded into an access record, and handed to `decide`, the decision plane's `require`. It returns when the
access is acquired and raises `Refused` on a no or a forbid. A refusal answers the held call with `EACCES`
and kills the program. What the filter lets through is `syscalls.INTERNAL`; a call in no table is held and
decided as `unknown::call`.

What is done to each kind of call (the names are those of `syscalls.WATCH`):

- **A read-only open of a regular file** is answered with a stand-in: an empty memory file at the descriptor the
  program is given, and no record. The first use of that descriptor (`read`, `pread64`, `readv`, `mmap`,
  `fstat`, `lseek`, ...) is held and decided as `file::read`; on yes the real file is put at the same
  descriptor number (`SECCOMP_ADDFD_FLAG_SETFD`) and the call goes on. A program that never uses the file is
  never asked (the user's `DEBUG` example, E2b). With `standins=False` the open is decided at the open.
- **Any other open** is decided at the open. On yes the supervisor opens the file itself with the program's
  flags and hands the descriptor over (`answer_fd`), so the path that was decided is the path that is opened:
  the program's memory is read once. Other calls on a path continue after the yes, and the kernel reads the
  path again: a stated limit.
- **The loader's reads** (`syscalls.BASE_READS`) continue with no record and are listed in `Stepped.base`. So do
  the `stat`s (not opens, not reads) of anything under the system program folders (`syscalls.BASE_STATS`): a
  shell looks for a program in every folder of `PATH`. The same goes for a `stat` of a direct child of a folder named
  in the program's own `PATH` (absolute entries only: a `.` in `PATH` makes a lookup in the program's folder, and
  that is asked about).
- **Windows** (decision 36, `step(windows=True)`, the default). A held call that can be put off is answered as if it had
  been made, and nothing happens outside until the program needs something real. An open for writing (not
  `O_RDWR`) gives the program a private in-memory file at its descriptor; a stream or datagram `socket`, its `connect`
  and the bytes it then writes or sends are kept by a private socket (one end of a `socketpair`). A window ends at a
  read of real data (the first use of a stand-in or a promised file, a `recv` or `read` on a promised socket), at a call
  that names something and has no promise (it joins the window as its last record), at any other call on a promised
  descriptor, at `window_records` records or `window_bytes` buffered bytes, and at the program's exit. The records of
  the window (an open for writing is one record whose context carries the data; a socket is `socket::create`,
  `net::connect` after it, `net::send` after that) are decided together, in program order, by `decide_window`. On a no
  nothing of the window is done: the held call gets `EACCES` and the program is killed. On a yes the promised calls are
  performed in program order and the real files and sockets are put at the program's descriptor numbers. A promised
  call that then fails for real cannot be reported to a program that has run on: it is killed, and `Stepped.failed`
  says which. The records are the same as without windows, except that a write to a connected socket is now a
  `net::send` record; a window only changes when records are decided and performed.
- **Descriptors made by the program's own children** work: the filter is inherited, and a stand-in is found by
  the name of its memory file, which a `dup` or a `fork` keeps.

`Stepper` is what a tool's call to `subprocess.run` and the like goes through (`execute.py` step 8, `catalog.Sink.perform`):
it decides the program's environment before the start (`syscalls.BASE_ENV` as given, every other name the program
could read as an `env::read` record), steps the program with the decision plane's `require`, and notes each record in
the outcome's `performed` as done by `program <argv[0]>`. The supervisor's own `fork` and signals go through the C
library (`_fork`, `_kill`), so the audit-hook monitor does not count them as accesses of the tool. `SteppingUnavailable` is raised, before the program starts, when the filter or
the attach is not possible here.

How the program is started: the child installs the filter on itself, tells the supervisor the descriptor
number of the listener through a pipe, and the supervisor takes the descriptor with `pidfd_getfd`. (A
`sendmsg` of the descriptor would be a held call before the supervisor has it.) That needs permission to
attach to the child, which a parent has under Yama `ptrace_scope` 1. Everything the child does before its
`execve` is passed; the `execve` itself is the program's own start, and it is not decided here.
"""

from __future__ import annotations

import ctypes
import errno
import fcntl
import ipaddress
import os
import re
import select
import signal
import socket
import stat
import struct
import sys
import time
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace

from . import syscalls as sc
from .catalog import socket_kind_of
from .records import JOINED_SOCKET_KINDS, Access, After, Analysis, Expr, Refused, Result, Site, Where
from .syscalls import BASE_ENV, BASE_READS, BASE_STATS
from .vocab import INTERNAL_DEVICES

__all__ = [
    "Stepped",
    "step",
    "environment_names",
    "shell_variables",
    "Stepper",
    "SteppingUnavailable",
    "BASE_READS",
    "BASE_STATS",
    "BASE_ENV",
    "available",
]

AT_FDCWD = -100
AT_SYMLINK_NOFOLLOW = 0x100
AT_EMPTY_PATH = 0x1000
MAP_ANONYMOUS = 0x20
AUDIT_ARCH_X86_64 = 0xC000003E
RET_KILL_PROCESS, RET_USER_NOTIF, RET_ALLOW = 0x80000000, 0x7FC00000, 0x7FFF0000
NOTIF_RECV, NOTIF_SEND, NOTIF_ID_VALID, NOTIF_ADDFD = 0xC0502100, 0xC0182101, 0x40082102, 0x40182103
FLAG_CONTINUE = 1
ADDFD_SETFD, ADDFD_SEND = 1, 2
SECCOMP_SET_MODE_FILTER, FILTER_FLAG_NEW_LISTENER = 1, 8
PATH_MAX = 4096
STANDIN_NAME = re.compile(r"^/memfd:unfurl-standin-(\d+) \(deleted\)$")
PROMISE_NAME = re.compile(r"^/memfd:unfurl-promise-(\d+) \(deleted\)$")
SOCKET_NAME = re.compile(r"^socket:\[(\d+)\]$")
SOCK_NONBLOCK, SOCK_CLOEXEC, MSG_OOB = 0o4000, 0o2000000, 1
#: How long the supervisor waits for the real connect of a promised socket.
_REAL_TIMEOUT = 30.0
#: The most one promised send takes from the program's memory.
_MAX_SEND = 64 << 20

_libc = ctypes.CDLL(None, use_errno=True)


class SteppingUnavailable(OSError):
    """Stepping cannot start here (no seccomp user notification, no permission to attach to the child). Raised before
    the program has started: the caller may run the program some other way."""


def available() -> bool:
    """Whether stepping can work here: Linux on x86_64, with the calls it needs."""
    return sys.platform.startswith("linux") and os.uname().machine == "x86_64" and hasattr(os, "pidfd_open")


# --------------------------------------------------------------------------- results
@dataclass
class Stepped:
    """What stepping one program produced."""

    returncode: int | None  # None if the program was killed after a refusal, or after the timeout
    stdout: bytes
    stderr: bytes
    records: list[Access]  # every record decided, in order; a refused one is the last
    refused: Refused | None
    base: list[str]  # the loader's reads let through by the base policy, for the report
    timed_out: bool = False
    #: Set when a promised call failed for real (`"<path>: <strerror>"`): the program had run on believing it worked, so
    #: it was killed and nothing after the failed call was performed. `returncode` is None then.
    failed: str = ""


# --------------------------------------------------------------------------- the seccomp filter
class _Insn(ctypes.Structure):
    _fields_ = [("code", ctypes.c_uint16), ("jt", ctypes.c_uint8), ("jf", ctypes.c_uint8), ("k", ctypes.c_uint32)]


class _Prog(ctypes.Structure):
    _fields_ = [("len", ctypes.c_uint16), ("filter", ctypes.POINTER(_Insn))]


def _filter_program(standins: bool, windows: bool = False) -> list[_Insn]:
    """BPF: x86_64 only; the numbers of `allowed_numbers` pass; `mmap` passes when anonymous; all else is held."""
    ld_abs, jeq, jset, ret = 0x20, 0x15, 0x45, 0x06
    program = [
        _Insn(ld_abs, 0, 0, 4),  # the architecture
        _Insn(jeq, 1, 0, AUDIT_ARCH_X86_64),
        _Insn(ret, 0, 0, RET_KILL_PROCESS),
        _Insn(ld_abs, 0, 0, 0),  # the call number
    ]
    for number in sc.allowed_numbers(standins=standins, windows=windows):
        program += [_Insn(jeq, 0, 1, number), _Insn(ret, 0, 0, RET_ALLOW)]
    if standins or windows:
        program += [  # mmap: anonymous (no file) passes; a file mapping is held, for a stand-in
            _Insn(jeq, 0, 3, sc.NUMBERS["mmap"]),
            _Insn(ld_abs, 0, 0, 16 + 8 * 3),  # `flags`, low half
            _Insn(jset, 0, 1, MAP_ANONYMOUS),
            _Insn(ret, 0, 0, RET_ALLOW),
        ]
    else:
        program += [_Insn(jeq, 0, 1, sc.NUMBERS["mmap"]), _Insn(ret, 0, 0, RET_ALLOW)]
    program.append(_Insn(ret, 0, 0, RET_USER_NOTIF))
    return program


def _install_filter(standins: bool, windows: bool = False) -> int:
    """Install the filter on this process and return the listener descriptor."""
    program = _filter_program(standins, windows)
    array = (_Insn * len(program))(*program)
    if _libc.prctl(38, 1, 0, 0, 0) != 0:  # PR_SET_NO_NEW_PRIVS
        raise OSError(ctypes.get_errno(), "prctl(PR_SET_NO_NEW_PRIVS)")
    fd = _libc.syscall(317, SECCOMP_SET_MODE_FILTER, FILTER_FLAG_NEW_LISTENER, ctypes.byref(_Prog(len(program), array)))
    if fd < 0:
        raise OSError(ctypes.get_errno(), "seccomp")
    return fd


def _fork() -> int:
    """`fork` as the C library does it, with no Python audit event. The engine's own supervision of a program is not
    an access of the tool, and `os.fork` would make the monitor (`monitor.py`) count it as one. The child only makes
    system calls and runs `execve`, as after `os.fork`."""
    pid = _libc.fork()
    if pid < 0:
        raise OSError(ctypes.get_errno(), "fork")
    return pid


def _kill(pid: int, *, group: bool) -> None:
    """`SIGKILL` for a process or its process group, by the C library: `os.kill` and `os.killpg` raise audit events (the
    same reason as `_fork`). A process that is already gone is not an error."""
    _libc.kill(-pid if group else pid, signal.SIGKILL)


def _pidfd_getfd(pidfd: int, target: int) -> int:
    fd = _libc.syscall(438, pidfd, target, 0)
    if fd < 0:
        number = ctypes.get_errno()
        raise SteppingUnavailable(number, f"pidfd_getfd: {os.strerror(number)} (stepping needs to attach to its own child)")
    return fd


# --------------------------------------------------------------------------- answers to the kernel
def _send(listener: int, nid: int, value: int = 0, error: int = 0, flags: int = 0) -> None:
    try:
        fcntl.ioctl(listener, NOTIF_SEND, bytearray(struct.pack("<QqiI", nid, value, error, flags)), True)
    except OSError:
        pass  # the process died or the call was interrupted: nothing to answer


def _answer_continue(listener: int, nid: int) -> None:
    _send(listener, nid, flags=FLAG_CONTINUE)


def _answer_error(listener: int, nid: int, number: int) -> None:
    _send(listener, nid, error=-number)


def _answer_fd(listener: int, nid: int, fd: int, cloexec: bool) -> None:
    """Hand the program a descriptor the supervisor opened itself, as the result of the held call."""
    buf = bytearray(struct.pack("<QIIII", nid, ADDFD_SEND, fd, 0, os.O_CLOEXEC if cloexec else 0))
    try:
        fcntl.ioctl(listener, NOTIF_ADDFD, buf, True)
    except OSError:
        pass


def _add_fd(listener: int, nid: int, fd: int, cloexec: bool) -> int:
    """`_answer_fd`, returning the descriptor number the program was given (a promise must know it)."""
    buf = bytearray(struct.pack("<QIIII", nid, ADDFD_SEND, fd, 0, os.O_CLOEXEC if cloexec else 0))
    return fcntl.ioctl(listener, NOTIF_ADDFD, buf, True)


def _answer_value(listener: int, nid: int, value: int) -> None:
    """Answer the held call as if it had succeeded and returned `value`, without performing it."""
    _send(listener, nid, value=value)


def _put_fd(listener: int, nid: int, fd: int, at: int, cloexec: bool) -> None:
    """Put `fd` at the program's descriptor number `at`, replacing what is there (`SECCOMP_ADDFD_FLAG_SETFD`)."""
    buf = bytearray(struct.pack("<QIIII", nid, ADDFD_SETFD, fd, at, os.O_CLOEXEC if cloexec else 0))
    fcntl.ioctl(listener, NOTIF_ADDFD, buf, True)


def _still_held(listener: int, nid: int) -> bool:
    """Whether the call is still waiting (the kernel's check after the supervisor read the program's memory)."""
    try:
        fcntl.ioctl(listener, NOTIF_ID_VALID, struct.pack("<Q", nid))
        return True
    except OSError:
        return False


# --------------------------------------------------------------------------- reading the program
class _Gone(Exception):
    """The calling process no longer exists."""


class _Fault(Exception):
    """The program gave a pointer that cannot be read: the kernel will fail the call itself."""


class _Reply(Exception):
    """Answer the held call with this error number."""

    def __init__(self, number: int) -> None:
        super().__init__(number)
        self.number = number


def _read_memory(tid: int, address: int, size: int) -> bytes:
    try:
        fd = os.open(f"/proc/{tid}/mem", os.O_RDONLY)
    except OSError as exc:
        raise _Gone from exc
    try:
        data = os.pread(fd, size, address)
    except (OSError, OverflowError, ValueError) as exc:
        raise _Fault from exc
    finally:
        os.close(fd)
    if len(data) < size:
        raise _Fault
    return data


def _read_string(tid: int, address: int, limit: int = PATH_MAX) -> bytes:
    """A NUL-ended string from the program's memory, a page at a time (it may end just before unmapped memory)."""
    if address == 0:
        raise _Fault
    try:
        fd = os.open(f"/proc/{tid}/mem", os.O_RDONLY)
    except OSError as exc:
        raise _Gone from exc
    out = b""
    try:
        while len(out) < limit:
            size = min(4096 - address % 4096, limit - len(out))
            try:
                chunk = os.pread(fd, size, address)
            except (OSError, OverflowError, ValueError) as exc:
                raise _Fault from exc
            if not chunk:
                raise _Fault
            end = chunk.find(b"\0")
            if end >= 0:
                return out + chunk[:end]
            out += chunk
            address += len(chunk)
    finally:
        os.close(fd)
    raise _Reply(errno.ENAMETOOLONG)


def _close_quietly(fd: int) -> None:
    try:
        os.close(fd)
    except OSError:
        pass


def _text(data: bytes, limit: int | None = None) -> str:
    """Bytes as the text a question shows: UTF-8 when it is, otherwise the bytes as Python writes them."""
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        text = repr(data)
    if limit is not None and len(text) > limit:
        text = f"{text[:limit]}... ({len(data)} bytes)"
    return text


def _signed(value: int) -> int:
    """A C `int` argument: the low 32 bits, signed."""
    return ctypes.c_int32(value & 0xFFFFFFFF).value


def _flag_names(flags: int) -> str:
    names = {0: "O_RDONLY", 1: "O_WRONLY", 2: "O_RDWR"}[flags & os.O_ACCMODE]
    for flag, name in ((os.O_CREAT, "O_CREAT"), (os.O_EXCL, "O_EXCL"), (os.O_TRUNC, "O_TRUNC"), (os.O_APPEND, "O_APPEND")):
        if flags & flag:
            names += "|" + name
    return names


# --------------------------------------------------------------------------- the supervisor
@dataclass
class _Standin:
    real: str  # the file, canonical: what is opened on yes
    shown: str  # the file, as the record names it
    flags: int  # the program's open flags
    n: int  # the held call that opened it


# ---- windows (decision 36): what a held call that can be put off leaves behind until its window ends
@dataclass
class _Promise:
    """A held call that was answered with a result the program can go on with, while nothing happened outside."""

    id: int
    tgid: int  # the process whose descriptor table holds the promise
    fd: int  # the descriptor number the program was given
    cloexec: bool
    name: str  # the system call that was promised


@dataclass
class _PFile(_Promise):
    """An open for writing: the program's descriptor is a private in-memory file; its writes stay there."""

    memfd: int = -1  # the supervisor's descriptor of the same memory file (one open file description: one offset)
    real: str = ""  # the file the record named: what is opened for real
    shown: str = ""
    flags: int = 0
    mode: int = 0  # with the program's umask applied
    data: bytes = b""  # what the program wrote, as read at the end of the window
    offset: int = 0


@dataclass
class _PSock(_Promise):
    """A `socket` (and its `connect`): the program's descriptor is one end of a `socketpair`; what it writes is kept."""

    mine: socket.socket | None = None  # the supervisor's end
    ino: int = 0
    kind: str = ""  # `unix/stream`...
    family: int = 0
    type_: int = 0  # `SOCK_STREAM` or `SOCK_DGRAM`
    proto: int = 0
    nonblock: bool = False
    create: "_Slot | None" = None
    connect: "_Slot | None" = None
    stream: "_Slot | None" = None  # the one record all the bytes of a stream go to
    options: list = field(default_factory=list)  # (level, name, bytes) of the `setsockopt`s, replayed on the real socket

    @property
    def stream_type(self) -> bool:
        return self.type_ == socket.SOCK_STREAM


@dataclass
class _Slot:
    """One record of a window, in program order. A `file` slot is an open for writing and carries the data written;
    `create`, `connect` and `send` are a promised socket's."""

    kind: str
    n: int  # the number of the held call (the record's place)
    promise: _Promise
    data: bytes = b""  # a send: the bytes
    address: tuple | None = None  # (shown, what the real socket connects or sends to), for a connect or a send


@dataclass
class _Window:
    """The promises of one process, in the order the program made them. One window is one hop (loop.md §10)."""

    tgid: int
    slots: list[_Slot] = field(default_factory=list)
    promises: list[_Promise] = field(default_factory=list)
    real: dict = field(default_factory=dict)  # promise id -> the real file descriptor or socket, once performed


@dataclass
class _Run:
    """The state of one stepped program. Single-threaded: the supervisor answers one held call at a time."""

    program: str
    pid: int
    listener: int
    decide: Callable[[Access], None]
    standins: bool
    base: list[tuple[str, bool]]  # (canonical entry, is a folder)
    base_stats: list[tuple[str, bool]] = field(default_factory=list)  # the same, for `stat` calls only
    stat_dirs: frozenset = frozenset()  # canonical folders whose direct children may be `stat`ed (`PATH`'s)
    n: int = 0
    records: list[Access] = field(default_factory=list)
    refused: Refused | None = None
    base_seen: list[str] = field(default_factory=list)
    bootstrapping: bool = True
    decide_time: float = 0.0
    killed: bool = False
    windows_on: bool = False
    window_records: int = 64
    window_bytes: int = 1 << 20
    decide_window: Callable[[Analysis], None] | None = None
    failed: str = ""
    poller: "select.poll | None" = None
    windows: dict[int, _Window] = field(default_factory=dict)  # by process: only windows that hold something
    _standins: dict[int, _Standin] = field(default_factory=dict)
    _next_standin: int = 0
    _tgids: dict[int, int] = field(default_factory=dict)
    _tid: int = 0
    _next_promise: int = 0
    _files: dict[int, _PFile] = field(default_factory=dict)
    _socks: dict[int, _PSock] = field(default_factory=dict)  # by the inode of the program's end
    _draining: dict[int, _PSock] = field(default_factory=dict)  # by the descriptor of the supervisor's end

    # ------------------------------------------------------------------ the loop's entry
    def handle(self, nid: int, tid: int, number: int, args: list[int]) -> None:
        """Answer one held call."""
        if self.killed:
            _answer_error(self.listener, nid, errno.EACCES)
            return
        name = sc.name_of(number)
        if self.bootstrapping and tid == self.pid:  # the child, before its own `execve`
            if name == "execve":
                self.bootstrapping = False
            _answer_continue(self.listener, nid)
            return
        self._tid = tid
        try:
            self._dispatch(nid, tid, name, number, args)
        except _Gone:
            return
        except _Fault:
            _answer_continue(self.listener, nid)  # the kernel fails it with EFAULT
        except _Reply as reply:
            _answer_error(self.listener, nid, reply.number)

    def _dispatch(self, nid: int, tid: int, name: str, number: int, a: list[int]) -> None:
        if self.windows:
            window = self.windows.get(self._tgid(tid))
            if window is not None:
                self._drain(window)  # what the program sent so far comes before this call in program order
        if self.windows_on and name in sc.WINDOW_HELD:
            self._window_call(nid, tid, name, a)
            return
        if name in sc.FD_USE and (self.standins or self.windows_on):
            fd = _signed(a[sc.FD_USE[name]])
            if not self._use_standin(nid, tid, fd, name):
                _answer_continue(self.listener, nid)
            return
        self.n += 1
        watch = sc.WATCH.get(name)
        if watch is None:
            if name in sc.INTERNAL or name in sc.FD_USE:
                _answer_continue(self.listener, nid)
            else:
                self._unknown(nid, name, f"system call number {number}")
            return
        getattr(self, "_do_" + watch.kind)(nid, tid, name, watch, a)

    # ------------------------------------------------------------------ records and decisions
    def _where(self, part: int = 0, n: int | None = None) -> Where:
        n = self.n if n is None else n
        return Where(Site(self.program, n, 0, n, 1), (), (), part)

    def _access(self, action: str, obj: str, context: str, part: int = 0) -> Access:
        return Access(self._where(part), action, Expr.of(obj), Expr.of(context), frozenset())

    def _decided(self, nid: int, accesses: list[Access]) -> bool:
        """Decide each record in order. On a refusal: answer `EACCES`, kill the program, and return False."""
        if not _still_held(self.listener, nid):
            return False
        window = self._window() if accesses else None
        if window is not None:  # the call has no promise: it ends the window and joins it as its last records
            return self._flush(window, nid, accesses)
        for access in accesses:
            self.records.append(access)
            started = time.monotonic()
            try:
                self.decide(access)
            except Refused as refusal:
                self.refused = refusal
                self._deny(nid)
                return False
            finally:
                self.decide_time += time.monotonic() - started
        return True

    def _deny(self, nid: int | None) -> None:
        if nid is not None:
            _answer_error(self.listener, nid, errno.EACCES)
        self.kill()

    def kill(self) -> None:
        self.killed = True
        _kill(self.pid, group=True)
        _kill(self.pid, group=False)

    def _unknown(self, nid: int, name: str, context: str) -> None:
        if self._decided(nid, [self._access("unknown::call", name, context)]):
            _answer_continue(self.listener, nid)

    def _continue_if(self, nid: int, accesses: list[Access]) -> None:
        if self._decided(nid, accesses):
            _answer_continue(self.listener, nid)

    # ------------------------------------------------------------------ paths
    def _tgid(self, tid: int) -> int:
        found = self._tgids.get(tid)
        if found is None:
            try:
                with open(f"/proc/{tid}/status", "rb") as handle:
                    text = handle.read().decode(errors="replace")
            except OSError as exc:
                raise _Gone from exc
            match = re.search(r"^Tgid:\s*(\d+)", text, re.M)
            found = self._tgids[tid] = int(match.group(1)) if match else tid
        return found

    @staticmethod
    def _self_proc(path: str, tgid: int, tid: int) -> str:
        """`/proc/self` and `/proc/thread-self` are the program's, not the supervisor's."""
        if path == "/proc/self" or path.startswith("/proc/self/"):
            return f"/proc/{tgid}" + path[len("/proc/self") :]
        if path == "/proc/thread-self" or path.startswith("/proc/thread-self/"):
            return f"/proc/{tgid}/task/{tid}" + path[len("/proc/thread-self") :]
        return path

    def _canonical(self, path: str, tgid: int, tid: int, follow: bool) -> str:
        """The path with symlinks resolved, as the kernel would for the program (`os.path.realpath`, except that
        `/proc/self` is the program's and a `/proc` link that does not point at a path, `pipe:[7]`, is left alone)."""
        todo = deque(reversed(self._self_proc(path, tgid, tid).split("/")))
        out: list[str] = []
        hops = 0
        while todo:
            part = todo.pop()
            if part in ("", "."):
                continue
            if part == "..":
                if out:
                    out.pop()
                continue
            if not todo and not follow:
                out.append(part)
                continue
            here = "/" + "/".join(out + [part])
            try:
                target = os.readlink(here)
            except OSError:
                out.append(part)
                continue
            if not target.startswith("/") and here.startswith("/proc/"):
                out.append(part)  # a magic link such as `pipe:[7]`
                continue
            hops += 1
            if hops > 40:
                raise _Reply(errno.ELOOP)
            if target.startswith("/"):
                out = []
                target = self._self_proc(target, tgid, tid)
            todo.extend(reversed(target.split("/")))
        return "/" + "/".join(out)

    def _locate(self, tid: int, dirfd: int, raw: bytes, follow: bool = True) -> tuple[str, str]:
        """(the canonical path, the name a record shows) of a path as the program gave it."""
        text = os.fsdecode(raw)
        tgid = self._tgid(tid)
        if not text.startswith("/"):
            try:
                base = os.readlink(f"/proc/{tid}/cwd" if dirfd == AT_FDCWD else f"/proc/{tid}/fd/{dirfd}")
            except OSError as exc:
                raise _Reply(errno.EBADF if dirfd != AT_FDCWD else errno.ENOENT) from exc
            if not base.startswith("/"):
                raise _Reply(errno.ENOTDIR)
            text = base + "/" + text
        real = self._canonical(text, tgid, tid, follow)
        prefix = f"/proc/{tgid}"
        shown = "/proc/self" + real[len(prefix) :] if real == prefix or real.startswith(prefix + "/") else real
        return real, shown

    def _in_base(self, real: str) -> bool:
        return self._matches(self.base, real)

    @staticmethod
    def _matches(entries: list[tuple[str, bool]], real: str) -> bool:
        for entry, folder in entries:
            if real == entry or (folder and real.startswith(entry + "/")):
                return True
        return False

    def _base(self, nid: int, shown: str) -> None:
        if shown not in self.base_seen:
            self.base_seen.append(shown)
        _answer_continue(self.listener, nid)

    # ------------------------------------------------------------------ windows (decision 36)
    def _window(self) -> _Window | None:
        """The window of the calling process, if it holds anything."""
        found = self.windows.get(self._tgid(self._tid))
        return found if found is not None and found.slots else None

    def _promise_at(self, tid: int, fd: int) -> _Promise | None:
        """The promise the program's descriptor `fd` is, if it is one still held by a window of its process."""
        if fd < 0 or not self.windows:
            return None
        try:
            target = os.readlink(f"/proc/{tid}/fd/{fd}")
        except OSError:
            return None
        found = PROMISE_NAME.match(target)
        if found:
            promise: _Promise | None = self._files.get(int(found.group(1)))
        else:
            found = SOCKET_NAME.match(target)
            promise = self._socks.get(int(found.group(1))) if found else None
        return promise if promise is not None and promise.tgid == self._tgid(tid) else None

    @staticmethod
    def _is_ours(tid: int, promise: _Promise) -> bool:
        """The program's descriptor is still the promise (it was not closed, or replaced by `dup2` or a new open)."""
        try:
            target = os.readlink(f"/proc/{tid}/fd/{promise.fd}")
        except OSError:
            return False
        if isinstance(promise, _PFile):
            return target == f"/memfd:unfurl-promise-{promise.id} (deleted)"
        return target == f"socket:[{promise.ino}]"  # type: ignore[attr-defined]

    def _use_promised(self, nid: int, tid: int, fd: int) -> bool:
        """A call that reads or inspects descriptor `fd`: on a promise, the window ends first. True once answered."""
        promise = self._promise_at(tid, fd)
        if promise is None:
            return False
        if self._flush(self.windows[promise.tgid], nid, []):
            _answer_continue(self.listener, nid)
        return True

    def _end_for(self, nid: int, tid: int, fd: int) -> bool:
        """The call is made on the real thing: if `fd` is a promise, its window ends first. False if the call was
        answered (the window was refused or a promise failed)."""
        promise = self._promise_at(tid, fd)
        return promise is None or self._flush(self.windows[promise.tgid], nid, [])

    def _buffered(self, window: _Window) -> int:
        total = 0
        for promise in window.promises:
            if isinstance(promise, _PFile):
                try:
                    total += os.fstat(promise.memfd).st_size
                except OSError:
                    pass
        return total + sum(len(slot.data) for slot in window.slots if slot.kind == "send")

    def _room(self, nid: int) -> bool:
        """Before a held call is put off: a window at its limit (`window_records` records, `window_bytes` buffered
        bytes) ends first. False if that ended the call."""
        window = self._window()
        if window is None:
            return True
        self._drain(window)
        if len(window.slots) >= self.window_records or self._buffered(window) >= self.window_bytes:
            return self._flush(window, nid, [])
        return True

    def _slot(self, window: _Window, kind: str, promise: _Promise, **fields: object) -> _Slot:
        slot = _Slot(kind, self.n, promise, **fields)  # type: ignore[arg-type]
        window.slots.append(slot)
        return slot

    def _open_window(self, tid: int) -> _Window:
        tgid = self._tgid(tid)
        window = self.windows.get(tgid)
        if window is None:
            window = self.windows[tgid] = _Window(tgid)
        return window

    # ---- a promised open for writing
    def _promise_open(self, nid: int, tid: int, name: str, real: str, shown: str, flags: int, mode: int) -> None:
        if not self._room(nid) or not _still_held(self.listener, nid):
            return
        self._next_promise += 1
        memory = os.memfd_create(f"unfurl-promise-{self._next_promise}", os.MFD_CLOEXEC)
        cloexec = bool(flags & os.O_CLOEXEC)
        try:
            number = _add_fd(self.listener, nid, memory, cloexec)
        except OSError as exc:
            os.close(memory)
            _answer_error(self.listener, nid, exc.errno or errno.EIO)  # (nothing happens if the process is gone)
            return
        promise = _PFile(
            self._next_promise, self._tgid(tid), number, cloexec, name, memfd=memory, real=real, shown=shown,
            flags=flags, mode=mode & ~self._umask_of(tid) & 0o7777,
        )  # fmt: skip
        self._files[promise.id] = promise
        window = self._open_window(tid)
        window.promises.append(promise)
        self._slot(window, "file", promise)

    # ---- a promised socket
    def _promise_socket(self, nid: int, tid: int, name: str, kind: str, a: list[int]) -> bool:
        """`socket` of a stream or datagram socket: the program is given one end of a `socketpair`. True once answered."""
        type_ = a[1] & 0xFFFFFFFF
        base = type_ & 0xF
        proto = _signed(a[2])
        if proto not in (0, 6 if base == socket.SOCK_STREAM else 17):
            return False  # a protocol of its own (ICMP): the call is decided and made as it is
        if not self._room(nid) or not _still_held(self.listener, nid):
            return True
        try:
            mine, theirs = socket.socketpair(socket.AF_UNIX, base)
        except OSError:
            return False
        nonblock, cloexec = bool(type_ & SOCK_NONBLOCK), bool(type_ & SOCK_CLOEXEC)
        try:
            if nonblock:
                theirs.setblocking(False)  # the flag belongs to the open file description the program will share
            inode = os.fstat(theirs.fileno()).st_ino
            number = _add_fd(self.listener, nid, theirs.fileno(), cloexec)
        except OSError as exc:
            mine.close()
            _answer_error(self.listener, nid, exc.errno or errno.EIO)
            return True
        finally:
            theirs.close()
        self._next_promise += 1
        promise = _PSock(
            self._next_promise, self._tgid(tid), number, cloexec, name, mine=mine, ino=inode, kind=kind,
            family=a[0] & 0xFFFFFFFF, type_=base, proto=proto, nonblock=nonblock,
        )  # fmt: skip
        self._socks[inode] = promise
        self._draining[mine.fileno()] = promise
        if self.poller is not None:
            self.poller.register(mine.fileno(), select.POLLIN)
        window = self._open_window(tid)
        window.promises.append(promise)
        promise.create = self._slot(window, "create", promise)
        return True

    def _promise_connect(self, nid: int, tid: int, name: str, a: list[int]) -> bool:
        """`connect` on a promised socket: answered as done, kept for the end of the window. True once answered."""
        fd = _signed(a[0])
        if not isinstance(self._promise_at(tid, fd), _PSock):
            return False
        if not self._room(nid):
            return True
        promise = self._promise_at(tid, fd)  # the window may have ended: then the socket is real
        if not isinstance(promise, _PSock) or promise.connect is not None:
            return not self._end_for(nid, tid, fd)
        address = self._sockaddr(tid, a[1], a[2])
        if address is None or not _still_held(self.listener, nid):
            return not self._end_for(nid, tid, fd)
        promise.connect = self._slot(self.windows[promise.tgid], "connect", promise, address=address)
        _answer_value(self.listener, nid, 0)
        return True

    def _promise_send(self, nid: int, tid: int, name: str, a: list[int]) -> bool:
        """`sendto` or `sendmsg` on a promised socket: the bytes are kept, and the call is answered as done. True once
        answered; False when the call goes on (the window ended first: the socket is real)."""
        fd = _signed(a[0])
        if not isinstance(self._promise_at(tid, fd), _PSock):
            return False
        if not self._room(nid):
            return True
        promise = self._promise_at(tid, fd)
        if isinstance(promise, _PSock):
            taken = self._take_send(tid, name, a, promise)
            if taken is not None:
                if _still_held(self.listener, nid):
                    self._note_send(promise, taken[0], taken[1])
                    _answer_value(self.listener, nid, len(taken[0]))
                return True
        return not self._end_for(nid, tid, fd)

    def _take_send(self, tid: int, name: str, a: list[int], promise: _PSock) -> tuple[bytes, tuple | None] | None:
        """(the bytes, the address to send them to) of a `sendto` or `sendmsg` the window can keep; None when it cannot
        (ancillary data, out-of-band data, an address that is not decoded, a stream that is not connected)."""
        if name == "sendto":
            data_at, size, flags, name_at, name_len = a[1], a[2], a[3] & 0xFFFFFFFF, a[4], a[5]
            vector: list[tuple[int, int]] = [(data_at, size)]
        else:
            head = _read_memory(tid, a[1], 56)
            name_at, name_len, iov_at, iov_n, control_at, control_n = struct.unpack("<QIxxxxQQQQ", head[:48])
            flags = a[2] & 0xFFFFFFFF
            if control_n or iov_n > 1024:
                return None
            vector = [struct.unpack("<QQ", _read_memory(tid, iov_at + 16 * i, 16)) for i in range(iov_n)] if iov_n else []
        if flags & MSG_OOB or sum(size for _, size in vector) > _MAX_SEND:
            return None
        data = b"".join(_read_memory(tid, at, size) for at, size in vector if size)
        address = None
        if name_at:
            address = self._sockaddr(tid, name_at, name_len)
            if address is None:
                return None
        if promise.stream_type:
            return (data, None) if promise.connect is not None else None
        if address is None and promise.connect is not None:
            address = promise.connect.address
        return (data, address) if address is not None else None

    def _note_send(self, promise: _PSock, data: bytes, address: tuple | None) -> None:
        """Keep bytes the program sent through a promised socket. A stream's bytes are one record; each datagram is one."""
        window = self.windows.get(promise.tgid)
        if window is None:
            return
        if promise.stream_type:
            if not data:
                return
            if promise.stream is None:
                self.n += 1
                promise.stream = self._slot(window, "send", promise, address=promise.connect.address if promise.connect else None)
            promise.stream.data += data
            return
        self.n += 1
        if address is None and promise.connect is not None:
            address = promise.connect.address
        self._slot(window, "send", promise, data=data, address=address)

    def _drain(self, window: _Window) -> None:
        for promise in window.promises:
            if isinstance(promise, _PSock):
                self._drain_one(promise)

    def _drain_one(self, promise: _PSock) -> None:
        """Take what the program wrote into its end of a promised socket, keeping it (a write is not a held call)."""
        if promise.mine is None:
            return
        while True:
            try:
                data = promise.mine.recv(1 << 18, socket.MSG_DONTWAIT)
            except (BlockingIOError, InterruptedError):
                return
            except OSError:
                data = None
            if data is None or (not data and promise.stream_type):  # the program closed its end, or shut it down
                if self.poller is not None:  # nothing more will come: do not wake for the hang-up again
                    try:
                        self.poller.unregister(promise.mine.fileno())
                    except (KeyError, ValueError, OSError):
                        pass
                return
            self._note_send(promise, data, None)

    def _drain_ready(self, fd: int) -> None:
        promise = self._draining.get(fd)
        if promise is not None:
            self._drain_one(promise)

    # ---- the calls of a program that holds promises
    def _window_call(self, nid: int, tid: int, name: str, a: list[int]) -> None:
        """A call held only for windows (`syscalls.WINDOW_HELD`): it goes on, after the window it must not overtake ends."""
        window = self._window()
        if window is None:  # nothing is promised in this process
            _answer_continue(self.listener, nid)
            return
        ends = False
        if name == "setsockopt":
            promise = self._promise_at(tid, _signed(a[0]))
            if isinstance(promise, _PSock):
                size = a[4] & 0xFFFFFFFF
                if a[3] and size <= 256 and _still_held(self.listener, nid):
                    promise.options.append((_signed(a[1]), _signed(a[2]), _read_memory(tid, a[3], size) if size else b""))
                    _answer_value(self.listener, nid, 0)  # replayed on the real socket at the end of the window
                    return
                ends = True
        elif name in sc.WINDOW_END:
            ends = True
        elif name in sc.WINDOW_WAIT:
            ends = any(isinstance(p, _PSock) for p in window.promises)
        else:
            ends = self._promise_at(tid, _signed(a[sc.WINDOW_FD[name]])) is not None
        if ends and not self._flush(window, nid, [], place=name != "exit_group"):
            return
        _answer_continue(self.listener, nid)

    # ---- the end of a window
    def _slot_where(self, slot: _Slot) -> Where:
        return self._where(0, slot.n)

    def _slot_access(self, slot: _Slot) -> Access | None:
        """The record of a slot. None for a send with nowhere to go: it cannot be decided, and it will not be made."""
        promise = slot.promise
        where = self._slot_where(slot)
        if slot.kind == "file":
            assert isinstance(promise, _PFile)
            context = f"{promise.name} {_flag_names(promise.flags)}"
            if promise.data:
                context += f": {_text(promise.data, 200)}"
            return Access(where, "file::write", Expr.of(promise.shown), Expr.of(context), frozenset())
        assert isinstance(promise, _PSock) and promise.create is not None
        if slot.kind == "create":
            return Access(where, "socket::create", Expr.of(promise.kind), Expr.of(promise.name), frozenset())
        if slot.kind == "connect":
            after = frozenset({After(self._slot_where(promise.create))})
            return Access(where, "net::connect", Expr.of(slot.address[0]), Expr.of("connect"), after)  # type: ignore[index]
        if slot.address is None:
            return None
        handle = promise.connect if promise.connect is not None and promise.connect.n < slot.n else promise.create
        return Access(where, "net::send", Expr.of(slot.address[0]), Expr.of(_text(slot.data)), frozenset({After(self._slot_where(handle))}))

    def _snapshot(self, window: _Window) -> list:
        """What the program has put in the window's files and sockets, read from our side. Called again after the
        decision: a program with threads may have gone on, and what was decided is then not what would be done."""
        state: list = []
        for promise in window.promises:
            if isinstance(promise, _PFile):
                size = os.fstat(promise.memfd).st_size
                chunks, done = [], 0
                while done < size:
                    chunk = os.pread(promise.memfd, size - done, done)
                    if not chunk:
                        break
                    chunks.append(chunk)
                    done += len(chunk)
                promise.data, promise.offset = b"".join(chunks), os.lseek(promise.memfd, 0, os.SEEK_CUR)
                state.append((promise.data, promise.offset))
        state.append([(slot.n, slot.data) for slot in window.slots if slot.kind == "send"])
        return state

    def _flush(self, window: _Window, nid: int, tail: list[Access], place: bool = True) -> bool:
        """End a window (loop.md §10, decision 36). The records of the window, and of the call that ends it (`tail`: a call
        with no promise joins as its last records), are decided together in program order. On yes the promised calls are
        performed in program order, the real files and sockets are put at the program's descriptors, and the call
        that ended the window goes on. Returns False when that call has been answered already: a no (`EACCES`,
        the program is killed, `refused` is set), or a promised call that failed for real (`failed` is set, the
        program is killed: it ran on believing the call worked)."""
        self.windows.pop(window.tgid, None)
        try:
            self._drain(window)
            before = self._snapshot(window)
            records = [r for r in map(self._slot_access, window.slots) if r is not None] + tail
            self.records.extend(records)
            started = time.monotonic()
            try:
                assert self.decide_window is not None
                self.decide_window(Analysis(tuple(records)))
            except Refused as refusal:
                self.refused = refusal
                self._deny(nid)
                return False
            finally:
                self.decide_time += time.monotonic() - started
            self._drain(window)
            if self._snapshot(window) != before:
                self.refused = Refused("the program went on writing while its window was decided")
                self._deny(nid)
                return False
            return self._perform_window(window, nid, place)
        finally:
            self._release(window)

    def _perform_window(self, window: _Window, nid: int, place: bool) -> bool:
        slot: _Slot | None = None
        try:
            for slot in window.slots:
                self._perform_slot(window, slot)
        except (OSError, ValueError, OverflowError, TypeError) as exc:
            reason = os.strerror(exc.errno) if isinstance(exc, OSError) and exc.errno else str(exc)
            return self._fail(nid, f"{self._slot_name(slot)}: {reason}")  # type: ignore[arg-type]
        if place:
            for promise in window.promises:
                real = window.real.get(promise.id)
                if real is None or not self._is_ours(self._tid, promise):
                    continue
                try:
                    if isinstance(real, socket.socket):
                        real.settimeout(None)
                        if promise.nonblock:
                            real.setblocking(False)
                    _put_fd(self.listener, nid, real if isinstance(real, int) else real.fileno(), promise.fd, promise.cloexec)
                except OSError as exc:
                    shown = promise.shown if isinstance(promise, _PFile) else f"socket {promise.kind}"  # type: ignore[attr-defined]
                    return self._fail(nid, f"{shown}: not put in place: {exc.strerror or exc}")
        return True

    @staticmethod
    def _slot_name(slot: _Slot) -> str:
        promise = slot.promise
        if isinstance(promise, _PFile):
            return promise.shown
        if slot.address is not None:
            return slot.address[0]
        return f"socket {promise.kind}"  # type: ignore[attr-defined]

    def _perform_slot(self, window: _Window, slot: _Slot) -> None:
        promise = slot.promise
        if isinstance(promise, _PFile):
            fd = self._open_real(promise.real, promise.flags, promise.mode)
            window.real[promise.id] = fd
            view, done = memoryview(promise.data), 0
            while done < len(view):
                done += os.write(fd, view[done:])
            if not promise.flags & os.O_APPEND:
                os.lseek(fd, promise.offset, os.SEEK_SET)  # where the program's own offset is
            return
        assert isinstance(promise, _PSock)
        if slot.kind == "create":
            real = socket.socket(promise.family, promise.type_, promise.proto)
            window.real[promise.id] = real
            real.settimeout(_REAL_TIMEOUT)
            for level, option, value in promise.options:
                real.setsockopt(level, option, value)
            return
        real = window.real[promise.id]
        if slot.kind == "connect":
            real.connect(slot.address[1])  # type: ignore[index]
        elif slot.address is None:
            raise OSError(errno.ENOTCONN, os.strerror(errno.ENOTCONN))  # the real send would have failed too
        elif promise.stream_type:
            real.sendall(slot.data)
        elif promise.connect is not None and slot.address == promise.connect.address:
            real.send(slot.data)
        else:
            real.sendto(slot.data, slot.address[1])

    def _fail(self, nid: int, message: str) -> bool:
        """A promised call failed for real: the program cannot be told, so it is ended and nothing after it is performed."""
        self.failed = message
        _answer_error(self.listener, nid, errno.EIO)
        self.kill()
        return False

    def _release(self, window: _Window) -> None:
        """Close what the supervisor holds for a window that is over (the program has its own descriptors)."""
        for promise in window.promises:
            if isinstance(promise, _PFile):
                self._files.pop(promise.id, None)
                _close_quietly(promise.memfd)
            elif isinstance(promise, _PSock) and promise.mine is not None:
                self._socks.pop(promise.ino, None)
                self._draining.pop(promise.mine.fileno(), None)
                if self.poller is not None:
                    try:
                        self.poller.unregister(promise.mine.fileno())
                    except (KeyError, ValueError, OSError):
                        pass
                promise.mine.close()
        for real in window.real.values():
            if isinstance(real, int):
                _close_quietly(real)
            else:
                real.close()
        window.real.clear()

    def close_windows(self) -> None:
        """The program is over: promises it left unperformed (it was killed, or timed out) are dropped."""
        for window in list(self.windows.values()):
            self._release(window)
        self.windows.clear()

    # ------------------------------------------------------------------ stand-ins
    def _use_standin(self, nid: int, tid: int, fd: int, name: str) -> bool:
        """The call uses descriptor `fd`. If that is a stand-in: decide the read, put the real file there, and
        continue the call (True). If the read is refused the call is answered (True). Otherwise False."""
        if fd < 0:
            return False
        try:
            target = os.readlink(f"/proc/{tid}/fd/{fd}")
        except OSError:
            return False
        found = STANDIN_NAME.match(target)
        info = self._standins.get(int(found.group(1))) if found else None
        if info is None:
            return self._use_promised(nid, tid, fd)
        self.n += 1
        context = f"{name} on the descriptor opened at call {info.n}"
        if not self._decided(nid, [self._access("file::read", info.shown, context)]):
            return True
        try:
            real = os.open(info.real, info.flags & ~os.O_CLOEXEC)
        except OSError as exc:
            _answer_error(self.listener, nid, exc.errno or errno.EIO)
            return True
        try:
            _put_fd(self.listener, nid, real, fd, bool(info.flags & os.O_CLOEXEC))
        except OSError:
            _answer_error(self.listener, nid, errno.EIO)
            return True
        finally:
            os.close(real)
        _answer_continue(self.listener, nid)
        return True

    # ------------------------------------------------------------------ open
    def _do_open(self, nid: int, tid: int, name: str, w: sc.Watch, a: list[int]) -> None:
        resolve = 0
        if name == "creat":
            flags, mode = os.O_WRONLY | os.O_CREAT | os.O_TRUNC, a[1] & 0xFFFFFFFF
        elif name == "openat2":
            size = a[3]
            if size < 24 or size > 4096:
                raise _Reply(errno.EINVAL)
            how = _read_memory(tid, a[2], 24)
            flags, mode, resolve = struct.unpack("<QQQ", how)
            flags &= 0xFFFFFFFF
        else:
            flags, mode = a[w.flags] & 0xFFFFFFFF, a[w.flags + 1] & 0xFFFFFFFF
        dirfd = _signed(a[w.dirfd]) if w.dirfd is not None else AT_FDCWD
        raw = _read_string(tid, a[w.path])
        nofollow = bool(flags & os.O_NOFOLLOW)
        real, shown = self._locate(tid, dirfd, raw, follow=not nofollow)
        window = self._window()
        if window is not None and any(isinstance(p, _PFile) and p.real == real for p in window.promises):
            if not self._flush(window, nid, []):  # a file the window holds a promise on: it must exist first
                return
        tmpfile = (flags & os.O_TMPFILE) == os.O_TMPFILE
        access_mode = flags & os.O_ACCMODE
        writes = access_mode != os.O_RDONLY or bool(flags & (os.O_CREAT | os.O_TRUNC)) or tmpfile
        reads = access_mode in (os.O_RDONLY, os.O_RDWR) and not tmpfile
        try:
            info = os.lstat(real)
        except OSError:
            info = None
        context = f"{name} {_flag_names(flags)}"
        if flags & os.O_PATH:
            self._continue_if(nid, [self._access("file::stat", shown, f"{name} O_PATH")])
            return
        wanted = {("read", real)} if reads else set()
        if writes:
            wanted.add(("write", real))
        if wanted <= INTERNAL_DEVICES:
            self._base(nid, shown)  # `/dev/null`, `/dev/urandom`: nothing of anyone's
            return
        if not writes and self._in_base(real):
            self._base(nid, shown)
            return
        is_dir = info is not None and stat.S_ISDIR(info.st_mode)
        if is_dir and not writes:
            accesses = [self._access("file::list", shown, context)]
        elif flags & os.O_DIRECTORY and not tmpfile and info is not None and not is_dir:
            accesses = [self._access("file::stat", shown, context)]  # it will fail with ENOTDIR
        else:
            accesses = []
            if reads:
                accesses.append(self._access("file::read", shown, context, len(accesses)))
            if writes:
                accesses.append(self._access("file::write", shown, context, len(accesses)))
        plain_read = (
            self.standins
            and not writes
            and access_mode == os.O_RDONLY
            and info is not None
            and stat.S_ISREG(info.st_mode)
            and not flags & os.O_DIRECTORY
            and not nofollow
            and resolve == 0
        )
        if plain_read:
            self._make_standin(nid, real, shown, flags)
            return
        promisable = (
            self.windows_on
            and access_mode == os.O_WRONLY
            and writes
            and not tmpfile
            and not flags & (os.O_EXCL | os.O_DIRECTORY | os.O_PATH)
            and not nofollow
            and resolve == 0
            and not real.startswith(("/proc/", "/dev/", "/sys/"))
            # The buffer must be the file's whole new content (a new file, or `O_TRUNC`) or exactly what is added
            # (`O_APPEND`). An existing file opened to be written in place could be written at any offset (`pwrite`,
            # `lseek`), and replaying the buffer from offset 0 would overwrite what the program never touched
            # (found in the lead's review of Phase C): such an open is decided at the hold, as before windows.
            and (
                (info is None and bool(flags & os.O_CREAT))
                or (info is not None and stat.S_ISREG(info.st_mode) and bool(flags & (os.O_TRUNC | os.O_APPEND)))
            )
        )
        if promisable:
            self._promise_open(nid, tid, name, real, shown, flags, mode)
            return
        if not self._decided(nid, accesses):
            return
        performable = (
            not nofollow
            and resolve == 0
            and not flags & os.O_PATH
            and not tmpfile
            and (info is None or stat.S_ISREG(info.st_mode) or (is_dir and not writes))
        )
        if not performable:
            _answer_continue(self.listener, nid)  # a device, a pipe: the kernel opens it (it may block)
            return
        self._perform_open(nid, tid, real, flags, mode)

    def _make_standin(self, nid: int, real: str, shown: str, flags: int) -> None:
        self._next_standin += 1
        sid = self._next_standin
        self._standins[sid] = _Standin(real, shown, flags, self.n)
        memory = os.memfd_create(f"unfurl-standin-{sid}", os.MFD_CLOEXEC)
        try:
            _answer_fd(self.listener, nid, memory, bool(flags & os.O_CLOEXEC))
        finally:
            os.close(memory)

    def _perform_open(self, nid: int, tid: int, real: str, flags: int, mode: int) -> None:
        """Open the file the record named, with the program's flags and the program's umask, and give the program the
        descriptor. (The supervisor's umask is set to the program's for the one call.)"""
        try:
            fd = self._open_real(real, flags, mode & ~self._umask_of(tid) & 0o7777)
        except OSError as exc:
            _answer_error(self.listener, nid, exc.errno or errno.EIO)
            return
        try:
            _answer_fd(self.listener, nid, fd, bool(flags & os.O_CLOEXEC))
        finally:
            os.close(fd)

    @staticmethod
    def _umask_of(tid: int) -> int:
        try:
            with open(f"/proc/{tid}/status", "rb") as handle:
                found = re.search(rb"^Umask:\s*([0-7]+)", handle.read(), re.M)
            return int(found.group(1), 8) if found else 0o022
        except OSError:
            return 0o022

    @staticmethod
    def _open_real(real: str, flags: int, mode: int) -> int:
        """Open `real` with the program's flags and a mode that already has the program's umask applied."""
        before = os.umask(0)
        try:
            return os.open(real, flags, mode)
        finally:
            os.umask(before)

    # ------------------------------------------------------------------ paths: stat, change, delete, rename
    def _path_args(self, tid: int, w: sc.Watch, a: list[int]) -> tuple[int, bytes | None, int]:
        """(dirfd, path, flags); the path is None when the call means its descriptor, not a path."""
        dirfd = _signed(a[w.dirfd]) if w.dirfd is not None else AT_FDCWD
        flags = a[w.flags] & 0xFFFFFFFF if w.flags is not None else 0
        if w.path is not None and a[w.path] == 0:
            return dirfd, None, flags
        raw = _read_string(tid, a[w.path])
        if raw == b"" and flags & AT_EMPTY_PATH:
            return dirfd, None, flags
        return dirfd, raw, flags

    def _do_stat(self, nid: int, tid: int, name: str, w: sc.Watch, a: list[int]) -> None:
        dirfd, raw, flags = self._path_args(tid, w, a)
        if raw is None:  # `fstat` spelled as `newfstatat(fd, "", AT_EMPTY_PATH)`
            self.n -= 1  # `_use_standin` counts the call itself, when it is one
            if not self._use_standin(nid, tid, dirfd, name):
                _answer_continue(self.listener, nid)
            return
        real, shown = self._locate(tid, dirfd, raw, follow=w.follow and not flags & AT_SYMLINK_NOFOLLOW)
        if self._in_base(real) or self._matches(self.base_stats, real) or os.path.dirname(real) in self.stat_dirs:
            self._base(nid, shown)
            return
        self._continue_if(nid, [self._access("file::stat", shown, name)])

    def _do_write(self, nid: int, tid: int, name: str, w: sc.Watch, a: list[int]) -> None:
        dirfd, raw, flags = self._path_args(tid, w, a)
        if raw is None:  # `futimens`: the descriptor
            _answer_continue(self.listener, nid)
            return
        _, shown = self._locate(tid, dirfd, raw, follow=w.follow and not flags & AT_SYMLINK_NOFOLLOW)
        self._continue_if(nid, [self._access("file::write", shown, name)])

    def _do_delete(self, nid: int, tid: int, name: str, w: sc.Watch, a: list[int]) -> None:
        dirfd, raw, _ = self._path_args(tid, w, a)
        if raw is None:
            raise _Reply(errno.ENOENT)
        _, shown = self._locate(tid, dirfd, raw, follow=False)
        self._continue_if(nid, [self._access("file::delete", shown, name)])

    def _do_rename(self, nid: int, tid: int, name: str, w: sc.Watch, a: list[int]) -> None:
        old_dir = _signed(a[w.dirfd]) if w.dirfd is not None else AT_FDCWD
        new_dir = _signed(a[w.dirfd2]) if w.dirfd2 is not None else AT_FDCWD
        _, old = self._locate(tid, old_dir, _read_string(tid, a[w.path]), follow=False)
        _, new = self._locate(tid, new_dir, _read_string(tid, a[w.path2]), follow=False)
        self._continue_if(nid, [self._access("file::delete", old, name, 0), self._access("file::write", new, name, 1)])

    # ------------------------------------------------------------------ programs, processes, sockets
    def _do_exec(self, nid: int, tid: int, name: str, w: sc.Watch, a: list[int]) -> None:
        dirfd = _signed(a[w.dirfd]) if w.dirfd is not None else AT_FDCWD
        flags = a[w.flags] & 0xFFFFFFFF if w.flags is not None else 0
        raw = _read_string(tid, a[w.path])
        if raw == b"" and flags & AT_EMPTY_PATH:  # `fexecve`
            try:
                raw = os.readlink(f"/proc/{tid}/fd/{dirfd}").encode()
            except OSError as exc:
                raise _Reply(errno.EBADF) from exc
            dirfd = AT_FDCWD
        _, shown = self._locate(tid, dirfd, raw)
        self._continue_if(nid, [self._access("proc::exec", shown, name)])

    def _do_pid(self, nid: int, tid: int, name: str, w: sc.Watch, a: list[int]) -> None:
        target = _signed(a[sc.SELF_PID[name]])
        tgid = self._tgid(tid)
        own = target in (tgid, tid) or (target == 0 and name not in ("kill", "rt_sigqueueinfo"))
        if own:
            _answer_continue(self.listener, nid)
            return
        self._unknown(nid, name, f"process {target}")

    def _do_unknown(self, nid: int, tid: int, name: str, w: sc.Watch, a: list[int]) -> None:
        context = "names no path"
        if w.path is not None:
            try:
                context = os.fsdecode(_read_string(tid, a[w.path]))
            except _Fault:
                context = "path not readable"
        self._unknown(nid, name, context)

    def _do_socket(self, nid: int, tid: int, name: str, w: sc.Watch, a: list[int]) -> None:
        kind = socket_kind_of(a[0] & 0xFFFFFFFF, a[1] & 0xFFFFFFFF)
        if self.windows_on and kind in JOINED_SOCKET_KINDS and self._promise_socket(nid, tid, name, kind, a):
            return
        self._continue_if(nid, [self._access("socket::create", kind, name)])

    def _sockaddr(self, tid: int, pointer: int, length: int) -> tuple[str, object] | None:
        """(`host:port` or `unix:<path>`, what a real socket connects to) from a `struct sockaddr`; None for a family
        this does not decode. A Unix path is the canonical one, as decided."""
        length = min(length & 0xFFFFFFFF, 128)
        if length < 2:
            return None
        raw = _read_memory(tid, pointer, length)
        family = struct.unpack("<H", raw[:2])[0]
        if family == socket.AF_INET and length >= 8:
            host, port = socket.inet_ntoa(raw[4:8]), struct.unpack(">H", raw[2:4])[0]
            return f"{host}:{port}", (host, port)
        if family == socket.AF_INET6 and length >= 24:
            host, port = str(ipaddress.IPv6Address(raw[8:24])), struct.unpack(">H", raw[2:4])[0]
            flow = struct.unpack(">I", raw[4:8])[0]
            scope = struct.unpack("<I", raw[24:28])[0] if length >= 28 else 0
            return f"{host}:{port}", (host, port, flow, scope)
        if family == socket.AF_UNIX:
            path = raw[2:]
            if path[:1] == b"\0":
                name = path[1:].split(b"\0", 1)[0]
                return "unix:@" + name.decode(errors="replace"), b"\0" + name
            text = path.split(b"\0", 1)[0]
            if not text:
                return None
            real, shown = self._locate(tid, AT_FDCWD, text)
            return "unix:" + shown, real
        return None

    def _address(self, tid: int, pointer: int, length: int) -> str | None:
        """`host:port` or `unix:<path>` from a `struct sockaddr`; None for a family this does not decode."""
        found = self._sockaddr(tid, pointer, length)
        return found[0] if found else None

    def _do_connect(self, nid: int, tid: int, name: str, w: sc.Watch, a: list[int], action: str = "net::connect") -> None:
        if action == "net::connect" and self.windows_on and self._promise_connect(nid, tid, name, a):
            return
        found = self._address(tid, a[1], a[2])
        if found is None:
            self._unknown(nid, name, "an address of a family this does not decode")
            return
        self._continue_if(nid, [self._access(action, found, name)])

    def _do_bind(self, nid: int, tid: int, name: str, w: sc.Watch, a: list[int]) -> None:
        self._do_connect(nid, tid, name, w, a, "net::listen")

    def _sends(self, nid: int, tid: int, name: str, addresses: list[tuple[int, int]]) -> None:
        found: list[str] = []
        for pointer, length in addresses:
            if pointer == 0:
                continue
            text = self._address(tid, pointer, length)
            if text is None:
                self._unknown(nid, name, "an address of a family this does not decode")
                return
            if text not in found:
                found.append(text)
        accesses = [self._access("net::send", text, name, part) for part, text in enumerate(found)]
        self._continue_if(nid, accesses)

    def _do_sendto(self, nid: int, tid: int, name: str, w: sc.Watch, a: list[int]) -> None:
        if self.windows_on and self._promise_send(nid, tid, name, a):
            return
        self._sends(nid, tid, name, [(a[4], a[5])])

    def _do_sendmsg(self, nid: int, tid: int, name: str, w: sc.Watch, a: list[int]) -> None:
        if self.windows_on and self._promise_send(nid, tid, name, a):
            return
        pointer, length = struct.unpack("<QI", _read_memory(tid, a[1], 12))
        self._sends(nid, tid, name, [(pointer, length)])

    def _do_sendmmsg(self, nid: int, tid: int, name: str, w: sc.Watch, a: list[int]) -> None:
        if self.windows_on and not self._end_for(nid, tid, _signed(a[0])):  # not kept: the real socket sends
            return
        count = min(a[2] & 0xFFFFFFFF, 1024)
        vector = _read_memory(tid, a[1], 64 * count) if count else b""
        self._sends(nid, tid, name, [struct.unpack_from("<QI", vector, 64 * i) for i in range(count)])


# --------------------------------------------------------------------------- the entry points
def _base_entries(base_reads: Sequence[str]) -> list[tuple[str, bool]]:
    entries = []
    for entry in base_reads:
        folder = entry.endswith("/")
        entries.append((os.path.realpath(entry), folder))
    return entries


def _find_program(argv0: str, cwd: str, env: Mapping[str, str]) -> str:
    """The file `execve` will be given: argv[0] as a path, or the first match on the program's PATH."""
    import shutil

    if "/" in argv0:
        path = argv0 if os.path.isabs(argv0) else os.path.join(cwd, argv0)
    else:
        path = shutil.which(argv0, path=env.get("PATH", os.defpath)) or argv0
    if not os.path.isfile(path):
        raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), argv0)
    if not os.access(path, os.X_OK):
        raise PermissionError(errno.EACCES, os.strerror(errno.EACCES), argv0)
    return path


def step(
    argv: Sequence[str],
    *,
    decide: Callable[[Access], None],
    env: Mapping[str, str],
    cwd: str,
    stdin: bytes | None = None,
    timeout: float = 30.0,
    base_reads: Sequence[str] = BASE_READS,
    base_stats: Sequence[str] = BASE_STATS,
    path_stats: bool = True,
    standins: bool = True,
    pass_fds: Sequence[int] = (),
    merge_stderr: bool = False,
    windows: bool = True,
    window_records: int = 64,
    window_bytes: int = 1 << 20,
    decide_window: Callable[[Analysis], None] | None = None,
) -> Stepped:
    """Run `argv` with exactly the environment `env` in folder `cwd`, holding every call that names something
    outside the process. `decide(access)` is the decision plane's `require`; see the module doc.

    The program's own `execve` is not decided here. `timeout` counts the program's time and not the time `decide`
    takes (it may be waiting for a person). Standard output and error are collected whole, in memory.
    `path_stats`: a `stat` of a direct child of a folder of the program's own `PATH` (absolute entries only: a relative
    or empty entry means the program's own folder, and what is looked up there is asked about) also continues with no
    record: that is the lookup a shell makes for a command.
    `pass_fds` are descriptors of this process that the program keeps (made inheritable in the child); every other
    descriptor above 2 is closed. With `merge_stderr` standard error goes to the same memory file as standard
    output, so the two come out in the order they were written, and `Stepped.stderr` is empty.

    `windows` (decision 36, the module doc): a held call that can be put off gets a promise, and the records collect in
    a window that ends at a read of real data, at a call with no promise, at `window_records` records or `window_bytes`
    buffered bytes, or at the program's exit. The records of a window are decided together with
    `decide_window(Analysis)`, which raises `Refused` on a no; given none, each record goes to `decide` in order. With
    `windows=False` every held call is decided at the hold, as before.
    """
    if not available():
        raise SteppingUnavailable(errno.ENOSYS, "stepping needs Linux on x86_64")
    argv = list(argv)
    if not argv:
        raise ValueError("argv is empty")
    environment = {str(k): str(v) for k, v in env.items()}
    cwd = os.path.abspath(cwd)
    if not os.path.isdir(cwd):
        raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), cwd)
    exe = _find_program(argv[0], cwd, environment)

    stdin_fd = os.memfd_create("unfurl-stdin", os.MFD_CLOEXEC)
    if stdin:
        os.write(stdin_fd, stdin)
    os.lseek(stdin_fd, 0, os.SEEK_SET)
    out_fd = os.memfd_create("unfurl-stdout", os.MFD_CLOEXEC)
    err_fd = os.memfd_create("unfurl-stderr", os.MFD_CLOEXEC)
    tell_r, tell_w = os.pipe()
    ack_r, ack_w = os.pipe()
    pid = _fork()
    if pid == 0:  # the child: nothing here may raise past `_exit`
        try:
            os.setpgid(0, 0)
            os.chdir(cwd)
            os.dup2(stdin_fd, 0)
            os.dup2(out_fd, 1)
            os.dup2(out_fd if merge_stderr else err_fd, 2)
            listener = _install_filter(standins, windows)
            os.write(tell_w, struct.pack("<i", listener))
            os.read(ack_r, 1)  # held: the supervisor lets it through once it has the listener
            keep = sorted(set(pass_fds))
            low = 3
            for fd in keep:
                os.set_inheritable(fd, True)
                os.closerange(low, fd)
                low = fd + 1
            os.closerange(low, 1 << 30)
            os.execve(exe, argv, environment)
        except BaseException:
            pass
        os._exit(127)
    os.close(tell_w)
    os.close(ack_r)
    os.close(stdin_fd)
    listener = pidfd = -1
    run: _Run | None = None
    status: int | None = None
    timed_out = False
    parent_fds = {tell_r, ack_w}  # closed at the end if the start fails half way
    try:
        told = os.read(tell_r, 4)
        os.close(tell_r)
        parent_fds.discard(tell_r)
        if len(told) < 4:  # the child died before it had a filter
            _, status = os.waitpid(pid, 0)
            raise SteppingUnavailable(errno.EIO, "the child did not start (seccomp user notification is not available)")
        pidfd = os.pidfd_open(pid)
        listener = _pidfd_getfd(pidfd, struct.unpack("<i", told)[0])
        os.write(ack_w, b"x")
        os.close(ack_w)
        parent_fds.discard(ack_w)
        run = _Run(argv[0], pid, listener, decide, standins, _base_entries(base_reads), _base_entries(base_stats))
        run.windows_on, run.window_records, run.window_bytes = windows, max(1, window_records), max(1, window_bytes)
        run.decide_window = decide_window if decide_window is not None else _one_by_one(decide)
        if path_stats:
            run.stat_dirs = frozenset(
                os.path.realpath(d) for d in environment.get("PATH", "").split(os.pathsep) if d.startswith("/")
            )
        try:
            timed_out = _supervise(run, pidfd, timeout)
        finally:
            run.close_windows()  # a promise left unperformed (the program was killed) is dropped
        run.kill()  # before the exit is collected, while the process group still exists: nothing is left running
        _, status = os.waitpid(pid, 0)
    finally:
        if status is None:
            _kill(pid, group=True)
            try:
                os.waitpid(pid, 0)
            except ChildProcessError:
                pass
        for fd in (listener, pidfd, *parent_fds):
            if fd >= 0:
                os.close(fd)
    stdout, stderr = _drain(out_fd), _drain(err_fd)
    assert run is not None
    code = None if run.refused is not None or run.failed or timed_out else os.waitstatus_to_exitcode(status)
    return Stepped(code, stdout, stderr, run.records, run.refused, run.base_seen, timed_out, run.failed)


def _one_by_one(decide: Callable[[Access], None]) -> Callable[[Analysis], None]:
    """A decision for a window that is no more than each of its records decided in order."""

    def decide_window(S: Analysis) -> None:
        for access in S.accesses:
            decide(access)

    return decide_window


def _drain(fd: int) -> bytes:
    try:
        os.lseek(fd, 0, os.SEEK_SET)
        chunks = []
        while True:
            chunk = os.read(fd, 1 << 20)
            if not chunk:
                return b"".join(chunks)
            chunks.append(chunk)
    finally:
        os.close(fd)


def _supervise(run: _Run, pidfd: int, timeout: float) -> bool:
    """Answer held calls until the program exits. Returns True if it was killed for running too long."""
    poller = select.poll()
    poller.register(run.listener, select.POLLIN)
    poller.register(pidfd, select.POLLIN)
    run.poller = poller  # a promised socket's supervisor end is registered here: the program must never block on it
    start = time.monotonic()
    while True:
        spent = time.monotonic() - start - run.decide_time
        if spent >= timeout:
            run.kill()
            return True
        events = dict(poller.poll(min(timeout - spent, 1.0) * 1000))
        for fd in [f for f in events if f in run._draining]:
            run._drain_ready(fd)
        mask = events.get(run.listener, 0)
        if mask & select.POLLIN:
            buf = bytearray(80)
            try:
                fcntl.ioctl(run.listener, NOTIF_RECV, buf, True)
            except OSError as exc:
                if exc.errno in (errno.ENOENT, errno.EINTR):
                    continue
                raise
            nid, tid, _flags, number, _arch, _ip, *args = struct.unpack("<QIIiIQ6Q", buf)
            run.handle(nid, tid, number, list(args))
            continue
        if pidfd in events or mask & select.POLLHUP:
            return False


_NAME = re.compile(rb"[A-Z_][A-Z0-9_]{2,}")


def environment_names(path: str) -> list[str]:
    """The variable-like names in the binary's strings (three or more capitals, digits and underscores), sorted.

    A program reads its environment from its own memory, which no system call shows. The caller passes only the
    names of this list that its environment has and that were approved (`env::read` records, asked before
    `step`). The list over-reports: `PATH`, `DEBUG`, but also `GLIBC_2` and `GNU_`; a name the environment does
    not have costs nothing.
    """
    with open(path, "rb") as handle:
        data = handle.read()
    return sorted({m.decode() for m in _NAME.findall(data)})


_SHELL_VARIABLE = re.compile(rb"\$\{?([A-Za-z_][A-Za-z0-9_]*)")
_POSIX_SHELLS = frozenset({"sh", "dash", "bash", "ash", "ksh"})


def shell_variables(text: bytes | str) -> list[str]:
    """The variables a shell script may read from its environment, sorted: every `$NAME` and `${NAME...}`, and every
    name written in capitals (`printenv HOME`, `env NAME=x`). It over-reports; a name the environment does not have
    costs nothing. A script that builds a name at run time (`eval`) is not seen: its own `unknown::code` record
    says so."""
    data = text.encode() if isinstance(text, str) else text
    found = {m.decode() for m in _SHELL_VARIABLE.findall(data)}
    found |= {m.decode() for m in _NAME.findall(data)}
    return sorted(found)


# --------------------------------------------------------------------------- the stepper a tool's call uses
class Stepper:
    """Runs one program for a call of the tool (loop.md §10; DESIGN.md decision 7).

    It does what stands between a tool's `subprocess.run` and `step`:

    - **The environment.** The program gets `syscalls.BASE_ENV` as given, with no record. Every other name it could
      read that the given environment has is an `env::read` record, decided before the program starts, and only
      approved names are passed. The names are those in the program's strings (`environment_names`); for a shell
      they are the variables of the script it runs (`shell_variables`), not the shell's own strings, which would
      name `HOME`, `IFS`, `PS1` and more.
    - **The records.** Each record the program makes at a held call, and each `env::read` above, is decided with
      `decide` (the decision plane's `require`). Each one decided is appended to `performed` with the account
      `program <argv[0]>`. The records of the environment have the exec's site, its folder and loop passes, and a
      part that nothing else has (`fresh`).
    - **A refusal.** If `decide` refuses, the program is ended and `Refused` is raised here.

    - **Windows** (decision 36). With `windows` the program's held calls that can be put off collect in windows, and
      the records of a window are decided together by `_decide_window`: `decisions.decide(S, {})` (the decision plane
      of the call, `decide.Decisions`), then `decisions.require` for any record still not acquired, which raises on a
      no. Without `decisions` each record goes to `decide`, in order. `decide` itself still decides the calls outside
      windows. If a promised call fails for real the program is ended and `failed` says which (`"<path>: <strerror>"`);
      the program is then reported as killed (`-9`), as a real call would see it.

    `pinned` is the bytes of the script a shell runs (the pinned copy the caller put in `own_fds`): they say which
    variables the script uses. `own_fds` are descriptors the caller made for the program; they are kept open in it.
    `names` are extra base reads (the pinned copy's `/memfd:` name). `ran` is True once the program has run.
    """

    def __init__(
        self,
        decide: Callable[[Access], None],
        *,
        fresh: Callable[[], Where],
        performed: list,
        pinned: bytes | None = None,
        own_fds: Sequence[int] = (),
        base_reads: Sequence[str] = (),
        standins: bool = True,
        decisions: object | None = None,
        windows: bool = True,
        window_records: int = 64,
        window_bytes: int = 1 << 20,
    ) -> None:
        self.decide = decide
        self.decisions = decisions
        self.windows = windows
        self.window_records = window_records
        self.window_bytes = window_bytes
        self.failed = ""
        self.fresh = fresh
        self.performed = performed
        self.pinned = pinned
        self.own_fds = tuple(own_fds)
        self.base_reads = tuple(base_reads)
        self.standins = standins
        self.ran = False
        self.account = "program"

    # ------------------------------------------------------------------ names
    def _inspect(self, exe: str) -> None:
        """The program's own file is about to be read for the names in it. Code stored in a resource is a resource
        first (decision 3), so that read is a `file::read` record, decided before the file is opened. A program in a
        system folder (`syscalls.BASE_STATS`) is not asked about: every one of them is the same public file."""
        real = os.path.realpath(exe)
        if any(real.startswith(os.path.realpath(folder).rstrip("/") + "/") for folder in BASE_STATS):
            return
        context = Expr.of(f"to find the variables the program {self.account.removeprefix('program ')} may read")
        self._decided(Access(self.fresh(), "file::read", Expr.of(real), context, frozenset()), Result(None))

    def _names(self, exe: str, argv: Sequence[str]) -> list[str]:
        shell = os.path.basename(os.path.realpath(exe)) in _POSIX_SHELLS
        if shell:
            text = self.pinned if self.pinned is not None else _command_text(argv)
            if text is not None:
                return shell_variables(text)
        self._inspect(exe)
        try:
            if shell:
                return environment_names(exe)
            with open(exe, "rb") as handle:
                head = handle.read(1 << 20)
            if not head.startswith(b"#!"):
                return environment_names(exe)
        except OSError:
            return []
        interpreter = head[2:].split(b"\n", 1)[0].split()[:1]
        program = os.fsdecode(interpreter[0]) if interpreter else ""
        if os.path.basename(program) in _POSIX_SHELLS:
            return shell_variables(head)
        names = {m.decode() for m in _NAME.findall(head)}
        if os.path.isabs(program) and not program.endswith("/env") and os.path.isfile(program):
            self._inspect(program)
            names |= set(environment_names(program))
        return sorted(names)

    def _decided(self, access: Access, result: Result) -> None:
        self.decide(access)
        self.performed.append((access, result, self.account))

    def _decide_window(self, S: Analysis) -> None:
        """Decide every record of a window together, in program order: the decision plane's `decide` for the whole
        sequence (it asks for what has no permit), then a check that each record ended acquired."""
        decisions = self.decisions
        if decisions is None:
            for access in S.accesses:
                self.decide(access)
        else:
            decisions.decide(S, {})  # type: ignore[attr-defined]
            for access in S.accesses:
                if not decisions.acquired(access):  # type: ignore[attr-defined]
                    decisions.require(access)  # type: ignore[attr-defined]
        for access in S.accesses:
            self.performed.append((access, Result(None), self.account))

    # ------------------------------------------------------------------ the run
    def run(
        self,
        argv: Sequence[str],
        *,
        env: Mapping[str, str],
        cwd: str,
        stdin: bytes | None = None,
        timeout: float | None = None,
        merge_stderr: bool = False,
    ) -> Stepped:
        """Decide the program's environment, then step it. Raises `Refused` on a no, and what the real call would
        raise when the program cannot be started (`FileNotFoundError`, `PermissionError`)."""
        argv = [str(a) for a in argv]
        if not argv:
            raise ValueError("argv is empty")
        self.account = f"program {argv[0]}"
        environment = {str(k): str(v) for k, v in env.items()}
        folder = os.path.abspath(cwd)
        exe = _find_program(argv[0], folder, environment)
        given = {name: environment[name] for name in BASE_ENV if name in environment}
        for name in self._names(exe, argv):
            if name in BASE_ENV or name not in environment:
                continue
            record = Access(self.fresh(), "env::read", Expr.of(name), Expr.of(f"given to the program {argv[0]}"), frozenset())
            self._decided(record, Result(environment[name]))
            given[name] = environment[name]

        def deciding(access: Access) -> None:
            self._decided(access, Result(None))

        stepped = step(
            argv, decide=deciding, env=given, cwd=folder, stdin=stdin,
            timeout=timeout if timeout is not None else 3600.0, base_reads=(*BASE_READS, *self.base_reads),
            standins=self.standins, pass_fds=self.own_fds, merge_stderr=merge_stderr, windows=self.windows,
            window_records=self.window_records, window_bytes=self.window_bytes, decide_window=self._decide_window,
        )  # fmt: skip
        self.ran = True
        if stepped.refused is not None:
            raise stepped.refused
        if stepped.failed:
            self.failed = stepped.failed
            return replace(stepped, returncode=-9)  # the program was killed: what a real call reports
        return stepped


def _command_text(argv: Sequence[str]) -> bytes | None:
    """The text a shell runs with `-c`: the first argument that is not an option after the flags, when one of the flags
    has `c`; `None` when the shell is not given one (it reads a script, or standard input)."""
    flags: list[str] = []
    for arg in argv[1:]:
        if arg == "--":
            return None
        if arg.startswith("-") and arg != "-":
            flags.append(arg)
            continue
        if any(not f.startswith("--") and "c" in f[1:] for f in flags):
            return arg.encode()
        return None
    return None
