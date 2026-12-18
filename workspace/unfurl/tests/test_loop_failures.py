"""Failure and refusal, end to end (docs/implementation-plan.md §12.3, §2.7).

Every case runs a real tool through the engine with real Cedar and real files in a temporary folder, inside the monitor
in recording mode. Where a tool raises, the same tool is also run alone on a copy of the same folder, and the error and
the final state of the folder are compared.

| Case | Expected |
| --- | --- |
| E3, the second file to delete is missing | all 5 questions; `a.csv` deleted; raised `FileNotFoundError`; no report |
| E3 with the deletes in `try`/`except FileNotFoundError` that logs | the log write is asked at a stop after the failed delete |
| E6, the database folder is missing | the connect fails; no `UPDATE`; no file written |
| E4, the file to count is missing | one question; the write is never asked; raised at the read |
| E1, the header is missing | raised at its `open`, as alone; no report |
| a no at a stop, inside `try`/`finally` that deletes | the delete does not happen; refused at a stop |
| a tool that catches everything and carries on after a no | later stops refuse; nothing more is performed; refused |
| a forbid on one of five records | refused with no question about it, nothing performed |
| `Options(max_questions=2)` on E3 | refused, reason `budget`, nothing performed |

Tests marked `expectedFailure` state the correct behaviour and document a defect of the engine as it is today (none at present).
"""

from __future__ import annotations

import dataclasses
import os
import shutil
import sqlite3
import unittest

if shutil.which("cedar") is None and os.path.exists(os.path.expanduser("~/.cargo/bin/cedar")):
    os.environ["PATH"] = os.path.expanduser("~/.cargo/bin") + os.pathsep + os.environ.get("PATH", "")

from unfurl.decide import Options  # noqa: E402
from unfurl.examples import loop_tools_live as live  # noqa: E402
from unfurl.judge import Judge  # noqa: E402
from unfurl.session import SessionStore  # noqa: E402

from . import loop_property_tools as t  # noqa: E402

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


def questions(run: t.Run) -> list[tuple[str, str]]:
    return [t.key(a, run.root) for q in run.outcome.questions for a in q.accesses]


def performed(run: t.Run) -> list[tuple[str, str, bool, str]]:
    """What the call performed, in order: (action, resource, failed, by whom)."""
    return [(*t.key(a, run.root), result.failed, by) for a, result, by in run.outcome.performed]


def files(root: str) -> list[str]:
    """The files under `root`, relative, sorted."""
    return sorted(k for k in t.snapshot(root) if not k.endswith("/"))


class _Failing(unittest.TestCase):
    """A call that is run once for the whole class, and the same tool alone on a copy of the same world."""

    case: t.Case
    build = None  # a function of the root, or None for the case's own

    @classmethod
    def world(cls, root: str) -> None:
        """Change the built folder before any run."""

    @classmethod
    def setUpClass(cls) -> None:
        build = cls.build or cls.case.build

        def make(root: str) -> None:
            build(root)
            cls.world(root)

        cls.root = worlds().fresh(f"{cls.case.name}-fail", build=make)
        cls.run_ = t.run_engine(cls.case, cls.root, store=worlds().keep(SessionStore()))
        cls.snapshot = t.snapshot(cls.root)
        cls.plain_root = worlds().fresh(f"{cls.case.name}-fail-plain", build=make)
        cls.plain = t.run_plain(cls.case, cls.plain_root)
        cls.plain_snapshot = t.snapshot(cls.plain_root)

    @property
    def outcome(self):  # noqa: ANN201
        return self.run_.outcome

    def assertSameAsPlain(self) -> None:
        """The tool raised as it does alone, at the same line of its own code, and the folder ended the same."""
        self.assertIsNotNone(self.plain.error, "the plain tool did not fail either")
        self.assertIs(type(self.outcome.error), type(self.plain.error))
        self.assertEqual(
            t.tool_line(self.outcome.error, self.case.fn.__code__.co_filename),
            t.tool_line(self.plain.error, self.case.fn.__code__.co_filename),
            "the error was raised at another line than alone",
        )
        self.assertEqual(self.snapshot, self.plain_snapshot)


