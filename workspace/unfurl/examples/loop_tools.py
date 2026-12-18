"""The seven tools of docs/loop-examples.md (E1-E7), as the analysis of the loop reads them.

The code of each tool is the document's, statement for statement. `tests/loop_real.py` finds each
item of the analysis by its line relative to the tool's `def` (and by column rank on a line), so
the statements must stay on the same lines relative to their `def`. Do not run these tools: they
touch `/srv`, `/etc` and `/var`. The tests only analyse them.
"""

import json
import os
import sqlite3
import subprocess

DATA = "/srv/data"
STATS = "/srv/stats/lines.txt"
DB = "/srv/shop/stock.db"


def render(name):
    return f"<report {name}>"


# E1 ------------------------------------------------------------------------------------------
def export_report(name: str) -> str:
    tpl = open("/srv/templates/header.txt")
    style = os.environ.get("REPORT_STYLE", "brief")
    body = render(name)
    if style == "full":
        body = tpl.read() + body
    with open(f"/srv/reports/{name}.txt", "w") as out:
        out.write(body)
    return "ok"


# E2 ------------------------------------------------------------------------------------------
def summarize() -> str | None:
    f = open("/srv/app/abc.txt")
    debug = os.environ["DEBUG"]
    if debug == "false":
        return None
    return f.read()[:100]


# E3 ------------------------------------------------------------------------------------------
def cleanup(job_path: str) -> str:
    names = [l.strip() for l in open(job_path) if l.strip()]
    for name in names:
        os.remove(os.path.join(DATA, name))
    with open(os.environ["REPORT_MODE"], "a") as out:
        out.write(f"removed {len(names)} files\n")
    return "done"


# E4 ------------------------------------------------------------------------------------------
def count_lines(path: str) -> int:
    n = sum(1 for _ in open(path))
    with open(STATS, "a") as out:
        out.write(f"{path} {n}\n")
    return n


# E5 ------------------------------------------------------------------------------------------
def deploy(env_name: str) -> str:
    allowed = json.load(open("/etc/deploy/allowed.json"))
    if env_name not in allowed:
        return "refused: unknown environment"
    subprocess.run(["/usr/local/bin/push", env_name], check=True)
    with open("/var/log/deploy.log", "a") as log:
        log.write(f"deployed {env_name}\n")
    return "deployed"


# E6 ------------------------------------------------------------------------------------------
def reserve(item: str) -> str:
    con = sqlite3.connect(DB)
    cur = con.execute("UPDATE stock SET n = n - 1 WHERE id = ? AND n > 0", (item,))
    con.commit()
    if cur.rowcount == 1:
        with open(f"/srv/shop/orders/{item}.json", "w") as f:
            json.dump({"item": item}, f)
        return "reserved"
    with open("/srv/shop/backorders.txt", "a") as f:
        f.write(item + "\n")
    return "backordered"


# E7 ------------------------------------------------------------------------------------------
def run_hook() -> str:
    script = os.environ["HOOK_SCRIPT"]
    subprocess.run(["/bin/sh", script], check=True)
    return "ok"
