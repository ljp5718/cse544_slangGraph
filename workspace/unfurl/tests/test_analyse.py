"""`specialize.analyse`: the analysis output `S` of the loop (docs/loop.md §2, implementation-plan.md §2 and §6).

Run with:
    PYTHONPATH=workspace python -m unittest discover -s workspace/unfurl/tests -t workspace -p "test_analyse.py" -v

Two halves.
- The seven examples of docs/loop-examples.md, analysed from the real tool code in
  `unfurl.examples.loop_tools`: the start tables of the fixtures, and every run of the fixtures
  through the reference loop (`loop_reference`), with `records.validate` checked at every step.
- Small tools written below, one rule of the analysis each: `where` (via, item, part), conditions
  and `when`, the join rules, exits, failures and `try`, `match`, unknown calls and gaps, the context
  of writes, and `RUN`.

The small tools are only analysed, never run.
"""

from __future__ import annotations

import inspect
import json
import os
import pathlib
import random
import shutil
import subprocess
import sys
import unittest
from collections.abc import Mapping

from unfurl import records
from unfurl.examples import loop_tools
from unfurl.records import (
    EVERY,
    RUN,
    Access,
    Cond,
    Is,
    Result,
    Where,
    hops,
    validate,
    waits,
)
from unfurl.specialize import analyse

from .loop_fixtures import E1, E2, E3, E4, E5, E6, E7
from .loop_real import RealExample
from .loop_reference import run

#: (fixture, tool, arguments, the fixture's `def` line)
EXAMPLES = {
    "e1": (E1, loop_tools.export_report, {"name": "q3"}, 2),
    "e2": (E2, loop_tools.summarize, {}, 2),
    "e3": (E3, loop_tools.cleanup, {"job_path": "/home/alice/jobs/tonight.txt"}, 4),
    "e4": (E4, loop_tools.count_lines, {"path": "/home/alice/notes.txt"}, 3),
    "e5": (E5, loop_tools.deploy, {"env_name": "staging"}, 3),
    "e6": (E6, loop_tools.reserve, {"item": "sku-7"}, 4),
    "e7": (E7, loop_tools.run_hook, {}, 3),
}


def real(name: str) -> RealExample:
    fixture, tool, args, def_line = EXAMPLES[name]
    example = RealExample(fixture, tool, args, def_line)
    analyse_inner = example.analyse

    def checked(known: Mapping) -> records.Analysis:
        S = analyse_inner(known)
        problems = validate(S, known)
        assert problems == [], f"{name}: {problems}"
        return S

    example.analyse = checked  # type: ignore[method-assign]
    return example


class TestExamples(unittest.TestCase):
    def test_start_tables(self) -> None:
        for name, (fixture, *_rest) in EXAMPLES.items():
            with self.subTest(example=name):
                example = real(name)
                S = example.analyse({})
                found = example.named(S)
                for item_name, (expected_waits, expected_hops) in fixture.start.items():
                    if item_name not in found:
                        continue  # the fixture names an item the real analysis does not have (a decided exit)
                    item = found[item_name]
                    got = frozenset(example.name_of(w) for w in waits(item, S))
                    self.assertEqual(got, expected_waits, f"{item_name}: waits")
                    if expected_hops is not None:
                        self.assertEqual(hops(item, S, {}), expected_hops, f"{item_name}: hops")

    def test_every_item_the_fixtures_name_is_there_at_the_start(self) -> None:
        for name, (fixture, *_rest) in EXAMPLES.items():
            with self.subTest(example=name):
                example = real(name)
                found = example.named(example.analyse({}))
                for item_name in fixture.start:
                    self.assertIn(item_name, found)

    def test_runs(self) -> None:
        for name, (fixture, *_rest) in EXAMPLES.items():
            permits: set = set()
            for call in fixture.runs:
                with self.subTest(example=name, run=call.title):
                    if call.new_session:
                        permits = set()
                    example = real(name)
                    transcript = run(example, call, permits)
                    self.assertEqual(transcript.questions, call.questions)
                    self.assertEqual(transcript.writes, call.writes)
                    self.assertEqual(transcript.end, call.end)

# ====================================================================================== small tools
# Each tool is only analysed. The paths are made up and never touched.


def line_of(fn: object, text: str, nth: int = 1) -> int:
    """The line (in its file) of the `nth` source line of `fn` that contains `text`."""
    lines, start = inspect.getsourcelines(fn)  # type: ignore[arg-type]
    hits = [start + i for i, line in enumerate(lines) if text in line]
    return hits[nth - 1]


def accesses_of(S: records.Analysis, action: str | None = None) -> list[Access]:
    return [a for a in S.accesses if action is None or a.action == action]


def by_resource(S: records.Analysis, resource: str) -> Access:
    found = [a for a in S.accesses if a.resource.has_value and a.resource.value == resource]
    assert len(found) == 1, (resource, [str(a) for a in S.accesses])
    return found[0]


def first_cond(S: records.Analysis) -> Cond:
    assert S.conditions, [str(i) for i in S.items]
    return S.conditions[0]


def is_(cond: Cond, value: bool | int) -> frozenset:
    return frozenset({Is(cond.where, value)})


def _helper_remove(path):
    os.remove(path)


def _helper_outer(path):
    _helper_remove(path)


def tool_via(path):
    _helper_remove(path)
    _helper_outer("/srv/second")


class TestWhere(unittest.TestCase):
    def test_site_of_a_call(self) -> None:
        S = analyse(tool_via, {"path": "/srv/first"}, {})
        access = by_resource(S, "/srv/first")
        self.assertEqual(access.where.site.file, __file__.replace(".pyc", ".py"))
        helper_line = line_of(_helper_remove, "os.remove(path)")
        self.assertEqual(
            (access.where.site.line, access.where.site.col, access.where.site.end_line, access.where.site.end_col),
            (helper_line, 4, helper_line, len("    os.remove(path)")),
        )

    def test_via_names_the_calls_that_entered_helpers_outermost_first(self) -> None:
        S = analyse(tool_via, {"path": "/srv/first"}, {})
        direct = by_resource(S, "/srv/first")
        nested = by_resource(S, "/srv/second")
        self.assertEqual([s.line for s in direct.where.via], [line_of(tool_via, "_helper_remove(path)")])
        self.assertEqual(
            [s.line for s in nested.where.via],
            [line_of(tool_via, '_helper_outer("/srv/second")'), line_of(_helper_outer, "_helper_remove(path)")],
        )
        # The same site, reached through two calls, is two items.
        self.assertEqual(direct.where.site, nested.where.site)
        self.assertNotEqual(direct.where, nested.where)

    def test_no_via_in_the_tool_itself(self) -> None:
        def_line = line_of(tool_unrolled, "os.remove")
        S = analyse(tool_unrolled, {}, {})
        self.assertTrue(all(a.where.via == () and a.where.site.line == def_line for a in S.accesses))


def tool_unrolled():
    for name in ["a", "b", "c"]:
        os.remove("/srv/" + name)


