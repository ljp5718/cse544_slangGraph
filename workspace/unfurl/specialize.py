"""Propagate one call's inputs through the tool's code and list what it can touch, in program order.

`analyse(fn, args, known)` walks the source of `fn` with the real argument values of one call. It
does not run the tool. Wherever every operand is known it computes the real result, so branches
that this call cannot take are never visited (they are pruned). Wherever it meets a call from the
catalogue of known resource accesses it puts an `Access` in `S`; each branch it forks or decides
is a `Cond`, each place the call ends an `Exit` (docs/loop.md §2). `known` holds the results of the
accesses the tool has already performed (in program order: the engine never reads ahead), and the
walk goes further with each of them.

What it understands is a subset of Python. Anything outside the subset is treated as unknown, never
as safe: the value becomes `Unknown` and, when the skipped code may touch a resource, an
`unknown::code` access stands for it. Calls into library code that is not modelled are
`unknown::call` accesses.

The walker also keeps a list of nodes (`plan.Plan`) as its own working state: ids for the
accesses, the reads each value depends on, gaps and unmodelled calls. It is not an output of the
engine; the tests read it to check the walk.
"""

from __future__ import annotations

import ast
import builtins
import functools
import inspect
import io
import json
import operator
import os
import pathlib
import socket
import sqlite3
import sys
import textwrap
import types
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace

from . import catalog, handles, records, scripts
from .plan import ENTRY, ON_ERROR, Gap, OpaqueCall, Plan, ResourceNode, Site
from .values import (
    NO_ORIGIN,
    Handle,
    Known,
    Unknown,
    Value,
    deps_of,
    is_handle,
    origin_of,
    plain,
    unknown_from,
)
from .syscalls import BASE_ENV
from .vocab import CODE_CLASSES, INTERNAL_DEVICES, normalize_object

#: Largest known collection a `for` loop is unrolled over.
MAX_UNROLL = 64
#: Most iterations of a `while` loop followed with known values.
MAX_WHILE = 32
#: Deepest chain of calls into the tool's own helper functions.
MAX_DEPTH = 6
#: Statements analysed before giving up, to bound the work for one call.
MAX_STEPS = 20_000

NEXT, RETURN, RAISE, BREAK, CONTINUE = "next", "return", "raise", "break", "continue"

#: Guard marker for "depends on something the analyzer does not model".
UNMODELLED = "?"

_BINARY = {
    ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv, ast.Mod: operator.mod, ast.Pow: operator.pow,
    ast.BitOr: operator.or_, ast.BitAnd: operator.and_, ast.BitXor: operator.xor,
    ast.LShift: operator.lshift, ast.RShift: operator.rshift, ast.MatMult: operator.matmul,
}  # fmt: skip
_UNARY = {ast.Not: operator.not_, ast.USub: operator.neg, ast.UAdd: operator.pos, ast.Invert: operator.invert}
_COMPARE = {
    ast.Eq: operator.eq, ast.NotEq: operator.ne, ast.Lt: operator.lt, ast.LtE: operator.le,
    ast.Gt: operator.gt, ast.GtE: operator.ge, ast.Is: operator.is_, ast.IsNot: operator.is_not,
    ast.In: lambda a, b: a in b, ast.NotIn: lambda a, b: a not in b,
}  # fmt: skip

#: Values the analyzer is willing to compute with and look attributes up on.
_SAFE_TYPES = (
    str, bytes, int, float, bool, complex, tuple, list, dict, set, frozenset, range, slice,
    type(None), pathlib.PurePath,
)  # fmt: skip

#: Calls that have an effect we do not treat as a resource (the tool's own output).
_IGNORED = frozenset({print})


@dataclass(slots=True)
class _Frame:
    """Where a piece of code lives: used to resolve names and to report sites."""

    globals: dict
    closure: dict[str, object]
    file: str
    line_offset: int
    lines: list[str]
    depth: int = 0


@dataclass(frozen=True, slots=True)
class _Local:
    """A function defined inside analysed code (`def` or `lambda`)."""

    node: ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda
    frame: _Frame
    env: dict
    defaults: tuple
    kw_defaults: tuple


@dataclass(frozen=True, slots=True, eq=False)
class _HandleMethod:
    """A method taken from an open handle without being called yet (`reader = handle.read`)."""

    receiver: Value
    handle: Handle
    name: str


@dataclass(frozen=True, slots=True, eq=False)
class _Partial:
    """`functools.partial(func, *args, **kwargs)` with abstract values, so that calling it can be followed."""

    func: Value
    args: tuple
    kwargs: dict


@dataclass(slots=True)
class _State:
    """What is known at one point of the walk."""

    env: dict[str, Value]
    guard: frozenset = frozenset()
    exit_guard: frozenset = frozenset()
    control: frozenset = NO_ORIGIN
    last: frozenset[int] = frozenset({ENTRY})
    flow: str = NEXT
    repeated: bool = False
    returned: Value | None = None
    #: The loop's requirements (`records.Is`) that the code at this point sits under.
    when: frozenset = frozenset()
    #: True when this path ended with an `Exit` in `S` (a `return` of the tool, an uncaught `raise`, `sys.exit`).
    exited: bool = False
    #: True when that `Exit` waits for the items of a `finally` block: it is placed after them in `S`, so the code
    #: between the exit and the `finally` does not see it before it, and must carry the negated condition itself.
    deferred: bool = False

    def fork(self, **changes: object) -> "_State":
        return replace(self, env=dict(self.env), **changes)  # type: ignore[arg-type]


def analyse(
    fn: object,
    args: Mapping[str, object],
    known: Mapping[records.Where, records.Result],
    *,
    name: str | None = None,
) -> records.Analysis:
    """Return `S` for calling `fn(**args)`: the loop's analysis output (docs/loop.md §2).

    It lists what the call can do as items in program order: an `Access` for each resource access, a
    `Cond` for each branch the walk forked or decided, and an `Exit` for each place where the call
    ends. `known` maps the `where` of every access performed so far to its `Result`; with it, values
    that were unknown become known and the walk goes further. The walker's own node list is dropped.
    """
    walker = _Specializer(known=known)
    walker.run(fn, args, name=name)
    return walker.analysis()


@dataclass(slots=True)
class _Planned:
    """One access of `S` while the walk is still running: the context may still grow (writes through a handle)."""

    where: records.Where
    action: str
    resource: records.Expr
    when: frozenset
    context: records.Expr | None = None
    #: Data written through the handle this access opened: (value, requirements at the write, in a loop of unknown length).
    writes: list | None = None
    #: `False` for an entry action: the last part of the path is not followed (decision 40). Goes into the record.
    follow: bool = True


@dataclass(slots=True)
class _TryCtx:
    """A `try` with handlers whose body is being walked: a failure inside it may be caught."""

    node: ast.Try
    frame: _Frame
    st: _State
    failure: BaseException | None = None
    failed_at: records.Where | None = None
    #: For each handler, whether it takes the failure: `True`, `False` or `None` (not known).
    verdicts: list | None = None
    #: An explicit `raise` or an `assert` that may fail was met in the body.
    raised: bool = False


@dataclass(slots=True)
class _LoopCtx:
    """The `when` of the paths that leave the pass of a loop early."""

    breaks: list = field(default_factory=list)
    continues: list = field(default_factory=list)


def _meet(sets: list) -> frozenset:
    """The requirements every one of the paths has."""
    if not sets:
        return frozenset()
    out = frozenset(sets[0])
    for other in sets[1:]:
        out &= other
    return out


_UNSET = object()

#: The first fresh node id the walker gives to the result of an `unknown::call`: far above any plan node.
_FRESH = 1_000_000_000

#: Data that a sink call carries as an argument: sink name to (position, keyword).
_DATA_ARGUMENT = {
    "Path.write_text": (0, "data"), "Path.write_bytes": (0, "data"), "file.write": (0, "data"),
    "socket.send": (0, "data"), "socket.sendall": (0, "data"), "socket.sendto": (0, "data"),
}  # fmt: skip

#: The key of the current folder in a state's `env`. It is not an identifier, so no name can collide with it.
_CWD = "<cwd>"

#: What a call made on a handle the walk created reaches: a representative type per handle class (docs/loop.md §8, §9).
_HANDLE_TYPES: dict[str, type] = {"db": sqlite3.Connection, "socket": socket.socket}

#: The result of a call on an object opened before the call that the analysis does not model.
_NOT_MODELLED = object()


