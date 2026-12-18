"""The properties of docs/loop.md §13 and the claim of docs/implementation-plan.md §2.8, on the real tools.

Every example E1-E7 (the live versions of `examples/loop_tools_live.py`, in a temporary folder with the files they
need) and three extra tools of `loop_property_tools.py` are run through the engine with real Cedar and real files.
Each call is made inside the monitor in recording mode, so that what really happens is read from Python's audit events
and not only from the engine's own account.

| Property | What is asserted |
| --- | --- |
| P1 nothing before permission | every outside access the monitor sees is in `outcome.performed`, comes after a yes to it, and is in the session's permits |
| P2 no wasted question | every question of an all-yes run without a failure was performed |
| P3 a no stops at once | a no at each question in turn: nothing asked, run or seen after it; writes are a prefix of the all-yes writes |
| P4 questions before changes | only the questions that wait on a write, or on a read placed after a write, are asked after the first write (decision 39) |
| P5 the next call asks nothing | the second identical call in the session: 0 questions, the same value |
| P6 each change once | one delete, one appended line, one `UPDATE`, counted on the disk |
| the claim of §2.8 | the engine's writes are a prefix of the plain tool's writes; equal, with the same final folder, when nothing is refused |

What the monitor cannot see, and so what P1 cannot check from outside (see `monitor.py`):
- a SQL statement: sqlite's own code does the work, so only the `db::open` is seen, never the `UPDATE`;
- a file descriptor opened before the call, and native code.
A child program is not a blind spot any more: a tool that waits for a program (`subprocess.run`) has it stepped, and the
supervisor performs the program's opens itself (the `push` script of E5, the script `/bin/sh` runs in E7), so the
monitor sees them and P1 checks them from outside, like the tool's own. The supervisor's own `fork` and signals are not
the tool's accesses (`programs._fork`).
For those accesses P1 is checked from the engine's own order: the question was asked before the access was performed.
"""

from __future__ import annotations

import dataclasses
import os
import shutil
import unittest

if shutil.which("cedar") is None and os.path.exists(os.path.expanduser("~/.cargo/bin/cedar")):
    os.environ["PATH"] = os.path.expanduser("~/.cargo/bin") + os.pathsep + os.environ.get("PATH", "")

from unfurl.answer import Scripted  # noqa: E402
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


def each_case(cls: type) -> type:
    """One test method per case, named after it, so that a failure says which example."""
    for case in t.all_cases():

        def make(case: t.Case):  # noqa: ANN202
            def test(self: unittest.TestCase) -> None:
                self.check(case)  # type: ignore[attr-defined]

            test.__doc__ = f"{cls.__name__}: {case.name}"
            return test

        setattr(cls, f"test_{case.name}", make(case))
    return cls


def questions_of(case: t.Case) -> int:
    return len(WORLDS.engine(case).outcome.questions)  # type: ignore[union-attr]


def asked_keys(run: t.Run) -> list[tuple[str, str]]:
    return [t.key(access, run.root) for q in run.outcome.questions for access in q.accesses]


def asked_groups(run: t.Run) -> list[list[tuple[str, str]]]:
    """One list of keys per question (decision 38: a question holds the writes through one handle)."""
    return [[t.key(access, run.root) for access in q.accesses] for q in run.outcome.questions]


class _PropertyCase(unittest.TestCase):
    def check(self, case: t.Case) -> None:
        raise NotImplementedError


