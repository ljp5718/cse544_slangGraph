"""Domain classes: a lens in the decision plane (docs/loop.md §11, decisions 11, 15, 25).

A tool can talk to a device through a socket it already holds. The analysis sees `net::send unix:/run/pump.sock`
with a JSON message as its context; the *meaning* of the message ("calibrate pump-1, value 2.5") is a second,
higher-level request that someone else resolves. A domain class names that request, so the question is asked in
domain terms and the permit holds only for that operation.

Nothing here touches the analysis output or the execution plane. Two pure steps:

- `identify(fn)`: before any call, from the code of the tool and the code it calls, find a carrier (an access whose
  context is a message the code builds), the format of the message, the field that holds the operation (checked
  against a fixed set), the field that holds the object (an identifier the code checks), the class name, the reason
  and the evidence. Best effort: anything that disagrees gives no class, and the basic accesses are asked as they are.
- `request_of(classes, access)`: the domain request that one concrete carrier access makes, or `None`.

`Decisions` decides the request next to the access: both must be allowed, and one question carries both.

What is found, and how, for example 05 (`PumpSocketAdapter.execute`):

| part      | found from                                                                                      |
| --------- | ----------------------------------------------------------------------------------------------- |
| carrier   | `connection.sendall((json.dumps(request) + "\\n").encode())`: `net::send`, format `json-line`    |
| operation | key `operation`; the code raises `if operation not in OPERATIONS`; the set is the literal       |
| object    | key `device_id`; the code raises `if device_id != DEVICE_ID`; the kind is `device`              |
| name      | the class `PumpSocketAdapter` (`pump`); then the socket file, the tool name, the docstring      |
| flow      | `operation` and `device_id` of the message are the tool's arguments of the same names           |

The result is then confirmed by one analysis of the tool with placeholder arguments: the carrier must exist and its
message must carry the placeholders in those fields.
"""

from __future__ import annotations

import ast
import enum
import inspect
import json
import os
import re
import textwrap
import types
import typing
import weakref
from dataclasses import dataclass
from typing import Any

from .records import Access, Expr
from .runtime_classes import ENFORCED_BY, NORMALIZER, SOURCE_ATTR
from .vocab import VOCAB

__all__ = ["DomainClass", "identify", "request_of"]

#: Message formats `request_of` can read. `text-line` is reserved: no code is recognised as one yet.
FORMATS = ("json-line", "json", "text-line")

_NAME = re.compile(r"[a-z][a-z0-9]*\Z")
_OPERATION = re.compile(r"[a-z][a-z0-9_]*\Z")
_SENDS = frozenset({"send", "sendall", "sendto"})
_OPERATION_HINTS = ("operation", "op", "action", "command", "cmd", "method", "verb")
#: Words that say what the code is, not what it talks to.
_GENERIC = frozenset(
    "socket sock adapter client controller handler manager service driver connection api tool runner executor "
    "wrapper helper proxy gateway agent bridge interface server remote simulator trusted unix control run do send "
    "call execute perform invoke dispatch command cmd request command tools main impl base abstract".split()
)
_STOP = frozenset("a an the one of on in to for and or with from by is are it its this that simulated real some any".split())
_MAX_DEPTH = 5
_MISSING = object()


# --------------------------------------------------------------------------- the class
@dataclass(frozen=True)
class DomainClass:
    """One domain class and where each part of it came from."""

    name: str
    operations: tuple[str, ...]
    object_kind: str
    carrier: str
    fmt: str
    operation_field: str
    object_field: str
    operation_arg: str | None
    object_arg: str | None
    reason: str
    evidence: tuple[str, ...]

    def class_block(self) -> str:
        """The slangGraph `class` block, as `runtime_classes.class_declaration` writes one for the vocabulary."""
        return (
            f"class {self.name} {{\n"
            f"  operations {' '.join(self.operations)}\n"
            f"  object {self.object_kind}\n"
            f"  normalizer {NORMALIZER}\n"
            f"  attrs {SOURCE_ATTR}\n"
            f"  enforced_by {ENFORCED_BY}\n"
            f"}}\n"
        )

    def manifest_lines(self) -> list[str]:
        """One `map` line per operation, as example 05 writes them by hand. `[]` when the tool's own arguments do
        not carry the operation and the object (there is nothing for a `map` to select on)."""
        if self.operation_arg is None or self.object_arg is None:
            return []
        return [
            f"map {self.operation_arg}={op} {self.name} {op} @{{{self.object_arg}}} need" for op in self.operations
        ]


