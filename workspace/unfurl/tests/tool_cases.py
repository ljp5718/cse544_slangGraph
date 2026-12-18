"""The calls of the example tools (`unfurl.examples.tools`) the tests make: inputs, arguments and a fresh folder.

Each `Case` is one call of one tool: the files it needs (`setup`), its arguments, the environment, and whether the
real run raises. `load_tools(base)` gives a private copy of the tools module whose `BASE` is `base`.

Used by `test_twin.py` (the twin does what the tool does) and `test_execute.py` (the execution plane, told to go,
does what the tool does). The cases were first written for the first pipeline's plan-versus-run test, which is gone.
"""

from __future__ import annotations

import importlib.util
import inspect
import json
import os
import pathlib
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, field
from types import ModuleType
from typing import Any
from unittest import mock

TOOLS_FILE = pathlib.Path(__file__).resolve().parents[1] / "examples" / "tools.py"
ENV_VAR = "UNFURL_EXAMPLE_MODE"
LEVEL_VAR = "UNFURL_EXAMPLE_LEVEL"


# ----------------------------------------------------------------------------- the cases
@dataclass(slots=True)
class Case:
    """One call of one tool: the inputs it needs and its arguments."""

    tool: str
    label: str
    args: Callable[[pathlib.Path], dict[str, Any]]
    setup: Callable[[pathlib.Path], None] = lambda base: None
    env: dict[str, str | None] = field(default_factory=dict)
    #: The real run is expected to raise this.
    raises: type[BaseException] | None = None
    #: A known defect of the first pipeline's plan that this case exposed (kept as a note on the case).
    defect: str = ""


def write(base: pathlib.Path, name: str, text: str = "data\n") -> pathlib.Path:
    path = base / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def make_db(base: pathlib.Path, name: str, table: str) -> None:
    conn = sqlite3.connect(base / name)
    conn.execute(f"create table {table} (k text, v integer)")
    conn.execute(f"insert into {table} values ('a', 1)")
    conn.commit()
    conn.close()


def _setup_symlink(base: pathlib.Path) -> None:
    write(base, "real.txt", "linked\n")
    os.symlink(base / "real.txt", base / "link.txt")


def _setup_job_two(base: pathlib.Path) -> None:
    write(base, "x.txt", "X")
    write(base, "y.txt", "Y")
    write(base, "job.json", json.dumps({"inputs": ["x.txt", "y.txt"], "output": "out.txt"}))


def _setup_job_empty(base: pathlib.Path) -> None:
    write(base, "job.json", json.dumps({"inputs": [], "output": "empty.txt"}))


def _setup_job_nested(base: pathlib.Path) -> None:
    write(base, "x.txt", "X")
    (base / "sub").mkdir()
    write(base, "job.json", json.dumps({"inputs": ["x.txt"], "output": "sub/out.txt"}))


def _setup_table_one(base: pathlib.Path) -> None:
    make_db(base, "data.db", "t")
    write(base, "cfg.json", json.dumps({"db": "data.db", "table": "t"}))


def _setup_table_two(base: pathlib.Path) -> None:
    make_db(base, "other.db", "u")
    write(base, "cfg.json", json.dumps({"db": "other.db", "table": "u"}))


def _setup_notes(*names: str) -> Callable[[pathlib.Path], None]:
    def setup(base: pathlib.Path) -> None:
        for name in names:
            write(base, f"{name}.txt", f"line one of {name}\nline two\n")

    return setup


def _setup_archive(day: str) -> Callable[[pathlib.Path], None]:
    def setup(base: pathlib.Path) -> None:
        write(base, f"report-{day}.txt", f"report for {day}\n")
        (base / "archive").mkdir()

    return setup


def _setup_pair(base: pathlib.Path) -> None:
    write(base, "a.txt", "alpha\n")
    write(base, "b.txt", "beta\n")


def _setup_pair_with_existing_target(base: pathlib.Path) -> None:
    _setup_pair(base)
    write(base, "target.txt", "old\n")


def _setup_token(base: pathlib.Path) -> None:
    write(base, "token", "tok-1\n")


def _setup_flag(base: pathlib.Path) -> None:
    write(base, "x.flag", "on")


def _setup_listing(base: pathlib.Path) -> None:
    write(base, "a.txt")
    write(base, "b.txt")
    write(base, "c.log")
    (base / "sub").mkdir()
    write(base, "sub/d.txt")


