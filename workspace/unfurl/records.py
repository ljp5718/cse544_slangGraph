"""The shared types of the loop, and everything derived from them.

Specification: docs/loop.md §2 and §3 (decisions 27-37), and
docs/implementation-plan.md §2 and §5.

The analysis outputs a sequence `S` in program order (an `Analysis`). Each item
is one of three tuples:

- `Access`  ⟨where, action, resource, context, when⟩
- `Cond`    ⟨where, test⟩
- `Exit`    ⟨where, when⟩

`known` maps the `where` of every access performed so far to its `Result`.
Everything else is computed here from `S` and `known`, never stored:
`needs`, `waits`, `hops`, `ready`, `pruned` and `released`.

The engine never reads ahead (DESIGN.md decision 39): a read is performed when the tool reaches it,
in program order. So a question that needs a read waits until the tool has performed that read.

Nothing in this module touches a resource. It is the vocabulary that the
analysis (`specialize.analyse`), the decision plane (`decide.py`) and the
execution plane (`execute.py`) share.
"""

from __future__ import annotations

import os
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from enum import Enum


# --------------------------------------------------------------------------- markers
class _Missing:
    """The value of an expression the analysis does not have."""

    _instance: "_Missing | None" = None

    def __new__(cls) -> "_Missing":
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __repr__(self) -> str:
        return "MISSING"

    def __bool__(self) -> bool:
        return False

    def __reduce__(self) -> str:
        return "MISSING"


#: The value of an expression the analysis does not have yet.
MISSING = _Missing()

#: A mark in `Expr.reads`: the value is one only the running tool has (the clock, a random number,
#: a result the catalogue cannot snapshot). It is known at the access's own stop, and nowhere earlier.
RUN = "run"

#: In `Where.item`: a template record that stands for every pass of a loop whose items are not known yet.
EVERY = -1

#: Operations that only return information and change nothing (docs/implementation-plan.md §1).
READ_OPERATIONS = frozenset({"read", "list", "stat", "recv"})

#: Reads the engine may perform itself when the tool reaches them, and hand the tool a pinned copy of (step 7 of
#: `execute.Execution._stop`), because doing them by name gives the tool's answer. A read through a handle
#: (`after @n`) is never among them.
REPEATABLE = frozenset({"file::read", "file::list", "file::stat", "env::read"})

#: Socket kinds whose create is asked together with the connect, bind or send that uses it (loop.md §9).
JOINED_SOCKET_KINDS = frozenset({"unix/stream", "unix/dgram", "inet/stream", "inet/dgram", "inet6/stream", "inet6/dgram"})


class Refused(BaseException):
    """Raised inside the tool at a stop once the call is refused (implementation-plan.md §2.7).

    It derives from `BaseException`, not `Exception`, so that an ordinary
    `except Exception` in the tool does not catch it.
    """

    def __init__(self, reason: str = "") -> None:
        super().__init__(reason)
        self.reason = reason


# --------------------------------------------------------------------------- places
@dataclass(frozen=True, slots=True, order=True)
class Site:
    """One node of the tool's syntax tree: a start and an end position (D8).

    Two calls can start at the same column (`os.path.basename(p).upper()`), so
    the end position is part of the identity.
    """

    file: str
    line: int
    col: int
    end_line: int
    end_col: int

    def __str__(self) -> str:
        return f"{os.path.basename(self.file)}:{self.line}"


@dataclass(frozen=True, slots=True, order=True)
class Where:
    """The name of an item of `S`: a site, the call sites that led to it, the loop passes, and a part.

    - `via`: the call sites of helper functions the analysis walked into, outermost first.
    - `item`: one entry per enclosing loop (`for`, `while`, comprehension), outermost first; each is
      the pass number counted from 1, or `EVERY` in a template record.
    - `part`: the index of this access among the accesses one call makes (`shutil.copy` reads one file
      and writes another at one site), counted from 0.
    """

    site: Site
    via: tuple[Site, ...] = ()
    item: tuple[int, ...] = ()
    part: int = 0

    def __str__(self) -> str:
        text = str(self.site)
        if self.item:
            passes = ".".join("each" if i == EVERY else str(i) for i in self.item)
            text += f", item {passes}"
        if self.part:
            text += f", part {self.part + 1}"
        return text

    @property
    def template(self) -> bool:
        """True for a record that stands for every pass of a loop not unrolled yet."""
        return EVERY in self.item

    def covers(self, other: "Where") -> bool:
        """True if `other` is this place, or one pass of this template."""
        if (self.site, self.via, self.part) != (other.site, other.via, other.part):
            return False
        if len(self.item) != len(other.item):
            return False
        return all(mine in (EVERY, theirs) for mine, theirs in zip(self.item, other.item))


