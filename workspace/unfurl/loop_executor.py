"""The loop plugged into slangGraph: a host executor for `ToolNode` that asks as it goes.

Specification: docs/implementation-plan.md §8 and §9, docs/loop.md §3.1-3.2.

`LoopHostExecutor` is the engine's host executor (the only one: the first pipeline's executor is gone). For every call
it does this:

1. decide:   `engine.Call.begin()` settles the call before the tool runs: Cedar, through the `Judge`, and the
             person, through the answerer, decide every record the analysis can name. A refusal here ends the
             call with `HostExecutionDenied("unfurl:refused:<reason>")`; the tool never starts;
2. declare:  one `need` line per record that was acquired, objects as bound variables, and the owner's ceiling
             derived from the same records;
3. check:    slangGraph's own `ObjectPolicyHostExecutor` authorizes the whole call once more, with the caller's
             policy (the base policy plus the session's permits). Every line was acquired one by one, so every
             line is kept; if slangGraph says otherwise, its denial is passed on as it is;
4. run:      the dispatcher runs the tool as its twin (`engine.Call.run()`): the stops ask what is left.

Nothing in the library is changed. The planes are not composed again here: `engine.Call` is the loop.

```python
security, executor = secure_loop(TOOLS, policy=POLICY, answerer=StdinAnswerer())
node = ToolNode(TOOLS, security=security)
...
executor.reports[-1].outcome.questions      # what was asked in the last call
executor.close()                            # the session ends: its permits, lines and artifacts are removed
```

slangGraph's authorization artifacts (schema, entities, policies, requests) of every call are kept in the
session's folder, `<store.root>/artifacts/<n>-<tool>/`, and removed with the session. The authorizer's own
folder in the temporary directory is removed after each call.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import itertools
import json
import re
import shutil
import time
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from langchain_core.tools import BaseTool
from langgraph.prebuilt.security import (
    ActivationReceipt,
    CedarObjectAuthorizer,
    CedarPolicySet,
    DacOverrides,
    EnforcementKind,
    EnforcementMode,
    ExecutionOutcome,
    HostExecutionDenied,
    HostExecutionError,
    HostExecutionResult,
    ObjectPolicyHostExecutor,
    RuleEnforcement,
    SecurityConfig,
    SupportLevel,
    ToolDac,
    parse_security_manifest,
)

from .answer import StdinAnswerer
from .engine import Call, Outcome
from .judge import Judge, call_permit
from .records import Access, Caller
from .runtime_classes import NORMALIZER, class_declaration, exact_normalizer, owner_ceiling
from .session import SessionStore
from .vocab import VOCAB, Op

__all__ = ["LoopHostExecutor", "LoopReport", "secure_loop", "ENFORCER_ID"]

#: The mechanism named in every receipt: the loop's stops, at the places the analysis found (plan §8.4).
ENFORCER_ID = "unfurl-loop"

_CLASS_START = re.compile(r"(?m)^(?=class\s)")
_CLASS_NAME = re.compile(r"\A\s*class\s+([A-Za-z_][A-Za-z0-9_]*)\s*\{")


@dataclass
class LoopReport:
    """What happened to one call, kept for explanation and for counting questions.

    `outcome` is the engine's record of the call: how it ended, every question, every access performed.
    `manifest` is the tool block handed to slangGraph, `bindings` the objects of its variables, `granted` the
    records acquired before the tool ran, and `reason` why slangGraph or the loop refused the call, if either did.
    """

    tool: str
    args: dict[str, Any]
    outcome: Outcome
    manifest: str = ""
    bindings: dict[str, str] = field(default_factory=dict)
    granted: list[Access] = field(default_factory=list)
    reason: str = ""


class _LoopEnforcer:
    """Tells slangGraph that the loop accounts for every line of the generated classes."""

    enforcer_id = ENFORCER_ID

    def supports(self, object_class: Any, line: Any) -> bool:
        return True


class _LoopDispatcher:
    """Runs the tool as its twin, once slangGraph has issued the grant."""

    enforcer_id = ENFORCER_ID

    def __init__(self, engine_call: Call, expected_lines: int) -> None:
        self.call = engine_call
        self.expected_lines = expected_lines
        #: Set when the tool was started: after it, the outcome is the engine's own.
        self.started = False

    def invoke(self, principal: Any, call: Any, grant: Any) -> HostExecutionResult:
        if len(grant.lines) != self.expected_lines:
            # slangGraph kept fewer lines than the loop acquired: an engine bug, found before anything runs.
            raise HostExecutionDenied(f"unfurl:grant_mismatch:{len(grant.lines)}/{self.expected_lines}")
        self.started = True
        outcome = self.call.run()
        if outcome.end == "returned":
            return HostExecutionResult(outcome.value, self._receipt(principal, call, grant))
        if outcome.end == "refused at a stop":
            # Things were done before the stop: the call is a failure with evidence, not a clean denial.
            raise HostExecutionError(
                f"unfurl:refused_at_stop:{outcome.reason}",
                self._receipt(principal, call, grant),
                ExecutionOutcome.FAILED,
                termination_confirmed=True,
            )
        if outcome.error is not None:  # "raised": the tool's own error, as it would raise alone
            raise outcome.error
        raise HostExecutionError(  # not reachable: `run` ends in one of the three above
            f"unfurl:unexpected_end:{outcome.end}",
            self._receipt(principal, call, grant),
            ExecutionOutcome.INDETERMINATE,
        )

    async def ainvoke(self, principal: Any, call: Any, grant: Any) -> HostExecutionResult:
        return await asyncio.to_thread(self.invoke, principal, call, grant)

    def confirm_termination(self, recovery: Any) -> bool:
        return True

    def _receipt(self, principal: Any, call: Any, grant: Any) -> ActivationReceipt:
        def digest(payload: dict[str, str]) -> str:
            return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()

        return ActivationReceipt(
            grant_digest=grant.digest,
            plan_digest=digest({"grant": grant.digest, "mechanism": self.enforcer_id}),
            host_digest=self.enforcer_id,
            context_digest=digest({"call": call.call_id, "principal": principal.user_id, "tool": call.tool.name}),
            nonce=call.call_id,
            mode=EnforcementMode.ENFORCED,
            evidence=(),
            activated_obligations=frozenset(line.line_id for line in grant.lines),
            valid_until=time.time() + 60,
            rule_enforcement=tuple(
                RuleEnforcement(line.line_id, SupportLevel.EXACT, self.enforcer_id) for line in grant.lines
            ),
        )


class LoopHostExecutor:
    """A slangGraph host executor that settles each call with the loop, then lets slangGraph issue the grant."""

    authorizes_dac = True

    def __init__(
        self,
        tools: Sequence[BaseTool],
        *,
        policy: str = "",
        mac_forbids: str = "",
        owner: str = "application",
        answerer: Any = None,
        store: SessionStore | None = None,
        executable: str = "cedar",
        keep: int = 256,
    ) -> None:
        self._runnable: dict[str, Callable[..., Any]] = {}
        for tool in tools:
            function = getattr(tool, "func", None) or getattr(tool, "coroutine", None)
            if function is None:
                raise TypeError(f"tool {tool.name!r} has no Python function to analyse")
            # The tool runs as it was written, decorators included; the engine reads the innermost function.
            self._runnable[tool.name] = function
        self.policy = policy
        self.mac_forbids = mac_forbids
        self.owner = owner
        self.answerer = answerer if answerer is not None else StdinAnswerer()
        self.store = store if store is not None else SessionStore()
        self.executable = executable
        self.judge = Judge(base_policy=policy, mac_forbids=mac_forbids, owner=owner, executable=executable)
        self.reports: deque[LoopReport] = deque(maxlen=keep)
        self._numbers = itertools.count(1)
        self._closed = False

    # ------------------------------------------------------------------ slangGraph protocol
    def validate_tools(self, tool_names: Sequence[str]) -> None:
        missing = sorted(set(tool_names).difference(self._runnable))
        if missing:
            raise ValueError("unfurl loop executor has no function for: " + ", ".join(missing))

    def invoke(self, principal: Any, call: Any, constraints: Sequence[Any]) -> HostExecutionResult:
        # The calls of one session run one after another (T3, decision 40): slangGraph's `ToolNode` runs the calls of
        # one message in parallel threads, and two questions on one terminal would take each other's answers. The
        # lock is held from building the call to the return of slangGraph's executor, and let go on any exception.
        with getattr(self.store, "one_at_a_time", None) or contextlib.nullcontext():
            return self._invoke(principal, call, constraints)

    def _invoke(self, principal: Any, call: Any, constraints: Sequence[Any]) -> HostExecutionResult:
        name = call.tool.name
        args = {key: call.normalized.get(key, value) for key, value in call.args.items()}
        runnable = self._runnable.get(name)
        if runnable is None:
            outcome = Outcome(name, args, end="refused before running", reason=f"unknown tool {name!r}")
            self.reports.append(LoopReport(name, args, outcome, reason=outcome.reason))
            # Every call has a `call` and an `end` event (decision 41), this one too.
            number = self.store.next_call()
            who = {"call": number, "tool": name, "user": principal.user_id}
            self.store.log({"event": "call", "args": args, **who})
            self.store.log({"event": "end", "end": outcome.end, "reason": outcome.reason, "questions": 0, "performed": 0, **who})
            raise HostExecutionDenied(f"unfurl:unknown_tool:{name}")
        if self._closed:
            outcome = Outcome(name, args, end="refused before running", reason="the session has ended")
            self.reports.append(LoopReport(name, args, outcome, reason=outcome.reason))
            raise HostExecutionDenied("unfurl:session_ended")
        who = Caller(principal.user_id, frozenset(principal.roles), str(principal.session_id or ""))
        engine_call = Call(
            runnable,
            args,
            who=who,
            judge=self.judge,
            answerer=self.answerer,
            store=self.store,
            tool=name,
        )
        report = LoopReport(name, args, engine_call.outcome)
        self.reports.append(report)
        if not engine_call.begin():
            report.reason = engine_call.outcome.reason
            raise HostExecutionDenied(f"unfurl:refused:{engine_call.outcome.reason}")
        # `begin` collected nothing yet: the questions and the analysis belong to the report from now on.
        engine_call.outcome.questions = list(engine_call.decisions.questions)
        engine_call.outcome.S = engine_call.loop.S
        report.granted = engine_call.granted()
        # From here the call's `end` event is written on every path (decision 41): by `engine_call.run()` once the
        # tool has started, and here otherwise. slangGraph refusing a call the loop allowed is something gone wrong.
        try:
            executor, bound_call, authorizer, dispatcher = self._hand_to_slanggraph(call, who, name, report, engine_call)
        except HostExecutionDenied as exc:
            self._denied(report, exc)
            engine_call.finish(trouble=f"slangGraph refused a call the loop had allowed: {exc}")
            raise
        except BaseException as exc:
            engine_call.finish(error=exc)
            raise
        try:
            return executor.invoke(principal, bound_call, constraints)
        except HostExecutionDenied as exc:
            if not dispatcher.started:
                self._denied(report, exc)
                engine_call.finish(trouble=f"slangGraph refused a call the loop had allowed: {exc}")
            raise
        except BaseException as exc:
            if not dispatcher.started:
                engine_call.finish(error=exc)
            raise
        finally:
            self._keep_artifacts(authorizer, name, engine_call.number)
            engine_call.finish()

    async def ainvoke(self, principal: Any, call: Any, constraints: Sequence[Any]) -> HostExecutionResult:
        return await asyncio.to_thread(self.invoke, principal, call, constraints)

    def confirm_termination(self, recovery: Any) -> bool:
        return True

    def close(self) -> None:
        """End the session: its permits, lines, classes, log and artifacts are removed, unless something went wrong
        in it; then they are kept for review (decision 41, `SessionStore.end`)."""
        self._closed = True
        self.store.end()

    # ------------------------------------------------------------------ the manifest of one call
    def _hand_to_slanggraph(
        self, call: Any, who: Caller, name: str, report: LoopReport, engine_call: Call
    ) -> tuple[ObjectPolicyHostExecutor, Any, CedarObjectAuthorizer, _LoopDispatcher]:
        granted = report.granted
        try:
            reserved = set(call.args) | set(call.normalized)
            bindings: dict[str, str] = {}
            lines: list[str] = []
            operations: list[Op] = []
            counter = 0
            for access in granted:
                counter += 1
                variable = f"unfurl_{counter}"
                while variable in reserved:
                    counter += 1
                    variable = f"unfurl_{counter}"
                reserved.add(variable)
                value = str(access.resource.value)
                bindings[variable] = value
                operations.append(Op(access.cls, access.op, value))
                lines.append(f"  {access.cls} {access.op} @{{{variable}}} need")
            block = f"tool {name} {{\n" + "\n".join(["  runs inprocess", *lines, "  returns normal"]) + "\n}\n"
            report.manifest = block
            report.bindings = bindings
            if not granted and not self.store.has_call_permit(who.user, name):
                # slangGraph wants a caller `call` permit for a call with no lines (decision 31): no question.
                self.store.add(call_permit(who, name))
            text = self._class_blocks(engine_call.decisions.classes) + block
            parsed = parse_security_manifest(
                text,
                source=f"<unfurl loop {name}>",
                normalizers={NORMALIZER: exact_normalizer},
                enforcers={EnforcementKind.FRAMEWORK: _LoopEnforcer()},
            )
            policies = CedarPolicySet(
                {name: owner_ceiling(name, operations)},
                self.policy + self.store.permits_text(),
                "",
                self.mac_forbids,
            )
            authorizer = CedarObjectAuthorizer(parsed, policies, executable=self.executable)
        except Exception as exc:
            report.reason = f"could not build the manifest: {exc}"
            engine_call.outcome.end = "refused before running"
            engine_call.outcome.reason = report.reason
            raise HostExecutionDenied("unfurl:manifest") from exc
        dispatcher = _LoopDispatcher(engine_call, len(granted))
        inner = ObjectPolicyHostExecutor(authorizer, dispatcher, tool_owners={name: self.owner})
        bound_call = replace(call, normalized={**call.normalized, **bindings})
        return inner, bound_call, authorizer, dispatcher

    def _class_blocks(self, classes: Sequence[Any] = ()) -> str:
        """Every class of the vocabulary, then the domain classes the session declared, then the tool's own domain
        classes (`domain.identify`). The last are always declared: a caller's policy may name a domain action
        (`pump::calibrate`) that no question declared, because the policy allowed it without asking, and Cedar
        refuses a policy that names an action the schema does not have (`cedar:validation:envelope`; found by the
        documentation of domain classes, 2026-12-09)."""
        text = "".join(class_declaration(c) for c in sorted(VOCAB))
        named = set(VOCAB)
        for block in _CLASS_START.split(self.store.classes_text()):
            match = _CLASS_NAME.match(block)
            if match is not None and match.group(1) not in named:
                named.add(match.group(1))
                text += block if block.endswith("\n") else block + "\n"
        for cls in classes:
            if cls.name not in named:
                named.add(cls.name)
                text += cls.class_block()
        return text

    # ------------------------------------------------------------------ after the call
    @staticmethod
    def _denied(report: LoopReport, exc: HostExecutionDenied) -> None:
        """slangGraph (or the manifest) refused after the loop had settled: the tool did not run."""
        report.reason = report.reason or str(exc)
        report.outcome.end = "refused before running"
        report.outcome.reason = report.outcome.reason or report.reason

    def _keep_artifacts(self, authorizer: CedarObjectAuthorizer, name: str, call: int | None) -> None:
        """Copy slangGraph's bundles into the session's folder, then remove the authorizer's own folder. The folder
        carries the call's number, the `call` of the log (decision 41)."""
        try:
            number = call if call is not None else next(self._numbers)
            root = self.store.root
            if root.exists():
                (root / "artifacts").mkdir(mode=0o700, exist_ok=True)
                for index, bundle in enumerate(authorizer.authorization_artifacts()):
                    suffix = "" if index == 0 else f"-{index}"
                    destination = root / "artifacts" / f"{number:04d}-{name}{suffix}"
                    shutil.copytree(bundle, destination)
        except OSError:
            pass  # evidence for a reviewer; a full disk must not turn a decision into an error
        finally:
            shutil.rmtree(authorizer.artifact_root, ignore_errors=True)


def secure_loop(
    tools: Sequence[BaseTool],
    **options: Any,
) -> tuple[SecurityConfig, LoopHostExecutor]:
    """Return the `SecurityConfig` to hand to `ToolNode`, and the executor (for its reports and `close()`)."""
    executor = LoopHostExecutor(tools, **options)
    overrides = DacOverrides({tool.name: ToolDac("__cedar__", {"*": "x"}) for tool in tools})
    return SecurityConfig(host_executor=executor, dac_overrides=overrides), executor
