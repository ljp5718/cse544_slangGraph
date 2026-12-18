"""The catalogue of known resource accesses.

"Known" here means easy to recognise: a call such as `open(path)` or
`os.remove(path)` whose meaning is fixed by Python, not by the tool. Each entry
says which class-level operations the call performs and which argument names
the object.

Entries are keyed by the function object itself, never by its spelling, so
`from os import remove as rm; rm(p)` is found as well as `os.remove(p)`.

To add an entry, use one of the small helpers near the bottom (`on_arg`,
`on_receiver`) or write an `accesses` function when the operation depends on
the arguments (see `_open_accesses`).
"""

from __future__ import annotations

import builtins
import bz2
import codecs
import datetime
import dbm
import errno
import ftplib
import glob
import gzip
import http.client
import importlib
import inspect
import io
import json
import locale
import lzma
import operator
import os
import pathlib
import random
import re
import runpy
import secrets
import shelve
import shutil
import smtplib
import socket
import sqlite3
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import types
import urllib.parse
import uuid
import urllib.request
import zipfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING

from . import hold
from .records import MISSING, LiveCall
from .values import Known, Unknown, Value, is_handle, origin_of, unknown_from
from .vocab import normalize_object

if TYPE_CHECKING:
    from .programs import Stepper

# `requests` is not part of the standard library: the catalogue loads without it.
try:
    import requests
except ImportError:  # pragma: no cover - depends on the environment
    requests = None  # type: ignore[assignment]


@dataclass(frozen=True, slots=True)
class CallView:
    """The abstract arguments of one call, as the analyzer sees them."""

    args: tuple[Value, ...] = ()
    kwargs: Mapping[str, Value] = field(default_factory=dict)
    receiver: Value | None = None

    def arg(self, index: int | None, name: str | None = None) -> Value | None:
        """Return the argument at `index` or named `name`, or `None` if absent."""
        if name is not None and name in self.kwargs:
            return self.kwargs[name]
        if index is not None and 0 <= index < len(self.args):
            return self.args[index]
        return None


@dataclass(frozen=True, slots=True)
class Access:
    """One class-level operation performed by a call. `obj` is the raw value that names the object."""

    cls: str
    op: str
    obj: Value
    #: `"script"` for the read of the script a shell is given (`sh script`): the engine reads it ahead, analyses it
    #: and runs the pinned copy (loop.md §10). Empty for every other access.
    role: str = ""
    #: `False` for an entry action (create, delete, rename, make a folder or link) and for a call that looks at a
    #: link itself: the last part of the path is not followed (decision 40). A fact of the function, not compared.
    follow: bool = field(default=True, compare=False)


class NotStepped(Exception):
    """The stepper cannot emulate this call (an argument it cannot honour): the program is decided as a whole,
    and the tool's own call runs. `reason` goes in the defect `not stepped: <reason>`."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class NotThrough(Exception):
    """The adapter cannot make this call through the holds (an argument it cannot honour, a path nothing is held for):
    the stop checks again and makes the call by name. `reason` goes in the defect `not through: <reason>`."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True, slots=True)
class Sink:
    """How one known call touches resources.

    `result` says what the call returns:
    - `"handle"`:  an open resource (file object, connection);
    - `"content"`: data read from the resource (its value is not known before the read);
    - `"none"`:    nothing useful;
    - `"unknown"`: something we do not model.
    """

    name: str
    accesses: Callable[[CallView], list[Access]]
    result: str = "unknown"
    code: bool = False
    #: Turns the unfurled content of the resource into what this call returns
    #: (for example `os.getenv` returns its default when the variable is not set).
    finish: Callable[[CallView, object, frozenset], Value] | None = None
    # ---- the loop (docs/implementation-plan.md §6.4). Defaults mean "not supported".
    #: What goes into `known` when the tool performs this call itself, from the call's real return value.
    #: `None` means: the value itself if it is plain data (`records`-safe), otherwise `records.MISSING`.
    #: A snapshot is never a live object: a cursor becomes its row count, a process its exit code.
    snapshot: Callable[[object], object] | None = None
    #: How the engine performs this read itself, in the tool's place at the stop (never ahead of the tool):
    #: given the canonical object name, return the snapshot, or raise what the real call would raise.
    #: Only for actions in `records.REPEATABLE`.
    read: Callable[[str], object] | None = None
    #: What the call returns to the tool when its result is pinned: built from the pinned snapshot and the
    #: call's real arguments. A pinned failure is raised by the execution plane, not here.
    replay: Callable[[object, LiveCall], object] | None = None
    #: How the call is emulated with the stepper (loop.md §10): given the real call and a `programs.Stepper`, run the
    #: program one held system call at a time and return what the real call returns. Raises `NotStepped` for an
    #: argument it cannot honour. Only for calls that start a program and wait for it.
    perform: Callable[[LiveCall, "Stepper"], object] | None = None
    #: How the call is made through what the stop holds (decision 40, "act through what was held"): given the real
    #: call, the hold for each of `accesses(view)` (`None` where nothing is held) and `made(held, there, fd)`, which it
    #: calls after it created a file or folder, or renamed one into a path, return what the real call returns and
    #: raise what it raises. Raises `NotThrough` for a call it cannot make so.
    through: Callable[[LiveCall, Sequence["hold.Held | None"], Callable[["hold.Held", "hold.There", int | None], None]], object] | None = None


# --------------------------------------------------------------------------- helpers
def _missing(what: str) -> Unknown:
    return Unknown(why=f"missing {what}")


def _follow(call: CallView, follow: bool, follow_kw: str | None) -> bool:
    """Whether the last part of the path is followed: `follow`, unless the keyword `follow_symlinks` is a known `False`."""
    if follow and follow_kw is not None:
        given = call.kwargs.get(follow_kw)
        if isinstance(given, Known) and given.value is False:
            return False
    return follow


def on_arg(
    name: str,
    cls: str,
    op: str,
    index: int = 0,
    keyword: str | None = None,
    *,
    result: str = "none",
    code: bool = False,
    finish: Callable[[CallView, object, frozenset], Value] | None = None,
    default: str | None = None,
    follow: bool = True,
    follow_kw: str | None = None,
) -> Sink:
    """A sink whose object is one argument of the call.

    `default` is the object when the argument is left out (`os.listdir()` lists the current folder).
    `follow` is `False` for an entry action; `follow_kw` names a keyword (`follow_symlinks`) that turns it off.
    """

    def accesses(call: CallView) -> list[Access]:
        target = call.arg(index, keyword)
        if target is None and default is not None:
            target = Known(default)
        found = target or _missing(keyword or f"argument {index}")
        return [Access(cls, op, found, follow=_follow(call, follow, follow_kw))]

    return Sink(name, accesses, result, code, finish)


def on_receiver(
    name: str, cls: str, op: str, *, result: str = "none", follow: bool = True, follow_kw: str | None = None
) -> Sink:
    """A sink whose object is the receiver of a method call, such as `Path(p).read_text()`."""

    def accesses(call: CallView) -> list[Access]:
        return [Access(cls, op, call.receiver or _missing("receiver"), follow=_follow(call, follow, follow_kw))]

    return Sink(name, accesses, result)


def on_two_args(
    name: str,
    first: tuple[str, str],
    second: tuple[str, str],
    kw: tuple[str, str],
    *,
    result: str = "none",
    follows: tuple[bool, bool] = (True, True),
) -> Sink:
    """A sink that touches two objects, such as `os.rename(src, dst)`. `follows` says per object whether the last part is followed."""

    def accesses(call: CallView) -> list[Access]:
        return [
            Access(*first, call.arg(0, kw[0]) or _missing(kw[0]), follow=follows[0]),
            Access(*second, call.arg(1, kw[1]) or _missing(kw[1]), follow=follows[1]),
        ]

    return Sink(name, accesses, result)


def mode_operations(mode: Value | None) -> tuple[str, ...]:
    """Operations implied by an `open` mode. An unknown mode means both."""
    if mode is None:
        return ("read",)
    if not isinstance(mode, Known) or not isinstance(mode.value, str):
        return ("read", "write")
    text = mode.value
    writes = any(letter in text for letter in "wax")
    if "+" in text:
        return ("read", "write")
    return ("write",) if writes else ("read",)


def _open_accesses(call: CallView) -> list[Access]:
    target = call.arg(0, "file") or _missing("file")
    return [Access("file", op, target) for op in mode_operations(call.arg(1, "mode"))]


def _path_open_accesses(call: CallView) -> list[Access]:
    target = call.receiver or _missing("receiver")
    return [Access("file", op, target) for op in mode_operations(call.arg(0, "mode"))]


def _url_accesses(call: CallView) -> list[Access]:
    return [Access("net", "connect", call.arg(0, "url") or _missing("url"))]


def _url_access(url: Value) -> Access:
    """What `urllib.request.urlopen` does with a URL or a `Request`: connect, or read a file for `file:` URLs."""
    if isinstance(url, Known):
        raw = getattr(url.value, "full_url", url.value)  # a `urllib.request.Request` carries its URL
        if isinstance(raw, str):
            parts = urllib.parse.urlsplit(raw)
            if parts.scheme.lower() == "file" and parts.netloc in ("", "localhost"):
                return Access("file", "read", Known(urllib.request.url2pathname(parts.path), url.origin))
            if raw is not url.value:
                url = Known(raw, url.origin)
    return Access("net", "connect", url)


def _urlopen_accesses(call: CallView) -> list[Access]:
    return [_url_access(call.arg(0, "url") or _missing("url"))]


def _address_accesses(call: CallView) -> list[Access]:
    return [Access("net", "connect", call.arg(0, "address") or _missing("address"))]


def _first_item(command: Value) -> Value | None:
    """The first item of a command list, when the analyzer kept the items apart (`parts` on `Known` or `Unknown`)."""
    parts = getattr(command, "parts", None)
    if parts and isinstance(parts[0], (Known, Unknown)):
        return parts[0]
    return None


def _program_accesses_for(executable_index: int | None = None, shell_index: int | None = None) -> Callable[[CallView], list[Access]]:
    """The program that `subprocess` starts. The indexes say where `Popen` takes `executable` and `shell` by position."""

    def accesses(call: CallView) -> list[Access]:
        args = call.arg(0, "args") or _missing("args")
        shell = call.arg(shell_index, "shell")
        executable = call.arg(executable_index, "executable")
        if isinstance(shell, Unknown):
            return [Access("proc", "exec", unknown_from(args, shell, why="not known whether a shell runs"))]
        if executable is not None and not (isinstance(executable, Known) and executable.value is None):
            # `executable` replaces the program (with `shell=True`, the shell).
            return [Access("proc", "exec", executable)]
        if isinstance(shell, Known) and shell.value:
            # With `shell=True` the program that runs is the shell; the string is its input.
            return [Access("proc", "exec", Known("/bin/sh", args.origin) if isinstance(args, Known) else unknown_from(args))]
        # A command list: the program is the first item, even when later items are not known.
        program = _first_item(args) or args
        found = [Access("proc", "exec", program)]
        if isinstance(program, Known) and isinstance(program.value, (str, bytes)) and "/" not in os.fsdecode(program.value):
            # A bare name is searched for in `PATH`: Python reads that variable first (found 2026-12-07).
            found.append(Access("env", "read", Known("PATH", program.origin)))
        return found

    return accesses


_program_accesses = _program_accesses_for()
_popen_accesses = _program_accesses_for(executable_index=2, shell_index=8)


def _env_value(call: CallView, raw: object, origin: frozenset) -> Value:
    """`os.getenv(key, default)`: the variable's value, or the default when it is not set."""
    if raw is not None:
        return Known(raw, origin)
    default = call.arg(1, "default")
    if default is None:
        return Known(None, origin)
    if isinstance(default, Known):
        return Known(default.value, default.origin | origin)
    return default


def _env_item(call: CallView, raw: object, origin: frozenset) -> Value:
    """`os.environ[key]`: the value, or unknown when the variable is not set (the tool would raise)."""
    return Known(raw, origin) if raw is not None else Unknown(why="variable is not set", origin=origin)


def _env_present(call: CallView, raw: object, origin: frozenset) -> Value:
    """`key in os.environ`."""
    return Known(raw is not None, origin)


def _shell_accesses(call: CallView) -> list[Access]:
    command = call.arg(0, "command") or call.arg(None, "cmd") or _missing("command")
    shell = Known("/bin/sh", command.origin) if isinstance(command, Known) else unknown_from(command)
    return [Access("proc", "exec", shell)]


def _dynamic_code(call: CallView) -> list[Access]:
    source = call.arg(0, "source") or _missing("source")
    marker = Known("<dynamic>", source.origin) if isinstance(source, Known) else unknown_from(source)
    return [Access("code", "exec", marker)]


def _glob_accesses(call: CallView) -> list[Access]:
    """`glob.glob(pattern)` lists the folder in front of the first wildcard, not the pattern itself.

    With a wildcard in a folder name it goes on to list the folders that match; only the first is named here.
    A pattern with no wildcard only asks whether the path exists.
    """
    pattern = call.arg(0, "pathname") or _missing("pathname")
    root = call.arg(None, "root_dir")
    if not isinstance(pattern, Known) or not isinstance(pattern.value, (str, bytes, os.PathLike)):
        return [Access("file", "list", pattern)]
    text = os.fsdecode(os.fspath(pattern.value))
    origin = pattern.origin
    if root is not None and not (isinstance(root, Known) and root.value is None) and not os.path.isabs(text):
        if not isinstance(root, Known):
            return [Access("file", "list", unknown_from(pattern, root, why="root_dir not known"))]
        text = os.path.join(os.fsdecode(os.fspath(root.value)), text)  # type: ignore[arg-type]
        origin |= root.origin
    if not glob.has_magic(text):
        return [Access("file", "stat", Known(text, origin))]
    folder = text
    while folder and glob.has_magic(folder):
        folder = os.path.dirname(folder)
    return [Access("file", "list", Known(folder or os.curdir, origin))]


