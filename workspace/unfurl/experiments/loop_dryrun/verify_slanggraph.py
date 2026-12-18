"""Check each example's stored manifest and permits with slangGraph's own parser and authorizer.

Run with the repository's environment: .uv-venv/bin/python -I verify_slanggraph.py
For each tool: the stored lines must parse, and a warm call in session s-0001 must keep
every line; the same call in another session (no answers yet) must be refused.
"""
import os
import sys

from langgraph.prebuilt.security import NormalizedObject
from langgraph.prebuilt.security.object_policy import (
    CedarObjectAuthorizer, CedarPolicySet, EnforcementKind, ObjectPolicyDenied, parse_security_manifest)

HERE = os.path.dirname(os.path.abspath(__file__))
CEDAR = os.path.expanduser("~/.cargo/bin/cedar")
CLASSES = {"file": ("read write delete list stat", "path"), "env": ("read write", "name"),
           "proc": ("exec", "program"), "db": ("open write", "database")}


class Enforcer:   # slangGraph needs one per enforcement kind; nothing runs here
    enforcer_id = "dry-run"

    def supports(self, object_class, line):
        return True


def class_block(name):
    ops, kind = CLASSES[name]
    return (f"class {name} {{\n  operations {ops}\n  object {kind}\n  normalizer unfurl.exact\n"
            f"  attrs\n  enforced_by framework\n}}\n")


def owner_ceiling(tool, lines):
    parts = [f'permit (principal, action == slangGraph::Action::"call", resource == slangGraph::Tool::"{tool}");']
    for cls, op in sorted({tuple(l.split()[:2]) for l in lines}):
        parts.append(f'permit (principal, action == slangGraph::Action::"{cls}::{op}", resource) '
                     f'when {{ context.tool == slangGraph::Tool::"{tool}" }};')
    return "\n".join(parts) + "\n"


def check(tool):
    root = os.path.join(HERE, "out", tool)
    lines = open(os.path.join(root, "manifests", f"{tool}.lines")).read().splitlines()
    text = "".join(class_block(c) for c in CLASSES) + f"tool {tool} {{\n  runs inprocess\n" + \
        "".join(f"  {l}\n" for l in lines) + "  returns normal\n}\n"
    manifest = parse_security_manifest(text, normalizers={"unfurl.exact": NormalizedObject},
                                       enforcers={EnforcementKind.FRAMEWORK: Enforcer()})
    results = []
    for session in ("s-0001", "s-9999"):
        path = os.path.join(root, "permits", "alice", f"{session}.cedar")
        permits = open(path).read() if os.path.exists(path) else ""
        if not permits.strip():
            # slangGraph refuses an empty caller policy set (object_policy.py:466); a session with
            # no answers yet is modelled by one unrelated permit.
            permits = 'permit (principal == slangGraph::User::"bob", action, resource);\n'
        policies = CedarPolicySet({tool: owner_ceiling(tool, lines)}, permits)
        auth = CedarObjectAuthorizer(manifest, policies, executable=CEDAR)
        try:
            grant = auth.authorize(principal_id="alice", roles=(), tool_name=tool, tool_owner="unfurl",
                                   call_id="dry-run", arguments={})
            results.append(f"{session}: {len(grant.lines)}/{len(lines)} lines kept")
        except ObjectPolicyDenied as exc:
            results.append(f"{session}: refused ({exc})")
    print(f"{tool:<14} {len(lines)} stored lines parse; " + "; ".join(results))
    if any("refused" in r for r in results[:1]):
        # the same stored lines as `want`: slangGraph drops a denied want line instead of refusing
        wtext = text.replace(" need\n", " want\n")
        wmanifest = parse_security_manifest(wtext, normalizers={"unfurl.exact": NormalizedObject},
                                            enforcers={EnforcementKind.FRAMEWORK: Enforcer()})
        path = os.path.join(root, "permits", "alice", "s-0001.cedar")
        auth = CedarObjectAuthorizer(wmanifest, CedarPolicySet({tool: owner_ceiling(tool, lines)}, open(path).read()),
                                     executable=CEDAR)
        grant = auth.authorize(principal_id="alice", roles=(), tool_name=tool, tool_owner="unfurl",
                               call_id="dry-run", arguments={})
        kept = [f"{l.class_name} {l.operation} {l.selector}" for l in grant.lines]
        print(f"{'':<14} as want lines, s-0001: {len(kept)}/{len(lines)} kept, the rest dropped: {kept}")


for tool in sorted(os.listdir(os.path.join(HERE, "out"))):
    if os.path.isdir(os.path.join(HERE, "out", tool, "manifests")):
        check(tool)
