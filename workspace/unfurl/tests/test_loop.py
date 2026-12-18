"""The loop (`loop.py`) with the decision plane (`decide.py`) against the reference loop.

The fixtures' stand-in analyses give `S`; a small fake execution plane performs from each run's `world`,
walking the tool in program order as `loop_reference.run` does. For every example and every run of
`loop_fixtures`, the real planes must give the reference's questions, writes, end and events,
event for event. Nothing is fetched: the loop has no message for a read ahead of the tool (decision 39).
Cedar is replaced by a fake judge, except in one test that uses the real `Judge`.
"""

from __future__ import annotations

import os
import shutil
import unittest
from dataclasses import dataclass

_CARGO = os.path.expanduser("~/.cargo/bin")
if shutil.which("cedar") is None and os.path.exists(os.path.join(_CARGO, "cedar")):
    os.environ["PATH"] = _CARGO + os.pathsep + os.environ.get("PATH", "")

from unfurl.answer import Scripted  # noqa: E402
from unfurl.decide import Decisions, Options  # noqa: E402
from unfurl.judge import Judge  # noqa: E402
from unfurl.loop import Loop  # noqa: E402
from unfurl.records import (  # noqa: E402
    Access,
    Analysis,
    Answer,
    Caller,
    Exit,
    Expr,
    Refused,
    Where,
    is_read,
    pruned,
    taken,
)
from unfurl.session import SessionStore  # noqa: E402

from . import loop_reference  # noqa: E402
from .loop_fixtures import EXAMPLES, Example, Run  # noqa: E402
from .test_decide import FakeJudge  # noqa: E402

ALICE = Caller("alice", session="s-test")


def analyse_of(example: Example):
    """The fixture's `analyse(known)` in the signature the loop calls: `analyse(fn, args, known, name=)`."""

    def analyse(fn, args, known, *, name=None):
        return example.analyse(known)

    return analyse


class FakeExecution:
    """The execution plane of the fixtures: it performs from `world` and walks the tool in program order."""

    def __init__(self, example: Example, world) -> None:
        self.example = example
        self.world = world
        self.known: dict = {}
        self.S: Analysis | None = None
        self.events: list[str] = []
        self.writes: list[str] = []
        self.refusals: list[Refused] = []

    # ---- the interface the loop uses
    def refuse(self, reason: Refused) -> None:
        self.refusals.append(reason)

    # ---- the tool's walk (as in loop_reference.run)
    def walk(self, loop: Loop) -> str:
        example, known = self.example, self.known
        try:
            loop.begin()
        except Refused:
            return "refused"
        passed: set[Where] = set()
        while True:
            S = example.analyse(known)
            step = None
            for item in S.items:
                if item.where in passed:
                    continue
                if isinstance(item, Exit):
                    if taken(item, S):
                        step = item
                        break
                    continue
                if isinstance(item, Access) and not pruned(item, S) and not item.where.template:
                    step = item
                    break
            if step is None or isinstance(step, Exit):
                return "returned"
            access: Access = step
            name = example.name_of(access.where)
            passed.add(access.where)
            try:
                if not loop.decisions.acquired(access):
                    self.events.append(f"stop {name}")
                    loop.reached(access)
            except Refused:
                return "refused"
            result = example.result(self.world, access.where)
            known[access.where] = result
            self.events.append(f"perform {name}")
            if not result.failed and not is_read(access.action):
                self.writes.append(name)
            try:
                loop.result(access, result)
            except Refused:
                return "refused"
            if result.failed:
                return "raised"


class Recording:
    """An answerer that notes each question in the execution's events, then lets `inner` answer.

    One question is one event: `ask @1 + @2` for a question of two accesses (decision 38), as the reference writes it.
    `names` is the flat list of the accesses asked; `groups` has one list of names per question.
    """

    def __init__(self, inner, example: Example, events: list[str]) -> None:
        self.inner, self.example, self.events = inner, example, events
        self.names: list[str] = []
        self.groups: list[list[str]] = []

    def ask(self, question) -> Answer:
        names = [self.example.name_of(access.where) for access in question.accesses]
        self.names.extend(names)
        self.groups.append(names)
        self.events.append(f"ask {' + '.join(names)}")
        return self.inner.ask(question)


