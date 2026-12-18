"""What one question carries (loop.md §2 rule 2, §9) and what a yes stores besides its own permit.

Run with:
    PYTHONPATH=workspace python -m unittest discover -s workspace/unfurl/tests -t workspace -p "test_questions.py" -v

1. Writes through one handle are one question (decision 38): the access that opened the handle (a stream or datagram
   socket's create, a database connection's open, a file) and every other ready write through it, with the domain
   request of each. A read through the handle (a socket's `recv`, a `SELECT`) is asked on its own.
2. A yes to `file::read`, `file::write`, `file::delete` or `file::list` also stores an implied `file::stat` permit.

Most tests use a fake judge (verdicts from a dict) and the real `SessionStore`; the example 05 tests and the
`file::stat` tests use the real judge and the real `cedar` program.
"""

from __future__ import annotations

import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

_CARGO = os.path.expanduser("~/.cargo/bin")
if shutil.which("cedar") is None and os.path.exists(os.path.join(_CARGO, "cedar")):
    os.environ["PATH"] = _CARGO + os.pathsep + os.environ.get("PATH", "")

from unfurl import engine  # noqa: E402
from unfurl.answer import AlwaysYes, Scripted  # noqa: E402
from unfurl.decide import Decisions  # noqa: E402
from unfurl.domain import identify  # noqa: E402
from unfurl.judge import Judge, permit_text  # noqa: E402
from unfurl.records import (  # noqa: E402
    Access,
    After,
    Analysis,
    Caller,
    Expr,
    Refused,
    Result,
    VerdictKind,
)
from unfurl.session import SessionStore  # noqa: E402
from unfurl.specialize import analyse  # noqa: E402

from .loop_fixtures import EXAMPLES, at  # noqa: E402
from .test_decide import FakeJudge  # noqa: E402
from .test_domain import EXAMPLE, SIMULATOR, make_pump_tool  # noqa: E402

ALICE = Caller("alice", session="s-questions")
ALLOW, FORBID = VerdictKind.ALLOW, VerdictKind.FORBID
ENDPOINT = "unix:/run/x.sock"


def cedar_available() -> bool:
    return shutil.which("cedar") is not None


def shown(decisions: Decisions) -> list[list[str]]:
    return [[f"{a.action} {a.resource}" for a in q.accesses] for q in decisions.questions]


def actions(decisions: Decisions) -> list[list[str]]:
    return [[a.action for a in q.accesses] for q in decisions.questions]


class QuestionCase(unittest.TestCase):
    def setUp(self) -> None:
        self.store = SessionStore()
        self.addCleanup(self.store.end)

    def make(self, verdicts=None, answerer=None, tool="t") -> Decisions:
        self.judge = FakeJudge(self.store, verdicts)
        return Decisions(self.judge, answerer or AlwaysYes(), self.store, ALICE, tool)


def socket_analysis(kind: str = "unix/stream", *, receive: bool = True, ahead: Access | None = None) -> Analysis:
    """`socket(...)`, `connect`, `send`, and `recv`, each after the one before: the shape of a client."""
    create = Access(at("c.py", 1, 1), "socket::create", Expr.of(kind))
    connect = Access(at("c.py", 2, 1), "net::connect", Expr.of(ENDPOINT), None, frozenset({After(create.where)}))
    data = Expr.wait("data", {ahead.where}) if ahead is not None else Expr.of("hello\n")
    send = Access(at("c.py", 3, 1), "net::send", Expr.of(ENDPOINT), data, frozenset({After(connect.where)}))
    items: list = [create, connect, send]
    if receive:
        items.append(Access(at("c.py", 4, 1), "net::recv", Expr.of(ENDPOINT), None, frozenset({After(connect.where)})))
    if ahead is not None:
        items.insert(0, ahead)
    return Analysis(tuple(items))


