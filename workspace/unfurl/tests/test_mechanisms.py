"""The platform facts the loop's design rests on (implementation-plan.md §16, probes 2-7).

These test Python, slangGraph and the kernel, not engine code. If one of them
starts failing, a design choice of the plan needs looking at again:

- probe 2: a verdict per record from slangGraph's own `CedarObjectAuthorizer`, with a
  second probe that tells "no permit" from "forbid", also for a session with no permits (D3, §8);
- probe 3: a twin made by rewriting call sites hands pinned values, runs writes once and
  in order, keeps closures and globals, and a refusal passes `except Exception` (D2, §7);
- probe 4: `sys.monitoring` cannot replace a call's result, so it cannot pin (§7.1, way C);
- probe 5: a decorated tool can run its twin by swapping the inner function's code (§7.2);
- probe 6: a placeholder file object can be swapped for the real file at the same descriptor
  (kept for stepped programs, §10);
- probe 7: a window for a compiled program: an open for writing held as a private buffer,
  asked together with the next read, then performed in order (§10.1). Linux x86_64 with `cc`.
"""

from __future__ import annotations

import ast
import functools
import inspect
import operator
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import textwrap
import traceback
import types
import unittest
from pathlib import Path

_CARGO = os.path.expanduser("~/.cargo/bin")
if shutil.which("cedar") is None and os.path.exists(os.path.join(_CARGO, "cedar")):
    os.environ["PATH"] = _CARGO + os.pathsep + os.environ.get("PATH", "")

from unfurl.records import Refused  # noqa: E402

HERE = Path(__file__).resolve().parent
KIT = HERE.parent / "experiments" / "kernel_boundary"


# --------------------------------------------------------------------------- a minimal twin, for probes 3 and 5
class _Rewrite(ast.NodeTransformer):
    """Every call `f(a)` becomes `__unfurl__.at(SITE, f, a)`; every loaded `x[k]` goes through `getitem`."""

    def visit_Call(self, node: ast.Call) -> ast.AST:
        self.generic_visit(node)
        key = ast.Constant((node.lineno, node.col_offset, node.end_lineno, node.end_col_offset))
        call = ast.Call(ast.Attribute(ast.Name("__unfurl__", ast.Load()), "at", ast.Load()), [key, node.func, *node.args], node.keywords)
        return ast.copy_location(call, node)

    def visit_Subscript(self, node: ast.Subscript) -> ast.AST:
        self.generic_visit(node)
        if not isinstance(node.ctx, ast.Load):
            return node
        key = ast.Constant((node.lineno, node.col_offset, node.end_lineno, node.end_col_offset))
        getitem = ast.Attribute(ast.Name("__unfurl_op__", ast.Load()), "getitem", ast.Load())
        call = ast.Call(ast.Attribute(ast.Name("__unfurl__", ast.Load()), "at", ast.Load()), [key, getitem, node.value, node.slice], [])
        return ast.copy_location(call, node)


def _twin_code(fn: types.FunctionType) -> types.CodeType:
    lines, start = inspect.getsourcelines(fn)
    tree = ast.parse(textwrap.dedent("".join(lines)))
    ast.increment_lineno(tree, start - 1)
    fdef = tree.body[0]
    fdef.decorator_list = []
    _Rewrite().visit(fdef)
    free = fn.__code__.co_freevars
    factory = ast.parse(f"def __factory__({', '.join(free)}):\n    pass\n    return {fdef.name}\n")
    for node in ast.walk(factory):
        if hasattr(node, "lineno"):
            ast.copy_location(node, fdef)
    factory.body[0].body[0] = fdef
    ast.fix_missing_locations(factory)
    namespace: dict = {}
    exec(compile(factory, inspect.getsourcefile(fn), "exec"), {}, namespace)  # noqa: S102 - the tool's own source
    return namespace["__factory__"](*[None] * len(free)).__code__


def twin(fn: types.FunctionType) -> types.FunctionType:
    code = _twin_code(fn)
    cells = dict(zip(fn.__code__.co_freevars, fn.__closure__ or ()))
    closure = tuple(cells[name] for name in code.co_freevars)
    return types.FunctionType(code, fn.__globals__, fn.__name__, fn.__defaults__, closure or None)