@dataclass
class Outcome:
    end: str
    questions: list[str]
    groups: list[list[str]]
    writes: list[str]
    events: list[str]
    execution: FakeExecution
    decisions: Decisions


def run_call(example: Example, call: Run, store: SessionStore, judge=None, noes=None, options=None) -> Outcome:
    """One call of an example through `Loop`, `Decisions` and the fake execution plane."""
    execution = FakeExecution(example, call.world)
    names = noes if noes is not None else call.noes
    answerer = Recording(
        Scripted(lambda q: any(example.name_of(a.where) in names for a in q.accesses)), example, execution.events
    )
    decisions = Decisions(judge or FakeJudge(store), answerer, store, ALICE, example.tool, options)
    loop = Loop(None, {}, example.tool, decisions, execution, analyse=analyse_of(example))
    end = execution.walk(loop)
    return Outcome(end, answerer.names, answerer.groups, execution.writes, execution.events, execution, decisions)


class StoreCase(unittest.TestCase):
    def setUp(self) -> None:
        self.store = SessionStore()
        self.addCleanup(lambda: self.store.end())

    def new_session(self) -> None:
        self.store.end()
        self.store = SessionStore()


class FixturesAgainstTheReference(StoreCase):
    def test_every_run_of_every_example(self) -> None:
        for name, example in EXAMPLES.items():
            permits: set = set()
            for call in example.runs:
                with self.subTest(example=name, run=call.title):
                    if call.new_session:
                        self.new_session()
                        permits = set()
                    expected = loop_reference.run(example, call, permits)
                    got = run_call(example, call, self.store)
                    # the fixture
                    self.assertEqual(got.questions, call.questions)
                    self.assertEqual(got.writes, call.writes)
                    self.assertEqual(got.end, call.end)
                    # the reference, event for event
                    self.assertEqual(got.questions, expected.questions)
                    self.assertEqual(got.writes, expected.writes)
                    self.assertEqual(got.end, expected.end)
                    self.assertEqual(got.events, expected.events)

    def test_a_refusal_reaches_the_execution_plane(self) -> None:
        example = EXAMPLES["e3"]
        call = example.runs[2]  # the report write refused
        got = run_call(example, call, self.store)
        self.assertEqual(got.end, "refused")
        self.assertEqual(len(got.execution.refusals), 1)
        self.assertIs(got.execution.refusals[0], got.decisions.refused)

    def test_a_clean_call_is_never_refused(self) -> None:
        got = run_call(EXAMPLES["e4"], EXAMPLES["e4"].runs[0], self.store)
        self.assertEqual(got.execution.refusals, [])
        self.assertIsNone(got.decisions.refused)

    def test_e3_the_report_is_asked_after_the_deletes(self) -> None:
        """Decision 39: the report's name is read at line 8, after the deletes, so its question comes after them."""
        example = EXAMPLES["e3"]
        events = run_call(example, example.runs[0], self.store).events
        self.assertLess(events.index("ask @2[2]"), events.index("perform @2[1]"))
        self.assertLess(events.index("perform @3"), events.index("ask @4"))


