"""The twin of a function: the tool's own code, with a stop at every place the analysis lists.

Specification: docs/implementation-plan.md §7 (way A) and §2.10 (the execution plane).

`twin_of(fn)` compiles a copy of the function in which

- every call `f(a, *b, k=c, **d)` is `__unfurl__.at(KEY, f, a, *b, k=c, **d)`;
- every loaded subscript `x[k]` is `__unfurl__.at(KEY, __unfurl_op__.getitem, x, k)`, and `del x[k]`,
  `x[k] = v` go through `delitem` and `setitem`; a single `a in b` goes through `contains`;
- every `for` is `with __unfurl__.loop(KEY) as L:` around `for t in L.each(iterable):`, every `while test:` is
  `while L.tick() and (test):`, and every comprehension iterable is `__unfurl__.each(KEY, iterable)`;

where `KEY` is `(line, col, end_line, end_col)` of the node: lines are file lines and columns are those of the
dedented source, exactly the numbers the analysis puts in a `Site` (it parses the same tree, `specialize._function_ast`).
The callee and the arguments are evaluated in the original order.

`__unfurl__` (the dispatcher, `DISPATCH`) and `__unfurl_op__` are looked up as globals of the tool's module. The
dispatcher finds the current call through a context variable (`CURRENT`); with no call in progress it passes everything
through unchanged, so a twin is the plain function until an `Execution` is running it.

The twin has the same free variables as the original, so a decorated tool can run its twin by swapping the inner
function's `__code__` for the length of the call (`running_as_twin`). Closures, `global` and `nonlocal` keep working.
"""

from __future__ import annotations

import __future__ as _future
import ast
import builtins
import contextlib
import contextvars
import copy
import inspect
import linecache
import operator
import sys
import threading
import types
from collections.abc import Iterator
from types import CodeType, FunctionType

from . import specialize

__all__ = ["SITE", "TwinError", "DISPATCH", "CURRENT", "twin_of", "twin_code", "running_as_twin", "is_twin_code"]

#: A node's place: `(line, col, end_line, end_col)`, lines counted in the file, columns in the dedented source.
SITE = tuple[int, int, int, int]


class TwinError(Exception):
    """The function cannot be run as a twin: its source cannot be read, no longer matches what was loaded, or it is a
    generator. The caller treats the tool as one `unknown::code` record."""


#: The `Execution` that is running a call in this thread or task, or `None`.
CURRENT: contextvars.ContextVar = contextvars.ContextVar("unfurl_current_call", default=None)


# --------------------------------------------------------------------------- what the twin's code looks up
def _member(item: object, container: object) -> bool:
    """`item in container`, with the operands in the order they are written. `at` turns it into `operator.contains`."""
    return operator.contains(container, item)


_IN_PLACE = {
    ast.Add: "iadd", ast.Sub: "isub", ast.Mult: "imul", ast.Div: "itruediv", ast.FloorDiv: "ifloordiv",
    ast.Mod: "imod", ast.Pow: "ipow", ast.BitOr: "ior", ast.BitAnd: "iand", ast.BitXor: "ixor",
    ast.LShift: "ilshift", ast.RShift: "irshift", ast.MatMult: "imatmul",
}  # fmt: skip

#: `__unfurl_op__`: the operations the rewritten code needs, by name.
OPS = types.SimpleNamespace(
    getitem=operator.getitem, setitem=operator.setitem, delitem=operator.delitem, contains=operator.contains,
    member=_member, slice=builtins.slice, **{name: getattr(operator, name) for name in _IN_PLACE.values()},
)  # fmt: skip


class _NullLoop:
    """What `loop(KEY)` gives when no call is in progress: it counts nothing and hands the iterable back."""

    def __enter__(self) -> "_NullLoop":
        return self

    def __exit__(self, *exc: object) -> bool:
        return False

    def each(self, iterable: object) -> object:
        return iterable

    aeach = each

    def tick(self) -> bool:
        return True


_NULL_LOOP = _NullLoop()


