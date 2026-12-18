"""The tool's own call made through what the stop holds (DESIGN.md decision 40, "act through what was held").

Each adapter of `catalog.Sink.through` is tried the way the stop uses it: the path is walked and held while `cur`
leads to `dirA`; `cur` is then re-pointed to `dirB`; the call is made through the holds. The effect must land in
`dirA`, never in `dirB`, and the return value must be the real call's.

Linux only. Everything happens in a private temporary folder.
"""

from __future__ import annotations

import io
import os
import pathlib
import shutil
import stat
import tempfile
import unittest

from unfurl import catalog, hold
from unfurl.catalog import NotRegular, NotThrough, TooLarge
from unfurl.records import LiveCall
from unfurl.values import Known


class _Through(unittest.TestCase):
    """`cur -> dirA`, with `dirB` next to it; `hold_call` holds, `swap` re-points `cur`, `through` makes the call."""

    def setUp(self) -> None:
        self.root = os.path.realpath(tempfile.mkdtemp(prefix="unfurl-through-"))
        self.addCleanup(shutil.rmtree, self.root, True)
        self.A = self.p("dirA")
        self.B = self.p("dirB")
        self.cur = self.p("cur")
        os.mkdir(self.A)
        os.mkdir(self.B)
        os.symlink(self.A, self.cur)
        self.helds: list[hold.Held] = []
        self.made_calls: list[tuple[hold.Held, hold.There, int | None]] = []
        self.addCleanup(self.close_holds)

    def close_holds(self) -> None:
        for held in self.helds:
            held.close()

    def p(self, *parts: str) -> str:
        return os.path.join(self.root, *parts)

    def put(self, path: str, text: str = "x") -> str:
        with open(path, "w") as handle:
            handle.write(text)
        return path

    def get(self, path: str) -> str:
        with open(path) as handle:
            return handle.read()

    def swap(self) -> None:
        """Re-point `cur` to `dirB`, in one step."""
        os.symlink(self.B, self.p("cur.new"))
        os.replace(self.p("cur.new"), self.cur)

    def made(self, held: hold.Held, there: hold.There, fd: int | None) -> None:
        self.made_calls.append((held, there, fd))

    def holds_for(self, live: LiveCall) -> tuple[catalog.Sink, list[hold.Held | None]]:
        """What the stop does: the accesses of the call, and a hold for each path."""
        found = catalog.live_sink(live)
        assert found is not None, live
        sink, view = found
        holds: list[hold.Held | None] = []
        for access in sink.accesses(view):
            value = access.obj
            if access.cls == "file" and isinstance(value, Known) and isinstance(value.value, (str, bytes, os.PathLike)):
                held = hold.reach(value.value, access.follow)
                self.helds.append(held)
                holds.append(held)
            else:
                holds.append(None)
        return sink, holds

    def run_through(self, fn: object, *args: object, swap: bool = True, **kwargs: object) -> object:
        live = LiveCall(fn, args, kwargs)
        sink, holds = self.holds_for(live)
        assert sink.through is not None, fn
        if swap:
            self.swap()
        return sink.through(live, holds, self.made)

    def assertNotThrough(self, fn: object, *args: object, **kwargs: object) -> None:
        live = LiveCall(fn, args, kwargs)
        sink, holds = self.holds_for(live)
        assert sink.through is not None, fn
        with self.assertRaises(NotThrough):
            sink.through(live, holds, self.made)


class Attached(unittest.TestCase):
    def test_every_adapter_is_on_its_sink(self) -> None:
        functions = [
            open, io.open, os.open, os.remove, os.unlink, os.rmdir, os.mkdir, os.rename, os.replace, os.listdir,
            os.stat, os.lstat, os.chmod,
        ]  # fmt: skip
        for function in functions:
            self.assertIsNotNone(catalog.function_sink(function).through, function)  # type: ignore[union-attr]
        for name in (
            "open", "read_text", "read_bytes", "write_text", "write_bytes", "unlink", "rmdir", "mkdir", "rename",
            "replace", "touch", "stat", "lstat", "chmod",
        ):  # fmt: skip
            sink = catalog.method_sink_for_type(pathlib.Path, name)
            self.assertIsNotNone(sink.through, name)  # type: ignore[union-attr]

    def test_the_rest_has_none(self) -> None:
        for function in (shutil.rmtree, shutil.copy, os.walk, os.scandir, os.makedirs, os.chown, os.utime):
            sink = catalog.function_sink(function)
            self.assertTrue(sink is None or sink.through is None, function)


