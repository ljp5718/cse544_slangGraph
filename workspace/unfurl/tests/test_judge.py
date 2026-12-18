"""The judge: one verdict per record from slangGraph's own authorizer, with the real `cedar` program."""

from __future__ import annotations

import os
import shutil
import unittest
from unittest import mock

_CARGO = os.path.expanduser("~/.cargo/bin")
if shutil.which("cedar") is None and os.path.exists(os.path.join(_CARGO, "cedar")):
    os.environ["PATH"] = _CARGO + os.pathsep + os.environ.get("PATH", "")

from unfurl import judge as judge_module  # noqa: E402
from unfurl.judge import Judge, call_permit, implied_permits, permit_text  # noqa: E402
from unfurl.records import Access, Caller, Expr, Permit, Scope, Site, VerdictKind, Where  # noqa: E402

FORBID = (
    'forbid (principal, action == slangGraph::Action::"file::delete", resource) '
    'when { resource.selector like "/etc/*" };\n'
)
WHERE = Where(Site("/jobs/cleanup.py", 7, 0, 7, 20))
ALICE = Caller("alice", session="s-0001")


def access(action: str, value: object) -> Access:
    return Access(WHERE, action, Expr.of(value))


class JudgeCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        if shutil.which("cedar") is None:
            raise unittest.SkipTest("the cedar program is not installed")

    def setUp(self) -> None:
        self.judge = Judge(mac_forbids=FORBID)

    def yes(self, who: Caller, tool: str, a: Access) -> str:
        return permit_text(self.judge.candidate(who, tool, a))


