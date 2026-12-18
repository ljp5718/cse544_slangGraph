"""What the one session learned, kept on disk for the reviewer and removed when it ends.

Specification: docs/implementation-plan.md §9 and docs/loop.md §3.2, §6 (decisions 21, 22, 30).

There is one session, the life of the engine. The store keeps, in one private
folder:

| file            | holds                                                         |
| --------------- | ------------------------------------------------------------- |
| `permits.cedar` | one permit per yes, and the `call` permits, as Cedar text     |
| `lines.jsonl`   | one manifest line per yes, as fields                          |
| `classes.slp`   | the class blocks declared so far                              |
| `log.jsonl`     | every event the loop logs, strings cut to 200 characters      |

The loop decides from the permits (`permits_text`) and never from the stored
lines: `manifest_text` is for a reviewer and for checking with slangGraph.

No user or session name is ever put in a path. Files are written to a temporary
file in the same folder and renamed, with mode 0600; the folder is 0700.
"""

from __future__ import annotations

import atexit
import json
import os
import re
import shutil
import tempfile
import threading
from collections.abc import Mapping
from pathlib import Path

from .hold import Records
from .judge import permit_text
from .records import Line, Permit
from .runtime_classes import class_declaration
from .vocab import Op

__all__ = ["SessionStore"]

#: A string in a log event is cut to this many characters.
LOG_LIMIT = 200

_FILES = ("permits.cedar", "lines.jsonl", "classes.slp", "log.jsonl")
_CLASS_NAME = re.compile(r"\A\s*class\s+([A-Za-z_][A-Za-z0-9_]*)\s*\{")


def _permit_key(p: Permit) -> tuple:
    return (p.user, p.tool, p.action, p.scope, p.origin)


def _line_key(line: Line) -> tuple:
    return (line.tool, line.cls, line.op, line.obj)