# ---------------------------------------------------------------------------------------------- E3
class E3SecondFileMissing(_Failing):
    case = case("e3")

    @classmethod
    def world(cls, root: str) -> None:
        os.remove(os.path.join(root, "srv/data/b.csv"))

    def test_four_questions_are_asked_and_the_report_never(self) -> None:
        # Decision 39: the report's name is read after the deletes; the tool raises at the second delete first.
        self.assertEqual(
            questions(self.run_),
            [
                ("file::read", "<ROOT>/job.txt"),
                ("env::read", "REPORT_MODE"),
                ("file::delete", "<ROOT>/srv/data/a.csv"),
                ("file::delete", "<ROOT>/srv/data/b.csv"),
            ],
        )
        self.assertEqual(self.run_.writes_before, [0, 0, 0, 0], "all four came before the first delete")

    def test_the_first_file_is_deleted_and_the_second_delete_fails(self) -> None:
        self.assertFalse(os.path.exists(os.path.join(self.root, "srv/data/a.csv")))
        done = [p for p in performed(self.run_) if p[0] == "file::delete"]
        self.assertEqual(
            done,
            [
                ("file::delete", "<ROOT>/srv/data/a.csv", False, "tool"),
                ("file::delete", "<ROOT>/srv/data/b.csv", True, "tool"),
            ],
        )

    def test_the_end_is_raised_with_file_not_found(self) -> None:
        self.assertEqual(self.outcome.end, "raised")
        self.assertIsInstance(self.outcome.error, FileNotFoundError)

    def test_the_report_is_not_written(self) -> None:
        self.assertFalse(os.path.exists(os.path.join(self.root, "var/report.txt")))
        self.assertEqual([w for w in t.engine_writes(self.outcome, self.root) if w[1].endswith("report.txt")], [])

    def test_it_is_what_the_tool_does_alone(self) -> None:
        self.assertSameAsPlain()