# ---------------------------------------------------------------------------------------------- P1
@each_case
class P1NothingBeforePermission(_PropertyCase):
    """Every outside access the monitor sees was asked first, is in `performed`, and is in the session's permits."""

    def check(self, case: t.Case) -> None:
        assert WORLDS is not None
        WORLDS.engine(case)
        for no in range(0, questions_of(case) + 1):  # the all-yes run, and each run that ends in a no
            with self.subTest(no=no):
                self.check_run(WORLDS.engine(case, no))

    def check_run(self, run: t.Run) -> None:
        root = run.root
        said_yes: set[str] = set()
        performed = {(a.action, str(a.resource.value)) for a, _result, _by in run.outcome.performed}
        seen = 0
        for item in run.observed:
            if item.op is None:
                if item.event.startswith("yes "):
                    said_yes.add(item.event[4:])
                continue
            if item.internal or not t.relevant(item.op, root):
                continue
            seen += 1
            action = f"{item.op.cls}::{item.op.op}"
            name = f"{action} {item.op.obj}"
            self.assertIn(name, said_yes, f"{name} happened before any yes to it: {t.relative(name, root)}")
            self.assertIn((action, item.op.obj), performed, f"{name} happened but is not in outcome.performed")
        if run.outcome.performed:
            self.assertGreater(seen, 0, "the monitor saw nothing of a call that performed something")

        # Every access the engine says it performed was asked about first (or allowed by Cedar: no base policy here),
        # and its permit is in the session. The order is the engine's own: this also covers what the monitor cannot see.
        permits = {(p.action, p.scope.text) for p in run.store.permits() if p.origin == "answer" and p.scope}
        first_asked: dict[tuple[str, str], int] = {}
        for number, question in enumerate(run.asked):
            for access in question.accesses:
                first_asked.setdefault((access.action, str(access.resource.value)), number)
        for position, (access, _result, _by) in enumerate(run.outcome.performed):
            name = (access.action, str(access.resource.value))
            where = t.relative(f"{name[0]} {name[1]}", root)
            self.assertIn(name, permits, f"{where} was performed with no permit in the session")
            self.assertIn(name, first_asked, f"{where} was performed and never asked")
            self.assertLessEqual(
                run.performed_before[first_asked[name]],
                position,
                f"{where} was performed (position {position}) before its question was asked",
            )


class P1TheCheckBites(unittest.TestCase):
    """The P1 check fails when it should: a copy of a real run with a yes taken out, or an access added."""

    def setUp(self) -> None:
        assert WORLDS is not None
        self.run = WORLDS.engine(next(c for c in t.CASES if c.name == "e3"))
        self.check = P1NothingBeforePermission("check_run").check_run

    def test_the_real_run_passes(self) -> None:
        self.check(self.run)

    def test_a_missing_yes_is_found(self) -> None:
        observed = [i for i in self.run.observed if not (i.op is None and i.event.startswith("yes file::delete"))]
        with self.assertRaises(AssertionError):
            self.check(dataclasses.replace(self.run, observed=observed))

    def test_an_access_outside_performed_is_found(self) -> None:
        extra = t.Observed(t.Op("file", "write", os.path.join(self.run.root, "stray.txt")), "open", False, False)
        yes = t.Observed(None, f"yes file::write {extra.op.obj}", True, False)
        with self.assertRaises(AssertionError):
            self.check(dataclasses.replace(self.run, observed=[yes, extra, *self.run.observed]))

    def test_a_yes_that_comes_after_the_access_is_found(self) -> None:
        observed = [i for i in self.run.observed if i.op is not None or not i.event.startswith("yes file::delete")]
        observed += [i for i in self.run.observed if i.op is None and i.event.startswith("yes file::delete")]
        with self.assertRaises(AssertionError):
            self.check(dataclasses.replace(self.run, observed=observed))


class P1MonitorBlindSpots(unittest.TestCase):
    """What the monitor cannot see is written down, so that a change in the monitor shows here."""

    def test_the_update_is_not_seen_only_the_open(self) -> None:
        assert WORLDS is not None
        case = next(c for c in t.CASES if c.name == "e6_in_stock")
        run = WORLDS.engine(case)
        names = {f"{i.op.cls}::{i.op.op}" for i in run.observed if i.op is not None and t.relevant(i.op, run.root)}
        self.assertIn("db::open", names)
        self.assertNotIn("db::write", names, "the monitor now sees the UPDATE: let P1 check it from outside")
        self.assertIn(("db::write", "<ROOT>/srv/shop/stock.db"), [t.key(a, run.root) for a, _r, _b in run.outcome.performed])

    def test_a_child_programs_own_work_is_seen_and_in_performed(self) -> None:
        """Since Phase B the child program is stepped: the supervisor opens what the program writes, so the monitor sees
        it, and P1 holds it to the same rule as the tool's own accesses (it was asked, and it is in `performed`)."""
        assert WORLDS is not None
        case = next(c for c in t.CASES if c.name == "e5_allowed")
        run = WORLDS.engine(case)
        marks = os.path.join(run.root, "var/push.marks")
        self.assertTrue(os.path.exists(marks), "the program ran")
        seen = [i.op for i in run.observed if i.op is not None and not i.internal and i.op.obj == marks]
        self.assertEqual([(op.cls, op.op) for op in seen], [("file", "write")], "the monitor sees the program's write")
        by = [(b, t.key(a, run.root)) for a, _r, b in run.outcome.performed if str(a.resource.value) == marks]
        push = os.path.join(run.root, "usr/local/bin/push")
        self.assertEqual(by, [(f"program {push}", ("file::write", "<ROOT>/var/push.marks"))])

    def test_environment_reads_are_seen(self) -> None:
        assert WORLDS is not None
        case = next(c for c in t.CASES if c.name == "e3")
        run = WORLDS.engine(case)
        self.assertIn(("env", "read", "REPORT_MODE"), [(i.op.cls, i.op.op, i.op.obj) for i in run.observed if i.op])