class _Specializer:
    def __init__(self, *, known: Mapping[records.Where, records.Result] | None = None) -> None:
        self.plan = Plan(tool="", args={})
        self.steps = 0
        self.arg_values: dict[str, object] = {}
        self._active: list[object] = []
        # ---- the items of `S` and the bookkeeping that places them.
        self.known: Mapping[records.Where, records.Result] = known if known is not None else {}
        self.via: list[records.Site] = []
        self.loops: list[int] = []
        self._loopctx: list[_LoopCtx] = []
        self._tries: list[_TryCtx] = []
        self._deferred: list[list[records.Exit]] = []
        self._entries: list = []
        self._seen: dict[records.Where, type] = {}
        self._planned: dict[records.Where, _Planned] = {}
        self.node_where: dict[int, records.Where] = {}
        self.node_op: dict[int, str] = {}
        self.write_node: dict[int, int] = {}
        self._fresh: dict[records.Where, int] = {}
        self._next_fresh = _FRESH
        # ---- handles the walk made, by the plan node that made them.
        #: The `where` of the access that opened the handle, which what goes through it is `after`; `None` for a
        #: statement through a connection that was opened before the call.
        self.opened: dict[int, records.Where | None] = {}
        #: What a database handle reaches: the database the opening `db::open` named.
        self.reached: dict[int, Value] = {}
        #: The `net::connect` accesses on a socket handle: (where, `when` at the connect, the endpoint), in program order.
        self.connects: dict[int, list] = {}
        #: Names of objects opened before the call, by `id` (the object is kept alive by the analysis's own values).
        self._named: dict[int, tuple[str, str] | None] = {}

    # ------------------------------------------------------------------ entry
    def run(self, fn: object, args: Mapping[str, object], *, name: str | None) -> Plan:
        fn = inspect.unwrap(fn)  # type: ignore[arg-type]
        self.plan = Plan(tool=name or getattr(fn, "__name__", "tool"), args=dict(args))
        try:
            node, frame = _function_ast(fn, depth=0)
        except (OSError, TypeError, SyntaxError, ValueError) as exc:
            self.plan.notes.append(f"cannot read the source of the tool: {exc}")
            self._blind_everything()
            return self._finish()
        try:
            bound = inspect.signature(fn).bind(**args)  # type: ignore[arg-type]
        except TypeError as exc:
            self.gap(node, frame, f"the arguments do not fit the tool's signature: {exc}")
            return self._finish()
        given = set(bound.arguments)
        bound.apply_defaults()
        env: dict[str, Value] = {}
        try:  # the process's folder at the start; `os.chdir` changes it as the walk goes
            env[_CWD] = Known(os.getcwd())
        except OSError:
            env[_CWD] = Unknown(why="the current folder does not exist")
        for key, value in bound.arguments.items():
            origin = frozenset({f"arg:{key}"}) if key in given else NO_ORIGIN
            env[key] = Known(value, origin)
            if key in given:
                self.arg_values[key] = value
        if _is_generator(node):
            self.gap(node, frame, "the tool is a generator: its body runs when the result is consumed, not when it is called")
        state = self.block(node.body, _State(env), frame)
        self.plan.returned = state.returned if state.returned is not None else Known(None)
        return self._finish()

    def _finish(self) -> Plan:
        """Take the loop's bookkeeping out of the plan, then finalize it."""
        for node in self.plan.nodes:
            fresh = {r for r in node.guard if isinstance(r, int) and r >= _FRESH}
            node.guard = frozenset(r for r in node.guard if r not in fresh) | ({UNMODELLED} if fresh else set())
            node.obj_deps = frozenset(r for r in node.obj_deps if r < _FRESH)
            node.named_by = frozenset(r for r in node.named_by if r != records.RUN and not (isinstance(r, int) and r >= _FRESH))
            node.chosen_by = frozenset(r for r in node.chosen_by if r != records.RUN and not (isinstance(r, int) and r >= _FRESH))
        return self.plan.finalize()

    def _blind_everything(self) -> None:
        """Without source we know nothing: record one access we cannot name."""
        site = Site("<no source>", 0, 0, "")
        self.plan.nodes.append(
            ResourceNode(1, "code", "exec", None, site, preds=frozenset({ENTRY}), code=True,
                         note="the tool has no readable source")
        )  # fmt: skip
        where = records.Where(records.Site("<no source>", 0, 0, 0, 0))
        self._add(_Planned(where, "unknown::code", records.Expr.of("<no source>"), frozenset(),
                           records.Expr.of("the tool has no readable source")))

    # ------------------------------------------------------------------ statements
    def block(self, stmts: list[ast.stmt], st: _State, frame: _Frame) -> _State:
        for stmt in stmts:
            if st.flow != NEXT:
                break
            self.steps += 1
            if self.steps > MAX_STEPS:
                self.gap(stmt, frame, "analysis budget used up; the rest is not followed", st)
                st.guard |= {UNMODELLED}
                st.exit_guard |= {UNMODELLED}
                break
            handler = getattr(self, "s_" + type(stmt).__name__, None)
            if handler is None:
                self.unsupported(stmt, st, frame)
            else:
                st = handler(stmt, st, frame)
        return st

    def unsupported(self, stmt: ast.stmt, st: _State, frame: _Frame) -> None:
        self.gap(stmt, frame, f"`{type(stmt).__name__}` statements are not analysed", st)
        self.havoc(st, _assigned_names([stmt], st.env), frozenset({UNMODELLED}))
        st.guard |= {UNMODELLED}
        st.exit_guard |= {UNMODELLED}

    def s_Pass(self, stmt: ast.Pass, st: _State, frame: _Frame) -> _State:
        return st

    def s_Global(self, stmt: ast.stmt, st: _State, frame: _Frame) -> _State:
        return st

    s_Nonlocal = s_Global

    def s_Expr(self, stmt: ast.Expr, st: _State, frame: _Frame) -> _State:
        self.eval(stmt.value, st, frame)
        return st

    def s_Assign(self, stmt: ast.Assign, st: _State, frame: _Frame) -> _State:
        value = self.eval(stmt.value, st, frame)
        for target in stmt.targets:
            self.assign(target, value, st, frame)
        return st

    def s_AnnAssign(self, stmt: ast.AnnAssign, st: _State, frame: _Frame) -> _State:
        if stmt.value is not None:
            self.assign(stmt.target, self.eval(stmt.value, st, frame), st, frame)
        return st

    def s_AugAssign(self, stmt: ast.AugAssign, st: _State, frame: _Frame) -> _State:
        load = _as_load(stmt.target)
        current = self.eval(load, st, frame)
        value = self.binary(type(stmt.op), current, self.eval(stmt.value, st, frame))
        self.assign(stmt.target, value, st, frame)
        return st

    def s_Delete(self, stmt: ast.Delete, st: _State, frame: _Frame) -> _State:
        for target in stmt.targets:
            if isinstance(target, ast.Name):
                st.env.pop(target.id, None)
            elif isinstance(target, ast.Subscript) and self.is_environ(target.value, st, frame):
                key = self.eval(target.slice, st, frame)
                self.apply_sink(catalog.method_sink(os.environ, "__delitem__"), catalog.CallView((key,)), target, st, frame)  # type: ignore[arg-type]
            else:
                self.forget_root(target, st)
        return st

    def s_Return(self, stmt: ast.Return, st: _State, frame: _Frame) -> _State:
        value = self.eval(stmt.value, st, frame) if stmt.value is not None else Known(None)
        if st.flow != NEXT:
            return st  # an access in the expression failed: the call ended there
        st.returned = value if st.returned is None else _join_value(st.returned, value, frozenset())
        st.flow = RETURN
        if frame.depth == 0:
            self.exit_item(stmt, frame, st, st.when)
        return st

    def s_Raise(self, stmt: ast.Raise, st: _State, frame: _Frame) -> _State:
        if stmt.exc is not None:
            self.eval(stmt.exc, st, frame)
        if st.flow != NEXT:
            return st
        st.flow = RAISE
        for ctx in self._tries:
            ctx.raised = True
        if not self._tries:
            self.exit_item(stmt, frame, st, st.when)
        return st

    def s_Break(self, stmt: ast.Break, st: _State, frame: _Frame) -> _State:
        st.flow = BREAK
        if self._loopctx:
            self._loopctx[-1].breaks.append(st.when)
        return st

    def s_Continue(self, stmt: ast.Continue, st: _State, frame: _Frame) -> _State:
        st.flow = CONTINUE
        if self._loopctx:
            self._loopctx[-1].continues.append(st.when)
        return st

    def s_Assert(self, stmt: ast.Assert, st: _State, frame: _Frame) -> _State:
        test = self.eval(stmt.test, st, frame)
        if st.flow != NEXT:
            return st
        truth = _truth(test)
        cond = self.condition(stmt.test, test, st, frame)
        base = st.when
        if truth is not True:
            for ctx in self._tries:
                ctx.raised = True
        if truth is False:
            st.flow = RAISE
            if not self._tries:
                self.exit_item(stmt, frame, st, base | _requires(cond, False))
        elif truth is None:
            reasons = _reasons(test)
            st.exit_guard |= reasons
            st.guard |= reasons
            if self._tries or self._deferred:
                # The raise is not an exit here, or the exit waits for a `finally`: the rest carries the negation.
                st.when = base | _requires(cond, True)
            if not self._tries:
                self.exit_item(stmt, frame, None, base | _requires(cond, False))
        st.control |= test.origin
        return st

    def s_Import(self, stmt: ast.Import, st: _State, frame: _Frame) -> _State:
        for alias in stmt.names:
            top = alias.name.split(".")[0]
            target = alias.asname or top
            module = sys.modules.get(alias.name if alias.asname else top)
            if module is None:
                self.gap(stmt, frame, f"module {alias.name} is not loaded, so calls through it are not followed", st)
                st.env[target] = Unknown(why=f"module {alias.name} is not loaded")
            else:
                st.env[target] = Known(module)
        return st

    def s_ImportFrom(self, stmt: ast.ImportFrom, st: _State, frame: _Frame) -> _State:
        module = sys.modules.get(stmt.module or "")
        for alias in stmt.names:
            target = alias.asname or alias.name
            if module is not None and alias.name in vars(module):
                st.env[target] = Known(vars(module)[alias.name])
            else:
                self.gap(stmt, frame, f"{stmt.module}.{alias.name} is not loaded, so calls through it are not followed", st)
                st.env[target] = Unknown(why=f"{stmt.module}.{alias.name} is not loaded")
        return st

    def s_FunctionDef(self, stmt: ast.FunctionDef | ast.AsyncFunctionDef, st: _State, frame: _Frame) -> _State:
        for decorator in stmt.decorator_list:
            self.eval(decorator, st, frame)
        if stmt.decorator_list:
            # The decorator runs now and decides what the name means afterwards; it is not followed.
            self.gap(stmt, frame, f"`{stmt.name}` is decorated: what the decorator makes of it is not followed", st)
        st.env[stmt.name] = Known(self.local_function(stmt, st, frame))
        return st

    s_AsyncFunctionDef = s_FunctionDef

    def s_If(self, stmt: ast.If, st: _State, frame: _Frame) -> _State:
        test = self.eval(stmt.test, st, frame)
        if st.flow != NEXT:
            return st
        truth = _truth(test)
        cond = self.condition(stmt.test, test, st, frame)
        base = st.when
        if truth is not None:
            taken, skipped = (stmt.body, stmt.orelse) if truth else (stmt.orelse, stmt.body)
            added = test.origin - st.control
            st.control |= test.origin
            st.when = base | _requires(cond, truth)
            st = self.block(taken, st, frame)
            st.when = base
            if not _may_exit(skipped):
                # Both branches rejoin here, so what follows does not depend on the test.
                st.control -= added
            return st
        st.control |= test.origin
        reasons = _reasons(test)
        then = self.block(stmt.body, st.fork(guard=st.guard | reasons, when=base | _requires(cond, True)), frame)
        other = self.block(stmt.orelse, st.fork(guard=st.guard | reasons, when=base | _requires(cond, False)), frame)
        return _join(then, other, st, reasons)

    def s_For(self, stmt: ast.For | ast.AsyncFor, st: _State, frame: _Frame) -> _State:
        iterable = self.eval(stmt.iter, st, frame)
        if st.flow != NEXT:
            return st
        if is_handle(iterable):
            lines = self.handle_method(iterable, iterable.value, "__iter__", [])  # type: ignore[union-attr,arg-type]
            iterable = lines if isinstance(lines, Known) else iterable
        elif isinstance(iterable, Known) and handles.is_resource_object(iterable.value):
            lines = self.opened_call(iterable, iterable.value, "__iter__", [], {}, stmt.iter, st, frame)
            iterable = lines if isinstance(lines, (Known, Unknown)) else iterable
            if st.flow != NEXT:
                return st
        added = iterable.origin - st.control
        st.control |= iterable.origin
        items = _finite(iterable)
        pre_guard = st.guard
        ctx = _LoopCtx()
        self._loopctx.append(ctx)
        self.loops.append(0)
        try:
            if items is None:
                self.loops[-1] = records.EVERY
                st = self.loop_once(stmt.body, st, frame, iterable, stmt.target)
            else:
                broke = False
                for number, item in enumerate(items, 1):
                    self.loops[-1] = number
                    self.assign(stmt.target, Known(item, iterable.origin), st, frame)
                    st = self.block(stmt.body, st, frame)
                    ends = list(ctx.continues) + ([st.when] if st.flow == NEXT else [])
                    ctx.continues.clear()
                    if st.flow == BREAK:
                        st.flow, broke = NEXT, True
                        break
                    if st.flow == CONTINUE:
                        st.flow = NEXT
                    if st.flow != NEXT:
                        return st
                    st.when = _meet(ends)
                st.guard = pre_guard | st.exit_guard
                if stmt.orelse and not broke:
                    st = self.block(stmt.orelse, st, frame)
                # The code after the loop is reached by the last pass and by every `break`.
                st.when = _meet(list(ctx.breaks) + ([] if broke else [st.when]))
        finally:
            self.loops.pop()
            self._loopctx.pop()
        st.guard = pre_guard | st.exit_guard
        if not _may_exit(stmt.body, loops=False):
            st.control -= added
        return st

    s_AsyncFor = s_For

    def loop_once(
        self, body: list[ast.stmt], st: _State, frame: _Frame, driver: Value, target: ast.expr | None,
        cond: records.Where | None = None,
    ) -> _State:
        """Analyse a loop whose number of iterations is not known: zero or more passes."""
        reasons = _reasons(driver)
        names = _assigned_names(body, st.env) | (_target_names(target) if target is not None else set())
        inner = st.fork(guard=st.guard | reasons, repeated=True, when=st.when | _requires(cond, True))
        self.havoc(inner, names, reasons)
        if target is not None:
            self.assign(target, unknown_from(driver, why="loop item"), inner, frame)
        inner = self.block(body, inner, frame)
        if inner.flow in (BREAK, CONTINUE):
            inner.flow = NEXT
        skipped = st.fork(when=st.when | _requires(cond, False))
        self.havoc(skipped, names, reasons)
        merged = _join(inner, skipped, st, reasons)
        merged.repeated = st.repeated
        return merged

    def s_While(self, stmt: ast.While, st: _State, frame: _Frame) -> _State:
        pre_guard = st.guard
        count = 0
        ctx = _LoopCtx()
        self._loopctx.append(ctx)
        self.loops.append(1)
        try:
            while True:
                self.loops[-1] = count + 1
                test = self.eval(stmt.test, st, frame)
                if st.flow != NEXT:
                    return st
                st.control |= test.origin
                truth = _truth(test)
                cond = self.condition(stmt.test, test, st, frame)
                base = st.when
                if truth is False:
                    st.when = _meet(list(ctx.breaks) + [st.when])
                    break
                if truth is None or count >= MAX_WHILE:
                    if truth is not None:
                        self.gap(stmt, frame, f"`while` loop followed for {MAX_WHILE} iterations only", st)
                    self.loops[-1] = records.EVERY
                    st = self.loop_once(
                        stmt.body, st, frame, test if truth is None else Unknown(why="long loop"), None, cond
                    )
                    st.when = _meet(list(ctx.breaks) + [st.when])
                    st.guard = pre_guard | st.exit_guard
                    return st
                count += 1
                st.when = base | _requires(cond, True)
                st = self.block(stmt.body, st, frame)
                ends = list(ctx.continues) + ([st.when] if st.flow == NEXT else [])
                ctx.continues.clear()
                if st.flow == BREAK:
                    st.flow = NEXT
                    st.when = _meet(list(ctx.breaks))
                    break
                if st.flow == CONTINUE:
                    st.flow = NEXT
                if st.flow != NEXT:
                    return st
                # Reaching the next test means this one was true, so the next pass does not need to say so.
                st.when = _meet(ends) - _requires(cond, True)
        finally:
            self.loops.pop()
            self._loopctx.pop()
        st.guard = pre_guard | st.exit_guard
        return st

    def s_With(self, stmt: ast.With | ast.AsyncWith, st: _State, frame: _Frame) -> _State:
        for item in stmt.items:
            value = self.eval(item.context_expr, st, frame)
            if item.optional_vars is not None:
                opened = isinstance(value, Known) and handles.is_resource_object(value.value)
                bound = value if is_handle(value) or opened else unknown_from(value, why="context manager")
                self.assign(item.optional_vars, bound, st, frame)
        return self.block(stmt.body, st, frame)

    s_AsyncWith = s_With

    def s_Try(self, stmt: ast.Try, st: _State, frame: _Frame) -> _State:
        ctx = _TryCtx(stmt, frame, st) if stmt.handlers else None
        if ctx is not None:
            self._tries.append(ctx)
        if stmt.finalbody:
            self._deferred.append([])  # exits met before the `finally` block are placed after its items
        mark = len(self._entries)
        try:
            body = self.block(stmt.body, st.fork(), frame)
        finally:
            if ctx is not None:
                self._tries.pop()
        body_accesses = [e.where for e in self._entries[mark:] if isinstance(e, _Planned)]
        names = _assigned_names(stmt.body, st.env)
        handlers = []
        not_raised: frozenset = frozenset()
        for index, handler in enumerate(stmt.handlers):
            hs = st.fork(guard=st.guard | {ON_ERROR}, last=st.last | body.last)
            cond = None
            verdict, cond = self.handler_condition(index, handler, ctx, body, body_accesses, hs, frame)
            if verdict is False:
                continue  # the body cannot have raised into this handler: it is not walked
            hs.when = st.when | _requires(cond, True)
            if verdict is None:
                not_raised |= _requires(cond, False)
            self.havoc(hs, names, frozenset())
            if handler.name:
                hs.env[handler.name] = Unknown(why="exception")
            handlers.append(self.block(handler.body, hs, frame))
            if verdict is True:
                break  # the first handler that takes the failure is the only one that runs
        if body.flow == NEXT and stmt.orelse:
            kept = body.when
            body.when = kept | not_raised
            body = self.block(stmt.orelse, body, frame)
            body.when = kept
        merged = body
        for hs in handlers:
            merged = _join_try(merged, hs, st)
        if stmt.finalbody:
            pending = self._deferred.pop()
            flow, merged.flow = merged.flow, NEXT
            # The `finally` runs whichever way the `try` was left: it does not carry the negated condition of a
            # `return` in the body. The exits that wait for it are placed after its items, which is where the
            # code after the `try` sees them.
            merged.when = st.when
            merged = self.block(stmt.finalbody, merged, frame)
            if merged.flow == NEXT:
                merged.flow = flow
            for entry in pending:
                self.place_exit(entry)
        return merged

    def handler_condition(
        self, index: int, handler: ast.ExceptHandler, ctx: _TryCtx | None, body: _State,
        body_accesses: list[records.Where], st: _State, frame: _Frame,
    ) -> tuple[bool | None, records.Where | None]:  # fmt: skip
        """Decide the condition "the body raised into this handler" and put it in `S` unless it is false."""
        text = f"the body raised {ast.unparse(handler.type)}" if handler.type is not None else "the body raised"
        if ctx is not None and ctx.verdicts is not None:
            verdict = ctx.verdicts[index]
            reads = frozenset({ctx.failed_at}) if ctx.failed_at is not None else frozenset()
        else:
            reads = frozenset(body_accesses)
            raised = body.flow == RAISE or (ctx is not None and ctx.raised)
            done = all(w in self.known and not self.known[w].failed for w in body_accesses)
            verdict = False if (done and not raised) else None
        if verdict is False:
            return False, None
        if verdict is None:
            expr = records.Expr.wait(text, reads or {records.RUN})
        else:
            expr = records.Expr.of(True, text, reads)
        return verdict, self._add(records.Cond(self.where(handler, frame), expr))


    def s_Match(self, stmt: ast.Match, st: _State, frame: _Frame) -> _State:
        subject = self.eval(stmt.subject, st, frame)
        if st.flow != NEXT:
            return st
        # Which case is taken: its number from 0, `-1` if none, `None` if it cannot be told yet.
        decided: int | None = -1
        bound: dict[str, Value] = {}
        for index, case in enumerate(stmt.cases):
            matched, bindings = self.match_pattern(case.pattern, subject, st, frame)
            if matched is False:
                continue
            if matched is None:
                decided = None
                break
            if case.guard is not None:
                probe = st.fork()
                probe.env.update(bindings)
                guard = _truth(self.eval(case.guard, probe, frame))
                if guard is False:
                    continue
                if guard is None:
                    decided = None
                    break
            decided, bound = index, bindings
            break
        cond = self.condition(stmt.subject, subject, st, frame, outcome=decided)
        base = st.when
        if decided is not None:
            if decided < 0:
                return st
            st.control |= subject.origin
            st.when = base | _requires(cond, decided)
            st.env.update(bound)
            st = self.block(stmt.cases[decided].body, st, frame)
            st.when = base
            return st
        st.control |= subject.origin
        reasons = _reasons(subject)
        states = []
        for index, case in enumerate(stmt.cases):
            fork = st.fork(guard=st.guard | reasons, when=base | _requires(cond, index))
            matched, bindings = self.match_pattern(case.pattern, subject, st, frame)
            for name in _pattern_names(case.pattern):
                fork.env[name] = bindings.get(name) or unknown_from(subject, why="match capture")
            if case.guard is not None:
                self.eval(case.guard, fork, frame)
            states.append(self.block(case.body, fork, frame))
        last = stmt.cases[-1]
        if last.guard is not None or not (isinstance(last.pattern, ast.MatchAs) and last.pattern.pattern is None):
            states.append(st.fork(guard=st.guard | reasons, when=base | _requires(cond, -1)))
        merged = states[0]
        for other in states[1:]:
            merged = _join(merged, other, st, reasons)
        return merged

    def match_pattern(
        self, pattern: ast.pattern, subject: Value, st: _State, frame: _Frame
    ) -> tuple[bool | None, dict[str, Value]]:
        """Whether the subject matches the pattern (`None`: cannot be told) and what the pattern binds."""
        if isinstance(pattern, ast.MatchValue):
            value = self.eval(pattern.value, st, frame)
            if plain(subject, value):
                try:
                    return bool(subject.value == value.value), {}  # type: ignore[union-attr]
                except Exception:  # noqa: BLE001
                    return None, {}
            return None, {}
        if isinstance(pattern, ast.MatchSingleton):
            if plain(subject):
                return subject.value is pattern.value, {}  # type: ignore[union-attr]
            return None, {}
        if isinstance(pattern, ast.MatchAs):
            if pattern.pattern is None:
                return True, ({pattern.name: subject} if pattern.name else {})
            matched, bindings = self.match_pattern(pattern.pattern, subject, st, frame)
            if matched is not False and pattern.name:
                bindings = {**bindings, pattern.name: subject}
            return matched, bindings
        if isinstance(pattern, ast.MatchOr):
            outcome: bool | None = False
            for alternative in pattern.patterns:
                matched, bindings = self.match_pattern(alternative, subject, st, frame)
                if matched is True and outcome is False:
                    return True, bindings
                if matched is not False:
                    outcome = None
            return outcome, {}
        return None, {}

    # ------------------------------------------------------------------ assignment
    def assign(self, target: ast.expr, value: Value, st: _State, frame: _Frame) -> None:
        if isinstance(target, ast.Name):
            st.env[target.id] = value
        elif isinstance(target, (ast.Tuple, ast.List)):
            items = _finite(value) if plain(value) else None
            if items is not None and len(items) == len(target.elts) and not any(
                isinstance(e, ast.Starred) for e in target.elts
            ):
                for element, item in zip(target.elts, items):
                    self.assign(element, Known(item, value.origin), st, frame)
            else:
                for element in target.elts:
                    inner = element.value if isinstance(element, ast.Starred) else element
                    self.assign(inner, unknown_from(value, why="unpacking"), st, frame)
        elif isinstance(target, ast.Subscript) and self.is_environ(target.value, st, frame):
            # `os.environ["K"] = v` writes an environment variable.
            key = self.eval(target.slice, st, frame)
            self.apply_sink(catalog.method_sink(os.environ, "__setitem__"), catalog.CallView((key, value)), target, st, frame)  # type: ignore[arg-type]
        elif isinstance(target, ast.Subscript) and isinstance(target.value, ast.Name):
            name = target.value.id
            base = st.env.get(name)
            key = self.eval(target.slice, st, frame)
            if base is not None and plain(base, key, value) and isinstance(base.value, (list, dict)):  # type: ignore[union-attr]
                try:
                    copy = base.value.copy()  # type: ignore[union-attr]
                    copy[key.value] = value.value  # type: ignore[union-attr]
                    self.forget_aliases(st, base.value, name)  # type: ignore[union-attr]
                    st.env[name] = Known(copy, origin_of(base, key, value))
                    return
                except Exception:  # noqa: BLE001 - fall through to unknown
                    pass
            if isinstance(base, Known):
                self.forget_aliases(st, base.value, name)
            st.env[name] = unknown_from(*(v for v in (base, key, value) if v is not None), why="item assignment")
        elif isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name):
            name = target.value.id
            base = st.env.get(name)
            if base is None:
                base = self.eval(target.value, st, frame)  # a global or a module
            if isinstance(base, Known) and isinstance(base.value, (types.ModuleType, type)):
                # `os.remove = other` changes what every later call through the module means.
                self.gap(target, frame, f"an attribute of `{name}` is replaced: later calls through it are not followed", st)
            elif is_handle(base):
                pass  # `handle.attr = value` does not change the resource
            elif name in st.env or isinstance(base, Known):
                st.env[name] = unknown_from(value, why="attribute assignment")
        elif isinstance(target, (ast.Subscript, ast.Attribute)):
            self.forget_root(target, st)
        elif isinstance(target, ast.Starred):
            self.assign(target.value, unknown_from(value, why="unpacking"), st, frame)

    def is_environ(self, node: ast.expr, st: _State, frame: _Frame) -> bool:
        """True when the expression is `os.environ` (written as a name or an attribute chain, which has no side effect)."""
        if not isinstance(node, (ast.Name, ast.Attribute)):
            return False
        value = self.eval(node, st, frame)
        return isinstance(value, Known) and isinstance(value.value, os._Environ)

    def forget_root(self, target: ast.expr, st: _State) -> None:
        """`a.b[0] = x` or `del a["k"]["j"]`: the variable `a` holds a value that has changed in a way we do not track."""
        root = _root_name(target)
        if root is not None and root in st.env:
            st.env[root] = unknown_from(st.env[root], why="changed in place")

    def forget_aliases(self, st: _State, container: object, except_name: str | None) -> None:
        """Other variables that hold the very same list, dict or set (or hold it inside) must not keep the old content."""
        for other in _sharing(st.env, container):
            if other != except_name:
                st.env[other] = unknown_from(st.env[other], why="changed in place")

    def havoc(self, st: _State, names: set[str], reasons: frozenset) -> None:
        """Forget the listed variables: they change in code we do not follow step by step."""
        deps = frozenset(r for r in reasons if isinstance(r, int))
        for name in names:
            st.env[name] = Unknown(deps, "changes in a loop or branch", NO_ORIGIN if name != _CWD else frozenset({records.RUN}))

    # ------------------------------------------------------------------ expressions
    def eval(self, node: ast.expr | None, st: _State, frame: _Frame) -> Value:
        if node is None:
            return Known(None)
        handler = getattr(self, "e_" + type(node).__name__, None)
        if handler is None:
            self.gap(node, frame, f"`{type(node).__name__}` expressions are not analysed", st)
            return Unknown(why=type(node).__name__)
        return handler(node, st, frame)

    def e_Yield(self, node: ast.Yield, st: _State, frame: _Frame) -> Value:
        # Evaluate the yielded expression so that what it touches is listed; the rest is not followed.
        value = self.eval(node.value, st, frame)
        self.gap(node, frame, "`yield`: the code after it runs when the generator is consumed, which is not followed", st)
        return unknown_from(value, why="yield")

    def e_YieldFrom(self, node: ast.YieldFrom, st: _State, frame: _Frame) -> Value:
        value = self.eval(node.value, st, frame)
        self.gap(node, frame, "`yield from`: the code it delegates to runs when the generator is consumed, which is not followed", st)
        return unknown_from(value, why="yield from")

    def e_Constant(self, node: ast.Constant, st: _State, frame: _Frame) -> Value:
        return Known(node.value)

    def e_Name(self, node: ast.Name, st: _State, frame: _Frame) -> Value:
        if node.id in st.env:
            return st.env[node.id]
        for scope in (frame.closure, frame.globals, vars(builtins)):
            if node.id in scope:
                return Known(scope[node.id])
        return Unknown(why=f"name {node.id} is not bound")

    def e_NamedExpr(self, node: ast.NamedExpr, st: _State, frame: _Frame) -> Value:
        value = self.eval(node.value, st, frame)
        self.assign(node.target, value, st, frame)
        return value

    def e_Await(self, node: ast.Await, st: _State, frame: _Frame) -> Value:
        return self.eval(node.value, st, frame)

    def e_Attribute(self, node: ast.Attribute, st: _State, frame: _Frame) -> Value:
        base = self.eval(node.value, st, frame)
        return self.attribute(base, node.attr)

    def attribute(self, base: Value, name: str) -> Value:
        if isinstance(base, Unknown):
            keeps = base.of if base.of is not None and _is_path(base.of) and name in catalog.PATH_RETURNING else None
            return unknown_from(base, why=f".{name}", of=keeps)
        obj = base.value
        if isinstance(obj, Handle):
            if name == "name" and obj.obj is not None:
                return Known(obj.obj, base.origin)
            if name in _HANDLE_METHODS or (obj.cls in _HANDLE_TYPES and name in _LOOP_HANDLE_METHODS):
                return Known(_HandleMethod(base, obj, name), base.origin)
            if obj.cls == "db" and name in ("rowcount", "lastrowid"):
                found = self.statement_attribute(obj, name, base.origin)
                if found is not None:
                    return found
            origin = base.origin
            if obj.node in self.performed_nodes():
                origin = origin | {records.RUN}  # the access is done and its snapshot cannot give this value
            return Unknown(frozenset({obj.node}), f".{name}", origin)
        if not isinstance(obj, (types.ModuleType, type, os._Environ)) and not isinstance(obj, _SAFE_TYPES):
            found = _instance_attribute(obj, name)
            if found is not _MISSING:
                return Known(found, base.origin)
        try:
            if isinstance(obj, types.ModuleType):
                found = vars(obj).get(name, _MISSING)
                if found is _MISSING:
                    return Unknown(why=f"{obj.__name__}.{name} is not loaded")
                return Known(found, base.origin)
            if isinstance(obj, type) or isinstance(obj, _SAFE_TYPES) or isinstance(obj, os._Environ):
                return Known(getattr(obj, name), base.origin)
        except Exception:  # noqa: BLE001 - a failing attribute is simply unknown
            return Unknown(why=f".{name} failed", origin=base.origin)
        return Unknown(why=f".{name} of {type(obj).__name__}", origin=base.origin)

    def statement_attribute(self, handle: Handle, name: str, origin: frozenset) -> Value | None:
        """`cursor.rowcount` and `cursor.lastrowid`: the attribute of the statement's snapshot, once it is performed."""
        where = self.node_where.get(handle.node)
        result = self.known.get(where) if where is not None else None
        if result is None or result.failed or self.node_op.get(handle.node) not in ("read", "write"):
            return None
        value = result.value
        if isinstance(value, catalog.Snap):
            if hasattr(value, name):
                return Known(getattr(value, name), origin | {handle.node})
            return None
        if name == "rowcount" and isinstance(value, int) and not isinstance(value, bool):
            return Known(value, origin | {handle.node})  # a snapshot that is only the row count
        return None

    def e_Subscript(self, node: ast.Subscript, st: _State, frame: _Frame) -> Value:
        base = self.eval(node.value, st, frame)
        key = self.eval(node.slice, st, frame)
        if isinstance(base, Known) and isinstance(base.value, os._Environ):
            sink = catalog.method_sink(base.value, "__getitem__")
            return self.apply_sink(sink, catalog.CallView((key,)), node, st, frame, fn=base.value.__getitem__)  # type: ignore[arg-type]
        if plain(base, key) and isinstance(base.value, _SAFE_TYPES):  # type: ignore[union-attr]
            try:
                return Known(base.value[key.value], origin_of(base, key))  # type: ignore[index,union-attr]
            except Exception:  # noqa: BLE001
                return Unknown(why="subscript failed", origin=origin_of(base, key))
        return unknown_from(base, key, why="subscript")

    def e_Slice(self, node: ast.Slice, st: _State, frame: _Frame) -> Value:
        parts = [self.eval(p, st, frame) for p in (node.lower, node.upper, node.step)]
        if plain(*parts):
            return Known(slice(*(p.value for p in parts)), origin_of(*parts))  # type: ignore[union-attr]
        return unknown_from(*parts, why="slice")

    def e_Tuple(self, node: ast.Tuple | ast.List | ast.Set, st: _State, frame: _Frame) -> Value:
        values: list[Value] = []
        items: list[object] = []
        parts: list[Value] = []  # one value per item, as the display writes them
        for element in node.elts:
            if isinstance(element, ast.Starred):
                inner = self.eval(element.value, st, frame)
                values.append(inner)
                spread = _finite(inner) if plain(inner) else None
                if spread is None:
                    values.append(Unknown(why="starred"))
                else:
                    items.extend(spread)
                    parts.extend(Known(item, inner.origin) for item in spread)
            else:
                value = self.eval(element, st, frame)
                values.append(value)
                parts.append(value)
                if plain(value):
                    items.append(value.value)  # type: ignore[union-attr]
        if not plain(*values):
            ordered = not isinstance(node, ast.Set) and not any(isinstance(e, ast.Starred) for e in node.elts)
            if any(_carries_code(v) for v in values):
                self.gap(node, frame, "a collection that holds a function which touches resources, and unknown items", st)
            return unknown_from(*values, why="collection with unknown items", parts=tuple(values) if ordered else None)
        kind = {ast.Tuple: tuple, ast.List: list, ast.Set: set}[type(node)]
        try:
            return Known(kind(items), origin_of(*values), tuple(parts) if kind is not set else None)
        except TypeError:
            return Unknown(why="unhashable item", origin=origin_of(*values))

    e_List = e_Tuple
    e_Set = e_Tuple

    def e_Dict(self, node: ast.Dict, st: _State, frame: _Frame) -> Value:
        values: list[Value] = []
        out: dict = {}
        for key_node, value_node in zip(node.keys, node.values):
            value = self.eval(value_node, st, frame)
            values.append(value)
            if key_node is None:
                if plain(value) and isinstance(value.value, dict):  # type: ignore[union-attr]
                    out.update(value.value)  # type: ignore[union-attr]
                else:
                    values.append(Unknown(why="dict spread"))
                continue
            key = self.eval(key_node, st, frame)
            values.append(key)
            if plain(key, value):
                try:
                    out[key.value] = value.value  # type: ignore[union-attr]
                except TypeError:
                    values.append(Unknown(why="unhashable key"))
        if not plain(*values):
            if any(_carries_code(v) for v in values):
                self.gap(node, frame, "a dict that holds a function which touches resources, and unknown items", st)
            return unknown_from(*values, why="dict with unknown items")
        return Known(out, origin_of(*values))

    def e_JoinedStr(self, node: ast.JoinedStr, st: _State, frame: _Frame) -> Value:
        parts = [self.eval(v, st, frame) for v in node.values]
        if plain(*parts):
            return Known("".join(str(p.value) for p in parts), origin_of(*parts))  # type: ignore[union-attr]
        return unknown_from(*parts, why="f-string")

    def e_FormattedValue(self, node: ast.FormattedValue, st: _State, frame: _Frame) -> Value:
        value = self.eval(node.value, st, frame)
        spec = self.eval(node.format_spec, st, frame) if node.format_spec is not None else Known("")
        if not plain(value, spec):
            return unknown_from(value, spec, why="f-string")
        item = value.value  # type: ignore[union-attr]
        if node.conversion == ord("r"):
            item = repr(item)
        elif node.conversion == ord("s"):
            item = str(item)
        elif node.conversion == ord("a"):
            item = ascii(item)
        try:
            return Known(format(item, spec.value), origin_of(value, spec))  # type: ignore[union-attr,arg-type]
        except Exception:  # noqa: BLE001
            return Unknown(why="format failed", origin=origin_of(value, spec))

    def e_UnaryOp(self, node: ast.UnaryOp, st: _State, frame: _Frame) -> Value:
        operand = self.eval(node.operand, st, frame)
        if isinstance(node.op, ast.Not) and is_handle(operand):
            return Known(False, operand.origin)
        if plain(operand) and isinstance(operand.value, _SAFE_TYPES):  # type: ignore[union-attr]
            try:
                return Known(_UNARY[type(node.op)](operand.value), operand.origin)  # type: ignore[union-attr]
            except Exception:  # noqa: BLE001
                return Unknown(why="operator failed", origin=operand.origin)
        return unknown_from(operand, why="operator")

    def e_BinOp(self, node: ast.BinOp, st: _State, frame: _Frame) -> Value:
        left = self.eval(node.left, st, frame)
        right = self.eval(node.right, st, frame)
        return self.binary(type(node.op), left, right)

    def binary(self, op: type, left: Value, right: Value) -> Value:
        if (
            plain(left, right)
            and isinstance(left.value, _SAFE_TYPES)  # type: ignore[union-attr]
            and isinstance(right.value, _SAFE_TYPES)  # type: ignore[union-attr]
            and not _too_big(op, left.value, right.value)  # type: ignore[union-attr]
        ):
            try:
                return Known(_BINARY[op](left.value, right.value), origin_of(left, right))  # type: ignore[union-attr]
            except Exception:  # noqa: BLE001
                return Unknown(why="operator failed", origin=origin_of(left, right))
        of = pathlib.Path if op is ast.Div and (_path_valued(left) or _path_valued(right)) else None
        return unknown_from(left, right, why="operator", of=of)

    def e_BoolOp(self, node: ast.BoolOp, st: _State, frame: _Frame) -> Value:
        is_and = isinstance(node.op, ast.And)
        seen: list[Value] = []
        saved_guard = st.guard
        saved_when = st.when
        result: Value | None = None
        for position, operand in enumerate(node.values):
            value = self.eval(operand, st, frame)
            seen.append(value)
            truth = _truth(value)
            if position < len(node.values) - 1:
                cond = self.condition(operand, value, st, frame)
                if truth is None or truth is is_and:
                    st.when = st.when | _requires(cond, is_and)  # the later operands run only then
            if truth is None:
                # Later operands may or may not be evaluated.
                st.guard = st.guard | _reasons(value)
                continue
            if truth is (not is_and):
                result = value if plain(*seen) or len(seen) == 1 else unknown_from(*seen, why="boolean")
                break
        st.guard = saved_guard
        st.when = saved_when
        if result is not None:
            return result if plain(*seen[:-1]) else unknown_from(*seen, why="boolean")
        if plain(*seen) or all(_truth(v) is not None for v in seen):
            return seen[-1]
        return unknown_from(*seen, why="boolean")

    def e_Compare(self, node: ast.Compare, st: _State, frame: _Frame) -> Value:
        left = self.eval(node.left, st, frame)
        operands = [left]
        outcome: Value = Known(True)
        for op, comparator in zip(node.ops, node.comparators):
            right = self.eval(comparator, st, frame)
            operands.append(right)
            if (
                isinstance(op, (ast.In, ast.NotIn))
                and isinstance(right, Known)
                and isinstance(right.value, os._Environ)
            ):
                sink = catalog.method_sink(right.value, "__contains__")
                outcome = self.apply_sink(sink, catalog.CallView((left,)), node, st, frame, fn=right.value.__contains__)  # type: ignore[arg-type]
            elif isinstance(op, (ast.Is, ast.IsNot)) and (is_handle(left) or is_handle(right)):
                none_side = right if is_handle(left) else left
                if plain(none_side) and none_side.value is None:  # type: ignore[union-attr]
                    outcome = Known(isinstance(op, ast.IsNot), origin_of(left, right))
                else:
                    outcome = unknown_from(left, right, why="comparison")
            elif plain(left, right) and _comparable(left.value, right.value):  # type: ignore[union-attr]
                try:
                    outcome = Known(bool(_COMPARE[type(op)](left.value, right.value)), origin_of(left, right))  # type: ignore[union-attr]
                except Exception:  # noqa: BLE001
                    outcome = Unknown(why="comparison failed", origin=origin_of(left, right))
            else:
                outcome = unknown_from(left, right, why="comparison")
            if _truth(outcome) is False:
                return Known(False, origin_of(*operands))
            if isinstance(outcome, Unknown):
                return unknown_from(*operands, outcome, why="comparison")
            left = right
        return Known(True, origin_of(*operands))

    def e_IfExp(self, node: ast.IfExp, st: _State, frame: _Frame) -> Value:
        test = self.eval(node.test, st, frame)
        truth = _truth(test)
        cond = self.condition(node.test, test, st, frame)
        base = st.when
        if truth is not None:
            saved_control = st.control
            st.control |= test.origin
            st.when = base | _requires(cond, truth)
            value = self.eval(node.body if truth else node.orelse, st, frame)
            st.when = base
            st.control = saved_control
            return value
        saved = st.guard
        st.guard = st.guard | _reasons(test)
        st.when = base | _requires(cond, True)
        a = self.eval(node.body, st, frame)
        st.when = base | _requires(cond, False)
        b = self.eval(node.orelse, st, frame)
        st.when = base
        st.guard = saved
        return unknown_from(test, a, b, why="conditional expression")

    def e_Lambda(self, node: ast.Lambda, st: _State, frame: _Frame) -> Value:
        return Known(self.local_function(node, st, frame))

    def e_Starred(self, node: ast.Starred, st: _State, frame: _Frame) -> Value:
        return self.eval(node.value, st, frame)

    def e_ListComp(self, node: ast.ListComp | ast.SetComp | ast.GeneratorExp, st: _State, frame: _Frame) -> Value:
        out: list[Value] = []
        drivers: list[Value] = []
        inner = st.fork()
        exact = self.comprehension(
            node.generators, 0, inner, frame, lambda s: out.append(self.eval(node.elt, s, frame)), st, drivers
        )
        self.carry_flow(inner, st)
        if exact and plain(*out):
            items = [v.value for v in out]  # type: ignore[union-attr]
            try:
                made: object = set(items) if isinstance(node, ast.SetComp) else list(items)
            except TypeError:
                return Unknown(why="unhashable item", origin=origin_of(*out))
            return Known(made, origin_of(*out, *drivers))
        return unknown_from(*out, *drivers, why="comprehension")

    e_SetComp = e_ListComp
    e_GeneratorExp = e_ListComp

    def e_DictComp(self, node: ast.DictComp, st: _State, frame: _Frame) -> Value:
        pairs: list[tuple[Value, Value]] = []
        drivers: list[Value] = []
        inner = st.fork()
        exact = self.comprehension(
            node.generators, 0, inner, frame,
            lambda s: pairs.append((self.eval(node.key, s, frame), self.eval(node.value, s, frame))), st, drivers,
        )  # fmt: skip
        self.carry_flow(inner, st)
        flat = [v for pair in pairs for v in pair]
        if exact and plain(*flat):
            try:
                return Known({k.value: v.value for k, v in pairs}, origin_of(*flat, *drivers))  # type: ignore[union-attr]
            except TypeError:
                pass
        return unknown_from(*flat, *drivers, why="comprehension")

    def comprehension(
        self, generators: list[ast.comprehension], index: int, inner: _State, frame: _Frame, emit, outer: _State,
        drivers: list[Value] | None = None,
    ) -> bool:  # fmt: skip
        """Run the loops of a comprehension. Returns False if any part was not followed exactly.

        `drivers` collects what the loops run over: the result depends on them (the count of lines of a file is
        chosen by the file)."""
        if index == len(generators):
            emit(inner)
            outer.last = inner.last
            return True
        gen = generators[index]
        iterable = self.eval(gen.iter, inner, frame)
        if is_handle(iterable):
            lines = self.handle_method(iterable, iterable.value, "__iter__", [])  # type: ignore[union-attr,arg-type]
            iterable = lines if isinstance(lines, Known) else iterable
        elif isinstance(iterable, Known) and handles.is_resource_object(iterable.value):
            lines = self.opened_call(iterable, iterable.value, "__iter__", [], {}, gen.iter, inner, frame)
            iterable = lines if isinstance(lines, (Known, Unknown)) else iterable
        items = _finite(iterable)
        saved_when = inner.when
        if drivers is not None:
            drivers.append(iterable)
        if items is None:
            saved_guard, saved_repeat = inner.guard, inner.repeated
            inner.guard = inner.guard | _reasons(iterable)
            inner.repeated = True
            self.assign(gen.target, unknown_from(iterable, why="loop item"), inner, frame)
            self.loops.append(records.EVERY)
            try:
                for condition in gen.ifs:
                    value = self.eval(condition, inner, frame)
                    inner.when = inner.when | _requires(self.condition(condition, value, inner, frame), True)
                self.comprehension(generators, index + 1, inner, frame, emit, outer, drivers)
            finally:
                self.loops.pop()
            inner.guard, inner.repeated, inner.when = saved_guard, saved_repeat, saved_when
            return False
        exact = True
        self.loops.append(0)
        try:
            for number, item in enumerate(items, 1):
                self.loops[-1] = number
                self.assign(gen.target, Known(item, iterable.origin), inner, frame)
                keep: bool | None = True
                saved_guard = inner.guard
                for condition in gen.ifs:
                    value = self.eval(condition, inner, frame)
                    truth = _truth(value)
                    cond = self.condition(condition, value, inner, frame)
                    if truth is False:
                        keep = False
                        break
                    inner.when = inner.when | _requires(cond, True)
                    if truth is None:
                        keep, exact = None, False
                        inner.guard = inner.guard | {UNMODELLED}
                if keep is not False:
                    exact = self.comprehension(generators, index + 1, inner, frame, emit, outer, drivers) and exact
                inner.guard = saved_guard
                inner.when = saved_when
                if inner.flow != NEXT:
                    break
        finally:
            self.loops.pop()
        return exact

    def carry_flow(self, inner: _State, outer: _State) -> None:
        """A failed access inside a comprehension ends the call: the state the comprehension ran in says so."""
        if inner.flow == RAISE and outer.flow == NEXT:
            outer.flow = RAISE
            outer.exited = inner.exited

    # ------------------------------------------------------------------ calls
    def e_Call(self, node: ast.Call, st: _State, frame: _Frame) -> Value:
        if isinstance(node.func, ast.Attribute):
            receiver = self.eval(node.func.value, st, frame)
            args, kwargs, exact = self.arguments(node, st, frame)
            return self.call_method(receiver, node.func.attr, args, kwargs, exact, node, st, frame)
        func = self.eval(node.func, st, frame)
        args, kwargs, exact = self.arguments(node, st, frame)
        return self.call_value(func, args, kwargs, exact, node, st, frame)

    def arguments(self, node: ast.Call, st: _State, frame: _Frame) -> tuple[list[Value], dict[str, Value], bool]:
        args: list[Value] = []
        kwargs: dict[str, Value] = {}
        exact = True
        for arg in node.args:
            if isinstance(arg, ast.Starred):
                value = self.eval(arg.value, st, frame)
                items = _finite(value) if plain(value) else None
                if items is None:
                    args.append(unknown_from(value, why="starred argument"))
                    exact = False
                else:
                    args.extend(Known(item, value.origin) for item in items)
            else:
                args.append(self.eval(arg, st, frame))
        for keyword in node.keywords:
            value = self.eval(keyword.value, st, frame)
            if keyword.arg is None:
                if plain(value) and isinstance(value.value, dict):  # type: ignore[union-attr]
                    kwargs.update({str(k): Known(v, value.origin) for k, v in value.value.items()})  # type: ignore[union-attr]
                else:
                    kwargs["**"] = unknown_from(value, why="keyword spread")
                    exact = False
            else:
                kwargs[keyword.arg] = value
        return args, kwargs, exact

    def call_method(
        self, receiver: Value, name: str, args: list[Value], kwargs: dict[str, Value], exact: bool,
        node: ast.Call, st: _State, frame: _Frame,
    ) -> Value:  # fmt: skip
        everything = (receiver, *args, *kwargs.values())
        if isinstance(receiver, Unknown):
            if receiver.of is not None:
                sink = catalog.method_sink_for_type(receiver.of, name)
                if sink is not None:
                    return self.apply_sink(sink, catalog.CallView(tuple(args), kwargs, receiver), node, st, frame)
                if _is_path(receiver.of) and name in catalog.PATH_RETURNING:
                    return unknown_from(*everything, why=f".{name}()", of=receiver.of)
            if name in _PATH_ONLY_METHODS or (name == "replace" and len(args) == 1):
                self.gap(node, frame, f"`.{name}()` on a value of unknown type, which may be a path", st)
            return unknown_from(*everything, why=f".{name}()")
        obj = receiver.value
        if isinstance(obj, Handle):
            return self.handle_call(receiver, obj, name, args, kwargs, node, st, frame)
        if isinstance(obj, (types.ModuleType, type)) and not isinstance(obj, _Local):
            target = self.attribute(receiver, name)
            return self.call_value(target, args, kwargs, exact, node, st, frame)
        if handles.is_resource_object(obj):
            done = self.opened_call(receiver, obj, name, args, kwargs, node, st, frame)
            if done is not _NOT_MODELLED:
                return done
        sink = catalog.method_sink(obj, name)
        if sink is not None:
            return self.apply_sink(
                sink, catalog.CallView(tuple(args), kwargs, receiver), node, st, frame, fn=_bound_method(obj, name)
            )
        found = _instance_attribute(obj, name)
        if isinstance(found, types.MethodType) and _is_user_function(found.__func__):
            # A method of the tool's own class is walked like a helper, with the instance as `self`.
            return self.call_user(found.__func__, [receiver, *args], kwargs, exact, node, st, frame)
        mutable: tuple[type, ...] = (list, dict, set, bytearray)
        if name in catalog.MUTATING_METHODS and isinstance(obj, mutable) and isinstance(node.func, ast.Attribute):
            if name == "sort" and any(_carries_code(v) for v in kwargs.values()):
                self.opaque("list.sort", node, frame, kwargs.values(), st=st)
            if isinstance(node.func.value, ast.Name):
                return self.mutate(node.func.value.id, receiver, name, args, kwargs, st)
            self.forget_root(node.func.value, st)  # `d["k"].append(x)`: the variable `d` holds a list that has changed
            self.forget_aliases(st, obj, None)
            return unknown_from(*everything, why=f".{name}()")
        if catalog.is_pure_method(obj, name) and exact:
            if plain(*everything):
                try:
                    result = getattr(obj, name)(*(a.value for a in args), **{k: v.value for k, v in kwargs.items()})  # type: ignore[union-attr]
                except Exception:  # noqa: BLE001
                    return Unknown(why=f".{name}() failed", origin=origin_of(*everything))
                return Known(_settle(result), origin_of(*everything))
            return unknown_from(*everything, why=f".{name}()")
        fresh = self.opaque(f"{type(obj).__name__}.{name}", node, frame, everything, st=st, receiver=True)
        return _with_deps(unknown_from(*everything, why=f"{type(obj).__name__}.{name}() is not modelled"), fresh)

    def mutate(self, variable: str, receiver: Value, name: str, args: list[Value], kwargs: dict[str, Value], st: _State) -> Value:
        """Apply an in-place change to a copy of a known container and rebind the variable."""
        everything = (receiver, *args, *kwargs.values())
        if plain(*everything):
            try:
                copy = receiver.value.copy()  # type: ignore[union-attr]
                result = getattr(copy, name)(*(a.value for a in args), **{k: v.value for k, v in kwargs.items()})  # type: ignore[union-attr]
                self.forget_aliases(st, receiver.value, variable)  # type: ignore[union-attr]
                st.env[variable] = Known(copy, origin_of(*everything))
                return Known(result, origin_of(*everything))
            except Exception:  # noqa: BLE001
                pass
        if isinstance(receiver, Known):
            self.forget_aliases(st, receiver.value, variable)
        st.env[variable] = unknown_from(*everything, why=f".{name}() with unknown items")
        return unknown_from(*everything, why=f".{name}()")

    def handle_method(self, receiver: Value, handle: Handle, name: str, args: list[Value], st: _State | None = None) -> Value:
        if name in catalog.HANDLE_SELF:
            return receiver
        if name in catalog.HANDLE_QUIET:
            if name in ("write", "writelines") and args:
                self.record_write(handle, name, args[0], st)
            return Known(None)
        if name in catalog.HANDLE_READS:
            content = self.content_of(handle)
            if content is not _MISSING:
                origin = receiver.origin | {handle.node}
                if name == "read" and not args:
                    return Known(content, origin)
                if name in ("readlines", "__iter__") and isinstance(content, (str, bytes)):
                    return Known(content.splitlines(keepends=True), origin)
        origin = receiver.origin
        if name in catalog.HANDLE_READS and handle.node in self.performed_nodes():
            origin = origin | {records.RUN}  # the open is done and its snapshot cannot give this value: only the tool has it
        return Unknown(frozenset({handle.node}), f".{name}()", origin)

    def performed_nodes(self) -> set[int]:
        """The ids of the plan nodes whose access has been performed without failing."""
        return {
            node for node, where in self.node_where.items()
            if where in self.known and not self.known[where].failed
        }  # fmt: skip

    def content_of(self, handle: Handle) -> object:
        if handle.obj is None or handle.cls != "file":
            return _MISSING
        where = self.node_where.get(handle.node)
        result = self.known.get(where) if where is not None else None
        if result is None or result.failed or result.value is records.MISSING or self.node_op.get(handle.node) != "read":
            return _MISSING
        value = result.value
        if isinstance(value, (bytes, bytearray)):
            if "b" in handle.mode:
                return bytes(value)
            try:
                return bytes(value).decode("utf-8")
            except UnicodeDecodeError:
                return _MISSING
        return value if isinstance(value, str) else _MISSING

    def call_value(
        self, func: Value, args: list[Value], kwargs: dict[str, Value], exact: bool,
        node: ast.Call, st: _State, frame: _Frame,
    ) -> Value:  # fmt: skip
        everything = (func, *args, *kwargs.values())
        if isinstance(func, Unknown):
            self.gap(node, frame, f"call of a function that is not known ({func.why or 'unknown'}): it could be anything", st)
            return unknown_from(*everything, why="call of an unknown function")
        target = func.value
        if isinstance(target, _Local):
            return self.call_local(target, args, kwargs, exact, node, st, frame)
        if isinstance(target, _HandleMethod):
            return self.handle_call(target.receiver, target.handle, target.name, args, kwargs, node, st, frame)
        if isinstance(target, functools.partial):
            target = _Partial(
                Known(target.func, func.origin),
                tuple(Known(a, func.origin) for a in target.args),
                {k: Known(v, func.origin) for k, v in target.keywords.items()},
            )
        if isinstance(target, _Partial):
            return self.call_value(
                target.func, [*target.args, *args], {**target.kwargs, **kwargs}, exact, node, st, frame
            )
        if target is functools.partial:
            if not args:
                return unknown_from(*everything, why="partial() without a function")
            return Known(_Partial(args[0], tuple(args[1:]), dict(kwargs)), origin_of(*everything))
        if target is getattr:
            return self.builtin_getattr(args, kwargs, everything, node, frame)
        if target in (globals, locals, vars):
            self.gap(node, frame, f"`{target.__name__}()` gives access to names the analyzer does not follow", st)
            return unknown_from(*everything, why=f"{target.__name__}()")
        if target in (setattr, delattr) and args and isinstance(args[0], Known) and isinstance(args[0].value, (types.ModuleType, type)):
            self.gap(node, frame, f"`{target.__name__}` changes a module or class: later calls through it are not followed", st)
            return Known(None)
        try:
            if target in _IGNORED:
                return Known(None)
        except TypeError:
            pass
        if isinstance(target, type) and issubclass(target, BaseException):
            # Making an exception object touches nothing: it is not an unknown call.
            self.plan.opaque_calls.append(OpaqueCall(_name(target), self.site(node, frame)))
            return unknown_from(*everything, why=f"{_name(target)}() makes an exception")
        if any(target is leaving for leaving in _EXITS):
            self.plan.opaque_calls.append(OpaqueCall(_name(target), self.site(node, frame)))
            if st.flow == NEXT:
                st.flow = RAISE
                self.exit_item(node, frame, st, st.when)
            return Known(None)
        if args and len(args) > 1 and is_handle(args[1]) and _hashable(target) and target in getattr(catalog, "HANDLE_WRITERS", {}):
            self.record_handle_writer(target, args, kwargs, st)
            return Known(None)
        done = self.loop_call(target, args, kwargs, everything, node, st, frame)
        if done is not _NOT_MODELLED:
            return done
        sink = catalog.function_sink(target)
        if sink is not None:
            return self.apply_sink(sink, catalog.CallView(tuple(args), kwargs), node, st, frame, fn=target)
        owner = getattr(target, "__self__", None)
        if owner is not None and not isinstance(owner, types.ModuleType) and isinstance(getattr(target, "__name__", None), str):
            # A bound method taken earlier, such as `get = os.environ.get`.
            if not isinstance(owner, type):
                return self.call_method(Known(owner, func.origin), target.__name__, args, kwargs, exact, node, st, frame)
        if target in catalog.HANDLE_READERS and args and is_handle(args[0]):
            content = self.content_of(args[0].value)  # type: ignore[union-attr,arg-type]
            if content is not _MISSING and isinstance(content, (str, bytes)) and plain(*args[1:], *kwargs.values()):
                stream = io.StringIO(content) if isinstance(content, str) else io.BytesIO(content)
                try:
                    result = target(stream, *(a.value for a in args[1:]), **{k: v.value for k, v in kwargs.items()})  # type: ignore[operator,union-attr]
                except Exception:  # noqa: BLE001
                    return Unknown(why="reader failed", origin=origin_of(*everything))
                return Known(_settle(result), origin_of(*everything) | {args[0].value.node})  # type: ignore[union-attr]
            return unknown_from(*everything, why="content not read yet")
        if catalog.is_pure_callable(target):
            given = (*args, *kwargs.values())
            if any(_carries_code(v) or _foreign_callable(v) for v in given):
                # `sorted(xs, key=open)`, `functools.reduce(f, xs)`: running it would call the function here.
                fresh = self.opaque(_name(target), node, frame, given, st=st)
                return _with_deps(unknown_from(*everything, why=f"{_name(target)}() with a function argument"), fresh)
            if exact and plain(*args, *kwargs.values()) and not _too_big_call(target, args):
                try:
                    result = target(*(a.value for a in args), **{k: v.value for k, v in kwargs.items()})  # type: ignore[operator,union-attr]
                except Exception:  # noqa: BLE001
                    return Unknown(why=f"{_name(target)}() failed", origin=origin_of(*everything))
                return Known(_settle(result), origin_of(*everything))
            return unknown_from(*everything, why=f"{_name(target)}()", of=target if isinstance(target, type) else None)
        if _is_user_function(target):
            return self.call_user(target, args, kwargs, exact, node, st, frame)
        fresh = self.opaque(_name(target), node, frame, everything[1:], st=st)
        return _with_deps(unknown_from(*everything, why=f"{_name(target)}() is not modelled"), fresh)

    def builtin_getattr(
        self, args: list[Value], kwargs: dict[str, Value], everything: tuple, node: ast.Call, frame: _Frame
    ) -> Value:
        """`getattr(obj, "name"[, default])` with a known object and a known name is the attribute itself."""
        if len(args) in (2, 3) and not kwargs:
            subject, name = args[0], args[1]
            if isinstance(subject, Known) and isinstance(name, Known) and isinstance(name.value, str):
                found = self.attribute(subject, name.value)
                if isinstance(found, Known):
                    return Known(found.value, found.origin | name.origin)
                if len(args) == 3 and found.why.endswith("is not loaded"):
                    return args[2]
        # An unknown name or object: whatever comes out may be called later, and that call is a gap.
        return unknown_from(*everything[1:], why="getattr with an unknown name or object")

    def local_function(self, node: ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda, st: _State, frame: _Frame) -> _Local:
        defaults = tuple(self.eval(d, st, frame) for d in node.args.defaults)
        kw_defaults = tuple(self.eval(d, st, frame) if d is not None else None for d in node.args.kw_defaults)
        return _Local(node, frame, st.env, defaults, kw_defaults)

    def call_local(
        self, fn: _Local, args: list[Value], kwargs: dict[str, Value], exact: bool, node: ast.Call, st: _State, frame: _Frame
    ) -> Value:
        if _is_generator(fn.node):
            self.gap(node, frame, "a generator function is called: its body runs when it is consumed, which is not followed", st)
            return unknown_from(*args, *kwargs.values(), why="generator")
        env = _bind(fn.node.args, fn.defaults, fn.kw_defaults, args, kwargs) if exact else None
        if env is None:
            if not exact:
                self.gap(node, frame, "a local function is called with arguments the analyzer cannot match to its parameters", st)
            return unknown_from(*args, *kwargs.values(), why="arguments do not fit")
        scope = dict(fn.env)
        scope.update(env)
        body = fn.node.body if not isinstance(fn.node, ast.Lambda) else [ast.Return(value=fn.node.body)]
        return self.enter(id(fn.node), body, scope, replace(fn.frame, depth=fn.frame.depth + 1), st, node, frame)

    def call_user(
        self, target: object, args: list[Value], kwargs: dict[str, Value], exact: bool,
        node: ast.Call, st: _State, frame: _Frame,
    ) -> Value:  # fmt: skip
        try:
            fn_node, fn_frame = _function_ast(target, depth=frame.depth + 1)
        except (OSError, TypeError, SyntaxError, ValueError):
            fresh = self.opaque(_name(target), node, frame, (*args, *kwargs.values()), st=st)
            self.gap(node, frame, f"`{_name(target)}` is the tool's own code but its source cannot be read", st)
            return _with_deps(unknown_from(*args, *kwargs.values(), why=f"{_name(target)}() has no readable source"), fresh)
        if _is_generator(fn_node):
            self.gap(node, frame, f"`{_name(target)}` is a generator function: its body runs when it is consumed, which is not followed", st)
            return unknown_from(*args, *kwargs.values(), why="generator")
        defaults = tuple(Known(d) for d in (getattr(target, "__defaults__", None) or ()))
        kw_map = getattr(target, "__kwdefaults__", None) or {}
        kw_defaults = tuple(Known(kw_map[a.arg]) if a.arg in kw_map else None for a in fn_node.args.kwonlyargs)
        env = _bind(fn_node.args, defaults, kw_defaults, args, kwargs) if exact else None
        if env is None:
            if not exact:
                self.gap(node, frame, f"`{_name(target)}` is called with arguments the analyzer cannot match to its parameters", st)
            return unknown_from(*args, *kwargs.values(), why="arguments do not fit")
        return self.enter(getattr(target, "__code__", target), fn_node.body, env, fn_frame, st, node, frame)

    def enter(self, key: object, body: list[ast.stmt], env: dict[str, Value], callee: _Frame, st: _State, node: ast.Call, frame: _Frame) -> Value:
        """Walk the body of a helper function as part of the caller's path."""
        if callee.depth > MAX_DEPTH or key in self._active:
            reason = "a recursive call" if key in self._active else f"calls nested more than {MAX_DEPTH} deep"
            self.gap(node, frame, f"{reason} is not followed", st)
            return unknown_from(*env.values(), why="call too deep")
        self._active.append(key)
        self.via.append(self.span(node, frame))
        if _CWD in st.env:
            env[_CWD] = st.env[_CWD]  # the helper runs in the folder the caller is in, and may change it
        try:
            inner = _State(env, guard=st.guard, control=st.control, last=st.last, repeated=st.repeated, when=st.when)
            inner = self.block(body, inner, callee)
        finally:
            self.via.pop()
            self._active.pop()
        st.last = inner.last
        st.control = inner.control
        if _CWD in inner.env:
            st.env[_CWD] = inner.env[_CWD]
        if inner.flow == RAISE:
            st.flow = RAISE
            st.exited = inner.exited
            st.deferred = inner.deferred
        if inner.exit_guard and inner.flow != RETURN:
            # The helper may have raised on some path: what follows is conditional.
            st.guard |= inner.exit_guard
            st.exit_guard |= inner.exit_guard
        return inner.returned if inner.returned is not None else Known(None)


    # ------------------------------------------------------------------ the loop's records (analyse)
    def span(self, node: ast.AST, frame: _Frame) -> records.Site:
        line = getattr(node, "lineno", 1)
        end_line = getattr(node, "end_lineno", None) or line
        col = getattr(node, "col_offset", 0)
        end_col = getattr(node, "end_col_offset", None)
        return records.Site(
            frame.file, frame.line_offset + line, col, frame.line_offset + end_line, col if end_col is None else end_col
        )

    def where(self, node: ast.AST, frame: _Frame, part: int = 0) -> records.Where:
        return records.Where(self.span(node, frame), tuple(self.via), tuple(self.loops), part)

    def _add(self, entry: object) -> records.Where:
        """Put an item in `S`. A second item with the same `where` is dropped when it is of the same kind (the walk
        evaluated the same expression twice) and takes the next free part otherwise (`if os.path.exists(p):` is both
        an access and a condition at the same node)."""
        kind = type(entry)
        where = entry.where  # type: ignore[attr-defined]
        existing = self._seen.get(where)
        if existing is not None:
            if existing is kind:
                return where
            while where in self._seen:
                where = replace(where, part=where.part + 1)
            entry = replace(entry, where=where)  # type: ignore[type-var]
        self._seen[where] = kind
        self._entries.append(entry)
        if isinstance(entry, _Planned):
            self._planned[where] = entry
        return where

    def reads_of(self, *values: Value) -> frozenset:
        """The accesses whose results the values depend on, as `Where`s; `RUN` for a value only the running tool has."""
        out: set = set()
        for value in values:
            ids = {o for o in value.origin if isinstance(o, int)}
            run = records.RUN in value.origin
            if isinstance(value, Unknown):
                ids |= value.deps
                run = run or not value.deps
            elif is_handle(value):
                ids.add(value.value.node)  # type: ignore[union-attr]
            out |= {self.node_where[i] for i in ids if i in self.node_where}
            if run:
                out.add(records.RUN)
        return frozenset(out)

    def _performed(self, reads: frozenset) -> frozenset:
        """The reads of an expression whose value is known: every one of them has been performed."""
        return frozenset(r for r in reads if r in self.known)

    def _describe(self, reads: frozenset) -> str:
        wheres = sorted(str(r) for r in reads if r != records.RUN)
        if records.RUN in reads:
            wheres.append("the run")
        return ", ".join(wheres) or "the run"

    def condition(
        self, node: ast.AST, value: Value, st: _State, frame: _Frame, *, outcome: object = _UNSET
    ) -> records.Where | None:
        """Put a `Cond` for a test in `S`. Its value is the truth of the test, or `outcome` when given (`match`)."""
        if st.flow != NEXT:
            return None
        truth = _truth(value) if outcome is _UNSET else outcome
        text = ast.unparse(node)
        reads = self.reads_of(value)
        if truth is None:
            test = records.Expr.wait(text, reads or {records.RUN})
        else:
            test = records.Expr.of(truth, text, self._performed(reads))
        return self._add(records.Cond(self.where(node, frame), test))

    def exit_item(self, node: ast.AST, frame: _Frame, st: _State | None, when: frozenset, part: int = 0) -> None:
        """Put an `Exit` in `S`, and mark the path as ended by one."""
        if st is not None:
            st.exited = True
            st.deferred = bool(self._deferred)
        self.place_exit(records.Exit(self.where(node, frame, part), frozenset(when)))

    def place_exit(self, entry: records.Exit) -> None:
        """An exit inside a `try` that has a `finally` waits until the items of the `finally` block are in `S`."""
        if self._deferred:
            self._deferred[-1].append(entry)
        else:
            self._add(entry)

    # ---- accesses
    def record(
        self, entry: ResourceNode, raw: Value, sink: catalog.Sink, call: catalog.CallView, node: ast.AST,
        st: _State, frame: _Frame, *, part: int, after: records.Where | None = None,
        role: str = "", script: records.Where | None = None, follow: bool = True,
    ) -> None:  # fmt: skip
        """Put the `Access` that goes with a plan node in `S`. `after` is the access that opened the handle it goes through.
        `follow` is the catalogue access's: `False` for an entry action.
        `role` is `"script"` for the read of the script a shell is given; `script` is that read's `where`, for the
        exec of the shell that runs the pinned copy."""
        where = self.where(node, frame, part)
        self.node_op[entry.id] = entry.op
        if st.flow != NEXT:
            return
        reads = self.reads_of(raw)
        if entry.obj is not None:
            resource = records.Expr.of(entry.obj, reads=self._performed(reads))
        else:
            resource = records.Expr.wait(f"<object of {sink.name}() computed from {self._describe(reads or {records.RUN})}>", reads or {records.RUN})
        when = st.when | frozenset({records.After(after)}) if after is not None else st.when
        context = self.context_of(entry, sink, call)
        if sink.name in catalog.POSITIONAL_SINKS and entry.op in records.READ_OPERATIONS:
            # A read through a file opened before the call gives what lies at the handle's position, which only the
            # running tool has. Reading the file by name would give something else, so the value is the run's
            # (the lead, Phase A2 review).
            context = records.Expr.wait("what the handle's current position gives", {records.RUN})
        if script is not None and entry.cls == "proc" and entry.op == "exec":
            context = self.pinned_context(context, script)
        planned = _Planned(where, f"{entry.cls}::{entry.op}", resource, when, context, follow=follow)
        if sink.result == "handle" and entry.op == "write":
            planned.writes = []
        self.node_where[entry.id] = self._add(planned)

    def pinned_context(self, base: records.Expr | None, script: records.Where) -> records.Expr:
        """The context of the exec of a shell that is given a script: the arguments, and that the shell runs the
        pinned copy. It waits on the read of the script: the question is asked once that read is performed."""
        planned = self._planned.get(script)
        named = planned is not None and planned.resource.has_value
        note = f"run from the pinned copy of {planned.resource.value if named else 'the script'}"  # type: ignore[union-attr]
        reads = (base.reads if base is not None else frozenset()) | {script}
        text = f"{base.text}, {note}" if base is not None else note
        if (base is None or base.has_value) and script in self.known and named:
            return records.Expr.of(f"{base.value}, {note}" if base is not None else note, text, reads)
        return records.Expr.wait(text, reads)

    def context_of(self, entry: ResourceNode, sink: catalog.Sink, call: catalog.CallView) -> records.Expr | None:
        if entry.op in ("write", "send") and sink.name in _DATA_ARGUMENT:
            index, keyword = _DATA_ARGUMENT[sink.name]
            data = call.arg(index, keyword)
            return self.data_expr(data) if data is not None else None
        if sink.name == "file.writelines":
            lines = call.arg(0, "lines")
            if lines is None:
                return None
            items = _finite(lines) if plain(lines) else None
            if items is not None and all(isinstance(i, (str, bytes)) for i in items):
                return self.data_expr(Known("".join(_text(i) for i in items), lines.origin))
            return self.data_expr(unknown_from(lines, why="writelines"))
        if entry.cls == "db" and entry.op in ("read", "write"):
            return self.statement_expr(sink, call)
        if entry.cls == "proc" and entry.op == "exec":
            position = 1 if sink.name.startswith(("os.exec", "os.posix_spawn")) else 0
            argv = call.arg(position, "args") or call.arg(0, "command") or call.arg(0)
            return self.argv_expr(argv) if argv is not None else None
        return None

    def statement_expr(self, sink: catalog.Sink, call: catalog.CallView) -> records.Expr | None:
        """The statement of a database access, for the question: the SQL with its parameters shown in place of `?`
        when they are known. Parameters that are not known yet make the question wait for them; the text still has the `?`."""
        statement = call.arg(0, "sql") or call.arg(0, "sql_script")
        if statement is None:
            return None
        if not plain(statement) or not isinstance(statement.value, str):  # type: ignore[union-attr]
            reads = self.reads_of(statement)
            return records.Expr.wait(f"<statement computed from {self._describe(reads or {records.RUN})}>", reads or {records.RUN})
        sql = statement.value  # type: ignore[union-attr]
        parameters = call.arg(1, "parameters") if sink.name.endswith(".execute") else None
        if parameters is not None:
            reads = self.reads_of(statement, parameters)
            if not plain(parameters):
                return records.Expr.wait(sql, reads or {records.RUN})
            shown = catalog.show_statement(sql, parameters.value)  # type: ignore[union-attr]
            if shown is not None:
                return records.Expr.of(shown, reads=self._performed(reads))
        return records.Expr.of(sql, reads=self._performed(self.reads_of(statement)))

    def data_expr(self, data: Value) -> records.Expr:
        """The data of a write as an expression: its text when known."""
        reads = self.reads_of(data)
        if plain(data) and isinstance(data.value, (str, bytes)):  # type: ignore[union-attr]
            return records.Expr.of(_text(data.value), reads=self._performed(reads))  # type: ignore[union-attr]
        if plain(data):
            return records.Expr.of(str(data.value), reads=self._performed(reads))  # type: ignore[union-attr]
        return records.Expr.wait(f"<data computed from {self._describe(reads or {records.RUN})}>", reads or {records.RUN})

    def argv_expr(self, argv: Value) -> records.Expr:
        """The program's argument list as text, such as `["push", "staging"]`."""
        reads = self.reads_of(argv)
        if plain(argv) and isinstance(argv.value, (str, bytes)):  # type: ignore[union-attr]
            return records.Expr.of(_text(argv.value), reads=self._performed(reads))  # type: ignore[union-attr]
        if plain(argv) and isinstance(argv.value, (list, tuple)):  # type: ignore[union-attr]
            return records.Expr.of(_argv_text(argv.value), reads=self._performed(reads))  # type: ignore[union-attr]
        parts = getattr(argv, "parts", None)
        if parts and all(isinstance(p, (Known, Unknown)) for p in parts):
            texts = [
                _argv_text([p.value])[1:-1] if plain(p) else f"<value of {self._describe(self.reads_of(p) or {records.RUN})}>"
                for p in parts
            ]
            return records.Expr.wait("[" + ", ".join(texts) + "]", reads or {records.RUN})
        return records.Expr.wait(f"<arguments computed from {self._describe(reads or {records.RUN})}>", reads or {records.RUN})

    def record_write(self, handle: Handle, name: str, data: Value, st: _State | None) -> None:
        """`handle.write(data)`: the data goes into the context of the access that opened the handle for writing."""
        target = self.write_node.get(handle.node)
        planned = self._planned.get(self.node_where.get(target)) if target is not None else None  # type: ignore[arg-type]
        if planned is None or planned.writes is None:
            return
        if name == "writelines":
            items = _finite(data) if plain(data) else None
            parts = [Known(item, data.origin) for item in items] if items is not None else [unknown_from(data, why="writelines")]
        else:
            parts = [data]
        unsure = records.EVERY in self.loops
        for part in parts:
            planned.writes.append((part, st.when if st is not None else frozenset(), unsure))

    def writer_text(self, target: object, args: list[Value], kwargs: dict[str, Value]) -> Value:
        """The text `json.dump(obj, handle)` writes, as a value: unknown when the object or the options are."""
        values = (args[0], *kwargs.values())
        if plain(*values):
            try:
                text = catalog.HANDLE_WRITERS[target]((args[0].value,), {k: v.value for k, v in kwargs.items()})  # type: ignore[union-attr]
                return Known(text, origin_of(*values))
            except Exception:  # noqa: BLE001 - the text cannot be made: the data is not known
                pass
        return unknown_from(*values, why="written data")

    def record_handle_writer(self, target: object, args: list[Value], kwargs: dict[str, Value], st: _State) -> None:
        """`json.dump(obj, handle)` writes the text of the object through the handle."""
        handle = args[1].value  # type: ignore[union-attr]
        self.record_write(handle, "write", self.writer_text(target, args, kwargs), st)  # type: ignore[arg-type]

    def writes_context(self, planned: _Planned) -> records.Expr | None:
        """The concatenation, as text, of everything written through the handle on this path."""
        if not planned.writes:
            return planned.context
        texts: list[str] = []
        reads: set = set()
        certain = True
        for value, when, unsure in planned.writes:
            part_reads = self.reads_of(value)
            reads |= part_reads
            requires = [r for r in when - planned.when if isinstance(r, records.Is)]
            cond_items = [self._cond_entry(r.cond) for r in requires]
            if unsure or any(c is None or not c.test.has_value for c in cond_items):
                certain = False
                for c in cond_items:
                    if c is not None:
                        reads |= c.test.reads
            if plain(value) and isinstance(value.value, (str, bytes)):  # type: ignore[union-attr]
                texts.append(_text(value.value))  # type: ignore[union-attr]
            elif plain(value):
                certain = False
                texts.append(str(value.value))  # type: ignore[union-attr]
            else:
                certain = False
                texts.append(f"<data computed from {self._describe(part_reads or {records.RUN})}>")
        text = "".join(texts)
        if certain:
            return records.Expr.of(text, reads=self._performed(frozenset(reads)))
        return records.Expr.wait(text, reads or {records.RUN})

    @staticmethod
    def earlier_only(context: records.Expr, where: records.Where, placed: set) -> records.Expr:
        """Data written through a handle is made after the open: what it reads from later accesses cannot be asked
        about at the open. It is known only when the tool is at the access, so those reads become `RUN`."""
        later = {r for r in context.reads if r != records.RUN and r not in placed}
        if not later:
            return context
        return records.Expr.wait(context.text, (context.reads - later) | {records.RUN})

    def _cond_entry(self, where: records.Where) -> records.Cond | None:
        for entry in self._entries:
            if isinstance(entry, records.Cond) and entry.where == where:
                return entry
        return None

    # ---- failures
    def fail(
        self, failure: BaseException, failed_at: records.Where | None, node: ast.AST, frame: _Frame, st: _State, *, part: int
    ) -> None:
        """An access of this call raised (it failed when the tool performed it): nothing after it on this path runs.

        If a `try` of the walk has a handler that takes the failure, or may take it, the call goes on there. If not,
        the call ends here, and the end is an `Exit` placed after the call's accesses (one part past the last).
        """
        st.flow = RAISE
        for ctx in reversed(self._tries):
            ctx.failure, ctx.failed_at = failure, failed_at
            ctx.verdicts = self.classify(failure, ctx)
            if any(verdict is not False for verdict in ctx.verdicts):
                return  # taken, or maybe taken, by a handler of this `try`
        self.exit_item(node, frame, st, st.when, part=part)

    def classify(self, failure: BaseException, ctx: _TryCtx) -> list[bool | None]:
        """For each handler of the `try`, whether it takes the failure: first match wins; `None` if a class is not known."""
        verdicts: list[bool | None] = []
        unsure = settled = False
        for handler in ctx.node.handlers:
            if settled:
                verdicts.append(False)
                continue
            match = self.handler_takes(handler, failure, ctx)
            if match is True:
                verdicts.append(None if unsure else True)
                settled = True
            elif match is None:
                verdicts.append(None)
                unsure = True
            else:
                verdicts.append(False)
        return verdicts

    def handler_takes(self, handler: ast.ExceptHandler, failure: BaseException, ctx: _TryCtx) -> bool | None:
        if handler.type is None:
            return True
        if not isinstance(handler.type, (ast.Name, ast.Attribute, ast.Tuple)):
            return None
        kinds = self.eval(handler.type, ctx.st.fork(), ctx.frame)
        if not isinstance(kinds, Known):
            return None
        found = kinds.value if isinstance(kinds.value, tuple) else (kinds.value,)
        if not all(isinstance(k, type) and issubclass(k, BaseException) for k in found):
            return None
        return isinstance(failure, found)

    # ---- unknown calls
    def unknown_call(
        self, name: str, node: ast.AST, frame: _Frame, values: tuple[Value, ...], st: _State | None
    ) -> frozenset[int]:
        """The `unknown::call` access for a call into code we do not model; the id its result depends on."""
        if st is not None and st.flow != NEXT:
            return frozenset()
        where = self.where(node, frame)
        if where in self._fresh:
            return frozenset({self._fresh[where]})
        reads = self.reads_of(*values)
        text = "(" + ", ".join(_show(v) for v in values) + ")"
        if all(plain(v) for v in values):
            context = records.Expr.of(text, reads=self._performed(reads))
        else:
            context = records.Expr.wait(text, reads or {records.RUN})
        planned = _Planned(where, "unknown::call", records.Expr.of(name), st.when if st is not None else frozenset(), context)
        fresh = self._next_fresh
        self._next_fresh += 1
        placed = self._add(planned)
        if placed != where:
            return frozenset()
        self._fresh[where] = fresh
        self.node_where[fresh] = placed
        return frozenset({fresh})

    # ---- the result
    def analysis(self) -> records.Analysis:
        """`S`: the items in program order, without the conditions that nothing needs."""
        required = {
            req.cond
            for entry in self._entries
            if isinstance(entry, (_Planned, records.Access, records.Exit))
            for req in entry.when
            if isinstance(req, records.Is)
        }
        items: list = []
        placed: set = set()
        for entry in self._entries:
            if isinstance(entry, _Planned):
                context = self.writes_context(entry)
                if context is not None:
                    context = self.earlier_only(context, entry.where, placed)
                items.append(records.Access(entry.where, entry.action, entry.resource, context, entry.when, follow=entry.follow))
                placed.add(entry.where)
            elif isinstance(entry, records.Cond):
                if not entry.test.has_value or entry.where in required:
                    items.append(entry)
            else:
                items.append(entry)
        return records.Analysis(tuple(items), tuple(self.plan.notes))

    # ------------------------------------------------------------------ plan building
    def apply_sink(
        self, sink: catalog.Sink, call: catalog.CallView, node: ast.AST, st: _State, frame: _Frame, *,
        fn: object = None, through: Value | None = None,
    ) -> Value:  # fmt: skip
        """Put a call of the catalogue in the plan, and in `S` when the walk is the loop's.

        `fn` is the callable that was called (with it, a pinned snapshot gives the call's own value through the
        sink's `replay`). `through` is the receiver, a `Handle` the walk made, when the call goes through one: the
        access then names what the handle reaches, and comes `after` the access that opened it.
        """
        made: list[ResourceNode] = []
        raws: list[Value] = []
        script_entry: ResourceNode | None = None
        for access in sink.accesses(call):
            raw = access.obj
            after: records.Where | None = None
            if through is not None:
                raw, after = self.reached_by(through, raw, st)
            raw = self.rooted(access.cls, raw, st)
            obj: str | None = None
            deps: frozenset[int] = frozenset()
            note = ""
            if isinstance(raw, Known) and not isinstance(raw.value, Handle):
                try:
                    obj = normalize_object(access.cls, raw.value, follow=access.follow)
                except (ValueError, TypeError) as exc:
                    note = f"cannot name the object: {exc}"
            else:
                deps = deps_of(raw)
                note = raw.why if isinstance(raw, Unknown) else "the object is an open handle"
            if access.cls == "file" and (access.op, obj) in INTERNAL_DEVICES:
                continue  # the same rule as the monitor: these devices are not outside resources
            if access.cls == "db" and obj == ":memory:":
                continue  # an in-memory database is not an outside resource
            entry = ResourceNode(
                id=len(self.plan.nodes) + 1,
                cls=access.cls,
                op=access.op,
                obj=obj,
                site=self.site(node, frame),
                obj_deps=deps,
                guard=st.guard,
                preds=st.last,
                repeated=st.repeated,
                code=access.cls in CODE_CLASSES,  # a program call's `PATH` read is not itself code
                arg=self.argument_named(access.cls, obj, raw, access.follow),
                named_by=raw.origin | deps,
                chosen_by=st.control,
                note=note,
            )
            self.plan.nodes.append(entry)
            made.append(entry)
            raws.append(raw)
            st.last = frozenset({entry.id})
            if access.role == "script":
                script_entry = entry
            script_where = self.node_where.get(script_entry.id) if script_entry is not None else None
            self.record(entry, raw, sink, call, node, st, frame, part=len(made) - 1, after=after,
                        role=access.role, script=script_where, follow=access.follow)  # fmt: skip
        if sink.name in catalog.SHELL_CALLS:
            self.walk_shell(sink, call, made, script_entry, st)
        ids = frozenset(n.id for n in made)
        origin = origin_of(*call.args, *call.kwargs.values(), *([call.receiver] if call.receiver else []))
        for entry in made:
            result = self.known.get(self.node_where.get(entry.id))  # type: ignore[arg-type]
            if result is not None and result.failed:
                self.fail(result.failure, self.node_where.get(entry.id), node, frame, st, part=len(made))  # type: ignore[arg-type]
                return Unknown(why=f"{sink.name}() failed", origin=origin)
        self.remember(sink, through, made, raws, st)
        if sink is catalog.LOOP_FUNCTIONS.get(os.chdir) and made:
            # `os.chdir(x)`: the folder is now `x`, resolved against the one before (`rooted` did that); not known if `x` is not.
            st.env[_CWD] = Known(made[0].obj, raws[0].origin) if made[0].obj is not None else unknown_from(raws[0], why="the new folder is not known")
        if sink.result == "none":
            return Known(None)
        if not made:
            return Unknown(why=f"{sink.name}() touched nothing we track", origin=origin)
        first = made[0]
        if sink.result == "handle":
            mode = call.arg(1, "mode")
            text = mode.value if isinstance(mode, Known) and isinstance(mode.value, str) else ""
            text = self.handle_mode(sink, call, text)
            for entry in made:
                if entry.op == "write":
                    self.write_node[first.id] = entry.id
                    break
            self.remember_handle(first, raws[0], through)
            return Known(Handle(first.id, first.cls, first.obj, text), origin)
        performed = self.performed_result(sink, call, made, origin, fn=fn, node=node, st=st, frame=frame)
        if performed is not None:
            return performed
        return Unknown(ids, f"result of {sink.name}()", origin)

    # ---- a shell script, or a `sh -c` text, run by the call (loop.md §10)
    def walk_shell(
        self, sink: catalog.Sink, call: catalog.CallView, made: list[ResourceNode], script: ResourceNode | None,
        st: _State,
    ) -> None:  # fmt: skip
        """When the program is a POSIX shell and what it runs is known, put the records of that script in `S`, right
        after the call's own records. A script is known once its read is performed (the engine reads it ahead); a
        `sh -c` text is known when the call's argument is. Their `where` names the script, not a place in the tool."""
        exec_entry = next((m for m in made if m.cls == "proc" and m.op == "exec"), None)
        if exec_entry is None or exec_entry.obj is None or os.path.basename(exec_entry.obj) not in catalog.POSIX_SHELLS:
            return
        exec_where = self.node_where.get(exec_entry.id)
        if exec_where is None or exec_where.template:
            return
        work = catalog.shell_work(sink, call)
        if work is None:
            return
        kind, value = work
        if kind == "script":
            found = self.known.get(self.node_where.get(script.id)) if script is not None and script.id in self.node_where else None
            if found is None or found.failed or not isinstance(found.value, (bytes, bytearray)) or script is None or script.obj is None:
                return
            text, name = bytes(found.value).decode("utf-8", "replace"), script.obj
        else:
            if not isinstance(value, Known) or not isinstance(value.value, (str, bytes)):
                return
            text, name = (value.value if isinstance(value.value, str) else value.value.decode("utf-8", "replace")), "<sh -c>"
        _, _, cwd_index, env_index = catalog.SHELL_CALLS[sink.name]
        environment = self.program_environment(call.arg(env_index, "env"))
        folder = self.program_folder(call.arg(cwd_index, "cwd"), st)
        if environment is None or folder is None:
            return
        for item in scripts.analyse_shell(
            text, script=name, interpreter=exec_entry.obj, env=environment, cwd=folder, after=exec_where
        ):  # fmt: skip
            self._add(self._relocated(item))

    @staticmethod
    def program_environment(given: Value | None) -> dict[str, str] | None:
        """What the program starts with that the analysis may use: the values of `syscalls.BASE_ENV` in the tool's
        environment, or in the `env` mapping the call passes. `None` when that mapping is not known."""
        if given is None or (isinstance(given, Known) and given.value is None):
            source: Mapping = os.environ
        elif isinstance(given, Known) and isinstance(given.value, Mapping):
            source = given.value
        else:
            return None
        try:
            return {name: os.fsdecode(source[name]) for name in BASE_ENV if name in source}
        except (TypeError, ValueError):
            return None

    def program_folder(self, given: Value | None, st: _State) -> str | None:
        """The folder the program starts in: the call's `cwd`, resolved against the tracked folder, or the tracked folder."""
        tracked = self.cwd(st)
        base = tracked.value if isinstance(tracked, Known) and isinstance(tracked.value, str) else None
        if given is None or (isinstance(given, Known) and given.value is None):
            return base
        if isinstance(given, Known) and isinstance(given.value, (str, bytes, os.PathLike)):
            text = os.fsdecode(os.fspath(given.value))
            return text if os.path.isabs(text) else (os.path.join(base, text) if base is not None else None)
        return None

    def _relocated(self, item: records.Access | records.Cond) -> records.Access | records.Cond:
        """A record of a script, given the call sites and loop passes of the call that runs it, so that two passes of a
        loop do not make two items with one `where`. Every reference to another record of the script follows."""
        if not self.via and not self.loops:
            return item
        script = item.where.site.file

        def place(w: object) -> object:
            if isinstance(w, records.Where) and w.site.file == script:
                return replace(w, via=tuple(self.via), item=tuple(self.loops))
            return w

        def expr(e: records.Expr | None) -> records.Expr | None:
            return None if e is None else replace(e, reads=frozenset(place(r) for r in e.reads))

        if isinstance(item, records.Cond):
            return replace(item, where=place(item.where), test=expr(item.test))  # type: ignore[arg-type]
        when = frozenset(replace(r, cond=place(r.cond)) if isinstance(r, records.Is) else r for r in item.when)
        return replace(item, where=place(item.where), resource=expr(item.resource), context=expr(item.context), when=when)  # type: ignore[arg-type]

    # ---- handles, sockets, the current folder (the loop's analysis)
    def handle_call(
        self, receiver: Value, handle: Handle, name: str, args: list[Value], kwargs: dict[str, Value],
        node: ast.AST, st: _State, frame: _Frame,
    ) -> Value:  # fmt: skip
        """A method call on a handle the walk made. In the loop's analysis a connection, a cursor and a socket have
        their own entries (statements, `connect`, `send`, `recv`); everything else stays part of the handle."""
        if handle.cls in _HANDLE_TYPES:
            sink = catalog.method_sink_for_type(_HANDLE_TYPES[handle.cls], name)
            if sink is not None:
                return self.apply_sink(sink, catalog.CallView(tuple(args), kwargs, receiver), node, st, frame, through=receiver)
            if name in catalog.LOOP_HANDLE_QUIET:
                return Known(None)
        return self.handle_method(receiver, handle, name, args, st)

    def reached_by(self, through: Value, raw: Value, st: _State) -> tuple[Value, records.Where | None]:
        """What an access through a handle names, and the access it comes after.

        A statement names the database the connection was opened on. `send` and `recv` name the endpoint of the last
        `connect` on this path (not known: an unknown that reads what the endpoint reads). `connect`, `bind` and
        `sendto` name their own address. Each comes after the access that opened the handle, a `send` or `recv`
        after the `connect`.
        """
        handle: Handle = through.value  # type: ignore[assignment]
        opened = self.opened.get(handle.node)
        if raw is not through:
            return raw, opened
        if handle.cls == "db":
            return self.reached.get(handle.node, Unknown(why="the database is not known")), opened
        endpoint, connect = self.endpoint_of(handle.node, st)
        return endpoint, connect if connect is not None else opened

    def endpoint_of(self, node: int, st: _State) -> tuple[Value, records.Where | None]:
        """The endpoint a socket handle is connected to on this path, and the `connect` that set it."""
        entries = self.connects.get(node, [])
        if not entries:
            return Unknown(why="the socket is not connected"), None
        usable = [entry for entry in entries if entry[1] <= st.when]
        if usable:
            where, _, endpoint = usable[-1]
            return endpoint, where
        # The connects are on branches this path is not known to be on: the endpoint is the same only if they all agree.
        endpoints = [entry[2] for entry in entries]
        if all(isinstance(e, Known) for e in endpoints) and len({e.value for e in endpoints}) == 1:  # type: ignore[union-attr]
            return endpoints[-1], None
        return unknown_from(*endpoints, why="the endpoint differs between branches"), None

    def remember(self, sink: catalog.Sink, through: Value | None, made: list[ResourceNode], raws: list[Value], st: _State) -> None:
        """After a call went through without failing: a `connect` on a socket handle is the endpoint of what follows."""
        if through is None or not is_handle(through) or through.value.cls != "socket":  # type: ignore[union-attr]
            return
        for entry, raw in zip(made, raws):
            if entry.cls == "net" and entry.op == "connect" and entry.id in self.node_where:
                endpoint = Known(entry.obj, raw.origin) if entry.obj is not None else raw
                self.connects.setdefault(through.value.node, []).append((self.node_where[entry.id], st.when, endpoint))  # type: ignore[union-attr]

    def remember_handle(self, first: ResourceNode, raw: Value, through: Value | None) -> None:
        """A new handle: the access it came from (what goes through it comes after that), and, for a database, which one."""
        named = Known(first.obj, raw.origin) if first.obj is not None else raw
        if first.cls == "socket" or (first.cls == "db" and first.op == "open"):
            self.opened[first.id] = self.node_where.get(first.id)
            if first.cls == "db":
                self.reached[first.id] = named
        elif first.cls == "db":  # a statement: after the connection's open, on the same database
            parent = through.value.node if through is not None and is_handle(through) else None  # type: ignore[union-attr]
            self.opened[first.id] = self.opened.get(parent) if parent is not None else None
            self.reached[first.id] = named

    def cwd(self, st: _State) -> Value:
        """The current folder at this point of the walk."""
        return st.env.get(_CWD) or Unknown(why="the current folder is not known")

    def rooted(self, cls: str, raw: Value, st: _State) -> Value:
        """A relative path given to a sink is joined to the current folder at this line, before it is named.

        If the folder is not known the result is an unknown that reads what the folder reads. The tool's own
        arguments are not rewritten: only the name in the record is made absolute (decision 35).
        """
        if not isinstance(raw, Known) or isinstance(raw.value, Handle):
            return raw
        value = raw.value
        prefix = ""
        if cls == "net":
            if not (isinstance(value, str) and value.startswith("unix:")):
                return raw
            prefix, value = "unix:", value[len("unix:"):]
        elif cls not in ("file", "db", "proc"):
            return raw
        if not isinstance(value, (str, bytes, os.PathLike)):
            return raw
        text = os.fsdecode(os.fspath(value))
        if not text or os.path.isabs(text) or (cls == "db" and text == ":memory:") or (cls == "proc" and os.sep not in text):
            return raw
        folder = self.cwd(st)
        if isinstance(folder, Known) and isinstance(folder.value, str):
            return Known(prefix + os.path.join(folder.value, text), origin_of(raw, folder))
        return unknown_from(raw, folder, why="the current folder is not known")

    def loop_call(
        self, target: object, args: list[Value], kwargs: dict[str, Value], everything: tuple, node: ast.Call,
        st: _State, frame: _Frame,
    ) -> object:  # fmt: skip
        """Calls only the loop's analysis treats on their own; `_NOT_MODELLED` for any other."""
        if not _hashable(target):
            return _NOT_MODELLED
        if target in catalog.RUN_VALUED:
            # No resource, but the value exists only when the tool runs: the clock, a random number, the process id.
            return Unknown(deps_of(*everything), f"{_name(target)}() is known only when the tool runs", origin_of(*everything) | {records.RUN})
        if target is os.getcwd and not args and not kwargs:
            return self.cwd(st)
        if target in (os.path.abspath, os.path.realpath) and len(args) == 1 and not kwargs:
            return self.absolute(target, args[0], st)
        if target in catalog.HANDLE_WRITERS and len(args) > 1 and isinstance(args[1], Known) and handles.is_resource_object(args[1].value):
            data = self.writer_text(target, args, kwargs)
            done = self.opened_call(args[1], args[1].value, "write", [data], {}, node, st, frame)
            return _NOT_MODELLED if done is _NOT_MODELLED else Known(None)
        return _NOT_MODELLED

    def absolute(self, target: object, path: Value, st: _State) -> Value:
        """`os.path.abspath(p)` against the folder the walk is in; `os.path.realpath(p)` as the analysis names paths."""
        folder = self.cwd(st)
        if plain(path) and isinstance(path.value, (str, bytes, os.PathLike)):  # type: ignore[union-attr]
            text = os.fspath(path.value)  # type: ignore[union-attr]
            absolute = os.path.isabs(text)
            if absolute or (isinstance(folder, Known) and isinstance(folder.value, str)):
                base = "" if absolute else folder.value  # type: ignore[union-attr]
                joined = os.path.join(os.fsencode(base) if isinstance(text, bytes) else base, text)
                made = os.path.normpath(joined) if target is os.path.abspath else os.path.realpath(joined)
                return Known(made, origin_of(path) if absolute else origin_of(path, folder))
        return unknown_from(path, folder, why=f"{_name(target)}()")

    def name_of(self, obj: object) -> tuple[str, str] | None:
        found = self._named.get(id(obj), _MISSING)
        if found is _MISSING:
            found = self._named[id(obj)] = handles.name_of(obj)
        return found  # type: ignore[return-value]

    def opened_call(
        self, receiver: Value, obj: object, name: str, args: list[Value], kwargs: dict[str, Value],
        node: ast.AST, st: _State, frame: _Frame,
    ) -> object:  # fmt: skip
        """A method call on a file, socket or connection that was opened before the call (an argument, a global, a
        closure variable, an attribute of an object). `handles.name_of` names it without touching it, and each operation
        through it is a record of its own, with no `after` (docs/loop.md §8). `_NOT_MODELLED` when it cannot be named
        or the method is not one the catalogue knows: the call is then handled as any other call."""
        if name in ("write", "writelines", "flush") and any(obj is out for out in (sys.stdout, sys.stderr, sys.__stdout__, sys.__stderr__)):
            return Known(None)  # the tool's own output, like `print`
        if name in (catalog.HANDLE_SELF - {"execute", "executemany", "executescript"}):
            return receiver
        named = self.name_of(obj)
        if named is None:
            if handles.is_private_database(obj):
                # An in-memory database is not an outside resource: what goes through it makes no record.
                return Known(None) if name in catalog.OPENED_QUIET else Unknown(why=f".{name}() on a private database", origin=receiver.origin | {records.RUN})
            return _NOT_MODELLED
        cls, text = named
        if name in catalog.OPENED_VALUED:
            return Unknown(why=f".{name}() is known only when the tool runs", origin=receiver.origin | {records.RUN})
        sink = catalog.OPENED_FILE_METHODS.get(name) if cls == "file" else catalog.method_sink(obj, name)
        if sink is None:
            return Known(None) if name in catalog.OPENED_QUIET else _NOT_MODELLED
        return self.apply_sink(sink, catalog.CallView(tuple(args), kwargs, Known(text, receiver.origin)), node, st, frame)

    def handle_mode(self, sink: catalog.Sink, call: catalog.CallView, text: str) -> str:
        """The mode of the file a call opens: `Path.open` takes it as its first argument, `open` as its second."""
        if sink.name == "Path.open":
            mode = call.arg(0, "mode")
            return mode.value if isinstance(mode, Known) and isinstance(mode.value, str) else ""
        return text

    def performed_result(
        self, sink: catalog.Sink, call: catalog.CallView, made: list[ResourceNode], origin: frozenset, *,
        fn: object = None, node: ast.AST | None = None, st: _State | None = None, frame: _Frame | None = None,
    ) -> Value | None:  # fmt: skip
        """What a call returns once its accesses are performed and did not fail; `None` while they are not.

        When the sink has a `replay` and every argument of the call is known, the value is the one the sink
        gives for the pinned snapshot (`os.path.exists` a bool, `os.listdir` a list, `Path.read_text` the text); if
        `replay` raises, the call raises there, as a failed access does.
        """
        results = [self.known.get(self.node_where.get(entry.id)) for entry in made]  # type: ignore[arg-type]
        if any(result is None for result in results):
            return None
        marked = origin | frozenset(entry.id for entry in made)
        first = made[0]
        value = results[-1].value  # type: ignore[union-attr]
        if sink.name in catalog.POSITIONAL_SINKS:
            # What a read through an open file gives depends on the file's position: only the tool has it.
            return Unknown(frozenset(entry.id for entry in made), f"result of {sink.name}()", origin | {records.RUN})
        if value is records.MISSING:
            return Unknown(why=f"result of {sink.name}() has no snapshot", origin=origin | {records.RUN})
        given = (*call.args, *call.kwargs.values(), *([call.receiver] if call.receiver is not None else []))
        if sink.replay is not None and fn is not None and sink.result != "handle" and plain(*given):
            live = records.LiveCall(fn, tuple(a.value for a in call.args), {k: v.value for k, v in call.kwargs.items()})  # type: ignore[union-attr]
            try:
                return Known(sink.replay(value, live), marked)
            except Exception as exc:  # noqa: BLE001 - what the real call would raise
                if node is None or frame is None or st is None:
                    return Unknown(why=f"{sink.name}() raised", origin=marked)
                self.fail(exc, self.node_where.get(first.id), node, frame, st, part=len(made))
                return Unknown(why=f"{sink.name}() raised", origin=marked)
        if sink.result == "content" and len(made) == 1 and first.obj is not None and sink.finish is not None:
            return sink.finish(call, value, marked)
        return Known(value, marked)

    def argument_named(self, cls: str, obj: str | None, raw: Value, follow: bool = True) -> str | None:
        """Name of the tool argument whose value is exactly this object, if any."""
        if obj is None:
            return None
        for item in sorted(o for o in raw.origin if isinstance(o, str) and o.startswith("arg:")):
            name = item[4:]
            try:
                if normalize_object(cls, self.arg_values.get(name), follow=follow) == obj:
                    return name
            except (ValueError, TypeError):
                continue
        return None

    def opaque(
        self, name: str, node: ast.AST, frame: _Frame, values: Iterable[Value] = (), st: _State | None = None,
        receiver: bool = False,
    ) -> frozenset[int]:  # fmt: skip
        """Record a call into code we do not model. It is a gap if a function that touches resources is handed to it.

        In the loop's analysis it is also an `unknown::call` access. The ids it returns go into the
        dependencies of the call's result, so that whatever uses the result waits for the access.
        """
        self.plan.opaque_calls.append(OpaqueCall(name, self.site(node, frame)))
        values = tuple(values)
        if any(_carries_code(v) for v in values):
            self.gap(node, frame, f"`{name}` is not modelled and is given a function that touches resources, which it may call", st)
        return self.unknown_call(name, node, frame, values[1:] if receiver else values, st)

    def gap(self, node: ast.AST, frame: _Frame, reason: str, st: _State | None = None) -> None:
        """Record code that was not followed and may touch resources: the plan is then neither `pure` nor `settled`."""
        found = Gap(self.site(node, frame), reason)
        if found not in self.plan.gaps:
            self.plan.gaps.append(found)
        if st is None or st.flow == NEXT:
            line = getattr(node, "lineno", 1)
            last = getattr(node, "end_lineno", None) or line
            span = f"{os.path.basename(frame.file)}:{frame.line_offset + line}-{frame.line_offset + last}"
            self._add(
                _Planned(self.where(node, frame), "unknown::code", records.Expr.of(span), st.when if st else frozenset(),
                         records.Expr.of(reason))
            )  # fmt: skip

    def note(self, node: ast.AST, frame: _Frame, text: str) -> None:
        message = f"{self.site(node, frame)}: {text}"
        if message not in self.plan.notes:
            self.plan.notes.append(message)

    def site(self, node: ast.AST, frame: _Frame) -> Site:
        line = getattr(node, "lineno", 1)
        text = frame.lines[line - 1].strip() if 0 < line <= len(frame.lines) else ""
        return Site(frame.file, frame.line_offset + line, getattr(node, "col_offset", 0), text)


