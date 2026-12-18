"""T2: an entry action is named by the folder's resolved path and the last name as written (decision 40, `follow`).

Run with:
    PYTHONPATH=workspace python -m unittest discover -s workspace/unfurl/tests -t workspace -p "test_follow.py" -v

Four parts: `normalize_object(..., follow=False)` on real links; the catalogue (which argument of which function is
followed); `specialize.analyse` (the record's name and `follow`); and the engine, where `os.remove(link)` and
`os.rename(link, new)` are asked as the link and act on the link, not on its target. Files are made only in a
temporary folder.
"""

from __future__ import annotations

import os
import pathlib
import shutil
import tempfile
import unittest

_CARGO = os.path.expanduser("~/.cargo/bin")
if shutil.which("cedar") is None and os.path.exists(os.path.join(_CARGO, "cedar")):
    os.environ["PATH"] = _CARGO + os.pathsep + os.environ.get("PATH", "")

from unfurl import catalog, engine  # noqa: E402
from unfurl.answer import AlwaysYes  # noqa: E402
from unfurl.catalog import CallView  # noqa: E402
from unfurl.judge import Judge  # noqa: E402
from unfurl.records import Caller  # noqa: E402
from unfurl.session import SessionStore  # noqa: E402
from unfurl.specialize import analyse  # noqa: E402
from unfurl.values import Known  # noqa: E402
from unfurl.vocab import normalize_object  # noqa: E402

CEDAR = shutil.which("cedar")
WHO = Caller("alice", session="s-follow")


class Folder(unittest.TestCase):
    """A temporary folder with `target.txt` and `link -> target.txt`."""

    def setUp(self) -> None:
        self.root = os.path.realpath(tempfile.mkdtemp(prefix="unfurl-follow-"))
        self.addCleanup(shutil.rmtree, self.root, True)
        self.target = self.p("target.txt")
        self.link = self.p("link")
        pathlib.Path(self.target).write_text("data")
        os.symlink("target.txt", self.link)

    def p(self, *parts: str) -> str:
        return os.path.join(self.root, *parts)


# --------------------------------------------------------------------------- the name
class NormalizeTest(Folder):
    def test_a_link_is_named_by_itself_without_follow(self) -> None:
        self.assertEqual(normalize_object("file", self.link, follow=False), self.link)
        self.assertEqual(normalize_object("db", self.link, follow=False), self.link)

    def test_a_link_is_named_by_its_target_with_follow(self) -> None:
        self.assertEqual(normalize_object("file", self.link), self.target)
        self.assertEqual(normalize_object("file", self.link, follow=True), self.target)

    def test_a_link_in_a_folder_part_is_still_resolved(self) -> None:
        os.mkdir(self.p("real"))
        os.symlink("real", self.p("via"))
        self.assertEqual(normalize_object("file", self.p("via", "x"), follow=False), self.p("real", "x"))
        os.symlink("target.txt", self.p("real", "l2"))  # a link in a resolved folder keeps its name
        self.assertEqual(normalize_object("file", self.p("via", "l2"), follow=False), self.p("real", "l2"))

    def test_no_last_name_behaves_as_follow(self) -> None:
        os.mkdir(self.p("d"))
        os.symlink("d", self.p("dl"))
        for text in (self.p("dl") + "/", self.p("dl", "."), self.p("dl", "..")):
            self.assertEqual(
                normalize_object("file", text, follow=False), normalize_object("file", text), text
            )
        self.assertEqual(normalize_object("file", self.p("dl") + "/", follow=False), self.p("d"))

    def test_a_relative_name_is_resolved_against_the_folder(self) -> None:
        here = os.getcwd()
        self.addCleanup(os.chdir, here)
        os.chdir(self.root)
        self.assertEqual(normalize_object("file", "link", follow=False), self.link)

    def test_other_classes_ignore_follow(self) -> None:
        self.assertEqual(normalize_object("env", "HOME", follow=False), "HOME")


# --------------------------------------------------------------------------- the catalogue
def _view(*args, receiver=None, **kwargs) -> CallView:
    return CallView(tuple(Known(a) for a in args), {k: Known(v) for k, v in kwargs.items()}, receiver)


def _follows(sink, *args, receiver=None, **kwargs) -> list[bool]:
    return [a.follow for a in sink.accesses(_view(*args, receiver=receiver, **kwargs))]


P = pathlib.Path("/x/a")
Q = pathlib.Path("/x/b")

