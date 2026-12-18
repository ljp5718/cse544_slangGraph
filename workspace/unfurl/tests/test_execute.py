"""The execution plane (execute.py): it performs every access, in the tool's own order, and nothing else does.

The decision plane is a fake here: `FakeLoop.reached` acquires from a set (or everything) or raises `Refused`, and
`FakeLoop.result` records the order of what was performed. The analysis is the real one (`specialize.analyse`).
"""

from __future__ import annotations

import ast
import asyncio
import functools
import os
import pathlib
import re
import shutil
import tempfile
import textwrap
import unittest
from collections.abc import Callable
from dataclasses import replace
from unittest import mock

from unfurl import catalog, execute, specialize, twin
from unfurl.records import Access, Analysis, Refused, Result, Site, Where
from unfurl.tests.tool_cases import CASES, load_tools


# --------------------------------------------------------------------------- the stand-in for the decision plane
class FakeLoop:
    """`reached` says go to what is in `allowed` (everything if it is `None`), and raises `Refused` to anything else."""

    def __init__(self, allowed: set | None = None, refuse: Callable[[Access], bool] | None = None) -> None:
        self.allowed = allowed
        self.refuse = refuse
        self.during: Callable[[], None] | None = None  # runs inside `reached`, as the decision plane's analysis would
        self.log: list[tuple] = []  # ("reached" | "result", action, resource, where)

    def reached(self, access: Access, held: object = None) -> None:
        """`held` is what the stop holds for a path (decision 40); the stand-in does not look at it."""
        self.log.append(("reached", access.action, str(access.resource), access.where))
        if self.during is not None:
            self.during()
        if self.refuse is not None and self.refuse(access):
            raise Refused(f"no to {access}")
        if self.allowed is not None and (access.action, str(access.resource)) not in self.allowed:
            raise Refused(f"no permit for {access}")

    def result(self, access: Access, result: Result) -> None:
        self.log.append(("result", access.action, str(access.resource), access.where))

    def where(self, kind: str) -> list[Where]:
        return [entry[3] for entry in self.log if entry[0] == kind]

    def names(self, kind: str) -> list[str]:
        return [entry[2] for entry in self.log if entry[0] == kind]


# --------------------------------------------------------------------------- the tools
def tool_pinned(path: str, out: str) -> str:
    mode = os.environ.get("UNFURL_EX_MODE", "none")
    with open(path) as handle:
        text = handle.read()
    with open(out, "w") as target:
        target.write(mode + ":" + text)
    return type(handle).__name__ + ":" + os.path.basename(handle.name) + ":" + handle.mode


def tool_binary(path: str) -> str:
    with open(path, "rb") as handle:
        data = handle.read()
    return type(handle).__name__ + ":" + data.decode()


def tool_refused(a: str, b: str, c: str, trail: list) -> str:
    try:
        with open(a, "w") as handle:
            handle.write("1")
        trail.append("a done")
        with open(b, "w") as handle:
            handle.write("2")
        trail.append("b done")
    except Exception:  # noqa: BLE001 - a refusal is not an `Exception`
        trail.append("except")
        with open(c, "w") as handle:
            handle.write("caught")
    finally:
        trail.append("finally")
        with open(c, "w") as handle:
            handle.write("finally")
    return "end"


def tool_missing(path: str, seen: list) -> str:
    try:
        open(path)
    except FileNotFoundError as exc:
        seen.append(exc)
        return "missing"
    return "present"


def tool_unhandled(path: str) -> str:
    with open(path) as handle:
        return handle.read()


def tool_order(a: str, b: str, c: str) -> str:
    with open(a, "w") as handle:
        handle.write("a")
    with open(b, "w") as handle:
        handle.write("b")
    with open(c, "w") as handle:
        handle.write("c")
    return "ok"


def tool_places(path: str) -> int:
    name = os.path.basename(path)
    size = len(name) + len(str(path).upper())
    with open(path) as handle:
        text = handle.read()
    return size + len(text)


def tool_writes_unlisted(path: str) -> str:
    with open(path, "w") as handle:
        handle.write("x")
    return "wrote"


def tool_loops(base: str, names: list) -> list:
    out = []
    for name in names:
        with open(os.path.join(base, name)) as handle:
            out.append(handle.read())
    texts = [pathlib.Path(os.path.join(base, name)).read_text() for name in names]
    i = 0
    while i < len(names):
        with open(os.path.join(base, names[i])) as handle:
            out.append(handle.read())
        i += 1
    return out + texts


