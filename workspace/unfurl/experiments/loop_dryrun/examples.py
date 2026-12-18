"""The user's ordering examples, as access records, run through the algorithm (algorithm.py).

Run: python3 -I workspace/unfurl/experiments/loop_dryrun/examples.py [name ...]
Each example writes its stored manifest lines and permits under out/<tool>/.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from algorithm import C, D, Rec, Run, Store, always_yes, scripted  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "out")
USER = "alice"


def store_for(tool: str, fresh: bool) -> Store:
    root = os.path.join(OUT, tool)
    if fresh:
        shutil.rmtree(root, ignore_errors=True)
    os.makedirs(root, exist_ok=True)
    return Store(root)


def go(title: str, tool: str, records, world, *, session="s-0001", answer=always_yes, fresh=False,
       naive=False, discover=None) -> None:
    run = Run(tool, USER, session, records(), world, answer, store_for(tool, fresh), naive=naive, discover=discover)
    run.run()
    print(f"\n### {title}\n")
    print("\n".join(run.out))


# ---------------------------------------------------------------- E1 (2026-12-05)
def e1_records():
    # Decision 32: the read-only open is asked at the `open` (line 3); the read through its handle (line 7) has no
    # record of its own.
    return [
        Rec("@0", "export_report.py:3", "file::read", C("/srv/templates/header.txt"), pos=3,
            note="asked at the open (decision 32)"),
        Rec("@1", "export_report.py:4", "env::read", C("REPORT_STYLE"), pos=4),
        Rec("@3", "export_report.py:8", "file::write", C("/srv/reports/q3.txt"), pos=8,
            context=D("<report q3>, after the content of @0 in full mode", ["@0", "@1"],
                      lambda K: (K["@0"] if K["@1"] == "full" else "") + "<report q3>")),
    ]


def e1():
    world = {"@0": "<header>", "@1": "brief", "@3": True}
    go("E1, REPORT_STYLE=brief: cold run", "export_report", e1_records, world, fresh=True)
    go("E1, REPORT_STYLE=full: same session", "export_report", e1_records, {**world, "@1": "full"})


# ---------------------------------------------------------------- E2 (2026-12-07), the Python version
def e2_records():
    # Decision 32: the read-only open is asked at the `open` (line 3); the read through it (line 7) has no record.
    return [
        Rec("@0", "summarize.py:3", "file::read", C("/srv/app/abc.txt"), pos=3,
            note="asked at the open (decision 32)"),
        Rec("@1", "summarize.py:4", "env::read", C("DEBUG"), pos=4),
        Rec("@x", "summarize.py:6", "exit", C("return None"), pos=6,
            when=D('@1 == "false"', ["@1"], lambda K: K["@1"] == "false")),
    ]


def e2():
    go("E2, DEBUG=false", "summarize", e2_records, {"@0": "<text>", "@1": "false"}, fresh=True)
    go("E2, DEBUG=true (same session)", "summarize", e2_records, {"@0": "<text>", "@1": "true"})
    go("E2, DEBUG=true (new session)", "summarize", e2_records, {"@0": "<text>", "@1": "true"}, session="s-0002")


# ---------------------------------------------------------------- E3 (2026-12-07): open(env["REPORT_MODE"])
def e3_records():
    return [
        Rec("@1", "cleanup.py:5", "file::read", C("/home/alice/jobs/tonight.txt"), pos=5),
        Rec("@2", "cleanup.py:7", "file::delete", D("/srv/data/<each line of @1>", ["@1"], lambda K: None), pos=7,
            each=("@1", lambda K: K["@1"],
                  lambda i, name: Rec(f"@2[{i}]", "cleanup.py:7", "file::delete", C(f"/srv/data/{name}")))),
        Rec("@3", "cleanup.py:8", "env::read", C("REPORT_MODE"), pos=8),
        Rec("@4", "cleanup.py:8", "file::write", D("<value of @3>", ["@3"], lambda K: K["@3"]), pos=8.5,
            context=D('"removed <number of lines of @1> files"', ["@1"], lambda K: f"removed {len(K['@1'])} files")),
    ]


E3_WORLD = {"@1": ["a.csv", "b.csv"], "@2[1]": True, "@2[2]": True, "@3": "/srv/reports/cleanup.txt", "@4": True}


def e3():
    go("E3, every answer yes", "cleanup", e3_records, E3_WORLD, fresh=True)
    go("E3, warm: same session", "cleanup", e3_records, E3_WORLD)
    go("E3, the report write refused (new session)", "cleanup", e3_records, E3_WORLD, session="s-0002",
       answer=scripted({"@4"}))
    go("E3, the second delete refused (new session)", "cleanup", e3_records, E3_WORLD, session="s-0003",
       answer=scripted({"@2[2]"}))
    go("E3, the second delete refused, without the ordering (each access asked when the tool reaches it)",
       "cleanup", e3_records, E3_WORLD, session="s-0004", answer=scripted({"@2[2]"}), naive=True)


# ---------------------------------------------------------------- E4 (2026-12-07): data that depends on len(names)
def e4_records():
    return [
        Rec("@1", "count_lines.py:4", "file::read", C("/home/alice/notes.txt"), pos=4),
        Rec("@2", "count_lines.py:5", "file::write", C("/srv/stats/lines.txt"), pos=5,
            context=D('"/home/alice/notes.txt <number of lines of @1>"', ["@1"],
                      lambda K: f"/home/alice/notes.txt {K['@1']}")),
    ]


def e4():
    world = {"@1": 42, "@2": True}
    go("E4, cold run", "count_lines", e4_records, world, fresh=True)
    go("E4, warm: same session", "count_lines", e4_records, world)
    go("E4, a new session asks again", "count_lines", e4_records, world, session="s-0002")


# ---------------------------------------------------------------- E5 (2026-12-07): stop before asking more
def e5_records():
    return [
        Rec("@1", "deploy.py:4", "file::read", C("/etc/deploy/allowed.json"), pos=4),
        Rec("@x", "deploy.py:6", "exit", C('return "refused: unknown environment"'), pos=6,
            when=D('"staging" not in @1', ["@1"], lambda K: "staging" not in K["@1"])),
        Rec("@2", "deploy.py:7", "proc::exec", C("/usr/local/bin/push"), context=C('["push", "staging"]'), pos=7),
        Rec("@3", "deploy.py:8", "file::write", C("/var/log/deploy.log"), context=C('"deployed staging"'), pos=8),
    ]


def e5():
    world = {"@1": ["prod"], "@2": 0, "@3": True}
    go('E5, env_name="staging" is not allowed', "deploy", e5_records, world, fresh=True)
    go('E5, the file now allows "staging" (same session)', "deploy", e5_records, {**world, "@1": ["prod", "staging"]})


# ---------------------------------------------------------------- E6 (2026-12-07/08): the next step depends on a write's success
def e6_records():
    changed = D("@2 changed 1 row", ["@2"], lambda K: K["@2"] == 1)
    return [
        Rec("@1", "reserve.py:5", "db::open", C("/srv/shop/stock.db"), pos=5),
        Rec("@2", "reserve.py:6", "db::write", C("/srv/shop/stock.db"), pos=6, group="@1",
            context=C("UPDATE stock SET n = n - 1 WHERE id = 'sku-7' AND n > 0")),
        Rec("@3", "reserve.py:9", "file::write", C("/srv/shop/orders/sku-7.json"), pos=9, when=changed),
        Rec("@x", "reserve.py:11", "exit", C('return "reserved"'), pos=11, when=changed),
        Rec("@4", "reserve.py:12", "file::write", C("/srv/shop/backorders.txt"), pos=12,
            context=C('"sku-7"')),
    ]


def e6():
    world = {"@1": "connected", "@2": 1, "@3": True, "@4": True}
    go("E6, the UPDATE changes 1 row", "reserve", e6_records, world, fresh=True)
    go("E6, out of stock: the UPDATE changes 0 rows (same session)", "reserve", e6_records, {**world, "@2": 0})


# ---------------------------------------------------------------- E7 (2026-12-01/03): a variable names a script
SCRIPT = "cp /srv/in/daily.csv /srv/out/daily.csv\necho 'hook done' >> /var/log/hooks.log\n"


def sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def e7_records():
    return [
        Rec("@1", "run_hook.py:4", "env::read", C("HOOK_SCRIPT"), pos=4),
        Rec("@2", "run_hook.py:5", "file::read", D("<value of @1>", ["@1"], lambda K: K["@1"]), pos=5,
            note="code in a file is read with permission first, then analysed",
            actor="engine, at the shell's stop (/bin/sh runs this copy)"),
        Rec("@3", "run_hook.py:5", "proc::exec", C("/bin/sh"), pos=5.5,
            context=D("[<value of @1>], run from the copy read by @2", ["@1", "@2"],
                      lambda K: f"sh {K['@1']}, pinned copy sha256 {sha(K['@2'])[:12]}")),
    ]


def e7_discover(rid, known):
    """The shell analysis of the script @2 returned (hand-written: no shell analyser exists yet)."""
    if rid != "@2":
        return []
    # Each record of the script happens after the shell's exec @3: its writes are asked with @3 (decision 38).
    return [
        Rec("@4", "nightly.sh:1", "proc::exec", C("/usr/bin/cp"), pos=5.6, actor="program /bin/sh", group="@3",
            context=C('["cp", "/srv/in/daily.csv", "/srv/out/daily.csv"]')),
        Rec("@5", "nightly.sh:1", "file::read", C("/srv/in/daily.csv"), pos=5.61, group="@3",
            actor="program /usr/bin/cp"),
        Rec("@6", "nightly.sh:1", "file::write", C("/srv/out/daily.csv"), pos=5.62, group="@3",
            actor="program /usr/bin/cp"),
        Rec("@7", "nightly.sh:2", "file::write", C("/var/log/hooks.log"), pos=5.7, actor="program /bin/sh",
            group="@3", context=C('"hook done"')),
    ]


def e7():
    world = {"@1": "/srv/hooks/nightly.sh", "@2": SCRIPT, "@3": 0, "@4": 0, "@5": "<csv>", "@6": True, "@7": True}
    go("E7, cold run", "run_hook", e7_records, world, fresh=True, discover=e7_discover)
    go("E7, warm: same session", "run_hook", e7_records, world, discover=e7_discover)


EXAMPLES = {"e1": e1, "e2": e2, "e3": e3, "e4": e4, "e5": e5, "e6": e6, "e7": e7}

if __name__ == "__main__":
    for name in sys.argv[1:] or EXAMPLES:
        EXAMPLES[name]()
