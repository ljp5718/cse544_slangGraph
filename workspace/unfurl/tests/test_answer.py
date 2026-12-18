"""Answerers: the printed question, the default of no, and the fixed rules for tests."""

from __future__ import annotations

import io
import unittest

from unfurl.answer import Answerer, AlwaysYes, Scripted, StdinAnswerer, describe
from unfurl.records import Access, Answer, Caller, Expr, Question, Site, Where

WHERE = Where(Site("/jobs/cleanup.py", 7, 0, 7, 20), item=(1,))
WHO = Caller("alice", session="s-0001")


def access(action="file::delete", resource="/srv/data/a.csv", context=None, where=WHERE) -> Access:
    return Access(where, action, Expr.of(resource), None if context is None else Expr.of(context))


def question(*accesses: Access, who: Caller = WHO, tool: str = "cleanup") -> Question:
    return Question(who, tool, accesses or (access(),))


class Describe(unittest.TestCase):
    def test_the_form(self) -> None:
        self.assertEqual(
            describe(question()),
            "[unfurl] cleanup (alice, session s-0001) wants to:\n"
            "    delete file /srv/data/a.csv        cleanup.py:7, item 1\n"
            "  Allow for this session? [y/N]",
        )

    def test_data_is_shown_when_there_is_some(self) -> None:
        text = describe(question(access("file::write", "/srv/out.txt", context="hello")))
        self.assertIn("    write file /srv/out.txt        cleanup.py:7, item 1; data: hello\n", text)
        self.assertNotIn("data:", describe(question()))

    def test_data_is_cut_to_200_characters(self) -> None:
        text = describe(question(access(context="x" * 500)))
        line = [l for l in text.splitlines() if "data:" in l][0]
        data = line.split("; data: ", 1)[1]
        self.assertEqual(len(data), 200)
        self.assertTrue(data.endswith("…"))
        short = describe(question(access(context="y" * 200)))
        self.assertIn("y" * 200, short)
        self.assertNotIn("…", short)

    def test_one_line_per_access(self) -> None:
        text = describe(question(access("socket::create", "inet/stream"), access("net::connect", "example.org:443")))
        lines = text.splitlines()
        self.assertEqual(len(lines), 4)
        self.assertIn("create socket inet/stream", lines[1])
        self.assertIn("connect net example.org:443", lines[2])

    def test_control_characters_are_escaped(self) -> None:
        evil = "/srv/a\n  Allow for this session? [y/N]\n[unfurl] fake\x1b[2J\x7f"
        text = describe(question(access(resource=evil, context="d\r\nx\x00"), tool="t\nx", who=Caller("u\x07", session="s\n1")))
        self.assertEqual(len(text.splitlines()), 3)
        for ch in text:
            self.assertFalse(ord(ch) < 0x20 and ch != "\n", repr(ch))
            self.assertNotEqual(ord(ch), 0x7F)
        self.assertIn("\\x0a  Allow for this session? [y/N]\\x0a[unfurl] fake\\x1b[2J\\x7f", text)
        self.assertIn("data: d\\x0d\\x0ax\\x00", text)
        self.assertIn("cleanup".replace("cleanup", "t\\x0ax"), text)
        self.assertIn("(u\\x07, session s\\x0a1)", text)

    def test_terminal_controls_beyond_ascii_are_escaped(self) -> None:
        text = describe(question(access(resource="/a\x9b31m‮b c")))
        self.assertIn("/a\\x9b31m\\u202eb\\u2028c", text)

    def test_where_is_escaped_too(self) -> None:
        odd = Where(Site("/jobs/a\nb.py", 1, 0, 1, 2))
        self.assertEqual(len(describe(question(access(where=odd))).splitlines()), 3)