def tool_nested(base: str, outer: list, inner: list) -> int:
    count = 0
    for a in outer:
        for b in inner:
            count += len(pathlib.Path(os.path.join(base, a + b)).read_text())
    return count


def tool_template(listing: str, base: str) -> list:
    names = pathlib.Path(listing).read_text().split()
    out = []
    for name in names:
        with open(os.path.join(base, name)) as handle:
            out.append(handle.read())
    return out


def _helper_read(path: str) -> str:
    with open(path) as handle:
        return handle.read()


def tool_via(a: str, b: str) -> str:
    return _helper_read(a) + _helper_read(b)


def tool_local_helper(a: str, b: str) -> str:
    def read(path: str) -> str:
        with open(path) as handle:
            return handle.read()

    return read(a) + read(b)


class Worker:
    def run(self, path: str) -> str:
        with open(path) as handle:
            return handle.read()


def tool_method(path: str) -> str:
    worker = Worker()
    return worker.run(path)


def tool_mode(path: str, mode: str) -> str:
    with open(path, mode) as handle:
        handle.write("x") if mode == "w" else handle.read()
    return mode


def _generator(path: str):
    yield path


def tool_gap(path: str, out: str) -> str:
    list(_generator(path))
    with open(out, "w") as handle:
        handle.write("x")
    return "done"


def tool_early(base: str, names: list) -> str:
    for name in names:
        if pathlib.Path(os.path.join(base, name)).read_text() == "stop":
            break
    else:
        return "ran out"
    if any(pathlib.Path(os.path.join(base, n)).read_text() == "stop" for n in names):
        return "found"
    return "none"


def tool_copy(src: str, dst: str) -> str:
    import shutil

    shutil.copy(src, dst)
    return "copied"


def tool_env(name: str) -> str:
    if name in os.environ:
        return os.environ[name]
    return os.environ.get("UNFURL_EX_ABSENT", "absent")




def tool_sets_env(name: str) -> str:
    os.environ[name] = "set"
    return os.environ[name]


def tool_unknown(factor: int) -> str:
    import platform

    return platform.system() + str(factor)


def logged(f):
    @functools.wraps(f)
    def wrapper(*args, **kwargs):
        wrapper.calls += 1
        return f(*args, **kwargs)

    wrapper.calls = 0
    return wrapper


@logged
def tool_decorated(path: str) -> str:
    return _helper_read(path).upper()


async def tool_async(path: str) -> str:
    with open(path) as handle:
        text = handle.read()
    await asyncio.sleep(0)
    return text.upper()


async def tool_async_nested(path: str) -> str:
    async def read() -> str:
        with open(path) as handle:
            return handle.read()

    return await read()


# --------------------------------------------------------------------------- common ground
class ExecutionCase(unittest.TestCase):
    def setUp(self) -> None:
        self.base = pathlib.Path(os.path.realpath(tempfile.mkdtemp(prefix="unfurl-exec-")))
        self.addCleanup(shutil.rmtree, self.base, ignore_errors=True)

    def file(self, name: str, text: str = "text\n") -> str:
        path = self.base / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return str(path)

    def path(self, name: str) -> str:
        return str(self.base / name)

    def execution(self, tool, args: dict, loop: FakeLoop | None = None, known=None, analysis: bool = True):
        """An `Execution` for the call, with the real analysis of it published."""
        loop = loop or FakeLoop()
        ex = execute.Execution(loop)
        if known:
            ex.known.update(known)
        ex.S = specialize.analyse(tool, args, ex.known) if analysis else Analysis(())
        return ex, loop

    def run_tool(self, tool, args: dict, loop: FakeLoop | None = None, known=None):
        ex, loop = self.execution(tool, args, loop, known)
        return ex.run(tool, args), ex, loop

    def record(self, S: Analysis, action: str, resource: str | None = None) -> Access:
        found = [a for a in S.accesses if a.action == action and (resource is None or str(a.resource.value) == resource)]
        self.assertEqual(len(found), 1, f"{action} {resource}: {[str(a) for a in S.accesses]}")
        return found[0]