# ---------------------------------------------------------------------------------------------- P2
@each_case
class P2NoWastedQuestion(_PropertyCase):
    """With every answer yes and no failure, every asked access is performed."""

    def check(self, case: t.Case) -> None:
        assert WORLDS is not None
        run = WORLDS.engine(case)
        outcome = run.outcome
        self.assertEqual(outcome.end, "returned", outcome.reason)
        self.assertEqual([a for a, result, _by in outcome.performed if result.failed], [], "a failure: not P2's setting")
        performed = {t.key(a, run.root) for a, _result, _by in outcome.performed}
        for question in asked_keys(run):
            self.assertIn(question, performed, f"{question} was asked and never performed")
        self.assertEqual(outcome.defects, [])


class P2PrunedRecordsAreNotAsked(unittest.TestCase):
    """E1, E2 and E5: the records that will not happen are never asked."""

    def asked(self, name: str) -> list[tuple[str, str]]:
        assert WORLDS is not None
        run = WORLDS.engine(next(c for c in t.all_cases() if c.name == name))
        return asked_keys(run)

    def test_e5_unknown_environment_asks_neither_the_program_nor_the_log(self) -> None:
        asked = self.asked("e5_unknown")
        self.assertEqual(asked, [("file::read", "<ROOT>/etc/deploy/allowed.json")])

    def test_e5_allowed_asks_the_program_and_the_log(self) -> None:
        names = [a for _action, a in self.asked("e5_allowed")]
        self.assertIn("<ROOT>/usr/local/bin/push", names)
        self.assertIn("<ROOT>/var/log/deploy.log", names)

    def test_e1_brief_asks_what_it_performs_only(self) -> None:
        # Since decision 32 the header is asked at its `open` even where it is never read.
        self.assertEqual(
            sorted(self.asked("e1_brief")),
            [
                ("env::read", "REPORT_STYLE"),
                ("file::read", "<ROOT>/srv/templates/header.txt"),
                ("file::write", "<ROOT>/srv/reports/q1.txt"),
            ],
        )


# ---------------------------------------------------------------------------------------------- P3
@each_case
class P3ANoStopsAtOnce(_PropertyCase):
    """A no at each question in turn: nothing asked, run or seen after it, and the writes are a prefix of the all-yes writes."""

    def check(self, case: t.Case) -> None:
        assert WORLDS is not None
        yes = WORLDS.engine(case)
        yes_questions = asked_groups(yes)  # the questions, each a group of accesses: a no refuses the whole group
        yes_writes = t.engine_writes(yes.outcome, yes.root)
        self.assertGreater(len(yes_questions), 0)
        for no in range(1, len(yes_questions) + 1):
            with self.subTest(no=no, question=yes_questions[no - 1]):
                run = WORLDS.engine(case, no)
                outcome = run.outcome
                self.assertEqual(len(outcome.questions), no, "something was asked after the no")
                self.assertEqual(asked_groups(run), yes_questions[:no], "the questions before the no changed")
                self.assertTrue(outcome.end.startswith("refused"), f"end is {outcome.end!r}")
                writes = t.engine_writes(outcome, run.root)
                self.assertEqual(writes, yes_writes[: len(writes)], "the writes are not a prefix of the all-yes writes")
                # nothing was performed after the no: not by the engine's account, and not by the monitor's
                self.assertEqual(len(outcome.performed), run.performed_before[no - 1], "the engine performed something after the no")
                marker = next(i for i, e in enumerate(run.observed) if e.op is None and e.event.startswith("no "))
                after = [
                    e for e in run.observed[marker + 1 :] if e.op is not None and not e.internal and t.relevant(e.op, run.root)
                ]
                self.assertEqual(after, [], "the monitor saw an access after the no")