class Verdicts(JudgeCase):
    def test_no_permit(self) -> None:
        v = self.judge.verdict(ALICE, "cleanup", access("file::delete", "/srv/data/a.csv"), "")
        self.assertIs(v.kind, VerdictKind.NO_PERMIT)
        self.assertIn("dac:envelope", v.reason)

    def test_allow_after_a_yes(self) -> None:
        a = access("file::delete", "/srv/data/a.csv")
        permits = self.yes(ALICE, "cleanup", a)
        v = self.judge.verdict(ALICE, "cleanup", a, permits)
        self.assertIs(v.kind, VerdictKind.ALLOW)
        other = self.judge.verdict(ALICE, "cleanup", access("file::delete", "/srv/data/b.csv"), permits)
        self.assertIs(other.kind, VerdictKind.NO_PERMIT)
        self.assertIn("dac:envelope", other.reason)

    def test_an_implied_stat_permit_allows_a_stat_of_that_object_only(self) -> None:
        write = access("file::write", "/srv/data/a.csv")
        (implied,) = implied_permits(self.judge.candidate(ALICE, "cleanup", write))
        permits = permit_text(implied)
        stat = access("file::stat", "/srv/data/a.csv")
        self.assertIs(self.judge.verdict(ALICE, "cleanup", stat, permits).kind, VerdictKind.ALLOW)
        self.assertIs(self.judge.verdict(ALICE, "cleanup", access("file::stat", "/srv/data/b.csv"), permits).kind, VerdictKind.NO_PERMIT)
        self.assertIs(self.judge.verdict(ALICE, "cleanup", write, permits).kind, VerdictKind.NO_PERMIT)  # it does not go back
        self.assertIs(self.judge.verdict(ALICE, "other", stat, permits).kind, VerdictKind.NO_PERMIT)

    def test_a_forbid_on_stat_still_refuses_with_an_implied_permit(self) -> None:
        forbid = 'forbid (principal, action == slangGraph::Action::"file::stat", resource);\n'
        judge = Judge(mac_forbids=forbid)
        (implied,) = implied_permits(judge.candidate(ALICE, "cleanup", access("file::write", "/srv/a")))
        v = judge.verdict(ALICE, "cleanup", access("file::stat", "/srv/a"), permit_text(implied))
        self.assertIs(v.kind, VerdictKind.FORBID)

    def test_permit_for_another_user_or_tool_does_not_allow(self) -> None:
        a = access("file::delete", "/srv/data/a.csv")
        permits = self.yes(Caller("bob"), "cleanup", a)
        self.assertIs(self.judge.verdict(ALICE, "cleanup", a, permits).kind, VerdictKind.NO_PERMIT)
        permits = self.yes(ALICE, "other", a)
        self.assertIs(self.judge.verdict(ALICE, "cleanup", a, permits).kind, VerdictKind.NO_PERMIT)

    def test_forbid_without_a_question(self) -> None:
        a = access("file::delete", "/etc/passwd")
        v = self.judge.verdict(ALICE, "cleanup", a, "")
        self.assertIs(v.kind, VerdictKind.FORBID)
        self.assertIn("mac:forbid", v.reason)

    def test_a_yes_cannot_answer_away_a_forbid(self) -> None:
        a = access("file::delete", "/etc/passwd")
        v = self.judge.verdict(ALICE, "cleanup", a, self.yes(ALICE, "cleanup", a))
        self.assertIs(v.kind, VerdictKind.FORBID)
        self.assertIn("mac:forbid", v.reason)

    def test_unnameable(self) -> None:
        for name in ("/srv/my {1}.csv", "/srv/a}", "/srv/a@{"):
            with self.subTest(name=name):
                v = self.judge.verdict(ALICE, "cleanup", access("file::read", name), "")
                self.assertIs(v.kind, VerdictKind.UNNAMEABLE)
                self.assertIn("invalid_object", v.reason)

    def test_a_control_character_is_unnameable(self) -> None:
        v = self.judge.verdict(ALICE, "cleanup", access("file::read", "/srv/a\nb"), "")
        self.assertIs(v.kind, VerdictKind.UNNAMEABLE)

    def test_a_missing_resource_is_refused(self) -> None:
        with self.assertRaises(ValueError):
            self.judge.verdict(ALICE, "cleanup", Access(WHERE, "file::read", Expr.wait("p", [])), "")

    def test_an_unknown_class_or_operation_is_refused(self) -> None:
        with self.assertRaises(ValueError):
            self.judge.verdict(ALICE, "cleanup", access("fax::send", "x"), "")
        v = self.judge.verdict(ALICE, "cleanup", access("file::explode", "x"), "")
        self.assertIs(v.kind, VerdictKind.UNNAMEABLE)

    def test_owner_refusal_is_a_forbid_with_the_reason(self) -> None:
        # The generated ceiling never says no; the mapping is for a reviewed ceiling later.
        denied = judge_module.ObjectPolicyDenied("dac:owner:cleanup:0")
        with mock.patch.object(judge_module.CedarObjectAuthorizer, "authorize", side_effect=denied):
            v = self.judge.verdict(ALICE, "cleanup", access("file::read", "/a"), "")
        self.assertIs(v.kind, VerdictKind.FORBID)
        self.assertEqual(v.reason, "dac:owner:cleanup:0")

    def test_an_engine_error_is_raised(self) -> None:
        denied = judge_module.ObjectPolicyDenied("cedar:executable_unavailable")
        with mock.patch.object(judge_module.CedarObjectAuthorizer, "authorize", side_effect=denied):
            with self.assertRaises(judge_module.ObjectPolicyDenied):
                self.judge.verdict(ALICE, "cleanup", access("file::read", "/a"), "")
        bad = Judge(executable="/nonexistent/cedar")
        with self.assertRaises(judge_module.ObjectPolicyDenied):
            bad.verdict(ALICE, "cleanup", access("file::read", "/a"), "")


class EmptySession(JudgeCase):
    def test_no_empty_policy_set_is_built(self) -> None:
        real = judge_module.CedarPolicySet
        built: list[str] = []

        def spy(owner, principal, share="", mac=""):
            built.append(principal)
            return real(owner, principal, share, mac)

        with mock.patch.object(judge_module, "CedarPolicySet", side_effect=spy):
            v = self.judge.verdict(ALICE, "cleanup", access("file::read", "/srv/data/a.csv"), "")
        self.assertIs(v.kind, VerdictKind.NO_PERMIT)
        self.assertTrue(all(text.strip() for text in built))
        self.assertEqual(len(built), 1)  # probe 1 skipped, probe 2 only

    def test_forbid_with_no_permits(self) -> None:
        v = self.judge.verdict(ALICE, "cleanup", access("file::delete", "/etc/shadow"), "")
        self.assertIs(v.kind, VerdictKind.FORBID)

    def test_a_policy_of_comments_only_counts_as_no_permit(self) -> None:
        v = self.judge.verdict(ALICE, "cleanup", access("file::read", "/a"), "// nothing yet\n")
        self.assertIs(v.kind, VerdictKind.NO_PERMIT)


