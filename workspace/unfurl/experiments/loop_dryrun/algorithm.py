"""Dry run of the loop's ordering algorithm (docs/loop.md §3) on hand-written access records.

This is not the engine.
- The access records are written by hand from each example's code: they are what
  the analysis must output (docs/loop-examples.md).
- Performing an access returns a value from a dictionary (`world`); nothing on
  disk changes.
- Cedar is real: every check runs the `cedar` CLI against the permits stored for
  the current user and session.

The algorithm, step by step:
  1 prune    an access whose `when` is false, or that a taken exit skips
  2 check    each ready access with Cedar: allow, forbid, or no permit
  3 ask      the no-permit ones, in program order; a no refuses the call. Writes
             through one handle are one question with the access that opened it;
             a read through a handle is asked on its own (decision 38)
  4 run      the tool runs, in program order; it stops at an access whose question
             is still open. Nothing is performed ahead of the tool (decision 39)
  5 again    after a result that an open access waits on, from step 1, while the
             tool is still at that access (decision 29)

Until 2026-12-10 there was a step between 3 and 4, "unlock": the engine performed
an allowed read that other accesses waited on before the tool reached it (reading
ahead, rule R6). Decision 39 removed it.
"""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
from dataclasses import dataclass, field
from typing import Any, Callable

CEDAR = os.environ.get("CEDAR", os.path.expanduser("~/.cargo/bin/cedar"))

#: Object kind of each class, as in the class declarations (vocab.py), plus the examples' extra classes.
KIND = {"file": "path", "env": "name", "net": "endpoint", "proc": "program", "db": "database",
        "code": "source", "unknown": "function", "pump": "device"}
READS = {"read", "list", "stat", "recv"}


# ---------------------------------------------------------------- records
@dataclass(frozen=True)
class X:
    """A field: a constant, or an expression over the results of earlier accesses."""

    text: str
    refs: tuple[str, ...] = ()
    fn: Callable[[dict], Any] | None = None

    def value(self, known: dict) -> Any:
        return self.fn(known) if self.fn else self.text


def C(text: str) -> X:
    return X(text)


def D(text: str, refs: list[str] | tuple[str, ...], fn: Callable[[dict], Any]) -> X:
    return X(text, tuple(refs), fn)


@dataclass
class Rec:
    """One access record ⟨where, action, resource, context, when⟩ (an exit when action is "exit")."""

    id: str
    where: str
    action: str
    resource: X
    context: X | None = None
    when: X | None = None
    pos: float = 0.0
    note: str = ""
    actor: str = "tool"         # who performs it when the run reaches it: the tool, or a program it started
    group: str | None = None    # the access that opened the handle this one goes through (decision 38)
    each: tuple[str, Callable[[dict], list], Callable[[int, Any], "Rec"]] | None = None
    status: str = "open"        # open | allowed | refused | pruned | done | expanded
    performed: bool = False

    @property
    def is_exit(self) -> bool:
        return self.action == "exit"

    @property
    def is_read(self) -> bool:
        return self.action.split("::")[1] in READS if "::" in self.action else False


# ---------------------------------------------------------------- answerers
def always_yes(_question: str, _recs: list[Rec]) -> str:
    return "yes"


def scripted(noes: set[str]) -> Callable[[str, list[Rec]], str]:
    """No when any access of the question is in `noes` (a question may hold several, decision 38)."""
    return lambda _q, recs: "no" if any(r.id in noes for r in recs) else "yes"


# ---------------------------------------------------------------- stores
@dataclass
class Store:
    """Permits per (user, session); manifest lines per tool (kept across calls)."""

    root: str
    def permits_path(self, user: str, session: str) -> str:
        path = os.path.join(self.root, "permits", user, f"{session}.cedar")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        if not os.path.exists(path):
            open(path, "w").close()
        return path

    def manifest_lines(self, tool: str) -> list[str]:
        path = os.path.join(self.root, "manifests", f"{tool}.lines")
        return open(path).read().splitlines() if os.path.exists(path) else []

    def add_manifest_line(self, tool: str, line: str) -> None:
        lines = self.manifest_lines(tool)
        if line not in lines:
            os.makedirs(os.path.join(self.root, "manifests"), exist_ok=True)
            with open(os.path.join(self.root, "manifests", f"{tool}.lines"), "a") as f:
                f.write(line + "\n")


