"""The execution plane: it performs every access, and nothing else does.

Specification: docs/implementation-plan.md §2.5 (R5, R7), §2.7, §2.10 and §7.

It owns `known`: the result of every access performed so far. It works on real calls, in the tool's own order
(program order), and it never decides anything: it asks the decision plane through two messages,
`peer.reached(access)` (the tool is at this access: may it go on? it raises `Refused` on a no) and
`peer.result(access, result)` (this access was performed). The decision plane tells it one thing: `refuse` (perform
nothing more). Nothing is performed ahead of the tool (DESIGN.md decision 39): every access is performed when the
tool reaches it.

The tool runs as its twin (twin.py): every call goes through `Execution.at` with the place of the call. A place that
the analysis did not list is never checked: the call is made and its value returned. A place that it did list is
stopped at, and the stop is, in order: raise `Refused` if the call was refused; read a script a shell is given; ask
`reached`; perform a repeatable read itself and hand the tool a pinned copy, or let the tool's own call run; record
the result.

Programs (loop.md §10). A call that starts a program and waits for it (`subprocess.run`, `os.system`, ...) is emulated
with the stepper (`programs.Stepper`): each system call of the program that names something outside is a record
decided at the hold, and the environment it gets is decided before it starts. A call the stepper cannot emulate runs as
itself, with the defect `not stepped: <reason>`, and the program is decided as a whole. A shell that is given a script
(`sh script`) runs the pinned copy: the stop reads the script once, with permission, and puts its bytes in a sealed
memory file that the shell is given in place of the path (`scripts.pinned_path`). The records of the script that the
analysis found (`After(<the exec>)` in `when`) are marked performed once the program has returned.
"""

from __future__ import annotations

import inspect
import os
import subprocess
import sys
import types
from collections.abc import Callable, Mapping
from contextlib import ExitStack
from dataclasses import dataclass, replace

from . import catalog, hold, programs, records, scripts, specialize, twin
from .records import (
    Access, After, Analysis, Expr, LiveCall, Refused, Result, Site, Where, handle_of, holds, is_read, pruned,
)
from .values import Known
from .vocab import INTERNAL_DEVICES, normalize_object

__all__ = ["Execution"]

_UNKNOWN_CALL = "unknown::call"
_UNKNOWN_CODE = "unknown::code"


class _Pass:
    """The pass counter of one loop that is running."""

    __slots__ = ("n",)

    def __init__(self) -> None:
        self.n = 0


@dataclass(frozen=True, slots=True)
class _Real:
    """One access the call really makes, named from its real arguments. `name` is `None` when the object cannot be
    named from the call (a connection, a socket): the record's name stands for it."""

    action: str
    name: str | None
    role: str = ""
    #: `False` for an entry action: the last part of the path is not followed (decision 40).
    follow: bool = True
    #: The path as the call gives it, for a file or a database: walked once at the stop (decision 40). `None` otherwise.
    raw: object = None
    #: Where this access is among the catalogue's accesses of the call (`Sink.through` takes its holds in that order).
    index: int = -1


#: How many times a stop walks and decides again when what a path leads to keeps changing under it (decision 40).
_ATTEMPTS = 3


#: What a shell's open of the pinned copy of a script is named, once its symlinks are resolved: a read that is never
#: asked about, because the script was read with permission (`scripts.pinned_path` makes it a `memfd` called this).
_PINNED_NAME = "/memfd:unfurl-pinned-script (deleted)"


def by_program(access: Access, S: Analysis) -> Where | None:
    """The exec this record is performed by, when it is a record of a program or script that a tool runs: the access
    its `when` is `After`. Such a record names the program's own place (a script, a system call), not one in the tool."""
    for req in access.when:
        if isinstance(req, After):
            opener = S.item(req.access)
            if isinstance(opener, Access) and opener.action == "proc::exec":
                return req.access
    return None


