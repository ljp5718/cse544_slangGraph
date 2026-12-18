"""The seven examples of docs/loop-examples.md, end to end through slangGraph (plan §12.1, §12.4).

Run with:
    PYTHONPATH=workspace python -m unittest discover -s workspace/unfurl/tests -t workspace -p "test_loop_examples.py" -v

Every call goes through a real `ToolNode` built with `secure_loop(...)`: the loop settles the call, slangGraph's
`ObjectPolicyHostExecutor` and Cedar authorize it once more, and the tool runs as its twin. The tools are those of
`examples/loop_tools_live.py` with every path under a temporary folder (`live.ROOT`), so the files, the environment
variables, the sqlite database and the scripts are real. A "session" is a fresh `SessionStore` with a fresh executor:
"new session" in the tables of loop.md's fourth version, and "after `end()`".

The questions of a call are read from `executor.reports[-1].outcome.questions`; what the model sees is the
`ToolMessage` the graph returns.

The tests keep to a private temporary directory (`tempfile.tempdir` is set for this module), so that the folder
slangGraph's authorizer makes for every instance can be counted: none may be left.
"""

from __future__ import annotations

import asyncio
import functools
import gc
import glob
import json
import os
import shutil
import sqlite3
import stat
import tempfile
import unittest
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_CARGO = os.path.expanduser("~/.cargo/bin")
if shutil.which("cedar") is None and os.path.exists(os.path.join(_CARGO, "cedar")):
    os.environ["PATH"] = _CARGO + os.pathsep + os.environ.get("PATH", "")

from langchain_core.messages import AIMessage  # noqa: E402
from langchain_core.tools import BaseTool, StructuredTool  # noqa: E402
from langgraph.graph import START, MessagesState, StateGraph  # noqa: E402
from langgraph.prebuilt import ToolNode  # noqa: E402
from langgraph.prebuilt.security import (  # noqa: E402
    CedarObjectAuthorizer,
    CedarPolicySet,
    EnforcementKind,
    Principal,
    parse_security_manifest,
    with_principal,
)

from unfurl.answer import Answerer  # noqa: E402
from unfurl.examples import loop_tools_live as live  # noqa: E402
from unfurl.loop_executor import LoopHostExecutor, LoopReport, secure_loop  # noqa: E402
from unfurl.records import Answer, Question  # noqa: E402
from unfurl.runtime_classes import NORMALIZER, exact_normalizer, owner_ceiling  # noqa: E402
from unfurl.session import SessionStore  # noqa: E402
from unfurl.vocab import Op  # noqa: E402

_PRIVATE: Path | None = None
_OLD_TEMPDIR: str | None = None
_ENV = ("REPORT_STYLE", "DEBUG", "REPORT_MODE", "HOOK_SCRIPT")


def setUpModule() -> None:
    global _PRIVATE, _OLD_TEMPDIR
    _OLD_TEMPDIR = tempfile.tempdir
    _PRIVATE = Path(os.path.realpath(tempfile.mkdtemp(prefix="unfurl-loop-examples-")))
    tempfile.tempdir = str(_PRIVATE)


def tearDownModule() -> None:
    global _PRIVATE
    assert _PRIVATE is not None
    leftover = sorted(p.name for p in _PRIVATE.iterdir())
    tempfile.tempdir = _OLD_TEMPDIR
    shutil.rmtree(_PRIVATE, ignore_errors=True)
    _PRIVATE = None
    if leftover:
        raise AssertionError(f"the tests left {leftover} in the temporary directory")


def _cedar_folders() -> list[str]:
    assert _PRIVATE is not None
    return sorted(glob.glob(str(_PRIVATE / "slanggraph-cedar-artifacts-*")))


# ----------------------------------------------------------------------------- asking
class Probe:
    """An answerer that records every question, says yes except to what `noes` refuses, and can look around.

    `noes` is a predicate on the question. `hook(n, question)` runs when question `n` (from 1) is asked,
    before the answer is given: it sees the world as the tool left it at that moment.
    """

    def __init__(
        self,
        noes: Callable[[Question], bool] | None = None,
        hook: Callable[[int, Question], None] | None = None,
    ) -> None:
        self.noes = noes
        self.hook = hook
        self.questions: list[Question] = []

    def ask(self, question: Question) -> Answer:
        self.questions.append(question)
        if self.hook is not None:
            self.hook(len(self.questions), question)
        return Answer(not (self.noes is not None and self.noes(question)))


def names(question: Question) -> list[str]:
    return [str(a.resource.value) for a in question.accesses]


def asking(path: str) -> Callable[[Question], bool]:
    """A predicate: the question is about this object."""
    return lambda question: path in names(question)


def asked_objects(report: LoopReport) -> list[tuple[str, str]]:
    """(action, object) of every record of every question of the call, in order."""
    return [(a.action, str(a.resource.value)) for q in report.outcome.questions for a in q.accesses]


# ----------------------------------------------------------------------------- one session
@dataclass
class Reply:
    """What the model sees, and what the engine recorded."""

    kind: str  # "ok", "error" (a ToolMessage with status error), or "raised" (an exception escaped the graph)
    text: str
    report: LoopReport

    @property
    def questions(self) -> int:
        return len(self.report.outcome.questions)