def permit_text(user: str, session: str, tool: str, rec: Rec, selector: str) -> str:
    return (
        f'@unfurl("answer")\n@session("{session}")\n@where("{rec.where}")\n'
        f"permit (\n  principal == slangGraph::User::\"{user}\",\n"
        f"  action == slangGraph::Action::\"{rec.action}\",\n  resource\n) when {{\n"
        f"  context.tool == slangGraph::Tool::\"{tool}\" &&\n"
        f"  resource.selector == {json.dumps(selector)}\n}};\n"
    )


def cedar_check(policy_path: str, forbids: str, user: str, tool: str, action: str, selector: str) -> str:
    """allow | forbid | no permit, the way slangGraph separates `mac:forbid` from `dac:envelope`."""
    cls = action.split("::")[0]
    etype = f"slangGraph::{cls.capitalize()}{KIND[cls].capitalize()}"
    with tempfile.TemporaryDirectory() as tmp:
        ent, ctx = os.path.join(tmp, "e.json"), os.path.join(tmp, "c.json")
        json.dump([{"uid": {"type": etype, "id": "r"}, "attrs": {"selector": selector}, "parents": []}], open(ent, "w"))
        json.dump({"tool": {"__entity": {"type": "slangGraph::Tool", "id": tool}}, "requirement": "need"}, open(ctx, "w"))

        def ask(policy_file: str) -> bool:
            out = subprocess.run(
                [CEDAR, "authorize", "-p", policy_file, "--entities", ent, "-l", f'slangGraph::User::"{user}"',
                 "-a", f'slangGraph::Action::"{action}"', "-r", f'{etype}::"r"', "-c", ctx],
                capture_output=True, text=True, stdin=subprocess.DEVNULL)
            if "ALLOW" not in out.stdout and "DENY" not in out.stdout:
                raise RuntimeError(out.stderr)
            return "ALLOW" in out.stdout

        if forbids.strip():
            mac = os.path.join(tmp, "mac.cedar")
            open(mac, "w").write("permit (principal, action, resource);\n" + forbids)
            if not ask(mac):
                return "forbid"
        return "allow" if ask(policy_path) else "no permit"