class BasePolicy(JudgeCase):
    def test_a_permit_in_base_policy_allows(self) -> None:
        base = (
            'permit (principal, action == slangGraph::Action::"file::read", resource) '
            'when { context.tool == slangGraph::Tool::"cleanup" && resource.selector == "/srv/app/config.ini" };\n'
        )
        judge = Judge(base_policy=base, mac_forbids=FORBID)
        v = judge.verdict(ALICE, "cleanup", access("file::read", "/srv/app/config.ini"), "")
        self.assertIs(v.kind, VerdictKind.ALLOW)
        v = judge.verdict(ALICE, "cleanup", access("file::read", "/srv/app/other.ini"), "")
        self.assertIs(v.kind, VerdictKind.NO_PERMIT)


class Actions(JudgeCase):
    def test_each_action_goes_through_ask_and_allow(self) -> None:
        for action, value in (
            ("env::read", "HOME"),
            ("file::delete", "/srv/data/a.csv"),
            ("unknown::call", "zlib.compress"),
            ("socket::create", "inet/stream"),
            ("net::connect", "example.org:443"),
            ("db::write", "/srv/app/x.db"),
            ("proc::exec", "/usr/bin/git"),
            ("code::exec", "<dynamic>"),
        ):
            with self.subTest(action=action):
                a = access(action, value)
                self.assertIs(self.judge.verdict(ALICE, "t", a, "").kind, VerdictKind.NO_PERMIT)
                self.assertIs(self.judge.verdict(ALICE, "t", a, self.yes(ALICE, "t", a)).kind, VerdictKind.ALLOW)

    def test_a_forbid_on_another_class_is_not_a_validation_error(self) -> None:
        # slangGraph validates the forbid text against the schema: every class must be declared.
        v = self.judge.verdict(ALICE, "t", access("env::read", "HOME"), "")
        self.assertIs(v.kind, VerdictKind.NO_PERMIT)


class Names(JudgeCase):
    def test_round_trip(self) -> None:
        for name in (
            "/srv/my files/a b.csv",
            '/srv/say "hi".txt',
            "/srv/back\\slash",
            '/srv/both \\" together',
            "/srv/café/日本",
            "/srv/data/*",
            "/srv/@{x}",
        ):
            with self.subTest(name=name):
                a = access("file::read", name)
                v = self.judge.verdict(ALICE, "cleanup", a, "")
                self.assertIs(v.kind, VerdictKind.NO_PERMIT, v)
                v = self.judge.verdict(ALICE, "cleanup", a, self.yes(ALICE, "cleanup", a))
                self.assertIs(v.kind, VerdictKind.ALLOW, v)

    def test_user_with_quote_round_trips(self) -> None:
        who = Caller('al"ice\\', session='s"1')
        a = access("file::read", "/srv/a")
        v = self.judge.verdict(who, "cleanup", a, self.yes(who, "cleanup", a))
        self.assertIs(v.kind, VerdictKind.ALLOW)

    def test_star_is_literal(self) -> None:
        wide = access("file::read", "/srv/data/*")
        permits = self.yes(ALICE, "cleanup", wide)
        self.assertIs(self.judge.verdict(ALICE, "cleanup", wide, permits).kind, VerdictKind.ALLOW)
        v = self.judge.verdict(ALICE, "cleanup", access("file::read", "/srv/data/a"), permits)
        self.assertIs(v.kind, VerdictKind.NO_PERMIT)
        # and the other way: a permit for `/srv/data/a` does not allow the name `*`
        narrow = self.yes(ALICE, "cleanup", access("file::read", "/srv/data/a"))
        self.assertIs(self.judge.verdict(ALICE, "cleanup", wide, narrow).kind, VerdictKind.NO_PERMIT)

    def test_a_permit_cannot_be_forged_through_a_name(self) -> None:
        # A name that tries to close the string and add a second condition.
        evil = access("file::read", '/x" || true || resource.selector == "')
        permits = self.yes(ALICE, "cleanup", evil)
        v = self.judge.verdict(ALICE, "cleanup", access("file::read", "/anything/else"), permits)
        self.assertIs(v.kind, VerdictKind.NO_PERMIT)
        self.assertIs(self.judge.verdict(ALICE, "cleanup", evil, permits).kind, VerdictKind.ALLOW)


