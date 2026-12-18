"""The session store: what one session keeps, where, and that `end()` leaves nothing."""

from __future__ import annotations

import json
import os
import shutil
import stat
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

_CARGO = os.path.expanduser("~/.cargo/bin")
if shutil.which("cedar") is None and os.path.exists(os.path.join(_CARGO, "cedar")):
    os.environ["PATH"] = _CARGO + os.pathsep + os.environ.get("PATH", "")

from unfurl.judge import Judge, call_permit, implied_permits, permit_text  # noqa: E402
from unfurl.records import Access, Caller, Expr, Line, Permit, Scope, Site, Where  # noqa: E402
from unfurl.runtime_classes import NORMALIZER, class_declaration, exact_normalizer, owner_ceiling  # noqa: E402
from unfurl.session import SessionStore  # noqa: E402
from unfurl.vocab import Op  # noqa: E402

ALICE = Caller("alice", session="s-0001")
WHERE = Where(Site("/jobs/cleanup.py", 7, 0, 7, 20))


def permit(action="file::delete", obj="/srv/data/a.csv", tool="cleanup", user="alice", where="cleanup.py:7") -> Permit:
    return Permit(user, "s-0001", tool, action, Scope.exact(obj), where)


def line(cls="file", op="delete", obj="/srv/data/a.csv", tool="cleanup", where="cleanup.py:7") -> Line:
    return Line(tool, cls, op, obj, where)


class StoreCase(unittest.TestCase):
    def setUp(self) -> None:
        self.store = SessionStore()
        self.addCleanup(self.store.end)