class Session:
    """A `SessionStore`, a `LoopHostExecutor` and a compiled graph with a real `ToolNode`."""

    def __init__(self, tools: list[BaseTool], answerer: Answerer, **options: Any) -> None:
        self.tools = tools
        self.answerer = answerer
        self.store = SessionStore()
        self.security, self.executor = secure_loop(tools, answerer=answerer, store=self.store, **options)
        builder = StateGraph(MessagesState)
        builder.add_node("tools", ToolNode(tools, security=self.security))
        builder.add_edge(START, "tools")
        self.graph = builder.compile()

    def principal(self, user: str = "alice") -> Any:
        return with_principal(
            {}, Principal(user, roles=frozenset(), scopes=frozenset(), session_id="s-1"), modules=self.security.modules
        )

    def _read(self, state: dict, before: int) -> Reply:
        reply = state["messages"][-1]
        kind = "error" if getattr(reply, "status", "") == "error" else "ok"
        return self._reply(kind, str(reply.content), before)

    def _reply(self, kind: str, text: str, before: int) -> Reply:
        produced = len(self.executor.reports) - before
        if produced != 1:
            raise AssertionError(f"expected exactly one report for the call, found {produced}")
        return Reply(kind, text, self.executor.reports[-1])

    def call(self, tool_name: str, /, user: str = "alice", **args: Any) -> Reply:
        request = AIMessage("", tool_calls=[{"name": tool_name, "args": args, "id": "call-1"}])
        before = len(self.executor.reports)
        try:
            state = self.graph.invoke({"messages": [request]}, self.principal(user))
        except Exception as exc:  # noqa: BLE001 - the test inspects it
            return self._reply("raised", f"{type(exc).__name__}: {exc}", before)
        return self._read(state, before)

    def acall(self, tool_name: str, /, user: str = "alice", **args: Any) -> Reply:
        request = AIMessage("", tool_calls=[{"name": tool_name, "args": args, "id": "call-1"}])
        before = len(self.executor.reports)
        try:
            state = asyncio.run(self.graph.ainvoke({"messages": [request]}, self.principal(user)))
        except Exception as exc:  # noqa: BLE001
            return self._reply("raised", f"{type(exc).__name__}: {exc}", before)
        return self._read(state, before)

    def end(self) -> None:
        self.executor.close()


def live_tool(name: str) -> BaseTool:
    function = live.TOOLS[name]
    return StructuredTool.from_function(function, name=function.__name__, description=f"example {name}")


class LoopCase(unittest.TestCase):
    """A temporary folder as `live.ROOT`, the environment restored, every session ended, no folder left."""

    def setUp(self) -> None:
        assert _PRIVATE is not None
        self.root = os.path.realpath(tempfile.mkdtemp(prefix="world-", dir=_PRIVATE))
        self.sessions: list[Session] = []
        saved_root = live.ROOT
        saved_env = {key: os.environ.get(key) for key in _ENV}
        live.ROOT = self.root

        def restore() -> None:
            live.ROOT = saved_root
            for key, value in saved_env.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value
            for session in self.sessions:
                session.end()
            shutil.rmtree(self.root, ignore_errors=True)

        self.addCleanup(restore)
        for key in _ENV:
            os.environ.pop(key, None)

    def tearDown(self) -> None:
        for session in self.sessions:
            session.end()
        self.assertEqual(_cedar_folders(), [], "slangGraph's authorizer folders must not be left behind")

    # ---- the world
    def p(self, *parts: str) -> str:
        return os.path.join(self.root, *parts)

    def write(self, relative: str, text: str, executable: bool = False) -> str:
        path = self.p(relative)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as handle:
            handle.write(text)
        if executable:
            os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)
        return path

    def session(self, tools: list[BaseTool], answerer: Answerer | None = None, **options: Any) -> Session:
        session = Session(tools, answerer if answerer is not None else Probe(), **options)
        self.sessions.append(session)
        return session

    # ---- slangGraph accepts what is stored (plan §12.4)
    def check_store(self, session: Session, tool: str, user: str = "alice") -> int:
        """The stored lines parse, and slangGraph keeps every one given the permits and an owner ceiling."""
        text, bindings = session.store.manifest_text(tool)
        lines = session.store.lines(tool)
        self.assertGreater(len(lines), 0)
        self.assertEqual(len(bindings), len(lines))
        self.assertEqual(text.count(" need\n"), len(lines))

        class Enforcer:
            enforcer_id = "check"

            def supports(self, object_class: object, line: object) -> bool:
                return True

        manifest = parse_security_manifest(
            text, normalizers={NORMALIZER: exact_normalizer}, enforcers={EnforcementKind.FRAMEWORK: Enforcer()}
        )
        ceiling = owner_ceiling(tool, [Op(x.cls, x.op, x.obj) for x in lines])
        policies = CedarPolicySet({tool: ceiling}, session.store.permits_text())
        authorizer = CedarObjectAuthorizer(manifest, policies, executable="cedar")
        try:
            grant = authorizer.authorize(
                principal_id=user, roles=(), tool_name=tool, tool_owner="application", call_id="check", arguments=bindings
            )
        finally:
            shutil.rmtree(authorizer.artifact_root, ignore_errors=True)
        self.assertEqual(len(grant.lines), len(lines), "slangGraph must keep every stored line")
        return len(lines)

    def check_ended(self, session: Session) -> None:
        """After `end()` nothing is kept, in memory or on disk."""
        root = session.store.root
        self.assertTrue(root.exists())
        session.end()
        self.assertEqual(session.store.permits(), ())
        self.assertEqual(session.store.lines(), ())
        self.assertEqual(session.store.permits_text(), "")
        self.assertEqual(session.store.classes_text(), "")
        self.assertFalse(root.exists())