class _Index:
    """What `Execution.at` asks of `S` on every call, computed once per analysis."""

    __slots__ = ("places", "files", "prefixes", "at", "by_where")

    def __init__(self, S: Analysis) -> None:
        self.places: set[tuple[Site, tuple[Site, ...]]] = set()
        self.files: dict[twin.SITE, set[str]] = {}
        self.prefixes: set[tuple[Site, ...]] = set()
        self.at: dict[tuple[Site, tuple[Site, ...]], list[Access]] = {}
        for access in S.accesses:
            if by_program(access, S) is not None:
                continue  # a record of a script: its site is in the script, not in the tool
            site, via = access.where.site, access.where.via
            self.at.setdefault((site, via), []).append(access)
            if access.action != _UNKNOWN_CODE:
                self.places.add((site, via))
            for known in (site, *via):
                self.files.setdefault((known.line, known.col, known.end_line, known.end_col), set()).add(known.file)
            for depth in range(1, len(via) + 1):
                self.prefixes.add(via[:depth])


class _Loop:
    """What `loop(KEY)` gives for one `for` or `while` statement: the pass counter of the loop, kept on the call's
    stack from the first pass until the statement is left (an `else` clause still sees the last pass)."""

    def __init__(self, owner: "Execution") -> None:
        self.owner = owner
        self.counter = _Pass()
        self.pushed = False

    def _push(self) -> None:
        if not self.pushed:
            self.pushed = True
            self.owner._passes.append(self.counter)

    def __enter__(self) -> "_Loop":
        return self

    def __exit__(self, *exc: object) -> bool:
        if self.pushed:
            self.owner._drop(self.counter)
            self.pushed = False
        return False

    def each(self, iterable: object) -> object:
        iterator = iter(iterable)  # type: ignore[call-overload]
        return self._each(iterator)

    def _each(self, iterator: object):
        self._push()
        for item in iterator:  # type: ignore[attr-defined]
            self.counter.n += 1
            yield item

    def aeach(self, iterable: object) -> object:
        iterator = iterable.__aiter__()  # type: ignore[attr-defined]
        return self._aeach(iterator)

    async def _aeach(self, iterator: object):
        self._push()
        async for item in iterator:  # type: ignore[attr-defined]
            self.counter.n += 1
            yield item

    def tick(self) -> bool:
        """A `while` is about to test its condition: that is the next pass."""
        self._push()
        self.counter.n += 1
        return True


class Performed(list):
    """Every access performed, in order: `(access, result, by)`. When `sink` is set, each entry is also handed to it
    the moment it is appended, so that it reaches the disk at once (DESIGN.md decision 41). The stepper of a program
    appends to the same list, by `program <argv[0]>`."""

    def __init__(self) -> None:
        super().__init__()
        self.sink: Callable[[tuple[Access, Result, str]], None] | None = None

    def append(self, entry: tuple[Access, Result, str]) -> None:  # type: ignore[override]
        super().append(entry)
        if self.sink is not None:
            self.sink(entry)


