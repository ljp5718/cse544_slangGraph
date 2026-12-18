"""The shared types and the derived functions of `unfurl.records`, on the user's examples.

Run with:
    PYTHONPATH=workspace .uv-venv/bin/python -m unittest discover -s workspace/unfurl/tests -t workspace -p "test_records.py" -v

What is checked:
- every stand-in analysis of `loop_fixtures` is well formed, before and after each result;
- `waits` and `hops` before anything is performed, for every example (the tables of
  docs/loop-examples.md, under loop.md's fourth version);
- pruning, exits, readiness, release, and socket questions;
- the reference loop (`loop_reference`) reproduces every expected run: questions, writes, end.
"""

from __future__ import annotations

import unittest

from unfurl.records import (
    EVERY,
    MISSING,
    RUN,
    Access,
    After,
    Analysis,
    Cond,
    Exit,
    Expr,
    Is,
    Refused,
    Result,
    Site,
    Where,
    asked_alone,
    holds,
    hops,
    is_read,
    joined_to,
    needs,
    pruned,
    ready,
    released,
    taken,
    validate,
    waits,
)

from . import loop_reference
from .loop_fixtures import EXAMPLES, E1, E3, E5, E6


def W(line: int, col: int = 0, item: tuple[int, ...] = (), part: int = 0) -> Where:
    return Where(Site("t.py", line, col, line, col + 1), (), item, part)


def A(line: int, action: str, resource: object, *, reads=(), when=(), col: int = 0, context: Expr | None = None) -> Access:
    expr = Expr.of(resource) if resource is not MISSING else Expr.wait("<name>", reads)
    if resource is not MISSING and reads:
        expr = Expr.of(resource, reads=reads)
    return Access(W(line, col), action, expr, context, frozenset(when))


class StartTablesTest(unittest.TestCase):
    """waits and hops of every access and exit before anything is performed."""

    def test_every_example(self) -> None:
        for example in EXAMPLES.values():
            S = example.analyse({})
            self.assertEqual(validate(S), [], example.name)
            for name, (expected_waits, expected_hops) in example.start.items():
                with self.subTest(example=example.name, item=name):
                    item = S.item(example.where(name))
                    self.assertIsNotNone(item, f"{name} is not in S")
                    self.assertEqual({example.name_of(w) for w in waits(item, S)}, set(expected_waits))
                    if expected_hops is not None:
                        self.assertEqual(hops(item, S, {}), expected_hops)

    def test_after_is_not_counted(self) -> None:
        # decision 26: the UPDATE goes through the connection, but its question waits for nothing
        S = E6.analyse({})
        update = S.item(E6.where("@2"))
        self.assertEqual(waits(update, S), frozenset())
        self.assertTrue(ready(update, S, {}))
        self.assertFalse(released(update, S, {}))
        self.assertTrue(released(update, S, {E6.where("@1"): Result("connected")}))


class WellFormedTest(unittest.TestCase):
    def test_valid_after_every_result(self) -> None:
        for example in EXAMPLES.values():
            for call in example.runs:
                known: dict = {}
                S = example.analyse(known)
                for access in S.accesses:
                    if access.where.template or access.where in known:
                        continue
                    if example.name_of(access.where) not in call.world:
                        continue
                    known[access.where] = example.result(call.world, access.where)
                    S = example.analyse(known)
                    with self.subTest(example=example.name, run=call.title, after=example.name_of(access.where)):
                        self.assertEqual(validate(S, known), [])

    def test_validate_finds_problems(self) -> None:
        c = Cond(W(2), Expr.wait("x", {W(9)}))
        bad = Analysis((
            Access(W(1), "file::read", Expr.of("/a"), when=frozenset({Is(W(2), True)})),
            c,
            Access(W(3), "file::write", Expr.of("/b", reads={W(1)}), when=frozenset({After(W(4))})),
        ))  # fmt: skip
        problems = "\n".join(validate(bad))
        self.assertIn("requires", problems)
        self.assertIn("not an earlier access", problems)
        self.assertIn("has a value but reads", problems)
        with self.assertRaises(ValueError):
            Analysis((A(1, "file::read", "/a"), A(1, "file::read", "/b")))