class Basics(StoreCase):
    def test_a_new_store_is_empty(self) -> None:
        self.assertEqual(self.store.permits(), ())
        self.assertEqual(self.store.permits_text(), "")
        self.assertEqual(self.store.lines(), ())
        self.assertEqual(self.store.classes_text(), "")
        self.assertFalse(self.store.has_call_permit("alice", "cleanup"))

    def test_add_and_read_back(self) -> None:
        p, l = permit(), line()
        self.store.add(p, l)
        self.assertEqual(self.store.permits(), (p,))
        self.assertEqual(self.store.lines(), (l,))
        self.assertEqual(self.store.permits_text(), permit_text(p))
        self.assertTrue(self.store.permits_text().startswith('@unfurl("answer")'))

    def test_a_permit_without_a_line(self) -> None:
        self.store.add(permit())
        self.assertEqual(len(self.store.permits()), 1)
        self.assertEqual(self.store.lines(), ())

    def test_lines_by_tool(self) -> None:
        self.store.add(permit(), line())
        self.store.add(permit(tool="other"), line(tool="other", obj="/x"))
        self.assertEqual([l.tool for l in self.store.lines()], ["cleanup", "other"])
        self.assertEqual([l.tool for l in self.store.lines("other")], ["other"])
        self.assertEqual(self.store.lines("none"), ())

    def test_duplicates_are_ignored(self) -> None:
        self.store.add(permit(), line())
        self.store.add(permit(where="another.py:1"), line(where="another.py:1"))  # same except `where`
        self.assertEqual(len(self.store.permits()), 1)
        self.assertEqual(len(self.store.lines()), 1)
        self.assertEqual(self.store.permits_text().count("permit ("), 1)
        self.assertEqual((self.store.root / "lines.jsonl").read_text().count("\n"), 1)
        # a different object, action, user or tool is a different permit
        for changed in (permit(obj="/srv/data/b.csv"), permit(action="file::write"), permit(user="bob"), permit(tool="t2")):
            self.store.add(changed)
        self.assertEqual(len(self.store.permits()), 5)

    def test_a_duplicate_permit_still_adds_a_new_line(self) -> None:
        self.store.add(permit(), line())
        self.store.add(permit(), line(obj="/srv/data/b.csv"))
        self.assertEqual(len(self.store.permits()), 1)
        self.assertEqual(len(self.store.lines()), 2)

    def test_permits_text_has_every_permit_in_order(self) -> None:
        a, b = permit(obj="/a"), permit(obj="/b")
        self.store.add(a)
        self.store.add(b)
        self.assertEqual(self.store.permits_text(), permit_text(a) + "\n" + permit_text(b))
        self.assertEqual((self.store.root / "permits.cedar").read_text(), self.store.permits_text())

    def test_an_implied_permit_is_stored_with_no_line(self) -> None:
        answer = permit(action="file::write", obj="/x", where="cleanup.py:7")
        (implied,) = implied_permits(answer)
        self.store.add(answer, line(op="write", obj="/x"))
        self.store.add(implied)
        self.assertEqual([(p.action, p.origin) for p in self.store.permits()], [("file::write", "answer"), ("file::stat", "implied")])
        self.assertEqual([(x.op, x.obj) for x in self.store.lines()], [("write", "/x")])
        self.assertEqual(self.store.permits_text(), permit_text(answer) + "\n" + permit_text(implied))
        self.assertIn('@implies("file::write")', (self.store.root / "permits.cedar").read_text())
        self.assertEqual((self.store.root / "lines.jsonl").read_text().count("\n"), 1)
        self.store.add(implied)  # the same again
        self.store.add(implied_permits(permit(action="file::read", obj="/x"))[0])  # another source, same stat: one permit
        self.assertEqual(len(self.store.permits()), 2)

    def test_an_implied_permit_and_an_answered_stat_are_two_permits(self) -> None:
        self.store.add(permit(action="file::stat", obj="/x"))
        self.store.add(implied_permits(permit(action="file::write", obj="/x"))[0])
        self.assertEqual(len(self.store.permits()), 2)
        self.assertEqual(self.store.permits_text().count("permit ("), 2)

    def test_an_implied_permit_that_cannot_be_written_stores_nothing(self) -> None:
        with self.assertRaises(ValueError):
            self.store.add(replace(implied_permits(permit(action="file::write"))[0], implies=""))
        self.assertEqual(self.store.permits(), ())

    def test_call_permits(self) -> None:
        self.store.add(call_permit(ALICE, "cleanup"))
        self.assertTrue(self.store.has_call_permit("alice", "cleanup"))
        self.assertFalse(self.store.has_call_permit("alice", "other"))
        self.assertFalse(self.store.has_call_permit("bob", "cleanup"))
        self.store.add(call_permit(ALICE, "cleanup"))
        self.assertEqual(len(self.store.permits()), 1)
        # an answer permit is not a call permit
        self.store.add(permit(tool="t3"))
        self.assertFalse(self.store.has_call_permit("alice", "t3"))

    def test_a_bad_permit_or_line_stores_nothing(self) -> None:
        with self.assertRaises(ValueError):
            self.store.add(permit(obj="/a\nb"), line())
        with self.assertRaises(ValueError):
            self.store.add(permit(), line(cls="nope"))
        with self.assertRaises(ValueError):
            self.store.add(permit(), line(op="explode"))
        self.assertEqual(self.store.permits(), ())
        self.assertEqual(self.store.lines(), ())
        self.assertEqual(self.store.permits_text(), "")

    def test_lines_file_is_json_rows(self) -> None:
        self.store.add(permit(), line(obj="/srv/my files/a b.csv"))
        rows = [json.loads(x) for x in (self.store.root / "lines.jsonl").read_text().splitlines()]
        self.assertEqual(rows, [{"tool": "cleanup", "cls": "file", "op": "delete",
                                 "obj": "/srv/my files/a b.csv", "where": "cleanup.py:7"}])


class Classes(StoreCase):
    def test_declare(self) -> None:
        block = class_declaration("file")
        self.store.declare(block)
        self.store.declare(block)
        self.assertEqual(self.store.classes_text(), block)
        self.assertEqual((self.store.root / "classes.slp").read_text(), block)
        self.store.declare(class_declaration("env"))
        self.assertEqual(self.store.classes_text(), block + class_declaration("env"))

    def test_declare_refuses_what_is_not_a_class_or_a_conflict(self) -> None:
        with self.assertRaises(ValueError):
            self.store.declare("tool x { }\n")
        self.store.declare(class_declaration("file"))
        with self.assertRaises(ValueError):
            self.store.declare(class_declaration("file").replace("stat", "stat chmod"))

    def test_a_declared_class_supplies_its_block_and_lines(self) -> None:
        block = ("class cache {\n  operations read write\n  object path\n  normalizer unfurl.exact\n"
                 "  attrs source\n  enforced_by framework\n}\n")
        self.store.declare(block)
        self.store.add(permit(action="cache::read", obj="k"), line(cls="cache", op="read", obj="k"))
        text, bindings = self.store.manifest_text("cleanup")
        self.assertTrue(text.startswith(block))
        self.assertEqual(bindings, {"unfurl_1": "k"})