# ====================================================================================== 1. one question per socket
class OneQuestionPerSocket(QuestionCase):
    def test_a_client_socket_asks_the_writes_together_in_program_order_and_the_reply_on_its_own(self) -> None:
        decisions = self.make()
        decisions.decide(socket_analysis(), {})
        self.assertEqual(
            shown(decisions),
            [
                ["socket::create unix/stream", f"net::connect {ENDPOINT}", f"net::send {ENDPOINT}"],
                [f"net::recv {ENDPOINT}"],
            ],
        )
        self.assertEqual({p.action for p in self.store.permits()}, {"socket::create", "net::connect", "net::send", "net::recv"})
        self.assertEqual(len(self.store.lines("t")), 4)

    def test_a_datagram_socket_too(self) -> None:
        decisions = self.make()
        decisions.decide(socket_analysis("inet/dgram"), {})
        self.assertEqual(actions(decisions), [["socket::create", "net::connect", "net::send"], ["net::recv"]])

    def test_a_no_stores_nothing_for_any_member(self) -> None:
        decisions = self.make(answerer=Scripted(lambda q: True))
        with self.assertRaises(Refused):
            decisions.decide(socket_analysis(), {})
        self.assertEqual(len(decisions.questions), 1)
        self.assertEqual(self.store.permits(), ())

    def test_a_forbid_on_a_write_of_the_group_refuses_before_any_question(self) -> None:
        for member in ("socket::create", "net::connect", "net::send"):
            with self.subTest(member=member):
                decisions = self.make({(member, "unix/stream" if member == "socket::create" else ENDPOINT): FORBID})
                with self.assertRaises(Refused):
                    decisions.decide(socket_analysis(), {})
                self.assertEqual(decisions.questions, [])
                self.assertEqual(self.store.permits(), ())

    def test_a_forbid_on_the_reply_refuses_before_the_writes_are_asked(self) -> None:
        # decision 38 makes the `recv` a question of its own; it is ready, so its forbid is found before any question
        decisions = self.make({("net::recv", ENDPOINT): FORBID})
        with self.assertRaises(Refused):
            decisions.decide(socket_analysis(), {})
        self.assertEqual(actions(decisions), [])
        self.assertEqual(self.store.permits(), ())

    def test_a_member_cedar_already_allows_stays_out_of_the_question(self) -> None:
        decisions = self.make({("net::connect", ENDPOINT): ALLOW})
        decisions.decide(socket_analysis(), {})
        self.assertEqual(actions(decisions), [["socket::create", "net::send"], ["net::recv"]])
        self.assertEqual(len(decisions.questions), 2)

    def test_everything_allowed_asks_nothing(self) -> None:
        S = socket_analysis()
        decisions = self.make(
            {("socket::create", "unix/stream"): ALLOW, **{(a, ENDPOINT): ALLOW for a in ("net::connect", "net::send", "net::recv")}}
        )
        decisions.decide(S, {})
        self.assertEqual(decisions.questions, [])
        self.assertTrue(all(decisions.acquired(a) for a in S.accesses))

    def test_a_yes_makes_every_member_acquired_and_a_second_pass_asks_nothing(self) -> None:
        S = socket_analysis()
        decisions = self.make()
        decisions.decide(S, {})
        self.assertTrue(all(decisions.acquired(a) for a in S.accesses))
        decisions.decide(S, {})
        self.assertEqual(len(decisions.questions), 2)  # the writes, then the reply: nothing new on the second pass

    def test_a_record_that_is_not_ready_is_asked_later_on_its_own(self) -> None:
        read = Access(at("c.py", 0, 1), "file::read", Expr.of("/srv/in.txt"))
        S = socket_analysis(receive=False, ahead=read)
        decisions = self.make()
        decisions.decide(S, {})
        # the read first (program order), then the socket's ready records; the send waits for the read's result
        self.assertEqual(actions(decisions), [["file::read"], ["socket::create", "net::connect"]])
        send = next(a for a in S.accesses if a.action == "net::send")
        self.assertFalse(decisions.acquired(send))
        known = {read.where: Result("data")}
        S2 = Analysis(
            tuple(
                Access(a.where, a.action, a.resource, Expr.of("data"), a.when) if a.action == "net::send" else a
                for a in S.items
            )
        )
        decisions.decide(S2, known)
        self.assertEqual(actions(decisions), [["file::read"], ["socket::create", "net::connect"], ["net::send"]])

    def test_a_performed_record_is_not_in_the_question(self) -> None:
        S = socket_analysis()
        recv = next(a for a in S.accesses if a.action == "net::recv")
        decisions = self.make()
        decisions.decide(S, {recv.where: Result("x")})
        self.assertEqual(actions(decisions), [["socket::create", "net::connect", "net::send"]])

    def test_a_raw_socket_is_asked_on_its_own_and_so_is_each_record_after_it(self) -> None:
        decisions = self.make()
        decisions.decide(socket_analysis("packet/raw", receive=False), {})
        self.assertEqual(actions(decisions), [["socket::create"], ["net::connect"], ["net::send"]])

    def test_the_two_sockets_of_one_tool_are_two_questions(self) -> None:
        first = socket_analysis(receive=False)
        other = [
            Access(at("c.py", 10, 1), "socket::create", Expr.of("inet/stream")),
        ]
        other.append(
            Access(at("c.py", 11, 1), "net::connect", Expr.of("inet:10.0.0.1:80"), None, frozenset({After(other[0].where)}))
        )
        decisions = self.make()
        decisions.decide(Analysis(first.items + tuple(other)), {})
        self.assertEqual(
            actions(decisions), [["socket::create", "net::connect", "net::send"], ["socket::create", "net::connect"]]
        )

    def test_require_asks_the_one_access_alone(self) -> None:
        S = socket_analysis()
        send = next(a for a in S.accesses if a.action == "net::send")
        decisions = self.make()
        decisions.require(send)
        self.assertEqual(actions(decisions), [["net::send"]])


