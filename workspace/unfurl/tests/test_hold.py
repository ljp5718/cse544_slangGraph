"""Hold, decide, act (DESIGN.md decision 40): `unfurl.hold` on real files.

Groups:
- `Holding`: what `O_PATH` is (no read, no effect on a pipe), and what `reach` holds and names for a content action
  and an entry action, for links, missing files and missing folders;
- `Scenarios`: the review's examples S1-S14 (2026-12-17), each a question (a yes recorded), a change, and the check
  at the use (`at_use`);
- `Acting`: acting through a hold reaches what was decided, after the path has been changed under it.

Linux only. Everything happens in a private temporary folder.
"""

from __future__ import annotations

import os
import shutil
import tempfile
import threading
import time
import unittest

from unfurl import hold
from unfurl.hold import NOTHING, Changed, Records, Use, at_use, reach


class _Folder(unittest.TestCase):
    """A private folder; `p(...)` is a path in it."""

    def setUp(self) -> None:
        self.root = os.path.realpath(tempfile.mkdtemp(prefix="unfurl-hold-"))
        self.addCleanup(shutil.rmtree, self.root, True)
        self.helds: list[hold.Held] = []

    def tearDown(self) -> None:
        for held in self.helds:
            held.close()

    def p(self, *parts: str) -> str:
        return os.path.join(self.root, *parts)

    def put(self, relative: str, text: str = "x") -> str:
        path = self.p(relative)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as handle:
            handle.write(text)
        return path

    def read(self, relative: str) -> str:
        with open(self.p(relative)) as handle:
            return handle.read()

    def swap(self, link: str, target: str) -> None:
        """Re-point the symbolic link `link` (relative) to `target`, in one step."""
        new = self.p(link + ".new")
        os.symlink(target, new)
        os.replace(new, self.p(link))

    def reach(self, path: str, follow: bool = True) -> hold.Held:
        held = reach(path, follow)
        self.helds.append(held)
        return held