def tool_over_unknown(path):
    for name in os.listdir(path):
        os.remove(os.path.join(path, name))


def tool_nested_loops():
    for i in [1, 2]:
        for j in ["x", "y", "z"]:
            os.remove(f"/srv/{i}{j}")


def tool_while():
    i = 0
    while i < 2:
        os.remove(f"/srv/w{i}")
        i += 1


def tool_while_unknown():
    while os.path.exists("/srv/flag"):
        os.remove("/srv/flag")


def tool_comprehension(path):
    return [os.remove(n) for n in ["/srv/p", "/srv/q"]], [os.remove(n) for n in os.listdir(path)]


def _helper_loop():
    for name in ["u", "v"]:
        os.remove("/srv/h" + name)


def tool_helper_in_loop():
    for i in [1, 2]:
        _helper_loop()


class TestItem(unittest.TestCase):
    def test_unrolled_loop_counts_passes_from_one(self) -> None:
        S = analyse(tool_unrolled, {}, {})
        self.assertEqual([(a.where.item, a.resource.value) for a in S.accesses],
                         [((1,), "/srv/a"), ((2,), "/srv/b"), ((3,), "/srv/c")])

    def test_loop_over_an_unknown_is_one_template_record(self) -> None:
        S = analyse(tool_over_unknown, {"path": "/srv/d"}, {})
        delete = accesses_of(S, "file::delete")
        self.assertEqual(len(delete), 1)
        self.assertEqual(delete[0].where.item, (EVERY,))
        self.assertTrue(delete[0].where.template)
        listing = accesses_of(S, "file::list")[0]
        self.assertEqual(listing.where.item, ())  # the iterable is evaluated outside the loop
        self.assertEqual(delete[0].resource.reads, frozenset({listing.where}))
        self.assertFalse(delete[0].resource.has_value)

    def test_the_template_covers_each_pass(self) -> None:
        S = analyse(tool_over_unknown, {"path": "/srv/d"}, {})
        template = accesses_of(S, "file::delete")[0].where
        one_pass = Where(template.site, template.via, (3,), template.part)
        self.assertTrue(template.covers(one_pass))
        self.assertIs(S.matching(one_pass), accesses_of(S, "file::delete")[0])

    def test_unknown_loop_becomes_passes_once_the_listing_is_known(self) -> None:
        S = analyse(tool_over_unknown, {"path": "/srv/d"}, {})
        listing = accesses_of(S, "file::list")[0]
        S2 = analyse(tool_over_unknown, {"path": "/srv/d"}, {listing.where: Result(["a", "b"])})
        self.assertEqual(
            [(a.where.item, a.resource.value) for a in accesses_of(S2, "file::delete")],
            [((1,), "/srv/d/a"), ((2,), "/srv/d/b")],
        )
        self.assertEqual(validate(S2, {listing.where: Result(["a", "b"])}), [])

    def test_nested_loops_have_one_entry_each_outermost_first(self) -> None:
        S = analyse(tool_nested_loops, {}, {})
        self.assertEqual(
            [a.where.item for a in S.accesses],
            [(1, 1), (1, 2), (1, 3), (2, 1), (2, 2), (2, 3)],
        )

    def test_while_passes_and_their_tests(self) -> None:
        S = analyse(tool_while, {}, {})
        self.assertEqual([(a.where.item, a.resource.value) for a in S.accesses], [((1,), "/srv/w0"), ((2,), "/srv/w1")])
        # The tests were decided; each pass's access requires its own test, the last test (false) is not needed.
        tests = S.conditions
        self.assertEqual([c.where.item for c in tests], [(1,), (2,)])
        for access, cond in zip(S.accesses, tests):
            self.assertEqual(access.when, is_(cond, True))

    def test_while_over_an_unknown_test_is_one_template_pass(self) -> None:
        S = analyse(tool_while_unknown, {}, {})
        cond = first_cond(S)
        self.assertFalse(cond.test.has_value)
        delete = accesses_of(S, "file::delete")[0]
        self.assertEqual(delete.where.item, (EVERY,))
        self.assertEqual(delete.when, is_(cond, True))
        self.assertEqual(cond.test.reads, frozenset({accesses_of(S, "file::stat")[0].where}))

    def test_comprehension_clauses_count_as_loops(self) -> None:
        S = analyse(tool_comprehension, {"path": "/srv/d"}, {})
        deletes = accesses_of(S, "file::delete")
        self.assertEqual([(a.where.item, a.resource.value if a.resource.has_value else None) for a in deletes],
                         [((1,), "/srv/p"), ((2,), "/srv/q"), ((EVERY,), None)])
        self.assertEqual(len({a.where for a in S.accesses}), len(S.accesses))

    def test_loops_in_helpers_count(self) -> None:
        S = analyse(tool_helper_in_loop, {}, {})
        self.assertEqual(
            [(a.where.item, len(a.where.via)) for a in S.accesses],
            [((1, 1), 1), ((1, 2), 1), ((2, 1), 1), ((2, 2), 1)],
        )
        self.assertEqual(len({a.where for a in S.accesses}), 4)


def tool_copy(src, dst):
    shutil.copy(src, dst)


def tool_two_calls():
    shutil.copy("/srv/s1", "/srv/d1")
    os.remove("/srv/r")


class TestPart(unittest.TestCase):
    def test_part_is_the_index_among_the_accesses_of_one_call(self) -> None:
        S = analyse(tool_copy, {"src": "/srv/src", "dst": "/srv/dst"}, {})
        self.assertEqual([(a.action, a.resource.value, a.where.part) for a in S.accesses],
                         [("file::read", "/srv/src", 0), ("file::write", "/srv/dst", 1)])
        self.assertEqual(S.accesses[0].where.site, S.accesses[1].where.site)

    def test_the_next_call_starts_again_at_part_zero(self) -> None:
        S = analyse(tool_two_calls, {}, {})
        self.assertEqual([a.where.part for a in S.accesses], [0, 1, 0])
        self.assertEqual(S.accesses[2].action, "file::delete")

    def test_an_internal_device_does_not_take_a_part(self) -> None:
        S = analyse(tool_dev_null, {}, {})
        self.assertEqual([(a.resource.value, a.where.part) for a in S.accesses], [("/srv/after", 0)])


def tool_dev_null():
    open("/dev/null", "w")
    os.remove("/srv/after")


def tool_decided(mode):
    if mode == "x":
        os.remove("/srv/x")
    os.remove("/srv/always")


def tool_decided_nothing_in_the_branch(mode):
    if mode == "x":
        pass
    os.remove("/srv/always")


def tool_undecided():
    if os.environ["M"] == "x":
        os.remove("/srv/then")
    else:
        os.remove("/srv/else")
    os.remove("/srv/after")


def tool_elif():
    if os.environ["M"] == "x":
        os.remove("/srv/one")
    elif os.environ["N"] == "y":
        os.remove("/srv/two")
    else:
        os.remove("/srv/three")


def tool_ifexp(flag):
    return os.remove("/srv/a") if flag else os.remove("/srv/b")