# ---------------------------------------------------------------------------- helpers
_MISSING = object()
_EXITS = [
    target for target in (sys.exit, os._exit, getattr(builtins, "exit", None), getattr(builtins, "quit", None)) if target is not None
]  # fmt: skip
_AST_CACHE: dict[object, tuple[ast.AST, str, int, list[str]]] = {}


def _function_ast(fn: object, *, depth: int) -> tuple[ast.FunctionDef | ast.AsyncFunctionDef, _Frame]:
    """Parse the source of a Python function and describe where it lives."""
    code = getattr(fn, "__code__", None)
    if code is None:
        raise TypeError("not a Python function")
    cached = _AST_CACHE.get(code)
    if cached is None:
        lines, start = inspect.getsourcelines(fn)  # type: ignore[arg-type]
        source = textwrap.dedent("".join(lines))
        tree = ast.parse(source)
        node = next(
            (n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))), None
        )
        if node is None:
            raise ValueError("source does not start with a function definition")
        file = inspect.getsourcefile(fn) or "<unknown>"  # type: ignore[arg-type]
        cached = (node, file, start - 1, source.splitlines())
        _AST_CACHE[code] = cached
    node, file, offset, lines = cached  # type: ignore[assignment]
    closure: dict[str, object] = {}
    cells = getattr(fn, "__closure__", None) or ()
    for cell_name, cell in zip(code.co_freevars, cells):
        try:
            closure[cell_name] = cell.cell_contents
        except ValueError:
            pass
    frame = _Frame(getattr(fn, "__globals__", {}), closure, file, offset, lines, depth)
    return node, frame  # type: ignore[return-value]