class Holding(_Folder):
    def test_o_path_needs_no_read_permission_and_reads_nothing(self) -> None:
        path = self.put("locked.txt", "secret")
        os.chmod(path, 0)
        held = self.reach(path)
        self.assertEqual(held.path, path)
        self.assertFalse(held.there.nothing)
        with self.assertRaises(OSError):
            os.read(held.fd, 1)  # type: ignore[arg-type]

    def test_holding_a_pipe_does_not_release_its_writer(self) -> None:
        os.mkfifo(self.p("pipe"))
        released = threading.Event()

        def writer() -> None:
            fd = os.open(self.p("pipe"), os.O_WRONLY)  # waits for a reader
            released.set()
            os.close(fd)

        thread = threading.Thread(target=writer, daemon=True)
        thread.start()
        time.sleep(0.2)
        self.reach(self.p("pipe"))
        time.sleep(0.2)
        self.assertFalse(released.is_set(), "an O_PATH open is not a reader")
        reader = os.open(self.p("pipe"), os.O_RDONLY | os.O_NONBLOCK)
        thread.join(2)
        os.close(reader)
        self.assertTrue(released.is_set(), "a normal open is")

    def test_a_content_action_follows_every_link_and_names_the_end(self) -> None:
        self.put("dirA/x.txt")
        os.symlink("dirA", self.p("cur"))
        os.symlink("x.txt", self.p("dirA/alias"))
        held = self.reach(self.p("cur/alias"))
        self.assertEqual(held.path, self.p("dirA/x.txt"))
        self.assertEqual(held.there.number, (os.stat(self.p("dirA/x.txt")).st_dev, os.stat(self.p("dirA/x.txt")).st_ino))
        self.assertEqual(held.there.names, 1)

    def test_an_entry_action_names_the_line_itself(self) -> None:
        self.put("dirA/target.txt")
        os.symlink("dirA", self.p("cur"))
        os.symlink(self.p("dirA/target.txt"), self.p("dirA/link"))
        held = self.reach(self.p("cur/link"), follow=False)
        self.assertEqual(held.path, self.p("dirA/link"), "the folder resolved, the last name as written")
        self.assertEqual(held.there.number[1], os.lstat(self.p("dirA/link")).st_ino)  # type: ignore[index]
        self.assertIsNotNone(held.folder)
        self.assertEqual(held.last, "link")

    def test_one_handle_gives_the_number_and_the_path(self) -> None:
        """Decision 40: `fstat` of the handle is the number, `readlink` of `/proc/self/fd/<handle>` the resolved path;
        both from the same handle, so they describe the same object."""
        self.put("dirA/x.txt")
        os.symlink("dirA", self.p("cur"))
        held = self.reach(self.p("cur/x.txt"))
        info = os.fstat(held.fd)  # type: ignore[arg-type]
        self.assertEqual(held.there.number, (info.st_dev, info.st_ino))
        self.assertEqual(held.path, os.readlink(f"/proc/self/fd/{held.fd}"))
        line = self.reach(self.p("cur/x.txt"), follow=False)
        info = os.fstat(line.entry)  # type: ignore[arg-type]
        self.assertEqual(line.there.number, (info.st_dev, info.st_ino))
        self.assertEqual(line.path, os.readlink(f"/proc/self/fd/{line.entry}"))

    def test_a_content_action_compares_the_file_a_link_leads_to_and_an_entry_action_the_link(self) -> None:
        """The user: "the symlink will be a different file number though". It is: the entry action sees it; the
        content action follows the link and sees the file it leads to."""
        self.put("home/alice/.ssh/authorized_keys")
        os.makedirs(self.p("srv/data"))
        os.symlink(self.p("home/alice/.ssh/authorized_keys"), self.p("srv/data/notes.txt"))
        content = self.reach(self.p("srv/data/notes.txt"))
        entry = self.reach(self.p("srv/data/notes.txt"), follow=False)
        self.assertEqual(content.there.number[1], os.stat(self.p("srv/data/notes.txt")).st_ino)  # type: ignore[index]
        self.assertEqual(content.path, self.p("home/alice/.ssh/authorized_keys"))
        self.assertEqual(entry.there.number[1], os.lstat(self.p("srv/data/notes.txt")).st_ino)  # type: ignore[index]
        self.assertEqual(entry.path, self.p("srv/data/notes.txt"))
        self.assertNotEqual(content.there.number, entry.there.number)

    def test_a_trailing_slash_or_dot_is_walked_into(self) -> None:
        os.makedirs(self.p("real"))
        os.symlink("real", self.p("dir"))
        for given in ("dir/", "dir/.", "dir/sub/.."):
            if given == "dir/sub/..":
                os.makedirs(self.p("real/sub"), exist_ok=True)
            self.assertEqual(self.reach(self.p(given), follow=False).path, self.p("real"), given)

    def test_nothing_there_holds_the_folder_a_create_would_use(self) -> None:
        os.makedirs(self.p("out"))
        held = self.reach(self.p("out/r.txt"))
        self.assertTrue(held.there.nothing)
        self.assertEqual(held.there.folder, (os.stat(self.p("out")).st_dev, os.stat(self.p("out")).st_ino))
        self.assertEqual((held.path, held.last), (self.p("out/r.txt"), "r.txt"))
        self.assertIsNotNone(held.folder)

    def test_a_link_that_leads_nowhere_is_followed_as_a_create_does(self) -> None:
        os.makedirs(self.p("out"))
        os.makedirs(self.p("elsewhere"))
        os.symlink(self.p("elsewhere/made.txt"), self.p("out/r.txt"))
        held = self.reach(self.p("out/r.txt"))
        self.assertTrue(held.there.nothing)
        self.assertEqual(held.path, self.p("elsewhere/made.txt"))

    def test_a_missing_folder_gives_the_error_the_call_would(self) -> None:
        held = self.reach(self.p("no/such/folder/r.txt"))
        self.assertIsInstance(held.error, FileNotFoundError)
        with self.assertRaises(FileNotFoundError):
            hold.open_through(held, os.O_WRONLY | os.O_CREAT)

    def test_a_hard_link_is_counted(self) -> None:
        self.put("a.txt")
        os.link(self.p("a.txt"), self.p("b.txt"))
        self.assertEqual(self.reach(self.p("b.txt")).there.names, 2)
        os.makedirs(self.p("folder"))
        self.assertEqual(self.reach(self.p("folder")).there.names, 1, "a folder cannot have a second name")


