"""Programs run by a Python tool (docs/loop.md §10): stepped, with the script a shell is given read, analysed and pinned.

Three groups:

- `Emulation`: what `subprocess.run`, `call`, `check_call`, `check_output` and `os.system` return and raise when the
  stepper runs the program, and which arguments it refuses to emulate (`NotStepped`). A stand-in stepper stands for the
  real one, so these run everywhere.
- `Analysis`: the records of a call that runs a shell script, from `specialize.analyse` alone.
- the rest: tools run through `engine.call_tool` with the real judge (Cedar), `AlwaysYes` or a scripted answerer, and a
  `SessionStore`, in a temporary folder: E7 (a script named by a variable), E5's `push` script, a compiled program, and
  the forms of the call. They need Linux on x86_64 with seccomp user notification, `cedar` and a C compiler, and are
  skipped without.
"""

from __future__ import annotations

import atexit
import contextlib
import io
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

_CARGO = os.path.expanduser("~/.cargo/bin")
if shutil.which("cedar") is None and os.path.exists(os.path.join(_CARGO, "cedar")):
    os.environ["PATH"] = _CARGO + os.pathsep + os.environ.get("PATH", "")

from unfurl import catalog, engine, programs, records, specialize  # noqa: E402
from unfurl.answer import AlwaysYes, Scripted  # noqa: E402
from unfurl.examples import loop_tools_live as live  # noqa: E402
from unfurl.judge import Judge  # noqa: E402
from unfurl.records import Answer, Caller, LiveCall, Question, Refused, Result  # noqa: E402
from unfurl.session import SessionStore  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
READER_C = os.path.join(HERE, "..", "experiments", "loop_dryrun", "reader.c")
CEDAR = shutil.which("cedar")
CC = shutil.which("cc") or shutil.which("gcc")
WHO = Caller("alice", session="s-programs-in-tools")
REAL = programs.available() and CEDAR is not None and CC is not None
needs_stepping = unittest.skipUnless(REAL, "needs stepping (Linux x86_64, seccomp), cedar and a C compiler")


# --------------------------------------------------------------------------- tools, run by the engine
def run_reader(program: str, folder: str, debug: str) -> bytes:
    done = subprocess.run([program], capture_output=True, env={"DEBUG": debug}, cwd=folder)
    return done.stdout


def read_environment(who: str) -> str:
    done = subprocess.run(
        ["/bin/sh", "-c", "echo $FIRST-$SECOND"], env={"FIRST": "a", "SECOND": who, "THIRD": "c"}, capture_output=True, text=True
    )
    return done.stdout


def popen_hook() -> int:
    script = os.environ["HOOK_SCRIPT"]
    process = subprocess.Popen(["/bin/sh", script])
    return process.wait()


def echo_checked() -> bytes:
    return subprocess.check_output(["/bin/echo", "hi"])


def echo_text() -> str:
    return subprocess.check_output(["/bin/echo", "hi"], text=True)


def cat_input() -> bytes:
    return subprocess.run(["/bin/cat"], input=b"abc", capture_output=True).stdout


def both_streams() -> tuple:
    done = subprocess.run(["/bin/sh", "-c", "echo out; echo err >&2; exit 2"], capture_output=True, text=True)
    return (done.returncode, done.stdout, done.stderr)


def merged() -> bytes:
    return subprocess.check_output(["/bin/sh", "-c", "echo one; echo two >&2"], stderr=subprocess.STDOUT)


def exit_status() -> int:
    return subprocess.call(["/bin/sh", "-c", "exit 5"])


def checked_failure() -> None:
    subprocess.check_call(["/bin/sh", "-c", "exit 4"])


def system_write(path: str) -> int:
    return os.system(f"echo hi > {path}; exit 3")


def shout() -> None:
    subprocess.run(["/bin/echo", "hi"])


def into_a_file(path: str) -> str:
    with open(path, "w") as out:
        subprocess.run(["/bin/echo", "x"], stdout=out)
    return "ok"


def session_leader() -> int:
    return subprocess.call(["/bin/true"], start_new_session=True)


def sleeper() -> str:
    try:
        subprocess.run(["/bin/sleep", "5"], timeout=0.5)
    except subprocess.TimeoutExpired as exc:
        return f"timed out after {exc.timeout}"
    return "finished"


def missing_program() -> str:
    try:
        subprocess.run(["/no/such/program"])
    except FileNotFoundError as exc:
        return f"missing: {exc.filename}"
    return "found"


# --------------------------------------------------------------------------- a world and a call
class World(unittest.TestCase):
    """A temporary folder as `live.ROOT`, a session, the environment and `PATH` as they were."""

    def setUp(self) -> None:
        self.root = os.path.realpath(tempfile.mkdtemp(prefix="unfurl-pit-"))
        self.addCleanup(shutil.rmtree, self.root, True)
        self.store = SessionStore()
        self.addCleanup(self.store.end)
        saved_root, saved_env = live.ROOT, {k: os.environ.get(k) for k in ("PATH", "HOOK_SCRIPT")}
        live.ROOT = self.root

        def restore() -> None:
            live.ROOT = saved_root
            for key, value in saved_env.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value

        self.addCleanup(restore)
        # `sh` looks for a command in the folders of `PATH` in order, and a lookup outside the system folders is asked
        # about (a `.` entry is the folder of the test run): the system folders first, then the folder of `cedar`.
        os.environ["PATH"] = os.pathsep.join(["/usr/local/bin", "/usr/bin", "/bin", os.path.dirname(CEDAR or "/usr/bin/cedar")])

    def p(self, *parts: str) -> str:
        return os.path.join(self.root, *parts)

    def write(self, relative: str, text: str, executable: bool = False) -> str:
        path = self.p(relative)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        Path(path).write_text(text)
        if executable:
            os.chmod(path, 0o755)
        return path

    def call(self, fn: object, args: dict | None = None, answerer: object = None) -> engine.Outcome:
        return engine.call_tool(
            fn,
            args or {},
            who=WHO,
            judge=Judge(executable=CEDAR or "cedar"),
            answerer=answerer if answerer is not None else AlwaysYes(),
            store=self.store,
        )

    @staticmethod
    def asked(outcome: engine.Outcome) -> list[tuple[str, str]]:
        return [(a.action, str(a.resource.value)) for a in outcome.asked]