class _Dispatcher:
    """`__unfurl__` in the twin's globals. One object for every module; it asks `CURRENT` what to do."""

    __slots__ = ()

    def at(self, key: SITE, fn: object, /, *args: object, **kwargs: object) -> object:
        if fn is _member:
            fn, args = operator.contains, (args[1], args[0])
        elif (fn is builtins.eval or fn is builtins.exec) and len(args) == 1 and not kwargs:
            frame = sys._getframe(1)  # the tool's own frame: `eval(source)` means its globals and locals
            args = (args[0], frame.f_globals, frame.f_locals)
        elif (fn is builtins.locals or fn is builtins.vars or fn is builtins.dir) and not args and not kwargs:
            # The tool's own frame again, without the temporaries the rewrite added to it.
            names = {k: v for k, v in sys._getframe(1).f_locals.items() if not k.startswith("__unfurl_")}
            return sorted(names) if fn is builtins.dir else names
        current = CURRENT.get()
        if current is None:
            return fn(*args, **kwargs)  # type: ignore[operator]
        return current.at(key, fn, *args, **kwargs)

    def each(self, key: SITE, iterable: object) -> object:
        current = CURRENT.get()
        return iterable if current is None else current.each(key, iterable)

    def aeach(self, key: SITE, iterable: object) -> object:
        current = CURRENT.get()
        return iterable if current is None else current.aeach(key, iterable)

    def loop(self, key: SITE) -> object:
        current = CURRENT.get()
        return _NULL_LOOP if current is None else current.loop(key)


#: The one dispatcher.
DISPATCH = _Dispatcher()


def _install(namespace: dict) -> None:
    """Put the two names into the globals of a tool's module, once."""
    if namespace.get("__unfurl__") is not DISPATCH:
        namespace["__unfurl__"] = DISPATCH
    if namespace.get("__unfurl_op__") is not OPS:
        namespace["__unfurl_op__"] = OPS


# --------------------------------------------------------------------------- the rewrite
#: Calls that need the frame they are called from and cannot be made from `at`: they are left alone (they touch nothing).
#: `locals()`, `vars()`, `dir()`, `eval(source)` and `exec(source)` are handled by the dispatcher, from the tool's frame.
_FRAME_CALLS = frozenset({"super", "globals"})


def _name(id_: str, ctx: ast.expr_context | None = None) -> ast.Name:
    return ast.Name(id=id_, ctx=ctx if ctx is not None else ast.Load())


def _attr(owner: str, name: str) -> ast.Attribute:
    return ast.Attribute(value=_name(owner), attr=name, ctx=ast.Load())


def _key(node: ast.AST) -> ast.Constant:
    return ast.Constant((node.lineno, node.col_offset, node.end_lineno, node.end_col_offset))  # type: ignore[attr-defined]


def _located(new: ast.AST, like: ast.AST) -> ast.AST:
    return ast.copy_location(new, like)


