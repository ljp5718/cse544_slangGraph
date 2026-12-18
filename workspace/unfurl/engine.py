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
from .decide import Decisions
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
    ) -> None:
        self.fn = fn
        self.args = dict(args)
        self.tool = tool or getattr(inspect.unwrap(fn), "__name__", "tool")  # type: ignore[arg-type]
        self.outcome = Outcome(self.tool, dict(args))
        self.decisions = Decisions(judge, answerer, store, who, self.tool, classes=domain.identify(fn))
        self.execution = Execution(None)
        self.loop = Loop(fn, self.args, self.tool, self.decisions, self.execution)
        self.execution.peer = self.loop
        #: The call's number in the session, set when it begins: `call` in `log.jsonl` and `performed.jsonl`.
        self.number: int | None = None
        # Every access performed reaches `performed.jsonl` the moment it is performed (decision 41).
        self.execution.performed.sink = self._performed
        self._begun = False
        self._ran = False
        self._finished = False

    @property
    def store(self) -> object:
        """The session store, always the decision plane's: a caller that puts it out of a watched context
        (`failure_analysis.watching`) puts the call's own writes out of it too."""
        return self.decisions.store

    def begin(self) -> bool:
        """Settle before the tool runs (loop.md §3). False when the call is refused before running."""
        self._begun = True
        self._start()
        try:
            return self._settle()
        except BaseException as exc:  # an interrupt, or an error outside the fail-closed paths: logged, passed on
            self._collect()
            self.finish(error=exc)
            raise

    def _settle(self) -> bool:
        try:
            twin.twin_of(self.fn)
        except twin.TwinError as exc:
            # Stops exist only in the twin. A tool that cannot be run as its twin (a generator, a source changed
            # since it was loaded) would run with no stop at all, so it is refused before anything is asked.
            self.outcome.end = "refused before running"
            self.outcome.reason = f"not twinnable: {exc}"
            self._collect()
            self.finish()
            return False
        try:
            self.loop.begin()
        except Refused as refused:
            self.outcome.end = "refused before running"
            self.outcome.reason = refused.reason
            self._collect()
            self.finish()
            return False
        except Exception as exc:  # noqa: BLE001 - an error of the engine, not of the tool: fail closed (decision 1)
            self.outcome.end = "refused before running"
            self.outcome.reason = f"engine error: {type(exc).__name__}: {exc}"
            self.outcome.error = exc
            self._collect()
            self.finish()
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
        except BaseException as exc:  # an interrupt or an exit inside the tool: logged as the call's end, passed on
            self._collect()
            self.finish(error=exc)
            raise
        self._collect()
        self.finish()
        return self.outcome

    def _collect(self) -> None:
        self.outcome.questions = list(self.decisions.questions)
        self.outcome.performed = list(self.execution.performed)
        self.outcome.defects = list(self.execution.defects)
        self.outcome.S = self.loop.S

    # ---- what reaches the disk (DESIGN.md decision 41)
    def finish(self, error: BaseException | None = None, trouble: str | None = None) -> None:
        """Log how the call ended, once, whatever path ended it, and tell the store if something went wrong.

        Something went wrong when the tool raised, when the engine failed, when the caller says so (`trouble`: slangGraph
        refused a call the loop had allowed), or when the call was cut off by an interrupt or an exit (`error`).
        A refusal is not something going wrong.
        """
        if self._finished:
            return
        self._finished = True
        outcome = self.outcome
        failure = error if error is not None else outcome.error
        event: dict[str, object] = {
            "event": "end",
            "end": outcome.end,
            "reason": outcome.reason,
            "questions": len(self.decisions.questions),
            "performed": len(self.execution.performed),
        }
        if failure is not None:
            event["error"] = f"{type(failure).__name__}: {failure}"
        self._write("log", event)
        if trouble is None:
            if outcome.end == "raised":
                trouble = f"the tool raised {outcome.reason}"
            elif outcome.reason.startswith("engine error"):
                trouble = outcome.reason
            elif error is not None:
                trouble = f"the call was cut off by {type(error).__name__}: {error}"
        note = getattr(self.store, "note_trouble", None)
        if trouble is not None and callable(note):
            note(f"call {self.number} ({self.tool}): {trouble}")

    def _start(self) -> None:
        """Number the call and log its start."""
        next_call = getattr(self.store, "next_call", None)
        self.number = next_call() if callable(next_call) else None
        self._write("log", {"event": "call", "args": self.args})

    def _performed(self, entry: tuple[Access, Result, str]) -> None:
        """One access performed, as a line of `performed.jsonl`: never what it returned (the log's rule)."""
        access, result, by = entry
        row: dict[str, object] = {
            "n": len(self.execution.performed),
            "by": by,
            "action": access.action,
            "object": str(access.resource.value) if access.resource.has_value else str(access.resource),
            "where": str(access.where),
            "ok": not result.failed,
        }
        if result.failed:
            row["error"] = f"{type(result.failure).__name__}: {result.failure}"
        self._write("performed", row)

    def _write(self, kind: str, event: dict[str, object]) -> None:
        """One line to the session's `log.jsonl` (kind `log`) or `performed.jsonl` (kind `performed`). A failure to
        write is noted among the call's defects; it is never the tool's error."""
        writer = getattr(self.store, kind, None)
        if not callable(writer):
            return
        try:
            writer({"call": self.number, "tool": self.tool, "user": self.decisions.who.user, **event})
        except OSError as exc:
            self.execution.defects.append(f"could not write {kind}: {exc}")


def call_tool(
    fn: object,
    args: Mapping[str, object],
    *,
    who: Caller,
    judge: object,
    answerer: object,
    store: object,
    tool: str | None = None,
) -> Outcome:
    """Run one call of `fn(**args)` through both planes. Never raises for a refusal or a tool error: see `Outcome`."""
    # The calls of one session run one after another (T3, decision 40): a question and its answer cannot be crossed.
    with getattr(store, "one_at_a_time", None) or contextlib.nullcontext():
        call = Call(fn, args, who=who, judge=judge, answerer=answerer, store=store, tool=tool)
        if call.begin():
            call.run()
        return call.outcome


async def _await(value: object) -> object:
    return await value  # type: ignore[misc]
