"""Windows of held calls (decision 36; docs/loop.md §10; `programs.py`): a held call that can be put off gets a promise, and
nothing happens outside until the program needs something real.

Linux x86_64 with seccomp user notification and a C compiler only. Every program is compiled into, and runs in, a
temporary folder. Four groups:

- `Probe7`: probe 7's copy program (`test_mechanisms.WindowProbe`), stepped by `programs.step`: the write and the read are
  decided together, before `out.txt` exists.
- `Limits`, `Failure`, `Off`: `window_records` and `window_bytes`, a promise that fails for real, and `windows=False`.
- `PumpClient`: a compiled client of example 05's pump, run by a Python tool through `subprocess.run` with the real engine,
  the real judge and `cedar`: the one question names `pump::calibrate pump-1` before anything is sent.
- `E2bWindowsOn`, `E2bWindowsOff`: the existing E2b tests with windows given either way.
"""

from __future__ import annotations

import atexit
import contextlib
import io
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from unittest import mock

_CARGO = os.path.expanduser("~/.cargo/bin")
if shutil.which("cedar") is None and os.path.exists(os.path.join(_CARGO, "cedar")):
    os.environ["PATH"] = _CARGO + os.pathsep + os.environ.get("PATH", "")

from unfurl import domain, engine, programs  # noqa: E402
from unfurl.answer import AlwaysYes, Scripted  # noqa: E402
from unfurl.decide import Decisions  # noqa: E402
from unfurl.judge import Judge  # noqa: E402
from unfurl.records import Analysis, Answer, Caller, Question, Refused  # noqa: E402
from unfurl.session import SessionStore  # noqa: E402
from unfurl.tests import test_domain as td  # noqa: E402
from unfurl.tests import test_programs as tp  # noqa: E402

CC = shutil.which("cc") or shutil.which("gcc")
CEDAR = shutil.which("cedar")
SUPPORTED = programs.available()
needs_stepping = unittest.skipUnless(SUPPORTED and CC, "stepping needs Linux x86_64, seccomp user notification and a C compiler")
WHO = Caller("alice", session="s-windows")

# --------------------------------------------------------------------------- the programs
#: Probe 7's program (the same text as `test_mechanisms._COPY_C`).
COPY_C = r"""
#include <fcntl.h>
#include <stdio.h>
#include <unistd.h>
int main(void) {
    int out = open("out.txt", O_WRONLY | O_CREAT | O_TRUNC, 0644);
    if (out < 0) return 1;
    if (write(out, "header\n", 7) != 7) return 3;
    int in = open("in.txt", O_RDONLY);
    if (in < 0) return 2;
    char buf[64]; ssize_t n = read(in, buf, sizeof buf);
    if (n > 0 && write(out, buf, n) != n) return 4;
    close(in); close(out);
    return 0;
}
"""

#: Opens a.txt, writes `argv[1]` bytes to it, opens b.txt and c.txt for writing, then reads in.txt.
BATCH_C = r"""
#include <fcntl.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
int main(int argc, char **argv) {
    int n = argc > 1 ? atoi(argv[1]) : 1;
    char big[4096]; memset(big, 'x', sizeof big);
    int a = open("a.txt", O_WRONLY | O_CREAT | O_TRUNC, 0644);
    if (a < 0) return 1;
    while (n > 0) { int k = n < (int)sizeof big ? n : (int)sizeof big; if (write(a, big, k) != k) return 2; n -= k; }
    int b = open("b.txt", O_WRONLY | O_CREAT | O_TRUNC, 0644);
    int c = open("c.txt", O_WRONLY | O_CREAT | O_TRUNC, 0644);
    if (b < 0 || c < 0) return 3;
    if (write(b, "b", 1) != 1 || write(c, "c", 1) != 1) return 4;
    int in = open("in.txt", O_RDONLY);
    char buf[16]; if (in < 0 || read(in, buf, sizeof buf) < 0) return 5;
    return 0;
}
"""

#: Opens a file in a folder that does not exist, writes to it, tells the tool that all went well, and exits 0.
FAIL_C = r"""
#include <fcntl.h>
#include <unistd.h>
int main(void) {
    int out = open("nodir/out.txt", O_WRONLY | O_CREAT | O_TRUNC, 0644);
    if (out < 0) return 1;
    if (write(out, "x", 1) != 1) return 2;
    close(out);
    if (write(1, "it worked\n", 10) != 10) return 3;
    return 0;
}
"""

#: Example 05's client: connect to the pump's socket (`argv[1]`), write one JSON line, read the reply.
PUMP_C = r"""
#include <string.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <unistd.h>
int main(int argc, char **argv) {
    if (argc < 2) return 9;
    int s = socket(AF_UNIX, SOCK_STREAM, 0);
    if (s < 0) return 1;
    struct sockaddr_un addr; memset(&addr, 0, sizeof addr);
    addr.sun_family = AF_UNIX;
    strncpy(addr.sun_path, argv[1], sizeof addr.sun_path - 1);
    if (connect(s, (struct sockaddr *)&addr, sizeof addr) < 0) return 2;
    const char *line = "{\"device_id\": \"pump-1\", \"operation\": \"calibrate\", \"value\": 2.5}\n";
    if (write(s, line, strlen(line)) != (ssize_t)strlen(line)) return 3;
    char buf[512]; ssize_t n = read(s, buf, sizeof buf);
    if (n < 0) return 4;
    if (write(1, buf, n) != n) return 5;
    return 0;
}
"""


