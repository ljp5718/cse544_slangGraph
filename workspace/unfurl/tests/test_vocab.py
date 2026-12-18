"""How objects are named (`vocab.normalize_object`), and that the monitor uses the same names."""

from __future__ import annotations

import os
import shutil
import tempfile
import unittest

from unfurl.monitor import Monitor, Violation
from unfurl.vocab import Op, normalize_object


class SymlinkThenDotDotTest(unittest.TestCase):
    """`link/../a.txt` where `link` points into `deep/sub`: the kernel opens `deep/a.txt`.

    Found 2026-12-07: the name used to be built by collapsing `..` before resolving
    the symlink, which gave `a.txt`. A tool allowed to read `a.txt` then read
    `deep/a.txt` and the monitor saw no violation.
    """

    def setUp(self) -> None:
        self.dir = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        os.makedirs(os.path.join(self.dir, "deep", "sub"))
        os.symlink(os.path.join(self.dir, "deep", "sub"), os.path.join(self.dir, "link"))
        for name, text in (("a.txt", "top"), ("deep/a.txt", "deep")):
            with open(os.path.join(self.dir, name), "w") as f:
                f.write(text)
        self.tricky = os.path.join(self.dir, "link", "..", "a.txt")

    def test_the_name_is_the_file_the_kernel_opens(self) -> None:
        self.assertEqual(normalize_object("file", self.tricky), os.path.join(self.dir, "deep", "a.txt"))
        with open(self.tricky) as f:
            self.assertEqual(f.read(), "deep")

    def test_the_monitor_refuses_the_file_really_opened(self) -> None:
        allowed = [Op("file", "read", os.path.join(self.dir, "a.txt"))]
        with Monitor().activate(allowed):
            with self.assertRaises(Violation) as caught:
                open(self.tricky).read()
        self.assertEqual(caught.exception.op, Op("file", "read", os.path.join(self.dir, "deep", "a.txt")))

    def test_a_relative_name_uses_the_current_folder(self) -> None:
        here = os.getcwd()
        os.chdir(self.dir)
        try:
            self.assertEqual(normalize_object("file", "link/../a.txt"), os.path.join(self.dir, "deep", "a.txt"))
        finally:
            os.chdir(here)


class CompiledFilesOutsideImportsTest(unittest.TestCase):
    def test_writing_a_pyc_file_yourself_is_not_internal(self) -> None:
        # Found 2026-12-07: any `__pycache__/*.pyc` write used to be internal.
        base = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, base, ignore_errors=True)
        os.makedirs(os.path.join(base, "pkg", "__pycache__"))
        target = os.path.join(base, "pkg", "__pycache__", "mod.cpython-312.pyc")
        with Monitor().activate([]):
            with self.assertRaises(Violation):
                open(target, "w").close()
        self.assertFalse(os.path.exists(target))


class OtherNamesTest(unittest.TestCase):
    def test_network_names_use_the_default_port(self) -> None:
        self.assertEqual(normalize_object("net", "https://Example.com/x"), "example.com:443")
        self.assertEqual(normalize_object("net", ("10.0.0.5", 7000)), "10.0.0.5:7000")

    def test_a_program_path_is_resolved_like_a_file(self) -> None:
        self.assertEqual(normalize_object("proc", ["/bin/../bin/sh", "-c", "x"]), os.path.realpath("/bin/sh"))


if __name__ == "__main__":
    unittest.main()