class _Rewrite(ast.NodeTransformer):
    """The rewrite of one function's tree. It follows what `specialize` walks, nested functions included."""

    def __init__(self) -> None:
        self.count = 0
        self.no_loops = False  # inside a nested generator function: a pass counter could not be kept in order

    # ---- small builders
    def fresh(self, stem: str) -> str:
        self.count += 1
        return f"__unfurl_{stem}{self.count}__"

    def hook(self, like: ast.AST, method: str, *args: ast.expr) -> ast.Call:
        return _located(ast.Call(func=_attr("__unfurl__", method), args=list(args), keywords=[]), like)  # type: ignore[return-value]

    def stop(self, like: ast.AST, fn: ast.expr, *args: ast.expr) -> ast.Call:
        """`__unfurl__.at(KEY, fn, *args)` where KEY is the place of `like`."""
        return self.hook(like, "at", _located(_key(like), like), fn, *args)  # type: ignore[arg-type]

    def op(self, like: ast.AST, name: str) -> ast.Attribute:
        return _located(_attr("__unfurl_op__", name), like)  # type: ignore[return-value]

    def index(self, node: ast.expr) -> ast.expr:
        """A subscript's index as an ordinary expression: a slice becomes `slice(a, b, c)`."""
        if isinstance(node, ast.Slice):
            parts = [part if part is not None else _located(ast.Constant(None), node) for part in (node.lower, node.upper, node.step)]
            return _located(ast.Call(func=self.op(node, "slice"), args=parts, keywords=[]), node)  # type: ignore[return-value]
        if isinstance(node, ast.Tuple):
            elts = [self.index(e) if not isinstance(e, ast.Starred) else e for e in node.elts]
            return _located(ast.Tuple(elts=elts, ctx=ast.Load()), node)  # type: ignore[return-value]
        return node

    def stmts(self, body: list[ast.stmt]) -> list[ast.stmt]:
        out: list[ast.stmt] = []
        for stmt in body:
            new = self.visit(stmt)
            if new is None:
                continue
            out.extend(new if isinstance(new, list) else [new])
        return out

    # ---- functions: annotations and returns are not code that runs, so they are left as written
    def visit_arg(self, node: ast.arg) -> ast.arg:
        return node

    def visit_FunctionDef(self, node: ast.FunctionDef) -> ast.FunctionDef:
        node.decorator_list = [self.visit(d) for d in node.decorator_list]
        node.args.defaults = [self.visit(d) for d in node.args.defaults]
        node.args.kw_defaults = [self.visit(d) if d is not None else None for d in node.args.kw_defaults]
        outer = self.no_loops
        self.no_loops = outer or specialize._is_generator(node)
        node.body = self.stmts(node.body)
        self.no_loops = outer
        return node

    visit_AsyncFunctionDef = visit_FunctionDef  # type: ignore[assignment]

    # ---- calls, subscripts, membership
    def visit_Call(self, node: ast.Call) -> ast.expr:
        self.generic_visit(node)
        if isinstance(node.func, ast.Name) and node.func.id in _FRAME_CALLS and not node.args and not node.keywords:
            return node
        call = self.stop(node, node.func, *node.args)
        call.keywords = node.keywords
        return call

    def visit_Subscript(self, node: ast.Subscript) -> ast.expr:
        self.generic_visit(node)
        if not isinstance(node.ctx, ast.Load):
            return node
        return self.stop(node, self.op(node, "getitem"), node.value, self.index(node.slice))

    def visit_Compare(self, node: ast.Compare) -> ast.expr:
        self.generic_visit(node)
        if len(node.ops) != 1 or not isinstance(node.ops[0], (ast.In, ast.NotIn)):
            return node
        found = self.stop(node, self.op(node, "member"), node.left, node.comparators[0])
        if isinstance(node.ops[0], ast.NotIn):
            return _located(ast.UnaryOp(op=ast.Not(), operand=found), node)  # type: ignore[return-value]
        return found

    # ---- assignment and deletion through a subscript
    def target(self, node: ast.expr, pending: list) -> ast.expr:
        """An assignment target with each subscript replaced by a temporary name; the stores come after."""
        if isinstance(node, ast.Subscript):
            temp = self.fresh("s")
            pending.append((node, temp))
            return _located(_name(temp, ast.Store()), node)  # type: ignore[return-value]
        if isinstance(node, (ast.Tuple, ast.List)):
            node.elts = [self.target(e, pending) for e in node.elts]
            return node
        if isinstance(node, ast.Starred):
            node.value = self.target(node.value, pending)
            return node
        self.generic_visit(node)
        return node

    def stores(self, pending: list) -> list[ast.stmt]:
        out: list[ast.stmt] = []
        for sub, temp in pending:
            value, index = self.visit(sub.value), self.index(self.visit(sub.slice))
            call = self.stop(sub, self.op(sub, "setitem"), value, index, _located(_name(temp), sub))  # type: ignore[arg-type]
            out.append(_located(ast.Expr(value=call), sub))  # type: ignore[arg-type]
        return out

    def visit_Assign(self, node: ast.Assign) -> ast.stmt | list[ast.stmt]:
        node.value = self.visit(node.value)
        pending: list = []
        node.targets = [self.target(t, pending) for t in node.targets]
        return [node, *self.stores(pending)] if pending else node

    def visit_AnnAssign(self, node: ast.AnnAssign) -> ast.stmt | list[ast.stmt]:
        # The annotation of a local is never evaluated: it is left as written.
        if node.value is None:
            self.generic_visit(node.target)
            return node
        node.value = self.visit(node.value)
        pending: list = []
        node.target = self.target(node.target, pending)
        if not pending:
            return node
        plain = _located(ast.Assign(targets=[node.target], value=node.value), node)
        return [plain, *self.stores(pending)]  # type: ignore[list-item]

    def visit_AugAssign(self, node: ast.AugAssign) -> ast.stmt | list[ast.stmt]:
        if not isinstance(node.target, ast.Subscript):
            self.generic_visit(node)
            return node
        sub = node.target
        holder, index = self.fresh("x"), self.fresh("k")
        out: list[ast.stmt] = [
            _located(ast.Assign(targets=[_name(holder, ast.Store())], value=self.visit(sub.value)), sub),  # type: ignore[list-item]
            _located(ast.Assign(targets=[_name(index, ast.Store())], value=self.index(self.visit(sub.slice))), sub),  # type: ignore[list-item]
        ]
        current = self.stop(sub, self.op(sub, "getitem"), _located(_name(holder), sub), _located(_name(index), sub))  # type: ignore[arg-type]
        combined = _located(
            ast.Call(func=self.op(node, _IN_PLACE[type(node.op)]), args=[current, self.visit(node.value)], keywords=[]), node
        )
        store = self.stop(sub, self.op(sub, "setitem"), _located(_name(holder), sub), _located(_name(index), sub), combined)  # type: ignore[arg-type]
        out.append(_located(ast.Expr(value=store), node))  # type: ignore[arg-type]
        return out

    def visit_Delete(self, node: ast.Delete) -> list[ast.stmt]:
        out: list[ast.stmt] = []
        for target in node.targets:
            if isinstance(target, ast.Subscript):
                value, index = self.visit(target.value), self.index(self.visit(target.slice))
                out.append(_located(ast.Expr(value=self.stop(target, self.op(target, "delitem"), value, index)), target))  # type: ignore[arg-type]
            else:
                self.generic_visit(target)
                out.append(_located(ast.Delete(targets=[target]), node))  # type: ignore[arg-type]
        return out

    # ---- loops
    def _loop(self, node: ast.For | ast.AsyncFor | ast.While) -> ast.With:
        holder = self.fresh("l")
        enter = self.hook(node, "loop", _located(_key(node), node))  # type: ignore[arg-type]
        item = ast.withitem(context_expr=enter, optional_vars=_located(_name(holder, ast.Store()), node))
        return _located(ast.With(items=[item], body=[node], type_comment=None), node)  # type: ignore[return-value]

    def visit_For(self, node: ast.For) -> ast.stmt:
        self.generic_visit(node)
        if self.no_loops:
            return node
        wrapper = self._loop(node)
        holder = wrapper.items[0].optional_vars.id  # type: ignore[union-attr]
        method = "aeach" if isinstance(node, ast.AsyncFor) else "each"
        node.iter = _located(ast.Call(func=_located(_attr(holder, method), node.iter), args=[node.iter], keywords=[]), node.iter)  # type: ignore[assignment]
        return wrapper

    visit_AsyncFor = visit_For  # type: ignore[assignment]

    def visit_While(self, node: ast.While) -> ast.stmt:
        self.generic_visit(node)
        if self.no_loops:
            return node
        wrapper = self._loop(node)
        holder = wrapper.items[0].optional_vars.id  # type: ignore[union-attr]
        tick = _located(ast.Call(func=_located(_attr(holder, "tick"), node.test), args=[], keywords=[]), node.test)
        node.test = _located(ast.BoolOp(op=ast.And(), values=[tick, node.test]), node.test)  # type: ignore[assignment]
        return wrapper

    def visit_comprehension(self, node: ast.comprehension) -> ast.comprehension:
        self.generic_visit(node)
        if self.no_loops:
            return node
        method = "aeach" if node.is_async else "each"
        node.iter = self.hook(node.iter, method, _located(_key(node.iter), node.iter), node.iter)  # type: ignore[arg-type]
        return node


