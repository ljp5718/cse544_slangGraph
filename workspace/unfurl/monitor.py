"""The run-time check: watch what a tool function really does, and stop the rest.

The rest of the package works out, before a tool runs, which resources the call
will touch. This module is the safety net for the cases where that work was
wrong or incomplete. While a tool function runs inside
`with monitor.activate(allowed):`, every file, environment variable, network
endpoint, program, database and piece of run-time code it touches is compared
with the allowed list. Anything not on the list raises `Violation` inside the
tool, before the operation happens. With `enforce=False` nothing is raised and
the violations are only recorded, which is useful for a dry run.

How it works, in plain words. Python lets a program register an "audit hook"
(PEP 578): a function the interpreter calls just before it does something
sensitive, such as opening a file, connecting a socket or starting a process.
The hook receives the name of the event and its arguments, and an exception
raised by the hook cancels the operation. This module installs one such hook
the first time a `Monitor` is created. Hooks cannot be removed, so the hook
asks a `contextvars.ContextVar` whether a monitor run is active in the current
context, and returns at once when none is.

Reading an environment variable raises no audit event, so `os._Environ` is
patched once to report `os.environ[k]` (and therefore `get`, `getenv` and `in`)
as `env::read k`, and iterating or copying the environment as `env::read *`.

Python itself reads files while a tool runs: lazy imports, bytecode caches,
`/dev/null`. Those accesses are called internal. They are recorded with
`internal=True` and never refused.

Limits. PEP 578 audit hooks are NOT a security boundary. Native code and
`ctypes` can go around them, file descriptors that were opened before the run
started are not re-checked, a thread started with `enforce=False` is not
watched, and events the hook does not know (for example `socket.sendto`) are
not checked. This is a check on honest tools that make mistakes; the real
boundary against a hostile tool is a kernel sandbox.
"""

from __future__ import annotations

import contextvars
import os
import site
import sys
import sysconfig
import threading
from collections.abc import Callable, Iterable
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from types import TracebackType
from typing import Any

from .vocab import INTERNAL_DEVICES, Op, normalize_object

__all__ = ["Violation", "Observed", "MonitorRun", "Monitor"]


class Violation(PermissionError):
    """Raised inside the tool when it tries an operation that is not allowed."""

    op: Op

    def __init__(self, op: Op) -> None:
        super().__init__(f"{op} is not allowed")
        self.op = op


@dataclass(frozen=True, slots=True)
class Observed:
    """One event seen while a monitor was active."""

    #: The class-level operation, or `None` for events that are recorded only.
    op: Op | None
    #: The raw audit event name, or "env" for environment reads.
    event: str
    #: True if the operation was on the allowed list or was an internal access.
    allowed: bool
    #: True for the Python runtime's own accesses.
    internal: bool