# ----------------------------------------------------------------------------- E1
class E1ExportReport(LoopCase):
    def setUp(self) -> None:
        super().setUp()
        self.header = self.write("srv/templates/header.txt", "== HEADER ==\n")
        os.makedirs(self.p("srv/reports"))
        self.report_path = self.p("srv/reports/q3.txt")

    def test_brief_then_full_then_the_header_missing(self) -> None:
        os.environ["REPORT_STYLE"] = "brief"
        session = self.session([live_tool("e1")])
        first = session.call("export_report", name="q3")
        self.assertEqual((first.kind, first.text), ("ok", "ok"))
        self.assertEqual(first.questions, 3)
        # The header is asked about first, at its `open`, though brief mode never reads it.
        self.assertEqual(asked_objects(first.report)[0], ("file::read", self.header))
        self.assertEqual(
            asked_objects(first.report),
            [("file::read", self.header), ("env::read", "REPORT_STYLE"), ("file::write", self.report_path)],
        )
        self.assertEqual(Path(self.report_path).read_text(), "<report q3>")
        self.assertEqual(first.report.outcome.end, "returned")
        self.assertEqual(self.check_store(session, "export_report"), 3)

        os.environ["REPORT_STYLE"] = "full"
        second = session.call("export_report", name="q3")
        self.assertEqual((second.kind, second.text), ("ok", "ok"))
        self.assertEqual(second.questions, 0, "a warm call asks nothing")
        content = Path(self.report_path).read_text()
        self.assertTrue(content.startswith("== HEADER ==\n"), content)
        self.assertEqual(content, "== HEADER ==\n<report q3>")
        self.assertEqual(len(second.report.granted), 3)
        self.check_ended(session)

        # A new session, and the header is gone: the tool raises at its `open`, and no report is written.
        os.remove(self.header)
        os.remove(self.report_path)
        os.environ["REPORT_STYLE"] = "brief"
        fresh = self.session([live_tool("e1")])
        third = fresh.call("export_report", name="q3")
        # Decision 39: the report's question waits on `REPORT_STYLE`, which the tool never reads (the open fails
        # first): two questions, not three.
        self.assertEqual(third.questions, 2)
        self.assertNotEqual(third.kind, "ok", third.text)
        self.assertIn("No such file", third.text)
        self.assertEqual(third.report.outcome.end, "raised")
        self.assertIsInstance(third.report.outcome.error, FileNotFoundError)
        self.assertFalse(os.path.exists(self.report_path), "no report is written")
        self.assertEqual(os.listdir(self.p("srv/reports")), [])


# ----------------------------------------------------------------------------- E2
class E2Summarize(LoopCase):
    def setUp(self) -> None:
        super().setUp()
        self.abc = self.write("srv/app/abc.txt", "the text of abc\n")

    def test_debug_false_then_true_then_a_new_session(self) -> None:
        os.environ["DEBUG"] = "false"
        session = self.session([live_tool("e2")])
        first = session.call("summarize")
        self.assertEqual(first.kind, "ok", first.text)
        self.assertEqual(first.text, "null", "ToolNode writes a returned `None` as JSON")
        self.assertEqual(first.questions, 2)
        self.assertEqual(asked_objects(first.report), [("file::read", self.abc), ("env::read", "DEBUG")])
        self.assertEqual(self.check_store(session, "summarize"), 2)

        os.environ["DEBUG"] = "true"
        second = session.call("summarize")
        self.assertEqual((second.kind, second.text), ("ok", "the text of abc\n"))
        self.assertEqual(second.questions, 0)

        self.check_ended(session)
        fresh = self.session([live_tool("e2")])
        third = fresh.call("summarize")
        self.assertEqual(third.text, "the text of abc\n")
        self.assertEqual(third.questions, 2, "after `end()` the same call asks again")