def tool_ifexp_unknown():
    return os.remove("/srv/a") if os.environ["F"] else os.remove("/srv/b")


def tool_boolop():
    return os.environ["A"] == "1" and os.path.exists("/srv/flag")


def tool_filter(path):
    return [os.remove(os.path.join(path, n)) for n in os.listdir(path) if n != "keep"]


def tool_assert():
    assert os.environ["OK"] == "1"
    os.remove("/srv/after")


class TestConditions(unittest.TestCase):
    def test_decided_true_walks_only_the_branch_and_keeps_the_condition_it_requires(self) -> None:
        S = analyse(tool_decided, {"mode": "x"}, {})
        cond = first_cond(S)
        self.assertTrue(cond.test.has_value)
        self.assertIs(cond.test.value, True)
        self.assertEqual(cond.test.text, "mode == 'x'")
        self.assertEqual(by_resource(S, "/srv/x").when, is_(cond, True))
        self.assertEqual(by_resource(S, "/srv/always").when, frozenset())  # the join restores the earlier `when`

    def test_decided_false_walks_nothing_and_leaves_no_condition(self) -> None:
        S = analyse(tool_decided, {"mode": "y"}, {})
        self.assertEqual([a.resource.value for a in S.accesses], ["/srv/always"])
        self.assertEqual(S.conditions, ())

    def test_a_decided_condition_that_nothing_requires_is_dropped(self) -> None:
        S = analyse(tool_decided_nothing_in_the_branch, {"mode": "x"}, {})
        self.assertEqual(S.conditions, ())

    def test_undecided_condition_waits_for_its_reads(self) -> None:
        S = analyse(tool_undecided, {}, {})
        cond = first_cond(S)
        env = accesses_of(S, "env::read")[0]
        self.assertFalse(cond.test.has_value)
        self.assertEqual(cond.test.reads, frozenset({env.where}))
        self.assertEqual(waits(cond, S), frozenset({env.where}))
        self.assertEqual(hops(cond, S, {}), 1)

    def test_condition_comes_before_the_items_of_its_branches(self) -> None:
        S = analyse(tool_undecided, {}, {})
        cond = first_cond(S)
        for name in ("/srv/then", "/srv/else"):
            self.assertLess(S.position(cond.where), S.position(by_resource(S, name).where))

    def test_each_branch_requires_its_side_of_the_condition(self) -> None:
        S = analyse(tool_undecided, {}, {})
        cond = first_cond(S)
        self.assertEqual(by_resource(S, "/srv/then").when, is_(cond, True))
        self.assertEqual(by_resource(S, "/srv/else").when, is_(cond, False))
        self.assertEqual(by_resource(S, "/srv/after").when, frozenset())

    def test_the_then_branch_comes_first(self) -> None:
        S = analyse(tool_undecided, {}, {})
        order = [a.resource.value for a in S.accesses if a.action == "file::delete"]
        self.assertEqual(order, ["/srv/then", "/srv/else", "/srv/after"])

    def test_the_result_decides_the_condition(self) -> None:
        S = analyse(tool_undecided, {}, {})
        env = accesses_of(S, "env::read")[0]
        S2 = analyse(tool_undecided, {}, {env.where: Result("x")})
        cond = first_cond(S2)
        self.assertIs(cond.test.value, True)
        self.assertEqual(cond.test.reads, frozenset({env.where}))
        self.assertEqual([a.resource.value for a in accesses_of(S2, "file::delete")], ["/srv/then", "/srv/after"])
        self.assertEqual(validate(S2, {env.where: Result("x")}), [])
        S3 = analyse(tool_undecided, {}, {env.where: Result("z")})
        self.assertEqual([a.resource.value for a in accesses_of(S3, "file::delete")], ["/srv/else", "/srv/after"])
        self.assertEqual(by_resource(S3, "/srv/else").when, is_(first_cond(S3), False))

    def test_elif_chain_names_every_condition_it_sits_under(self) -> None:
        S = analyse(tool_elif, {}, {})
        c1, c2 = S.conditions
        self.assertEqual(by_resource(S, "/srv/one").when, is_(c1, True))
        self.assertEqual(by_resource(S, "/srv/two").when, is_(c1, False) | is_(c2, True))
        self.assertEqual(by_resource(S, "/srv/three").when, is_(c1, False) | is_(c2, False))
        self.assertLess(S.position(c1.where), S.position(c2.where))

    def test_conditional_expression(self) -> None:
        S = analyse(tool_ifexp, {"flag": True}, {})
        self.assertEqual([a.resource.value for a in S.accesses], ["/srv/a"])
        self.assertEqual(S.accesses[0].when, is_(first_cond(S), True))
        S = analyse(tool_ifexp_unknown, {}, {})
        cond = S.conditions[0]
        self.assertEqual(by_resource(S, "/srv/a").when, is_(cond, True))
        self.assertEqual(by_resource(S, "/srv/b").when, is_(cond, False))

    def test_right_operand_of_and_requires_the_left_to_be_true(self) -> None:
        S = analyse(tool_boolop, {}, {})
        stat = accesses_of(S, "file::stat")[0]
        cond = [c for c in S.conditions if c.where.site.end_col < 60][0]
        self.assertEqual(cond.test.text, "os.environ['A'] == '1'")
        self.assertEqual(stat.when, is_(cond, True))

    def test_comprehension_filter_is_a_condition_per_pass(self) -> None:
        S = analyse(tool_filter, {"path": "/srv/d"}, {})
        delete = accesses_of(S, "file::delete")[0]
        self.assertEqual(delete.where.item, (EVERY,))
        (cond,) = S.conditions
        self.assertEqual(cond.where.item, (EVERY,))
        self.assertFalse(cond.test.has_value)
        self.assertEqual(delete.when, is_(cond, True))
        listing = accesses_of(S, "file::list")[0]
        known = {listing.where: Result(["a", "keep", "b"])}
        S2 = analyse(tool_filter, {"path": "/srv/d"}, known)
        self.assertEqual([(a.where.item, a.resource.value) for a in accesses_of(S2, "file::delete")],
                         [((1,), "/srv/d/a"), ((3,), "/srv/d/b")])
        for access in accesses_of(S2, "file::delete"):
            filter_ = S2.item(next(iter(access.when)).cond)
            self.assertIs(filter_.test.value, True)
            self.assertEqual(filter_.where.item, access.where.item)
        self.assertEqual(validate(S2, known), [])

    def test_assert_is_a_condition_and_its_failure_an_exit(self) -> None:
        S = analyse(tool_assert, {}, {})
        cond = first_cond(S)
        (exit_,) = S.exits
        self.assertEqual(exit_.when, is_(cond, False))
        self.assertEqual(exit_.where.site.line, line_of(tool_assert, "assert os"))
        # A tool-level exit: the code after it does not carry the negation.
        self.assertEqual(by_resource(S, "/srv/after").when, frozenset())


def tool_join_exit():
    if os.environ["A"] == "1":
        return "early"
    os.remove("/srv/after-exit")
    return "late"


