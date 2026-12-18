"""`failure_analysis`: what the analysis missed, found by the audit hooks in recording mode (decision 16).

Run with:
    PYTHONPATH=workspace .uv-venv/bin/python -m unittest discover -s workspace/unfurl/tests -t workspace -p "test_failure_analysis.py" -v

Two halves:
- `missed(observed, performed)` on records and operations made by hand: what covers what, and the reasons;
- real calls through `engine.Call`, watched: a tool whose accesses the analysis names (nothing missed), tools that
  reach a file through a library call the catalogue does not know or through code the analysis could not follow
  (one `Missed` each), the monitor's internal accesses (imports), and that watching changes nothing.

The tools are defined here, in a file, because the analysis reads their source. Files are made in a temporary folder.
"""

from __future__ import annotations

import os
import shutil
import tempfile
import unittest

_CARGO = os.path.expanduser("~/.cargo/bin")
if shutil.which("cedar") is None and os.path.exists(os.path.join(_CARGO, "cedar")):
    os.environ["PATH"] = _CARGO + os.pathsep + os.environ.get("PATH", "")

from unfurl.answer import AlwaysYes  # noqa: E402
from unfurl.engine import Call, call_tool  # noqa: E402
from unfurl.failure_analysis import Missed, missed, watching  # noqa: E402
from unfurl.judge import Judge  # noqa: E402
from unfurl.records import Access, Caller, Expr, Result, Site, Where  # noqa: E402
from unfurl.session import SessionStore  # noqa: E402
from unfurl.vocab import Op  # noqa: E402

WHO = Caller("alice", session="s-fa")


# --------------------------------------------------------------------------- the tools
def read_one(path: str) -> str:
    with open(path) as f:
        return f.read()


def write_one(path: str) -> str:
    with open(path, "w") as f:
        f.write("data")
    return "ok"


def copy_and_remove(src: str, dst: str) -> str:
    import shutil as sh

    sh.copy(src, dst)
    os.remove(src)
    return "ok"


def zip_check(path: str) -> str:
    import zipfile

    return str(zipfile.is_zipfile(path))  # opens the file; the catalogue does not know `zipfile.is_zipfile`


def compare_files(path: str) -> str:
    import filecmp

    return str(filecmp.cmp(path, path, shallow=False))  # a module the analysis cannot walk into


def read_and_zip(path: str, other: str) -> str:
    import zipfile

    with open(path) as f:
        text = f.read()
    return text + str(zipfile.is_zipfile(other))


def import_only(path: str) -> str:
    import colorsys  # a lazy import: the interpreter reads files, the tool did not

    return str(colorsys.rgb_to_hsv(0.1, 0.2, 0.3))


def read_two_ways(path: str) -> str:
    with open(path) as f:
        first = f.read()
    with open(path) as f:
        return first + f.read()


# --------------------------------------------------------------------------- helpers
def op(cls: str, name: str, obj: str) -> Op:
    return Op(cls, name, obj)


def record(action: str, resource: str, line: int = 1) -> tuple[Access, Result, str]:
    access = Access(Where(Site("t.py", line, 0, line, 9)), action, Expr.of(resource))
    return access, Result(None), "tool"