class ANoStopsEverything(StoreCase):
    """P3: a no at any question asks nothing more and performs nothing more.

    A question is a group of accesses (decision 38): a no to any member of the group is a no to the whole question.
    """

    def test_a_no_at_each_question_of_each_example(self) -> None:
        for name, example in EXAMPLES.items():
            self.new_session()
            baseline = run_call(example, example.runs[0], self.store)
            self.assertEqual(baseline.end, "returned", name)
            for k, group in enumerate(baseline.groups):
                for refused_at in group:  # every member: a no to one of them refuses the whole question
                    with self.subTest(example=name, question=k, at=refused_at):
                        self.new_session()
                        got = run_call(example, example.runs[0], self.store, noes={refused_at})
                        self.assertEqual(got.end, "refused")
                        self.assertEqual(got.groups[-1], group)
                        self.assertEqual(got.groups, baseline.groups[: len(got.groups)])
                        self.assertEqual(got.questions, baseline.questions[: len(got.questions)])
                        self.assertLessEqual(len(got.groups), k + 1)
                        self.assertEqual(got.events[-1], f"ask {' + '.join(group)}")  # nothing at all after the no
                        self.assertEqual(got.writes, baseline.writes[: len(got.writes)])  # a prefix of the writes
                        self.assertEqual(len(got.execution.refusals), 1)
                        yes = sum(len(g) for g in got.groups[:-1])  # one permit per access of each question answered yes
                        self.assertEqual(len([p for p in self.store.permits() if p.origin == "answer"]), yes)


class Budgets(StoreCase):
    def test_the_question_budget_refuses_the_call(self) -> None:
        example = EXAMPLES["e3"]
        got = run_call(example, example.runs[0], self.store, options=Options(max_questions=2))
        self.assertEqual(got.end, "refused")
        self.assertEqual(got.decisions.refused.reason, "budget")
        self.assertEqual(len(got.questions), 2)


class OnlyMessages(StoreCase):
    def setUp(self) -> None:
        super().setUp()
        self.example = EXAMPLES["e6"]

    def make(self, analyse=None, no=False):
        execution = FakeExecution(self.example, self.example.runs[0].world)
        decisions = Decisions(
            FakeJudge(self.store), Scripted(lambda q: no), self.store, ALICE, self.example.tool
        )
        loop = Loop(None, {}, self.example.tool, decisions, execution, analyse=analyse or analyse_of(self.example))
        return loop, execution, decisions

    def test_begin_publishes_the_analysis_to_both_planes(self) -> None:
        loop, execution, _ = self.make()
        self.assertIsNone(loop.S)
        S = loop.begin()
        self.assertIs(loop.S, S)
        self.assertIs(execution.S, S)

    def test_the_loop_passes_the_tool_name_and_known(self) -> None:
        seen = []

        def analyse(fn, args, known, *, name=None):
            seen.append((fn, dict(args), name, dict(known)))
            return self.example.analyse(known)

        loop, execution, _ = self.make(analyse)
        loop.fn, loop.args = "the-tool", {"item": "sku-7"}
        loop.begin()
        self.assertEqual(seen[0], ("the-tool", {"item": "sku-7"}, "reserve", {}))

    def test_begin_raises_refused_unchanged(self) -> None:
        loop, execution, decisions = self.make(no=True)
        with self.assertRaises(Refused) as caught:
            loop.begin()
        self.assertIs(caught.exception, decisions.refused)
        self.assertEqual(len(execution.refusals), 1)

    def test_reached_on_an_acquired_access_does_nothing(self) -> None:
        self.new_session()
        loop, execution, decisions = self.make()
        # E6 start: @1 and @2 are asked at the start; here they are already in the session.
        for name in ("@1", "@2"):
            a = self.example.analyse({}).item(self.example.where(name))
            decisions._acquired.add((a.action, str(a.resource.value)))
        calls = []
        loop.analyse = lambda *args, **kw: calls.append(1) or self.example.analyse({})
        loop.reached(self.example.analyse({}).item(self.example.where("@1")))
        self.assertEqual(calls, [])

    def test_reached_decides_a_real_access_that_differs_from_the_forecast(self) -> None:
        execution = FakeExecution(self.example, self.example.runs[0].world)
        decisions = Decisions(FakeJudge(self.store), Scripted([]), self.store, ALICE, self.example.tool)
        loop = Loop(None, {}, self.example.tool, decisions, execution, analyse=analyse_of(self.example))
        loop.begin()
        real = Access(self.example.where("@4"), "file::write", Expr.of("/srv/shop/other.txt"))
        before = len(decisions.questions)
        loop.reached(real)
        self.assertEqual(len(decisions.questions), before + 1)
        self.assertEqual(decisions.questions[-1].accesses, (real,))
        self.assertTrue(decisions.acquired(real))

    def test_result_settles_only_when_a_record_waits_on_it(self) -> None:
        # E2, all yes: after @1 is performed no record waits on it: one analysis to look, no settle.
        example = EXAMPLES["e2"]
        execution = FakeExecution(example, example.runs[0].world)
        decisions = Decisions(FakeJudge(self.store), Scripted([]), self.store, ALICE, example.tool)
        counted = []

        def analyse(fn, args, known, *, name=None):
            counted.append(len(known))
            return example.analyse(known)

        loop = Loop(None, {}, example.tool, decisions, execution, analyse=analyse)
        loop.begin()
        result = example.result(execution.world, example.where("@1"))
        execution.known[example.where("@1")] = result
        counted.clear()
        loop.result(example.analyse({}).item(example.where("@1")), result)
        self.assertEqual(counted, [1])

    def test_result_settles_while_a_record_waits_on_the_access(self) -> None:
        # E6, in a new session: @3 waits on the UPDATE (@2): its result releases the question.
        example = self.example
        execution = FakeExecution(example, example.runs[0].world)
        decisions = Decisions(FakeJudge(self.store), Scripted([]), self.store, ALICE, example.tool)
        loop = Loop(None, {}, example.tool, decisions, execution, analyse=analyse_of(example))
        loop.begin()
        self.assertEqual([example.name_of(a.where) for q in decisions.questions for a in q.accesses], ["@1", "@2"])
        for name in ("@1", "@2"):
            execution.known[example.where(name)] = example.result(execution.world, example.where(name))
        loop.result(example.analyse({}).item(example.where("@2")), execution.known[example.where("@2")])
        self.assertEqual([example.name_of(a.where) for q in decisions.questions for a in q.accesses][-1], "@3")