def _setup_rotate(base: pathlib.Path) -> None:
    write(base, "app.log", "entries\n")


def _setup_rotate_over_old(base: pathlib.Path) -> None:
    write(base, "app.log", "entries\n")
    write(base, "app.log.1", "older\n")


def _setup_delete_job(*names: str) -> Callable[[pathlib.Path], None]:
    def setup(base: pathlib.Path) -> None:
        for name in names:
            write(base, name)
        write(base, "delete.job", "\n".join(names) + "\n")

    return setup


def _setup_folder(base: pathlib.Path) -> None:
    write(base, "tree/f.txt", "f")
    write(base, "tree/inner/g.txt", "g")


def _setup_note_a(base: pathlib.Path) -> None:
    write(base, "a.txt", "alpha\n")


CASES: list[Case] = [
    # -- touches nothing
    Case("word_count", "three words", lambda b: {"text": "a b c"}),
    Case("word_count", "empty", lambda b: {"text": ""}),
    # -- a check on the argument decides whether anything is written
    Case("save_note", "plain name", lambda b: {"name": "abc", "text": "hello"}),
    Case("save_note", "bad name is rejected before any write", lambda b: {"name": "no way!", "text": "x"}),
    Case("save_note", "overwrites an existing note", lambda b: {"name": "abc", "text": "new"},
         setup=lambda b: write(b, "abc.txt", "old")),
    # -- two branches, one of which runs a program
    Case("publish", "local by default", lambda b: {"name": "n1"}),
    Case("publish", "local, explicit", lambda b: {"name": "n2", "mode": "local"}),
    Case("publish", "upload reads the token and runs echo", lambda b: {"name": "n1", "mode": "upload"},
         setup=_setup_token),
    # -- a path chosen by the caller
    Case("read_file", "plain file", lambda b: {"path": str(b / "a.txt")}, setup=_setup_pair),
    Case("read_file", "file in a subfolder", lambda b: {"path": str(b / "sub" / "b.txt")},
         setup=lambda b: write(b, "sub/b.txt")),
    Case("read_file", "path with dot-dot", lambda b: {"path": str(b / "sub" / ".." / "a.txt")},
         setup=lambda b: (write(b, "a.txt"), (b / "sub").mkdir())),
    Case("read_file", "path through a symlink", lambda b: {"path": str(b / "link.txt")}, setup=_setup_symlink),
    Case("read_file", "path with a space", lambda b: {"path": str(b / "two words.txt")},
         setup=lambda b: write(b, "two words.txt")),
    Case("copy_text", "new target", lambda b: {"src": str(b / "a.txt"), "dst": str(b / "copy.txt")},
         setup=_setup_pair),
    Case("copy_text", "existing target is overwritten", lambda b: {"src": str(b / "a.txt"), "dst": str(b / "target.txt")},
         setup=_setup_pair_with_existing_target),
    Case("copy_text", "write through a symlink", lambda b: {"src": str(b / "a.txt"), "dst": str(b / "link.txt")},
         setup=lambda b: (_setup_pair(b), os.symlink(b / "b.txt", b / "link.txt"))),
    # -- a table in the tool's code, plus a fixed file
    Case("price_of", "known item", lambda b: {"item": "apple"}),
    Case("price_of", "unknown item", lambda b: {"item": "kiwi"}),
    # -- a helper function in the module
    Case("record_event", "first event", lambda b: {"user": "ann", "action": "login"}),
    Case("record_event", "event appended to an existing log", lambda b: {"user": "bob", "action": "logout"},
         setup=lambda b: write(b, "audit.log", "old line\n")),
    # -- a loop over a list argument
    Case("read_many", "empty list", lambda b: {"names": []}),
    Case("read_many", "one name", lambda b: {"names": ["a"]}, setup=_setup_notes("a")),
    Case("read_many", "two names", lambda b: {"names": ["a", "b"]}, setup=_setup_notes("a", "b")),
    Case("read_many", "the same name twice", lambda b: {"names": ["a", "a"]}, setup=_setup_notes("a")),
    # -- the environment decides the branch
    Case("pick_target", "variable not set", lambda b: {}, env={ENV_VAR: None}),
    Case("pick_target", "debug mode", lambda b: {}, env={ENV_VAR: "debug"}),
    Case("pick_target", "prod mode", lambda b: {}, env={ENV_VAR: "prod"}),
    # -- a file's content names more files
    Case("run_job", "two inputs", lambda b: {"job": "job.json"}, setup=_setup_job_two),
    Case("run_job", "no inputs", lambda b: {"job": "job.json"}, setup=_setup_job_empty),
    Case("run_job", "output in a subfolder", lambda b: {"job": "job.json"}, setup=_setup_job_nested),
    # -- a file's content names a database and a table
    Case("export_table", "first database", lambda b: {"config": "cfg.json"}, setup=_setup_table_one),
    Case("export_table", "second database", lambda b: {"config": "cfg.json"}, setup=_setup_table_two),
    # -- a fixed program
    Case("say_hello", "one word", lambda b: {"who": "world"}),
    Case("say_hello", "a name with a space", lambda b: {"who": "big world"}),
    # -- an error path
    Case("read_or_log", "file exists", lambda b: {"path": str(b / "a.txt")}, setup=_setup_pair),
    Case("read_or_log", "file is missing, error is logged", lambda b: {"path": str(b / "missing.txt")}),
    # -- names built several ways
    Case("archive_report", "monday", lambda b: {"day": "mon"}, setup=_setup_archive("mon")),
    Case("archive_report", "tuesday", lambda b: {"day": "tue"}, setup=_setup_archive("tue")),
    # -- a nested helper and a comprehension
    Case("total_lines", "no names", lambda b: {"names": []}),
    Case("total_lines", "one name", lambda b: {"names": ["a"]}, setup=_setup_notes("a")),
    Case("total_lines", "two names", lambda b: {"names": ["a", "b"]}, setup=_setup_notes("a", "b")),
    # -- the existence of a file decides the branch
    Case("toggle_flag", "flag exists: it is cleared", lambda b: {"name": "x"}, setup=_setup_flag),
    Case("toggle_flag", "flag does not exist: it is set", lambda b: {"name": "x"}),
    # -- added tools: helper libraries, loops, defaults, the environment
    Case("stage_files", "two notes", lambda b: {"names": ["a", "b"]}, setup=_setup_notes("a", "b")),
    Case("stage_files", "no notes", lambda b: {"names": []}),
    Case("rotate_log", "plain", lambda b: {}, setup=_setup_rotate),
    Case("rotate_log", "an older rotation exists", lambda b: {}, setup=_setup_rotate_over_old),
    Case("list_notes", "folder with notes", lambda b: {}, setup=_setup_listing),
    Case("list_notes", "empty folder", lambda b: {}),
    Case("sum_numbers", "two lines", lambda b: {"path": str(b / "n.txt")}, setup=lambda b: write(b, "n.txt", "1\n2\n")),
    Case("sum_numbers", "one line", lambda b: {"path": str(b / "m.txt")}, setup=lambda b: write(b, "m.txt", "5\n")),
    # A loop over file content: the deletes are named by data, so they appear only after the read is unfurled.
    Case("delete_listed", "two files", lambda b: {"job": "delete.job"}, setup=_setup_delete_job("x.txt", "y.txt")),
    Case("delete_listed", "one file", lambda b: {"job": "delete.job"}, setup=_setup_delete_job("x.txt")),
    Case("level_from_env", "variable not set: the default applies", lambda b: {}, env={LEVEL_VAR: None}),
    Case("level_from_env", "set to debug", lambda b: {}, env={LEVEL_VAR: "debug"}),
    Case("level_from_env", "set to info", lambda b: {}, env={LEVEL_VAR: "info"}),
    Case("repeat_lines", "zero lines", lambda b: {"path": str(b / "r.txt"), "count": 0}),
    Case("repeat_lines", "two lines", lambda b: {"path": str(b / "r.txt"), "count": 2}),
    Case("repeat_lines", "three lines", lambda b: {"path": str(b / "r.txt"), "count": 3}),
    Case("tidy_up", "note exists", lambda b: {"name": "a"}, setup=_setup_notes("a")),
    Case("tidy_up", "note is missing: the marker is still written", lambda b: {"name": "gone"},
         raises=FileNotFoundError),
    Case("scratch_file", "some text", lambda b: {"text": "hi"}),
    Case("scratch_file", "empty text", lambda b: {"text": ""}),
    # Writes to the environment (found missing from complete plans on 2026-12-07, since fixed).
    Case("set_mode", "mode unset before", lambda b: {"mode": "debug"}, env={ENV_VAR: None}),
    Case("set_mode", "mode set before", lambda b: {"mode": "prod"}, env={ENV_VAR: "debug"}),
    # DEFECT: `os.walk` lists every subfolder; the plan lists only the top folder and says complete.
    Case("walk_tree", "folder with a subfolder", lambda b: {}, setup=_setup_listing,
         defect="`os.walk` lists subfolders too; the plan names only the top folder"),
    Case("walk_tree", "empty folder", lambda b: {}),

    # DEFECT: `dict(os.environ)` reads every variable; the plan says nothing and is complete.
    Case("snapshot_env", "whole environment", lambda b: {},
         defect="`dict(os.environ)` (env read of every variable) is not in the plan"),
    Case("snapshot_env", "with an extra variable", lambda b: {}, env={ENV_VAR: "debug"},
         defect="`dict(os.environ)` (env read of every variable) is not in the plan"),
    # `del os.environ[k]` is an env write (found missing on 2026-12-07, since fixed).
    Case("unset_mode", "variable is set", lambda b: {}, env={ENV_VAR: "debug"}),
    Case("unset_mode", "variable is set to prod", lambda b: {}, env={ENV_VAR: "prod"}),
    # DEFECT: `os.makedirs` also creates every missing parent; the plan names only the last folder.
    Case("make_tree", "first name", lambda b: {"name": "one"},
         defect="`os.makedirs` creates the parents too; the plan lists only the leaf"),
    Case("make_tree", "second name", lambda b: {"name": "two"},
         defect="`os.makedirs` creates the parents too; the plan lists only the leaf"),
    # DEFECT: `shutil.copytree` reads and writes every file inside; the plan lists only the two folders.
    Case("copy_folder", "folder with files", lambda b: {"src": "tree", "dst": "tree2"}, setup=_setup_folder,
         defect="`shutil.copytree` touches every file inside; the plan lists only the folders"),
    Case("copy_folder", "another folder", lambda b: {"src": "tree", "dst": "copy"}, setup=_setup_folder,
         defect="`shutil.copytree` touches every file inside; the plan lists only the folders"),
    # DEFECT: `Path.rglob` lists every subfolder; the plan lists only the top one.
    Case("find_notes", "nested notes", lambda b: {}, setup=_setup_listing,
         defect="`Path.rglob` lists subfolders too; the plan names only the top folder"),
    Case("find_notes", "empty folder", lambda b: {}),
    # `rmtree` of a folder: the grant for `file delete D` covers everything below D (see monitor.py).
    Case("remove_folder", "folder with files", lambda b: {"name": "tree"}, setup=_setup_folder),
    Case("remove_folder", "empty folder", lambda b: {"name": "tree"}, setup=lambda b: (b / "tree").mkdir()),
    # DEFECT (wasted question): a rename is modelled as read + delete + write, but nothing is read.
    Case("move_note", "same disk", lambda b: {"name": "a"}, setup=_setup_note_a,
         defect="`shutil.move` on one disk is a rename: the planned `file read` of the source never happens"),
    Case("move_note", "another note", lambda b: {"name": "b"}, setup=lambda b: write(b, "b.txt"),
         defect="`shutil.move` on one disk is a rename: the planned `file read` of the source never happens"),
    # DEFECT (wasted question): `os.link` creates a name; the source is not written.
    Case("link_note", "a note", lambda b: {"name": "a"}, setup=_setup_note_a,
         defect="`os.link` does not write its source, but the plan says it does"),
    Case("link_note", "another note", lambda b: {"name": "b"}, setup=lambda b: write(b, "b.txt"),
         defect="`os.link` does not write its source, but the plan says it does"),
    # `/dev/null` is internal for both the analyzer and the monitor (fixed 2026-12-07).
    Case("discard", "some text", lambda b: {"text": "x"}),
    Case("discard", "empty text", lambda b: {"text": ""}),
]


# ----------------------------------------------------------------------------- the machinery
def load_tools(base: pathlib.Path) -> ModuleType:
    """A private copy of `unfurl.examples.tools` whose `BASE` is `base`.

    The shared module is left alone, so other test modules keep the folder they chose.
    """
    with mock.patch.dict(os.environ, {"UNFURL_EXAMPLES_DIR": str(base)}):
        spec = importlib.util.spec_from_file_location("unfurl_examples_tools_under_test", TOOLS_FILE)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    assert pathlib.Path(module.BASE) == base
    return module


def public_functions(module: ModuleType) -> list[str]:
    return [
        name
        for name, value in vars(module).items()
        if inspect.isfunction(value) and value.__module__ == module.__name__ and not name.startswith("_")
    ]
