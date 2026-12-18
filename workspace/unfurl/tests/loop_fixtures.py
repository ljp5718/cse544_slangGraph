"""The user's examples E1-E7 as stand-in analyses, written to loop.md's fourth version.

Each example gives:
- `analyse(known)`: what the real analysis must output for this call, given the results
  performed so far. It is written by hand from the example's code, the way
  `experiments/loop_dryrun/examples.py` wrote the dry run's records, but in the shared
  types of `unfurl.records`;
- `names`: `"@1"` and so on, to the `Where` of each item, as docs/loop-examples.md names them;
- `start`: the `waits` and `hops` of every access and exit before anything is performed;
- `runs`: the calls of docs/loop-examples.md, with the questions and the writes expected
  under the fourth version (decisions 27-37).

What differs from docs/loop-examples.md (implementation-plan.md §2.9 and §12.1):
- every open is asked at the `open` (decision 32): E1 asks 3 questions, then 0; E2 asks 2;
- in E6 the connect and the `UPDATE` are one question (decision 38), and the order-file question comes right after
  the `UPDATE` returns (decision 29);
- E7 reads the script first (Phase B, decision 3): the read is a record of its own, at the exec's site.

What decision 39 (no read-ahead: a read is performed when the tool reaches it) changes:
- E1, the header missing: 2 questions, not 3. The report's question waits on `REPORT_STYLE` (@1), which the tool
  never reads, because the open of the header (@0) fails first;
- E3, the report refused: the report's name is read at line 8 (@3), after the deletes, so its question comes after
  both deletes are performed. The no stops the call with two files deleted;
- E3, b.csv missing: 4 questions, not 5. The tool raises at the second delete, before it reads `REPORT_MODE`.

A value in `world` is what performing the access gives: its snapshot. `Fail(...)` makes it raise.
After a failed access the stand-in analysis stops, as the tool does when it does not catch the error.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field

from unfurl.records import (
    EVERY,
    Access,
    After,
    Analysis,
    Cond,
    Exit,
    Expr,
    Is,
    Known,
    Result,
    Site,
    Where,
)


@dataclass(frozen=True)
class Fail:
    """In `world`: performing this access raises `error`."""

    error: BaseException


def site(file: str, line: int, col: int, width: int = 1) -> Site:
    return Site(file, line, col, line, col + width)


def at(file: str, line: int, col: int, width: int = 1, item: tuple[int, ...] = (), part: int = 0) -> Where:
    return Where(site(file, line, col, width), (), item, part)


def stop_after_failure(items: list, known: Known) -> Analysis:
    """The tool raises at a failed access it does not catch: nothing after it happens."""
    kept = []
    for item in items:
        kept.append(item)
        if isinstance(item, Access) and item.where in known and known[item.where].failed:
            break
    return Analysis(tuple(kept))


def value(known: Known, where: Where) -> object:
    return known[where].value


@dataclass
class Run:
    """One call of an example, as docs/loop-examples.md runs it."""

    title: str
    world: dict[str, object]
    questions: list[str]
    writes: list[str]
    end: str  # "returned" | "refused" | "raised"
    noes: frozenset[str] = frozenset()
    new_session: bool = False


@dataclass
class Example:
    name: str
    tool: str
    names: dict[str, Where]
    analyse: Callable[[Known], Analysis]
    start: dict[str, tuple[frozenset[str], int | None]]
    runs: list[Run] = field(default_factory=list)

    def where(self, name: str) -> Where:
        return self.names[name]

    def name_of(self, where: Where) -> str:
        for name, w in self.names.items():
            if w == where:
                return name
        raise KeyError(where)

    def result(self, world: Mapping[str, object], where: Where) -> Result:
        """What performing the access at `where` gives in `world`."""
        outcome = world[self.name_of(where)]
        if isinstance(outcome, Fail):
            return Result(None, outcome.error)
        return Result(outcome)


# =========================================================================== E1 export_report
# 1  import os
# 2  def export_report(name: str) -> str:
# 3      tpl = open("/srv/templates/header.txt")             # @0 (decision 32: asked at the open)
# 4      style = os.environ.get("REPORT_STYLE", "brief")      # @1
# 5      body = render(name)                                  # pure
# 6      if style == "full":                                  # c1
# 7          body = tpl.read() + body                         # through @0's handle: no record of its own
# 8      with open(f"/srv/reports/{name}.txt", "w") as out:   # @3
# 9          out.write(body)
# 10     return "ok"
F1 = "export_report.py"
E1_NAMES = {
    "@0": at(F1, 3, 10, 40),
    "@1": at(F1, 4, 12, 45),
    "c1": at(F1, 6, 7, 16),
    "@3": at(F1, 8, 9, 43),
    "x": at(F1, 10, 4, 11),
}


def e1_analyse(known: Known) -> Analysis:
    n = E1_NAMES
    items: list = [
        Access(n["@0"], "file::read", Expr.of("/srv/templates/header.txt")),
        Access(n["@1"], "env::read", Expr.of("REPORT_STYLE")),
    ]
    if n["@1"] in known and not known[n["@1"]].failed:
        style = value(known, n["@1"])
        items.append(Cond(n["c1"], Expr.of(style == "full", '@1 == "full"', {n["@1"]})))
        if style == "full":
            if n["@0"] in known and not known[n["@0"]].failed:
                context = Expr.of(f"{value(known, n['@0'])}<report q3>", reads={n["@0"]})
            else:
                context = Expr.wait("<content of @0><report q3>", {n["@0"]})
        else:
            context = Expr.of("<report q3>")
    else:
        items.append(Cond(n["c1"], Expr.wait('@1 == "full"', {n["@1"]})))
        context = Expr.wait("<report q3>, after the content of @0 in full mode", {n["@0"], n["@1"]})
    items.append(Access(n["@3"], "file::write", Expr.of("/srv/reports/q3.txt"), context))
    items.append(Exit(n["x"]))
    return stop_after_failure(items, known)


E1 = Example(
    "e1",
    "export_report",
    E1_NAMES,
    e1_analyse,
    start={"@0": (frozenset(), 0), "@1": (frozenset(), 0), "@3": (frozenset({"@0", "@1"}), 2), "x": (frozenset(), None)},
    runs=[
        Run("REPORT_STYLE=brief, cold", {"@0": "<header>", "@1": "brief", "@3": None},
            ["@0", "@1", "@3"], ["@3"], "returned", new_session=True),
        Run("REPORT_STYLE=full, same session", {"@0": "<header>", "@1": "full", "@3": None},
            [], ["@3"], "returned"),
        # decision 39: @3 waits on @1, which the tool never reads: the open of the header fails first
        Run("the header is missing, new session", {"@0": Fail(FileNotFoundError(2, "No such file")), "@1": "brief", "@3": None},
            ["@0", "@1"], [], "raised", new_session=True),
    ],
)  # fmt: skip


# =========================================================================== E2 summarize
# 1  import os
# 2  def summarize() -> str | None:
# 3      f = open("/srv/app/abc.txt")       # @0 (decision 32: asked at the open)
# 4      debug = os.environ["DEBUG"]        # @1
# 5      if debug == "false":               # c1
# 6          return None                    # x
# 7      return f.read()[:100]              # through @0's handle
F2 = "summarize.py"
E2_NAMES = {
    "@0": at(F2, 3, 8, 29),
    "@1": at(F2, 4, 12, 19),
    "c1": at(F2, 5, 7, 17),
    "x": at(F2, 6, 8, 11),
    "x2": at(F2, 7, 4, 21),
}


def e2_analyse(known: Known) -> Analysis:
    n = E2_NAMES
    items: list = [
        Access(n["@0"], "file::read", Expr.of("/srv/app/abc.txt")),
        Access(n["@1"], "env::read", Expr.of("DEBUG")),
    ]
    if n["@1"] in known and not known[n["@1"]].failed:
        items.append(Cond(n["c1"], Expr.of(value(known, n["@1"]) == "false", '@1 == "false"', {n["@1"]})))
    else:
        items.append(Cond(n["c1"], Expr.wait('@1 == "false"', {n["@1"]})))
    items.append(Exit(n["x"], frozenset({Is(n["c1"], True)})))
    items.append(Exit(n["x2"]))  # reached only when x is not taken: no requirement of its own
    return stop_after_failure(items, known)


E2 = Example(
    "e2",
    "summarize",
    E2_NAMES,
    e2_analyse,
    start={"@0": (frozenset(), 0), "@1": (frozenset(), 0), "x": (frozenset({"@1"}), None),
           "x2": (frozenset({"@1"}), None)},
    runs=[
        Run("DEBUG=false, cold", {"@0": "<text>", "@1": "false"}, ["@0", "@1"], [], "returned", new_session=True),
        Run("DEBUG=true, same session", {"@0": "<text>", "@1": "true"}, [], [], "returned"),
        Run("DEBUG=true, new session", {"@0": "<text>", "@1": "true"}, ["@0", "@1"], [], "returned", new_session=True),
    ],
)


# =========================================================================== E3 cleanup
#  1  import os
#  2  DATA = "/srv/data"
#  4  def cleanup(job_path: str) -> str:
#  5      names = [l.strip() for l in open(job_path) if l.strip()]   # @1
#  6      for name in names:
#  7          os.remove(os.path.join(DATA, name))                     # @2, one per name
#  8      with open(os.environ["REPORT_MODE"], "a") as out:           # @3 the variable, @4 the file
#  9          out.write(f"removed {len(names)} files\n")
# 10      return "done"
F3 = "cleanup.py"
JOB = "/home/alice/jobs/tonight.txt"
E3_NAMES = {
    "@1": at(F3, 5, 36, 14),
    "@2": at(F3, 7, 8, 35, item=(EVERY,)),
    "@2[1]": at(F3, 7, 8, 35, item=(1,)),
    "@2[2]": at(F3, 7, 8, 35, item=(2,)),
    "@3": at(F3, 8, 14, 27),
    "@4": at(F3, 8, 9, 37),
    "x": at(F3, 10, 4, 13),
}


def _job_names(text: str) -> list[str]:
    return [line.strip() for line in str(text).splitlines() if line.strip()]


def e3_analyse(known: Known) -> Analysis:
    n = E3_NAMES
    items: list = [Access(n["@1"], "file::read", Expr.of(JOB))]
    names = None
    if n["@1"] in known and not known[n["@1"]].failed:
        names = _job_names(value(known, n["@1"]))
        for index, name in enumerate(names, 1):
            where = Where(n["@2"].site, (), (index,))
            items.append(Access(where, "file::delete", Expr.of(f"/srv/data/{name}", reads={n["@1"]})))
    else:
        items.append(Access(n["@2"], "file::delete", Expr.wait("/srv/data/<each line of @1>", {n["@1"]})))
    items.append(Access(n["@3"], "env::read", Expr.of("REPORT_MODE")))
    if n["@3"] in known and not known[n["@3"]].failed:
        resource = Expr.of(str(value(known, n["@3"])), reads={n["@3"]})
    else:
        resource = Expr.wait("<value of @3>", {n["@3"]})
    if names is not None:
        context = Expr.of(f"removed {len(names)} files\n", reads={n["@1"]})
    else:
        context = Expr.wait('"removed <number of lines of @1> files"', {n["@1"]})
    items.append(Access(n["@4"], "file::write", resource, context))
    items.append(Exit(n["x"]))
    return stop_after_failure(items, known)


E3_WORLD = {"@1": "a.csv\nb.csv\n", "@2[1]": None, "@2[2]": None, "@3": "/srv/reports/cleanup.txt", "@4": None}
E3_ALL = ["@1", "@3", "@2[1]", "@2[2]", "@4"]

E3 = Example(
    "e3",
    "cleanup",
    E3_NAMES,
    e3_analyse,
    start={"@1": (frozenset(), 0), "@2": (frozenset({"@1"}), 1), "@3": (frozenset(), 0),
           "@4": (frozenset({"@1", "@3"}), 2), "x": (frozenset(), None)},
    runs=[
        Run("every answer yes, cold", E3_WORLD, E3_ALL, ["@2[1]", "@2[2]", "@4"], "returned", new_session=True),
        Run("warm, same session", E3_WORLD, [], ["@2[1]", "@2[2]", "@4"], "returned"),
        # decision 39: @4's name is read at line 8 (@3), after the deletes: the no comes after both are performed
        Run("the report write refused, new session", E3_WORLD, E3_ALL, ["@2[1]", "@2[2]"], "refused",
            noes=frozenset({"@4"}), new_session=True),
        # decision 39: the tool raises at the second delete, before it reads @3: @4 is never asked
        Run("b.csv is missing, new session", {**E3_WORLD, "@2[2]": Fail(FileNotFoundError(2, "No such file"))},
            ["@1", "@3", "@2[1]", "@2[2]"], ["@2[1]"], "raised", new_session=True),
    ],
)  # fmt: skip


# =========================================================================== E4 count_lines
# 1  STATS = "/srv/stats/lines.txt"
# 3  def count_lines(path: str) -> int:
# 4      n = sum(1 for _ in open(path))        # @1
# 5      with open(STATS, "a") as out:         # @2: its data needs n
# 6          out.write(f"{path} {n}\n")
# 7      return n
F4 = "count_lines.py"
NOTES = "/home/alice/notes.txt"
E4_NAMES = {"@1": at(F4, 4, 23, 10), "@2": at(F4, 5, 9, 16), "x": at(F4, 7, 4, 8)}


def e4_analyse(known: Known) -> Analysis:
    n = E4_NAMES
    items: list = [Access(n["@1"], "file::read", Expr.of(NOTES))]
    if n["@1"] in known and not known[n["@1"]].failed:
        count = len(str(value(known, n["@1"])).splitlines())
        context = Expr.of(f"{NOTES} {count}\n", reads={n["@1"]})
    else:
        context = Expr.wait('"/home/alice/notes.txt <number of lines of @1>"', {n["@1"]})
    items.append(Access(n["@2"], "file::write", Expr.of("/srv/stats/lines.txt"), context))
    items.append(Exit(n["x"]))
    return stop_after_failure(items, known)


E4 = Example(
    "e4",
    "count_lines",
    E4_NAMES,
    e4_analyse,
    start={"@1": (frozenset(), 0), "@2": (frozenset({"@1"}), 1), "x": (frozenset(), None)},
    runs=[
        Run("cold", {"@1": "line\n" * 42, "@2": None}, ["@1", "@2"], ["@2"], "returned", new_session=True),
        Run("warm, same session", {"@1": "line\n" * 42, "@2": None}, [], ["@2"], "returned"),
        Run("new session", {"@1": "line\n" * 42, "@2": None}, ["@1", "@2"], ["@2"], "returned", new_session=True),
        Run("the file to count is missing, new session", {"@1": Fail(FileNotFoundError(2, "No such file")), "@2": None},
            ["@1"], [], "raised", new_session=True),
    ],
)  # fmt: skip


# =========================================================================== E5 deploy
#  1  import json, subprocess
#  3  def deploy(env_name: str) -> str:
#  4      allowed = json.load(open("/etc/deploy/allowed.json"))      # @1
#  5      if env_name not in allowed:                                 # c1
#  6          return "refused: unknown environment"                   # x
#  7      subprocess.run(["/usr/local/bin/push", env_name], check=True)  # @2
#  8      with open("/var/log/deploy.log", "a") as log:              # @3
#  9          log.write(f"deployed {env_name}\n")
# 10      return "deployed"
F5 = "deploy.py"
E5_NAMES = {
    "@1": at(F5, 4, 24, 35),
    "c1": at(F5, 5, 7, 24),
    "x": at(F5, 6, 8, 38),
    "@2": at(F5, 7, 4, 62),
    "@3": at(F5, 8, 9, 35),
    "x2": at(F5, 10, 4, 17),
}


def e5_analyse(known: Known) -> Analysis:
    n = E5_NAMES
    items: list = [Access(n["@1"], "file::read", Expr.of("/etc/deploy/allowed.json"))]
    if n["@1"] in known and not known[n["@1"]].failed:
        allowed = json.loads(str(value(known, n["@1"])))
        items.append(Cond(n["c1"], Expr.of("staging" not in allowed, '"staging" not in @1', {n["@1"]})))
    else:
        items.append(Cond(n["c1"], Expr.wait('"staging" not in @1', {n["@1"]})))
    items += [
        Exit(n["x"], frozenset({Is(n["c1"], True)})),
        Access(n["@2"], "proc::exec", Expr.of("/usr/local/bin/push"), Expr.of('["push", "staging"]')),
        Access(n["@3"], "file::write", Expr.of("/var/log/deploy.log"), Expr.of("deployed staging\n")),
        Exit(n["x2"]),
    ]
    return stop_after_failure(items, known)


E5 = Example(
    "e5",
    "deploy",
    E5_NAMES,
    e5_analyse,
    start={"@1": (frozenset(), 0), "x": (frozenset({"@1"}), None), "@2": (frozenset({"@1"}), 1),
           "@3": (frozenset({"@1"}), 1), "x2": (frozenset({"@1"}), None)},
    runs=[
        Run('env_name="staging" is not allowed, cold', {"@1": '["prod"]', "@2": 0, "@3": None},
            ["@1"], [], "returned", new_session=True),
        Run('the file now allows "staging", same session', {"@1": '["prod", "staging"]', "@2": 0, "@3": None},
            ["@2", "@3"], ["@2", "@3"], "returned"),
    ],
)  # fmt: skip


# =========================================================================== E6 reserve
#  1  import json, sqlite3
#  2  DB = "/srv/shop/stock.db"
#  4  def reserve(item: str) -> str:
#  5      con = sqlite3.connect(DB)                                                         # @1
#  6      cur = con.execute("UPDATE stock SET n = n - 1 WHERE id = ? AND n > 0", (item,))   # @2, after @1
#  7      con.commit()
#  8      if cur.rowcount == 1:                                                             # c1
#  9          with open(f"/srv/shop/orders/{item}.json", "w") as f:                         # @3
# 10              json.dump({"item": item}, f)
# 11          return "reserved"                                                             # x
# 12      with open("/srv/shop/backorders.txt", "a") as f:                                  # @4
# 13          f.write(item + "\n")
# 14      return "backordered"
F6 = "reserve.py"
E6_NAMES = {
    "@1": at(F6, 5, 10, 19),
    "@2": at(F6, 6, 10, 75),
    "c1": at(F6, 8, 7, 18),
    "@3": at(F6, 9, 13, 44),
    "x": at(F6, 11, 8, 17),
    "@4": at(F6, 12, 9, 40),
    "x2": at(F6, 14, 4, 20),
}
UPDATE = "UPDATE stock SET n = n - 1 WHERE id = 'sku-7' AND n > 0"


def e6_analyse(known: Known) -> Analysis:
    n = E6_NAMES
    items: list = [
        Access(n["@1"], "db::open", Expr.of("/srv/shop/stock.db")),
        Access(n["@2"], "db::write", Expr.of("/srv/shop/stock.db"), Expr.of(UPDATE), frozenset({After(n["@1"])})),
    ]
    if n["@2"] in known and not known[n["@2"]].failed:
        items.append(Cond(n["c1"], Expr.of(value(known, n["@2"]) == 1, "@2 changed 1 row", {n["@2"]})))
    else:
        items.append(Cond(n["c1"], Expr.wait("@2 changed 1 row", {n["@2"]})))
    items += [
        Access(n["@3"], "file::write", Expr.of("/srv/shop/orders/sku-7.json"), Expr.of('{"item": "sku-7"}'),
               frozenset({Is(n["c1"], True)})),
        Exit(n["x"], frozenset({Is(n["c1"], True)})),
        Access(n["@4"], "file::write", Expr.of("/srv/shop/backorders.txt"), Expr.of("sku-7\n")),
        Exit(n["x2"]),
    ]
    return stop_after_failure(items, known)


E6 = Example(
    "e6",
    "reserve",
    E6_NAMES,
    e6_analyse,
    start={"@1": (frozenset(), 0), "@2": (frozenset(), 0), "@3": (frozenset({"@2"}), 1),
           "x": (frozenset({"@2"}), None), "@4": (frozenset({"@2"}), 1), "x2": (frozenset({"@2"}), None)},
    runs=[
        Run("the UPDATE changes 1 row, cold", {"@1": None, "@2": 1, "@3": None, "@4": None},
            ["@1", "@2", "@3"], ["@1", "@2", "@3"], "returned", new_session=True),
        Run("out of stock: the UPDATE changes 0 rows, same session", {"@1": None, "@2": 0, "@3": None, "@4": None},
            ["@4"], ["@1", "@2", "@4"], "returned"),
        Run("a no to the order file, new session", {"@1": None, "@2": 1, "@3": None, "@4": None},
            ["@1", "@2", "@3"], ["@1", "@2"], "refused", noes=frozenset({"@3"}), new_session=True),
        Run("the database cannot be opened, new session",
            {"@1": Fail(PermissionError(13, "Permission denied")), "@2": 1, "@3": None, "@4": None},
            ["@1", "@2"], [], "raised", new_session=True),
    ],
)  # fmt: skip


# =========================================================================== E7 run_hook (Phase B: the script is read first)
# 1  import os, subprocess
# 3  def run_hook() -> str:
# 4      script = os.environ["HOOK_SCRIPT"]                    # @1
# 5      subprocess.run(["/bin/sh", script], check=True)       # @2 read the script (part 0), @3 run it (part 1)
# 6      return "ok"
# Decision 3: code in a file is read with permission first, then analysed. The stand-in world gives a script with
# no access of its own (`echo`), so the script adds no record here; tests/test_programs_in_tools.py runs the
# real `nightly.sh` with its four records.
F7 = "run_hook.py"
E7_NAMES = {"@1": at(F7, 4, 13, 25), "@2": at(F7, 5, 4, 48), "@3": at(F7, 5, 4, 48, part=1), "x": at(F7, 6, 4, 11)}


def e7_analyse(known: Known) -> Analysis:
    n = E7_NAMES
    items: list = [Access(n["@1"], "env::read", Expr.of("HOOK_SCRIPT"))]
    if n["@1"] in known and not known[n["@1"]].failed:
        script = str(value(known, n["@1"]))
        items.append(Access(n["@2"], "file::read", Expr.of(script, reads={n["@1"]})))
        if n["@2"] in known and not known[n["@2"]].failed:
            context = Expr.of(f'["/bin/sh", "{script}"], run from the pinned copy', reads={n["@1"], n["@2"]})
        else:
            context = Expr.wait(f'["/bin/sh", "{script}"], run from the pinned copy of <the read @2>', {n["@1"], n["@2"]})
    else:
        items.append(Access(n["@2"], "file::read", Expr.wait("<value of @1>", {n["@1"]})))
        context = Expr.wait('["/bin/sh", <value of @1>], run from the pinned copy', {n["@1"], n["@2"]})
    items.append(Access(n["@3"], "proc::exec", Expr.of("/bin/sh"), context))
    items.append(Exit(n["x"]))
    return stop_after_failure(items, known)


E7_WORLD = {"@1": "/srv/hooks/nightly.sh", "@2": "echo hello\n", "@3": 0}

E7 = Example(
    "e7",
    "run_hook",
    E7_NAMES,
    e7_analyse,
    start={"@1": (frozenset(), 0), "@2": (frozenset({"@1"}), 1), "@3": (frozenset({"@1", "@2"}), 2),
           "x": (frozenset(), None)},
    runs=[
        Run("cold", E7_WORLD, ["@1", "@2", "@3"], ["@3"], "returned", new_session=True),
        Run("warm, same session", E7_WORLD, [], ["@3"], "returned"),
    ],
)


EXAMPLES: dict[str, Example] = {e.name: e for e in (E1, E2, E3, E4, E5, E6, E7)}
