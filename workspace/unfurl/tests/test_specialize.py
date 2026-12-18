"""What the analyzer says about each example tool, and how it copes with awkward code.

Run with:
    PYTHONPATH=workspace python -m unittest discover -s workspace/unfurl/tests -t workspace -p "test_specialize.py" -v

The walker of `specialize.analyse` keeps a node list (`plan.Plan`) as its own working state;
these tests read it through `tests/walker.py`. The first half checks the node list of every
tool in `unfurl.examples.tools` for several argument sets, with nothing performed yet. The
second half is about robustness: whatever the function looks like, the walker must not raise,
and it must not call a node list `pure` or `settled` when reachable code touches a resource it
cannot name. Each test of the soundness defects found earlier says in a comment what the node
list looked like before the fix. A test marked `expectedFailure` asserts the CORRECT behaviour
of something that is planned but not built yet.
"""

from __future__ import annotations

import functools
import json
import os
import pathlib
import platform
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

# The example tools read the folder they work in when they are imported, so the
# variable has to be set first. If another test module imported them already,
# `tools.BASE` is whatever that module chose; every expectation below asks
# `tools.BASE` at test time instead of remembering a path.
_TMP = os.path.realpath(tempfile.mkdtemp(prefix="unfurl-spec-"))
os.environ.setdefault("UNFURL_EXAMPLES_DIR", _TMP)

from unfurl import specialize as specialize_module  # noqa: E402
from unfurl.examples import tools  # noqa: E402
from unfurl.plan import Plan  # noqa: E402
from unfurl.tests.walker import plan_of  # noqa: E402
from unfurl.values import Known, Unknown  # noqa: E402
from unfurl.vocab import Op, normalize_object  # noqa: E402

ENV_VAR = "UNFURL_EXAMPLE_MODE"
NONE: frozenset = frozenset()


def tearDownModule() -> None:
    shutil.rmtree(_TMP, ignore_errors=True)


def F(name: str) -> str:
    """The canonical name of a file in the tools' folder."""
    return normalize_object("file", str(tools.BASE / name))


def P(path: str) -> str:
    return normalize_object("file", path)


ECHO = normalize_object("proc", "/bin/echo")


def rows(plan: Plan) -> list[tuple[str, str, str | None, str]]:
    return [(n.cls, n.op, n.obj, n.kind) for n in plan.nodes]


class PlanTestCase(unittest.TestCase):
    def check(
        self,
        fn,
        args: dict,
        *,
        rows_: list[tuple[str, str, str | None, str]],
        certain: list[bool] | None = None,
        guard: list[frozenset] | None = None,
        source: list[str] | None = None,
        settled: bool,
        next_: list[int] | None = None,
        ops: list[str] | None = None,
        pure: bool | None = None,
    ) -> Plan:
        """Assert the whole shape of one plan. Lists are per node, in node order."""
        plan = plan_of(fn, args)
        count = len(rows_)
        self.assertEqual(rows(plan), rows_)
        self.assertEqual(plan.pure, count == 0 if pure is None else pure)
        self.assertEqual(
            [n.certain for n in plan.nodes],
            [True] * count if certain is None else certain,
            "certain",
        )
        self.assertEqual([n.guard for n in plan.nodes], [NONE] * count if guard is None else guard, "guard")
        if source is not None:
            self.assertEqual([n.source for n in plan.nodes], source, "source")
        self.assertEqual(plan.settled, settled, "settled")
        self.assertEqual([n.id for n in plan.next_to_unfurl()], next_ or [], "next_to_unfurl")
        if ops is None:
            ops = [str(Op(c, o, obj)) for (c, o, obj, _), ok in zip(rows_, certain or [True] * count) if ok and obj]
            ops = list(dict.fromkeys(ops))
        self.assertEqual([str(o) for o in plan.operations()], ops, "operations")
        return plan


# =========================================================================== the example tools
class PureAndValidationTest(PlanTestCase):
    def test_word_count_is_pure(self) -> None:
        for text in ("a b c", ""):
            with self.subTest(text=text):
                plan = self.check(tools.word_count, {"text": text}, rows_=[], settled=True)
                self.assertEqual(plan.notes, [])

    def test_save_note_good_name_writes(self) -> None:
        for name in ("ab", "x1"):
            with self.subTest(name=name):
                self.check(
                    tools.save_note,
                    {"name": name, "text": "t"},
                    rows_=[("file", "write", F(f"{name}.txt"), "known")],
                    source=["caller"],
                    settled=True,
                )

    def test_save_note_bad_name_returns_before_any_resource(self) -> None:
        for name in ("a b", "", "../x"):
            with self.subTest(name=name):
                self.check(tools.save_note, {"name": name, "text": "t"}, rows_=[], settled=True)


class BranchTest(PlanTestCase):
    def test_publish_default_mode_is_local(self) -> None:
        # The caller did not pass `mode`, so the default (from the tool's code) chose the branch.
        self.check(
            tools.publish,
            {"name": "n"},
            rows_=[("file", "write", F("published.txt"), "known")],
            source=["tool"],
            settled=True,
        )

    def test_publish_explicit_local_is_chosen_by_caller(self) -> None:
        self.check(
            tools.publish,
            {"name": "n", "mode": "local"},
            rows_=[("file", "write", F("published.txt"), "known")],
            source=["caller"],
            settled=True,
        )

    def test_publish_upload_reads_token_and_runs_program(self) -> None:
        for name in ("n", "other"):
            with self.subTest(name=name):
                # A program is opaque: what it does is not visible, so the plan never settles.
                plan = self.check(
                    tools.publish,
                    {"name": name, "mode": "upload"},
                    rows_=[("file", "read", F("token"), "known"), ("proc", "exec", ECHO, "opaque")],
                    source=["caller", "caller"],
                    settled=False,
                    ops=[f"file::read {F('token')}", f"proc::exec {ECHO}"],
                )
                self.assertEqual([n.guard for n in plan.nodes], [NONE, NONE])

    def test_publish_upload_excludes_the_local_write(self) -> None:
        plan = plan_of(tools.publish, {"name": "n", "mode": "upload"})
        self.assertNotIn(F("published.txt"), [n.obj for n in plan.nodes])


class ArgumentNamedFilesTest(PlanTestCase):
    def test_read_file(self) -> None:
        for path in (F("a.txt"), "/etc/hostname", "relative.txt"):
            with self.subTest(path=path):
                plan = self.check(
                    tools.read_file,
                    {"path": path},
                    rows_=[("file", "read", P(path), "known")],
                    source=["caller"],
                    settled=True,
                )
                self.assertEqual(plan.nodes[0].arg, "path")

    def test_copy_text(self) -> None:
        for src, dst in ((F("a.txt"), F("b.txt")), (F("a.txt"), F("a.txt"))):
            with self.subTest(src=src, dst=dst):
                plan = self.check(
                    tools.copy_text,
                    {"src": src, "dst": dst},
                    rows_=[("file", "read", P(src), "known"), ("file", "write", P(dst), "known")],
                    source=["caller", "caller"],
                    settled=True,
                )
                self.assertEqual([n.arg for n in plan.nodes], ["src", "dst"])
                self.assertEqual([n.hops for n in plan.nodes], [1, 2])


