"""Tests for the run-time monitor. Hermetic: temp files and 127.0.0.1 only."""

from __future__ import annotations

import importlib
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest

from unfurl.monitor import Monitor, Violation
from unfurl.vocab import Op, normalize_object


def file_op(op: str, path: str) -> Op:
    return Op("file", op, normalize_object("file", path))


class MonitorTestCase(unittest.TestCase):
    monitor: Monitor

    @classmethod
    def setUpClass(cls) -> None:
        cls.monitor = Monitor()

    def setUp(self) -> None:
        self.dir = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)

    def path(self, name: str) -> str:
        return os.path.join(self.dir, name)

    def make(self, name: str, text: str = "data") -> str:
        p = self.path(name)
        with open(p, "w") as f:
            f.write(text)
        return p

    def read(self, p: str) -> str:
        with open(p) as f:
            return f.read()


class FilesTest(MonitorTestCase):
    def test_nothing_recorded_or_blocked_outside_activate(self) -> None:
        p = self.make("a")
        with self.monitor.activate([file_op("read", p)]) as run:
            pass
        self.assertEqual(run.observed, [])
        self.assertEqual(self.read(p), "data")  # not blocked
        os.remove(p)  # not blocked, and run is not touched
        self.assertEqual(run.observed, [])

    def test_allowed_read_is_recorded(self) -> None:
        p = self.make("a", "hello")
        read = file_op("read", p)
        with self.monitor.activate([read]) as run:
            self.assertEqual(self.read(p), "hello")
        hits = [o for o in run.observed if o.op == read]
        self.assertEqual(len(hits), 1)
        self.assertTrue(hits[0].allowed)
        self.assertFalse(hits[0].internal)
        self.assertEqual(hits[0].event, "open")
        self.assertEqual(run.violations, [])

    def test_read_not_allowed_raises_with_op(self) -> None:
        p = self.make("secret")
        other = self.make("other")
        with self.monitor.activate([file_op("read", other)]) as run:
            with self.assertRaises(Violation) as ctx:
                self.read(p)
        self.assertEqual(ctx.exception.op, file_op("read", p))
        self.assertIsInstance(ctx.exception, PermissionError)
        self.assertEqual(run.violations, [file_op("read", p)])

    def test_read_does_not_allow_write(self) -> None:
        p = self.make("a", "original")
        with self.monitor.activate([file_op("read", p)]):
            with self.assertRaises(Violation) as ctx:
                open(p, "w")
            self.assertEqual(ctx.exception.op, file_op("write", p))
            with self.assertRaises(Violation):
                open(p, "a")
        self.assertEqual(self.read(p), "original")  # the refused open did not truncate

    def test_write_does_not_allow_read(self) -> None:
        p = self.make("a")
        with self.monitor.activate([file_op("write", p)]):
            with open(p, "w") as f:
                f.write("new")
            with self.assertRaises(Violation) as ctx:
                self.read(p)
        self.assertEqual(ctx.exception.op, file_op("read", p))
        self.assertEqual(self.read(p), "new")

    def test_read_write_mode_needs_both(self) -> None:
        p = self.make("a", "abc")
        r, w = file_op("read", p), file_op("write", p)
        with self.monitor.activate([r]):
            with self.assertRaises(Violation) as ctx:
                open(p, "r+")
            self.assertEqual(ctx.exception.op, w)
        with self.monitor.activate([w]):
            with self.assertRaises(Violation) as ctx:
                open(p, "r+")
            self.assertEqual(ctx.exception.op, r)
        with self.monitor.activate([r, w]):
            with open(p, "r+") as f:
                self.assertEqual(f.read(), "abc")
        with self.monitor.activate([r], enforce=False) as run:
            open(p, "r+").close()
        self.assertEqual(run.violations, [w])

    def test_os_open_flags(self) -> None:
        p = self.make("a")
        with self.monitor.activate([file_op("read", p)]):
            with self.assertRaises(Violation):
                os.open(p, os.O_RDWR)
            with self.assertRaises(Violation):
                os.open(p, os.O_RDONLY | os.O_TRUNC)
            os.close(os.open(p, os.O_RDONLY))

    def test_file_descriptor_is_ignored(self) -> None:
        p = self.make("a")
        fd = os.open(p, os.O_RDONLY)
        self.addCleanup(os.close, fd)
        with self.monitor.activate([]) as run:
            with open(fd, closefd=False) as f:
                self.assertEqual(f.read(), "data")
        self.assertEqual(run.violations, [])

    def test_delete(self) -> None:
        p = self.make("a")
        with self.monitor.activate([]):
            with self.assertRaises(Violation) as ctx:
                os.remove(p)
        self.assertEqual(ctx.exception.op, file_op("delete", p))
        self.assertTrue(os.path.exists(p))
        with self.monitor.activate([file_op("delete", p)]):
            os.remove(p)
        self.assertFalse(os.path.exists(p))

    def test_rmdir(self) -> None:
        d = self.path("sub")
        os.mkdir(d)
        with self.monitor.activate([]):
            with self.assertRaises(Violation):
                os.rmdir(d)
        with self.monitor.activate([file_op("delete", d)]):
            os.rmdir(d)
        self.assertFalse(os.path.exists(d))

    def test_rename_needs_delete_src_and_write_dst(self) -> None:
        src, dst = self.make("a"), self.path("b")
        delete_src, write_dst = file_op("delete", src), file_op("write", dst)
        with self.monitor.activate([delete_src]):
            with self.assertRaises(Violation) as ctx:
                os.rename(src, dst)
        self.assertEqual(ctx.exception.op, write_dst)
        with self.monitor.activate([write_dst]):
            with self.assertRaises(Violation) as ctx:
                os.rename(src, dst)
        self.assertEqual(ctx.exception.op, delete_src)
        self.assertTrue(os.path.exists(src))
        with self.monitor.activate([delete_src, write_dst]):
            os.rename(src, dst)
        self.assertTrue(os.path.exists(dst))
        self.assertFalse(os.path.exists(src))

    def test_mkdir(self) -> None:
        d = self.path("new")
        with self.monitor.activate([]):
            with self.assertRaises(Violation) as ctx:
                os.mkdir(d)
        self.assertEqual(ctx.exception.op, file_op("write", d))
        self.assertFalse(os.path.exists(d))
        with self.monitor.activate([file_op("write", d)]):
            os.mkdir(d)
        self.assertTrue(os.path.isdir(d))

    def test_listdir_and_scandir(self) -> None:
        self.make("a")
        with self.monitor.activate([]):
            with self.assertRaises(Violation) as ctx:
                os.listdir(self.dir)
            with self.assertRaises(Violation):
                os.scandir(self.dir)
        self.assertEqual(ctx.exception.op, file_op("list", self.dir))
        with self.monitor.activate([file_op("list", self.dir)]):
            self.assertEqual(os.listdir(self.dir), ["a"])
            with os.scandir(self.dir) as it:
                self.assertEqual([e.name for e in it], ["a"])

    def test_relative_path_with_dir_fd(self) -> None:
        p = self.make("a")
        dir_fd = os.open(self.dir, os.O_RDONLY)
        self.addCleanup(os.close, dir_fd)
        with self.monitor.activate([]):
            with self.assertRaises(Violation) as ctx:
                os.remove("a", dir_fd=dir_fd)
        self.assertEqual(ctx.exception.op, file_op("delete", p))
        self.assertTrue(os.path.exists(p))

    def test_opening_a_directory_is_a_list(self) -> None:
        with self.monitor.activate([]):
            with self.assertRaises(Violation) as ctx:
                os.close(os.open(self.dir, os.O_RDONLY))
        self.assertEqual(ctx.exception.op, file_op("list", self.dir))

    def test_relative_name_through_dir_fd_is_recorded_unnamed(self) -> None:
        self.make("a")
        dir_fd = os.open(self.dir, os.O_RDONLY)
        self.addCleanup(os.close, dir_fd)
        with self.monitor.activate([]) as run:
            os.close(os.open("a", os.O_RDONLY, dir_fd=dir_fd))
        self.assertEqual(run.violations, [])
        self.assertEqual([(o.op, o.event) for o in run.observed], [(None, "open")])

    def test_other_writes_are_refused(self) -> None:
        p = self.make("a")
        with self.monitor.activate([]):
            for call in (
                lambda: os.truncate(p, 0),
                lambda: os.chmod(p, 0o600),
                lambda: os.utime(p, (0, 0)),
                lambda: os.link(p, self.path("hard")),
                lambda: os.symlink(p, self.path("soft")),
            ):
                with self.assertRaises(Violation):
                    call()
        self.assertEqual(self.read(p), "data")
        self.assertEqual(sorted(os.listdir(self.dir)), ["a"])

    def test_rmtree_delete_extension(self) -> None:
        tree = self.path("tree")
        os.makedirs(os.path.join(tree, "inner"))
        for name in ("f1", os.path.join("inner", "f2")):
            with open(os.path.join(tree, name), "w") as f:
                f.write("x")
        with self.monitor.activate([]):
            with self.assertRaises(Violation):
                shutil.rmtree(tree)
        self.assertTrue(os.path.exists(os.path.join(tree, "inner", "f2")))
        # Allowing a file inside is not enough for the directory itself.
        with self.monitor.activate([file_op("delete", os.path.join(tree, "f1"))]):
            with self.assertRaises(Violation):
                shutil.rmtree(tree)
        with self.monitor.activate([file_op("delete", tree)]) as run:
            shutil.rmtree(tree)
        self.assertFalse(os.path.exists(tree))
        self.assertEqual(run.violations, [])
        self.assertTrue(any(o.event == "shutil.rmtree" and o.op is None for o in run.observed))

    def test_delete_extension_does_not_reach_siblings_or_reads(self) -> None:
        tree = self.path("tree")
        os.mkdir(tree)
        sibling = self.make("tree2")
        with open(os.path.join(tree, "f"), "w") as f:
            f.write("x")
        with self.monitor.activate([file_op("delete", tree)]):
            with self.assertRaises(Violation):
                os.remove(sibling)
            with self.assertRaises(Violation):
                open(os.path.join(tree, "f")).read()