# --------------------------------------------------------------------------- pinning at the tool's own place (R7)
class Pinning(ExecutionCase):
    """A repeatable read is performed by the engine when the tool reaches it, never ahead of the tool (decision 39), and
    the tool gets a pinned copy of what the engine read: the value the analysis sees is the value the tool sees."""

    def test_the_tool_sees_what_the_engine_read_at_the_stop(self) -> None:
        path, out = self.file("in.txt", "pinned text\n"), self.path("out.txt")
        args = {"path": path, "out": out}
        with mock.patch.dict(os.environ, {"UNFURL_EX_MODE": "pinned-mode"}):
            value, ex, loop = self.run_tool(tool_pinned, args)
        self.assertEqual(pathlib.Path(out).read_text(), "pinned-mode:pinned text\n")
        self.assertEqual(value, "TextIOWrapper:in.txt:r")
        by = {(a.action, str(a.resource.value)): (r.value, who) for a, r, who in ex.performed}
        self.assertEqual(by[("env::read", "UNFURL_EX_MODE")], ("pinned-mode", "engine"))
        self.assertEqual(by[("file::read", path)], (b"pinned text\n", "engine"))
        self.assertEqual(by[("file::write", out)][1], "tool")
        self.assertEqual(loop.names("reached"), ["UNFURL_EX_MODE", path, out])  # in program order, each at its stop

    def test_the_pinned_file_object_has_the_type_the_real_open_gives(self) -> None:
        path = self.file("in.bin", "bytes\n")
        pinned, _ex, _loop = self.run_tool(tool_binary, {"path": path})
        with open(path, "rb") as real:
            real_type = type(real).__name__
        self.assertEqual(pinned, f"{real_type}:bytes\n")

    def test_a_read_that_fails_is_the_tools_own_call_and_its_failure_is_kept(self) -> None:
        path = self.path("missing.txt")
        seen: list = []
        value, ex, loop = self.run_tool(tool_missing, {"path": path, "seen": seen})
        self.assertEqual(value, "missing")
        record = self.record(ex.S, "file::read", path)
        self.assertIs(ex.known[record.where].failure, seen[0])  # the very exception the tool caught
        self.assertEqual([(a.action, who) for a, _r, who in ex.performed], [("file::read", "tool")])

    def test_a_file_too_large_is_read_by_the_tool_itself(self) -> None:
        path = self.file("big.txt", "x" * 100)
        with mock.patch.object(catalog, "MAX_READ_BYTES", 10):
            value, ex, _loop = self.run_tool(tool_unhandled, {"path": path})
        self.assertEqual(value, "x" * 100)
        self.assertEqual([(a.action, who) for a, _r, who in ex.performed], [("file::read", "tool")])

    def test_the_execution_plane_has_no_way_to_read_ahead(self) -> None:
        ex = execute.Execution(FakeLoop())
        for name in ("fetch", "can_fetch"):
            self.assertFalse(hasattr(ex, name), name)

# --------------------------------------------------------------------------- refusal (R5, §2.7)
class Refusal(ExecutionCase):
    def test_a_refusal_inside_try_except_exception_and_finally_performs_nothing_more(self) -> None:
        a, b, c = self.path("a"), self.path("b"), self.path("c")
        trail: list = []
        args = {"a": a, "b": b, "c": c, "trail": trail}
        loop = FakeLoop(refuse=lambda access: str(access.resource) == b)
        ex, loop = self.execution(tool_refused, args, loop)
        with self.assertRaises(Refused):
            ex.run(tool_refused, args)
        self.assertEqual(pathlib.Path(a).read_text(), "1")  # what was done stays
        self.assertFalse(os.path.exists(b))
        self.assertFalse(os.path.exists(c))  # neither the `except` body nor the `finally` body performed anything
        self.assertEqual(trail, ["a done"])  # `except Exception` did not catch it; `finally` ran, and its first call was stopped
        self.assertIsNotNone(ex.refused)
        self.assertEqual(loop.names("reached"), [a, b])  # no question after the refusal, not even for the `finally`

    def test_a_forbid_before_the_first_write_leaves_nothing(self) -> None:
        args = {"a": self.path("a"), "b": self.path("b"), "c": self.path("c"), "trail": []}
        ex, loop = self.execution(tool_refused, args, FakeLoop(allowed=set()))
        with self.assertRaises(Refused):
            ex.run(tool_refused, args)
        self.assertEqual(os.listdir(self.base), [])

    def test_refuse_from_the_decision_plane_stops_every_later_call(self) -> None:
        path = self.file("in.txt")
        ex, loop = self.execution(tool_places, {"path": path})
        ex.refuse(Refused("no: file::write out.txt"))
        with self.assertRaises(Refused) as caught:
            ex.run(tool_places, {"path": path})
        self.assertEqual(caught.exception.reason, "no: file::write out.txt")
        self.assertEqual(loop.log, [])

    def test_the_first_reason_is_kept(self) -> None:
        ex = execute.Execution(FakeLoop())
        first, second = Refused("first"), Refused("second")
        ex.refuse(first)
        ex.refuse(second)
        self.assertIs(ex.refused, first)

    def test_a_refusal_from_inside_a_helper_is_not_recorded_as_its_failure(self) -> None:
        a = self.file("a")
        args = {"a": a, "b": self.path("b")}
        ex, loop = self.execution(tool_via, args, FakeLoop(refuse=lambda access: True))
        with self.assertRaises(Refused):
            ex.run(tool_via, args)
        self.assertEqual(ex.known, {})


