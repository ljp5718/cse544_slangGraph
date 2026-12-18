"""Domain classes (`domain.py`): identified from the code of example 05, read from a message, and decided as a lens.

Run with:
    PYTHONPATH=workspace python -m unittest discover -s workspace/unfurl/tests -t workspace -p "test_domain.py" -v

The decision tests use the real judge, the real `cedar` program and a real `SessionStore`. The end-to-end tests start
example 05's pump simulator in a temporary folder.
"""

from __future__ import annotations

import functools
import importlib
import json
import os
import pathlib
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from typing import Literal

_CARGO = os.path.expanduser("~/.cargo/bin")
if shutil.which("cedar") is None and os.path.exists(os.path.join(_CARGO, "cedar")):
    os.environ["PATH"] = _CARGO + os.pathsep + os.environ.get("PATH", "")

WORKSPACE = pathlib.Path(__file__).resolve().parents[2]
if str(WORKSPACE) not in sys.path:
    sys.path.insert(0, str(WORKSPACE))

from unfurl import domain, engine  # noqa: E402
from unfurl.answer import AlwaysYes, Scripted  # noqa: E402
from unfurl.decide import Decisions  # noqa: E402
from unfurl.domain import DomainClass, identify, request_of  # noqa: E402
from unfurl.judge import Judge  # noqa: E402
from unfurl.records import Access, After, Caller, Expr, Refused, Site, Where  # noqa: E402
from unfurl.session import SessionStore  # noqa: E402
from unfurl.specialize import analyse  # noqa: E402

ALICE = Caller("alice", session="s-domain")
EXAMPLE = importlib.import_module("05_custom_class_quickstart")
SIMULATOR = WORKSPACE / "05_pump_simulator.py"
DOCSTRING = "Perform one operation on a simulated pump."


def make_pump_tool(adapter, name: str = "control_pump"):
    """The tool `build_demo` makes, without the decorators and the security configuration around it."""

    def control_pump(device_id, operation, value=None):
        """Perform one operation on a simulated pump."""
        return adapter.execute(device_id, operation, value)

    control_pump.__name__ = name
    return control_pump


def strip(text: str) -> list[str]:
    """Lines of a slangGraph text without comments, blank lines and extra spaces."""
    lines = []
    for line in text.splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            lines.append(" ".join(line.split()))
    return lines


