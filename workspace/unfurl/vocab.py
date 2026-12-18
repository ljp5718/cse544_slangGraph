"""The resource vocabulary: which classes and operations the engine knows.

A resource is anything outside the tool's own Python values that a call reads
or changes: a file, an environment variable, a network endpoint, a program, a
database, code loaded at run time. This module is the one place that names the
kinds, so the analyzer, the run-time monitor and the generated slangGraph
classes all use the same words.
"""

from __future__ import annotations

import os
import shutil
import urllib.parse
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ClassSpec:
    """One resource class: its operations and how its objects are named."""

    name: str
    operations: tuple[str, ...]
    object_kind: str
    read_only: frozenset[str]
    doc: str


VOCAB: dict[str, ClassSpec] = {
    spec.name: spec
    for spec in (
        ClassSpec(
            "file",
            ("read", "write", "delete", "list", "stat"),
            "path",
            frozenset({"read", "list", "stat"}),
            "A file or directory, named by its absolute path with symlinks resolved.",
        ),
        ClassSpec(
            "env",
            ("read", "write"),
            "name",
            frozenset({"read"}),
            "One environment variable, named by its name.",
        ),
        ClassSpec(
            "net",
            ("connect", "listen", "send", "recv"),
            "endpoint",
            frozenset({"recv"}),
            "A network endpoint, named `host:port` with the host in lower case, or `unix:<path>` for a "
            "Unix-domain socket. `send` and `recv` go through a connected socket (loop.md §9).",
        ),
        ClassSpec(
            "proc",
            ("exec",),
            "program",
            frozenset(),
            "A program started as a new process, named by its path when it can be found.",
        ),
        ClassSpec(
            "db",
            ("open", "read", "write"),
            "database",
            frozenset({"read"}),
            "A SQLite database file, named like a file. `read` is a statement that only reads (`SELECT`), "
            "`write` any other statement; both go through a connection (loop.md §8).",
        ),
        ClassSpec(
            "code",
            ("exec",),
            "source",
            frozenset(),
            "Python code that only exists at run time (`eval`, `exec`, a module loaded by path).",
        ),
        ClassSpec(
            "socket",
            ("create",),
            "kind",
            frozenset(),
            "A new socket, named by its kind: `unix/stream`, `inet/stream`, `inet6/dgram`, `packet/raw`, "
            "`netlink/raw`, ... (decision 8). What it reaches is named later, by `net::connect`.",
        ),
        ClassSpec(
            "unknown",
            ("call", "code"),
            "code",
            frozenset(),
            "Code the analysis could not follow (decision 16): `call` is a function it does not model, named "
            "by its full name (`zlib.compress`); `code` is a region it could not walk, named `file:first-last`.",
        ),
    )
}

#: Classes whose objects are themselves code: what they go on to touch is not
#: visible from the tool's source.
CODE_CLASSES = frozenset({"proc", "code"})

#: Device files that hold nothing of anyone's: not resources. The monitor treats them as internal too.
INTERNAL_DEVICES = frozenset(
    {("read", "/dev/null"), ("write", "/dev/null"), ("read", "/dev/urandom"), ("read", "/dev/random")}
)

_DEFAULT_PORTS = {"http": 80, "https": 443, "ftp": 21, "ws": 80, "wss": 443}


@dataclass(frozen=True, slots=True, order=True)
class Op:
    """One class-level operation on one object, such as `file::read /data/a.txt`."""

    cls: str
    op: str
    obj: str

    def __post_init__(self) -> None:
        spec = VOCAB.get(self.cls)
        if spec is None:
            raise ValueError(f"unknown resource class: {self.cls!r}")
        if self.op not in spec.operations:
            raise ValueError(f"class {self.cls!r} has no operation {self.op!r}")

    def __str__(self) -> str:
        return f"{self.cls}::{self.op} {self.obj}"


def endpoint_from_url(url: str) -> str:
    """Return `host:port` for a URL, using the scheme's default port if none is given."""
    parts = urllib.parse.urlsplit(url)
    if not parts.hostname:
        raise ValueError(f"URL has no host: {url!r}")
    port = parts.port or _DEFAULT_PORTS.get(parts.scheme.lower())
    if port is None:
        raise ValueError(f"URL has no port and an unknown scheme: {url!r}")
    return f"{parts.hostname.lower()}:{port}"


def normalize_object(cls: str, raw: object, follow: bool = True) -> str:
    """Turn the value a tool passed to a sink into the canonical name of the object.

    Paths are resolved with `os.path.realpath` alone: it follows symlinks before
    it applies `..`, as the kernel does. Collapsing `..` first (`abspath`) named
    `link/../a.txt` as `a.txt` although the kernel opens the file next to the
    link's target (found 2026-12-07).

    Raises `ValueError` when the value cannot name an object of that class.
    Normalizing a path asks the file system about symlinks; it does not open
    the file.

    `follow` says whether the last part of a path is followed when it is a
    symbolic link. It is `True` for a content action (read, write, list, stat,
    run). It is `False` for an entry action (create, delete, rename, make a
    folder or a link): such a call changes one line of a folder and never
    follows the last name, so the name is the resolved folder plus the last
    name as given (decision 40, T2). A path that ends in `/`, `.` or `..`
    has no last name to keep and is named as if `follow` were `True`.
    """
    if cls in ("file", "db"):
        if cls == "db" and raw == ":memory:":
            return ":memory:"
        if isinstance(raw, int) or raw is None:
            raise ValueError("a file descriptor or None does not name a file")
        text = os.fsdecode(os.fspath(raw))  # type: ignore[arg-type]
        if not text:
            raise ValueError("empty path")
        if not follow:
            head, last = os.path.split(text)
            if last not in ("", ".", ".."):
                return os.path.join(os.path.realpath(head or os.curdir), last)
        return os.path.realpath(text)
    if cls == "env":
        if not isinstance(raw, str) or not raw:
            raise ValueError("an environment variable name must be a non-empty string")
        return raw
    if cls == "net":
        if isinstance(raw, str) and raw.startswith("unix:"):
            return "unix:" + os.path.realpath(raw[len("unix:"):])
        if isinstance(raw, tuple) and len(raw) >= 2:
            host, port = raw[0], raw[1]
            return f"{str(host).lower()}:{int(port)}"
        if isinstance(raw, str) and "://" in raw:
            return endpoint_from_url(raw)
        if isinstance(raw, str) and raw.count(":") == 1:
            host, port = raw.split(":")
            return f"{host.lower()}:{int(port)}"
        raise ValueError(f"cannot read a network endpoint from {raw!r}")
    if cls == "proc":
        program = raw[0] if isinstance(raw, (list, tuple)) and raw else raw
        if not isinstance(program, (str, bytes, os.PathLike)) or not program:
            raise ValueError("a program must be a non-empty string or path")
        text = os.fsdecode(os.fspath(program))
        if os.sep in text:
            return os.path.realpath(text)
        found = shutil.which(text)
        return os.path.realpath(found) if found else text
    if cls == "code":
        return str(raw) if raw else "<dynamic>"
    if cls in ("socket", "unknown"):
        text = str(raw) if raw is not None else ""
        if not text:
            raise ValueError(f"an empty {cls} name")
        return text
    raise ValueError(f"unknown resource class: {cls!r}")
