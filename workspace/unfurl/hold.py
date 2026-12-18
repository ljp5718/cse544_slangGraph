"""Hold, decide, act (DESIGN.md decision 40).

What is decided is what a path leads to when it is used, and the use goes through it.

Every use of a path makes the kernel walk it again, entry by entry. Between a question and the use someone can change
an entry (re-point a symbolic link, replace a file), and a second walk can end at another file. So the engine walks a
path once, holds the end of the walk with `O_PATH`, decides on what it holds, and acts through what it holds.

Words, as decision 40 defines them:

- a *file* holds content and has a number: its device and inode (`There.number`). A *folder* is a file whose content
  is a list of entries, name → file. A *hard link* is a second entry for the same file (`There.names` counts them);
- a *content action* (read, write a file that exists, list, stat, change permissions, run) reaches the file at the end
  of the path and follows a symbolic link in the last part: `follow=True`;
- an *entry action* (create, delete, rename, make a folder or a link) changes one line of a folder. The walk stops at
  the folder, and the last name is taken as written: `follow=False`;
- to *hold* is to open with `O_PATH`: a handle on the file itself that reads nothing, writes nothing, runs no device or
  pipe code, and needs no read permission. Holding is not an access, as resolving a name is not (decision 15).

What is here:

- `reach(path, follow)` walks once and returns a `Held`: the resolved path read from the handle, what is there (a
  `There`: a file's number and how many names it has, or `NOTHING`), and the handles;
- `Records` keeps, for one session, what was at each path when a yes was given, and the engine's own changes;
- `at_use(...)` is decision 40's check at the use, as a pure function;
- `open_through`, `remove_through`, `mkdir_through`, `rename_through`, `listdir_through` and `stat_through` act through
  what is held, never through the name.

Linux only: `O_PATH` and `/proc/self/fd`.
"""

from __future__ import annotations

import ctypes
import errno
import os
import stat
import threading
from dataclasses import dataclass
from enum import Enum

__all__ = [
    "There",
    "NOTHING",
    "UNSURE",
    "Held",
    "reach",
    "Records",
    "Use",
    "at_use",
    "Changed",
    "Appeared",
    "moved",
    "open_through",
    "remove_through",
    "mkdir_through",
    "rename_through",
    "listdir_through",
    "stat_through",
]


# --------------------------------------------------------------------------- what is there
@dataclass(frozen=True, slots=True)
class There:
    """What a path leads to: a file, by its number (device, inode) and how many entries name it, or nothing.

    `folder` is the number of the folder the action goes through, when it goes through one: an entry action (create,
    delete, rename), or a create of a file that is not there yet. The folder's own properties decide what happens in it
    (a setgid group, a default ACL, another file system mounted there), so another folder at the same path is a change
    even when nothing at the line changed (the user's matrix, 2026-12-17). `None` for a file reached whole, and for a
    record the engine wrote after its own create or rename: then the folder is not compared."""

    number: tuple[int, int] | None = None
    #: How many entries name the file: `st_nlink` for anything but a folder (a hard link adds one); 1 for a folder,
    #: which cannot have a second name; 0 when nothing is there.
    names: int = 0
    #: Level 1 of the user's matrix: the folder of the last name as written (folder parts followed), by its number and
    #: its resolved path. For a create, the folder the file would be made in. `None` for a path with no last name, and
    #: for a record the engine wrote after its own create or rename.
    folder: tuple[int, int] | None = None
    folder_path: str | None = None

    @property
    def nothing(self) -> bool:
        return self.number is None

    def same(self, now: "There") -> bool:
        """The user's matrix (2026-12-17): level 1, the same folder (number and resolved path), when the record has
        one; level 2, the same file, or still nothing (the file's resolved path is the record's key, compared by the
        lookup itself)."""
        if self.folder is not None and (self.folder != now.folder or self.folder_path != now.folder_path):
            return False
        return self.number == now.number

    def __str__(self) -> str:
        text = "nothing" if self.number is None else f"file {self.number[0]}:{self.number[1]} ({self.names} name{'s' if self.names != 1 else ''})"
        return text if self.folder is None else f"{text} in folder {self.folder_path} ({self.folder[0]}:{self.folder[1]})"


#: Nothing is at the path.
NOTHING = There()

#: What is recorded when the walk at a yes ended somewhere else than the name the person saw (the path changed in
#: between): it matches no file, so the use asks again.
UNSURE = There((-1, -1), 0)


