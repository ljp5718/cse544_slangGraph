"""Regression tests for the defects the lead's phase reviews found (DEVLOG, 2026-12-08, Phases A2 and A3).

1. A read through a file opened before the call is decided at its stop (its value is the run's).
2. A read the engine cannot hand back (`os.stat` has no `replay`) is performed once, by the tool; an open for
   reading is performed once, by the engine, at the tool's own place, and handed back.
3. A tool that cannot be run as its twin (a generator) is refused before anything is asked.
4. A tool that swallows the refusal (`except BaseException`) is still reported as refused.
5. An error of the engine itself (Cedar missing, a bug) refuses the call: before running, and at a stop, where
   it must not reach the tool as an ordinary exception the tool could catch (found after Phase A).
"""

from __future__ import annotations

import os
import shutil
import tempfile
import time
import unittest

_CARGO = os.path.expanduser("~/.cargo/bin")
if shutil.which("cedar") is None and os.path.exists(os.path.join(_CARGO, "cedar")):
    os.environ["PATH"] = _CARGO + os.pathsep + os.environ.get("PATH", "")

from unfurl.answer import AlwaysYes, Scripted  # noqa: E402
from unfurl.engine import call_tool  # noqa: E402
from unfurl.judge import Judge  # noqa: E402
from unfurl.records import Caller, ready  # noqa: E402
from unfurl.session import SessionStore  # noqa: E402
from unfurl.specialize import analyse  # noqa: E402

FOLDER = tempfile.mkdtemp(prefix="unfurl-review-")
LOG_PATH = os.path.join(FOLDER, "opened-before.txt")
with open(LOG_PATH, "w") as _f:
    _f.write("first\nsecond\n")
LOG = open(LOG_PATH)  # opened when the module loads: a handle opened before the call


def tearDownModule() -> None:
    LOG.close()
    shutil.rmtree(FOLDER, ignore_errors=True)


def read_opened_before() -> str:
    return LOG.readline()


def stat_then_write(path: str, out: str) -> int:
    size = os.stat(path).st_size
    with open(out, "w") as f:
        f.write(str(size))
    return size


def generator_tool(path: str):
    yield path


def swallow_everything(out: str) -> str:
    try:
        with open(out, "w") as f:
            f.write("x")
    except BaseException:  # noqa: BLE001 - the point of the test
        pass
    return "fine"


def stamp_then_write(folder: str) -> str:
    stamped = os.path.join(folder, f"{int(time.time())}.txt")  # a name only the running tool has: decided at its stop
    try:
        with open(stamped, "w") as f:
            f.write("x")
    except Exception:  # noqa: BLE001 - the point of the test: an engine error must not be caught here
        pass
    with open(os.path.join(folder, "after.txt"), "w") as f:
        f.write("y")
    return "done"


class _BrokenAtStamps(Judge):
    """A judge that fails, as an engine error would, for any file named by a time stamp."""

    def verdict(self, who, tool, access, permits):  # noqa: ANN001
        if str(access.resource.value).rsplit("/", 1)[-1][:1].isdigit():
            raise RuntimeError("the judge broke")
        return super().verdict(who, tool, access, permits)


