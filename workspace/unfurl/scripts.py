"""What a shell script will do, read from its pinned text (docs/loop.md §10, docs/loop-examples.md E7).

A script is code in a file. The engine reads it with permission first (decision 3), then calls `analyse_shell` on the
text it read. The records join the analysis of the tool that runs the script, and the interpreter runs the same bytes
(`pinned_path`, loop.md §4).

```python
records = analyse_shell("cp /srv/in/daily.csv /srv/out/daily.csv\\necho 'hook done' >> /var/log/hooks.log\\n",
                        script="/srv/hooks/nightly.sh", interpreter="/bin/sh", env={"PATH": "/usr/bin:/bin"}, cwd="/srv")
# proc::exec /usr/bin/cp, file::read /srv/in/daily.csv, file::write /srv/out/daily.csv, file::write /var/log/hooks.log
```

What is read, and how:
- Simple commands, `;` and newlines, `&&`, `||`, `|`, `&`, comments, single and double quotes, backslash escapes,
  `$NAME`, `${NAME}`, `${NAME:-word}`, `~`, `NAME=value` assignments, `export`, `cd`, and the redirections
  `>`, `>>`, `<`, `n>`, `n>>`, `&>`, `>|`, `n>&m`. The scanner is written here, not taken from `shlex`: a record
  needs the line and column of its command, and `shlex` gives neither.
- A command is a program unless it is a shell builtin. A program gets a `proc::exec` record (its path found in
  `env["PATH"]`, resolved the way `vocab.normalize_object("proc", ...)` does) whose context is the argument list as
  JSON. A command in the table (`cp mv rm cat mkdir touch ls tee`, and the file tests of `test` and `[`) also gets
  the accesses it makes. Any other command gets an `unknown::code` record for its own effects.
- Order is the order the shell does things: the redirections of a command first (the shell opens them before it
  starts the program), then the `proc::exec`, then the accesses of the program.
- What cannot be read becomes one `unknown::code` record named `script:first-last` with the reason as its context:
  functions, loops, `if`, `case`, subshells and groups (one record for the whole block), `$(...)`, backticks, `eval`,
  `.`, here-documents, globs (expanding one would touch the file system), a variable that is not set, a word the
  analysis could not read. After such a place, the variables it may have set and the folder it may have changed are
  unknown, and a later use of them is unknown too.

`&&` and `||`: the right side gets `when = {c = true}` (`&&`) or `{c = false}` (`||`), and the function returns the
`Cond` `c` too, placed just before the right side. `c` is "the left side exits with status 0". For a program it reads
the left command's `proc::exec` record (the exit status is that access's result); for `true`, `false` and `:` it has
its value; for anything else it reads `RUN`. `a && b || c` is `(a && b) || c`: the second condition is about the
whole list and reads `RUN`.

Left out, and stated here so nobody has to guess: `set -e` and `exit` (an access after one is still listed, never
pruned), `trap`, aliases, `export` as an `env::write`, what a pipeline does with its data, and a `cp` or `mv` whose
destination is an existing folder given without a trailing `/` (telling needs a `stat`, and nothing is touched during
analysis: it is taken as the file `dst`).
"""

from __future__ import annotations

import fcntl
import json
import os
import posixpath
import re
import shutil
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

from .records import RUN, Access, After, Cond, Expr, Is, Site, Where
from .vocab import INTERNAL_DEVICES, normalize_object

__all__ = ["analyse_shell", "pinned_path"]

_POSIX_SHELLS = frozenset({"sh", "dash", "bash", "ash", "ksh", "zsh", "busybox"})

#: Builtins with no effect on a resource.
_QUIET_BUILTINS = frozenset(
    {"echo", "printf", "cd", "test", "[", "true", "false", ":", "export", "unset", "set", "shift", "exit", "pwd",
     "read", "umask", "wait", "return", "readonly", "local", "type", "hash", "getopts", "break", "continue",
     "alias", "unalias", "times", "ulimit"}
)  # fmt: skip

#: Builtins that run something the analysis cannot see; the reason goes in the record.
_RUNS_CODE = {
    "eval": "eval runs a text built at run time",
    "exec": "exec replaces the shell with another program",
    "command": "command runs another program",
    "builtin": "builtin runs another command",
    "trap": "trap runs commands later",
    "source": "a sourced script is not walked",
    ".": "a sourced script is not walked",
}

_OPENERS = {"if": "fi", "for": "done", "while": "done", "until": "done", "case": "esac", "{": "}"}
_AFTER_KEYWORDS = frozenset({"then", "do", "else", "elif", "if", "while", "until", "{", "!", "in"})
_BLOCK_NAMES = {
    "if": "an `if` statement",
    "for": "a `for` loop",
    "while": "a `while` loop",
    "until": "an `until` loop",
    "case": "a `case` statement",
    "{": "a command group",
    "(": "a subshell",
    "function": "a shell function definition",
}

_FILE_TESTS = frozenset({"-e", "-f", "-d", "-r", "-w", "-x", "-s", "-L", "-h", "-O", "-G", "-b", "-c", "-p", "-S"})
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_ASSIGN = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)=")
_GLOB = re.compile(r"[*?]|\[.+\]")
_NOT_A_FILE = frozenset({"/dev/stdout", "/dev/stderr", "/dev/stdin", "/dev/tty", "/dev/fd"})


