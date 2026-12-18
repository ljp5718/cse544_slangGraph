"""Unit tests for `unfurl.runtime_classes`: the class blocks and the owner's ceiling the engine's manifests use.

Run with:
    PYTHONPATH=workspace python -m unittest discover -s workspace/unfurl/tests -t workspace -p "test_runtime_classes.py" -v

What is checked:

- one class block per class of the vocabulary parses with slangGraph's own `parse_security_manifest`, with the
  framework enforcement kind and the `source` attribute;
- `owner_ceiling` permits the call and exactly the class operations it is given, tied to this tool, never an object;
- a tool name with a quote or a backslash is escaped, and the text is valid Cedar.

The manifests of a call (one `need` line per acquired access, objects as bound variables) are written by
`session.py` and `loop_executor.py`, and tested in `test_session.py` and `test_loop_examples.py`.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import unittest

from langgraph.prebuilt.security import EnforcementKind, parse_security_manifest
from langgraph.prebuilt.security.object_policy import SecurityManifest

from unfurl import runtime_classes as rc
from unfurl.vocab import VOCAB, Op

_CARGO = os.path.expanduser("~/.cargo/bin")
CEDAR = shutil.which("cedar") or (os.path.join(_CARGO, "cedar") if os.path.exists(os.path.join(_CARGO, "cedar")) else None)

TMP = os.path.realpath(tempfile.mkdtemp(prefix="unfurl-rc-"))


def tearDownModule() -> None:
    shutil.rmtree(TMP, ignore_errors=True)


class Enforcer:
    """The smallest object slangGraph accepts as the enforcer of the `framework` kind."""

    enforcer_id = "test-enforcer"

    def supports(self, object_class: object, line: object) -> bool:
        return True


def parse(text: str) -> SecurityManifest:
    return parse_security_manifest(
        text,
        source="<test>",
        normalizers={rc.NORMALIZER: rc.exact_normalizer},
        enforcers={EnforcementKind.FRAMEWORK: Enforcer()},
    )


def p(name: str) -> str:
    return os.path.join(TMP, name)


class ClassDeclarationTest(unittest.TestCase):
    def manifest(self, tool: str = "t", lines: str = "") -> str:
        blocks = "".join(rc.class_declaration(name) for name in sorted(VOCAB))
        return blocks + f"tool {tool} {{\n  runs inprocess\n{lines}  returns normal\n}}\n"

    def test_every_class_is_declared_and_the_text_parses(self) -> None:
        parsed = parse(self.manifest())
        self.assertEqual(set(parsed.registry.classes), set(VOCAB))
        for name, spec in VOCAB.items():
            declared = parsed.registry.classes[name]
            self.assertEqual(set(declared.operations), set(spec.operations), name)
            self.assertEqual(declared.enforced_by, EnforcementKind.FRAMEWORK, name)
            self.assertIn(rc.SOURCE_ATTR, declared.attributes, name)

    def test_a_tool_name_with_dots_and_dashes_parses(self) -> None:
        for name in ("my-tool", "my.tool", "_private", "tool_2"):
            with self.subTest(name=name):
                self.assertIn(name, parse(self.manifest(tool=name)).tools)

    def test_a_need_line_with_a_bound_object_comes_back_exactly(self) -> None:
        path = p("with space and 'quote'.txt")
        parsed = parse(self.manifest(lines="  file write @{unfurl_1} need\n"))
        lines = parsed.expand("t", {"unfurl_1": path}, labels={("file", path): {rc.SOURCE_ATTR: "caller"}})
        self.assertEqual([(line.class_name, line.operation, line.selector) for line in lines], [("file", "write", path)])
        self.assertEqual(dict(lines[0].attributes), {rc.SOURCE_ATTR: "caller"})


class OwnerCeilingTest(unittest.TestCase):
    def actions(self, policy: str) -> list[str]:
        return re.findall(r'action == slangGraph::Action::"([^"]+)"', policy)

    def test_permits_the_call_and_exactly_the_given_class_operations(self) -> None:
        policy = rc.owner_ceiling("t", [Op("file", "read", p("a")), Op("file", "read", p("a")), Op("file", "write", p("b"))])
        self.assertEqual(sorted(self.actions(policy)), ["call", "file::read", "file::write"])
        self.assertEqual(policy.count("permit ("), 3)

    def test_the_ceiling_is_per_class_operation_not_per_object(self) -> None:
        policy = rc.owner_ceiling("t", [Op("file", "write", p("a")), Op("file", "write", p("b"))])
        self.assertEqual(sorted(self.actions(policy)), ["call", "file::write"])
        self.assertNotIn(TMP, policy)

    def test_every_class_operation_pair_is_mentioned(self) -> None:
        ops = [
            Op("env", "read", "A"),
            Op("net", "connect", "h:1"),
            Op("db", "open", p("x.db")),
            Op("file", "delete", p("d")),
            Op("file", "list", p("d")),
        ]
        self.assertEqual(
            sorted(self.actions(rc.owner_ceiling("t", ops))),
            ["call", "db::open", "env::read", "file::delete", "file::list", "net::connect"],
        )

    def test_each_permit_is_tied_to_this_tool(self) -> None:
        policy = rc.owner_ceiling("my-tool", [Op("file", "read", p("a"))])
        self.assertIn('resource == slangGraph::Tool::"my-tool"', policy)
        self.assertIn('context.tool == slangGraph::Tool::"my-tool"', policy)
        self.assertEqual(policy.count('Tool::"my-tool"'), 2)

    def test_a_tool_name_with_quote_or_backslash_is_escaped(self) -> None:
        policy = rc.owner_ceiling('we"ird\\name', [Op("file", "read", p("a"))])
        self.assertIn('Tool::"we\\"ird\\\\name"', policy)
        self.assertNotIn('Tool::"we"ird', policy)

    def test_no_operation_still_permits_the_call_and_nothing_else(self) -> None:
        policy = rc.owner_ceiling("t", [])
        self.assertEqual(self.actions(policy), ["call"])
        self.assertEqual(policy.count("permit ("), 1)

    def test_the_policy_text_is_valid_cedar(self) -> None:
        if CEDAR is None:
            self.skipTest("the cedar program is not installed")
        for ops in ([Op("env", "read", "MY_VAR"), Op("file", "read", p("a"))], []):
            path = os.path.join(TMP, "ceiling.cedar")
            with open(path, "w") as handle:
                handle.write(rc.owner_ceiling("t", ops))
            done = subprocess.run([CEDAR, "check-parse", "--policies", path], capture_output=True, text=True)
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)


if __name__ == "__main__":
    unittest.main()