# --------------------------------------------------------------------------- program order (R5)
class ProgramOrder(ExecutionCase):
    def test_writes_are_performed_in_the_tools_order(self) -> None:
        names = {n: self.path(n) for n in "abc"}
        value, ex, loop = self.run_tool(tool_order, {"a": names["a"], "b": names["b"], "c": names["c"]})
        self.assertEqual(value, "ok")
        self.assertEqual([k for k, *_ in loop.log], ["reached", "result"] * 3)  # each write is performed between its two messages
        self.assertEqual(loop.names("result"), [names["a"], names["b"], names["c"]])
        self.assertEqual(ex.defects, [])

    def test_a_write_reached_before_an_earlier_record_is_performed_is_a_defect(self) -> None:
        args = {"a": self.path("a"), "b": self.path("b"), "c": self.path("c")}
        S = specialize.analyse(tool_order, args, {})
        order = [i for i in S.accesses if i.action == "file::write"]
        wrong = Analysis((order[1], order[0], order[2]))  # a forecast that has the second write first
        ex = execute.Execution(FakeLoop())
        ex.S = wrong
        ex.run(tool_order, args)
        self.assertTrue(ex.defects)
        self.assertIn("before an earlier access was performed", ex.defects[0])
        self.assertEqual(pathlib.Path(args["a"]).read_text(), "a")  # the tool's own order stands
        self.assertEqual(pathlib.Path(args["b"]).read_text(), "b")

    def test_a_record_the_analysis_could_not_walk_is_not_counted_before_a_write(self) -> None:
        path = self.file("in.txt")
        out = self.path("out.txt")
        ex, loop = self.execution(tool_gap, {"path": path, "out": out})
        self.assertIn("unknown::code", [a.action for a in ex.S.accesses])
        self.assertEqual(ex.run(tool_gap, {"path": path, "out": out}), "done")
        self.assertEqual(ex.defects, [])
        self.assertEqual(loop.names("reached"), [out])  # the unknown::code record has no stop

    def test_a_multi_part_call_is_reached_part_by_part_and_performed_once(self) -> None:
        src, dst = self.file("src.txt", "copy me"), self.path("dst.txt")
        value, ex, loop = self.run_tool(tool_copy, {"src": src, "dst": dst})
        self.assertEqual(pathlib.Path(dst).read_text(), "copy me")
        self.assertEqual([w.part for w in loop.where("reached")], [0, 1])
        self.assertEqual(loop.names("reached"), [src, dst])
        self.assertEqual(len(ex.known), 2)
        self.assertEqual(ex.defects, [])

    def test_an_unknown_call_is_performed_by_the_tool_under_its_full_name(self) -> None:
        value, ex, loop = self.run_tool(tool_unknown, {"factor": 2})
        self.assertTrue(value.endswith("2"))
        self.assertEqual(loop.names("reached"), ["platform.system"])
        self.assertEqual(ex.defects, [])


# --------------------------------------------------------------------------- only the places of the analysis
class Places(ExecutionCase):
    def test_a_call_that_is_not_a_place_is_never_checked(self) -> None:
        path = self.file("in.txt", "four")
        value, ex, loop = self.run_tool(tool_places, {"path": path})
        self.assertEqual(value, len("in.txt") + len(path) + 4)
        self.assertEqual(loop.names("reached"), [path])  # `basename`, `len`, `str`, `upper`: no stops

    def test_what_the_analysis_does_not_list_is_not_checked_at_all(self) -> None:
        path = self.path("w.txt")
        ex, loop = self.execution(tool_writes_unlisted, {"path": path}, analysis=False)  # an empty `S`
        self.assertEqual(ex.run(tool_writes_unlisted, {"path": path}), "wrote")
        self.assertEqual(loop.log, [])
        self.assertEqual(pathlib.Path(path).read_text(), "x")

    def test_a_site_is_found_by_its_position_whatever_the_file_name_spelling(self) -> None:
        path = self.file("in.txt")
        ex, _ = self.execution(tool_unhandled, {"path": path})
        (site,) = {a.where.site for a in ex.S.accesses}
        key = (site.line, site.col, site.end_line, site.end_col)
        self.assertEqual(ex._site_of(key, ex._indexed()), site)
        self.assertIsNone(ex._site_of((1, 2, 3, 4), ex._indexed()))


