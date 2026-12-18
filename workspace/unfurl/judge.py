"""The judge: one record, one verdict, decided by slangGraph's own authorizer.

Specification: docs/loop.md §3.1-3.2 and docs/implementation-plan.md §8.2-8.3.

slangGraph's `CedarObjectAuthorizer.authorize` decides a whole manifest and
raises at the first line that fails. The loop needs a verdict per record, so
the judge hands it a manifest of one line and reads the outcome (two probes):

1. Ask with the caller's policy as it is. The line is kept: `ALLOW`. A
   `dac:envelope` refusal means no permit matched: go on to probe 2.
2. Ask again with the permit a yes would add. The line is kept: `NO_PERMIT`
   (the question is worth asking, and slangGraph accepts the permit that a yes
   stores). A `mac:forbid` refusal: `FORBID`, refused with no question.

The order of slangGraph's checks (owner, caller, forbids) is why probe 1 tells
"no permit" apart from "forbid" only through probe 2.

`permit_text` writes the permit that a yes adds. Every value put into Cedar
text is escaped.

A domain class (loop.md §11) is not in `vocab.VOCAB`: `Judge.declare(class_block)` makes it known, and from then
on its operations are decided like the others (normalizer `unfurl.exact`) and its block is part of every manifest.
"""

from __future__ import annotations

import os
import re
import shutil
from dataclasses import dataclass, replace

from langgraph.prebuilt.security import NormalizedObject
from langgraph.prebuilt.security.object_policy import (
    CedarObjectAuthorizer,
    CedarPolicySet,
    EnforcementKind,
    ObjectPolicyDenied,
    parse_security_manifest,
)

from .records import Access, Caller, Permit, Scope, Verdict, VerdictKind
from .runtime_classes import NORMALIZER, class_declaration, exact_normalizer, owner_ceiling
from .vocab import VOCAB, Op

__all__ = ["Judge", "permit_text", "call_permit", "implied_permits", "IMPLYING_ACTIONS", "IMPLIED_ACTION"]

#: A yes to one of these on an object also lets the program `stat` that object (a `stat` reveals less than any of them;
#: `cp` stats its source and destination before copying). The lead's decision; see `implied_permits`.
IMPLYING_ACTIONS = frozenset({"file::read", "file::write", "file::delete", "file::list"})
IMPLIED_ACTION = "file::stat"

#: The reason given when probe 1 was skipped because the session has no permit at all.
_NO_PERMITS_REASON = "dac:envelope:no permit in the caller's policy"


class _Enforcer:
    """slangGraph wants one enforcer per enforcement kind. Nothing runs here: the judge only decides."""

    enforcer_id = "unfurl-judge"

    def supports(self, object_class: object, line: object) -> bool:
        return True


# --------------------------------------------------------------------------- permits as text
def _cedar_string(value: object, what: str) -> str:
    """The text of a Cedar string literal's contents: `\\` and `"` escaped, control characters refused."""
    text = str(value)
    for ch in text:
        if ord(ch) < 0x20 or ord(ch) == 0x7F:
            raise ValueError(f"{what} contains a control character: {text!r}")
    return text.replace("\\", "\\\\").replace('"', '\\"')


def permit_text(permit: Permit) -> str:
    """The Cedar text of one permit, in the form of loop.md §3.2.

    An `implied` permit (see `implied_permits`) is written like an answer permit, with the annotations
    `@unfurl("implied")` and `@implies("<action>")`: its `implies` field names the action of the permit it comes
    from, and its `where` is that permit's place.

    Raises `ValueError` for a control character in any value, for an `answer` or `implied`
    permit with no exact scope, for an `implied` permit with no `implies`,
    and for an unknown origin or scope kind.
    """
    user = _cedar_string(permit.user, "user")
    session = _cedar_string(permit.session, "session")
    tool = _cedar_string(permit.tool, "tool")
    if permit.origin == "call":
        return (
            '@unfurl("call")\n'
            f'@session("{session}")\n'
            f'permit (principal == slangGraph::User::"{user}", '
            f'action == slangGraph::Action::"call", resource == slangGraph::Tool::"{tool}");\n'
        )
    if permit.origin not in ("answer", "implied"):
        raise ValueError(f"unknown permit origin: {permit.origin!r}")
    if permit.scope is None or permit.scope.kind != "exact":
        raise ValueError(f"an {permit.origin} permit needs an exact scope (decision 33)")
    action = _cedar_string(permit.action, "action")
    selector = _cedar_string(permit.scope.text, "selector")
    head = '@unfurl("answer")\n'
    if permit.origin == "implied":
        if not permit.implies:
            raise ValueError("an implied permit names the action it comes from (`implies`)")
        head = f'@unfurl("implied")\n@implies("{_cedar_string(permit.implies, "implies")}")\n'
    where = _cedar_string(permit.where, "where")
    return (
        head + f'@session("{session}")\n'
        f'@where("{where}")\n'
        "permit (\n"
        f'  principal == slangGraph::User::"{user}",\n'
        f'  action == slangGraph::Action::"{action}",\n'
        "  resource\n"
        ") when {\n"
        f'  context.tool == slangGraph::Tool::"{tool}" &&\n'
        f'  resource.selector == "{selector}"\n'
        "};\n"
    )


