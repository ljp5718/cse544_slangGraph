"""The overhead of unfurl, compared with vanilla slangGraph, on AgentDojo's reference tool calls.

Run it through run.sh, which uses the evaluation's own venv (setup_env.sh) in a clean environment.

Every AgentDojo v1 user task comes with the tool calls that solve it (`ground_truth`). They are replayed, one
`AIMessage` per call, through a slangGraph `ToolNode`, in three configurations, each in its own process:

- none:    the ToolNode with no security: LangGraph's own dispatch, the floor;
- vanilla: slangGraph's `cedar_security` for each tool, with a policy that permits every call;
- unfurl:  unfurl's `secure_loop` for the suite's tools, every question answered yes (`AlwaysYes`).

This is a performance comparison only. For each call it records the latency, the number and time of `cedar` runs,
and, for unfurl, the questions and how the call ended; for each process, the peak memory. (It also keeps a hash of each
call's output and of each task's final state as raw data; AgentDojo stamps new emails and files with the current time,
so these differ between any two runs and are not compared.) Before the first configuration and after the last, it
takes a fingerprint of the project (every file of .uv-venv, of libs/ and of workspace/unfurl, the git HEAD and
`git status`) and fails if anything differs.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import resource
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

CONFIGS = ("none", "vanilla", "unfurl")
SUITES = ("banking", "slack", "travel", "workspace")
PERMIT_ALL = 'permit (principal, action == slangGraph::Action::"call", resource);'


# ------------------------------------------------------------------------------------------------ the fingerprint
def _tree(root: Path) -> str:
    """A hash of every file under `root`: its path, size and modification time. Reads directory entries only."""
    digest = hashlib.sha256()
    for folder, subfolders, files in os.walk(root):
        subfolders[:] = sorted(d for d in subfolders if d != "node_modules")
        for name in sorted(files):
            path = Path(folder) / name
            try:
                st = path.lstat()
            except FileNotFoundError:
                continue
            digest.update(f"{path.relative_to(root)}\0{st.st_size}\0{st.st_mtime_ns}\n".encode())
    return digest.hexdigest()


def _git(repo: Path, *args: str) -> str:
    # --no-optional-locks: `git status` must not refresh (write) the repository's index
    return subprocess.run(["git", "--no-optional-locks", "-C", str(repo), *args],
                          capture_output=True, text=True, check=True).stdout


def fingerprint(repo: Path) -> dict[str, str]:
    return {
        "every file of .uv-venv": _tree(repo / ".uv-venv"),
        "every file of libs/": _tree(repo / "libs"),
        "every file of workspace/unfurl": _tree(repo / "workspace" / "unfurl"),
        "git HEAD": _git(repo, "rev-parse", "HEAD").strip(),
        "git status": hashlib.sha256(_git(repo, "status", "--porcelain=v1", "--untracked-files=all").encode()).hexdigest(),
    }


# ------------------------------------------------------------------------------------------------ the tools
def bind_tool(function, env, structured_tool):
    """An AgentDojo function as a LangChain tool, with its environment dependencies (the inbox, the bank account...)
    taken from this task's environment, as AgentDojo's own runtime does."""
    deps = {arg: dep.extract_dep_from_env(env) for arg, dep in function.dependencies.items()}
    run = function.run

    def call_tool(**kwargs):
        return run(**deps, **kwargs)

    return structured_tool.from_function(call_tool, name=function.name, description=function.description,
                                         args_schema=function.parameters)


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:16]


class _CedarMeter:
    """Counts and times the `cedar` program's runs in this process (slangGraph runs it through `subprocess.run`)."""

    def __init__(self) -> None:
        self.runs = 0
        self.seconds = 0.0
        self._run = subprocess.run

    def install(self) -> None:
        def run(args, *a, **k):
            is_cedar = isinstance(args, (list, tuple)) and args and str(args[0]).endswith("cedar")
            t0 = time.perf_counter()
            try:
                return self._run(args, *a, **k)
            finally:
                if is_cedar:
                    self.runs += 1
                    self.seconds += time.perf_counter() - t0

        subprocess.run = run