class Scenarios(_Folder):
    """The review's examples. A yes records what is there; the check at the use compares (decision 40)."""

    def setUp(self) -> None:
        super().setUp()
        self.records = Records()
        self.addCleanup(self.records.close)
        self.put("srv/data/a.csv", "a")
        self.put("srv/data/real-a.csv", "real a")
        self.put("srv/shared/payroll.csv", "PAYROLL")
        self.put("home/alice/key.txt", "SECRET KEY")
        os.makedirs(self.p("srv/reports"))
        os.makedirs(self.p("srv/elsewhere"))
        os.symlink("data", self.p("srv/cur"))
        self.policy: set[tuple[str, str]] = set()

    def yes(self, action: str, path: str, follow: bool = True) -> hold.Held:
        held = self.reach(path, follow)
        self.records.record(action, held)
        self.policy.add((action, held.path))  # a yes is also a permit of the session
        return held

    def use(self, action: str, path: str, follow: bool = True, forbidden: bool = False) -> Use:
        held = self.reach(path, follow)
        return at_use(
            forbidden=forbidden,
            record=self.records.get(action, held.path),
            there=held.there,
            permitted=(action, held.path) in self.policy,
        )

    def test_s1_nothing_changes(self) -> None:
        self.yes("read", self.p("srv/data/a.csv"))
        self.assertIs(self.use("read", self.p("srv/data/a.csv")), Use.GO)

    def test_s2_a_link_on_the_path_is_re_pointed(self) -> None:
        self.yes("read", self.p("srv/cur/a.csv"))
        self.put("srv/elsewhere/a.csv", "other")
        self.swap("srv/cur", "elsewhere")
        self.assertIs(self.use("read", self.p("srv/cur/a.csv")), Use.ASK, "a new path: nothing permits it")

    def test_s3_the_file_is_swapped_for_a_hard_link_to_the_key(self) -> None:
        self.yes("read", self.p("srv/data/a.csv"))
        os.remove(self.p("srv/data/a.csv"))
        os.link(self.p("home/alice/key.txt"), self.p("srv/data/a.csv"))
        self.assertIs(self.use("read", self.p("srv/data/a.csv")), Use.CHANGED)

    def test_s4_the_engines_own_save_keeps_the_answer(self) -> None:
        self.yes("read", self.p("srv/data/a.csv"))
        folder = self.reach(self.p("srv/data/a.csv.tmp"))  # nothing there: the folder is held
        fd = hold.open_through(folder, os.O_WRONLY | os.O_CREAT | os.O_TRUNC)
        os.write(fd, b"a v2")
        made = hold.There((os.fstat(fd).st_dev, os.fstat(fd).st_ino), 1)
        os.close(fd)
        src = self.reach(self.p("srv/data/a.csv.tmp"), follow=False)
        dst = self.reach(self.p("srv/data/a.csv"), follow=False)
        self.assertEqual(hold.rename_through(src, dst).number, made.number)
        self.records.engine_made(dst.path, made)
        self.assertIs(self.use("read", self.p("srv/data/a.csv")), Use.GO)

    def test_s4o_someone_elses_save_is_asked_again(self) -> None:
        self.yes("read", self.p("srv/data/a.csv"))
        self.put("srv/data/a.csv.tmp", "a v2")
        os.replace(self.p("srv/data/a.csv.tmp"), self.p("srv/data/a.csv"))
        self.assertIs(self.use("read", self.p("srv/data/a.csv")), Use.CHANGED)

    def test_s5_the_same_file_under_another_name_is_asked(self) -> None:
        os.link(self.p("srv/data/a.csv"), self.p("srv/data/a-copy.csv"))
        approved = self.yes("read", self.p("srv/data/a.csv"))
        self.assertIs(self.use("read", self.p("srv/data/a-copy.csv")), Use.ASK)
        self.assertEqual(self.records.names_of(approved.there), [self.p("srv/data/a.csv")], "what the question can show")

    def test_s7_a_hard_link_planted_where_a_new_file_goes(self) -> None:
        held = self.yes("write", self.p("srv/reports/r.txt"))
        self.assertTrue(held.there.nothing)
        os.link(self.p("home/alice/key.txt"), self.p("srv/reports/r.txt"))
        self.assertIs(self.use("write", self.p("srv/reports/r.txt")), Use.CHANGED)
        with self.assertRaises(FileExistsError):  # and acting through the old hold cannot write into it
            hold.open_through(held, os.O_WRONLY | os.O_CREAT | os.O_TRUNC)
        self.assertEqual(self.read("home/alice/key.txt"), "SECRET KEY")

    def test_s8_a_policy_and_a_file_with_one_name(self) -> None:
        self.policy.add(("read", self.p("srv/data/a.csv")))
        self.assertIs(self.use("read", self.p("srv/data/a.csv")), Use.GO)

    def test_s8b_a_policy_and_a_file_with_two_names(self) -> None:
        os.link(self.p("home/alice/key.txt"), self.p("srv/data/k.csv"))
        self.policy.add(("read", self.p("srv/data/k.csv")))
        self.assertIs(self.use("read", self.p("srv/data/k.csv")), Use.NAMES)

    def test_s9_delete_after_the_folder_link_is_re_pointed(self) -> None:
        self.yes("delete", self.p("srv/cur/a.csv"), follow=False)
        self.put("srv/elsewhere/a.csv", "other")
        self.swap("srv/cur", "elsewhere")
        self.assertIs(self.use("delete", self.p("srv/cur/a.csv"), follow=False), Use.ASK)

    def test_another_line_naming_the_same_file_is_asked(self) -> None:
        """The matrix's level 2, the same file number at a new path, for an entry action: same folder, another line
        (`b.csv`, a second name of `a.csv`'s file). The line's name is the resource: asked."""
        os.link(self.p("srv/data/a.csv"), self.p("srv/data/b.csv"))
        approved = self.yes("delete", self.p("srv/data/a.csv"), follow=False)
        line = self.reach(self.p("srv/data/b.csv"), follow=False)
        self.assertEqual(line.there.number, approved.there.number, "the same file")
        self.assertIs(self.use("delete", self.p("srv/data/b.csv"), follow=False), Use.ASK)

    def test_s10_the_last_name_is_part_of_the_resource(self) -> None:
        self.put("srv/data/b.csv", "b")
        self.yes("delete", self.p("srv/data/a.csv"), follow=False)
        self.assertIs(self.use("delete", self.p("srv/data/b.csv"), follow=False), Use.ASK)

    def test_s12_a_file_moved_onto_the_path_is_asked_again(self) -> None:
        self.yes("read", self.p("srv/data/a.csv"))
        os.replace(self.p("srv/shared/payroll.csv"), self.p("srv/data/a.csv"))  # one name, someone else's file
        self.assertIs(self.use("read", self.p("srv/data/a.csv")), Use.CHANGED)

    def test_s13_a_re_pointed_link_in_the_last_part_changes_the_path(self) -> None:
        os.remove(self.p("srv/data/a.csv"))
        os.symlink("real-a.csv", self.p("srv/data/a.csv"))
        held = self.yes("read", self.p("srv/data/a.csv"))
        self.assertEqual(held.path, self.p("srv/data/real-a.csv"))
        os.remove(self.p("srv/data/a.csv"))
        os.symlink(self.p("home/alice/key.txt"), self.p("srv/data/a.csv"))
        self.assertIs(self.use("read", self.p("srv/data/a.csv")), Use.ASK)

    def test_s14_someone_else_creates_the_file_first(self) -> None:
        self.yes("write", self.p("srv/reports/new.txt"))
        self.put("srv/reports/new.txt", "someone else's")
        self.assertIs(self.use("write", self.p("srv/reports/new.txt")), Use.CHANGED)

    def test_a_new_file_asked_in_a_batch_is_not_asked_again(self) -> None:
        self.yes("write", self.p("srv/reports/new.txt"))
        self.assertIs(self.use("write", self.p("srv/reports/new.txt")), Use.GO, "still nothing there: the answer stands")

    def test_the_engines_create_keeps_a_read_asked_before_the_run(self) -> None:
        self.yes("write", self.p("srv/reports/new.txt"))
        self.yes("read", self.p("srv/reports/new.txt"))  # asked in the same batch, before the file existed
        held = self.reach(self.p("srv/reports/new.txt"))
        fd = hold.open_through(held, os.O_WRONLY | os.O_CREAT | os.O_TRUNC)
        info = os.fstat(fd)
        os.close(fd)
        self.records.engine_made(held.path, hold.There((info.st_dev, info.st_ino), 1))
        self.assertIs(self.use("read", self.p("srv/reports/new.txt")), Use.GO)
        self.assertIs(self.use("write", self.p("srv/reports/new.txt")), Use.GO)

    def test_another_folder_at_the_same_path_is_a_change_for_a_create(self) -> None:
        """The user's matrix (2026-12-17): the folder's number changed, its path did not. Nothing at the line changed
        (still nothing), but the new folder's own properties (setgid, default ACL, another file system) decide what
        happens to a file made in it."""
        self.yes("write", self.p("srv/reports/new.txt"))
        os.rename(self.p("srv/reports"), self.p("srv/reports.orig"))
        os.makedirs(self.p("srv/reports"))
        self.assertIs(self.use("write", self.p("srv/reports/new.txt")), Use.CHANGED)

    def test_another_folder_at_the_same_path_is_a_change_for_a_delete(self) -> None:
        """The same file, by a second name in another folder put at the same path: the folder changed."""
        self.yes("delete", self.p("srv/data/a.csv"), follow=False)
        os.makedirs(self.p("srv/other"))
        os.link(self.p("srv/data/a.csv"), self.p("srv/other/a.csv"))
        os.rename(self.p("srv/data"), self.p("srv/data.orig"))
        os.rename(self.p("srv/other"), self.p("srv/data"))
        self.assertIs(self.use("delete", self.p("srv/data/a.csv"), follow=False), Use.CHANGED)

    def test_the_same_folder_and_line_go_on(self) -> None:
        self.yes("delete", self.p("srv/data/a.csv"), follow=False)
        self.assertIs(self.use("delete", self.p("srv/data/a.csv"), follow=False), Use.GO)

    def test_a_record_the_engine_made_does_not_compare_the_folder(self) -> None:
        held = self.yes("write", self.p("srv/reports/new.txt"))
        self.records.engine_made(held.path, hold.There((1, 2), 1, (3, 4)))
        self.assertIsNone(self.records.get("write", held.path).folder)

    def test_forbidden_comes_first(self) -> None:
        self.yes("read", self.p("srv/data/a.csv"))
        self.assertIs(self.use("read", self.p("srv/data/a.csv"), forbidden=True), Use.REFUSE)