# --------------------------------------------------------------------------- items and via
class Passes(ExecutionCase):
    def check_wheres(self, tool, args: dict, **expect) -> tuple:
        value, ex, loop = self.run_tool(tool, args)
        analysed = {a.where for a in ex.S.accesses}
        reached = loop.where("reached")
        self.assertEqual(ex.defects, [])
        return value, ex, loop, analysed, reached

    def test_the_item_numbers_of_a_loop_are_the_analyses(self) -> None:
        for name in ("x", "y", "z"):
            self.file(name + ".txt", name)
        names = ["x.txt", "y.txt", "z.txt"]
        value, ex, loop, analysed, reached = self.check_wheres(tool_loops, {"base": str(self.base), "names": names})
        self.assertEqual(value, ["x", "y", "z", "x", "y", "z", "x", "y", "z"])
        self.assertEqual(set(reached), analysed)
        self.assertEqual(sorted({w.item for w in reached}), [(1,), (2,), (3,)])
        self.assertEqual(len(reached), 9)  # a `for`, a comprehension and a `while`: three passes each

    def test_two_loops_nested(self) -> None:
        for a in "ab":
            for b in "xy":
                self.file(a + b, "1")
        value, ex, loop, analysed, reached = self.check_wheres(
            tool_nested, {"base": str(self.base), "outer": ["a", "b"], "inner": ["x", "y"]}
        )
        self.assertEqual(value, 4)
        self.assertEqual(set(reached), analysed)
        self.assertEqual(sorted(w.item for w in reached), [(1, 1), (1, 2), (2, 1), (2, 2)])

    def test_a_template_for_passes_not_known_yet_covers_each_pass(self) -> None:
        listing = self.file("list.txt", "p.txt\nq.txt\n")
        self.file("p.txt", "P")
        self.file("q.txt", "Q")
        ex, loop = self.execution(tool_template, {"listing": listing, "base": str(self.base)})
        self.assertTrue(any(a.where.template for a in ex.S.accesses))
        self.assertEqual(ex.run(tool_template, {"listing": listing, "base": str(self.base)}), ["P", "Q"])
        loop_reads = [w for w in loop.where("reached") if w.item]
        self.assertEqual(sorted(w.item for w in loop_reads), [(1,), (2,)])
        self.assertEqual(ex.defects, [])  # the template covers the passes: no record was missing
        self.assertTrue(all(ex.S.matching(w) is not None for w in loop_reads))

    def test_the_pass_stack_is_empty_after_a_break_an_early_exit_and_an_error(self) -> None:
        self.file("a.txt", "go")
        self.file("b.txt", "stop")
        self.file("c.txt", "go")
        args = {"base": str(self.base), "names": ["a.txt", "b.txt", "c.txt"]}
        value, ex, _ = self.run_tool(tool_early, args)
        self.assertEqual(value, "found")
        self.assertEqual(ex._passes, [])
        ex2, _ = self.execution(tool_loops, {"base": str(self.base), "names": ["a.txt", "nope.txt"]})
        with self.assertRaises(FileNotFoundError):
            ex2.run(tool_loops, {"base": str(self.base), "names": ["a.txt", "nope.txt"]})
        self.assertEqual(ex2._passes, [])

    def test_via_through_a_helper_function(self) -> None:
        a, b = self.file("a.txt", "A"), self.file("b.txt", "B")
        value, ex, loop, analysed, reached = self.check_wheres(tool_via, {"a": a, "b": b})
        self.assertEqual(value, "AB")
        self.assertEqual(set(reached), analysed)
        self.assertEqual(len({w.via for w in reached}), 2)  # one call site each
        self.assertTrue(all(len(w.via) == 1 for w in reached))
        self.assertEqual(len({w.site for w in reached}), 1)  # the same open inside the helper

    def test_via_through_a_helper_defined_inside_the_tool(self) -> None:
        a, b = self.file("a.txt", "A"), self.file("b.txt", "B")
        value, ex, loop, analysed, reached = self.check_wheres(tool_local_helper, {"a": a, "b": b})
        self.assertEqual(value, "AB")
        self.assertEqual(set(reached), analysed)
        self.assertEqual(len({w.via for w in reached}), 2)

    def test_via_through_a_bound_method_of_a_user_class(self) -> None:
        path = self.file("in.txt", "from a method")
        args = {"path": path}
        inside = specialize.analyse(Worker.run, {"self": Worker(), "path": path}, {})
        node, frame = specialize._function_ast(tool_method, depth=0)
        (call,) = [n for n in ast.walk(node) if isinstance(n, ast.Call) and ast.unparse(n) == "worker.run(path)"]
        call_site = Site(frame.file, frame.line_offset + call.lineno, call.col_offset, frame.line_offset + call.end_lineno, call.end_col_offset)
        walked = Analysis(tuple(replace(a, where=replace(a.where, via=(call_site,))) for a in inside.accesses))
        ex, loop = execute.Execution(FakeLoop()), None
        ex.S = walked
        self.assertEqual(ex.run(tool_method, args), "from a method")
        (where,) = [w for w in ex.known]
        self.assertEqual(where.via, (call_site,))
        self.assertEqual(ex.defects, [])

    def test_an_item_that_comes_back_is_not_taken_for_the_one_before(self) -> None:
        self.file("a.txt", "a")
        args = {"base": str(self.base), "names": ["a.txt", "a.txt"]}  # the same file twice: two passes, two places
        value, ex, loop, analysed, reached = self.check_wheres(tool_loops, args)
        self.assertEqual(len(ex.known), len(reached))
        self.assertEqual(len(set(reached)), len(reached))