def _helper_return():
    if os.environ["A"] == "1":
        return 1
    os.remove("/srv/in-helper")
    return 2


def tool_join_helper_return():
    _helper_return()
    os.remove("/srv/after-call")


def tool_join_break():
    for name in ["a", "b"]:
        if os.environ["STOP"] == "1":
            break
        os.remove("/srv/" + name)
    os.remove("/srv/after-loop")


def tool_join_continue():
    for name in ["a", "b"]:
        if os.environ["SKIP"] == "1":
            continue
        os.remove("/srv/" + name)


def tool_join_both():
    if os.environ["A"] == "1":
        os.remove("/srv/one")
    else:
        os.remove("/srv/two")
    os.remove("/srv/after-both")


class TestJoins(unittest.TestCase):
    def test_both_branches_continue_the_code_after_has_the_earlier_when(self) -> None:
        S = analyse(tool_join_both, {}, {})
        self.assertEqual(by_resource(S, "/srv/after-both").when, frozenset())

    def test_tool_level_exit_the_exit_carries_the_condition_not_the_code_after(self) -> None:
        S = analyse(tool_join_exit, {}, {})
        cond = first_cond(S)
        early, late = S.exits
        self.assertEqual(early.when, is_(cond, True))
        self.assertEqual(late.when, frozenset())
        self.assertEqual(by_resource(S, "/srv/after-exit").when, frozenset())  # no negation added
        self.assertEqual([x.where.site.line for x in S.exits],
                         [line_of(tool_join_exit, 'return "early"'), line_of(tool_join_exit, 'return "late"')])

    def test_exits_are_in_program_order_with_the_items_between_them(self) -> None:
        S = analyse(tool_join_exit, {}, {})
        kinds = [type(i).__name__ for i in S.items]
        self.assertEqual(kinds, ["Access", "Cond", "Exit", "Access", "Exit"])

    def test_helper_return_the_code_after_the_join_carries_the_negation(self) -> None:
        S = analyse(tool_join_helper_return, {}, {})
        cond = first_cond(S)
        inside = by_resource(S, "/srv/in-helper")
        self.assertEqual(inside.when, is_(cond, False))
        self.assertEqual(len(inside.where.via), 1)
        # A return in a helper is not an exit of the tool.
        self.assertEqual(S.exits, ())
        # The helper has returned: the tool's next line is not under the helper's condition.
        self.assertEqual(by_resource(S, "/srv/after-call").when, frozenset())

    def test_break_the_rest_of_the_pass_and_the_next_passes_carry_the_negation(self) -> None:
        S = analyse(tool_join_break, {}, {})
        c1, c2 = S.conditions
        self.assertEqual((c1.where.item, c2.where.item), ((1,), (2,)))
        first = by_resource(S, "/srv/a")
        second = by_resource(S, "/srv/b")
        self.assertEqual(first.when, is_(c1, False))
        self.assertEqual(second.when, is_(c1, False) | is_(c2, False))
        # The second pass is reached only if the first did not break.
        env2 = [a for a in accesses_of(S, "env::read") if a.where.item == (2,)][0]
        self.assertEqual(env2.when, is_(c1, False))
        # After the loop: reached by every path, so by none in particular.
        self.assertEqual(by_resource(S, "/srv/after-loop").when, frozenset())

    def test_continue_does_not_leak_into_the_next_pass(self) -> None:
        S = analyse(tool_join_continue, {}, {})
        c1, c2 = S.conditions
        self.assertEqual(by_resource(S, "/srv/a").when, is_(c1, False))
        env2 = [a for a in accesses_of(S, "env::read") if a.where.item == (2,)][0]
        self.assertEqual(env2.when, frozenset())  # the pass is reached either way
        self.assertEqual(by_resource(S, "/srv/b").when, is_(c2, False))


def tool_finally():
    try:
        os.remove("/srv/in-try")
        return "x"
    finally:
        os.remove("/srv/in-finally")


def tool_finally_raise():
    try:
        os.remove("/srv/in-try")
        raise ValueError("boom")
    finally:
        os.remove("/srv/in-finally")


def tool_return_in_if():
    if os.environ["A"] == "1":
        return "early"
    return "late"


def tool_raise_in_helper():
    _helper_raise()
    os.remove("/srv/after")


def _helper_raise():
    if os.environ["A"] == "1":
        raise RuntimeError("no")


def tool_raise_caught():
    try:
        raise_it()
    except ValueError:
        os.remove("/srv/handled")


def raise_it():
    raise ValueError("x")


def tool_sys_exit():
    if os.environ["A"] == "1":
        sys.exit(1)
    os.remove("/srv/after")


def tool_no_return():
    os.remove("/srv/a")


class TestExits(unittest.TestCase):
    def test_every_return_of_the_tool_is_an_exit_including_the_last(self) -> None:
        S = analyse(tool_return_in_if, {}, {})
        self.assertEqual(len(S.exits), 2)
        self.assertEqual([x.where.site.line for x in S.exits],
                         [line_of(tool_return_in_if, 'return "early"'), line_of(tool_return_in_if, 'return "late"')])
        self.assertEqual(S.exits[0].when, is_(first_cond(S), True))
        self.assertEqual(S.exits[1].when, frozenset())

    def test_exit_inside_try_finally_is_placed_after_the_finally_items(self) -> None:
        S = analyse(tool_finally, {}, {})
        self.assertEqual([type(i).__name__ for i in S.items], ["Access", "Access", "Exit"])
        self.assertEqual([a.resource.value for a in S.accesses], ["/srv/in-try", "/srv/in-finally"])
        self.assertEqual(S.exits[0].where.site.line, line_of(tool_finally, 'return "x"'))
        # The `finally` access is not pruned by an exit that comes before it.
        self.assertFalse(records.pruned(S.accesses[1], S))

    def test_raise_inside_try_finally_is_also_placed_after_the_finally_items(self) -> None:
        S = analyse(tool_finally_raise, {}, {})
        self.assertEqual([type(i).__name__ for i in S.items], ["Access", "Access", "Exit"])
        self.assertEqual(S.exits[0].where.site.line, line_of(tool_finally_raise, "raise ValueError"))

    def test_uncaught_raise_in_a_helper_is_an_exit_with_via(self) -> None:
        S = analyse(tool_raise_in_helper, {}, {})
        cond = first_cond(S)
        helper_exit = [x for x in S.exits if x.where.via][0]
        self.assertEqual(helper_exit.where.site.line, line_of(_helper_raise, "raise RuntimeError"))
        self.assertEqual([s.line for s in helper_exit.where.via], [line_of(tool_raise_in_helper, "_helper_raise()")])
        self.assertEqual(helper_exit.when, is_(cond, True))
        # A tool-level exit join: the code after the call does not carry the negation.
        self.assertEqual(by_resource(S, "/srv/after").when, frozenset())

    def test_raise_inside_a_try_with_handlers_is_not_an_exit(self) -> None:
        S = analyse(tool_raise_caught, {}, {})
        self.assertEqual(S.exits, ())
        cond = first_cond(S)
        self.assertFalse(cond.test.has_value)  # an explicit raise: whether this handler takes it is not decided
        self.assertEqual(by_resource(S, "/srv/handled").when, is_(cond, True))

    def test_sys_exit_is_an_exit(self) -> None:
        S = analyse(tool_sys_exit, {}, {})
        (exit_,) = S.exits
        self.assertEqual(exit_.when, is_(first_cond(S), True))
        self.assertEqual(exit_.where.site.line, line_of(tool_sys_exit, "sys.exit(1)"))
        self.assertEqual(by_resource(S, "/srv/after").when, frozenset())

    def test_falling_off_the_end_adds_no_exit(self) -> None:
        S = analyse(tool_no_return, {}, {})
        self.assertEqual(S.exits, ())