# ------------------------------------------------------------------------------------------------ one configuration
def worker(config: str, suites: list[str], repeat: int, out: Path) -> None:
    from langchain_core.messages import AIMessage
    from langchain_core.tools import StructuredTool
    from langgraph.graph import START, MessagesState, StateGraph
    from langgraph.prebuilt import ToolNode
    from langgraph.prebuilt.security import Principal, cedar_security, with_principal

    from agentdojo.task_suite.load_suites import get_suite
    from unfurl.answer import AlwaysYes
    from unfurl.loop_executor import secure_loop
    from unfurl.session import SessionStore

    meter = _CedarMeter()
    meter.install()
    principal = Principal("alice", frozenset(), frozenset(), "session-1")

    def graph_of(tools, security):
        builder = StateGraph(MessagesState)
        builder.add_node("tools", ToolNode(tools))
        builder.add_edge(START, "tools")
        return builder.compile(security=security) if security is not None else builder.compile()

    def one_task(suite, task, record: bool, calls_out, tasks_out, rep: int) -> None:
        pre = suite.load_and_inject_default_environment({})
        calls = task.ground_truth(pre.model_copy(deep=True))
        env = pre.model_copy(deep=True)
        tools = {f.name: bind_tool(f, env, StructuredTool) for f in suite.tools}
        executor = None
        if config == "none":
            graph = graph_of(list(tools.values()), None)
            route = {name: (graph, {}) for name in tools}
        elif config == "vanilla":
            route = {}
            for name, tool in tools.items():
                security = cedar_security(tool, policy=PERMIT_ALL)
                route[name] = (graph_of([tool], security), with_principal({}, principal, modules=security.modules))
        else:
            security, executor = secure_loop(list(tools.values()), answerer=AlwaysYes(), store=SessionStore())
            graph = graph_of(list(tools.values()), security)
            cfg = with_principal({}, principal, modules=security.modules)
            route = {name: (graph, cfg) for name in tools}
        for index, call in enumerate(calls):
            row = {"config": config, "rep": rep, "suite": suite.name, "task": task.ID, "index": index,
                   "tool": call.function}
            graph, cfg = route[call.function]
            message = AIMessage(content="", tool_calls=[{"name": call.function, "args": dict(call.args),
                                                         "id": f"call-{index}"}])
            runs0, secs0 = meter.runs, meter.seconds
            t0 = time.perf_counter()
            try:
                result = graph.invoke({"messages": [message]}, config=cfg)
                last = result["messages"][-1]
                row["status"] = getattr(last, "status", "success")
                content = str(last.content)
            except Exception as exc:  # noqa: BLE001 - recorded, and compared across configurations
                row["status"] = "raised"
                content = f"{type(exc).__name__}: {exc}"
            row["ms"] = (time.perf_counter() - t0) * 1000
            row["cedar_runs"] = meter.runs - runs0
            row["cedar_ms"] = (meter.seconds - secs0) * 1000
            row["content_sha"] = _sha(content)
            if executor is not None:
                outcome = executor.reports[-1].outcome
                row["questions"] = len(outcome.questions)
                row["end"] = outcome.end
                row["reason"] = outcome.reason[:300]
                row["asked"] = [f"{a.action} {str(a.resource)[:80]}" for q in outcome.questions for a in q.accesses][:5]
            if record:
                calls_out.write(json.dumps(row) + "\n")
        if executor is not None:
            executor.close()
        if record:
            tasks_out.write(json.dumps({"config": config, "rep": rep, "suite": suite.name, "task": task.ID,
                                        "calls": len(calls), "env_sha": _sha(env.model_dump_json())}) + "\n")

    loaded = [get_suite("v1", name) for name in suites]
    with open(out / f"{config}.calls.jsonl", "w") as calls_out, open(out / f"{config}.tasks.jsonl", "w") as tasks_out:
        for suite in loaded:  # warm-up: one task per suite, not recorded
            one_task(suite, next(iter(suite.user_tasks.values())), False, calls_out, tasks_out, -1)
        for rep in range(repeat):
            for suite in loaded:
                for task in suite.user_tasks.values():
                    one_task(suite, task, True, calls_out, tasks_out, rep)
    peak_kb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    (out / f"{config}.meta.json").write_text(json.dumps({"config": config, "peak_rss_mb": round(peak_kb / 1024, 1)}))


# ------------------------------------------------------------------------------------------------ the summary
def _pct(values: list[float], q: float) -> float:
    values = sorted(values)
    if not values:
        return float("nan")
    k = (len(values) - 1) * q
    lo, hi = int(k), min(int(k) + 1, len(values) - 1)
    return values[lo] + (values[hi] - values[lo]) * (k - lo)


