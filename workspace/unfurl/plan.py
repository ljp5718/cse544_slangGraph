"""The plan for one call: which resources it will touch, and how sure we are.

A `Plan` is what the analyzer produces from a tool's code plus the arguments of
one call. It is a small graph. Each node is one resource access; an edge means
"can happen next, with no other resource access in between". The number of
edges from the start of the call to a node is its hop count.

Every node is one of four kinds:

- `known`:  class, operation and object are all determined, and nothing later
            depends on what it returns.
- `pivot`:  the access itself is determined, but what it returns decides a
            later name or branch. Reading it ("unfurling" it) reveals more.
- `opaque`: the resource is code (a program, `eval`). What it goes on to touch
            is not visible in the tool's source.
- `blind`:  the object is not known yet, because its name comes from a pivot
            that has not been unfurled.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field

from .values import Value
from .vocab import Op

#: Id of the virtual node that stands for the start of the call.
ENTRY = 0

#: Guard markers that are not node ids.
ON_ERROR = "error"


@dataclass(frozen=True, slots=True)
class Site:
    """Where in the source a resource access is written."""

    file: str
    line: int
    col: int
    text: str

    def __str__(self) -> str:
        return f"{self.file}:{self.line}"


@dataclass(slots=True)
class ResourceNode:
    """One resource access the call may perform."""

    id: int
    cls: str
    op: str
    obj: str | None
    site: Site
    obj_deps: frozenset[int] = frozenset()
    guard: frozenset[int | str] = frozenset()
    preds: frozenset[int] = frozenset()
    repeated: bool = False
    code: bool = False
    arg: str | None = None
    named_by: frozenset[int | str] = frozenset()
    chosen_by: frozenset[int | str] = frozenset()
    note: str = ""
    decides: set[str] = field(default_factory=set)
    hops: int = -1

    @property
    def certain(self) -> bool:
        """True when the access happens on every path and its object is known."""
        return self.obj is not None and not self.guard

    @property
    def kind(self) -> str:
        if self.obj is None:
            return "blind"
        if self.code:
            return "opaque"
        if self.decides:
            return "pivot"
        return "known"

    @property
    def source(self) -> str:
        """Who chose this access: the tool's own code, the caller's arguments, or stored data.

        - `"tool"`:   nothing outside the tool's code influenced the object or whether it runs.
        - `"caller"`: an argument of the call names the object or selects the branch.
        - `"data"`:   the content of some resource names the object or selects the branch.
        """
        influences = set(self.named_by) | set(self.chosen_by) | set(self.obj_deps)
        influences |= {g for g in self.guard if isinstance(g, int)}
        if any(isinstance(i, int) for i in influences):
            return "data"
        return "caller" if influences else "tool"

    @property
    def operation(self) -> Op:
        if self.obj is None:
            raise ValueError(f"node {self.id} has no known object")
        return Op(self.cls, self.op, self.obj)

    def describe(self) -> str:
        if self.obj is not None:
            obj = self.obj
        elif self.obj_deps:
            obj = f"<named by {_ids(self.obj_deps)}>"
        else:
            obj = f"<not known before the run: {self.note or 'no reason given'}>"
        parts = [f"#{self.id}", f"hop {self.hops}", self.kind, f"{self.cls}::{self.op} {obj}", f"chosen by {self.source}"]
        if self.guard:
            parts.append(f"only if {_ids(self.guard)}")
        if self.repeated:
            parts.append("repeated")
        if self.arg:
            parts.append(f"= argument `{self.arg}`")
        parts.append(f"({self.site})")
        return "  ".join(parts)


@dataclass(frozen=True, slots=True)
class Gap:
    """Code the analyzer could not follow, which may touch resources it therefore does not list.

    A gap makes the plan neither `pure` nor `settled`: the call is not run on
    the strength of this plan.
    """

    site: Site
    reason: str

    def __str__(self) -> str:
        return f"{self.site}: {self.reason}"


@dataclass(frozen=True, slots=True)
class OpaqueCall:
    """A call into code the analyzer does not model. It is watched at run time, not asked about."""

    name: str
    site: Site


@dataclass(slots=True)
class Plan:
    """Everything the analyzer learned about one call."""

    tool: str
    args: dict[str, object]
    nodes: list[ResourceNode] = field(default_factory=list)
    opaque_calls: list[OpaqueCall] = field(default_factory=list)
    gaps: list[Gap] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    returned: Value | None = None

    # ------------------------------------------------------------------ lookups
    def node(self, node_id: int) -> ResourceNode:
        return self.nodes[node_id - 1]

    @property
    def pure(self) -> bool:
        """True when the call returns without touching any resource, and no code was skipped."""
        return not self.nodes and not self.gaps

    @property
    def unknowns(self) -> list[ResourceNode]:
        return [n for n in self.nodes if n.kind != "known"]

    @property
    def settled(self) -> bool:
        """True when every access is known and certain, and no code was skipped: nothing is left to unfurl.

        Calls into library code that is not modelled (`opaque_calls`) do not stop
        a plan from being settled: what they touch is checked by the run-time
        monitor. `complete` is the stricter test.
        """
        return not self.gaps and all(n.kind == "known" and n.certain for n in self.nodes)

    @property
    def complete(self) -> bool:
        """True when the plan is settled and every call was modelled: the list of operations is the whole story."""
        return self.settled and not self.opaque_calls

    # ------------------------------------------------------------------ hops
    def finalize(self) -> "Plan":
        """Fill in hop counts and which nodes decide later names or branches."""
        for node in self.nodes:
            node.decides.clear()
        for node in self.nodes:
            for dep in node.obj_deps:
                self.node(dep).decides.add("name")
            for reason in node.guard:
                if isinstance(reason, int):
                    self.node(reason).decides.add("branch")
        succs: dict[int, list[int]] = {}
        for node in self.nodes:
            for pred in node.preds:
                succs.setdefault(pred, []).append(node.id)
        hops = {ENTRY: 0}
        queue = deque([ENTRY])
        while queue:
            current = queue.popleft()
            for nxt in succs.get(current, ()):
                if nxt not in hops:
                    hops[nxt] = hops[current] + 1
                    queue.append(nxt)
        for node in self.nodes:
            node.hops = hops.get(node.id, -1)
        return self

    def frontier(self, after: int = ENTRY) -> list[ResourceNode]:
        """The nearest resource accesses from a point: one hop away, known or not."""
        return [n for n in self.nodes if after in n.preds]

    def nearest_unknown(self) -> list[ResourceNode]:
        """The unknown accesses with the fewest hops from the start of the call."""
        unknown = [n for n in self.unknowns if n.hops >= 0]
        if not unknown:
            return []
        least = min(n.hops for n in unknown)
        return [n for n in unknown if n.hops == least]

    # ------------------------------------------------------------------ what to decide now
    def ask_now(self) -> list[ResourceNode]:
        """Accesses that are certain: they happen on every path and their object is known.

        They can be decided before anything is unfurled. Asking all of them at
        once is not the decided question order (DESIGN.md §2.1): a refusal ends
        the call, so a later access may never be needed. That order is not
        implemented yet.
        """
        return [n for n in self.nodes if n.certain]

    def waiting(self) -> list[tuple[ResourceNode, frozenset[int]]]:
        """Accesses that cannot be decided yet, each with the pivots it waits for."""
        out = []
        for node in self.nodes:
            if node.certain:
                continue
            blockers = frozenset(
                r for r in (*node.obj_deps, *node.guard) if isinstance(r, int)
            )
            out.append((node, blockers))
        return out

    def next_to_unfurl(self) -> list[ResourceNode]:
        """The pivots to read next: certain ones, nearest first."""
        pivots = [n for n in self.nodes if n.kind == "pivot" and n.certain]
        if not pivots:
            return []
        least = min(n.hops for n in pivots)
        return [n for n in pivots if n.hops == least]

    def operations(self) -> list[Op]:
        """The certain accesses as class-level operations, without duplicates, in order."""
        seen: dict[Op, None] = {}
        for node in self.ask_now():
            seen.setdefault(node.operation)
        return list(seen)

    # ------------------------------------------------------------------ printing
    def describe(self) -> str:
        lines = [f"plan for {self.tool}({_args(self.args)})"]
        if self.pure:
            lines.append("  no resource is touched: the call returns from its inputs alone")
        for node in self.nodes:
            lines.append("  " + node.describe())
        for gap in self.gaps:
            lines.append(f"  gap, not followed: {gap.reason} ({gap.site})")
        for call in self.opaque_calls:
            lines.append(f"  not modelled, watched at run time: {call.name} ({call.site})")
        for note in self.notes:
            lines.append(f"  note: {note}")
        return "\n".join(lines)


def _ids(reasons: frozenset[int | str]) -> str:
    return ", ".join(
        f"#{r}" if isinstance(r, int) else str(r)
        for r in sorted(reasons, key=lambda r: (isinstance(r, str), r))
    )


def _args(args: dict[str, object]) -> str:
    return ", ".join(f"{k}={v!r}" for k, v in args.items())
