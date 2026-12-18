"""What the one session learned, kept on disk for the reviewer and removed when it ends.

Specification: docs/implementation-plan.md §9 and docs/loop.md §3.2, §6 (decisions 21, 22, 30).

There is one session, the life of the engine. The store keeps, in one private
folder of its own, always new and named with the session's start time
(`<root>-<YYYYmmdd>-<HHMMSS>`, or `unfurl-session-<YYYYmmdd>-<HHMMSS>-<random>`
in the temporary folder; DESIGN.md decision 42), everything it records:

| file              | holds                                                         |
| ----------------- | ------------------------------------------------------------- |
| `permits.cedar`   | one permit per yes, and the `call` permits, as Cedar text     |
| `lines.jsonl`     | one manifest line per yes, as fields                          |
| `classes.slp`     | the class blocks declared so far                              |
| `log.jsonl`       | every event the loop logs, strings cut to 200 characters      |
| `performed.jsonl` | one line per access performed, as it is performed (dec. 41)   |
| `artifacts/`      | slangGraph's Cedar files of each call (`loop_executor`)       |

The loop decides from the permits (`permits_text`) and never from the stored
lines: `manifest_text` is for a reviewer and for checking with slangGraph.

When something went wrong in the session (`note_trouble`), or the program ends
with an uncaught exception, `end()` keeps the folder for review instead of
removing it (DESIGN.md decision 41).

No user or session name is ever put in a path. Files are written to a temporary
file in the same folder and renamed, with mode 0600; the folder is 0700.
"""

from __future__ import annotations

import atexit
import contextvars
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import time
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

#: Whether a store keeps its folder when something went wrong (decision 41), unless it is told otherwise. The test
#: suite turns it off (`tests/__init__.py`), so that its many failing calls leave no folders behind.
KEEP_ON_ERROR = True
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


def _new_folder(name: Path) -> Path:
    """A new folder `<name>-<YYYYmmdd>-<HHMMSS>`, with `-2`, `-3`, ... when that name is taken (decision 42).

    It is made by one `mkdir`, which fails when the name exists: a session never writes into a folder that was there
    before, and `name` itself is never written to.
    """
    name = Path(os.path.abspath(name))
    if not name.name:
        raise ValueError("a session folder needs a name, not a root directory")
    name.parent.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    number = 1
    while True:
        folder = name.with_name(f"{name.name}-{stamp}" + (f"-{number}" if number > 1 else ""))
        try:
            folder.mkdir(mode=0o700)
        except FileExistsError:
            number += 1
            continue
        return folder


def _outside_any_watch(write: object, *args: object) -> object:
    """Run one of the store's own writes in an empty context. The monitor watches one context
    (`monitor.Monitor.activate`), and the store's files are the engine's, never the tool's: a write made while a
    tool's call is watched must not be seen as the tool's, nor refused by an enforcing monitor (decision 41; the same
    escape as `failure_analysis._Outside`)."""
    return contextvars.Context().run(write, *args)  # type: ignore[arg-type]


class SessionStore:
    """The permits, lines, classes and log of the one session.

    It also holds two things that are not written to disk (DESIGN.md decision 40):
    - `records`: what was at each path when a yes was given (`hold.Records`), with the handles that keep the files'
      numbers from being given to other files; let go by `end()`;
    - `one_at_a_time`: the lock a caller takes around a whole call, so that the calls of one session run one after
      another and cannot cross their questions and answers (T3).
    """

    def __init__(self, root: str | os.PathLike | None = None, *, keep_on_error: bool | None = None) -> None:
        """`root` names the session's folder; the folder made is always new: `<root>-<YYYYmmdd>-<HHMMSS>`
        (decision 42). With no `root`, it is `unfurl-session-<YYYYmmdd>-<HHMMSS>-<random>` in the temporary folder.
        `store.root` is the folder made."""
        #: Keep the folder at `end()` when something went wrong (decision 41); `None` means `KEEP_ON_ERROR`.
        self.keep_on_error = KEEP_ON_ERROR if keep_on_error is None else keep_on_error
        #: The first thing that went wrong, if anything did (`note_trouble`).
        self.trouble: str | None = None
        self._calls = 0
        self._lock = threading.RLock()
        if root is None:
            self._root = Path(tempfile.mkdtemp(prefix=f"unfurl-session-{time.strftime('%Y%m%d-%H%M%S')}-"))
        else:
            self._root = _new_folder(Path(root))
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

    # ---- the log, and what was performed (decision 41)
    def log(self, event: Mapping[str, object]) -> None:
        """Append one JSON line. A string value is cut to 200 characters. After `end()` it does nothing."""
        self._append("log.jsonl", event)

    def performed(self, entry: Mapping[str, object]) -> None:
        """Append one access performed to `performed.jsonl`, the moment it is performed. Same rules as `log`."""
        self._append("performed.jsonl", entry)

    def next_call(self) -> int:
        """The number of the call that starts now: 1, 2, ... in this session."""
        with self._lock:
            self._calls += 1
            return self._calls

    def note_trouble(self, reason: str) -> None:
        """Something went wrong (decision 41): `end()` will keep the folder. The first reason is the one kept."""
        with self._lock:
            if self.trouble is None:
                self.trouble = reason

    def _append(self, name: str, event: Mapping[str, object]) -> None:
        """One JSON line, appended at once: a program that dies later leaves it written."""
        line = json.dumps(_cut(dict(event)), default=str, sort_keys=True) + "\n"
        with self._lock:
            if self._ended:
                return
            _outside_any_watch(self._append_line, name, line)

    def _append_line(self, name: str, line: str) -> None:
        flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(self._root / name, flags, 0o600)
        try:
            os.fchmod(fd, 0o600)
            os.write(fd, line.encode("utf-8"))
        finally:
            os.close(fd)

    # ---- the end
    def end(self) -> None:
        """Remove everything the session kept, on disk and in memory. Calling it again does nothing.

        The folder is the session's own (decision 42), so it is removed whole, `artifacts/` included.

        When something went wrong (`note_trouble`, or the program is ending with an uncaught exception) and
        `keep_on_error` is on, the files stay for review: a `kept` event is logged and the folder's path is
        printed on standard error (decision 41). What is in memory is let go either way.
        """
        with self._lock:
            if self._ended:
                return
            uncaught = getattr(sys, "last_exc", None)  # set only when the program ends with an uncaught exception
            if uncaught is not None:
                self.note_trouble(f"the program ended with {type(uncaught).__name__}: {uncaught}")
            keep = self.keep_on_error and self.trouble is not None
            if keep:
                self.log({"event": "kept", "reason": self.trouble})
            self._ended = True
            self._permits = []
            self._lines = []
            self._classes = {}
            self.records.close()
            try:
                atexit.unregister(self.end)
            except Exception:  # pragma: no cover
                pass
            if keep:
                print(f"unfurl: the session's files are kept for review in {self._root} ({self.trouble})", file=sys.stderr)
                return
            shutil.rmtree(self._root, ignore_errors=True)

    # ---- internals
    def _require_open(self) -> None:
        if self._ended:
            raise RuntimeError("the session has ended")

    @staticmethod
    def _row(line: Line) -> dict[str, str]:
        return {"tool": line.tool, "cls": line.cls, "op": line.op, "obj": line.obj, "where": line.where}

    def _write(self, name: str, text: str) -> None:
        """Replace one file: write a temporary file in the same folder, then rename it over."""
        _outside_any_watch(self._replace, name, text)

    def _replace(self, name: str, text: str) -> None:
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