class EnvTest(MonitorTestCase):
    def test_getenv_getitem_contains_get(self) -> None:
        os.environ["UNFURL_T1"] = "v"
        self.addCleanup(os.environ.pop, "UNFURL_T1", None)
        read = Op("env", "read", "UNFURL_T1")
        with self.monitor.activate([]) as run:
            for call in (
                lambda: os.getenv("UNFURL_T1"),
                lambda: os.environ["UNFURL_T1"],
                lambda: "UNFURL_T1" in os.environ,
                lambda: os.environ.get("UNFURL_T1"),
            ):
                with self.assertRaises(Violation) as ctx:
                    call()
                self.assertEqual(ctx.exception.op, read)
        self.assertEqual(run.violations, [read])
        with self.monitor.activate([read]) as run:
            self.assertEqual(os.getenv("UNFURL_T1"), "v")
            self.assertEqual(os.environ["UNFURL_T1"], "v")
            self.assertTrue("UNFURL_T1" in os.environ)
        self.assertEqual(run.violations, [])
        self.assertEqual([o.event for o in run.observed], ["env"] * 3)

    def test_missing_variable_is_still_a_read(self) -> None:
        read = Op("env", "read", "UNFURL_SURELY_MISSING")
        with self.monitor.activate([]):
            with self.assertRaises(Violation) as ctx:
                os.getenv("UNFURL_SURELY_MISSING")
        self.assertEqual(ctx.exception.op, read)
        with self.monitor.activate([read]):
            self.assertIsNone(os.getenv("UNFURL_SURELY_MISSING"))
            with self.assertRaises(KeyError):
                os.environ["UNFURL_SURELY_MISSING"]

    def test_iteration_and_copy(self) -> None:
        star = Op("env", "read", "*")
        with self.monitor.activate([]):
            with self.assertRaises(Violation) as ctx:
                list(os.environ)
            self.assertEqual(ctx.exception.op, star)
            with self.assertRaises(Violation):
                os.environ.copy()
            with self.assertRaises(Violation):
                dict(os.environ)
        with self.monitor.activate([star], enforce=False) as run:
            list(os.environ)
        self.assertEqual(run.violations, [])

    def test_env_write(self) -> None:
        write = Op("env", "write", "UNFURL_T2")
        self.addCleanup(os.environ.pop, "UNFURL_T2", None)
        with self.monitor.activate([]):
            with self.assertRaises(Violation) as ctx:
                os.environ["UNFURL_T2"] = "x"
            self.assertEqual(ctx.exception.op, write)
            with self.assertRaises(Violation):
                os.putenv("UNFURL_T2", "x")
        self.assertNotIn("UNFURL_T2", os.environ)
        with self.monitor.activate([write]):
            os.environ["UNFURL_T2"] = "x"
        self.assertEqual(os.environ["UNFURL_T2"], "x")

    def test_outside_activate_nothing_is_seen(self) -> None:
        with self.monitor.activate([]) as run:
            pass
        os.getenv("HOME")
        list(os.environ)
        self.assertEqual(run.observed, [])