class E3LoggingTheFailure(unittest.TestCase):
    """The deletes sit in `try`/`except FileNotFoundError` that writes a log line: that write is a record under "the body raised"."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.case = case("cleanup_logged")
        cls.root = worlds().fresh("logged", build=t._build_logged)  # `b.csv` is missing
        cls.run_ = t.run_engine(cls.case, cls.root)
        cls.plain_root = worlds().fresh("logged-plain", build=t._build_logged)
        cls.plain = t.run_plain(cls.case, cls.plain_root)

    def test_the_call_returns_and_logs_the_miss(self) -> None:
        self.assertEqual(self.run_.outcome.end, "returned", self.run_.outcome.reason)
        with open(os.path.join(self.root, "var/log/cleanup.log")) as handle:
            self.assertEqual(handle.read(), "missing b.csv\n")
        with open(os.path.join(self.root, "var/report.txt")) as handle:
            self.assertEqual(handle.read(), "removed 2 files\n")

    def test_the_log_write_is_asked_at_a_stop_after_the_failed_delete(self) -> None:
        run = self.run_
        asked = questions(run)
        log = asked.index(("file::write", "<ROOT>/var/log/cleanup.log"))
        # Decision 39: the report's name is read after the deletes, so the report is the last question, the log the one
        # before it.
        self.assertEqual(asked.index(("file::write", "<ROOT>/var/report.txt")), len(asked) - 1, "the report is last")
        self.assertEqual(log, len(asked) - 2, "the log write comes just before the report")
        before = [p[:3] for p in performed(run)][: run.performed_before[log]]
        self.assertIn(("file::delete", "<ROOT>/srv/data/b.csv", True), before, "the delete had failed when it was asked")
        # the questions before it came before the tool changed anything
        tool_before = [p for p in performed(run)[: run.performed_before[log - 1]] if p[3] == "tool"]
        self.assertEqual(tool_before, [], "the other questions were asked before the tool changed anything")

    def test_the_monitor_saw_the_failed_delete_before_the_yes_to_the_log(self) -> None:
        order = [
            ("delete", i.op.obj) if i.op is not None else ("event", i.event)
            for i in self.run_.observed
            if (i.op is not None and i.op.op == "delete" and not i.internal) or (i.op is None and i.event.startswith("yes file::write"))
        ]
        delete = order.index(("delete", os.path.join(self.root, "srv/data/b.csv")))
        yes = order.index(("event", f"yes file::write {os.path.join(self.root, 'var/log/cleanup.log')}"))
        self.assertLess(delete, yes)

    def test_it_is_what_the_tool_does_alone(self) -> None:
        self.assertIsNone(self.plain.error)
        self.assertEqual(self.run_.outcome.value, self.plain.value)
        self.assertEqual(t.snapshot(self.root), t.snapshot(self.plain_root))


# ---------------------------------------------------------------------------------------------- E6
class E6DatabaseFolderMissing(_Failing):
    case = case("e6_in_stock")

    @classmethod
    def world(cls, root: str) -> None:
        shutil.rmtree(os.path.join(root, "srv/shop"))

    def test_the_connect_fails_and_the_end_is_raised(self) -> None:
        self.assertEqual(self.outcome.end, "raised")
        self.assertIsInstance(self.outcome.error, sqlite3.OperationalError)
        self.assertEqual(performed(self.run_), [("db::open", "<ROOT>/srv/shop/stock.db", True, "tool")])

    def test_no_update_and_no_file(self) -> None:
        self.assertEqual(t.engine_writes(self.outcome, self.root), [])
        self.assertEqual([p for p in performed(self.run_) if p[0] == "db::write"], [])
        self.assertEqual(files(self.root), [], "something was written")

    def test_the_order_file_is_never_asked(self) -> None:
        self.assertEqual([q for q in questions(self.run_) if q[0] == "file::write"], [])

    def test_it_is_what_the_tool_does_alone(self) -> None:
        self.assertSameAsPlain()


# ---------------------------------------------------------------------------------------------- E4
class E4FileToCountMissing(_Failing):
    case = case("e4")

    @classmethod
    def world(cls, root: str) -> None:
        os.remove(os.path.join(root, "srv/in.txt"))

    def test_one_question_and_the_write_is_never_asked(self) -> None:
        self.assertEqual(questions(self.run_), [("file::read", "<ROOT>/srv/in.txt")])

    def test_the_end_is_raised_at_the_read(self) -> None:
        self.assertEqual(self.outcome.end, "raised")
        self.assertIsInstance(self.outcome.error, FileNotFoundError)
        # Nothing is read ahead (decision 39): the read fails at its stop, as the tool's own call.
        self.assertEqual(performed(self.run_), [("file::read", "<ROOT>/srv/in.txt", True, "tool")])
        self.assertSameAsPlain()  # same error, at the same line of the tool: the `open` of the input

    def test_nothing_is_written(self) -> None:
        self.assertEqual(t.engine_writes(self.outcome, self.root), [])
        self.assertEqual(files(self.root), [])


# ---------------------------------------------------------------------------------------------- E1
class E1HeaderMissing(unittest.TestCase):
    """Brief and full: the header is asked about, the tool raises at its `open` as it does alone, and no report is written."""

    def runs(self, name: str):  # noqa: ANN202
        c = case(name)

        def build(root: str) -> None:
            c.build(root)
            os.remove(os.path.join(root, "srv/templates/header.txt"))

        root = worlds().fresh(f"{name}-missing", build=build)
        plain_root = worlds().fresh(f"{name}-missing-plain", build=build)
        return c, root, t.run_engine(c, root), plain_root, t.run_plain(c, plain_root)

    def check(self, name: str) -> None:
        c, root, run, plain_root, plain = self.runs(name)
        self.assertEqual(run.outcome.end, "raised", run.outcome.reason)
        self.assertEqual(questions(run)[0], ("file::read", "<ROOT>/srv/templates/header.txt"))
        self.assertIsInstance(run.outcome.error, FileNotFoundError)
        self.assertIsNotNone(plain.error)
        self.assertIs(type(run.outcome.error), type(plain.error))
        source = live.__file__
        self.assertEqual(t.tool_line(run.outcome.error, source), t.tool_line(plain.error, source), "raised at another line")
        self.assertEqual(t.engine_writes(run.outcome, root), [])
        self.assertEqual(t.snapshot(root), t.snapshot(plain_root))
        self.assertEqual(os.listdir(os.path.join(root, "srv/reports")), [], "a report was written")

    def test_brief(self) -> None:
        self.check("e1_brief")

    def test_full(self) -> None:
        self.check("e1_full")


# ---------------------------------------------------------------------------------------------- a no at a stop
class NoAtAStopInsideFinally(unittest.TestCase):
    """E6 inside `try`/`finally` whose `finally` deletes the lock: a no at the order file (asked at a stop)."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.case = case("locked_reserve")
        yes = worlds().engine(cls.case)
        cls.no = [n for n, q in enumerate(yes.outcome.questions, start=1) if str(q.accesses[0].resource.value).endswith("widget.json")][0]
        cls.run_ = worlds().engine(cls.case, cls.no)

    def test_the_end_is_refused_at_a_stop(self) -> None:
        self.assertEqual(self.run_.outcome.end, "refused at a stop", self.run_.outcome.end)
        self.assertIn("widget.json", self.run_.outcome.reason)
        self.assertIsNone(self.run_.outcome.error)

    def test_the_question_was_asked_at_a_stop_after_two_writes(self) -> None:
        self.assertEqual(self.run_.writes_before[self.no - 1], 2)

    def test_the_finally_does_not_delete(self) -> None:
        self.assertTrue(os.path.exists(os.path.join(self.run_.root, "srv/shop/lock")), "the finally deleted the lock after the no")
        self.assertNotIn(("file::delete", "<ROOT>/srv/shop/lock"), [p[:2] for p in performed(self.run_)])
        events = [i for i in self.run_.observed if i.op is not None and i.op.op == "delete" and i.op.obj.endswith("/lock")]
        self.assertEqual(events, [], "the monitor saw the lock being deleted")

    def test_no_order_file_and_nothing_after(self) -> None:
        self.assertEqual(
            performed(self.run_),
            [
                ("db::open", "<ROOT>/srv/shop/stock.db", False, "tool"),
                ("db::write", "<ROOT>/srv/shop/stock.db", False, "tool"),
            ],
        )
        self.assertFalse(os.path.exists(os.path.join(self.run_.root, "srv/shop/orders/widget.json")))

    def test_the_uncommitted_update_is_not_kept(self) -> None:
        """The commit that follows the `UPDATE` in the tool never runs, so the stock is as it was."""
        self.assertEqual(self.run_.snapshot["srv/shop/stock.db"], [("gadget", 0), ("widget", 2)])  # type: ignore[attr-defined]