# --------------------------------------------------------------------------- the request of one access
def request_of(classes: tuple[DomainClass, ...] | list[DomainClass], access: Access) -> Access | None:
    """The domain request that this carrier access makes, or `None`. Pure: it reads only the access.

    The message is the access's context, read in the class's format. The operation field must hold one of the
    class's operations and the object field a non-empty string; anything else is not a request of this class.
    """
    if not classes or access.context is None or not access.context.has_value:
        return None
    for cls in classes:
        if access.action != cls.carrier:
            continue
        message = _parse(cls.fmt, access.context.value)
        if message is None:
            continue
        operation = message.get(cls.operation_field)
        target = message.get(cls.object_field)
        if not isinstance(operation, str) or operation not in cls.operations:
            continue
        if not isinstance(target, str) or not target:
            continue
        rest = [
            f"{key} {_show(value)}"
            for key, value in message.items()
            if key not in (cls.operation_field, cls.object_field) and value is not None
        ]
        context = Expr.of(", ".join(rest)) if rest else None
        return Access(access.where, f"{cls.name}::{operation}", Expr.of(target), context, access.when)
    return None


def _parse(fmt: str, data: object) -> dict | None:
    if isinstance(data, (bytes, bytearray)):
        try:
            data = bytes(data).decode("utf-8")
        except UnicodeDecodeError:
            return None
    if not isinstance(data, str):
        return None
    if fmt == "json-line":
        if not data.endswith("\n"):
            return None
    elif fmt != "json":
        return None
    try:
        message = json.loads(data)
    except ValueError:
        return None
    return message if isinstance(message, dict) else None


def _show(value: object) -> str:
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


# --------------------------------------------------------------------------- identify
_CACHE: "weakref.WeakKeyDictionary[Any, tuple[DomainClass, ...]]" = weakref.WeakKeyDictionary()


def identify(fn: object) -> tuple[DomainClass, ...]:
    """The domain classes of a tool, once per tool. Best effort: `()` when nothing is found or anything disagrees."""
    inner = _inner(fn)
    if inner is None:
        return ()
    found = _CACHE.get(inner)
    if found is None:
        try:
            found = _identify(fn, inner)
        except Exception:  # noqa: BLE001 - best effort: the basic accesses are asked as they are
            found = ()
        try:
            _CACHE[inner] = found
        except TypeError:  # pragma: no cover - a function can always be weakly referenced
            pass
    return found


def _inner(fn: object) -> types.FunctionType | None:
    """The plain function under decorators, bound methods and a tool object's `func`."""
    for _ in range(8):
        if isinstance(fn, types.MethodType):
            fn = fn.__func__
        elif isinstance(fn, types.FunctionType):
            try:
                inner = inspect.unwrap(fn)
            except ValueError:
                return fn
            if isinstance(inner, types.FunctionType) and inner is not fn:
                fn = inner
                continue
            return inner if isinstance(inner, types.FunctionType) else fn
        elif getattr(fn, "func", None) is not None and fn is not getattr(fn, "func"):
            fn = fn.func  # type: ignore[attr-defined]
        else:
            return None
    return None


@dataclass
class _Fr:
    """One function of the walk from the tool towards the code that sends."""

    fn: types.FunctionType
    node: ast.FunctionDef | ast.AsyncFunctionDef
    globals: dict
    closure: dict
    file: str
    line_offset: int
    up: "_Fr | None"
    bind: dict[str, str]  # a parameter of this function -> the name the caller passed, when it is a plain name
    env: dict[str, object]  # names known to hold an object (`self`, an argument that is a closure variable)
    alias: dict[str, str]  # `a = b` inside this function
    owner: type | None = None  # the class of `self`, when the function was reached as a method

    def line(self, node: ast.AST) -> int:
        return self.line_offset + getattr(node, "lineno", 1)

    def where(self, node: ast.AST) -> str:
        return f"{os.path.basename(self.file)}:{self.line(node)}"