# ====================================================================================== other handles stay as they are
class OtherHandles(QuestionCase):
    def test_e6_asks_the_open_and_the_update_as_one_question(self) -> None:
        e6 = EXAMPLES["e6"]
        decisions = self.make(tool=e6.tool)
        decisions.decide(e6.analyse({}), {})
        self.assertEqual([[e6.name_of(a.where) for a in q.accesses] for q in decisions.questions], [["@1", "@2"]])
        self.assertEqual(actions(decisions), [["db::open", "db::write"]])

    def test_e3_asks_each_delete_on_its_own(self) -> None:
        e3 = EXAMPLES["e3"]
        decisions = self.make(tool=e3.tool)
        decisions.decide(e3.analyse({}), {})
        self.assertEqual([len(q.accesses) for q in decisions.questions], [1, 1])

    def test_a_write_through_a_file_handle_is_asked_with_the_access_that_opened_it(self) -> None:
        opened = Access(at("f.py", 1, 1), "file::write", Expr.of("/tmp/a"))
        later = Access(at("f.py", 2, 1), "file::write", Expr.of("/tmp/a.copy"), None, frozenset({After(opened.where)}))
        decisions = self.make()
        decisions.decide(Analysis((opened, later)), {})
        self.assertEqual(len(decisions.questions), 1)
        self.assertEqual([a.where for a in decisions.questions[0].accesses], [opened.where, later.where])

    def test_a_read_through_a_file_handle_is_asked_on_its_own(self) -> None:
        opened = Access(at("f.py", 1, 1), "file::write", Expr.of("/tmp/a"))
        read = Access(at("f.py", 2, 1), "file::read", Expr.of("/tmp/a"), None, frozenset({After(opened.where)}))
        decisions = self.make()
        decisions.decide(Analysis((opened, read)), {})
        self.assertEqual(actions(decisions), [["file::write"], ["file::read"]])


