"""What happened is written as it happens, and kept when something goes wrong (DESIGN.md decision 41).

Every case runs a real tool through the engine with real Cedar and real files in a temporary folder.

| Case | Expected |
| --- | --- |
| E3, every answer yes | one line of `performed.jsonl` per access performed, in the outcome's order |
| E3 with `b.csv` missing | the failed delete is a line with its error; no data a read returned is written |
| E7 | the shell's write is a line by `program /bin/sh` |
| two calls in one session | `call` and `end` events, numbered 1 and 2 |
| a no to the first question | the `end` event gives the refusal; nothing went wrong |
| no `cedar` program | the `end` event gives the engine error; something went wrong |
| `end()` after a call raised, keep on | the folder stays, with a `kept` event; its path is printed |
| `end()` of a clean session, keep on | the folder is removed |
| `end()` after a call raised, keep off | the folder is removed |
| a program that dies with an uncaught exception | its session folder stays, with a `kept` event naming the exception |
| two calls through slangGraph, the first refused | `call` 1 and 2 in the log; the artifacts folder of call 2 is `0002-cleanup` |
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import textwrap
import unittest

if shutil.which("cedar") is None and os.path.exists(os.path.expanduser("~/.cargo/bin/cedar")):
    os.environ["PATH"] = os.path.expanduser("~/.cargo/bin") + os.pathsep + os.environ.get("PATH", "")

from langchain_core.messages import AIMessage  # noqa: E402
from langchain_core.tools import StructuredTool  # noqa: E402
from langgraph.graph import START, MessagesState, StateGraph  # noqa: E402
from langgraph.prebuilt import ToolNode  # noqa: E402
from langgraph.prebuilt.security import Principal, with_principal  # noqa: E402

from unfurl.examples import loop_tools_live as live  # noqa: E402
from unfurl.examples.loop_demo import prepare  # noqa: E402
from unfurl.judge import Judge  # noqa: E402
from unfurl.loop_executor import secure_loop  # noqa: E402
from unfurl.records import Answer  # noqa: E402
from unfurl.session import SessionStore  # noqa: E402

from . import loop_property_tools as t  # noqa: E402

WORKSPACE = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
WORLDS: t.Worlds | None = None


def setUpModule() -> None:
    global WORLDS
    if shutil.which("cedar") is None:
        raise unittest.SkipTest("the cedar program is not installed")
    WORLDS = t.Worlds()


def tearDownModule() -> None:
    if WORLDS is not None:
        WORLDS.close()


def case(name: str) -> t.Case:
    return next(c for c in t.all_cases() if c.name == name)


def worlds() -> t.Worlds:
    assert WORLDS is not None
    return WORLDS


def rows(folder: object, name: str) -> list[dict]:
    path = os.path.join(str(folder), name)
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as handle:
        return [json.loads(line) for line in handle]


def events(folder: object, *kinds: str) -> list[dict]:
    return [row for row in rows(folder, "log.jsonl") if row.get("event") in kinds]


def e3_without_b(root: str) -> None:
    case("e3").build(root)
    os.remove(os.path.join(root, "srv/data/b.csv"))


# ---------------------------------------------------------------------------------------------- performed.jsonl
class PerformedFile(unittest.TestCase):
    def test_each_access_performed_is_a_line_in_order(self) -> None:
        c = case("e3")
        store = worlds().keep(SessionStore())
        run = t.run_engine(c, worlds().fresh("record-e3", c), store=store)
        self.assertEqual(run.outcome.end, "returned", run.outcome.reason)
        lines = rows(store.root, "performed.jsonl")
        self.assertGreater(len(lines), 0)
        self.assertEqual(
            [(x["by"], x["action"], x["object"], x["ok"]) for x in lines],
            [(by, a.action, str(a.resource.value), not r.failed) for a, r, by in run.outcome.performed],
        )
        self.assertEqual([x["n"] for x in lines], list(range(1, len(lines) + 1)))
        self.assertEqual({(x["call"], x["tool"], x["user"]) for x in lines}, {(1, "cleanup", "alice")})

    def test_a_failed_access_is_a_line_with_its_error_and_no_data_is_written(self) -> None:
        store = worlds().keep(SessionStore())
        run = t.run_engine(case("e3"), worlds().fresh("record-e3-missing", build=e3_without_b), store=store)
        self.assertEqual(run.outcome.end, "raised")
        failed = [x for x in rows(store.root, "performed.jsonl") if not x["ok"]]
        self.assertEqual([(x["action"], x["object"].endswith("/srv/data/b.csv")) for x in failed], [("file::delete", True)])
        self.assertTrue(failed[0]["error"].startswith("FileNotFoundError"), failed[0])
        # The job file says "a.csv\nb.csv\n": what a read returned is never written (the log's rule).
        self.assertNotIn("a.csv\\nb.csv", (store.root / "performed.jsonl").read_text())

    def test_a_program_the_tool_starts_is_named_as_the_one_who_performed(self) -> None:
        c = case("e7")
        store = worlds().keep(SessionStore())
        run = t.run_engine(c, worlds().fresh("record-e7", c), store=store)
        self.assertEqual(run.outcome.end, "returned", run.outcome.reason)
        by = [x["by"] for x in rows(store.root, "performed.jsonl")]
        self.assertEqual(by, [b for _, _, b in run.outcome.performed])
        self.assertTrue(any(b.startswith("program ") for b in by), by)


# ---------------------------------------------------------------------------------------------- call and end
class CallAndEnd(unittest.TestCase):
    def test_every_call_has_a_call_and_an_end_event(self) -> None:
        c = case("e3")
        store = worlds().keep(SessionStore())
        for k in (1, 2):
            t.run_engine(c, worlds().fresh(f"record-calls-{k}", c), store=store)
        got = [(e["event"], e["call"], e.get("end")) for e in events(store.root, "call", "end")]
        self.assertEqual(got, [("call", 1, None), ("end", 1, "returned"), ("call", 2, None), ("end", 2, "returned")])
        self.assertIn("job_path", events(store.root, "call")[0]["args"])
        self.assertIsNone(store.trouble)

    def test_a_refusal_ends_with_its_reason_and_nothing_went_wrong(self) -> None:
        c = case("e3")
        store = worlds().keep(SessionStore())
        run = t.run_engine(c, worlds().fresh("record-no", c), answerer=t.no_at(1), store=store)
        end = events(store.root, "end")[-1]
        self.assertEqual((end["end"], end["reason"]), (run.outcome.end, run.outcome.reason))
        self.assertTrue(end["reason"].startswith("no: "), end)
        self.assertEqual(end["questions"], 1)
        self.assertIsNone(store.trouble)

    def test_an_engine_error_is_logged_and_something_went_wrong(self) -> None:
        c = case("e3")
        root = worlds().fresh("record-engine-error", c)
        store = worlds().keep(SessionStore())
        run = t.run_engine(c, root, store=store, judge=Judge(executable=os.path.join(root, "no-cedar-here")))
        self.assertTrue(run.outcome.reason.startswith("engine error"), run.outcome.reason)
        end = events(store.root, "end")[-1]
        self.assertEqual((end["end"], end["reason"]), (run.outcome.end, run.outcome.reason))
        self.assertIn("ObjectPolicyDenied", end["error"])
        self.assertIn("engine error", store.trouble or "")


# ---------------------------------------------------------------------------------------------- kept or removed
class KeptWhenSomethingWentWrong(unittest.TestCase):
    def failing_call(self, store: SessionStore) -> None:
        run = t.run_engine(case("e3"), worlds().fresh("record-kept", build=e3_without_b), store=store)
        self.assertEqual(run.outcome.end, "raised")

    def test_the_folder_stays_with_a_kept_event_and_its_path_is_printed(self) -> None:
        store = SessionStore(keep_on_error=True)
        self.addCleanup(shutil.rmtree, store.root, True)
        self.failing_call(store)
        printed = io.StringIO()
        with contextlib.redirect_stderr(printed):
            store.end()
        self.assertTrue(store.root.exists())
        self.assertTrue({"log.jsonl", "performed.jsonl"} <= {p.name for p in store.root.iterdir()})
        last = rows(store.root, "log.jsonl")[-1]
        self.assertEqual(last["event"], "kept")
        self.assertIn("FileNotFoundError", last["reason"])
        self.assertIn(str(store.root), printed.getvalue())
        self.assertEqual(store.permits(), ())  # what is in memory is let go either way

    def test_a_clean_session_is_removed(self) -> None:
        c = case("e3")
        store = SessionStore(keep_on_error=True)
        t.run_engine(c, worlds().fresh("record-clean", c), store=store)
        store.end()
        self.assertFalse(store.root.exists())

    def test_with_keep_off_the_folder_is_removed_anyway(self) -> None:
        store = SessionStore(keep_on_error=False)
        self.failing_call(store)
        self.assertIsNotNone(store.trouble)
        store.end()
        self.assertFalse(store.root.exists())

    def test_a_program_that_dies_keeps_its_session(self) -> None:
        script = textwrap.dedent(
            """
            from unfurl.session import SessionStore
            store = SessionStore()
            store.log({"event": "question", "n": 1})
            print(store.root, flush=True)
            raise RuntimeError("the program dies here")
            """
        )
        env = dict(os.environ, PYTHONPATH=WORKSPACE)
        done = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, env=env, timeout=120)
        root = done.stdout.strip().splitlines()[0]
        self.addCleanup(shutil.rmtree, root, True)
        self.assertNotEqual(done.returncode, 0)
        self.assertTrue(os.path.isdir(root), done.stderr)
        last = rows(root, "log.jsonl")[-1]
        self.assertEqual(last["event"], "kept")
        self.assertIn("RuntimeError: the program dies here", last["reason"])
        self.assertIn(root, done.stderr)


# ---------------------------------------------------------------------------------------------- through slangGraph
class _NoToTheFirstQuestion:
    def __init__(self) -> None:
        self.asked = 0

    def ask(self, question: object) -> Answer:
        self.asked += 1
        return Answer(self.asked > 1)


class ThroughSlangGraph(unittest.TestCase):
    def setUp(self) -> None:
        saved_env = {k: os.environ.get(k) for k in ("REPORT_MODE", "HOOK_SCRIPT", "REPORT_STYLE", "DEBUG")}
        saved_root = live.ROOT

        def restore() -> None:
            live.ROOT = saved_root
            for key, value in saved_env.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value

        self.addCleanup(restore)
        self.root = worlds().fresh("record-graph")
        live.ROOT = self.root
        prepare(self.root)

    def test_call_numbers_and_artifact_folders_agree(self) -> None:
        tool = StructuredTool.from_function(live.cleanup, name="cleanup", description="cleanup")
        store = SessionStore()
        security, executor = secure_loop([tool], answerer=_NoToTheFirstQuestion(), store=store)
        self.addCleanup(executor.close)
        builder = StateGraph(MessagesState)
        builder.add_node("tools", ToolNode([tool], security=security))
        builder.add_edge(START, "tools")
        graph = builder.compile()
        principal = Principal("alice", roles=frozenset(), scopes=frozenset(), session_id="s-1")
        job = os.path.join(self.root, "home/alice/jobs/tonight.txt")
        for number in (1, 2):
            request = AIMessage("", tool_calls=[{"name": "cleanup", "args": {"job_path": job}, "id": f"c{number}"}])
            with contextlib.suppress(Exception):
                graph.invoke({"messages": [request]}, with_principal({}, principal, modules=security.modules))
        ends = [(e["call"], e["end"]) for e in events(store.root, "end")]
        self.assertEqual(ends, [(1, "refused before running"), (2, "returned")])
        self.assertEqual([e["call"] for e in events(store.root, "call")], [1, 2])
        self.assertEqual(sorted(p.name for p in (store.root / "artifacts").iterdir()), ["0002-cleanup"])
        self.assertEqual({x["call"] for x in rows(store.root, "performed.jsonl")}, {2})


if __name__ == "__main__":
    unittest.main()