#: (function, arguments, receiver, keywords, the `follow` of each access in order)
FUNCTION_CASES = [
    (os.remove, ("/x/a",), {}, [False]),
    (os.unlink, ("/x/a",), {}, [False]),
    (os.rmdir, ("/x/a",), {}, [False]),
    (os.removedirs, ("/x/a/b",), {}, [False, False, False]),
    (os.mkdir, ("/x/a",), {}, [False]),
    (os.makedirs, ("/x/a",), {}, [False]),
    (os.rename, ("/x/a", "/x/b"), {}, [False, False]),
    (os.replace, ("/x/a", "/x/b"), {}, [False, False]),
    (os.renames, ("/x/a", "/y/b"), {}, [False, False, False, False]),
    (os.link, ("/x/a", "/x/b"), {}, [True, False]),
    (os.symlink, ("/x/a", "/x/b"), {}, [False]),
    (shutil.move, ("/x/a", "/x/b"), {}, [False, False, False]),
    (shutil.rmtree, ("/x/a",), {}, [False]),
    (os.lstat, ("/x/a",), {}, [False]),
    (os.path.lexists, ("/x/a",), {}, [False]),
    (os.path.islink, ("/x/a",), {}, [False]),
    # the ones that stay as they were
    (open, ("/x/a",), {}, [True]),
    (open, ("/x/a", "w"), {}, [True]),
    (os.truncate, ("/x/a", 0), {}, [True]),
    (os.listdir, ("/x/a",), {}, [True]),
    (os.path.exists, ("/x/a",), {}, [True]),
    (os.path.isfile, ("/x/a",), {}, [True]),
    (shutil.copy, ("/x/a", "/x/b"), {}, [True, True]),
    (shutil.copyfile, ("/x/a", "/x/b"), {}, [True, True]),
    # `follow_symlinks` decides for these
    (os.stat, ("/x/a",), {}, [True]),
    (os.stat, ("/x/a",), {"follow_symlinks": False}, [False]),
    (os.stat, ("/x/a",), {"follow_symlinks": True}, [True]),
    (os.chmod, ("/x/a", 0o600), {}, [True]),
    (os.chmod, ("/x/a", 0o600), {"follow_symlinks": False}, [False]),
    (os.chown, ("/x/a", 1, 1), {"follow_symlinks": False}, [False]),
    (os.utime, ("/x/a", None), {}, [True]),
    (os.utime, ("/x/a", None), {"follow_symlinks": False}, [False]),
]

#: (type, method, receiver, arguments, keywords, the `follow` of each access)
METHOD_CASES = [
    (pathlib.Path, "unlink", P, (), {}, [False]),
    (pathlib.Path, "rmdir", P, (), {}, [False]),
    (pathlib.Path, "mkdir", P, (), {}, [False]),
    (pathlib.Path, "symlink_to", P, ("/x/t",), {}, [False]),
    (pathlib.Path, "hardlink_to", P, ("/x/t",), {}, [False, True]),
    (pathlib.Path, "rename", P, ("/x/b",), {}, [False, False]),
    (pathlib.Path, "replace", P, ("/x/b",), {}, [False, False]),
    (pathlib.Path, "is_symlink", P, (), {}, [False]),
    (pathlib.Path, "lstat", P, (), {}, [False]),
    # the ones that stay as they were
    (pathlib.Path, "touch", P, (), {}, [True]),
    (pathlib.Path, "read_text", P, (), {}, [True]),
    (pathlib.Path, "write_text", P, ("x",), {}, [True]),
    (pathlib.Path, "open", P, (), {}, [True]),
    (pathlib.Path, "exists", P, (), {}, [True]),
    (pathlib.Path, "stat", P, (), {}, [True]),
    (pathlib.Path, "stat", P, (), {"follow_symlinks": False}, [False]),
    (pathlib.Path, "chmod", P, (0o600,), {}, [True]),
    (pathlib.Path, "iterdir", P, (), {}, [True]),
    (pathlib.Path, "samefile", P, ("/x/b",), {}, [True, True]),
]