class Opening(_Through):
    def test_open_read_reaches_the_held_folder(self) -> None:
        self.put(self.p("dirA", "f.txt"), "in A")
        self.put(self.p("dirB", "f.txt"), "in B")
        with self.run_through(open, self.p("cur", "f.txt")) as handle:  # type: ignore[union-attr]
            self.assertEqual(handle.read(), "in A")
            self.assertEqual(handle.name, self.p("cur", "f.txt"))
            self.assertEqual(handle.mode, "r")
        self.assertEqual(self.made_calls, [])

    def test_io_open_and_bytes_and_buffering(self) -> None:
        self.put(self.p("dirA", "f.txt"), "in A")
        self.put(self.p("dirB", "f.txt"), "in B")
        with self.run_through(io.open, self.p("cur", "f.txt"), "rb") as handle:  # type: ignore[union-attr]
            self.assertIsInstance(handle, io.BufferedReader)
            self.assertEqual(handle.read(), b"in A")
            self.assertEqual(handle.mode, "rb")

    def test_open_write_creates_in_the_held_folder_and_says_so(self) -> None:
        with self.run_through(open, self.p("cur", "new.txt"), "w") as handle:  # type: ignore[union-attr]
            handle.write("hello")
            self.assertEqual(handle.mode, "w")
        self.assertEqual(self.get(self.p("dirA", "new.txt")), "hello")
        self.assertFalse(os.path.exists(self.p("dirB", "new.txt")))
        (held, there, fd), = self.made_calls
        info = os.stat(self.p("dirA", "new.txt"))
        self.assertEqual(there, hold.There((info.st_dev, info.st_ino), 1))
        self.assertIsInstance(fd, int)
        self.assertIs(held, self.helds[0])

    def test_open_write_to_a_file_that_exists_truncates_it_and_makes_nothing(self) -> None:
        self.put(self.p("dirA", "f.txt"), "old old old")
        self.put(self.p("dirB", "f.txt"), "keep")
        with self.run_through(open, self.p("cur", "f.txt"), "w") as handle:  # type: ignore[union-attr]
            handle.write("new")
        self.assertEqual(self.get(self.p("dirA", "f.txt")), "new")
        self.assertEqual(self.get(self.p("dirB", "f.txt")), "keep")
        self.assertEqual(self.made_calls, [])

    def test_open_read_plus_write_has_two_holds_that_agree(self) -> None:
        self.put(self.p("dirA", "f.txt"), "abc")
        self.put(self.p("dirB", "f.txt"), "xyz")
        with self.run_through(open, self.p("cur", "f.txt"), "r+") as handle:  # type: ignore[union-attr]
            self.assertEqual(handle.read(), "abc")
            handle.write("d")
        self.assertEqual(self.get(self.p("dirA", "f.txt")), "abcd")
        self.assertEqual(self.get(self.p("dirB", "f.txt")), "xyz")

    def test_open_exclusive_on_a_file_that_exists_fails_as_the_real_call(self) -> None:
        self.put(self.p("dirA", "f.txt"))
        with self.assertRaises(FileExistsError):
            self.run_through(open, self.p("cur", "f.txt"), "x")

    def test_open_of_nothing_raises_what_the_real_call_raises(self) -> None:
        self.put(self.p("dirB", "f.txt"))
        with self.assertRaises(FileNotFoundError):
            self.run_through(open, self.p("cur", "f.txt"))
        with self.assertRaises(FileNotFoundError):
            open(self.p("dirA", "f.txt"))

    def test_open_of_a_missing_folder_raises_the_walk_error(self) -> None:
        with self.assertRaises(FileNotFoundError):
            self.run_through(open, self.p("nope", "f.txt"), "w", swap=False)

    def test_open_of_a_folder_is_an_error_as_for_a_name(self) -> None:
        with self.assertRaises(IsADirectoryError):
            self.run_through(open, self.p("cur"), swap=False)

    def test_open_keeps_the_text_arguments(self) -> None:
        with open(self.p("dirA", "f.txt"), "wb") as handle:
            handle.write("é\r\n".encode("latin-1"))
        with self.run_through(open, self.p("cur", "f.txt"), encoding="latin-1", newline="") as handle:  # type: ignore[union-attr]
            self.assertEqual(handle.read(), "é\r\n")
            self.assertEqual(handle.encoding, "latin-1")

    def test_open_with_an_opener_or_a_descriptor_is_not_through(self) -> None:
        self.put(self.p("dirA", "f.txt"))
        self.assertNotThrough(open, self.p("cur", "f.txt"), opener=lambda path, flags: os.open(path, flags))
        self.assertNotThrough(open, self.p("cur", "f.txt"), "r", -1, None, None, None, True, lambda p, f: os.open(p, f))
        fd = os.open(self.p("dirA", "f.txt"), os.O_RDONLY)
        self.addCleanup(os.close, fd)
        self.assertNotThrough(open, fd, closefd=False)

    def test_open_with_a_bad_mode_raises_the_real_error(self) -> None:
        self.put(self.p("dirA", "f.txt"))
        with self.assertRaises(ValueError):
            self.run_through(open, self.p("cur", "f.txt"), "zz")

    def test_path_open(self) -> None:
        self.put(self.p("dirA", "f.txt"), "in A")
        self.put(self.p("dirB", "f.txt"), "in B")
        path = pathlib.Path(self.cur, "f.txt")
        with self.run_through(path.open) as handle:  # type: ignore[union-attr]
            self.assertEqual(handle.read(), "in A")
            self.assertEqual(handle.name, os.fspath(path))
            self.assertEqual(handle.mode, "r")
        with self.run_through(path.open, "ab", swap=False) as handle:  # type: ignore[union-attr]
            self.assertEqual(handle.mode, "ab")

    def test_path_open_creates_in_the_held_folder(self) -> None:
        path = pathlib.Path(self.cur, "new.txt")
        with self.run_through(path.open, "w") as handle:  # type: ignore[union-attr]
            handle.write("hi")
        self.assertEqual(self.get(self.p("dirA", "new.txt")), "hi")
        self.assertFalse(os.path.exists(self.p("dirB", "new.txt")))
        self.assertEqual(len(self.made_calls), 1)

    def test_os_open(self) -> None:
        self.put(self.p("dirA", "f.txt"), "in A")
        self.put(self.p("dirB", "f.txt"), "in B")
        fd = self.run_through(os.open, self.p("cur", "f.txt"), os.O_RDONLY)
        self.assertIsInstance(fd, int)
        try:
            self.assertEqual(os.read(fd, 10), b"in A")  # type: ignore[arg-type]
            self.assertFalse(os.get_inheritable(fd))  # type: ignore[arg-type]
        finally:
            os.close(fd)  # type: ignore[arg-type]
        self.assertEqual(self.made_calls, [])

    def test_os_open_creates_with_the_mode(self) -> None:
        old = os.umask(0o022)
        self.addCleanup(os.umask, old)
        fd = self.run_through(os.open, self.p("cur", "new.txt"), os.O_WRONLY | os.O_CREAT, 0o640)
        os.close(fd)  # type: ignore[arg-type]
        self.assertEqual(stat.S_IMODE(os.stat(self.p("dirA", "new.txt")).st_mode), 0o640)
        self.assertFalse(os.path.exists(self.p("dirB", "new.txt")))
        (held, there, fd2), = self.made_calls
        self.assertEqual(there.number, (os.stat(self.p("dirA", "new.txt")).st_dev, os.stat(self.p("dirA", "new.txt")).st_ino))
        self.assertIsInstance(fd2, int)

    def test_os_open_with_dir_fd_is_not_through(self) -> None:
        folder = os.open(self.A, os.O_RDONLY)
        self.addCleanup(os.close, folder)
        self.put(self.p("dirA", "f.txt"))
        self.assertNotThrough(os.open, self.p("cur", "f.txt"), os.O_RDONLY, dir_fd=folder)

    def test_os_open_of_a_descriptor_has_no_hold(self) -> None:
        self.put(self.p("dirA", "f.txt"))
        live = LiveCall(os.open, (3, os.O_RDONLY))
        sink, holds = self.holds_for(live)
        self.assertEqual(holds, [None])
        with self.assertRaises(NotThrough):
            sink.through(live, holds, self.made)  # type: ignore[misc]

    def test_a_missing_hold_is_not_through(self) -> None:
        live = LiveCall(open, (self.p("cur", "f.txt"),))
        sink, _ = self.holds_for(live)
        with self.assertRaises(NotThrough):
            sink.through(live, [None], self.made)  # type: ignore[misc]


