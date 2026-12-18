"""Small tools for the property and failure tests of the loop (docs/implementation-plan.md §12.2, §12.3).

Nothing here is a test. The module holds:

- `CASES`: the examples E1-E7 as cases a test can run, each with the folder it needs and the environment it reads;
- extra tools (a `try`/`except` that logs, a `try`/`finally` that deletes, a tool that catches everything, five
  records, a database tool) with every path under this module's `ROOT`;
- `run_engine` and `run_plain`: one call through the engine, and the tool alone, each inside the monitor in
  recording mode, in a temporary folder;
- `snapshot`: the final state of a folder, for comparing two runs.

Every path is under a temporary folder made by `make_root`, which the test removes. The environment variables the
tools read are set for the length of one run only.
"""

from __future__ import annotations

import contextlib
import contextvars
import json
import os
import shutil
import sqlite3
import stat
import tempfile
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field

_CARGO = os.path.expanduser("~/.cargo/bin")
if shutil.which("cedar") is None and os.path.exists(os.path.join(_CARGO, "cedar")):
    os.environ["PATH"] = _CARGO + os.pathsep + os.environ.get("PATH", "")

from unfurl.answer import AlwaysYes, Scripted  # noqa: E402
from unfurl.decide import Options  # noqa: E402
from unfurl.engine import Call, Outcome  # noqa: E402
from unfurl.examples import loop_tools_live as live  # noqa: E402
from unfurl.judge import Judge  # noqa: E402
from unfurl.monitor import Monitor, Observed  # noqa: E402
from unfurl.records import Access, Answer, Caller, Question, is_read  # noqa: E402
from unfurl.session import SessionStore  # noqa: E402
from unfurl.vocab import Op  # noqa: E402

__all__ = [
    "ROOT", "under", "Case", "Observed", "Op", "CASES", "EXTRA", "Run", "Plain", "make_root", "using", "run_engine", "run_plain",
    "snapshot", "relative", "Worlds", "write_file", "no_at", "all_cases", "key", "engine_writes", "relevant", "tool_line",
]  # fmt: skip

#: Sessions `run_engine` made for itself, for `Worlds.close` to end.
_OPENED: list[SessionStore] = []

#: Where the extra tools' folders live. Set by `using`.
ROOT = "/"

ENV_KEYS = ("REPORT_STYLE", "DEBUG", "REPORT_MODE", "HOOK_SCRIPT")
WHO = Caller("alice", session="s-props")


def under(*parts: str) -> str:
    """A path under `ROOT`."""
    return os.path.join(ROOT, *parts)


# ---------------------------------------------------------------------------------------- the extra tools
def cleanup_logged(job_path: str) -> str:
    """E3 with the deletes inside `try`/`except FileNotFoundError` that writes a log line."""
    with open(job_path) as job:
        names = [line.strip() for line in job if line.strip()]
    for name in names:
        try:
            os.remove(under("srv/data", name))
        except FileNotFoundError:
            with open(under("var/log/cleanup.log"), "a") as log:
                log.write(f"missing {name}\n")
    with open(os.environ["REPORT_MODE"], "a") as out:
        out.write(f"removed {len(names)} files\n")
    return "done"


def locked_reserve(item: str) -> str:
    """E6 inside `try`/`finally`: the `finally` deletes the lock file."""
    try:
        con = sqlite3.connect(under("srv/shop/stock.db"))
        cur = con.execute("UPDATE stock SET n = n - 1 WHERE id = ? AND n > 0", (item,))
        con.commit()
        if cur.rowcount == 1:
            with open(under(f"srv/shop/orders/{item}.json"), "w") as f:
                json.dump({"item": item}, f)
        con.close()
        return "reserved"
    finally:
        os.remove(under("srv/shop/lock"))


def reserve_catching_exception(item: str) -> str:
    """E6 where every step sits in `except Exception: pass` and the tool carries on to the end and returns a value.

    The question about the order file is asked inside the stop of the `UPDATE`, so a no is raised inside the first `try`.
    """
    con = None
    try:
        con = sqlite3.connect(under("srv/shop/stock.db"))
        cur = con.execute("UPDATE stock SET n = n - 1 WHERE id = ? AND n > 0", (item,))
        con.commit()
        if cur.rowcount == 1:
            with open(under(f"srv/shop/orders/{item}.json"), "w") as f:
                json.dump({"item": item}, f)
    except Exception:  # noqa: BLE001, S110
        pass
    try:
        os.remove(under("srv/shop/stale"))
    except Exception:  # noqa: BLE001, S110
        pass
    try:
        with open(under("srv/shop/audit.txt"), "a") as f:
            f.write(item + "\n")
    except Exception:  # noqa: BLE001, S110
        pass
    return "reserved"