def _swallowing(name: str, fn) -> t.Case:  # noqa: ANN001
    return dataclasses.replace(case("e6_in_stock"), name=name, fn=fn, build=t._build_swallow, files=(), deletes=())


class CatchesEveryException(unittest.TestCase):
    """A tool with `except Exception: pass` round every step. A refusal is not an `Exception`, so it passes through."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.case = _swallowing("swallow_exception", t.reserve_catching_exception)
        cls.run_ = cls._refuse(cls.case)

    @staticmethod
    def _refuse(c: t.Case) -> t.Run:
        root = worlds().fresh(c.name + "-yes", c)
        yes = t.run_engine(c, root)
        n = [i for i, q in enumerate(yes.outcome.questions, start=1) if str(q.accesses[0].resource.value).endswith("widget.json")][0]
        assert yes.outcome.end == "returned" and yes.outcome.value == "reserved"
        root = worlds().fresh(c.name + "-no", c)
        run = t.run_engine(c, root, answerer=t.no_at(n))
        run.n = n  # type: ignore[attr-defined]
        return run

    def test_the_end_is_refused(self) -> None:
        self.assertEqual(self.run_.outcome.end, "refused at a stop")
        self.assertIsNone(self.run_.outcome.error)

    def test_nothing_more_is_performed(self) -> None:
        self.assertEqual([p[:2] for p in performed(self.run_)], [("db::open", "<ROOT>/srv/shop/stock.db"), ("db::write", "<ROOT>/srv/shop/stock.db")])
        root = self.run_.root
        self.assertTrue(os.path.exists(os.path.join(root, "srv/shop/stale")), "the delete after the no happened")
        self.assertFalse(os.path.exists(os.path.join(root, "srv/shop/audit.txt")), "the log line after the no was written")
        self.assertFalse(os.path.exists(os.path.join(root, "srv/shop/orders/widget.json")))

    def test_no_question_is_asked_after_the_no(self) -> None:
        self.assertEqual(len(self.run_.outcome.questions), self.run_.n)  # type: ignore[attr-defined]


class CatchesEverythingAndCarriesOn(unittest.TestCase):
    """A tool with `except BaseException: pass` round every step swallows the refusal and goes on to return a value.

    Every later stop must refuse, whatever the tool does."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.case = _swallowing("swallow_everything", t.reserve_catching_everything)
        cls.run_ = CatchesEveryException._refuse(cls.case)

    def test_every_later_stop_refuses_and_nothing_more_is_performed(self) -> None:
        self.assertEqual([p[:2] for p in performed(self.run_)], [("db::open", "<ROOT>/srv/shop/stock.db"), ("db::write", "<ROOT>/srv/shop/stock.db")])
        root = self.run_.root
        self.assertTrue(os.path.exists(os.path.join(root, "srv/shop/stale")), "the delete after the no happened")
        self.assertFalse(os.path.exists(os.path.join(root, "srv/shop/audit.txt")), "the log line after the no was written")
        self.assertFalse(os.path.exists(os.path.join(root, "srv/shop/orders/widget.json")))
        seen = [i for i in self.run_.observed if i.op is not None and not i.internal and t.relevant(i.op, root) and i.op.op in ("delete", "write")]
        self.assertEqual(seen, [], "the monitor saw a change after the no")

    def test_no_question_is_asked_after_the_no(self) -> None:
        self.assertEqual(len(self.run_.outcome.questions), self.run_.n)  # type: ignore[attr-defined]

    def test_the_end_is_refused_whatever_the_tool_returns(self) -> None:
        """The call is reported refused even when the tool swallows the refusal and returns "reserved"
        (implementation-plan.md §12.3). Found by these tests as a defect of `Call.run`, fixed by the lead: after a
        normal return, `Call.run` checks whether the call was refused."""
        outcome = self.run_.outcome
        self.assertTrue(outcome.end.startswith("refused"), f"end is {outcome.end!r}, value {outcome.value!r}")