class OwnFileTest(PlanTestCase):
    def test_price_of_always_writes_its_bill(self) -> None:
        for item in ("apple", "unknown-item"):
            with self.subTest(item=item):
                self.check(
                    tools.price_of,
                    {"item": item},
                    rows_=[("file", "write", F("bill.log"), "known")],
                    source=["tool"],
                    settled=True,
                )

    def test_helper_function_access_is_found(self) -> None:
        for user, action in (("u", "login"), ("v", "logout")):
            with self.subTest(user=user):
                self.check(
                    tools.record_event,
                    {"user": user, "action": action},
                    rows_=[("file", "write", F("audit.log"), "known")],
                    source=["tool"],
                    settled=True,
                )


class LoopTest(PlanTestCase):
    def test_read_many_unrolls_the_list(self) -> None:
        self.check(
            tools.read_many,
            {"names": ["a", "b"]},
            rows_=[("file", "read", F("a.txt"), "known"), ("file", "read", F("b.txt"), "known")],
            source=["caller", "caller"],
            settled=True,
        )

    def test_read_many_duplicates_are_listed_once_in_operations(self) -> None:
        plan = self.check(
            tools.read_many,
            {"names": ["a", "a"]},
            rows_=[("file", "read", F("a.txt"), "known")] * 2,
            source=["caller", "caller"],
            settled=True,
            ops=[f"file::read {F('a.txt')}"],
        )
        self.assertEqual(len(plan.operations()), 1)

    def test_read_many_empty_list_is_pure(self) -> None:
        self.check(tools.read_many, {"names": []}, rows_=[], settled=True)

    def test_total_lines_nested_function_and_comprehension(self) -> None:
        self.check(
            tools.total_lines,
            {"names": ["a", "b", "c"]},
            rows_=[("file", "read", F(f"{n}.txt"), "known") for n in "abc"],
            source=["caller"] * 3,
            settled=True,
        )
        self.check(tools.total_lines, {"names": []}, rows_=[], settled=True)


class NameBuildingTest(PlanTestCase):
    def test_archive_report_builds_names_three_ways(self) -> None:
        for day in ("mon", "tue"):
            with self.subTest(day=day):
                self.check(
                    tools.archive_report,
                    {"day": day},
                    rows_=[
                        ("file", "read", F(f"report-{day}.txt"), "known"),
                        ("file", "write", F(f"archive/{day}.txt"), "known"),
                    ],
                    source=["caller", "caller"],
                    settled=True,
                )

    def test_archive_report_path_climbing_name_is_normalised(self) -> None:
        plan = plan_of(tools.archive_report, {"day": "../../x"})
        self.assertEqual(plan.nodes[1].obj, P(str(tools.BASE / "archive" / "../../x.txt")))


class TryExceptTest(PlanTestCase):
    def test_handler_access_is_conditional_on_error(self) -> None:
        for path in (F("a.txt"), "/nonexistent/dir/file"):
            with self.subTest(path=path):
                plan = self.check(
                    tools.read_or_log,
                    {"path": path},
                    rows_=[("file", "read", P(path), "known"), ("file", "write", F("errors.log"), "known")],
                    certain=[True, False],
                    guard=[NONE, frozenset({"error"})],
                    source=["caller", "tool"],
                    settled=False,
                    ops=[f"file::read {P(path)}"],
                )
                # The condition is an error, not a resource: there is nothing to unfurl.
                self.assertEqual(plan.next_to_unfurl(), [])
                self.assertEqual([n.id for n, _ in plan.waiting()], [2])
                self.assertEqual(plan.waiting()[0][1], NONE)


class ProgramTest(PlanTestCase):
    def test_say_hello_runs_a_fixed_program(self) -> None:
        for who in ("x", "a b"):
            with self.subTest(who=who):
                self.check(
                    tools.say_hello,
                    {"who": who},
                    rows_=[("proc", "exec", ECHO, "opaque")],
                    settled=False,
                )

    def test_say_hello_program_is_chosen_by_tool(self) -> None:
        # Before the fix the plan said `source == "caller"`: the origin of the whole command list
        # (the argument `who`) was attached to the program, which is the literal "/bin/echo".
        # `Known.parts` keeps the origin of each list item apart.
        plan = plan_of(tools.say_hello, {"who": "x"})
        self.assertEqual(plan.nodes[0].source, "tool")


class PivotTest(PlanTestCase):
    """Tools whose later accesses depend on what an earlier one returns."""

    def test_pick_target_unresolved(self) -> None:
        plan = self.check(
            tools.pick_target,
            {},
            rows_=[
                ("env", "read", ENV_VAR, "pivot"),
                ("file", "write", F("debug.log"), "known"),
                ("file", "write", F("prod.log"), "known"),
            ],
            certain=[True, False, False],
            guard=[NONE, frozenset({1}), frozenset({1})],
            source=["tool", "data", "data"],
            settled=False,
            next_=[1],
            ops=[f"env::read {ENV_VAR}"],
        )
        self.assertEqual(plan.nodes[0].decides, {"branch"})

    def test_run_job_unresolved(self) -> None:
        for job in ("job.json", "other.json"):
            with self.subTest(job=job):
                plan = self.check(
                    tools.run_job,
                    {"job": job},
                    rows_=[
                        ("file", "read", F(job), "pivot"),
                        ("file", "read", None, "blind"),
                        ("file", "write", None, "blind"),
                    ],
                    certain=[True, False, False],
                    # The write is not inside the loop, so it does not depend on there being inputs.
                    guard=[NONE, frozenset({1}), NONE],
                    source=["caller", "data", "data"],
                    settled=False,
                    next_=[1],
                    ops=[f"file::read {F(job)}"],
                )
                self.assertEqual(plan.nodes[1].obj_deps, frozenset({1}))
                self.assertEqual(plan.nodes[2].obj_deps, frozenset({1}))
                # `nearest_unknown` counts a pivot as unknown too: the nearest is the pivot itself.
                self.assertEqual([n.id for n in plan.nearest_unknown()], [1])

    def test_export_table_unresolved(self) -> None:
        self.check(
            tools.export_table,
            {"config": "cfg.json"},
            # the statement through the connection is a row of its own (`db write`), named by the same read
            rows_=[("file", "read", F("cfg.json"), "pivot"), ("db", "open", None, "blind"), ("db", "write", None, "blind")],
            certain=[True, False, False],
            guard=[NONE, NONE, NONE],
            source=["caller", "data", "data"],
            settled=False,
            next_=[1],
            ops=[f"file::read {F('cfg.json')}"],
        )

    def test_toggle_flag_unresolved(self) -> None:
        for name in ("f", "g"):
            with self.subTest(name=name):
                self.check(
                    tools.toggle_flag,
                    {"name": name},
                    rows_=[
                        ("file", "stat", F(f"{name}.flag"), "pivot"),
                        ("file", "delete", F(f"{name}.flag"), "known"),
                        ("file", "write", F(f"{name}.flag"), "known"),
                    ],
                    certain=[True, False, False],
                    guard=[NONE, frozenset({1}), frozenset({1})],
                    source=["caller", "data", "data"],
                    settled=False,
                    next_=[1],
                    ops=[f"file::stat {F(f'{name}.flag')}"],
                )