def reserve_catching_everything(item: str) -> str:
    """E6 where every step sits in `except BaseException: pass` and the tool carries on to the end and returns a value.

    The question about the order file is asked inside the stop of the `UPDATE`, so a no is raised inside the first `try`.
    """
    con = None
    try:
        con = sqlite3.connect(under("srv/shop/stock.db"))
        cur = con.execute("UPDATE stock SET n = n - 1 WHERE id = ? AND n > 0", (item,))
        con.commit()
        if cur.rowcount == 1:
            with open(under(f"srv/shop/orders/{item}.json"), "w") as f:
                json.dump({"item": item}, f)
    except BaseException:  # noqa: BLE001, S110
        pass
    try:
        os.remove(under("srv/shop/stale"))
    except BaseException:  # noqa: BLE001, S110
        pass
    try:
        with open(under("srv/shop/audit.txt"), "a") as f:
            f.write(item + "\n")
    except BaseException:  # noqa: BLE001, S110
        pass
    return "reserved"


def five_records(name: str) -> str:
    """Five records, each with its own object: read the input, write a file, append a log, delete a scratch file, write a marker."""
    with open(under("srv/five/in.txt")) as source:
        text = source.read()
    with open(under("srv/five/out.txt"), "w") as out:
        out.write(text + name)
    with open(under("srv/five/log.txt"), "a") as log:
        log.write(name + "\n")
    os.remove(under("srv/five/scratch.txt"))
    with open(under("srv/five/done.txt"), "w") as marker:
        marker.write("done\n")
    return "ok"


