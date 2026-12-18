"""The program stepper (`programs.py`, `syscalls.py`): compiled programs held one system call at a time.

Linux x86_64 with a C compiler only. Every program is compiled into, and runs in, a temporary folder.
"""

from __future__ import annotations

import atexit
import os
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import textwrap
import unittest

_CARGO = os.path.expanduser("~/.cargo/bin")
if shutil.which("cedar") is None and os.path.exists(os.path.join(_CARGO, "cedar")):
    os.environ["PATH"] = _CARGO + os.pathsep + os.environ.get("PATH", "")

from unfurl import programs, syscalls  # noqa: E402
from unfurl.answer import AlwaysYes  # noqa: E402
from unfurl.decide import Decisions  # noqa: E402
from unfurl.judge import Judge  # noqa: E402
from unfurl.records import Access, Caller, Refused  # noqa: E402
from unfurl.session import SessionStore  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
READER_C = os.path.join(HERE, "..", "experiments", "loop_dryrun", "reader.c")
CC = shutil.which("cc") or shutil.which("gcc")
SUPPORTED = sys.platform.startswith("linux") and os.uname().machine == "x86_64" and programs.available()


class Yes:
    """A `decide` that says yes to everything, or no to what `refuse` picks, and keeps what it saw."""

    def __init__(self, refuse=None) -> None:
        self.seen: list[Access] = []
        self.refuse = refuse

    def __call__(self, access: Access) -> None:
        self.seen.append(access)
        if self.refuse is not None and self.refuse(access):
            raise Refused(f"no: {access}")

    def pairs(self) -> list[tuple[str, str]]:
        return [(a.action, str(a.resource.value)) for a in self.seen]


_BUILT: list[str] = []


def _build() -> tuple[str, str]:
    """Compile `reader.c` and the probe once, into one temporary folder that goes away at exit."""
    if not _BUILT:
        folder = tempfile.mkdtemp(prefix="unfurl-programs-bin-")
        atexit.register(shutil.rmtree, folder, True)
        source = os.path.join(folder, "probe.c")
        with open(source, "w") as handle:
            handle.write(PROBE_C)
        for src, name in ((READER_C, "reader"), (source, "probe")):
            out = os.path.join(folder, name)
            done = subprocess.run([CC, "-O1", "-o", out, src], capture_output=True, text=True)
            if done.returncode:
                raise RuntimeError(done.stderr)
            _BUILT.append(out)
    return _BUILT[0], _BUILT[1]