# --------------------------------------------------------------------------- the forecast against what happens (D6)
class Forecast(ExecutionCase):
    def test_a_real_access_that_differs_in_its_name_is_a_defect_and_the_real_one_is_decided(self) -> None:
        planned, real = self.file("planned.txt", "P"), self.file("real.txt", "R")
        ex, loop = self.execution(tool_unhandled, {"path": planned})
        self.assertEqual(ex.run(tool_unhandled, {"path": real}), "R")  # the tool went somewhere else
        self.assertEqual(len(ex.defects), 1)
        self.assertIn(planned, ex.defects[0])
        self.assertIn(real, ex.defects[0])
        self.assertEqual(loop.names("reached"), [real])  # the one the tool really opens is what is decided
        (reached,) = loop.where("reached")
        record = self.record(ex.S, "file::read")
        self.assertEqual(reached, record.where)  # at the record's place

    def test_a_real_access_that_differs_in_its_action_is_a_defect_and_the_real_one_is_decided(self) -> None:
        path = self.path("f.txt")
        ex, loop = self.execution(tool_mode, {"path": path, "mode": "w"})
        self.assertEqual(ex.run(tool_mode, {"path": path, "mode": "w"}), "w")
        pathlib.Path(path).write_text("x")
        ex2, loop2 = self.execution(tool_mode, {"path": path, "mode": "r"})  # forecast: a read
        self.assertEqual(ex2.run(tool_mode, {"path": path, "mode": "w"}), "w")  # what happens: a write
        self.assertEqual(len(ex2.defects), 1)
        self.assertIn("file::read", ex2.defects[0])
        self.assertIn("file::write", ex2.defects[0])
        self.assertEqual([(k, a) for k, a, *_ in loop2.log], [("reached", "file::write"), ("result", "file::write")])

    def test_a_record_with_no_name_yet_is_decided_with_the_real_name_and_is_not_a_defect(self) -> None:
        listing = self.file("list.txt", "p.txt\n")
        self.file("p.txt", "P")
        ex, loop = self.execution(tool_template, {"listing": listing, "base": str(self.base)})
        ex.run(tool_template, {"listing": listing, "base": str(self.base)})
        self.assertEqual(loop.names("reached"), [listing, self.path("p.txt")])
        self.assertEqual(ex.defects, [])

    def test_a_forecast_access_that_the_call_does_not_make_is_a_defect(self) -> None:
        planned = self.file("planned.txt")
        S = specialize.analyse(tool_unhandled, {"path": planned}, {})
        ex = execute.Execution(FakeLoop())
        ex.S = S
        # `/dev/null` is not a resource: the real call makes no access at all
        self.assertEqual(ex.run(tool_unhandled, {"path": "/dev/null"}), "")
        self.assertTrue(any("makes none" in d for d in ex.defects))

    def test_an_access_with_no_record_of_its_own_gets_a_place_of_its_own(self) -> None:
        a = self.path("a")
        S = specialize.analyse(tool_copy, {"src": self.file("s"), "dst": a}, {})
        keep = Analysis(tuple(i for i in S.items if i.where.part == 0))  # the record of the second part is lost
        ex, loop = execute.Execution(FakeLoop()), None
        ex.S = keep
        ex.run(tool_copy, {"src": str(self.base / "s"), "dst": a})
        self.assertTrue(any("no record" in d for d in ex.defects))
        wheres = list(ex.known)
        self.assertEqual(len(wheres), 2)
        self.assertEqual(len(set(wheres)), 2)

    def test_an_unmodelled_call_is_not_a_defect(self) -> None:
        value, ex, loop = self.run_tool(tool_unknown, {"factor": 1})
        self.assertEqual(ex.defects, [])
        self.assertEqual([a.action for a in ex.S.accesses], ["unknown::call"])