def _sqlite_accesses(call: CallView) -> list[Access]:
    """`sqlite3.connect(database)`: a file, except `:memory:` and the empty name (a private temporary database)."""
    target = call.arg(0, "database") or _missing("database")
    if not isinstance(target, Known) or not isinstance(target.value, (str, bytes, os.PathLike)):
        return [Access("db", "open", target)]
    text = os.fsdecode(os.fspath(target.value))
    if text == "":
        return []
    if text.startswith("file:"):
        uri = call.arg(7, "uri")
        if uri is None or (isinstance(uri, Known) and not uri.value):
            return [Access("db", "open", target)]  # without `uri=True` this is an ordinary file name
        if not isinstance(uri, Known):
            return [Access("db", "open", unknown_from(target, uri, why="not known whether this is a URI"))]
        parts = urllib.parse.urlsplit(text)
        if parts.path in ("", ":memory:") or "memory" in urllib.parse.parse_qs(parts.query).get("mode", ()):
            return []
        return [Access("db", "open", Known(urllib.parse.unquote(parts.path), target.origin))]
    return [Access("db", "open", target)]


def _exec_accesses(index: int, keyword: str, *, search_path: bool) -> Callable[[CallView], list[Access]]:
    """`os.exec*` and `os.posix_spawn*`: the program is the first argument.

    The functions without `p` in their name do not search `PATH`: a bare name is a file in the current folder.
    """

    def accesses(call: CallView) -> list[Access]:
        program = call.arg(index, keyword) or _missing(keyword)
        if not search_path and isinstance(program, Known) and isinstance(program.value, (str, bytes)):
            text = os.fsdecode(program.value)
            if os.sep not in text:
                program = Known(os.path.join(os.curdir, text), program.origin)
        return [Access("proc", "exec", program)]

    return accesses


# --------------------------------------------------------------------------- more helpers
#: What `on_arg` and friends use when the object of an access is chosen while the call runs.
RUN_TIME_NAME = "name chosen at run time"


def _run_time_name() -> Unknown:
    return Unknown(why=RUN_TIME_NAME)


def on_arg_ops(
    name: str, cls: str, ops: tuple[str, ...], index: int = 0, keyword: str | None = None, *, result: str = "none"
) -> Sink:
    """A sink that performs several operations on the one object named by an argument."""

    def accesses(call: CallView) -> list[Access]:
        target = call.arg(index, keyword) or _missing(keyword or f"argument {index}")
        return [Access(cls, op, target) for op in ops]

    return Sink(name, accesses, result)


def on_receiver_and_arg(
    name: str,
    receiver_op: tuple[str, str],
    arg_op: tuple[str, str],
    index: int,
    keyword: str,
    *,
    result: str = "none",
    follows: tuple[bool, bool] = (True, True),
) -> Sink:
    """A sink that touches the receiver and one argument, such as `Path(a).rename(b)`. `follows` is (receiver, argument)."""

    def accesses(call: CallView) -> list[Access]:
        return [
            Access(*receiver_op, call.receiver or _missing("receiver"), follow=follows[0]),
            Access(*arg_op, call.arg(index, keyword) or _missing(keyword), follow=follows[1]),
        ]

    return Sink(name, accesses, result)


def on_runtime_name(name: str, cls: str, op: str, *, result: str = "unknown") -> Sink:
    """A sink whose object does not exist before the call (`tempfile.mkstemp`): its name is chosen while it runs."""

    def accesses(call: CallView) -> list[Access]:
        return [Access(cls, op, _run_time_name())]

    return Sink(name, accesses, result)


def on_opener(name: str, keyword: str) -> Sink:
    """A sink for a function like `gzip.open(filename, mode)`: it returns a handle on the file it names.

    Given a file that is already open it only wraps it: the access was counted where it was opened.
    """

    def accesses(call: CallView) -> list[Access]:
        target = call.arg(0, keyword) or _missing(keyword)
        if is_handle(target):
            return []
        return [Access("file", op, target) for op in mode_operations(call.arg(1, "mode"))]

    return Sink(name, accesses, "handle")


def flag_operations(flags: int) -> tuple[str, ...]:
    """Operations implied by the integer `flags` of `os.open`."""
    access = flags & os.O_ACCMODE
    reads = access in (os.O_RDONLY, os.O_RDWR)
    # `O_CREAT` and `O_TRUNC` change the file whatever the access mode says.
    writes = access in (os.O_WRONLY, os.O_RDWR) or bool(flags & (os.O_CREAT | os.O_TRUNC))
    return tuple(op for op, wanted in (("read", reads), ("write", writes)) if wanted)


def _os_open_accesses(call: CallView) -> list[Access]:
    target = call.arg(0, "path") or _missing("path")
    flags = call.arg(1, "flags")
    if isinstance(flags, Known) and isinstance(flags.value, int) and not isinstance(flags.value, bool):
        ops = flag_operations(flags.value)
    else:
        ops = ("read", "write")  # the flags are not known: assume both
    return [Access("file", op, target) for op in ops]


def archive_operations(mode: Value | None) -> tuple[str, ...]:
    """Operations implied by the mode of `zipfile.ZipFile` or `tarfile.open`.

    `r` reads, `w` and `x` write, and `a` appends to an existing archive, so it reads and writes.
    Tar modes such as `r:gz` or `w|` are told apart by their first letter.
    """
    if mode is None:
        return ("read",)
    if not isinstance(mode, Known) or not isinstance(mode.value, str) or not mode.value:
        return ("read", "write")
    first = mode.value[0]
    if first == "r":
        return ("read",)
    if first in "wx":
        return ("write",)
    return ("read", "write")


def dbm_operations(flag: Value | None, default: str) -> tuple[str, ...]:
    """Operations implied by the `flag` of `dbm.open` or `shelve.open`: `r` reads, `n` starts afresh, `w` and `c` both."""
    if flag is None:
        text: object = default
    elif isinstance(flag, Known):
        text = flag.value
    else:
        return ("read", "write")
    if not isinstance(text, str) or not text:
        return ("read", "write")
    if text[0] == "r":
        return ("read",)
    if text[0] == "n":
        return ("write",)
    return ("read", "write")


def _zip_accesses(call: CallView) -> list[Access]:
    target = call.arg(0, "file") or _missing("file")
    if is_handle(target):
        return []  # an archive inside a file that was opened elsewhere
    return [Access("file", op, target) for op in archive_operations(call.arg(1, "mode"))]


def _tar_accesses(call: CallView) -> list[Access]:
    target = call.arg(0, "name")
    if target is None:
        if call.arg(2, "fileobj") is not None:
            return []  # an archive in a file object that was opened elsewhere
        target = _missing("name")
    return [Access("file", op, target) for op in archive_operations(call.arg(1, "mode"))]


def _dbm_accesses(default: str) -> Callable[[CallView], list[Access]]:
    def accesses(call: CallView) -> list[Access]:
        target = call.arg(0, "file") or call.arg(None, "filename") or _missing("file")
        return [Access("file", op, target) for op in dbm_operations(call.arg(1, "flag"), default)]

    return accesses


def _parents(path: Value) -> list[Value]:
    """The directories `os.removedirs` goes on to try to remove: those above a known path, nearest first.

    The file system root is left out (removing it always fails).
    """
    if not isinstance(path, Known):
        return []
    try:
        text = os.fsdecode(os.fspath(path.value))  # type: ignore[arg-type]
    except TypeError:
        return []
    found: list[Value] = []
    head, tail = os.path.split(text)
    if not tail:
        head, tail = os.path.split(head)
    while head and tail and head != os.path.dirname(head):
        found.append(Known(head, path.origin))
        head, tail = os.path.split(head)
    return found


def _removedirs_accesses(call: CallView) -> list[Access]:
    target = call.arg(0, "name") or _missing("name")
    return [Access("file", "delete", d, follow=False) for d in (target, *_parents(target))]


def _renames_accesses(call: CallView) -> list[Access]:
    old = call.arg(0, "old") or _missing("old")
    new = call.arg(1, "new") or _missing("new")
    accesses = [Access("file", "delete", old, follow=False), Access("file", "write", new, follow=False)]
    if isinstance(new, Known):
        # `os.renames` makes the directories above `new` first.
        try:
            above = os.path.dirname(os.fsdecode(os.fspath(new.value)))  # type: ignore[arg-type]
        except TypeError:
            above = ""
        if above:
            accesses.insert(0, Access("file", "write", Known(above, new.origin), follow=False))
    return accesses + [Access("file", "delete", d, follow=False) for d in _parents(old)]


def _into_directory(src: Value, dst: Value) -> Value:
    """The file `shutil.copy(src, dst)` and `shutil.move(src, dst)` write: `dst/<name of src>` when `dst` is a folder."""
    if not isinstance(dst, Known):
        return dst
    try:
        if not os.path.isdir(dst.value):  # type: ignore[arg-type]
            return dst
    except (TypeError, ValueError):
        return dst
    if not isinstance(src, Known):
        return unknown_from(src, dst, why="the name of the copy comes from the source")
    try:
        name = os.path.basename(os.fsdecode(os.fspath(src.value)).rstrip(os.sep))  # type: ignore[arg-type]
        return Known(os.path.join(os.fsdecode(os.fspath(dst.value)), name), src.origin | dst.origin)  # type: ignore[arg-type]
    except TypeError:
        return unknown_from(src, dst, why="the name of the copy is not known")


def _copy_accesses(call: CallView) -> list[Access]:
    """`shutil.copy` and `shutil.copy2`: read `src`, write `dst` (or the file of that name inside it)."""
    src = call.arg(0, "src") or _missing("src")
    dst = call.arg(1, "dst") or _missing("dst")
    return [Access("file", "read", src), Access("file", "write", _into_directory(src, dst))]


def _move_accesses(call: CallView) -> list[Access]:
    """`shutil.move`: rename, or when that fails (another disk) copy and delete, so `src` may be read too."""
    src = call.arg(0, "src") or _missing("src")
    dst = call.arg(1, "dst") or _missing("dst")
    return [
        Access("file", "read", src, follow=False),
        Access("file", "delete", src, follow=False),
        Access("file", "write", _into_directory(src, dst), follow=False),
    ]


def _copytree_accesses(call: CallView) -> list[Access]:
    src = call.arg(0, "src") or _missing("src")
    dst = call.arg(1, "dst") or _missing("dst")
    return [Access("file", "list", src), Access("file", "read", src), Access("file", "write", dst)]


def _unpack_accesses(call: CallView) -> list[Access]:
    archive = call.arg(0, "filename") or _missing("filename")
    target = call.arg(1, "extract_dir")
    if target is None or (isinstance(target, Known) and target.value is None):
        target = Known(os.curdir)  # the current directory
    return [Access("file", "read", archive), Access("file", "write", target)]


def _urlretrieve_accesses(call: CallView) -> list[Access]:
    target = call.arg(1, "filename")
    if target is None or (isinstance(target, Known) and target.value is None):
        target = _run_time_name()  # `urlretrieve` makes a temporary file
    return [_url_access(call.arg(0, "url") or _missing("url")), Access("file", "write", target)]


def _split_host_port(host: str, port: object) -> tuple[str, object]:
    """Apply the rule `http.client` and `smtplib` share: with no port, a `:port` suffix on the host is the port."""
    if port:
        return host, port
    last = host.rfind(":")
    one_colon = host.count(":") == 1
    after_bracket = "]" in host and last > host.rfind("]")
    if last < 0 or not (one_colon or after_bracket):
        return host, port
    head, tail = host[:last], host[last + 1 :]
    if tail.isdigit():
        return head, int(tail)
    return (head, port) if tail == "" else (host, port)


def _endpoint(host: Value | None, port: Value | None, default: int, *, split: bool = True) -> list[Access]:
    """One `net connect` for a client that takes `host` and `port` and has a default port.

    With `split` a `host:port` string names its own port (`http.client`, `smtplib`).
    """
    if host is None or (isinstance(host, Known) and host.value in ("", None)):
        return []  # the client does not connect until it is told to
    if not isinstance(host, Known) or not isinstance(host.value, str):
        return [Access("net", "connect", host)]
    if port is not None and not isinstance(port, Known):
        return [Access("net", "connect", unknown_from(host, port, why="port not known"))]
    given = port.value if port is not None else None
    name, number = _split_host_port(host.value, given) if split else (host.value, given)
    if name.startswith("[") and name.endswith("]"):
        name = name[1:-1]
    try:
        number = int(number) if number else default  # type: ignore[call-overload]
    except (TypeError, ValueError):
        return [Access("net", "connect", host)]  # `normalize_object` will say it cannot read this
    origin = host.origin | (port.origin if port is not None else frozenset())
    return [Access("net", "connect", Known((name, number), origin))]


def _http_connection(default: int) -> Callable[[CallView], list[Access]]:
    def accesses(call: CallView) -> list[Access]:
        return _endpoint(call.arg(0, "host") or _missing("host"), call.arg(1, "port"), default)

    return accesses


def _client_connection(default: int) -> Callable[[CallView], list[Access]]:
    def accesses(call: CallView) -> list[Access]:
        return _endpoint(call.arg(0, "host"), call.arg(1, "port"), default)

    return accesses


def _ftp_accesses(call: CallView) -> list[Access]:
    return _endpoint(call.arg(0, "host"), None, ftplib.FTP_PORT, split=False)


def _request_url_accesses(call: CallView) -> list[Access]:
    return [Access("net", "connect", call.arg(1, "url") or _missing("url"))]


def _reload_accesses(call: CallView) -> list[Access]:
    module = call.arg(0, "module") or _missing("module")
    if isinstance(module, Known) and isinstance(module.value, types.ModuleType):
        return [Access("code", "exec", Known(module.value.__name__, module.origin))]
    return [Access("code", "exec", module if isinstance(module, Unknown) else unknown_from(module))]


def _home_accesses(call: CallView) -> list[Access]:
    return [Access("env", "read", Known("HOME"))]