class MissedUnitTest(unittest.TestCase):
    def test_a_record_of_the_same_class_operation_and_object_covers(self) -> None:
        performed = [record("file::read", "/d/a"), record("file::write", "/d/b", 2), record("proc::exec", "/usr/bin/ls", 3)]
        observed = [op("file", "read", "/d/a"), op("file", "write", "/d/b"), op("proc", "exec", "/usr/bin/ls")]
        self.assertEqual(missed(observed, performed), [])

    def test_no_record(self) -> None:
        self.assertEqual(
            missed([op("file", "read", "/d/a")], []),
            [Missed(op("file", "read", "/d/a"), "no record")],
        )

    def test_a_record_for_another_object_or_operation(self) -> None:
        performed = [record("file::read", "/d/a")]
        self.assertEqual(missed([op("file", "read", "/d/b")], performed)[0].reason, "a record for another object")
        self.assertEqual(missed([op("file", "write", "/d/a")], performed)[0].reason, "a record for another operation")
        self.assertEqual(missed([op("env", "read", "HOME")], performed)[0].reason, "no record")

    def test_an_unknown_record_does_not_cover_and_is_named(self) -> None:
        performed = [record("unknown::call", "zipfile.is_zipfile")]
        found = missed([op("file", "read", "/d/a")], performed)
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].reason, "only an unknown record: unknown::call zipfile.is_zipfile")
        found = missed([op("file", "read", "/d/a")], [*performed, record("file::read", "/d/b", 2)])
        self.assertIn("another object", found[0].reason)
        self.assertIn("zipfile.is_zipfile", found[0].reason)

    def test_a_delete_of_a_folder_covers_what_is_under_it(self) -> None:
        performed = [record("file::delete", "/d/tree")]
        observed = [op("file", "list", "/d/tree"), op("file", "delete", "/d/tree/sub/x"), op("file", "list", "/d/tree/sub")]
        self.assertEqual(missed(observed, performed), [])
        self.assertEqual(len(missed([op("file", "delete", "/d/treehouse")], performed)), 1)  # not under it
        self.assertEqual(len(missed([op("file", "read", "/d/tree/x")], performed)), 1)  # only a delete and a list

    def test_code_exec_is_covered_by_any_code_exec_record(self) -> None:
        self.assertEqual(missed([op("code", "exec", "<dynamic>")], [record("code::exec", "os", 1)]), [])
        self.assertEqual(len(missed([op("code", "exec", "<dynamic>")], [])), 1)

    def test_an_operation_seen_twice_is_missed_once(self) -> None:
        self.assertEqual(len(missed([op("file", "read", "/x")] * 3, [])), 1)

    def test_the_order_of_the_observed_is_kept(self) -> None:
        found = missed([op("file", "write", "/b"), op("file", "read", "/a")], [])
        self.assertEqual([m.op.obj for m in found], ["/b", "/a"])

    def test_a_relative_resource_is_compared_by_its_canonical_name(self) -> None:
        folder = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        link = os.path.join(folder, "link")
        os.symlink(folder, link)
        real = os.path.join(folder, "a")
        self.assertEqual(missed([op("file", "read", real)], [record("file::read", os.path.join(link, "a"))]), [])