class Hook:
    """An answerer that says yes and runs `hook(n, question)` as question `n` (from 1) is asked."""

    def __init__(self, hook) -> None:  # noqa: ANN001
        self.hook = hook
        self.n = 0

    def ask(self, question: Question) -> Answer:
        self.n += 1
        self.hook(self.n, question)
        return Answer(True)


# --------------------------------------------------------------------------- E7
@needs_stepping
class E7ThroughTheEngine(World):
    def setUp(self) -> None:
        super().setUp()
        self.inp = self.write("srv/in/daily.csv", "a,b\n")
        os.makedirs(self.p("srv/out"))
        os.makedirs(self.p("var/log"))
        self.out = self.p("srv/out/daily.csv")
        self.log = self.p("var/log/hooks.log")
        self.script = self.write("srv/hooks/nightly.sh", f"cp {self.inp} {self.out}\necho 'hook done' >> {self.log}\n")
        os.environ["HOOK_SCRIPT"] = self.script
        self.sh = os.path.realpath("/bin/sh")
        self.cp = os.path.realpath(shutil.which("cp") or "cp")

    def questions(self) -> list[tuple[str, str]]:
        """The seven accesses in the order they are asked: the shell's exec and the script's writes are one question
        (decision 38), and the read of the copied input is a question of its own, after it."""
        return [
            ("env::read", "HOOK_SCRIPT"),
            ("file::read", self.script),
            ("proc::exec", self.sh),
            ("proc::exec", self.cp),
            ("file::write", self.out),
            ("file::write", self.log),
            ("file::read", self.inp),
        ]

    #: The accesses of each of the four questions, as counts: 1 + 1 + 4 + 1.
    GROUPS = (1, 1, 4, 1)

    def test_the_script_is_read_analysed_and_run_and_the_next_call_asks_nothing(self) -> None:
        first = self.call(live.run_hook)
        self.assertEqual((first.end, first.value), ("returned", "ok"), first.reason)
        self.assertEqual(self.asked(first), self.questions())
        self.assertEqual([len(q.accesses) for q in first.questions], list(self.GROUPS))
        self.assertEqual(first.defects, [])
        self.assertEqual(Path(self.out).read_text(), "a,b\n")
        self.assertEqual(Path(self.log).read_text(), "hook done\n")
        by = {a.action + " " + str(a.resource.value): b for a, _r, b in first.performed}
        self.assertEqual(by[f"file::write {self.out}"], "program /bin/sh", "named as the tool gave it")
        self.assertEqual(by[f"proc::exec {self.sh}"], "tool")
        self.assertEqual(by[f"file::read {self.script}"], "engine")

        second = self.call(live.run_hook)
        self.assertEqual((second.end, second.value), ("returned", "ok"), second.reason)
        self.assertEqual(second.questions, [])
        self.assertEqual(Path(self.log).read_text(), "hook done\n" * 2)

    def test_the_program_runs_the_copy_that_was_read(self) -> None:
        """The script is changed on disk after the questions, to one that deletes the input: what runs is the copy
        the person was asked about."""

        def change(n: int, question: Question) -> None:
            if n == 4:  # the last question
                self.assertFalse(os.path.exists(self.out), "nothing has run yet")
                Path(self.script).write_text(f"rm {self.inp}\n")

        outcome = self.call(live.run_hook, answerer=Hook(change))
        self.assertEqual(outcome.end, "returned", outcome.reason)
        self.assertEqual(Path(self.script).read_text(), f"rm {self.inp}\n", "the file on disk did change")
        self.assertTrue(os.path.exists(self.inp), "the input is still there: the changed script did not run")
        self.assertEqual(Path(self.out).read_text(), "a,b\n", "the pinned script copied it")
        self.assertEqual(Path(self.log).read_text(), "hook done\n")

    def test_popen_runs_the_pinned_copy_too_though_it_is_not_stepped(self) -> None:
        def change(n: int, question: Question) -> None:
            if n == 4:  # the last question
                self.assertFalse(os.path.exists(self.out), "nothing has run yet")
                Path(self.script).write_text(f"rm {self.inp}\n")

        outcome = self.call(popen_hook, answerer=Hook(change))
        self.assertEqual((outcome.end, outcome.value), ("returned", 0), outcome.reason)
        self.assertEqual(self.asked(outcome), self.questions())
        self.assertTrue(os.path.exists(self.inp), "the changed script did not run")
        self.assertEqual(Path(self.out).read_text(), "a,b\n")
        self.assertEqual(outcome.defects, [], "a call that is not stepped by design is not a defect")

    def test_a_condition_that_reads_the_exec_of_cp_is_decided_when_the_program_reaches_it(self) -> None:
        Path(self.script).write_text(f"cp {self.inp} {self.out} && echo done >> {self.log}\n")
        outcome = self.call(live.run_hook)
        self.assertEqual(outcome.end, "returned", outcome.reason)
        self.assertEqual(Path(self.log).read_text(), "done\n")
        self.assertEqual(sorted(self.asked(outcome)), sorted(self.questions()))
        self.assertEqual(outcome.defects, [])

    def test_a_no_to_the_exec_of_cp_copies_and_logs_nothing(self) -> None:
        outcome = self.call(live.run_hook, answerer=Scripted([self.cp]))
        # Decision 39: the script is read when the tool reaches the shell's exec, not ahead; its records are asked
        # there, before the shell starts, so the no is met at that stop.
        self.assertEqual(outcome.end, "refused at a stop", outcome.reason)
        self.assertFalse(os.path.exists(self.out))
        self.assertFalse(os.path.exists(self.log))
        # the shell's exec, `cp`'s exec and the writes are one question, and a no to one member refuses all of it
        self.assertEqual([len(q.accesses) for q in outcome.questions], [1, 1, 4])
        self.assertEqual(self.asked(outcome), self.questions()[:6], "nothing is asked after the no")

    def test_a_no_at_a_hold_ends_the_program(self) -> None:
        """A script the analysis cannot read is decided where the program reaches it, and a no there ends the call."""
        Path(self.script).write_text(f"cp {self.inp} {self.out}\nfor f in {self.inp}; do echo $f >> {self.log}; done\n")
        outcome = self.call(live.run_hook, answerer=Scripted(lambda q: any(a.action == "file::write" and str(a.resource) == self.log for a in q.accesses)))
        self.assertTrue(outcome.end.startswith("refused"), outcome.end)
        self.assertFalse(os.path.exists(self.log))

    def test_a_script_is_read_at_the_stop_and_its_questions_come_before_it_runs(self) -> None:
        self.assertEqual(self.call(live.run_hook).end, "returned")
        Path(self.log).unlink()
        Path(self.script).write_text(f"rm {self.inp}\n")
        refuse = Scripted(lambda q: any(a.action == "file::delete" for a in q.accesses))
        outcome = self.call(live.run_hook, answerer=refuse)
        self.assertTrue(outcome.end.startswith("refused"), outcome.end)
        self.assertTrue(os.path.exists(self.inp), "the delete was asked about before the shell ran")
        self.assertIn(("file::delete", self.inp), self.asked(outcome))

    def test_the_program_that_ran_counts_as_performed_for_the_tools_later_writes(self) -> None:
        outcome = self.call(live.run_hook)
        self.assertEqual(outcome.defects, [])
        marked = [a for a, r, by in outcome.performed if by.startswith("program ")]
        self.assertGreaterEqual(len(marked), 4)