# --------------------------------------------------------------------------- building a twin
_FUTURE_FLAGS = 0
for _feature in _future.all_feature_names:
    _FUTURE_FLAGS |= getattr(_future, _feature).compiler_flag

# Code objects compare equal when they hold the same instructions, whatever file they come from: these tables are
# keyed by identity (the value keeps the key's object alive, so an id is never reused).
_CODES: dict[int, tuple[CodeType, CodeType]] = {}
_FAILED: dict[int, tuple[CodeType, str]] = {}
_TWIN_CODES: dict[int, CodeType] = {}
_LOCK = threading.RLock()


def is_twin_code(code: CodeType) -> bool:
    """True for the code of a twin, or of a function defined inside one: its calls already go through `at`."""
    return id(code) in _TWIN_CODES


def _const_key(value: object, rename: tuple[str, str] | None) -> object:
    if isinstance(value, CodeType):
        return ("code", _shape(value, True, rename))
    if isinstance(value, tuple):
        return ("tuple", tuple(_const_key(v, rename) for v in value))
    if rename and isinstance(value, str) and value.startswith(rename[0]):
        value = rename[1] + value[len(rename[0]):]  # the `__qualname__` a nested class's body stores
    return (type(value), value)


def _shape(code: CodeType, nested: bool, rename: tuple[str, str] | None = None) -> tuple:
    """What two compilations of the same source agree on (not the name of the outermost function, not `CO_NESTED`).
    `rename` gives a qualified-name prefix to read as another one."""
    return (
        code.co_name if nested else None, code.co_argcount, code.co_posonlyargcount, code.co_kwonlyargcount,
        code.co_flags & ~inspect.CO_NESTED, code.co_firstlineno, code.co_code, code.co_names, code.co_varnames,
        code.co_freevars, code.co_cellvars, tuple(_const_key(c, rename) for c in code.co_consts),
    )  # fmt: skip


