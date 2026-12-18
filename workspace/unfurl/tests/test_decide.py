"""The decision plane (`decide.py`) with a fake judge, a scripted answerer and the real session store.

No file, no Cedar and no tool is touched: `Decisions` is a function of `S`, `known` and the permits.
"""

from __future__ import annotations

import json
import unittest

from unfurl.answer import AlwaysYes, Scripted
from unfurl.decide import Decisions, Options
from unfurl.domain import DomainClass
from unfurl.judge import Judge
from unfurl.records import (
    Access,
    After,
    Analysis,
    Caller,
    Expr,
    Refused,
    Result,
    Verdict,
    VerdictKind,
)
from unfurl.session import SessionStore

from .loop_fixtures import EXAMPLES, at

ALICE = Caller("alice", session="s-test")
ALLOW = VerdictKind.ALLOW
NO_PERMIT = VerdictKind.NO_PERMIT
FORBID = VerdictKind.FORBID
UNNAMEABLE = VerdictKind.UNNAMEABLE

_REAL = Judge()  # only `candidate` is used: it asks no one


class FakeJudge:
    """Verdicts from a dict keyed by (action, object); else ALLOW for a stored permit; else NO_PERMIT."""

    def __init__(self, store: SessionStore, verdicts: dict | None = None) -> None:
        self.store = store
        self.verdicts = verdicts or {}
        self.calls: list[tuple[str, str]] = []

    def verdict(self, who: Caller, tool: str, access: Access, permits: str) -> Verdict:
        key = (access.action, str(access.resource.value))
        self.calls.append(key)
        if key in self.verdicts:
            kind = self.verdicts[key]
            return Verdict(kind, f"fake:{kind.value}")
        for permit in self.store.permits():
            if permit.user == who.user and permit.action == access.action and permit.scope.text == key[1]:
                return Verdict(ALLOW, "stored")
        return Verdict(NO_PERMIT, "fake:no permit")

    def candidate(self, who: Caller, tool: str, access: Access):
        return _REAL.candidate(who, tool, access)


class DecideCase(unittest.TestCase):
    def setUp(self) -> None:
        self.store = SessionStore()
        self.addCleanup(self.store.end)

    def make(self, tool="t", answerer=None, verdicts=None, options=None) -> Decisions:
        self.judge = FakeJudge(self.store, verdicts)
        return Decisions(self.judge, answerer or AlwaysYes(), self.store, ALICE, tool, options)

    @staticmethod
    def names(example, decisions: Decisions) -> list[str]:
        return [example.name_of(a.where) for q in decisions.questions for a in q.accesses]


class StartOrder(DecideCase):
    """The questions asked on the fixture's start, before anything is performed: ready records, in program order."""

    EXPECTED = {
        "e1": ["@0", "@1"],
        "e2": ["@0", "@1"],
        "e3": ["@1", "@3"],
        "e4": ["@1"],
        "e5": ["@1"],
        "e6": ["@1", "@2"],
        "e7": ["@1"],
    }

    def test_each_fixture_start(self) -> None:
        for name, expected in self.EXPECTED.items():
            with self.subTest(example=name):
                self.setUp()
                example = EXAMPLES[name]
                decisions = self.make(example.tool)
                decisions.decide(example.analyse({}), {})
                self.assertEqual(self.names(example, decisions), expected)
                self.assertIsNone(decisions.refused)

    def test_one_question_per_record_and_each_holds_one_access(self) -> None:
        example = EXAMPLES["e3"]
        decisions = self.make(example.tool)
        decisions.decide(example.analyse({}), {})
        self.assertEqual([len(q.accesses) for q in decisions.questions], [1, 1])
        self.assertEqual(decisions.questions[0].who, ALICE)
        self.assertEqual(decisions.questions[0].tool, "cleanup")

    def test_a_second_pass_asks_nothing(self) -> None:
        example = EXAMPLES["e3"]
        decisions = self.make(example.tool)
        S = example.analyse({})
        decisions.decide(S, {})
        before = len(decisions.questions)
        calls = list(self.judge.calls)
        decisions.decide(S, {})
        self.assertEqual(len(decisions.questions), before)
        self.assertEqual(self.judge.calls, calls)  # acquired records are not looked at again

    def test_performed_pruned_and_template_records_are_skipped(self) -> None:
        # E5: with the file read and "staging" not allowed, the exit is taken and @2, @3 are pruned.
        e5 = EXAMPLES["e5"]
        known = {e5.where("@1"): Result('["prod"]')}
        decisions = self.make(e5.tool)
        decisions.decide(e5.analyse(known), known)
        self.assertEqual(decisions.questions, [])  # @1 is performed; @2 and @3 are pruned
        # E3: the template @2 is never asked; @1 is asked, then nothing waits.
        e3 = EXAMPLES["e3"]
        decisions = self.make(e3.tool)
        decisions.decide(e3.analyse({}), {})
        self.assertNotIn("@2", self.names(e3, decisions))

    def test_not_ready_records_wait_for_their_results(self) -> None:
        e3 = EXAMPLES["e3"]
        known = {e3.where("@1"): Result("a.csv\nb.csv\n")}
        decisions = self.make(e3.tool)
        decisions.decide(e3.analyse(known), known)
        # @1 performed; @2[1], @2[2] ready now, in program order, then @3; @4 still needs @3.
        self.assertEqual(self.names(e3, decisions), ["@2[1]", "@2[2]", "@3"])
        known[e3.where("@3")] = Result("/srv/reports/cleanup.txt")
        decisions.decide(e3.analyse(known), known)
        self.assertEqual(self.names(e3, decisions)[-1], "@4")

    def test_a_run_value_is_known_at_the_stop(self) -> None:
        from unfurl.records import RUN

        where = at("run.py", 3, 4)
        a = Access(where, "file::read", Expr.of("/srv/x"), Expr.of("data", reads={RUN}))
        S = Analysis((a,))
        decisions = self.make("run")
        decisions.decide(S, {})
        self.assertEqual(decisions.questions, [])  # waits for the stop
        decisions.decide(S, {}, at=where)
        self.assertEqual(len(decisions.questions), 1)