def _there(info: os.stat_result, folder: int | None = None) -> There:
    """What a `stat` says is there; with `folder`, a descriptor of the folder of the last name, its number and resolved
    path too (level 1)."""
    names = 1 if stat.S_ISDIR(info.st_mode) else info.st_nlink
    return There((info.st_dev, info.st_ino), names, _number(folder), _name(folder) if folder is not None else None)


def _number(fd: int | None) -> tuple[int, int] | None:
    if fd is None:
        return None
    info = os.fstat(fd)
    return (info.st_dev, info.st_ino)


def _nothing(folder: int | None) -> There:
    """Nothing at the line, in the folder `folder` (a descriptor), whose number and resolved path are kept."""
    return NOTHING if folder is None else There(None, 0, _number(folder), _name(folder))


def _name(fd: int) -> str:
    """The path the kernel gives for what a descriptor holds."""
    return os.readlink(f"/proc/self/fd/{fd}")


def _join(folder: str, last: str) -> str:
    return folder + last if folder.endswith("/") else folder + "/" + last


def _close(fd: int | None) -> None:
    if fd is not None:
        try:
            os.close(fd)
        except OSError:
            pass


# --------------------------------------------------------------------------- holding
@dataclass(eq=False)
class Held:
    """The end of one walk, held.

    `path` is read from the handle, so it is where the kernel really arrived: the file for a content action, the
    folder plus `last` for an entry action or for a content action that found nothing. `there` is what is at the path.

    Handles: `fd` holds the file of a content action. `folder` holds the folder of an entry action, or of a content
    action that found nothing (a create would make the file there). `entry` holds what an entry action's line names,
    not followed (a symbolic link is held as the link). `error` is the error the walk met (a folder that does not
    exist, no permission, a loop of links): acting through this hold raises it, as the tool's own call would have.

    Close it when the use is over (`close()`, or `with`)."""

    path: str
    follow: bool
    there: There
    fd: int | None = None
    folder: int | None = None
    last: str | None = None
    entry: int | None = None
    error: OSError | None = None

    def close(self) -> None:
        _close(self.fd)
        _close(self.folder)
        _close(self.entry)
        self.fd = self.folder = self.entry = None

    def __enter__(self) -> "Held":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def __del__(self) -> None:  # a hold that was never closed must not leak its handles
        self.close()

    @property
    def kept(self) -> int | None:
        """The handle that keeps the file's number from being given to another file: the file, or the entry's."""
        return self.fd if self.fd is not None else self.entry


_PATH_FLAGS = os.O_PATH | os.O_CLOEXEC


def reach(path: str | bytes | os.PathLike, follow: bool = True) -> Held:
    """Walk `path` once, as the action will, and hold the end of the walk (decision 40).

    `follow=True`, a content action: the whole path, a symbolic link in the last part followed. If nothing is there, the
    folder a create would make the file in is held instead, with the last name (a symbolic link that leads nowhere is
    followed to where it points, as a create does).
    `follow=False`, an entry action: the folder parts only, then the last name as written. `x/`, `x/.` and `x/..` name
    a folder the kernel walks into, so they are walked as `follow=True`.
    A relative path starts at the current folder."""
    text = os.fsdecode(os.fspath(path))
    if not text:
        raise ValueError("empty path")
    head, last = os.path.split(text)
    if follow or last in ("", ".", ".."):
        return _content(text)
    return _entry(head, last)


def _content(text: str) -> Held:
    """A content action: the folder of the last name is held (level 1), then the file is reached from that very folder,
    a symbolic link in the last part followed (level 2). One walk gives both levels."""
    head, last = os.path.split(text)
    if last in ("", ".", ".."):  # no last name: a folder reached whole
        try:
            fd = os.open(text, _PATH_FLAGS)
        except FileNotFoundError:
            return _nothing_there(text)
        except OSError as exc:
            return Held(os.path.realpath(text), True, NOTHING, error=exc)
        return Held(_name(fd), True, _there(os.fstat(fd)), fd=fd)
    try:
        folder = os.open(head or os.curdir, _PATH_FLAGS | os.O_DIRECTORY)
    except FileNotFoundError:
        return _nothing_there(text)
    except OSError as exc:  # no permission on a folder, a loop of links, a file used as a folder
        return Held(os.path.realpath(text), True, NOTHING, error=exc)
    try:
        fd = os.open(last, _PATH_FLAGS, dir_fd=folder)
    except FileNotFoundError:
        _close(folder)
        return _nothing_there(text)
    except OSError as exc:
        _close(folder)
        return Held(os.path.realpath(text), True, NOTHING, error=exc)
    return Held(_name(fd), True, _there(os.fstat(fd), folder), fd=fd, folder=folder, last=last)