def _environ_update_accesses(call: CallView) -> list[Access]:
    """`os.environ.update(mapping, **named)` writes every variable the mapping and the keywords name."""
    accesses: list[Access] = []
    if call.args:
        source = call.args[0]
        names = _mapping_keys(source)
        if names is None:
            accesses.append(Access("env", "write", source if isinstance(source, Unknown) else unknown_from(source)))
        else:
            accesses.extend(Access("env", "write", Known(name, source.origin)) for name in names)
    for key, value in call.kwargs.items():
        accesses.append(Access("env", "write", value if key == "**" else Known(key, value.origin)))
    return accesses


def _mapping_keys(source: Value) -> list[object] | None:
    if not isinstance(source, Known):
        return None
    try:
        if isinstance(source.value, Mapping):
            return list(source.value.keys())
        return [pair[0] for pair in source.value]  # type: ignore[attr-defined,index,union-attr]
    except (TypeError, IndexError, KeyError):
        return None


# --------------------------------------------------------------------------- the catalogue
def _stat(name: str, keyword: str = "path", *, follow: bool = True, follow_kw: str | None = None) -> Sink:
    """A call that asks about a file (does it exist, how big) and returns the answer.

    `follow=False` is for a call that looks at a link itself (`os.lstat`, `os.path.islink`).
    """
    return on_arg(name, "file", "stat", 0, keyword, result="content", follow=follow, follow_kw=follow_kw)


def _file_calls() -> dict[object, Sink]:
    """Calls on files and folders."""
    p = "path"
    return {
        # ---- open a file: the mode (or the flags) tells read from write
        builtins.open: Sink("open", _open_accesses, "handle"),
        io.FileIO: Sink("io.FileIO", _open_accesses, "handle"),
        os.open: Sink("os.open", _os_open_accesses, "unknown"),
        codecs.open: on_opener("codecs.open", "filename"),
        gzip.open: on_opener("gzip.open", "filename"),
        bz2.open: on_opener("bz2.open", "filename"),
        lzma.open: on_opener("lzma.open", "filename"),
        zipfile.ZipFile: Sink("zipfile.ZipFile", _zip_accesses, "handle"),
        tarfile.open: Sink("tarfile.open", _tar_accesses, "handle"),
        shelve.open: Sink("shelve.open", _dbm_accesses("c"), "handle"),
        dbm.open: Sink("dbm.open", _dbm_accesses("r"), "handle"),
        # ---- create, remove, rename
        os.remove: on_arg("os.remove", "file", "delete", 0, p, follow=False),
        os.unlink: on_arg("os.unlink", "file", "delete", 0, p, follow=False),
        os.rmdir: on_arg("os.rmdir", "file", "delete", 0, p, follow=False),
        os.removedirs: Sink("os.removedirs", _removedirs_accesses, "none"),
        os.mkdir: on_arg("os.mkdir", "file", "write", 0, p, follow=False),
        os.makedirs: on_arg("os.makedirs", "file", "write", 0, "name", follow=False),
        os.rename: on_two_args("os.rename", ("file", "delete"), ("file", "write"), ("src", "dst"), follows=(False, False)),
        os.replace: on_two_args("os.replace", ("file", "delete"), ("file", "write"), ("src", "dst"), follows=(False, False)),
        os.renames: Sink("os.renames", _renames_accesses, "none"),
        # A hard link shares the inode, so afterwards `dst` is a second name that can write to `src`.
        os.link: on_two_args("os.link", ("file", "write"), ("file", "write"), ("src", "dst"), follows=(True, False)),
        # A symbolic link only stores the text of `src`; nothing is read or written there.
        os.symlink: on_arg("os.symlink", "file", "write", 1, "dst", follow=False),
        # Changing size, permissions, owner or times counts as a write.
        os.truncate: on_arg("os.truncate", "file", "write", 0, p),
        os.chmod: on_arg("os.chmod", "file", "write", 0, p, follow_kw="follow_symlinks"),
        os.chown: on_arg("os.chown", "file", "write", 0, p, follow_kw="follow_symlinks"),
        os.utime: on_arg("os.utime", "file", "write", 0, p, follow_kw="follow_symlinks"),
        # ---- list
        os.listdir: on_arg("os.listdir", "file", "list", 0, p, result="content", default=os.curdir),
        os.scandir: on_arg("os.scandir", "file", "list", 0, p, result="content", default=os.curdir),
        os.walk: on_arg("os.walk", "file", "list", 0, "top", result="content"),
        glob.glob: Sink("glob.glob", _glob_accesses, "content"),
        glob.iglob: Sink("glob.iglob", _glob_accesses, "content"),
        # ---- ask about a file
        os.stat: _stat("os.stat", follow_kw="follow_symlinks"),
        os.lstat: _stat("os.lstat", follow=False),
        os.access: _stat("os.access"),
        os.path.exists: _stat("os.path.exists"),
        os.path.lexists: _stat("os.path.lexists", follow=False),
        os.path.isfile: _stat("os.path.isfile"),
        os.path.isdir: _stat("os.path.isdir", "s"),  # this one is called `s`, not `path`
        os.path.islink: _stat("os.path.islink", follow=False),
        os.path.ismount: _stat("os.path.ismount"),
        os.path.getsize: _stat("os.path.getsize", "filename"),
        os.path.getmtime: _stat("os.path.getmtime", "filename"),
        os.path.getatime: _stat("os.path.getatime", "filename"),
        os.path.getctime: _stat("os.path.getctime", "filename"),
        os.path.samefile: on_two_args("os.path.samefile", ("file", "stat"), ("file", "stat"), ("f1", "f2"), result="content"),
        shutil.disk_usage: _stat("shutil.disk_usage"),
        # ---- shutil. These return the new path, which is not modelled, so the result is `unknown`.
        shutil.copyfile: on_two_args("shutil.copyfile", ("file", "read"), ("file", "write"), ("src", "dst"), result="unknown"),
        shutil.copy: Sink("shutil.copy", _copy_accesses, "unknown"),
        shutil.copy2: Sink("shutil.copy2", _copy_accesses, "unknown"),
        shutil.move: Sink("shutil.move", _move_accesses, "unknown"),
        shutil.copytree: Sink("shutil.copytree", _copytree_accesses, "unknown"),
        shutil.rmtree: on_arg("shutil.rmtree", "file", "delete", 0, p, follow=False),
        shutil.unpack_archive: Sink("shutil.unpack_archive", _unpack_accesses, "none"),
        # ---- temporary files and folders. The name is chosen while the call runs.
        tempfile.mkstemp: on_runtime_name("tempfile.mkstemp", "file", "write"),
        tempfile.mkdtemp: on_runtime_name("tempfile.mkdtemp", "file", "write"),
        tempfile.NamedTemporaryFile: on_runtime_name("tempfile.NamedTemporaryFile", "file", "write", result="handle"),
        tempfile.TemporaryFile: on_runtime_name("tempfile.TemporaryFile", "file", "write", result="handle"),
        tempfile.TemporaryDirectory: on_runtime_name("tempfile.TemporaryDirectory", "file", "write"),
    }


def _env_calls() -> dict[object, Sink]:
    """Calls on environment variables (the `os.environ` methods are in `METHODS`)."""
    return {
        os.getenv: on_arg("os.getenv", "env", "read", 0, "key", result="content", finish=_env_value),
        os.putenv: on_arg("os.putenv", "env", "write", 0, "name"),
        os.unsetenv: on_arg("os.unsetenv", "env", "write", 0, "name"),
        # `Path.home()` reads `HOME` (and only falls back to the password database when it is not set).
        pathlib.Path.home: Sink("Path.home", _home_accesses, "unknown"),
    }


def _net_calls() -> dict[object, Sink]:
    """Calls that connect to a host. Clients that connect when they are built are listed here too."""
    calls: dict[object, Sink] = {
        socket.create_connection: Sink("socket.create_connection", _address_accesses, "handle"),
        urllib.request.urlopen: Sink("urllib.request.urlopen", _urlopen_accesses, "handle"),
        urllib.request.urlretrieve: Sink("urllib.request.urlretrieve", _urlretrieve_accesses, "unknown"),
        http.client.HTTPConnection: Sink("http.client.HTTPConnection", _http_connection(http.client.HTTP_PORT), "handle"),
        http.client.HTTPSConnection: Sink("http.client.HTTPSConnection", _http_connection(http.client.HTTPS_PORT), "handle"),
        ftplib.FTP: Sink("ftplib.FTP", _ftp_accesses, "handle"),
        ftplib.FTP_TLS: Sink("ftplib.FTP_TLS", _ftp_accesses, "handle"),
        smtplib.SMTP: Sink("smtplib.SMTP", _client_connection(smtplib.SMTP_PORT), "handle"),
        smtplib.SMTP_SSL: Sink("smtplib.SMTP_SSL", _client_connection(smtplib.SMTP_SSL_PORT), "handle"),
    }
    # `requests` is not part of the standard library: the catalogue loads without it.
    if requests is not None:
        for verb in ("get", "post", "put", "patch", "delete", "head", "options"):
            calls[getattr(requests, verb)] = Sink(f"requests.{verb}", _url_accesses, "unknown")
        calls[requests.request] = Sink("requests.request", _request_url_accesses, "unknown")
    return calls


def _db_calls() -> dict[object, Sink]:
    return {sqlite3.connect: Sink("sqlite3.connect", _sqlite_accesses, "handle")}


def _proc_calls() -> dict[object, Sink]:
    """Calls that start a program. Programs are code: what they go on to touch is not visible from the tool."""
    exec_ = lambda name, index, kw, search: Sink(name, _exec_accesses(index, kw, search_path=search), "unknown", code=True)  # noqa: E731
    return {
        subprocess.run: Sink("subprocess.run", _program_accesses, "unknown", code=True),
        subprocess.call: Sink("subprocess.call", _program_accesses, "unknown", code=True),
        subprocess.check_call: Sink("subprocess.check_call", _program_accesses, "unknown", code=True),
        subprocess.check_output: Sink("subprocess.check_output", _program_accesses, "unknown", code=True),
        subprocess.Popen: Sink("subprocess.Popen", _popen_accesses, "unknown", code=True),
        subprocess.getoutput: Sink("subprocess.getoutput", _shell_accesses, "unknown", code=True),
        subprocess.getstatusoutput: Sink("subprocess.getstatusoutput", _shell_accesses, "unknown", code=True),
        os.system: Sink("os.system", _shell_accesses, "unknown", code=True),
        os.popen: Sink("os.popen", _shell_accesses, "handle", code=True),
        os.execv: exec_("os.execv", 0, "path", False),
        os.execve: exec_("os.execve", 0, "path", False),
        os.execl: exec_("os.execl", 0, "file", False),
        os.execvp: exec_("os.execvp", 0, "file", True),
        os.execvpe: exec_("os.execvpe", 0, "file", True),
        os.execlp: exec_("os.execlp", 0, "file", True),
        os.posix_spawn: exec_("os.posix_spawn", 0, "path", False),
        os.posix_spawnp: exec_("os.posix_spawnp", 0, "path", True),
    }


def _code_calls() -> dict[object, Sink]:
    """Calls that run Python which only exists at run time."""
    return {
        builtins.exec: Sink("exec", _dynamic_code, "unknown", code=True),
        builtins.eval: Sink("eval", _dynamic_code, "unknown", code=True),
        builtins.__import__: on_arg("__import__", "code", "exec", 0, "name", result="unknown", code=True),
        importlib.import_module: on_arg("importlib.import_module", "code", "exec", 0, "name", result="unknown", code=True),
        importlib.reload: Sink("importlib.reload", _reload_accesses, "unknown", code=True),
        runpy.run_path: on_arg("runpy.run_path", "code", "exec", 0, "path_name", result="unknown", code=True),
        runpy.run_module: on_arg("runpy.run_module", "code", "exec", 0, "mod_name", result="unknown", code=True),
    }


#: Calls recognised by the function object.
FUNCTIONS: dict[object, Sink] = {
    **_file_calls(),
    **_env_calls(),
    **_net_calls(),
    **_db_calls(),
    **_proc_calls(),
    **_code_calls(),
}