def tool_try_failure(path):
    try:
        os.remove(path)
        os.remove("/srv/not-reached")
    except FileNotFoundError:
        os.remove("/srv/recovery")
    os.remove("/srv/after")


def tool_try_two_handlers(path):
    try:
        os.remove(path)
    except PermissionError:
        os.remove("/srv/denied")
    except OSError:
        os.remove("/srv/other")


def tool_try_unknown_class(path):
    try:
        os.remove(path)
    except unknown_error_class:
        os.remove("/srv/maybe")


def tool_try_else(path):
    try:
        os.remove(path)
    except OSError:
        os.remove("/srv/handler")
    else:
        os.remove("/srv/else")


def tool_failure_outside_try(path):
    os.remove(path)
    os.remove("/srv/after")


def tool_failure_in_inner_try(path):
    try:
        try:
            os.remove(path)
        except PermissionError:
            os.remove("/srv/inner")
        os.remove("/srv/between")
    except FileNotFoundError:
        os.remove("/srv/outer")


class TestFailure(unittest.TestCase):
    def setUp(self) -> None:
        self.args = {"path": "/srv/victim"}
        self.first = analyse(tool_try_failure, self.args, {}).accesses[0].where

    def test_before_anything_is_known_the_handler_waits_on_the_body(self) -> None:
        S = analyse(tool_try_failure, self.args, {})
        cond = first_cond(S)
        self.assertFalse(cond.test.has_value)
        self.assertEqual(cond.test.reads, frozenset({self.first, S.accesses[1].where}))
        self.assertEqual(by_resource(S, "/srv/recovery").when, is_(cond, True))
        self.assertEqual(by_resource(S, "/srv/not-reached").when, frozenset())  # the body gets nothing

    def test_a_failure_the_handler_takes_is_decided_true_and_the_rest_of_the_body_is_not_walked(self) -> None:
        known = {self.first: Result(None, FileNotFoundError(2, "No such file"))}
        S = analyse(tool_try_failure, self.args, known)
        self.assertEqual(validate(S, known), [])
        self.assertEqual([a.resource.value for a in S.accesses],
                         ["/srv/victim", "/srv/recovery", "/srv/after"])
        cond = first_cond(S)
        self.assertIs(cond.test.value, True)
        self.assertEqual(cond.test.reads, frozenset({self.first}))
        self.assertEqual(by_resource(S, "/srv/recovery").when, is_(cond, True))
        # The handler ended normally and the body did not: the code after has the handler's when.
        self.assertEqual(by_resource(S, "/srv/after").when, is_(cond, True))
        self.assertEqual(S.exits, ())  # caught: the call does not end

    def test_every_access_performed_without_failure_decides_the_handlers_false(self) -> None:
        S = analyse(tool_try_failure, self.args, {})
        known = {a.where: Result(None) for a in S.accesses[:2]}
        S2 = analyse(tool_try_failure, self.args, known)
        self.assertEqual(S2.conditions, ())
        self.assertEqual([a.resource.value for a in S2.accesses], ["/srv/victim", "/srv/not-reached", "/srv/after"])
        self.assertEqual(validate(S2, known), [])

    def test_one_access_not_yet_performed_leaves_the_handler_undecided(self) -> None:
        known = {self.first: Result(None)}
        S = analyse(tool_try_failure, self.args, known)
        self.assertFalse(first_cond(S).test.has_value)

    def test_a_failure_no_handler_takes_ends_the_call_with_an_exit(self) -> None:
        known = {self.first: Result(None, PermissionError(13, "denied"))}
        S = analyse(tool_try_failure, self.args, known)
        self.assertEqual([a.resource.value for a in S.accesses], ["/srv/victim"])
        (exit_,) = S.exits
        self.assertEqual(exit_.when, frozenset())
        self.assertEqual(exit_.where.site, self.first.site)
        self.assertNotEqual(exit_.where, self.first)  # an exit is not the access
        self.assertEqual(S.conditions, ())
        self.assertEqual(validate(S, known), [])
        self.assertTrue(records.taken(exit_, S))

    def test_first_matching_handler_takes_it_and_the_others_are_not_walked(self) -> None:
        S = analyse(tool_try_two_handlers, self.args, {})
        first = S.accesses[0].where
        known = {first: Result(None, PermissionError(13, "denied"))}
        S = analyse(tool_try_two_handlers, self.args, known)
        self.assertEqual([a.resource.value for a in S.accesses], ["/srv/victim", "/srv/denied"])
        known = {first: Result(None, FileNotFoundError(2, "gone"))}
        S = analyse(tool_try_two_handlers, self.args, known)
        self.assertEqual([a.resource.value for a in S.accesses], ["/srv/victim", "/srv/other"])
        self.assertEqual(by_resource(S, "/srv/other").when, is_(first_cond(S), True))

    def test_a_handler_class_that_is_not_known_is_undecided(self) -> None:
        S = analyse(tool_try_unknown_class, self.args, {})
        first = S.accesses[0].where
        known = {first: Result(None, OSError(5, "io"))}
        S = analyse(tool_try_unknown_class, self.args, known)
        cond = first_cond(S)
        self.assertFalse(cond.test.has_value)
        self.assertEqual(cond.test.reads, frozenset({first}))
        self.assertEqual(S.exits, ())
        self.assertEqual(by_resource(S, "/srv/maybe").when, is_(cond, True))

    def test_else_block_runs_only_when_no_handler_took_the_error(self) -> None:
        S = analyse(tool_try_else, self.args, {})
        cond = first_cond(S)
        self.assertEqual(by_resource(S, "/srv/handler").when, is_(cond, True))
        self.assertEqual(by_resource(S, "/srv/else").when, is_(cond, False))

    def test_failure_outside_a_try_ends_the_call(self) -> None:
        S = analyse(tool_failure_outside_try, self.args, {})
        first = S.accesses[0].where
        known = {first: Result(None, FileNotFoundError(2, "gone"))}
        S = analyse(tool_failure_outside_try, self.args, known)
        self.assertEqual([a.resource.value for a in S.accesses], ["/srv/victim"])
        self.assertEqual(len(S.exits), 1)
        self.assertTrue(records.taken(S.exits[0], S))
        self.assertEqual(validate(S, known), [])

    def test_a_failure_the_inner_try_does_not_take_goes_to_the_outer_handler(self) -> None:
        S = analyse(tool_failure_in_inner_try, self.args, {})
        first = S.accesses[0].where
        known = {first: Result(None, FileNotFoundError(2, "gone"))}
        S = analyse(tool_failure_in_inner_try, self.args, known)
        self.assertEqual([a.resource.value for a in S.accesses], ["/srv/victim", "/srv/outer"])
        self.assertEqual(S.exits, ())
        self.assertEqual(validate(S, known), [])

    def test_a_pinned_failure_in_a_loop_stops_the_later_passes(self) -> None:
        S = analyse(tool_unrolled, {}, {})
        known = {S.accesses[1].where: Result(None, FileNotFoundError(2, "gone"))}
        S = analyse(tool_unrolled, {}, known)
        self.assertEqual([a.where.item for a in S.accesses], [(1,), (2,)])
        self.assertEqual(len(S.exits), 1)
        self.assertEqual(S.exits[0].where.item, (2,))