def _nothing_there(text: str) -> Held:
    """A content action found nothing: a create would make the file where the walk ends, so that folder is held. Then
    the last name is looked up again through the held folder: what is there now is what the hold says."""
    real = os.path.realpath(text)  # follows a symbolic link that leads nowhere, as a create does
    head, last = os.path.split(real)
    try:
        folder = os.open(head or "/", _PATH_FLAGS | os.O_DIRECTORY)
    except OSError as exc:
        return Held(real, True, NOTHING, last=last, error=exc)
    try:
        fd = os.open(last, _PATH_FLAGS, dir_fd=folder)
    except FileNotFoundError:
        return Held(_join(_name(folder), last), True, _nothing(folder), folder=folder, last=last)
    except OSError as exc:
        return Held(_join(_name(folder), last), True, _nothing(folder), folder=folder, last=last, error=exc)
    # something appeared since `realpath` looked: hold it with its folder, as a content action does
    return Held(_name(fd), True, _there(os.fstat(fd), folder), fd=fd, folder=folder, last=last)


def _entry(head: str, last: str) -> Held:
    try:
        folder = os.open(head or os.curdir, _PATH_FLAGS | os.O_DIRECTORY)  # the folder parts are always followed
    except OSError as exc:
        return Held(_join(os.path.realpath(head or os.curdir), last), False, NOTHING, last=last, error=exc)
    path = _join(_name(folder), last)
    try:
        entry = os.open(last, _PATH_FLAGS | os.O_NOFOLLOW, dir_fd=folder)  # a symbolic link is held as the link
    except FileNotFoundError:
        return Held(path, False, _nothing(folder), folder=folder, last=last)
    except OSError as exc:
        return Held(path, False, _nothing(folder), folder=folder, last=last, error=exc)
    return Held(path, False, _there(os.fstat(entry), folder), folder=folder, last=last, entry=entry)


def look(held: Held) -> There:
    """What is at the held path now: through the held folder for an entry, through the handle for a file."""
    if held.fd is not None:
        return _there(os.fstat(held.fd), held.folder)
    if held.folder is not None and held.last is not None:
        try:
            return _there(os.stat(held.last, dir_fd=held.folder, follow_symlinks=held.follow), held.folder)
        except FileNotFoundError:
            return _nothing(held.folder)
    return NOTHING


def moved(held: Held) -> bool:
    """Whether what is held now lives at another path than when it was held: the file (a content action) or the folder
    (an entry action, or a create) was renamed or moved, or deleted. The kernel keeps a descriptor's path up to date
    through renames, so this is one `readlink`. Checked just before acting (the user's matrix, 2026-12-17: the same
    number at a new path is asked again; a move during a question would otherwise go unseen)."""
    try:
        if held.fd is not None:
            if _name(held.fd) != held.path:  # level 2: the file
                return True
            return held.folder is not None and _name(held.folder) != held.there.folder_path  # level 1: its folder
        if held.folder is not None and held.last is not None:
            return _join(_name(held.folder), held.last) != held.path  # the folder's path, plus the line
    except OSError:
        return True
    return False