#: One program, many ways of using a promised descriptor: `argv[1]` names the way.
MISC_C = r"""
#define _GNU_SOURCE
#include <fcntl.h>
#include <stdio.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <unistd.h>
static void say(const char *text) { if (write(1, text, strlen(text)) < 0) _exit(99); }
int main(int argc, char **argv) {
    const char *mode = argc > 1 ? argv[1] : "";
    char text[128], buf[64];
    if (!strcmp(mode, "reuse")) {  /* close a promised descriptor, and get its number again for another file */
        int out = open("out.txt", O_WRONLY | O_CREAT | O_TRUNC, 0644);
        if (write(out, "A", 1) != 1) return 2;
        close(out);
        int in = open("in.txt", O_RDONLY);
        ssize_t n = read(in, buf, sizeof buf);
        if (in != out || n <= 0) return 3;
        if (write(1, buf, n) != n) return 4;
        return 0;
    }
    if (!strcmp(mode, "fstat")) {
        int out = open("out.txt", O_WRONLY | O_CREAT | O_TRUNC, 0644);
        if (write(out, "hello", 5) != 5) return 2;
        struct stat st; if (fstat(out, &st) < 0) return 3;
        snprintf(text, sizeof text, "%ld\n", (long)st.st_size); say(text);
        return 0;
    }
    if (!strcmp(mode, "lseek")) {
        int out = open("out.txt", O_WRONLY | O_CREAT | O_TRUNC, 0644);
        if (write(out, "hello", 5) != 5) return 2;
        snprintf(text, sizeof text, "%ld\n", (long)lseek(out, 0, SEEK_CUR)); say(text);
        if (write(out, "!", 1) != 1) return 3;
        return 0;
    }
    if (!strcmp(mode, "append")) {
        int out = open("out.txt", O_WRONLY | O_APPEND);
        if (out < 0 || write(out, "new\n", 4) != 4) return 2;
        return 0;
    }
    if (!strcmp(mode, "trunc")) {
        int out = open("out.txt", O_WRONLY | O_TRUNC);
        if (out < 0 || write(out, "x", 1) != 1) return 2;
        return 0;
    }
    if (!strcmp(mode, "fork")) {
        int out = open("out.txt", O_WRONLY | O_CREAT | O_TRUNC, 0644);
        if (write(out, "p", 1) != 1) return 2;
        pid_t child = fork();
        if (child == 0) { if (write(out, "c", 1) != 1) _exit(5); _exit(0); }
        int status; waitpid(child, &status, 0);
        return WEXITSTATUS(status);
    }
    if (!strcmp(mode, "rename")) {
        int out = open("out.txt", O_WRONLY | O_CREAT | O_TRUNC, 0644);
        if (write(out, "moved", 5) != 5) return 2;
        if (rename("out.txt", "moved.txt") < 0) return 3;
        return 0;
    }
    if (!strcmp(mode, "twice")) {  /* two writes and a close, no read at all */
        int out = open("out.txt", O_WRONLY | O_CREAT | O_TRUNC, 0644);
        if (write(out, "one,", 4) != 4 || write(out, "two", 3) != 3) return 2;
        close(out);
        return 0;
    }
    return 64;
}
"""

_BUILT: dict[str, str] = {}


def build(name: str, source: str) -> str:
    """Compile `source` once into a temporary folder that goes away at exit."""
    if "folder" not in _BUILT:
        _BUILT["folder"] = os.path.realpath(tempfile.mkdtemp(prefix="unfurl-windows-bin-"))
        atexit.register(shutil.rmtree, _BUILT["folder"], True)
    if name not in _BUILT:
        folder = _BUILT["folder"]
        path = os.path.join(folder, name + ".c")
        with open(path, "w") as handle:
            handle.write(source)
        out = os.path.join(folder, name)
        done = subprocess.run([CC, "-O1", "-o", out, path], capture_output=True, text=True)
        if done.returncode:
            raise RuntimeError(done.stderr)
        _BUILT[name] = out
    return _BUILT[name]


# --------------------------------------------------------------------------- what decides
class Window:
    """A `decide_window` that keeps each window it is given, and what a probe saw at the time: `look()` is called at each
    decision, so a test can say what existed while the window was being decided. `refuse` picks the records to say no to."""

    def __init__(self, look=None, refuse=None) -> None:  # noqa: ANN001
        self.windows: list[list[tuple[str, str]]] = []
        self.seen: list[Analysis] = []
        self.looked: list[object] = []
        self.look = look
        self.refuse = refuse

    def __call__(self, S: Analysis) -> None:
        self.seen.append(S)
        self.windows.append([(a.action, str(a.resource.value)) for a in S.accesses])
        if self.look is not None:
            self.looked.append(self.look())
        if self.refuse is not None:
            for access in S.accesses:
                if self.refuse(access):
                    raise Refused(f"no: {access}")


class Each(tp.Yes):
    """A per-record `decide` (windows off, or a call outside a window) that also looks around at each call."""

    def __init__(self, look=None, refuse=None) -> None:  # noqa: ANN001
        super().__init__(refuse)
        self.look = look
        self.looked: list[object] = []

    def __call__(self, access) -> None:  # noqa: ANN001
        if self.look is not None:
            self.looked.append(self.look())
        super().__call__(access)