# =========================================================================== robustness
def _assert_sound(
    case: unittest.TestCase, fn, args: dict, touched: set[Op], *, pure_ok: bool = False
) -> Plan:
    """The analyzer must not raise, and must not claim to have seen everything when it has not.

    `touched` is what the function really touches for these arguments. The plan may be unsettled
    (the honest answer when it cannot name something), but if it says `settled` then every touched
    operation must be among its operations, and it must never say `pure` for a function that
    touches anything.
    """
    try:
        plan = plan_of(fn, args)
    except Exception as exc:  # noqa: BLE001
        case.fail(f"the walker raised {exc!r}")
    if touched and not pure_ok:
        case.assertFalse(plan.pure, "plan says pure, but the function touches resources")
    if plan.settled:
        missing = touched - set(plan.operations())
        case.assertFalse(missing, f"settled plan misses {sorted(map(str, missing))}")
    return plan


A_TXT = "/tmp/unfurl-robust/a.txt"


def with_class(path):
    class Reader:
        def go(self):
            return open(path).read()

    return Reader().go()


def numbers():
    yield 1


def generator_tool(paths):
    for p in paths:
        yield open(p).read()


def consume_generator(paths):
    return list(generator_tool(paths))


def countdown(n, path):
    if n == 0:
        return open(path).read()
    return countdown(n - 1, path)


def star_all(*args, **kwargs):
    return open(args[0]).read()


def star_kw(*args, **kwargs):
    return open(kwargs["path"]).read()


def with_lambda(path):
    read = lambda p: open(p).read()  # noqa: E731
    return read(path)


def while_unknown_bound(path):
    n = int(open(path).read())
    while n > 0:
        os.remove(path + str(n))
        n -= 1


def while_known_bound(path, n):
    while n > 0:
        os.remove(path + str(n))
        n = n - 1


STATE = {"target": "/tmp/unfurl-robust/state-default"}


def uses_global(x):
    global STATE
    STATE = {"target": x}
    return open(STATE["target"]).read()


def keeps_global_counter(x):
    global COUNTER
    COUNTER = COUNTER + 1
    return open(f"{x}{COUNTER}").read()


COUNTER = 0


def _logged(fn):
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        return fn(*args, **kwargs)

    return wrapper


@_logged
def decorated_tool(path):
    return open(path).read()


def _plain_decorator(fn):
    def wrapper(*args, **kwargs):
        return fn(*args, **kwargs)

    return wrapper


@_plain_decorator
def decorated_without_wraps(path):
    return open(path).read()


def via_getattr(path):
    return getattr(os, "remove")(path)


def via_map(paths):
    return list(map(open, paths))


def via_partial(path):
    return functools.partial(open, path)().read()


def lines_name_files(path):
    for line in open(path):
        os.remove(line.strip())


def range_from_content(path):
    n = int(open(path).read())
    for i in range(n):
        os.remove(f"/tmp/unfurl-robust/x{i}")