class PruningTest(unittest.TestCase):
    def test_e5_exit_taken_prunes_the_rest(self) -> None:
        known = {E5.where("@1"): Result('["prod"]')}
        S = E5.analyse(known)
        self.assertTrue(taken(S.item(E5.where("x")), S))
        self.assertTrue(pruned(S.item(E5.where("@2")), S))
        self.assertTrue(pruned(S.item(E5.where("@3")), S))

    def test_e5_exit_ruled_out(self) -> None:
        known = {E5.where("@1"): Result('["prod", "staging"]')}
        S = E5.analyse(known)
        self.assertFalse(taken(S.item(E5.where("x")), S))
        self.assertFalse(pruned(S.item(E5.where("@2")), S))
        self.assertEqual(needs(S.item(E5.where("@2")), S), frozenset())  # a ruled-out exit adds nothing
        self.assertTrue(ready(S.item(E5.where("@2")), S, known))

    def test_e6_both_branches(self) -> None:
        one = {E6.where("@1"): Result(None), E6.where("@2"): Result(1)}
        S = E6.analyse(one)
        self.assertFalse(pruned(S.item(E6.where("@3")), S))
        self.assertTrue(pruned(S.item(E6.where("@4")), S))
        zero = {E6.where("@1"): Result(None), E6.where("@2"): Result(0)}
        S = E6.analyse(zero)
        self.assertTrue(pruned(S.item(E6.where("@3")), S))
        self.assertFalse(pruned(S.item(E6.where("@4")), S))

    def test_pruned_access_drops_out_of_waits(self) -> None:
        c = Cond(W(2), Expr.of(False, "c", {W(1)}))
        S = Analysis((
            A(1, "env::read", "X"),
            c,
            A(3, "file::read", "/a", when={Is(W(2), True)}),
            A(4, "file::write", "/b", context=Expr.wait("<from @3>", {W(3)})),
        ))  # fmt: skip
        known = {W(1): Result("no")}
        self.assertTrue(pruned(S.item(W(3)), S))
        self.assertEqual(waits(S.item(W(4)), S), frozenset())

    def test_after_a_pruned_opener(self) -> None:
        S = Analysis((
            A(1, "env::read", "X"),
            Cond(W(2), Expr.of(False, "c", {W(1)})),
            A(3, "db::open", "/db", when={Is(W(2), True)}),
            A(4, "db::write", "/db", when={After(W(3))}),
        ))  # fmt: skip
        self.assertTrue(pruned(S.item(W(4)), S))

    def test_match_case_numbers(self) -> None:
        S = Analysis((Cond(W(1), Expr.of(2, "match")), A(2, "file::read", "/a", when={Is(W(1), 2)}),
                      A(3, "file::read", "/b", when={Is(W(1), 1)})))
        self.assertTrue(holds(Is(W(1), 2), S))
        self.assertFalse(holds(Is(W(1), 1), S))
        self.assertFalse(pruned(S.item(W(2)), S))
        self.assertTrue(pruned(S.item(W(3)), S))
        # a bool requirement compares truth, not equality: case 2 is "true"
        self.assertTrue(holds(Is(W(1), True), S))


class RunMarkTest(unittest.TestCase):
    def test_run_counts_until_the_stop(self) -> None:
        a = Access(W(1), "file::write", Expr.wait("<a name from the clock>", {RUN}))
        S = Analysis((a,))
        self.assertEqual(hops(a, S, {}), 1)
        self.assertEqual(hops(a, S, {}, at=a.where), 0)


class IsReadTest(unittest.TestCase):
    def test_is_read(self) -> None:
        self.assertTrue(is_read("file::read"))
        self.assertTrue(is_read("net::recv"))
        self.assertTrue(is_read("db::read"))
        for action in ("file::write", "db::open", "proc::exec", "unknown::call", "socket::create", "net::connect"):
            self.assertFalse(is_read(action), action)