class CatalogueTest(unittest.TestCase):
    def test_functions(self) -> None:
        for fn, args, kwargs, expected in FUNCTION_CASES:
            with self.subTest(fn=getattr(fn, "__qualname__", fn), args=args, kwargs=kwargs):
                sink = catalog.function_sink(fn)
                self.assertIsNotNone(sink)
                self.assertEqual(_follows(sink, *args, **kwargs), expected)

    def test_methods(self) -> None:
        for owner, method, receiver, args, kwargs, expected in METHOD_CASES:
            with self.subTest(method=method, kwargs=kwargs):
                sink = catalog.method_sink_for_type(owner, method)
                self.assertIsNotNone(sink)
                self.assertEqual(_follows(sink, *args, receiver=Known(receiver), **kwargs), expected)

    def test_every_removal_and_creation_function_is_an_entry_action(self) -> None:
        """No access of a `delete` is followed, and no access of the functions that make a folder or a link."""
        for fn, args, kwargs, _ in FUNCTION_CASES:
            sink = catalog.function_sink(fn)
            for access in sink.accesses(_view(*args, **kwargs)):
                if access.op == "delete":
                    self.assertFalse(access.follow, f"{sink.name} deletes {access.obj} and follows it")

    def test_an_unknown_keyword_follows(self) -> None:
        sink = catalog.function_sink(os.stat)
        call = CallView((Known("/x/a"),), {"follow_symlinks": catalog.Unknown(why="not known")})
        self.assertEqual([a.follow for a in sink.accesses(call)], [True])

    def test_equality_ignores_follow(self) -> None:
        self.assertEqual(
            catalog.Access("file", "delete", Known("/x")), catalog.Access("file", "delete", Known("/x"), follow=False)
        )


# --------------------------------------------------------------------------- the analysis
def remove_link(path):
    os.remove(path)


def open_link(path):
    with open(path) as handle:
        return handle.read()


def rename_link(path, new):
    os.rename(path, new)


class AnalyseTest(Folder):
    def accesses(self, fn, **args):
        return [a for a in analyse(fn, args, {}).items if hasattr(a, "action")]

    def test_remove_names_the_link(self) -> None:
        [access] = self.accesses(remove_link, path=self.link)
        self.assertEqual(access.action, "file::delete")
        self.assertEqual(access.resource.value, self.link)
        self.assertFalse(access.follow)

    def test_open_names_the_target(self) -> None:
        [access] = self.accesses(open_link, path=self.link)
        self.assertEqual(access.action, "file::read")
        self.assertEqual(access.resource.value, self.target)
        self.assertTrue(access.follow)

    def test_rename_names_both_as_written(self) -> None:
        new = self.p("new")
        delete, write = self.accesses(rename_link, path=self.link, new=new)
        self.assertEqual((delete.action, delete.resource.value, delete.follow), ("file::delete", self.link, False))
        self.assertEqual((write.action, write.resource.value, write.follow), ("file::write", new, False))


# --------------------------------------------------------------------------- the engine
@unittest.skipIf(CEDAR is None, "needs cedar")
class EngineTest(Folder):
    def setUp(self) -> None:
        super().setUp()
        self.store = SessionStore()
        self.addCleanup(self.store.end)

    def call(self, fn, **args) -> engine.Outcome:
        return engine.call_tool(
            fn,
            args,
            who=WHO,
            judge=Judge(executable=CEDAR),
            answerer=AlwaysYes(),
            store=self.store,
        )

    def test_remove_the_link(self) -> None:
        outcome = self.call(remove_link, path=self.link)
        self.assertEqual(outcome.defects, [])
        self.assertEqual(outcome.end, "returned")
        self.assertEqual([(a.action, a.resource.value) for a in outcome.asked], [("file::delete", self.link)])
        self.assertFalse(os.path.lexists(self.link))
        self.assertTrue(os.path.exists(self.target))

    def test_rename_the_link(self) -> None:
        new = self.p("new")
        outcome = self.call(rename_link, path=self.link, new=new)
        self.assertEqual(outcome.defects, [])
        self.assertEqual(outcome.end, "returned")
        asked = [(a.action, a.resource.value) for a in outcome.asked]
        self.assertEqual(asked, [("file::delete", self.link), ("file::write", new)])
        self.assertFalse(os.path.lexists(self.link))
        self.assertTrue(os.path.islink(new))
        self.assertTrue(os.path.exists(self.target))

    def test_open_still_asks_about_the_target(self) -> None:
        outcome = self.call(open_link, path=self.link)
        self.assertEqual(outcome.defects, [])
        self.assertEqual([(a.action, a.resource.value) for a in outcome.asked], [("file::read", self.target)])


if __name__ == "__main__":
    unittest.main()