PROBE_C = textwrap.dedent(
    r"""
    #define _GNU_SOURCE
    #include <arpa/inet.h>
    #include <errno.h>
    #include <fcntl.h>
    #include <signal.h>
    #include <stdio.h>
    #include <stdlib.h>
    #include <string.h>
    #include <sys/mman.h>
    #include <sys/resource.h>
    #include <sys/socket.h>
    #include <sys/stat.h>
    #include <sys/syscall.h>
    #include <sys/un.h>
    #include <sys/wait.h>
    #include <unistd.h>

    struct how { unsigned long long flags, mode, resolve; };

    static void touch(const char *path, const char *text) {
        FILE *f = fopen(path, "w");
        if (!f) { perror(path); exit(9); }
        fputs(text, f);
        fclose(f);
    }

    int main(int argc, char **argv) {
        const char *mode = argc > 1 ? argv[1] : "";
        if (!strcmp(mode, "ops")) {          /* write, delete, rename, connect, then a last write */
            touch("out.txt", "out\n");
            if (unlink("victim.txt")) return 3;
            if (rename("old.txt", "new.txt")) return 4;
            int s = socket(AF_UNIX, SOCK_STREAM, 0);
            struct sockaddr_un a = {.sun_family = AF_UNIX};
            strncpy(a.sun_path, argv[2], sizeof a.sun_path - 1);
            if (connect(s, (struct sockaddr *)&a, sizeof a)) { perror("connect"); return 5; }
            touch("after.txt", "after\n");
            return 0;
        }
        if (!strcmp(mode, "unknown")) {      /* a call in no table; kill of itself and of another process */
            int p = getpriority(PRIO_PROCESS, 0);
            if (kill(getpid(), 0)) return 3;
            int k = kill(getppid(), 0);
            printf("priority %d kill %d\n", p, k);
            return 0;
        }
        if (!strcmp(mode, "fork")) {         /* the filter follows the child; wait works */
            pid_t c = fork();
            if (c == 0) { touch("child.txt", "child\n"); _exit(7); }
            int st = 0;
            waitpid(c, &st, 0);
            printf("child exited %d\n", WEXITSTATUS(st));
            return WEXITSTATUS(st) == 7 ? 0 : 1;
        }
        if (!strcmp(mode, "umask")) {
            umask(077);
            int fd = open("m.txt", O_CREAT | O_WRONLY, 0666);
            if (fd < 0) return 3;
            return write(fd, "m\n", 2) == 2 ? 0 : 4;
        }
        if (!strcmp(mode, "chdir")) {
            if (chdir("sub")) return 3;
            touch("x.txt", "x\n");
            return 0;
        }
        if (!strcmp(mode, "exec")) {
            execl("/bin/true", "true", (char *)0);
            return 3;
        }
        if (!strcmp(mode, "unlink")) {
            return unlink("link") ? 3 : 0;
        }
        if (!strcmp(mode, "openat2")) {
            struct how h = {.flags = O_WRONLY | O_CREAT, .mode = 0600, .resolve = 0};
            long fd = syscall(SYS_openat2, AT_FDCWD, "o2.txt", &h, sizeof h);
            if (fd < 0) return 3;
            return write((int)fd, "o2\n", 3) == 3 ? 0 : 4;
        }
        if (!strcmp(mode, "inet")) {
            int s = socket(AF_INET, SOCK_STREAM, 0);
            struct sockaddr_in a;
            memset(&a, 0, sizeof a);
            a.sin_family = AF_INET; a.sin_port = htons(atoi(argv[2])); inet_pton(AF_INET, "127.0.0.1", &a.sin_addr);
            if (connect(s, (struct sockaddr *)&a, sizeof a)) { perror("connect"); return 3; }
            return write(s, "hi", 2) == 2 ? 0 : 4;
        }
        if (!strcmp(mode, "udp")) {
            int s = socket(AF_INET, SOCK_DGRAM, 0);
            struct sockaddr_in a;
            memset(&a, 0, sizeof a);
            a.sin_family = AF_INET; a.sin_port = htons(atoi(argv[2])); inet_pton(AF_INET, "127.0.0.1", &a.sin_addr);
            return sendto(s, "dgram", 5, 0, (struct sockaddr *)&a, sizeof a) == 5 ? 0 : 3;
        }
        if (!strcmp(mode, "sleep")) { sleep(30); return 0; }
        if (!strcmp(mode, "mmap")) {         /* the first use of the file is a mapping */
            int fd = open("abc.txt", O_RDONLY);
            char *p = mmap(0, 4, PROT_READ, MAP_PRIVATE, fd, 0);
            if (p == MAP_FAILED) return 3;
            fwrite(p, 1, 4, stdout);
            return 0;
        }
        if (!strcmp(mode, "dup")) {          /* a copy of a stand-in is found by what it is, not by its number */
            int fd = open("abc.txt", O_RDONLY);
            int copy = dup(fd);
            close(fd);
            char b[8] = {0};
            if (read(copy, b, 4) != 4) return 3;
            printf("%s\n", b);
            return 0;
        }
        if (!strcmp(mode, "stat")) {
            struct stat st;
            if (stat("abc.txt", &st)) return 3;
            printf("size %ld\n", (long)st.st_size);
            return 0;
        }
        if (!strcmp(mode, "echo")) {         /* stdin to stdout, and a line to standard error */
            char b[64];
            ssize_t n = read(0, b, sizeof b);
            if (n > 0 && write(1, b, n) < 0) return 3;
            fputs("to stderr\n", stderr);
            return 0;
        }
        return 2;
    }
    """
)