class Case(unittest.TestCase):
    """A temporary folder to run in, and `run` for `programs.step` with it."""

    def setUp(self) -> None:
        self.work = os.path.realpath(tempfile.mkdtemp(prefix="unfurl-windows-work-"))
        self.addCleanup(shutil.rmtree, self.work, True)

    def path(self, name: str) -> str:
        return os.path.join(self.work, name)

    def write(self, name: str, text: str) -> str:
        with open(self.path(name), "w") as handle:
            handle.write(text)
        return self.path(name)

    def read(self, name: str) -> str:
        with open(self.path(name)) as handle:
            return handle.read()

    def run_program(self, argv, decide=None, env=None, **kw) -> programs.Stepped:  # noqa: ANN001
        decide = decide if decide is not None else tp.Yes()
        return programs.step(argv, decide=decide, env={} if env is None else env, cwd=self.work, timeout=30, **kw)

    def exists(self, name: str):  # noqa: ANN201
        return lambda: os.path.exists(self.path(name))


# --------------------------------------------------------------------------- probe 7
@needs_stepping
class Probe7(Case):
    def setUp(self) -> None:
        super().setUp()
        self.copy = build("copy", COPY_C)
        self.write("in.txt", "body of in.txt\n")

    def test_both_yes_the_two_records_are_decided_in_one_window_before_out_txt_exists(self) -> None:
        window = Window(look=self.exists("out.txt"))
        done = self.run_program([self.copy], decide=tp.Yes(), decide_window=window)
        self.assertEqual((done.returncode, done.refused, done.failed), (0, None, ""))
        self.assertEqual(window.windows, [[("file::write", self.path("out.txt")), ("file::read", self.path("in.txt"))]])
        self.assertEqual(window.looked, [False], "out.txt did not exist when the window was decided")
        self.assertEqual(self.read("out.txt"), "header\nbody of in.txt\n")
        self.assertEqual([(a.action, str(a.resource.value)) for a in done.records], window.windows[0])

    def test_the_records_are_in_program_order_and_the_write_carries_its_data(self) -> None:
        window = Window()
        self.run_program([self.copy], decide_window=window)
        (S,) = window.seen
        write, read = S.accesses
        self.assertRegex(str(write.where), r"^.*copy:\d+$")
        self.assertLess(S.position(write.where), S.position(read.where))
        self.assertIn("O_WRONLY|O_CREAT|O_TRUNC", str(write.context))
        self.assertIn("header", str(write.context))

    def test_a_no_to_the_write_leaves_nothing_and_kills_the_program(self) -> None:
        window = Window(look=self.exists("out.txt"), refuse=lambda a: a.action == "file::write")
        done = self.run_program([self.copy], decide=tp.Yes(), decide_window=window)
        self.assertIsNone(done.returncode)
        self.assertIsNotNone(done.refused)
        self.assertFalse(os.path.exists(self.path("out.txt")), "nothing of the window was performed")
        self.assertEqual(len(window.windows), 1)

    def test_a_no_to_the_read_leaves_nothing_too(self) -> None:
        window = Window(refuse=lambda a: a.action == "file::read")
        done = self.run_program([self.copy], decide_window=window)
        self.assertIsNotNone(done.refused)
        self.assertFalse(os.path.exists(self.path("out.txt")), "the write was decided with the read: no to one is no to both")

    def test_an_existing_file_is_untouched_by_a_refused_window(self) -> None:
        self.write("out.txt", "keep me\n")
        window = Window(refuse=lambda a: a.action == "file::write")
        done = self.run_program([self.copy], decide_window=window)
        self.assertIsNotNone(done.refused)
        self.assertEqual(self.read("out.txt"), "keep me\n", "not even truncated")

    def test_given_no_decision_for_windows_each_record_goes_to_decide_in_order(self) -> None:
        decide = Each(look=self.exists("out.txt"))
        done = self.run_program([self.copy], decide=decide)
        self.assertEqual(done.returncode, 0)
        self.assertEqual(decide.pairs(), [("file::write", self.path("out.txt")), ("file::read", self.path("in.txt"))])
        self.assertEqual(decide.looked, [False, False])
        self.assertEqual(self.read("out.txt"), "header\nbody of in.txt\n")

    def test_a_window_that_no_read_ends_is_performed_at_the_programs_exit(self) -> None:
        # with no in.txt the read-only open fails (a stand-in is made only for a file that exists), and the program exits
        # with 2: the promised write is decided and performed at the exit
        os.unlink(self.path("in.txt"))
        window = Window()
        done = self.run_program([self.copy], decide_window=window)
        self.assertEqual(done.returncode, 2)
        self.assertEqual(self.read("out.txt"), "header\n")
        self.assertEqual(window.windows[0][0], ("file::write", self.path("out.txt")))