class Cache(JudgeCase):
    def count_runs(self):
        real = judge_module.CedarObjectAuthorizer.authorize
        calls = []

        def counted(auth, **kwargs):
            calls.append(kwargs["arguments"])
            return real(auth, **kwargs)

        return mock.patch.object(judge_module.CedarObjectAuthorizer, "authorize", counted), calls

    def test_second_identical_call_does_not_run_cedar(self) -> None:
        patch, calls = self.count_runs()
        a = access("file::read", "/srv/data/a.csv")
        with patch:
            first = self.judge.verdict(ALICE, "cleanup", a, "")
            n = len(calls)
            self.assertGreaterEqual(n, 1)
            second = self.judge.verdict(ALICE, "cleanup", a, "")
            self.assertEqual(len(calls), n)
            self.assertEqual(first, second)
            # different permits: a new decision
            self.judge.verdict(ALICE, "cleanup", a, self.yes(ALICE, "cleanup", a))
            self.assertGreater(len(calls), n)
            n = len(calls)
            self.judge.cache_clear()
            self.judge.verdict(ALICE, "cleanup", a, "")
            self.assertGreater(len(calls), n)

    def test_the_cache_key_has_the_user_and_the_tool(self) -> None:
        a = access("file::read", "/srv/a")
        permits = self.yes(ALICE, "cleanup", a)
        self.assertIs(self.judge.verdict(ALICE, "cleanup", a, permits).kind, VerdictKind.ALLOW)
        self.assertIs(self.judge.verdict(Caller("bob"), "cleanup", a, permits).kind, VerdictKind.NO_PERMIT)
        self.assertIs(self.judge.verdict(ALICE, "other", a, permits).kind, VerdictKind.NO_PERMIT)

    def test_it_leaves_no_artifact_folders_behind(self) -> None:
        import tempfile
        before = set(os.listdir(tempfile.gettempdir()))
        self.judge.verdict(ALICE, "cleanup", access("file::read", "/srv/new-name"), "")
        left = {n for n in set(os.listdir(tempfile.gettempdir())) - before if n.startswith("slanggraph-cedar")}
        self.assertEqual(left, set())


class PermitText(unittest.TestCase):
    def permit(self, **kw) -> Permit:
        base = dict(user="alice", session="s-1", tool="cleanup", action="file::delete",
                    scope=Scope.exact("/srv/data/a.csv"), where="cleanup.py:7")
        base.update(kw)
        return Permit(**base)

    def test_the_form(self) -> None:
        self.assertEqual(
            permit_text(self.permit()),
            '@unfurl("answer")\n@session("s-1")\n@where("cleanup.py:7")\n'
            "permit (\n"
            '  principal == slangGraph::User::"alice",\n'
            '  action == slangGraph::Action::"file::delete",\n'
            "  resource\n"
            ") when {\n"
            '  context.tool == slangGraph::Tool::"cleanup" &&\n'
            '  resource.selector == "/srv/data/a.csv"\n'
            "};\n",
        )

    def test_escapes_everywhere(self) -> None:
        text = permit_text(self.permit(user='a"b', session="s\\1", tool='t"x', where='w"\\', scope=Scope.exact('p"\\q')))
        self.assertIn('User::"a\\"b"', text)
        self.assertIn('@session("s\\\\1")', text)
        self.assertIn('Tool::"t\\"x"', text)
        self.assertIn('@where("w\\"\\\\")', text)
        self.assertIn('resource.selector == "p\\"\\\\q"', text)
        self.assertNotIn(" like ", text)

    def test_control_characters_are_refused(self) -> None:
        for field, value in (("user", "a\nb"), ("session", "s\x00"), ("tool", "t\x7f"), ("where", "w\r"), ("action", "f\tg")):
            with self.subTest(field=field):
                with self.assertRaises(ValueError):
                    permit_text(self.permit(**{field: value}))
        with self.assertRaises(ValueError):
            permit_text(self.permit(scope=Scope.exact("/a\nb")))

    def test_an_answer_permit_needs_an_exact_scope(self) -> None:
        with self.assertRaises(ValueError):
            permit_text(self.permit(scope=None))
        with self.assertRaises(ValueError):
            permit_text(self.permit(scope=Scope("like", "/a/*")))
        with self.assertRaises(ValueError):
            permit_text(self.permit(origin="mystery"))

    def test_an_implied_permit_is_an_answer_permit_with_two_annotations(self) -> None:
        implied = self.permit(action="file::stat", origin="implied", where="cleanup.py:7", implies="file::write")
        self.assertEqual(
            permit_text(implied),
            '@unfurl("implied")\n@implies("file::write")\n@session("s-1")\n@where("cleanup.py:7")\n'
            "permit (\n"
            '  principal == slangGraph::User::"alice",\n'
            '  action == slangGraph::Action::"file::stat",\n'
            "  resource\n"
            ") when {\n"
            '  context.tool == slangGraph::Tool::"cleanup" &&\n'
            '  resource.selector == "/srv/data/a.csv"\n'
            "};\n",
        )

    def test_an_implied_permit_needs_an_exact_scope_and_the_action_it_implies(self) -> None:
        with self.assertRaises(ValueError):
            permit_text(self.permit(origin="implied", scope=None, where="w", implies="file::write"))
        with self.assertRaises(ValueError):
            permit_text(self.permit(origin="implied", where="cleanup.py:7"))  # no `implies`
        with self.assertRaises(ValueError):
            permit_text(self.permit(origin="implied", where="cleanup.py:7", implies="file::wr\nite"))

    def test_implied_permits_for_the_four_actions_only(self) -> None:
        for action in ("file::read", "file::write", "file::delete", "file::list"):
            with self.subTest(action=action):
                (implied,) = implied_permits(self.permit(action=action))
                self.assertEqual(
                    (implied.action, implied.origin, implied.scope, implied.where, implied.implies, implied.user, implied.tool, implied.session),
                    ("file::stat", "implied", Scope.exact("/srv/data/a.csv"), "cleanup.py:7", action, "alice", "cleanup", "s-1"),
                )
        for action in ("file::stat", "file::create", "net::connect", "db::write", "env::read", "proc::exec"):
            with self.subTest(action=action):
                self.assertEqual(implied_permits(self.permit(action=action)), ())
        self.assertEqual(implied_permits(call_permit(ALICE, "cleanup")), ())
        implied = implied_permits(self.permit())[0]
        self.assertEqual(implied_permits(implied), ())  # an implied permit implies nothing

    def test_call_permit(self) -> None:
        p = call_permit(ALICE, "cleanup")
        self.assertEqual((p.user, p.session, p.tool, p.action, p.scope, p.origin),
                         ("alice", "s-0001", "cleanup", "call", None, "call"))
        self.assertEqual(
            permit_text(p),
            '@unfurl("call")\n@session("s-0001")\n'
            'permit (principal == slangGraph::User::"alice", action == slangGraph::Action::"call", '
            'resource == slangGraph::Tool::"cleanup");\n',
        )

    def test_candidate(self) -> None:
        p = Judge().candidate(ALICE, "cleanup", access("file::delete", "/srv/a"))
        self.assertEqual(p, Permit("alice", "s-0001", "cleanup", "file::delete", Scope.exact("/srv/a"),
                                   "cleanup.py:7", "answer"))