class _Stops:
    """`plan`: a site key (line, col, end_line, end_col) to ("pin", value) | ("refuse",) | ("run",)."""

    def __init__(self, plan: dict) -> None:
        self.plan = plan
        self.log: list[tuple] = []

    def at(self, key, fn, *args, **kwargs):
        mode = self.plan.get(key, ("pass",))
        self.log.append((key[0], getattr(fn, "__name__", "?"), mode[0]))
        if mode[0] == "pin":
            return mode[1]
        if mode[0] == "refuse":
            raise Refused(str(key))
        return fn(*args, **kwargs)


def _site_of(fn, text: str, kind: type = ast.Call) -> tuple:
    lines, start = inspect.getsourcelines(fn)
    tree = ast.parse(textwrap.dedent("".join(lines)))
    ast.increment_lineno(tree, start - 1)
    found = [n for n in ast.walk(tree) if isinstance(n, kind) and ast.unparse(n) == text]
    assert len(found) == 1, (text, len(found))
    n = found[0]
    return (n.lineno, n.col_offset, n.end_lineno, n.end_col_offset)


# --------------------------------------------------------------------------- the probe tools
COUNT = 0


def _make_tool(prefix: str):
    def tool(path: str, flag_name: str) -> str:
        global COUNT
        COUNT += 1
        mode = os.environ[flag_name]
        if mode == "skip":
            return prefix + ":skipped"
        with open(path) as source:
            text = source.read()
        with open(path + ".out", "w") as out:
            out.write(text.upper())
        os.remove(path)
        return prefix + ":" + text

    return tool


def _logged(f):
    @functools.wraps(f)
    def wrapper(*a, **k):
        wrapper.calls += 1
        return f(*a, **k)

    wrapper.calls = 0
    return wrapper


def _make_decorated(prefix: str, suffix: str):
    @_logged
    def decorated(name: str) -> str:
        return prefix + os.path.basename(name).upper() + suffix

    return decorated


# --------------------------------------------------------------------------- probe 2
class VerdictProbe(unittest.TestCase):
    """D3: one `authorize` per record, and a second probe with the candidate permit."""

    @classmethod
    def setUpClass(cls) -> None:
        if shutil.which("cedar") is None:
            raise unittest.SkipTest("the cedar program is not installed")
        from langgraph.prebuilt.security import NormalizedObject
        from langgraph.prebuilt.security.object_policy import (
            CedarObjectAuthorizer, CedarPolicySet, EnforcementKind, ObjectPolicyDenied, parse_security_manifest)  # fmt: skip

        cls.Authorizer, cls.PolicySet, cls.Denied = CedarObjectAuthorizer, CedarPolicySet, ObjectPolicyDenied

        class Enforcer:
            enforcer_id = "probe"

            def supports(self, object_class, line):
                return True

        classes = ("class file {\n  operations read write delete list stat\n  object path\n  normalizer unfurl.exact\n"
                   "  attrs source\n  enforced_by framework\n}\n")

        def manifest(lines: list[str]):
            text = classes + "tool cleanup {\n  runs inprocess\n" + "".join(f"  {l}\n" for l in lines) + "  returns normal\n}\n"
            return parse_security_manifest(text, normalizers={"unfurl.exact": NormalizedObject},
                                           enforcers={EnforcementKind.FRAMEWORK: Enforcer()})

        cls.manifest = staticmethod(manifest)
        cls.owner = ('permit (principal, action == slangGraph::Action::"call", resource == slangGraph::Tool::"cleanup");\n'
                     'permit (principal, action == slangGraph::Action::"file::delete", resource) '
                     'when { context.tool == slangGraph::Tool::"cleanup" };\n')
        cls.forbid = ('forbid (principal, action == slangGraph::Action::"file::delete", resource) '
                      'when { resource.selector like "/etc/*" };\n')

    @staticmethod
    def permit(selector: str) -> str:
        return ('permit (principal == slangGraph::User::"alice", action == slangGraph::Action::"file::delete", resource) '
                f'when {{ context.tool == slangGraph::Tool::"cleanup" && resource.selector == "{selector}" }};\n')

    def authorize(self, permits: str, selector: str, lines=None) -> object:
        policies = self.PolicySet({"cleanup": self.owner}, permits, "", self.forbid)
        auth = self.Authorizer(self.manifest(["file delete @{x} need"] if lines is None else lines), policies,
                               executable="cedar")
        try:
            return auth.authorize(principal_id="alice", roles=(), tool_name="cleanup", tool_owner="unfurl",
                                  call_id="probe", arguments={"x": selector})
        finally:
            shutil.rmtree(auth.artifact_root, ignore_errors=True)  # slangGraph never removes it

    def verdict(self, selector: str, permits: str) -> str:
        if permits.strip():
            try:
                self.authorize(permits, selector)
                return "allow"
            except self.Denied as exc:
                if "dac:envelope" not in str(exc):
                    return f"other: {exc}"
        try:
            self.authorize(permits + self.permit(selector), selector)
            return "no permit"
        except self.Denied as exc:
            return "forbid" if "mac:forbid" in str(exc) else f"other: {exc}"

    def test_an_empty_policy_set_is_refused(self) -> None:
        with self.assertRaises(ValueError):
            self.PolicySet({"cleanup": self.owner}, "")

    def test_verdicts(self) -> None:
        self.assertEqual(self.verdict("/srv/data/a.csv", ""), "no permit")
        self.assertEqual(self.verdict("/etc/passwd", ""), "forbid")
        given = self.permit("/srv/data/a.csv")
        self.assertEqual(self.verdict("/srv/data/a.csv", given), "allow")
        self.assertEqual(self.verdict("/srv/data/b.csv", given), "no permit")
        self.assertEqual(self.verdict("/etc/passwd", given), "forbid")

    def test_a_name_with_a_brace_cannot_be_carried(self) -> None:
        with self.assertRaises(self.Denied) as caught:
            self.authorize(self.permit("/srv/data/a.csv"), "/srv/data/my {1}.csv")
        self.assertIn("invalid_object", str(caught.exception))

    def test_a_call_with_no_lines_needs_a_call_permit(self) -> None:
        with self.assertRaises(self.Denied) as caught:
            self.authorize(self.permit("/srv/data/a.csv"), "x", lines=[])
        self.assertIn("dac:envelope_call", str(caught.exception))
        call = 'permit (principal == slangGraph::User::"alice", action == slangGraph::Action::"call", resource == slangGraph::Tool::"cleanup");\n'
        grant = self.authorize(call, "x", lines=[])
        self.assertEqual(len(grant.lines), 0)