def _bound_method(obj: object, name: str) -> object:
    """The method `obj.name` as the tool would call it, or `None`. Only for objects whose type the catalogue knows."""
    try:
        found = getattr(obj, name)
    except Exception:  # noqa: BLE001
        return None
    return found if callable(found) else None


_USER_CLASSES: dict[type, bool] = {}


def _is_user_class(cls: type) -> bool:
    """True when the class, or one it derives from, is defined in the tool's own code (not in a library)."""
    found = _USER_CLASSES.get(cls)
    if found is None:
        found = False
        for klass in cls.__mro__[:-1]:  # the last one is `object`
            file = getattr(sys.modules.get(klass.__module__), "__file__", None)
            if not file:
                continue
            real = os.path.realpath(file)
            if not any(real == root or real.startswith(root + os.sep) for root in _library_roots()):
                found = True
                break
        _USER_CLASSES[cls] = found
    return found


def _instance_attribute(obj: object, name: str) -> object:
    """An attribute of an instance of the tool's own class, found without running any code: in the instance's own
    `__dict__`, or as a plain class attribute. A function of the class gives a bound method. A property, a slot or
    any other descriptor would run code, so it is not looked at (`_MISSING`)."""
    if not _is_user_class(type(obj)):
        return _MISSING
    try:
        values = object.__getattribute__(obj, "__dict__")
    except AttributeError:
        values = {}
    if name in values:
        return values[name]
    try:
        static = inspect.getattr_static(obj, name)
    except AttributeError:
        return _MISSING
    if isinstance(static, types.FunctionType):
        return types.MethodType(static, obj)
    if hasattr(type(static), "__get__"):
        return _MISSING
    return static


