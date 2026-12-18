"""The loop at a terminal: the user's examples E1-E7 through a real slangGraph `ToolNode`, asking on standard input.

Run from the repository root:

    PATH=$HOME/.cargo/bin:$PATH PYTHONPATH=workspace .uv-venv/bin/python workspace/unfurl/examples/loop_demo.py
    ... --yes          answer yes to every question (decision 20: the development default)
    ... --only e3 e6   run some examples only
    ... --keep DIR     keep each example's session folder, DIR/<example>-<YYYYmmdd>-<HHMMSS>, instead of removing it,
                       and print what is in it: permits.cedar, lines.jsonl, classes.slp, log.jsonl,
                       performed.jsonl, artifacts/. Each run makes new folders (decision 42).

Everything happens in a temporary folder that is removed at the end: the examples' `/srv`, `/etc` and
`/var` live under it (`loop_tools_live.ROOT`). Each example runs its calls in one session, as
docs/loop-examples.md does: a cold call, then a second call that should ask nothing new.
"""

from __future__ import annotations

import argparse
import atexit
import os
import shutil
import sqlite3
import stat
import sys
import tempfile
from collections.abc import Callable

from langchain_core.messages import AIMessage
from langchain_core.tools import StructuredTool
from langgraph.graph import START, MessagesState, StateGraph
from langgraph.prebuilt import ToolNode
from langgraph.prebuilt.security import Principal, with_principal

from unfurl.answer import AlwaysYes, StdinAnswerer
from unfurl.examples import loop_tools_live as live
from unfurl.loop_executor import secure_loop
from unfurl.session import SessionStore


def write(path: str, text: str, executable: bool = False) -> str:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)
    if executable:
        os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)
    return path


def prepare(root: str) -> None:
    """The files and variables the seven examples need."""
    p = lambda *parts: os.path.join(root, *parts)  # noqa: E731
    write(p("srv/templates/header.txt"), "<header>\n")
    os.makedirs(p("srv/reports"), exist_ok=True)
    write(p("srv/app/abc.txt"), "line one of abc.txt\n")
    write(p("home/alice/jobs/tonight.txt"), "a.csv\nb.csv\n")
    write(p("srv/data/a.csv"), "1\n")
    write(p("srv/data/b.csv"), "2\n")
    os.environ["REPORT_MODE"] = write(p("srv/reports/cleanup.txt"), "")
    write(p("home/alice/notes.txt"), "line\n" * 42)
    os.makedirs(p("srv/stats"), exist_ok=True)
    write(p("etc/deploy/allowed.json"), '["prod", "staging"]')
    write(p("usr/local/bin/push"), f"#!/bin/sh\necho pushed \"$1\" >> {p('var/log/pushed.txt')}\n", executable=True)
    os.makedirs(p("var/log"), exist_ok=True)
    os.makedirs(p("srv/shop/orders"), exist_ok=True)
    con = sqlite3.connect(p("srv/shop/stock.db"))
    con.execute("CREATE TABLE stock (id TEXT, n INTEGER)")
    con.execute("INSERT INTO stock VALUES ('sku-7', 1)")
    con.commit()
    con.close()
    os.environ["HOOK_SCRIPT"] = write(p("srv/hooks/nightly.sh"), f"echo 'hook done' >> {p('var/log/hooks.log')}\n")
    os.environ["REPORT_STYLE"] = "brief"
    os.environ["DEBUG"] = "false"


def calls(root: str) -> dict[str, list[tuple[str, dict, Callable[[], None]]]]:
    """For each example: (tool, arguments, what to change before the call)."""
    p = lambda *parts: os.path.join(root, *parts)  # noqa: E731
    nothing = lambda: None  # noqa: E731
    return {
        "e1": [("export_report", {"name": "q3"}, nothing),
               ("export_report", {"name": "q3"}, lambda: os.environ.__setitem__("REPORT_STYLE", "full"))],
        "e2": [("summarize", {}, nothing),
               ("summarize", {}, lambda: os.environ.__setitem__("DEBUG", "true"))],
        "e3": [("cleanup", {"job_path": p("home/alice/jobs/tonight.txt")}, nothing),
               ("cleanup", {"job_path": p("home/alice/jobs/tonight.txt")},
                lambda: (write(p("srv/data/a.csv"), "1\n"), write(p("srv/data/b.csv"), "2\n")))],
        "e4": [("count_lines", {"path": p("home/alice/notes.txt")}, nothing)] * 2,
        "e5": [("deploy", {"env_name": "staging"}, nothing)] * 2,
        "e6": [("reserve", {"item": "sku-7"}, nothing)] * 2,
        "e7": [("run_hook", {}, nothing)] * 2,
    }  # fmt: skip


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--yes", action="store_true", help="answer yes to every question")
    parser.add_argument("--only", nargs="*", default=None, help="examples to run, such as e3 e6")
    parser.add_argument("--keep", metavar="DIR", default=None,
                        help="keep each session's folder, DIR/<example>-<YYYYmmdd>-<HHMMSS> (new on every run)")
    options = parser.parse_args()
    root = tempfile.mkdtemp(prefix="unfurl-demo-")
    saved = {k: os.environ.get(k) for k in ("REPORT_MODE", "HOOK_SCRIPT", "REPORT_STYLE", "DEBUG")}
    live.ROOT = root
    try:
        prepare(root)
        tools = {name: StructuredTool.from_function(fn, name=fn.__name__, description=name)
                 for name, fn in live.TOOLS.items()}  # fmt: skip
        plan = calls(root)
        for name in options.only or list(plan):
            # one session per example; with --keep, in a new folder DIR/<example>-<time> that is not removed afterwards
            store = SessionStore(root=os.path.join(options.keep, name)) if options.keep else SessionStore()
            answerer = AlwaysYes() if options.yes else StdinAnswerer()
            security, executor = secure_loop([tools[name]], answerer=answerer, store=store)
            builder = StateGraph(MessagesState)
            builder.add_node("tools", ToolNode([tools[name]], security=security))
            builder.add_edge(START, "tools")
            graph = builder.compile()
            print(f"\n=== {name.upper()} {tools[name].name}  (files under {root})")
            for number, (tool, args, before) in enumerate(plan[name], 1):
                before()
                request = AIMessage("", tool_calls=[{"name": tool, "args": args, "id": f"call-{number}"}])
                principal = Principal("alice", roles=frozenset(), scopes=frozenset(), session_id="s-0001")
                print(f"--- call {number}: {tool}({', '.join(f'{k}={v!r}' for k, v in args.items())})")
                try:
                    state = graph.invoke({"messages": [request]}, with_principal({}, principal, modules=security.modules))
                    seen = f"the model sees: {state['messages'][-1].content!r}"
                except Exception as exc:  # noqa: BLE001 - a refusal at a stop escapes the graph
                    seen = f"the graph raised {type(exc).__name__}: {exc}"
                report = executor.reports[-1]
                outcome = report.outcome
                writes = [f"{a.action} {a.resource}".replace(root, "") for a in outcome.writes]
                print(f"    {seen}")
                print(f"    end: {outcome.end}; questions: {len(outcome.questions)}; writes in order: {writes or 'none'}")
            print(f"    stored for this session: {len(store.permits())} permits, {len(store.lines())} manifest lines")
            if options.keep:
                # The session is not ended, so its files stay (ending it removes them; so would the exit handler).
                atexit.unregister(store.end)
                print(f"    kept in {store.root}:")
                for entry in sorted(store.root.iterdir()):
                    print(f"      {entry.name}{'/' if entry.is_dir() else ''}")
            else:
                executor.close()
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        shutil.rmtree(root, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