def implied_permits(permit: Permit) -> tuple[Permit, ...]:
    """The permits a yes adds besides `permit` itself: for `file::read`, `file::write`, `file::delete` and
    `file::list` on an object, a `file::stat` permit on the same object with `origin="implied"`.

    It keeps the `where` of the permit it comes from, and names that permit's action in `implies`. Nothing else is
    implied, an implied permit
    implies nothing, and a forbid on `file::stat` still refuses (Cedar decides that, not this function).
    """
    if permit.origin != "answer" or permit.action not in IMPLYING_ACTIONS or permit.scope is None:
        return ()
    return (replace(permit, action=IMPLIED_ACTION, origin="implied", implies=permit.action),)


def call_permit(who: Caller, tool: str) -> Permit:
    """The permit that lets a call with no resource lines be made (decision 31). The engine writes it, no question."""
    return Permit(who.user, who.session, tool, "call", None, "", origin="call")


# --------------------------------------------------------------------------- classes declared at run time
_CLASS_HEAD = re.compile(r"\A\s*class\s+([A-Za-z_][A-Za-z0-9_]*)\s*\{")
_CLASS_OPERATIONS = re.compile(r"^\s*operations\s+(.+?)\s*$", re.MULTILINE)


@dataclass(frozen=True, slots=True)
class _Operation:
    """The two parts of an operation that `owner_ceiling` reads. A domain class is not in `vocab.VOCAB`, so `vocab.Op`
    (which only knows the vocabulary) cannot stand for its operations."""

    cls: str
    op: str


def _class_operations(block: str) -> tuple[str, tuple[str, ...]]:
    """The name and the operations of one `class` block. Raises `ValueError` for text that is not one."""
    head = _CLASS_HEAD.match(block)
    found = _CLASS_OPERATIONS.search(block)
    if head is None or found is None:
        raise ValueError("a class block starts with `class <name> {` and has an `operations` line")
    return head.group(1), tuple(found.group(1).split())