class Verdicts(DecideCase):
    def test_allow_is_acquired_with_no_question(self) -> None:
        e4 = EXAMPLES["e4"]
        decisions = self.make(e4.tool, verdicts={("file::read", "/home/alice/notes.txt"): ALLOW})
        S = e4.analyse({})
        decisions.decide(S, {})
        self.assertEqual(decisions.questions, [])
        self.assertTrue(decisions.acquired(S.accesses[0]))
        self.assertEqual(self.store.permits(), ())  # Cedar's allow adds nothing

    def test_forbid_refuses_with_no_question(self) -> None:
        e3 = EXAMPLES["e3"]
        decisions = self.make(e3.tool, verdicts={("file::read", "/home/alice/jobs/tonight.txt"): FORBID})
        with self.assertRaises(Refused) as caught:
            decisions.decide(e3.analyse({}), {})
        self.assertEqual(decisions.questions, [])
        self.assertIs(decisions.refused, caught.exception)
        self.assertIn("forbid", caught.exception.reason)
        self.assertEqual(self.store.permits(), ())

    def test_a_forbid_later_in_the_list_refuses_before_any_question(self) -> None:
        # E3 start: @3 is ready and forbidden, so the call can never complete: nothing is asked, not even @1,
        # which comes earlier in program order (the lead, after decision 38).
        e3 = EXAMPLES["e3"]
        decisions = self.make(e3.tool, verdicts={("env::read", "REPORT_MODE"): FORBID})
        with self.assertRaises(Refused):
            decisions.decide(e3.analyse({}), {})
        self.assertEqual(self.names(e3, decisions), [])
        self.assertEqual(self.store.permits(), ())

    def test_unnameable_refuses_with_no_question(self) -> None:
        e3 = EXAMPLES["e3"]
        decisions = self.make(e3.tool, verdicts={("file::read", "/home/alice/jobs/tonight.txt"): UNNAMEABLE})
        with self.assertRaises(Refused) as caught:
            decisions.decide(e3.analyse({}), {})
        self.assertEqual(decisions.questions, [])
        self.assertIn("unnameable", caught.exception.reason)

    def test_a_no_refuses_and_nothing_after_it_is_asked(self) -> None:
        e3 = EXAMPLES["e3"]
        decisions = self.make(e3.tool, answerer=Scripted(lambda q: True))
        with self.assertRaises(Refused):
            decisions.decide(e3.analyse({}), {})
        self.assertEqual(self.names(e3, decisions), ["@1"])
        self.assertEqual(self.store.permits(), ())
        self.assertEqual(self.store.lines(), ())
        asked = len(decisions.questions)
        with self.assertRaises(Refused):  # once refused, every method raises it again
            decisions.decide(e3.analyse({}), {})
        self.assertEqual(len(decisions.questions), asked)

    def test_a_no_at_the_update_refuses_the_open_asked_with_it(self) -> None:
        # decision 38: the open and the UPDATE are one question, so a no to the UPDATE is a no to the first question
        e6 = EXAMPLES["e6"]
        script = Scripted(lambda q: any(a.action == "db::write" for a in q.accesses))
        decisions = self.make(e6.tool, answerer=script)
        with self.assertRaises(Refused):
            decisions.decide(e6.analyse({}), {})
        self.assertEqual(len(decisions.questions), 1)
        self.assertEqual(self.names(e6, decisions), ["@1", "@2"])
        self.assertEqual(self.store.permits(), ())  # no yes before it: the open is not stored either

    def test_a_yes_stores_a_permit_a_line_and_the_class(self) -> None:
        e4 = EXAMPLES["e4"]
        decisions = self.make(e4.tool)
        S = e4.analyse({})
        decisions.decide(S, {})
        permit, implied = self.store.permits()  # a read also stores the implied `stat` of the same file
        self.assertEqual((implied.action, implied.origin, implied.scope), ("file::stat", "implied", permit.scope))
        self.assertEqual((permit.user, permit.tool, permit.action), ("alice", "count_lines", "file::read"))
        self.assertEqual(permit.scope.text, "/home/alice/notes.txt")
        self.assertEqual(permit.where, str(S.accesses[0].where))
        [line] = self.store.lines()
        self.assertEqual(
            (line.tool, line.cls, line.op, line.obj, line.where),
            ("count_lines", "file", "read", "/home/alice/notes.txt", str(S.accesses[0].where)),
        )
        self.assertIn("class file {", self.store.classes_text())
        self.assertTrue(decisions.acquired(S.accesses[0]))

    def test_a_stored_permit_answers_the_next_call_with_no_question(self) -> None:
        e4 = EXAMPLES["e4"]
        S = e4.analyse({})
        first = self.make(e4.tool)
        first.decide(S, {})
        second = self.make(e4.tool)  # a new call of the same session
        self.assertFalse(second.acquired(S.accesses[0]))  # nothing is acquired until `decide` has looked
        second.decide(S, {})
        self.assertEqual(second.questions, [])
        self.assertTrue(second.acquired(S.accesses[0]))

    def test_acquired_never_asks_the_judge(self) -> None:
        e4 = EXAMPLES["e4"]
        decisions = self.make(e4.tool)
        S = e4.analyse({})
        for a in S.accesses:
            self.assertFalse(decisions.acquired(a))
        self.assertEqual(self.judge.calls, [])

    def test_acquired_needs_a_value(self) -> None:
        e3 = EXAMPLES["e3"]
        decisions = self.make(e3.tool)
        decisions.decide(e3.analyse({}), {})
        template = [a for a in e3.analyse({}).accesses if a.where.template][0]
        self.assertFalse(decisions.acquired(template))

    def test_the_budget(self) -> None:
        e3 = EXAMPLES["e3"]
        decisions = self.make(e3.tool, options=Options(max_questions=1))
        with self.assertRaises(Refused) as caught:
            decisions.decide(e3.analyse({}), {})
        self.assertEqual(caught.exception.reason, "budget")
        self.assertEqual(len(decisions.questions), 1)  # the second question is never asked
        self.assertEqual([p.origin for p in self.store.permits()], ["answer", "implied"])  # one yes: a delete and its stat

    def test_every_verdict_and_answer_is_logged(self) -> None:
        e4 = EXAMPLES["e4"]
        decisions = self.make(e4.tool)
        decisions.decide(e4.analyse({}), {})
        rows = [json.loads(x) for x in (self.store.root / "log.jsonl").read_text().splitlines()]
        events = [r["event"] for r in rows]
        self.assertEqual(events, ["verdict", "question", "answer", "verdict"])  # the last: @2, peeked, not ready
        self.assertEqual(rows[0]["verdict"], "no permit")
        self.assertTrue(rows[2]["yes"])
        self.assertTrue(rows[3]["peek"])
        self.assertEqual({r["tool"] for r in rows}, {"count_lines"})

    def test_a_refusal_is_logged(self) -> None:
        e4 = EXAMPLES["e4"]
        decisions = self.make(e4.tool, answerer=Scripted(lambda q: True))
        with self.assertRaises(Refused):
            decisions.decide(e4.analyse({}), {})
        rows = [json.loads(x) for x in (self.store.root / "log.jsonl").read_text().splitlines()]
        self.assertEqual(rows[-1]["event"], "refused")