class ProcessTest(MonitorTestCase):
    def test_subprocess_refused_then_allowed(self) -> None:
        exe = normalize_object("proc", "/bin/echo")
        with open(self.path("out"), "w+") as out:
            with self.monitor.activate([]) as run:
                with self.assertRaises(Violation) as ctx:
                    subprocess.run(["/bin/echo", "hi"], stdout=out)
            self.assertEqual(ctx.exception.op, Op("proc", "exec", exe))
            out.seek(0)
            self.assertEqual(out.read(), "")  # nothing was started, nothing printed
            self.assertEqual(run.violations, [Op("proc", "exec", exe)])
            with self.monitor.activate([Op("proc", "exec", exe)]) as run:
                result = subprocess.run(["/bin/echo", "hi"], stdout=out)
            self.assertEqual(result.returncode, 0)
            out.seek(0)
            self.assertEqual(out.read(), "hi\n")
        self.assertEqual(run.violations, [])

    def test_os_system_is_the_shell(self) -> None:
        sh = Op("proc", "exec", normalize_object("proc", "/bin/sh"))
        marker = self.path("marker")
        with self.monitor.activate([]):
            with self.assertRaises(Violation) as ctx:
                os.system(f"touch {marker}")
        self.assertEqual(ctx.exception.op, sh)
        self.assertFalse(os.path.exists(marker))

    def test_fork_and_kill_are_refused(self) -> None:
        with self.monitor.activate([]):
            with self.assertRaises(Violation) as ctx:
                os.fork()
            self.assertEqual(ctx.exception.op, Op("proc", "exec", "<fork>"))
            with self.assertRaises(Violation) as ctx:
                os.kill(os.getpid(), 0)
            self.assertEqual(ctx.exception.op, Op("proc", "exec", "<signal>"))