# --------------------------------------------------------------------------- the session's records
class Records:
    """For one session: what was at each path when a yes was given, by (action, path) (decision 40).

    A record is a `There`: a file's number, or `NOTHING`. No record (`get` gives `None`) is not the same as a record
    that says nothing was there. While a file is recorded, a handle on it is kept, so that its number cannot be given to
    another file. `close()` lets them go, at the end of the session."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._there: dict[tuple[str, str], There] = {}
        self._kept: dict[tuple[int, int], int] = {}

    def record(self, action: str, held: Held) -> None:
        """A yes about `action` on what `held` holds: remember what is there."""
        with self._lock:
            self._there[(action, held.path)] = held.there
            self._keep(held.there, held.kept)
            if held.there.folder is not None:
                self._keep(There(held.there.folder, 1), held.folder)

    def record_as(self, action: str, path: str, there: There) -> None:
        """Record `there` for `path` without a hold (`UNSURE`, when the walk did not end at the name that was asked)."""
        with self._lock:
            self._there[(action, path)] = there

    def get(self, action: str, path: str) -> There | None:
        """What was at `path` when `action` was allowed; `None` when there is no record."""
        with self._lock:
            return self._there.get((action, path))

    def engine_made(self, path: str, there: There, fd: int | None = None) -> None:
        """The engine itself made what is now at `path`, under a yes (an approved create or rename): every record at
        `path` now names it. `there` comes from the file the engine made, not from looking again. Changes made by
        anyone else never come here."""
        there = There(there.number, there.names)  # the engine made it: its folder is not compared
        with self._lock:
            for key in [k for k in self._there if k[1] == path]:
                self._there[key] = there
            self._keep(there, fd)

    def names_of(self, there: There) -> list[str]:
        """The paths recorded for this very file (a question about a file with more than one name shows them)."""
        if there.nothing:
            return []
        with self._lock:
            return sorted({path for (_, path), t in self._there.items() if t.number == there.number})

    def close(self) -> None:
        with self._lock:
            for fd in self._kept.values():
                _close(fd)
            self._kept.clear()
            self._there.clear()

    def _keep(self, there: There, fd: int | None) -> None:
        if there.number is None or fd is None or there.number in self._kept:
            return
        try:
            self._kept[there.number] = os.dup(fd)
        except OSError:
            pass


# --------------------------------------------------------------------------- the check at the use
class Use(Enum):
    """What decision 40's check says at the use."""

    GO = "go on"
    CHANGED = "the file at this path changed since it was allowed"
    NAMES = "this file has more than one name"
    ASK = "nothing permits it"
    REFUSE = "forbidden"


def at_use(*, forbidden: bool, record: There | None, there: There, permitted: bool) -> Use:
    """Decision 40's check at the use.

    `record` is what the session recorded for this action and path (`None`: no record); `there` is what is there now;
    `permitted` says whether Cedar allows the path without a question (a policy, or a yes of the session)."""
    if forbidden:
        return Use.REFUSE
    if record is not None:
        return Use.GO if record.same(there) else Use.CHANGED
    if permitted:
        return Use.GO if there.names <= 1 else Use.NAMES
    return Use.ASK


# --------------------------------------------------------------------------- acting through what is held
class Changed(OSError):
    """An entry no longer names what was decided, at the moment of acting on it: the engine must decide again."""


class Appeared(Changed, FileExistsError):
    """Something appeared at a path that was decided as holding nothing (a create): the engine must decide again. It is
    also a `FileExistsError`, the kernel's own error for it."""


def _appeared(held: Held) -> Appeared:
    return Appeared(errno.EEXIST, f"{held.path}: was nothing when it was decided, something is there now", held.path)


def _raise_error(held: Held) -> None:
    if held.error is not None:
        raise held.error


def _missing(held: Held) -> OSError:
    return FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), held.path)


def open_through(held: Held, flags: int, mode: int = 0o666) -> int:
    """A descriptor for what was decided, opened with the call's `flags`, never by the name.

    - A file was held: it is opened again through its handle. `O_CREAT` has nothing to do for a file that exists; with
      `O_EXCL` the call fails, as the kernel's would.
    - Nothing was there: with `O_CREAT` the last name is created in the held folder with `O_EXCL` added, so only the new
      file the record says can be made; if something appeared there, `FileExistsError`. Without `O_CREAT`,
      `FileNotFoundError`, as the kernel's would."""
    _raise_error(held)
    if held.fd is not None:
        if flags & os.O_CREAT and flags & os.O_EXCL:
            raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), held.path)
        # `/proc/self/fd/N` is itself a link to the held file: `O_NOFOLLOW` would refuse it. The walk is done.
        return os.open(f"/proc/self/fd/{held.fd}", flags & ~(os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW))
    if held.folder is not None and held.last is not None and held.there.nothing:
        if not flags & os.O_CREAT:
            raise _missing(held)
        # `/proc/self/fd/<folder>/<last>` jumps to the held folder itself, as `openat(folder, last)` does; spelled as a
        # path, it also tells an audit hook (the optional monitor) which file is made, which `dir_fd=` would not.
        try:
            return os.open(f"/proc/self/fd/{held.folder}/{held.last}", flags | os.O_EXCL, mode)
        except FileExistsError:
            if flags & os.O_EXCL:
                raise  # the call asked for `O_EXCL` itself: the kernel's own error
            raise _appeared(held) from None
    if held.entry is not None:
        raise ValueError("an entry action's hold is not opened for content")
    raise _missing(held)