class RobustnessTest(unittest.TestCase):

    def test_class_defined_in_function_is_not_reported_pure(self) -> None:
        # Before the fix: `class` statements are skipped; the read inside the method is lost.
        plan = plan_of(with_class, {"path": A_TXT})
        self.assertFalse(plan.pure)
        self.assertFalse(plan.settled)

    def test_class_defined_in_function_does_not_raise(self) -> None:
        plan = plan_of(with_class, {"path": A_TXT})
        self.assertTrue(plan.gaps)

    def test_generator_is_not_reported_pure(self) -> None:
        # Before the fix: a generator consumed by `list(...)` is "not analysed" and leaves no node.
        plan = plan_of(consume_generator, {"paths": [A_TXT]})
        self.assertFalse(plan.pure)
        self.assertFalse(plan.settled)

    def test_generator_does_not_raise(self) -> None:
        for fn, args in ((generator_tool, {"paths": [A_TXT]}), (consume_generator, {"paths": []}), (numbers, {})):
            with self.subTest(fn=fn.__name__):
                plan_of(fn, args)

    def test_recursive_helper_is_not_reported_pure(self) -> None:
        # Before the fix: "a nested or recursive call is treated as unknown", but with no node
        # to carry the doubt the plan is `pure`. Here the recursion depth is known (3 calls).
        plan = plan_of(countdown, {"n": 3, "path": A_TXT})
        self.assertFalse(plan.pure)
        self.assertFalse(plan.settled)

    def test_deep_recursion_is_not_reported_pure(self) -> None:
        plan = plan_of(countdown, {"n": 50, "path": A_TXT})
        self.assertFalse(plan.pure)
        self.assertFalse(plan.settled)

    def test_recursion_that_returns_at_once_does_not_raise(self) -> None:
        plan = plan_of(countdown, {"n": 0, "path": A_TXT})
        self.assertEqual([str(o) for o in plan.operations()], [f"file::read {A_TXT}"])

    def test_varargs_with_nothing_named_is_not_pure(self) -> None:
        plan = _assert_sound(self, star_all, {}, {Op("file", "read", A_TXT)})
        self.assertFalse(plan.settled)

    def test_varargs_named_by_keyword_is_found(self) -> None:
        plan = _assert_sound(self, star_kw, {"path": A_TXT}, {Op("file", "read", A_TXT)})
        self.assertEqual([str(o) for o in plan.operations()], [f"file::read {A_TXT}"])

    def test_varargs_positional_extra_arguments(self) -> None:
        # `star_all(args=(...))` is valid Python: the keyword lands in `**kwargs`, and `args` stays
        # empty, so `args[0]` names nothing we know. The analyzer must not raise, and must not call
        # the plan settled (it lists a read of a name it cannot give).
        plan = plan_of(star_all, {"args": (A_TXT,)})
        self.assertFalse(plan.settled)
        self.assertFalse(plan.pure)

    def test_lambda(self) -> None:
        plan = _assert_sound(self, with_lambda, {"path": A_TXT}, {Op("file", "read", A_TXT)})
        self.assertEqual([str(o) for o in plan.operations()], [f"file::read {A_TXT}"])

    def test_while_loop_with_unknown_bound_is_not_settled(self) -> None:
        # Before the fix: `n` comes from the content of a file, so the loop body is skipped
        # with no note and no node. The plan lists only the read, calls it `known`, and is
        # `settled`, while the run deletes up to n files. Expected: not settled (or a blind delete).
        plan = plan_of(while_unknown_bound, {"path": A_TXT})
        self.assertFalse(plan.settled)

    def test_while_loop_with_known_bound_is_unrolled(self) -> None:
        plan = _assert_sound(
            self,
            while_known_bound,
            {"path": A_TXT, "n": 3},
            {Op("file", "delete", f"{A_TXT}{i}") for i in (1, 2, 3)},
        )
        self.assertEqual([n.obj for n in plan.nodes], [f"{A_TXT}3", f"{A_TXT}2", f"{A_TXT}1"])

    def test_while_loop_longer_than_the_limit_is_not_settled(self) -> None:
        # Before the fix: the loop is followed for 32 iterations and a note is added, but the
        # plan is `settled` with 32 deletes, while the run deletes 100 files. Expected: not settled
        # (or all 100 deletes listed).
        plan = plan_of(while_known_bound, {"path": A_TXT, "n": 100})
        touched = {Op("file", "delete", f"{A_TXT}{i}") for i in range(1, 101)}
        self.assertTrue(not plan.settled or touched <= set(plan.operations()))

    def test_global_state_assigned_in_function(self) -> None:
        plan = _assert_sound(self, uses_global, {"x": A_TXT}, {Op("file", "read", A_TXT)})
        self.assertEqual([str(o) for o in plan.operations()], [f"file::read {A_TXT}"])

    def test_global_counter_does_not_raise(self) -> None:
        # The analyzer evaluates with the global's value at analysis time; it must not raise or
        # change the real global.
        before = COUNTER
        plan = plan_of(keeps_global_counter, {"x": A_TXT})
        self.assertEqual(COUNTER, before)
        self.assertFalse(plan.pure)

    def test_decorator_with_wraps(self) -> None:
        plan = _assert_sound(self, decorated_tool, {"path": A_TXT}, {Op("file", "read", A_TXT)})
        self.assertEqual(plan.tool, "decorated_tool")
        self.assertEqual([str(o) for o in plan.operations()], [f"file::read {A_TXT}"])

    def test_decorator_without_wraps(self) -> None:
        _assert_sound(self, decorated_without_wraps, {"path": A_TXT}, {Op("file", "read", A_TXT)})

    # ---- no source, bad arguments
    def test_function_without_source_is_not_pure(self) -> None:
        plan = plan_of(len, {"obj": [1]})
        self.assertFalse(plan.pure)
        self.assertFalse(plan.settled)
        self.assertTrue(plan.notes)

    def test_other_functions_without_source(self) -> None:
        for fn in (print, os.getcwd, functools.partial(open, A_TXT), lambda: None):
            with self.subTest(fn=repr(fn)):
                plan = plan_of(fn, {})
                self.assertTrue(isinstance(plan, Plan))

    def test_builtin_without_source_but_with_a_name_is_not_pure(self) -> None:
        plan = plan_of(open, {"file": A_TXT})
        self.assertFalse(plan.pure)

    def test_arguments_that_do_not_fit_the_signature(self) -> None:
        cases = [
            (tools.read_file, {}),
            (tools.read_file, {"path": "a", "extra": 1}),
            (tools.read_file, {"wrong": "a"}),
            (tools.copy_text, {"src": "a"}),
            (tools.word_count, {"text": "a", "more": 2}),
        ]
        for fn, args in cases:
            with self.subTest(fn=fn.__name__, args=args):
                plan = plan_of(fn, args)
                # A gap, not a note (changed 2026-12-07): a call the tool cannot accept was
                # not analysed, so the plan must not say it touches nothing.
                self.assertTrue(any("do not fit" in gap.reason for gap in plan.gaps), plan.gaps)
                self.assertEqual(plan.nodes, [])
                self.assertFalse(plan.pure)
                self.assertFalse(plan.settled)

    def test_unusual_argument_values_do_not_raise(self) -> None:
        weird = [None, 0, 3.5, b"bytes", object(), ["a", ["b"]], {"k": "v"}, "\x00nul", ""]
        for value in weird:
            for fn, key in ((tools.read_file, "path"), (tools.save_note, "name"), (tools.run_job, "job")):
                with self.subTest(fn=fn.__name__, value=repr(value)):
                    args = {key: value}
                    if fn is tools.save_note:
                        args["text"] = "t"
                    plan_of(fn, args)

    def test_unusual_list_arguments_do_not_raise(self) -> None:
        for names in ([None], [1, 2], ["a", None], "abc", ("a", "b"), {"a"}, 5, None):
            with self.subTest(names=repr(names)):
                plan_of(tools.read_many, {"names": names})
                plan_of(tools.total_lines, {"names": names})

    # ---- extra probes: constructs that hide a resource call
    def test_dynamic_attribute_call_is_not_reported_pure(self) -> None:
        plan = plan_of(via_getattr, {"path": A_TXT})
        self.assertTrue(plan.notes or plan.opaque_calls or plan.nodes)

    def test_getattr_call_is_not_reported_pure(self) -> None:
        # Before the fix: `getattr(os, "remove")(path)` was recorded as an opaque call "watched
        # at run time", and the plan was `pure` and `settled`. Now the call is followed: the plan
        # names the delete (so it may be `settled`, but then only because it lists everything).
        plan = _assert_sound(self, via_getattr, {"path": A_TXT}, {Op("file", "delete", A_TXT)})
        self.assertEqual([str(o) for o in plan.operations()], [f"file::delete {A_TXT}"])

    def test_map_over_open_is_not_reported_pure(self) -> None:
        # Before the fix: `map(open, paths)` passes the catalogued `open` as a value; the plan is pure.
        plan = plan_of(via_map, {"paths": [A_TXT]})
        self.assertFalse(plan.pure)
        self.assertFalse(plan.settled)

    def test_partial_of_open_is_not_reported_pure(self) -> None:
        # Before the fix: `functools.partial(open, path)()` hid the call and the plan was pure.
        # Now the partial is followed to the read.
        plan = _assert_sound(self, via_partial, {"path": A_TXT}, {Op("file", "read", A_TXT)})
        self.assertEqual([str(o) for o in plan.operations()], [f"file::read {A_TXT}"])

    def test_loop_over_open_handle_lines_names_blind_deletes(self) -> None:
        # Before the fix: `for line in open(path): os.remove(line)` loses the loop body. The
        # plan lists one `known` read, `settled`, and no delete. Expected: the read is a pivot and
        # the delete is a blind node (so the plan is not settled).
        plan = plan_of(lines_name_files, {"path": A_TXT})
        self.assertFalse(plan.settled)

    def test_range_from_file_content_names_blind_deletes(self) -> None:
        # Before the fix: `range(int(content))` is unknown, the loop body is lost, the plan is
        # `settled` with one read and no delete.
        plan = plan_of(range_from_content, {"path": A_TXT})
        self.assertFalse(plan.settled)


# =========================================================================== gaps: skipped code is never "settled"
def with_yield_expression(path):
    x = yield open(path).read()
    return x


def with_yield_from(paths):
    yield from paths


def with_try_star(path):
    text = ""
    try:
        text = open(path).read()
    except* OSError:
        text = ""
    return text


def chain_0(path):
    return chain_1(path)


def chain_1(path):
    return chain_2(path)


def chain_2(path):
    return chain_3(path)


def chain_3(path):
    return chain_4(path)


def chain_4(path):
    return chain_5(path)


def chain_5(path):
    return chain_6(path)


def chain_6(path):
    return chain_7(path)


def chain_7(path):
    return chain_8(path)


def chain_8(path):
    return open(path).read()


def short_chain(path):
    return chain_6(path)


def many_statements(path):
    a = 1
    b = 2
    c = 3
    d = 4
    return open(path).read()


def unknown_callee(path):
    name = open(path).read()
    return getattr(os, name)(path)


def unknown_function_value(path):
    helper = open(path).read()
    helper(path)


def uses_unloaded_name(path):
    return undefined_helper(path)  # noqa: F821