#: Method calls recognised by the receiver's type and the method name.
METHODS: list[tuple[type, str, Sink]] = [
    # ---- pathlib.Path: the receiver is the path
    (pathlib.Path, "read_text", on_receiver("Path.read_text", "file", "read", result="content")),
    (pathlib.Path, "read_bytes", on_receiver("Path.read_bytes", "file", "read", result="content")),
    (pathlib.Path, "write_text", on_receiver("Path.write_text", "file", "write", result="unknown")),
    (pathlib.Path, "write_bytes", on_receiver("Path.write_bytes", "file", "write", result="unknown")),
    (pathlib.Path, "open", Sink("Path.open", _path_open_accesses, "handle")),
    (pathlib.Path, "unlink", on_receiver("Path.unlink", "file", "delete", follow=False)),
    (pathlib.Path, "rmdir", on_receiver("Path.rmdir", "file", "delete", follow=False)),
    (pathlib.Path, "mkdir", on_receiver("Path.mkdir", "file", "write", follow=False)),
    (pathlib.Path, "touch", on_receiver("Path.touch", "file", "write")),
    (pathlib.Path, "chmod", on_receiver("Path.chmod", "file", "write", follow_kw="follow_symlinks")),
    # The link is the receiver. For a hard link the target is written too (see `os.link`).
    (pathlib.Path, "symlink_to", on_receiver("Path.symlink_to", "file", "write", follow=False)),
    (pathlib.Path, "hardlink_to", on_receiver_and_arg("Path.hardlink_to", ("file", "write"), ("file", "write"), 0, "target", follows=(False, True))),
    (pathlib.Path, "rename", on_receiver_and_arg("Path.rename", ("file", "delete"), ("file", "write"), 0, "target", result="unknown", follows=(False, False))),
    (pathlib.Path, "replace", on_receiver_and_arg("Path.replace", ("file", "delete"), ("file", "write"), 0, "target", result="unknown", follows=(False, False))),
    (pathlib.Path, "exists", on_receiver("Path.exists", "file", "stat", result="content")),
    (pathlib.Path, "is_file", on_receiver("Path.is_file", "file", "stat", result="content")),
    (pathlib.Path, "is_dir", on_receiver("Path.is_dir", "file", "stat", result="content")),
    (pathlib.Path, "is_symlink", on_receiver("Path.is_symlink", "file", "stat", result="content", follow=False)),
    (pathlib.Path, "stat", on_receiver("Path.stat", "file", "stat", result="content", follow_kw="follow_symlinks")),
    (pathlib.Path, "lstat", on_receiver("Path.lstat", "file", "stat", result="content", follow=False)),
    (pathlib.Path, "samefile", on_receiver_and_arg("Path.samefile", ("file", "stat"), ("file", "stat"), 0, "other_path", result="content")),
    (pathlib.Path, "iterdir", on_receiver("Path.iterdir", "file", "list", result="content")),
    (pathlib.Path, "glob", on_receiver("Path.glob", "file", "list", result="content")),
    (pathlib.Path, "rglob", on_receiver("Path.rglob", "file", "list", result="content")),
    # ---- os.environ: reads
    (os._Environ, "get", on_arg("os.environ.get", "env", "read", 0, "key", result="content", finish=_env_value)),
    (os._Environ, "__getitem__", on_arg("os.environ[...]", "env", "read", 0, "key", result="content", finish=_env_item)),
    (os._Environ, "__contains__", on_arg("in os.environ", "env", "read", 0, "key", result="content", finish=_env_present)),
    # ---- os.environ: changes. There is no `delete` on a variable, so unsetting is a write.
    (os._Environ, "setdefault", on_arg_ops("os.environ.setdefault", "env", ("read", "write"), 0, "key", result="content")),
    (os._Environ, "pop", on_arg_ops("os.environ.pop", "env", ("read", "write"), 0, "key", result="content")),
    (os._Environ, "__setitem__", on_arg("os.environ[...] = ...", "env", "write", 0, "key")),
    (os._Environ, "__delitem__", on_arg("del os.environ[...]", "env", "write", 0, "key")),
    (os._Environ, "update", Sink("os.environ.update", _environ_update_accesses, "none")),
]

#: Methods on an open handle that return data read from the resource.
HANDLE_READS = frozenset(
    {"read", "readline", "readlines", "__iter__", "__next__", "fetchall", "fetchone", "fetchmany", "recv", "getvalue"}
)
#: Methods on an open handle that return nothing we need. The access was counted when the handle was opened.
HANDLE_QUIET = frozenset(
    {"write", "writelines", "close", "flush", "seek", "truncate", "commit", "rollback", "sendall", "send", "__exit__"}
)
#: Methods on an open handle that return the handle itself (or a cursor that stands for it).
HANDLE_SELF = frozenset({"__enter__", "cursor", "execute", "executemany", "executescript", "makefile"})


# --------------------------------------------------------------------------- pure code
#: Callables that only compute: the analyzer runs them on known values.
PURE_CALLABLES: frozenset[object] = frozenset(
    {
        len, str, int, float, bool, bytes, list, tuple, dict, set, frozenset, sorted, reversed,
        enumerate, zip, range, min, max, sum, any, all, abs, round, repr, isinstance, issubclass,
        format, chr, ord, hex, oct, bin, divmod, pow, type, hash,
        pathlib.Path, pathlib.PurePath, pathlib.PurePosixPath, pathlib.PureWindowsPath,
        os.path.join, os.path.basename, os.path.dirname, os.path.split, os.path.splitext,
        os.path.normpath, os.path.isabs, os.path.commonpath, os.fspath, os.fsdecode, os.fsencode,
        os.path.normcase, os.path.splitdrive, os.path.commonprefix, tempfile.gettempprefix,
        json.loads, json.dumps,
        urllib.request.Request,  # only builds an object that holds the URL
    }
)  # fmt: skip

#: Modules whose functions only compute.
PURE_MODULES = frozenset(
    {
        "math", "re", "string", "textwrap", "itertools", "functools", "operator", "collections",
        "base64", "binascii", "hashlib", "urllib.parse", "posixpath", "copy", "shlex", "fnmatch",
        "html", "unicodedata", "struct", "difflib", "statistics", "fractions", "decimal", "enum",
        "ipaddress", "zlib",
    }
)  # fmt: skip

#: Functions in pure modules that are not pure after all (they read the file system or the environment).
IMPURE_EXCEPTIONS: frozenset[object] = frozenset(
    {
        os.path.abspath, os.path.realpath, os.path.expanduser, os.path.expandvars, os.path.exists,
        os.path.isfile, os.path.isdir, os.path.islink, os.path.getsize, os.path.getmtime,
        os.path.samefile, os.path.lexists, os.path.ismount, os.path.relpath, os.path.getatime,
        os.path.getctime, os.path.sameopenfile,
        *([os.path.isjunction] if hasattr(os.path, "isjunction") else []),
    }
)  # fmt: skip

#: Pure functions that read from an open handle: with unfurled content they can be evaluated.
HANDLE_READERS: frozenset[object] = frozenset({json.load})


def _json_dump_text(args: tuple, kwargs: dict) -> str:
    """The text `json.dump(obj, fp, **kw)` writes to `fp`: what `json.dumps(obj, **kw)` returns."""
    if args:
        obj = args[0]
    elif "obj" in kwargs:
        obj = kwargs["obj"]
    else:
        raise TypeError("json.dump() missing required argument: 'obj'")
    options = {key: value for key, value in kwargs.items() if key not in ("obj", "fp")}
    return json.dumps(obj, **options)


#: Functions that write through a handle they are given (not sinks: the access was counted where the handle
#: was opened). Each gives the text written, from the call's plain argument values (`args`, `kwargs`).
HANDLE_WRITERS: dict[object, Callable[[tuple, dict], str]] = {json.dump: _json_dump_text}

#: Types whose methods only compute, so a method call on a known receiver can be run.
PURE_RECEIVER_TYPES: tuple[type, ...] = (str, bytes, int, float, bool, tuple, frozenset, range, type(None))

#: Path methods and properties that never touch the file system.
PURE_PATH_METHODS = frozenset(
    {
        "joinpath", "with_name", "with_suffix", "with_stem", "relative_to", "is_relative_to",
        "is_absolute", "as_posix", "match", "__truediv__", "__rtruediv__", "__str__", "__fspath__",
        # These ask the file system about links and the current folder, as `normalize_object` does to name an
        # object. They neither open nor read the file, so they are not a resource access of their own.
        "resolve", "absolute",
    }
)  # fmt: skip

#: Pure path methods and properties whose result is again a path.
PATH_RETURNING = frozenset(
    {"joinpath", "with_name", "with_suffix", "with_stem", "relative_to", "parent", "__truediv__", "resolve", "absolute"}
)

#: Read-only methods of mutable containers.
PURE_CONTAINER_METHODS = frozenset(
    {"get", "keys", "values", "items", "index", "count", "copy", "union", "intersection", "difference", "issubset", "issuperset"}
)

#: Methods that change a container in place. The analyzer applies them to a copy.
MUTATING_METHODS = frozenset(
    {"append", "extend", "insert", "update", "add", "setdefault", "pop", "remove", "discard", "clear", "sort", "reverse"}
)


# --------------------------------------------------------------------------- the loop's extra entries
#: Entries added for the loop's analysis (`specialize.analyse`): sockets, database statements,
#: `os.chdir`, programs a tool starts. They are looked at before `FUNCTIONS` and `METHODS`.
#: The loop's other parts (`snapshot`, `read`, `replay`) are attached to existing entries at the
#: end of this section.
LOOP_FUNCTIONS: dict[object, Sink] = {}
LOOP_METHODS: list[tuple[type, str, Sink]] = []


# ---- sockets (loop.md §9)
_FAMILY_NAMES: dict[int, str] = {
    int(socket.AF_UNIX): "unix",
    int(socket.AF_INET): "inet",
    int(socket.AF_INET6): "inet6",
    **({int(socket.AF_PACKET): "packet"} if hasattr(socket, "AF_PACKET") else {}),
    **({int(socket.AF_NETLINK): "netlink"} if hasattr(socket, "AF_NETLINK") else {}),
}
_TYPE_NAMES: dict[int, str] = {
    int(socket.SOCK_STREAM): "stream",
    int(socket.SOCK_DGRAM): "dgram",
    int(socket.SOCK_RAW): "raw",
    int(socket.SOCK_SEQPACKET): "seqpacket",
}
#: Flags that are or-ed into the `type` argument and are not part of the kind.
_TYPE_FLAGS = int(getattr(socket, "SOCK_NONBLOCK", 0)) | int(getattr(socket, "SOCK_CLOEXEC", 0))


def socket_kind_of(family: int, type_: int) -> str:
    """The object of a `socket::create`: the family, `/`, and the type (`unix/stream`, `packet/raw`, `family-7/type-9`).

    `SOCK_NONBLOCK` and `SOCK_CLOEXEC` are not part of the type.
    """
    family_name = _FAMILY_NAMES.get(int(family), f"family-{int(family)}")
    kind = int(type_) & ~_TYPE_FLAGS
    return f"{family_name}/{_TYPE_NAMES.get(kind, f'type-{kind}')}"


def _is_int(value: Value | None) -> bool:
    return isinstance(value, Known) and isinstance(value.value, int) and not isinstance(value.value, bool)


def _socket_accesses(call: CallView) -> list[Access]:
    """`socket.socket(family=-1, type=-1, proto=-1, fileno=None)`: the kind of socket made.

    Left out, the family is `AF_INET` and the type `SOCK_STREAM`. Given a `fileno` the socket wraps an
    open descriptor and `-1` (or nothing) means "look at the descriptor": then the kind is not known.
    """
    family, type_, fileno = call.arg(0, "family"), call.arg(1, "type"), call.arg(3, "fileno")
    given = [value for value in (family, type_, fileno) if value is not None]
    if isinstance(fileno, Unknown):
        return [Access("socket", "create", unknown_from(*given, why="not known whether the socket wraps a descriptor"))]
    wraps = fileno is not None and fileno.value is not None  # type: ignore[union-attr]
    numbers: list[int] = []
    for value, default in ((family, int(socket.AF_INET)), (type_, int(socket.SOCK_STREAM))):
        if value is None or (_is_int(value) and value.value == -1):  # type: ignore[union-attr]
            if wraps:
                return [Access("socket", "create", unknown_from(*given, why="the kind comes from the open descriptor"))]
            numbers.append(default)
        elif _is_int(value):
            numbers.append(int(value.value))  # type: ignore[union-attr]
        else:
            return [Access("socket", "create", unknown_from(*given, why="socket family or type not known"))]
    return [Access("socket", "create", Known(socket_kind_of(*numbers), origin_of(*given)))]


def _address_object(address: Value) -> Value:
    """The object a socket address names: a `str` or `bytes` path is a Unix socket, `unix:<path>`.

    A `(host, port)` tuple is passed as it is (`vocab.normalize_object` reads it).
    """
    if isinstance(address, Known) and isinstance(address.value, (str, bytes, os.PathLike)):
        return Known("unix:" + os.fsdecode(os.fspath(address.value)), address.origin)
    return address


def _address_sink(name: str, op: str) -> Sink:
    """`connect(address)` and `bind(address)`: the address names the object."""

    def accesses(call: CallView) -> list[Access]:
        return [Access("net", op, _address_object(call.arg(0, "address") or _missing("address")))]

    return Sink(name, accesses, "none")


def _sendto_accesses(call: CallView) -> list[Access]:
    """`sendto(data, address)` or `sendto(data, flags, address)`."""
    if "address" in call.kwargs:
        address = call.kwargs["address"]
    elif len(call.args) >= 3:
        address = call.args[2]
    elif len(call.args) == 2:
        address = call.args[1]
    else:
        address = _missing("address")
    return [Access("net", "send", _address_object(address))]


# ---- database statements (loop.md §8)
_MAIN_STATEMENTS = frozenset({"SELECT", "VALUES", "INSERT", "UPDATE", "DELETE", "REPLACE"})
_READING_KEYWORDS = frozenset({"SELECT", "VALUES", "EXPLAIN"})
_WORD = re.compile(r"[A-Za-z_][A-Za-z_0-9]*")


def _skip_blank(text: str, i: int) -> int:
    """The index after whitespace and `--` or `/* */` comments."""
    n = len(text)
    while i < n:
        if text[i].isspace():
            i += 1
        elif text.startswith("--", i):
            end = text.find("\n", i)
            i = n if end < 0 else end + 1
        elif text.startswith("/*", i):
            end = text.find("*/", i + 2)
            i = n if end < 0 else end + 2
        else:
            break
    return i


def _skip_quoted(text: str, i: int) -> int:
    """The index after a quoted string or identifier that starts at `i` (a doubled quote is a quote)."""
    quote = text[i]
    j = i + 1
    while True:
        end = text.find(quote, j)
        if end < 0:
            return len(text)
        if text[end + 1 : end + 2] == quote:
            j = end + 2
        else:
            return end + 1


def _with_reads(text: str, i: int) -> bool:
    """True when the main statement of a `WITH ...` (text from `i` on, after the word `WITH`) is a `SELECT`."""
    depth = 0
    n = len(text)
    while i < n:
        i = _skip_blank(text, i)
        if i >= n:
            break
        char = text[i]
        if char == "(":
            depth += 1
            i += 1
        elif char == ")":
            depth -= 1
            i += 1
        elif char in "'\"`":
            i = _skip_quoted(text, i)
        elif char == "[":
            end = text.find("]", i)
            i = n if end < 0 else end + 1
        else:
            match = _WORD.match(text, i)
            if match is None:
                i += 1
                continue
            i = match.end()
            word = match.group().upper()
            if depth == 0 and word in _MAIN_STATEMENTS:
                return word in ("SELECT", "VALUES")
    return False