def tool_match(kind):
    match kind:
        case "a":
            os.remove("/srv/a")
        case "b" | "c":
            os.remove("/srv/bc")
        case _:
            os.remove("/srv/other")
    os.remove("/srv/after")


def tool_match_undecided():
    match os.environ["K"]:
        case "a":
            os.remove("/srv/a")
        case "b":
            os.remove("/srv/b")
        case other:
            os.remove("/srv/" + other)
    os.remove("/srv/after")


def tool_match_no_default():
    match os.environ["K"]:
        case "a":
            os.remove("/srv/a")
        case "b":
            os.remove("/srv/b")


def tool_match_guard(kind, flag):
    match kind:
        case "a" if flag:
            os.remove("/srv/guarded")
        case "a":
            os.remove("/srv/unguarded")
        case _:
            os.remove("/srv/other")


def tool_match_sequence(kind):
    match kind:
        case [1, 2]:
            os.remove("/srv/seq")
        case _:
            os.remove("/srv/other")


class TestMatch(unittest.TestCase):
    def test_decided_match_walks_one_case_with_its_number(self) -> None:
        for kind, number, resource in (("a", 0, "/srv/a"), ("c", 1, "/srv/bc"), ("z", 2, "/srv/other")):
            with self.subTest(kind=kind):
                S = analyse(tool_match, {"kind": kind}, {})
                cond = first_cond(S)
                self.assertEqual(cond.test.value, number)
                self.assertEqual(cond.test.text, "kind")
                self.assertEqual(cond.where.site.line, line_of(tool_match, "match kind"))
                self.assertEqual(cond.where.site.col, len("    match "))
                self.assertEqual([a.resource.value for a in S.accesses], [resource, "/srv/after"])
                self.assertEqual(S.accesses[0].when, is_(cond, number))
                self.assertEqual(S.accesses[1].when, frozenset())

    def test_no_case_matches(self) -> None:
        S = analyse(tool_match_no_default, {}, {})
        # The subject is an environment variable, so the match is undecided; a result that fits no case decides it.
        env = accesses_of(S, "env::read")[0]
        S2 = analyse(tool_match_no_default, {}, {env.where: Result("q")})
        self.assertEqual(accesses_of(S2, "file::delete"), [])

    def test_undecided_match_walks_every_case_each_under_its_number(self) -> None:
        S = analyse(tool_match_undecided, {}, {})
        cond = first_cond(S)
        env = accesses_of(S, "env::read")[0]
        self.assertFalse(cond.test.has_value)
        self.assertEqual(cond.test.reads, frozenset({env.where}))
        self.assertEqual(by_resource(S, "/srv/a").when, is_(cond, 0))
        self.assertEqual(by_resource(S, "/srv/b").when, is_(cond, 1))
        other = [a for a in S.accesses if a.action == "file::delete" and a.when == is_(cond, 2)]
        self.assertEqual(len(other), 1)
        self.assertFalse(other[0].resource.has_value)  # the capture holds the unknown subject
        self.assertEqual(other[0].resource.reads, frozenset({env.where}))
        self.assertEqual(by_resource(S, "/srv/after").when, frozenset())
        self.assertLess(S.position(cond.where), S.position(by_resource(S, "/srv/a").where))

    def test_a_result_decides_the_match_and_the_capture_gets_its_value(self) -> None:
        S = analyse(tool_match_undecided, {}, {})
        env = accesses_of(S, "env::read")[0]
        known = {env.where: Result("zzz")}
        S2 = analyse(tool_match_undecided, {}, known)
        cond = first_cond(S2)
        self.assertEqual(cond.test.value, 2)
        self.assertEqual([a.resource.value for a in accesses_of(S2, "file::delete")], ["/srv/zzz", "/srv/after"])
        self.assertEqual(validate(S2, known), [])
        known = {env.where: Result("b")}
        S3 = analyse(tool_match_undecided, {}, known)
        self.assertEqual(first_cond(S3).test.value, 1)

    def test_a_match_without_a_default_has_a_way_through_for_no_case(self) -> None:
        S = analyse(tool_match_no_default, {}, {})
        cond = first_cond(S)
        self.assertEqual({a.when for a in accesses_of(S, "file::delete")}, {is_(cond, 0), is_(cond, 1)})

    def test_guard_decided_only_if_the_pattern_and_the_guard_are(self) -> None:
        S = analyse(tool_match_guard, {"kind": "a", "flag": True}, {})
        self.assertEqual(first_cond(S).test.value, 0)
        self.assertEqual([a.resource.value for a in S.accesses], ["/srv/guarded"])
        S = analyse(tool_match_guard, {"kind": "a", "flag": False}, {})
        self.assertEqual(first_cond(S).test.value, 1)
        self.assertEqual([a.resource.value for a in S.accesses], ["/srv/unguarded"])

    def test_a_pattern_the_analysis_cannot_decide_leaves_the_match_undecided(self) -> None:
        S = analyse(tool_match_sequence, {"kind": [1, 2]}, {})
        cond = first_cond(S)
        self.assertFalse(cond.test.has_value)
        self.assertEqual({a.when for a in S.accesses}, {is_(cond, 0), is_(cond, 1)})


def tool_unknown_call():
    n = random.triangular(1, 3)
    os.remove(f"/srv/file{n}")
    os.remove("/srv/fixed")


def tool_unknown_call_in_branch():
    if os.environ["A"] == "1":
        random.shuffle([1, 2])


def tool_gap():
    class Local:
        pass

    os.remove("/srv/after")


def tool_gap_in_branch(flag):
    if flag:
        class Local:
            pass


