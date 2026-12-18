"""The decision plane: Cedar first, then the user. It never touches a resource.

Specification: docs/loop.md §3 (rules R1-R3) and docs/implementation-plan.md §2.5-§2.7 and §2.10.

It decides out of program order: every record that is ready is decided at once, wherever it is in `S`. It never
asks for a read to be performed early (DESIGN.md decision 39): a record that waits on a read is decided once the
tool has performed that read, in program order.

`Decisions` is a function of `S`, `known` and the permits of the session. It
holds three things of its own, all per call:

- `acquired`: the (action, object) pairs Cedar allowed or the user said yes to.
  Which accesses are acquired is whatever Cedar says with the session's permits;
  this cache only remembers what was already decided during this call;
- `questions`: what was asked, in order;
- `refused`: set once, when the call is refused. From then on every method raises it again.

What it asks Cedar is the `judge`'s business, what it asks the person is the
`answerer`'s, and what a yes adds is the `store`'s.

Domain classes (loop.md §11) are a lens here and nowhere else. A record that carries a message in a domain class's
format (`domain.request_of`) makes a second request, `pump::calibrate pump-1`. Both are decided: a forbid on either
refuses; a permit missing on either asks ONE question, with the request first; a yes stores a permit and a line for
each access of the question. The request is never in `S` and never performed. The record counts as acquired only
when its request is too, so a second message to the same endpoint is decided on its own.

One question per socket (loop.md §2 rule 2, §9). When the record asked about goes through a stream or datagram
socket (its handle chain reaches a `socket::create` of those kinds), the question also carries every other record
of `S` on that socket that is ready, not pruned, not performed, not acquired and not a template, the create itself
included, and the domain request of each. Domain requests come first, then the basic records in program order. A
forbid on any member refuses with no question; members that Cedar already allows stay out of the question. Other
handles (a database connection, a file) keep one question per record, and so does a raw, packet or netlink socket.

A yes to `file::read`, `file::write`, `file::delete` or `file::list` also stores an implied `file::stat` permit
(`judge.implied_permits`); no manifest line is stored for it.

What is at a path (DESIGN.md decision 40). A yes to a file or database record also records what the path leads to
at that moment (`hold.Records`, kept by the session store): a file's number, or nothing. When the tool is at the access
(a stop), that is the stop's own hold (`hold_at`); for a question asked ahead of the tool, in a batch, the path is
walked then, the way the action will walk it. At the use, `confirm` compares what the stop holds with that record:
the same file (or still nothing) lets the call go on with no new question, so out-of-order questions are asked exactly
as before; a different file asks again, with a note. A path no yes recorded but a policy permits goes on when what is
there has one name, and is asked about when it has more.
"""

from __future__ import annotations

from dataclasses import dataclass

from . import domain, hold
from .records import (
    Access,
    After,
    Analysis,
    Caller,
    Known,
    Line,
    Question,
    Refused,
    Verdict,
    VerdictKind,
    Where,
    asked_alone,
    handle_of,
    is_read,
    pruned,
    ready,
)
from .judge import implied_permits
from .runtime_classes import class_declaration

__all__ = ["Options", "Decisions"]


@dataclass
class Options:
    """The budget of one call. A call that goes beyond it is refused with the reason `budget`."""

    max_questions: int = 100


def _key(access: Access) -> tuple[str, str]:
    return (access.action, str(access.resource.value))


def _by_program(access: Access, S: Analysis) -> bool:
    """A record of a program or script the tool runs (its `when` is `After` a `proc::exec`): the program performs it,
    not the engine through a hold, so decision 40's records leave it alone until Phase D3 steps programs through holds."""
    for req in access.when:
        if isinstance(req, After):
            opener = S.item(req.access)
            if isinstance(opener, Access) and opener.action == "proc::exec":
                return True
    return False


def _opener(access: Access, S: Analysis) -> Access | None:
    """The first access of the handle chain (the one with no handle of its own): a record is the opener of itself.
    `None` if the chain leaves `S`."""
    current = access
    for _ in range(len(S.items) + 1):
        where = handle_of(current)
        if where is None:
            return current
        item = S.item(where)
        if not isinstance(item, Access):
            return None
        current = item
    return None


