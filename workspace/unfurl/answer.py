"""Who answers a question: a person on standard input, or a fixed rule in tests.

Specification: docs/loop.md §3.1 and docs/implementation-plan.md §15.

Two rules matter here:

- The default is no. An empty line, end of input, anything that is not `y` or
  `yes`, and a failure to read, all answer no.
- A name in the question comes from a file the tool read, so it can say
  anything. `describe` shows every name and datum with control characters
  escaped, so a name cannot draw a line that looks like part of the prompt.

`AlwaysYes` is chosen in code, never from an environment variable.
"""

from __future__ import annotations

import sys
import threading
from collections.abc import Callable, Iterable
from typing import Protocol, TextIO, runtime_checkable

from .records import Answer, Question

__all__ = ["Answerer", "StdinAnswerer", "AlwaysYes", "Scripted", "describe"]

#: A datum shown in a question is cut to this many characters.
CONTEXT_LIMIT = 200

#: Characters other than the ASCII controls that can move the cursor or reorder text on a terminal:
#: the line and paragraph separators, and the bidirectional controls.
_INVISIBLE = frozenset("  ‎‏؜") | {chr(c) for c in range(0x202A, 0x202F)} | {
    chr(c) for c in range(0x2066, 0x206A)
}


#: One question is printed and answered at a time in the process: two askers never interleave a prompt and an answer
#: (T3, decision 40). The calls of one session already run one at a time; this holds across sessions too.
_ASKING = threading.Lock()


@runtime_checkable
class Answerer(Protocol):
    def ask(self, question: Question) -> Answer: ...


def _escape(text: object) -> str:
    """The text with every control character written out: `\\xNN` below 0x20, at 0x7f and the C1 range."""
    out: list[str] = []
    for ch in str(text):
        code = ord(ch)
        if code < 0x20 or 0x7F <= code <= 0x9F:
            out.append(f"\\x{code:02x}")
        elif ch in _INVISIBLE:
            out.append(f"\\u{code:04x}")
        else:
            out.append(ch)
    return "".join(out)


def _cut(text: str, limit: int = CONTEXT_LIMIT) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def describe(question: Question) -> str:
    """The question as it is printed: one line per access, then the prompt. There is no final newline."""
    who = question.who
    lines = [
        f"[unfurl] {_escape(question.tool)} ({_escape(who.user)}, session {_escape(who.session)}) wants to:"
    ]
    for access in question.accesses:
        line = f"    {_escape(access.op)} {_escape(access.cls)} {_escape(access.resource)}        {_escape(access.where)}"
        if access.context is not None:
            line += f"; data: {_cut(_escape(access.context))}"
        lines.append(line)
    if question.note:
        lines.append(f"    note: {_cut(_escape(question.note))}")
    lines.append("  Allow for this session? [y/N]")
    return "\n".join(lines)


class StdinAnswerer:
    """Prints the question and reads one line. Only `y` or `yes` (any case) is a yes."""

    def __init__(self, stdin: TextIO | None = None, stdout: TextIO | None = None) -> None:
        self._stdin = stdin
        self._stdout = stdout

    def ask(self, question: Question) -> Answer:
        stdin = self._stdin if self._stdin is not None else sys.stdin
        stdout = self._stdout if self._stdout is not None else sys.stdout
        try:
            with _ASKING:
                stdout.write(describe(question) + " ")
                stdout.flush()
                line = stdin.readline()
                if not line.endswith("\n"):
                    stdout.write("\n")  # end of input, or an answer that was not echoed
                    stdout.flush()
        except (OSError, ValueError):  # no terminal, a closed stream
            return Answer(False)
        except UnicodeError:
            return Answer(False)
        return Answer(line.strip().lower() in ("y", "yes"))


class AlwaysYes:
    """Says yes to every question. For development and tests; chosen in code only."""

    def ask(self, question: Question) -> Answer:
        return Answer(True)


class Scripted:
    """Says yes except where told otherwise.

    `noes` is a predicate on the question, or the names to refuse: given strings,
    a question gets no if any of its accesses has `str(access.resource)` or
    `str(access.where)` among them.
    """

    def __init__(self, noes: Callable[[Question], bool] | Iterable[str]) -> None:
        if callable(noes):
            self._no: Callable[[Question], bool] = noes
        else:
            names = frozenset([noes] if isinstance(noes, str) else noes)
            self._no = lambda q: any(str(a.resource) in names or str(a.where) in names for a in q.accesses)

    def ask(self, question: Question) -> Answer:
        return Answer(not self._no(question))
