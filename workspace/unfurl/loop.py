"""The loop: it passes the three messages between the planes, and does nothing else.

Specification: docs/loop.md §3 and docs/implementation-plan.md §2.10.

| Message | From to | Where it is here |
| --- | --- | --- |
| `reached(a, held)` | execution to decision | `Loop.reached` |
| `result(a, r)` | execution to decision | `Loop.result` |
| `refuse` | decision to execution | `Execution.refuse`, called when `Refused` goes by |

What is at a path (DESIGN.md decision 40). At a stop the execution plane walks each path once and holds the end
(`hold.Held`); `reached` carries that hold, and after the access is acquired the decision plane checks that what is held
is what was recorded for the path (`Decisions.confirm`). When the engine itself makes a file under a yes (a create or a
rename through a hold), `made` lets the session's records follow it, so that a later use of that path in a batch's
answer is not asked again.

The analysis is the third, pure part: `analyse(fn, args, known)` gives `S`. The loop
publishes each `S` to both planes (`self.S`, `execution.S`) and never decides anything itself.

The decision plane decides out of program order; the execution plane performs in program order, and
nothing is performed ahead of the tool (DESIGN.md decision 39). A new result comes only from the tool's
own progress, through `result`.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Protocol

from . import specialize
from .decide import Decisions
from .hold import Held, There
from .records import Access, Analysis, Refused, Result, Where, pruned, waits

__all__ = ["Execution", "Loop"]


class Execution(Protocol):
    """What the loop needs of the execution plane (execute.py)."""

    known: dict[Where, Result]
    S: Analysis

    def refuse(self, reason: Refused) -> None: ...


class Loop:
    """Passes `reached`, `result` and `refuse` between a `Decisions` and an `Execution`."""

    def __init__(
        self,
        fn: object,
        args: Mapping[str, object],
        tool: str,
        decisions: Decisions,
        execution: Execution,
        analyse: Callable = specialize.analyse,
    ) -> None:
        self.fn = fn
        self.args = args
        self.tool = tool
        self.decisions = decisions
        self.execution = execution
        self.analyse = analyse
        #: The latest analysis; the execution plane reads it. `None` until `begin`.
        self.S: Analysis | None = None
        self._sent: Refused | None = None

    # ------------------------------------------------------------------ before the tool runs
    def begin(self) -> Analysis:
        """Settle before the tool runs. Raises `Refused`: the tool then never runs."""
        return self.settle()

    def settle(self, at: Where | None = None) -> Analysis:
        """Analyse with what is performed so far, and decide every record that is ready. Returns `S`."""
        try:
            S = self._analyse()
            self.decisions.decide(S, self.execution.known, at)
            return S
        except Refused as refused:
            self._refuse(refused)
            raise

    # ------------------------------------------------------------------ the two messages from the execution plane
    def reached(self, access: Access, held: Held | None = None) -> None:
        """The tool is at `access`, with its real arguments: decide it here if it is not acquired yet. `held` is what the
        execution plane holds for a path: once the access is acquired, what is held must be what was recorded for the
        path (decision 40), or it is asked again."""
        try:
            if held is not None:
                self.decisions.hold_at(access.where, held)
            try:
                if not self.decisions.acquired(access):
                    self.settle(at=access.where)
                    if not self.decisions.acquired(access):
                        self.decisions.require(access)
                if held is not None:
                    self.decisions.confirm(access, held)
            finally:
                if held is not None:
                    self.decisions.hold_at(access.where, None)
        except Refused as refused:
            self._refuse(refused)
            raise

    def made(self, path: str, there: There, fd: int | None = None) -> None:
        """The engine itself made what is now at `path`, under a yes (an approved create or rename through a hold): the
        session's records at `path` follow it (decision 40)."""
        records = getattr(self.decisions.store, "records", None)
        if records is not None:
            records.engine_made(path, there, fd)

    def result(self, access: Access, result: Result) -> None:
        """`access` was performed (its result is in `execution.known`): if a record that is not acquired
        waits on it, settle now, while the tool is still inside the line of `access` (decision 29)."""
        try:
            if self.decisions.refused is not None:
                raise self.decisions.refused
            S = self._analyse()
            waiting = [
                a
                for a in S.accesses
                if a.where not in self.execution.known
                and not pruned(a, S)
                and not self.decisions.acquired(a)
                and access.where in waits(a, S)
            ]
            if waiting:
                self.settle()
        except Refused as refused:
            self._refuse(refused)
            raise

    # ------------------------------------------------------------------ internals
    def _refuse(self, refused: Refused) -> None:
        """Tell the execution plane to perform nothing more, once per refusal."""
        if refused is not self._sent:
            self._sent = refused
            self.execution.refuse(refused)

    def _analyse(self) -> Analysis:
        S = self.analyse(self.fn, self.args, self.execution.known, name=self.tool)
        self.S = S
        self.execution.S = S
        return S