@unittest.skipUnless(SUPPORTED and CC, "stepping needs Linux x86_64, seccomp user notification and a C compiler")
class SteppedCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.reader, cls.probe = _build()

    def setUp(self) -> None:
        self.work = os.path.realpath(tempfile.mkdtemp(prefix="unfurl-programs-work-"))
        self.addCleanup(shutil.rmtree, self.work, True)

    def path(self, name: str) -> str:
        return os.path.join(self.work, name)

    def write(self, name: str, text: str = "") -> str:
        with open(self.path(name), "w") as handle:
            handle.write(text)
        return self.path(name)

    def read(self, name: str) -> str:
        with open(self.path(name)) as handle:
            return handle.read()

    def run_program(self, argv, decide=None, env=None, **kw) -> programs.Stepped:
        decide = decide if decide is not None else Yes()
        return programs.step(argv, decide=decide, env={} if env is None else env, cwd=self.work, timeout=30, **kw)

    def probe_run(self, mode: str, *rest: str, decide=None, **kw) -> programs.Stepped:
        return self.run_program([self.probe, mode, *rest], decide=decide, **kw)


class Tables(unittest.TestCase):
    def test_the_tables_are_consistent(self) -> None:
        self.assertEqual(syscalls.problems(), [])

    def test_every_call_is_in_one_group_or_is_unknown(self) -> None:
        for name in ("openat", "connect", "execve", "unlinkat", "statx", "socket", "kill", "openat2", "chdir"):
            self.assertIn(name, syscalls.WATCH)
        for name in ("write", "close", "futex", "brk", "exit_group", "clone", "wait4", "getpid", "clock_gettime"):
            self.assertIn(name, syscalls.INTERNAL)
        for name in ("getpriority", "io_uring_setup", "process_vm_writev", "setuid", "seccomp", "unshare"):
            self.assertNotIn(name, syscalls.INTERNAL)
            self.assertNotIn(name, syscalls.WATCH)

    def test_the_stand_in_calls_pass_only_when_stand_ins_are_off(self) -> None:
        on = set(syscalls.allowed_numbers(standins=True))
        off = set(syscalls.allowed_numbers(standins=False))
        for name in syscalls.FD_USE:
            if name != "mmap":
                self.assertNotIn(syscalls.NUMBERS[name], on)
                self.assertIn(syscalls.NUMBERS[name], off)

    @unittest.skipUnless(SUPPORTED, "Linux x86_64 only")
    def test_the_filter_fits_in_a_program(self) -> None:
        for standins in (True, False):
            self.assertLess(len(programs._filter_program(standins)), 4096)

    def test_names(self) -> None:
        self.assertEqual(syscalls.name_of(257), "openat")
        self.assertEqual(syscalls.name_of(9999), "syscall_9999")
        self.assertTrue(syscalls.name_of(0x40000000 | 1).startswith("x32_"))


class Environment(unittest.TestCase):
    @unittest.skipUnless(CC, "no C compiler")
    def test_environment_names_finds_debug(self) -> None:
        folder = tempfile.mkdtemp(prefix="unfurl-programs-env-")
        self.addCleanup(shutil.rmtree, folder, True)
        out = os.path.join(folder, "reader")
        subprocess.run([CC, "-O1", "-o", out, READER_C], check=True, capture_output=True)
        names = programs.environment_names(out)
        self.assertIn("DEBUG", names)
        self.assertEqual(names, sorted(set(names)))


