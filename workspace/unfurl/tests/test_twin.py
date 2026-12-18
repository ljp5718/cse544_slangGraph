"""The twin of a function (twin.py).

A twin is the tool's own code with a stop at every call, subscript, loop and comprehension. These tests check, with no
execution plane at all, that it is the same function until something is listening, that its places are exactly the
analysis's `Site`s, and that nothing Python can do in a tool body changes under the rewrite.
"""

from __future__ import annotations

import asyncio
import functools
import importlib.util
import linecache
import operator
import os
import pathlib
import re
import shutil
import sys
import tempfile
import textwrap
import unittest
from unittest import mock

from unfurl import specialize, twin
from unfurl.tests.tool_cases import CASES, load_tools, public_functions

# --------------------------------------------------------------------------- tools to twin
COUNTER = 0
LIMIT = 3


def nested_calls(path: str, names: list[str]) -> list[str]:
    """Calls on calls, a helper function defined inside, and a comprehension: the shape of a real tool."""

    def shout(text: str) -> str:
        return os.path.basename(text).upper()

    out = [shout(n) + "!" for n in names if n]
    out.append(os.path.basename(path).upper())
    return out


def uses_global(step: int) -> int:
    global COUNTER
    COUNTER += step
    return COUNTER + LIMIT


def make_counter(start: int):
    total = start

    def bump(by: int) -> int:
        nonlocal total
        total += by
        return total

    def peek() -> int:
        return total

    return bump, peek


def loops(items: list[int]) -> list:
    seen = []
    for item in items:
        if item < 0:
            continue
        if item > 10:
            break
        seen.append(item)
    else:
        seen.append("end")
    n = 0
    while n < 3:
        n += 1
        if n == 5:
            break
    else:
        seen.append(f"n={n}")
    pairs = [(a, b) for a in items for b in items if a < b]
    return [seen, pairs, {k: v for k, v in zip("ab", items)}, {x % 2 for x in items}, sum(x for x in items)]


def with_and_try(path: str, text: str) -> list[str]:
    log = []
    try:
        with open(path, "w") as handle:
            handle.write(text)
        with open(path) as handle:
            log.append(handle.read())
        raise ValueError("boom")
    except ValueError as exc:
        log.append(str(exc))
    finally:
        log.append("finally")
    return log


def many_forms(base: str, data: dict) -> list:
    """Starred calls, keyword spread, slices, `in`, `del`, subscript stores and in-place operators on subscripts."""
    first, *rest = [1, 2, 3, 4]
    joined = "/".join([base, *map(str, rest)])
    options = {"sep": ","}
    text = ",".join(["a", "b"]) + str(len(data), ) + os.path.join("x", *["y", "z"])
    data["k"] = 1
    data["k"] += 4
    data["list"] = [10, 20, 30, 40]
    data["list"][1:3] = [0]
    del data["gone"]
    inside = "k" in data
    outside = "q" not in data
    window = data["list"][::2], data["list"][-2:], first
    a = b = data["k"]
    data["x"], data["y"] = 7, 8
    return [joined, options, text, inside, outside, window, a, b, sorted(data.items())]


def kitchen_sink(data: dict, items: list[int]) -> list:
    """Most of what a tool body can contain, once."""
    out = []

    def nested(a: list[int], b: dict[str, int] = {}) -> list[int]:  # annotations are left as written
        return a[::-1]

    out.append(nested(items))

    class Local:
        z = len(items)

        def m(self):
            return self.z + len([1, 2])

    out.append(Local().m())
    if (n := len(items)) > 1:
        out.append(f"{n}:{max(items)}")
    scale = lambda x, y=len(items): x + y  # noqa: E731
    out.append(scale(1))
    match items:
        case [first, *rest] if len(rest) > 0:
            out.append(first + len(rest))
        case _:
            out.append(None)
    out.append(1 < len(items) in [3, 4])
    data["a"], data["b"] = 1, 2
    (data["c"], *data["d"]) = (3, 4)
    for data["e"] in range(2):
        pass
    tmp = [1, 2, 3]
    other = 5
    del tmp[0], other
    with open(os.devnull) as one, open(os.devnull) as two:
        out.append(one.read() + two.read())
    lazy = (len(str(i)) for i in items)
    out.append(sum(lazy))
    out.append([[y for y in range(x)] for x in items if x % 2])
    try:
        raise ExceptionGroup("g", [ValueError(1)])
    except* ValueError as group:
        out.append(len(group.exceptions))
    tmp[0:1] = [9, 9]
    tmp[1] += 1
    tmp[1] <<= 2
    table = {"k": [1]}
    table["k"] += [2]
    out.append((tmp, table, sorted(data)))
    out.append(sorted(locals()))  # the names the rewrite adds are not in it
    return out