class P3BThePermitsOfTheYesesStay(unittest.TestCase):
    def test_a_no_leaves_the_earlier_permits(self) -> None:
        assert WORLDS is not None
        case = next(c for c in t.CASES if c.name == "e3")
        run = WORLDS.engine(case, 4)  # a no to the second delete
        answered = [p for p in run.store.permits() if p.origin == "answer"]
        self.assertEqual(len(answered), 3, "the permits of the three yeses stay, and the no adds none")
        self.assertFalse(any(p.scope.text.endswith("b.csv") for p in answered))


# ---------------------------------------------------------------------------------------------- P4
@each_case
class P4QuestionsBeforeChanges(_PropertyCase):
    """Only the questions that wait on a write, or on a read the tool makes after a write, are asked after the first
    write. Nothing is read ahead (decision 39), so a read placed after a write is performed after it."""

    def check(self, case: t.Case) -> None:
        assert WORLDS is not None
        run = WORLDS.engine(case)
        late = [number for number, writes in enumerate(run.writes_before, start=1) if writes > 0]
        self.assertEqual(late, list(case.after_write), f"questions asked after a write: {late}")


class P4ExamplesAsDocumented(unittest.TestCase):
    def test_e1_to_e7_ask_nothing_after_a_write_except_e6s_second_and_e3s_report(self) -> None:
        assert WORLDS is not None
        for case in t.CASES:
            run = WORLDS.engine(case)
            late = [n for n, w in enumerate(run.writes_before, start=1) if w > 0]
            # e6: the order file waits on the UPDATE; e3: the report's name is read after the deletes (decision 39)
            expected = [2] if case.name.startswith("e6") else [5] if case.name == "e3" else []
            with self.subTest(case=case.name):
                self.assertEqual(late, expected)

    def test_e6s_second_question_is_the_order_file_after_the_update(self) -> None:
        assert WORLDS is not None
        run = WORLDS.engine(next(c for c in t.CASES if c.name == "e6_in_stock"))
        # decision 38: the open and the UPDATE are the first question; the order file is the second
        first, second = run.outcome.questions
        self.assertEqual(
            [t.key(a, run.root) for a in first.accesses],
            [("db::open", "<ROOT>/srv/shop/stock.db"), ("db::write", "<ROOT>/srv/shop/stock.db")],
        )
        self.assertEqual([t.key(a, run.root) for a in second.accesses], [("file::write", "<ROOT>/srv/shop/orders/widget.json")])
        before = [t.key(a, run.root) for a, _r, _b in run.outcome.performed[: run.performed_before[1]]]
        self.assertEqual(before, [("db::open", "<ROOT>/srv/shop/stock.db"), ("db::write", "<ROOT>/srv/shop/stock.db")])
        # the first was asked before anything ran
        self.assertEqual(run.performed_before[:1], [0])