# --------------------------------------------------------------------------- probe 3
class TwinProbe(unittest.TestCase):
    def setUp(self) -> None:
        self.folder = Path(tempfile.mkdtemp())
        self.path = self.folder / "a.txt"
        self.path.write_text("real\n")
        os.environ["UNFURL_PROBE_MODE"] = "go"
        self.tool = _make_tool("pfx")
        self.sites = {
            "env": _site_of(self.tool, "os.environ[flag_name]", ast.Subscript),
            "open_read": _site_of(self.tool, "open(path)"),
            "open_write": _site_of(self.tool, "open(path + '.out', 'w')"),
            "remove": _site_of(self.tool, "os.remove(path)"),
        }

    def tearDown(self) -> None:
        shutil.rmtree(self.folder, ignore_errors=True)
        os.environ.pop("UNFURL_PROBE_MODE", None)

    def run_twin(self, plan: dict) -> tuple[object, _Stops]:
        stops = _Stops({self.sites[k]: v for k, v in plan.items()})
        fn = twin(self.tool)
        fn.__globals__["__unfurl__"] = stops
        fn.__globals__["__unfurl_op__"] = operator
        try:
            return fn(str(self.path), "UNFURL_PROBE_MODE"), stops
        finally:
            fn.__globals__.pop("__unfurl__", None)

    def test_pins_and_writes_in_order(self) -> None:
        global COUNT
        before = COUNT
        fd = os.memfd_create("pinned")
        os.write(fd, b"PINNED\n")
        os.lseek(fd, 0, 0)
        pinned_file = open(fd, encoding="utf-8")
        result, stops = self.run_twin({"env": ("pin", "go"), "open_read": ("pin", pinned_file)})
        pinned_file.close()
        self.assertEqual(result, "pfx:PINNED\n")
        self.assertEqual((self.folder / "a.txt.out").read_text(), "PINNED\n")
        self.assertFalse(self.path.exists())
        self.assertEqual(COUNT, before + 1)  # `global` still works in the twin
        order = [(line, name) for line, name, _ in stops.log if name in ("getitem", "open", "remove")]
        self.assertEqual([n for _, n in order], ["getitem", "open", "open", "remove"])

    def test_refusal_passes_except_exception(self) -> None:
        with self.assertRaises(Refused):
            self.run_twin({"open_write": ("refuse",)})
        self.assertTrue(self.path.exists())
        self.assertFalse((self.folder / "a.txt.out").exists())

    def test_errors_name_the_original_line(self) -> None:
        self.path.unlink()
        with self.assertRaises(FileNotFoundError):
            try:
                self.run_twin({})
            except FileNotFoundError:
                frames = traceback.extract_tb(sys.exc_info()[2])
                tool_frame = [f for f in frames if f.name == "tool"][-1]
                self.assertEqual(tool_frame.lineno, self.sites["open_read"][0])
                self.assertEqual(Path(tool_frame.filename).name, Path(__file__).name)
                raise

    def test_chained_calls_start_at_the_same_column(self) -> None:
        def f(p):
            return os.path.basename(p).upper()

        outer = _site_of(f, "os.path.basename(p).upper()")
        inner = _site_of(f, "os.path.basename(p)")
        self.assertEqual(outer[:2], inner[:2])
        self.assertNotEqual(outer, inner)