class E2b(SteppedCase):
    """The user's example (loop.md §10): open abc.txt; read env DEBUG; if it is false, exit."""

    def setUp(self) -> None:
        super().setUp()
        self.abc = self.write("abc.txt", "line one of abc.txt\n")

    def test_debug_false_never_asks_for_the_file(self) -> None:
        decide = Yes()
        done = self.run_program([self.reader], decide=decide, env={"DEBUG": "false"})
        self.assertEqual(done.returncode, 0)
        self.assertEqual(decide.seen, [])
        self.assertEqual(done.stdout, b"")
        self.assertTrue(any(p.endswith("libc.so.6") for p in done.base), done.base)

    def test_debug_true_asks_once_at_the_first_read(self) -> None:
        decide = Yes()
        done = self.run_program([self.reader], decide=decide, env={"DEBUG": "true"})
        self.assertEqual(done.returncode, 0)
        self.assertEqual(decide.pairs(), [("file::read", self.abc)])
        self.assertEqual(done.stdout, b"reader printed: line one of abc.txt\n")
        self.assertEqual(done.records, decide.seen)
        self.assertRegex(str(done.records[0].where), r"^reader:\d+$")

    def test_the_program_gets_exactly_the_environment_it_is_given(self) -> None:
        # with no variable the program sees none: DEBUG unset behaves as false
        decide = Yes()
        done = self.run_program([self.reader], decide=decide, env={})
        self.assertEqual((done.returncode, decide.seen), (0, []))

    def test_without_stand_ins_the_open_is_decided_at_the_open(self) -> None:
        decide = Yes()
        done = self.run_program([self.reader], decide=decide, env={"DEBUG": "false"}, standins=False)
        self.assertEqual(done.returncode, 0)
        self.assertEqual(decide.pairs(), [("file::read", self.abc)])
        self.assertIn("openat", str(decide.seen[0].context))

    def test_a_no_at_the_first_read_ends_the_program(self) -> None:
        decide = Yes(refuse=lambda a: a.action == "file::read")
        done = self.run_program([self.reader], decide=decide, env={"DEBUG": "true"})
        self.assertIsNone(done.returncode)
        self.assertIsNotNone(done.refused)
        self.assertEqual(done.stdout, b"")

    def test_the_second_run_in_the_session_asks_nothing(self) -> None:
        cedar = shutil.which("cedar")
        if cedar is None:
            self.skipTest("the cedar program is not installed")
        store = SessionStore()
        self.addCleanup(store.end)
        who = Caller("alice", session="s-programs")
        counts = []
        for _ in range(2):
            decisions = Decisions(Judge(executable=cedar), AlwaysYes(), store, who, "reader")
            done = self.run_program([self.reader], decide=decisions.require, env={"DEBUG": "true"})
            self.assertEqual(done.returncode, 0)
            self.assertEqual(done.stdout, b"reader printed: line one of abc.txt\n")
            counts.append(len(decisions.questions))
        self.assertEqual(counts, [1, 0])


