"""The calls of one session run one at a time (T3, DESIGN.md decision 40).

slangGraph's `ToolNode` runs the calls of one model message in parallel threads. Before the fix, both calls printed
their question, one line typed under the question about B was read by the thread of A, and A's file was deleted.
These tests make the race deterministic: the answers come through a pipe, one at a time, and the printed text is
inspected between them.
"""

from __future__ import annotations

import io
import os
import shutil
import tempfile
import threading
import time
import unittest

_CARGO = os.path.expanduser("~/.cargo/bin")
if shutil.which("cedar") is None and os.path.exists(os.path.join(_CARGO, "cedar")):
    os.environ["PATH"] = _CARGO + os.pathsep + os.environ.get("PATH", "")

from langchain_core.messages import AIMessage  # noqa: E402
from langchain_core.tools import StructuredTool  # noqa: E402
from langgraph.graph import START, MessagesState, StateGraph  # noqa: E402
from langgraph.prebuilt import ToolNode  # noqa: E402
from langgraph.prebuilt.security import Principal, with_principal  # noqa: E402

from unfurl import engine  # noqa: E402
from unfurl.answer import AlwaysYes, StdinAnswerer  # noqa: E402
from unfurl.judge import Judge  # noqa: E402
from unfurl.loop_executor import secure_loop  # noqa: E402
from unfurl.records import Caller  # noqa: E402
from unfurl.session import SessionStore  # noqa: E402

CEDAR = shutil.which("cedar")
WHO = Caller("alice", session="s-one-call")
WAIT = 20.0


def delete_file(path: str) -> str:
    os.remove(path)
    return "deleted"


def slow_delete(path: str) -> str:
    os.remove(path)
    total = 0
    for number in range(25_000_000):  # a second or two of plain computation, which asks nothing
        total += number
    return "deleted"


def read_file(path: str) -> str:
    with open(path) as handle:
        return handle.read()


def fails(path: str) -> str:
    raise RuntimeError("the tool failed")


class Terminal:
    """A person at a terminal: what the engine prints is kept, what the person types is written to a pipe."""

    def __init__(self) -> None:
        read_fd, self._write_fd = os.pipe()
        self.stdin = os.fdopen(read_fd, "r")
        self.printed = io.StringIO()
        self.answerer = StdinAnswerer(stdin=self.stdin, stdout=self.printed)

    def questions(self) -> int:
        return self.printed.getvalue().count("wants to:")

    def wait_for_questions(self, n: int, timeout: float = WAIT) -> bool:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if self.questions() >= n:
                return True
            time.sleep(0.01)
        return False

    def type(self, line: str) -> None:
        os.write(self._write_fd, line.encode())

    def close(self) -> None:
        for closer in (lambda: os.close(self._write_fd), self.stdin.close):
            try:
                closer()
            except OSError:
                pass