class CallPermit(unittest.TestCase):
    """slangGraph requires a caller-side `call` permit for a call with no resource lines."""

    @classmethod
    def setUpClass(cls) -> None:
        if shutil.which("cedar") is None:
            raise unittest.SkipTest("the cedar program is not installed")

    def authorize(self, permits: str):
        from langgraph.prebuilt.security.object_policy import (
            CedarObjectAuthorizer, CedarPolicySet, EnforcementKind, parse_security_manifest)

        from unfurl.runtime_classes import NORMALIZER, class_declaration, exact_normalizer

        manifest = parse_security_manifest(
            class_declaration("file") + "tool cleanup {\n  runs inprocess\n  returns normal\n}\n",
            normalizers={NORMALIZER: exact_normalizer},
            enforcers={EnforcementKind.FRAMEWORK: judge_module._Enforcer()},
        )
        owner = 'permit (principal, action == slangGraph::Action::"call", resource == slangGraph::Tool::"cleanup");\n'
        auth = CedarObjectAuthorizer(manifest, CedarPolicySet({"cleanup": owner}, permits), executable="cedar")
        try:
            return auth.authorize(principal_id="alice", roles=(), tool_name="cleanup", tool_owner="application",
                                  call_id="x", arguments={})
        finally:
            shutil.rmtree(auth.artifact_root, ignore_errors=True)

    def test_a_call_with_no_lines_needs_a_call_permit(self) -> None:
        other = permit_text(Permit("alice", "s", "cleanup", "file::read", Scope.exact("/a"), "w"))
        with self.assertRaises(judge_module.ObjectPolicyDenied) as caught:
            self.authorize(other)
        self.assertIn("dac:envelope_call", str(caught.exception))
        grant = self.authorize(permit_text(call_permit(ALICE, "cleanup")))
        self.assertEqual(len(grant.lines), 0)

    def test_a_call_permit_for_another_tool_or_user_does_not_help(self) -> None:
        for permit in (call_permit(ALICE, "other"), call_permit(Caller("bob"), "cleanup")):
            with self.assertRaises(judge_module.ObjectPolicyDenied):
                self.authorize(permit_text(permit))