# ----------------------------------------------------------------------------- E3
class E3Cleanup(LoopCase):
    def setUp(self) -> None:
        super().setUp()
        self.job = self.write("jobs/tonight.txt", "a.csv\nb.csv\n")
        self.report_path = self.p("srv/reports/cleanup.txt")
        os.makedirs(self.p("srv/reports"))
        os.environ["REPORT_MODE"] = self.report_path
        self.data = [self.p("srv/data/a.csv"), self.p("srv/data/b.csv")]
        self.recreate()

    def recreate(self) -> None:
        for path in self.data:
            self.write(os.path.relpath(path, self.root), "x\n")

    def test_yes_to_all_then_again_then_a_no_to_the_report(self) -> None:
        seen: list[list[bool]] = []

        def hook(n: int, question: Question) -> None:
            seen.append([os.path.exists(path) for path in self.data])

        session = self.session([live_tool("e3")], Probe(hook=hook))
        first = session.call("cleanup", job_path=self.job)
        self.assertEqual((first.kind, first.text), ("ok", "done"))
        self.assertEqual(first.questions, 5)
        self.assertEqual(
            sorted(asked_objects(first.report)),
            sorted(
                [("file::read", self.job), ("env::read", "REPORT_MODE")]
                + [("file::delete", path) for path in self.data]
                + [("file::write", self.report_path)]
            ),
        )
        # Decision 39: the four questions that need nothing the tool reads later come before the first delete; the
        # report's name is read at line 8 (`REPORT_MODE`), after the deletes, so its question comes after both.
        self.assertEqual(seen, [[True, True]] * 4 + [[False, False]])
        self.assertFalse(any(os.path.exists(path) for path in self.data))
        self.assertEqual(Path(self.report_path).read_text(), "removed 2 files\n")
        self.assertEqual(self.check_store(session, "cleanup"), 5)

        # The data files were deleted by the first call and are made again here, by someone else: new files at the
        # same paths. Decision 40 ("just ask again to be safe"): a yes was given for the files that were there, so the
        # two deletes are asked again, with a note, and still out of order: together, before either delete.
        self.recreate()
        seen.clear()
        second = session.call("cleanup", job_path=self.job)
        self.assertEqual((second.kind, second.text), ("ok", "done"))
        self.assertEqual(second.questions, 2, "the files at the deleted paths are new: asked again")
        self.assertEqual(sorted(asked_objects(second.report)), sorted(("file::delete", path) for path in self.data))
        self.assertEqual(seen, [[True, True]] * 2, "both asked before either delete")
        notes = [q.note for q in second.report.outcome.questions]
        self.assertTrue(all("changed since it was allowed" in note for note in notes), notes)
        self.assertFalse(any(os.path.exists(path) for path in self.data))
        self.assertEqual(Path(self.report_path).read_text(), "removed 2 files\nremoved 2 files\n")
        self.check_ended(session)

        # A new session, and a no to the report: every question is asked, and the no comes after the deletes
        # (decision 39: nothing is read ahead, and the report's name is read after them).
        self.recreate()
        os.remove(self.report_path)
        refuser = Probe(noes=asking(self.report_path))
        fresh = self.session([live_tool("e3")], refuser)
        third = fresh.call("cleanup", job_path=self.job)
        self.assertEqual(third.questions, 5)
        self.assertNotEqual(third.kind, "ok", third.text)
        self.assertIn("unfurl:refused_at_stop:no: file::write", third.text)
        self.assertEqual(third.report.outcome.end, "refused at a stop")
        self.assertFalse(any(os.path.exists(path) for path in self.data), "both deletes happened before the no")
        self.assertFalse(os.path.exists(self.report_path))
        # What was decided before the tool ran: the job and the variable. The deletes were decided at their stops.
        self.assertEqual(
            sorted((line.cls, line.op) for line in third.report.granted), [("env", "read"), ("file", "read")]
        )

    def test_the_second_file_is_missing(self) -> None:
        os.remove(self.data[1])
        session = self.session([live_tool("e3")])
        reply = session.call("cleanup", job_path=self.job)
        # Decision 39: the tool raises at the second delete, before it reads `REPORT_MODE`: the report is never asked.
        self.assertEqual(reply.questions, 4)
        self.assertNotEqual(reply.kind, "ok", reply.text)
        self.assertEqual(reply.report.outcome.end, "raised")
        self.assertFalse(os.path.exists(self.data[0]), "the first delete happened")
        self.assertFalse(os.path.exists(self.report_path), "the report is not written")


# ----------------------------------------------------------------------------- E4
class E4CountLines(LoopCase):
    def setUp(self) -> None:
        super().setUp()
        self.notes = self.write("home/alice/notes.txt", "line\n" * 42)
        os.makedirs(self.p("srv/stats"))
        self.stats = self.p("srv/stats/lines.txt")

    def test_first_again_after_end_and_the_file_missing(self) -> None:
        session = self.session([live_tool("e4")])
        first = session.call("count_lines", path=self.notes)
        self.assertEqual((first.kind, first.text), ("ok", "42"))
        self.assertEqual(first.questions, 2)
        self.assertEqual(asked_objects(first.report), [("file::read", self.notes), ("file::write", self.stats)])
        self.assertEqual(Path(self.stats).read_text(), f"{self.notes} 42\n", "the stats line holds the count")
        self.assertEqual(self.check_store(session, "count_lines"), 2)

        second = session.call("count_lines", path=self.notes)
        self.assertEqual(second.text, "42")
        self.assertEqual(second.questions, 0)
        self.assertEqual(Path(self.stats).read_text(), f"{self.notes} 42\n" * 2)

        self.check_ended(session)
        fresh = self.session([live_tool("e4")])
        third = fresh.call("count_lines", path=self.notes)
        self.assertEqual(third.questions, 2)
        self.assertEqual(Path(self.stats).read_text(), f"{self.notes} 42\n" * 3)

        # The file to count is missing: the read is asked, the tool raises at it, the write is never asked.
        missing = self.p("home/alice/missing.txt")
        gone = self.session([live_tool("e4")])
        fourth = gone.call("count_lines", path=missing)
        self.assertEqual(fourth.questions, 1)
        self.assertNotEqual(fourth.kind, "ok", fourth.text)
        self.assertIn("No such file", fourth.text)
        self.assertEqual(fourth.report.outcome.end, "raised")
        self.assertEqual(Path(self.stats).read_text(), f"{self.notes} 42\n" * 3, "nothing more was written")

    def test_another_user_is_asked_again(self) -> None:
        session = self.session([live_tool("e4")])
        self.assertEqual(session.call("count_lines", path=self.notes).questions, 2)
        self.assertEqual(session.call("count_lines", path=self.notes).questions, 0)
        self.assertEqual(session.call("count_lines", user="bob", path=self.notes).questions, 2)