# --------------------------------------------------------------------------- expressions
@dataclass(frozen=True, slots=True)
class Expr:
    """A field of an item: a value the analysis has, or a text with the accesses it is computed from.

    `reads` holds the `Where` of each access whose result the value depends on,
    and possibly `RUN`. When `value` is present, every access in `reads` has been
    performed: the analysis computed the value from their results.
    """

    text: str
    value: object = MISSING
    reads: frozenset = frozenset()

    @property
    def has_value(self) -> bool:
        return self.value is not MISSING

    @staticmethod
    def of(value: object, text: str | None = None, reads: Iterable = ()) -> "Expr":
        """An expression whose value is known."""
        return Expr(text if text is not None else str(value), value, frozenset(reads))

    @staticmethod
    def wait(text: str, reads: Iterable) -> "Expr":
        """An expression whose value waits on the results of the accesses in `reads`."""
        return Expr(text, MISSING, frozenset(reads))

    def __str__(self) -> str:
        return str(self.value) if self.has_value else self.text


# --------------------------------------------------------------------------- requirements (`when`)
@dataclass(frozen=True, slots=True)
class Is:
    """A requirement `c = v`: condition `cond` must have the value `value`.

    `value` is `True` or `False` for `if`, `while`, `and`/`or`, `assert` and
    "the `try` body raised"; for `match` it is the number of the case, from 0.
    """

    cond: Where
    value: bool | int


@dataclass(frozen=True, slots=True)
class After:
    """A requirement `after @n`: the access goes through the handle access `@n` opens.

    It delays only the performing ("happens after"); it is not counted by `waits` or `hops`.
    """

    access: Where


Req = Is | After


# --------------------------------------------------------------------------- items
@dataclass(frozen=True, slots=True)
class Access:
    """⟨where, action, resource, context, when⟩: one access the call can make (decision 17).

    `follow` is a fact of the function that makes the access, not part of the tuple (DESIGN.md decision 40): `True` for a
    content action (read, write a file that exists, list, stat, change permissions, run), which reaches the file at the
    end of the path and follows a symbolic link in the last part; `False` for an entry action (create, delete, rename,
    make a folder or a link), which changes one line of a folder: the last name is taken as written. It is not compared:
    two records of the same access are equal whichever function made them."""

    where: Where
    action: str
    resource: Expr
    context: Expr | None = None
    when: frozenset = frozenset()
    follow: bool = field(default=True, compare=False)

    @property
    def cls(self) -> str:
        return self.action.split("::", 1)[0]

    @property
    def op(self) -> str:
        return self.action.split("::", 1)[1]

    def __str__(self) -> str:
        return f"{self.action} {self.resource} ({self.where})"


@dataclass(frozen=True, slots=True)
class Cond:
    """⟨where, test⟩: one `if`, `while`, `match`, `assert` or `except` test (decision 23).

    `test.value`, when present, is the value the condition takes: a bool, or for `match` the number of
    the case that matches.
    """

    where: Where
    test: Expr


@dataclass(frozen=True, slots=True)
class Exit:
    """⟨where, when⟩: a place where the call ends (a `return` of the tool, an uncaught `raise`, `sys.exit`).

    Its `when` holds `Is` requirements only.
    """

    where: Where
    when: frozenset = frozenset()


Item = Access | Cond | Exit