@dataclass
class _Carrier:
    fr: _Fr
    call: ast.Call
    fmt: str
    fields: dict[str, str | None]  # key -> the plain name that is its value, if it is one
    message: ast.AST


def _identify(fn: object, inner: types.FunctionType) -> tuple[DomainClass, ...]:
    from . import specialize

    root = _frame(inner, None, {}, {}, specialize)
    if root is None:
        return ()
    carriers: list[_Carrier] = []
    _walk(root, carriers, set(), specialize, 0)
    out: list[DomainClass] = []
    for carrier in carriers:
        cls = _class_of(fn, inner, root, carrier)
        if cls is not None and all((cls.name, cls.operations) != (c.name, c.operations) for c in out):
            out.append(cls)
    names = [c.name for c in out]
    if len(set(names)) != len(names):  # two different classes of one name cannot both be declared
        return ()
    return tuple(out)


def _frame(fn: types.FunctionType, up: _Fr | None, bind: dict, env: dict, specialize: Any) -> _Fr | None:
    try:
        node, frame = specialize._function_ast(fn, depth=0)
    except (OSError, TypeError, SyntaxError, ValueError):
        return None
    alias: dict[str, str] = {}
    for stmt in ast.walk(node):
        if isinstance(stmt, ast.Assign) and isinstance(stmt.value, ast.Name):
            for target in stmt.targets:
                if isinstance(target, ast.Name):
                    alias[target.id] = stmt.value.id
    return _Fr(fn, node, frame.globals, frame.closure, frame.file, frame.line_offset, up, bind, env, alias)


# ---- walking the code the tool reaches
def _walk(fr: _Fr, carriers: list[_Carrier], seen: set, specialize: Any, depth: int) -> None:
    seen.add(fr.fn.__code__)
    for call in (n for n in ast.walk(fr.node) if isinstance(n, ast.Call)):
        found = _carrier(call, fr)
        if found is not None:
            carriers.append(found)
            continue
        if depth >= _MAX_DEPTH:
            continue
        target = _resolve(call.func, fr, specialize)
        bound_self = _MISSING
        if isinstance(target, types.MethodType):
            bound_self = target.__self__
            target = target.__func__
        if not isinstance(target, types.FunctionType) or not specialize._is_user_function(target):
            continue
        if target.__code__ in seen:
            continue
        callee = _frame(target, fr, {}, {}, specialize)
        if callee is None:
            continue
        params = [a.arg for a in (*callee.node.args.posonlyargs, *callee.node.args.args)]
        if bound_self is not _MISSING and params:
            callee.env[params[0]] = bound_self
            callee.owner = type(bound_self)
            params = params[1:]
        pairs = list(zip(params, call.args)) + [(k.arg, k.value) for k in call.keywords if k.arg]
        for param, expr in pairs:
            if isinstance(expr, ast.Name):
                callee.bind[param] = expr.id
            value = _resolve(expr, fr, specialize)
            if value is not _MISSING:
                callee.env[param] = value
        _walk(callee, carriers, seen, specialize, depth + 1)


def _resolve(expr: ast.AST, fr: _Fr, specialize: Any) -> object:
    """The object an expression names, found without running any code, or `_MISSING`."""
    if isinstance(expr, ast.Constant):
        return expr.value
    if isinstance(expr, ast.Name):
        for scope in (fr.env, fr.closure, fr.globals):
            if expr.id in scope:
                return scope[expr.id]
        return _MISSING
    if isinstance(expr, ast.Attribute):
        base = _resolve(expr.value, fr, specialize)
        if base is _MISSING:
            return _MISSING
        if isinstance(base, types.ModuleType):
            return getattr(base, expr.attr, _MISSING)
        if isinstance(base, type):
            try:
                return inspect.getattr_static(base, expr.attr)
            except AttributeError:
                return _MISSING
        return specialize._instance_attribute(base, expr.attr)
    return _MISSING