# ---------------------------------------------------------------- the loop
@dataclass
class Run:
    tool: str
    user: str
    session: str
    records: list[Rec]
    world: dict[str, Any]
    answer: Callable[[str, list[Rec]], str]
    store: Store
    forbids: str = ""
    discover: Callable[[str, dict], list[Rec]] | None = None   # new records after a result (code read from a file)
    naive: bool = False                                          # no ordering: ask each access when the tool reaches it
    known: dict[str, Any] = field(default_factory=dict)
    out: list[str] = field(default_factory=list)
    questions: int = 0
    effects: list[str] = field(default_factory=list)

    # ---- derived fields -------------------------------------------------
    def rec(self, rid: str) -> Rec:
        return next(r for r in self.records if r.id == rid)

    def live(self) -> list[Rec]:
        return sorted((r for r in self.records if r.status not in ("pruned", "expanded")), key=lambda r: r.pos)

    def direct(self, r: Rec) -> set[str]:
        refs = set()
        for x in (r.resource, r.context, r.when):
            if x is not None:
                refs.update(x.refs)
        if r.each:
            refs.add(r.each[0])
        for e in self.records:                  # whether r happens at all: exits before it
            if e.is_exit and e.pos < r.pos and e.status not in ("pruned", "done") and e.when is not None:
                refs.update(e.when.refs)
        return refs

    def waits(self, r: Rec) -> set[str]:
        """The whole chain of earlier accesses r depends on; pruned ones drop out."""
        seen: set[str] = set()
        todo = list(self.direct(r))
        while todo:
            rid = todo.pop()
            if rid in seen:
                continue
            dep = self.rec(rid)
            if dep.status == "pruned":
                continue
            seen.add(rid)
            todo.extend(self.direct(dep))
        return seen

    def hops(self, r: Rec) -> int:
        return len({w for w in self.waits(r) if not self.rec(w).performed})

    def ready(self, r: Rec) -> bool:
        return self.hops(r) == 0

    def show(self, x: X | None, r: Rec | None = None) -> str:
        if x is None:
            return "always"
        if r is not None and all(ref in self.known for ref in x.refs) and x.refs:
            return f"{x.text} = {x.value(self.known)!r}"
        return x.text

    def table(self, title: str) -> None:
        self.out.append(f"  {title}")
        self.out.append("    id      where              action          resource / context / when                         waits  hops")
        for r in self.live():
            if r.status in ("done",):
                continue
            if r.is_exit:
                desc = f"exit `{r.resource.text}` when {self.show(r.when, r)}"
            else:
                res = r.resource.value(self.known) if all(x in self.known for x in r.resource.refs) else r.resource.text
                desc = f"{res}"
                if r.context is not None:
                    desc += f" / ctx {self.show(r.context, r)}"
                if r.when is not None:
                    desc += f" / when {self.show(r.when, r)}"
                if r.each:
                    desc += "  (one access per item)"
            waits = ",".join(sorted(self.waits(r))) or "-"
            hop = "" if r.is_exit else str(self.hops(r))
            self.out.append(f"    {r.id:<7} {r.where:<18} {r.action if not r.is_exit else '':<15} {desc:<49} {waits:<6} {hop}")

    # ---- steps ------------------------------------------------------------
    def expand(self) -> None:
        for r in list(self.records):
            if r.each and r.status == "open" and r.each[0] in self.known:
                ref, items, make = r.each
                news = [make(i + 1, item) for i, item in enumerate(items(self.known))]
                for i, n in enumerate(news):
                    n.pos = r.pos + (i + 1) / 1000
                r.status = "expanded"
                self.records.extend(news)
                self.out.append(f"  expand  {r.id} over {ref}: " + ", ".join(f"{n.id} {n.resource.text}" for n in news))

    def prune(self) -> None:
        changed = True
        while changed:
            changed = False
            for r in self.live():
                if r.status in ("done",):
                    continue
                if r.when is not None and all(x in self.known for x in r.when.refs) and not r.when.value(self.known):
                    if r.is_exit:
                        r.status = "done"
                        self.out.append(f"  exit    {r.id} at {r.where} not taken ({self.show(r.when, r)})")
                    else:
                        r.status = "pruned"
                        self.out.append(f"  prune   {r.id} {r.action} {r.resource.text}: its when is false ({self.show(r.when, r)})")
                    changed = True
                elif r.is_exit and r.status == "open" and r.when is not None and all(
                        x in self.known for x in r.when.refs) and r.when.value(self.known):
                    for later in self.live():
                        if later.pos > r.pos and later.status in ("open", "allowed"):
                            later.status = "pruned"
                            self.out.append(f"  prune   {later.id} {later.action} {later.resource.text}: the tool ends at {r.where} first")
                    r.status = "taken"
                    changed = True

    def selector(self, r: Rec) -> str:
        return str(r.resource.value(self.known))

    def opener(self, r: Rec) -> str:
        return r.group or r.id

    def members(self, r: Rec, askable: list[Rec]) -> list[Rec]:
        """The accesses asked in one question with `r` (decision 38): the access that opened a handle and every ready
        write through it. A read through a handle is asked on its own."""
        if r.group is not None and r.is_read:
            return [r]
        return [m for m in askable
                if self.opener(m) == self.opener(r) and (m is r or m.id == self.opener(r) or not m.is_read)
                and not (m.group is not None and m.is_read)]

    def ask_round(self, only: Rec | None = None) -> bool:
        """Steps 2 and 3. Returns False if the call is refused."""
        askable = [r for r in self.live() if r.status == "open" and not r.is_exit and not r.each and self.ready(r)]
        if only is not None:
            askable = [r for r in askable if r is only]
        askable.sort(key=lambda r: r.pos)   # program order: any no ends the call, so no other order saves questions
        policy = self.store.permits_path(self.user, self.session)
        for r in askable:
            if r.status != "open":
                continue                    # asked already, in the question of its handle
            group = [r] if only is not None else [m for m in self.members(r, askable) if m.status == "open"]
            pending = []
            for m in group:
                sel = self.selector(m)
                verdict = cedar_check(policy, self.forbids, self.user, self.tool, m.action, sel)
                if verdict == "allow":
                    m.status = "allowed"
                    self.out.append(f"  cedar   {m.id} {m.action} {sel}: allow (stored permit)")
                elif verdict == "forbid":
                    m.status = "refused"
                    self.out.append(f"  cedar   {m.id} {m.action} {sel}: forbid -> call refused, nothing asked")
                    return False
                else:
                    pending.append(m)
            if not pending:
                continue
            self.questions += 1
            parts = []
            for m in pending:
                ctx = f"; data: {m.context.value(self.known)!r}" if m.context is not None else ""
                parts.append(f"{m.action} {self.selector(m)} ({m.where}{ctx})")
            question = f"{self.tool} wants {' + '.join(parts)}. Allow for session {self.session}? [y/N]"
            reply = self.answer(question, pending)
            self.out.append(f"  ask Q{self.questions:<3} {question} -> {reply}")
            if reply != "yes":
                for m in pending:
                    m.status = "refused"
                self.out.append(f"          a no refuses the call; nothing more is asked")
                return False
            for m in pending:
                m.status = "allowed"
                sel = self.selector(m)
                with open(policy, "a") as f:
                    f.write(permit_text(self.user, self.session, self.tool, m, sel))
                self.store.add_manifest_line(self.tool, f"{m.action.replace('::', ' ')} {sel} need")
        return True

    def waited_on(self, r: Rec) -> bool:
        return any(r.id in self.waits(o) for o in self.live() if o is not r and o.status == "open")

    def perform(self, r: Rec, by: str) -> None:
        r.performed = True
        self.known[r.id] = self.world[r.id]
        shown = self.world[r.id]
        self.out.append(f"  perform {r.id} {r.action} {self.selector(r)} by the {by} -> {shown!r}")
        if not r.is_read:
            self.effects.append(f"{r.action} {self.selector(r)}")
        if self.discover:
            for new in self.discover(r.id, self.known):
                self.records.append(new)
                self.out.append(f"  analyse {new.id} {new.action} {new.resource.text} ({new.where}): found in what {r.id} returned")

    def settle(self) -> bool:
        """Steps 1-3 once: nothing is performed here, so there is nothing more to learn until the tool goes on."""
        self.expand()
        self.prune()
        return self.ask_round()

    def run(self) -> str:
        self.out.append(f"call {self.tool} as {self.user}, session {self.session}")
        self.table("access records (the analysis output)")
        if not self.naive:
            self.out.append("  -- before running --")
            if not self.settle():
                return self.finish("refused before running")
        self.out.append("  -- the tool runs --")
        while True:
            self.expand()
            self.prune()
            pending = [r for r in self.live() if r.status not in ("done", "refused") and not r.each]
            if not pending:
                return self.finish("returned")
            r = pending[0]
            if r.status == "taken":
                return self.finish(f"returned at {r.where} ({r.resource.text})")
            if r.is_exit:
                if r.when is None:
                    return self.finish(f"returned at {r.where}")
                r.status = "done"
                continue
            if r.status == "open":
                self.out.append(f"  stop    the tool waits at {r.where}: {r.id} has no answer yet")
                if not self.ask_round(only=r if self.naive else None):
                    return self.finish(f"refused at {r.where}")
                if r.status != "allowed":
                    self.table("records at the stop")
                    if not self.settle():
                        return self.finish(f"refused at {r.where}")
                    continue
            if r.status == "allowed":
                self.perform(r, by=r.actor)
                r.status = "done"
                if not self.naive and self.waited_on(r):
                    # step 5 (decision 29): what waited on this result is decided now, while the tool is still here
                    mark = len(self.out)
                    refused = not self.settle()
                    if len(self.out) > mark:
                        self.out.insert(mark, f"  result  {r.id} is in: the tool waits at {r.where} while what waited on it is decided")
                    if refused:
                        return self.finish(f"refused at {r.where}")

    def finish(self, how: str) -> str:
        self.out.append(f"  end: {how}; questions: {self.questions}; done besides reads: {', '.join(self.effects) or 'nothing'}")
        return how