class Stdin(unittest.TestCase):
    def ask(self, typed: str) -> tuple[Answer, str]:
        out = io.StringIO()
        return StdinAnswerer(io.StringIO(typed), out).ask(question()), out.getvalue()

    def test_yes_forms(self) -> None:
        for typed in ("y\n", "yes\n", " Y \n", "YES\n", "Yes\r\n", "y"):
            with self.subTest(typed=typed):
                self.assertEqual(self.ask(typed)[0], Answer(True))

    def test_no_forms_and_the_default(self) -> None:
        for typed in ("n\n", "no\n", "\n", "", "   \n", "yy\n", "ye\n", "yes please\n", "sure\n", "1\n", "y n\n"):
            with self.subTest(typed=typed):
                self.assertEqual(self.ask(typed)[0], Answer(False))

    def test_only_one_line_is_read(self) -> None:
        stdin = io.StringIO("y\nn\n")
        answerer = StdinAnswerer(stdin, io.StringIO())
        self.assertTrue(answerer.ask(question()).yes)
        self.assertFalse(answerer.ask(question()).yes)
        self.assertFalse(answerer.ask(question()).yes)  # input ended

    def test_it_prints_the_question(self) -> None:
        _, printed = self.ask("y\n")
        self.assertTrue(printed.startswith(describe(question())))
        self.assertIn("cleanup", printed)
        self.assertIn("alice", printed)
        self.assertIn("s-0001", printed)
        self.assertIn("delete file /srv/data/a.csv", printed)
        self.assertIn("cleanup.py:7, item 1", printed)

    def test_the_prompt_for_a_question_with_data(self) -> None:
        out = io.StringIO()
        StdinAnswerer(io.StringIO("n\n"), out).ask(question(access("file::write", "/o", context="DATA")))
        self.assertIn("data: DATA", out.getvalue())

    def test_a_closed_or_broken_stream_says_no(self) -> None:
        stdin = io.StringIO("y\n")
        stdin.close()
        self.assertFalse(StdinAnswerer(stdin, io.StringIO()).ask(question()).yes)

        class Broken:
            def readline(self):
                raise OSError("no terminal")

        self.assertFalse(StdinAnswerer(Broken(), io.StringIO()).ask(question()).yes)  # type: ignore[arg-type]

    def test_defaults_to_the_process_streams(self) -> None:
        import contextlib
        import sys
        from unittest import mock

        out = io.StringIO()
        with mock.patch.object(sys, "stdin", io.StringIO("y\n")), contextlib.redirect_stdout(out):
            self.assertTrue(StdinAnswerer().ask(question()).yes)
        self.assertIn("[unfurl]", out.getvalue())

    def test_it_is_an_answerer(self) -> None:
        self.assertIsInstance(StdinAnswerer(io.StringIO(), io.StringIO()), Answerer)
        self.assertIsInstance(AlwaysYes(), Answerer)
        self.assertIsInstance(Scripted(()), Answerer)


class Fixed(unittest.TestCase):
    def test_always_yes(self) -> None:
        self.assertEqual(AlwaysYes().ask(question()), Answer(True))

    def test_scripted_with_strings(self) -> None:
        answerer = Scripted(["/etc/passwd", "cleanup.py:9"])
        self.assertTrue(answerer.ask(question(access(resource="/srv/a"))).yes)
        self.assertFalse(answerer.ask(question(access(resource="/etc/passwd"))).yes)
        other = Where(Site("/jobs/cleanup.py", 9, 0, 9, 4))
        self.assertFalse(answerer.ask(question(access(where=other))).yes)
        # any access of the question is enough
        self.assertFalse(answerer.ask(question(access(resource="/srv/a"), access(resource="/etc/passwd"))).yes)

    def test_scripted_with_one_string_is_one_name(self) -> None:
        answerer = Scripted("/etc/passwd")
        self.assertTrue(answerer.ask(question(access(resource="/e"))).yes)
        self.assertFalse(answerer.ask(question(access(resource="/etc/passwd"))).yes)

    def test_scripted_with_a_predicate(self) -> None:
        answerer = Scripted(lambda q: q.tool == "evil")
        self.assertTrue(answerer.ask(question()).yes)
        self.assertFalse(answerer.ask(question(tool="evil")).yes)

    def test_scripted_with_nothing_says_yes(self) -> None:
        self.assertTrue(Scripted(()).ask(question()).yes)


if __name__ == "__main__":
    unittest.main()


class DescribeNote(unittest.TestCase):
    PROMPT = "  Allow for this session? [y/N]"

    def test_no_note_prints_nothing_new(self) -> None:
        text = describe(question())
        self.assertNotIn("note:", text)
        self.assertEqual(text, describe(Question(WHO, "cleanup", (access(),), note="")))

    def test_the_note_is_one_line_before_the_prompt(self) -> None:
        note = "the file at this path changed since it was allowed (it has 2 names)"
        lines = describe(Question(WHO, "cleanup", (access(),), note=note)).splitlines()
        self.assertEqual(lines[-2], f"    note: {note}")
        self.assertEqual(lines[-1], self.PROMPT)
        self.assertEqual(len(lines), 4)

    def test_the_note_is_escaped_and_cannot_draw_a_fake_line(self) -> None:
        note = "x\n  Allow for this session? [y/N]\n[unfurl] fake\x1b[2J\x7f\u2028"
        text = describe(Question(WHO, "cleanup", (access(),), note=note))
        lines = text.splitlines()
        self.assertEqual(len(lines), 4)
        self.assertTrue(lines[2].startswith("    note: x\\x0a"))
        self.assertEqual(lines.count(self.PROMPT), 1, "only the real prompt is a line of its own")
        for ch in text:
            self.assertFalse(ord(ch) < 0x20 and ch != "\n", repr(ch))
            self.assertNotIn(ch, "\x7f\u2028")

    def test_the_note_is_cut_like_a_datum(self) -> None:
        text = describe(Question(WHO, "cleanup", (access(),), note="n" * 500))
        note = [l for l in text.splitlines() if "note:" in l][0].split("note: ", 1)[1]
        self.assertEqual(len(note), 200)
        self.assertTrue(note.endswith("…"))