def _is_user_function(target: object) -> bool:
    """True for a plain Python function whose source we may walk (not a library's)."""
    if not isinstance(target, types.FunctionType):
        return False
    file = target.__code__.co_filename
    if not file or file.startswith("<"):
        return False
    real = os.path.realpath(file)
    return not any(real == root or real.startswith(root + os.sep) for root in _library_roots())


_ROOTS: tuple[str, ...] | None = None


def _library_roots() -> tuple[str, ...]:
    global _ROOTS
    if _ROOTS is None:
        import site
        import sysconfig

        roots = {sys.prefix, sys.base_prefix, sys.exec_prefix}
        roots.update(p for k, p in sysconfig.get_paths().items() if k in ("stdlib", "platstdlib", "purelib", "platlib"))
        try:
            roots.update(site.getsitepackages())
            roots.add(site.getusersitepackages())
        except Exception:  # noqa: BLE001 - not available in every interpreter
            pass
        _ROOTS = tuple(sorted(os.path.realpath(r) for r in roots if r))
    return _ROOTS


def _bind(
    spec: ast.arguments, defaults: tuple, kw_defaults: tuple, args: list[Value], kwargs: dict[str, Value]
) -> dict[str, Value] | None:
    """Bind abstract call arguments to a function's parameters. `None` if they do not fit."""
    positional = [a.arg for a in (*spec.posonlyargs, *spec.args)]
    env: dict[str, Value] = {}
    if len(args) > len(positional) and spec.vararg is None:
        return None
    for name, value in zip(positional, args):
        env[name] = value
    extra = args[len(positional):]
    if spec.vararg is not None:
        env[spec.vararg.arg] = (
            Known(tuple(v.value for v in extra), origin_of(*extra)) if plain(*extra) else unknown_from(*extra)  # type: ignore[union-attr]
        )
    remaining = dict(kwargs)
    first_default = len(positional) - len(defaults)
    for index, name in enumerate(positional):
        if name in env:
            if name in remaining:
                return None
            continue
        if name in remaining:
            env[name] = remaining.pop(name)
        elif index >= first_default:
            env[name] = defaults[index - first_default]
        else:
            return None
    for arg, default in zip(spec.kwonlyargs, kw_defaults):
        if arg.arg in remaining:
            env[arg.arg] = remaining.pop(arg.arg)
        elif default is not None:
            env[arg.arg] = default
        else:
            return None
    if spec.kwarg is not None:
        values = list(remaining.values())
        env[spec.kwarg.arg] = (
            Known({k: v.value for k, v in remaining.items()}, origin_of(*values)) if plain(*values) else unknown_from(*values)  # type: ignore[union-attr]
        )
    elif remaining:
        return None
    return env