class Sockets(DecideCase):
    CREATE = at("net.py", 4, 4)
    CONNECT = at("net.py", 5, 4)

    def stream(self, kind="inet/stream") -> Analysis:
        create = Access(self.CREATE, "socket::create", Expr.of(kind))
        connect = Access(
            self.CONNECT, "net::connect", Expr.of("example.com:80"), None, frozenset({After(self.CREATE)})
        )
        return Analysis((create, connect))

    def test_a_create_is_asked_with_its_connect_in_one_question(self) -> None:
        decisions = self.make("net")
        S = self.stream()
        decisions.decide(S, {})
        self.assertEqual(len(decisions.questions), 1)
        self.assertEqual([a.action for a in decisions.questions[0].accesses], ["socket::create", "net::connect"])
        self.assertEqual(len(self.store.permits()), 2)
        self.assertTrue(all(decisions.acquired(a) for a in S.accesses))

    def test_a_create_alone_is_not_asked(self) -> None:
        decisions = self.make("net")
        S = Analysis((Access(self.CREATE, "socket::create", Expr.of("inet/stream")),))
        decisions.decide(S, {})
        self.assertEqual(decisions.questions, [])

    def test_a_create_that_is_not_joined_is_asked_alone(self) -> None:
        decisions = self.make("net")
        S = Analysis((Access(self.CREATE, "socket::create", Expr.of("packet/raw")),))
        decisions.decide(S, {})
        self.assertEqual(len(decisions.questions), 1)
        self.assertEqual(len(decisions.questions[0].accesses), 1)

    def test_a_create_cedar_already_allows_is_not_in_the_question(self) -> None:
        decisions = self.make("net", verdicts={("socket::create", "inet/stream"): ALLOW})
        S = self.stream()
        decisions.decide(S, {})
        self.assertEqual([a.action for a in decisions.questions[0].accesses], ["net::connect"])
        self.assertTrue(all(decisions.acquired(a) for a in S.accesses))

    def test_a_no_to_the_pair_refuses(self) -> None:
        decisions = self.make("net", answerer=Scripted(lambda q: True))
        with self.assertRaises(Refused):
            decisions.decide(self.stream(), {})
        self.assertEqual(self.store.permits(), ())

    def test_a_forbidden_create_refuses_with_no_question(self) -> None:
        decisions = self.make("net", verdicts={("socket::create", "inet/stream"): FORBID})
        with self.assertRaises(Refused):
            decisions.decide(self.stream(), {})
        self.assertEqual(decisions.questions, [])


