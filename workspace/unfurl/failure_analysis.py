"""What the analysis missed: an optional check outside the loop (DESIGN.md decision 16).

The analysis must find every access, named or of the class `unknown`. A miss is a bug in our implementation. The loop
has no enforcer: it places stops only at the records the analysis found. This module is the optional failure analysis
the user asked for ("the enforcer is optional module to check where our analysis fell short"). It runs the audit-hook
monitor in recording mode around one call, then compares what the hooks saw with what the call performed:

```python
call = Call(fn, args, who=..., judge=..., answerer=..., store=...)
with watching(call) as watch:
    outcome = call.run()
for m in watch.missed:
    print(m.op, "-", m.reason)
```

It never refuses anything and never changes the outcome: the monitor runs with `enforce=False`, and nothing here
touches the call's results.

What counts as seen: an observed operation that is not internal (imports, bytecode caches, the device files of
`vocab.INTERNAL_DEVICES`), as the monitor reports it. What counts as covered, for an observed `class::operation object`:
- a performed record of the same class and operation on the same canonical object. A `file::write` record covers the
  observed open for writing of that file, and so on: the monitor's own operations are the same words;
- for `file::delete` and `file::list` of something under a folder: a `file::delete` record of that folder (deleting a
  tree deletes its contents; `MonitorRun.permits` says the same);
- for `code::exec`: any performed `code::exec` record (the monitor names the code `<dynamic>`, the analysis names a source);
- an `unknown::call` or `unknown::code` record does **not** cover anything. It says the analysis could not name the
  access, which is what a miss is. The reason says so, and names the unknown records.

The check is by class, operation and object, not by place or time: the monitor does not know the line, and the same
operation twice is one operation.
"""

from __future__ import annotations

import contextvars
import os
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field

from . import vocab
from .engine import Call, Outcome
from .monitor import Monitor, MonitorRun
from .records import Access, Result

__all__ = ["Missed", "Watch", "watching", "missed"]


@dataclass(frozen=True, slots=True)
class Missed:
    """One operation the audit hooks saw that no performed record accounts for."""

    op: vocab.Op  # what the audit hooks saw
    reason: str  # "no record", "a record for another object", ...

    def __str__(self) -> str:
        return f"{self.op}: {self.reason}"


@dataclass
class Watch:
    """What `watching` yields: the monitor's run while the block is open, and the answer once it has closed."""

    run: MonitorRun
    #: The operations the hooks saw that are not internal, in order, each once.
    observed: list[vocab.Op] = field(default_factory=list)
    #: Set when the block closes: what `missed(observed, outcome.performed)` says.
    missed: list[Missed] = field(default_factory=list)


class _Outside:
    """A part of the engine (the judge, the answerer, the session store) used outside the watched context.

    The monitor watches one context. The judge runs the `cedar` program and makes folders of its own; the store keeps
    files. Those are the engine's accesses, not the tool's, so they must not be seen. A call into one of these runs
    in an empty context, in which no monitor is active.
    """

    def __init__(self, inner: object) -> None:
        self._inner = inner

    def __getattr__(self, name: str) -> object:
        target = getattr(self._inner, name)
        if not callable(target):
            return target

        def outside(*args: object, **kwargs: object) -> object:
            return contextvars.Context().run(target, *args, **kwargs)

        return outside


@contextmanager
def watching(target: Call | Outcome) -> Iterator[Watch]:
    """Record what the audit hooks see while the block runs, and compare it with what the call performed.

    `target` is a `Call` (the usual case) or its `Outcome`. With a `Call`:
    - it is begun first if it has not begun, outside the watch, so that deciding before the run is not watched;
    - its judge, answerer and store are used outside the watch while the block is open, and put back afterwards.
    With an `Outcome` alone (`call.outcome`) none of that can be done: whatever the engine itself does inside the block
    is seen too, and shows up as missed. The session store's own files are the exception: the store always writes
    them outside any watched context (DESIGN.md decision 41).

    The block should run the call (`call.run()`). On exit, `Watch.missed` is set from `Outcome.performed`. The
    monitor only records (`enforce=False`); nothing is refused and the outcome is not touched.
    """
    call = target if isinstance(target, Call) else None
    outcome = target.outcome if isinstance(target, Call) else target
    saved: dict[str, object] = {}
    if call is not None:
        if not getattr(call, "_begun", True):
            call.begin()
        for name in ("judge", "answerer", "store"):
            saved[name] = getattr(call.decisions, name)
            setattr(call.decisions, name, _Outside(saved[name]))
    try:
        with Monitor().activate((), enforce=False) as run:
            watch = Watch(run)
            try:
                yield watch
            finally:
                seen = [i.op for i in run.observed if i.op is not None and not i.internal]
                watch.observed = list(dict.fromkeys(seen))
    finally:
        if call is not None:
            for name, value in saved.items():
                setattr(call.decisions, name, value)
    watch.missed = missed(watch.observed, outcome.performed)


def _canonical(access: Access) -> tuple[str, str, str] | None:
    """`(class, operation, canonical object)` of a performed record, or None when it names nothing."""
    if not access.resource.has_value:
        return None
    raw = access.resource.value
    try:
        return access.cls, access.op, vocab.normalize_object(access.cls, raw, follow=access.follow)
    except (ValueError, TypeError, OSError):
        return access.cls, access.op, str(raw)


def missed(observed: Sequence[vocab.Op], performed: Sequence[tuple[Access, Result, str]]) -> list[Missed]:
    """The observed operations that no performed record covers, in order, each once.

    `observed` are what the audit hooks saw (internal ones already left out); `performed` is `Outcome.performed`.
    See the module docstring for what covers what. The reason is one of
    - `"no record"`: no performed record of that class at all, and no unknown record;
    - `"a record for another object"`: records of that class and operation exist, none for this object;
    - `"a record for another operation"`: records of that class exist, none with this operation;
    - `"only an unknown record: ..."`: the analysis recorded code it could not follow (it names them) and nothing
      that names this operation.
    """
    named: set[tuple[str, str, str]] = set()
    deleted_trees: list[str] = []
    unknown: list[str] = []
    for access, _result, _by in performed:
        if access.cls == "unknown":
            unknown.append(f"{access.action} {access.resource}")
            continue
        key = _canonical(access)
        if key is None:
            continue
        named.add(key)
        if key[:2] == ("file", "delete"):
            deleted_trees.append(key[2].rstrip(os.sep) + os.sep)
    out: list[Missed] = []
    for op in dict.fromkeys(observed):
        key = (op.cls, op.op, op.obj)
        if key in named:
            continue
        if op.cls == "file" and op.op in ("delete", "list") and (op.obj + os.sep).startswith(tuple(deleted_trees)):
            continue
        if op.cls == "code" and op.op == "exec" and any(k[:2] == ("code", "exec") for k in named):
            continue
        same_op = any(k[:2] == (op.cls, op.op) for k in named)
        same_class = any(k[0] == op.cls for k in named)
        if same_op:
            reason = "a record for another object"
        elif same_class:
            reason = "a record for another operation"
        else:
            reason = "no record"
        if unknown:  # an unknown record is the analysis saying it could not name the access
            reason = "only an unknown record: " + ", ".join(unknown) if reason == "no record" else f"{reason}, and unknown: {', '.join(unknown)}"
        out.append(Missed(op, reason))
    return out