class PathReadingAndWriting(_Through):
    def test_read_text(self) -> None:
        self.put(self.p("dirA", "f.txt"), "in A\r\nline")
        self.put(self.p("dirB", "f.txt"), "in B")
        path = pathlib.Path(self.cur, "f.txt")
        self.assertEqual(self.run_through(path.read_text), "in A\nline")

    def test_read_text_with_encoding_and_errors(self) -> None:
        with open(self.p("dirA", "f.txt"), "wb") as handle:
            handle.write(b"caf\xe9")
        path = pathlib.Path(self.cur, "f.txt")
        self.assertEqual(self.run_through(path.read_text, "latin-1", swap=False), "café")
        self.assertEqual(self.run_through(path.read_text, encoding="utf-8", errors="replace", swap=False), "caf\ufffd")
        with self.assertRaises(UnicodeDecodeError):
            self.run_through(path.read_text, "utf-8", swap=False)

    def test_read_bytes(self) -> None:
        self.put(self.p("dirA", "f.txt"), "in A")
        self.put(self.p("dirB", "f.txt"), "in B")
        self.assertEqual(self.run_through(pathlib.Path(self.cur, "f.txt").read_bytes), b"in A")

    def test_read_missing_raises(self) -> None:
        self.put(self.p("dirB", "f.txt"))
        with self.assertRaises(FileNotFoundError):
            self.run_through(pathlib.Path(self.cur, "f.txt").read_text)

    def test_write_text_creates_and_returns_the_count(self) -> None:
        path = pathlib.Path(self.cur, "w.txt")
        self.assertEqual(self.run_through(path.write_text, "héllo\n", "utf-8"), 6)
        self.assertEqual(pathlib.Path(self.A, "w.txt").read_bytes(), "héllo\n".encode())
        self.assertFalse(os.path.exists(self.p("dirB", "w.txt")))
        self.assertEqual(len(self.made_calls), 1)

    def test_write_text_newline_and_overwrite(self) -> None:
        self.put(self.p("dirA", "w.txt"), "long old content")
        self.put(self.p("dirB", "w.txt"), "keep")
        path = pathlib.Path(self.cur, "w.txt")
        self.assertEqual(self.run_through(path.write_text, "a\nb", "utf-8", None, "\r\n"), 3)
        self.assertEqual(pathlib.Path(self.A, "w.txt").read_bytes(), b"a\r\nb")
        self.assertEqual(self.get(self.p("dirB", "w.txt")), "keep")
        self.assertEqual(self.made_calls, [])

    def test_write_text_rejects_non_text_before_the_file_is_touched(self) -> None:
        self.put(self.p("dirA", "w.txt"), "keep")
        with self.assertRaises(TypeError):
            self.run_through(pathlib.Path(self.cur, "w.txt").write_text, b"bytes")
        self.assertEqual(self.get(self.p("dirA", "w.txt")), "keep")

    def test_write_bytes(self) -> None:
        path = pathlib.Path(self.cur, "w.bin")
        self.assertEqual(self.run_through(path.write_bytes, b"\x00\x01\x02"), 3)
        self.assertEqual(pathlib.Path(self.A, "w.bin").read_bytes(), b"\x00\x01\x02")
        self.assertFalse(os.path.exists(self.p("dirB", "w.bin")))
        self.assertEqual(len(self.made_calls), 1)

    def test_write_bytes_rejects_text_before_the_file_is_touched(self) -> None:
        self.put(self.p("dirA", "w.bin"), "keep")
        with self.assertRaises(TypeError):
            self.run_through(pathlib.Path(self.cur, "w.bin").write_bytes, "text")
        self.assertEqual(self.get(self.p("dirA", "w.bin")), "keep")