def _requires(cond: records.Where | None, value: bool | int) -> frozenset:
    """The requirement `cond = value`, as a set of one (empty when there is no condition record)."""
    return frozenset() if cond is None else frozenset({records.Is(cond, value)})


def _with_deps(value: Unknown, extra: frozenset) -> Unknown:
    return replace(value, deps=value.deps | extra) if extra else value


def _hashable(target: object) -> bool:
    try:
        hash(target)
    except TypeError:
        return False
    return True


def _text(data: object) -> str:
    return data if isinstance(data, str) else bytes(data).decode("utf-8", "replace")  # type: ignore[arg-type]


def _argv_text(items: object) -> str:
    """A command as the loop shows it: `["push", "staging"]`."""
    return json.dumps([os.fsdecode(i) if isinstance(i, (str, bytes)) else str(i) for i in items], ensure_ascii=False)  # type: ignore[attr-defined]


def _show(value: Value) -> str:
    """A short text for one argument of an unknown call."""
    if plain(value):
        shown = value.value  # type: ignore[union-attr]
        text = _text(shown) if isinstance(shown, (str, bytes)) else repr(shown) if _is_data(shown) else f"<{type(shown).__name__}>"
        return text if len(text) <= 60 else text[:57] + "..."
    if is_handle(value):
        return f"<open {value.value.obj}>"  # type: ignore[union-attr]
    return "<unknown>"