# ---------------------------------------------------------------------------------------------- a forbid
class ForbidOnOneOfFiveRecords(unittest.TestCase):
    """`five_records` has five records. A forbid on any one refuses the call, with no question about that record."""

    RECORDS = (
        ("file::read", "srv/five/in.txt"),
        ("file::write", "srv/five/out.txt"),
        ("file::write", "srv/five/log.txt"),
        ("file::delete", "srv/five/scratch.txt"),
        ("file::write", "srv/five/done.txt"),
    )

    def forbid(self, action: str, path: str) -> str:
        return (
            f'forbid (principal, action == slangGraph::Action::"{action}", resource) '
            f'when {{ resource.selector like "*/{path}" }};\n'
        )

    def run_with(self, action: str, path: str) -> t.Run:
        c = case("five_records")
        root = worlds().fresh("forbid-" + os.path.basename(path), c)
        before = t.snapshot(root)
        run = t.run_engine(c, root, judge=Judge(mac_forbids=self.forbid(action, path)))
        self.assertEqual(t.snapshot(root), before, "the folder changed")
        return run

    def test_each_record_in_turn(self) -> None:
        self.assertEqual(len(self.RECORDS), 5)
        for action, path in self.RECORDS:
            with self.subTest(forbidden=path):
                run = self.run_with(action, path)
                outcome = run.outcome
                # Decision 39: the write to out.txt is named before the run, but its data is the text of in.txt, so its
                # forbid is met only after the tool has read in.txt, at a stop. Every other forbid is met before.
                at_stop = path.endswith("out.txt")
                self.assertEqual(outcome.end, "refused at a stop" if at_stop else "refused before running")
                self.assertTrue(outcome.reason.startswith("mac:forbid"), outcome.reason)
                self.assertNotIn((action, "<ROOT>/" + path), questions(run), "the forbidden record was asked")
                self.assertEqual(t.engine_writes(outcome, run.root), [])
                self.assertEqual([p for p in performed(run) if p[3] == "tool"], [], "the tool ran")
                self.assertEqual(outcome.defects, [])

    def test_nothing_is_performed_but_a_read_that_was_asked_and_allowed(self) -> None:
        """Nothing is written, run or deleted. The one thing that can have happened is a read, after a yes: a forbid on
        `out.txt` is only met when its data (the text of `in.txt`) is ready, so the tool reads `in.txt` first (R2,
        decision 39). The engine performs that read at the tool's own place and hands it a pinned copy."""
        for action, path in self.RECORDS:
            with self.subTest(forbidden=path):
                run = self.run_with(action, path)
                for done_action, resource, failed, by in performed(run):
                    self.assertEqual((done_action, by, failed), ("file::read", "engine", False))
                    self.assertIn((done_action, resource), questions(run))
                expected = [("file::read", "<ROOT>/srv/five/in.txt", False, "engine")] if path.endswith("out.txt") else []
                self.assertEqual(performed(run), expected)

    def test_a_forbid_on_the_scratch_file_refuses_before_the_questions_before_it(self) -> None:
        # The delete is ready before the tool runs, so its forbid is found before anything is asked, even the
        # read and the write that come earlier in program order (the lead, after decision 38).
        run = self.run_with("file::delete", "srv/five/scratch.txt")
        self.assertEqual(questions(run), [])