class Removing(_Through):
    def test_remove_and_unlink(self) -> None:
        for function in (os.remove, os.unlink):
            self.put(self.p("dirA", "f.txt"))
            self.put(self.p("dirB", "f.txt"))
            self.assertIsNone(self.run_through(function, self.p("cur", "f.txt")))
            self.assertFalse(os.path.exists(self.p("dirA", "f.txt")))
            self.assertTrue(os.path.exists(self.p("dirB", "f.txt")))
            os.remove(self.p("dirB", "f.txt"))
            os.unlink(self.cur)
            os.symlink(self.A, self.cur)

    def test_remove_of_a_link_removes_the_link(self) -> None:
        self.put(self.p("target.txt"))
        os.symlink(self.p("target.txt"), self.p("dirA", "l"))
        self.run_through(os.remove, self.p("cur", "l"))
        self.assertFalse(os.path.lexists(self.p("dirA", "l")))
        self.assertTrue(os.path.exists(self.p("target.txt")))

    def test_remove_of_nothing_raises(self) -> None:
        self.put(self.p("dirB", "f.txt"))
        with self.assertRaises(FileNotFoundError):
            self.run_through(os.remove, self.p("cur", "f.txt"))
        self.assertTrue(os.path.exists(self.p("dirB", "f.txt")))

    def test_remove_of_a_folder_is_refused_as_the_real_call_does(self) -> None:
        os.mkdir(self.p("dirA", "sub"))
        with self.assertRaises(OSError) as raised:
            self.run_through(os.remove, self.p("cur", "sub"))
        self.assertIn(type(raised.exception), (IsADirectoryError, PermissionError))
        self.assertTrue(os.path.isdir(self.p("dirA", "sub")))

    def test_remove_with_dir_fd_is_not_through(self) -> None:
        folder = os.open(self.A, os.O_RDONLY)
        self.addCleanup(os.close, folder)
        self.put(self.p("dirA", "f.txt"))
        self.assertNotThrough(os.remove, self.p("cur", "f.txt"), dir_fd=folder)
        self.assertNotThrough(os.rmdir, self.p("cur", "f.txt"), dir_fd=folder)

    def test_rmdir(self) -> None:
        os.mkdir(self.p("dirA", "sub"))
        os.mkdir(self.p("dirB", "sub"))
        self.assertIsNone(self.run_through(os.rmdir, self.p("cur", "sub")))
        self.assertFalse(os.path.exists(self.p("dirA", "sub")))
        self.assertTrue(os.path.isdir(self.p("dirB", "sub")))

    def test_rmdir_of_a_file_raises(self) -> None:
        self.put(self.p("dirA", "f.txt"))
        with self.assertRaises(NotADirectoryError):
            self.run_through(os.rmdir, self.p("cur", "f.txt"))

    def test_path_unlink(self) -> None:
        self.put(self.p("dirA", "f.txt"))
        self.put(self.p("dirB", "f.txt"))
        self.assertIsNone(self.run_through(pathlib.Path(self.cur, "f.txt").unlink))
        self.assertFalse(os.path.exists(self.p("dirA", "f.txt")))
        self.assertTrue(os.path.exists(self.p("dirB", "f.txt")))

    def test_path_unlink_missing_ok(self) -> None:
        path = pathlib.Path(self.cur, "gone.txt")
        with self.assertRaises(FileNotFoundError):
            self.run_through(path.unlink, swap=False)
        self.assertIsNone(self.run_through(path.unlink, True, swap=False))
        self.assertIsNone(self.run_through(path.unlink, missing_ok=True, swap=False))

    def test_path_rmdir(self) -> None:
        os.mkdir(self.p("dirA", "sub"))
        os.mkdir(self.p("dirB", "sub"))
        self.assertIsNone(self.run_through(pathlib.Path(self.cur, "sub").rmdir))
        self.assertFalse(os.path.exists(self.p("dirA", "sub")))
        self.assertTrue(os.path.isdir(self.p("dirB", "sub")))