# ---- the carrier: a send of a message the code builds
def _carrier(call: ast.Call, fr: _Fr) -> _Carrier | None:
    if not (isinstance(call.func, ast.Attribute) and call.func.attr in _SENDS and call.args):
        return None
    terms = _terms(_value_of(call.args[0], fr), fr)
    if not terms or not _is_dumps(terms[0], fr):
        return None
    if len(terms) == 1:
        fmt = "json"
    elif len(terms) == 2 and _is_newline(terms[1]):
        fmt = "json-line"
    else:
        return None
    dumps = terms[0]
    assert isinstance(dumps, ast.Call)
    if not dumps.args:
        return None
    message = _value_of(dumps.args[0], fr)
    fields = _dict_fields(message)
    if not fields:
        return None
    return _Carrier(fr, call, fmt, fields, message)


def _value_of(expr: ast.AST, fr: _Fr) -> ast.AST:
    """A plain name is replaced by the expression last assigned to it in this function."""
    for _ in range(4):
        if not isinstance(expr, ast.Name):
            break
        last = None
        for stmt in ast.walk(fr.node):
            if isinstance(stmt, ast.Assign) and any(isinstance(t, ast.Name) and t.id == expr.id for t in stmt.targets):
                last = stmt.value
        if last is None:
            break
        expr = last
    return expr


def _terms(expr: ast.AST, fr: _Fr) -> list[ast.AST]:
    """`(json.dumps(x) + "\\n").encode()` -> `[json.dumps(x), "\\n"]`; `[]` for anything that is not a sum of parts."""
    if isinstance(expr, ast.Call) and isinstance(expr.func, ast.Attribute) and expr.func.attr == "encode":
        return _terms(_value_of(expr.func.value, fr), fr)
    if isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.Add):
        left, right = _terms(expr.left, fr), _terms(expr.right, fr)
        return left + right if left and right else []
    return [expr]


def _is_dumps(node: ast.AST, fr: _Fr) -> bool:
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    if isinstance(func, ast.Attribute) and func.attr == "dumps" and isinstance(func.value, ast.Name):
        return fr.globals.get(func.value.id, fr.closure.get(func.value.id)) is json
    if isinstance(func, ast.Name) and func.id == "dumps":
        return fr.globals.get("dumps", fr.closure.get("dumps")) is json.dumps
    return False