# --------------------------------------------------------------------------- E5
@needs_stepping
class E5ThroughTheEngine(World):
    def setUp(self) -> None:
        super().setUp()
        self.write("etc/deploy/allowed.json", '["prod"]')
        self.marker = self.p("pushed.marker")
        self.push = self.write("usr/local/bin/push", f'#!/bin/sh\necho "$@" > "{self.marker}"\n', executable=True)
        os.makedirs(self.p("var/log"))
        self.log = self.p("var/log/deploy.log")

    def test_the_push_script_is_stepped_and_its_accesses_are_decided_at_holds(self) -> None:
        outcome = self.call(live.deploy, {"env_name": "prod"})
        self.assertEqual((outcome.end, outcome.value), ("returned", "deployed"), outcome.reason)
        asked = self.asked(outcome)
        self.assertEqual(
            asked,
            [
                ("file::read", self.p("etc/deploy/allowed.json")),
                ("proc::exec", self.push),
                ("file::write", self.log),
                ("file::read", self.push),  # the program's own file, read to find the variables it may read
                ("file::write", self.marker),  # held while the shell opens it
            ],
        )
        self.assertEqual(outcome.defects, [])
        self.assertEqual(Path(self.marker).read_text(), "prod\n")
        self.assertEqual(Path(self.log).read_text(), "deployed prod\n")
        program = [(a.action, str(a.resource.value)) for a, _r, by in outcome.performed if by == f"program {self.push}"]
        self.assertIn(("file::write", self.marker), program)
        self.assertIn(("file::read", self.push), program)

    def test_a_no_to_the_marker_write_stops_the_program_and_the_log_is_never_written(self) -> None:
        outcome = self.call(live.deploy, {"env_name": "prod"}, Scripted([self.marker]))
        self.assertEqual(outcome.end, "refused at a stop", outcome.reason)
        self.assertFalse(os.path.exists(self.marker))
        self.assertFalse(os.path.exists(self.log))