class ReviewFixesTest(unittest.TestCase):
    def setUp(self) -> None:
        self.folder = tempfile.mkdtemp(dir=FOLDER)
        self.store = SessionStore()
        self.who = Caller("alice", session="s-1")
        self.judge = Judge()

    def tearDown(self) -> None:
        self.store.end()
        shutil.rmtree(self.folder, ignore_errors=True)

    def call(self, fn, args, answerer=None):
        return call_tool(fn, args, who=self.who, judge=self.judge, answerer=answerer or AlwaysYes(), store=self.store)

    def test_a_read_through_a_file_opened_before_is_decided_at_its_stop(self) -> None:
        S = analyse(read_opened_before, {}, {})
        read = S.accesses[0]
        self.assertEqual(read.action, "file::read")
        self.assertFalse(ready(read, S, {}))
        self.assertTrue(ready(read, S, {}, at=read.where))

    def test_a_read_the_engine_cannot_hand_back_is_performed_once(self) -> None:
        path = os.path.join(self.folder, "in.txt")
        with open(path, "w") as f:
            f.write("12345")
        out = os.path.join(self.folder, "out.txt")
        outcome = self.call(stat_then_write, {"path": path, "out": out})
        self.assertEqual(outcome.end, "returned")
        stats = [(a.action, by) for a, _r, by in outcome.performed if a.action == "file::stat"]
        self.assertEqual(stats, [("file::stat", "tool")])

    def test_an_open_for_reading_is_read_once_by_the_engine_at_its_own_place(self) -> None:
        def count(path: str) -> int:
            with open(path) as f:
                return len(f.read())

        path = os.path.join(self.folder, "x")
        with open(path, "w") as f:
            f.write("abc")
        # defined in this file, so the analysis can read its source
        outcome = self.call(count, {"path": path})
        self.assertEqual((outcome.end, outcome.value), ("returned", 3))
        self.assertEqual([(a.action, by) for a, _r, by in outcome.performed], [("file::read", "engine")])

    def test_a_tool_that_cannot_be_twinned_is_refused_before_any_question(self) -> None:
        outcome = self.call(generator_tool, {"path": "/x"})
        self.assertEqual(outcome.end, "refused before running")
        self.assertIn("not twinnable", outcome.reason)
        self.assertEqual(outcome.questions, [])

    def test_a_swallowed_refusal_is_still_a_refusal(self) -> None:
        out = os.path.join(self.folder, "out.txt")
        outcome = self.call(swallow_everything, {"out": out}, Scripted(lambda q: True))
        self.assertTrue(outcome.end.startswith("refused"), outcome.end)
        self.assertFalse(os.path.exists(out))


    def test_an_engine_error_before_running_refuses_the_call(self) -> None:
        out = os.path.join(self.folder, "out.txt")
        self.judge = Judge(executable=os.path.join(self.folder, "no-cedar-here"))
        outcome = self.call(swallow_everything, {"out": out})
        self.assertEqual(outcome.end, "refused before running")
        self.assertIn("engine error", outcome.reason)
        self.assertFalse(os.path.exists(out))

    def test_an_engine_error_at_a_stop_is_a_refusal_the_tool_cannot_catch(self) -> None:
        self.judge = _BrokenAtStamps()
        outcome = self.call(stamp_then_write, {"folder": self.folder})
        self.assertEqual(outcome.end, "refused at a stop", outcome.reason)
        self.assertIn("engine error", outcome.reason)
        self.assertEqual(os.listdir(self.folder), [])  # neither the stamped file nor `after.txt`

    def test_an_outcome_says_returned_only_after_the_tool_returned(self) -> None:
        from unfurl.engine import Outcome

        self.assertEqual(Outcome("t", {}).end, "pending")


if __name__ == "__main__":
    unittest.main()


# --------------------------------------------------------------------------- 2026-12-09: domain classes through ToolNode
from langchain_core.messages import AIMessage  # noqa: E402
from langchain_core.tools import StructuredTool  # noqa: E402
from langgraph.graph import START, MessagesState, StateGraph  # noqa: E402
from langgraph.prebuilt import ToolNode  # noqa: E402
from langgraph.prebuilt.security import Principal, with_principal  # noqa: E402

from unfurl.loop_executor import secure_loop  # noqa: E402

from . import test_domain  # noqa: E402


class DomainPolicyThroughToolNode(unittest.TestCase):
    """A caller policy that allows a domain action with no question (example 05's own `POLICY`: Bob may calibrate)
    must not be refused by Cedar's validation. The executor used to declare a domain class to slangGraph only after a
    question had declared it, so the policy named an action the schema lacked (`cedar:validation:envelope`)."""

    # the pump simulator, started and stopped as test_domain.EndToEnd does (rebound to this class)
    setUpClass = classmethod(test_domain.EndToEnd.setUpClass.__func__)
    tearDownClass = classmethod(test_domain.EndToEnd.tearDownClass.__func__)
    received = test_domain.EndToEnd.received

    def test_bob_may_calibrate_under_example_05_s_policy(self) -> None:
        tool_fn = test_domain.make_pump_tool(test_domain.EXAMPLE.PumpSocketAdapter(self.socket_path))
        tool = StructuredTool.from_function(tool_fn, name="control_pump", description="pump")
        store = SessionStore()
        self.addCleanup(store.end)
        security, executor = secure_loop([tool], policy=test_domain.EXAMPLE.POLICY, answerer=AlwaysYes(), store=store)
        builder = StateGraph(MessagesState)
        builder.add_node("tools", ToolNode([tool], security=security))
        builder.add_edge(START, "tools")
        graph = builder.compile()
        before = len(self.received())
        request = AIMessage("", tool_calls=[{"name": "control_pump", "id": "c1",
                                             "args": {"device_id": "pump-1", "operation": "calibrate", "value": 1.5}}])
        principal = Principal("bob", roles=frozenset(), scopes=frozenset(), session_id="s-1")
        state = graph.invoke({"messages": [request]}, with_principal({}, principal, modules=security.modules))
        reply = str(state["messages"][-1].content)
        self.assertNotIn("Access denied", reply)
        self.assertIn('"ok": true', reply)
        self.assertEqual([m["operation"] for m in self.received()[before:]], ["calibrate"])
        asked = [a.action for q in executor.reports[-1].outcome.questions for a in q.accesses]
        self.assertNotIn("pump::calibrate", asked, "the policy allows the domain request: it is not asked")