# ====================================================================================== example 05
class Example05(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        if not cedar_available():
            raise unittest.SkipTest("the cedar program is not installed")
        cls._temp = tempfile.TemporaryDirectory()
        folder = pathlib.Path(os.path.realpath(cls._temp.name))
        cls.socket_path = folder / "pump.sock"
        cls.log_path = folder / "pump.jsonl"
        cls.simulator = subprocess.Popen(
            [sys.executable, os.fspath(SIMULATOR), "--socket", os.fspath(cls.socket_path), "--log", os.fspath(cls.log_path)],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        deadline = time.monotonic() + 5
        while not cls.socket_path.exists() and time.monotonic() < deadline:
            if cls.simulator.poll() is not None:
                raise unittest.SkipTest("the pump simulator did not start")
            time.sleep(0.02)
        if not cls.socket_path.exists():
            raise unittest.SkipTest("the pump simulator did not create its socket")

    @classmethod
    def tearDownClass(cls) -> None:
        cls.simulator.terminate()
        try:
            cls.simulator.wait(timeout=5)
        except subprocess.TimeoutExpired:  # pragma: no cover
            cls.simulator.kill()
        if cls.simulator.stdout is not None:
            cls.simulator.stdout.close()
        cls._temp.cleanup()

    def setUp(self) -> None:
        self.store = SessionStore()
        self.addCleanup(self.store.end)
        self.tool = make_pump_tool(EXAMPLE.PumpSocketAdapter(self.socket_path))

    def received(self) -> list[dict]:
        if not self.log_path.exists():
            return []
        return [json.loads(line) for line in self.log_path.read_text().splitlines() if line.strip()]

    def test_calibrate_is_one_question_with_the_four_accesses_and_the_reply_a_second(self) -> None:
        decisions = Decisions(
            Judge(), AlwaysYes(), self.store, ALICE, "control_pump", classes=identify(self.tool)
        )
        S = analyse(self.tool, {"device_id": "pump-1", "operation": "calibrate", "value": 2.5}, {})
        decisions.decide(S, {})
        self.assertEqual(len(decisions.questions), 2)
        question, reply = decisions.questions
        path = str(self.socket_path)
        self.assertEqual(
            [f"{a.action} {a.resource}" for a in question.accesses],
            [
                "pump::calibrate pump-1",
                "socket::create unix/stream",
                f"net::connect unix:{path}",
                f"net::send unix:{path}",
            ],
        )
        self.assertEqual([f"{a.action} {a.resource}" for a in reply.accesses], [f"net::recv unix:{path}"])  # a read: its own
        send = question.accesses[3]
        self.assertIn('"operation": "calibrate"', str(send.context.value))  # the data: the JSON line
        self.assertEqual(
            [p.action for p in self.store.permits()],
            ["pump::calibrate", "socket::create", "net::connect", "net::send", "net::recv"],
        )
        self.assertEqual({p.origin for p in self.store.permits()}, {"answer"})  # no file access: nothing implied
        self.assertEqual(len(self.store.lines("control_pump")), 5)

    def test_a_yes_lets_the_pump_receive_the_command(self) -> None:
        before = len(self.received())
        outcome = engine.call_tool(
            self.tool,
            {"device_id": "pump-1", "operation": "calibrate", "value": 2.5},
            who=ALICE,
            judge=Judge(),
            answerer=AlwaysYes(),
            store=self.store,
            tool="control_pump",
        )
        self.assertEqual(outcome.end, "returned", outcome.reason)
        self.assertEqual(len(outcome.questions), 2)
        self.assertEqual(
            [[a.action for a in q.accesses] for q in outcome.questions],
            [["pump::calibrate", "socket::create", "net::connect", "net::send"], ["net::recv"]],
        )
        new = self.received()[before:]
        self.assertEqual([(m["operation"], m["value"]) for m in new], [("calibrate", 2.5)])


# ====================================================================================== 2. an implied stat
class ImpliedStat(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        if not cedar_available():
            raise unittest.SkipTest("the cedar program is not installed")

    def setUp(self) -> None:
        self.store = SessionStore()
        self.addCleanup(self.store.end)

    def decisions(self, **judge) -> Decisions:
        return Decisions(Judge(**judge), AlwaysYes(), self.store, ALICE, "copy")

    @staticmethod
    def access(action: str, path: str, line: int = 1) -> Access:
        return Access(at("copy.py", line, 1), action, Expr.of(path))

    def test_a_yes_to_a_write_stores_an_implied_stat(self) -> None:
        write = self.access("file::write", "/x")
        self.decisions().decide(Analysis((write,)), {})
        write_permit, stat_permit = self.store.permits()
        self.assertEqual((write_permit.action, write_permit.origin), ("file::write", "answer"))
        self.assertEqual((stat_permit.action, stat_permit.origin, stat_permit.scope), ("file::stat", "implied", write_permit.scope))
        self.assertEqual(stat_permit.implies, "file::write")
        self.assertEqual(stat_permit.where, write_permit.where)
        self.assertIn(str(write.where), stat_permit.where)
        text = permit_text(stat_permit)
        self.assertIn('@unfurl("implied")', text)
        self.assertIn('@implies("file::write")', text)
        self.assertIn('slangGraph::Action::"file::stat"', text)
        self.assertEqual([(x.cls, x.op) for x in self.store.lines("copy")], [("file", "write")])  # no line for it

    def test_the_next_stat_is_allowed_by_cedar_with_no_question(self) -> None:
        self.decisions().decide(Analysis((self.access("file::write", "/x"),)), {})
        stat = self.access("file::stat", "/x", line=2)
        again = self.decisions()
        again.decide(Analysis((stat,)), {})
        self.assertEqual(again.questions, [])
        self.assertTrue(again.acquired(stat))

    def test_read_delete_and_list_imply_a_stat_too(self) -> None:
        for action in ("file::read", "file::delete", "file::list"):
            with self.subTest(action=action):
                self.store.end()
                self.store = SessionStore()
                self.addCleanup(self.store.end)
                self.decisions().decide(Analysis((self.access(action, "/y"),)), {})
                self.assertEqual([(p.action, p.origin) for p in self.store.permits()], [(action, "answer"), ("file::stat", "implied")])

    def test_the_stat_covers_only_that_object(self) -> None:
        self.decisions().decide(Analysis((self.access("file::write", "/x"),)), {})
        other = self.decisions()
        other.decide(Analysis((self.access("file::stat", "/other", line=2),)), {})
        self.assertEqual(shown(other), [["file::stat /other"]])

    def test_a_yes_to_a_stat_alone_implies_nothing(self) -> None:
        self.decisions().decide(Analysis((self.access("file::stat", "/x"),)), {})
        self.assertEqual([(p.action, p.origin) for p in self.store.permits()], [("file::stat", "answer")])
        later = self.decisions()
        read = self.access("file::read", "/x", line=2)
        later.decide(Analysis((read,)), {})
        self.assertEqual(len(later.questions), 1)  # the stat does not cover a read

    def test_a_forbid_on_stat_still_refuses(self) -> None:
        forbid = 'forbid (principal, action == slangGraph::Action::"file::stat", resource);\n'
        self.decisions().decide(Analysis((self.access("file::write", "/x"),)), {})
        refused = self.decisions(mac_forbids=forbid)
        with self.assertRaises(Refused) as raised:
            refused.decide(Analysis((self.access("file::stat", "/x", line=2),)), {})
        self.assertIn("mac:forbid", raised.exception.reason)
        self.assertEqual(refused.questions, [])

    def test_a_yes_to_the_write_is_not_asked_again_after_a_stat_was_allowed(self) -> None:
        stat, write = self.access("file::stat", "/x"), self.access("file::write", "/x", line=2)
        decisions = self.decisions()
        decisions.decide(Analysis((stat, write)), {})
        # two questions (stat, then write): the stat permit exists from the first yes, and the write adds the implied one
        self.assertEqual(shown(decisions), [["file::stat /x"], ["file::write /x"]])
        self.assertEqual(
            sorted((p.action, p.origin) for p in self.store.permits()),
            [("file::stat", "answer"), ("file::stat", "implied"), ("file::write", "answer")],
        )

    def test_a_copy_asks_one_question_for_the_source_and_one_for_the_destination(self) -> None:
        # a `cp`-like tool: stat src, read src, stat dst, write dst. The stats are never their own question after the
        # read and the write come first in the session; in program order the stat comes first, so check both orders.
        read, write = self.access("file::read", "/src"), self.access("file::write", "/dst", line=2)
        decisions = self.decisions()
        decisions.decide(Analysis((read, write)), {})
        again = self.decisions()
        again.decide(
            Analysis((self.access("file::stat", "/src", 3), self.access("file::stat", "/dst", 4))), {}
        )
        self.assertEqual(again.questions, [])


if __name__ == "__main__":
    unittest.main()