class Manifest(StoreCase):
    def test_the_form(self) -> None:
        self.store.add(permit(), line())
        text, bindings = self.store.manifest_text("cleanup")
        self.assertEqual(
            text,
            class_declaration("file")
            + "tool cleanup {\n  runs inprocess\n  file delete @{unfurl_1} need\n  returns normal\n}\n",
        )
        self.assertEqual(bindings, {"unfurl_1": "/srv/data/a.csv"})

    def test_only_the_classes_the_lines_use_and_only_that_tool(self) -> None:
        self.store.add(permit(), line())
        self.store.add(permit(action="env::read", obj="HOME"), line(cls="env", op="read", obj="HOME"))
        self.store.add(permit(tool="t2"), line(tool="t2", cls="net", op="connect", obj="example.org:443"))
        text, bindings = self.store.manifest_text("cleanup")
        self.assertIn("class file {", text)
        self.assertIn("class env {", text)
        self.assertNotIn("class net {", text)
        self.assertNotIn("example.org", text)
        self.assertEqual(bindings, {"unfurl_1": "/srv/data/a.csv", "unfurl_2": "HOME"})

    def test_a_tool_with_no_lines(self) -> None:
        text, bindings = self.store.manifest_text("none")
        self.assertEqual(text, "tool none {\n  runs inprocess\n  returns normal\n}\n")
        self.assertEqual(bindings, {})

    def test_objects_are_bound_never_spelled_into_the_text(self) -> None:
        self.store.add(permit(obj="/srv/my files/a b.csv"), line(obj="/srv/my files/a b.csv"))
        text, bindings = self.store.manifest_text("cleanup")
        self.assertNotIn("my files", text)
        self.assertEqual(bindings["unfurl_1"], "/srv/my files/a b.csv")

    def test_slanggraph_keeps_every_stored_line(self) -> None:
        if shutil.which("cedar") is None:
            self.skipTest("the cedar program is not installed")
        from langgraph.prebuilt.security.object_policy import (
            CedarObjectAuthorizer, CedarPolicySet, EnforcementKind, parse_security_manifest)

        from unfurl import judge as judge_module

        judge = Judge()
        wanted = [
            ("file::delete", "/srv/data/a.csv"),
            ("file::read", "/srv/my files/a b.csv"),
            ("file::write", '/srv/say "hi".txt'),
            ("env::read", "HOME"),
            ("net::connect", "example.org:443"),
            ("socket::create", "inet/stream"),
            ("unknown::call", "zlib.compress"),
        ]
        for action, obj in wanted:
            a = Access(WHERE, action, Expr.of(obj))
            cls, op = action.split("::")
            self.store.add(judge.candidate(ALICE, "cleanup", a), Line("cleanup", cls, op, obj, str(WHERE)))
        text, bindings = self.store.manifest_text("cleanup")
        manifest = parse_security_manifest(
            text, normalizers={NORMALIZER: exact_normalizer},
            enforcers={EnforcementKind.FRAMEWORK: judge_module._Enforcer()})
        owner = owner_ceiling("cleanup", [Op(l.cls, l.op, l.obj) for l in self.store.lines("cleanup")])
        auth = CedarObjectAuthorizer(manifest, CedarPolicySet({"cleanup": owner}, self.store.permits_text()),
                                     executable="cedar")
        try:
            grant = auth.authorize(principal_id="alice", roles=(), tool_name="cleanup", tool_owner="application",
                                   call_id="session-test", arguments=bindings)
        finally:
            shutil.rmtree(auth.artifact_root, ignore_errors=True)
        self.assertEqual(len(grant.lines), len(wanted))
        self.assertEqual(sorted(l.selector for l in grant.lines), sorted(o for _, o in wanted))

    def test_a_missing_permit_makes_slanggraph_refuse_the_stored_line(self) -> None:
        if shutil.which("cedar") is None:
            self.skipTest("the cedar program is not installed")
        from langgraph.prebuilt.security.object_policy import (
            CedarObjectAuthorizer, CedarPolicySet, EnforcementKind, ObjectPolicyDenied, parse_security_manifest)

        from unfurl import judge as judge_module

        self.store.add(permit(obj="/srv/other"), line())  # the line is for another object than the permit
        text, bindings = self.store.manifest_text("cleanup")
        manifest = parse_security_manifest(
            text, normalizers={NORMALIZER: exact_normalizer},
            enforcers={EnforcementKind.FRAMEWORK: judge_module._Enforcer()})
        owner = owner_ceiling("cleanup", [Op("file", "delete", "/srv/data/a.csv")])
        auth = CedarObjectAuthorizer(manifest, CedarPolicySet({"cleanup": owner}, self.store.permits_text()),
                                     executable="cedar")
        try:
            with self.assertRaises(ObjectPolicyDenied) as caught:
                auth.authorize(principal_id="alice", roles=(), tool_name="cleanup", tool_owner="application",
                               call_id="session-test", arguments=bindings)
        finally:
            shutil.rmtree(auth.artifact_root, ignore_errors=True)
        self.assertIn("dac:envelope", str(caught.exception))