def _is_data(value: object, depth: int = 0) -> bool:
    """True for numbers, text and plain containers of them: their `repr` is stable and says something."""
    if isinstance(value, (str, bytes, int, float, complex, bool, type(None))):
        return True
    if depth < 3 and isinstance(value, (list, tuple, set, frozenset)):
        return all(_is_data(v, depth + 1) for v in value)
    if depth < 3 and isinstance(value, dict):
        return all(_is_data(k, depth + 1) and _is_data(v, depth + 1) for k, v in value.items())
    return False


def _pattern_names(pattern: ast.pattern) -> set[str]:
    """The names a `match` pattern binds."""
    names: set[str] = set()
    for part in ast.walk(pattern):
        if isinstance(part, (ast.MatchAs, ast.MatchStar)) and part.name:
            names.add(part.name)
        elif isinstance(part, ast.MatchMapping) and part.rest:
            names.add(part.rest)
    return names


def _is_path(kind: type) -> bool:
    return isinstance(kind, type) and issubclass(kind, pathlib.PurePath)


def _path_valued(value: Value) -> bool:
    if isinstance(value, Known):
        return isinstance(value.value, pathlib.PurePath)
    return value.of is not None and _is_path(value.of)


def _may_exit(stmts: list[ast.stmt], *, loops: bool = True) -> bool:
    """True if the statements could leave the enclosing function (or loop, when `loops` is set)."""
    leaving: tuple[type, ...] = (ast.Return, ast.Raise, ast.Assert)
    if loops:
        leaving += (ast.Break, ast.Continue)
    stack: list[ast.AST] = list(stmts)
    while stack:
        node = stack.pop()
        if isinstance(node, leaving):
            return True
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)):
            continue
        stack.extend(ast.iter_child_nodes(node))
    return False