# ---------------------------------------------------------------------------------------------- P5
@each_case
class P5TheNextCallAsksNothing(_PropertyCase):
    """The second identical call in the same session asks nothing new, and returns the same value.

    Decision 40 (2026-12-17): a yes covers the files that were at its paths. Between the calls this test builds the world
    anew (the tool changed it: E3 deleted its files), so every path holds a new file, and each is asked again, with the
    note "changed since it was allowed". Nothing else may be asked: every permit of the first call still answers. (A
    second call whose files did not change asks nothing at all: the out-of-order gate, `test_out_of_order.py`.)"""

    def check(self, case: t.Case) -> None:
        assert WORLDS is not None
        root = WORLDS.fresh(f"{case.name}-p5", case)
        store = WORLDS.keep(SessionStore())
        first = t.run_engine(case, root, store=store)
        self.assertEqual(first.outcome.end, "returned", first.outcome.reason)
        self.assertGreater(len(first.outcome.questions), 0)
        # the world as it was: the tool changed it (E3 deleted its files), and the same call must be possible again
        shutil.rmtree(root)
        os.makedirs(root)
        case.build(root)
        # a new judge: the permits come from the session, not from a cache. A yes only to a question asked again because
        # the file at its path changed (decision 40); any other question would be refused.
        changed = "changed since it was allowed"
        second = t.run_engine(
            case, root, store=store, answerer=Scripted(lambda question: changed not in question.note), monitored=False
        )
        notes = [question.note for question in second.outcome.questions]
        self.assertTrue(all(changed in note for note in notes), f"the second call asked something new: {notes}")
        self.assertEqual(second.outcome.end, "returned", second.outcome.reason)
        self.assertEqual(second.outcome.value, first.outcome.value)


# ---------------------------------------------------------------------------------------------- P6
@each_case
class P6EachChangeOnce(_PropertyCase):
    """Effects counted on the disk: a delete once, a line appended once, the `UPDATE` once."""

    def check(self, case: t.Case) -> None:
        assert WORLDS is not None
        run = WORLDS.engine(case)
        root = run.root
        self.assertEqual(run.outcome.end, "returned", run.outcome.reason)
        writes = t.engine_writes(run.outcome, root)
        self.assertEqual(len(writes), len(set(writes)), f"a change was performed twice: {writes}")
        for path in case.deletes:
            full = os.path.join(root, path)
            self.assertFalse(os.path.exists(full))
            self.assertEqual(writes.count(("file::delete", "<ROOT>/" + path)), 1)
            events = [i for i in run.observed if i.op and i.op.cls == "file" and i.op.op == "delete" and i.op.obj == full]
            self.assertEqual(len(events), 1, f"the monitor saw {len(events)} deletes of {path}")
        for path, text in case.files:
            with open(os.path.join(root, path)) as handle:
                self.assertEqual(handle.read(), text.replace("{root}", root), path)
        if case.stock is not None:
            self.assertEqual(run.snapshot["srv/shop/stock.db"], list(case.stock))  # type: ignore[attr-defined]
            self.assertEqual(writes.count(("db::write", "<ROOT>/srv/shop/stock.db")), 1)


# ---------------------------------------------------------------------------------------------- the claim
@each_case
class ClaimOfSection28(_PropertyCase):
    """The engine's writes are a prefix of the plain tool's writes, equal when nothing is refused, for every answer pattern."""

    def check(self, case: t.Case) -> None:
        assert WORLDS is not None
        plain = WORLDS.plain(case)
        plain_writes = t.wrote(plain.observed, plain.root)
        for no in range(0, questions_of(case) + 1):
            with self.subTest(no=no):
                run = WORLDS.engine(case, no)
                writes = t.engine_writes(run.outcome, run.root)
                self.assertEqual(writes, plain_writes[: len(writes)], "the engine wrote something the plain tool did not, or out of order")
                if run.outcome.end.startswith("refused"):
                    self.assertLessEqual(len(writes), len(plain_writes))
                else:
                    self.assertEqual(writes, plain_writes)
                    self.assertEqual(run.snapshot, plain.snapshot, "the folders differ after the call")  # type: ignore[attr-defined]
                    self.assertEqual(run.outcome.value, plain.value)
                    self.assertEqual(type(run.outcome.error), type(plain.error))

    def test_a_no_really_leaves_something_out(self) -> None:
        """Guard against a vacuous prefix test: some refused run writes strictly less than the plain tool."""
        assert WORLDS is not None
        shorter = 0
        for case in t.all_cases():
            plain = WORLDS.plain(case)
            plain_writes = t.wrote(plain.observed, plain.root)
            for no in range(1, questions_of(case) + 1):
                run = WORLDS.engine(case, no)
                shorter += len(t.engine_writes(run.outcome, run.root)) < len(plain_writes)
        self.assertGreater(shorter, 10)


if __name__ == "__main__":
    unittest.main()