# --------------------------------------------------------------------------- probe 4
@unittest.skipUnless(hasattr(sys, "monitoring"), "sys.monitoring needs Python 3.12")
class MonitoringProbe(unittest.TestCase):
    def test_a_callback_cannot_replace_a_result(self) -> None:
        mon = sys.monitoring
        tool_id = next(i for i in range(6) if mon.get_tool(i) is None)

        def target() -> str | None:
            return os.getenv("UNFURL_PROBE_X")

        os.environ["UNFURL_PROBE_X"] = "real"
        mon.use_tool_id(tool_id, "unfurl-probe")
        try:
            mon.register_callback(tool_id, mon.events.CALL, lambda code, offset, fn, arg0: "PINNED")
            mon.set_local_events(tool_id, target.__code__, mon.events.CALL)
            self.assertEqual(target(), "real")
        finally:
            mon.set_local_events(tool_id, target.__code__, 0)
            mon.register_callback(tool_id, mon.events.CALL, None)
            mon.free_tool_id(tool_id)
            os.environ.pop("UNFURL_PROBE_X", None)


# --------------------------------------------------------------------------- probe 5
class DecoratedProbe(unittest.TestCase):
    def test_swap_the_inner_code(self) -> None:
        tool = _make_decorated("<", ">")
        inner = inspect.unwrap(tool)
        code = _twin_code(inner)
        self.assertEqual(code.co_freevars, inner.__code__.co_freevars)
        stops = _Stops({})
        inner.__globals__["__unfurl__"] = stops
        inner.__globals__["__unfurl_op__"] = operator
        original = inner.__code__
        inner.__code__ = code
        try:
            self.assertEqual(tool("/x/abc.txt"), "<ABC.TXT>")
        finally:
            inner.__code__ = original
            inner.__globals__.pop("__unfurl__", None)
        self.assertEqual(tool.calls, 1)  # the decorator ran once
        self.assertIn("basename", [name for _, name, _ in stops.log])
        self.assertEqual(tool("/x/ghi.txt"), "<GHI.TXT>")


# --------------------------------------------------------------------------- probe 6
@unittest.skipUnless(hasattr(os, "memfd_create"), "Linux only")
class PlaceholderProbe(unittest.TestCase):
    def test_swap_at_first_use(self) -> None:
        folder = Path(tempfile.mkdtemp())
        try:
            path = folder / "header.txt"
            path.write_text("line one\nline two\n")
            f = open(os.open("/dev/null", os.O_WRONLY), "r", encoding="utf-8")
            f.buffer.raw.name = str(path)
            self.assertEqual(f.name, str(path))
            with self.assertRaises(OSError):
                f.read()
            real = os.open(path, os.O_RDONLY)
            os.dup2(real, f.fileno())
            os.close(real)
            self.assertEqual(list(f), ["line one\n", "line two\n"])
            f.close()
        finally:
            shutil.rmtree(folder, ignore_errors=True)


# --------------------------------------------------------------------------- probe 7
_COPY_C = r"""
#include <fcntl.h>
#include <stdio.h>
#include <unistd.h>
int main(void) {
    int out = open("out.txt", O_WRONLY | O_CREAT | O_TRUNC, 0644);
    if (out < 0) return 1;
    if (write(out, "header\n", 7) != 7) return 3;
    int in = open("in.txt", O_RDONLY);
    if (in < 0) return 2;
    char buf[64]; ssize_t n = read(in, buf, sizeof buf);
    if (n > 0 && write(out, buf, n) != n) return 4;
    close(in); close(out);
    return 0;
}
"""