class PumpCase(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.path = os.path.join(os.path.realpath(self._temp.name), "pump.sock")
        self.adapter = EXAMPLE.PumpSocketAdapter(pathlib.Path(self.path))
        self.tool = make_pump_tool(self.adapter)


# ====================================================================================== 1. identify
class IdentifyExample05(PumpCase):
    def test_the_class_of_example_05(self) -> None:
        (cls,) = identify(self.tool)
        self.assertEqual(cls.name, "pump")
        self.assertEqual(cls.operations, ("inspect", "start", "stop", "set_flow", "calibrate"))
        self.assertEqual(cls.object_kind, "device")
        self.assertEqual(cls.carrier, "net::send")
        self.assertEqual(cls.fmt, "json-line")
        self.assertEqual((cls.operation_field, cls.object_field), ("operation", "device_id"))
        self.assertEqual((cls.operation_arg, cls.object_arg), ("operation", "device_id"))
        self.assertEqual(cls.reason, DOCSTRING)

    def test_the_operations_keep_the_order_of_the_literal(self) -> None:
        (cls,) = identify(self.tool)
        self.assertEqual(cls.operations, ("inspect", "start", "stop", "set_flow", "calibrate"))
        self.assertNotEqual(cls.operations, tuple(sorted(cls.operations)))
        self.assertEqual(set(cls.operations), set(EXAMPLE.OPERATIONS))

    def test_the_evidence_says_where_each_part_came_from(self) -> None:
        (cls,) = identify(self.tool)
        text = "\n".join(cls.evidence)
        self.assertIn("OPERATIONS at 05_custom_class_quickstart.py:35", text)
        self.assertIn("DEVICE_ID at 05_custom_class_quickstart.py", text)
        self.assertIn("class PumpSocketAdapter", text)
        self.assertIn("`value` is a calibration offset, between -10 and 10", text)
        self.assertIn("`value` is a flow rate, between 0 and 100", text)

    def test_the_class_block_matches_the_hand_written_one(self) -> None:
        (cls,) = identify(self.tool)
        ours, theirs = strip(cls.class_block()), strip(EXAMPLE.CLASSES)
        for keyword in ("class pump {", "operations", "object"):
            self.assertEqual(
                [x for x in ours if x.startswith(keyword)], [x for x in theirs if x.startswith(keyword)], keyword
            )
        self.assertIn("normalizer unfurl.exact", ours)  # theirs is `identity`
        self.assertIn("enforced_by framework", ours)  # theirs is `trusted_tool`
        self.assertEqual(ours[-1], "}")

    def test_the_map_lines_match_the_hand_written_ones(self) -> None:
        (cls,) = identify(self.tool)
        theirs = [x for x in strip(EXAMPLE.MANIFEST) if x.startswith("map ")]
        self.assertEqual(len(theirs), 5)
        self.assertEqual([" ".join(x.split()) for x in cls.manifest_lines()], theirs)

    def test_the_class_block_is_accepted_by_slanggraph(self) -> None:
        from langgraph.prebuilt.security.object_policy import EnforcementKind, parse_security_manifest

        from unfurl.judge import _Enforcer
        from unfurl.runtime_classes import NORMALIZER, exact_normalizer

        (cls,) = identify(self.tool)
        parse_security_manifest(
            cls.class_block() + "tool t {\n  runs inprocess\n  pump calibrate @{x} need\n  returns normal\n}\n",
            normalizers={NORMALIZER: exact_normalizer},
            enforcers={EnforcementKind.FRAMEWORK: _Enforcer()},
        )

    def test_once_per_tool(self) -> None:
        self.assertIs(identify(self.tool), identify(self.tool))

    def test_a_decorated_tool_gives_the_same_class(self) -> None:
        def decorate(f):
            @functools.wraps(f)
            def wrapper(*args, **kwargs):
                return f(*args, **kwargs)

            return wrapper

        self.assertEqual(identify(decorate(self.tool)), identify(self.tool))

    def test_the_tool_object_of_a_library_is_read_through_its_func(self) -> None:
        class FakeTool:  # the shape of a langchain `StructuredTool`: the function is in `.func`
            def __init__(self, func) -> None:
                self.func = func

        self.assertEqual(identify(FakeTool(self.tool)), identify(self.tool))

    def test_the_tool_that_reaches_the_adapter_through_a_helper(self) -> None:
        adapter = self.adapter

        def helper(device, op, amount):
            return adapter.execute(device, op, amount)

        def indirect(pump_id, command, amount=None):
            return helper(pump_id, command, amount)

        (cls,) = identify(indirect)
        self.assertEqual((cls.operation_arg, cls.object_arg), ("command", "pump_id"))
        self.assertEqual(cls.name, "pump")

    def test_the_arguments_that_do_not_flow_into_the_fields_are_none(self) -> None:
        adapter = self.adapter

        def calibrate_only(offset):
            return adapter.execute("pump-1", "calibrate", offset)

        (cls,) = identify(calibrate_only)
        self.assertEqual((cls.operation_arg, cls.object_arg), (None, None))
        self.assertEqual(cls.manifest_lines(), [])


class IdentifyNothing(PumpCase):
    def test_a_tool_with_no_domain_gives_nothing(self) -> None:
        def reads(path):
            with open(path) as handle:
                return handle.read()

        self.assertEqual(identify(reads), ())

    def test_a_tool_that_sends_a_message_nothing_checks_gives_nothing(self) -> None:
        path = self.path

        def sends(device_id, operation):
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                s.connect(path)
                s.sendall((json.dumps({"device_id": device_id, "operation": operation}) + "\n").encode())

        self.assertEqual(identify(sends), ())

    def test_not_a_function_gives_nothing(self) -> None:
        self.assertEqual(identify(42), ())
        self.assertEqual(identify(len), ())


# ---- other adapters, to show nothing is written for example 05 alone
ACTIONS = ("open", "close", "vent")
SOCKET = {"path": ""}


class ValveClient:
    """Talks to the valve controller."""

    def __init__(self, path: str) -> None:
        self.path = path

    def move(self, valve_id: str, action: str, percent: int | None = None) -> dict:
        if valve_id != "valve-7":
            raise ValueError("unknown valve")
        if action not in ACTIONS:
            raise ValueError("unknown action")
        message = {"valve_id": valve_id, "action": action, "percent": percent}
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.connect(self.path)
            s.sendall(json.dumps(message).encode() + b"\n")
        return {}


class LabelledValveClient:
    """Operations: open, close, flush."""

    def __init__(self, path: str) -> None:
        self.path = path

    def move(self, valve_id: str, action: str) -> dict:
        if valve_id != "valve-7":
            raise ValueError("unknown valve")
        if action not in ACTIONS:
            raise ValueError("unknown action")
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.connect(self.path)
            s.sendall((json.dumps({"valve_id": valve_id, "action": action}) + "\n").encode())
        return {}


def literal_move(path: str, gate_id: str, command: Literal["raise", "lower"]) -> None:
    if gate_id != "gate-2":
        raise ValueError("unknown gate")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.connect(path)
        s.sendall((json.dumps(dict(gate_id=gate_id, command=command)) + "\n").encode())


class IdentifyOtherCode(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.path = os.path.join(os.path.realpath(self._temp.name), "valves.sock")

    def test_another_class_name_other_fields_and_another_way_to_write_the_line(self) -> None:
        client = ValveClient(self.path)

        def adjust(valve_id, action, percent=None):
            return client.move(valve_id, action, percent)

        (cls,) = identify(adjust)
        self.assertEqual(cls.name, "valve")
        self.assertEqual(cls.operations, ACTIONS)
        self.assertEqual((cls.operation_field, cls.object_field), ("action", "valve_id"))
        self.assertEqual(cls.object_kind, "valve")
        self.assertEqual(cls.fmt, "json-line")
        self.assertEqual(cls.manifest_lines()[0], "map action=open valve open @{valve_id} need")

    def test_prose_that_names_an_operation_the_code_does_not_have_gives_no_class(self) -> None:
        client = LabelledValveClient(self.path)

        def adjust(valve_id, action):
            return client.move(valve_id, action)

        self.assertEqual(identify(adjust), ())

    def test_a_literal_annotation_gives_the_operations(self) -> None:
        path = os.path.join(os.path.dirname(self.path), "gate.sock")

        def gate(gate_id: str, command: Literal["raise", "lower"]):
            return literal_move(path, gate_id, command)

        (cls,) = identify(gate)
        self.assertEqual(cls.operations, ("raise", "lower"))
        self.assertEqual((cls.operation_arg, cls.object_arg), ("command", "gate_id"))
        self.assertEqual(cls.name, "gate")


# ====================================================================================== 2. request_of
def send(message: object, action: str = "net::send") -> Access:
    text = message if isinstance(message, str) else json.dumps(message) + "\n"
    where = Where(Site("/tools/pump.py", 157, 0, 157, 30))
    return Access(where, action, Expr.of("unix:/run/pump.sock"), Expr.of(text), frozenset({After(Where(Site("/tools/pump.py", 156, 0, 156, 5)))}))


class RequestOf(PumpCase):
    def setUp(self) -> None:
        super().setUp()
        self.classes = identify(self.tool)

    def test_calibrate(self) -> None:
        carrier = send({"device_id": "pump-1", "operation": "calibrate", "value": 2.5})
        request = request_of(self.classes, carrier)
        assert request is not None
        self.assertEqual(request.action, "pump::calibrate")
        self.assertEqual(request.resource.value, "pump-1")
        self.assertEqual(request.context.value, "value 2.5")
        self.assertEqual(request.where, carrier.where)
        self.assertEqual(request.when, carrier.when)
        self.assertEqual((request.cls, request.op), ("pump", "calibrate"))

    def test_an_operation_with_no_other_field_has_no_context(self) -> None:
        request = request_of(self.classes, send({"device_id": "pump-1", "operation": "inspect", "value": None}))
        assert request is not None
        self.assertEqual(request.action, "pump::inspect")
        self.assertIsNone(request.context)

    def test_an_operation_that_is_not_in_the_set(self) -> None:
        self.assertIsNone(request_of(self.classes, send({"device_id": "pump-1", "operation": "explode"})))

    def test_malformed_messages(self) -> None:
        bad = [
            "not json\n",
            '{"device_id": "pump-1", "operation": "start"}',  # a line needs its newline
            "[1, 2]\n",
            '"calibrate"\n',
            {"operation": "start"},  # no object
            {"device_id": "pump-1"},  # no operation
            {"device_id": 7, "operation": "start"},
            {"device_id": "", "operation": "start"},
            {"device_id": "pump-1", "operation": ["start"]},
        ]
        for message in bad:
            with self.subTest(message=message):
                self.assertIsNone(request_of(self.classes, send(message)))

    def test_only_the_carrier_action_with_a_known_context(self) -> None:
        message = {"device_id": "pump-1", "operation": "start", "value": None}
        self.assertIsNone(request_of(self.classes, send(message, "net::connect")))
        unknown = Access(send(message).where, "net::send", Expr.of("unix:/x"), Expr.wait("data", ()))
        self.assertIsNone(request_of(self.classes, unknown))
        nothing = Access(send(message).where, "net::send", Expr.of("unix:/x"), None)
        self.assertIsNone(request_of(self.classes, nothing))

    def test_no_classes_no_request(self) -> None:
        self.assertIsNone(request_of((), send({"device_id": "pump-1", "operation": "start"})))

    def test_bytes_are_read_as_text(self) -> None:
        carrier = send({"device_id": "pump-1", "operation": "stop"})
        as_bytes = Access(carrier.where, carrier.action, carrier.resource, Expr.of(carrier.context.value.encode()), carrier.when)
        request = request_of(self.classes, as_bytes)
        assert request is not None
        self.assertEqual(request.action, "pump::stop")

    def test_it_does_not_change_the_access(self) -> None:
        carrier = send({"device_id": "pump-1", "operation": "start"})
        before = (carrier.action, carrier.resource, carrier.context)
        request_of(self.classes, carrier)
        self.assertEqual((carrier.action, carrier.resource, carrier.context), before)

    def test_a_class_that_is_a_value_object(self) -> None:
        (cls,) = self.classes
        self.assertIsInstance(cls, DomainClass)
        self.assertEqual(hash(cls), hash(identify(self.tool)[0]))


# ====================================================================================== 3. the decision plane
def cedar_available() -> bool:
    return shutil.which("cedar") is not None


class Decide(PumpCase):
    @classmethod
    def setUpClass(cls) -> None:
        if not cedar_available():
            raise unittest.SkipTest("the cedar program is not installed")

    def setUp(self) -> None:
        super().setUp()
        self.store = SessionStore()
        self.addCleanup(self.store.end)
        self.classes = identify(self.tool)

    def decisions(self, answerer=None, **judge) -> Decisions:
        self.judge = Judge(**judge)
        return Decisions(
            self.judge, answerer or AlwaysYes(), self.store, ALICE, "control_pump", classes=self.classes
        )

    def analysis(self, operation: str, value=None):
        return analyse(self.tool, {"device_id": "pump-1", "operation": operation, "value": value}, {})

    @staticmethod
    def shown(decisions: Decisions) -> list[list[str]]:
        return [[f"{a.action} {a.resource}" for a in q.accesses] for q in decisions.questions]

    def test_one_question_for_calibrate_shows_the_domain_meaning_first(self) -> None:
        decisions = self.decisions()
        decisions.decide(self.analysis("calibrate", 2.5), {})
        domain_questions = [q for q in decisions.questions if any(a.cls == "pump" for a in q.accesses)]
        self.assertEqual(len(domain_questions), 1)
        question = domain_questions[0]
        self.assertEqual(f"{question.accesses[0].action} {question.accesses[0].resource}", "pump::calibrate pump-1")
        self.assertEqual(question.accesses[0].context.value, "value 2.5")
        self.assertEqual(
            [a.action for a in question.accesses],
            ["pump::calibrate", "socket::create", "net::connect", "net::send"],  # the reply is a question of its own
        )
        # the request is not in the analysis and it is never performed: it only joins the question
        S = self.analysis("calibrate", 2.5)
        self.assertEqual([a.action for a in S.accesses if a.cls == "pump"], [])

    def test_the_writes_of_the_socket_join_the_one_question_and_the_reply_is_asked_on_its_own(self) -> None:
        decisions = self.decisions()
        decisions.decide(self.analysis("calibrate", 2.5), {})
        actions = [[a.action for a in q.accesses] for q in decisions.questions]
        self.assertEqual(actions, [["pump::calibrate", "socket::create", "net::connect", "net::send"], ["net::recv"]])

    def test_a_yes_stores_a_permit_and_a_line_for_each_and_declares_the_class(self) -> None:
        decisions = self.decisions()
        decisions.decide(self.analysis("calibrate", 2.5), {})
        permitted = {(p.action, p.scope.text) for p in self.store.permits()}
        self.assertIn(("pump::calibrate", "pump-1"), permitted)
        self.assertTrue(any(action == "net::send" for action, _ in permitted))
        lines = [(x.cls, x.op, x.obj) for x in self.store.lines("control_pump")]
        self.assertIn(("pump", "calibrate", "pump-1"), lines)
        self.assertIn("class pump {", self.store.classes_text())
        self.assertIn("pump calibrate @{unfurl_", self.store.manifest_text("control_pump")[0])

    def test_the_next_call_asks_nothing(self) -> None:
        first = self.decisions()
        first.decide(self.analysis("calibrate", 2.5), {})
        self.assertTrue(first.questions)
        again = self.decisions()
        again.decide(self.analysis("calibrate", 2.5), {})
        self.assertEqual(again.questions, [])
        S = self.analysis("calibrate", 2.5)
        again.decide(S, {})
        self.assertTrue(all(again.acquired(a) for a in S.accesses if not a.where.template))

    def test_a_permit_for_calibrate_does_not_cover_start(self) -> None:
        first = self.decisions()
        first.decide(self.analysis("calibrate", 2.5), {})
        other = self.decisions()
        other.decide(self.analysis("start"), {})
        self.assertEqual(self.shown(other), [["pump::start pump-1"]])  # the socket permits are held: only the new meaning

    def test_a_second_message_to_the_same_endpoint_is_decided_on_its_own(self) -> None:
        decisions = self.decisions()
        calibrate, start = self.analysis("calibrate", 2.5), self.analysis("start")
        send_a = next(a for a in calibrate.accesses if a.action == "net::send")
        send_b = next(a for a in start.accesses if a.action == "net::send")
        self.assertEqual(send_a.resource.value, send_b.resource.value)
        decisions.decide(calibrate, {})
        self.assertTrue(decisions.acquired(send_a))
        self.assertFalse(decisions.acquired(send_b))  # same endpoint, another request
        decisions.require(send_b)
        self.assertTrue(decisions.acquired(send_b))

    def test_a_forbid_on_the_domain_action_refuses_with_no_question(self) -> None:
        forbid = 'forbid (principal, action == slangGraph::Action::"pump::calibrate", resource);\n'
        decisions = self.decisions(mac_forbids=forbid)
        with self.assertRaises(Refused) as raised:
            decisions.decide(self.analysis("calibrate", 2.5), {})
        self.assertIn("mac:forbid", raised.exception.reason)
        self.assertEqual(decisions.questions, [])  # not even the connect that comes first
        self.assertEqual(self.store.permits(), ())
        # the other operations of the class are not forbidden
        other = self.decisions(mac_forbids=forbid)
        other.decide(self.analysis("inspect"), {})
        self.assertIsNone(other.refused)

    def test_a_forbid_on_the_basic_access_refuses_too(self) -> None:
        forbid = 'forbid (principal, action == slangGraph::Action::"net::send", resource);\n'
        decisions = self.decisions(mac_forbids=forbid)
        with self.assertRaises(Refused):
            decisions.decide(self.analysis("calibrate", 2.5), {})
        self.assertEqual(decisions.questions, [])  # the send is a member of the one question: its forbid comes first

    def test_a_no_to_the_question_refuses_and_stores_nothing_for_it(self) -> None:
        decisions = self.decisions(Scripted(lambda q: any(a.cls == "pump" for a in q.accesses)))
        with self.assertRaises(Refused) as raised:
            decisions.decide(self.analysis("calibrate", 2.5), {})
        self.assertIn("pump::calibrate", raised.exception.reason)
        self.assertNotIn("pump::calibrate", {p.action for p in self.store.permits()})
        self.assertNotIn("net::send", {p.action for p in self.store.permits()})

    # ---- example 05's own policy
    def test_inspect_is_allowed_by_the_example_policy_and_only_the_socket_is_asked(self) -> None:
        decisions = self.decisions(base_policy=EXAMPLE.POLICY)
        decisions.decide(self.analysis("inspect"), {})
        actions = [a.action for q in decisions.questions for a in q.accesses]
        self.assertTrue(actions)
        self.assertEqual([a for a in actions if a.startswith("pump::")], [])
        self.assertEqual(actions, ["socket::create", "net::connect", "net::send", "net::recv"])
        self.assertNotIn("pump::inspect", {p.action for p in self.store.permits()})

    def test_calibrate_is_not_allowed_by_the_example_policy_for_alice_and_a_no_refuses(self) -> None:
        decisions = self.decisions(
            Scripted(lambda q: any(a.cls == "pump" for a in q.accesses)), base_policy=EXAMPLE.POLICY
        )
        with self.assertRaises(Refused):
            decisions.decide(self.analysis("calibrate", 2.5), {})
        asked = [[a.action for a in q.accesses] for q in decisions.questions]
        self.assertEqual(asked, [["pump::calibrate", "socket::create", "net::connect", "net::send"]])  # the reply is never asked

    def test_bob_may_calibrate_by_the_example_policy_and_is_asked_only_about_the_socket(self) -> None:
        self.judge = Judge(base_policy=EXAMPLE.POLICY)
        decisions = Decisions(
            self.judge, AlwaysYes(), self.store, Caller("bob", session="s"), "control_pump", classes=self.classes
        )
        decisions.decide(self.analysis("calibrate", 2.5), {})
        self.assertEqual([a.action for q in decisions.questions for a in q.accesses if a.cls == "pump"], [])

    def test_without_the_classes_the_basic_accesses_are_asked_as_they_are(self) -> None:
        judge = Judge()
        decisions = Decisions(judge, AlwaysYes(), self.store, ALICE, "control_pump")
        decisions.decide(self.analysis("calibrate", 2.5), {})
        self.assertEqual(
            [[a.action for a in q.accesses] for q in decisions.questions],
            [["socket::create", "net::connect", "net::send"], ["net::recv"]],
        )


# ====================================================================================== 4. end to end
class EndToEnd(unittest.TestCase):
    """Example 05's simulator, the real judge and `engine.call_tool`: a refused operation never reaches the pump."""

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
                raise unittest.SkipTest("the pump simulator did not start: " + (cls.simulator.stdout.read() or ""))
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
        self.before = self.received()

    def received(self) -> list[dict]:
        if not self.log_path.exists():
            return []
        return [json.loads(line) for line in self.log_path.read_text().splitlines() if line.strip()]

    def call(self, answerer, operation: str, value=None, **judge):
        return engine.call_tool(
            self.tool,
            {"device_id": "pump-1", "operation": operation, "value": value},
            who=ALICE,
            judge=Judge(**judge),
            answerer=answerer,
            store=self.store,
            tool="control_pump",
        )

    def test_with_a_yes_the_pump_receives_the_calibrate_command(self) -> None:
        outcome = self.call(AlwaysYes(), "calibrate", 2.5)
        self.assertEqual(outcome.end, "returned", outcome.reason)
        new = self.received()[len(self.before):]
        self.assertEqual([(m["operation"], m["value"]) for m in new], [("calibrate", 2.5)])
        self.assertTrue(any(a.action == "pump::calibrate" for a in outcome.asked))

    def test_with_a_no_the_pump_receives_nothing(self) -> None:
        refuse = Scripted(lambda q: any(a.cls == "pump" for a in q.accesses))
        outcome = self.call(refuse, "calibrate", 1.5)
        self.assertNotEqual(outcome.end, "returned")
        self.assertIn("pump::calibrate", outcome.reason)
        self.assertEqual(self.received(), self.before)

    def test_a_forbid_refuses_before_running_and_the_pump_receives_nothing(self) -> None:
        forbid = 'forbid (principal, action == slangGraph::Action::"pump::start", resource);\n'
        outcome = self.call(AlwaysYes(), "start", mac_forbids=forbid)
        self.assertEqual(outcome.end, "refused before running")
        self.assertEqual(outcome.questions, [])
        self.assertEqual(self.received(), self.before)

    def test_the_second_call_with_the_same_meaning_asks_nothing(self) -> None:
        first = self.call(AlwaysYes(), "set_flow", 10.0)
        self.assertEqual(first.end, "returned", first.reason)
        second = self.call(AlwaysYes(), "set_flow", 10.0)
        self.assertEqual(second.end, "returned", second.reason)
        self.assertEqual(second.questions, [])


if __name__ == "__main__":
    unittest.main()