# ----------------------------------------------------------------------------- E5
class E5Deploy(LoopCase):
    def setUp(self) -> None:
        super().setUp()
        self.allowed = self.p("etc/deploy/allowed.json")
        self.marker = self.p("pushed.marker")
        self.push = self.write("usr/local/bin/push", f'#!/bin/sh\necho "$@" > "{self.marker}"\n', executable=True)
        os.makedirs(self.p("var/log"))
        self.log = self.p("var/log/deploy.log")

    def test_not_allowed_then_allowed(self) -> None:
        self.write("etc/deploy/allowed.json", json.dumps(["prod"]))
        session = self.session([live_tool("e5")])
        first = session.call("deploy", env_name="staging")
        self.assertEqual((first.kind, first.text), ("ok", "refused: unknown environment"))
        self.assertEqual(first.questions, 1)
        self.assertEqual(asked_objects(first.report), [("file::read", self.allowed)])
        self.assertFalse(os.path.exists(self.marker), "the program is not started")
        self.assertFalse(os.path.exists(self.log))

        self.write("etc/deploy/allowed.json", json.dumps(["prod", "staging"]))
        second = session.call("deploy", env_name="staging")
        self.assertEqual((second.kind, second.text), ("ok", "deployed"))
        # Phase B: the program is stepped, so what it does is asked too: the shell's read of its own script, and the
        # write of the marker. The first two are asked before the tool runs, the last two when the stepper reaches them.
        self.assertEqual(second.questions, 4)
        self.assertEqual(
            sorted(asked_objects(second.report)),
            sorted(
                [("proc::exec", self.push), ("file::write", self.log), ("file::read", self.push), ("file::write", self.marker)]
            ),
        )
        self.assertEqual(Path(self.marker).read_text(), "staging\n", "the program ran once, with the argument")
        self.assertEqual(Path(self.log).read_text(), "deployed staging\n")
        self.assertEqual(self.check_store(session, "deploy"), 5)


# ----------------------------------------------------------------------------- E6
class E6Reserve(LoopCase):
    def setUp(self) -> None:
        super().setUp()
        os.makedirs(self.p("srv/shop/orders"))
        self.db = self.p("srv/shop/stock.db")
        self.order = self.p("srv/shop/orders/sku-7.json")
        self.backorders = self.p("srv/shop/backorders.txt")
        self.set_stock(1)

    def set_stock(self, n: int) -> None:
        con = sqlite3.connect(self.db)
        con.execute("CREATE TABLE IF NOT EXISTS stock (id TEXT PRIMARY KEY, n INTEGER)")
        con.execute("INSERT OR REPLACE INTO stock VALUES ('sku-7', ?)", (n,))
        con.commit()
        con.close()

    def stock(self) -> int:
        """The stock as another connection sees it."""
        con = sqlite3.connect(self.db, timeout=1)
        try:
            return con.execute("SELECT n FROM stock WHERE id = 'sku-7'").fetchone()[0]
        finally:
            con.close()

    def test_in_stock_then_out_of_stock_then_a_no_to_the_order_file(self) -> None:
        seen: dict[int, int] = {}
        order_exists_at: dict[int, bool] = {}

        def hook(n: int, question: Question) -> None:
            seen[n] = self.stock()
            order_exists_at[n] = os.path.exists(self.order)

        session = self.session([live_tool("e6")], Probe(hook=hook))
        first = session.call("reserve", item="sku-7")
        self.assertEqual((first.kind, first.text), ("ok", "reserved"))
        self.assertEqual(first.questions, 2)  # decision 38: the open and the UPDATE are one question
        self.assertEqual(
            asked_objects(first.report),
            [("db::open", self.db), ("db::write", self.db), ("file::write", self.order)],
        )
        self.assertEqual(
            [[a.action for a in q.accesses] for q in first.report.outcome.questions],
            [["db::open", "db::write"], ["file::write"]],
        )
        # The second question is asked after the UPDATE returned and before the commit: another connection
        # still sees the old stock, and the order file does not exist yet.
        self.assertEqual(seen[2], 1)
        self.assertFalse(order_exists_at[2])
        self.assertEqual(self.stock(), 0, "after the yes the commit happened")
        self.assertEqual(json.loads(Path(self.order).read_text()), {"item": "sku-7"})
        self.assertEqual(self.check_store(session, "reserve"), 3)

        second = session.call("reserve", item="sku-7")
        self.assertEqual((second.kind, second.text), ("ok", "backordered"))
        self.assertEqual(second.questions, 1)
        self.assertEqual(asked_objects(second.report), [("file::write", self.backorders)])
        self.assertEqual(Path(self.backorders).read_text(), "sku-7\n")
        self.assertEqual(self.stock(), 0)
        self.check_ended(session)

        # A new session, the stock reset, a no to the order file: the UPDATE is never committed.
        self.set_stock(1)
        os.remove(self.order)
        refuser = Probe(noes=asking(self.order))
        fresh = self.session([live_tool("e6")], refuser)
        third = fresh.call("reserve", item="sku-7")
        self.assertEqual(third.questions, 2)
        self.assertEqual(third.report.outcome.end, "refused at a stop")
        gc.collect()
        self.assertEqual(self.stock(), 1, "the stock is unchanged")
        self.assertFalse(os.path.exists(self.order), "no order file")
        self.assertFalse(os.path.exists(self.backorders) and "sku-7" not in Path(self.backorders).read_text())