@dataclass(frozen=True, slots=True)
class Result:
    """What an access gave back: a snapshot of its value, or the failure it raised.

    `value` is a snapshot the analysis may compute with (`MISSING` if the catalogue
    has none); it is never a live object such as a file or a connection.
    """

    value: object = None
    failure: BaseException | None = None

    @property
    def failed(self) -> bool:
        return self.failure is not None


Known = Mapping[Where, Result]


@dataclass(frozen=True)
class Analysis:
    """`S`: the analysis output for one call, in program order, with an index by `where`."""

    items: tuple[Item, ...]
    notes: tuple[str, ...] = ()
    _index: dict = field(default_factory=dict, init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        index: dict[Where, int] = {}
        for position, item in enumerate(self.items):
            if item.where in index:
                raise ValueError(f"two items of S have the same where: {item.where}")
            index[item.where] = position
        object.__setattr__(self, "_index", index)

    def __iter__(self):
        return iter(self.items)

    def __len__(self) -> int:
        return len(self.items)

    def position(self, where: Where) -> int | None:
        return self._index.get(where)

    def item(self, where: Where) -> Item | None:
        position = self._index.get(where)
        return None if position is None else self.items[position]

    @property
    def accesses(self) -> tuple[Access, ...]:
        return tuple(i for i in self.items if isinstance(i, Access))

    @property
    def conditions(self) -> tuple[Cond, ...]:
        return tuple(i for i in self.items if isinstance(i, Cond))

    @property
    def exits(self) -> tuple[Exit, ...]:
        return tuple(i for i in self.items if isinstance(i, Exit))

    def before(self, where: Where) -> tuple[Item, ...]:
        """Every item earlier than `where` in program order."""
        position = self._index[where]
        return self.items[:position]

    def sites(self) -> frozenset[tuple[Site, tuple[Site, ...]]]:
        """The places of this call: each (site, via) that carries an access. A stop exists only there."""
        return frozenset((a.where.site, a.where.via) for a in self.accesses)

    def matching(self, where: Where) -> Access | None:
        """The access at `where`, or the template that covers it."""
        found = self.item(where)
        if isinstance(found, Access):
            return found
        for access in self.accesses:
            if access.where.template and access.where.covers(where):
                return access
        return None


# --------------------------------------------------------------------------- the decision vocabulary
class VerdictKind(str, Enum):
    ALLOW = "allow"
    NO_PERMIT = "no permit"
    FORBID = "forbid"
    UNNAMEABLE = "unnameable"


@dataclass(frozen=True, slots=True)
class Verdict:
    """What slangGraph's checks say about one record, with slangGraph's own reason."""

    kind: VerdictKind
    reason: str = ""


@dataclass(frozen=True, slots=True)
class Caller:
    """Who the call is for. There is one session (decision 30); `session` is a label."""

    user: str
    roles: frozenset[str] = frozenset()
    session: str = ""


@dataclass(frozen=True, slots=True)
class Scope:
    """What a yes covers. Only the exact object is built (decision 33)."""

    kind: str
    text: str

    @staticmethod
    def exact(name: str) -> "Scope":
        return Scope("exact", name)


@dataclass(frozen=True, slots=True)
class Question:
    """One question on standard input: one record, or a socket create joined to its connect (loop.md §9).

    `note` says why a question is asked again at the use (DESIGN.md decision 40): the file at the path changed since
    it was allowed, or the file has more than one name. Empty for every other question."""

    who: Caller
    tool: str
    accesses: tuple[Access, ...]
    note: str = ""


@dataclass(frozen=True, slots=True)
class Answer:
    yes: bool


@dataclass(frozen=True, slots=True)
class Permit:
    """One permit in the caller's policy, from one yes (decision 19) or written by the engine (decision 31)."""

    user: str
    session: str
    tool: str
    action: str
    scope: Scope | None
    where: str
    origin: str = "answer"  # "answer" | "call" | "implied"
    #: For an `implied` permit: the action of the permit it comes from (a `file::stat` implied by `file::write`).
    implies: str = ""


@dataclass(frozen=True, slots=True)
class Line:
    """One stored manifest line (decision 21), kept as fields; rendered to text when shown."""

    tool: str
    cls: str
    op: str
    obj: str
    where: str


@dataclass(frozen=True, slots=True)
class LiveCall:
    """A call the tool is about to make, with its real arguments, as a stop sees it."""

    fn: object
    args: tuple = ()
    kwargs: Mapping[str, object] = field(default_factory=dict)


# --------------------------------------------------------------------------- derived: conditions and exits
def is_read(action: str) -> bool:
    """True for an access that only returns information. Every other access is a write (decision 24)."""
    return action.split("::", 1)[-1] in READ_OPERATIONS


def holds(req: Is, S: Analysis) -> bool | None:
    """Whether a requirement `c = v` holds: `True`, `False`, or `None` while `c` is not decided."""
    cond = S.item(req.cond)
    if not isinstance(cond, Cond) or not cond.test.has_value:
        return None
    value = cond.test.value
    if isinstance(req.value, bool):
        try:
            return bool(value) is req.value
        except Exception:  # noqa: BLE001 - a value whose truth cannot be taken is not decided
            return None
    return value == req.value


def _conditions(item: Access | Exit) -> tuple[Is, ...]:
    return tuple(r for r in item.when if isinstance(r, Is))


def ruled_out(item: Access | Exit, S: Analysis) -> bool:
    """A requirement `c = v` of the item is decided and false."""
    return any(holds(r, S) is False for r in _conditions(item))


def taken(x: Exit, S: Analysis) -> bool:
    """Every requirement of the exit is decided and true: the call ends there."""
    return all(holds(r, S) is True for r in _conditions(x))


def pruned(item: Access | Exit, S: Analysis) -> bool:
    """It never happens on this call: a condition it requires is false, or an exit before it is taken.

    An access that goes through the handle of a pruned access is pruned too.
    """
    if ruled_out(item, S):
        return True
    for earlier in S.before(item.where):
        if isinstance(earlier, Exit) and taken(earlier, S):
            return True
    if isinstance(item, Access):
        for req in item.when:
            if isinstance(req, After):
                opener = S.item(req.access)
                if isinstance(opener, Access) and pruned(opener, S):
                    return True
    return False


# --------------------------------------------------------------------------- derived: dependencies
def needs(item: Item, S: Analysis) -> frozenset:
    """"Needs the value of": the reads of the item's fields, of the conditions it requires, and of the
    conditions of every exit before it that is not ruled out. `After` is not here (decision 28)."""
    out: set = set()
    if isinstance(item, Access):
        out |= item.resource.reads
        if item.context is not None:
            out |= item.context.reads
    if isinstance(item, Cond):
        out |= item.test.reads
        return frozenset(out)
    for req in _conditions(item):
        cond = S.item(req.cond)
        if isinstance(cond, Cond):
            out |= cond.test.reads
    for earlier in S.before(item.where):
        if isinstance(earlier, Exit) and not ruled_out(earlier, S):
            for req in _conditions(earlier):
                cond = S.item(req.cond)
                if isinstance(cond, Cond):
                    out |= cond.test.reads
    return frozenset(out)


def waits(item: Item, S: Analysis) -> frozenset[Where]:
    """The whole chain of accesses the item's question depends on. Pruned accesses drop out."""
    seen: set[Where] = set()
    todo = [w for w in needs(item, S) if isinstance(w, Where)]
    while todo:
        where = todo.pop()
        if where in seen:
            continue
        dep = S.item(where)
        if isinstance(dep, Access) and pruned(dep, S):
            continue
        seen.add(where)
        if dep is not None:
            todo.extend(w for w in needs(dep, S) if isinstance(w, Where))
    return frozenset(seen)


def hops(item: Item, S: Analysis, known: Known, at: Where | None = None) -> int:
    """How many results the item's question is still missing.

    Each access in `waits` not yet performed counts one. A `RUN` mark in the item's own
    fields counts one until the tool is at the item (`at` is its `where`).
    """
    count = sum(1 for w in waits(item, S) if w not in known)
    if RUN in needs(item, S) and at != item.where:
        count += 1
    return count


def ready(item: Item, S: Analysis, known: Known, at: Where | None = None) -> bool:
    """hops is 0: its resource, its data and whether it happens are all known. It can be asked now."""
    return hops(item, S, known, at) == 0


def released(access: Access, S: Analysis, known: Known) -> bool:
    """Every access before it in program order is performed or pruned (rule R5).

    Whether the call was refused is the execution plane's own flag, not part of this test.
    """
    for earlier in S.before(access.where):
        if isinstance(earlier, Access) and earlier.where not in known and not pruned(earlier, S):
            return False
    return True


def handle_of(access: Access) -> Where | None:
    """The access whose handle this one goes through (`after @n`), if any."""
    for req in access.when:
        if isinstance(req, After):
            return req.access
    return None


# --------------------------------------------------------------------------- derived: questions
def socket_kind(access: Access) -> str | None:
    if access.action == "socket::create" and access.resource.has_value:
        return str(access.resource.value)
    return None


def asked_alone(access: Access) -> bool:
    """False for a stream or datagram socket create: it is asked with the call that uses it (loop.md §9)."""
    return socket_kind(access) not in JOINED_SOCKET_KINDS


def joined_to(access: Access, S: Analysis) -> Access | None:
    """The socket create that this access's question carries along, if any."""
    opener_where = handle_of(access)
    while opener_where is not None:
        opener = S.item(opener_where)
        if not isinstance(opener, Access):
            return None
        if not asked_alone(opener):
            return opener
        opener_where = handle_of(opener)
    return None


# --------------------------------------------------------------------------- checking an analysis
def validate(S: Analysis, known: Known = {}) -> list[str]:  # noqa: B006 - read-only default
    """Return what is wrong with `S` as an analysis output (empty when it is well formed).

    - every requirement names an item earlier in `S` of the right kind;
    - every read names an earlier access in `S`;
    - an expression with a value reads only performed accesses;
    - exits require conditions only.
    """
    problems: list[str] = []
    for position, item in enumerate(S.items):
        earlier = {i.where for i in S.items[:position]}

        def check_expr(expr: Expr | None, label: str) -> None:
            if expr is None:
                return
            for ref in expr.reads:
                if ref == RUN:
                    continue
                if not isinstance(ref, Where):
                    problems.append(f"{item.where}: {label} reads something that is not a where: {ref!r}")
                elif ref not in earlier or not isinstance(S.item(ref), Access):
                    problems.append(f"{item.where}: {label} reads {ref}, which is not an earlier access")
                elif expr.has_value and ref not in known:
                    problems.append(f"{item.where}: {label} has a value but reads {ref}, not performed")

        if isinstance(item, Access):
            check_expr(item.resource, "resource")
            check_expr(item.context, "context")
        if isinstance(item, Cond):
            check_expr(item.test, "test")
        for req in getattr(item, "when", ()):
            if isinstance(req, Is):
                if req.cond not in earlier or not isinstance(S.item(req.cond), Cond):
                    problems.append(f"{item.where}: requires {req.cond}, which is not an earlier condition")
            elif isinstance(req, After):
                if isinstance(item, Exit):
                    problems.append(f"{item.where}: an exit cannot be after an access")
                elif req.access not in earlier or not isinstance(S.item(req.access), Access):
                    problems.append(f"{item.where}: after {req.access}, which is not an earlier access")
            else:
                problems.append(f"{item.where}: unknown requirement {req!r}")
    return problems


def values_of(known: Known) -> dict[Where, object]:
    """The snapshot values of the performed accesses that did not fail."""
    return {w: r.value for w, r in known.items() if not r.failed}


__all__ = [
    "MISSING", "RUN", "EVERY", "READ_OPERATIONS", "REPEATABLE", "JOINED_SOCKET_KINDS", "Refused",
    "Site", "Where", "Expr", "Is", "After", "Req", "Access", "Cond", "Exit", "Item", "Result", "Known",
    "Analysis", "VerdictKind", "Verdict", "Caller", "Scope", "Question", "Answer", "Permit", "Line",
    "LiveCall", "is_read", "holds", "ruled_out", "taken", "pruned", "needs", "waits", "hops", "ready",
    "released", "handle_of", "socket_kind", "asked_alone", "joined_to", "validate", "values_of",
]  # fmt: skip