class WhereTest(unittest.TestCase):
    def test_text_and_templates(self) -> None:
        template = W(7, item=(EVERY,))
        self.assertEqual(str(W(7, item=(2,))), "t.py:7, item 2")
        self.assertEqual(str(W(7, part=1)), "t.py:7, part 2")
        self.assertTrue(template.template)
        self.assertTrue(template.covers(W(7, item=(3,))))
        self.assertFalse(template.covers(W(7, item=(3, 1))))
        self.assertFalse(W(7, item=(2,)).covers(W(7, item=(3,))))
        S = Analysis((Access(template, "file::delete", Expr.wait("x", ())),))
        self.assertIs(S.matching(W(7, item=(5,))), S.items[0])

    def test_two_calls_that_start_at_the_same_column(self) -> None:
        # `os.path.basename(p).upper()`: both calls start at column 0 (D8)
        inner = Where(Site("t.py", 1, 0, 1, 19))
        outer = Where(Site("t.py", 1, 0, 1, 27))
        self.assertNotEqual(inner, outer)


class SocketQuestionTest(unittest.TestCase):
    def test_a_stream_create_is_joined_to_its_connect(self) -> None:
        create = A(1, "socket::create", "unix/stream")
        connect = A(2, "net::connect", "unix:/run/pump.sock", when={After(W(1))})
        send = A(3, "net::send", "unix:/run/pump.sock", when={After(W(2))})
        raw = A(4, "socket::create", "packet/raw")
        S = Analysis((create, connect, send, raw))
        self.assertFalse(asked_alone(create))
        self.assertTrue(asked_alone(raw))
        self.assertIs(joined_to(connect, S), create)
        self.assertIs(joined_to(send, S), create)
        self.assertIsNone(joined_to(raw, S))


class RefusedTest(unittest.TestCase):
    def test_not_caught_by_except_exception(self) -> None:
        def tool() -> str:
            try:
                raise Refused("no")
            except Exception:  # noqa: BLE001 - the point of the test
                return "swallowed"

        with self.assertRaises(Refused):
            tool()


class ReferenceLoopTest(unittest.TestCase):
    """The expected runs of `loop_fixtures` follow from the rules: questions, writes, end."""

    def test_every_run(self) -> None:
        for example in EXAMPLES.values():
            permits: set = set()
            for call in example.runs:
                if call.new_session:
                    permits = set()
                with self.subTest(example=example.name, run=call.title):
                    out = loop_reference.run(example, call, permits)
                    self.assertEqual(out.questions, call.questions, out.events)
                    self.assertEqual(out.writes, call.writes, out.events)
                    self.assertEqual(out.end, call.end, out.events)

    def test_e6_third_question_comes_right_after_the_update(self) -> None:
        call = E6.runs[0]
        out = loop_reference.run(E6, call, set())
        events = out.events
        self.assertLess(events.index("perform @2"), events.index("ask @3"))
        self.assertLess(events.index("ask @3"), events.index("perform @3"))

    def test_e3_the_report_is_asked_after_its_name_is_read(self) -> None:
        """Decision 39: the report's name is read at line 8, after the deletes, and nothing is read ahead. The
        deletes are still asked before the first delete."""
        events = loop_reference.run(E3, E3.runs[0], set()).events
        self.assertLess(events.index("ask @2[2]"), events.index("perform @2[1]"))
        self.assertLess(events.index("perform @2[2]"), events.index("perform @3"))
        self.assertLess(events.index("perform @3"), events.index("ask @4"))

    def test_e1_performs_in_program_order(self) -> None:
        """Decision 39: the header, then the style, then the report; nothing is performed ahead of the tool."""
        events = loop_reference.run(E1, E1.runs[0], set()).events
        self.assertEqual([e for e in events if e.startswith("perform")], ["perform @0", "perform @1", "perform @3"])


if __name__ == "__main__":
    unittest.main()