def _is_newline(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and node.value in ("\n", b"\n")


def _dict_fields(node: ast.AST) -> dict[str, str | None]:
    """The keys of a dict literal, or of `dict(key=value, ...)`, and the plain name each value is."""
    pairs: list[tuple[str, ast.AST]] = []
    if isinstance(node, ast.Dict):
        for key, value in zip(node.keys, node.values):
            if not (isinstance(key, ast.Constant) and isinstance(key.value, str)):
                return {}
            pairs.append((key.value, value))
    elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "dict" and not node.args:
        for kw in node.keywords:
            if kw.arg is None:
                return {}
            pairs.append((kw.arg, kw.value))
    else:
        return {}
    return {key: value.id if isinstance(value, ast.Name) else None for key, value in pairs}


# ---- following a value back to the tool's argument
def _trace(fr: _Fr, name: str) -> tuple[list[tuple[_Fr, str]], str | None]:
    """Every (function, local name) that holds the value of `name`, going up the calls, and the tool's argument
    it is, when it is a plain pass-through all the way."""
    names: list[tuple[_Fr, str]] = []
    for _ in range(2 * _MAX_DEPTH + 4):
        name = fr.alias.get(name, name)
        names.append((fr, name))
        if fr.up is None:
            params = {a.arg for a in (*fr.node.args.posonlyargs, *fr.node.args.args, *fr.node.args.kwonlyargs)}
            return names, name if name in params else None
        source = fr.bind.get(name)
        if source is None:
            return names, None
        fr, name = fr.up, source
    return names, None  # pragma: no cover


def _strings(value: object) -> list[str] | None:
    if isinstance(value, dict):
        value = list(value)
    if isinstance(value, (set, frozenset, list, tuple)) and value and all(isinstance(v, str) for v in value):
        return list(value)
    return None


def _checks(names: list[tuple[_Fr, str]], specialize: Any):
    """Yield (frame, test, compare, raises) for each `if`/`assert` whose test is one comparison of a name that holds
    the value, with the constant it is compared to resolved (`_MISSING` when it cannot be)."""
    for fr, name in names:
        for node in ast.walk(fr.node):
            if isinstance(node, ast.If):
                test, raises = node.test, any(isinstance(n, ast.Raise) for s in node.body for n in ast.walk(s))
            elif isinstance(node, ast.Assert):
                test, raises = node.test, False
            else:
                continue
            if not (isinstance(test, ast.Compare) and len(test.ops) == 1):
                continue
            if not (isinstance(test.left, ast.Name) and test.left.id == name):
                continue
            yield fr, node, test, raises, _resolve(test.comparators[0], fr, specialize)


def _operations_checked(names: list[tuple[_Fr, str]], specialize: Any) -> tuple[list[str], str] | None:
    """The fixed set the code checks this value against (`if x not in SET: raise`, `assert x in SET`), in the
    order of the code's literal when it is one, else sorted; with where it came from."""
    for fr, node, test, raises, value in _checks(names, specialize):
        op = test.ops[0]
        if not ((isinstance(op, ast.NotIn) and raises) or (isinstance(op, ast.In) and isinstance(node, ast.Assert))):
            continue
        comparator = test.comparators[0]
        values = _strings(value) if value is not _MISSING else None
        if values is None and isinstance(comparator, (ast.Set, ast.List, ast.Tuple, ast.Dict)):
            values = _literal(comparator)
        if values is None:
            continue
        ordered, where = _literal_order(comparator, fr, values, specialize)
        evidence = f"{where}; operation checked at {fr.where(node)}"
        return ordered, evidence
    return None


def _literal(node: ast.AST) -> list[str] | None:
    """The strings of a literal set, list, tuple, dict (its keys), or `frozenset(...)` of one, in written order."""
    if isinstance(node, (ast.Set, ast.List, ast.Tuple)):
        items = node.elts
    elif isinstance(node, ast.Dict):
        items = node.keys  # type: ignore[assignment]
    elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in ("frozenset", "set", "tuple", "list"):
        return _literal(node.args[0]) if len(node.args) == 1 else None
    else:
        return None
    if not items or not all(isinstance(i, ast.Constant) and isinstance(i.value, str) for i in items):
        return None
    return [i.value for i in items]  # type: ignore[union-attr]


_TREES: dict[str, ast.Module | None] = {}


def _module_tree(file: str) -> ast.Module | None:
    if file not in _TREES:
        try:
            with open(file, encoding="utf-8") as handle:
                _TREES[file] = ast.parse(handle.read())
        except (OSError, SyntaxError, ValueError):
            _TREES[file] = None
    return _TREES[file]


def _literal_order(comparator: ast.AST, fr: _Fr, values: list[str], specialize: Any) -> tuple[list[str], str]:
    """The operations in the order the code writes them, and where. A literal that disagrees with the value the
    name really has is not trusted: the values are then sorted."""
    if isinstance(comparator, ast.Name):
        tree = _module_tree(fr.file)
        if tree is not None and comparator.id in fr.globals and comparator.id not in fr.closure:
            for stmt in tree.body:
                targets = stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target] if isinstance(stmt, ast.AnnAssign) else []
                if any(isinstance(t, ast.Name) and t.id == comparator.id for t in targets):
                    written = _literal(stmt.value) if stmt.value is not None else None
                    where = f"{comparator.id} at {os.path.basename(fr.file)}:{stmt.lineno}"
                    if written is not None and sorted(set(written)) == sorted(set(values)):
                        return list(dict.fromkeys(written)), where
                    return sorted(values), where
        return sorted(values), f"{comparator.id} at {fr.where(comparator)}"
    written = _literal(comparator)
    if written is not None and sorted(set(written)) == sorted(set(values)):
        return list(dict.fromkeys(written)), f"the set written at {fr.where(comparator)}"
    return sorted(values), f"the set at {fr.where(comparator)}"