def from_unloaded_import(path):
    from os import this_name_does_not_exist  # noqa: F401

    return this_name_does_not_exist(path)


def plain_opaque_call() -> str:
    return platform.node()


def sorted_with_lambda_key(names):
    return sorted(names, key=lambda n: open(n).read())


def sorted_with_open_key(names):
    return sorted(names, key=open)


def sorted_by_length(names):
    return sorted(names, key=len)


def read_through_unbound_method(paths):
    return list(map(pathlib.Path.read_text, [pathlib.Path(p) for p in paths]))


def write_through_handle_methods(path, lines):
    handle = open(path, "w")
    list(map(handle.write, lines))
    handle.close()


def reduce_with_local(paths):
    def read_both(a, b):
        return open(b).read() + a

    return functools.reduce(read_both, paths, "")


def helper_that_reads(path):
    return open(path).read()


def user_function_as_key(names):
    return sorted(names, key=helper_that_reads)


def class_held_in_dict(path):
    table = {"a": open, "b": path}
    return str(table)


def call_unknown_path_method(path):
    for item in json.load(open(path)):
        item.unlink()


def call_unknown_str_method(path):
    for item in json.load(open(path)):
        item.strip()


def replace_monkeypatch(path):
    os.remove = print
    return path


def decorated_inner(path):
    @functools.lru_cache
    def read(p):
        return open(p).read()

    return read(path)


def uses_vars(path):
    return vars(os)["remove"](path)


def spawn_generator_later(paths):
    def gen():
        for p in paths:
            yield open(p).read()

    return gen()


class GapsTest(unittest.TestCase):
    def reasons(self, plan: Plan) -> str:
        return " | ".join(g.reason for g in plan.gaps)

    def assertGapped(self, plan: Plan, fragment: str = "") -> None:
        self.assertTrue(plan.gaps, "expected a gap")
        self.assertFalse(plan.pure)
        self.assertFalse(plan.settled)
        self.assertFalse(plan.complete)
        if fragment:
            self.assertIn(fragment, self.reasons(plan))

    # ---- statements and expressions the analyzer does not handle

    def test_class_in_function(self) -> None:
        self.assertGapped(plan_of(with_class, {"path": A_TXT}), "ClassDef")

    def test_yield_expression_in_the_tool(self) -> None:
        plan = plan_of(with_yield_expression, {"path": A_TXT})
        self.assertGapped(plan, "yield")
        # What the yielded expression touches is still listed.
        self.assertEqual([(n.cls, n.op, n.obj) for n in plan.nodes], [("file", "read", A_TXT)])

    def test_yield_from_in_the_tool(self) -> None:
        self.assertGapped(plan_of(with_yield_from, {"paths": [A_TXT]}), "yield from")

    def test_a_generator_tool_is_a_gap_even_when_it_yields_nothing(self) -> None:
        self.assertGapped(plan_of(numbers, {}), "generator")

    def test_except_star(self) -> None:
        # before: the `try*` statement was skipped without a node
        self.assertGapped(plan_of(with_try_star, {"path": A_TXT}), "TryStar")

    # ---- calling something that does not run now, or that cannot be followed
    def test_calling_a_generator_function(self) -> None:
        # before: pure and settled
        plan = plan_of(consume_generator, {"paths": [A_TXT]})
        self.assertGapped(plan, "generator")
        self.assertEqual(plan.nodes, [])

    def test_calling_a_local_generator_function(self) -> None:
        self.assertGapped(plan_of(spawn_generator_later, {"paths": [A_TXT]}), "generator")

    def test_recursion(self) -> None:
        # before: pure and settled
        self.assertGapped(plan_of(countdown, {"n": 3, "path": A_TXT}), "recursive")

    def test_calls_nested_too_deep(self) -> None:
        plan = plan_of(chain_0, {"path": A_TXT})  # nine functions deep, no recursion
        self.assertGapped(plan, "nested more than")
        # Seven deep is within the limit and is followed in full.
        near = plan_of(short_chain, {"path": A_TXT})
        self.assertEqual(near.gaps, [])
        self.assertEqual([str(o) for o in near.operations()], [f"file::read {A_TXT}"])

    def test_step_budget(self) -> None:
        with mock.patch.object(specialize_module, "MAX_STEPS", 3):
            plan = plan_of(many_statements, {"path": A_TXT})
        self.assertGapped(plan, "budget")
        self.assertEqual(plan_of(many_statements, {"path": A_TXT}).gaps, [])

    def test_while_loop_cut_off(self) -> None:
        # before: a note only; the plan was `settled` with 32 deletes
        plan = plan_of(while_known_bound, {"path": A_TXT, "n": 100})
        self.assertGapped(plan, "32 iterations")
        within = plan_of(while_known_bound, {"path": A_TXT, "n": 5})
        self.assertEqual(within.gaps, [])
        self.assertTrue(within.settled)

    def test_unknown_callee(self) -> None:
        # `getattr(os, <name from a file>)(path)`: it could be any function in `os`
        self.assertGapped(plan_of(unknown_callee, {"path": A_TXT}), "could be anything")
        self.assertGapped(plan_of(unknown_function_value, {"path": A_TXT}), "could be anything")
        self.assertGapped(plan_of(uses_unloaded_name, {"path": A_TXT}), "could be anything")

    def test_import_of_something_that_is_not_loaded(self) -> None:
        self.assertGapped(plan_of(from_unloaded_import, {"path": A_TXT}), "not loaded")

    def test_decorated_inner_function(self) -> None:
        self.assertGapped(plan_of(decorated_inner, {"path": A_TXT}), "decorated")

    def test_namespace_reflection(self) -> None:
        self.assertGapped(plan_of(uses_vars, {"path": A_TXT}), "vars()")

    def test_replacing_an_attribute_of_a_module(self) -> None:
        real = os.remove
        plan = plan_of(replace_monkeypatch, {"path": A_TXT})
        self.assertIs(os.remove, real)
        self.assertGapped(plan, "attribute of `os`")

    def test_method_that_only_a_path_has_on_a_value_of_unknown_type(self) -> None:
        self.assertGapped(plan_of(call_unknown_path_method, {"path": A_TXT}), "may be a path")

    def test_method_that_a_string_also_has_is_not_a_gap(self) -> None:
        plan = plan_of(call_unknown_str_method, {"path": A_TXT})
        self.assertEqual(plan.gaps, [])

    # ---- functions that touch resources handed to code we do not follow
    def test_map_over_open(self) -> None:
        # before: `pure` and `settled`
        self.assertGapped(plan_of(via_map, {"paths": [A_TXT]}), "given a function that touches resources")

    def test_unbound_method_the_catalogue_knows(self) -> None:
        self.assertGapped(plan_of(read_through_unbound_method, {"paths": [A_TXT]}), "given a function")

    def test_bound_method_of_a_handle(self) -> None:
        plan = plan_of(write_through_handle_methods, {"path": A_TXT, "lines": ["x"]})
        self.assertGapped(plan, "given a function")
        # The open itself is still listed.
        self.assertEqual([(n.cls, n.op, n.obj) for n in plan.nodes], [("file", "write", A_TXT)])

    def test_lambda_as_sort_key(self) -> None:
        # before: the `sorted` call failed on the lambda and the reads inside it were never seen
        self.assertGapped(plan_of(sorted_with_lambda_key, {"names": ["a", "b"]}), "given a function")

    def test_catalogued_function_as_sort_key_is_not_called_by_the_analyzer(self) -> None:
        self.assertGapped(plan_of(sorted_with_open_key, {"names": ["a", "b"]}), "given a function")

    def test_reduce_with_a_local_function(self) -> None:
        self.assertGapped(plan_of(reduce_with_local, {"paths": ["a", "b"]}), "given a function")

    def test_user_function_is_not_run_by_the_analyzer(self) -> None:
        calls: list[str] = []

        def spy(path):
            calls.append(path)
            return path

        def tool(names):
            return sorted(names, key=spy)

        plan = plan_of(tool, {"names": ["b", "a"]})
        self.assertEqual(calls, [], "the analyzer must never run the tool's own code")
        self.assertGapped(plan, "given a function")

    def test_a_function_held_in_a_dict_with_unknown_items(self) -> None:
        # a dict that holds `open` and an unknown item: nothing is called, so no gap here, and no raise
        plan_of(class_held_in_dict, {"path": A_TXT})

    def test_a_pure_function_as_sort_key_is_fine(self) -> None:
        plan = plan_of(sorted_by_length, {"names": ["bb", "a"]})
        self.assertEqual(plan.gaps, [])
        self.assertTrue(plan.settled)

    def test_plain_opaque_call_is_not_a_gap(self) -> None:
        # DESIGN.md section 10: an unmodelled call with ordinary arguments is watched at run time.
        plan = plan_of(plain_opaque_call, {})
        self.assertEqual(plan.gaps, [])
        self.assertTrue(plan.opaque_calls)
        self.assertTrue(plan.settled)
        self.assertFalse(plan.complete)

    def test_for_loop_over_unknown_collection_is_not_a_gap(self) -> None:
        for fn in (lines_name_files, range_from_content):
            with self.subTest(fn=fn.__name__):
                plan = plan_of(fn, {"path": A_TXT})
                self.assertEqual(plan.gaps, [])
                self.assertEqual([n.kind for n in plan.nodes], ["pivot", "blind"])
                self.assertFalse(plan.settled)

    def test_a_gap_never_makes_a_plan_look_pure_or_complete(self) -> None:
        for fn, args in (
            (with_class, {"path": A_TXT}),
            (via_map, {"paths": []}),
            (consume_generator, {"paths": []}),
        ):
            with self.subTest(fn=fn.__name__):
                plan = plan_of(fn, args)
                self.assertEqual((plan.pure, plan.settled, plan.complete), (False, False, False))

    def test_describe_lists_gaps(self) -> None:
        text = plan_of(with_class, {"path": A_TXT}).describe()
        self.assertIn("gap, not followed", text)
        self.assertNotIn("no resource is touched", text)