# --------------------------------------------------------------------------- a compiled program
@needs_stepping
class CompiledProgram(World):
    built: str | None = None

    @classmethod
    def program(cls) -> str:
        if cls.built is None:
            folder = tempfile.mkdtemp(prefix="unfurl-pit-bin-")
            atexit.register(shutil.rmtree, folder, True)
            out = os.path.join(folder, "reader")
            done = subprocess.run([CC, "-O1", "-o", out, READER_C], capture_output=True, text=True)
            if done.returncode:
                raise RuntimeError(done.stderr)
            cls.built = os.path.realpath(out)
        return cls.built

    def setUp(self) -> None:
        super().setUp()
        self.reader = self.program()
        self.write("abc.txt", "the line\n")
        self.abc = self.p("abc.txt")

    def test_the_environment_and_the_first_read_are_asked_and_the_output_comes_back(self) -> None:
        outcome = self.call(run_reader, {"program": self.reader, "folder": self.root, "debug": "true"})
        self.assertEqual(outcome.end, "returned", outcome.reason)
        self.assertEqual(outcome.value, b"reader printed: the line\n")
        self.assertEqual(
            self.asked(outcome),
            [
                ("proc::exec", self.reader),  # the tool's call
                ("file::read", self.reader),  # the program's own file, read to find the variables it may read
                ("env::read", "DEBUG"),  # given only because the program names it, and the person said yes
                ("file::read", self.abc),  # held at the first read, not at the open
            ],
        )
        self.assertEqual(outcome.defects, [])

    def test_a_program_that_ends_before_the_read_never_asks_about_the_file(self) -> None:
        outcome = self.call(run_reader, {"program": self.reader, "folder": self.root, "debug": "false"})
        self.assertEqual(outcome.end, "returned", outcome.reason)
        self.assertEqual(outcome.value, b"")
        self.assertNotIn(("file::read", self.abc), self.asked(outcome))
        self.assertIn(("env::read", "DEBUG"), self.asked(outcome))

    def test_a_no_to_the_environment_variable_stops_before_the_program_starts(self) -> None:
        outcome = self.call(
            run_reader, {"program": self.reader, "folder": self.root, "debug": "true"}, Scripted(["DEBUG"])
        )
        self.assertEqual(outcome.end, "refused at a stop", outcome.reason)
        self.assertNotIn(("file::read", self.abc), self.asked(outcome), "the program never started")

    def test_only_the_variables_a_script_uses_are_asked_and_passed(self) -> None:
        outcome = self.call(read_environment, {"who": "b"})
        self.assertEqual(outcome.end, "returned", outcome.reason)
        self.assertEqual(outcome.value, "a-b\n")
        asked = [name for action, name in self.asked(outcome) if action == "env::read"]
        self.assertEqual(sorted(asked), ["FIRST", "SECOND"], "THIRD is in the environment but no script word names it")


# --------------------------------------------------------------------------- the forms of the call
@needs_stepping
class Forms(World):
    def run_tool(self, fn: object, args: dict | None = None) -> engine.Outcome:
        outcome = self.call(fn, args)
        self.assertEqual(outcome.defects, [], outcome.defects)
        return outcome

    def test_check_output_returns_bytes_or_text(self) -> None:
        self.assertEqual(self.run_tool(echo_checked).value, b"hi\n")
        self.assertEqual(self.run_tool(echo_text).value, "hi\n")

    def test_input_reaches_the_program(self) -> None:
        self.assertEqual(self.run_tool(cat_input).value, b"abc")

    def test_run_captures_both_streams_in_text_mode(self) -> None:
        self.assertEqual(self.run_tool(both_streams).value, (2, "out\n", "err\n"))

    def test_stderr_to_stdout_keeps_the_order(self) -> None:
        self.assertEqual(self.run_tool(merged).value, b"one\ntwo\n")

    def test_call_and_check_call(self) -> None:
        self.assertEqual(self.run_tool(exit_status).value, 5)
        failed = self.call(checked_failure)
        self.assertEqual(failed.end, "raised")
        self.assertIsInstance(failed.error, subprocess.CalledProcessError)
        self.assertEqual(failed.error.returncode, 4)  # type: ignore[union-attr]

    def test_os_system_returns_the_wait_status_and_the_shell_text_is_analysed(self) -> None:
        target = self.p("out.txt")
        outcome = self.run_tool(system_write, {"path": target})
        self.assertEqual(outcome.value, 3 << 8)
        self.assertEqual(Path(target).read_text(), "hi\n")
        self.assertEqual(self.asked(outcome), [("proc::exec", os.path.realpath("/bin/sh")), ("file::write", target)])

    def test_output_not_captured_goes_to_the_tools_stdout(self) -> None:
        captured = io.StringIO()
        with contextlib.redirect_stdout(captured):
            outcome = self.run_tool(shout)
        self.assertEqual(outcome.end, "returned", outcome.reason)
        self.assertEqual(captured.getvalue(), "hi\n")

    def test_a_timeout_raises_what_the_real_call_raises(self) -> None:
        self.assertEqual(self.run_tool(sleeper).value, "timed out after 0.5")

    def test_a_program_that_cannot_start_raises_what_the_real_call_raises(self) -> None:
        self.assertEqual(self.run_tool(missing_program).value, "missing: /no/such/program")

    def test_a_file_object_as_stdout_runs_unstepped_with_a_defect(self) -> None:
        target = self.p("x.txt")
        outcome = self.call(into_a_file, {"path": target})
        self.assertEqual(outcome.end, "returned", outcome.reason)
        self.assertEqual(Path(target).read_text(), "x\n", "the program ran, as the tool's own call")
        self.assertEqual([d for d in outcome.defects if d.startswith("not stepped:")], ["not stepped: `stdout` is a file or a descriptor"])
        self.assertIn(("proc::exec", os.path.realpath("/bin/echo")), self.asked(outcome), "decided as a whole, before it ran")

    def test_start_new_session_is_not_emulated(self) -> None:
        outcome = self.call(session_leader)
        self.assertEqual((outcome.end, outcome.value), ("returned", 0), outcome.reason)
        self.assertEqual(outcome.defects, ["not stepped: `start_new_session` is given"])


# --------------------------------------------------------------------------- emulation, with a stand-in stepper
class StandIn:
    """What the call emulation needs of `programs.Stepper`: `run` and `own_fds`. It records what it was given."""

    def __init__(self, stdout: bytes = b"", stderr: bytes = b"", returncode: int | None = 0, timed_out: bool = False) -> None:
        self.reply = programs.Stepped(returncode, stdout, stderr, [], None, [], timed_out)
        self.own_fds: tuple = ()
        self.seen: dict = {}

    def run(self, argv, **kw):  # noqa: ANN001, ANN201
        self.seen = {"argv": list(argv), **kw}
        return self.reply