class Actions(SteppedCase):
    def setUp(self) -> None:
        super().setUp()
        self.write("victim.txt", "victim\n")
        self.write("old.txt", "old\n")
        self.sock_path = self.path("srv.sock")
        self.server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.server.bind(self.sock_path)
        self.server.listen(4)
        self.addCleanup(self.server.close)

    def test_one_record_each_in_order(self) -> None:
        decide = Yes()
        done = self.probe_run("ops", self.sock_path, decide=decide)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(
            decide.pairs(),
            [
                ("file::write", self.path("out.txt")),
                ("file::delete", self.path("victim.txt")),
                ("file::delete", self.path("old.txt")),
                ("file::write", self.path("new.txt")),
                ("socket::create", "unix/stream"),
                ("net::connect", "unix:" + self.sock_path),
                ("file::write", self.path("after.txt")),
            ],
        )
        self.assertFalse(os.path.exists(self.path("victim.txt")))
        self.assertTrue(os.path.exists(self.path("new.txt")))
        self.assertEqual(self.read("after.txt"), "after\n")
        # the two records of one rename are parts of one call
        old, new = done.records[2].where, done.records[3].where
        self.assertEqual((old.site, old.part, new.part), (new.site, 0, 1))
        self.assertRegex(str(done.records[0].where), r"^probe:\d+$")

    def test_a_no_to_the_delete_kills_the_program_and_nothing_after_it_happens(self) -> None:
        decide = Yes(refuse=lambda a: a.action == "file::delete")
        done = self.probe_run("ops", self.sock_path, decide=decide)
        self.assertIsNone(done.returncode)
        self.assertIsNotNone(done.refused)
        self.assertEqual(done.records[-1].action, "file::delete")
        self.assertEqual(len(done.records), 2)  # the write before it, and the delete
        self.assertTrue(os.path.exists(self.path("victim.txt")))
        self.assertTrue(os.path.exists(self.path("out.txt")))  # what came before stays (decision 12)
        self.assertTrue(os.path.exists(self.path("old.txt")))
        self.assertFalse(os.path.exists(self.path("new.txt")))
        self.assertFalse(os.path.exists(self.path("after.txt")))

    def test_a_no_to_an_open_for_writing_creates_nothing(self) -> None:
        decide = Yes(refuse=lambda a: a.action == "file::write")
        done = self.probe_run("ops", self.sock_path, decide=decide)
        self.assertIsNone(done.returncode)
        self.assertFalse(os.path.exists(self.path("out.txt")))

    def test_the_file_is_created_with_the_programs_umask(self) -> None:
        done = self.probe_run("umask")
        self.assertEqual(done.returncode, 0)
        self.assertEqual(stat.S_IMODE(os.stat(self.path("m.txt")).st_mode), 0o600)

    def test_a_relative_path_is_named_in_full_and_chdir_is_followed(self) -> None:
        os.mkdir(self.path("sub"))
        decide = Yes()
        done = self.probe_run("chdir", decide=decide)
        self.assertEqual(done.returncode, 0)
        self.assertEqual(decide.pairs(), [("file::stat", self.path("sub")), ("file::write", self.path("sub/x.txt"))])
        self.assertTrue(os.path.exists(self.path("sub/x.txt")))

    def test_unlink_names_the_link_and_not_its_target(self) -> None:
        os.symlink(self.path("victim.txt"), self.path("link"))
        decide = Yes()
        done = self.probe_run("unlink", decide=decide)
        self.assertEqual(done.returncode, 0)
        self.assertEqual(decide.pairs(), [("file::delete", self.path("link"))])
        self.assertTrue(os.path.exists(self.path("victim.txt")))

    def test_openat2_is_decoded(self) -> None:
        decide = Yes()
        done = self.probe_run("openat2", decide=decide)
        self.assertEqual(done.returncode, 0)
        self.assertEqual(decide.pairs(), [("file::write", self.path("o2.txt"))])
        self.assertEqual(self.read("o2.txt"), "o2\n")
        self.assertEqual(stat.S_IMODE(os.stat(self.path("o2.txt")).st_mode), 0o600)

    def test_exec_inside_the_program_is_a_record(self) -> None:
        decide = Yes()
        done = self.probe_run("exec", decide=decide)
        self.assertEqual(done.returncode, 0)
        self.assertEqual(decide.pairs(), [("proc::exec", os.path.realpath("/bin/true"))])
        self.assertEqual(done.refused, None)

    def test_the_program_s_own_exec_is_not_decided(self) -> None:
        decide = Yes()
        done = self.probe_run("stat", decide=decide)
        self.assertNotIn("proc::exec", [a.action for a in done.records])