# ---------------------------------------------------------------------------------------- the world
def write_file(root: str, relative_path: str, text: str = "", mode: int | None = None) -> str:
    """Create `root/relative_path` (and its folders) with `text`; returns the path."""
    path = os.path.join(root, relative_path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as handle:
        handle.write(text)
    if mode is not None:
        os.chmod(path, mode)
    return path


def make_root() -> str:
    """A fresh temporary folder, as a real path. The caller removes it."""
    return os.path.realpath(tempfile.mkdtemp(prefix="unfurl-props-"))


def _stock_db(root: str, rows: Mapping[str, int]) -> None:
    os.makedirs(os.path.join(root, "srv/shop/orders"), exist_ok=True)
    con = sqlite3.connect(os.path.join(root, "srv/shop/stock.db"))
    con.execute("CREATE TABLE stock (id TEXT PRIMARY KEY, n INTEGER)")
    con.executemany("INSERT INTO stock VALUES (?, ?)", sorted(rows.items()))
    con.commit()
    con.close()


def _build_e1(root: str) -> None:
    write_file(root, "srv/templates/header.txt", "HEADER\n")
    os.makedirs(os.path.join(root, "srv/reports"))


def _build_e2(root: str) -> None:
    write_file(root, "srv/app/abc.txt", "alpha\nbeta\n")


def _build_e3(root: str) -> None:
    write_file(root, "job.txt", "a.csv\nb.csv\n")
    write_file(root, "srv/data/a.csv", "1\n")
    write_file(root, "srv/data/b.csv", "2\n")
    os.makedirs(os.path.join(root, "var/log"), exist_ok=True)


def _build_e4(root: str) -> None:
    write_file(root, "srv/in.txt", "one\ntwo\nthree\n")
    os.makedirs(os.path.join(root, "srv/stats"))


def _build_e5(root: str) -> None:
    write_file(root, "etc/deploy/allowed.json", json.dumps(["prod", "stage"]))
    mark = os.path.join(root, "var/push.marks")
    script = write_file(root, "usr/local/bin/push", f'#!/bin/sh\necho "$1" >> "{mark}"\n')
    os.chmod(script, os.stat(script).st_mode | stat.S_IXUSR)
    os.makedirs(os.path.join(root, "var/log"), exist_ok=True)


def _build_e6(root: str) -> None:
    _stock_db(root, {"widget": 2, "gadget": 0})


def _build_e7(root: str) -> None:
    mark = os.path.join(root, "var/hook.marks")
    write_file(root, "hook.sh", f'echo hook >> "{mark}"\n')
    os.makedirs(os.path.join(root, "var"), exist_ok=True)


def _build_logged(root: str) -> None:
    write_file(root, "job.txt", "a.csv\nb.csv\n")
    write_file(root, "srv/data/a.csv", "1\n")  # `b.csv` is missing
    os.makedirs(os.path.join(root, "var/log"))


def _build_locked(root: str) -> None:
    _stock_db(root, {"widget": 2, "gadget": 0})
    write_file(root, "srv/shop/lock", "locked\n")


def _build_swallow(root: str) -> None:
    _stock_db(root, {"widget": 2, "gadget": 0})
    write_file(root, "srv/shop/stale", "old\n")


def _build_five(root: str) -> None:
    write_file(root, "srv/five/in.txt", "data\n")
    write_file(root, "srv/five/scratch.txt", "scratch\n")
    write_file(root, "srv/five/log.txt", "")


@dataclass(frozen=True)
class Case:
    """One tool, one set of arguments, one world."""

    name: str
    fn: Callable
    args: Callable[[str], dict]
    build: Callable[[str], None]
    env: Callable[[str], dict] = field(default=lambda root: {})
    #: What the case's own checks need to know (P6). Paths are relative to the root.
    #: `deletes`: files the tool removes. `files`: files the tool writes or appends to (from an empty or absent
    #: file) with their whole text, `{root}` standing for the folder: the text shows each line appears once.
    #: `stock`: the rows the database ends with, as (id, n) pairs, when the case has one.
    deletes: tuple[str, ...] = ()
    files: tuple[tuple[str, str], ...] = ()
    stock: tuple[tuple[str, int], ...] | None = None
    #: The questions (numbered from 1) that are asked after the first write, when every answer is yes (P4): the ones
    #: that wait on a write, or on a read the tool makes after a write (nothing is read ahead, decision 39).
    after_write: tuple[int, ...] = ()


def _e3_env(root: str) -> dict:
    return {"REPORT_MODE": os.path.join(root, "var/report.txt")}


_STOCK_AFTER = (("gadget", 0), ("widget", 1))
_STOCK_BEFORE = (("gadget", 0), ("widget", 2))

CASES: tuple[Case, ...] = (
    Case(
        "e1_brief",
        live.export_report,
        lambda r: {"name": "q1"},
        _build_e1,
        lambda r: {"REPORT_STYLE": "brief"},
        files=(("srv/reports/q1.txt", "<report q1>"),),
    ),
    Case(
        "e1_full",
        live.export_report,
        lambda r: {"name": "q1"},
        _build_e1,
        lambda r: {"REPORT_STYLE": "full"},
        files=(("srv/reports/q1.txt", "HEADER\n<report q1>"),),
    ),
    Case("e2_true", live.summarize, lambda r: {}, _build_e2, lambda r: {"DEBUG": "true"}),
    Case("e2_false", live.summarize, lambda r: {}, _build_e2, lambda r: {"DEBUG": "false"}),
    Case(
        "e3",
        live.cleanup,
        lambda r: {"job_path": os.path.join(r, "job.txt")},
        _build_e3,
        _e3_env,
        deletes=("srv/data/a.csv", "srv/data/b.csv"),
        files=(("var/report.txt", "removed 2 files\n"),),
        # decision 39: the report's name (`REPORT_MODE`) is read after the deletes, so its question comes after them
        after_write=(5,),
    ),
    Case(
        "e4",
        live.count_lines,
        lambda r: {"path": os.path.join(r, "srv/in.txt")},
        _build_e4,
        files=(("srv/stats/lines.txt", "{root}/srv/in.txt 3\n"),),
    ),
    Case(
        "e5_allowed",
        live.deploy,
        lambda r: {"env_name": "prod"},
        _build_e5,
        files=(("var/log/deploy.log", "deployed prod\n"), ("var/push.marks", "prod\n")),
    ),
    Case("e5_unknown", live.deploy, lambda r: {"env_name": "dev"}, _build_e5),
    Case(
        "e6_in_stock",
        live.reserve,
        lambda r: {"item": "widget"},
        _build_e6,
        files=(("srv/shop/orders/widget.json", '{"item": "widget"}'),),
        stock=_STOCK_AFTER,
        after_write=(2,),
    ),
    Case(
        "e6_out_of_stock",
        live.reserve,
        lambda r: {"item": "gadget"},
        _build_e6,
        files=(("srv/shop/backorders.txt", "gadget\n"),),
        stock=_STOCK_BEFORE,
        after_write=(2,),
    ),
    Case(
        "e7",
        live.run_hook,
        lambda r: {},
        _build_e7,
        lambda r: {"HOOK_SCRIPT": os.path.join(r, "hook.sh")},
        files=(("var/hook.marks", "hook\n"),),
    ),
)

#: Tools of the same shapes, added for the properties.
EXTRA: tuple[Case, ...] = (
    Case(
        "five_records",
        five_records,
        lambda r: {"name": "n1"},
        _build_five,
        deletes=("srv/five/scratch.txt",),
        files=(("srv/five/out.txt", "data\nn1"), ("srv/five/log.txt", "n1\n"), ("srv/five/done.txt", "done\n")),
    ),
    Case(
        "locked_reserve",
        locked_reserve,
        lambda r: {"item": "widget"},
        _build_locked,
        deletes=("srv/shop/lock",),
        files=(("srv/shop/orders/widget.json", '{"item": "widget"}'),),
        stock=_STOCK_AFTER,
        after_write=(3,),
    ),
    Case(
        "cleanup_logged",
        cleanup_logged,
        lambda r: {"job_path": os.path.join(r, "job.txt")},
        _build_e3,
        _e3_env,
        deletes=("srv/data/a.csv", "srv/data/b.csv"),
        files=(("var/report.txt", "removed 2 files\n"),),
        # decision 39: the report's name (`REPORT_MODE`) is read after the deletes, so its question comes after them
        after_write=(5,),
    ),
)


def all_cases() -> tuple[Case, ...]:
    return CASES + EXTRA


# ---------------------------------------------------------------------------------------- running
@contextlib.contextmanager
def using(root: str, env: Mapping[str, str] | None = None) -> Iterator[None]:
    """Point the tools at `root` and set their environment variables; put everything back after."""
    global ROOT
    saved = (ROOT, live.ROOT, {k: os.environ.get(k) for k in ENV_KEYS})
    ROOT = live.ROOT = root
    for key in ENV_KEYS:
        os.environ.pop(key, None)
    os.environ.update(env or {})
    try:
        yield
    finally:
        ROOT, live.ROOT = saved[0], saved[1]
        for key, value in saved[2].items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def relative(text: str, root: str) -> str:
    """`text` with the folder `root` replaced by `<ROOT>`, so that two runs in two folders can be compared."""
    return text.replace(root, "<ROOT>")


def _outside_context(fn: Callable, *args, **kwargs):
    """Call `fn` in an empty context: the monitor is not active there, so the judge's `cedar` and the session's own files
    are not counted as the tool's accesses."""
    return contextvars.Context().run(fn, *args, **kwargs)


class _QuietJudge:
    """The real judge, run outside the monitor."""

    def __init__(self, judge: Judge) -> None:
        self._judge = judge

    def __getattr__(self, name: str):
        target = getattr(self._judge, name)
        if not callable(target):
            return target
        return lambda *a, **k: _outside_context(target, *a, **k)


class _QuietStore:
    """The real session store, used outside the monitor: its own files are not the tool's accesses."""

    def __init__(self, store: SessionStore) -> None:
        self._store = store

    def __getattr__(self, name: str):
        target = getattr(self._store, name)
        if not callable(target):
            return target
        return lambda *a, **k: _outside_context(target, *a, **k)


class _MarkingAnswerer:
    """Marks every yes in the monitor's list, so that the order of events can be read, and counts the writes the tool
    had performed when each question was asked."""

    def __init__(self, inner: object, run: "Run") -> None:
        self.inner = inner
        self.run = run
        self.call: Call | None = None

    def ask(self, question: Question) -> Answer:
        performed = self.call.execution.performed if self.call is not None else []
        self.run.performed_before.append(len(performed))
        self.run.writes_before.append(
            sum(1 for access, result, _by in performed if not is_read(access.action) and not result.failed)
        )
        answer = self.inner.ask(question)  # type: ignore[attr-defined]
        self.run.asked.append(question)
        if self.run.monitor_run is not None:
            for access in question.accesses:
                word = "yes" if answer.yes else "no"
                self.run.monitor_run.observed.append(  # type: ignore[attr-defined]
                    Observed(None, f"{word} {access.action} {access.resource.value}", True, False)
                )
        return answer


@dataclass
class Run:
    """One call of the engine."""

    root: str
    outcome: Outcome
    store: SessionStore
    observed: list[Observed]
    asked: list[Question]
    #: For each question, the number of writes performed when it was asked.
    writes_before: list[int] = field(default_factory=list)
    #: For each question, the number of accesses of any kind performed when it was asked.
    performed_before: list[int] = field(default_factory=list)
    monitor_run: object = None


@dataclass
class Plain:
    """One run of the tool alone."""

    root: str
    value: object
    error: BaseException | None
    observed: list[Observed]


def run_engine(
    case: Case,
    root: str,
    *,
    answerer: object | None = None,
    store: SessionStore | None = None,
    judge: Judge | None = None,
    options: Options | None = None,
    monitored: bool = True,
    fn: Callable | None = None,
    args: Mapping[str, object] | None = None,
) -> Run:
    """One call of the case through the engine, in `root` (which `case.build` has filled), inside the monitor.

    The monitor only records (`enforce=False`). The judge and the store are called outside it. A yes is marked in the
    monitor's list: an `Observed` with no operation and the event `yes <action> <resource>`.
    """
    if store is None:
        store = SessionStore()
        _OPENED.append(store)  # ended by `Worlds.close`
    run = Run(root, None, store, [], [])  # type: ignore[arg-type]
    answers = _MarkingAnswerer(answerer if answerer is not None else AlwaysYes(), run)
    arguments = dict(args) if args is not None else case.args(root)
    call = Call(
        fn or case.fn,
        arguments,
        who=WHO,
        judge=_QuietJudge(judge if judge is not None else Judge()),
        answerer=answers,
        store=_QuietStore(store),
        options=options,
    )
    answers.call = call

    def go() -> None:
        if call.begin():  # exactly what `call_tool` does
            call.run()

    with using(root, case.env(root)):
        if monitored:
            with Monitor().activate((), enforce=False) as monitor_run:
                run.monitor_run = monitor_run
                go()
            run.observed = list(monitor_run.observed)
        else:
            go()
    run.outcome = call.outcome
    return run


def run_plain(case: Case, root: str, fn: Callable | None = None, args: Mapping[str, object] | None = None) -> Plain:
    """The tool alone, no engine, inside the monitor in recording mode, in `root`.

    The monitor cannot see a SQL statement (sqlite's own code does the work), so every connection made during the run
    is traced and each `UPDATE`, `INSERT` or `DELETE` is put into the monitor's list, in its place, as a `db::write`.
    """
    arguments = dict(args) if args is not None else case.args(root)
    value = error = None
    real_connect = sqlite3.connect
    holder: list[object] = []

    def traced_connect(database, *a, **k):  # noqa: ANN001, ANN202
        con = real_connect(database, *a, **k)

        def trace(text: str) -> None:
            if holder and text.split(None, 1)[0].upper() in ("UPDATE", "INSERT", "DELETE"):
                holder[0].observed.append(Observed(Op("db", "write", str(database)), "sql", True, False))  # type: ignore[attr-defined]

        con.set_trace_callback(trace)
        return con

    with using(root, case.env(root)):
        sqlite3.connect = traced_connect  # type: ignore[assignment]
        try:
            with Monitor().activate((), enforce=False) as monitor_run:
                holder.append(monitor_run)
                try:
                    value = (fn or case.fn)(**arguments)
                except Exception as exc:  # noqa: BLE001 - the tool's own error
                    error = exc
        finally:
            sqlite3.connect = real_connect  # type: ignore[assignment]
    return Plain(root, value, error, list(monitor_run.observed))


def no_at(index: int) -> Scripted:
    """A `Scripted` answerer that says no to the `index`-th question (from 1) and yes to every other."""
    count = [0]

    def decide(question: Question) -> bool:
        count[0] += 1
        return count[0] == index

    return Scripted(decide)


# ---------------------------------------------------------------------------------------- what is on disk
def snapshot(root: str) -> dict[str, object]:
    """Every file under `root` by relative path with its text; a `.db` file by its rows."""
    out: dict[str, object] = {}
    for folder, dirs, files in os.walk(root):
        dirs.sort()
        rel = os.path.relpath(folder, root)
        out[rel + "/"] = "dir"
        for name in sorted(files):
            path = os.path.join(folder, name)
            key = os.path.relpath(path, root)
            if name.endswith("-journal"):
                continue  # a refused call leaves its open transaction's journal until the connection is collected
            if name.endswith(".db"):
                con = sqlite3.connect(path)
                try:
                    out[key] = sorted(con.execute("SELECT id, n FROM stock").fetchall())
                finally:
                    con.close()
            else:
                with open(path, "rb") as handle:
                    out[key] = handle.read().replace(root.encode(), b"<ROOT>")
    return out


def wrote(observed: list[Observed], root: str) -> list[tuple[str, str]]:
    """The writes a plain run made, in order, as (action, resource) with `<ROOT>` for the folder: the observed events
    that are not reads, not internal, and not the environment, on files and databases under `root` or on programs."""
    out: list[tuple[str, str]] = []
    for item in observed:
        if item.op is None or item.internal:
            continue
        action = f"{item.op.cls}::{item.op.op}"
        if is_read(action) or item.op.cls == "env":
            continue
        if item.op.cls in ("file", "db") and not item.op.obj.startswith(root):
            continue
        out.append((action, relative(item.op.obj, root)))
    return out


# ---------------------------------------------------------------------------------------- reading a run
def key(access: Access, root: str) -> tuple[str, str]:
    """An access as (action, resource), with `<ROOT>` for the folder."""
    return (access.action, relative(str(access.resource.value), root))


def engine_writes(outcome: Outcome, root: str) -> list[tuple[str, str]]:
    """The writes the engine's call performed, in order."""
    return [key(access, root) for access in outcome.writes]


def relevant(op: Op, root: str) -> bool:
    """Whether an observed operation is one of the tool's own resources: a file or database under `root`, one of the
    environment variables the examples read, a program, or the network. The rest is the engine's own work (it reads the
    tool's source to analyse it) or the Python runtime's."""
    if op.cls in ("file", "db"):
        return op.obj.startswith(root)
    if op.cls == "env":
        return op.obj in ENV_KEYS
    return op.cls in ("proc", "net", "socket")


def tool_line(error: BaseException | None, filename: str) -> int | None:
    """The line, in the file `filename`, of the innermost frame of an error's traceback that lies in that file."""
    import traceback

    if error is None:
        return None
    frames = [f for f in traceback.extract_tb(error.__traceback__) if os.path.realpath(f.filename) == os.path.realpath(filename)]
    return frames[-1].lineno if frames else None


class Worlds:
    """The folders of one test module, and the runs made in them. `close` removes every folder and ends every session."""

    def __init__(self) -> None:
        self.base = make_root()
        self._count = 0
        self._runs: dict[tuple[str, int], Run] = {}
        self._plain: dict[str, Plain] = {}
        self._stores: list[SessionStore] = []

    def fresh(self, name: str, case: Case | None = None, build: Callable[[str], None] | None = None) -> str:
        """A new folder, built by the case (or by `build`)."""
        self._count += 1
        root = os.path.join(self.base, f"{self._count:03d}-{name}")
        os.makedirs(root)
        (build or (case.build if case else lambda r: None))(root)
        return root

    def keep(self, store: SessionStore) -> SessionStore:
        self._stores.append(store)
        return store

    def engine(self, case: Case, no: int = 0) -> Run:
        """The case run through the engine once in a fresh folder: every answer yes (`no == 0`), or a no at the
        `no`-th question. The run is remembered, and the folder's final state is kept in `run.snapshot`."""
        found = self._runs.get((case.name, no))
        if found is None:
            root = self.fresh(f"{case.name}-engine-{no}", case)
            found = run_engine(case, root, answerer=no_at(no) if no else None, store=self.keep(SessionStore()))
            found.snapshot = snapshot(root)  # type: ignore[attr-defined]
            self._runs[(case.name, no)] = found
        return found

    def plain(self, case: Case) -> Plain:
        """The tool alone in a fresh copy of the case's folder, in the monitor; `plain.snapshot` is its final state."""
        found = self._plain.get(case.name)
        if found is None:
            root = self.fresh(f"{case.name}-plain", case)
            found = run_plain(case, root)
            found.snapshot = snapshot(root)  # type: ignore[attr-defined]
            self._plain[case.name] = found
        return found

    def close(self) -> None:
        for store in [*self._stores, *_OPENED]:
            store.end()
        _OPENED.clear()
        shutil.rmtree(self.base, ignore_errors=True)