class Making(_Through):
    def test_mkdir(self) -> None:
        self.assertIsNone(self.run_through(os.mkdir, self.p("cur", "sub")))
        self.assertTrue(os.path.isdir(self.p("dirA", "sub")))
        self.assertFalse(os.path.exists(self.p("dirB", "sub")))
        (held, there, fd), = self.made_calls
        info = os.stat(self.p("dirA", "sub"))
        self.assertEqual(there, hold.There((info.st_dev, info.st_ino), 1))
        self.assertIsNone(fd)
        self.assertIs(held, self.helds[0])

    def test_mkdir_mode(self) -> None:
        old = os.umask(0)
        self.addCleanup(os.umask, old)
        self.run_through(os.mkdir, self.p("cur", "sub"), 0o750)
        self.assertEqual(stat.S_IMODE(os.stat(self.p("dirA", "sub")).st_mode), 0o750)

    def test_mkdir_over_something_raises_and_makes_nothing(self) -> None:
        os.mkdir(self.p("dirA", "sub"))
        with self.assertRaises(FileExistsError):
            self.run_through(os.mkdir, self.p("cur", "sub"))
        self.assertEqual(self.made_calls, [])

    def test_mkdir_with_dir_fd_is_not_through(self) -> None:
        folder = os.open(self.A, os.O_RDONLY)
        self.addCleanup(os.close, folder)
        self.assertNotThrough(os.mkdir, self.p("cur", "sub"), dir_fd=folder)

    def test_path_mkdir(self) -> None:
        self.assertIsNone(self.run_through(pathlib.Path(self.cur, "sub").mkdir))
        self.assertTrue(os.path.isdir(self.p("dirA", "sub")))
        self.assertFalse(os.path.exists(self.p("dirB", "sub")))
        self.assertEqual(len(self.made_calls), 1)

    def test_path_mkdir_parents_is_not_through(self) -> None:
        self.assertNotThrough(pathlib.Path(self.cur, "a", "b").mkdir, parents=True)
        self.assertNotThrough(pathlib.Path(self.cur, "a").mkdir, 0o777, True)

    def test_path_mkdir_exist_ok(self) -> None:
        os.mkdir(self.p("dirA", "sub"))
        path = pathlib.Path(self.cur, "sub")
        with self.assertRaises(FileExistsError):
            self.run_through(path.mkdir, swap=False)
        self.assertIsNone(self.run_through(path.mkdir, exist_ok=True, swap=False))
        self.assertEqual(self.made_calls, [])

    def test_path_mkdir_exist_ok_does_not_hide_a_file(self) -> None:
        self.put(self.p("dirA", "f.txt"))
        with self.assertRaises(FileExistsError):
            self.run_through(pathlib.Path(self.cur, "f.txt").mkdir, exist_ok=True, swap=False)

    def test_path_mkdir_in_a_missing_folder_raises(self) -> None:
        with self.assertRaises(FileNotFoundError):
            self.run_through(pathlib.Path(self.root, "nope", "sub").mkdir, swap=False)


class Renaming(_Through):
    def test_rename_and_replace(self) -> None:
        for function in (os.rename, os.replace):
            self.put(self.p("dirA", "a"), "A")
            self.put(self.p("dirB", "a"), "B")
            self.made_calls.clear()
            self.assertIsNone(self.run_through(function, self.p("cur", "a"), self.p("cur", "b")))
            self.assertEqual(self.get(self.p("dirA", "b")), "A")
            self.assertFalse(os.path.exists(self.p("dirA", "a")))
            self.assertEqual(self.get(self.p("dirB", "a")), "B")
            self.assertFalse(os.path.exists(self.p("dirB", "b")))
            (held, there, fd), = self.made_calls
            self.assertIs(held, self.helds[-1])  # the destination's hold
            self.assertEqual(there, self.helds[-2].there)  # what was at the source
            self.assertIsNone(fd)
            os.remove(self.p("dirA", "b"))
            os.remove(self.p("dirB", "a"))
            os.unlink(self.cur)
            os.symlink(self.A, self.cur)

    def test_replace_over_a_file_that_was_there(self) -> None:
        self.put(self.p("dirA", "a"), "A")
        self.put(self.p("dirA", "b"), "old")
        self.run_through(os.replace, self.p("cur", "a"), self.p("cur", "b"))
        self.assertEqual(self.get(self.p("dirA", "b")), "A")
        self.assertEqual(len(self.made_calls), 1)

    def test_rename_of_nothing_raises(self) -> None:
        with self.assertRaises(FileNotFoundError):
            self.run_through(os.rename, self.p("cur", "a"), self.p("cur", "b"))
        self.assertEqual(self.made_calls, [])

    def test_rename_into_a_destination_that_appeared_does_not_replace_it(self) -> None:
        self.put(self.p("dirA", "a"), "A")
        live = LiveCall(os.rename, (self.p("cur", "a"), self.p("cur", "b")))
        sink, holds = self.holds_for(live)
        self.put(self.p("dirA", "b"), "appeared")
        with self.assertRaises(OSError):
            sink.through(live, holds, self.made)  # type: ignore[misc]
        self.assertEqual(self.get(self.p("dirA", "b")), "appeared")

    def test_rename_with_a_dir_fd_is_not_through(self) -> None:
        folder = os.open(self.A, os.O_RDONLY)
        self.addCleanup(os.close, folder)
        self.put(self.p("dirA", "a"))
        self.assertNotThrough(os.rename, self.p("cur", "a"), self.p("cur", "b"), src_dir_fd=folder)
        self.assertNotThrough(os.replace, self.p("cur", "a"), self.p("cur", "b"), dst_dir_fd=folder)

    def test_path_rename_and_replace_return_the_new_path(self) -> None:
        for method in ("rename", "replace"):
            self.put(self.p("dirA", "a"), "A")
            self.put(self.p("dirB", "a"), "B")
            self.made_calls.clear()
            source = pathlib.Path(self.cur, "a")
            result = self.run_through(getattr(source, method), pathlib.Path(self.cur, "b"))
            self.assertEqual(result, pathlib.Path(self.cur, "b"))
            self.assertIsInstance(result, pathlib.Path)
            self.assertEqual(self.get(self.p("dirA", "b")), "A")
            self.assertEqual(self.get(self.p("dirB", "a")), "B")
            self.assertFalse(os.path.exists(self.p("dirB", "b")))
            self.assertEqual(len(self.made_calls), 1)
            os.remove(self.p("dirA", "b"))
            os.remove(self.p("dirB", "a"))
            os.unlink(self.cur)
            os.symlink(self.A, self.cur)

    def test_path_rename_with_a_string_target(self) -> None:
        self.put(self.p("dirA", "a"))
        result = self.run_through(pathlib.Path(self.cur, "a").rename, self.p("cur", "b"))
        self.assertEqual(result, pathlib.Path(self.p("cur", "b")))
        self.assertTrue(os.path.exists(self.p("dirA", "b")))