class _Unreadable(Exception):
    """A word or a command the analysis cannot read: the reason goes in an `unknown::code` record."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


# --------------------------------------------------------------------------- scanning
@dataclass(frozen=True)
class _Lit:
    text: str
    quoted: bool


@dataclass(frozen=True)
class _Var:
    name: str
    default: str | None  # the word after `:-`, or None
    colon: bool
    quoted: bool


@dataclass(frozen=True)
class _Bad:
    reason: str


Atom = _Lit | _Var | _Bad


@dataclass
class _Tok:
    kind: str  # "word", "op" or "nl"
    text: str
    line: int
    col: int
    end_line: int
    end_col: int
    atoms: tuple = ()
    fd: int | None = None
    heredoc: bool = False

    @property
    def plain(self) -> str | None:
        """The text of a word that is one unquoted literal, such as a keyword; else None."""
        if self.kind == "word" and len(self.atoms) == 1 and isinstance(self.atoms[0], _Lit) and not self.atoms[0].quoted:
            return self.atoms[0].text
        return None


class _Scanner:
    def __init__(self, text: str) -> None:
        self.text = text
        self.n = len(text)
        self.starts = [0]
        for i, ch in enumerate(text):
            if ch == "\n":
                self.starts.append(i + 1)
        self.toks: list[_Tok] = []
        self.pending: list[tuple[_Tok, str, bool]] = []

    def pos(self, i: int) -> tuple[int, int]:
        lo, hi = 0, len(self.starts) - 1
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if self.starts[mid] <= i:
                lo = mid
            else:
                hi = mid - 1
        return lo + 1, i - self.starts[lo]

    def tok(self, kind: str, text: str, a: int, b: int, **kw: object) -> _Tok:
        line, col = self.pos(a)
        end_line, end_col = self.pos(b)
        t = _Tok(kind, text, line, col, end_line, end_col, **kw)  # type: ignore[arg-type]
        self.toks.append(t)
        return t

    def scan(self) -> list[_Tok]:
        text, n = self.text, self.n
        i = 0
        while i < n:
            c = text[i]
            if c == "\n":
                self.tok("nl", "\n", i, i + 1)
                i += 1
                i = self.read_heredocs(i)
            elif c in " \t\r":
                i += 1
            elif c == "\\" and text[i + 1 : i + 2] == "\n":
                i += 2
            elif c == "#":
                while i < n and text[i] != "\n":
                    i += 1
            elif c in ";&|()<>":
                i = self.operator(i)
            else:
                i = self.word(i)
        return self.toks

    def operator(self, i: int) -> int:
        text = self.text
        for op in ("<<-", "&>>", "<<<", "&&", "||", ";;", ">>", "<&", ">&", "<>", ">|", "&>", "<<"):
            if text.startswith(op, i):
                break
        else:
            op = text[i]
        end = i + len(op)
        fd = None
        before = self.toks[-1] if self.toks else None
        if op[0] in "<>" and before is not None and before.kind == "word" and before.plain is not None:
            digits = before.plain
            line, col = self.pos(i)
            if digits.isdigit() and (before.end_line, before.end_col) == (line, col):
                fd = int(digits)
                self.toks.pop()
                i = self.starts[before.line - 1] + before.col
        t = self.tok("op", op, i, end, fd=fd)
        if op in ("<<", "<<-"):
            # the delimiter is the next word (it stays in the token list as the redirection's target); the body
            # follows the end of this line
            j = end
            while j < self.n and self.text[j] in " \t":
                j += 1
            if j >= self.n or self.text[j] in "\n;&|()<>":
                return end  # no delimiter: nothing to read
            k = self.word(j)
            self.pending.append((t, re.sub(r"""['"\\]""", "", self.text[j:k]), op == "<<-"))
            t.heredoc = True
            end = k
        return end

    def read_heredocs(self, i: int) -> int:
        for _tok, delimiter, strip in self.pending:
            while i < self.n:
                nl = self.text.find("\n", i)
                stop = self.n if nl < 0 else nl
                line = self.text[i:stop]
                i = stop + 1 if nl >= 0 else self.n
                if (line.lstrip("\t") if strip else line) == delimiter:
                    break
        self.pending = []
        return i

    def word(self, i: int) -> int:
        text, n = self.text, self.n
        start = i
        atoms: list[Atom] = []
        buf: list[str] = []

        def flush(quoted: bool = False) -> None:
            if buf:
                atoms.append(_Lit("".join(buf), quoted))
                buf.clear()

        if text[i] == "~":
            j = i + 1
            while j < n and text[j] not in " \t\r\n;&|()<>/\"'\\$`":
                j += 1
            if j == i + 1:
                atoms.append(_Var("HOME", None, False, True))
                i += 1
            else:
                atoms.append(_Bad(f"`{text[i:j]}` is a home folder of another user"))
                i = j
        while i < n:
            c = text[i]
            if c in " \t\r\n;&|()<>":
                break
            if c == "'":
                j = text.find("'", i + 1)
                j = n if j < 0 else j
                flush()
                atoms.append(_Lit(text[i + 1 : j], True))
                i = j + 1
            elif c == '"':
                flush()
                i = self.double(i + 1, atoms)
            elif c == "\\":
                if text[i + 1 : i + 2] == "\n":
                    i += 2
                elif i + 1 < n:
                    flush()
                    atoms.append(_Lit(text[i + 1], True))
                    i += 2
                else:
                    i += 1
            elif c == "$":
                flush()
                atom, i = self.dollar(i, quoted=False)
                if atom is not None:
                    atoms.append(atom)
                else:
                    buf.append("$")
            elif c == "`":
                flush()
                j = text.find("`", i + 1)
                atoms.append(_Bad("command substitution with backticks"))
                i = n if j < 0 else j + 1
            else:
                buf.append(c)
                i += 1
        flush()
        merged: list[Atom] = []
        for atom in atoms:
            if merged and isinstance(atom, _Lit) and isinstance(merged[-1], _Lit) and atom.quoted == merged[-1].quoted:
                merged[-1] = _Lit(merged[-1].text + atom.text, atom.quoted)
            else:
                merged.append(atom)
        self.tok("word", text[start:i], start, i, atoms=tuple(merged))
        return i

    def double(self, i: int, atoms: list[Atom]) -> int:
        """Scan inside double quotes from `i`; return the index after the closing quote."""
        text, n = self.text, self.n
        buf: list[str] = []

        def flush() -> None:
            atoms.append(_Lit("".join(buf), True))
            buf.clear()

        while i < n:
            c = text[i]
            if c == '"':
                flush()
                return i + 1
            if c == "\\" and text[i + 1 : i + 2] in ('"', "$", "`", "\\", "\n"):
                if text[i + 1] != "\n":
                    buf.append(text[i + 1])
                i += 2
            elif c == "$":
                atom, j = self.dollar(i, quoted=True)
                if atom is None:
                    buf.append("$")
                else:
                    flush()
                    atoms.append(atom)
                i = j
            elif c == "`":
                flush()
                j = text.find("`", i + 1)
                atoms.append(_Bad("command substitution with backticks"))
                i = n if j < 0 else j + 1
            else:
                buf.append(c)
                i += 1
        flush()
        return n

    def dollar(self, i: int, *, quoted: bool) -> tuple[Atom | None, int]:
        """The expansion that starts at `text[i] == "$"`: (atom, index after it); atom None for a lone `$`."""
        text, n = self.text, self.n
        nxt = text[i + 1 : i + 2]
        if nxt == "(":
            depth, j = 0, i + 1
            while j < n:
                if text[j] == "(":
                    depth += 1
                elif text[j] == ")":
                    depth -= 1
                    if depth == 0:
                        break
                j += 1
            what = "arithmetic expansion" if text[i + 2 : i + 3] == "(" else "command substitution"
            return _Bad(what), min(j + 1, n)
        if nxt == "{":
            j = text.find("}", i + 2)
            if j < 0:
                return _Bad("an unterminated `${`"), n
            inner = text[i + 2 : j]
            m = _NAME.fullmatch(inner)
            if m:
                return _Var(inner, None, False, quoted), j + 1
            m = re.fullmatch(r"([A-Za-z_][A-Za-z0-9_]*)(:?)-([^$`'\"\\]*)", inner)
            if m:
                return _Var(m.group(1), m.group(3), m.group(2) == ":", quoted), j + 1
            return _Bad(f"the parameter expansion `${{{inner}}}`"), j + 1
        m = _NAME.match(text, i + 1)
        if m:
            return _Var(m.group(0), None, False, quoted), m.end()
        if nxt == "0":
            return _Var("0", None, False, quoted), i + 2
        if nxt and (nxt.isdigit() or nxt in "@*#?$!-"):
            return _Bad(f"the special parameter `${nxt}`"), i + 2
        return None, i + 1


# --------------------------------------------------------------------------- parsing
@dataclass
class _Simple:
    words: list[_Tok] = field(default_factory=list)
    redirects: list[tuple[_Tok, _Tok | None]] = field(default_factory=list)
    first: _Tok | None = None
    last: _Tok | None = None


@dataclass
class _Block:
    first: _Tok
    last: _Tok
    reason: str
    tokens: list[_Tok]
    name: str | None = None  # a function definition


_Unit = _Simple | _Block


@dataclass
class _Pipeline:
    units: list[_Unit]


@dataclass
class _AndOr:
    items: list[tuple[str | None, _Pipeline, _Tok | None]]  # (connector before it, pipeline, the connector's token)


_RESERVED = frozenset({"then", "else", "elif", "fi", "do", "done", "esac", "}", "in"})
_TERMINATORS = frozenset({";", "&", "&&", "||", "|", ";;", "(", ")"})


class _Parser:
    def __init__(self, toks: list[_Tok]) -> None:
        self.toks = toks
        self.p = 0

    def peek(self) -> _Tok | None:
        return self.toks[self.p] if self.p < len(self.toks) else None

    def parse(self) -> list[_AndOr]:
        lists: list[_AndOr] = []
        while self.p < len(self.toks):
            t = self.toks[self.p]
            if t.kind == "nl" or (t.kind == "op" and t.text in (";", "&", ";;")):
                self.p += 1
                continue
            lists.append(self.and_or())
        return lists

    def and_or(self) -> _AndOr:
        items: list[tuple[str | None, _Pipeline, _Tok | None]] = [(None, self.pipeline(), None)]
        while True:
            t = self.peek()
            if t is not None and t.kind == "op" and t.text in ("&&", "||"):
                self.p += 1
                while self.peek() is not None and self.peek().kind == "nl":  # type: ignore[union-attr]
                    self.p += 1
                items.append((t.text, self.pipeline(), t))
                continue
            return _AndOr(items)

    def pipeline(self) -> _Pipeline:
        units = [self.unit()]
        while True:
            t = self.peek()
            if t is not None and t.kind == "op" and t.text == "|":
                self.p += 1
                while self.peek() is not None and self.peek().kind == "nl":  # type: ignore[union-attr]
                    self.p += 1
                units.append(self.unit())
                continue
            return _Pipeline(units)

    def unit(self) -> _Unit:
        t = self.peek()
        if t is None:  # a dangling `&&` at the end of the text
            raise _Unreadable("the script ends after an operator")
        if t.kind == "op" and t.text == "(":
            return self.block(self.p, "(")
        word = t.plain if t.kind == "word" else None
        if word in _OPENERS or word == "function":
            return self.block(self.p, word)  # type: ignore[arg-type]
        if word == "!":
            self.p += 1
            inner = self.simple()
            return _Block(t, inner.last or t, "a negated command", [t, *inner.words], None)
        if (
            word is not None
            and self.p + 2 < len(self.toks)
            and self.toks[self.p + 1].text == "("
            and self.toks[self.p + 2].text == ")"
        ):
            return self.block(self.p, "(", name=word, skip=3)
        if word in _RESERVED:
            raise _Unreadable(f"`{word}` without its statement")
        return self.simple()

    def simple(self) -> _Simple:
        cmd = _Simple()
        while self.p < len(self.toks):
            t = self.toks[self.p]
            if t.kind == "nl" or (t.kind == "op" and t.text in _TERMINATORS):
                break
            self.p += 1
            if t.kind == "op":  # a redirection: its target is the next word
                target = None
                if self.p < len(self.toks) and self.toks[self.p].kind == "word":
                    target = self.toks[self.p]
                    self.p += 1
                cmd.redirects.append((t, target))
                cmd.last = target or t
            else:
                cmd.words.append(t)
                cmd.last = t
            cmd.first = cmd.first or t
        if cmd.first is None:
            raise _Unreadable("an empty command")
        return cmd

    def block(self, start: int, opener: str, *, name: str | None = None, skip: int = 0) -> _Block:
        """Consume one compound command (an `if`, a loop, `{ }`, `( )`, a function definition) from `start`."""
        toks = self.toks
        first = toks[start]
        i = start + skip
        while i < len(toks) and toks[i].kind == "nl" and skip:
            i += 1
        if name is None and opener == "function" and i + 1 < len(toks):
            name = toks[i + 1].plain
            i += 2
            if i < len(toks) and toks[i].text == "(":  # `function f() {`
                i += 2
        stack: list[str] = []
        at_command = True
        begun = False
        last = first
        while i < len(toks):
            t = toks[i]
            word = t.plain if t.kind == "word" else None
            if t.kind == "nl" or (t.kind == "op" and t.text in (";", "&&", "||", "|", "&", ";;")):
                at_command = True
            elif t.kind == "op" and t.text == "(":
                if not (stack and stack[-1] == "esac"):
                    stack.append(")")
                begun = True
                at_command = True
            elif t.kind == "op" and t.text == ")":
                if stack and stack[-1] == ")":
                    stack.pop()
                at_command = False
            elif word is not None and at_command and word in _OPENERS:
                stack.append(_OPENERS[word])
                begun = True
                at_command = word != "case" and word != "for"
            elif word is not None and at_command and stack and word == stack[-1]:
                stack.pop()
                at_command = False
            else:
                at_command = word in _AFTER_KEYWORDS if word is not None else False
            last = t
            i += 1
            if begun and not stack:
                break
        reason = _BLOCK_NAMES.get(opener, "a compound command")
        if name is not None:
            reason = f"the definition of the shell function `{name}`"
        if begun and stack:
            reason += " that is not closed"
        # redirections and the like after the closing word belong to the block
        while i < len(toks) and not (toks[i].kind == "nl" or (toks[i].kind == "op" and toks[i].text in _TERMINATORS)):
            last = toks[i]
            i += 1
        self.p = i
        return _Block(first, last, reason, toks[start:i], name)


# --------------------------------------------------------------------------- state
@dataclass
class _State:
    script: str
    vars: dict[str, str]
    cwd: str | None
    cwd_reason: str = ""
    unknown_vars: dict[str, str] = field(default_factory=dict)
    everything: str = ""  # set once something may have changed every variable and the folder
    functions: dict[str, tuple[int, set[str], bool, bool]] = field(default_factory=dict)

    def lookup(self, name: str) -> str | None:
        if name == "0":
            return self.script
        if self.everything:
            raise _Unreadable(f"`${name}` may have been changed: {self.everything}")
        if name in self.unknown_vars:
            raise _Unreadable(f"`${name}` has a value the analysis could not read: {self.unknown_vars[name]}")
        return self.vars.get(name)

    def assign(self, name: str, value: str) -> None:
        self.vars[name] = value
        self.unknown_vars.pop(name, None)

    def forget(self, name: str, reason: str) -> None:
        self.vars.pop(name, None)
        self.unknown_vars[name] = reason

    def apply_taint(self, names: set[str], cwd: bool, everything: bool, reason: str) -> None:
        for name in names:
            self.forget(name, reason)
        if cwd:
            self.cwd, self.cwd_reason = None, reason
        if everything:
            self.everything = reason
            self.cwd, self.cwd_reason = None, reason


def _taint_of(tokens: Iterable[_Tok]) -> tuple[set[str], bool, bool]:
    """What a stretch of code we do not walk may change: variables it assigns, the folder, everything."""
    names: set[str] = set()
    cwd = everything = False
    prev = ""
    for t in tokens:
        word = t.plain if t.kind == "word" else None
        if t.kind == "word":
            first = t.atoms[0] if t.atoms else None
            if isinstance(first, _Lit) and not first.quoted:
                m = _ASSIGN.match(first.text)
                if m:
                    names.add(m.group(1))
            if word in ("cd", "pushd", "popd"):
                cwd = True
            if word in ("eval", ".", "source", "unset"):
                everything = True
            if prev in ("for", "read") and word and _NAME.fullmatch(word):
                names.add(word)
            prev = word or ""
        else:
            prev = ""
    return names, cwd, everything


# --------------------------------------------------------------------------- the table
#: command -> the short flags it may have (each one is a letter without an argument)
_FLAGS: dict[str, frozenset[str]] = {
    "cp": frozenset("fpvniuT"),
    "mv": frozenset("fvniuT"),
    "rm": frozenset("frRvidI"),
    "cat": frozenset("nbsvETAu"),
    "mkdir": frozenset("pv"),
    "touch": frozenset("cam"),
    "ls": frozenset("laA1htrSFiskd"),
    "tee": frozenset("ai"),
}
_TABLE = frozenset(_FLAGS)
#: Commands whose paths are entry actions (delete, rename, make a folder): the last name is not followed (decision 40).
_ENTRY_COMMANDS = frozenset({"rm", "mv", "mkdir", "rmdir"})


def _operands(command: str, args: list[str]) -> list[str]:
    """The operands of `command` once its flags are read; raises `_Unreadable` for a flag it does not model."""
    allowed = _FLAGS[command]
    operands: list[str] = []
    done = False
    for arg in args:
        if done or arg == "-" or not arg.startswith("-"):
            operands.append(arg)
        elif arg == "--":
            done = True
        elif arg.startswith("--"):
            raise _Unreadable(f"the option `{arg}` of {command} is not modelled")
        else:
            for letter in arg[1:]:
                if letter not in allowed:
                    raise _Unreadable(f"the option `-{letter}` of {command} is not modelled")
    return operands


def _pairs(command: str, operands: list[str]) -> list[tuple[str, str]]:
    if len(operands) < 2:
        raise _Unreadable(f"{command} needs a source and a destination")
    *sources, dest = operands
    if len(sources) == 1 and not dest.endswith("/"):
        return [(sources[0], dest)]
    return [(s, posixpath.join(dest, posixpath.basename(s.rstrip("/")))) for s in sources]


def _table(command: str, args: list[str]) -> list[tuple[str, str]]:
    """The accesses a table command makes: a list of (action, path as written)."""
    operands = _operands(command, args)
    if command == "cp":
        return [a for s, d in _pairs("cp", operands) for a in (("file::read", s), ("file::write", d))]
    if command == "mv":
        return [a for s, d in _pairs("mv", operands) for a in (("file::delete", s), ("file::write", d))]
    if command == "rm":
        return [("file::delete", p) for p in operands]
    if command == "cat":
        return [("file::read", p) for p in operands if p != "-"]
    if command in ("mkdir", "touch"):
        return [("file::write", p) for p in operands]
    if command == "ls":
        return [("file::list", p) for p in (operands or ["."])]
    return [("file::write", p) for p in operands]  # tee


# --------------------------------------------------------------------------- the walk
class _Walk:
    def __init__(
        self,
        script: str,
        state: _State,
        after: Where | None,
    ) -> None:
        self.script = script
        self.state = state
        self.base = frozenset({After(after)}) if after is not None else frozenset()
        self.out: list[Access | Cond] = []
        self.site: Site | None = None
        self.part = 0
        self.when: frozenset = self.base

    # -- emitting
    def begin(self, first: _Tok, last: _Tok, when: frozenset) -> None:
        self.site = Site(self.script, first.line, first.col, last.end_line, last.end_col)
        self.part = 0
        self.when = when

    def access(self, action: str, resource: str, context: Expr | None = None, follow: bool = True) -> Where:
        assert self.site is not None
        where = Where(self.site, part=self.part)
        self.part += 1
        self.out.append(Access(where, action, Expr.of(resource), context, self.when, follow=follow))
        return where

    def unknown(self, reason: str, lines: tuple[int, int] | None = None) -> None:
        assert self.site is not None
        a, b = lines or (self.site.line, self.site.end_line)
        self.access("unknown::code", f"{os.path.basename(self.script)}:{a}-{b}", Expr.of(reason))

    # -- words
    def expand(self, word: _Tok, *, split: bool = True) -> list[str]:
        fields: list[str] = []
        cur: str | None = None

        def push() -> None:
            nonlocal cur
            if cur is not None:
                fields.append(cur)
            cur = None

        for atom in word.atoms:
            if isinstance(atom, _Bad):
                raise _Unreadable(atom.reason)
            if isinstance(atom, _Lit):
                if not atom.quoted and _is_glob(atom.text):
                    raise _Unreadable(f"the pattern `{atom.text}` is a glob, and expanding it would touch the file system")
                cur = (cur or "") + atom.text
                continue
            value = self.state.lookup(atom.name)
            if atom.default is not None and (value is None or (atom.colon and value == "")):
                value = atom.default
            if value is None:
                raise _Unreadable(f"the variable `{atom.name}` is not set")
            if atom.quoted or not split:
                cur = (cur or "") + value
                continue
            if _is_glob(value):
                raise _Unreadable(f"the value of `${atom.name}` has a glob character")
            if value[:1].isspace():
                push()
            parts = value.split()
            for part in parts[:-1]:
                cur = (cur or "") + part
                push()
            if parts:
                cur = (cur or "") + parts[-1]
                if value[-1].isspace():
                    push()
        push()
        if not split:
            return ["".join(fields)] if fields else [""]
        return fields

    def path(self, text: str, follow: bool = True) -> str:
        if not os.path.isabs(text):
            if self.state.cwd is None:
                raise _Unreadable(f"the folder is not known here: {self.state.cwd_reason}")
            text = os.path.join(self.state.cwd, text)
        try:
            return normalize_object("file", text, follow=follow)
        except ValueError as exc:
            raise _Unreadable(f"`{text}` does not name a file ({exc})") from exc

    def program(self, name: str, path_var: str | None) -> str:
        if os.sep in name:
            if not os.path.isabs(name):
                if self.state.cwd is None:
                    raise _Unreadable(f"the folder is not known here: {self.state.cwd_reason}")
                name = os.path.join(self.state.cwd, name)
            return os.path.realpath(name)
        found = shutil.which(name, path=path_var) if path_var is not None else None
        return os.path.realpath(found) if found else name

    # -- one command
    def simple(self, cmd: _Simple, when: frozenset) -> Expr:
        """Walk one simple command; return what its exit status is, as the test of a `Cond`."""
        assert cmd.first is not None and cmd.last is not None
        self.begin(cmd.first, cmd.last, when)
        text = f"`{_source(self, cmd)}` exits with status 0"
        problems: list[str] = []
        # leading assignments
        words = list(cmd.words)
        assigns: list[tuple[str, _Tok]] = []
        while words:
            first = words[0].atoms[0] if words[0].atoms else None
            m = _ASSIGN.match(first.text) if isinstance(first, _Lit) and not first.quoted else None
            if m is None:
                break
            assigns.append((m.group(1), words.pop(0)))
        # redirections come first: the shell opens them before the program starts
        args: list[str] = []
        args_known = True
        for index, w in enumerate(words):
            try:
                args += self.expand(w)
            except _Unreadable as exc:
                problems.append(exc.reason)
                if index == 0:  # the program itself is not known
                    words = []
                    break
                args_known = False
        if words and not args:
            words = []
        name = args[0] if args else None
        echoed = self.echo_text(name, args) if name == "echo" else None
        shown = f"<output of `{' '.join(args)}`>" if args else "<output of the command>"
        for op, target in cmd.redirects:
            problems += self.redirect(op, target, echoed if echoed is not None else shown, name, args)
        if assigns and not words:
            for var, word in assigns:
                try:
                    atoms = word.atoms
                    head = atoms[0]
                    assert isinstance(head, _Lit)
                    rest = _Tok(word.kind, word.text, word.line, word.col, word.end_line, word.end_col,
                                (_Lit(head.text[len(var) + 1 :], head.quoted), *atoms[1:]))  # fmt: skip
                    self.state.assign(var, self.expand(rest, split=False)[0])
                except _Unreadable as exc:
                    self.state.forget(var, exc.reason)
                    problems.append(exc.reason)
            return self.finish(text, problems, None, None)
        if name is None:
            return self.finish(text, problems, None, None)
        status = self.command(name, args, assigns, problems, args_known)
        return self.finish(text, problems, status, name)

    def finish(self, text: str, problems: list[str], status: Where | None, name: str | None) -> Expr:
        for reason in problems:
            self.unknown(reason)
        if name in ("true", ":"):
            return Expr(text, True)
        if name == "false":
            return Expr(text, False)
        return Expr.wait(text, {status if status is not None else RUN})

    def echo_text(self, name: str | None, args: list[str]) -> str | None:
        rest = args[1:]
        newline = True
        if rest and rest[0] == "-n":
            newline, rest = False, rest[1:]
        if any(a.startswith("-") and set(a[1:]) <= set("neE") and len(a) > 1 for a in rest[:1]) or any("\\" in a for a in rest):
            return None
        return " ".join(rest) + ("\n" if newline else "")

    def redirect(self, op: _Tok, target: _Tok | None, data: str, name: str | None, args: list[str]) -> list[str]:
        problems: list[str] = []
        kind = op.text
        if op.heredoc:
            return ["a here-document is not read"]
        if kind in ("<<<",):
            return ["a here-string is not read"]
        if kind == "<>":
            return ["a read-write redirection `<>` is not read"]
        if target is None:
            return [f"the redirection `{kind}` has no target"]
        try:
            fields = self.expand(target, split=False)
            raw = fields[0]
            if kind in (">&", "<&") and (raw.isdigit() or raw == "-"):
                return []
            if raw in _NOT_A_FILE:
                return []
            resource = self.path(raw)
            stderr = op.fd == 2
            if kind in (">", ">>", ">|", "&>", "&>>", ">&"):
                if ("write", resource) in INTERNAL_DEVICES:
                    return []
                text = "<standard error of the command>" if stderr else data
                if kind in ("&>", "&>>", ">&"):
                    text = "<output and errors of the command>"
                self.access("file::write", resource, Expr.of(text))
            elif kind == "<":
                if ("read", resource) in INTERNAL_DEVICES:
                    return []
                self.access("file::read", resource)
            else:
                problems.append(f"the redirection `{kind}` is not read")
        except _Unreadable as exc:
            problems.append(exc.reason)
        return problems

    def command(self, name: str, args: list[str], assigns: list[tuple[str, _Tok]], problems: list[str], args_known: bool) -> Where | None:
        state = self.state
        if name in state.functions:
            line, names, cwd, everything = state.functions[name]
            problems.append(f"`{name}` is a shell function defined at line {line}")
            state.apply_taint(names, cwd, everything, f"function `{name}` may have changed it")
            return None
        if name in _RUNS_CODE:
            problems.append(_RUNS_CODE[name])
            if name in ("source", "."):
                if len(args) > 1:
                    try:
                        self.access("file::read", self.path(args[1]))
                    except _Unreadable as exc:
                        problems.append(exc.reason)
            state.apply_taint(set(), False, True, f"`{name}` runs code that was not read")
            return None
        if name in _QUIET_BUILTINS:
            if args_known:
                self.builtin(name, args, problems)
            else:  # an argument it could not read: what the builtin changes is not known
                state.apply_taint(set(), name == "cd", name in ("export", "unset", "read"), f"`{name}` was given a word that could not be read")
            return None
        # a program
        path_var = state.vars.get("PATH") if not state.everything and "PATH" not in state.unknown_vars else None
        for var, word in assigns:
            if var == "PATH":
                try:
                    path_var = self.expand(_value_of(word), split=False)[0]
                except _Unreadable:
                    path_var = None
        try:
            resource = self.program(name, path_var)
        except _Unreadable as exc:
            problems.append(exc.reason)
            return None
        if args_known:
            context = Expr.of(json.dumps(args, ensure_ascii=False))
        else:
            context = Expr.of("<arguments not read>")
        where = self.access("proc::exec", resource, context)
        if not args_known:
            pass  # the reason was recorded when the argument was expanded
        elif name in _TABLE:
            try:
                for action, raw in _table(name, args[1:]):
                    follow = name not in _ENTRY_COMMANDS
                    target = self.path(raw, follow)
                    data = Expr.of("<standard input of tee>") if name == "tee" else None
                    self.access(action, target, data, follow)
            except _Unreadable as exc:
                problems.append(exc.reason)
        else:
            problems.append(f"the effects of `{name}` are not modelled")
        return where

    def builtin(self, name: str, args: list[str], problems: list[str]) -> None:
        state = self.state
        rest = args[1:]
        if name == "cd":
            target = rest[0] if rest else state.vars.get("HOME")
            if target is None or target == "-" or len(rest) > 1:
                state.cwd, state.cwd_reason = None, "`cd` with a target the analysis cannot read"
                problems.append(state.cwd_reason)
                return
            try:
                state.cwd = self.path(target)
                state.cwd_reason = ""
            except _Unreadable as exc:
                state.cwd, state.cwd_reason = None, exc.reason
                problems.append(exc.reason)
        elif name == "export":
            for arg in rest:
                m = _ASSIGN.match(arg)
                if m:
                    state.assign(m.group(1), arg[m.end() :])
        elif name == "unset":
            for arg in rest:
                state.forget(arg, "it was unset")
        elif name == "read":
            for arg in rest:
                if _NAME.fullmatch(arg):
                    state.forget(arg, "`read` sets it from input")
        elif name in ("test", "["):
            for i, arg in enumerate(rest[:-1]):
                if arg in _FILE_TESTS and (i == 0 or rest[i - 1] in ("!", "(", "-a", "-o")):
                    try:
                        self.access("file::stat", self.path(rest[i + 1]))
                    except _Unreadable as exc:
                        problems.append(exc.reason)


def _is_glob(text: str) -> bool:
    return _GLOB.search(text) is not None


def _source(walk: _Walk, cmd: _Simple) -> str:
    return " ".join(t.text for t in cmd.words) if cmd.words else "an assignment"


def _value_of(word: _Tok) -> _Tok:
    head = word.atoms[0]
    assert isinstance(head, _Lit)
    cut = head.text.index("=") + 1
    return _Tok(word.kind, word.text, word.line, word.col, word.end_line, word.end_col,
                (_Lit(head.text[cut:], head.quoted), *word.atoms[1:]))  # fmt: skip


def analyse_shell(
    text: str,
    *,
    script: str,
    interpreter: str,
    env: Mapping[str, str],
    cwd: str,
    after: Where | None = None,
) -> list[Access | Cond]:
    """The accesses a POSIX shell script makes, in program order, read from its text.

    `text` is the script as the engine read it (decision 3). `script` names it in `Where` and in the `unknown::code`
    records; `interpreter` is the program that runs it (a script for anything but a POSIX shell is one unknown record);
    `env` is the environment it runs with (`$NAME` and `PATH` come from it); `cwd` is the folder it starts in.
    `after` is the access that starts the interpreter: every record is `after` it, because the script's accesses
    happen once the interpreter runs.

    Returns `Access` records, and `Cond` records for `&&` and `||` (the module docstring says how). Never touches the
    file system beyond resolving the symlinks of a name. Never raises for a script it cannot read.
    """
    name = os.path.basename(interpreter)
    base_when = frozenset({After(after)}) if after is not None else frozenset()
    lines = text.count("\n") + (0 if text.endswith("\n") or not text else 1)
    whole = Site(script, 1, 0, max(lines, 1), 0)
    if name not in _POSIX_SHELLS:
        return [
            Access(
                Where(whole),
                "unknown::code",
                Expr.of(f"{os.path.basename(script)}:1-{max(lines, 1)}"),
                Expr.of(f"the interpreter `{interpreter}` is not a POSIX shell"),
                base_when,
            )
        ]
    state = _State(script, dict(env), cwd if os.path.isabs(cwd) else None, "the starting folder is not absolute")
    walk = _Walk(script, state, after)
    try:
        lists = _Parser(_Scanner(text).scan()).parse()
    except _Unreadable as exc:
        return [Access(Where(whole), "unknown::code", Expr.of(f"{os.path.basename(script)}:1-{max(lines, 1)}"),
                       Expr.of(f"the script could not be parsed: {exc.reason}"), base_when)]  # fmt: skip
    for listing in lists:
        _walk_list(walk, listing)
    return walk.out


def _walk_list(walk: _Walk, listing: _AndOr) -> None:
    previous: Expr | None = None  # the status of everything to the left
    condition: Where | None = None
    required: frozenset = walk.base
    for index, (connector, pipeline, token) in enumerate(listing.items):
        if connector is not None and token is not None:
            assert previous is not None
            where = Where(Site(walk.script, token.line, token.col, token.end_line, token.end_col))
            walk.out.append(Cond(where, previous))
            condition = where
            required = walk.base | {Is(condition, connector == "&&")}
        status: Expr | None = None
        for unit in pipeline.units:
            status = _walk_unit(walk, unit, required)
        simple_left = index == 0 and len(pipeline.units) == 1 and isinstance(pipeline.units[0], _Simple)
        if simple_left and status is not None:
            previous = status
        else:
            first = _first_token(pipeline.units[0])
            previous = Expr.wait(f"the list up to `{first.text}...` exits with status 0", {RUN})


def _first_token(unit: _Unit) -> _Tok:
    return unit.first  # type: ignore[return-value]


def _walk_unit(walk: _Walk, unit: _Unit, when: frozenset) -> Expr | None:
    if isinstance(unit, _Simple):
        return walk.simple(unit, when)
    walk.begin(unit.first, unit.last, when)
    walk.unknown(f"{unit.reason} is not walked")
    names, cwd, everything = _taint_of(unit.tokens)
    if unit.name is not None:
        walk.state.functions[unit.name] = (unit.first.line, names, cwd, everything)
    else:
        walk.state.apply_taint(names, cwd, everything, f"{unit.reason} at line {unit.first.line} may have changed it")
    return None


# --------------------------------------------------------------------------- pinning
def pinned_path(text: bytes) -> tuple[str, int]:
    """An in-memory copy of a script that an interpreter can run: `("/dev/fd/<n>", n)`.

    The bytes go into a sealed `memfd` (no one can change them afterwards). The interpreter is started with the path
    as its argument and the descriptor passed on, so that the path means the same thing in the child:

    ```python
    path, fd = pinned_path(text)
    try:
        subprocess.run(["/bin/sh", path], pass_fds=(fd,))
    finally:
        os.close(fd)
    ```

    The caller owns the descriptor and closes it. Each open of `/dev/fd/<n>` starts at the beginning of the same bytes,
    whatever happened to the file the text was read from.
    """
    fd = os.memfd_create("unfurl-pinned-script", os.MFD_ALLOW_SEALING)
    try:
        view = memoryview(text)
        while view:
            view = view[os.write(fd, view) :]
        fcntl.fcntl(fd, fcntl.F_ADD_SEALS, fcntl.F_SEAL_WRITE | fcntl.F_SEAL_GROW | fcntl.F_SEAL_SHRINK | fcntl.F_SEAL_SEAL)
    except BaseException:
        os.close(fd)
        raise
    return f"/dev/fd/{fd}", fd