def reads_environ(name: str) -> str:
    if name in os.environ:
        return os.environ[name]
    return os.environ.get("UNFURL_TWIN_PROBE_ABSENT", "default")


def sets_environ(name: str, value: str) -> str:
    os.environ[name] = value
    del os.environ[name]
    return "done"


def with_eval(x: int) -> int:
    y = 2
    return eval("x + y") + len(locals()) + len(vars()) + len(dir())


def a_generator(n: int):
    for i in range(n):
        yield i


async def an_async_tool(path: str, names: list[str]) -> list[str]:
    async def helper(n: str) -> str:
        return os.path.basename(n)

    async def numbers():
        for i in range(3):
            yield i

    out = [await helper(n) for n in names]
    out += [i async for i in numbers()]
    async for i in numbers():
        out.append(i)
    with open(path, "w") as handle:
        handle.write("x")
    return out


class Base:
    def __init__(self) -> None:
        self.__secret = "s"
        self.trail = ["base"]

    def describe(self) -> str:
        return f"{self.__secret}:{','.join(self.trail)}"


class Child(Base):
    def __init__(self) -> None:
        super().__init__()
        self.__mine = "m"
        self.trail.append("child")

    def describe(self) -> str:
        return super().describe() + "|" + self.__mine + "|" + str(len([x for x in self.trail]))


def logged(f):
    @functools.wraps(f)
    def wrapper(*args, **kwargs):
        wrapper.calls += 1
        return f(*args, **kwargs)

    wrapper.calls = 0
    return wrapper


@logged
def decorated(name: str) -> str:
    return os.path.basename(name).upper() + str(len(name))


@logged
def decorated_failing(name: str) -> str:
    raise KeyError(os.path.basename(name))


def recursive(n: int) -> int:
    return 1 if n <= 0 else n * recursive(n - 1)


def with_defaults(a, b=len("xyz"), *rest, key: int = os.getpid() * 0 + 5, **extra) -> tuple:
    return a, b, rest, key, extra


# --------------------------------------------------------------------------- a listener that only records
class Recorder:
    """A stand-in for an execution: every stop is recorded, nothing is changed."""

    def __init__(self) -> None:
        self.keys: list[tuple] = []
        self.names: list[str] = []

    def at(self, key, fn, /, *args, **kwargs):
        self.keys.append(key)
        self.names.append(getattr(fn, "__name__", repr(fn)))
        return fn(*args, **kwargs)

    def each(self, key, iterable):
        return iterable

    aeach = each

    def loop(self, key):
        return twin._NULL_LOOP


def recorded(fn, *args, **kwargs):
    recorder = Recorder()
    token = twin.CURRENT.set(recorder)
    try:
        with twin.running_as_twin(fn):
            return fn(*args, **kwargs), recorder
    finally:
        twin.CURRENT.reset(token)


class _CleanGlobals(unittest.TestCase):
    def setUp(self) -> None:
        global COUNTER
        COUNTER = 0