# --------------------------------------------------------------------------- the limits of a window
@needs_stepping
class Limits(Case):
    def setUp(self) -> None:
        super().setUp()
        self.batch = build("batch", BATCH_C)
        self.write("in.txt", "in\n")
        self.a, self.b, self.c, self.in_ = (self.path(n) for n in ("a.txt", "b.txt", "c.txt", "in.txt"))

    def test_with_no_limit_three_writes_and_the_read_are_one_window(self) -> None:
        window = Window()
        done = self.run_program([self.batch, "10"], decide_window=window)
        self.assertEqual(done.returncode, 0)
        self.assertEqual(window.windows, [[("file::write", self.a), ("file::write", self.b), ("file::write", self.c), ("file::read", self.in_)]])
        self.assertEqual((self.read("a.txt"), self.read("b.txt"), self.read("c.txt")), ("x" * 10, "b", "c"))

    def test_window_records_ends_a_window_early(self) -> None:
        window = Window(look=self.exists("c.txt"))
        done = self.run_program([self.batch, "10"], decide_window=window, window_records=2)
        self.assertEqual(done.returncode, 0)
        self.assertEqual(
            window.windows,
            [[("file::write", self.a), ("file::write", self.b)], [("file::write", self.c), ("file::read", self.in_)]],
        )
        self.assertEqual(window.looked, [False, False])
        self.assertEqual((self.read("a.txt"), self.read("b.txt"), self.read("c.txt")), ("x" * 10, "b", "c"))

    def test_the_first_window_is_performed_before_the_second_is_decided(self) -> None:
        window = Window(look=lambda: (os.path.exists(self.a), os.path.exists(self.b)))
        self.run_program([self.batch, "10"], decide_window=window, window_records=2)
        self.assertEqual(window.looked, [(False, False), (True, True)])

    def test_a_no_in_the_second_window_leaves_the_first_performed(self) -> None:
        window = Window(refuse=lambda a: a.action == "file::read")
        done = self.run_program([self.batch, "10"], decide_window=window, window_records=2)
        self.assertIsNotNone(done.refused)
        self.assertTrue(os.path.exists(self.a) and os.path.exists(self.b), "decided yes and performed")
        self.assertFalse(os.path.exists(self.c), "decided with the read that was refused")

    def test_window_bytes_ends_a_window_early(self) -> None:
        window = Window()
        done = self.run_program([self.batch, "100"], decide_window=window, window_bytes=50)
        self.assertEqual(done.returncode, 0)
        self.assertEqual(
            window.windows,
            [[("file::write", self.a)], [("file::write", self.b), ("file::write", self.c), ("file::read", self.in_)]],
        )
        self.assertEqual(self.read("a.txt"), "x" * 100)

    def test_a_few_bytes_do_not_end_it(self) -> None:
        window = Window()
        self.run_program([self.batch, "100"], decide_window=window, window_bytes=500)
        self.assertEqual(len(window.windows), 1)

    def test_a_limit_of_one_record_is_a_window_of_one(self) -> None:
        window = Window()
        done = self.run_program([self.batch, "1"], decide_window=window, window_records=1)
        self.assertEqual(done.returncode, 0)
        # a and b each fill a window before the next open; c is promised, and the read that ends the window joins it
        self.assertEqual([len(w) for w in window.windows], [1, 1, 2])


# --------------------------------------------------------------------------- a promise that fails
@needs_stepping
class Failure(Case):
    def setUp(self) -> None:
        super().setUp()
        self.fail = build("fail", FAIL_C)

    def test_the_program_is_killed_and_failed_names_the_file(self) -> None:
        window = Window()
        done = self.run_program([self.fail], decide_window=window)
        target = self.path("nodir/out.txt")
        self.assertIsNone(done.returncode)
        self.assertIsNone(done.refused)
        self.assertEqual(done.failed, f"{target}: No such file or directory")
        self.assertEqual(window.windows, [[("file::write", target)]], "it was decided: the failure is a fact of the file system")
        self.assertFalse(os.path.exists(self.path("nodir")))

    def test_the_failure_is_at_the_end_of_the_window_not_at_the_open(self) -> None:
        """The program wrote, closed, and went on to tell the tool all was well, before the open was tried for real."""
        window = Window()
        done = self.run_program([self.fail], decide_window=window)
        self.assertEqual(done.stdout, b"it worked\n")
        self.assertTrue(done.failed)

    def test_the_stepper_reports_the_program_as_killed(self) -> None:
        performed: list = []
        decide = tp.Yes()
        stepper = programs.Stepper(decide, fresh=lambda: None, performed=performed)  # type: ignore[arg-type]
        done = stepper.run([self.fail], env={}, cwd=self.work)
        self.assertEqual(done.returncode, -9)
        self.assertEqual(stepper.failed, f"{self.path('nodir/out.txt')}: No such file or directory")
        self.assertTrue(stepper.ran)

    def test_a_missing_folder_is_no_failure_when_it_exists(self) -> None:
        os.mkdir(self.path("nodir"))
        done = self.run_program([self.fail])
        self.assertEqual((done.returncode, done.failed), (0, ""))
        self.assertEqual(self.read("nodir/out.txt"), "x")