class Matrix(_Folder):
    """The user's decision matrix (2026-12-17), one test per cell, for a delete (an entry action: the last name is the
    line), a read (a content action: the last name is followed) and a create (nothing there yet).

    Level 1, the folder of the last name: its number x its resolved path. Level 2, the file: its number x its resolved
    path. Go on only when all four are the same; ask otherwise. A new path is a new resource: there is no record for
    it, and nothing permits it here, so the check says ASK; a recorded path whose folder or file changed says CHANGED.
    """

    def setUp(self) -> None:
        super().setUp()
        self.records = Records()
        self.addCleanup(self.records.close)
        self.put("srv/data/a.csv", "a")
        self.put("srv/conf/app.yaml", "conf")
        os.makedirs(self.p("srv/elsewhere"))
        os.symlink("data", self.p("srv/cur"))
        self.permitted: set[tuple[str, str]] = set()

    def yes(self, action: str, path: str, follow: bool) -> hold.Held:
        held = self.reach(path, follow)
        self.records.record(action, held)
        self.permitted.add((action, held.path))
        return held

    def use(self, action: str, path: str, follow: bool) -> Use:
        held = self.reach(path, follow)
        return at_use(forbidden=False, record=self.records.get(action, held.path), there=held.there,
                      permitted=(action, held.path) in self.permitted)  # fmt: skip

    def replace_folder(self, keep_a_second_name: bool) -> None:
        """Another folder at /srv/data; with a second name of the old a.csv in it, so that the file is the same."""
        os.makedirs(self.p("srv/new"))
        if keep_a_second_name:
            os.link(self.p("srv/data/a.csv"), self.p("srv/new/a.csv"))
        os.rename(self.p("srv/data"), self.p("srv/data.orig"))
        os.rename(self.p("srv/new"), self.p("srv/data"))

    def move_folder(self) -> None:
        """The same folder at another path, still reached through /srv/cur."""
        os.rename(self.p("srv/data"), self.p("srv/elsewhere/data"))
        self.swap("srv/cur", self.p("srv/elsewhere/data"))

    # ---- level 1, the folder
    def test_l1_same_number_same_path_goes_on(self) -> None:
        for action, follow in (("delete", False), ("read", True)):
            self.yes(action, self.p("srv/cur/a.csv"), follow)
            self.assertIs(self.use(action, self.p("srv/cur/a.csv"), follow), Use.GO, action)

    def test_l1_same_number_new_path_entry_action(self) -> None:
        self.yes("delete", self.p("srv/cur/a.csv"), False)
        self.move_folder()
        self.assertIs(self.use("delete", self.p("srv/cur/a.csv"), False), Use.ASK, "the line's path moved with it")

    def test_l1_same_number_new_path_content_action_whose_file_did_not_move(self) -> None:
        """The last name is a link to an absolute path: the file and its path stay, only the folder of the link moved."""
        os.remove(self.p("srv/data/a.csv"))
        os.symlink(self.p("srv/conf/app.yaml"), self.p("srv/data/a.csv"))
        held = self.yes("read", self.p("srv/cur/a.csv"), True)
        self.assertEqual(held.path, self.p("srv/conf/app.yaml"))
        self.move_folder()
        self.assertIs(self.use("read", self.p("srv/cur/a.csv"), True), Use.CHANGED)

    def test_l1_new_number_same_path(self) -> None:
        for action, follow in (("delete", False), ("read", True)):
            with self.subTest(action=action):
                self.setUp_again()
                self.yes(action, self.p("srv/data/a.csv"), follow)
                self.replace_folder(keep_a_second_name=True)  # the same file, in another folder
                self.assertIs(self.use(action, self.p("srv/data/a.csv"), follow), Use.CHANGED)

    def test_l1_new_number_same_path_for_a_create(self) -> None:
        self.yes("write", self.p("srv/data/new.txt"), True)
        self.replace_folder(keep_a_second_name=False)
        self.assertIs(self.use("write", self.p("srv/data/new.txt"), True), Use.CHANGED)

    def test_l1_new_number_new_path(self) -> None:
        self.put("srv/elsewhere/a.csv", "other")
        for action, follow in (("delete", False), ("read", True)):
            self.yes(action, self.p("srv/cur/a.csv"), follow)
        self.swap("srv/cur", "elsewhere")
        for action, follow in (("delete", False), ("read", True)):
            self.assertIs(self.use(action, self.p("srv/cur/a.csv"), follow), Use.ASK, action)

    # ---- level 2, the file (the folder unchanged)
    def test_l2_same_number_same_path_goes_on(self) -> None:
        self.yes("write", self.p("srv/data/new.txt"), True)
        self.assertIs(self.use("write", self.p("srv/data/new.txt"), True), Use.GO, "still nothing there")

    def test_l2_same_number_new_path_entry_action(self) -> None:
        os.link(self.p("srv/data/a.csv"), self.p("srv/data/b.csv"))
        self.yes("delete", self.p("srv/data/a.csv"), False)
        self.assertIs(self.use("delete", self.p("srv/data/b.csv"), False), Use.ASK, "another line, the same file")

    def test_l2_same_number_new_path_content_action(self) -> None:
        os.link(self.p("srv/conf/app.yaml"), self.p("srv/conf/app-copy.yaml"))
        os.remove(self.p("srv/data/a.csv"))
        os.symlink(self.p("srv/conf/app.yaml"), self.p("srv/data/a.csv"))
        self.yes("read", self.p("srv/data/a.csv"), True)
        self.swap("srv/data/a.csv", self.p("srv/conf/app-copy.yaml"))  # the same file, by its other name
        self.assertIs(self.use("read", self.p("srv/data/a.csv"), True), Use.ASK)

    def test_l2_new_number_same_path(self) -> None:
        for action, follow in (("delete", False), ("read", True)):
            with self.subTest(action=action):
                self.setUp_again()
                self.yes(action, self.p("srv/data/a.csv"), follow)
                self.put("srv/data/a.csv.tmp", "another file")
                os.replace(self.p("srv/data/a.csv.tmp"), self.p("srv/data/a.csv"))
                self.assertIs(self.use(action, self.p("srv/data/a.csv"), follow), Use.CHANGED)

    def test_l2_new_number_new_path(self) -> None:
        self.put("srv/data/b.csv", "b")
        self.yes("delete", self.p("srv/data/a.csv"), False)
        self.assertIs(self.use("delete", self.p("srv/data/b.csv"), False), Use.ASK, "another line, another file")
        os.remove(self.p("srv/data/a.csv"))
        os.symlink("../conf/app.yaml", self.p("srv/data/a.csv"))
        self.yes("read", self.p("srv/data/a.csv"), True)
        self.swap("srv/data/a.csv", "b.csv")
        self.assertIs(self.use("read", self.p("srv/data/a.csv"), True), Use.ASK, "the link now leads to another file")

    def test_c2_a_file_moved_and_followed_by_a_link_is_the_same_file_at_a_new_path(self) -> None:
        """Cell 2 of the content table, as probed: notes.txt moved to ~/.ssh/authorized_keys, a link left at its name."""
        self.put("srv/data/notes.txt", "notes")
        os.makedirs(self.p("home/alice/.ssh"))
        approved = self.yes("write", self.p("srv/data/notes.txt"), True)
        os.rename(self.p("srv/data/notes.txt"), self.p("home/alice/.ssh/authorized_keys"))
        os.symlink(self.p("home/alice/.ssh/authorized_keys"), self.p("srv/data/notes.txt"))
        now = self.reach(self.p("srv/data/notes.txt"), True)
        self.assertEqual(now.there.number, approved.there.number, "the same file")
        self.assertEqual(now.path, self.p("home/alice/.ssh/authorized_keys"), "at a new path")
        self.assertIs(self.use("write", self.p("srv/data/notes.txt"), True), Use.ASK)

    def test_an_entry_action_on_a_link_replaced_by_another_link_to_the_same_file(self) -> None:
        """Where a link's own number matters: the line is the link. A new link at the name, even to the same file, is
        another object at the same line: asked again."""
        os.symlink(self.p("srv/conf/app.yaml"), self.p("srv/data/link"))
        self.yes("delete", self.p("srv/data/link"), False)
        os.symlink(self.p("srv/conf/app.yaml"), self.p("srv/data/link.new"))
        os.replace(self.p("srv/data/link.new"), self.p("srv/data/link"))
        self.assertIs(self.use("delete", self.p("srv/data/link"), False), Use.CHANGED)

    # ---- the check just before acting
    def test_moved_sees_the_folder_of_a_held_file(self) -> None:
        os.remove(self.p("srv/data/a.csv"))
        os.symlink(self.p("srv/conf/app.yaml"), self.p("srv/data/a.csv"))
        held = self.reach(self.p("srv/data/a.csv"), True)
        self.assertFalse(hold.moved(held))
        os.rename(self.p("srv/data"), self.p("srv/elsewhere/data"))
        self.assertTrue(hold.moved(held), "the file stayed; the folder of its link moved")

    def setUp_again(self) -> None:
        """A fresh world for the next sub-test."""
        for held in self.helds:
            held.close()
        self.helds.clear()
        self.records.close()
        shutil.rmtree(self.root)
        os.makedirs(self.root)
        self.setUp_world()

    def setUp_world(self) -> None:
        self.put("srv/data/a.csv", "a")
        self.put("srv/conf/app.yaml", "conf")
        os.makedirs(self.p("srv/elsewhere"))
        os.symlink("data", self.p("srv/cur"))
        self.permitted = set()