class Network(SteppedCase):
    def test_connect_to_an_inet_address(self) -> None:
        server = socket.socket()
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        self.addCleanup(server.close)
        port = server.getsockname()[1]
        decide = Yes()
        done = self.probe_run("inet", str(port), decide=decide)
        self.assertEqual(done.returncode, 0, done.stderr)
        # windows (decision 36): the bytes the program wrote to the connected socket are kept and are a record of the window,
        # `net::send`, decided with the create and the connect before anything is sent. (With `windows=False` the write is
        # not a held call and has no record: test_windows.Off.)
        self.assertEqual(
            decide.pairs(),
            [("socket::create", "inet/stream"), ("net::connect", f"127.0.0.1:{port}"), ("net::send", f"127.0.0.1:{port}")],
        )
        peer, _ = server.accept()
        self.addCleanup(peer.close)
        self.assertEqual(peer.recv(8), b"hi")

    def test_a_datagram_names_its_address_at_the_send(self) -> None:
        receiver = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        receiver.bind(("127.0.0.1", 0))
        receiver.settimeout(5)
        self.addCleanup(receiver.close)
        port = receiver.getsockname()[1]
        decide = Yes()
        done = self.probe_run("udp", str(port), decide=decide)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(decide.pairs(), [("socket::create", "inet/dgram"), ("net::send", f"127.0.0.1:{port}")])
        self.assertEqual(receiver.recv(16), b"dgram")


class Unknown(SteppedCase):
    def test_a_call_in_no_table_becomes_unknown_call(self) -> None:
        decide = Yes()
        done = self.probe_run("unknown", decide=decide)
        self.assertEqual(done.returncode, 0, done.stderr)
        # `getpriority` is in no table; `kill` of itself continues; `kill` of the parent is held
        self.assertEqual(decide.pairs(), [("unknown::call", "getpriority"), ("unknown::call", "kill")])
        self.assertIn("process", str(decide.seen[1].context))
        self.assertTrue(done.stdout.startswith(b"priority "))

    def test_a_no_to_an_unknown_call_ends_the_program(self) -> None:
        decide = Yes(refuse=lambda a: a.action == "unknown::call")
        done = self.probe_run("unknown", decide=decide)
        self.assertIsNone(done.returncode)
        self.assertEqual(done.refused.reason, "no: " + str(decide.seen[0]))


class Processes(SteppedCase):
    def test_the_filter_follows_a_child_and_wait_works(self) -> None:
        decide = Yes()
        done = self.probe_run("fork", decide=decide)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stdout, b"child exited 7\n")
        self.assertEqual(decide.pairs(), [("file::write", self.path("child.txt"))])
        self.assertTrue(os.path.exists(self.path("child.txt")))

    def test_a_no_in_the_child_ends_the_whole_program(self) -> None:
        decide = Yes(refuse=lambda a: a.action == "file::write")
        done = self.probe_run("fork", decide=decide)
        self.assertIsNone(done.returncode)
        self.assertFalse(os.path.exists(self.path("child.txt")))
        self.assertEqual(done.stdout, b"")

    def test_a_program_that_runs_too_long_is_stopped(self) -> None:
        done = programs.step([self.probe, "sleep"], decide=Yes(), env={}, cwd=self.work, timeout=0.5)
        self.assertTrue(done.timed_out)
        self.assertIsNone(done.returncode)

    def test_standard_input_and_output_are_carried(self) -> None:
        done = self.probe_run("echo", stdin=b"from stdin\n")
        self.assertEqual((done.returncode, done.stdout, done.stderr), (0, b"from stdin\n", b"to stderr\n"))

    def test_a_missing_program_is_an_error_before_anything_starts(self) -> None:
        with self.assertRaises(FileNotFoundError):
            self.run_program([self.path("no-such-program")])


