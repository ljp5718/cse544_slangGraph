"""Abstract values used while propagating a call's inputs through tool code.

The analyzer never runs the tool. It walks the code with two kinds of value:

- `Known(value)`: the real Python value, because it follows from the call's
  arguments, constants in the code, or a resource that has been unfurled.
- `Unknown(deps, why)`: a value we cannot have yet. `deps` are the ids of the
  resource accesses whose results it depends on.

Both carry an `origin`: where the value came from. An origin is a set whose
members are `"arg:<name>"` for a tool argument, or the id of a resource node
whose content the value was computed from. A value with an empty origin comes
from the tool's own code. Origins are what later tells us who chose an object.

A `Handle` is what an opening call returns (an open file, a database
connection). It is wrapped in `Known` so that method calls on it can be mapped
back to the resource.
"""

from __future__ import annotations

from dataclasses import dataclass, field

Origin = frozenset  # of "arg:<name>" strings and resource node ids

NO_ORIGIN: frozenset = frozenset()


@dataclass(frozen=True, slots=True)
class Known:
    """A value the analyzer has in hand."""

    value: object
    origin: frozenset = NO_ORIGIN
    #: The items of a list or tuple display, one `Value` each, when every item is known.
    #: The `origin` of the whole list is the union of theirs; this keeps them apart, so that
    #: `["/bin/echo", who]` can say the program was chosen by the tool and only `who` by the caller.
    #: It is not compared and not copied: any value derived from the list has `parts=None`.
    parts: tuple | None = field(default=None, compare=False, repr=False)

    def __repr__(self) -> str:
        text = repr(self.value)
        return f"Known({text if len(text) <= 60 else text[:57] + '...'})"


@dataclass(frozen=True, slots=True)
class Unknown:
    """A value that is not available before the call runs.

    `deps` holds the ids of resource nodes whose results this value was
    computed from. An empty set means the value is unknown for another reason,
    given in `why` (an unsupported construct, a library call we do not model).
    """

    deps: frozenset[int] = frozenset()
    why: str = ""
    origin: frozenset = NO_ORIGIN
    #: The type of the value when that much is known (for example a `Path` built from an unknown string).
    of: type | None = None
    #: The items of a list or tuple when only some of them are unknown.
    parts: tuple | None = field(default=None, compare=False, repr=False)

    def __repr__(self) -> str:
        inner = ", ".join(str(d) for d in sorted(self.deps))
        return f"Unknown({{{inner}}}{', ' + self.why if self.why else ''})"


Value = Known | Unknown


@dataclass(frozen=True, slots=True)
class Handle:
    """An open resource held by the tool: the result of `open`, `connect` and the like."""

    node: int
    cls: str
    obj: str | None
    mode: str = ""


def is_handle(value: Value) -> bool:
    return isinstance(value, Known) and isinstance(value.value, Handle)


def deps_of(*values: Value) -> frozenset[int]:
    """Union of the not-yet-read resource nodes that any of the given values depend on."""
    out: set[int] = set()
    for value in values:
        if isinstance(value, Unknown):
            out |= value.deps
        elif isinstance(value, Known) and isinstance(value.value, Handle):
            out.add(value.value.node)
    return frozenset(out)


def origin_of(*values: Value) -> frozenset:
    """Union of the origins of the given values."""
    out: set = set()
    for value in values:
        out |= value.origin
    return frozenset(out)


def plain(*values: Value) -> bool:
    """True when every value is `Known` and none is a `Handle`."""
    return all(
        isinstance(v, Known) and not isinstance(v.value, Handle) for v in values
    )


def unknown_from(
    *values: Value, why: str = "", of: type | None = None, parts: tuple | None = None
) -> Unknown:
    """An `Unknown` that depends on everything the given values depend on."""
    return Unknown(deps_of(*values), why, origin_of(*values), of, parts)