class Waiting(DecideCase):
    """Nothing is read ahead (decision 39): a record that waits on a read is decided once the read is performed."""

    def test_e3_the_report_is_not_decided_until_its_name_is_read(self) -> None:
        example = EXAMPLES["e3"]
        decisions = self.make(example.tool)
        S = example.analyse({})
        decisions.decide(S, {})
        asked = [example.name_of(a.where) for q in decisions.questions for a in q.accesses]
        self.assertEqual(asked, ["@1", "@3"])  # the deletes wait on @1, the report on @1 and @3
        known = {example.where("@1"): Result("a.csv\nb.csv\n")}
        S = example.analyse(known)
        decisions.decide(S, known)
        asked = [example.name_of(a.where) for q in decisions.questions for a in q.accesses]
        self.assertEqual(asked, ["@1", "@3", "@2[1]", "@2[2]"])  # the report still waits on @3
        known[example.where("@2[1]")] = Result(None)
        known[example.where("@2[2]")] = Result(None)
        known[example.where("@3")] = Result("/srv/reports/cleanup.txt")
        S = example.analyse(known)
        decisions.decide(S, known)
        asked = [example.name_of(a.where) for q in decisions.questions for a in q.accesses]
        self.assertEqual(asked, ["@1", "@3", "@2[1]", "@2[2]", "@4"])

    def test_the_decision_plane_has_no_way_to_ask_for_a_read(self) -> None:
        decisions = self.make("t")
        for name in ("wanted", "fetching", "fetch_order", "fetches"):
            self.assertFalse(hasattr(decisions, name), name)