def statement_kind(sql: str) -> str:
    """`"read"` for a statement that only reads (`SELECT`, `VALUES`, `EXPLAIN`, a `WITH` whose main statement is a
    `SELECT`), `"write"` for every other. Leading whitespace and comments are skipped; a non-`str` is a write.
    """
    if not isinstance(sql, str):
        return "write"
    i = _skip_blank(sql, 0)
    match = _WORD.match(sql, i)
    if match is None:
        return "write"
    word = match.group().upper()
    if word in _READING_KEYWORDS:
        return "read"
    if word == "WITH" and _with_reads(sql, match.end()):
        return "read"
    return "write"


def _sql_literal(value: object) -> str:
    """How SQLite would write a parameter value in a statement."""
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, str):
        return "'" + value.replace("'", "''") + "'"
    if isinstance(value, (bytes, bytearray, memoryview)):
        return "X'" + bytes(value).hex() + "'"
    return repr(value)


def show_statement(sql: str, parameters: object) -> str | None:
    """The statement with its parameters written in place of `?` (or `:name`, `@name`, `$name`), for a question.

    `parameters` is a sequence for `?` and a mapping for named parameters. Returns `None` when the statement
    and the parameters do not fit each other (the caller then shows the text as it is). Quoted text and
    comments are not touched. The result is for a person to read; it is never run.
    """
    if not isinstance(sql, str):
        return None
    positional = isinstance(parameters, (tuple, list))
    named = isinstance(parameters, Mapping)
    if not (positional or named):
        return None
    out: list[str] = []
    used = 0
    i, n = 0, len(sql)
    while i < n:
        char = sql[i]
        if char in "'\"`":
            end = _skip_quoted(sql, i)
            out.append(sql[i:end])
            i = end
        elif char == "[":
            end = sql.find("]", i)
            end = n if end < 0 else end + 1
            out.append(sql[i:end])
            i = end
        elif sql.startswith("--", i) or sql.startswith("/*", i):
            end = _skip_blank(sql, i)
            out.append(sql[i:end])
            i = end
        elif char == "?":
            if i + 1 < n and sql[i + 1].isdigit():
                return None  # a numbered parameter: not shown
            if not positional or used >= len(parameters):  # type: ignore[arg-type]
                return None
            out.append(_sql_literal(parameters[used]))  # type: ignore[index]
            used += 1
            i += 1
        elif char in ":@$" and i + 1 < n and (sql[i + 1].isalpha() or sql[i + 1] == "_"):
            word = _WORD.match(sql, i + 1)
            assert word is not None
            if not named or word.group() not in parameters:  # type: ignore[operator]
                return None
            out.append(_sql_literal(parameters[word.group()]))  # type: ignore[index]
            i = word.end()
        else:
            out.append(char)
            i += 1
    if positional and used != len(parameters):  # type: ignore[arg-type]
        return None
    return "".join(out)


def _statement_accesses(keyword: str, *, script: bool = False) -> Callable[[CallView], list[Access]]:
    """`execute(sql)`, `executemany(sql, rows)`, `executescript(script)`: on the receiver, a connection or cursor."""

    def accesses(call: CallView) -> list[Access]:
        statement = call.arg(0, keyword)
        if script or not isinstance(statement, Known):
            op = "write"  # a script may hold anything; a statement not known yet is taken as the worse case
        else:
            op = statement_kind(statement.value)  # type: ignore[arg-type]
        return [Access("db", op, call.receiver or _missing("receiver"))]

    return accesses


# ---- snapshots (what the loop keeps of a result)
class Snap(types.SimpleNamespace):
    """A snapshot of a result that has attributes: `Snap(rowcount=..., lastrowid=...)` for a cursor."""


MAX_SNAPSHOT_DEPTH = 4
MAX_SNAPSHOT_ITEMS = 10_000
_PLAIN_SCALARS = frozenset({type(None), bool, int, float, str, bytes})
_PLAIN_CONTAINERS = frozenset({tuple, list, frozenset, dict})


class _NotPlain(Exception):
    pass


def _plain_copy(value: object, depth: int, budget: list[int]) -> object:
    """A copy of plain data, or `_NotPlain`. Exact types only: a `stat_result` is a tuple but not plain."""
    kind = type(value)
    if kind in _PLAIN_SCALARS:
        return value
    if kind not in _PLAIN_CONTAINERS or depth >= MAX_SNAPSHOT_DEPTH:
        raise _NotPlain
    budget[0] -= len(value)  # type: ignore[arg-type]
    if budget[0] < 0:
        raise _NotPlain
    if kind is dict:
        return {_plain_copy(k, depth + 1, budget): _plain_copy(v, depth + 1, budget) for k, v in value.items()}  # type: ignore[attr-defined]
    return kind(_plain_copy(item, depth + 1, budget) for item in value)  # type: ignore[attr-defined]


def plain_snapshot(value: object) -> object:
    """`value` as plain data (a copy, so a later change by the tool does not reach it), or `MISSING`."""
    try:
        return _plain_copy(value, 0, [MAX_SNAPSHOT_ITEMS])
    except _NotPlain:
        return MISSING


def snapshot_of(sink: Sink | None, value: object) -> object:
    """What goes into `known` when the tool performs a call itself: the sink's `snapshot` of its return value, or
    the value if it is plain data (`None`, `bool`, `int`, `float`, `str`, `bytes`, and `tuple`, `list`,
    `frozenset`, `dict` of plain data, at most 4 levels deep and 10 000 items), otherwise `MISSING`.
    A snapshot is never a live object.
    """
    if sink is not None and sink.snapshot is not None:
        return sink.snapshot(value)
    return plain_snapshot(value)


def _cursor_snapshot(value: object) -> object:
    if isinstance(value, sqlite3.Cursor):
        return Snap(rowcount=value.rowcount, lastrowid=value.lastrowid)
    return MISSING


def _completed_snapshot(value: object) -> object:
    if isinstance(value, subprocess.CompletedProcess):
        return Snap(
            returncode=value.returncode,
            stdout=plain_snapshot(value.stdout),
            stderr=plain_snapshot(value.stderr),
            args=plain_snapshot(value.args),
        )
    return MISSING


# ---- read and replay (implementation-plan.md §6.4)
class TooLarge(Exception):
    """A file the engine will not read in the tool's place: it is larger than `MAX_READ_BYTES`."""


class NotRegular(TooLarge):
    """A file the engine will not read in the tool's place because it is not a regular file (a pipe, a device)."""


#: The largest file `read` returns.
MAX_READ_BYTES = 1 << 20


def _open_without_waiting(path: str, flags: int) -> int:
    # A pipe that has no writer would make a plain `open` wait for ever. A regular file does not care.
    return os.open(path, flags | os.O_NONBLOCK)


def read_file_bytes(name: str) -> bytes:
    """The bytes of a regular file. Raises what `open` would raise (`FileNotFoundError`, `IsADirectoryError`,
    `PermissionError`), `TooLarge` above `MAX_READ_BYTES`, and `NotRegular` for a pipe or a device.
    """
    with open(name, "rb", buffering=0, opener=_open_without_waiting) as handle:
        return _read_regular(handle, name)


def _read_regular(handle: io.RawIOBase, name: str) -> bytes:
    info = os.fstat(handle.fileno())
    if not stat.S_ISREG(info.st_mode):
        raise NotRegular(f"{name!r} is not a regular file")
    if info.st_size > MAX_READ_BYTES:
        raise TooLarge(f"{name!r} has {info.st_size} bytes; the limit is {MAX_READ_BYTES}")
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = handle.read(min(65536, MAX_READ_BYTES + 1 - total))
        if not chunk:
            break
        chunks.append(chunk)
        total += len(chunk)
        if total > MAX_READ_BYTES:
            raise TooLarge(f"{name!r} grew past {MAX_READ_BYTES} bytes while it was read")
    return b"".join(chunks)


def _bind_arguments(parameters: tuple[str, ...], live: LiveCall) -> dict[str, object]:
    found = dict(zip(parameters, live.args))
    found.update(live.kwargs)
    return found


def _name_of(argument: object) -> object:
    """The name a real `open` gives the file: the path as `str` or `bytes`."""
    try:
        return os.fspath(argument)  # type: ignore[call-overload]
    except TypeError:
        return argument


def _in_memory_file(
    pinned: object,
    name: object,
    mode: object = "r",
    buffering: object = -1,
    encoding: object = None,
    errors: object = None,
    newline: object = None,
) -> object:
    """A real file object of the type `open(name, mode, ...)` returns, over a private copy of `pinned`."""
    if not isinstance(mode, str):
        raise TypeError(f"open() argument 'mode' must be str, not {type(mode).__name__}")
    if any(letter in mode for letter in "wax+"):
        raise TypeError("a call that writes is never pinned")
    if not isinstance(pinned, (bytes, bytearray)):
        raise TypeError("the pinned content of a file is bytes")
    fd = os.memfd_create("unfurl-pinned", os.MFD_CLOEXEC)
    try:
        view = memoryview(pinned)
        while view:
            view = view[os.write(fd, view) :]
        os.lseek(fd, 0, os.SEEK_SET)
        handle = open(fd, mode, buffering, encoding, errors, newline, True)  # type: ignore[call-overload]
    except BaseException:
        os.close(fd)
        raise
    inner = handle
    for layer in ("buffer", "raw"):  # text wrapper, buffered object, raw file: the name lives on the raw file
        deeper = getattr(inner, layer, None)
        if deeper is not None:
            inner = deeper
    inner.name = _name_of(name)  # type: ignore[attr-defined]
    return handle


_OPEN_PARAMETERS = ("file", "mode", "buffering", "encoding", "errors", "newline", "closefd", "opener")
_PATH_OPEN_PARAMETERS = ("mode", "buffering", "encoding", "errors", "newline")


def _replay_open(pinned: object, live: LiveCall) -> object:
    """`open(file, mode, ...)` over the pinned bytes. `closefd` and `opener` do not apply to a private copy."""
    given = _bind_arguments(_OPEN_PARAMETERS, live)
    if "file" not in given:
        raise TypeError("open() missing required argument 'file'")
    return _in_memory_file(pinned, given["file"], **{key: given[key] for key in _PATH_OPEN_PARAMETERS if key in given})


def _replay_path_open(pinned: object, live: LiveCall) -> object:
    """`Path(p).open(mode, ...)`: the path is the receiver (`live.fn.__self__`)."""
    given = _bind_arguments(_PATH_OPEN_PARAMETERS, live)
    return _in_memory_file(pinned, live.fn.__self__, **given)  # type: ignore[attr-defined]


def _replay_read_bytes(pinned: object, live: LiveCall) -> object:
    return bytes(pinned)  # type: ignore[call-overload]


def _replay_read_text(pinned: object, live: LiveCall) -> object:
    """Decode the way `Path.read_text` does: the encoding as `pathlib` chooses it, and universal newlines."""
    given = _bind_arguments(("encoding", "errors"), live)
    encoding = io.text_encoding(given.get("encoding"))  # type: ignore[arg-type]
    with io.TextIOWrapper(io.BytesIO(bytes(pinned)), encoding=encoding, errors=given.get("errors")) as text:  # type: ignore[call-overload]
        return text.read()


def _read_environment(name: str) -> object:
    return os.environ.get(name)


def _call_key(live: LiveCall) -> object:
    """The variable name of a call on the environment: the first argument, or the second of `operator.getitem`."""
    if any(live.fn is op for op in _ENVIRON_OPERATORS):
        return live.args[1] if len(live.args) > 1 else live.kwargs.get("key")
    return live.args[0] if live.args else live.kwargs.get("key")


def _replay_environ_get(pinned: object, live: LiveCall) -> object:
    """`os.environ.get(key, default)` and `os.getenv(key, default)`."""
    if pinned is not None:
        return pinned
    if len(live.args) > 1:
        return live.args[1]
    return live.kwargs.get("default")


def _replay_environ_item(pinned: object, live: LiveCall) -> object:
    if pinned is None:
        raise KeyError(_call_key(live))
    return pinned


def _replay_environ_contains(pinned: object, live: LiveCall) -> object:
    return pinned is not None


def _read_listing(name: str) -> object:
    return tuple(os.listdir(name))


def _replay_listdir(pinned: object, live: LiveCall) -> object:
    """A new list each time. A `bytes` path gets `bytes` names, as the real call does."""
    path = live.args[0] if live.args else live.kwargs.get("path")
    if isinstance(path, bytes):
        return [os.fsencode(item) for item in pinned]  # type: ignore[attr-defined]
    return list(pinned)  # type: ignore[call-overload]


def read_path_facts(name: str) -> dict[str, object]:
    """What `exists`, `isfile`, `isdir` and `getsize` ask about a path, following links.

    Any failure to `stat` (a missing path, a file below a plain file, no permission) is "does not exist",
    as `os.path.exists` takes it.
    """
    try:
        info = os.stat(name)
    except (OSError, ValueError):
        return _facts(None)
    return _facts(info)


def _facts(info: os.stat_result | None) -> dict[str, object]:
    if info is None:
        return {"exists": False, "is_file": False, "is_dir": False, "size": None}
    return {
        "exists": True,
        "is_file": stat.S_ISREG(info.st_mode),
        "is_dir": stat.S_ISDIR(info.st_mode),
        "size": info.st_size,
    }


def _replay_fact(key: str) -> Callable[[object, LiveCall], object]:
    def replay(pinned: object, live: LiveCall) -> object:
        return bool(pinned[key])  # type: ignore[index]

    return replay


def _replay_getsize(pinned: object, live: LiveCall) -> object:
    if not pinned["exists"]:  # type: ignore[index]
        path = live.args[0] if live.args else live.kwargs.get("filename")
        raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), path)
    return pinned["size"]  # type: ignore[index]