def _annotated(names: list[tuple[_Fr, str]]) -> tuple[list[str], str] | None:
    """`Literal["a", "b"]` or an `Enum` as the annotation of a parameter that holds the value."""
    for fr, name in names:
        try:
            hint = typing.get_type_hints(fr.fn).get(name)
        except Exception:  # noqa: BLE001 - an annotation that cannot be evaluated says nothing
            continue
        values: list[str] | None = None
        if typing.get_origin(hint) is typing.Literal:
            args = list(typing.get_args(hint))
            values = args if args and all(isinstance(a, str) for a in args) else None
        elif isinstance(hint, type) and issubclass(hint, enum.Enum):
            members = [m.value for m in hint]
            values = members if members and all(isinstance(m, str) for m in members) else None
        if values:
            return list(dict.fromkeys(values)), f"annotation of `{name}` in {fr.fn.__name__} at {fr.where(fr.node)}"
    return None


def _object_checked(names: list[tuple[_Fr, str]], specialize: Any) -> tuple[str, str] | None:
    """The one value the code allows for this field: `if x != CONSTANT: raise`."""
    for fr, node, test, raises, value in _checks(names, specialize):
        if raises and isinstance(test.ops[0], ast.NotEq) and isinstance(value, str) and value:
            comparator = test.comparators[0]
            label = comparator.id if isinstance(comparator, ast.Name) else repr(value)
            return value, f"object checked against {label} at {fr.where(node)}"
    return None


# ---- the parts of one class
_ID_KEY = re.compile(r"(?:^|_)id$|[a-z]Id$")


def _class_of(fn: object, inner: types.FunctionType, root: _Fr, carrier: _Carrier) -> DomainClass | None:
    from . import specialize

    fr = carrier.fr
    traces = {key: _trace(fr, name) for key, name in carrier.fields.items() if name is not None}

    # 3. the operation field: a key whose value the code checks against a fixed set
    candidates: dict[str, tuple[list[str], str]] = {}
    for key, (names, _arg) in traces.items():
        found = _operations_checked(names, specialize) or _annotated(names)
        if found is not None:
            candidates[key] = found
    if not candidates:
        return None
    hinted = [k for k in candidates if k.lower() in _OPERATION_HINTS]
    operation_field = (hinted or list(candidates))[0]
    operations, operations_evidence = candidates[operation_field]
    if not operations or not all(_OPERATION.match(op) for op in operations):
        return None

    # 4. the object field: an identifier key that the code checks, or the only identifier key
    ids = [k for k in carrier.fields if k != operation_field and _ID_KEY.search(k) and k in traces]
    checked = {k: _object_checked(traces[k][0], specialize) for k in ids}
    chosen = [k for k in ids if checked[k] is not None] or ids
    if len(chosen) != 1:
        return None
    object_field = chosen[0]
    object_value, object_evidence = checked[object_field] or (None, f"the only identifier field of the message, `{object_field}`")
    kind = re.sub(r"(?:^|_)id$|(?<=[a-z])Id$", "", object_field).lower()
    kind = kind if _NAME.match(kind) else "object" if object_field.lower() == "id" else ""
    if not kind:
        return None

    # 7. the tool's arguments that flow into the two fields
    operation_arg = traces[operation_field][1]
    object_arg = traces[object_field][1]

    # 8. prose that names an operation the code does not have
    docs = _docstrings(root, carrier)
    if _prose_disagrees(docs, operations):
        return None

    # the confirmation, and the endpoint it shows
    endpoint = _confirm(fn, inner, carrier, operations, operation_field, operation_arg, object_field, object_arg, object_value)
    if endpoint is None:
        return None

    # 5. the name: identifiers first, prose last
    named = _name(root, carrier, endpoint, docs)
    if named is None:
        return None
    name, name_evidence = named

    # 6. the reason and the evidence
    reason = _reason(inner, carrier, docs, name, kind)
    evidence = [
        *operations_evidence.split("; "),
        f"message built at {fr.where(carrier.message)} ({carrier.fmt}) and sent at {fr.where(carrier.call)}",
        object_evidence,
        name_evidence,
        *_value_notes(carrier, operation_field, object_field, traces),
    ]
    return DomainClass(
        name=name,
        operations=tuple(operations),
        object_kind=kind,
        carrier="net::send",
        fmt=carrier.fmt,
        operation_field=operation_field,
        object_field=object_field,
        operation_arg=operation_arg,
        object_arg=object_arg,
        reason=reason,
        evidence=tuple(evidence),
    )