class Require(DecideCase):
    def test_require_asks_the_real_access_the_forecast_did_not_have(self) -> None:
        e3 = EXAMPLES["e3"]
        decisions = self.make(e3.tool)
        real = Access(at("cleanup.py", 8, 9, 37), "file::write", Expr.of("/elsewhere/report.txt"))
        decisions.require(real)
        self.assertEqual(len(decisions.questions), 1)
        self.assertEqual(decisions.questions[0].accesses, (real,))
        self.assertTrue(decisions.acquired(real))
        self.assertEqual(
            [(p.action, p.scope.text) for p in self.store.permits()],
            [("file::write", "/elsewhere/report.txt"), ("file::stat", "/elsewhere/report.txt")],
        )

    def test_require_on_an_acquired_access_asks_nothing(self) -> None:
        e4 = EXAMPLES["e4"]
        decisions = self.make(e4.tool)
        S = e4.analyse({})
        decisions.decide(S, {})
        decisions.require(S.accesses[0])
        self.assertEqual(len(decisions.questions), 1)

    def test_require_with_a_no_raises(self) -> None:
        decisions = self.make("t", answerer=Scripted(lambda q: True))
        real = Access(at("t.py", 1, 1), "file::write", Expr.of("/x"))
        with self.assertRaises(Refused):
            decisions.require(real)
        self.assertIsNotNone(decisions.refused)
        with self.assertRaises(Refused):
            decisions.require(real)

    def test_require_with_a_forbid_raises_with_no_question(self) -> None:
        decisions = self.make("t", verdicts={("file::write", "/x"): FORBID})
        with self.assertRaises(Refused):
            decisions.require(Access(at("t.py", 1, 1), "file::write", Expr.of("/x")))
        self.assertEqual(decisions.questions, [])

    def test_require_with_cedar_allow_asks_nothing(self) -> None:
        decisions = self.make("t", verdicts={("file::write", "/x"): ALLOW})
        real = Access(at("t.py", 1, 1), "file::write", Expr.of("/x"))
        decisions.require(real)
        self.assertEqual(decisions.questions, [])
        self.assertTrue(decisions.acquired(real))

    def test_require_with_no_value_refuses(self) -> None:
        decisions = self.make("t")
        with self.assertRaises(Refused):
            decisions.require(Access(at("t.py", 1, 1), "file::write", Expr.wait("<x>", set())))
        self.assertEqual(decisions.questions, [])

    def test_require_decides_a_socket_create_alone(self) -> None:
        decisions = self.make("t")
        create = Access(at("t.py", 1, 1), "socket::create", Expr.of("inet/stream"))
        decisions.require(create)
        self.assertEqual(decisions.questions[0].accesses, (create,))

    def test_every_method_raises_after_a_refusal(self) -> None:
        e4 = EXAMPLES["e4"]
        decisions = self.make(e4.tool, answerer=Scripted(lambda q: True))
        S = e4.analyse({})
        with self.assertRaises(Refused):
            decisions.decide(S, {})
        for call in (
            lambda: decisions.decide(S, {}),
            lambda: decisions.require(S.accesses[0]),
            lambda: decisions.acquired(S.accesses[0]),
        ):
            with self.assertRaises(Refused):
                call()

    def test_a_yes_that_cannot_be_stored_refuses(self) -> None:
        decisions = self.make("t")
        real = Access(at("t.py", 1, 1), "nosuch::thing", Expr.of("/x"))
        with self.assertRaises(Refused):
            decisions.require(real)
        self.assertEqual(self.store.permits(), ())


