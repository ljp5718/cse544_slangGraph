"""The examples E1-E7 of docs/loop-examples.md, runnable: every path lies under `ROOT`.

`examples/loop_tools.py` keeps the document's exact code and lines, for comparing the
analysis with the hand-written records. This module is the same seven tools with each
absolute path built from `ROOT`, so that end-to-end tests can run them for real in a
temporary folder:

```python
from unfurl.examples import loop_tools_live as live
live.ROOT = "/tmp/xyz"          # set before the call; the analysis reads it as a global
```

Environment variables (`REPORT_STYLE`, `DEBUG`, `REPORT_MODE`, `HOOK_SCRIPT`) are set by the
test. `REPORT_MODE` and `HOOK_SCRIPT` hold absolute paths under `ROOT`.
"""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess

#: Where the examples' `/srv`, `/etc`, `/var` and `/usr/local` live. Set by the caller.
ROOT = "/"


def under(*parts: str) -> str:
    """A path under `ROOT`."""
    return os.path.join(ROOT, *parts)


def render(name: str) -> str:
    return f"<report {name}>"


# E1: an open that is never used in brief mode (asked at the open since decision 32)
def export_report(name: str) -> str:
    tpl = open(under("srv/templates/header.txt"))
    style = os.environ.get("REPORT_STYLE", "brief")
    body = render(name)
    if style == "full":
        body = tpl.read() + body
    with open(under(f"srv/reports/{name}.txt"), "w") as out:
        out.write(body)
    tpl.close()
    return "ok"


# E2: an exit decided by an environment variable
def summarize() -> str | None:
    f = open(under("srv/app/abc.txt"))
    debug = os.environ["DEBUG"]
    if debug == "false":
        f.close()
        return None
    text = f.read()[:100]
    f.close()
    return text


# E3: hops follow dependencies, not position
def cleanup(job_path: str) -> str:
    with open(job_path) as job:
        names = [line.strip() for line in job if line.strip()]
    for name in names:
        os.remove(under("srv/data", name))
    with open(os.environ["REPORT_MODE"], "a") as out:
        out.write(f"removed {len(names)} files\n")
    return "done"


# E4: a write waits for the read its data comes from
def count_lines(path: str) -> int:
    with open(path) as source:
        n = sum(1 for _ in source)
    with open(under("srv/stats/lines.txt"), "a") as out:
        out.write(f"{path} {n}\n")
    return n


# E5: an early exit ends the questions
def deploy(env_name: str) -> str:
    with open(under("etc/deploy/allowed.json")) as source:
        allowed = json.load(source)
    if env_name not in allowed:
        return "refused: unknown environment"
    subprocess.run([under("usr/local/bin/push"), env_name], check=True)
    with open(under("var/log/deploy.log"), "a") as log:
        log.write(f"deployed {env_name}\n")
    return "deployed"


# E6: the next step depends on a write's success
def reserve(item: str) -> str:
    con = sqlite3.connect(under("srv/shop/stock.db"))
    cur = con.execute("UPDATE stock SET n = n - 1 WHERE id = ? AND n > 0", (item,))
    con.commit()
    if cur.rowcount == 1:
        with open(under(f"srv/shop/orders/{item}.json"), "w") as f:
            json.dump({"item": item}, f)
        con.close()
        return "reserved"
    with open(under("srv/shop/backorders.txt"), "a") as f:
        f.write(item + "\n")
    con.close()
    return "backordered"


# E7: a variable names a script (Phase A: the script is not analysed; /bin/sh is one program)
def run_hook() -> str:
    script = os.environ["HOOK_SCRIPT"]
    subprocess.run(["/bin/sh", script], check=True)
    return "ok"


TOOLS = {
    "e1": export_report,
    "e2": summarize,
    "e3": cleanup,
    "e4": count_lines,
    "e5": deploy,
    "e6": reserve,
    "e7": run_hook,
}