# ---- the loop's tables
LOOP_FUNCTIONS.update(
    {
        socket.socket: Sink("socket.socket", _socket_accesses, "handle"),
        os.chdir: on_arg("os.chdir", "file", "stat", 0, "path"),  # it resolves a folder name
    }
)
LOOP_METHODS.extend(
    [
        (socket.socket, "connect", _address_sink("socket.connect", "connect")),
        (socket.socket, "bind", _address_sink("socket.bind", "listen")),
        (socket.socket, "sendto", Sink("socket.sendto", _sendto_accesses, "unknown")),
        # The endpoint these reach is the one the socket was connected to: the analysis resolves the receiver.
        (socket.socket, "send", on_receiver("socket.send", "net", "send")),
        (socket.socket, "sendall", on_receiver("socket.sendall", "net", "send")),
        (socket.socket, "recv", on_receiver("socket.recv", "net", "recv", result="content")),
        (socket.socket, "recv_into", on_receiver("socket.recv_into", "net", "recv", result="unknown")),
        (socket.socket, "recvfrom", on_receiver("socket.recvfrom", "net", "recv", result="content")),
        *(
            (owner, method, Sink(f"{owner.__name__}.{method}", _statement_accesses(keyword, script=method == "executescript"), "handle", snapshot=_cursor_snapshot))
            for owner in (sqlite3.Connection, sqlite3.Cursor)
            for method, keyword in (("execute", "sql"), ("executemany", "sql"), ("executescript", "sql_script"))
        ),
    ]
)

#: What `snapshot`, `read` and `replay` the entries that already exist gain.
_FUNCTION_PARTS: dict[object, dict[str, object]] = {
    builtins.open: {"read": read_file_bytes, "replay": _replay_open},  # `io.open` is the same object
    os.getenv: {"read": _read_environment, "replay": _replay_environ_get},
    os.listdir: {"read": _read_listing, "replay": _replay_listdir},
    os.path.exists: {"read": read_path_facts, "replay": _replay_fact("exists")},
    os.path.isfile: {"read": read_path_facts, "replay": _replay_fact("is_file")},
    os.path.isdir: {"read": read_path_facts, "replay": _replay_fact("is_dir")},
    os.path.getsize: {"read": read_path_facts, "replay": _replay_getsize},
    subprocess.run: {"snapshot": _completed_snapshot},
}
_METHOD_PARTS: dict[tuple[type, str], dict[str, object]] = {
    (pathlib.Path, "open"): {"read": read_file_bytes, "replay": _replay_path_open},
    (pathlib.Path, "read_text"): {"read": read_file_bytes, "replay": _replay_read_text},
    (pathlib.Path, "read_bytes"): {"read": read_file_bytes, "replay": _replay_read_bytes},
    (pathlib.Path, "exists"): {"read": read_path_facts, "replay": _replay_fact("exists")},
    (pathlib.Path, "is_file"): {"read": read_path_facts, "replay": _replay_fact("is_file")},
    (pathlib.Path, "is_dir"): {"read": read_path_facts, "replay": _replay_fact("is_dir")},
    (os._Environ, "get"): {"read": _read_environment, "replay": _replay_environ_get},
    (os._Environ, "__getitem__"): {"read": _read_environment, "replay": _replay_environ_item},
    (os._Environ, "__contains__"): {"read": _read_environment, "replay": _replay_environ_contains},
}


def _attach_loop_parts() -> None:
    for target, parts in _FUNCTION_PARTS.items():
        FUNCTIONS[target] = replace(FUNCTIONS[target], **parts)  # type: ignore[arg-type]
    for index, (owner, method, sink) in enumerate(METHODS):
        parts = _METHOD_PARTS.get((owner, method))
        if parts is not None:
            METHODS[index] = (owner, method, replace(sink, **parts))  # type: ignore[arg-type]


_attach_loop_parts()


# ---- what only the running tool has, and what goes through an open object (Phase A2)
#: Callables that touch no resource, but whose value is not known before the run (the clock, a random number,
#: the process id). A call of one makes no record; its value is unknown and reads `RUN`.
RUN_VALUED: frozenset = frozenset(
    {
        time.time, time.time_ns, time.monotonic, time.monotonic_ns, time.perf_counter, time.perf_counter_ns,
        time.process_time,
        datetime.datetime.now, datetime.datetime.utcnow, datetime.datetime.today, datetime.date.today,
        random.random, random.randint, random.randrange, random.choice, random.uniform, random.getrandbits,
        uuid.uuid1, uuid.uuid4,
        secrets.token_hex, secrets.token_bytes, secrets.token_urlsafe, secrets.choice,
        os.getpid, os.urandom,
    }
)  # fmt: skip

#: Methods of a handle the walk made (`socket.socket(...)`, `sqlite3.connect(...)`) that stay part of the handle:
#: no record of their own (the open or the connect was the access). The ones in `HANDLE_QUIET` are quiet too.
LOOP_HANDLE_QUIET = frozenset({"settimeout", "setblocking", "setsockopt", "shutdown", "listen"})

#: The same for an object opened before the call (`handles.name_of` named it): no record, no value.
OPENED_QUIET = frozenset(HANDLE_QUIET - {"write", "writelines", "send", "sendall", "truncate"}) | LOOP_HANDLE_QUIET
#: Methods of an object opened before the call that touch nothing and give a value only the running tool has.
OPENED_VALUED = frozenset(
    {"seek", "tell", "fileno", "isatty", "readable", "writable", "seekable", "getsockname", "getpeername",
     "gettimeout", "getsockopt"}
)  # fmt: skip

#: A call of these through a file object opened before the call is a record. The object is the file's name.
#: `read` and the like depend on the file's position, which only the tool has: the value is never the pinned bytes.
OPENED_FILE_METHODS: dict[str, Sink] = {
    "write": on_receiver("file.write", "file", "write", result="unknown"),
    "writelines": on_receiver("file.writelines", "file", "write", result="unknown"),
    "truncate": on_receiver("file.truncate", "file", "write", result="unknown"),
    "read": on_receiver("file.read", "file", "read", result="content"),
    "readline": on_receiver("file.readline", "file", "read", result="content"),
    "readlines": on_receiver("file.readlines", "file", "read", result="content"),
    "readinto": on_receiver("file.readinto", "file", "read", result="unknown"),
    "__iter__": on_receiver("file.__iter__", "file", "read", result="content"),
    "__next__": on_receiver("file.__next__", "file", "read", result="content"),
}
#: Names of the sinks above whose value is only the tool's (see `OPENED_FILE_METHODS`).
POSITIONAL_SINKS = frozenset(
    sink.name for name, sink in OPENED_FILE_METHODS.items() if name.startswith("read") or name in ("__iter__", "__next__")
)

#: Callables the analysis may run on known values, besides `PURE_CALLABLES`.
LOOP_PURE_CALLABLES: frozenset[object] = frozenset({bytearray})


#: How the engine performs each repeatable read by name, in the tool's place at the stop. The snapshot depends on
#: the action, not on which call makes it: `file::read` is the file's bytes, `env::read` the value or `None`,
#: `file::list` the names as a tuple, `file::stat` the facts of `read_path_facts`. A sink's `replay` turns
#: that snapshot into what its own call returns.
READERS: dict[str, Callable[[str], object]] = {
    "file::read": read_file_bytes,
    "env::read": _read_environment,
    "file::list": _read_listing,
    "file::stat": read_path_facts,
}


def reader_for(action: str) -> Callable[[str], object] | None:
    """The reader for a repeatable read's action, or `None` if the engine cannot perform it itself."""
    return READERS.get(action)


# --------------------------------------------------------------------------- through the holds (decision 40)
def _read_through(held: "hold.Held") -> bytes:
    fd = hold.open_through(held, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
    with open(fd, "rb", buffering=0) as handle:  # a folder: `IsADirectoryError`, as for a name
        return _read_regular(handle, held.path)


def _list_through(held: "hold.Held") -> tuple[str, ...]:
    return tuple(hold.listdir_through(held))


def _facts_through(held: "hold.Held") -> dict[str, object]:
    try:
        return _facts(hold.stat_through(held))
    except (OSError, ValueError):
        return _facts(None)


_READERS_THROUGH: dict[str, Callable[["hold.Held"], object]] = {
    "file::read": _read_through,
    "file::list": _list_through,
    "file::stat": _facts_through,
}


def reader_through(action: str) -> Callable[["hold.Held"], object] | None:
    """How the engine performs a repeatable read itself through a hold: the same snapshot `READERS[action](name)` gives
    for a name, taken from the file that is held. `None` for an action it cannot perform so."""
    return _READERS_THROUGH.get(action)


# The adapters. Each takes the real call, the holds (one per access of `accesses(view)`) and `made`.
Made = Callable[["hold.Held", "hold.There", "int | None"], None]


def _sig_open(file, mode="r", buffering=-1, encoding=None, errors=None, newline=None, closefd=True, opener=None): ...  # type: ignore[no-untyped-def]  # noqa: E501
def _sig_os_open(path, flags, mode=0o777, *, dir_fd=None): ...  # type: ignore[no-untyped-def]
def _sig_path_open(mode="r", buffering=-1, encoding=None, errors=None, newline=None): ...  # type: ignore[no-untyped-def]
def _sig_read_text(encoding=None, errors=None): ...  # type: ignore[no-untyped-def]
def _sig_none(): ...  # type: ignore[no-untyped-def]
def _sig_write_text(data, encoding=None, errors=None, newline=None): ...  # type: ignore[no-untyped-def]
def _sig_write_bytes(data): ...  # type: ignore[no-untyped-def]
def _sig_remove(path, *, dir_fd=None): ...  # type: ignore[no-untyped-def]
def _sig_mkdir(path, mode=0o777, *, dir_fd=None): ...  # type: ignore[no-untyped-def]
def _sig_rename(src, dst, *, src_dir_fd=None, dst_dir_fd=None): ...  # type: ignore[no-untyped-def]
def _sig_unlink(missing_ok=False): ...  # type: ignore[no-untyped-def]
def _sig_path_mkdir(mode=0o777, parents=False, exist_ok=False): ...  # type: ignore[no-untyped-def]
def _sig_target(target): ...  # type: ignore[no-untyped-def]
def _sig_touch(mode=0o666, exist_ok=True): ...  # type: ignore[no-untyped-def]
def _sig_listdir(path=None): ...  # type: ignore[no-untyped-def]
def _sig_stat(path, *, dir_fd=None, follow_symlinks=True): ...  # type: ignore[no-untyped-def]
def _sig_lstat(path, *, dir_fd=None): ...  # type: ignore[no-untyped-def]
def _sig_path_stat(*, follow_symlinks=True): ...  # type: ignore[no-untyped-def]
def _sig_chmod(path, mode, *, dir_fd=None, follow_symlinks=True): ...  # type: ignore[no-untyped-def]
def _sig_path_chmod(mode, *, follow_symlinks=True): ...  # type: ignore[no-untyped-def]


def _bound(stub: Callable[..., None], live: LiveCall) -> inspect.BoundArguments:
    """The call's arguments under the real function's parameter names."""
    try:
        return inspect.signature(stub).bind(*live.args, **live.kwargs)
    except TypeError as exc:
        raise NotThrough(f"the arguments do not fit: {exc}") from exc


def _receiver(live: LiveCall) -> pathlib.Path:
    receiver = getattr(live.fn, "__self__", None)
    if not isinstance(receiver, pathlib.Path):
        raise NotThrough("the receiver is not a path")
    return receiver


def _held(holds: Sequence["hold.Held | None"], index: int, follow: bool) -> "hold.Held":
    """The hold for access `index`; it must be of the kind the call needs (a content hold or an entry hold)."""
    found = holds[index] if index < len(holds) else None
    if found is None:
        raise NotThrough("nothing is held for the path")
    if found.follow != follow:
        raise NotThrough("the path was held the other way")
    return found


def _same_path(holds: Sequence["hold.Held | None"]) -> "hold.Held":
    """The hold of a call that touches one path through several accesses (`r+` reads and writes it): all holds must
    say the same, or the path changed between the walks."""
    first = _held(holds, 0, True)
    for other in holds[1:]:
        if other is None or other.path != first.path or other.there != first.there or other.follow != first.follow:
            raise NotThrough("the holds of one path disagree")
    return first


def _no_dir_fd(bound: inspect.BoundArguments, *names: str) -> None:
    for name in names:
        if bound.arguments.get(name) is not None:
            raise NotThrough(f"`{name}` is given")


def _there_of(info: os.stat_result) -> "hold.There":
    names = 1 if stat.S_ISDIR(info.st_mode) else info.st_nlink
    return hold.There((info.st_dev, info.st_ino), names)


def _opener(held: "hold.Held", made: Made, mode: int = 0o666) -> Callable[[object, int], int]:
    """The `opener=` of an `open`: what Python asks the kernel for is made through the hold. Python applies the mode of
    the file object and the umask; a file the opener creates is reported to `made`."""

    def opener(path: object, flags: int) -> int:
        fd = hold.open_through(held, flags, mode)
        if held.there.nothing and flags & os.O_CREAT:
            try:
                made(held, _there_of(os.fstat(fd)), fd)
            except BaseException:
                os.close(fd)
                raise
        return fd

    return opener


def _through_open(live: LiveCall, holds: Sequence["hold.Held | None"], made: Made) -> object:
    bound = _bound(_sig_open, live)
    file = bound.arguments["file"]
    if isinstance(file, int):
        raise NotThrough("the file is a descriptor")
    if bound.arguments.get("opener") is not None:
        raise NotThrough("`opener` is given")
    bound.arguments["opener"] = _opener(_same_path(holds), made)
    return live.fn(*bound.args, **bound.kwargs)  # type: ignore[operator]


def _through_os_open(live: LiveCall, holds: Sequence["hold.Held | None"], made: Made) -> object:
    bound = _bound(_sig_os_open, live)
    _no_dir_fd(bound, "dir_fd")
    held = _same_path(holds)
    flags, mode = bound.arguments["flags"], bound.arguments.get("mode", 0o777)
    fd = hold.open_through(held, flags, mode)
    if held.there.nothing and flags & os.O_CREAT:
        try:
            made(held, _there_of(os.fstat(fd)), fd)
        except BaseException:
            os.close(fd)
            raise
    return fd


def _through_path_open(live: LiveCall, holds: Sequence["hold.Held | None"], made: Made) -> object:
    bound = _bound(_sig_path_open, live)
    arguments = {"mode": "r", "buffering": -1, "encoding": None, "errors": None, "newline": None, **bound.arguments}
    opener = _opener(_same_path(holds), made)
    if "b" not in arguments["mode"]:
        arguments["encoding"] = io.text_encoding(arguments["encoding"])
    return io.open(
        _receiver(live), arguments["mode"], arguments["buffering"], arguments["encoding"], arguments["errors"],
        arguments["newline"], opener=opener,
    )  # fmt: skip


def _through_read_text(live: LiveCall, holds: Sequence["hold.Held | None"], made: Made) -> object:
    bound = _bound(_sig_read_text, live)
    encoding = io.text_encoding(bound.arguments.get("encoding"))
    opener = _opener(_same_path(holds), made)
    with io.open(_receiver(live), "r", -1, encoding, bound.arguments.get("errors"), None, opener=opener) as handle:
        return handle.read()


def _through_read_bytes(live: LiveCall, holds: Sequence["hold.Held | None"], made: Made) -> object:
    _bound(_sig_none, live)
    with io.open(_receiver(live), "rb", opener=_opener(_same_path(holds), made)) as handle:
        return handle.read()


def _through_write_text(live: LiveCall, holds: Sequence["hold.Held | None"], made: Made) -> object:
    bound = _bound(_sig_write_text, live)
    data = bound.arguments["data"]
    if not isinstance(data, str):
        raise TypeError("data must be str, not %s" % data.__class__.__name__)
    encoding = io.text_encoding(bound.arguments.get("encoding"))
    opener = _opener(_same_path(holds), made)
    newline = bound.arguments.get("newline")
    with io.open(_receiver(live), "w", -1, encoding, bound.arguments.get("errors"), newline, opener=opener) as handle:
        return handle.write(data)


def _through_write_bytes(live: LiveCall, holds: Sequence["hold.Held | None"], made: Made) -> object:
    bound = _bound(_sig_write_bytes, live)
    view = memoryview(bound.arguments["data"])  # the type is checked before the file is truncated
    with io.open(_receiver(live), "wb", opener=_opener(_same_path(holds), made)) as handle:
        return handle.write(view)


def _through_remove(folder: bool) -> Callable[..., object]:
    def through(live: LiveCall, holds: Sequence["hold.Held | None"], made: Made) -> object:
        _no_dir_fd(_bound(_sig_remove, live), "dir_fd")
        hold.remove_through(_held(holds, 0, False), folder=folder)
        return None

    return through


def _through_path_unlink(live: LiveCall, holds: Sequence["hold.Held | None"], made: Made) -> object:
    missing_ok = _bound(_sig_unlink, live).arguments.get("missing_ok", False)
    held = _held(holds, 0, False)
    try:
        hold.remove_through(held)
    except FileNotFoundError:
        if not missing_ok:
            raise
    return None


def _through_path_rmdir(live: LiveCall, holds: Sequence["hold.Held | None"], made: Made) -> object:
    _bound(_sig_none, live)
    hold.remove_through(_held(holds, 0, False), folder=True)
    return None


def _through_mkdir(live: LiveCall, holds: Sequence["hold.Held | None"], made: Made) -> object:
    bound = _bound(_sig_mkdir, live)
    _no_dir_fd(bound, "dir_fd")
    held = _held(holds, 0, False)
    made(held, hold.mkdir_through(held, bound.arguments.get("mode", 0o777)), None)
    return None


def _is_folder(held: "hold.Held") -> bool:
    """What `Path.is_dir()` asks after `mkdir` failed: is there a folder (a link followed). Only decides which error
    `exist_ok` lets through."""
    if held.there.nothing:
        return False
    try:
        return stat.S_ISDIR(os.stat(held.path).st_mode)
    except OSError:
        return False


def _through_path_mkdir(live: LiveCall, holds: Sequence["hold.Held | None"], made: Made) -> object:
    bound = _bound(_sig_path_mkdir, live)
    if bound.arguments.get("parents", False):
        raise NotThrough("`parents` is true")
    exist_ok = bound.arguments.get("exist_ok", False)
    held = _held(holds, 0, False)
    try:
        there = hold.mkdir_through(held, bound.arguments.get("mode", 0o777))
    except OSError:
        if not exist_ok or not _is_folder(held):
            raise
        return None
    made(held, there, None)
    return None


def _renamed(src: "hold.Held", dst: "hold.Held", made: Made) -> None:
    made(dst, hold.rename_through(src, dst), None)


def _through_rename(live: LiveCall, holds: Sequence["hold.Held | None"], made: Made) -> object:
    bound = _bound(_sig_rename, live)
    _no_dir_fd(bound, "src_dir_fd", "dst_dir_fd")
    _renamed(_held(holds, 0, False), _held(holds, 1, False), made)
    return None


def _through_path_rename(live: LiveCall, holds: Sequence["hold.Held | None"], made: Made) -> object:
    target = _bound(_sig_target, live).arguments["target"]
    receiver = _receiver(live)
    _renamed(_held(holds, 0, False), _held(holds, 1, False), made)
    return receiver.with_segments(target)


def _through_touch(live: LiveCall, holds: Sequence["hold.Held | None"], made: Made) -> object:
    bound = _bound(_sig_touch, live)
    mode, exist_ok = bound.arguments.get("mode", 0o666), bound.arguments.get("exist_ok", True)
    held = _held(holds, 0, True)
    if held.error is None and not held.there.nothing:
        if not exist_ok:
            raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), held.path)
        os.utime(f"/proc/self/fd/{held.fd}", None)
        return None
    fd = _opener(held, made, mode)(held.path, os.O_CREAT | os.O_WRONLY)  # raises the walk's error, if it met one
    os.close(fd)
    return None