# =========================================================================== the loop-body loss
def remove_in_loop(path, k):
    for _ in range(int(k)):
        os.remove(path)


def remove_in_loop_with_local_import(path, k):
    import os as operating_system

    for _ in range(int(k)):
        operating_system.remove(path)


def remove_in_while(path):
    n = int(open(path).read())
    while n:
        os.remove(path)
        n -= 1


def remove_in_try_handler(first, second):
    try:
        os.remove(first)
    except OSError:
        os.remove(second)


def remove_after_unsupported_statement(cmd, path):
    match cmd:
        case _:
            pass
    os.remove(path)


def list_changed_in_loop(path, k):
    seen = []
    for i in range(int(k)):
        seen.append(i)
    if seen:
        os.remove(path)


def dict_of_lists_changed_in_loop(path, k):
    table = {"x": []}
    for i in range(int(k)):
        table["x"].append(i)
    if table["x"]:
        os.remove(path)


def list_alias_changed_in_loop(path, k):
    first = []
    second = first
    for i in range(int(k)):
        second.append(i)
    if first:
        os.remove(path)


def alias_changed_in_a_straight_line(path):
    first = []
    second = first
    second.append(1)
    if first:
        os.remove(path)


def inner_list_alias_changed_in_loop(path, k):
    inner = []
    table = {"x": inner}
    for i in range(int(k)):
        table["x"].append(i)
    if inner:
        os.remove(path)


def item_assigned_in_nested_dict(path, k):
    config = {"inner": {"mode": "off"}}
    for _ in range(int(k)):
        config["inner"]["mode"] = "on"
    if config["inner"]["mode"] == "on":
        os.remove(path)


def module_global_list_in_loop(path, k):
    for _ in range(int(k)):
        PATHS.append(path)
        os.remove(path)


def shutil_and_subprocess_in_loop(path, k):
    for _ in range(int(k)):
        shutil.copyfile(path, path + ".bak")
        subprocess.run(["/bin/true"])


PATHS: list[str] = []


