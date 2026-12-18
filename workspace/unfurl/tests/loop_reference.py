"""A reference loop over the stand-in analyses of `loop_fixtures`: the algorithm of loop.md §3, executable.

This is not the engine. Cedar is replaced by a set of permitted (action, resource)
pairs, the user by a set of noes, and the disk by each run's `world`. It exists
so that the expected questions and writes in `loop_fixtures` are checked against
the formal rules (R1-R5 and R7, implementation-plan.md §2.5-§2.7), and so that the real
decision plane (`decide.py`) and loop (`loop.py`) have an oracle to match.

The two planes, as in loop.md §3:
- `decide(S)`: for each ready record not yet acquired, in program order, allow or ask;
  writes through one handle are asked in one question with the access that opened it, and a read
  through a handle on its own (decision 38) (R1-R3). Nothing is fetched: the engine never reads
  ahead (decision 39);
- the tool walk: program order; at each access, `reached` (decide if not acquired),
  perform, `result` (decide again if a record that is not acquired waits on it).
"""

from __future__ import annotations

from dataclasses import dataclass, field

from unfurl.records import (
    Access,
    Analysis,
    Exit,
    Refused,
    Result,
    handle_of,
    is_read,
    pruned,
    ready,
    taken,
    waits,
)

from .loop_fixtures import Example, Run


@dataclass
class Transcript:
    end: str
    questions: list[str] = field(default_factory=list)
    #: The questions as asked: each a list of names (decision 38 groups writes through one handle).
    groups: list[list[str]] = field(default_factory=list)
    writes: list[str] = field(default_factory=list)
    events: list[str] = field(default_factory=list)


def _key(access: Access) -> tuple[str, str]:
    return (access.action, str(access.resource.value))


def _opener(access: Access, S: Analysis) -> Access:
    current = access
    while handle_of(current) is not None and isinstance(S.item(handle_of(current)), Access):
        current = S.item(handle_of(current))  # type: ignore[assignment]
    return current


def run(example: Example, call: Run, permits: set[tuple[str, str]]) -> Transcript:
    """Run one call of an example through both planes. `permits` is the session's, and is updated."""
    known: dict = {}
    out = Transcript("returned")

    def acquired(access: Access) -> bool:
        return access.resource.has_value and _key(access) in permits

    # ------------------------------------------------------------------ the decision plane
    def decide(S: Analysis, at=None) -> None:
        for access in S.accesses:
            if access.where in known or access.where.template or pruned(access, S):
                continue
            if not ready(access, S, known, at) or acquired(access):
                continue
            group = [access]
            if not (is_read(access.action) and handle_of(access) is not None):  # decision 38
                opener = _opener(access, S)
                group += [
                    m for m in S.accesses
                    if m is not access and m.where not in known and not m.where.template and not pruned(m, S)
                    and not is_read(m.action) and _opener(m, S) is opener and ready(m, S, known, at) and not acquired(m)
                ]
                group.sort(key=lambda m: S.position(m.where) or 0)
            names = [example.name_of(m.where) for m in group]
            out.questions.extend(names)
            out.groups.append(names)
            out.events.append(f"ask {' + '.join(names)}")
            if any(name in call.noes for name in names):
                raise Refused(names[0])
            for member in group:
                permits.add(_key(member))

    def settle(at=None) -> Analysis:
        S = example.analyse(known)
        decide(S, at)
        return S

    # ------------------------------------------------------------------ the execution plane: the tool's walk
    try:
        settle()
    except Refused:
        out.end = "refused"
        return out
    passed: set = set()
    while True:
        S = example.analyse(known)
        step = None
        for item in S.items:
            if item.where in passed:
                continue
            if isinstance(item, Exit):
                if taken(item, S):
                    step = item
                    break
                continue
            if isinstance(item, Access) and not pruned(item, S) and not item.where.template:
                step = item
                break
        if step is None or isinstance(step, Exit):
            out.end = "returned"
            return out
        access: Access = step
        name = example.name_of(access.where)
        passed.add(access.where)
        try:
            if not acquired(access):
                out.events.append(f"stop {name}")
                settle(at=access.where)  # reached(a)
                if not acquired(access):
                    raise Refused(f"{name} could not be decided at its stop")
        except Refused:
            out.end = "refused"
            return out
        result: Result = example.result(call.world, access.where)
        known[access.where] = result
        out.events.append(f"perform {name}")
        if result.failed:
            out.end = "raised"
            return out
        if not is_read(access.action):
            out.writes.append(name)
        S = example.analyse(known)
        waiting = [
            a for a in S.accesses
            if a.where not in known and not pruned(a, S) and not acquired(a) and access.where in waits(a, S)
        ]
        if waiting:
            try:
                settle()  # result(a, r): decided while the tool is still inside this access's line (decision 29)
            except Refused:
                out.end = "refused"
                return out