class Touching(_Through):
    def test_touch_creates_in_the_held_folder(self) -> None:
        old = os.umask(0o022)
        self.addCleanup(os.umask, old)
        self.assertIsNone(self.run_through(pathlib.Path(self.cur, "t").touch))
        self.assertTrue(os.path.isfile(self.p("dirA", "t")))
        self.assertFalse(os.path.exists(self.p("dirB", "t")))
        self.assertEqual(stat.S_IMODE(os.stat(self.p("dirA", "t")).st_mode), 0o644)
        (held, there, fd), = self.made_calls
        self.assertEqual(there.number, (os.stat(self.p("dirA", "t")).st_dev, os.stat(self.p("dirA", "t")).st_ino))
        self.assertIsInstance(fd, int)

    def test_touch_with_a_mode(self) -> None:
        old = os.umask(0)
        self.addCleanup(os.umask, old)
        self.run_through(pathlib.Path(self.cur, "t").touch, 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(self.p("dirA", "t")).st_mode), 0o600)

    def test_touch_of_a_file_that_exists_bumps_its_time(self) -> None:
        self.put(self.p("dirA", "t"))
        self.put(self.p("dirB", "t"))
        os.utime(self.p("dirA", "t"), (1000, 1000))
        os.utime(self.p("dirB", "t"), (1000, 1000))
        self.assertIsNone(self.run_through(pathlib.Path(self.cur, "t").touch))
        self.assertGreater(os.stat(self.p("dirA", "t")).st_mtime, 1000)
        self.assertEqual(os.stat(self.p("dirB", "t")).st_mtime, 1000)
        self.assertEqual(self.made_calls, [])

    def test_touch_without_exist_ok(self) -> None:
        self.put(self.p("dirA", "t"))
        with self.assertRaises(FileExistsError):
            self.run_through(pathlib.Path(self.cur, "t").touch, exist_ok=False, swap=False)
        self.assertIsNone(self.run_through(pathlib.Path(self.cur, "new").touch, 0o666, False, swap=False))
        self.assertTrue(os.path.exists(self.p("dirA", "new")))

    def test_touch_in_a_missing_folder_raises(self) -> None:
        with self.assertRaises(FileNotFoundError):
            self.run_through(pathlib.Path(self.root, "nope", "t").touch, swap=False)