class LoopBodyTest(unittest.TestCase):
    def deletes(self, plan: Plan) -> list[tuple]:
        return [(n.obj, n.repeated, sorted(map(str, n.guard))) for n in plan.nodes if n.op == "delete"]

    def test_catalogued_module_function_in_a_loop_of_unknown_length(self) -> None:
        # before: "no resource is touched" (`os` was forgotten because `list.remove` exists)
        plan = plan_of(remove_in_loop, {"path": "/tmp/a", "k": object()})
        self.assertFalse(plan.pure)
        self.assertEqual([(n.cls, n.op, n.obj, n.repeated) for n in plan.nodes], [("file", "delete", "/tmp/a", True)])
        self.assertFalse(plan.settled)  # it may run zero times: not certain

    def test_same_with_a_loop_length_that_comes_from_data(self) -> None:
        plan = plan_of(remove_in_loop, {"path": "/tmp/a", "k": "3"})
        self.assertEqual(len(plan.nodes), 3)
        self.assertTrue(plan.settled)

    def test_module_imported_inside_the_function(self) -> None:
        plan = plan_of(remove_in_loop_with_local_import, {"path": "/tmp/a", "k": object()})
        self.assertEqual([(n.op, n.obj) for n in plan.nodes], [("delete", "/tmp/a")])

    def test_while_loop_of_unknown_length(self) -> None:
        plan = plan_of(remove_in_while, {"path": A_TXT})
        self.assertEqual([(n.op, n.kind) for n in plan.nodes], [("read", "pivot"), ("delete", "known")])

    def test_try_handler_keeps_the_module(self) -> None:
        # before: `os` was forgotten in the handler, so the second delete disappeared
        plan = plan_of(remove_in_try_handler, {"first": "/tmp/a", "second": "/tmp/b"})
        self.assertEqual(
            [(n.obj, sorted(map(str, n.guard))) for n in plan.nodes], [("/tmp/a", []), ("/tmp/b", ["error"])]
        )

    def test_unsupported_statement_does_not_make_the_module_unknown(self) -> None:
        plan = plan_of(remove_after_unsupported_statement, {"cmd": "x", "path": "/tmp/a"})
        self.assertEqual([n.obj for n in plan.nodes if n.op == "delete"], ["/tmp/a"])

    def test_other_catalogued_calls_in_a_loop(self) -> None:
        plan = plan_of(shutil_and_subprocess_in_loop, {"path": "/tmp/a", "k": object()})
        self.assertEqual(
            [(n.cls, n.op) for n in plan.nodes], [("file", "read"), ("file", "write"), ("proc", "exec")]
        )

    def test_a_global_list_changed_in_a_loop_does_not_hide_the_calls(self) -> None:
        before = list(PATHS)
        plan = plan_of(module_global_list_in_loop, {"path": "/tmp/a", "k": object()})
        self.assertEqual(PATHS, before)
        self.assertEqual([n.obj for n in plan.nodes], ["/tmp/a"])

    def test_a_local_list_changed_in_a_loop_is_still_forgotten(self) -> None:
        plan = plan_of(list_changed_in_loop, {"path": "/tmp/a", "k": object()})
        # `seen` is unknown after the loop, so whether the delete happens is not decided
        self.assertEqual([(n.obj, n.certain) for n in plan.nodes], [("/tmp/a", False)])
        self.assertFalse(plan.settled)

    def test_a_list_inside_a_dict_changed_in_a_loop_is_forgotten(self) -> None:
        # before: `table` kept the old content `{"x": []}`, so the delete was pruned
        plan = plan_of(dict_of_lists_changed_in_loop, {"path": "/tmp/a", "k": object()})
        self.assertEqual([(n.obj, n.certain) for n in plan.nodes], [("/tmp/a", False)])

    def test_a_second_name_for_the_same_list_is_forgotten_too(self) -> None:
        # before: `first` kept `[]` after `second.append(...)`, so the delete was pruned
        plan = plan_of(list_alias_changed_in_loop, {"path": "/tmp/a", "k": object()})
        self.assertEqual([(n.obj, n.certain) for n in plan.nodes], [("/tmp/a", False)])

    def test_alias_changed_without_a_loop(self) -> None:
        # before: `first` kept `[]`, the delete was pruned, and the plan said `pure`
        plan = plan_of(alias_changed_in_a_straight_line, {"path": "/tmp/a"})
        self.assertEqual([(n.obj, n.certain) for n in plan.nodes], [("/tmp/a", False)])

    def test_a_name_for_a_list_inside_a_dict_is_forgotten_too(self) -> None:
        plan = plan_of(inner_list_alias_changed_in_loop, {"path": "/tmp/a", "k": object()})
        self.assertEqual([(n.obj, n.certain) for n in plan.nodes], [("/tmp/a", False)])

    def test_nested_item_assignment_in_a_loop(self) -> None:
        plan = plan_of(item_assigned_in_nested_dict, {"path": "/tmp/a", "k": object()})
        self.assertEqual([(n.obj, n.certain) for n in plan.nodes], [("/tmp/a", False)])

    def test_assigned_names_ignores_modules_and_globals(self) -> None:
        import ast

        body = ast.parse("os.remove(p)\nxs.remove(1)\nys.remove(1)\nd['k'].append(2)").body
        env = {"os": Known(os), "xs": Known([1]), "ys": Unknown(), "d": Known({"k": []}), "p": Known("x")}
        names = specialize_module._assigned_names(body, env)
        self.assertEqual(names, {"xs", "ys", "d"})
        self.assertEqual(specialize_module._assigned_names(body, {}), set())


# =========================================================================== getattr
def getattr_remove(path):
    getattr(os, "remove")(path)  # noqa: B009


def getattr_remove_name_from_argument(path, name):
    getattr(os, name)(path)


def getattr_with_default_present(path):
    getattr(os, "remove", None)(path)  # noqa: B009


def getattr_with_default_missing(path):
    fallback = getattr(os, "no_such_function", None)
    if fallback is None:
        return "nothing"
    fallback(path)


def getattr_on_path_object(path):
    return getattr(pathlib.Path(path), "read" + "_text")()


def getattr_on_handle(path):
    handle = open(path)
    reader = getattr(handle, "read")  # noqa: B009
    return reader()


def getattr_on_plain_value(text):
    return getattr(text, "upper")()


def getattr_two_steps(path):
    module = getattr(__import__("os"), "path")  # noqa: B009
    return module


def handle_method_taken_without_call(path):
    handle = open(path)
    reader = handle.read
    return reader()


def sets_a_variable(name):
    os.environ["UNFURL_SPEC_PROBE"] = name


def sets_and_removes_a_variable(name):
    os.environ[name] = "1"
    del os.environ[name]


def appends_to_a_variable():
    os.environ["UNFURL_SPEC_PROBE"] += "x"


class EnvironWriteTest(unittest.TestCase):
    def test_assignment_to_os_environ_is_an_env_write(self) -> None:
        # before: the store was ignored: the plan was `pure` and `settled`
        plan = plan_of(sets_a_variable, {"name": "n"})
        self.assertEqual([(n.cls, n.op, n.obj) for n in plan.nodes], [("env", "write", "UNFURL_SPEC_PROBE")])
        self.assertTrue(plan.settled)

    def test_del_is_a_write_as_well(self) -> None:
        plan = plan_of(sets_and_removes_a_variable, {"name": "NAME"})
        self.assertEqual([(n.cls, n.op, n.obj) for n in plan.nodes], [("env", "write", "NAME")] * 2)

    def test_augmented_assignment_reads_and_writes(self) -> None:
        plan = plan_of(appends_to_a_variable, {})
        self.assertEqual([(n.op) for n in plan.nodes], ["read", "write"])


class GetattrTest(unittest.TestCase):
    def test_known_module_and_name_is_the_function(self) -> None:
        # before: opaque call "watched at run time", plan `pure` and `settled`
        plan = plan_of(getattr_remove, {"path": A_TXT})
        self.assertEqual([(n.cls, n.op, n.obj) for n in plan.nodes], [("file", "delete", A_TXT)])
        self.assertTrue(plan.settled)
        self.assertEqual(plan.gaps, [])

    def test_name_from_an_argument_is_known_too(self) -> None:
        plan = plan_of(getattr_remove_name_from_argument, {"path": A_TXT, "name": "remove"})
        self.assertEqual([(n.op, n.obj) for n in plan.nodes], [("delete", A_TXT)])
        plan = plan_of(getattr_remove_name_from_argument, {"path": A_TXT, "name": "rmdir"})
        self.assertEqual([(n.op, n.obj) for n in plan.nodes], [("delete", A_TXT)])

    def test_a_name_that_is_not_a_function_of_the_module_is_unknown_and_calling_it_is_a_gap(self) -> None:
        plan = plan_of(getattr_remove_name_from_argument, {"path": A_TXT, "name": "getcwd"})
        self.assertEqual(plan.nodes, [])
        plan = plan_of(getattr_remove_name_from_argument, {"path": A_TXT, "name": "no_such"})
        self.assertTrue(plan.gaps)
        self.assertFalse(plan.settled)

    def test_default(self) -> None:
        plan = plan_of(getattr_with_default_present, {"path": A_TXT})
        self.assertEqual([(n.op, n.obj) for n in plan.nodes], [("delete", A_TXT)])
        plan = plan_of(getattr_with_default_missing, {"path": A_TXT})
        self.assertEqual(plan.nodes, [])
        self.assertEqual(plan.gaps, [])
        self.assertTrue(plan.pure)

    def test_unknown_name_gives_unknown_and_calling_it_is_a_gap(self) -> None:
        plan = plan_of(unknown_callee, {"path": A_TXT})
        self.assertTrue(plan.gaps)
        self.assertFalse(plan.settled)

    def test_attribute_of_a_path_object(self) -> None:
        plan = plan_of(getattr_on_path_object, {"path": A_TXT})
        self.assertEqual([(n.cls, n.op, n.obj) for n in plan.nodes], [("file", "read", A_TXT)])

    def test_method_of_an_open_handle(self) -> None:
        for fn in (getattr_on_handle, handle_method_taken_without_call):
            with self.subTest(fn=fn.__name__):
                plan = plan_of(fn, {"path": A_TXT})
                self.assertEqual([(n.cls, n.op, n.obj) for n in plan.nodes], [("file", "read", A_TXT)])
                self.assertEqual(plan.gaps, [])

    def test_method_of_a_plain_value(self) -> None:
        plan = plan_of(getattr_on_plain_value, {"text": "ab"})
        self.assertEqual(plan.returned, Known("AB", frozenset({"arg:text"})))