@unittest.skipUnless(CEDAR, "needs the cedar program")
class OneCallAtATime(unittest.TestCase):
    def setUp(self) -> None:
        self.root = os.path.realpath(tempfile.mkdtemp(prefix="unfurl-one-call-"))
        self.addCleanup(shutil.rmtree, self.root, True)
        self.store = SessionStore()
        self.addCleanup(self.store.end)
        self.terminal = Terminal()
        self.addCleanup(self.terminal.close)

    def file(self, name: str, text: str = "x") -> str:
        path = os.path.join(self.root, name)
        with open(path, "w") as handle:
            handle.write(text)
        return path

    def call(self, fn, args, answerer=None) -> engine.Outcome:  # noqa: ANN001
        return engine.call_tool(
            fn,
            args,
            who=WHO,
            judge=Judge(executable=CEDAR or "cedar"),
            answerer=answerer if answerer is not None else self.terminal.answerer,
            store=self.store,
        )

    def in_thread(self, fn, args) -> tuple[threading.Thread, list]:  # noqa: ANN001
        box: list = []
        thread = threading.Thread(target=lambda: box.append(self.call(fn, args)), daemon=True)
        thread.start()
        return thread, box

    # ------------------------------------------------------------------ (a) the race of T3
    def test_the_second_question_waits_and_each_answer_goes_to_its_own_call(self) -> None:
        a, b = self.file("A.txt"), self.file("B.txt")
        thread_a, box_a = self.in_thread(delete_file, {"path": a})
        self.assertTrue(self.terminal.wait_for_questions(1), "the first question is printed")
        thread_b, box_b = self.in_thread(delete_file, {"path": b})
        time.sleep(0.5)  # B has every chance to print its question now
        self.assertEqual(self.terminal.questions(), 1, "the second question is not printed while the first call runs")
        self.assertIn(a, self.terminal.printed.getvalue())
        self.assertNotIn(b, self.terminal.printed.getvalue())

        self.terminal.type("y\n")
        thread_a.join(WAIT)
        self.assertFalse(thread_a.is_alive())
        self.assertTrue(self.terminal.wait_for_questions(2), "the second question is printed after the first call")
        self.assertFalse(os.path.exists(a), "the answer under A's question decided A's call")
        self.assertEqual(box_a[0].end, "returned", box_a[0].reason)
        self.assertTrue(os.path.exists(b))

        self.terminal.type("n\n")
        thread_b.join(WAIT)
        self.assertFalse(thread_b.is_alive())
        self.assertTrue(os.path.exists(b), "the no under B's question kept B")
        self.assertNotEqual(box_b[0].end, "returned")
        self.assertEqual(self.terminal.questions(), 2)

    def test_two_calls_of_one_message_through_toolnode(self) -> None:
        a, b = self.file("A.txt"), self.file("B.txt")
        tools = [StructuredTool.from_function(delete_file, name="delete_file", description="delete a file")]
        security, executor = secure_loop(tools, answerer=self.terminal.answerer, store=self.store)
        self.addCleanup(executor.close)
        builder = StateGraph(MessagesState)
        builder.add_node("tools", ToolNode(tools, security=security))
        builder.add_edge(START, "tools")
        graph = builder.compile()
        request = AIMessage(
            "",
            tool_calls=[
                {"name": "delete_file", "args": {"path": a}, "id": "call-a"},
                {"name": "delete_file", "args": {"path": b}, "id": "call-b"},
            ],
        )
        principal = with_principal(
            {}, Principal("alice", roles=frozenset(), scopes=frozenset(), session_id="s-1"), modules=security.modules
        )
        done: list = []
        runner = threading.Thread(target=lambda: done.append(graph.invoke({"messages": [request]}, principal)), daemon=True)
        runner.start()
        self.assertTrue(self.terminal.wait_for_questions(1))
        time.sleep(0.5)
        self.assertEqual(self.terminal.questions(), 1, "one question at a time, though the calls run in parallel")
        first_is_a = a in self.terminal.printed.getvalue()
        self.terminal.type("y\n")
        self.assertTrue(self.terminal.wait_for_questions(2))
        self.terminal.type("n\n")
        runner.join(WAIT)
        self.assertFalse(runner.is_alive())
        yes_path, no_path = (a, b) if first_is_a else (b, a)
        self.assertFalse(os.path.exists(yes_path), "the file of the first question is deleted")
        self.assertTrue(os.path.exists(no_path), "the file of the second question is kept")

    def test_the_second_question_is_printed_only_after_the_first_call_has_ended(self) -> None:
        a, b = self.file("A.txt"), self.file("B.txt")
        stamps: list[float] = []
        real_write = self.terminal.printed.write

        def write(text: str) -> int:
            if "wants to:" in text:
                stamps.append(time.monotonic())
            return real_write(text)

        self.terminal.printed.write = write  # type: ignore[method-assign]
        ended: list[float] = []

        def run(path: str) -> None:
            self.call(slow_delete, {"path": path})
            ended.append(time.monotonic())

        thread_a = threading.Thread(target=run, args=(a,), daemon=True)
        thread_a.start()
        self.assertTrue(self.terminal.wait_for_questions(1))
        thread_b = threading.Thread(target=run, args=(b,), daemon=True)
        thread_b.start()
        self.terminal.type("y\n")
        self.assertTrue(self.terminal.wait_for_questions(2))
        self.terminal.type("n\n")
        thread_a.join(WAIT)
        thread_b.join(WAIT)
        self.assertEqual(len(stamps), 2)
        self.assertEqual(len(ended), 2)
        self.assertGreaterEqual(stamps[1], min(ended), "B's question came after A's call had returned")
        self.assertFalse(os.path.exists(a))
        self.assertTrue(os.path.exists(b))

    # ------------------------------------------------------------------ (b) the lock is let go
    def test_the_lock_is_released_when_a_call_is_refused(self) -> None:
        a, b = self.file("A.txt"), self.file("B.txt")
        self.terminal.type("n\n")
        refused = self.call(delete_file, {"path": a})
        self.assertNotEqual(refused.end, "returned")
        self.assertTrue(os.path.exists(a))
        self.assertTrue(self.store.one_at_a_time.acquire(blocking=False), "the lock was let go")
        self.store.one_at_a_time.release()
        later = self.call(delete_file, {"path": b}, answerer=AlwaysYes())
        self.assertEqual(later.end, "returned", later.reason)
        self.assertFalse(os.path.exists(b))

    def test_the_lock_is_released_when_the_tool_raises(self) -> None:
        a, b = self.file("A.txt"), self.file("B.txt")
        failed = self.call(fails, {"path": a}, answerer=AlwaysYes())
        self.assertEqual(failed.end, "raised")
        self.assertTrue(self.store.one_at_a_time.acquire(blocking=False))
        self.store.one_at_a_time.release()
        later = self.call(delete_file, {"path": b}, answerer=AlwaysYes())
        self.assertEqual(later.end, "returned", later.reason)

    def test_the_lock_is_released_when_the_answerer_raises(self) -> None:
        a, b = self.file("A.txt"), self.file("B.txt")

        class Broken:
            def ask(self, question):  # noqa: ANN001, ANN202
                raise RuntimeError("no terminal")

        try:  # the engine may turn the failure into a refusal or let it out: either way the lock is let go
            self.call(delete_file, {"path": a}, answerer=Broken())
        except RuntimeError:
            pass
        self.assertTrue(os.path.exists(a))
        # another thread can take the lock: it is not held by a dead call
        taken: list[bool] = []

        def other() -> None:
            taken.append(self.store.one_at_a_time.acquire(timeout=5))
            if taken[0]:
                self.store.one_at_a_time.release()

        thread = threading.Thread(target=other)
        thread.start()
        thread.join(WAIT)
        self.assertEqual(taken, [True])
        later = self.call(delete_file, {"path": b}, answerer=AlwaysYes())
        self.assertEqual(later.end, "returned", later.reason)

    # ------------------------------------------------------------------ (c) re-entrancy
    def test_holding_the_lock_does_not_block_a_call_on_the_same_thread(self) -> None:
        a = self.file("A.txt")
        result: list = []

        def run() -> None:
            with self.store.one_at_a_time:
                result.append(self.call(delete_file, {"path": a}, answerer=AlwaysYes()))

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        thread.join(WAIT)
        self.assertFalse(thread.is_alive(), "deadlock")
        self.assertEqual(result[0].end, "returned", result[0].reason)

    def test_a_store_without_the_lock_still_works(self) -> None:
        a = self.file("A.txt")

        class Bare:
            """Only what the engine needs of a store, taken from a real one, but without `one_at_a_time`."""

            def __init__(self, real: SessionStore) -> None:
                self._real = real

            def __getattr__(self, name: str):  # noqa: ANN204
                if name == "one_at_a_time":
                    raise AttributeError(name)
                return getattr(self._real, name)

        outcome = engine.call_tool(
            delete_file, {"path": a}, who=WHO, judge=Judge(executable=CEDAR or "cedar"), answerer=AlwaysYes(), store=Bare(self.store)
        )
        self.assertEqual(outcome.end, "returned", outcome.reason)


if __name__ == "__main__":
    unittest.main()