# ----------------------------------------------------------------------------- E7
class E7RunHook(LoopCase):
    """Phase B: the script is read with permission, analysed, pinned, and its program stepped (docs/loop-examples.md E7)."""

    def setUp(self) -> None:
        super().setUp()
        # `sh` looks for `cp` in the folders of `PATH` in order, and asks about a lookup that is not in a system folder
        # (a `.` entry, the folder of the test run): the system folders come first, and the folder of `cedar` last.
        saved = os.environ.get("PATH", "")
        os.environ["PATH"] = os.pathsep.join(["/usr/local/bin", "/usr/bin", "/bin", _CARGO])
        self.addCleanup(os.environ.__setitem__, "PATH", saved)
        self.inp = self.write("srv/in/daily.csv", "a,b\n")
        os.makedirs(self.p("srv/out"))
        os.makedirs(self.p("var/log"))
        self.out = self.p("srv/out/daily.csv")
        self.log = self.p("var/log/hooks.log")
        self.script = self.write("srv/hooks/nightly.sh", f"cp {self.inp} {self.out}\necho 'hook done' >> {self.log}\n")
        os.environ["HOOK_SCRIPT"] = self.script

    def test_first_then_again(self) -> None:
        session = self.session([live_tool("e7")])
        first = session.call("run_hook")
        self.assertEqual((first.kind, first.text), ("ok", "ok"))
        self.assertEqual(first.questions, 4)  # decision 38: 7 accesses in 4 questions
        # the shell's exec and the script's writes form one question; each read of the script is asked on its own
        self.assertEqual(
            [[(a.action, str(a.resource.value)) for a in q.accesses] for q in first.report.outcome.questions],
            [
                [("env::read", "HOOK_SCRIPT")],
                [("file::read", self.script)],
                [
                    ("proc::exec", os.path.realpath("/bin/sh")),
                    ("proc::exec", os.path.realpath(shutil.which("cp") or "cp")),
                    ("file::write", self.out),
                    ("file::write", self.log),
                ],
                [("file::read", self.inp)],
            ],
        )
        self.assertEqual(first.report.outcome.defects, [])
        self.assertEqual(Path(self.out).read_text(), "a,b\n")
        self.assertEqual(Path(self.log).read_text(), "hook done\n")
        self.assertEqual(self.check_store(session, "run_hook"), 7)  # a line for each access

        second = session.call("run_hook")
        self.assertEqual((second.kind, second.text), ("ok", "ok"))
        self.assertEqual(second.questions, 0)
        self.assertEqual(Path(self.log).read_text(), "hook done\n" * 2, "the script ran once per call")


# ----------------------------------------------------------------------------- what is not an example
RUNS: list[str] = []


def counted(function: Callable[..., Any]) -> Callable[..., Any]:
    """A decorator that must run once per call."""

    @functools.wraps(function)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        RUNS.append(function.__name__)
        return function(*args, **kwargs)

    return wrapper


def shout(text: str) -> str:
    return text.upper()


@counted
def read_first_line(path: str) -> str:
    with open(path) as handle:
        return handle.readline().strip()


async def async_first_line(path: str) -> str:
    with open(path) as handle:
        return handle.readline().strip()


def read_named(unfurl_1: str) -> str:
    with open(unfurl_1) as handle:
        return handle.read()