def _enclosing_class(fn: FunctionType) -> str | None:
    """The innermost class `fn` is written in, from its qualified name: names with two leading underscores are
    mangled by it, so the twin has to be compiled inside a class of that name."""
    parts = fn.__qualname__.split(".")
    for k in range(len(parts) - 2, -1, -1):
        if parts[k] != "<locals>" and parts[k + 1] != "<locals>":
            return parts[k]
    return None


def _module_imports(filename: str) -> list[str]:
    """The names the module binds with `import` at its top level. The compiler writes a call on such a name
    (`os.remove(p)`) differently from a call on any other, so a recompilation has to know them to match the original."""
    try:
        tree = ast.parse("".join(linecache.getlines(filename)))
    except (SyntaxError, ValueError):
        return []
    names: set[str] = set()
    todo: list[ast.AST] = [tree]
    while todo:
        node = todo.pop()
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.Import):
                names.update((a.asname or a.name.split(".")[0]) for a in child.names)
            elif isinstance(child, ast.ImportFrom):
                names.update((a.asname or a.name) for a in child.names if a.name != "*")
            elif not isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda, ast.expr)):
                todo.append(child)
    return sorted(names)


def _requalify(code: CodeType, old: str, new: str) -> CodeType:
    consts = tuple(
        _requalify(c, old, new) if isinstance(c, CodeType)
        else new + c[len(old):] if isinstance(c, str) and c.startswith(old + ".")
        else c
        for c in code.co_consts
    )
    qualname = new + code.co_qualname[len(old):] if code.co_qualname.startswith(old) else code.co_qualname
    return code.replace(co_consts=consts, co_qualname=qualname)


def _register(code: CodeType) -> None:
    _TWIN_CODES[id(code)] = code
    for const in code.co_consts:
        if isinstance(const, CodeType):
            _register(const)