def _truth(value: Value) -> bool | None:
    """Truth value if it is known, otherwise `None`."""
    if isinstance(value, Unknown):
        return None
    if isinstance(value.value, Handle):
        return True
    if isinstance(value.value, _SAFE_TYPES) or isinstance(value.value, (types.ModuleType, type, types.FunctionType, _Local)):
        try:
            return bool(value.value)
        except Exception:  # noqa: BLE001
            return None
    return None


def _reasons(value: Value) -> frozenset:
    """Why a branch or loop that depends on `value` is not decided yet."""
    deps = deps_of(value)
    return deps if deps else frozenset({UNMODELLED})


def _finite(value: Value) -> list | None:
    """The items of a known, small collection, or `None`."""
    if not isinstance(value, Known):
        return None
    obj = value.value
    if isinstance(obj, dict):
        obj = list(obj)
    if isinstance(obj, (list, tuple, set, frozenset, range, str, bytes)):
        if len(obj) > MAX_UNROLL:
            return None
        return sorted(obj, key=repr) if isinstance(obj, (set, frozenset)) else list(obj)
    return None


def _settle(result: object) -> object:
    """Turn a lazy iterator returned by a pure call into a tuple, so it can be reused."""
    if isinstance(result, (zip, enumerate, reversed, map, filter)) or type(result).__name__ in (
        "dict_keys", "dict_values", "dict_items", "list_iterator", "tuple_iterator", "range_iterator",
    ):  # fmt: skip
        return tuple(result)  # type: ignore[arg-type]
    return result


def _too_big(op: type, left: object, right: object) -> bool:
    """Refuse arithmetic that would build a huge value during analysis."""
    if op is ast.Pow:
        return isinstance(right, int) and right > 64
    if op is ast.Mult:
        for a, b in ((left, right), (right, left)):
            if isinstance(a, (str, bytes, list, tuple)) and isinstance(b, int) and b * max(len(a), 1) > 100_000:
                return True
    if op is ast.LShift:
        return isinstance(right, int) and right > 256
    return False


def _too_big_call(target: object, args: list[Value]) -> bool:
    if target is range:
        try:
            return len(range(*(a.value for a in args))) > 100_000  # type: ignore[union-attr]
        except Exception:  # noqa: BLE001
            return True
    return False


def _comparable(left: object, right: object) -> bool:
    safe = (*_SAFE_TYPES, types.ModuleType, type)
    return isinstance(left, safe) and isinstance(right, safe)


def _name(target: object) -> str:
    module = getattr(target, "__module__", None)
    name = getattr(target, "__qualname__", None) or getattr(target, "__name__", None) or type(target).__name__
    return f"{module}.{name}" if module and module != "builtins" else str(name)


def _as_load(target: ast.expr) -> ast.expr:
    """A copy of an assignment target that can be evaluated."""
    if isinstance(target, ast.Name):
        return ast.copy_location(ast.Name(id=target.id, ctx=ast.Load()), target)
    if isinstance(target, ast.Attribute):
        return ast.copy_location(ast.Attribute(value=target.value, attr=target.attr, ctx=ast.Load()), target)
    if isinstance(target, ast.Subscript):
        return ast.copy_location(ast.Subscript(value=target.value, slice=target.slice, ctx=ast.Load()), target)
    return target


def _target_names(target: ast.expr) -> set[str]:
    return {n.id for n in ast.walk(target) if isinstance(n, ast.Name)}


def _assigned_names(stmts: list[ast.stmt], env: Mapping[str, Value]) -> set[str]:
    """Every local variable a block of statements may change.

    `env` is what the walk has bound so far. A call such as `x.append(...)` changes
    `x` only when `x` is a local variable that may hold a container. `os.remove(p)`
    does not change `os`: a module, a global or a function is never forgotten
    because of a method call, even when a list happens to have a method of that name.
    """
    names: set[str] = set()
    for stmt in stmts:
        for node in ast.walk(stmt):
            if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
                names.add(node.id)
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                names.add(node.name)
            elif isinstance(node, ast.alias):
                names.add((node.asname or node.name).split(".")[0])
            elif isinstance(node, ast.Call) and _calls_chdir(node):
                names.add(_CWD)  # the current folder changes in code that is not followed pass by pass
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in catalog.MUTATING_METHODS:
                root = _root_name(node.func.value)
                if root is not None and _may_hold_container(env.get(root)):
                    names.add(root)
                    held = env[root]
                    if isinstance(held, Known):
                        names |= _sharing(env, held.value)
            elif isinstance(node, (ast.Subscript, ast.Attribute)) and isinstance(node.ctx, (ast.Store, ast.Del)):
                root = _root_name(node)  # `a.b[0] = x` changes what `a` holds
                if root is not None and root in env:
                    names.add(root)
    return names


def _calls_chdir(node: ast.Call) -> bool:
    """True for a call written `chdir(...)` or `os.chdir(...)`."""
    func = node.func
    return (isinstance(func, ast.Attribute) and func.attr == "chdir") or (isinstance(func, ast.Name) and func.id == "chdir")


def _sharing(env: Mapping[str, Value], container: object) -> set[str]:
    """Local variables whose value is, or holds, the very same mutable object (identity, not equality)."""

    def holds(value: object, depth: int) -> bool:
        if value is container:
            return True
        if depth >= 3:
            return False
        if isinstance(value, dict):
            return any(holds(v, depth + 1) for v in value.values())
        if isinstance(value, (list, tuple, set, frozenset)):
            return any(holds(v, depth + 1) for v in value)
        return False

    def inside(value: object, depth: int) -> list[int]:
        if depth >= 3:
            return []
        items = list(value.values()) if isinstance(value, dict) else list(value) if isinstance(value, (list, tuple)) else []
        return [id(v) for v in items] + [i for v in items for i in inside(v, depth + 1)]

    if not isinstance(container, (list, dict, set, bytearray)):
        return set()
    held = set(inside(container, 0))
    return {
        name
        for name, value in env.items()
        if isinstance(value, Known) and (holds(value.value, 0) or id(value.value) in held)
    }


def _root_name(node: ast.expr) -> str | None:
    """The variable at the start of `a.b[0].c`, or `None`."""
    while isinstance(node, (ast.Attribute, ast.Subscript)):
        node = node.value
    return node.id if isinstance(node, ast.Name) else None


def _may_hold_container(value: Value | None) -> bool:
    """True for a local variable whose value could be changed in place by a method call."""
    if value is None:  # not a local variable of the walked function
        return False
    if isinstance(value, Unknown):
        return True
    return isinstance(value.value, (list, dict, set, bytearray))


def _is_generator(node: ast.AST) -> bool:
    """True if a function contains `yield` or `yield from` (not counting functions nested inside it)."""
    stack: list[ast.AST] = list(ast.iter_child_nodes(node))
    while stack:
        child = stack.pop()
        if isinstance(child, (ast.Yield, ast.YieldFrom)):
            return True
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)):
            continue
        stack.extend(ast.iter_child_nodes(child))
    return False


#: Methods of an open handle: taking one without calling it gives a `_HandleMethod`.
_HANDLE_METHODS = frozenset(catalog.HANDLE_READS | catalog.HANDLE_QUIET | catalog.HANDLE_SELF)

#: The loop's handles (`socket`, `db`) have more: the ones the loop's tables know and the quiet ones.
_LOOP_HANDLE_METHODS = frozenset(
    method for owner, method, _ in catalog.LOOP_METHODS if owner in _HANDLE_TYPES.values()
) | catalog.LOOP_HANDLE_QUIET

#: Names of `Path` methods that no `str`, `list`, `dict` or `set` method shares: seeing one on a value of
#: unknown type, the value may be a path.
_PATH_ONLY_METHODS = frozenset(
    name
    for owner, name, _ in catalog.METHODS
    if owner is pathlib.Path and not any(hasattr(kind, name) for kind in (str, bytes, list, dict, set))
)


def _known_methods() -> frozenset:
    """The unbound methods the catalogue knows, such as `pathlib.Path.read_text`."""
    found = {getattr(owner, name, None) for owner, name, _ in catalog.METHODS}
    found.discard(None)
    return frozenset(found)


_KNOWN_METHODS = _known_methods()


def _carries_code(value: Value, depth: int = 0) -> bool:
    """True when the value is, or holds, a function that may touch resources.

    These are: a function the catalogue knows (`open`, `os.remove`), a method the
    catalogue knows (`pathlib.Path.read_text`, or one taken from a path object), a
    function defined in the tool, a method taken from an open handle, and a
    `functools.partial` or collection of any of them.
    """
    if depth > 3:
        return False
    if isinstance(value, Unknown):
        return value.parts is not None and any(_carries_code(p, depth + 1) for p in value.parts)
    return _object_carries_code(value.value, depth)


def _object_carries_code(obj: object, depth: int) -> bool:
    if isinstance(obj, (_Local, _HandleMethod)):
        return True
    if isinstance(obj, _Partial):
        return any(_carries_code(v, depth + 1) for v in (obj.func, *obj.args, *obj.kwargs.values()))
    if isinstance(obj, functools.partial):
        return any(_object_carries_code(o, depth + 1) for o in (obj.func, *obj.args, *obj.keywords.values()))
    if isinstance(obj, (list, tuple, set, frozenset)):
        return depth < 3 and len(obj) <= MAX_UNROLL and any(_object_carries_code(o, depth + 1) for o in obj)
    if isinstance(obj, dict):
        return depth < 3 and len(obj) <= MAX_UNROLL and any(_object_carries_code(o, depth + 1) for o in obj.values())
    if not callable(obj):
        return False
    try:
        if catalog.function_sink(obj) is not None or obj in _KNOWN_METHODS:
            return True
    except TypeError:
        pass
    if _is_user_function(obj):
        return True
    owner = getattr(obj, "__self__", None)
    name = getattr(obj, "__name__", None)
    if owner is not None and not isinstance(owner, (types.ModuleType, type)) and isinstance(name, str):
        if catalog.method_sink(owner, name) is not None:
            return True
        return _is_user_function(getattr(obj, "__func__", None))
    return False


def _foreign_callable(value: Value) -> bool:
    """True for a known callable that is not one the analyzer may run itself (a library function it does not model)."""
    if not isinstance(value, Known):
        return False
    obj = value.value
    if not callable(obj) or catalog.is_pure_callable(obj):
        return False
    name = getattr(obj, "__name__", None)
    owner = getattr(obj, "__self__", None)
    if owner is not None and not isinstance(owner, (types.ModuleType, type)) and isinstance(name, str):
        return not catalog.is_pure_method(owner, name)
    kind = getattr(obj, "__objclass__", None)
    if isinstance(kind, type):  # an unbound method such as `str.lower`
        return not issubclass(kind, catalog.PURE_RECEIVER_TYPES)
    return True


def _join_value(a: Value | None, b: Value | None, reasons: frozenset) -> Value | None:
    if a is None:
        return b
    if b is None:
        return a
    if a is b:
        # Untouched on both paths: the branch or loop did not change it (fixed 2026-12-07;
        # before, every unknown picked up the branch's reasons and later accesses looked conditional).
        return a
    if isinstance(a, Known) and isinstance(b, Known):
        if a.value is b.value:
            return Known(a.value, a.origin | b.origin)
        try:
            if type(a.value) is type(b.value) and isinstance(a.value, _SAFE_TYPES) and a.value == b.value:
                return Known(a.value, a.origin | b.origin)
        except Exception:  # noqa: BLE001
            pass
    deps = deps_of(a, b) | frozenset(r for r in reasons if isinstance(r, int))
    return Unknown(deps, "differs between branches", origin_of(a, b))


def _join_env(a: dict[str, Value], b: dict[str, Value], reasons: frozenset) -> dict[str, Value]:
    out: dict[str, Value] = {}
    deps = frozenset(r for r in reasons if isinstance(r, int))
    for name in a.keys() | b.keys():
        if name in a and name in b:
            out[name] = _join_value(a[name], b[name], reasons)  # type: ignore[assignment]
        else:
            out[name] = Unknown(deps, "bound on one branch only")
    return out


def _join(a: _State, b: _State, pre: _State, reasons: frozenset) -> _State:
    """Merge the two outcomes of a branch whose condition is not known."""
    exit_guard = a.exit_guard | b.exit_guard
    out = _State(
        env={},
        exit_guard=exit_guard,
        control=a.control | b.control,
        repeated=pre.repeated,
        returned=_join_value(a.returned, b.returned, reasons),
    )
    a_live, b_live = a.flow == NEXT, b.flow == NEXT
    out.when = pre.when
    if a_live and b_live:
        out.env = _join_env(a.env, b.env, reasons)
        out.last = a.last | b.last
        out.guard = pre.guard | exit_guard
    elif a_live or b_live:
        live, ended = (a, b) if a_live else (b, a)
        out.env = dict(live.env)
        out.last = live.last
        # A path that ended with an `Exit` in `S` carries its own condition; one that ended with a helper's
        # `return`, a `break` or a `continue` does not, so what follows has the live branch's requirements.
        out.when = pre.when if ended.exited and not ended.deferred else live.when
        if ended.flow in (RETURN, RAISE):
            out.exit_guard = exit_guard | reasons
            out.guard = pre.guard | out.exit_guard
        else:  # break or continue: the rest of this loop pass is conditional
            out.guard = pre.guard | exit_guard | reasons
    else:
        out.env = _join_env(a.env, b.env, reasons)
        out.last = a.last | b.last
        out.guard = pre.guard | exit_guard
        out.flow = a.flow if a.flow == b.flow else (RETURN if RETURN in (a.flow, b.flow) else a.flow)
        out.exited = a.exited and b.exited
        out.deferred = a.deferred or b.deferred
    return out


def _join_try(body: _State, handler: _State, pre: _State) -> _State:
    """Merge the normal end of a `try` with the end of one `except` handler."""
    reasons = frozenset({ON_ERROR})
    out = _State(
        env={},
        exit_guard=body.exit_guard | handler.exit_guard,
        control=body.control | handler.control,
        repeated=pre.repeated,
        returned=_join_value(body.returned, handler.returned, reasons),
    )
    body_live, handler_live = body.flow == NEXT, handler.flow == NEXT
    out.when = pre.when
    if body_live and handler_live:
        out.env = _join_env(body.env, handler.env, reasons)
        out.last = body.last | handler.last
        out.guard = pre.guard | out.exit_guard
    elif body_live:
        # The handler leaves the function: what follows runs as it would after any call that may fail.
        out.env, out.last = dict(body.env), body.last
        out.guard = pre.guard | out.exit_guard
        out.when = pre.when if handler.exited and not handler.deferred else body.when
    elif handler_live:
        # The body leaves the function: what follows runs only after an error.
        out.env, out.last = dict(handler.env), handler.last
        out.exit_guard = out.exit_guard | reasons
        out.guard = pre.guard | out.exit_guard
        out.when = pre.when if body.exited and not body.deferred else handler.when
    else:
        out.env = _join_env(body.env, handler.env, reasons)
        out.last = body.last | handler.last
        out.guard = pre.guard | out.exit_guard
        out.flow = body.flow
        out.exited = body.exited and handler.exited
        out.deferred = body.deferred or handler.deferred
    return out