class Acting(_Folder):
    """Acting through a hold reaches what was decided, whatever the path leads to now."""

    def setUp(self) -> None:
        super().setUp()
        for d in ("dirA", "dirB"):
            self.put(f"{d}/x.txt", f"old {d}")
            self.put(f"{d}/old.txt", d)
        os.symlink("dirA", self.p("cur"))

    def test_open_through_writes_the_held_file(self) -> None:
        held = self.reach(self.p("cur/x.txt"))
        self.swap("cur", "dirB")
        fd = hold.open_through(held, os.O_WRONLY | os.O_TRUNC | os.O_CREAT)
        os.write(fd, b"new")
        os.close(fd)
        self.assertEqual((self.read("dirA/x.txt"), self.read("dirB/x.txt")), ("new", "old dirB"))

    def test_open_through_with_o_excl_on_a_file_that_exists_fails_as_the_kernel_would(self) -> None:
        held = self.reach(self.p("cur/x.txt"))
        with self.assertRaises(FileExistsError):
            hold.open_through(held, os.O_WRONLY | os.O_CREAT | os.O_EXCL)

    def test_a_read_of_nothing_fails_as_the_kernel_would(self) -> None:
        held = self.reach(self.p("cur/none.txt"))
        with self.assertRaises(FileNotFoundError):
            hold.open_through(held, os.O_RDONLY)

    def test_a_create_goes_in_the_held_folder_and_only_if_nothing_is_there(self) -> None:
        held = self.reach(self.p("cur/new.txt"))
        self.swap("cur", "dirB")
        os.close(hold.open_through(held, os.O_WRONLY | os.O_CREAT | os.O_TRUNC))
        self.assertTrue(os.path.exists(self.p("dirA/new.txt")))
        self.assertFalse(os.path.exists(self.p("dirB/new.txt")))
        planted = self.reach(self.p("dirA/other.txt"))
        os.symlink(self.p("dirB/x.txt"), self.p("dirA/other.txt"))
        with self.assertRaises(FileExistsError):
            hold.open_through(planted, os.O_WRONLY | os.O_CREAT | os.O_TRUNC)
        self.assertEqual(self.read("dirB/x.txt"), "old dirB")

    def test_remove_through_deletes_in_the_held_folder(self) -> None:
        held = self.reach(self.p("cur/old.txt"), follow=False)
        self.swap("cur", "dirB")
        hold.remove_through(held)
        self.assertFalse(os.path.exists(self.p("dirA/old.txt")))
        self.assertTrue(os.path.exists(self.p("dirB/old.txt")))

    def test_remove_through_refuses_a_line_that_changed(self) -> None:
        held = self.reach(self.p("dirA/old.txt"), follow=False)
        os.replace(self.p("dirB/old.txt"), self.p("dirA/old.txt"))
        with self.assertRaises(Changed):
            hold.remove_through(held)
        self.assertEqual(self.read("dirA/old.txt"), "dirB")

    def test_remove_through_a_link_removes_the_link(self) -> None:
        os.symlink(self.p("dirB/x.txt"), self.p("dirA/link"))
        hold.remove_through(self.reach(self.p("dirA/link"), follow=False))
        self.assertFalse(os.path.lexists(self.p("dirA/link")))
        self.assertTrue(os.path.exists(self.p("dirB/x.txt")))

    def test_mkdir_and_rmdir_through(self) -> None:
        held = self.reach(self.p("cur/made"), follow=False)
        self.swap("cur", "dirB")
        made = hold.mkdir_through(held)
        self.assertTrue(os.path.isdir(self.p("dirA/made")))
        self.assertEqual(made.number[1], os.stat(self.p("dirA/made")).st_ino)  # type: ignore[index]
        hold.remove_through(self.reach(self.p("dirA/made"), follow=False), folder=True)
        self.assertFalse(os.path.exists(self.p("dirA/made")))

    def test_rename_through_will_not_replace_what_appeared(self) -> None:
        src = self.reach(self.p("dirA/x.txt"), follow=False)
        dst = self.reach(self.p("dirA/y.txt"), follow=False)  # nothing there
        self.put("dirA/y.txt", "appeared")
        with self.assertRaises(FileExistsError):
            hold.rename_through(src, dst)
        self.assertEqual(self.read("dirA/y.txt"), "appeared")

    def test_rename_through_moves_the_held_line(self) -> None:
        src = self.reach(self.p("cur/x.txt"), follow=False)
        dst = self.reach(self.p("cur/renamed.txt"), follow=False)
        self.swap("cur", "dirB")
        moved = hold.rename_through(src, dst)
        self.assertEqual(self.read("dirA/renamed.txt"), "old dirA")
        self.assertEqual(moved.number, src.there.number)
        self.assertTrue(os.path.exists(self.p("dirB/x.txt")))

    def test_listdir_and_stat_through(self) -> None:
        held = self.reach(self.p("cur"))
        self.swap("cur", "dirB")
        self.put("dirA/only-in-A")
        self.assertIn("only-in-A", hold.listdir_through(held))
        file = self.reach(self.p("dirA/x.txt"))
        self.assertEqual(hold.stat_through(file).st_ino, os.stat(self.p("dirA/x.txt")).st_ino)
        os.symlink("x.txt", self.p("dirA/link"))
        line = self.reach(self.p("dirA/link"), follow=False)
        self.assertEqual(hold.stat_through(line).st_ino, os.lstat(self.p("dirA/link")).st_ino)

    def test_records_keep_numbers_and_tell_no_record_from_nothing(self) -> None:
        records = Records()
        self.addCleanup(records.close)
        held = self.reach(self.p("dirA/none.txt"))
        self.assertIsNone(records.get("write", held.path))
        records.record("write", held)
        self.assertTrue(records.get("write", held.path).nothing)
        records.close()
        self.assertIsNone(records.get("write", held.path))


if __name__ == "__main__":
    unittest.main()