# --------------------------------------------------------------------------- positions
class Positions(unittest.TestCase):
    def test_the_twin_stops_exactly_at_the_sites_the_analysis_names(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.realpath(os.path.join(tmp, "a.txt"))
            S = specialize.analyse(with_and_try, {"path": path, "text": "hi"}, {})
            sites = {(a.where.site.line, a.where.site.col, a.where.site.end_line, a.where.site.end_col) for a in S.accesses}
            self.assertGreaterEqual(len(sites), 2)
            _, recorder = recorded(with_and_try, path, "hi")
        self.assertTrue(sites <= set(recorder.keys), sites - set(recorder.keys))

    def test_a_key_is_what_a_site_is(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.realpath(os.path.join(tmp, "a.txt"))
            S = specialize.analyse(with_and_try, {"path": path, "text": "hi"}, {})
        site = S.accesses[0].where.site
        source, start = __import__("inspect").getsourcelines(with_and_try)
        line = source[site.line - start]
        self.assertEqual(line[site.col : site.end_col], "open(path, \"w\")")
        self.assertEqual(site.line, site.end_line)

    def test_two_calls_that_start_at_one_column_have_two_keys(self) -> None:
        _, recorder = recorded(nested_calls, "/x/a.txt", [])
        by_start: dict = {}
        for key in recorder.keys:
            by_start.setdefault(key[:2], set()).add(key)
        self.assertTrue(any(len(keys) > 1 for keys in by_start.values()))  # `os.path.basename(path).upper()`

    def test_lines_are_file_lines_and_a_traceback_names_the_original_line(self) -> None:
        def raiser():
            return decorated_failing("/x/y")

        try:
            with twin.running_as_twin(decorated_failing):
                raiser()
        except KeyError:
            frame = sys.exc_info()[2]
            while frame.tb_next is not None:
                frame = frame.tb_next
            self.assertEqual(frame.tb_frame.f_code.co_name, "decorated_failing")
            source = linecache.getlines(frame.tb_frame.f_code.co_filename)
            self.assertIn("raise KeyError(os.path.basename(name))", source[frame.tb_lineno - 1])

    def test_the_twin_keeps_the_names_and_the_first_line(self) -> None:
        made = twin.twin_of(nested_calls)
        self.assertEqual(made.__name__, "nested_calls")
        self.assertEqual(made.__code__.co_qualname, nested_calls.__code__.co_qualname)
        self.assertEqual(made.__code__.co_firstlineno, nested_calls.__code__.co_firstlineno)
        self.assertEqual(made.__code__.co_freevars, nested_calls.__code__.co_freevars)
        self.assertIs(made.__globals__, nested_calls.__globals__)


# --------------------------------------------------------------------------- the same function
class PassThrough(_CleanGlobals):
    """With no call in progress, and with a listener that changes nothing, the twin is the function."""

    def check(self, fn, *args, **kwargs):
        before = COUNTER
        expected = fn(*args, **kwargs)
        counter = COUNTER
        globals()["COUNTER"] = before
        plain = twin.twin_of(fn)(*args, **kwargs)
        self.assertEqual(plain, expected)
        self.assertEqual(COUNTER, counter)
        globals()["COUNTER"] = before
        listened, recorder = recorded(fn, *args, **kwargs)
        self.assertEqual(listened, expected)
        self.assertEqual(COUNTER, counter)
        return recorder

    def test_calls_comprehensions_and_a_nested_helper(self) -> None:
        recorder = self.check(nested_calls, "/p/q.txt", ["a", "", "bc"])
        self.assertIn("shout", recorder.names)
        self.assertIn("upper", recorder.names)

    def test_global(self) -> None:
        self.check(uses_global, 4)

    def test_closure_and_nonlocal(self) -> None:
        bump, peek = make_counter(10)
        tbump, tpeek = twin.twin_of(bump), twin.twin_of(peek)  # one twin per function, over the function's own cells
        self.assertEqual(tbump(5), 15)
        self.assertEqual(peek(), 15)  # `nonlocal` writes the original's cell
        self.assertEqual(tpeek(), 15)
        with twin.running_as_twin(bump):
            self.assertEqual(bump(1), 16)
        self.assertEqual(bump(1), 17)
        other, _ = make_counter(100)  # the same code object, another cell
        self.assertEqual(twin.twin_of(other)(1), 101)

    def test_for_and_while_with_break_continue_else(self) -> None:
        self.check(loops, [1, 2, 3])
        self.check(loops, [1, -2, 30, 3])
        self.check(loops, [])

    def test_with_try_except_finally(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self.check(with_and_try, os.path.join(tmp, "f.txt"), "text")

    def test_every_form_of_call_and_subscript(self) -> None:
        def data():
            return {"gone": 0}

        expected = many_forms("/base", data())
        self.assertEqual(twin.twin_of(many_forms)("/base", data()), expected)
        self.assertEqual(recorded(many_forms, "/base", data())[0], expected)

    def test_most_of_what_a_tool_body_can_contain(self) -> None:
        recorder = self.check(kitchen_sink, {}, [1, 2, 3])
        self.assertIn("len", recorder.names)
        self.assertIn("setitem", recorder.names)  # also through tuple targets
        self.assertIn("getitem", recorder.names)

    def test_environment_reads_and_writes(self) -> None:
        with mock.patch.dict(os.environ, {"UNFURL_TWIN_PROBE": "yes"}):
            self.assertEqual(self.check(reads_environ, "UNFURL_TWIN_PROBE").names.count("getitem"), 1)
            self.check(reads_environ, "UNFURL_TWIN_NO_SUCH")
            recorder = self.check(sets_environ, "UNFURL_TWIN_PROBE2", "v")
        self.assertEqual(recorder.names, ["setitem", "delitem"])
        self.assertNotIn("UNFURL_TWIN_PROBE2", os.environ)

    def test_a_membership_test_goes_through_contains_with_its_operands_in_order(self) -> None:
        with mock.patch.dict(os.environ, {"UNFURL_TWIN_PROBE": "yes"}):
            _, recorder = recorded(reads_environ, "UNFURL_TWIN_PROBE")
        self.assertIn("contains", recorder.names)

    def test_eval_and_frame_functions_see_the_tools_own_frame(self) -> None:
        self.check(with_eval, 5)

    def test_defaults_keywords_and_a_recursive_call(self) -> None:
        self.check(with_defaults, 1)
        self.check(with_defaults, 1, 2, 3, key=9, other=1)
        self.check(recursive, 5)
        self.assertEqual(twin.twin_of(recursive)(4), 24)  # the recursion goes to the module's own name

    def test_methods_keep_zero_argument_super_and_private_names(self) -> None:
        child = Child()
        expected = child.describe()
        self.assertEqual(expected, "s:base,child|m|2")
        with twin.running_as_twin(Child.describe), twin.running_as_twin(Base.describe):
            listener = Recorder()
            token = twin.CURRENT.set(listener)
            try:
                self.assertEqual(Child().describe(), expected)
            finally:
                twin.CURRENT.reset(token)
        self.assertIn("describe", listener.names)  # the `super().describe()` call is a stop
        self.assertEqual(twin.twin_of(child.describe)(child), expected)  # a bound method: its function


class Rewrites(unittest.TestCase):
    def test_a_loop_is_a_with_around_a_for(self) -> None:
        listener = mock.MagicMock()
        listener.loop.return_value.__enter__.return_value = listener.loop.return_value
        listener.loop.return_value.each.side_effect = lambda it: it
        listener.at.side_effect = lambda key, fn, *a, **k: fn(*a, **k)
        token = twin.CURRENT.set(listener)
        try:
            with twin.running_as_twin(loops):
                loops([1, 2])
        finally:
            twin.CURRENT.reset(token)
        self.assertEqual(listener.loop.call_count, 2 + 0)  # one `for`, one `while`; the comprehensions use `each`
        self.assertEqual(listener.loop.return_value.each.call_count, 1)
        self.assertGreaterEqual(listener.loop.return_value.tick.call_count, 1)
        self.assertGreaterEqual(listener.each.call_count, 4)  # four comprehension iterables, the second one nested

    def test_the_dispatcher_passes_everything_through_with_nothing_running(self) -> None:
        self.assertIsNone(twin.CURRENT.get())
        self.assertEqual(twin.DISPATCH.at((1, 2, 3, 4), max, 1, 5), 5)
        self.assertEqual(twin.DISPATCH.at((1, 2, 3, 4), operator.getitem, [1, 2], 1), 2)
        marker = [1, 2]
        self.assertIs(twin.DISPATCH.each((1, 2, 3, 4), marker), marker)
        with twin.DISPATCH.loop((1, 2, 3, 4)) as loop:
            self.assertTrue(loop.tick())
            self.assertIs(loop.each(marker), marker)

    def test_the_two_names_are_installed_once_in_the_tools_module(self) -> None:
        twin.twin_of(nested_calls)
        self.assertIs(nested_calls.__globals__["__unfurl__"], twin.DISPATCH)
        self.assertIs(nested_calls.__globals__["__unfurl_op__"], twin.OPS)
        self.assertIs(twin.OPS.getitem, operator.getitem)  # the catalogue finds the environment by this object

    def test_the_code_is_built_once_per_code_object(self) -> None:
        self.assertIs(twin.twin_code(nested_calls), twin.twin_code(nested_calls))
        first, second = make_counter(1)[0], make_counter(2)[0]
        self.assertIsNot(first, second)
        self.assertIs(twin.twin_code(first), twin.twin_code(second))


# --------------------------------------------------------------------------- decorators
class Decorated(unittest.TestCase):
    def test_the_decorator_runs_once_and_the_code_is_back_afterwards(self) -> None:
        original = twin._inner(decorated).__code__
        before = decorated.calls
        listener = Recorder()
        token = twin.CURRENT.set(listener)
        try:
            with twin.running_as_twin(decorated):
                self.assertIsNot(twin._inner(decorated).__code__, original)
                self.assertEqual(decorated("/x/abc.txt"), "ABC.TXT10")
        finally:
            twin.CURRENT.reset(token)
        self.assertEqual(decorated.calls, before + 1)
        self.assertIs(twin._inner(decorated).__code__, original)
        self.assertIn("basename", listener.names)
        self.assertEqual(decorated("/x/ghi.txt"), "GHI.TXT10")

    def test_the_code_is_restored_after_an_error(self) -> None:
        original = twin._inner(decorated_failing).__code__
        with self.assertRaises(KeyError):
            with twin.running_as_twin(decorated_failing):
                decorated_failing("/x/boom")
        self.assertIs(twin._inner(decorated_failing).__code__, original)
        with self.assertRaises(RuntimeError):
            with twin.running_as_twin(decorated_failing):
                raise RuntimeError("an error in the block itself")
        self.assertIs(twin._inner(decorated_failing).__code__, original)

    def test_a_nested_use_swaps_once_and_restores_at_the_outermost_exit(self) -> None:
        original = twin._inner(decorated).__code__
        with twin.running_as_twin(decorated):
            swapped = twin._inner(decorated).__code__
            with twin.running_as_twin(decorated):
                self.assertIs(twin._inner(decorated).__code__, swapped)
            self.assertIs(twin._inner(decorated).__code__, swapped)
        self.assertIs(twin._inner(decorated).__code__, original)

    def test_the_twin_of_a_decorated_function_is_made_from_the_function_under_the_decorator(self) -> None:
        self.assertEqual(twin.twin_of(decorated)("/a/b"), "B4")


# --------------------------------------------------------------------------- async and generators
class AsyncAndGenerators(unittest.TestCase):
    def test_an_async_tool_has_its_calls_rewritten_and_its_awaits_left_alone(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "o.txt")
            expected = asyncio.run(an_async_tool(path, ["/a/b", "/c/d"]))
            os.remove(path)
            listener = Recorder()

            async def go():
                token = twin.CURRENT.set(listener)
                try:
                    with twin.running_as_twin(an_async_tool):
                        return await an_async_tool(path, ["/a/b", "/c/d"])
                finally:
                    twin.CURRENT.reset(token)

            self.assertEqual(asyncio.run(go()), expected)
            self.assertEqual(pathlib.Path(path).read_text(), "x")
        self.assertIn("open", listener.names)
        self.assertIn("helper", listener.names)

    def test_a_generator_tool_cannot_be_twinned(self) -> None:
        with self.assertRaises(twin.TwinError):
            twin.twin_of(a_generator)
        with self.assertRaises(twin.TwinError):
            with twin.running_as_twin(a_generator):
                pass
        self.assertEqual(list(a_generator(3)), [0, 1, 2])  # and nothing was changed

    def test_a_generator_nested_in_a_tool_is_left_without_pass_counters(self) -> None:
        def tool() -> list:
            def gen():
                for i in range(3):
                    yield os.path.basename(str(i))

            return list(gen())

        self.assertEqual(recorded(tool)[0], ["0", "1", "2"])


# --------------------------------------------------------------------------- the source must still match
class Staleness(unittest.TestCase):
    def setUp(self) -> None:
        self.folder = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.folder, ignore_errors=True)

    def load(self, name: str, body: str):
        path = self.folder / f"{name}.py"
        path.write_text(textwrap.dedent(body))
        spec = importlib.util.spec_from_file_location(name, path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        self.addCleanup(sys.modules.pop, name, None)
        spec.loader.exec_module(module)
        return path, module

    def test_a_file_that_changed_after_the_import_is_refused(self) -> None:
        path, module = self.load("stale_two", """
            import os

            def tool(p):
                return os.path.splitext(p)[0]
        """)
        path.write_text(textwrap.dedent("""
            import os

            def tool(p):
                return os.path.dirname(p)
        """))
        linecache.checkcache(str(path))
        with self.assertRaises(twin.TwinError):
            twin.twin_of(module.tool)
        with self.assertRaises(twin.TwinError):  # the failure is remembered, and the function is untouched
            with twin.running_as_twin(module.tool):
                pass
        self.assertEqual(module.tool("/a/b.c"), "/a/b")

    def test_a_file_that_is_unchanged_is_twinned(self) -> None:
        _, module = self.load("stale_one", """
            import os

            def tool(p):
                return os.path.basename(p)
        """)
        self.assertEqual(twin.twin_of(module.tool)("/a/b"), "b")

    def test_a_function_with_no_source_is_refused(self) -> None:
        namespace: dict = {}
        exec("def tool(p):\n    return p\n", namespace)  # noqa: S102 - the test's own text
        with self.assertRaises(twin.TwinError):
            twin.twin_of(namespace["tool"])
        with self.assertRaises(twin.TwinError):
            twin.twin_of(len)

    def test_a_lambda_cannot_be_twinned_alone(self) -> None:
        with self.assertRaises(twin.TwinError):
            twin.twin_of(lambda p: p)

    def test_module_level_imports_do_not_make_a_recompilation_differ(self) -> None:
        _, module = self.load("imports_one", """
            import os
            import os.path as osp
            from shutil import copy

            def tool(p):
                return os.path.basename(p) + osp.dirname(p) + str(copy.__name__)
        """)
        self.assertEqual(twin.twin_of(module.tool)("/a/b"), "b/acopy")


# --------------------------------------------------------------------------- every example tool
class ExampleTools(unittest.TestCase):
    """The twin, with nothing listening, does what each tool in `examples/tools.py` does: same value, same files."""

    @staticmethod
    def _tidy(base: pathlib.Path, text: str) -> str:
        return text.replace(str(base), "BASE")

    def snapshot(self, base: pathlib.Path) -> dict:
        out = {}
        for path in sorted(base.rglob("*")):
            name = re.sub(r"tmp[a-z0-9_]{8}", "tmpX", str(path.relative_to(base)))
            out[name] = path.read_bytes().replace(str(base).encode(), b"BASE") if path.is_file() else None
        return out

    def once(self, case, how: str):
        base = pathlib.Path(os.path.realpath(tempfile.mkdtemp(prefix="unfurl-twin-")))
        self.addCleanup(shutil.rmtree, base, ignore_errors=True)
        fn = getattr(load_tools(base), case.tool)
        case.setup(base)
        args = case.args(base)
        patches = {k: v for k, v in case.env.items() if v is not None}
        with mock.patch.dict(os.environ, patches):
            for key in (k for k, v in case.env.items() if v is None):
                os.environ.pop(key, None)
            try:
                if how == "plain":
                    value = fn(**args)
                else:
                    with twin.running_as_twin(fn):
                        value = fn(**args)
            except Exception as exc:  # noqa: BLE001 - compared with the other run's
                value = ("raised", type(exc).__name__, self._tidy(base, str(exc)))
        if isinstance(value, str):
            value = self._tidy(base, value)
        elif isinstance(value, list):
            value = [self._tidy(base, v) if isinstance(v, str) else v for v in value]
        return value, self.snapshot(base)

    def test_every_tool_and_every_case(self) -> None:
        for case in CASES:
            with self.subTest(tool=case.tool, case=case.label):
                self.assertEqual(self.once(case, "twin"), self.once(case, "plain"))

    def test_every_example_tool_has_at_least_two_cases(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            names = public_functions(load_tools(pathlib.Path(os.path.realpath(tmp))))
        counts = {name: sum(1 for case in CASES if case.tool == name) for name in names}
        self.assertFalse({n: c for n, c in counts.items() if c < 2}, "tools with fewer than two argument sets")
        self.assertFalse({case.tool for case in CASES} - set(names), "cases for tools that do not exist")

    def test_every_tool_can_be_twinned(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tools = load_tools(pathlib.Path(os.path.realpath(tmp)))
            names = [n for n, f in vars(tools).items() if callable(f) and getattr(f, "__module__", "") == tools.__name__]
            self.assertGreater(len(names), 30)
            for name in names:
                with self.subTest(tool=name):
                    twin.twin_code(getattr(tools, name))


if __name__ == "__main__":
    unittest.main()
