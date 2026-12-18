"""One tool call through the loop: the analysis, the decision plane and the execution plane, put together.

Specification: docs/loop.md §3 and docs/implementation-plan.md §2.6, §2.10.

`call_tool` is the composition both the slangGraph executor (`loop_executor.py`) and the tests use:

```python
outcome = call_tool(fn, args, who=Caller("alice", session="s-1"), judge=Judge(), answerer=AlwaysYes(),
                    store=SessionStore())
outcome.end          # "returned" | "refused before running" | "refused at a stop" | "raised"
outcome.questions    # every question asked, in order
outcome.writes       # every write performed (by the tool itself), in order
```

`fn` may be a decorated tool: the analysis reads the innermost function, and the call runs the tool
as written, decorators included, with the innermost function's code replaced by its twin.
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
from collections.abc import Mapping
from dataclasses import dataclass, field

from . import domain, twin
from .decide import Decisions, Options
from .execute import Execution
from .loop import Loop
from .records import Access, Analysis, Caller, Question, Refused, Result, is_read

__all__ = ["Outcome", "Call", "call_tool"]


@dataclass
class Outcome:
    """What happened to one call."""

    tool: str
    args: dict[str, object]
    end: str = "pending"  # set when the call ends; "returned" only once the tool has returned
    value: object = None
    error: BaseException | None = None
    reason: str = ""
    questions: list[Question] = field(default_factory=list)
    performed: list[tuple[Access, Result, str]] = field(default_factory=list)
    defects: list[str] = field(default_factory=list)
    S: Analysis | None = None

    @property
    def writes(self) -> list[Access]:
        """The writes the tool performed itself, in order. Only the tool performs writes (R5); what a program the tool
        started did is in `performed` too, by `program <argv[0]>`, and is not counted here (the tool's `proc::exec`
        is)."""
        return [
            a
            for a, result, by in self.performed
            if not is_read(a.action) and not result.failed and not by.startswith("program ")
        ]

    @property
    def asked(self) -> list[Access]:
        return [a for q in self.questions for a in q.accesses]


class Call:
    """One call in two steps, for a caller that must act between deciding and running (slangGraph's executor):

    ```python
    call = Call(fn, args, who=..., judge=..., answerer=..., store=...)
    if call.begin():            # the decision plane settles before the tool runs; False if refused
        granted = call.granted()    # the records acquired before running: the manifest's lines
        outcome = call.run()        # the tool runs as its twin; stops ask what is left
    outcome = call.outcome
    ```
    """

    def __init__(
        self,
        fn: object,
        args: Mapping[str, object],
        *,
        who: Caller,
        judge: object,
        answerer: object,
        store: object,
        tool: str | None = None,
        options: Options | None = None,
    ) -> None:
        self.fn = fn
        self.args = dict(args)
        self.tool = tool or getattr(inspect.unwrap(fn), "__name__", "tool")  # type: ignore[arg-type]
        self.outcome = Outcome(self.tool, dict(args))
        self.decisions = Decisions(judge, answerer, store, who, self.tool, options, classes=domain.identify(fn))
        self.execution = Execution(None)
        self.loop = Loop(fn, self.args, self.tool, self.decisions, self.execution)
        self.execution.peer = self.loop
        self._begun = False
        self._ran = False

    def begin(self) -> bool:
        """Settle before the tool runs (loop.md §3). False when the call is refused before running."""
        self._begun = True
        try:
            twin.twin_of(self.fn)
        except twin.TwinError as exc:
            # Stops exist only in the twin. A tool that cannot be run as its twin (a generator, a source changed
            # since it was loaded) would run with no stop at all, so it is refused before anything is asked.
            self.outcome.end = "refused before running"
            self.outcome.reason = f"not twinnable: {exc}"
            self._collect()
            return False
        try:
            self.loop.begin()
        except Refused as refused:
            self.outcome.end = "refused before running"
            self.outcome.reason = refused.reason
            self._collect()
            return False
        except Exception as exc:  # noqa: BLE001 - an error of the engine, not of the tool: fail closed (decision 1)
            self.outcome.end = "refused before running"
            self.outcome.reason = f"engine error: {type(exc).__name__}: {exc}"
            self.outcome.error = exc
            self._collect()
            return False
        return True

    def granted(self) -> list[Access]:
        """The accesses acquired before the tool runs, one per (action, resource), in program order."""
        seen: set[tuple[str, str]] = set()
        out: list[Access] = []
        S = self.loop.S
        if S is None:
            return out
        for access in S.accesses:
            if not access.resource.has_value or access.where.template:
                continue
            key = (access.action, str(access.resource.value))
            if key in seen or not self.decisions.acquired(access):
                continue
            seen.add(key)
            out.append(access)
        return out

    def run(self) -> Outcome:
        """Run the tool as its twin. Never raises for a refusal or a tool error: see the returned `Outcome`."""
        if not self._begun:
            if not self.begin():
                return self.outcome
        if self._ran:
            raise RuntimeError("a call runs once")
        self._ran = True
        try:
            value = self.execution.run(self.fn, self.args)
            if inspect.isawaitable(value):
                value = asyncio.run(_await(value))
            refused = self.execution.refused or self.decisions.refused
            if refused is not None:
                # The tool caught the refusal itself (`except BaseException`) and returned. Nothing was performed
                # after the refusal (every later stop refused again), but the call is still refused: its value
                # rests on an answer that was no (implementation-plan.md §12.3; found by the property tests).
                raise refused
            self.outcome.value = value
            self.outcome.end = "returned"
        except Refused as refused:
            self.outcome.end = "refused at a stop"
            self.outcome.reason = refused.reason
        except Exception as exc:  # noqa: BLE001 - the tool's own error, as it would raise alone
            self.outcome.end = "raised"
            self.outcome.error = exc
            self.outcome.reason = f"{type(exc).__name__}: {exc}"
        self._collect()
        return self.outcome

    def _collect(self) -> None:
        self.outcome.questions = list(self.decisions.questions)
        self.outcome.performed = list(self.execution.performed)
        self.outcome.defects = list(self.execution.defects)
        self.outcome.S = self.loop.S


def call_tool(
    fn: object,
    args: Mapping[str, object],
    *,
    who: Caller,
    judge: object,
    answerer: object,
    store: object,
    tool: str | None = None,
    options: Options | None = None,
) -> Outcome:
    """Run one call of `fn(**args)` through both planes. Never raises for a refusal or a tool error: see `Outcome`."""
    # The calls of one session run one after another (T3, decision 40): a question and its answer cannot be crossed.
    with getattr(store, "one_at_a_time", None) or contextlib.nullcontext():
        call = Call(fn, args, who=who, judge=judge, answerer=answerer, store=store, tool=tool, options=options)
        if call.begin():
            call.run()
        return call.outcome


async def _await(value: object) -> object:
    return await value  # type: ignore[misc]