class TestUnknown(unittest.TestCase):
    def test_unknown_call_is_an_access_with_the_function_name_and_its_arguments(self) -> None:
        S = analyse(tool_unknown_call, {}, {})
        call = accesses_of(S, "unknown::call")[0]
        self.assertTrue(call.resource.has_value)
        self.assertIn("triangular", call.resource.value)
        self.assertEqual(call.context.value, "(1, 3)")
        self.assertEqual(call.where.site.line, line_of(tool_unknown_call, "random.triangular"))
        self.assertEqual(call.when, frozenset())

    def test_what_uses_the_result_waits_for_the_unknown_call(self) -> None:
        S = analyse(tool_unknown_call, {}, {})
        call = accesses_of(S, "unknown::call")[0]
        dependent = [a for a in S.accesses if a.action == "file::delete" and not a.resource.has_value][0]
        self.assertEqual(dependent.resource.reads, frozenset({call.where}))
        self.assertEqual(waits(dependent, S), frozenset({call.where}))
        self.assertEqual(hops(dependent, S, {}), 1)
        self.assertEqual(hops(dependent, S, {call.where: Result(2)}), 0)
        independent = by_resource(S, "/srv/fixed")
        self.assertEqual(waits(independent, S), frozenset())

    def test_unknown_call_in_a_branch_requires_the_branch(self) -> None:
        S = analyse(tool_unknown_call_in_branch, {}, {})
        call = accesses_of(S, "unknown::call")[0]
        self.assertEqual(call.when, is_(first_cond(S), True))

    def test_gap_is_unknown_code_with_the_file_and_lines(self) -> None:
        S = analyse(tool_gap, {}, {})
        (code,) = accesses_of(S, "unknown::code")
        first = line_of(tool_gap, "class Local")
        self.assertEqual(code.resource.value, f"{os.path.basename(__file__.replace('.pyc', '.py'))}:{first}-{first + 1}")
        self.assertIn("ClassDef", code.context.value)
        self.assertEqual(code.where.site.line, first)
        self.assertEqual(S.accesses[0], code)  # in program order, before what follows

    def test_gap_in_a_branch_is_under_the_branch(self) -> None:
        S = analyse(tool_gap_in_branch, {"flag": True}, {})
        (code,) = accesses_of(S, "unknown::code")
        self.assertEqual(code.when, is_(first_cond(S), True))

    def test_print_is_ignored(self) -> None:
        S = analyse(tool_print, {}, {})
        self.assertEqual(S.accesses, ())


def tool_print():
    print("hello")


def tool_write_handle(name):
    with open("/srv/out.txt", "w") as out:
        out.write("a=")
        out.write(name)
        out.writelines(["x", "y"])


def tool_write_handle_unknown():
    value = os.environ["V"]
    with open("/srv/out.txt", "w") as out:
        out.write("a=")
        out.write(value)


def tool_write_handle_later_read():
    with open("/srv/out.txt", "w") as out:
        out.write("a=")
        out.write(os.environ["V"])


def tool_write_handle_branch():
    flag = os.environ["V"]
    with open("/srv/out.txt", "w") as out:
        out.write("a")
        if flag == "1":
            out.write("b")


def tool_write_handle_loop(path):
    names = os.listdir(path)
    with open("/srv/out.txt", "a") as out:
        for name in names:
            out.write(name)


def tool_no_write():
    with open("/srv/out.txt", "w") as out:
        pass


def tool_read_write(name):
    with open("/srv/rw.txt", "r+") as handle:
        handle.write(name)


def tool_path_write(name):
    pathlib.Path("/srv/p.txt").write_text(f"hello {name}")
    pathlib.Path("/srv/q.bin").write_bytes(b"\x00\x01")
    pathlib.Path("/srv/r.txt").write_text(os.environ["X"])


def tool_exec(env_name):
    subprocess.run(["/usr/local/bin/push", env_name])
    subprocess.run(["/usr/local/bin/push", os.environ["T"]])


def tool_dump(item):
    with open("/srv/o.json", "w") as f:
        json.dump({"item": item}, f)


class TestContext(unittest.TestCase):
    def test_writes_through_a_handle_are_the_context_of_the_open(self) -> None:
        S = analyse(tool_write_handle, {"name": "q3"}, {})
        (open_,) = S.accesses
        self.assertEqual(open_.action, "file::write")
        self.assertTrue(open_.context.has_value)
        self.assertEqual(open_.context.value, "a=q3xy")

    def test_an_unknown_part_makes_the_context_wait_on_its_reads(self) -> None:
        S = analyse(tool_write_handle_unknown, {}, {})
        env, open_ = accesses_of(S, "env::read")[0], accesses_of(S, "file::write")[0]
        self.assertFalse(open_.context.has_value)
        self.assertEqual(open_.context.reads, frozenset({env.where}))
        self.assertTrue(open_.context.text.startswith("a="))
        S2 = analyse(tool_write_handle_unknown, {}, {env.where: Result("v")})
        open2 = accesses_of(S2, "file::write")[0]
        self.assertEqual(open2.context.value, "a=v")
        self.assertEqual(open2.context.reads, frozenset({env.where}))
        self.assertEqual(validate(S2, {env.where: Result("v")}), [])

    def test_data_read_after_the_open_is_known_only_at_the_access(self) -> None:
        # The open is asked before the tool reads the variable it then writes: the question cannot wait for it.
        S = analyse(tool_write_handle_later_read, {}, {})
        env, open_ = accesses_of(S, "env::read")[0], accesses_of(S, "file::write")[0]
        self.assertLess(S.position(open_.where), S.position(env.where))
        self.assertFalse(open_.context.has_value)
        self.assertEqual(open_.context.reads, frozenset({RUN}))
        known = {env.where: Result("v")}
        S2 = analyse(tool_write_handle_later_read, {}, known)
        self.assertEqual(validate(S2, known), [])
        self.assertEqual(validate(S, {}), [])

    def test_a_write_under_an_undecided_condition_leaves_the_context_unknown(self) -> None:
        S = analyse(tool_write_handle_branch, {}, {})
        open_ = accesses_of(S, "file::write")[0]
        cond = first_cond(S)
        self.assertFalse(open_.context.has_value)
        self.assertTrue(cond.test.reads <= open_.context.reads)
        env = accesses_of(S, "env::read")[0]
        S2 = analyse(tool_write_handle_branch, {}, {env.where: Result("1")})
        self.assertEqual(accesses_of(S2, "file::write")[0].context.value, "ab")
        S3 = analyse(tool_write_handle_branch, {}, {env.where: Result("0")})
        self.assertEqual(accesses_of(S3, "file::write")[0].context.value, "a")

    def test_a_write_in_a_loop_of_unknown_length_leaves_the_context_unknown(self) -> None:
        S = analyse(tool_write_handle_loop, {"path": "/srv/d"}, {})
        open_ = accesses_of(S, "file::write")[0]
        self.assertFalse(open_.context.has_value)
        listing = accesses_of(S, "file::list")[0]
        S2 = analyse(tool_write_handle_loop, {"path": "/srv/d"}, {listing.where: Result(["a", "b"])})
        self.assertEqual(accesses_of(S2, "file::write")[0].context.value, "ab")

    def test_no_write_no_context(self) -> None:
        S = analyse(tool_no_write, {}, {})
        self.assertIsNone(S.accesses[0].context)

    def test_the_write_of_a_read_write_open_carries_the_data(self) -> None:
        S = analyse(tool_read_write, {"name": "n"}, {})
        read, write = S.accesses
        self.assertEqual((read.action, read.where.part, write.action, write.where.part), ("file::read", 0, "file::write", 1))
        self.assertIsNone(read.context)
        self.assertEqual(write.context.value, "n")

    def test_path_write_text_and_bytes_carry_their_data(self) -> None:
        S = analyse(tool_path_write, {"name": "bob"}, {})
        text, data, unknown = accesses_of(S, "file::write")
        self.assertEqual(text.context.value, "hello bob")
        self.assertEqual(data.context.value, "\x00\x01")
        self.assertFalse(unknown.context.has_value)
        self.assertEqual(unknown.context.reads, frozenset({accesses_of(S, "env::read")[0].where}))

    def test_exec_context_is_the_argument_list_as_text(self) -> None:
        S = analyse(tool_exec, {"env_name": "staging"}, {})
        first, second = accesses_of(S, "proc::exec")
        self.assertEqual(first.context.value, '["/usr/local/bin/push", "staging"]')
        self.assertFalse(second.context.has_value)
        self.assertEqual(second.context.reads, frozenset({accesses_of(S, "env::read")[0].where}))
        self.assertTrue(second.context.text.startswith('["/usr/local/bin/push", '))

    def test_other_accesses_have_no_context(self) -> None:
        S = analyse(tool_unrolled, {}, {})
        self.assertTrue(all(a.context is None for a in S.accesses))

    def test_json_dump_through_a_handle_is_a_write(self) -> None:
        S = analyse(tool_dump, {"item": "sku-7"}, {})
        (open_,) = S.accesses
        self.assertEqual(open_.context.value, '{"item": "sku-7"}')