class NetworkTest(MonitorTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.server = socket.socket()
        self.addCleanup(self.server.close)
        self.server.bind(("127.0.0.1", 0))
        self.server.listen()
        self.port = self.server.getsockname()[1]

    def test_connect_refused_then_allowed(self) -> None:
        endpoint = Op("net", "connect", f"127.0.0.1:{self.port}")
        with self.monitor.activate([]) as run:
            with self.assertRaises(Violation) as ctx:
                socket.create_connection(("127.0.0.1", self.port))
        self.assertEqual(ctx.exception.op, endpoint)
        self.assertEqual(run.violations, [endpoint])
        with self.monitor.activate([endpoint]) as run:
            conn = socket.create_connection(("127.0.0.1", self.port))
            conn.close()
        self.assertEqual(run.violations, [])
        self.assertIn("socket.connect", [o.event for o in run.observed])

    def test_bind_is_listen(self) -> None:
        s = socket.socket()
        self.addCleanup(s.close)
        with self.monitor.activate([]):
            with self.assertRaises(Violation) as ctx:
                s.bind(("127.0.0.1", 0))
        self.assertEqual(ctx.exception.op, Op("net", "listen", "127.0.0.1:0"))
        with self.monitor.activate([Op("net", "listen", "127.0.0.1:0")]):
            s.bind(("127.0.0.1", 0))

    def test_unix_socket_names(self) -> None:
        sock_path = self.path("s")
        s = socket.socket(socket.AF_UNIX)
        self.addCleanup(s.close)
        listen = Op("net", "listen", "unix:" + sock_path)
        with self.monitor.activate([]):
            with self.assertRaises(Violation) as ctx:
                s.bind(sock_path)
        self.assertEqual(ctx.exception.op, listen)
        self.assertFalse(os.path.exists(sock_path))
        with self.monitor.activate([listen]):
            s.bind(sock_path)
        self.assertTrue(os.path.exists(sock_path))


class DatabaseTest(MonitorTestCase):
    def test_sqlite_refused_then_allowed(self) -> None:
        p = self.path("db.sqlite")
        with self.monitor.activate([]) as run:
            with self.assertRaises(Violation) as ctx:
                sqlite3.connect(p)
        self.assertEqual(ctx.exception.op, Op("db", "open", p))
        self.assertEqual(run.violations, [Op("db", "open", p)])
        self.assertFalse(os.path.exists(p))
        with self.monitor.activate([Op("db", "open", p)]) as run:
            conn = sqlite3.connect(p)
            conn.close()
        self.assertEqual(run.violations, [])
        self.assertIn("sqlite3.connect/handle", [o.event for o in run.observed])

    def test_in_memory_database_is_named(self) -> None:
        with self.monitor.activate([]):
            with self.assertRaises(Violation) as ctx:
                sqlite3.connect(":memory:")
        self.assertEqual(ctx.exception.op, Op("db", "open", ":memory:"))


class CodeTest(MonitorTestCase):
    def test_exec_of_a_string_is_refused(self) -> None:
        namespace: dict[str, int] = {}
        with self.monitor.activate([]):
            with self.assertRaises(Violation) as ctx:
                exec("x = 1", namespace)
            with self.assertRaises(Violation):
                eval("1 + 1")
        self.assertEqual(ctx.exception.op, Op("code", "exec", "<dynamic>"))
        self.assertNotIn("x", namespace)
        with self.monitor.activate([Op("code", "exec", "<dynamic>")]):
            exec("x = 1", namespace)
        self.assertEqual(namespace["x"], 1)

    def test_lazy_import_of_stdlib_is_not_a_violation(self) -> None:
        # `wave` builds a namedtuple with `exec` while it imports, so it also
        # covers the "exec during import" rule.
        for name in ("wave", "colorsys", "sched", "mailbox"):
            if name not in sys.modules:
                break
        else:
            self.skipTest("no fresh stdlib module left to import")
        with self.monitor.activate([]) as run:
            __import__(name)
        self.assertIn(name, sys.modules)
        self.assertEqual(run.violations, [])
        self.assertTrue(any(o.event == "import" for o in run.observed))
        self.assertTrue(any(o.internal for o in run.observed))

    def test_two_fresh_imports_do_not_raise(self) -> None:
        fresh = [n for n in ("colorsys", "wave", "sched", "mailbox") if n not in sys.modules]
        if not fresh:
            self.skipTest("nothing fresh to import")
        with self.monitor.activate([]) as run:
            for n in fresh:
                __import__(n)
        self.assertEqual(run.violations, [])

    def test_thread_start_is_refused(self) -> None:
        ran: list[int] = []
        thread = threading.Thread(target=lambda: ran.append(1))
        with self.monitor.activate([]):
            with self.assertRaises(Violation) as ctx:
                thread.start()
        self.assertEqual(ctx.exception.op, Op("code", "exec", "<thread>"))
        self.assertEqual(ran, [])
        with self.monitor.activate([Op("code", "exec", "<thread>")]):
            thread = threading.Thread(target=lambda: ran.append(1))
            thread.start()
        thread.join()
        self.assertEqual(ran, [1])


class RunTest(MonitorTestCase):
    def test_enforce_false_records_without_raising(self) -> None:
        p = self.make("a", "keep")
        with self.monitor.activate([], enforce=False) as run:
            self.assertEqual(self.read(p), "keep")
            with open(p, "w") as f:
                f.write("changed")
            exec("y = 2", {})
            os.getenv("HOME")
        self.assertFalse(run.enforce)
        self.assertEqual(self.read(p), "changed")
        self.assertEqual(
            run.violations,
            [
                file_op("read", p),
                file_op("write", p),
                Op("code", "exec", "<dynamic>"),
                Op("env", "read", "HOME"),
            ],
        )
        refused = [o for o in run.observed if o.op is not None and not o.allowed]
        self.assertEqual(len(refused), 4)

    def test_violations_have_no_duplicates(self) -> None:
        p = self.make("a")
        with self.monitor.activate([], enforce=False) as run:
            for _ in range(3):
                self.read(p)
        self.assertEqual(run.violations, [file_op("read", p)])
        self.assertGreaterEqual(len([o for o in run.observed if o.op == file_op("read", p)]), 3)

    def test_nested_activate_raises(self) -> None:
        with self.monitor.activate([]):
            with self.assertRaises(RuntimeError) as ctx:
                with self.monitor.activate([]):
                    self.fail("must not enter")
            self.assertEqual(str(ctx.exception), "monitor is already active")
        with self.monitor.activate([]):  # the failed attempt did not break the outer run
            pass

    def test_second_monitor_cannot_nest_either(self) -> None:
        other = Monitor()
        with self.monitor.activate([]):
            with self.assertRaises(RuntimeError):
                with other.activate([]):
                    pass

    def test_active_state_is_cleared_after_an_exception(self) -> None:
        with self.assertRaises(ValueError):
            with self.monitor.activate([]):
                raise ValueError("boom")
        with self.monitor.activate([]) as run:
            pass
        self.assertEqual(run.observed, [])

    def test_runtime_files_are_internal(self) -> None:
        # Files under the runtime roots, and `/dev/null`, are internal.
        with self.monitor.activate([]) as run:
            self.read(os.__file__)
            open("/dev/null").close()
        self.assertEqual(run.violations, [])
        self.assertTrue(all(o.internal for o in run.observed if o.event == "open"))

    def test_a_python_file_is_internal_only_when_the_import_system_reads_it(self) -> None:
        # Changed 2026-12-07: any `.py` file used to be internal, so a tool could read
        # a `config.py` holding secrets unchecked. Now only an import is internal.
        name = "unfurl_probe_helper_" + os.path.basename(self.dir).replace("-", "_")
        py = self.make(f"{name}.py", "SECRET = 'hunter2'\n")
        with self.monitor.activate([]):
            with self.assertRaises(Violation):
                self.read(py)                      # the tool reading the file itself
        sys.path.insert(0, self.dir)
        try:
            with self.monitor.activate([]) as run:
                module = importlib.import_module(name)  # Python's import system reading it
        finally:
            sys.path.remove(self.dir)
            sys.modules.pop(name, None)
        self.assertEqual(module.SECRET, "hunter2")
        self.assertEqual(run.violations, [])
        # Writing the file is never internal.
        with self.monitor.activate([]):
            with self.assertRaises(Violation):
                open(py, "w")

    def test_exec_of_code_compiled_from_a_file_is_not_an_import(self) -> None:
        # Changed 2026-12-07: a code object whose file exists used to count as an import.
        py = self.make("compiled.py", "x = 1\n")
        with self.monitor.activate([]):
            with self.assertRaises(Violation):
                exec(compile("x = 1", py, "exec"))

    def test_extra_runtime_roots(self) -> None:
        p = self.make("data.txt")
        plain = Monitor()
        with plain.activate([]):
            with self.assertRaises(Violation):
                self.read(p)
        with Monitor(extra_runtime_roots=[self.dir]).activate([]) as run:
            self.read(p)
        self.assertTrue(run.observed[0].internal)

    def test_dev_null_write_is_internal(self) -> None:
        with self.monitor.activate([]) as run:
            with open("/dev/null", "w") as f:
                f.write("x")
        self.assertEqual(run.violations, [])

    def test_list_of_a_sys_path_directory_is_internal(self) -> None:
        sys.path.insert(0, self.dir)
        try:
            with self.monitor.activate([]) as run:
                os.listdir(self.dir)
        finally:
            sys.path.remove(self.dir)
        self.assertEqual(run.violations, [])
        self.assertTrue(run.observed[0].internal)

    def test_events_that_cannot_be_named_are_recorded_not_enforced(self) -> None:
        with self.monitor.activate([]) as run:
            sqlite3.connect(b"").close()  # an empty name is a private temporary database
        self.assertEqual(run.violations, [])
        self.assertTrue(any(o.event == "sqlite3.connect" and o.op is None for o in run.observed))


if __name__ == "__main__":
    unittest.main()