def _check_entry(held: Held) -> None:
    """Just before acting on a line of the held folder: it must still name what was decided. Linux has no call that
    acts on exactly one file by its number, so this narrows the gap to the time between this check and the call."""
    if held.folder is None or held.last is None:
        raise ValueError("not an entry action's hold")
    now = look(held)
    if now.number != held.there.number:  # the same folder is held: only the line can have changed
        raise Changed(errno.ESTALE, f"{held.path}: was {held.there}, is now {now}", held.path)


def remove_through(held: Held, *, folder: bool = False) -> None:
    """Delete the held line (`unlink`, or `rmdir` with `folder=True`) in the held folder, after checking it still names
    the file that was decided about. When nothing is there, the call is still made, so that the kernel raises its own
    error (`FileNotFoundError`) and an audit hook sees the attempt, as for the tool's own call."""
    _raise_error(held)
    _check_entry(held)
    if folder:
        os.rmdir(held.last, dir_fd=held.folder)  # type: ignore[arg-type]
    else:
        os.unlink(held.last, dir_fd=held.folder)  # type: ignore[arg-type]


def mkdir_through(held: Held, mode: int = 0o777) -> There:
    """Make the held line a new folder in the held folder (`mkdir` fails by itself if anything is there). Returns what
    is there afterwards, for `Records.engine_made`."""
    _raise_error(held)
    if held.folder is None or held.last is None:
        raise ValueError("not an entry action's hold")
    if not held.there.nothing:
        raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), held.path)
    try:
        os.mkdir(held.last, mode, dir_fd=held.folder)
    except FileExistsError:
        raise _appeared(held) from None
    return _there(os.stat(held.last, dir_fd=held.folder, follow_symlinks=False))


_RENAME_NOREPLACE = 1
_SYS_RENAMEAT2 = 316  # x86_64, for a C library without `renameat2`
_libc = ctypes.CDLL(None, use_errno=True)


def _rename_noreplace(src: Held, dst: Held) -> None:
    """`renameat2(..., RENAME_NOREPLACE)`: fails if anything is at the destination when the kernel looks."""
    arguments = (src.folder, os.fsencode(src.last), dst.folder, os.fsencode(dst.last), _RENAME_NOREPLACE)
    call = getattr(_libc, "renameat2", None)
    result = call(*arguments) if call is not None else _libc.syscall(_SYS_RENAMEAT2, *arguments)
    if result != 0:
        number = ctypes.get_errno()
        if number in (errno.EINVAL, errno.ENOSYS):  # a file system that cannot do it: check, then rename
            _check_entry(dst)
            os.rename(src.last, dst.last, src_dir_fd=src.folder, dst_dir_fd=dst.folder)  # type: ignore[arg-type]
            return
        if number == errno.EEXIST:
            raise _appeared(dst)
        raise OSError(number, os.strerror(number), dst.path)


def rename_through(src: Held, dst: Held) -> There:
    """Rename the held line `src` to the held line `dst`, after checking both still name what was decided. When the
    destination was recorded as nothing, the rename refuses to replace anything that appeared (`RENAME_NOREPLACE`).
    Returns what is at `dst` afterwards (the file that was at `src`), for `Records.engine_made`."""
    _raise_error(src)
    _raise_error(dst)
    _check_entry(src)
    if src.there.nothing:
        raise _missing(src)
    if dst.there.nothing:
        _rename_noreplace(src, dst)
    else:
        _check_entry(dst)
        os.rename(src.last, dst.last, src_dir_fd=src.folder, dst_dir_fd=dst.folder)  # type: ignore[arg-type]
    return src.there


def listdir_through(held: Held) -> list[str]:
    """The names in the held folder (a content action on a folder)."""
    _raise_error(held)
    if held.fd is None:
        raise _missing(held)
    fd = os.open(f"/proc/self/fd/{held.fd}", os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        return os.listdir(fd)
    finally:
        os.close(fd)


def stat_through(held: Held) -> os.stat_result:
    """`stat` of what is held: the file (a content action), or the line itself, not followed (an entry hold)."""
    _raise_error(held)
    if held.fd is not None:
        return os.stat(held.fd)
    if held.entry is not None:
        return os.stat(held.entry)
    raise _missing(held)