def _cut(value: object) -> object:
    if isinstance(value, str):
        return value if len(value) <= LOG_LIMIT else value[: LOG_LIMIT - 1] + "…"
    if isinstance(value, Mapping):
        return {_cut(str(k)): _cut(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_cut(v) for v in value]
    return value


class SessionStore:
    """The permits, lines, classes and log of the one session.

    It also holds two things that are not written to disk (DESIGN.md decision 40):
    - `records`: what was at each path when a yes was given (`hold.Records`), with the handles that keep the files'
      numbers from being given to other files; let go by `end()`;
    - `one_at_a_time`: the lock a caller takes around a whole call, so that the calls of one session run one after
      another and cannot cross their questions and answers (T3).
    """

    def __init__(self, root: str | os.PathLike | None = None) -> None:
        self._lock = threading.RLock()
        self._temporary = root is None
        if root is None:
            self._root = Path(tempfile.mkdtemp(prefix="unfurl-session-"))
        else:
            self._root = Path(root)
            self._root.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(self._root, 0o700)
        self._permits: list[Permit] = []
        self._lines: list[Line] = []
        self._classes: dict[str, str] = {}
        self._ended = False
        self.records = Records()
        self.one_at_a_time = threading.RLock()
        atexit.register(self.end)

    @property
    def root(self) -> Path:
        return self._root

    # ---- what is stored
    def add(self, permit: Permit, line: Line | None = None) -> None:
        """Store a permit and, if given, a line. A permit or line equal to one stored is ignored.

        Nothing is stored if either is not acceptable (`ValueError`): the permit must render as
        Cedar text, and the line must be an operation of a class of the vocabulary or of a declared class.
        """
        text = permit_text(permit)  # raises ValueError for a value that cannot be written
        with self._lock:
            self._require_open()
            if line is not None and line.cls not in self._classes:
                Op(line.cls, line.op, line.obj)  # raises ValueError for an unknown class or operation
            new_permit = _permit_key(permit) not in {_permit_key(p) for p in self._permits}
            new_line = line is not None and _line_key(line) not in {_line_key(x) for x in self._lines}
            if new_permit:
                self._write("permits.cedar", "\n".join([permit_text(p) for p in self._permits] + [text]))
                self._permits.append(permit)
            if new_line:
                assert line is not None
                rows = [self._row(x) for x in self._lines] + [self._row(line)]
                self._write("lines.jsonl", "".join(json.dumps(r, sort_keys=True) + "\n" for r in rows))
                self._lines.append(line)

    def permits(self) -> tuple[Permit, ...]:
        with self._lock:
            return tuple(self._permits)

    def permits_text(self) -> str:
        """The caller's policy this session built, as Cedar text; `""` when there is none."""
        with self._lock:
            return "\n".join(permit_text(p) for p in self._permits)

    def has_call_permit(self, user: str, tool: str) -> bool:
        with self._lock:
            return any(p.origin == "call" and p.user == user and p.tool == tool for p in self._permits)

    def lines(self, tool: str | None = None) -> tuple[Line, ...]:
        with self._lock:
            return tuple(x for x in self._lines if tool is None or x.tool == tool)

    # ---- classes
    def declare(self, class_block: str) -> None:
        """Keep the text of one `class` block (a domain class, loop.md §11). Declaring it again is ignored."""
        match = _CLASS_NAME.match(class_block)
        if match is None:
            raise ValueError("a class block starts with `class <name> {`")
        name = match.group(1)
        text = class_block if class_block.endswith("\n") else class_block + "\n"
        with self._lock:
            self._require_open()
            have = self._classes.get(name)
            if have == text:
                return
            if have is not None:
                raise ValueError(f"class {name!r} is already declared with a different text")
            self._write("classes.slp", "".join([*self._classes.values(), text]))
            self._classes[name] = text

    def classes_text(self) -> str:
        with self._lock:
            return "".join(self._classes.values())

    def manifest_text(self, tool: str) -> tuple[str, dict[str, str]]:
        """The stored lines of one tool as a manifest, and the bindings of its variables.

        For a reviewer and for checking with slangGraph; the loop never authorizes a call on it.
        """
        with self._lock:
            lines = [x for x in self._lines if x.tool == tool]
            classes = sorted({x.cls for x in lines})
            blocks = "".join(self._classes.get(c) or class_declaration(c) for c in classes)
        bindings: dict[str, str] = {}
        body = ["  runs inprocess"]
        for number, line in enumerate(lines, start=1):
            variable = f"unfurl_{number}"
            bindings[variable] = line.obj
            body.append(f"  {line.cls} {line.op} @{{{variable}}} need")
        body.append("  returns normal")
        return blocks + f"tool {tool} {{\n" + "\n".join(body) + "\n}\n", bindings

    # ---- the log
    def log(self, event: Mapping[str, object]) -> None:
        """Append one JSON line. A string value is cut to 200 characters. After `end()` it does nothing."""
        line = json.dumps(_cut(dict(event)), default=str, sort_keys=True) + "\n"
        with self._lock:
            if self._ended:
                return
            flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
            fd = os.open(self._root / "log.jsonl", flags, 0o600)
            try:
                os.fchmod(fd, 0o600)
                os.write(fd, line.encode("utf-8"))
            finally:
                os.close(fd)

    # ---- the end
    def end(self) -> None:
        """Remove everything the session kept, on disk and in memory. Calling it again does nothing.

        A temporary folder is removed whole. A folder the caller gave is not: only the four files
        written here are removed, and the folder if that leaves it empty.
        """
        with self._lock:
            if self._ended:
                return
            self._ended = True
            self._permits = []
            self._lines = []
            self._classes = {}
            self.records.close()
            try:
                atexit.unregister(self.end)
            except Exception:  # pragma: no cover
                pass
            if self._temporary:
                shutil.rmtree(self._root, ignore_errors=True)
                return
            for name in _FILES:
                try:
                    os.unlink(self._root / name)
                except FileNotFoundError:
                    pass
            try:
                self._root.rmdir()
            except OSError:
                pass  # not empty: it holds something that is not ours

    # ---- internals
    def _require_open(self) -> None:
        if self._ended:
            raise RuntimeError("the session has ended")

    @staticmethod
    def _row(line: Line) -> dict[str, str]:
        return {"tool": line.tool, "cls": line.cls, "op": line.op, "obj": line.obj, "where": line.where}

    def _write(self, name: str, text: str) -> None:
        """Replace one file: write a temporary file in the same folder, then rename it over."""
        fd, temp = tempfile.mkstemp(prefix=f".{name}.", dir=self._root)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                os.fchmod(handle.fileno(), 0o600)
                handle.write(text)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp, self._root / name)
        except BaseException:
            try:
                os.unlink(temp)
            except FileNotFoundError:
                pass
            raise