class WatchedCallTest(unittest.TestCase):
    def setUp(self) -> None:
        self.folder = os.path.realpath(tempfile.mkdtemp(prefix="unfurl-fa-"))
        self.addCleanup(shutil.rmtree, self.folder, ignore_errors=True)
        self.store = SessionStore()
        self.addCleanup(self.store.end)

    def path(self, name: str, text: str | None = "data") -> str:
        full = os.path.join(self.folder, name)
        if text is not None:
            with open(full, "w") as f:
                f.write(text)
        return full

    def call(self, fn, **args) -> Call:
        return Call(fn, args, who=WHO, judge=Judge(), answerer=AlwaysYes(), store=self.fresh_store())

    def fresh_store(self) -> SessionStore:
        """A store with no permits, so that every call asks its questions again."""
        store = SessionStore()
        self.addCleanup(store.end)
        return store

    def watch(self, fn, **args):
        call = self.call(fn, **args)
        with watching(call) as watch:
            outcome = call.run()
        return outcome, watch

    def test_a_tool_the_analysis_sees_misses_nothing(self) -> None:
        outcome, watch = self.watch(read_one, path=self.path("a"))
        self.assertEqual(outcome.end, "returned")
        self.assertEqual(outcome.value, "data")
        self.assertIn(Op("file", "read", self.path("a")), watch.observed)
        self.assertEqual(watch.missed, [])

    def test_writes_and_deletes_are_covered_too(self) -> None:
        outcome, watch = self.watch(write_one, path=self.path("w", None))
        self.assertEqual(outcome.end, "returned")
        self.assertIn(Op("file", "write", self.path("w", None)), watch.observed)
        self.assertEqual(watch.missed, [])
        outcome, watch = self.watch(copy_and_remove, src=self.path("s"), dst=self.path("d", None))
        self.assertEqual(outcome.end, "returned")
        self.assertEqual(watch.missed, [])

    def test_the_same_read_twice_is_not_a_miss(self) -> None:
        outcome, watch = self.watch(read_two_ways, path=self.path("a"))
        self.assertEqual(outcome.end, "returned")
        self.assertEqual(watch.missed, [])

    def test_a_library_call_the_catalogue_does_not_know_is_one_miss(self) -> None:
        target = self.path("z.zip", "not a zip")
        outcome, watch = self.watch(zip_check, path=target)
        self.assertEqual(outcome.end, "returned")
        self.assertEqual(outcome.value, "False")
        self.assertEqual([m.op for m in watch.missed], [Op("file", "read", target)])
        self.assertIn("unknown::call zipfile.is_zipfile", watch.missed[0].reason)

    def test_code_the_analysis_cannot_walk_into_is_one_miss(self) -> None:
        target = self.path("same")
        outcome, watch = self.watch(compare_files, path=target)
        self.assertEqual(outcome.end, "returned")
        self.assertEqual([m.op for m in watch.missed], [Op("file", "read", target)])
        # Whether the analysis records an `unknown::code` region (the module is not loaded yet: that record is never
        # performed, so "no record") or an `unknown::call` (it is loaded) depends on what else ran in this process.
        self.assertTrue(watch.missed[0].reason.startswith(("no record", "only an unknown record: unknown::call filecmp")))

    def test_only_the_access_the_analysis_lacks_is_missed(self) -> None:
        named, other = self.path("a"), self.path("o.zip", "x")
        outcome, watch = self.watch(read_and_zip, path=named, other=other)
        self.assertEqual(outcome.end, "returned")
        self.assertEqual([m.op for m in watch.missed], [Op("file", "read", other)])

    def test_the_monitors_internal_accesses_are_never_reported(self) -> None:
        import sys

        sys.modules.pop("colorsys", None)  # so that the tool's import really loads it
        outcome, watch = self.watch(import_only, path=self.path("a"))
        self.assertEqual(outcome.end, "returned")
        self.assertEqual(watch.missed, [])
        # the hooks did see the import, as internal events: none of them is reported
        self.assertTrue(any(item.internal for item in watch.run.observed))
        self.assertTrue(all(not o.obj.endswith((".pyc", ".py", ".so")) for o in watch.observed))

    def test_the_engines_own_files_are_not_seen(self) -> None:
        # the judge makes folders for `cedar` and the store keeps files: outside the watch
        outcome, watch = self.watch(read_one, path=self.path("a"))
        self.assertTrue(all("slanggraph-cedar" not in o.obj and "unfurl-session" not in o.obj for o in watch.observed))

    def test_watching_changes_nothing_about_the_outcome(self) -> None:
        plain = call_tool(read_and_zip, {"path": self.path("a"), "other": self.path("b.zip", "x")}, who=WHO, judge=Judge(),
                          answerer=AlwaysYes(), store=self.fresh_store())  # fmt: skip
        outcome, watch = self.watch(read_and_zip, path=self.path("a"), other=self.path("b.zip", "x"))
        self.assertEqual((outcome.end, outcome.value), (plain.end, plain.value))
        self.assertEqual([(a.action, str(a.resource)) for a, _r, _by in outcome.performed],
                         [(a.action, str(a.resource)) for a, _r, _by in plain.performed])  # fmt: skip
        self.assertEqual(len(outcome.questions), len(plain.questions))
        self.assertEqual(len(watch.missed), 1)

    def test_a_refused_call_misses_nothing_and_nothing_is_refused_by_the_watch(self) -> None:
        from unfurl.answer import Scripted

        call = Call(zip_check, {"path": self.path("z.zip", "x")}, who=WHO, judge=Judge(), answerer=Scripted(lambda q: True),
                    store=self.fresh_store())  # fmt: skip
        with watching(call) as watch:
            outcome = call.run()
        self.assertTrue(outcome.end.startswith("refused"))
        self.assertEqual(watch.missed, [])

    def test_the_parts_of_the_engine_are_put_back(self) -> None:
        call = self.call(read_one, path=self.path("a"))
        before = (call.decisions.judge, call.decisions.answerer, call.decisions.store)
        with watching(call):
            call.run()
        self.assertEqual((call.decisions.judge, call.decisions.answerer, call.decisions.store), before)

    def test_it_also_takes_an_outcome(self) -> None:
        call = self.call(read_one, path=self.path("a"))
        call.begin()  # begun outside, as the caller of an outcome-only watch must do
        with watching(call.outcome) as watch:
            call.run()
        self.assertEqual(watch.missed, [])

    def test_two_watches_one_after_the_other(self) -> None:
        for _ in range(2):
            outcome, watch = self.watch(read_one, path=self.path("a"))
            self.assertEqual(watch.missed, [])


if __name__ == "__main__":
    unittest.main()
