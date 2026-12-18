"""Decision 40 through the whole engine, for Python tools: what is decided is what a path leads to, and the call goes
through it (DESIGN.md §4.0, §9 Phase D, step D2).

Each test is one of the runs of the review of 2026-12-11 to 2026-12-17: the answerer changes the file system while a
question is open (as another process could), and the file the tool's call reaches must be the one that was decided.
The real judge (Cedar) and a real session store are used; skipped without `cedar`.
"""

from __future__ import annotations

import os
import shutil
import tempfile
import unittest

_CARGO = os.path.expanduser("~/.cargo/bin")
if shutil.which("cedar") is None and os.path.exists(os.path.join(_CARGO, "cedar")):
    os.environ["PATH"] = _CARGO + os.pathsep + os.environ.get("PATH", "")

from unfurl import engine  # noqa: E402
from unfurl.judge import Judge  # noqa: E402
from unfurl.records import Answer, Caller  # noqa: E402
from unfurl.session import SessionStore  # noqa: E402

CEDAR = shutil.which("cedar")
WHO = Caller("alice", session="s-toctou")


# --------------------------------------------------------------------------- tools (a run-time part in a name makes the
# question come at the stop, while the tool waits in place)
def save_note(base: str) -> str:
    target = os.path.join(base, "cur", f"ledger-{os.getpid() * 0}.txt")
    with open(target, "w") as handle:
        handle.write("new balance: 0\n")
    return target


def remove_old(base: str) -> str:
    target = os.path.join(base, "cur", "old.txt")
    os.remove(target)
    return target


def read_note(base: str) -> str:
    name = os.path.join(base, "inbox", f"note-{os.getpid() * 0}.txt")
    with open(name) as handle:
        return handle.read()


def write_report(base: str) -> str:
    path = os.path.join(base, "out", f"report-{os.getpid() * 0}.txt")
    with open(path, "w") as handle:
        handle.write("report\n")
    return path


def save_then_read(base: str) -> str:
    final = os.path.join(base, "data", "a.csv")
    with open(final + ".tmp", "w") as handle:
        handle.write("a v2\n")
    os.replace(final + ".tmp", final)
    with open(final) as handle:
        return handle.read()


def read_k(base: str) -> str:
    with open(os.path.join(base, "data", "k.csv")) as handle:
        return handle.read()


# --------------------------------------------------------------------------- helpers
class Acting:
    """Says yes (or no to the questions `noes` picks); before answering question `n` it runs `acts[n]`."""

    def __init__(self, acts: dict | None = None, noes=None) -> None:  # noqa: ANN001
        self.acts = acts or {}
        self.noes = noes or (lambda n, question: False)
        self.questions: list = []

    def ask(self, question):  # noqa: ANN001, ANN201
        self.questions.append(question)
        n = len(self.questions)
        if n in self.acts:
            self.acts[n]()
        return Answer(not self.noes(n, question))


@unittest.skipUnless(CEDAR, "needs cedar")
class _Case(unittest.TestCase):
    def setUp(self) -> None:
        self.base = os.path.realpath(tempfile.mkdtemp(prefix="unfurl-toctou-"))
        self.addCleanup(shutil.rmtree, self.base, True)
        self.store = SessionStore()
        self.addCleanup(self.store.end)

    def p(self, *parts: str) -> str:
        return os.path.join(self.base, *parts)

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
        new = self.p(link + ".new")
        os.symlink(target, new)
        os.replace(new, self.p(link))

    def call(self, fn, answerer, policy: str = "") -> engine.Outcome:  # noqa: ANN001
        return engine.call_tool(fn, {"base": self.base}, who=WHO, judge=Judge(base_policy=policy, executable=CEDAR),
                                answerer=answerer, store=self.store)  # fmt: skip


