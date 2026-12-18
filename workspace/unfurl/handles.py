"""Name a resource that was opened before the call, without touching it (docs/loop.md §8).

A file object, a socket or an SQLite connection can reach the tool through an argument, a module
global or a closure variable. The analysis did not see it opened, so it asks the object itself what
it is attached to:

- a file: the kernel's own name for the descriptor, `/proc/self/fd/N`;
- a socket: the peer's address, or the socket's own address if it is not connected;
- an SQLite connection: the `main` row of `PRAGMA database_list`. The probe of 2026-12-07 showed that
  this query makes no read system call: naming the database is not an access to it.

`name_of(obj)` gives `(class, name)`: `("file", path)`, `("net", endpoint)` or `("db", database file)`;
`None` when the object cannot be named (a pipe, a terminal-less descriptor, an in-memory database, a
closed object, a socket that is neither connected nor bound).
"""

from __future__ import annotations

import io
import os
import socket
import sqlite3
import tempfile


def _is_file_like(obj: object) -> bool:
    if isinstance(obj, io.IOBase):
        return True
    # `tempfile.NamedTemporaryFile` wraps the real file object.
    return isinstance(getattr(obj, "file", None), io.IOBase) and isinstance(obj, tempfile._TemporaryFileWrapper)  # noqa: SLF001


def is_resource_object(obj: object) -> bool:
    """True for an object `name_of` may be able to name: a file object, a socket, a connection or a cursor."""
    return isinstance(obj, (socket.socket, sqlite3.Connection, sqlite3.Cursor)) or _is_file_like(obj)


def name_of(obj: object) -> tuple[str, str] | None:
    """`(class, canonical name)` of the resource an open object is attached to, or `None`."""
    try:
        if isinstance(obj, socket.socket):
            return _socket_name(obj)
        if isinstance(obj, sqlite3.Cursor):
            return _database_name(obj.connection)
        if isinstance(obj, sqlite3.Connection):
            return _database_name(obj)
        if _is_file_like(obj):
            return _file_name(obj)
    except Exception:  # noqa: BLE001 - a closed object, a foreign thread, a descriptor that went away
        return None
    return None


def is_private_database(obj: object) -> bool:
    """True for an SQLite connection or cursor whose `main` database is not a file (`:memory:`, or the empty name).

    Such a database is private to the process, not an outside resource, so what goes through it is not an access.
    """
    try:
        if isinstance(obj, sqlite3.Cursor):
            obj = obj.connection
        if not isinstance(obj, sqlite3.Connection):
            return False
        for _, schema, path in obj.execute("PRAGMA database_list").fetchall():
            if schema == "main":
                return not path
    except Exception:  # noqa: BLE001 - a closed connection
        return False
    return False


def _file_name(obj: object) -> tuple[str, str] | None:
    descriptor = obj.fileno()  # type: ignore[attr-defined]
    target = os.readlink(f"/proc/self/fd/{descriptor}")
    # A pipe is `pipe:[123]`, a socket `socket:[123]`; a file that was deleted gets a ` (deleted)` suffix.
    if not os.path.isabs(target) or target.endswith(" (deleted)"):
        return None
    return ("file", target)


def _socket_name(obj: socket.socket) -> tuple[str, str] | None:
    for ask in (obj.getpeername, obj.getsockname):
        try:
            address = ask()
        except OSError:
            continue
        name = _address_name(obj.family, address)
        if name is not None:
            return ("net", name)
    return None


def _address_name(family: int, address: object) -> str | None:
    if family == socket.AF_UNIX:
        if isinstance(address, (str, bytes)) and address:
            text = os.fsdecode(address)
            return None if text.startswith("\0") else "unix:" + text  # an abstract name is not a path
        return None  # an unnamed socket (one end of a `socketpair`)
    if isinstance(address, tuple) and len(address) >= 2:
        host, port = address[0], address[1]
        if host in ("", None) or not isinstance(port, int):
            return None
        return f"{str(host).lower()}:{port}"
    return None


def _database_name(connection: sqlite3.Connection) -> tuple[str, str] | None:
    for _, schema, path in connection.execute("PRAGMA database_list").fetchall():
        if schema == "main":
            return ("db", path) if path else None  # an in-memory or private temporary database has no file
    return None