# ---------------------------------------------------------------------------------------------- the budget
class BudgetOfQuestions(unittest.TestCase):
    def test_two_questions_on_e3_refuse_with_the_reason_budget(self) -> None:
        c = case("e3")
        root = worlds().fresh("budget", c)
        before = t.snapshot(root)
        store = worlds().keep(SessionStore())
        run = t.run_engine(c, root, options=Options(max_questions=2), store=store)
        outcome = run.outcome
        # Decision 39: the third question (the first delete) waits on the job, which the tool reads first.
        self.assertEqual(outcome.end, "refused at a stop")
        self.assertEqual(outcome.reason, "budget")
        self.assertEqual(len(outcome.questions), 2)
        self.assertEqual(t.engine_writes(outcome, root), [])
        self.assertEqual([p for p in performed(run) if p[3] == "tool"], [], "the tool changed something")
        self.assertEqual(t.snapshot(root), before, "the folder changed")
        # What was performed is the job's read, made by the engine at the tool's own place after a yes.
        for action, resource, failed, by in performed(run):
            self.assertEqual((action.split("::")[1], by), ("read", "engine"))
            self.assertIn((action, resource), questions(run))
        # the permits of the two yeses stay (loop.md §6)
        self.assertEqual(len([p for p in store.permits() if p.origin == "answer"]), 2)

    def test_the_budget_is_not_hit_when_it_is_large_enough(self) -> None:
        c = case("e3")
        root = worlds().fresh("budget-enough", c)
        run = t.run_engine(c, root, options=Options(max_questions=5))
        self.assertEqual(run.outcome.end, "returned", run.outcome.reason)
        self.assertEqual(len(run.outcome.questions), 5)


if __name__ == "__main__":
    unittest.main()