# --------------------------------------------------------------------------- windows off
@needs_stepping
class Off(Case):
    def setUp(self) -> None:
        super().setUp()
        self.copy = build("copy", COPY_C)
        self.write("in.txt", "body of in.txt\n")

    def test_every_call_is_decided_at_the_hold(self) -> None:
        decide = Each(look=self.exists("out.txt"))
        window = Window()
        done = self.run_program([self.copy], decide=decide, windows=False, decide_window=window)
        self.assertEqual(done.returncode, 0)
        self.assertEqual(window.windows, [], "no window")
        self.assertEqual(decide.pairs(), [("file::write", self.path("out.txt")), ("file::read", self.path("in.txt"))])
        self.assertEqual(decide.looked, [False, True], "out.txt exists by the time the read is decided: the open was performed")
        self.assertEqual(self.read("out.txt"), "header\nbody of in.txt\n")

    def test_a_no_to_the_read_leaves_the_file_the_write_made(self) -> None:
        decide = Each(refuse=lambda a: a.action == "file::read")
        done = self.run_program([self.copy], decide=decide, windows=False)
        self.assertIsNotNone(done.refused)
        self.assertTrue(os.path.exists(self.path("out.txt")), "without windows the write was done at its own hold")

    def test_a_socket_write_is_no_record_without_windows(self) -> None:
        import socket

        server = socket.socket()
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        self.addCleanup(server.close)
        port = server.getsockname()[1]
        decide = tp.Yes()
        probe = tp._build()[1]
        done = self.run_program([probe, "inet", str(port)], decide=decide, windows=False)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(decide.pairs(), [("socket::create", "inet/stream"), ("net::connect", f"127.0.0.1:{port}")])

    def test_a_socket_write_is_a_send_record_of_the_window(self) -> None:
        import socket

        server = socket.socket()
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        self.addCleanup(server.close)
        port = server.getsockname()[1]
        window = Window()
        probe = tp._build()[1]
        done = self.run_program([probe, "inet", str(port)], decide_window=window)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(
            window.windows,
            [[("socket::create", "inet/stream"), ("net::connect", f"127.0.0.1:{port}"), ("net::send", f"127.0.0.1:{port}")]],
        )
        peer, _ = server.accept()
        self.addCleanup(peer.close)
        self.assertEqual(peer.recv(8), b"hi")

    def test_the_send_is_after_its_connect_and_the_connect_after_its_create(self) -> None:
        import socket

        server = socket.socket()
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        self.addCleanup(server.close)
        window = Window()
        self.run_program([tp._build()[1], "inet", str(server.getsockname()[1])], decide_window=window)
        (S,) = window.seen
        create, connect, send = S.accesses
        self.assertEqual([str(r.access) for r in connect.when], [str(create.where)])
        self.assertEqual([str(r.access) for r in send.when], [str(connect.where)])


# --------------------------------------------------------------------------- the calls on a promised descriptor
@needs_stepping
class Descriptors(Case):
    def setUp(self) -> None:
        super().setUp()
        self.misc = build("misc", MISC_C)
        self.write("in.txt", "body\n")
        self.out = self.path("out.txt")

    def go(self, mode: str, **kw):  # noqa: ANN003, ANN201
        window = Window(**kw)
        done = self.run_program([self.misc, mode], decide_window=window)
        return done, window

    def test_two_writes_and_a_close_are_one_record_performed_at_the_exit(self) -> None:
        done, window = self.go("twice")
        self.assertEqual((done.returncode, done.failed), (0, ""))
        self.assertEqual(window.windows, [[("file::write", self.out)]])
        self.assertIn("one,two", str(window.seen[0].accesses[0].context))
        self.assertEqual(self.read("out.txt"), "one,two")

    def test_a_closed_promise_is_performed_but_its_number_is_not_taken_back(self) -> None:
        done, window = self.go("reuse")
        self.assertEqual((done.returncode, done.stdout), (0, b"body\n"))
        self.assertEqual(window.windows, [[("file::write", self.out), ("file::read", self.path("in.txt"))]])
        self.assertEqual(self.read("out.txt"), "A")

    def test_fstat_ends_the_window_and_sees_the_real_file(self) -> None:
        done, window = self.go("fstat")
        self.assertEqual((done.returncode, done.stdout), (0, b"5\n"))
        self.assertEqual(window.windows, [[("file::write", self.out)]])

    def test_lseek_ends_the_window_and_the_offset_is_the_programs(self) -> None:
        done, _ = self.go("lseek")
        self.assertEqual((done.returncode, done.stdout), (0, b"5\n"))
        self.assertEqual(self.read("out.txt"), "hello!")

    def test_append_adds_to_the_end_of_what_is_there(self) -> None:
        self.write("out.txt", "old\n")
        done, window = self.go("append", look=lambda: self.read("out.txt"))
        self.assertEqual(done.returncode, 0)
        self.assertEqual(window.looked, ["old\n"])
        self.assertEqual(self.read("out.txt"), "old\nnew\n")

    def test_a_truncating_open_of_an_existing_file_truncates_at_the_end_of_the_window(self) -> None:
        self.write("out.txt", "old content")
        done, window = self.go("trunc", look=lambda: self.read("out.txt"))
        self.assertEqual(done.returncode, 0)
        self.assertEqual(window.looked, ["old content"], "still there while the window was decided")
        self.assertEqual(self.read("out.txt"), "x")

    def test_a_fork_ends_the_window_first_and_the_child_shares_the_real_file(self) -> None:
        done, window = self.go("fork")
        self.assertEqual((done.returncode, done.failed), (0, ""))
        self.assertEqual(window.windows, [[("file::write", self.out)]])
        self.assertEqual(self.read("out.txt"), "pc")

    def test_a_call_with_no_promise_joins_the_window_as_its_last_records(self) -> None:
        done, window = self.go("rename", look=self.exists("out.txt"))
        self.assertEqual(done.returncode, 0)
        moved = self.path("moved.txt")
        self.assertEqual(window.windows, [[("file::write", self.out), ("file::delete", self.out), ("file::write", moved)]])
        self.assertEqual(window.looked, [False])
        self.assertEqual(self.read("moved.txt"), "moved")
        self.assertFalse(os.path.exists(self.out))

    def test_a_no_to_the_rename_leaves_the_file_unwritten(self) -> None:
        window = Window(refuse=lambda a: a.action == "file::delete")
        done = self.run_program([self.misc, "rename"], decide_window=window)
        self.assertIsNotNone(done.refused)
        self.assertEqual(sorted(os.listdir(self.work)), ["in.txt"])