# ---- docstrings and prose
def _docstrings(root: _Fr, carrier: _Carrier) -> list[tuple[str, str]]:
    """(owner, text) for the tool, each function from the tool to the sender, and the class of the sender."""
    out: list[tuple[str, str]] = []
    fr: _Fr | None = carrier.fr
    chain: list[_Fr] = []
    while fr is not None:
        chain.append(fr)
        fr = fr.up
    for fr in reversed(chain):
        doc = inspect.getdoc(fr.fn)
        if doc:
            out.append((fr.fn.__qualname__, doc))
    owner = _owner(carrier.fr)
    if owner is not None:
        doc = inspect.getdoc(owner)
        if doc:
            out.append((owner.__name__, doc))
    return out


def _owner(fr: _Fr) -> type | None:
    """The class whose method this is: the type of `self` when the function was reached as a method."""
    return fr.owner


_LISTED = re.compile(r"(?i)\b(?:operations?|commands?|actions?)\b\s*(?:are|include|includes|:)\s*([^.\n]*)")
_NOT_NAMES = frozenset({"none", "all", "any", "etc", "see", "below", "above", "listed", "supported"})


def _prose_disagrees(docs: list[tuple[str, str]], operations: list[str]) -> bool:
    """A docstring that lists operations (`Operations: inspect, start, flush`) names one the code does not have."""
    for _owner_name, text in docs:
        for listed in _LISTED.findall(text):
            for token in re.split(r",|/|\bor\b|\band\b", listed):
                token = token.strip().strip("`'\"")
                if _OPERATION.match(token) and len(token) > 1 and token not in _NOT_NAMES and token not in operations:
                    return True
    return False


def _reason(inner: types.FunctionType, carrier: _Carrier, docs: list[tuple[str, str]], name: str, kind: str) -> str:
    """The tool's own docstring, else the nearest one to the sender; one line."""
    tool_doc = inspect.getdoc(inner)
    texts = ([tool_doc] if tool_doc else []) + [d for _o, d in reversed(docs)]
    if texts:
        return " ".join(re.split(r"\n\s*\n", texts[0].strip())[0].split())
    return f"Send one {name} command to a {kind}."


def _value_notes(carrier: _Carrier, operation_field: str, object_field: str, traces: dict) -> list[str]:
    """What the other fields mean for an operation: `if operation == "calibrate": value = _bounded_number(value,
    "calibration offset", -10.0, 10.0)` says that `value` is a calibration offset between -10 and 10."""
    fr = carrier.fr
    op_names = {name for f, name in traces.get(operation_field, ([], None))[0] if f is fr}
    values = {
        field: name
        for field, name in carrier.fields.items()
        if field not in (operation_field, object_field) and name is not None
    }
    notes: list[str] = []
    for node in ast.walk(fr.node):
        if not isinstance(node, ast.If):
            continue
        test = node.test
        if not (isinstance(test, ast.Compare) and len(test.ops) == 1 and isinstance(test.left, ast.Name)):
            continue
        if test.left.id not in op_names:
            continue
        ops: list[str] = []
        comparator = test.comparators[0]
        if isinstance(test.ops[0], ast.Eq) and isinstance(comparator, ast.Constant) and isinstance(comparator.value, str):
            ops = [comparator.value]
        elif isinstance(test.ops[0], ast.In):
            ops = _literal(comparator) or []
        if not ops:
            continue
        for call in (n for stmt in node.body for n in ast.walk(stmt) if isinstance(n, ast.Call)):
            plain = [a for a in call.args if isinstance(a, ast.Name)]
            labels = [a.value for a in call.args if isinstance(a, ast.Constant) and isinstance(a.value, str)]
            numbers: list[float] = []
            for a in call.args:
                try:
                    v = ast.literal_eval(a)
                except (ValueError, SyntaxError):
                    continue
                if isinstance(v, (int, float)) and not isinstance(v, bool):
                    numbers.append(float(v))
            field = next((f for f, name in values.items() if any(p.id == name for p in plain)), None)
            if field is None or not labels:
                continue
            span = f", between {numbers[0]:g} and {numbers[1]:g}" if len(numbers) >= 2 else ""
            notes.append(f"{'/'.join(ops)}: `{field}` is a {labels[0]}{span} ({fr.where(call)})")
    return notes