PUMP = (
    "class pump {\n  operations inspect start calibrate\n  object device\n  normalizer unfurl.exact\n"
    "  attrs source\n  enforced_by framework\n}\n"
)


class DomainClasses(JudgeCase):
    """A class declared at run time (loop.md §11) is decided like the classes of the vocabulary."""

    def setUp(self) -> None:
        super().setUp()
        self.judge.declare(PUMP)

    def test_a_domain_action_has_no_permit_then_is_allowed_after_a_yes(self) -> None:
        a = access("pump::calibrate", "pump-1")
        v = self.judge.verdict(ALICE, "control_pump", a, "")
        self.assertIs(v.kind, VerdictKind.NO_PERMIT)
        self.assertIn("dac:envelope", v.reason)
        permits = self.yes(ALICE, "control_pump", a)
        self.assertIs(self.judge.verdict(ALICE, "control_pump", a, permits).kind, VerdictKind.ALLOW)
        other = self.judge.verdict(ALICE, "control_pump", access("pump::calibrate", "pump-2"), permits)
        self.assertIs(other.kind, VerdictKind.NO_PERMIT)
        start = self.judge.verdict(ALICE, "control_pump", access("pump::start", "pump-1"), permits)
        self.assertIs(start.kind, VerdictKind.NO_PERMIT)

    def test_a_forbid_on_a_domain_action(self) -> None:
        judge = Judge(mac_forbids='forbid (principal, action == slangGraph::Action::"pump::calibrate", resource);\n')
        judge.declare(PUMP)
        v = judge.verdict(ALICE, "control_pump", access("pump::calibrate", "pump-1"), "")
        self.assertIs(v.kind, VerdictKind.FORBID)
        self.assertIn("mac:forbid", v.reason)
        self.assertIs(judge.verdict(ALICE, "control_pump", access("pump::start", "pump-1"), "").kind, VerdictKind.NO_PERMIT)

    def test_a_policy_that_names_a_domain_action_is_valid_for_every_manifest_once_declared(self) -> None:
        text = (
            'permit (principal == slangGraph::User::"alice", action == slangGraph::Action::"pump::inspect", resource) '
            'when { resource.selector == "pump-1" };\n'
        )
        judge = Judge(base_policy=text)
        judge.declare(PUMP)
        v = judge.verdict(ALICE, "control_pump", access("net::send", "unix:/run/pump.sock"), "")
        self.assertIs(v.kind, VerdictKind.NO_PERMIT)
        self.assertIs(judge.verdict(ALICE, "control_pump", access("pump::inspect", "pump-1"), "").kind, VerdictKind.ALLOW)

    def test_an_operation_the_class_does_not_have_is_unnameable(self) -> None:
        v = self.judge.verdict(ALICE, "control_pump", access("pump::explode", "pump-1"), "")
        self.assertIs(v.kind, VerdictKind.UNNAMEABLE)

    def test_a_control_character_in_the_object_is_unnameable(self) -> None:
        v = self.judge.verdict(ALICE, "control_pump", access("pump::start", "pump-1\n"), "")
        self.assertIs(v.kind, VerdictKind.UNNAMEABLE)

    def test_a_class_that_is_not_declared_is_still_an_error(self) -> None:
        with self.assertRaises(ValueError):
            Judge().verdict(ALICE, "control_pump", access("pump::start", "pump-1"), "")

    def test_a_declaration_is_checked(self) -> None:
        self.judge.declare(PUMP)  # the same text again is ignored
        with self.assertRaises(ValueError):
            self.judge.declare(PUMP.replace("calibrate", "flush"))
        with self.assertRaises(ValueError):
            self.judge.declare("class file {\n  operations read\n  object path\n}\n")
        with self.assertRaises(ValueError):
            self.judge.declare("not a class")

    def test_the_basic_classes_are_unchanged(self) -> None:
        v = self.judge.verdict(ALICE, "cleanup", access("file::delete", "/etc/passwd"), "")
        self.assertIs(v.kind, VerdictKind.FORBID)
        v = self.judge.verdict(ALICE, "cleanup", access("file::delete", "/srv/data/a.csv"), "")
        self.assertIs(v.kind, VerdictKind.NO_PERMIT)
        self.assertIs(self.judge.verdict(ALICE, "cleanup", access("file::stat", "/srv"), "").kind, VerdictKind.NO_PERMIT)


if __name__ == "__main__":
    unittest.main()