class Decisions:
    """The decision plane of one call."""

    def __init__(
        self,
        judge: object,
        answerer: object,
        store: object,
        who: Caller,
        tool: str,
        options: Options | None = None,
        classes: tuple[domain.DomainClass, ...] = (),
    ) -> None:
        self.judge = judge
        self.answerer = answerer
        self.store = store
        self.who = who
        self.tool = tool
        self.options = options if options is not None else Options()
        self.refused: Refused | None = None
        self.questions: list[Question] = []
        self._acquired: set[tuple[str, str]] = set()
        #: What the execution plane holds at its stop, by the access's `where` (decision 40): a yes given meanwhile is
        #: recorded from it.
        self._held: dict[Where, hold.Held] = {}
        #: The records of the latest `S` that a program or script performs (`_by_program`), and how many programs are
        #: running now (the execution plane counts them): decision 40's records leave both alone until Phase D3.
        self._programmed: set[Where] = set()
        self.programs_running = 0
        #: The domain classes of the tool (`domain.identify`): the lens through which a message is a request.
        self.classes = tuple(classes)
        declare = getattr(judge, "declare", None)
        if declare is not None:  # a policy may name a domain action: the judge's manifests must declare the class
            for cls in self.classes:
                declare(cls.class_block())
        self._by_name = {cls.name: cls for cls in self.classes}

    # ------------------------------------------------------------------ what is decided
    def acquired(self, access: Access) -> bool:
        """The record has a value and was allowed, by Cedar or by a yes; if it makes a domain request, that was too.
        Only reads the cache: `decide` fills it."""
        self._check()
        if not access.resource.has_value or _key(access) not in self._acquired:
            return False
        request = self._request(access)
        return request is None or _key(request) in self._acquired

    def _request(self, access: Access) -> Access | None:
        """The domain request this record makes, if any. Pure."""
        return domain.request_of(self.classes, access) if self.classes else None

    # ------------------------------------------------------------------ R1-R3
    def decide(self, S: Analysis, known: Known, at: Where | None = None) -> None:
        """Check and ask for every record of `S` that is ready and not acquired, in program order.

        Raises `Refused` (and keeps it in `refused`) at the first forbid, unnameable object, no, or budget.
        """
        self._check()
        self._programmed = {a.where for a in S.accesses if _by_program(a, S)}
        self._refuse_forbidden(S, known, at)
        for access in S.accesses:
            if access.where in known or access.where.template or pruned(access, S):
                continue
            if not access.resource.has_value or self.acquired(access):
                continue
            if not ready(access, S, known, at):
                self._peek(access)
                continue
            if not asked_alone(access):
                continue
            self._acquire(access, S, known, at)

    def require(self, access: Access) -> None:
        """Decide exactly this concrete access: a stop calls it when the real access differs from the forecast,
        or the forecast's resource had no value. Raises `Refused` unless it ends acquired."""
        self._check()
        if not self.acquired(access):
            self._acquire(access, None)
        if not self.acquired(access):  # not reachable while `_acquire` raises or acquires; kept as the contract
            self._refuse(f"{access} could not be decided")

    # ------------------------------------------------------------------ one record
    def _peek(self, access: Access) -> None:
        """A record that is not ready has a known object: if the session's permits already allow it, it is acquired.

        Only an ALLOW is kept. Nothing is asked and nothing is refused here, because the record may still be
        pruned: its question waits on a result (R2). With this, a warm session does not settle again when the
        result comes in for a record that needs no question.
        """
        members = [access]
        request = self._request(access)
        if request is not None:
            members.append(request)
        verdicts = []
        for member in members:
            verdict = self.judge.verdict(self.who, self.tool, member, self.store.permits_text())
            self._log_verdict(member, verdict, peek=True)
            verdicts.append(verdict)
        if all(v.kind is VerdictKind.ALLOW for v in verdicts) and not any(self._changed(m) for m in members):
            self._acquired.update(_key(m) for m in members)

    def _group(self, access: Access, S: Analysis | None, known: Known, at: Where | None) -> list[Access]:
        """The records asked together with `access`, in program order (decision 38).

        Writes through one handle form one question: the access that opened the handle and every write through it
        that is ready, not pruned, not performed, not acquired and not a template ("if we are doing writes, then yes
        one should be sufficient"). A read through a handle (a `SELECT`, a socket's reply) is asked on its own: what
        it discloses is a decision of its own. A raw, packet or netlink socket is asked on its own too (loop.md §9).
        """
        if S is None:
            return [access]
        if is_read(access.action) and handle_of(access) is not None:
            return [access]
        opener = _opener(access, S)
        if opener is None or (opener.action == "socket::create" and asked_alone(opener)):
            return [access]
        group = []
        for member in S.accesses:
            if member is access:
                group.append(member)
                continue
            if (
                member.where in known
                or member.where.template
                or not member.resource.has_value
                or is_read(member.action)
                or _opener(member, S) != opener
                or pruned(member, S)
                or not ready(member, S, known, at)
                or self.acquired(member)
            ):
                continue
            group.append(member)
        return group

    def _acquire(
        self, access: Access, S: Analysis | None, known: Known | None = None, at: Where | None = None
    ) -> None:
        """Get a verdict for the record and for everything asked with it (its socket, loop.md §2 rule 2); ask for
        what has no permit, in one question."""
        if not access.resource.has_value:
            self._refuse(f"the resource of {access.action} is not known")
        records = self._group(access, S, known if known is not None else {}, at)
        requests = [r for r in (self._request(m) for m in records) if r is not None]
        members: list[Access] = []
        seen: set[tuple[str, str]] = set()
        for member in [*requests, *records]:  # domain requests first, then the basic records in program order
            if _key(member) not in seen:
                seen.add(_key(member))
                members.append(member)
        pending: list[Access] = []
        notes: list[str] = []
        for member in members:
            verdict = self.judge.verdict(self.who, self.tool, member, self.store.permits_text())
            self._log_verdict(member, verdict)
            if verdict.kind is VerdictKind.ALLOW:
                note = self._changed(member)
                if note:  # decision 40, out of order: asked in the batch, before any write, not at the stop
                    pending.append(member)
                    notes.append(note)
                else:
                    self._acquired.add(_key(member))
            elif verdict.kind is VerdictKind.NO_PERMIT:
                pending.append(member)
            else:  # FORBID or UNNAMEABLE: refused with no question
                self._refuse(verdict.reason or verdict.kind.value)
        if pending:
            self._ask(pending, note="; ".join(notes))

    def _refuse_forbidden(self, S: Analysis, known: Known, at: Where | None) -> None:
        """A ready record that is forbidden (or names something slangGraph cannot carry), or whose domain request is,
        refuses the call before anything is asked, even a record earlier in program order: the call could never
        complete, and an answer to an earlier question would only lead to changes that cannot be undone (decision 12).
        Only ready records are looked at, so nothing is refused for an access the tool may never make. (First for
        domain requests only; for every ready record since decision 38 made a read through a handle a question of
        its own, which let a forbidden reply be found only after the writes before it were answered.)"""
        for access in S.accesses:
            if access.where in known or access.where.template or not access.resource.has_value or pruned(access, S):
                continue
            if not ready(access, S, known, at):
                continue
            for member in (self._request(access), access):
                if member is None or _key(member) in self._acquired:
                    continue
                verdict = self.judge.verdict(self.who, self.tool, member, self.store.permits_text())
                if verdict.kind in (VerdictKind.FORBID, VerdictKind.UNNAMEABLE):
                    self._log_verdict(member, verdict)
                    self._refuse(verdict.reason or verdict.kind.value)

    def _log_verdict(self, access: Access, verdict: Verdict, peek: bool = False) -> None:
        event = {
            "event": "verdict",
            "where": str(access.where),
            "action": access.action,
            "object": str(access.resource.value),
            "verdict": verdict.kind.value,
            "reason": verdict.reason,
        }
        if peek:
            event["peek"] = True
        self._log(event)

    def _ask(self, accesses: list[Access], note: str = "") -> None:
        if len(self.questions) >= self.options.max_questions:
            self._refuse("budget")
        question = Question(self.who, self.tool, tuple(accesses), note)
        self.questions.append(question)
        event = {"event": "question", "n": len(self.questions), "accesses": [str(a) for a in accesses]}
        if note:
            event["note"] = note
        self._log(event)
        answer = self.answerer.ask(question)
        self._log({"event": "answer", "n": len(self.questions), "yes": bool(answer.yes)})
        if not answer.yes:
            self._refuse("no: " + "; ".join(str(a) for a in accesses))
        for access in accesses:
            try:
                domain_class = self._by_name.get(access.cls)
                if domain_class is not None:  # the line's class must be declared before the line is stored
                    self.store.declare(domain_class.class_block())
                permit = self.judge.candidate(self.who, self.tool, access)
                self.store.add(
                    permit,
                    Line(self.tool, access.cls, access.op, str(access.resource.value), str(access.where)),
                )
                for implied in implied_permits(permit):  # a stat is implied by a read, write, delete or list
                    self.store.add(implied)
                if domain_class is None:
                    self.store.declare(class_declaration(access.cls))
            except ValueError as exc:  # a yes that cannot be written down is not a permit
                self._refuse(f"{access} cannot be stored: {exc}")
            self._acquired.add(_key(access))
            self._remember(access)

    # ------------------------------------------------------------------ what is at a path (decision 40)
    def hold_at(self, where: Where, held: hold.Held | None) -> None:
        """The execution plane holds, at its stop, what the access at `where` reaches; a yes given while it does is
        recorded from that very hold. `None` lets it go."""
        if held is None:
            self._held.pop(where, None)
        else:
            self._held[where] = held

    def confirm(self, access: Access, held: hold.Held) -> None:
        """Decision 40's check at the use, for an access already acquired (by Cedar or by a yes): what the tool is about
        to use must be what was recorded for its path. Same file, or still nothing: go on, with no question. A file
        that changed since the yes, or a file with more than one name that no yes recorded: ask again, with a note.
        Raises `Refused` on a no."""
        self._check()
        record = self.store.records.get(access.action, held.path)
        use = hold.at_use(forbidden=False, record=record, there=held.there, permitted=True)
        if use is hold.Use.GO:
            return
        if use is hold.Use.CHANGED:
            note = f"the file at this path changed since it was allowed (was {record}, now {held.there})"
        else:
            others = [p for p in self.store.records.names_of(held.there) if p != held.path]
            note = f"this file has {held.there.names} names" + (f"; also allowed as {', '.join(others)}" if others else "")
        self._log({"event": "changed at the use", "where": str(access.where), "object": held.path, "check": use.name})
        self._held[access.where] = held
        self._ask([access], note=note)

    def _unheld(self, access: Access) -> bool:
        """Performed by a program, not through a hold of the engine's (Phase D3 will step programs through holds)."""
        return self.programs_running > 0 or access.where in self._programmed

    def _changed(self, access: Access) -> str:
        """Decision 40 at the moment a record is decided (out of order, in its batch): for a path Cedar allows, what is
        there now must be what a yes recorded; a path no yes recorded (a policy) must not hold a file with more than one
        name. Returns the note for the question to ask, or `""`. Looks by walking the path now (a hold, not an access);
        the stop checks again at the use (`confirm`)."""
        if access.cls not in ("file", "db") or not access.resource.has_value or self._unheld(access):
            return ""
        records = getattr(self.store, "records", None)
        if records is None:
            return ""
        name = str(access.resource.value)
        try:
            held = hold.reach(name, access.follow)
        except (OSError, ValueError):
            return ""
        try:
            if held.path != name:  # the path leads elsewhere now: the stop decides the real one
                return ""
            record = records.get(access.action, name)
            use = hold.at_use(forbidden=False, record=record, there=held.there, permitted=True)
            if use is hold.Use.CHANGED:
                return f"{name} changed since it was allowed (was {record}, now {held.there})"
            if use is hold.Use.NAMES:
                return f"{name} has {held.there.names} names"
            return ""
        finally:
            held.close()

    def _remember(self, access: Access) -> None:
        """A yes to a path: record what is there. The stop's own hold if the tool is at this access; otherwise the path
        is walked now, the way the action will walk it. If that walk ends somewhere else than the name the person saw
        (the path changed in between), the record matches nothing, and the use asks again."""
        if access.cls not in ("file", "db") or not access.resource.has_value or self._unheld(access):
            return
        name = str(access.resource.value)
        held = self._held.get(access.where)
        if held is not None and held.path == name:
            self.store.records.record(access.action, held)
            return
        try:
            walked = hold.reach(name, access.follow)
        except (OSError, ValueError):
            self.store.records.record_as(access.action, name, hold.UNSURE)
            return
        try:
            if walked.path == name:
                self.store.records.record(access.action, walked)
            else:
                self.store.records.record_as(access.action, name, hold.UNSURE)
        finally:
            walked.close()

    # ------------------------------------------------------------------ refusal
    def _check(self) -> None:
        if self.refused is not None:
            raise self.refused

    def _refuse(self, reason: str) -> None:
        self.refused = Refused(reason)
        self._log({"event": "refused", "reason": reason})
        raise self.refused

    def _log(self, event: dict) -> None:
        self.store.log({"tool": self.tool, "user": self.who.user, **event})