class Execution:
    """The execution plane of one call."""

    def __init__(self, loop: object) -> None:
        #: The decision plane's side of the two messages: `reached(access)` and `result(access, result)`.
        self.peer = loop
        #: The result of every access performed so far, by `where`. Read by the analysis.
        self.known: dict[Where, Result] = {}
        #: Every access performed, in the order it was performed: (access, result, by whom: "engine" or "tool").
        #: The engine performs reads only, at the tool's own place; every write here was performed by the tool
        #: itself (R5).
        self.performed: Performed = Performed()
        #: Set once the call is refused: from then on every stop raises it again and performs nothing.
        self.refused: Refused | None = None
        #: What did not go as forecast (D6): a real access that differs from its record, a record that was not made,
        #: a write reached while an earlier access was neither performed nor pruned.
        self.defects: list[str] = []
        #: Calls on paths that were made by name, after a last check, because the catalogue cannot make them through
        #: what the stop holds (decision 40's limit): `"<function>: <paths>"`.
        self.by_name: list[str] = []
        self._S = Analysis(())
        self._index: _Index | None = None
        self._passes: list[_Pass] = []
        self._via: list[Site] = []

    # ------------------------------------------------------------------ the analysis, as the loop publishes it
    @property
    def S(self) -> Analysis:
        return self._S

    @S.setter
    def S(self, value: Analysis) -> None:
        self._S = value
        self._index = None

    def _indexed(self) -> _Index:
        if self._index is None:
            self._index = _Index(self._S)
        return self._index

    # ------------------------------------------------------------------ the message from the decision plane
    def refuse(self, reason: Refused) -> None:
        """The call is refused: perform nothing more."""
        if self.refused is None:
            self.refused = reason

    # ------------------------------------------------------------------ running the tool
    def run(self, fn: object, args: Mapping[str, object]) -> object:
        """Run the tool as its twin with this execution as the current call. For an `async def` tool the result is a
        coroutine to await: the call is current for the length of that coroutine."""
        unwrapped = twin._inner(fn)
        if unwrapped.__code__.co_flags & inspect.CO_COROUTINE:
            return self._run_async(fn, args)
        token = twin.CURRENT.set(self)
        try:
            with twin.running_as_twin(fn):
                return fn(**args)  # type: ignore[operator]
        finally:
            twin.CURRENT.reset(token)

    async def _run_async(self, fn: object, args: Mapping[str, object]) -> object:
        token = twin.CURRENT.set(self)
        try:
            with twin.running_as_twin(fn):
                return await fn(**args)  # type: ignore[operator,misc]
        finally:
            twin.CURRENT.reset(token)

    # ------------------------------------------------------------------ passes
    def _drop(self, counter: _Pass) -> None:
        for position in range(len(self._passes) - 1, -1, -1):
            if self._passes[position] is counter:
                del self._passes[position]
                return

    def loop(self, key: twin.SITE) -> _Loop:
        return _Loop(self)

    def each(self, key: twin.SITE, iterable: object) -> object:
        """A comprehension's iterable: a generator that puts a pass counter on the stack on its first `next` and takes
        it off when it is exhausted or closed."""
        iterator = iter(iterable)  # type: ignore[call-overload]
        return self._each(iterator)

    def _each(self, iterator: object):
        counter = _Pass()
        self._passes.append(counter)
        try:
            for item in iterator:  # type: ignore[attr-defined]
                counter.n += 1
                yield item
        finally:
            self._drop(counter)

    def aeach(self, key: twin.SITE, iterable: object) -> object:
        iterator = iterable.__aiter__()  # type: ignore[attr-defined]
        return self._aeach(iterator)

    async def _aeach(self, iterator: object):
        counter = _Pass()
        self._passes.append(counter)
        try:
            async for item in iterator:  # type: ignore[attr-defined]
                counter.n += 1
                yield item
        finally:
            self._drop(counter)

    # ------------------------------------------------------------------ the stop
    def at(self, key: twin.SITE, fn, /, *args, **kwargs):  # noqa: ANN001, ANN002, ANN003, ANN201
        """The tool is about to call `fn(*args, **kwargs)` at the place `key`."""
        if self.refused is not None:
            raise self.refused  # R5, §2.7: nothing more is performed, not even in an `except` or `finally`
        index = self._indexed()
        site = self._site_of(key, index)
        via = tuple(self._via)
        if site is None or (site, via) not in index.places:
            return self._beyond(site, via, index, fn, args, kwargs)
        return self._stop(site, via, index, fn, args, kwargs)

    def _site_of(self, key: twin.SITE, index: _Index) -> Site | None:
        """The `Site` of the analysis that has this position. `None` if no item of `S` mentions it."""
        files = index.files.get(key)
        if not files:
            return None
        if len(files) > 1:  # the same position in two files: the code that is running tells which
            frame = sys._getframe(3).f_code.co_filename
            same = [f for f in files if os.path.realpath(f) == os.path.realpath(frame)]
            files = set(same) if same else files
        return Site(sorted(files)[0], *key)

    def _beyond(self, site, via, index, fn, args, kwargs):  # noqa: ANN001, ANN201
        """A call at a place that carries no access: pass it through, or follow it into a helper the analysis walked."""
        if site is not None and (*via, site) in index.prefixes:
            target, given = self._walked(fn, args)
            if target is not None:
                return self._enter(site, target, given, kwargs)
        return fn(*args, **kwargs)

    @staticmethod
    def _walked(fn, args):  # noqa: ANN001, ANN205
        """The function to follow and the arguments to give it, for a helper: a plain function of the tool's own code,
        or a bound method of a user class (the instance is its first argument)."""
        if isinstance(fn, types.MethodType) and specialize._is_user_function(fn.__func__):
            return fn.__func__, (fn.__self__, *args)
        if specialize._is_user_function(fn):
            return fn, args
        return None, args

    def _enter(self, site: Site, target, args, kwargs):  # noqa: ANN001, ANN201
        """Run a helper as its twin, with the call site on `via` (a function defined inside the tool already is one)."""
        with ExitStack() as stack:
            try:
                stack.enter_context(twin.running_as_twin(target))
            except twin.TwinError as exc:
                # The analysis walked this helper and decided its accesses, but its stops cannot be made.
                reason = f"cannot stop inside {target.__qualname__}: {exc}"
                self.defects.append(reason)
                self.refuse(Refused(reason))
                raise self.refused from None  # type: ignore[misc]
            self._via.append(site)
            stack.callback(self._via.pop)
            return target(*args, **kwargs)

    # ---- what the call really does
    @staticmethod
    def _real(fn, args, kwargs):  # noqa: ANN001, ANN205
        """The sink for the call and the accesses it makes, named from its real arguments."""
        live = LiveCall(fn, tuple(args), dict(kwargs))
        try:
            found = catalog.live_sink(live)
            accesses = found[0].accesses(found[1]) if found is not None else None
        except Exception:  # noqa: BLE001 - arguments the catalogue cannot read: an unknown call
            return None, [_Real(_UNKNOWN_CALL, _full_name(fn))], 0
        if found is None or accesses is None:
            return None, [_Real(_UNKNOWN_CALL, _full_name(fn))], 0
        out: list[_Real] = []
        for position, access in enumerate(accesses):
            raw = access.obj
            name: str | None = None
            if isinstance(raw, Known):
                try:
                    name = normalize_object(access.cls, raw.value, follow=access.follow)
                except (ValueError, TypeError):
                    name = None
            if access.cls == "file" and (access.op, name) in INTERNAL_DEVICES:
                continue  # the same rule as the analysis: these devices are not outside resources
            if access.cls == "db" and name == ":memory:":
                continue
            path = raw.value if isinstance(raw, Known) and access.cls in ("file", "db") else None
            if not isinstance(path, (str, bytes, os.PathLike)):
                path = None
            out.append(_Real(f"{access.cls}::{access.op}", name, access.role, access.follow, path, position))
        return found[0], out, len(accesses)

    def _stop(self, site, via, index, fn, args, kwargs):  # noqa: ANN001, ANN201
        sink, real, count = self._real(fn, args, kwargs)
        if not real:
            if any(a.action != _UNKNOWN_CODE for a in index.at[(site, via)]):
                item = tuple(p.n for p in self._passes)
                self.defects.append(f"forecast an access at {Where(site, via, item)}, the call makes none")
            return fn(*args, **kwargs)
        # 1. walk each path of the call once and hold the end: what is decided, and what the call reaches, is what is
        # held, never the name walked again (decision 40)
        helds = self._hold(real)
        try:
            real = [replace(r, name=h.path) if h is not None else r for r, h in zip(real, helds)]
            return self._stop_held(site, via, index, fn, args, kwargs, sink, real, count, helds)
        finally:
            for held in helds:
                if held is not None:
                    held.close()

    def _stop_held(self, site, via, index, fn, args, kwargs, sink, real, count, helds):  # noqa: ANN001, ANN201, PLR0913
        S = self._S
        item = tuple(p.n for p in self._passes)
        live = LiveCall(fn, tuple(args), dict(kwargs))
        # 3. the records here, one per part, and 4. the real accesses; a difference is a defect and the real one is decided
        accesses = [self._access_for(Where(site, via, item, part), fn, found, index) for part, found in enumerate(real)]
        part = len(real)
        while (extra := S.matching(Where(site, via, item, part))) is not None:
            if extra.action != _UNKNOWN_CODE:
                self.defects.append(f"forecast {extra.action} {extra.resource} at {extra.where}, the call does not make it")
            part += 1
        # 5. a script a shell is given: read once, with permission, through its hold, and pinned (loop.md §4, §10)
        at_script = next((i for i, r in enumerate(real) if r.role == "script"), None)
        pinned = self._script_at(at_script, accesses, real, helds) if at_script is not None else None
        # 6. ask: the decision plane decides every access it has not decided yet, or raises `Refused`; for a path it
        # then checks that what is held is what was recorded for it (decision 40)
        for a, held in zip(accesses, helds):
            self._reached(a, held)
        # 7. a repeatable read the engine performs itself, and hands the tool a pinned copy of; first, what is held must
        # still be what was decided (the user's matrix, decision 40)
        self._steady(accesses, real, helds)
        if len(accesses) == 1 and self._can_replay(accesses[0], sink):
            a = accesses[0]
            try:
                snapshot = self._read(a, helds[0])
            except Exception:  # noqa: BLE001 - too large, or it fails: the tool's own call shows the real error (step 8)
                pass
            else:
                result = Result(snapshot)
                self.known[a.where] = result
                self.performed.append((a, result, "engine"))
                self._result(a, result)
                return sink.replay(snapshot, live)  # type: ignore[union-attr]
        # 8. the tool's own call, in the tool's own order
        own = {a.where for a in accesses}
        for a in accesses:
            if not is_read(a.action) and not self._released(a, own):
                self.defects.append(f"{a.action} {a.resource} at {a.where} was reached before an earlier access was performed")
        before = {a.where for a in accesses if a.where in self.known}  # the script, when the engine read it
        program = next((a for a in accesses if a.action == "proc::exec"), None)
        ran = [False]
        try:
            value = self._call(fn, sink, live, accesses, program, pinned, ran, real, helds, count)
        except Refused:
            raise  # something inside the call was refused: it is not a result of this access
        except Exception as exc:
            if ran[0] and program is not None:
                self._mark_program(program.where)
            failure = Result(None, exc)
            for a in accesses:
                if a.where not in before:
                    self.known.setdefault(a.where, failure)
                    self.performed.append((a, failure, "tool"))
            for a in accesses:
                if a.where not in before:
                    self._result(a, failure)
            raise
        if ran[0] and program is not None:
            self._mark_program(program.where)
        result = Result(catalog.snapshot_of(sink, value))
        for a in accesses:
            if a.where not in before:
                self.known.setdefault(a.where, result)
                self.performed.append((a, result, "tool"))
        for a in accesses:
            if a.where not in before:
                self._result(a, result)
        return value

    # ---- programs
    def _read(self, access: Access, held: hold.Held | None) -> object:
        """The snapshot of a repeatable read the engine performs itself: through the hold when there is one (decision
        40), by the name otherwise (an environment variable)."""
        reader_through = getattr(catalog, "reader_through", None)
        through = reader_through(access.action) if reader_through is not None and held is not None else None
        if through is not None:
            return through(held)
        return catalog.reader_for(access.action)(str(access.resource.value))  # type: ignore[misc]

    def _hold(self, real: list[_Real]) -> list[hold.Held | None]:
        """Walk each path once and hold the end (decision 40); `None` for an access that is not a path."""
        helds: list[hold.Held | None] = []
        for r in real:
            held = None
            if r.raw is not None and r.name is not None:
                try:
                    held = hold.reach(r.raw, r.follow)  # type: ignore[arg-type]
                except (OSError, ValueError):
                    held = None
            helds.append(held)
        return helds

    def _made(self, held: hold.Held, there: hold.There, fd: int | None = None) -> None:
        """The engine made a file or folder through a hold, under a yes: the session's records follow it (decision 40)."""
        made = getattr(self.peer, "made", None)
        if made is not None:
            made(held.path, there, fd)

    def _through(self, fn, sink, live, accesses, real, helds, count):  # noqa: ANN001, ANN201
        """Step 8 for a call on paths (decision 40): the tool's own call is made through what is held, never through the
        name. If an entry changed between the decision and the call (`hold.Changed`), the paths are walked and decided
        again. A call the catalogue cannot make through holds (no adapter, or `NotThrough`) is checked once more just
        before it is made by name, and noted in `by_name`."""
        through = getattr(sink, "through", None) if sink is not None else None
        not_through = getattr(catalog, "NotThrough", ())
        for _ in range(_ATTEMPTS):
            self._steady(accesses, real, helds)
            if through is not None:
                aligned: list[hold.Held | None] = [None] * count
                for r, held in zip(real, helds):
                    if held is not None and 0 <= r.index < count:
                        aligned[r.index] = held
                try:
                    return through(live, aligned, self._made)
                except hold.Changed:
                    self._walk_again(accesses, real, helds, only_changed=False)
                    continue
                except Exception as exc:
                    if not not_through or not isinstance(exc, not_through):
                        raise
                    through = None  # by name, below
            if self._walk_again(accesses, real, helds, only_changed=True):
                continue  # what a path leads to changed: it was decided again; check once more
            self.by_name.append(f"{_full_name(fn)}: " + ", ".join(h.path for h in helds if h is not None))
            value = fn(*live.args, **live.kwargs)
            self._looked_after(accesses, real, helds)
            return value
        refused = Refused("what a path leads to kept changing while it was decided (decision 40)")
        self.refuse(refused)
        raise refused

    def _steady(self, accesses: list[Access], real: list[_Real], helds: list) -> None:
        """Just before any act (the engine's own read, the script's read, the tool's call): what is held must still
        live at the decided path, at both levels of the user's matrix (`hold.moved`: the file's path and its folder's).
        What was renamed or moved while it was decided is walked and decided again."""
        for _ in range(_ATTEMPTS):
            if not any(held is not None and hold.moved(held) for held in helds):
                return
            self._walk_again(accesses, real, helds, only_changed=False)
        refused = Refused("what a path leads to kept changing while it was decided (decision 40)")
        self.refuse(refused)
        raise refused

    def _script_at(self, i: int, accesses: list[Access], real: list[_Real], helds: list) -> bytes | None:
        """`_script` for the access `i` of a stop: decided, steady, then read through its hold."""
        if self.known.get(accesses[i].where) is None:
            self._reached(accesses[i], helds[i])
            self._steady(accesses, real, helds)
        return self._script(accesses[i], helds[i])

    def _looked_after(self, accesses: list[Access], real: list[_Real], helds: list) -> None:
        """After an approved call made by name: for each write, what is at its path now is the engine's own change, and
        the session's records follow it. Known only by looking again (decision 40's limit for calls made by name)."""
        for a, r, held in zip(accesses, real, helds):
            if held is None or is_read(a.action):
                continue
            try:
                again = hold.reach(r.raw, r.follow)  # type: ignore[arg-type]
            except (OSError, ValueError):
                continue
            try:
                if again.path == held.path:
                    self._made(again, again.there, again.kept)
            finally:
                again.close()

    def _walk_again(self, accesses: list[Access], real: list[_Real], helds: list, *, only_changed: bool) -> bool:
        """Walk every held path again. A path that now leads elsewhere, or to another file, is held anew and decided
        again (a new name is a new access; a changed file is asked again with a note). Returns whether anything
        changed. With `only_changed=False` every path is held and decided anew."""
        changed = False
        for i, (r, old) in enumerate(zip(real, helds)):
            if old is None:
                continue
            try:
                new = hold.reach(r.raw, r.follow)  # type: ignore[arg-type]
            except (OSError, ValueError):
                continue
            if only_changed and new.path == old.path and old.there.same(new.there):
                new.close()
                continue
            changed = True
            helds[i] = new
            old.close()
            a = accesses[i]
            if new.path != str(a.resource.value):
                a = Access(self._fresh(a.where, True), a.action, Expr.of(new.path), a.context, a.when, follow=a.follow)
                accesses[i] = a
                real[i] = replace(r, name=new.path)
            self._reached(a, new)
        return changed

    def _script(self, access: Access, held: hold.Held | None = None) -> bytes | None:
        """The bytes of the script the shell is about to run. The engine reads it here, once, after the decision
        plane has allowed the read; the bytes are then pinned (R7), and the records of the script are analysed from
        them (`result` makes the loop settle). `None` when it cannot be read or is too large:
        the shell then runs whatever is at the path, as the tool's own call would."""
        found = self.known.get(access.where)
        if found is None:
            self._reached(access, held)
            try:
                found = Result(self._read(access, held) if held is not None else catalog.read_file_bytes(str(access.resource.value)))
            except catalog.TooLarge:
                self.defects.append(f"script not pinned: {access.resource} is not a regular file of at most {catalog.MAX_READ_BYTES} bytes")
                return None
            except Exception as exc:  # noqa: BLE001 - what the shell will meet too
                found = Result(None, exc)
            self.known[access.where] = found
            self.performed.append((access, found, "engine"))
            self._result(access, found)
        if found.failed or not isinstance(found.value, (bytes, bytearray)):
            return None
        return bytes(found.value)

    def _call(self, fn, sink, live, accesses, program, pinned, ran, real=(), helds=(), count=0):  # noqa: ANN001, ANN201
        """The tool's own call, or for a program the emulation with the stepper. Sets `ran[0]` once the program has run.
        A call on paths that starts no program is made through what the stop holds (decision 40)."""
        if program is None and any(held is not None for held in helds):
            return self._through(fn, sink, live, accesses, list(real), helds, count)
        fd: int | None = None
        if program is not None and pinned is not None:
            try:
                path, fd = scripts.pinned_path(pinned)
                live = catalog.with_pinned_script(live, path, fd)
            except (catalog.NotStepped, OSError) as exc:
                self.defects.append(f"script not pinned: {getattr(exc, 'reason', exc)}")
        try:
            if program is not None and sink is not None and sink.perform is not None:
                reason = self._cannot_step()
                if reason is None:
                    stepper = programs.Stepper(
                        self.peer.decisions.require,  # type: ignore[attr-defined]
                        decisions=self.peer.decisions,  # type: ignore[attr-defined]
                        fresh=self._fresh_part(program.where, accesses),
                        performed=self.performed,
                        pinned=pinned if fd is not None else None,
                        own_fds=(fd,) if fd is not None else (),
                        base_reads=(_PINNED_NAME,) if fd is not None else (),
                    )
                    decisions = getattr(self.peer, "decisions", None)
                    if decisions is not None:  # decision 40's records leave the program's own accesses alone (D3)
                        decisions.programs_running += 1
                    try:
                        return sink.perform(live, stepper)
                    except catalog.NotStepped as exc:
                        reason = exc.reason
                    except programs.SteppingUnavailable as exc:
                        reason = f"stepping is not available here: {exc}"
                    except Refused as refused:
                        self.refuse(refused)
                        raise
                    finally:
                        if decisions is not None:
                            decisions.programs_running -= 1
                        if stepper.ran:
                            ran[0] = True
                        if stepper.failed:
                            self.defects.append(f"a promise failed: {stepper.failed}")
                self.defects.append(f"not stepped: {reason}")
            try:
                value = fn(*live.args, **live.kwargs)
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
                ran[0] = True
                raise
            ran[0] = program is not None
            return value
        finally:
            if fd is not None:
                os.close(fd)

    def _cannot_step(self) -> str | None:
        if not programs.available():
            return "stepping needs Linux on x86_64"
        if getattr(self.peer, "decisions", None) is None:
            return "there is no decision plane to decide the program's accesses"
        return None

    def _fresh_part(self, where: Where, accesses: list) -> Callable[[], Where]:
        """A source of places for the records the stepper makes itself (the program's environment): the exec's site,
        folder and loop passes, with a part that no access of this stop, no record of `S` and no result has."""
        counter = [max(a.where.part for a in accesses) + 1]

        def fresh() -> Where:
            while True:
                found = replace(where, part=counter[0])
                counter[0] += 1
                if found not in self.known and self._S.item(found) is None:
                    return found

        return fresh

    def _mark_program(self, exec_where: Where) -> None:
        """The program has returned: every record of it that the analysis found counts as performed (it was decided
        before the program ran, or when it held the call), so the release check of the tool's later writes passes."""
        for item in self._S.accesses:
            if item.where not in self.known and by_program(item, self._S) == exec_where:
                self.known[item.where] = Result(None)

    def _access_for(self, where: Where, fn, real: _Real, index: _Index) -> Access:  # noqa: ANN001
        """The access to decide and perform for one real access: the record when it agrees, otherwise the real one."""
        record = self._S.matching(where)
        if record is None or record.action == _UNKNOWN_CODE:
            self.defects.append(f"no record for {real.action} {real.name} at {where}")
            return Access(self._fresh(where, False), real.action, Expr.of(real.name or _full_name(fn)))
        here = replace(record, where=where) if record.where != where else record
        if record.action == real.action:
            if real.name is None:
                return here  # a connection or a socket: the record names it
            if not record.resource.has_value:
                # The record had no name yet (it waited on a result): the stop has the real one. Not a defect.
                return Access(self._fresh(where, True), real.action, Expr.of(real.name), record.context, record.when)
            if record.action == _UNKNOWN_CALL:
                if str(record.resource.value) in _names_of(fn):
                    return here
            elif str(record.resource.value) == real.name:
                return here
        if real.name is None:
            if record.resource.has_value:
                # The action differs and the call's object cannot be named from the call (a connection): it is the
                # record's object, with the action the call really makes.
                self.defects.append(f"forecast {record.action} {record.resource} at {where}, the call makes {real.action}")
                return Access(self._fresh(where, True), real.action, record.resource, record.context, record.when)
            real = _Real(_UNKNOWN_CALL, _full_name(fn))  # nothing names it: an unknown call
        self.defects.append(f"forecast {record.action} {record.resource} at {where}, the call makes {real.action} {real.name}")
        return Access(self._fresh(where, True), real.action, Expr.of(real.name), record.context, record.when)

    def _fresh(self, where: Where, replacing: bool) -> Where:
        """A `where` that no result and no record has: a concrete access that replaces a record keeps the record's
        place unless a result is already there."""
        while where in self.known or (not replacing and self._S.item(where) is not None):
            where = replace(where, part=where.part + 1)
            replacing = False
        return where

    def _reached(self, access: Access, held: hold.Held | None = None) -> None:
        try:
            if held is None:
                self.peer.reached(access)  # type: ignore[attr-defined]
            else:
                self.peer.reached(access, held)  # type: ignore[attr-defined]
        except Refused as refused:
            self.refuse(refused)
            raise
        except Exception as exc:  # noqa: BLE001 - see _engine_error
            raise self._engine_error(access, exc) from exc

    def _result(self, access: Access, result: Result) -> None:
        try:
            self.peer.result(access, result)  # type: ignore[attr-defined]
        except Refused as refused:
            self.refuse(refused)
            raise
        except Exception as exc:  # noqa: BLE001 - see _engine_error
            raise self._engine_error(access, exc) from exc

    def _engine_error(self, access: Access, exc: Exception) -> Refused:
        """An error of the engine itself while deciding at a stop (Cedar missing, a policy Cedar rejects, a bug):
        the call is refused (decision 1: a failure of the engine is never a reason to go on). It becomes a `Refused`,
        which is not an `Exception`, so the tool's own `except Exception` cannot swallow it, and every later stop
        refuses again. Found by the lead after Phase A: before, the error reached the tool as an ordinary
        exception."""
        refused = Refused(f"engine error at {access.where}: {type(exc).__name__}: {exc}")
        self.defects.append(refused.reason)
        self.refuse(refused)
        return refused

    def _can_replay(self, access: Access, sink) -> bool:  # noqa: ANN001
        return (
            sink is not None
            and sink.replay is not None
            and access.action in records.REPEATABLE
            and access.resource.has_value
            and handle_of(access) is None
            and catalog.reader_for(access.action) is not None
            and access.where not in self.known
        )

    def _released(self, access: Access, own: set) -> bool:
        """R5 for the write the tool is about to perform: every earlier access is performed or pruned. A record that
        stands for passes of a loop, one the analysis could not walk (`unknown::code`), and one that depends on a
        condition not decided yet may not happen at all, so they do not count."""
        S = self._S
        record = S.matching(access.where)
        if record is None:
            return True  # a concrete access that is not in `S`: nothing is known to come before it
        mine = own | {m.where for w in own if (m := S.matching(w)) is not None}  # the other parts of this very call
        for earlier in S.before(record.where):
            if not isinstance(earlier, Access) or earlier.action == _UNKNOWN_CODE or earlier.where.template:
                continue
            if earlier.where in mine or earlier.where in self.known or pruned(earlier, S):
                continue
            if any(isinstance(r, records.Is) and holds(r, S) is None for r in earlier.when):
                continue
            return False
        return True


def _full_name(fn: object) -> str:
    return specialize._name(fn)


def _names_of(fn: object) -> set[str]:
    """The names the analysis may have given a call that it did not model."""
    names = {_full_name(fn)}
    owner = getattr(fn, "__self__", None)
    name = getattr(fn, "__name__", None)
    if owner is not None and not isinstance(owner, types.ModuleType) and isinstance(name, str):
        names.add(f"{type(owner).__name__}.{name}")
    for attribute in ("__qualname__", "__name__"):
        value = getattr(fn, attribute, None)
        if isinstance(value, str):
            names.add(value)
    return names