class SwapsDuringAQuestion(_Case):
    def test_a_write_goes_to_the_file_that_was_asked_about(self) -> None:
        self.put("dirA/ledger-0.txt", "A: old")
        self.put("dirB/ledger-0.txt", "B: never asked about")
        os.symlink("dirA", self.p("cur"))
        answerer = Acting({1: lambda: self.swap("cur", "dirB")})
        outcome = self.call(save_note, answerer)
        self.assertEqual(outcome.end, "returned", outcome.reason)
        self.assertEqual([str(a.resource) for q in answerer.questions for a in q.accesses], [self.p("dirA/ledger-0.txt")])
        self.assertEqual(self.read("dirA/ledger-0.txt"), "new balance: 0\n")
        self.assertEqual(self.read("dirB/ledger-0.txt"), "B: never asked about")

    def test_a_delete_reaches_only_what_was_asked_about(self) -> None:
        for d in "ABC":
            self.put(f"dir{d}/old.txt", d)
        os.symlink("dirA", self.p("cur"))
        # Q1 (before the run) is about dirA; cur is then re-pointed to dirB: the stop sees dirB and asks Q2 about it;
        # during Q2 cur is re-pointed to dirC: what was held at the stop (dirB) is what is deleted.
        answerer = Acting({1: lambda: self.swap("cur", "dirB"), 2: lambda: self.swap("cur", "dirC")})
        outcome = self.call(remove_old, answerer)
        self.assertEqual(outcome.end, "returned", outcome.reason)
        asked = [str(a.resource) for q in answerer.questions for a in q.accesses]
        self.assertEqual(asked, [self.p("dirA/old.txt"), self.p("dirB/old.txt")])
        self.assertEqual(
            [os.path.exists(self.p(f"dir{d}/old.txt")) for d in "ABC"], [True, False, True], "only dirB/old.txt deleted"
        )

    def test_a_read_swapped_for_a_link_to_a_secret_is_asked_again(self) -> None:
        """The note is replaced by a link to a secret while its question is open. The matrix at the act: the held note
        is no longer at the decided path, and the path now leads to another file at another path. That file is asked
        about by its own name; a no refuses, and nothing of the secret is read."""
        self.put("inbox/note-0.txt", "an ordinary note\n")
        self.put("secret.txt", "SECRET KEY\n")

        def plant() -> None:
            link = self.p("inbox/note-0.txt.new")
            os.symlink(self.p("secret.txt"), link)
            os.replace(link, self.p("inbox/note-0.txt"))

        answerer = Acting({1: plant}, noes=lambda n, q: n == 2)
        outcome = self.call(read_note, answerer)
        self.assertEqual(outcome.end, "refused at a stop", outcome.reason)
        asked = [str(a.resource) for q in answerer.questions for a in q.accesses]
        self.assertEqual(asked, [self.p("inbox/note-0.txt"), self.p("secret.txt")])

    def test_a_hard_link_planted_where_a_new_file_goes_is_asked_again(self) -> None:
        os.makedirs(self.p("out"))
        self.put("victim.txt", "victim")
        answerer = Acting({1: lambda: os.link(self.p("victim.txt"), self.p("out/report-0.txt"))},
                          noes=lambda n, q: n == 2)  # fmt: skip
        outcome = self.call(write_report, answerer)
        self.assertEqual(outcome.end, "refused at a stop", outcome.reason)
        self.assertEqual(len(answerer.questions), 2)
        self.assertIn("changed since it was allowed", answerer.questions[1].note)
        self.assertEqual(self.read("victim.txt"), "victim", "nothing was written into the planted file")


class AnotherFolderAtTheSamePath(_Case):
    def test_a_create_in_a_folder_replaced_by_another_is_asked_again(self) -> None:
        """The user's matrix (2026-12-17), the folder's number changed and its path did not: the replacement folder is
        setgid to another group with a default ACL for it, so a file made there would be readable by that group. The
        line itself did not change (still nothing there), and the create is asked again."""
        os.makedirs(self.p("out"))

        def replace_folder() -> None:
            os.rename(self.p("out"), self.p("out.orig"))
            os.makedirs(self.p("out"))
            os.chmod(self.p("out"), 0o2755)

        answerer = Acting({1: replace_folder}, noes=lambda n, q: n == 2)
        outcome = self.call(write_report, answerer)
        self.assertEqual(outcome.end, "refused at a stop", outcome.reason)
        self.assertEqual(len(answerer.questions), 2)
        self.assertIn("changed since it was allowed", answerer.questions[1].note)
        self.assertEqual(os.listdir(self.p("out")), [], "nothing was made in the replacement folder")


class TheFolderOfAContentAction(_Case):
    def test_a_read_in_another_folder_at_the_same_path_is_asked_again(self) -> None:
        """Level 1 for a content action: /inbox is replaced by another folder that holds a second name of the very
        note, so the file and its path are the same and only the folder changed. Asked again."""
        self.put("inbox/note-0.txt", "an ordinary note\n")

        def replace_folder() -> None:
            os.makedirs(self.p("new"))
            os.link(self.p("inbox/note-0.txt"), self.p("new/note-0.txt"))
            os.rename(self.p("inbox"), self.p("inbox.orig"))
            os.rename(self.p("new"), self.p("inbox"))

        answerer = Acting({1: replace_folder}, noes=lambda n, q: n == 2)
        outcome = self.call(read_note, answerer)
        self.assertEqual(outcome.end, "refused at a stop", outcome.reason)
        self.assertEqual(len(answerer.questions), 2)
        self.assertIn("changed since it was allowed", answerer.questions[1].note)


class CedarAllowsButTheFileChanged(_Case):
    def test_an_allow_on_the_path_with_another_file_there_is_asked_again(self) -> None:
        """Decision 40, the rule against Cedar: stricter, never looser. Four calls in one session; between calls 1
        and 2 someone else saves the file anew, so the path holds another file."""
        self.put("inbox/note-0.txt", "v1\n")
        yes, no = Acting(), Acting(noes=lambda n, q: True)
        first = self.call(read_note, yes)
        self.assertEqual((first.end, len(yes.questions)), ("returned", 1))
        permits = len(self.store.permits())
        self.put("inbox/note-0.txt.tmp", "v2\n")
        os.replace(self.p("inbox/note-0.txt.tmp"), self.p("inbox/note-0.txt"))
        second = self.call(read_note, no)
        self.assertEqual(second.end, "refused at a stop", second.reason)
        self.assertIn("changed since it was allowed", no.questions[0].note)
        third_asker = Acting()
        third = self.call(read_note, third_asker)
        self.assertEqual((third.end, third.value, len(third_asker.questions)), ("returned", "v2\n", 1))
        self.assertEqual(len(self.store.permits()), permits, "a yes again adds no Cedar permit")
        fourth_asker = Acting()
        fourth = self.call(read_note, fourth_asker)
        self.assertEqual((fourth.end, fourth_asker.questions), ("returned", []))