@dataclass(slots=True)
class MonitorRun:
    """The state of one `activate` block."""

    allowed: frozenset[Op]
    enforce: bool
    observed: list[Observed]
    _monitor: Monitor | None = field(default=None, init=False, repr=False, compare=False)
    _delete_prefixes: tuple[str, ...] = field(default=(), init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        self._delete_prefixes = tuple(
            _dir_prefix(op.obj) for op in self.allowed if op.cls == "file" and op.op == "delete"
        )

    @property
    def violations(self) -> list[Op]:
        """Operations that were seen and not allowed, in order, without duplicates."""
        seen: dict[Op, None] = {}
        for item in self.observed:
            if item.op is not None and not item.allowed:
                seen.setdefault(item.op)
        return list(seen)

    def permits(self, op: Op) -> bool:
        """Whether `op` is on the allowed list.

        Allowing `file delete D` also allows `file delete` and `file list` of
        everything under `D`, because deleting a tree deletes its contents.
        """
        if op in self.allowed:
            return True
        if op.cls == "file" and op.op in ("delete", "list") and self._delete_prefixes:
            return (op.obj + os.sep).startswith(self._delete_prefixes)
        return False


def _dir_prefix(path: str) -> str:
    """Return `path` with exactly one trailing separator, to compare by directory."""
    return path.rstrip(os.sep) + os.sep


#: The `MonitorRun` that is active in this context, or `None`.
_CURRENT: contextvars.ContextVar[MonitorRun | None] = contextvars.ContextVar(
    "unfurl_monitor_run", default=None
)


class _Busy(threading.local):
    """Per-thread flag that is set while the hook does its own work."""

    active: bool = False


_BUSY = _Busy()

# What a handler returns: the operations an event stands for, each with a flag
# that says whether it is an internal access. `None` as the operation means "record
# only". Returning `None` instead of a list means "ignore the event".
_Result = list[tuple["Op | None", bool]]
_Handler = Callable[["Monitor", tuple[Any, ...]], "_Result | None"]

_CODE_SUFFIXES = (".py", ".pyc", ".pyo", ".so", ".pth")
# The same device rule as the analyzer (`vocab.INTERNAL_DEVICES`).
_DEV_READ = frozenset(obj for op, obj in INTERNAL_DEVICES if op == "read")
_DEV_WRITE = frozenset(obj for op, obj in INTERNAL_DEVICES if op == "write")
_IMPORT_SYSTEM = ("<frozen importlib", "<frozen zipimport")


def _by_import_system() -> bool:
    """Whether the Python code that caused this event is Python's own import machinery.

    The first frame outside this module is the code that made the request. Only
    if that is the import system (loading a module, writing its bytecode cache)
    is a `.py`, `.pyc` or `.so` access internal. Before 2026-12-07 any file with
    such a suffix was internal, so a tool could read a `config.py` unchecked.
    """
    frame = sys._getframe(1)
    while frame is not None and frame.f_code.co_filename == __file__:
        frame = frame.f_back
    return frame is not None and frame.f_code.co_filename.startswith(_IMPORT_SYSTEM)


def _no_dir_fd(dir_fd: Any) -> bool:
    # Python 3.12 reports a missing `dir_fd` as -1, older text says None.
    return dir_fd is None or (isinstance(dir_fd, int) and dir_fd < 0)


def _named(cls: str, raw: Any, dir_fd: Any = None, follow: bool = True) -> str:
    """Normalize `raw`; a relative path with a `dir_fd` is joined to that directory.

    `follow=False` is for the audit event of an entry action: the last name is not followed (decision 40)."""
    if not _no_dir_fd(dir_fd) and raw is not None and not isinstance(raw, int):
        text = os.fsdecode(os.fspath(raw))
        if not os.path.isabs(text):
            raw = os.path.join(os.readlink(f"/proc/self/fd/{dir_fd}"), text)
    return normalize_object(cls, raw, follow=follow)


def _is_pyc(path: str) -> bool:
    return os.path.basename(os.path.dirname(path)) == "__pycache__" and ".pyc" in os.path.basename(
        path
    )


def _open_modes(mode: Any, flags: Any) -> tuple[bool, bool]:
    """Return `(read, write)` for an `open` event."""
    letters = mode if isinstance(mode, str) else ""
    if isinstance(flags, int):
        acc = flags & os.O_ACCMODE
        read = acc in (os.O_RDONLY, os.O_RDWR)
        write = acc in (os.O_WRONLY, os.O_RDWR) or bool(
            flags & (os.O_APPEND | os.O_CREAT | os.O_TRUNC)
        )
    else:
        read = not letters or "r" in letters
        write = False
    if any(c in letters for c in "wax"):
        write = True
    if "+" in letters:
        read = write = True
    return read, write


def _h_open(m: Monitor, args: tuple[Any, ...]) -> _Result | None:
    path, mode, flags = args[0], args[1], args[2]
    if isinstance(path, int):
        return None
    if isinstance(flags, int) and flags & os.O_PATH:
        return None  # a hold: it reads nothing and writes nothing, so it is not an access (DESIGN.md decision 40)
    read, write = _open_modes(mode, flags)
    if mode is None and isinstance(flags, int) and not flags & os.O_CREAT:
        # `os.open(name, dir_fd=fd)` reports the relative name but not the `dir_fd`,
        # so a relative name that does not exist here cannot be resolved. Record it
        # as an unnamed event; the descriptor was checked when it was obtained.
        text = os.fsdecode(os.fspath(path))
        if text and not os.path.isabs(text) and not os.path.lexists(text):
            raise ValueError("relative name opened through a dir_fd")
    name = _named("file", path)
    if not write and os.path.isdir(name):
        # Opening a directory read-only (as `shutil.rmtree` does) is how it is listed:
        # reading from it is impossible.
        return [(Op("file", "list", name), m.internal_list(name))]
    if read and not write:
        return [(Op("file", "read", name), m.internal_read(name))]
    if write and not read:
        return [(Op("file", "write", name), name in _DEV_WRITE or (_is_pyc(name) and _by_import_system()))]
    return [(Op("file", "read", name), False), (Op("file", "write", name), False)]


def _h_delete(m: Monitor, args: tuple[Any, ...]) -> _Result | None:
    if isinstance(args[0], int):
        return None
    name = _named("file", args[0], args[1] if len(args) > 1 else None, follow=False)
    return [(Op("file", "delete", name), _is_pyc(name) and _by_import_system())]


def _h_rename(m: Monitor, args: tuple[Any, ...]) -> _Result | None:
    src = _named("file", args[0], args[2], follow=False)
    dst = _named("file", args[1], args[3], follow=False)
    internal = _is_pyc(src) and _is_pyc(dst) and _by_import_system()
    return [(Op("file", "delete", src), internal), (Op("file", "write", dst), internal)]


def _h_mkdir(m: Monitor, args: tuple[Any, ...]) -> _Result | None:
    name = _named("file", args[0], args[2] if len(args) > 2 else None, follow=False)
    return [(Op("file", "write", name), os.path.basename(name) == "__pycache__" and _by_import_system())]


def _h_write_path(m: Monitor, args: tuple[Any, ...]) -> _Result | None:
    """Events that change the file named by their first argument."""
    if isinstance(args[0], int):
        return None
    dir_fd = args[-1] if len(args) > 2 else None
    return [(Op("file", "write", _named("file", args[0], dir_fd)), False)]


def _h_link(m: Monitor, args: tuple[Any, ...]) -> _Result | None:
    return [(Op("file", "write", _named("file", args[1], args[3], follow=False)), False)]


def _h_symlink(m: Monitor, args: tuple[Any, ...]) -> _Result | None:
    return [(Op("file", "write", _named("file", args[1], args[2], follow=False)), False)]


def _h_list(m: Monitor, args: tuple[Any, ...]) -> _Result | None:
    path = args[0]
    if isinstance(path, int):
        return None
    name = _named("file", "." if path is None else path)
    return [(Op("file", "list", name), m.internal_list(name))]


def _h_env_write(m: Monitor, args: tuple[Any, ...]) -> _Result | None:
    key = args[0]
    if isinstance(key, (bytes, os.PathLike)):
        key = os.fsdecode(key)
    return [(Op("env", "write", normalize_object("env", key)), False)]


def _socket_object(address: Any) -> str:
    if isinstance(address, (str, bytes)):
        path = os.fsdecode(address)
        if not path:
            raise ValueError("unnamed unix socket")
        if not path.startswith("\0"):  # a leading NUL is an abstract socket
            path = normalize_object("file", path)
        return "unix:" + path
    return normalize_object("net", address)


def _h_connect(m: Monitor, args: tuple[Any, ...]) -> _Result | None:
    return [(Op("net", "connect", _socket_object(args[1])), False)]


def _h_bind(m: Monitor, args: tuple[Any, ...]) -> _Result | None:
    return [(Op("net", "listen", _socket_object(args[1])), False)]


def _h_popen(m: Monitor, args: tuple[Any, ...]) -> _Result | None:
    program = args[0]
    if program is None and isinstance(args[1], (list, tuple)) and args[1]:
        program = args[1][0]
    return [(Op("proc", "exec", normalize_object("proc", program)), False)]


def _h_system(m: Monitor, args: tuple[Any, ...]) -> _Result | None:
    return [(Op("proc", "exec", normalize_object("proc", "/bin/sh")), False)]


def _h_exec_path(m: Monitor, args: tuple[Any, ...]) -> _Result | None:
    return [(Op("proc", "exec", normalize_object("proc", args[0])), False)]


def _fixed(op: Op) -> _Handler:
    def handler(m: Monitor, args: tuple[Any, ...]) -> _Result | None:
        return [(op, False)]

    return handler


def _h_sqlite(m: Monitor, args: tuple[Any, ...]) -> _Result | None:
    return [(Op("db", "open", _named("db", args[0])), False)]


def _h_exec(m: Monitor, args: tuple[Any, ...]) -> _Result | None:
    # `args[0]` is the code object. Whether its file exists no longer matters:
    # only the import system makes an `exec` internal (changed 2026-12-07).
    if _by_import_system():
        return [(None, True)]  # the import system running a module it has just loaded
    if m.exec_during_import():
        return [(None, True)]
    return [(Op("code", "exec", "<dynamic>"), False)]


_RECORD_ONLY = frozenset(
    {
        "import",
        "compile",
        "socket.getaddrinfo",
        "socket.gethostbyname",
        "urllib.Request",
        "http.client.connect",
        "http.client.send",
        "glob.glob",
        "glob.glob/2",
        "os.walk",
        "os.chdir",
        "shutil.copyfile",
        "shutil.copytree",
        "shutil.move",
        "shutil.rmtree",
        "tempfile.mkstemp",
        "tempfile.mkdtemp",
        "sqlite3.connect/handle",
    }
)

_HANDLERS: dict[str, _Handler] = {
    "open": _h_open,
    "os.remove": _h_delete,
    "os.rmdir": _h_delete,
    "os.rename": _h_rename,
    "os.mkdir": _h_mkdir,
    "os.truncate": _h_write_path,
    "os.chmod": _h_write_path,
    "os.chown": _h_write_path,
    "os.utime": _h_write_path,
    "os.link": _h_link,
    "os.symlink": _h_symlink,
    "os.listdir": _h_list,
    "os.scandir": _h_list,
    "os.putenv": _h_env_write,
    "os.unsetenv": _h_env_write,
    "socket.connect": _h_connect,
    "socket.bind": _h_bind,
    "subprocess.Popen": _h_popen,
    "os.system": _h_system,
    "os.exec": _h_exec_path,
    "os.posix_spawn": _h_exec_path,
    "os.fork": _fixed(Op("proc", "exec", "<fork>")),
    "os.forkpty": _fixed(Op("proc", "exec", "<fork>")),
    "os.kill": _fixed(Op("proc", "exec", "<signal>")),
    "os.killpg": _fixed(Op("proc", "exec", "<signal>")),
    "sqlite3.connect": _h_sqlite,
    "exec": _h_exec,
    "_thread.start_new_thread": _fixed(Op("code", "exec", "<thread>")),
    "ctypes.dlopen": _fixed(Op("code", "exec", "<native>")),
    "ctypes.dlsym": _fixed(Op("code", "exec", "<native>")),
    "ctypes.call_function": _fixed(Op("code", "exec", "<native>")),
}

_INTERESTING = _RECORD_ONLY | frozenset(_HANDLERS)


def _apply(run: MonitorRun, event: str, results: _Result) -> None:
    """Record `results`, and raise `Violation` for the first refused operation."""
    refused: Op | None = None
    for op, internal in results:
        if op is None:
            run.observed.append(Observed(None, event, True, internal))
        elif internal:
            run.observed.append(Observed(op, event, True, True))
        else:
            ok = run.permits(op)
            run.observed.append(Observed(op, event, ok, False))
            if not ok and refused is None:
                refused = op
    if refused is not None and run.enforce:
        raise Violation(refused)


def _audit_hook(event: str, args: tuple[Any, ...]) -> None:
    run = _CURRENT.get()
    if run is None or event not in _INTERESTING or _BUSY.active:
        return
    _BUSY.active = True
    try:
        if event in _RECORD_ONLY:
            run.observed.append(Observed(None, event, True, False))
            return
        monitor = run._monitor
        assert monitor is not None
        try:
            results = _HANDLERS[event](monitor, args)
        except (ValueError, TypeError, OSError):
            results = [(None, False)]  # the object cannot be named: record, never enforce
        if results:
            _apply(run, event, results)
    finally:
        _BUSY.active = False


def _record_env(run: MonitorRun, key: Any) -> None:
    if isinstance(key, bytes):
        key = os.fsdecode(key)
    if not isinstance(key, str) or not key or _BUSY.active:
        return
    _BUSY.active = True
    try:
        _apply(run, "env", [(Op("env", "read", key), False)])
    finally:
        _BUSY.active = False


def _patch_environ() -> None:
    getitem = os._Environ.__getitem__
    iterate = os._Environ.__iter__
    # Undo an earlier patch if this module is reloaded, so patches never stack.
    orig_getitem = getattr(getitem, "_unfurl_orig", getitem)
    orig_iter = getattr(iterate, "_unfurl_orig", iterate)

    def environ_getitem(self: os._Environ, key: Any) -> Any:  # type: ignore[type-arg]
        run = _CURRENT.get()
        if run is not None:
            _record_env(run, key)
        return orig_getitem(self, key)

    def environ_iter(self: os._Environ) -> Any:  # type: ignore[type-arg]
        run = _CURRENT.get()
        if run is not None:
            _record_env(run, "*")
        return orig_iter(self)

    environ_getitem._unfurl_orig = orig_getitem  # type: ignore[attr-defined]
    environ_iter._unfurl_orig = orig_iter  # type: ignore[attr-defined]
    os._Environ.__getitem__ = environ_getitem  # type: ignore[method-assign]
    os._Environ.__iter__ = environ_iter  # type: ignore[method-assign]


_install_lock = threading.Lock()
_installed = False


def _install() -> None:
    """Install the one audit hook and the environment patch, once per process."""
    global _installed
    with _install_lock:
        if _installed:
            return
        _patch_environ()
        sys.addaudithook(_audit_hook)
        _installed = True


class _Activation(AbstractContextManager[MonitorRun]):
    def __init__(self, monitor: Monitor, allowed: Iterable[Op], enforce: bool) -> None:
        self._monitor = monitor
        self._allowed = frozenset(allowed)
        self._enforce = enforce
        self._token: contextvars.Token[MonitorRun | None] | None = None

    def __enter__(self) -> MonitorRun:
        if _CURRENT.get() is not None:
            raise RuntimeError("monitor is already active")
        run = MonitorRun(self._allowed, self._enforce, [])
        run._monitor = self._monitor
        self._token = _CURRENT.set(run)
        return run

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        if self._token is not None:
            _CURRENT.reset(self._token)
            self._token = None


class Monitor:
    """Watches the operations a tool function performs against an allowed list."""

    def __init__(self, *, extra_runtime_roots: Iterable[str] = ()) -> None:
        # Only directories that hold Python code count as the runtime's own. The
        # base prefix is left out on purpose: it is often `/usr`, and treating all
        # of `/usr` as internal would exempt most of the system from the check.
        candidates: list[str | None] = []
        if sys.prefix != sys.base_prefix:  # a virtual environment holds only Python files
            candidates += [sys.prefix, sys.exec_prefix]
        paths = sysconfig.get_paths()
        candidates += [paths.get(key) for key in ("stdlib", "platstdlib", "purelib", "platlib")]
        try:
            candidates += site.getsitepackages()
        except AttributeError:  # some old virtualenvs have no such function
            pass
        candidates.append(site.getusersitepackages())
        candidates += [os.fspath(root) for root in extra_runtime_roots]
        self._roots: tuple[str, ...] = tuple(
            sorted({_dir_prefix(os.path.realpath(c)) for c in candidates if c})
        )
        self._frame_cache: dict[str, bool] = {}
        _install()

    @staticmethod
    def busy() -> bool:
        """Whether a monitor run is already active in the current context."""
        return _CURRENT.get() is not None

    def activate(
        self, allowed: Iterable[Op], *, enforce: bool = True
    ) -> AbstractContextManager[MonitorRun]:
        """Watch everything done inside the `with` block in the current context.

        Raises `RuntimeError("monitor is already active")` on entry if a block is
        already active. With `enforce=False` violations are recorded, not raised.
        """
        return _Activation(self, allowed, enforce)

    # -- decisions about the runtime's own accesses ---------------------------

    def under_runtime_root(self, path: str) -> bool:
        """Whether a normalized `path` is inside a Python runtime directory."""
        return (path + os.sep).startswith(self._roots)

    def internal_read(self, path: str) -> bool:
        """A read-only open that the runtime does for itself (imports, caches)."""
        return (
            path in _DEV_READ
            or self.under_runtime_root(path)
            or (path.endswith(_CODE_SUFFIXES) and _by_import_system())
        )

    def internal_list(self, path: str) -> bool:
        """A directory listing done by the import system."""
        if self.under_runtime_root(path):
            return True
        for entry in sys.path:
            if isinstance(entry, str) and os.path.realpath(entry or ".") == path:
                return True
        return False

    def exec_during_import(self) -> bool:
        """Whether code is being compiled-and-run by library code while a module imports.

        Some standard library modules build classes with `exec` of a string when
        they are imported (`collections.namedtuple`, `dataclasses`). That is part
        of the import, not a choice made by the tool. The test walks up the call
        stack: it succeeds if only runtime-library frames (or the top level of a
        module) lie between here and the import system, and fails as soon as
        the tool's own function is found first.
        """
        frame = sys._getframe(1)
        while frame is not None:
            code = frame.f_code
            filename = code.co_filename
            if filename.startswith("<frozen importlib"):
                return True
            if filename != __file__ and not filename.startswith("<") and code.co_name != "<module>":
                inside = self._frame_cache.get(filename)
                if inside is None:
                    inside = self.under_runtime_root(os.path.realpath(filename))
                    self._frame_cache[filename] = inside
                if not inside:
                    return False
            frame = frame.f_back
        return False