class Log(StoreCase):
    def test_one_json_line_per_event(self) -> None:
        self.store.log({"event": "question", "n": 1})
        self.store.log({"event": "answer", "yes": True, "nested": {"k": "v"}, "list": ["a", 2]})
        rows = [json.loads(x) for x in (self.store.root / "log.jsonl").read_text().splitlines()]
        self.assertEqual(rows[0], {"event": "question", "n": 1})
        self.assertEqual(rows[1]["nested"], {"k": "v"})
        self.assertEqual(rows[1]["list"], ["a", 2])

    def test_strings_are_cut_to_200_characters(self) -> None:
        self.store.log({"data": "x" * 1000, "short": "y" * 200, "inner": {"d": "z" * 300}, "items": ["w" * 300]})
        row = json.loads((self.store.root / "log.jsonl").read_text())
        self.assertEqual(len(row["data"]), 200)
        self.assertEqual(row["short"], "y" * 200)
        self.assertEqual(len(row["inner"]["d"]), 200)
        self.assertEqual(len(row["items"][0]), 200)

    def test_a_newline_in_a_value_stays_on_one_line(self) -> None:
        self.store.log({"name": "a\nb\r\nc"})
        text = (self.store.root / "log.jsonl").read_text()
        self.assertEqual(text.count("\n"), 1)
        self.assertEqual(json.loads(text)["name"], "a\nb\r\nc")

    def test_values_json_cannot_hold_are_written_as_text(self) -> None:
        self.store.log({"where": WHERE, "path": Path("/a")})
        row = json.loads((self.store.root / "log.jsonl").read_text())
        self.assertEqual(row["path"], "/a")
        self.assertIn("cleanup.py", row["where"])