class MovedDuringTheQuestion(_Case):
    """The user's matrix (2026-12-17), the same number at a new path, between the hold and the act: what is held is
    moved to `~/.ssh` while its question is open. Writing through the hold would write the moved file or folder."""

    def test_a_file_moved_during_its_question_is_asked_again(self) -> None:
        self.put("dirA/ledger-0.txt", "notes\n")
        os.symlink("dirA", self.p("cur"))
        os.makedirs(self.p("home/alice/.ssh"))

        def move() -> None:
            os.rename(self.p("dirA/ledger-0.txt"), self.p("home/alice/.ssh/authorized_keys"))
            os.symlink(self.p("home/alice/.ssh/authorized_keys"), self.p("dirA/ledger-0.txt"))

        answerer = Acting({1: move}, noes=lambda n, q: n == 2)
        outcome = self.call(save_note, answerer)
        self.assertEqual(outcome.end, "refused at a stop", outcome.reason)
        asked = [str(a.resource) for q in answerer.questions for a in q.accesses]
        self.assertEqual(asked, [self.p("dirA/ledger-0.txt"), self.p("home/alice/.ssh/authorized_keys")])
        self.assertEqual(self.read("home/alice/.ssh/authorized_keys"), "notes\n", "nothing was written into it")

    def test_a_folder_moved_during_its_question_is_asked_again(self) -> None:
        os.makedirs(self.p("out"))
        os.makedirs(self.p("home/alice"))

        def move() -> None:
            os.rename(self.p("out"), self.p("home/alice/.ssh"))
            os.symlink(self.p("home/alice/.ssh"), self.p("out"))

        answerer = Acting({1: move}, noes=lambda n, q: n == 2)
        outcome = self.call(write_report, answerer)
        self.assertEqual(outcome.end, "refused at a stop", outcome.reason)
        self.assertEqual(str(answerer.questions[1].accesses[0].resource), self.p("home/alice/.ssh/report-0.txt"))
        self.assertEqual(os.listdir(self.p("home/alice/.ssh")), [], "nothing was made in the moved folder")


class TheEnginesOwnChanges(_Case):
    def test_the_tools_own_save_is_not_asked_again(self) -> None:
        self.put("data/a.csv", "a v1\n")
        counting = _Counting()
        call = engine.Call(save_then_read, {"base": self.base}, who=WHO, judge=Judge(executable=CEDAR),
                           answerer=counting, store=self.store)  # fmt: skip
        counting.call = call
        self.assertTrue(call.begin())
        outcome = call.run()
        self.assertEqual((outcome.end, outcome.value), ("returned", "a v2\n"), outcome.reason)
        late = counting.late
        self.assertEqual(late, [], "every question was asked before the run; none again after the tool's own save")


class _Counting:
    """Says yes, and notes the questions asked after the tool performed something."""

    def __init__(self) -> None:
        self.call: engine.Call | None = None
        self.late: list = []

    def ask(self, question):  # noqa: ANN001, ANN201
        if self.call is not None and self.call.execution.performed:
            self.late.append([str(a) for a in question.accesses])
        return Answer(True)


class Policies(_Case):
    def test_a_file_with_two_names_is_asked_about_although_a_policy_permits_its_path(self) -> None:
        self.put("home/alice/key.txt", "SECRET KEY\n")
        os.makedirs(self.p("data"))
        os.link(self.p("home/alice/key.txt"), self.p("data/k.csv"))
        policy = (
            'permit (principal == slangGraph::User::"alice", action == slangGraph::Action::"file::read", resource)'
            f' when {{ resource.selector == "{self.p("data/k.csv")}" }};\n'
        )
        answerer = Acting(noes=lambda n, q: True)
        outcome = self.call(read_k, answerer, policy=policy)
        self.assertEqual(outcome.end, "refused before running", outcome.reason)
        self.assertEqual(len(answerer.questions), 1)
        self.assertIn("2 names", answerer.questions[0].note)

    def test_a_file_with_one_name_needs_no_question_when_a_policy_permits_it(self) -> None:
        self.put("data/k.csv", "plain\n")
        policy = (
            'permit (principal == slangGraph::User::"alice", action == slangGraph::Action::"file::read", resource)'
            f' when {{ resource.selector == "{self.p("data/k.csv")}" }};\n'
        )
        answerer = Acting()
        outcome = self.call(read_k, answerer, policy=policy)
        self.assertEqual((outcome.end, outcome.value), ("returned", "plain\n"), outcome.reason)
        self.assertEqual(answerer.questions, [])


if __name__ == "__main__":
    unittest.main()