@unittest.skipUnless(
    sys.platform == "linux" and platform.machine() == "x86_64" and shutil.which("cc") and KIT.is_dir(),
    "needs Linux x86_64, a C compiler and the seccomp helpers",
)
class WindowProbe(unittest.TestCase):
    """Run in a child interpreter: the supervisor forks, and the filter must not touch the test process."""

    SCRIPT = r"""
import fcntl, os, struct, sys
sys.path.insert(0, sys.argv[1])
import seccomp_kit as kit
binary, work, refuse = sys.argv[2], sys.argv[3], set(sys.argv[4:])
BASE = ("/etc/ld.so.cache", "/lib/x86_64-linux-gnu/", "/usr/lib/x86_64-linux-gnu/", "/lib64/")
kit.WATCH[0] = "read"
held, started, asked = [], [False], []
def addfd(listener, nid, src, newfd=0, flags=kit.ADDFD_SEND):
    return fcntl.ioctl(listener, kit.NOTIF_ADDFD, bytearray(struct.pack("<QIIII", nid, flags, src, newfd, 0)), True)
def commit(listener, nid):
    for kind, path, *_ in held:
        asked.append(os.path.basename(path))
        if os.path.basename(path) in refuse:
            return False
    for kind, path, flags, cfd, ours in held:
        if kind == "write":
            real = os.open(path, flags, 0o644)
            os.write(real, os.pread(ours, os.lseek(ours, 0, os.SEEK_CUR), 0)); os.close(ours)
        else:
            real = os.open(path, os.O_RDONLY)
        addfd(listener, nid, real, cfd, 1); os.close(real)
    held.clear(); return True
def handle(listener, nid, pid, nr, args):
    if nr == 0:
        fd = args[0] & 0xFFFFFFFF
        if any(h[3] == fd for h in held) and not commit(listener, nid):
            os.kill(pid, 9); return
        kit.answer_continue(listener, nid); return
    op, obj, flags = kit.describe(pid, nr, args)
    if op == "exec" and not started[0]:
        started[0] = True; kit.answer_continue(listener, nid); return
    if op == "read" and obj.startswith(BASE):
        kit.answer_continue(listener, nid); return
    if op == "read":
        ours = os.open("/dev/null", os.O_RDONLY); cfd = addfd(listener, nid, ours); os.close(ours)
        held.append(("read", obj, flags, cfd, None)); return
    if op == "write" and kit.WATCH[nr] in ("open", "openat"):
        exists = os.path.exists(obj)
        ours = os.memfd_create("promise"); cfd = addfd(listener, nid, ours)
        held.append(("write", obj, flags, cfd, ours)); print("held-write-exists", exists); return
    kit.answer_continue(listener, nid)
os.chdir(work)
kit.supervise([binary], handle, {})
print("asked", ",".join(asked))
out = os.path.join(work, "out.txt")
print("out", repr(open(out).read()) if os.path.exists(out) else "missing")
"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.folder = Path(tempfile.mkdtemp())
        source = cls.folder / "copyish.c"
        source.write_text(_COPY_C)
        cls.binary = cls.folder / "copyish"
        subprocess.run(["cc", "-O1", "-o", str(cls.binary), str(source)], check=True, capture_output=True)
        (cls.folder / "probe.py").write_text(cls.SCRIPT)

    @classmethod
    def tearDownClass(cls) -> None:
        shutil.rmtree(cls.folder, ignore_errors=True)

    def window(self, *refuse: str) -> str:
        work = self.folder / "work"
        shutil.rmtree(work, ignore_errors=True)
        work.mkdir()
        (work / "in.txt").write_text("body of in.txt\n")
        done = subprocess.run([sys.executable, "-I", str(self.folder / "probe.py"), str(KIT), str(self.binary), str(work), *refuse],
                              capture_output=True, text=True, timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout

    def test_both_yes(self) -> None:
        out = self.window()
        self.assertIn("held-write-exists False", out)
        self.assertIn("asked out.txt,in.txt", out)
        self.assertIn("out 'header\\nbody of in.txt\\n'", out)

    def test_no_to_the_write_leaves_nothing(self) -> None:
        out = self.window("out.txt")
        self.assertIn("asked out.txt", out)
        self.assertIn("out missing", out)


if __name__ == "__main__":
    unittest.main()