# ---- the name
def _words(identifier: str) -> list[str]:
    return [w.lower() for w in re.findall(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+", identifier)]


def _head(identifier: str) -> str | None:
    """The last word of an identifier that is not generic (`PumpSocketAdapter` -> `pump`)."""
    kept = [w for w in _words(identifier) if w not in _GENERIC and not w.isdigit()]
    return kept[-1] if kept else None


def _name(root: _Fr, carrier: _Carrier, endpoint: str | None, docs: list[tuple[str, str]]) -> tuple[str, str] | None:
    """The class name from identifiers first (the sender's class, the socket's file, the tool, the sender), prose last."""
    owner = _owner(carrier.fr)
    options: list[tuple[str, str]] = []
    if owner is not None:
        options.append((owner.__name__, f"name from the class {owner.__name__}"))
    if endpoint and endpoint.startswith("unix:"):
        stem = os.path.basename(endpoint[len("unix:"):]).split(".")[0]
        options.append((stem, f"name from the socket file `{os.path.basename(endpoint[5:])}`"))
    options.append((root.fn.__name__, f"name from the tool `{root.fn.__name__}`"))
    options.append((carrier.fr.fn.__name__, f"name from the function `{carrier.fr.fn.__name__}`"))
    for text, why in options:
        head = _head(text)
        if head is not None and _NAME.match(head) and head not in VOCAB:
            return head, why
    for owner_name, text in docs:
        sentence = re.split(r"(?<=[.!?])\s", " ".join(text.split()))[0]
        words = [w for w in re.findall(r"[A-Za-z]+", sentence.lower()) if w not in _STOP and w not in _GENERIC]
        if words and _NAME.match(words[-1]) and words[-1] not in VOCAB:
            return words[-1], f"name from the prose of the docstring of {owner_name}"
    return None


# ---- the confirmation
def _confirm(
    fn: object,
    inner: types.FunctionType,
    carrier: _Carrier,
    operations: list[str],
    operation_field: str,
    operation_arg: str | None,
    object_field: str,
    object_arg: str | None,
    object_value: str | None,
) -> str | None:
    """Analyse the tool once with placeholder arguments: the carrier must exist and its message must carry the
    placeholders in the operation and object fields. Returns the endpoint of the carrier, or `None`.

    The placeholders are the first operation and the one value the code accepts for the object; the other
    arguments are left to their defaults, else tried as `None`, a number and a text.
    """
    from .specialize import analyse

    try:
        signature = inspect.signature(inner)
    except (TypeError, ValueError):
        return None
    marker = "x-object" if object_value is None else object_value
    line = carrier.fr.line(carrier.call)
    base = os.path.basename(carrier.fr.file)
    for operation in operations:
        for filler in (None, 1.0, "x"):
            args: dict[str, object] = {}
            for name, param in signature.parameters.items():
                if name == operation_arg:
                    args[name] = operation
                elif name == object_arg:
                    args[name] = marker
                elif param.default is inspect.Parameter.empty and param.kind not in (param.VAR_POSITIONAL, param.VAR_KEYWORD):
                    args[name] = filler
            try:
                S = analyse(fn, args, {})
            except Exception:  # noqa: BLE001 - this placeholder does not work: try the next
                continue
            for access in S.accesses:
                site = access.where.site
                if access.action != "net::send" or site.line != line or os.path.basename(site.file) != base:
                    continue
                message = _parse(carrier.fmt, access.context.value) if access.context is not None and access.context.has_value else None
                if message is None:
                    continue
                if operation_arg is not None and message.get(operation_field) != operation:
                    return None  # the argument does not reach the field: the names disagree
                if message.get(operation_field) not in operations:
                    return None
                if (object_arg is not None or object_value is not None) and message.get(object_field) != marker:
                    return None
                return str(access.resource.value) if access.resource.has_value else ""
    return None