# --------------------------------------------------------------------------- the environment
class Environment(ExecutionCase):
    def test_membership_and_reads_of_the_environment_are_stops(self) -> None:
        with mock.patch.dict(os.environ, {"UNFURL_EX_NAME": "v"}):
            value, ex, loop = self.run_tool(tool_env, {"name": "UNFURL_EX_NAME"})
            self.assertEqual(value, "v")
        self.assertIn("UNFURL_EX_NAME", loop.names("reached"))
        self.assertEqual(ex.defects, [])

    def test_a_missing_variable_raises_the_real_key_error_from_the_pinned_value(self) -> None:
        def needs(name: str) -> str:
            return os.environ[name]

        os.environ.pop("UNFURL_EX_NEVER", None)
        ex, loop = self.execution(needs, {"name": "UNFURL_EX_NEVER"})
        with self.assertRaises(KeyError) as caught:
            ex.run(needs, {"name": "UNFURL_EX_NEVER"})
        self.assertEqual(caught.exception.args, ("UNFURL_EX_NEVER",))

    def test_a_write_to_the_environment_is_performed_after_it_is_reached(self) -> None:
        try:
            value, ex, loop = self.run_tool(tool_sets_env, {"name": "UNFURL_EX_SET"})
            self.assertEqual(value, "set")
            self.assertIn("env::write", [e[1] for e in loop.log if e[0] == "reached"])
        finally:
            os.environ.pop("UNFURL_EX_SET", None)