class Other(LoopCase):
    def test_a_tool_that_touches_nothing_runs_with_no_question(self) -> None:
        tool = StructuredTool.from_function(shout, name="shout", description="upper-case")
        session = self.session([tool])
        reply = session.call("shout", text="hello")
        self.assertEqual((reply.kind, reply.text), ("ok", "HELLO"))
        self.assertEqual(reply.questions, 0)
        self.assertEqual(reply.report.granted, [])
        # The engine wrote the `call` permit itself, with no question (decision 31).
        permits = session.store.permits()
        self.assertEqual([(p.origin, p.tool, p.user) for p in permits], [("call", "shout", "alice")])
        again = session.call("shout", text="again")
        self.assertEqual((again.text, again.questions), ("AGAIN", 0))
        self.assertEqual(len(session.store.permits()), 1)
        self.assertEqual(session.store.lines(), ())
        bob = session.call("shout", user="bob", text="x")
        self.assertEqual((bob.kind, bob.text), ("ok", "X"))
        self.assertEqual(len(session.store.permits()), 2)

    def test_a_decorated_tool_runs_its_decorator_once(self) -> None:
        path = self.write("data/one.txt", "first\nsecond\n")
        tool = StructuredTool.from_function(read_first_line, name="read_first_line", description="read")
        RUNS.clear()
        self.addCleanup(RUNS.clear)
        session = self.session([tool])
        first = session.call("read_first_line", path=path)
        self.assertEqual((first.kind, first.text), ("ok", "first"))
        self.assertEqual(first.questions, 1)
        self.assertEqual(RUNS, ["read_first_line"], "the decorator ran once")
        second = session.call("read_first_line", path=path)
        self.assertEqual((second.text, second.questions), ("first", 0))
        self.assertEqual(RUNS, ["read_first_line"] * 2)

    def test_an_async_tool(self) -> None:
        path = self.write("data/two.txt", "alpha\nbeta\n")
        tool = StructuredTool.from_function(coroutine=async_first_line, name="async_first_line", description="read")
        session = self.session([tool])
        first = session.acall("async_first_line", path=path)
        self.assertEqual((first.kind, first.text), ("ok", "alpha"))
        self.assertEqual(first.questions, 1)
        self.assertEqual(asked_objects(first.report), [("file::read", path)])
        second = session.acall("async_first_line", path=path)
        self.assertEqual((second.text, second.questions), ("alpha", 0))

    def test_a_sync_tool_through_the_async_graph(self) -> None:
        path = self.write("data/three.txt", "gamma\n")
        session = self.session([StructuredTool.from_function(read_first_line, name="rf", description="read")])
        reply = session.acall("rf", path=path)
        self.assertEqual((reply.kind, reply.text, reply.questions), ("ok", "gamma", 1))

    def test_a_forbid_refuses_before_running_with_no_question(self) -> None:
        secret = self.write("data/secret.txt", "s3cret\n")
        forbid = 'forbid (principal, action == slangGraph::Action::"file::read", resource) when { resource.selector like "*/secret.txt" };\n'
        tool = StructuredTool.from_function(read_first_line, name="rf", description="read")
        probe = Probe()
        session = self.session([tool], probe, mac_forbids=forbid)
        RUNS.clear()
        self.addCleanup(RUNS.clear)
        reply = session.call("rf", path=secret)
        self.assertEqual(reply.kind, "error", reply.text)
        self.assertTrue(reply.text.startswith("Access denied by security: unfurl:refused:"), reply.text)
        self.assertIn("forbid", reply.text)
        self.assertEqual(reply.questions, 0)
        self.assertEqual(probe.questions, [])
        self.assertEqual(RUNS, [], "the tool never ran")
        self.assertEqual(reply.report.outcome.end, "refused before running")
        self.assertIn("forbid", reply.report.reason)
        other = self.write("data/other.txt", "fine\n")
        self.assertEqual(session.call("rf", path=other).text, "fine")

    def test_a_no_before_running_shows_the_reason_to_the_model(self) -> None:
        path = self.write("data/no.txt", "x\n")
        tool = StructuredTool.from_function(read_first_line, name="rf", description="read")
        RUNS.clear()
        self.addCleanup(RUNS.clear)
        session = self.session([tool], Probe(noes=lambda q: True))
        reply = session.call("rf", path=path)
        self.assertEqual(reply.kind, "error")
        self.assertEqual(reply.text, f"Access denied by security: unfurl:refused:no: file::read {path} ({reply.report.outcome.asked[0].where})")
        self.assertEqual(RUNS, [])
        self.assertEqual(session.store.permits(), (), "a no stores nothing")

    def test_a_refusal_at_a_stop_is_a_failure_with_evidence(self) -> None:
        os.makedirs(self.p("srv/shop/orders"))
        db = self.p("srv/shop/stock.db")
        con = sqlite3.connect(db)
        con.execute("CREATE TABLE stock (id TEXT PRIMARY KEY, n INTEGER)")
        con.execute("INSERT INTO stock VALUES ('sku-7', 1)")
        con.commit()
        con.close()
        order = self.p("srv/shop/orders/sku-7.json")
        session = self.session([live_tool("e6")], Probe(noes=asking(order)))
        reply = session.call("reserve", item="sku-7")
        self.assertEqual(reply.report.outcome.end, "refused at a stop")
        self.assertNotEqual(reply.kind, "ok", reply.text)
        self.assertIn("unfurl:refused_at_stop:no:", reply.text)
        self.assertIn(order, reply.text)
        # Things were done before the stop: the call is not reported as a clean denial.
        self.assertEqual(len(reply.report.granted), 2, "two records were acquired before the tool ran")
        self.assertFalse(os.path.exists(order))

    def test_the_reports_hold_the_granted_lines_and_the_outcome(self) -> None:
        notes = self.write("home/alice/notes.txt", "a\nb\n")
        os.makedirs(self.p("srv/stats"))
        stats = self.p("srv/stats/lines.txt")
        session = self.session([live_tool("e4")])
        session.call("count_lines", path=notes)
        session.call("count_lines", path=notes)
        session.call("count_lines", user="bob", path=self.p("home/alice/none.txt"))
        reports = list(session.executor.reports)
        self.assertEqual(len(reports), 3)
        first, second, third = reports
        # Decision 39: in a cold session the write's data waits on the read, which the tool performs first, so only
        # the read is granted before the tool runs; the write is asked at its stop. In a warm session the session's
        # permit already allows the write, so both are granted before the tool runs.
        self.assertEqual([(a.action, str(a.resource.value)) for a in first.granted], [("file::read", notes)])
        self.assertEqual([(a.action, str(a.resource.value)) for a in second.granted], [("file::read", notes), ("file::write", stats)])
        self.assertEqual((first.outcome.end, second.outcome.end, third.outcome.end), ("returned", "returned", "raised"))
        self.assertEqual((len(first.outcome.questions), len(second.outcome.questions)), (2, 0))
        self.assertEqual(first.tool, "count_lines")
        self.assertEqual(first.args, {"path": notes})
        self.assertEqual(first.outcome.value, 2)
        self.assertEqual(first.outcome.writes[0].action, "file::write")
        self.assertEqual(sorted(first.bindings.values()), [notes])
        self.assertEqual(first.manifest.count(" need\n"), 1)
        self.assertEqual(second.manifest.count(" need\n"), 2)
        self.assertTrue(first.manifest.startswith("tool count_lines {"))
        self.assertEqual(first.reason, "")
        self.assertEqual(third.granted[0].action, "file::read", "the read of the missing file was acquired")

    def test_slanggraphs_artifacts_are_kept_for_the_session(self) -> None:
        notes = self.write("home/alice/notes.txt", "a\n")
        os.makedirs(self.p("srv/stats"))
        session = self.session([live_tool("e4")])
        session.call("count_lines", path=notes)
        session.call("count_lines", path=notes)
        artifacts = session.store.root / "artifacts"
        self.assertEqual(sorted(p.name for p in artifacts.iterdir()), ["0001-count_lines", "0002-count_lines"])
        files = sorted(p.name for p in (artifacts / "0001-count_lines").iterdir())
        self.assertIn("schema.cedarschema", files)
        self.assertIn("entities.json", files)
        self.assertEqual(_cedar_folders(), [], "the authorizer's own folder is removed after each call")
        root = session.store.root
        session.end()
        self.assertFalse(root.exists(), "`end()` removes the artifacts with the rest")

    def test_the_policy_given_at_the_start_answers_without_a_question(self) -> None:
        notes = self.write("home/alice/notes.txt", "a\nb\n")
        os.makedirs(self.p("srv/stats"))
        stats = self.p("srv/stats/lines.txt")
        policy = (
            'permit (principal == slangGraph::User::"alice", action == slangGraph::Action::"file::read", resource)'
            f' when {{ resource.selector == "{notes}" }};\n'
        )
        session = self.session([live_tool("e4")], policy=policy)
        reply = session.call("count_lines", path=notes)
        self.assertEqual((reply.kind, reply.text), ("ok", "2"))
        self.assertEqual(asked_objects(reply.report), [("file::write", stats)], "only the write is asked")
        # Decision 39: the write waits on the read, so it is asked at its stop: only the read is granted before.
        self.assertEqual([(a.action, str(a.resource.value)) for a in reply.report.granted], [("file::read", notes)])

    def test_a_bound_variable_never_takes_the_name_of_an_argument(self) -> None:
        path = self.write("data/arg.txt", "named unfurl_1\n")
        tool = StructuredTool.from_function(read_named, name="read_named", description="read")
        session = self.session([tool])
        reply = session.call("read_named", unfurl_1=path)
        self.assertEqual((reply.kind, reply.text), ("ok", "named unfurl_1\n"))
        self.assertEqual(reply.report.bindings, {"unfurl_2": path})
        self.assertEqual(session.call("read_named", unfurl_1=path).questions, 0)

    def test_a_call_after_the_session_ended_is_refused(self) -> None:
        notes = self.write("home/alice/notes.txt", "a\n")
        os.makedirs(self.p("srv/stats"))
        session = self.session([live_tool("e4")])
        session.call("count_lines", path=notes)
        session.executor.close()
        reply = session.call("count_lines", path=notes)
        self.assertEqual(reply.kind, "error")
        self.assertIn("unfurl:session_ended", reply.text)
        self.assertEqual(reply.report.outcome.end, "refused before running")

    def test_the_executor_validates_its_tools(self) -> None:
        executor = LoopHostExecutor([live_tool("e4")], answerer=Probe())
        self.addCleanup(executor.close)
        executor.validate_tools(["count_lines"])
        with self.assertRaises(ValueError):
            executor.validate_tools(["count_lines", "nope"])
        self.assertTrue(executor.confirm_termination(None))  # type: ignore[arg-type]

    def test_a_tool_without_a_python_function_is_refused_at_the_start(self) -> None:
        class Bare(BaseTool):
            name: str = "bare"
            description: str = "no function"

            def _run(self, *args: Any, **kwargs: Any) -> str:
                return ""

        with self.assertRaises(TypeError):
            LoopHostExecutor([Bare()], answerer=Probe())


if __name__ == "__main__":
    unittest.main()