def _through_listdir(live: LiveCall, holds: Sequence["hold.Held | None"], made: Made) -> object:
    given = _bound(_sig_listdir, live).arguments.get("path")
    names = hold.listdir_through(_held(holds, 0, True))
    if given is not None and isinstance(os.fspath(given), bytes):  # a `bytes` path gets `bytes` names
        return [os.fsencode(name) for name in names]
    return names


def _through_stat(follows: bool) -> Callable[..., object]:
    def through(live: LiveCall, holds: Sequence["hold.Held | None"], made: Made) -> object:
        bound = _bound(_sig_stat if follows else _sig_lstat, live)
        _no_dir_fd(bound, "dir_fd")
        follow = bound.arguments.get("follow_symlinks", True) if follows else False
        return hold.stat_through(_held(holds, 0, bool(follow)))

    return through


def _through_path_stat(follows: bool) -> Callable[..., object]:
    def through(live: LiveCall, holds: Sequence["hold.Held | None"], made: Made) -> object:
        bound = _bound(_sig_path_stat if follows else _sig_none, live)
        follow = bound.arguments.get("follow_symlinks", True) if follows else False
        return hold.stat_through(_held(holds, 0, bool(follow)))

    return through


def _chmod(held: "hold.Held", mode: object) -> None:
    if held.error is not None:
        raise held.error
    if held.fd is None:
        raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), held.path)
    os.chmod(f"/proc/self/fd/{held.fd}", mode)  # type: ignore[arg-type]


def _through_chmod(live: LiveCall, holds: Sequence["hold.Held | None"], made: Made) -> object:
    bound = _bound(_sig_chmod, live)
    _no_dir_fd(bound, "dir_fd")
    if not bound.arguments.get("follow_symlinks", True):
        raise NotThrough("`follow_symlinks` is false")
    _chmod(_held(holds, 0, True), bound.arguments["mode"])
    return None


def _through_path_chmod(live: LiveCall, holds: Sequence["hold.Held | None"], made: Made) -> object:
    bound = _bound(_sig_path_chmod, live)
    if not bound.arguments.get("follow_symlinks", True):
        raise NotThrough("`follow_symlinks` is false")
    _chmod(_held(holds, 0, True), bound.arguments["mode"])
    return None


_THROUGH_FUNCTIONS: dict[object, Callable[..., object]] = {
    builtins.open: _through_open,  # `io.open` is the same object
    os.open: _through_os_open,
    os.remove: _through_remove(False),
    os.unlink: _through_remove(False),
    os.rmdir: _through_remove(True),
    os.mkdir: _through_mkdir,
    os.rename: _through_rename,
    os.replace: _through_rename,
    os.listdir: _through_listdir,
    os.stat: _through_stat(True),
    os.lstat: _through_stat(False),
    os.chmod: _through_chmod,
}
_THROUGH_METHODS: dict[tuple[type, str], Callable[..., object]] = {
    (pathlib.Path, "open"): _through_path_open,
    (pathlib.Path, "read_text"): _through_read_text,
    (pathlib.Path, "read_bytes"): _through_read_bytes,
    (pathlib.Path, "write_text"): _through_write_text,
    (pathlib.Path, "write_bytes"): _through_write_bytes,
    (pathlib.Path, "unlink"): _through_path_unlink,
    (pathlib.Path, "rmdir"): _through_path_rmdir,
    (pathlib.Path, "mkdir"): _through_path_mkdir,
    (pathlib.Path, "rename"): _through_path_rename,
    (pathlib.Path, "replace"): _through_path_rename,
    (pathlib.Path, "touch"): _through_touch,
    (pathlib.Path, "stat"): _through_path_stat(True),
    (pathlib.Path, "lstat"): _through_path_stat(False),
    (pathlib.Path, "chmod"): _through_path_chmod,
}


def _attach_through() -> None:
    for target, through in _THROUGH_FUNCTIONS.items():
        for table in (FUNCTIONS, LOOP_FUNCTIONS):
            if target in table:
                table[target] = replace(table[target], through=through)
    for index, (owner, method, sink) in enumerate(METHODS):
        through = _THROUGH_METHODS.get((owner, method))
        if through is not None:
            METHODS[index] = (owner, method, replace(sink, through=through))


_attach_through()


# ---- lookup
def function_sink(target: object) -> Sink | None:
    """Return the sink for a callable, or `None` if it is not a known resource access.

    The loop's extra entries are looked at first.
    """
    try:
        if target in LOOP_FUNCTIONS:
            return LOOP_FUNCTIONS[target]
        return FUNCTIONS.get(target)
    except TypeError:  # unhashable callable
        return None


def method_sink(receiver: object, name: str) -> Sink | None:
    """Return the sink for `receiver.name(...)`, or `None`."""
    return method_sink_for_type(type(receiver), name)


def method_sink_for_type(receiver_type: type, name: str) -> Sink | None:
    """Return the sink for calling `name` on a value of `receiver_type`, or `None`."""
    for table in (LOOP_METHODS, METHODS):
        for owner, method, sink in table:
            if method == name and issubclass(receiver_type, owner):
                return sink
    return None


#: `operator` functions the twin writes for `os.environ[k]`, `os.environ[k] = v`, `del os.environ[k]`, `k in os.environ`.
_ENVIRON_OPERATORS: dict[object, str] = {
    operator.getitem: "__getitem__",
    operator.setitem: "__setitem__",
    operator.delitem: "__delitem__",
    operator.contains: "__contains__",
}


def live_sink(call: LiveCall) -> tuple[Sink, CallView] | None:
    """The catalogue entry for a call the tool is about to make with real values, and its arguments as
    `Known` values: how a stop names the access it really sees (implementation-plan.md D6, §7.3).

    `call.fn` may be a function, a bound method (`os.environ.get`), or `operator.getitem` with the
    container as the first argument (`os.environ["X"]`).
    Returns `None` for a call that is not a resource access.
    """
    fn = call.fn
    args = tuple(Known(value) for value in call.args)
    kwargs = {key: Known(value) for key, value in call.kwargs.items()}
    for function, method in _ENVIRON_OPERATORS.items():
        if fn is function:
            if not call.args or call.args[0] is not os.environ:
                return None
            sink = method_sink(os.environ, method)
            return None if sink is None else (sink, CallView(args[1:], kwargs, Known(os.environ)))
    sink = function_sink(fn)
    if sink is not None:
        return sink, CallView(args, kwargs)
    receiver = getattr(fn, "__self__", None)
    name = getattr(fn, "__name__", None)
    if receiver is None or isinstance(receiver, types.ModuleType) or not isinstance(name, str):
        return None
    sink = method_sink(receiver, name)
    return None if sink is None else (sink, CallView(args, kwargs, Known(receiver)))


def is_pure_callable(target: object) -> bool:
    """True when the analyzer may run `target` on known values."""
    try:
        if target in IMPURE_EXCEPTIONS:
            return False
        if target in PURE_CALLABLES or target in LOOP_PURE_CALLABLES:
            return True
    except TypeError:
        return False
    return getattr(target, "__module__", None) in PURE_MODULES


def is_pure_method(receiver: object, name: str) -> bool:
    """True when calling `receiver.name(...)` only computes. A `bytearray` counts, but its changing methods do not."""
    if isinstance(receiver, bytearray):
        return name not in MUTATING_METHODS
    if isinstance(receiver, pathlib.PurePath):
        return name in PURE_PATH_METHODS
    if isinstance(receiver, PURE_RECEIVER_TYPES):
        return True
    if isinstance(receiver, (list, dict, set)):
        return name in PURE_CONTAINER_METHODS
    return False


# --------------------------------------------------------------------------- programs run by a tool (loop.md §10)
#: Interpreters whose script the loop reads, analyses and pins (`scripts.analyse_shell`).
POSIX_SHELLS = frozenset({"sh", "dash", "bash", "ash", "ksh"})