# =========================================================================== functools.partial
def partial_open(path):
    return functools.partial(open, path)().read()


def partial_of_partial(path, mode):
    base = functools.partial(open, mode=mode)
    return base(path).read()


def partial_of_local(path):
    def reader(p, suffix):
        return open(p + suffix).read()

    return functools.partial(reader, path)(".txt")


def partial_with_unknown_function(path):
    func = getattr(os, open(path).read())
    return functools.partial(func, path)()


def partial_passed_on(paths):
    return list(map(functools.partial(open, mode="r"), paths))


def partial_object_from_a_global(path):
    return READ_A()


READ_A = functools.partial(open, "/tmp/unfurl-robust/global-a.txt")


class PartialTest(unittest.TestCase):
    def test_partial_of_open_is_a_read(self) -> None:
        # before: `pure` and `settled`
        plan = plan_of(partial_open, {"path": A_TXT})
        self.assertEqual([(n.cls, n.op, n.obj) for n in plan.nodes], [("file", "read", A_TXT)])
        self.assertEqual(plan.gaps, [])

    def test_keywords_given_to_the_partial_reach_the_call(self) -> None:
        plan = plan_of(partial_of_partial, {"path": A_TXT, "mode": "w"})
        self.assertEqual([(n.op, n.obj) for n in plan.nodes], [("write", A_TXT)])

    def test_partial_of_a_local_function_is_followed(self) -> None:
        plan = plan_of(partial_of_local, {"path": A_TXT})
        self.assertEqual([(n.op, n.obj) for n in plan.nodes], [("read", A_TXT + ".txt")])
        self.assertTrue(plan.settled)

    def test_a_partial_of_an_unknown_function_is_a_gap(self) -> None:
        plan = plan_of(partial_with_unknown_function, {"path": A_TXT})
        self.assertTrue(plan.gaps)
        self.assertFalse(plan.settled)

    def test_a_partial_handed_to_an_unmodelled_call_is_a_gap(self) -> None:
        plan = plan_of(partial_passed_on, {"paths": [A_TXT]})
        self.assertTrue(plan.gaps)
        self.assertFalse(plan.settled)

    def test_a_partial_object_from_a_global_is_followed(self) -> None:
        plan = plan_of(partial_object_from_a_global, {"path": "x"})
        self.assertEqual([(n.op, n.obj) for n in plan.nodes], [("read", "/tmp/unfurl-robust/global-a.txt")])


# =========================================================================== per-item origins of list displays
def echo_with_argument(who):
    return subprocess.run(["/bin/echo", who])


def program_from_argument(program):
    return subprocess.run([program, "-n"])


def program_from_tuple(who):
    return subprocess.run(("/bin/echo", who))


def program_from_spread(who):
    base = ["/bin/echo"]
    return subprocess.run([*base, who])


def returns_list(first, second):
    return ["fixed", first, second.upper()]


class PartsTest(unittest.TestCase):
    def test_known_list_keeps_the_origin_of_each_item(self) -> None:
        plan = plan_of(returns_list, {"first": "a", "second": "b"})
        value = plan.returned
        assert isinstance(value, Known)
        self.assertEqual(value.value, ["fixed", "a", "B"])
        self.assertEqual(value.origin, frozenset({"arg:first", "arg:second"}))
        self.assertIsNotNone(value.parts)
        self.assertEqual([p.value for p in value.parts], ["fixed", "a", "B"])
        self.assertEqual([sorted(p.origin) for p in value.parts], [[], ["arg:first"], ["arg:second"]])

    def test_parts_do_not_leak_into_derived_values(self) -> None:
        def derived(first):
            items = ["fixed", first]
            return items + ["more"]

        plan = plan_of(derived, {"first": "a"})
        assert isinstance(plan.returned, Known)
        self.assertIsNone(plan.returned.parts)

    def test_parts_are_not_part_of_equality(self) -> None:
        self.assertEqual(Known(["a"], frozenset(), (Known("a"),)), Known(["a"]))

    def test_program_fixed_by_the_tool_is_chosen_by_the_tool(self) -> None:
        # before: `chosen by caller`, because the origin of the whole list was attached to the program
        for fn, args in ((echo_with_argument, {"who": "w"}), (program_from_tuple, {"who": "w"}), (program_from_spread, {"who": "w"})):
            with self.subTest(fn=fn.__name__):
                plan = plan_of(fn, args)
                self.assertEqual([(n.cls, n.op, n.obj, n.kind) for n in plan.nodes], [("proc", "exec", ECHO, "opaque")])
                self.assertEqual(plan.nodes[0].source, "tool")

    def test_program_named_by_the_caller_is_chosen_by_the_caller(self) -> None:
        plan = plan_of(program_from_argument, {"program": "/bin/echo"})
        self.assertEqual(plan.nodes[0].source, "caller")
        self.assertEqual(plan.nodes[0].arg, "program")

    def test_list_with_an_unknown_item_still_names_the_program(self) -> None:
        def tool(path):
            text = open(path).read()
            return subprocess.run(["/bin/echo", text])

        plan = plan_of(tool, {"path": A_TXT})
        self.assertEqual([(n.op, n.obj, n.source) for n in plan.nodes if n.cls == "proc"], [("exec", ECHO, "tool")])



class ExpectedFailureSanityTest(unittest.TestCase):
    """Keeps the helper honest: a settled plan that misses an operation must fail the check."""

    def test_assert_sound_detects_a_miss(self) -> None:
        # `word_count` is pure; claiming that it reads a file must trip the check.
        with self.assertRaises(AssertionError):
            _assert_sound(self, tools.word_count, {"text": "a"}, {Op("file", "read", A_TXT)})

    def test_assert_sound_detects_a_settled_plan_that_misses_an_operation(self) -> None:
        with self.assertRaises(AssertionError):
            _assert_sound(self, tools.read_file, {"path": A_TXT}, {Op("file", "delete", A_TXT)}, pure_ok=True)


if __name__ == "__main__":
    unittest.main()