# --------------------------------------------------------------------------- the judge
class Judge:
    """Decides one record at a time with slangGraph's `CedarObjectAuthorizer`.

    `base_policy` is a reviewed Cedar permit text that is always part of the
    caller's policy. `mac_forbids` is the mandatory forbid text. `owner` is
    the tool owner's name, as slangGraph asks for it.

    Verdicts are cached by everything they depend on, because a verdict costs
    about four runs of the `cedar` program. Errors are never cached.
    """

    def __init__(
        self,
        *,
        base_policy: str = "",
        mac_forbids: str = "",
        owner: str = "application",
        executable: str | os.PathLike = "cedar",
        timeout_s: float = 5.0,
    ) -> None:
        self.base_policy = base_policy
        self.mac_forbids = mac_forbids
        self.owner = owner
        self.executable = os.fspath(executable)
        self.timeout_s = timeout_s
        self._cache: dict[tuple, Verdict] = {}
        self._manifests: dict[tuple, object] = {}
        #: Domain classes (loop.md §11): name -> (class block, operations).
        self._declared: dict[str, tuple[str, tuple[str, ...]]] = {}

    # ---- public
    def cache_clear(self) -> None:
        self._cache.clear()

    def declare(self, class_block: str) -> None:
        """Make a domain class known: `verdict` then decides its operations, and every manifest declares its block
        (a policy that names one of its actions fails slangGraph's validation unless the class is declared).

        Declaring the same text again is ignored. A different text for one name, a name of the vocabulary and text
        that is not a class block raise `ValueError`. The basic classes behave as before.
        """
        name, operations = _class_operations(class_block)
        if name in VOCAB:
            raise ValueError(f"class {name!r} is a class of the vocabulary")
        text = class_block if class_block.endswith("\n") else class_block + "\n"
        have = self._declared.get(name)
        if have is not None:
            if have[0] != text:
                raise ValueError(f"class {name!r} is already declared with a different text")
            return
        self._declared[name] = (text, operations)

    def candidate(self, who: Caller, tool: str, access: Access) -> Permit:
        """The permit a yes to this access would add."""
        return Permit(
            user=who.user,
            session=who.session,
            tool=tool,
            action=access.action,
            scope=Scope.exact(str(access.resource.value)),
            where=str(access.where),
            origin="answer",
        )

    def verdict(self, who: Caller, tool: str, access: Access, permits: str) -> Verdict:
        """The verdict for one record, given the session's permits as Cedar text."""
        if not access.resource.has_value:
            raise ValueError("the judge decides a record whose resource is known")
        cls, _, op = access.action.partition("::")
        if cls not in VOCAB and cls not in self._declared:
            raise ValueError(f"unknown resource class: {cls!r}")
        value = str(access.resource.value)
        caller = self.base_policy + permits
        key = (who.user, tuple(sorted(who.roles)), tool, access.action, value, caller, self.mac_forbids, self._blocks())
        found = self._cache.get(key)
        if found is not None:
            return found
        result = self._decide(who, tool, access, cls, op, value, caller)
        self._cache[key] = result
        return result

    # ---- the two probes
    def _decide(self, who: Caller, tool: str, access: Access, cls: str, op: str, value: str, caller: str) -> Verdict:
        try:
            self._operation(cls, op, value)  # checks that the class has this operation
        except ValueError as exc:
            return Verdict(VerdictKind.UNNAMEABLE, f"invalid_object:{exc}")
        first = self._probe(who, tool, cls, op, value, caller, may_skip=True)
        if first is None:
            reason = _NO_PERMITS_REASON
        elif first.kind is not VerdictKind.NO_PERMIT:
            return first  # kept (ALLOW), or decided before the caller's check
        else:
            reason = first.reason
        try:
            candidate = permit_text(self.candidate(who, tool, access))
        except ValueError as exc:  # a control character: no permit can name this object
            return Verdict(VerdictKind.UNNAMEABLE, f"invalid_object:{exc}")
        second = self._probe(who, tool, cls, op, value, caller + "\n" + candidate)
        assert second is not None
        if second.kind is VerdictKind.ALLOW:
            return Verdict(VerdictKind.NO_PERMIT, reason)
        return second

    def _probe(
        self, who: Caller, tool: str, cls: str, op: str, value: str, caller: str, may_skip: bool = False
    ) -> Verdict | None:
        """One `authorize` over a manifest of one line.

        Returns `ALLOW` if the line is kept, `NO_PERMIT` for a `dac:envelope` refusal (carrying its text),
        `FORBID` or `UNNAMEABLE` for those refusals, and `None` if `may_skip` and the caller has no permit.
        Anything else slangGraph says is an engine error and is raised.
        """
        if may_skip and not caller.strip():
            return None  # never build an empty set: slangGraph refuses it
        try:
            policies = CedarPolicySet(
                {tool: owner_ceiling(tool, [self._operation(cls, op, value)])}, caller, "", self.mac_forbids
            )
        except ValueError:
            if may_skip:
                return None  # only comments: no permit effect, so nothing can match
            raise
        try:
            manifest = self._manifest(tool, cls, op)
        except ValueError as exc:
            return Verdict(VerdictKind.UNNAMEABLE, f"invalid_object:{exc}")
        auth = CedarObjectAuthorizer(manifest, policies, executable=self.executable, timeout_s=self.timeout_s)
        try:
            grant = auth.authorize(
                principal_id=who.user,
                roles=sorted(who.roles),
                tool_name=tool,
                tool_owner=self.owner,
                call_id="unfurl-judge",
                arguments={"unfurl_x": value},
            )
        except ObjectPolicyDenied as exc:
            text = str(exc)
            if text.startswith("dac:envelope:"):
                return Verdict(VerdictKind.NO_PERMIT, text)
            if text.startswith("mac:") or text.startswith("dac:owner:"):
                return Verdict(VerdictKind.FORBID, text)
            if text.startswith("invalid_object"):
                return Verdict(VerdictKind.UNNAMEABLE, text)
            raise
        except ValueError as exc:
            return Verdict(VerdictKind.UNNAMEABLE, f"invalid_object:{exc}")
        finally:
            # The authorizer makes a private folder in the temporary directory and never removes it.
            shutil.rmtree(auth.artifact_root, ignore_errors=True)
        return Verdict(VerdictKind.ALLOW, f"kept:{grant.lines[0].line_id}" if grant.lines else "kept")

    def _blocks(self) -> tuple[str, ...]:
        """The declared domain class blocks, in name order: part of what a verdict and a manifest depend on."""
        return tuple(self._declared[name][0] for name in sorted(self._declared))

    def _operation(self, cls: str, op: str, value: str) -> object:
        """`vocab.Op` for a class of the vocabulary; for a declared domain class, the same two parts and the same
        check that the class has the operation. Raises `ValueError`."""
        if cls in VOCAB:
            return Op(cls, op, value)
        declared = self._declared.get(cls)
        if declared is None:
            raise ValueError(f"unknown resource class: {cls!r}")
        if op not in declared[1]:
            raise ValueError(f"class {cls!r} has no operation {op!r}")
        return _Operation(cls, op)

    def _manifest(self, tool: str, cls: str, op: str) -> object:
        key = (tool, cls, op, self._blocks())
        found = self._manifests.get(key)
        if found is None:
            # Every class of the vocabulary is declared: slangGraph validates the forbid
            # policy against the schema, and a forbid that names an action of an undeclared class fails
            # validation (`cedar:validation:mac`).
            text = (
                "".join(class_declaration(name) for name in sorted(VOCAB))
                + "".join(self._blocks())
                + f"tool {tool} {{\n  runs inprocess\n  {cls} {op} @{{unfurl_x}} need\n  returns normal\n}}\n"
            )
            found = parse_security_manifest(
                text,
                normalizers={NORMALIZER: exact_normalizer},
                enforcers={EnforcementKind.FRAMEWORK: _Enforcer()},
            )
            self._manifests[key] = found
        return found