#: Where `subprocess` takes `executable` and `shell` by position, for each call that starts a program.
_PROGRAM_POSITIONS = {
    subprocess.run: (None, None),
    subprocess.call: (None, None),
    subprocess.check_call: (None, None),
    subprocess.check_output: (None, None),
    subprocess.Popen: (2, 8),
}

_POPEN = inspect.signature(subprocess.Popen)


def argv_items(args: Value | None) -> list[Value] | None:
    """The items of a command list as values, when the analysis kept them apart or the list is known whole."""
    parts = getattr(args, "parts", None)
    if parts and all(isinstance(p, (Known, Unknown)) for p in parts):
        return list(parts)
    if isinstance(args, Known) and isinstance(args.value, (list, tuple)):
        return [Known(item, args.origin) for item in args.value]
    return None


def is_posix_shell(program: object) -> bool:
    """Whether the program, named as the catalogue names it (symlinks resolved, `PATH` searched), is a POSIX shell."""
    try:
        return os.path.basename(normalize_object("proc", program)) in POSIX_SHELLS
    except (ValueError, TypeError):
        return False


def _is_none(value: Value | None) -> bool:
    return value is None or (isinstance(value, Known) and value.value is None)


def _runs_a_shell_script(call: CallView, executable_index: int | None, shell_index: int | None) -> list[Value] | None:
    """The items of the command list, when the program is a POSIX shell started without `shell=True` and without
    `executable`: `["/bin/sh", script, ...]` or `["sh", "-c", text]`. `None` for anything else."""
    shell = call.arg(shell_index, "shell")
    if not _is_none(shell) and not (isinstance(shell, Known) and not shell.value):
        return None  # `shell=True` (or not known): the shell is not the program
    if not _is_none(call.arg(executable_index, "executable")):
        return None
    items = argv_items(call.arg(0, "args"))
    if not items or not isinstance(items[0], Known) or not isinstance(items[0].value, (str, bytes, os.PathLike)):
        return None
    return items if is_posix_shell(items[0].value) else None


def _plain_text(value: Value) -> str | None:
    if isinstance(value, Known) and isinstance(value.value, (str, bytes, os.PathLike)):
        return os.fsdecode(os.fspath(value.value))
    return None


def script_argument(call: CallView, executable_index: int | None = None, shell_index: int | None = None) -> Value | None:
    """The script a shell is given, `["/bin/sh", script]`: the second item, when it is not an option. An item that is
    not known yet is taken to be a path (the read waits on it, and disappears if it turns out to be an option)."""
    items = _runs_a_shell_script(call, executable_index, shell_index)
    if not items or len(items) < 2:
        return None
    second = items[1]
    if isinstance(second, Known):
        text = _plain_text(second)
        if not text or text.startswith("-"):
            return None
    return second


def command_text(call: CallView, sink_name: str, executable_index: int | None = None, shell_index: int | None = None) -> Value | None:
    """The text a shell runs with `-c`, as a value: the argument of `os.system`, the string of `shell=True`, or the
    third item of `["sh", "-c", text]`. `None` when the call is not one of these."""
    if sink_name == "os.system":
        return call.arg(0, "command")
    shell = call.arg(shell_index, "shell")
    if isinstance(shell, Known) and shell.value and _is_none(call.arg(executable_index, "executable")):
        args = call.arg(0, "args")
        return args if isinstance(args, Known) and isinstance(args.value, str) else None
    items = _runs_a_shell_script(call, executable_index, shell_index)
    if items and len(items) >= 3 and _plain_text(items[1]) == "-c":
        return items[2]
    return None


def _with_script(
    base: Callable[[CallView], list[Access]], executable_index: int | None, shell_index: int | None
) -> Callable[[CallView], list[Access]]:
    """The accesses of a call that starts a program, with the read of its script put first (loop.md §10)."""

    def accesses(call: CallView) -> list[Access]:
        found = base(call)
        script = script_argument(call, executable_index, shell_index)
        return found if script is None else [Access("file", "read", script, role="script"), *found]

    return accesses


def with_pinned_script(live: LiveCall, path: str, fd: int) -> LiveCall:
    """The same call with the script argument (`args[1]`) replaced by `path` and `fd` handed on to the program."""
    args, kwargs = list(live.args), dict(live.kwargs)
    given = args[0] if args else kwargs.get("args")
    if not isinstance(given, (list, tuple)) or len(given) < 2:
        raise NotStepped("the program's arguments are not a list")
    if len(args) > 16:
        raise NotStepped("`pass_fds` is given by position")
    items = list(given)
    items[1] = os.fsencode(path) if isinstance(items[1], bytes) else path
    replaced = tuple(items) if isinstance(given, tuple) else items
    if args:
        args[0] = replaced
    else:
        kwargs["args"] = replaced
    kwargs["pass_fds"] = (*tuple(kwargs.get("pass_fds") or ()), fd)
    return LiveCall(live.fn, tuple(args), kwargs)


# ---- emulating the call with the stepper
def _deliver(data: bytes, name: str) -> None:
    """Output the program wrote that the tool did not capture: it goes to the tool's own `sys.stdout` or `sys.stderr`."""
    stream = getattr(sys, name, None)
    if stream is None or not data:
        return
    try:
        stream.flush()
        buffer = getattr(stream, "buffer", None)
        if buffer is not None:
            buffer.write(data)
            buffer.flush()
        else:
            stream.write(data.decode(errors="replace"))
            stream.flush()
    except (OSError, ValueError):
        pass


def _argv_of(args: object, shell: bool, executable: object) -> list[str]:
    if isinstance(args, (str, bytes, os.PathLike)):
        args = [args]
    try:
        items = [os.fsdecode(os.fspath(a)) for a in args]  # type: ignore[attr-defined,call-overload]
    except TypeError as exc:
        raise NotStepped(f"the arguments are not paths or strings: {exc}") from exc
    if shell:
        items = [os.fsdecode(os.fspath(executable)) if executable else "/bin/sh", "-c", *items]
    elif executable is not None and os.fsdecode(os.fspath(executable)) != (items[0] if items else None):  # type: ignore[call-overload]
        raise NotStepped("`executable` differs from the first argument")
    if not items:
        raise NotStepped("no program")
    return items


def _wait_status(returncode: int | None) -> int:
    """What `os.system` returns: the exit status shifted left by eight bits, or the number of the signal."""
    if returncode is None:
        return 9
    return returncode << 8 if returncode >= 0 else -returncode


_UNSUPPORTED = (
    ("preexec_fn", None), ("start_new_session", False), ("process_group", None), ("user", None), ("group", None),
    ("extra_groups", None), ("umask", -1), ("creationflags", 0), ("startupinfo", None),
)  # fmt: skip


def _emulate(kind: str, live: LiveCall, stepper: "Stepper") -> object:
    """`subprocess.run`, `call`, `check_call`, `check_output` and `os.system`, emulated with `stepper.run`."""
    args, kwargs = list(live.args), dict(live.kwargs)
    if kind == "system":
        command = args[0] if args else kwargs.get("command")
        if not isinstance(command, (str, bytes, os.PathLike)):
            raise NotStepped("the command is not a string")
        stepped = stepper.run(["/bin/sh", "-c", os.fsdecode(os.fspath(command))], env=dict(os.environ), cwd=os.getcwd())
        _deliver(stepped.stdout, "stdout")
        _deliver(stepped.stderr, "stderr")
        return _wait_status(stepped.returncode)
    extras: dict[str, object] = {}
    for name in ("input", "capture_output", "timeout", "check"):
        if name in kwargs and (name == "timeout" or (name in ("input", "capture_output", "check") and kind in ("run", "check_output"))):
            extras[name] = kwargs.pop(name)
    if kind == "check_output" and ("check" in extras or "capture_output" in extras or "stdout" in kwargs):
        raise NotStepped("a call the real function refuses")
    try:
        bound = _POPEN.bind(*args, **kwargs)
    except TypeError as exc:
        raise NotStepped(f"the arguments do not fit: {exc}") from exc
    opt = dict(bound.arguments)
    for name, default in _UNSUPPORTED:
        if opt.get(name, default) != default:
            raise NotStepped(f"`{name}` is given")
    if opt.get("close_fds", True) is False:
        raise NotStepped("`close_fds=False`")
    if set(opt.get("pass_fds") or ()) - set(stepper.own_fds):
        raise NotStepped("`pass_fds` is given")
    PIPE, DEVNULL, STDOUT = subprocess.PIPE, subprocess.DEVNULL, subprocess.STDOUT
    stdin, stdout, stderr = opt.get("stdin"), opt.get("stdout"), opt.get("stderr")
    if extras.get("capture_output"):
        if stdout is not None or stderr is not None:
            raise NotStepped("`capture_output` with `stdout` or `stderr`")
        stdout = stderr = PIPE
    if kind == "check_output":
        stdout = PIPE
    for name, value, allowed in (
        ("stdin", stdin, (None, PIPE, DEVNULL)), ("stdout", stdout, (None, PIPE, DEVNULL)),
        ("stderr", stderr, (None, PIPE, DEVNULL, STDOUT)),
    ):  # fmt: skip
        if not (value is None or (type(value) is int and value in allowed)):
            raise NotStepped(f"`{name}` is a file or a descriptor")
    text = bool(opt.get("text") or opt.get("universal_newlines")) or opt.get("encoding") is not None or opt.get("errors") is not None
    encoding = opt.get("encoding") or (locale.getpreferredencoding(False) if text else None)
    errors = opt.get("errors") or "strict"
    given = extras.get("input")
    if given is not None and stdin is not None:
        raise ValueError("stdin and input arguments may not both be used.")
    data: bytes | None = None
    if given is not None:
        if text and isinstance(given, str):
            data = given.encode(encoding, errors)  # type: ignore[arg-type]
        elif not text and isinstance(given, (bytes, bytearray, memoryview)):
            data = bytes(given)
        else:
            raise NotStepped("`input` is not of the type the call's mode takes")
    environment = opt.get("env")
    environment = dict(os.environ) if environment is None else {os.fsdecode(k): os.fsdecode(v) for k, v in environment.items()}  # type: ignore[attr-defined]
    folder = opt.get("cwd")
    folder = os.getcwd() if folder is None else os.fsdecode(os.fspath(folder))
    argv = _argv_of(opt["args"], bool(opt.get("shell")), opt.get("executable"))
    timeout = extras.get("timeout")
    stepped = stepper.run(
        argv, env=environment, cwd=folder, stdin=data, timeout=timeout, merge_stderr=stderr == STDOUT  # type: ignore[arg-type]
    )

    def decode(raw: bytes) -> object:
        if not text:
            return raw
        return raw.decode(encoding, errors).replace("\r\n", "\n").replace("\r", "\n")  # type: ignore[arg-type]

    captured_out = decode(stepped.stdout) if stdout == PIPE else None
    captured_err = decode(stepped.stderr) if stderr == PIPE else None
    if stdout is None:
        _deliver(stepped.stdout, "stdout")
    if stderr is None:
        _deliver(stepped.stderr, "stderr")
    command = opt["args"]
    if stepped.timed_out:
        raise subprocess.TimeoutExpired(command, timeout or 3600.0, output=stepped.stdout if stdout == PIPE else None,
                                        stderr=stepped.stderr if stderr == PIPE else None)  # fmt: skip
    code = stepped.returncode
    if kind == "call":
        return code
    if kind == "check_call":
        if code:
            raise subprocess.CalledProcessError(code, kwargs.get("args", args[0] if args else command))
        return 0
    if kind == "check_output" or extras.get("check"):
        if code:
            raise subprocess.CalledProcessError(code, command, output=captured_out, stderr=captured_err)
        if kind == "check_output":
            return captured_out
    return subprocess.CompletedProcess(command, code, captured_out, captured_err)


def _perform(kind: str) -> Callable[[LiveCall, "Stepper"], object]:
    def perform(live: LiveCall, stepper: "Stepper") -> object:
        return _emulate(kind, live, stepper)

    return perform


def _program_sinks() -> dict[object, Sink]:
    """The loop's entries for calls that start a program: the script a shell is given is read first, and the calls that
    wait for the program are emulated with the stepper."""
    entries: dict[object, Sink] = {}
    kinds = {
        subprocess.run: "run", subprocess.call: "call", subprocess.check_call: "check_call",
        subprocess.check_output: "check_output", subprocess.Popen: None, os.system: "system",
    }  # fmt: skip
    for function, kind in kinds.items():
        base = FUNCTIONS[function]
        executable_index, shell_index = _PROGRAM_POSITIONS.get(function, (None, None))
        accesses = base.accesses if function is os.system else _with_script(base.accesses, executable_index, shell_index)
        entries[function] = replace(base, accesses=accesses, perform=_perform(kind) if kind is not None else None)
    return entries


LOOP_FUNCTIONS.update(_program_sinks())

#: The calls whose program may be a shell the loop analyses, by the sink's name: where each takes `executable`, `shell`,
#: `cwd` and `env` by position (`None`: by keyword only, as `_program_accesses` reads them).
SHELL_CALLS: dict[str, tuple[int | None, int | None, int | None, int | None]] = {
    "subprocess.run": (None, None, None, None),
    "subprocess.call": (None, None, None, None),
    "subprocess.check_call": (None, None, None, None),
    "subprocess.check_output": (None, None, None, None),
    "subprocess.Popen": (2, 8, 9, 10),
    "os.system": (None, None, None, None),
}


def shell_work(sink: Sink, call: CallView) -> tuple[str, Value] | None:
    """What a shell is asked to run by this call: `("text", value)` for `sh -c <text>` (the argument of `os.system`,
    the string of `shell=True`, `["sh", "-c", text]`), `("script", value)` for `["sh", script]`; `None` otherwise."""
    positions = SHELL_CALLS.get(sink.name)
    if positions is None:
        return None
    executable_index, shell_index = positions[0], positions[1]
    text = command_text(call, sink.name, executable_index, shell_index)
    if text is not None:
        return "text", text
    script = script_argument(call, executable_index, shell_index)
    return ("script", script) if script is not None else None