def tool_run_name():
    os.remove(undefined_name)


def tool_run_cond():
    if undefined_name:
        os.remove("/srv/a")


def tool_use_snapshot():
    os.remove(os.environ["X"])


def tool_text_content():
    if open("/srv/t.txt").read() == "yes":
        os.remove("/srv/a")


def tool_binary_content():
    if open("/srv/t.bin", "rb").read() == b"yes":
        os.remove("/srv/a")


def tool_partial_read():
    if open("/srv/t.txt").read(3) == "yes":
        os.remove("/srv/a")


class TestContent(unittest.TestCase):
    """What the handle's content is, from the result of the access that opened it."""

    def opened(self, tool: object) -> Where:
        return analyse(tool, {}, {}).accesses[0].where

    def test_bytes_are_decoded_unless_the_mode_is_binary(self) -> None:
        for tool, snapshot in ((tool_text_content, b"yes"), (tool_text_content, "yes"), (tool_binary_content, b"yes")):
            with self.subTest(tool=tool.__name__, snapshot=snapshot):
                known = {self.opened(tool): Result(snapshot)}
                S = analyse(tool, {}, known)
                self.assertIs(first_cond(S).test.value, True)
                self.assertEqual(validate(S, known), [])

    def test_bytes_that_are_not_utf8_leave_the_content_unknown(self) -> None:
        known = {self.opened(tool_text_content): Result(b"\xff\xfe")}
        S = analyse(tool_text_content, {}, known)
        cond = first_cond(S)
        self.assertFalse(cond.test.has_value)
        self.assertIn(RUN, cond.test.reads)
        self.assertEqual(validate(S, known), [])

    def test_a_read_the_analysis_cannot_follow_is_a_run_value_once_the_open_is_done(self) -> None:
        S = analyse(tool_partial_read, {}, {})
        opened = S.accesses[0].where
        self.assertEqual(first_cond(S).test.reads, frozenset({opened}))
        known = {opened: Result("yes!")}
        S2 = analyse(tool_partial_read, {}, known)
        self.assertEqual(first_cond(S2).test.reads, frozenset({opened, RUN}))

    def test_a_failed_open_ends_the_call_before_the_read(self) -> None:
        known = {self.opened(tool_text_content): Result(None, FileNotFoundError(2, "gone"))}
        S = analyse(tool_text_content, {}, known)
        self.assertEqual(S.conditions, ())
        self.assertEqual(len(S.exits), 1)
        self.assertEqual(validate(S, known), [])


class TestRun(unittest.TestCase):
    def test_an_unknown_with_no_deps_reads_run(self) -> None:
        S = analyse(tool_run_name, {}, {})
        (delete,) = S.accesses
        self.assertEqual(delete.resource.reads, frozenset({RUN}))
        self.assertFalse(delete.resource.has_value)
        self.assertEqual(hops(delete, S, {}), 1)
        self.assertEqual(hops(delete, S, {}, at=delete.where), 0)  # known when the tool is at the access

    def test_a_condition_with_no_deps_reads_run(self) -> None:
        S = analyse(tool_run_cond, {}, {})
        cond = first_cond(S)
        self.assertEqual(cond.test.reads, frozenset({RUN}))
        self.assertFalse(cond.test.has_value)

    def test_a_result_with_no_snapshot_is_a_run_value(self) -> None:
        S = analyse(tool_use_snapshot, {}, {})
        env = accesses_of(S, "env::read")[0]
        S2 = analyse(tool_use_snapshot, {}, {env.where: Result(records.MISSING)})
        delete = accesses_of(S2, "file::delete")[0]
        self.assertFalse(delete.resource.has_value)
        self.assertIn(RUN, delete.resource.reads)
        self.assertEqual(validate(S2, {env.where: Result(records.MISSING)}), [])

    def test_a_known_value_reads_the_accesses_it_came_from(self) -> None:
        S = analyse(tool_use_snapshot, {}, {})
        env = accesses_of(S, "env::read")[0]
        known = {env.where: Result("/srv/x")}
        S2 = analyse(tool_use_snapshot, {}, known)
        delete = accesses_of(S2, "file::delete")[0]
        self.assertEqual(delete.resource.value, "/srv/x")
        self.assertEqual(delete.resource.reads, frozenset({env.where}))
        self.assertEqual(validate(S2, known), [])


class TestWalkIsStable(unittest.TestCase):
    def test_the_same_call_gives_the_same_wheres_whatever_is_known(self) -> None:
        S = analyse(tool_undecided, {}, {})
        env = accesses_of(S, "env::read")[0]
        S2 = analyse(tool_undecided, {}, {env.where: Result("x")})
        self.assertEqual(S.accesses[0].where, S2.accesses[0].where)
        self.assertEqual(first_cond(S).where, first_cond(S2).where)

    def test_a_condition_on_a_call_has_its_own_where(self) -> None:
        S = analyse(tool_if_call, {}, {})
        (stat,) = accesses_of(S, "file::stat")
        (cond,) = S.conditions
        self.assertNotEqual(stat.where, cond.where)
        self.assertEqual(stat.where.site, cond.where.site)
        self.assertEqual(cond.test.reads, frozenset({stat.where}))


def tool_if_call():
    if os.path.exists("/srv/flag"):
        os.remove("/srv/flag")


if __name__ == "__main__":
    unittest.main()