class StandIns(SteppedCase):
    def setUp(self) -> None:
        super().setUp()
        self.abc = self.write("abc.txt", "abcd line\n")

    def test_a_mapping_is_the_first_use(self) -> None:
        decide = Yes()
        done = self.probe_run("mmap", decide=decide)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stdout, b"abcd")
        self.assertEqual(decide.pairs(), [("file::read", self.abc)])
        self.assertIn("mmap", str(decide.seen[0].context))

    def test_a_copy_of_a_stand_in_is_found(self) -> None:
        decide = Yes()
        done = self.probe_run("dup", decide=decide)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stdout, b"abcd\n")
        self.assertEqual(decide.pairs(), [("file::read", self.abc)])

    def test_stat_is_a_record_of_its_own(self) -> None:
        decide = Yes()
        done = self.probe_run("stat", decide=decide)
        self.assertEqual(done.stdout, b"size 10\n")
        self.assertEqual(decide.pairs(), [("file::stat", self.abc)])

    def test_with_the_base_policy_emptied_the_loader_s_reads_are_records(self) -> None:
        decide = Yes()
        done = self.probe_run("stat", decide=decide, base_reads=())
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.base, [])
        objects = [str(a.resource.value) for a in done.records]
        self.assertIn("/etc/ld.so.cache", objects)
        self.assertTrue(any(o.endswith("libc.so.6") for o in objects), objects)


class Utilities(SteppedCase):
    """`ls` and `cat` as the loop would step them: the loader's reads are not records; the folder or the file is."""

    def test_ls_records_the_folder_and_not_the_loader(self) -> None:
        self.write("a.txt", "a\n")
        decide = Yes()
        done = self.run_program(["/bin/ls", self.work], decide=decide)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stdout, b"a.txt\n")
        self.assertEqual(decide.pairs(), [("file::stat", self.work), ("file::list", self.work)])
        self.assertGreaterEqual(len(done.base), 3)
        self.assertTrue(any(p.endswith("libc.so.6") for p in done.base), done.base)
        self.assertTrue(all(p not in [str(a.resource.value) for a in done.records] for p in done.base))

    def test_cat_records_the_file_at_its_first_use(self) -> None:
        file = self.write("f.txt", "hello\n")
        decide = Yes()
        done = self.run_program(["/bin/cat", "f.txt"], decide=decide)
        self.assertEqual((done.returncode, done.stdout), (0, b"hello\n"))
        self.assertEqual(decide.pairs(), [("file::read", file)])

    def test_cat_of_a_file_that_is_not_there_is_asked_at_the_open(self) -> None:
        decide = Yes()
        done = self.run_program(["/bin/cat", "missing.txt"], decide=decide)
        self.assertEqual(done.returncode, 1)
        self.assertIn(b"No such file", done.stderr)
        self.assertEqual(decide.pairs(), [("file::read", self.path("missing.txt"))])

    def test_cat_of_a_file_it_may_not_read_gets_nothing(self) -> None:
        self.write("secret.txt", "secret\n")
        decide = Yes(refuse=lambda a: a.action == "file::read")
        done = self.run_program(["/bin/cat", "secret.txt"], decide=decide)
        self.assertIsNone(done.returncode)
        self.assertEqual(done.stdout, b"")

    def test_cat_of_its_own_process_files_is_named_self(self) -> None:
        decide = Yes()
        done = self.run_program(["/bin/cat", "/proc/self/comm"], decide=decide)
        self.assertEqual(done.returncode, 0)
        self.assertEqual(done.stdout, b"cat\n")
        self.assertEqual(decide.pairs(), [("file::read", "/proc/self/comm")])

    def test_cat_without_stand_ins_asks_at_the_open(self) -> None:
        file = self.write("f.txt", "hello\n")
        decide = Yes()
        done = self.run_program(["/bin/cat", "f.txt"], decide=decide, standins=False)
        self.assertEqual((done.returncode, done.stdout), (0, b"hello\n"))
        self.assertEqual(decide.pairs(), [("file::read", file)])
        self.assertIn("openat", str(decide.seen[0].context))

    def test_a_program_is_found_on_the_programs_own_path(self) -> None:
        self.write("f.txt", "x\n")
        done = self.run_program(["cat", "f.txt"], env={"PATH": "/usr/bin:/bin"})
        self.assertEqual(done.stdout, b"x\n")


if __name__ == "__main__":
    unittest.main()