@needs_stepping
class Datagrams(Case):
    def test_a_datagram_is_a_create_and_a_send_and_arrives_at_the_end_of_the_window(self) -> None:
        import socket

        receiver = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        receiver.bind(("127.0.0.1", 0))
        receiver.settimeout(5)
        self.addCleanup(receiver.close)
        port = receiver.getsockname()[1]
        window = Window()
        done = self.run_program([tp._build()[1], "udp", str(port)], decide_window=window)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(window.windows, [[("socket::create", "inet/dgram"), ("net::send", f"127.0.0.1:{port}")]])
        self.assertEqual(receiver.recv(16), b"dgram")

    def test_a_no_sends_nothing(self) -> None:
        import socket

        receiver = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        receiver.bind(("127.0.0.1", 0))
        receiver.settimeout(0.5)
        self.addCleanup(receiver.close)
        port = receiver.getsockname()[1]
        window = Window(refuse=lambda a: a.action == "net::send")
        done = self.run_program([tp._build()[1], "udp", str(port)], decide_window=window)
        self.assertIsNotNone(done.refused)
        with self.assertRaises(socket.timeout):
            receiver.recv(16)


# --------------------------------------------------------------------------- example 05's pump, through the engine
def pump_client(binary: str, path: str) -> str:
    done = subprocess.run([binary, path], capture_output=True, text=True)
    return done.stdout


def pump_client_checked(binary: str, path: str) -> str:
    done = subprocess.run([binary, path], capture_output=True, text=True, check=True)
    return done.stdout


def pump_client_status(binary: str, path: str) -> int:
    return subprocess.run([binary, path], capture_output=True).returncode