# --------------------------------------------------------------------------- decorated and async tools
class Entry(ExecutionCase):
    def test_a_decorated_tool_runs_its_decorator_once_and_is_stopped_inside(self) -> None:
        path = self.file("in.txt", "abc")
        original = twin._inner(tool_decorated).__code__
        before = tool_decorated.calls
        value, ex, loop = self.run_tool(tool_decorated, {"path": path})
        self.assertEqual(value, "ABC")
        self.assertEqual(tool_decorated.calls, before + 1)
        self.assertIs(twin._inner(tool_decorated).__code__, original)
        self.assertEqual(loop.names("reached"), [path])
        self.assertTrue(all(len(w.via) == 1 for w in loop.where("reached")))

    def test_the_analysis_run_while_the_twin_is_in_place_sees_the_same_sites(self) -> None:
        a, b = self.file("a.txt", "A"), self.file("b.txt", "B")
        for tool, args in ((tool_via, {"a": a, "b": b}), (tool_decorated, {"path": a}), (tool_local_helper, {"a": a, "b": b})):
            with self.subTest(tool=tool.__name__):
                ex, loop = self.execution(tool, args)
                first = ex.S
                seen: list = []
                loop.during = lambda: seen.append(specialize.analyse(tool, args, ex.known))
                ex.run(tool, args)
                self.assertTrue(seen)
                self.assertEqual({a.where for a in seen[0].accesses}, {a.where for a in first.accesses})

    def test_the_current_call_is_reset_after_the_run_and_after_an_error(self) -> None:
        ex, _ = self.execution(tool_unhandled, {"path": self.path("nope")})
        with self.assertRaises(FileNotFoundError):
            ex.run(tool_unhandled, {"path": self.path("nope")})
        self.assertIsNone(twin.CURRENT.get())

    def test_an_async_tool_is_run_as_a_coroutine(self) -> None:
        path = self.file("in.txt", "async text")
        ex, loop = self.execution(tool_async, {"path": path})
        coroutine = ex.run(tool_async, {"path": path})
        self.assertTrue(asyncio.iscoroutine(coroutine))
        self.assertEqual(asyncio.run(coroutine), "ASYNC TEXT")
        self.assertEqual(loop.names("reached"), [path, "asyncio.tasks.sleep"])  # an unmodelled call is performed by the tool
        self.assertIsNone(twin.CURRENT.get())

    def test_what_the_analysis_does_not_walk_in_an_async_tool_is_not_stopped(self) -> None:
        path = self.file("in.txt", "nested")
        ex, loop = self.execution(tool_async_nested, {"path": path})
        self.assertEqual(asyncio.run(ex.run(tool_async_nested, {"path": path})), "nested")
        self.assertEqual(ex.defects, [])

    def test_a_helper_that_cannot_be_twinned_refuses_the_call(self) -> None:
        folder = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        module = folder / "stale_helper.py"
        module.write_text(textwrap.dedent("""
            def helper(path):
                with open(path) as handle:
                    return handle.read()
        """))
        namespace: dict = {"__file__": str(module)}
        exec(compile(module.read_text(), str(module), "exec"), namespace)  # noqa: S102 - the test's own module
        helper = namespace["helper"]
        module.write_text(module.read_text().replace("handle.read()", "handle.readline()"))
        import linecache

        linecache.checkcache(str(module))
        path = self.file("in.txt", "x\ny\n")

        def tool(p: str) -> str:
            return helper(p)

        inside = specialize.analyse(helper, {"path": path}, {})
        node, frame = specialize._function_ast(tool, depth=0)
        call = next(n for n in ast.walk(node) if isinstance(n, ast.Call) and ast.unparse(n) == "helper(p)")
        call_site = Site(frame.file, frame.line_offset + call.lineno, call.col_offset, frame.line_offset + call.end_lineno, call.end_col_offset)
        ex = execute.Execution(FakeLoop())
        ex.S = Analysis(tuple(replace(a, where=replace(a.where, via=(call_site,))) for a in inside.accesses))
        with self.assertRaises(Refused):
            ex.run(tool, {"p": path})
        self.assertTrue(any("cannot stop inside" in d for d in ex.defects))


# --------------------------------------------------------------------------- every example tool, with a decision plane that says go
class ExampleTools(ExecutionCase):
    """The execution plane, given a decision plane that says go to everything, does what each plain tool does."""

    def snapshot(self, base: pathlib.Path) -> dict:
        out = {}
        for path in sorted(base.rglob("*")):
            name = re.sub(r"tmp[a-z0-9_]{8}", "tmpX", str(path.relative_to(base)))
            out[name] = path.read_bytes().replace(str(base).encode(), b"BASE") if path.is_file() else None
        return out

    def once(self, case, how: str):
        base = pathlib.Path(os.path.realpath(tempfile.mkdtemp(prefix="unfurl-exec-ex-")))
        self.addCleanup(shutil.rmtree, base, ignore_errors=True)
        fn = getattr(load_tools(base), case.tool)
        case.setup(base)
        args = case.args(base)
        patches = {k: v for k, v in case.env.items() if v is not None}
        with mock.patch.dict(os.environ, patches):
            for key in (k for k, v in case.env.items() if v is None):
                os.environ.pop(key, None)
            execution = None
            try:
                if how == "plain":
                    value = fn(**args)
                else:
                    execution = execute.Execution(FakeLoop())
                    execution.S = specialize.analyse(fn, args, {})
                    value = execution.run(fn, args)
            except Exception as exc:  # noqa: BLE001 - compared with the other run's
                value = ("raised", type(exc).__name__)
        if isinstance(value, str):
            value = value.replace(str(base), "BASE")
        elif isinstance(value, list):
            value = [v.replace(str(base), "BASE") if isinstance(v, str) else v for v in value]
        return value, self.snapshot(base), execution

    def test_every_tool_and_every_case(self) -> None:
        for case in CASES:
            with self.subTest(tool=case.tool, case=case.label):
                plain = self.once(case, "plain")
                engine = self.once(case, "engine")
                self.assertEqual(engine[:2], plain[:2])
                self.assertEqual(engine[2]._passes, [])
                self.assertEqual(engine[2]._via, [])


if __name__ == "__main__":
    unittest.main()