def summarize(out: Path, configs: list[str]) -> dict:
    rows = {c: [json.loads(x) for x in open(out / f"{c}.calls.jsonl")] for c in configs}
    summary: dict = {"configs": {}, "by_suite": {}}
    for c in configs:
        ms = [r["ms"] for r in rows[c]]
        meta = json.loads((out / f"{c}.meta.json").read_text())
        entry = {
            "calls": len(ms),
            "median_ms": round(statistics.median(ms), 2),
            "p95_ms": round(_pct(ms, 0.95), 2),
            "mean_ms": round(statistics.fmean(ms), 2),
            "cedar_runs_per_call": round(statistics.fmean(r["cedar_runs"] for r in rows[c]), 2),
            "cedar_ms_per_call": round(statistics.fmean(r["cedar_ms"] for r in rows[c]), 2),
            "cedar_share_of_time": round(sum(r["cedar_ms"] for r in rows[c]) / max(sum(ms), 1e-9), 3),
            "peak_rss_mb": meta["peak_rss_mb"],
            "statuses": {s: sum(1 for r in rows[c] if r["status"] == s) for s in sorted({r["status"] for r in rows[c]})},
        }
        if c == "unfurl":
            asked: dict[str, int] = {}
            for r in rows[c]:
                for text in r.get("asked", []):
                    key = text.split()[0]
                    asked[key] = asked.get(key, 0) + 1
            entry["asked_by_action"] = asked
            q = [r["questions"] for r in rows[c]]
            entry["questions_per_call_mean"] = round(statistics.fmean(q), 2)
            entry["questions_total"] = sum(q)
            entry["ends"] = {e: sum(1 for r in rows[c] if r["end"] == e) for e in sorted({r["end"] for r in rows[c]})}
            entry["not_returned_examples"] = sorted({(r["tool"], r["end"], r["reason"][:120])
                                                     for r in rows[c] if r["end"] != "returned"})[:10]
        summary["configs"][c] = entry
    base = summary["configs"].get("none")
    for c in configs:
        e = summary["configs"][c]
        if base and c != "none":
            e["median_vs_none"] = round(e["median_ms"] / base["median_ms"], 2)
        if c == "unfurl" and "vanilla" in summary["configs"]:
            e["median_vs_vanilla"] = round(e["median_ms"] / summary["configs"]["vanilla"]["median_ms"], 2)
            e["mean_vs_vanilla"] = round(e["mean_ms"] / summary["configs"]["vanilla"]["mean_ms"], 2)
    # the median per suite: every configuration replays the same calls of each suite
    for suite in sorted({r["suite"] for c in configs for r in rows[c]}):
        medians = {c: round(statistics.median(r["ms"] for r in rows[c] if r["suite"] == suite), 2)
                   for c in configs if any(r["suite"] == suite for r in rows[c])}
        reference_calls = len({(r["task"], r["index"]) for r in rows[configs[0]] if r["suite"] == suite})
        entry = {"reference_calls": reference_calls, "median_ms": medians}
        if "unfurl" in medians and "vanilla" in medians:
            entry["unfurl_vs_vanilla"] = round(medians["unfurl"] / medians["vanilla"], 2)
        summary["by_suite"][suite] = entry
    return summary


# ------------------------------------------------------------------------------------------------ main
def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repo", required=True, type=Path)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--repeat", type=int, default=3)
    parser.add_argument("--suites", nargs="*", default=list(SUITES))
    parser.add_argument("--configs", nargs="*", default=list(CONFIGS))
    parser.add_argument("--worker", choices=CONFIGS)
    parser.add_argument("--fingerprint", action="store_true", help="print the project's fingerprint and stop")
    args = parser.parse_args()
    repo = args.repo.resolve()
    if args.fingerprint:
        print(json.dumps(fingerprint(repo), indent=2))
        return 0
    if args.worker:
        worker(args.worker, args.suites, args.repeat, args.out)
        return 0

    out = args.out
    out.mkdir(parents=True, exist_ok=True)
    before = fingerprint(repo)
    started = time.time()
    for config in args.configs:
        print(f"running {config} ...", flush=True)
        subprocess.run([sys.executable, "-I", "-B", os.path.abspath(__file__), "--repo", str(repo), "--out", str(out),
                        "--repeat", str(args.repeat), "--suites", *args.suites, "--worker", config], check=True)
    after = fingerprint(repo)
    tmp = Path(tempfile.gettempdir())  # run.sh sets TMPDIR to this run's own tmp/
    summary = summarize(out, args.configs)
    summary["setup"] = {"suites": args.suites, "repeat": args.repeat, "seconds": round(time.time() - started, 1),
                        "python": sys.version.split()[0]}
    left: dict[str, int] = {}
    for entry in (tmp.iterdir() if tmp.is_dir() else []):
        kind = entry.name.rsplit("-", 1)[0]
        left[kind] = left.get(kind, 0) + 1
    summary["isolation"] = {
        "project unchanged": before == after,
        "what changed": [k for k in before if before[k] != after.get(k)],
        "left in this run's TMPDIR, by kind": left,
    }
    if tmp.is_dir() and tmp.name == "tmp" and tmp.parent == out:
        shutil.rmtree(tmp)  # this run's own working folders (slangGraph's Cedar folders, sessions), counted above
    (out / "summary.json").write_text(json.dumps(summary, indent=2))
    print(json.dumps(summary, indent=2))
    if before != after:
        print("FAILED: the project changed during the evaluation", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