class Looking(_Through):
    def test_listdir(self) -> None:
        self.put(self.p("dirA", "a"))
        self.put(self.p("dirA", "b"))
        self.put(self.p("dirB", "z"))
        names = self.run_through(os.listdir, self.p("cur"))
        self.assertEqual(sorted(names), ["a", "b"])  # type: ignore[arg-type]
        self.assertIsInstance(names, list)

    def test_listdir_with_a_bytes_path_gives_bytes(self) -> None:
        self.put(self.p("dirA", "a"))
        names = self.run_through(os.listdir, os.fsencode(self.cur))
        self.assertEqual(names, [b"a"])

    def test_listdir_of_the_current_folder(self) -> None:
        self.put(self.p("dirA", "a"))
        self.put(self.p("dirB", "z"))
        old = os.getcwd()
        os.chdir(self.cur)
        self.addCleanup(os.chdir, old)
        self.assertEqual(self.run_through(os.listdir), ["a"])

    def test_listdir_of_a_file_or_nothing_raises(self) -> None:
        self.put(self.p("dirA", "f"))
        with self.assertRaises(NotADirectoryError):
            self.run_through(os.listdir, self.p("cur", "f"))
        with self.assertRaises(FileNotFoundError):
            self.run_through(os.listdir, self.p("cur", "nothing"), swap=False)

    def test_listdir_of_a_descriptor_is_not_through(self) -> None:
        fd = os.open(self.A, os.O_RDONLY)
        self.addCleanup(os.close, fd)
        self.assertNotThrough(os.listdir, fd)

    def test_stat_gives_the_held_file(self) -> None:
        self.put(self.p("dirA", "f"), "aaa")
        self.put(self.p("dirB", "f"), "b")
        result = self.run_through(os.stat, self.p("cur", "f"))
        self.assertIsInstance(result, os.stat_result)
        self.assertEqual(result.st_ino, os.stat(self.p("dirA", "f")).st_ino)  # type: ignore[union-attr]
        self.assertEqual(result.st_size, 3)  # type: ignore[union-attr]

    def test_stat_follows_a_link_and_lstat_does_not(self) -> None:
        self.put(self.p("target"), "four")
        os.symlink(self.p("target"), self.p("dirA", "l"))
        os.symlink(self.p("target"), self.p("dirB", "l"))
        followed = self.run_through(os.stat, self.p("cur", "l"), swap=False)
        self.assertEqual(followed.st_ino, os.stat(self.p("target")).st_ino)  # type: ignore[union-attr]
        link = self.run_through(os.lstat, self.p("cur", "l"), swap=False)
        self.assertTrue(stat.S_ISLNK(link.st_mode))  # type: ignore[union-attr]
        self.assertEqual(link.st_ino, os.lstat(self.p("dirA", "l")).st_ino)  # type: ignore[union-attr]
        also = self.run_through(os.stat, self.p("cur", "l"), follow_symlinks=False, swap=False)
        self.assertTrue(stat.S_ISLNK(also.st_mode))  # type: ignore[union-attr]

    def test_stat_of_nothing_raises(self) -> None:
        with self.assertRaises(FileNotFoundError):
            self.run_through(os.stat, self.p("cur", "nothing"), swap=False)
        with self.assertRaises(FileNotFoundError):
            self.run_through(os.lstat, self.p("cur", "nothing"), swap=False)

    def test_stat_with_dir_fd_is_not_through(self) -> None:
        folder = os.open(self.A, os.O_RDONLY)
        self.addCleanup(os.close, folder)
        self.put(self.p("dirA", "f"))
        self.assertNotThrough(os.stat, self.p("cur", "f"), dir_fd=folder)
        self.assertNotThrough(os.lstat, self.p("cur", "f"), dir_fd=folder)

    def test_path_stat_and_lstat(self) -> None:
        self.put(self.p("dirA", "f"), "aaa")
        self.put(self.p("dirB", "f"), "b")
        os.symlink(self.p("dirA", "f"), self.p("dirA", "l"))
        link = self.run_through(pathlib.Path(self.cur, "l").lstat, swap=False)
        self.assertTrue(stat.S_ISLNK(link.st_mode))  # type: ignore[union-attr]
        again = self.run_through(pathlib.Path(self.cur, "l").stat, follow_symlinks=False, swap=False)
        self.assertTrue(stat.S_ISLNK(again.st_mode))  # type: ignore[union-attr]
        result = self.run_through(pathlib.Path(self.cur, "f").stat)  # held through dirA, then `cur` moves to dirB
        self.assertEqual(result.st_ino, os.stat(self.p("dirA", "f")).st_ino)  # type: ignore[union-attr]
        self.assertEqual(result.st_size, 3)  # type: ignore[union-attr]


class Changing(_Through):
    def test_chmod(self) -> None:
        self.put(self.p("dirA", "f"))
        self.put(self.p("dirB", "f"))
        os.chmod(self.p("dirA", "f"), 0o600)
        os.chmod(self.p("dirB", "f"), 0o600)
        self.assertIsNone(self.run_through(os.chmod, self.p("cur", "f"), 0o640))
        self.assertEqual(stat.S_IMODE(os.stat(self.p("dirA", "f")).st_mode), 0o640)
        self.assertEqual(stat.S_IMODE(os.stat(self.p("dirB", "f")).st_mode), 0o600)

    def test_chmod_of_a_folder(self) -> None:
        os.mkdir(self.p("dirA", "sub"))
        self.run_through(os.chmod, self.p("cur", "sub"), 0o700, swap=False)
        self.assertEqual(stat.S_IMODE(os.stat(self.p("dirA", "sub")).st_mode), 0o700)

    def test_chmod_of_nothing_raises(self) -> None:
        with self.assertRaises(FileNotFoundError):
            self.run_through(os.chmod, self.p("cur", "nothing"), 0o600, swap=False)

    def test_chmod_not_following_or_with_dir_fd_is_not_through(self) -> None:
        folder = os.open(self.A, os.O_RDONLY)
        self.addCleanup(os.close, folder)
        self.put(self.p("dirA", "f"))
        self.assertNotThrough(os.chmod, self.p("cur", "f"), 0o600, follow_symlinks=False)
        self.assertNotThrough(os.chmod, self.p("cur", "f"), 0o600, dir_fd=folder)
        self.assertNotThrough(pathlib.Path(self.cur, "f").chmod, 0o600, follow_symlinks=False)

    def test_path_chmod(self) -> None:
        self.put(self.p("dirA", "f"))
        self.put(self.p("dirB", "f"))
        os.chmod(self.p("dirA", "f"), 0o600)
        os.chmod(self.p("dirB", "f"), 0o600)
        self.assertIsNone(self.run_through(pathlib.Path(self.cur, "f").chmod, 0o644))
        self.assertEqual(stat.S_IMODE(os.stat(self.p("dirA", "f")).st_mode), 0o644)
        self.assertEqual(stat.S_IMODE(os.stat(self.p("dirB", "f")).st_mode), 0o600)