@unittest.skipIf(shutil.which("cedar") is None, "the cedar program is not installed")
class WithRealCedar(StoreCase):
    """The same calls with the real `Judge`: slangGraph's authorizer and the real `cedar` program."""

    def test_e3_and_e6_every_run(self) -> None:
        judge = Judge()
        for name in ("e3", "e6"):
            example = EXAMPLES[name]
            for call in example.runs:
                with self.subTest(example=name, run=call.title):
                    if call.new_session:
                        self.new_session()
                    got = run_call(example, call, self.store, judge=judge)
                    self.assertEqual(got.questions, call.questions)
                    self.assertEqual(got.writes, call.writes)
                    self.assertEqual(got.end, call.end)

    def test_a_stored_permit_is_found_by_cedar_on_the_next_call(self) -> None:
        judge = Judge()
        example = EXAMPLES["e3"]
        self.new_session()
        first = run_call(example, example.runs[0], self.store, judge=judge)
        again = run_call(example, example.runs[1], self.store, judge=judge)
        self.assertEqual(first.questions, example.runs[0].questions)
        self.assertEqual(again.questions, [])

    def test_a_forbid_refuses_with_no_question(self) -> None:
        forbid = (
            'forbid (principal, action == slangGraph::Action::"file::delete", resource) '
            'when { resource.selector like "/srv/data/*" };\n'
        )
        example = EXAMPLES["e3"]
        self.new_session()
        got = run_call(example, example.runs[0], self.store, judge=Judge(mac_forbids=forbid))
        self.assertEqual(got.end, "refused")
        self.assertIn("mac", got.decisions.refused.reason)
        # @1 and @3 were asked at the start; the first delete is forbidden before anything is asked about it.
        self.assertEqual(got.questions, ["@1", "@3"])
        self.assertEqual(got.writes, [])


if __name__ == "__main__":
    unittest.main()