@needs_stepping
@unittest.skipUnless(CEDAR, "the cedar program is not installed")
class PumpClient(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._temp = tempfile.TemporaryDirectory()
        folder = os.path.realpath(cls._temp.name)
        cls.socket_path = os.path.join(folder, "pump.sock")
        cls.log_path = os.path.join(folder, "pump.jsonl")
        cls.simulator = subprocess.Popen(
            [sys.executable, os.fspath(td.SIMULATOR), "--socket", cls.socket_path, "--log", cls.log_path],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        )  # fmt: skip
        deadline = time.monotonic() + 5
        while not os.path.exists(cls.socket_path) and time.monotonic() < deadline:
            if cls.simulator.poll() is not None:
                raise unittest.SkipTest("the pump simulator did not start: " + (cls.simulator.stdout.read() or ""))
            time.sleep(0.02)
        if not os.path.exists(cls.socket_path):
            raise unittest.SkipTest("the pump simulator did not create its socket")
        cls.binary = build("pump", PUMP_C)
        cls.classes = domain.identify(td.make_pump_tool(td.EXAMPLE.PumpSocketAdapter(pathlib.Path(cls.socket_path))))

    @classmethod
    def tearDownClass(cls) -> None:
        cls.simulator.terminate()
        try:
            cls.simulator.wait(timeout=5)
        except subprocess.TimeoutExpired:  # pragma: no cover
            cls.simulator.kill()
        if cls.simulator.stdout is not None:
            cls.simulator.stdout.close()
        cls._temp.cleanup()

    def setUp(self) -> None:
        self.store = SessionStore()
        self.addCleanup(self.store.end)
        saved = os.environ.get("PATH")
        os.environ["PATH"] = os.pathsep.join(["/usr/local/bin", "/usr/bin", "/bin", os.path.dirname(CEDAR or "/usr/bin/cedar")])
        self.addCleanup(lambda: os.environ.__setitem__("PATH", saved) if saved is not None else os.environ.pop("PATH", None))
        self.before = len(self.received())
        self.asked_at: list[tuple[list[str], int]] = []  # (the question's actions, what the pump had received)

    def received(self) -> list[dict]:
        if not os.path.exists(self.log_path):
            return []
        with open(self.log_path) as handle:
            return [json.loads(line) for line in handle if line.strip()]

    def new(self) -> list[dict]:
        return self.received()[self.before :]

    def answerer(self, noes=None):  # noqa: ANN001, ANN201
        """Says yes (or no where `noes(question)`), noting what the pump had received at the moment of each question."""
        outer = self

        class Noting:
            def ask(self, question: Question) -> Answer:
                outer.asked_at.append(([a.action for a in question.accesses], len(outer.received()) - outer.before))
                return Answer(not (noes is not None and noes(question)))

        return Noting()

    def call(self, answerer, fn=pump_client, **kw):  # noqa: ANN001, ANN201
        with mock.patch.object(engine.domain, "identify", return_value=self.classes):
            return engine.call_tool(
                fn, {"binary": self.binary, "path": self.socket_path}, who=WHO, judge=Judge(executable=CEDAR or "cedar"),
                answerer=answerer, store=self.store, tool="pump_client", **kw,
            )  # fmt: skip

    def pump_questions(self, outcome: engine.Outcome) -> list[Question]:
        return [q for q in outcome.questions if any(a.cls == "pump" for a in q.accesses)]

    def test_the_question_shows_the_pump_operation_with_the_create_connect_and_send_before_anything_is_sent(self) -> None:
        outcome = self.call(self.answerer())
        self.assertEqual(outcome.end, "returned", outcome.reason)
        (question,) = self.pump_questions(outcome)
        self.assertEqual([a.action for a in question.accesses], ["pump::calibrate", "socket::create", "net::connect", "net::send"])
        self.assertEqual(str(question.accesses[0].resource), "pump-1")
        self.assertEqual(str(question.accesses[0].context), "value 2.5")
        self.assertEqual(str(question.accesses[2].resource), f"unix:{self.socket_path}")
        self.assertEqual(str(question.accesses[3].resource), f"unix:{self.socket_path}")
        self.assertIn('"operation": "calibrate"', str(question.accesses[3].context))
        index = outcome.questions.index(question)
        self.assertEqual(self.asked_at[index][1], 0, "the pump had received nothing when the question was asked")
        self.assertEqual(outcome.defects, [])

    def test_a_yes_the_pump_receives_the_command_and_the_reply_comes_back(self) -> None:
        outcome = self.call(self.answerer())
        self.assertEqual(outcome.end, "returned", outcome.reason)
        self.assertEqual([(m["operation"], m["value"]) for m in self.new()], [("calibrate", 2.5)])
        reply = json.loads(outcome.value)
        self.assertEqual((reply["ok"], reply["operation"]), (True, "calibrate"))
        self.assertEqual(outcome.defects, [])

    def test_a_no_the_pump_receives_nothing(self) -> None:
        outcome = self.call(self.answerer(lambda q: any(a.cls == "pump" for a in q.accesses)))
        self.assertEqual(outcome.end, "refused at a stop", outcome.reason)
        self.assertIn("pump::calibrate", outcome.reason)
        self.assertEqual(self.new(), [])

    def test_a_forbid_on_the_operation_asks_nothing_about_the_socket_and_the_pump_receives_nothing(self) -> None:
        forbid = 'forbid (principal, action == slangGraph::Action::"pump::calibrate", resource);\n'
        with mock.patch.object(engine.domain, "identify", return_value=self.classes):
            outcome = engine.call_tool(
                pump_client, {"binary": self.binary, "path": self.socket_path}, who=WHO,
                judge=Judge(executable=CEDAR or "cedar", mac_forbids=forbid), answerer=self.answerer(), store=self.store,
                tool="pump_client",
            )  # fmt: skip
        self.assertEqual(outcome.end, "refused at a stop", outcome.reason)
        self.assertEqual(self.pump_questions(outcome), [])
        self.assertEqual(self.new(), [])

    def test_the_second_call_asks_nothing_about_the_pump(self) -> None:
        first = self.call(self.answerer())
        self.assertEqual(first.end, "returned", first.reason)
        second = self.call(self.answerer())
        self.assertEqual(second.end, "returned", second.reason)
        self.assertEqual(self.pump_questions(second), [])
        self.assertEqual(len(self.new()), 2)

    def test_the_program_that_the_stepper_runs_is_noted_as_done_by_the_program(self) -> None:
        outcome = self.call(self.answerer())
        by_program = [(a.action) for a, _r, by in outcome.performed if by == f"program {self.binary}"]
        # the first is the program's own file, read to find the variables it may read; then the window's three records
        self.assertEqual(by_program, ["file::read", "socket::create", "net::connect", "net::send"])

    def test_the_window_is_decided_with_the_decision_planes_decide(self) -> None:
        """The records of the window go to `Decisions.decide(S, {})`: one question, not one per record."""
        outcome = self.call(self.answerer())
        socket_questions = [q for q in outcome.questions if any(a.action == "socket::create" for a in q.accesses)]
        self.assertEqual(len(socket_questions), 1)

    def test_a_call_that_cannot_reach_the_pump_fails_for_real_and_the_tool_sees_the_call_fail(self) -> None:
        gone = os.path.join(os.path.dirname(self.socket_path), "gone.sock")
        with mock.patch.object(engine.domain, "identify", return_value=self.classes):
            outcome = engine.call_tool(
                pump_client_status, {"binary": self.binary, "path": gone}, who=WHO, judge=Judge(executable=CEDAR or "cedar"),
                answerer=AlwaysYes(), store=self.store, tool="pump_client",
            )  # fmt: skip
        self.assertEqual(outcome.end, "returned", outcome.reason)
        self.assertEqual(outcome.value, -9, "the program was killed: a real call after a killed program")
        self.assertEqual(len(outcome.defects), 1)
        self.assertTrue(outcome.defects[0].startswith("a promise failed: unix:"), outcome.defects)
        self.assertIn("No such file or directory", outcome.defects[0])
        self.assertEqual(self.new(), [])


# --------------------------------------------------------------------------- a failed promise seen by a tool
def write_into_missing_folder(binary: str) -> int:
    return subprocess.run([binary], capture_output=True).returncode


def write_into_missing_folder_checked(binary: str) -> str:
    try:
        subprocess.run([binary], capture_output=True, check=True)
    except subprocess.CalledProcessError as exc:
        return f"failed with {exc.returncode}"
    return "fine"


def system_into_missing_folder(binary: str) -> int:
    return os.system(binary)


def write_into_missing_folder_output(binary: str) -> object:
    done = subprocess.run([binary], capture_output=True)
    return (done.returncode, done.stdout)


@needs_stepping
@unittest.skipUnless(CEDAR, "the cedar program is not installed")
class FailedPromiseInATool(unittest.TestCase):
    def setUp(self) -> None:
        self.store = SessionStore()
        self.addCleanup(self.store.end)
        self.root = os.path.realpath(tempfile.mkdtemp(prefix="unfurl-windows-tool-"))
        self.addCleanup(shutil.rmtree, self.root, True)
        self.binary = build("fail", FAIL_C)
        saved = {k: os.environ.get(k) for k in ("PATH",)}
        os.environ["PATH"] = os.pathsep.join(["/usr/local/bin", "/usr/bin", "/bin", os.path.dirname(CEDAR or "/usr/bin/cedar")])

        def restore() -> None:
            for key, value in saved.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value

        self.addCleanup(restore)
        self.cwd = os.getcwd()
        os.chdir(self.root)
        self.addCleanup(os.chdir, self.cwd)

    def call(self, fn) -> engine.Outcome:  # noqa: ANN001
        return engine.call_tool(
            fn, {"binary": self.binary}, who=WHO, judge=Judge(executable=CEDAR or "cedar"), answerer=AlwaysYes(),
            store=self.store, tool=fn.__name__,
        )  # fmt: skip

    def test_run_returns_a_completed_process_of_minus_nine_and_a_defect_says_why(self) -> None:
        outcome = self.call(write_into_missing_folder)
        self.assertEqual(outcome.end, "returned", outcome.reason)
        self.assertEqual(outcome.value, -9)
        self.assertEqual(
            outcome.defects, [f"a promise failed: {os.path.join(self.root, 'nodir/out.txt')}: No such file or directory"]
        )

    def test_check_true_raises_what_a_killed_program_raises(self) -> None:
        outcome = self.call(write_into_missing_folder_checked)
        self.assertEqual((outcome.end, outcome.value), ("returned", "failed with -9"), outcome.reason)
        self.assertEqual(len(outcome.defects), 1)

    def test_os_system_returns_the_status_of_a_killed_program(self) -> None:
        captured = io.StringIO()
        with contextlib.redirect_stdout(captured):
            outcome = self.call(system_into_missing_folder)
        self.assertEqual((outcome.end, outcome.value), ("returned", 9), outcome.reason)
        self.assertEqual(captured.getvalue(), "it worked\n", "what the program wrote is delivered to the tool's standard output")

    def test_the_output_the_program_wrote_before_it_was_killed_is_kept(self) -> None:
        outcome = self.call(write_into_missing_folder_output)
        self.assertEqual(outcome.value, (-9, b"it worked\n"))


# --------------------------------------------------------------------------- E2b, with windows given either way
class E2bWindowsOn(tp.E2b):
    """The tests of E2b (`reader.c`) with windows on: nothing is promised by a read-only open, so nothing changes."""

    def run_program(self, argv, decide=None, env=None, **kw):  # noqa: ANN001, ANN201
        return super().run_program(argv, decide=decide, env=env, **{"windows": True, **kw})


class E2bWindowsOff(tp.E2b):
    def run_program(self, argv, decide=None, env=None, **kw):  # noqa: ANN001, ANN201
        return super().run_program(argv, decide=decide, env=env, **{"windows": False, **kw})


class Tables(unittest.TestCase):
    def test_the_window_tables_are_consistent(self) -> None:
        from unfurl import syscalls

        self.assertEqual(syscalls.problems(), [])
        windowed = set(syscalls.allowed_numbers(standins=True, windows=True))
        plain = set(syscalls.allowed_numbers(standins=True, windows=False))
        held = {syscalls.NUMBERS[n] for n in syscalls.WINDOW_HELD}
        self.assertEqual(plain - windowed, held)
        self.assertTrue(held)

    def test_the_defaults(self) -> None:
        import inspect

        parameters = inspect.signature(programs.step).parameters
        self.assertEqual(
            (parameters["windows"].default, parameters["window_records"].default, parameters["window_bytes"].default),
            (True, 64, 1 << 20),
        )


if __name__ == "__main__":
    unittest.main()


# --------------------------------------------------------------------------- the lead's review of Phase C
IN_PLACE_C = r"""
#include <fcntl.h>
#include <unistd.h>
int main(void) {
    int fd = open("data.bin", O_WRONLY);                 /* an existing file, written in place: no O_TRUNC, no O_APPEND */
    if (fd < 0) return 1;
    if (pwrite(fd, "XY", 2, 6) != 2) return 2;           /* only bytes 6 and 7 change */
    close(fd);
    return 0;
}
"""


@needs_stepping
class InPlaceWrite(Case):
    """An existing file opened to be written in place gets no promise: replaying a buffer from offset 0 would overwrite
    bytes the program never touched. Its open is decided at the hold and performed for real, as before windows."""

    def setUp(self) -> None:
        super().setUp()
        self.program = build("in_place", IN_PLACE_C)
        self.write("data.bin", "0123456789")

    def test_only_the_written_bytes_change(self) -> None:
        window, each = Window(), Each()
        done = self.run_program([self.program], decide=each, decide_window=window)
        self.assertEqual((done.returncode, done.refused, done.failed), (0, None, ""))
        self.assertEqual(self.read("data.bin"), "012345XY89")
        self.assertEqual(window.windows, [], "no promise was made, so no window was decided")

    def test_a_no_leaves_the_file_as_it_was(self) -> None:
        done = self.run_program([self.program], decide=Each(refuse=lambda a: a.action == "file::write"),
                                decide_window=Window())
        self.assertIsNotNone(done.refused)
        self.assertEqual(self.read("data.bin"), "0123456789")