def _compile(node: ast.AST, inner: FunctionType, offset: int, *, rewrite: bool) -> CodeType:
    """The code of `node` (the function's tree), compiled where the function's free variables are the parameters
    of a factory, so that they stay free variables of the result."""
    original = inner.__code__
    fdef = copy.deepcopy(node)
    ast.increment_lineno(fdef, offset)  # file lines, as the analysis's `Site`s have them
    # What runs when the function is defined (decorators, defaults, annotations) is not part of its code: strip it, but
    # keep one placeholder decorator per decorator so that `co_firstlineno` stays what it was.
    fdef.decorator_list = [_located(_name("__unfurl_nodeco__"), d) for d in fdef.decorator_list]
    fdef.args.defaults = []
    fdef.args.kw_defaults = [None for _ in fdef.args.kw_defaults]
    for arg in (*fdef.args.posonlyargs, *fdef.args.args, *fdef.args.kwonlyargs, fdef.args.vararg, fdef.args.kwarg):
        if arg is not None:
            arg.annotation = None
    fdef.returns = None
    if getattr(fdef, "type_params", None):
        raise TwinError("a generic function cannot be twinned")
    if rewrite:
        _Rewrite().visit(fdef)
    fdef.name = "__unfurl_twin__"  # not the real name: a recursive call must stay a global, not a free variable
    free = list(original.co_freevars)
    owner = _enclosing_class(inner)
    if "__class__" in free and owner is None:
        raise TwinError("the function uses `__class__` but its class cannot be found")
    params = [name for name in free if not (owner and name == "__class__")]
    wrapper_nodes: list[ast.AST] = []
    body: list[ast.stmt] = [fdef]
    result: ast.expr = _name("__unfurl_twin__")
    wrapper_nodes.append(result)
    if owner is not None:
        if owner in params:
            raise TwinError("a method of a local class that names its own class cannot be twinned")
        # `global owner`: a reference to the class inside the method stays a global, not a free variable.
        glob = ast.Global(names=[owner])
        cls = ast.ClassDef(name=owner, bases=[], keywords=[], body=[fdef], decorator_list=[], type_params=[])
        result = ast.Attribute(value=_name(owner), attr="__unfurl_twin__", ctx=ast.Load())
        wrapper_nodes += [glob, cls, result, result.value]
        body = [glob, cls]
    ret = ast.Return(value=result)
    body.append(ret)
    arguments = [ast.arg(arg=p) for p in params]
    factory = ast.FunctionDef(
        name="__unfurl_factory__",
        args=ast.arguments(posonlyargs=[], args=arguments, vararg=None, kwonlyargs=[],
                           kw_defaults=[], kwarg=None, defaults=[]),
        body=body, decorator_list=[], returns=None, type_params=[],
    )  # fmt: skip
    imports = [
        ast.ImportFrom(module="__unfurl_nowhere__", names=[ast.alias(name=name)], level=0)
        for name in _module_imports(original.co_filename)
    ]
    never = ast.If(test=ast.Constant(False), body=imports, orelse=[]) if imports else None
    module = ast.Module(body=[*([never] if never else []), factory], type_ignores=[])
    for extra in [factory, ret, *arguments, *wrapper_nodes, *([never, *imports] if never else [])]:
        ast.copy_location(extra, fdef)
    ast.fix_missing_locations(module)
    flags = original.co_flags & _FUTURE_FLAGS
    namespace: dict = {"__unfurl_nodeco__": lambda f: f}
    try:
        exec(compile(module, original.co_filename, "exec", flags=flags, dont_inherit=True), namespace)  # noqa: S102 - the tool's own source
        made = namespace["__unfurl_factory__"](*([None] * len(params)))
    except SyntaxError as exc:
        raise TwinError(f"the source cannot be compiled again: {exc}") from exc
    return made.__code__