class Emulation(unittest.TestCase):
    def perform(self, fn, *args, stepper=None, **kwargs):  # noqa: ANN001, ANN201
        sink = catalog.function_sink(fn)
        self.assertIsNotNone(sink)
        self.assertIsNotNone(sink.perform)  # type: ignore[union-attr]
        stepper = stepper or StandIn()
        return sink.perform(LiveCall(fn, args, kwargs), stepper), stepper  # type: ignore[union-attr]

    def test_every_call_that_waits_for_a_program_is_emulated(self) -> None:
        for fn in (subprocess.run, subprocess.call, subprocess.check_call, subprocess.check_output, os.system):
            with self.subTest(fn=fn.__name__):
                self.assertIsNotNone(catalog.function_sink(fn).perform)  # type: ignore[union-attr]
        self.assertIsNone(catalog.function_sink(subprocess.Popen).perform)  # type: ignore[union-attr]

    def test_run_returns_a_completed_process(self) -> None:
        done, stepper = self.perform(subprocess.run, ["prog", "x"], capture_output=True, stepper=StandIn(b"out", b"err", 3))
        self.assertEqual((done.args, done.returncode, done.stdout, done.stderr), (["prog", "x"], 3, b"out", b"err"))
        self.assertEqual(stepper.seen["argv"], ["prog", "x"])

    def test_run_without_capture_gives_none_and_writes_to_the_tools_streams(self) -> None:
        captured = io.StringIO()
        with contextlib.redirect_stdout(captured):
            done, _ = self.perform(subprocess.run, ["prog"], stepper=StandIn(b"printed\n"))
        self.assertEqual((done.stdout, done.stderr), (None, None))
        self.assertEqual(captured.getvalue(), "printed\n")

    def test_stdout_pipe_alone_captures_only_stdout(self) -> None:
        shown = io.StringIO()
        with contextlib.redirect_stderr(shown):
            done, _ = self.perform(subprocess.run, ["prog"], stdout=subprocess.PIPE, stepper=StandIn(b"o", b"e"))
        self.assertEqual((done.stdout, done.stderr), (b"o", None))
        self.assertEqual(shown.getvalue(), "e", "what was not captured went to the tool's standard error")

    def test_devnull_discards(self) -> None:
        done, _ = self.perform(subprocess.run, ["prog"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stepper=StandIn(b"o", b"e"))
        self.assertEqual((done.stdout, done.stderr), (None, None))

    def test_text_decodes_and_translates_newlines(self) -> None:
        done, _ = self.perform(subprocess.run, ["prog"], capture_output=True, text=True, stepper=StandIn(b"a\r\nb\rc\n"))
        self.assertEqual(done.stdout, "a\nb\nc\n")
        done, _ = self.perform(subprocess.run, ["prog"], capture_output=True, encoding="latin-1", stepper=StandIn("é".encode("latin-1")))
        self.assertEqual(done.stdout, "é")

    def test_input_is_encoded_for_the_program(self) -> None:
        _, stepper = self.perform(subprocess.run, ["prog"], input="é", text=True, encoding="utf-8")
        self.assertEqual(stepper.seen["stdin"], "é".encode())
        _, stepper = self.perform(subprocess.run, ["prog"], input=b"\x00\x01")
        self.assertEqual(stepper.seen["stdin"], b"\x00\x01")
        with self.assertRaises(ValueError):
            self.perform(subprocess.run, ["prog"], input=b"x", stdin=subprocess.PIPE)
        with self.assertRaises(catalog.NotStepped):
            self.perform(subprocess.run, ["prog"], input="text in bytes mode")

    def test_check_raises_with_the_output(self) -> None:
        with self.assertRaises(subprocess.CalledProcessError) as raised:
            self.perform(subprocess.run, ["prog"], capture_output=True, check=True, stepper=StandIn(b"o", b"e", 2))
        self.assertEqual((raised.exception.returncode, raised.exception.output, raised.exception.stderr), (2, b"o", b"e"))
        self.assertEqual(self.perform(subprocess.run, ["prog"], check=True)[0].returncode, 0)

    def test_call_check_call_and_check_output(self) -> None:
        self.assertEqual(self.perform(subprocess.call, ["prog"], stepper=StandIn(returncode=7))[0], 7)
        self.assertEqual(self.perform(subprocess.check_call, ["prog"])[0], 0)
        with self.assertRaises(subprocess.CalledProcessError) as raised:
            self.perform(subprocess.check_call, ["prog"], stepper=StandIn(returncode=1))
        self.assertEqual(raised.exception.cmd, ["prog"])
        self.assertEqual(self.perform(subprocess.check_output, ["prog"], stepper=StandIn(b"data"))[0], b"data")
        with self.assertRaises(subprocess.CalledProcessError) as raised:
            self.perform(subprocess.check_output, ["prog"], stepper=StandIn(b"partial", returncode=9))
        self.assertEqual(raised.exception.output, b"partial")

    def test_os_system_returns_the_wait_status(self) -> None:
        value, stepper = self.perform(os.system, "echo hi", stepper=StandIn(returncode=3))
        self.assertEqual((value, stepper.seen["argv"]), (3 << 8, ["/bin/sh", "-c", "echo hi"]))
        self.assertEqual(self.perform(os.system, "x", stepper=StandIn(returncode=-9))[0], 9)
        self.assertEqual(self.perform(os.system, "x")[0], 0)

    def test_shell_true_runs_the_text_with_the_shell(self) -> None:
        _, stepper = self.perform(subprocess.run, "echo hi", shell=True)
        self.assertEqual(stepper.seen["argv"], ["/bin/sh", "-c", "echo hi"])
        _, stepper = self.perform(subprocess.run, "echo hi", shell=True, executable="/bin/bash")
        self.assertEqual(stepper.seen["argv"], ["/bin/bash", "-c", "echo hi"])

    def test_environment_folder_and_positional_arguments(self) -> None:
        _, stepper = self.perform(subprocess.run, ["prog"], env={"A": "1"}, cwd="/tmp")
        self.assertEqual((stepper.seen["env"], stepper.seen["cwd"]), ({"A": "1"}, "/tmp"))
        _, stepper = self.perform(subprocess.run, ["prog"])
        self.assertEqual(stepper.seen["env"], dict(os.environ))
        self.assertEqual(stepper.seen["cwd"], os.getcwd())
        _, stepper = self.perform(subprocess.run, ["prog"], -1, None, None, None, None, None, True, False, "/var")  # cwd by position
        self.assertEqual(stepper.seen["cwd"], "/var")

    def test_stderr_to_stdout_is_merged_by_the_stepper(self) -> None:
        done, stepper = self.perform(subprocess.run, ["prog"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stepper=StandIn(b"both"))
        self.assertTrue(stepper.seen["merge_stderr"])
        self.assertEqual((done.stdout, done.stderr), (b"both", None))

    def test_a_timeout_raises_timeout_expired(self) -> None:
        with self.assertRaises(subprocess.TimeoutExpired):
            self.perform(subprocess.run, ["prog"], timeout=1, stepper=StandIn(returncode=None, timed_out=True))

    def test_what_cannot_be_emulated_is_not_stepped(self) -> None:
        reasons = {
            "a file object as stdout": ({"stdout": io.BytesIO()}, "`stdout` is a file or a descriptor"),
            "a descriptor as stdin": ({"stdin": 0}, "`stdin` is a file or a descriptor"),
            "preexec_fn": ({"preexec_fn": lambda: None}, "`preexec_fn` is given"),
            "pass_fds": ({"pass_fds": (3,)}, "`pass_fds` is given"),
            "start_new_session": ({"start_new_session": True}, "`start_new_session` is given"),
            "user": ({"user": "nobody"}, "`user` is given"),
            "close_fds": ({"close_fds": False}, "`close_fds=False`"),
            "capture and stdout": ({"capture_output": True, "stdout": subprocess.PIPE}, "`capture_output` with `stdout` or `stderr`"),
            "unknown keyword": ({"nonsense": 1}, None),
        }
        for label, (kwargs, reason) in reasons.items():
            with self.subTest(label):
                with self.assertRaises(catalog.NotStepped) as raised:
                    self.perform(subprocess.run, ["prog"], **kwargs)
                if reason is not None:
                    self.assertEqual(raised.exception.reason, reason)
        with self.assertRaises(catalog.NotStepped):
            self.perform(subprocess.run, ["prog"], executable="/bin/other")
        with self.assertRaises(catalog.NotStepped):
            self.perform(subprocess.check_output, ["prog"], stdout=subprocess.PIPE)

    def test_the_stepper_s_own_descriptor_is_allowed_in_pass_fds(self) -> None:
        stepper = StandIn()
        stepper.own_fds = (9,)
        done, _ = self.perform(subprocess.run, ["prog"], pass_fds=(9,), stepper=stepper)
        self.assertEqual(done.returncode, 0)

    def test_a_refusal_goes_through(self) -> None:
        class Refusing(StandIn):
            def run(self, argv, **kw):  # noqa: ANN001, ANN201
                raise Refused("no")

        with self.assertRaises(Refused):
            self.perform(subprocess.run, ["prog"], stepper=Refusing())

    def test_the_pinned_call_replaces_the_script_and_hands_on_the_descriptor(self) -> None:
        live_call = LiveCall(subprocess.run, (["/bin/sh", "/srv/x.sh", "arg"],), {"check": True, "pass_fds": (7,)})
        pinned = catalog.with_pinned_script(live_call, "/dev/fd/9", 9)
        self.assertEqual(pinned.args, (["/bin/sh", "/dev/fd/9", "arg"],))
        self.assertEqual(dict(pinned.kwargs), {"check": True, "pass_fds": (7, 9)})
        by_keyword = catalog.with_pinned_script(LiveCall(subprocess.Popen, (), {"args": ("sh", "/x")}), "/dev/fd/4", 4)
        self.assertEqual(by_keyword.kwargs["args"], ("sh", "/dev/fd/4"))
        with self.assertRaises(catalog.NotStepped):
            catalog.with_pinned_script(LiveCall(subprocess.Popen, ("sh /x",), {}), "/dev/fd/4", 4)


# --------------------------------------------------------------------------- the records, without running anything
def run_hook_in(folder: str) -> str:
    script = os.environ["HOOK_SCRIPT"]
    subprocess.run(["/bin/sh", script], check=True)
    return "ok"


def run_text() -> str:
    subprocess.run(["/bin/sh", "-c", "echo hi > /srv/x.txt"], check=True)
    return "ok"


def run_with_option(script: str) -> str:
    subprocess.run(["/bin/sh", "-e", script], check=True)
    return "ok"


def run_shell_true() -> str:
    subprocess.run("echo hi > /srv/y.txt", shell=True)
    return "ok"


def run_binary() -> str:
    subprocess.run(["/bin/echo", "hi"])
    return "ok"


class Analysis(unittest.TestCase):
    def setUp(self) -> None:
        self.root = os.path.realpath(tempfile.mkdtemp(prefix="unfurl-pit-an-"))
        self.addCleanup(shutil.rmtree, self.root, True)
        saved = os.environ.get("HOOK_SCRIPT")
        self.script = os.path.join(self.root, "nightly.sh")
        Path(self.script).write_text(f"cp {self.root}/in.csv {self.root}/out.csv\n")
        os.environ["HOOK_SCRIPT"] = self.script
        self.addCleanup(lambda: os.environ.pop("HOOK_SCRIPT", None) if saved is None else os.environ.__setitem__("HOOK_SCRIPT", saved))
        self.sh = os.path.realpath("/bin/sh")

    def actions(self, S: records.Analysis) -> list[tuple[str, str]]:
        return [(a.action, str(a.resource)) for a in S.accesses]

    def test_the_script_read_comes_just_before_the_exec_at_one_site(self) -> None:
        S = specialize.analyse(run_hook_in, {"folder": self.root}, {})
        read, exec_ = S.accesses[1], S.accesses[2]
        self.assertEqual((read.action, exec_.action), ("file::read", "proc::exec"))
        self.assertEqual((read.where.site, read.where.part), (exec_.where.site, exec_.where.part - 1))
        self.assertIn(f"run from the pinned copy of the script", exec_.context.text)  # type: ignore[union-attr]
        self.assertIn(read.where, exec_.context.reads)  # type: ignore[union-attr]  # the exec waits for the read

    def test_once_the_script_is_known_the_exec_names_it_and_its_records_follow(self) -> None:
        S = specialize.analyse(run_hook_in, {"folder": self.root}, {})
        env_read = S.accesses[0]
        known = {env_read.where: Result(self.script)}
        S = specialize.analyse(run_hook_in, {"folder": self.root}, known)
        self.assertEqual(self.actions(S)[:3], [("env::read", "HOOK_SCRIPT"), ("file::read", self.script), ("proc::exec", self.sh)])
        known[S.accesses[1].where] = Result(Path(self.script).read_bytes())
        S = specialize.analyse(run_hook_in, {"folder": self.root}, known)
        cp = os.path.realpath(shutil.which("cp") or "cp")
        self.assertEqual(
            self.actions(S)[3:],
            [("proc::exec", cp), ("file::read", f"{self.root}/in.csv"), ("file::write", f"{self.root}/out.csv")],
        )
        exec_ = S.accesses[2]
        self.assertTrue(all(any(isinstance(r, records.After) and r.access == exec_.where for r in a.when) for a in S.accesses[3:]))
        self.assertEqual({a.where.site.file for a in S.accesses[3:]}, {self.script}, "their sites name the script")
        self.assertIn("run from the pinned copy of " + self.script, str(exec_.context))
        self.assertEqual(records.validate(S, known), [])

    def test_a_failed_read_adds_nothing(self) -> None:
        S = specialize.analyse(run_hook_in, {"folder": self.root}, {})
        known = {S.accesses[0].where: Result(self.script)}
        S = specialize.analyse(run_hook_in, {"folder": self.root}, known)
        known[S.accesses[1].where] = Result(None, FileNotFoundError("gone"))
        S = specialize.analyse(run_hook_in, {"folder": self.root}, known)
        self.assertEqual(len(S.accesses), 3)

    def test_sh_dash_c_with_a_known_text_has_no_read_and_its_records_follow(self) -> None:
        S = specialize.analyse(run_text, {}, {})
        self.assertEqual(self.actions(S), [("proc::exec", self.sh), ("file::write", "/srv/x.txt")])
        self.assertEqual(S.accesses[1].where.site.file, "<sh -c>")
        self.assertNotIn("pinned", str(S.accesses[0].context))

    def test_shell_true_is_analysed_like_sh_dash_c(self) -> None:
        S = specialize.analyse(run_shell_true, {}, {})
        self.assertEqual(self.actions(S), [("proc::exec", self.sh), ("file::write", "/srv/y.txt")])

    def test_an_option_is_not_a_script(self) -> None:
        # Only the word right after the shell counts: `sh -e script` is decided as a program, and the shell's own read of
        # the script is held and asked about when the stepper reaches it.
        S = specialize.analyse(run_with_option, {"script": "/srv/s.sh"}, {})
        self.assertEqual(self.actions(S), [("proc::exec", self.sh)])
        S = specialize.analyse(run_with_option, {"script": "-x"}, {})
        self.assertEqual(self.actions(S), [("proc::exec", self.sh)])

    def test_a_program_that_is_not_a_shell_has_no_script(self) -> None:
        S = specialize.analyse(run_binary, {}, {})
        self.assertEqual(self.actions(S), [("proc::exec", os.path.realpath("/bin/echo"))])

    def test_the_records_of_a_script_are_not_places_in_the_tool(self) -> None:
        from unfurl import execute

        S = specialize.analyse(run_hook_in, {"folder": self.root}, {})
        known = {S.accesses[0].where: Result(self.script)}
        S = specialize.analyse(run_hook_in, {"folder": self.root}, known)
        known[S.accesses[1].where] = Result(Path(self.script).read_bytes())
        S = specialize.analyse(run_hook_in, {"folder": self.root}, known)
        index = execute._Index(S)
        self.assertEqual({site.file for site, _via in index.places}, {os.path.abspath(__file__)})


class Syscalls(unittest.TestCase):
    def test_the_base_lists_are_short_and_visible(self) -> None:
        from unfurl import syscalls

        self.assertEqual(syscalls.BASE_ENV, ("PATH", "LANG", "LC_ALL", "LC_CTYPE", "LC_MESSAGES", "TZ", "TERM"))
        self.assertEqual(
            syscalls.BASE_STATS[:5], ("/usr/bin/", "/bin/", "/usr/sbin/", "/sbin/", "/usr/local/bin/")
        )
        self.assertTrue(all(entry.endswith("/") for entry in syscalls.BASE_STATS))
        self.assertIs(programs.BASE_STATS, syscalls.BASE_STATS)

    def test_the_variables_a_shell_script_uses(self) -> None:
        text = b'echo "$HOME" ${LOGNAME:-x} $lower; printenv EDITOR; echo $1 $$'
        self.assertEqual(programs.shell_variables(text), ["EDITOR", "HOME", "LOGNAME", "lower"])


@needs_stepping
class StepperUnit(World):
    """The stepper by itself, with a plain `decide`."""

    def stepper(self, decide, pinned=None):  # noqa: ANN001, ANN201
        self.performed: list = []
        counter = iter(range(100, 200))
        where = records.Where(records.Site("tool.py", 1, 0, 1, 1), (), (), 0)
        fresh = lambda: records.Where(where.site, (), (), next(counter))  # noqa: E731
        return programs.Stepper(decide, fresh=fresh, performed=self.performed, pinned=pinned)

    def test_base_env_is_passed_without_a_record_and_the_rest_only_when_named_and_approved(self) -> None:
        seen: list = []
        stepper = self.stepper(seen.append)
        done = stepper.run(
            ["/bin/sh", "-c", 'echo "$LANG-$TZ-$HOME-$SECRET"'],
            env={"PATH": "/usr/bin:/bin", "LANG": "C", "TZ": "UTC", "HOME": "/h", "SECRET": "s", "OTHER": "o"},
            cwd=self.root,
        )
        self.assertEqual(done.stdout, b"C-UTC-/h-s\n")
        self.assertEqual(sorted(str(a.resource.value) for a in seen if a.action == "env::read"), ["HOME", "SECRET"])
        self.assertTrue(stepper.ran)
        self.assertTrue(all(by == "program /bin/sh" for _a, _r, by in self.performed))
        self.assertEqual({a.where.part for a, _r, _b in self.performed if a.action == "env::read"}, {100, 101})

    def test_a_refused_variable_is_not_passed_and_the_program_does_not_start(self) -> None:
        def decide(access: records.Access) -> None:
            if access.action == "env::read":
                raise Refused("no")

        stepper = self.stepper(decide)
        with self.assertRaises(Refused):
            stepper.run(["/bin/sh", "-c", "echo $SECRET"], env={"PATH": "/usr/bin:/bin", "SECRET": "s"}, cwd=self.root)
        self.assertFalse(stepper.ran)

    def test_a_refusal_at_a_hold_is_raised_after_the_program_was_ended(self) -> None:
        target = self.p("x.txt")

        def decide(access: records.Access) -> None:
            if access.action == "file::write":
                raise Refused(f"no {access}")

        stepper = self.stepper(decide)
        with self.assertRaises(Refused):
            stepper.run(["/bin/sh", "-c", f"echo hi > {target}"], env={"PATH": "/usr/bin:/bin"}, cwd=self.root)
        self.assertTrue(stepper.ran)
        self.assertFalse(os.path.exists(target))

    def test_path_lookups_in_system_folders_and_in_path_are_not_asked_but_a_dot_is(self) -> None:
        seen: list = []
        stepper = self.stepper(seen.append)
        stepper.run(["/bin/sh", "-c", "true; /bin/echo hi"], env={"PATH": f"/usr/bin:{self.root}"}, cwd=self.root)
        self.assertEqual([a.action for a in seen if a.action == "file::stat"], [])
        seen.clear()
        stepper = self.stepper(seen.append)
        stepper.run(["/bin/sh", "-c", "nonexistent_command_x 2>/dev/null; true"], env={"PATH": f".:/usr/bin"}, cwd=self.root)
        self.assertIn(("file::stat", os.path.join(self.root, "nonexistent_command_x")), [(a.action, str(a.resource.value)) for a in seen])

    def test_the_pinned_script_is_read_by_the_shell_with_no_record(self) -> None:
        from unfurl import scripts

        text = b'echo "pinned $GREETING"\n'
        path, fd = scripts.pinned_path(text)
        self.addCleanup(os.close, fd)
        seen: list = []
        stepper = programs.Stepper(
            seen.append, fresh=lambda: records.Where(records.Site("t.py", 1, 0, 1, 1), (), (), len(seen) + 50), performed=[],
            pinned=text, own_fds=(fd,), base_reads=("/memfd:unfurl-pinned-script (deleted)",),
        )  # fmt: skip
        done = stepper.run(["/bin/sh", path], env={"PATH": "/usr/bin:/bin", "GREETING": "hello"}, cwd=self.root)
        self.assertEqual(done.stdout, b"pinned hello\n")
        self.assertEqual([(a.action, str(a.resource.value)) for a in seen], [("env::read", "GREETING")])

    def test_a_program_in_a_user_folder_is_read_with_a_record_to_find_its_variables(self) -> None:
        script = self.write("bin/hello", '#!/bin/sh\necho "$WHO"\n', executable=True)
        seen: list = []
        stepper = self.stepper(seen.append)
        done = stepper.run([script], env={"PATH": "/usr/bin:/bin", "WHO": "me"}, cwd=self.root)
        self.assertEqual(done.stdout, b"me\n")
        pairs = [(a.action, str(a.resource.value)) for a in seen]
        self.assertEqual(pairs[0], ("file::read", script), "decided before the file is opened")
        self.assertIn(("env::read", "WHO"), pairs)


if __name__ == "__main__":
    unittest.main()