class Readers(_Through):
    def reach(self, path: str, follow: bool = True) -> hold.Held:
        held = hold.reach(path, follow)
        self.helds.append(held)
        return held

    def test_only_three_actions(self) -> None:
        self.assertIsNotNone(catalog.reader_through("file::read"))
        self.assertIsNotNone(catalog.reader_through("file::list"))
        self.assertIsNotNone(catalog.reader_through("file::stat"))
        for action in ("env::read", "net::connect", "file::write", "nonsense"):
            self.assertIsNone(catalog.reader_through(action))

    def test_read_is_the_bytes_of_the_held_file_and_matches_the_name_reader(self) -> None:
        self.put(self.p("dirA", "f"), "in A")
        self.put(self.p("dirB", "f"), "in B")
        held = self.reach(self.p("cur", "f"))
        self.swap()
        self.assertEqual(catalog.reader_through("file::read")(held), b"in A")  # type: ignore[misc]
        self.assertEqual(catalog.READERS["file::read"](self.p("dirA", "f")), b"in A")

    def test_read_of_nothing_and_of_a_folder(self) -> None:
        held = self.reach(self.p("cur", "nothing"))
        with self.assertRaises(FileNotFoundError):
            catalog.reader_through("file::read")(held)  # type: ignore[misc]
        held = self.reach(self.p("cur"))
        with self.assertRaises(IsADirectoryError):
            catalog.reader_through("file::read")(held)  # type: ignore[misc]

    def test_read_of_a_walk_error_raises_it(self) -> None:
        held = self.reach(self.p("nope", "f"))
        with self.assertRaises(FileNotFoundError):
            catalog.reader_through("file::read")(held)  # type: ignore[misc]

    def test_read_too_large_and_not_regular(self) -> None:
        with open(self.p("dirA", "big"), "wb") as handle:
            handle.truncate(catalog.MAX_READ_BYTES + 1)
        held = self.reach(self.p("cur", "big"))
        with self.assertRaises(TooLarge):
            catalog.reader_through("file::read")(held)  # type: ignore[misc]
        with open(self.p("dirA", "exact"), "wb") as handle:
            handle.truncate(catalog.MAX_READ_BYTES)
        held = self.reach(self.p("cur", "exact"))
        self.assertEqual(len(catalog.reader_through("file::read")(held)), catalog.MAX_READ_BYTES)  # type: ignore[misc,arg-type]
        os.mkfifo(self.p("dirA", "pipe"))
        held = self.reach(self.p("cur", "pipe"))
        with self.assertRaises(NotRegular):  # does not wait for a writer
            catalog.reader_through("file::read")(held)  # type: ignore[misc]
        with self.assertRaises(NotRegular):
            catalog.READERS["file::read"](self.p("dirA", "pipe"))

    def test_list_is_a_tuple_of_the_held_folder(self) -> None:
        self.put(self.p("dirA", "a"))
        self.put(self.p("dirA", "b"))
        self.put(self.p("dirB", "z"))
        held = self.reach(self.p("cur"))
        self.swap()
        found = catalog.reader_through("file::list")(held)  # type: ignore[misc]
        self.assertIsInstance(found, tuple)
        self.assertEqual(sorted(found), ["a", "b"])  # type: ignore[arg-type]
        self.assertEqual(sorted(catalog.READERS["file::list"](self.A)), ["a", "b"])  # type: ignore[arg-type]

    def test_list_of_a_file_or_nothing_raises(self) -> None:
        self.put(self.p("dirA", "f"))
        with self.assertRaises(NotADirectoryError):
            catalog.reader_through("file::list")(self.reach(self.p("cur", "f")))  # type: ignore[misc]
        with self.assertRaises(FileNotFoundError):
            catalog.reader_through("file::list")(self.reach(self.p("cur", "nothing")))  # type: ignore[misc]

    def test_stat_is_the_facts_dict_and_matches_the_name_reader(self) -> None:
        self.put(self.p("dirA", "f"), "abc")
        self.put(self.p("dirB", "f"), "abcdef")
        held = self.reach(self.p("cur", "f"))
        self.swap()
        facts = catalog.reader_through("file::stat")(held)  # type: ignore[misc]
        self.assertEqual(facts, {"exists": True, "is_file": True, "is_dir": False, "size": 3})
        self.assertEqual(facts, catalog.READERS["file::stat"](self.p("dirA", "f")))
        folder = catalog.reader_through("file::stat")(self.reach(self.A))  # type: ignore[misc]
        self.assertEqual(folder, catalog.READERS["file::stat"](self.A))
        self.assertTrue(folder["is_dir"])  # type: ignore[index]

    def test_stat_of_nothing_or_an_error_is_does_not_exist(self) -> None:
        missing = {"exists": False, "is_file": False, "is_dir": False, "size": None}
        reader = catalog.reader_through("file::stat")
        self.assertEqual(reader(self.reach(self.p("cur", "nothing"))), missing)  # type: ignore[misc]
        held = self.reach(self.p("nope", "f"))
        self.assertIsNotNone(held.error)
        self.assertEqual(reader(held), missing)  # type: ignore[misc]
        self.assertEqual(catalog.READERS["file::stat"](self.p("nope", "f")), missing)


if __name__ == "__main__":
    unittest.main()