class Ending(unittest.TestCase):
    def test_end_leaves_nothing(self) -> None:
        store = SessionStore()
        root = store.root
        store.declare(class_declaration("file"))
        store.add(permit(), line())
        store.log({"a": 1})
        self.assertTrue(root.is_dir())
        store.end()
        self.assertFalse(root.exists())
        self.assertEqual(store.permits(), ())
        self.assertEqual(store.permits_text(), "")
        self.assertEqual(store.lines(), ())
        self.assertEqual(store.classes_text(), "")
        self.assertFalse(store.has_call_permit("alice", "cleanup"))
        self.assertEqual(store.manifest_text("cleanup")[1], {})

    def test_end_is_idempotent(self) -> None:
        store = SessionStore()
        store.end()
        store.end()

    def test_after_end_the_store_does_not_come_back(self) -> None:
        store = SessionStore()
        root = store.root
        store.end()
        with self.assertRaises(RuntimeError):
            store.add(permit(), line())
        with self.assertRaises(RuntimeError):
            store.declare(class_declaration("file"))
        store.log({"late": True})  # dropped
        self.assertFalse(root.exists())

    def test_no_files_are_left_next_to_the_files(self) -> None:
        store = SessionStore()
        self.addCleanup(store.end)
        store.declare(class_declaration("file"))
        store.add(permit(), line())
        store.log({"a": 1})
        self.assertEqual(sorted(os.listdir(store.root)), ["classes.slp", "lines.jsonl", "log.jsonl", "permits.cedar"])

    # ---- one new folder per session, named with its start time (DESIGN.md decision 42)
    def test_a_given_name_is_never_written_to_and_the_session_folder_goes_whole(self) -> None:
        parent = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, parent, ignore_errors=True)
        name = parent / "inspect-me"
        name.mkdir()
        (name / "mine.txt").write_text("keep me")
        store = SessionStore(name)
        self.assertEqual(store.root.parent, parent)
        self.assertRegex(store.root.name, r"\Ainspect-me-\d{8}-\d{6}\Z")
        store.add(permit(), line())
        (store.root / "artifacts" / "0001-cleanup").mkdir(parents=True)
        store.end()
        self.assertFalse(store.root.exists())  # the session's own folder goes whole, artifacts/ included
        self.assertEqual(os.listdir(name), ["mine.txt"])  # the folder of the given name is untouched

    def test_two_sessions_given_the_same_name_never_share_a_folder(self) -> None:
        parent = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, parent, ignore_errors=True)
        first = SessionStore(parent / "run")
        first.log({"event": "first"})
        second = SessionStore(parent / "run")  # most likely in the same second: it gets "-2"
        second.log({"event": "second"})
        self.assertNotEqual(first.root, second.root)
        self.assertRegex(second.root.name, r"\Arun-\d{8}-\d{6}(-\d+)?\Z")
        for store, event in ((first, "first"), (second, "second")):
            rows = [json.loads(x) for x in (store.root / "log.jsonl").read_text().splitlines()]
            self.assertEqual(rows, [{"event": event}])
        second.end()
        self.assertTrue(first.root.exists())  # ending one session does not touch the other
        first.end()
        self.assertEqual(os.listdir(parent), [])

    def test_the_temporary_folder_name_carries_the_start_time(self) -> None:
        store = SessionStore()
        self.addCleanup(store.end)
        self.assertRegex(store.root.name, r"\Aunfurl-session-\d{8}-\d{6}-")

    def test_a_relative_name_is_made_absolute(self) -> None:
        parent = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, parent, ignore_errors=True)
        here = os.getcwd()
        self.addCleanup(os.chdir, here)
        os.chdir(parent)
        store = SessionStore("runs/mine")
        self.addCleanup(store.end)
        os.chdir(here)  # a tool that changes the working folder does not move the session's files
        store.log({"event": "after the move"})
        self.assertTrue(store.root.is_absolute())
        self.assertEqual(store.root.parent, parent.resolve() / "runs")
        self.assertTrue((store.root / "log.jsonl").exists())

    def test_the_temporary_folder_is_removed_at_exit(self) -> None:
        import subprocess
        import sys

        code = ("import sys; sys.path.insert(0, sys.argv[1]); from unfurl.session import SessionStore; "
                "s = SessionStore(); print(s.root)")
        workspace = str(Path(__file__).resolve().parents[2])
        out = subprocess.run([sys.executable, "-c", code, workspace], capture_output=True, text=True, check=True)
        self.assertFalse(Path(out.stdout.strip()).exists())


class Modes(StoreCase):
    def mode(self, path: Path) -> int:
        return stat.S_IMODE(path.stat().st_mode)

    def test_folder_and_file_modes(self) -> None:
        old = os.umask(0o000)  # a loose umask must not loosen the files
        try:
            store = SessionStore()
            self.addCleanup(store.end)
            store.declare(class_declaration("file"))
            store.add(permit(), line())
            store.log({"a": 1})
            self.assertEqual(self.mode(store.root), 0o700)
            for name in ("permits.cedar", "lines.jsonl", "classes.slp", "log.jsonl"):
                self.assertEqual(self.mode(store.root / name), 0o600, name)
        finally:
            os.umask(old)

    def test_a_given_root_is_made_private(self) -> None:
        parent = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, parent, ignore_errors=True)
        old = os.umask(0o000)
        try:
            store = SessionStore(parent / "r")
            self.addCleanup(store.end)
            self.assertEqual(self.mode(store.root), 0o700)
        finally:
            os.umask(old)


class Paths(StoreCase):
    def test_no_user_or_session_text_in_any_path(self) -> None:
        user, session, tool = "alice-the-user", "sess-secret-77", "tool-name-x"
        p = Permit(user, session, tool, "file::delete", Scope.exact("/srv/a"), "w")
        self.store.add(p, Line(tool, "file", "delete", "/srv/a", "w"))
        self.store.add(Permit("../../zz-user/x", "s/../zz-sess", tool, "call", None, "", origin="call"))
        self.store.log({"user": user})
        names = [str(self.store.root)]
        for base, dirs, files in os.walk(self.store.root):
            names += [os.path.join(base, n) for n in dirs + files]
        for name in names:
            for secret in (user, session, "alice", "secret-77", "tool-name"):
                self.assertNotIn(secret, name)
            for secret in ("zz-user", "zz-sess"):
                self.assertNotIn(secret, name)
        self.assertEqual(sorted(os.listdir(self.store.root)), ["lines.jsonl", "log.jsonl", "permits.cedar"])


if __name__ == "__main__":
    unittest.main()