def _build(inner: FunctionType) -> CodeType:
    original = inner.__code__
    try:
        node, frame = specialize._function_ast(inner, depth=0)
    except (OSError, TypeError, SyntaxError, ValueError) as exc:
        raise TwinError(f"the source of `{inner.__qualname__}` cannot be read: {exc}") from exc
    if specialize._is_generator(node):
        raise TwinError(f"`{inner.__qualname__}` is a generator: its body runs when it is consumed")
    if inspect.isasyncgenfunction(inner):
        raise TwinError(f"`{inner.__qualname__}` is an async generator")
    offset = frame.line_offset
    plain = _compile(node, inner, offset, rewrite=False)
    if _shape(plain, False, (plain.co_qualname, original.co_qualname)) != _shape(original, False):
        raise TwinError(f"the source of `{inner.__qualname__}` no longer matches the function that was loaded")
    made = _compile(node, inner, offset, rewrite=True)
    if made.co_freevars != original.co_freevars:
        raise TwinError("the twin does not have the free variables of the original")
    code = _requalify(made, made.co_qualname, original.co_qualname).replace(co_name=original.co_name)
    _register(code)
    cached = specialize._AST_CACHE.get(original)
    if cached is not None:
        specialize._AST_CACHE.setdefault(code, cached)  # an analysis run while the twin's code is in place sees the same tree
    return code


def _inner(fn: object) -> FunctionType:
    """The plain function under any decorators and bound methods."""
    if isinstance(fn, types.MethodType):
        fn = fn.__func__
    inner = inspect.unwrap(fn)  # type: ignore[arg-type]
    if isinstance(inner, types.MethodType):
        inner = inner.__func__
    if not isinstance(inner, FunctionType):
        raise TwinError(f"`{fn!r}` is not a Python function")
    return inner


def twin_code(fn: object) -> CodeType:
    """The twin's code for a function (cached per code object). Raises `TwinError`."""
    inner = _inner(fn)
    code = inner.__code__
    if id(code) in _TWIN_CODES:
        return code
    with _LOCK:
        found = _CODES.get(id(code))
        if found is not None:
            return found[1]
        failed = _FAILED.get(id(code))
        if failed is not None:
            raise TwinError(failed[1])
        try:
            made = _build(inner)
        except TwinError as exc:
            _FAILED[id(code)] = (code, str(exc))
            raise
        _CODES[id(code)] = (code, made)
        return made


def twin_of(fn: object) -> FunctionType:
    """A function with the twin's code, the same globals, defaults and closure as `fn` (under its decorators).

    The code is built once per code object; the function is made each time, because two functions can share a code
    object and have different closures.
    """
    inner = _inner(fn)
    code = twin_code(inner)
    _install(inner.__globals__)
    made = FunctionType(code, inner.__globals__, inner.__name__, inner.__defaults__, inner.__closure__)
    made.__kwdefaults__ = None if inner.__kwdefaults__ is None else dict(inner.__kwdefaults__)
    made.__qualname__, made.__module__, made.__doc__ = inner.__qualname__, inner.__module__, inner.__doc__
    return made


#: Functions whose code is swapped now: `id(function) -> [function, original code, depth]`.
_SWAPPED: dict[int, list] = {}


@contextlib.contextmanager
def running_as_twin(fn: object) -> Iterator[object]:
    """For the length of the block `fn` runs its twin code, so calling `fn` (a decorated tool, its decorator and all)
    stops at every place. The code of the function under the decorators is swapped and put back afterwards, also on
    an error. Raises `TwinError` before anything changes. Re-entrant; threads share the swap, and a thread with no
    call in progress runs the twin as the plain function."""
    inner = _inner(fn)
    code = twin_code(inner)
    _install(inner.__globals__)
    swapped = False
    with _LOCK:
        if id(inner.__code__) not in _TWIN_CODES or id(inner) in _SWAPPED:
            entry = _SWAPPED.get(id(inner))
            if entry is None:
                _SWAPPED[id(inner)] = [inner, inner.__code__, 1]
                inner.__code__ = code
            else:
                entry[2] += 1
            swapped = True
    try:
        yield fn
    finally:
        if swapped:
            with _LOCK:
                entry = _SWAPPED[id(inner)]
                entry[2] -= 1
                if entry[2] == 0:
                    inner.__code__ = entry[1]
                    del _SWAPPED[id(inner)]