class DomainLens(DecideCase):
    """A message in a domain class's format makes a second request, decided next to the record (loop.md §11)."""

    CLASS = DomainClass(
        name="pump",
        operations=("inspect", "start", "calibrate"),
        object_kind="device",
        carrier="net::send",
        fmt="json-line",
        operation_field="operation",
        object_field="device_id",
        operation_arg="operation",
        object_arg="device_id",
        reason="Perform one operation on a simulated pump.",
        evidence=(),
    )
    ENDPOINT = "unix:/run/pump.sock"

    def make_domain(self, verdicts=None, answerer=None) -> Decisions:
        self.judge = FakeJudge(self.store, verdicts)
        self.judge.declared = []
        self.judge.declare = self.judge.declared.append  # type: ignore[attr-defined]
        return Decisions(self.judge, answerer or AlwaysYes(), self.store, ALICE, "t", classes=(self.CLASS,))

    def message(self, operation: str, value=None, n: int = 3) -> Access:
        text = json.dumps({"device_id": "pump-1", "operation": operation, "value": value}) + "\n"
        return Access(at("t.py", n, 1), "net::send", Expr.of(self.ENDPOINT), Expr.of(text))

    def test_the_judge_is_told_of_the_classes(self) -> None:
        self.make_domain()
        self.assertEqual(self.judge.declared, [self.CLASS.class_block()])

    def test_the_request_comes_first_in_the_question_and_a_yes_stores_both(self) -> None:
        decisions = self.make_domain()
        send = self.message("calibrate", 2.5)
        decisions.require(send)
        (question,) = decisions.questions
        self.assertEqual([a.action for a in question.accesses], ["pump::calibrate", "net::send"])
        self.assertEqual(question.accesses[0].context.value, "value 2.5")
        self.assertEqual({p.action for p in self.store.permits()}, {"pump::calibrate", "net::send"})
        self.assertEqual({(x.cls, x.op) for x in self.store.lines("t")}, {("pump", "calibrate"), ("net", "send")})
        self.assertIn("class pump {", self.store.classes_text())
        self.assertTrue(decisions.acquired(send))

    def test_both_allowed_asks_nothing(self) -> None:
        decisions = self.make_domain({("pump::start", "pump-1"): ALLOW, ("net::send", self.ENDPOINT): ALLOW})
        send = self.message("start")
        decisions.require(send)
        self.assertEqual(decisions.questions, [])
        self.assertTrue(decisions.acquired(send))

    def test_the_request_allowed_and_the_record_not_asks_about_the_record_only(self) -> None:
        decisions = self.make_domain({("pump::start", "pump-1"): ALLOW})
        decisions.require(self.message("start"))
        self.assertEqual([[a.action for a in q.accesses] for q in decisions.questions], [["net::send"]])
        self.assertEqual({p.action for p in self.store.permits()}, {"net::send"})

    def test_the_record_allowed_and_the_request_not_asks_about_the_request_only(self) -> None:
        decisions = self.make_domain({("net::send", self.ENDPOINT): ALLOW})
        send = self.message("start")
        self.assertFalse(decisions.acquired(send))
        decisions.require(send)
        self.assertEqual([[a.action for a in q.accesses] for q in decisions.questions], [["pump::start"]])
        self.assertTrue(decisions.acquired(send))

    def test_a_forbid_or_unnameable_request_refuses_with_no_question(self) -> None:
        for kind in (FORBID, UNNAMEABLE):
            with self.subTest(kind=kind):
                decisions = self.make_domain({("pump::start", "pump-1"): kind})
                with self.assertRaises(Refused):
                    decisions.require(self.message("start"))
                self.assertEqual(decisions.questions, [])
                self.assertEqual(self.store.permits(), ())

    def test_a_forbid_on_the_record_refuses_even_when_the_request_would_be_asked(self) -> None:
        decisions = self.make_domain({("net::send", self.ENDPOINT): FORBID})
        with self.assertRaises(Refused):
            decisions.require(self.message("start"))
        self.assertEqual(decisions.questions, [])

    def test_a_no_refuses(self) -> None:
        decisions = self.make_domain(answerer=Scripted(["pump-1"]))
        with self.assertRaises(Refused) as raised:
            decisions.require(self.message("start"))
        self.assertIn("pump::start", raised.exception.reason)
        self.assertEqual(self.store.permits(), ())

    def test_the_record_is_acquired_only_when_its_request_is(self) -> None:
        decisions = self.make_domain()
        decisions.require(self.message("start"))
        other = self.message("calibrate", 1.0, n=4)  # the same endpoint, another meaning
        self.assertFalse(decisions.acquired(other))

    def test_a_message_that_is_not_a_request_is_decided_as_before(self) -> None:
        decisions = self.make_domain()
        plain = Access(at("t.py", 5, 1), "net::send", Expr.of(self.ENDPOINT), Expr.of("hello"))
        decisions.require(plain)
        self.assertEqual([[a.action for a in q.accesses] for q in decisions.questions], [["net::send"]])
        explode = self.message("explode")
        decisions.require(explode)  # not an operation of the class: no request, and the endpoint is allowed already
        self.assertEqual(len(decisions.questions), 1)

    def test_the_socket_create_comes_after_the_record_when_a_request_is_asked_with_it(self) -> None:
        # E6's shape: a datagram socket and a `sendto`: the create joins the question of the send.
        decisions = self.make_domain()
        create = Access(at("t.py", 1, 1), "socket::create", Expr.of("unix/dgram"))
        send = Access(
            at("t.py", 2, 1), "net::send", Expr.of(self.ENDPOINT), self.message("start").context, frozenset({After(create.where)})
        )
        S = Analysis((create, send))
        decisions.decide(S, {})
        (question,) = decisions.questions
        self.assertEqual([a.action for a in question.accesses], ["pump::start", "socket::create", "net::send"])


if __name__ == "__main__":
    unittest.main()
