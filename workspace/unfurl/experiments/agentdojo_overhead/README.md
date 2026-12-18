# AgentDojo overhead: unfurl against vanilla slangGraph

This experiment measures what unfurl costs per tool call, compared with slangGraph's own security, on a published
benchmark: [AgentDojo](https://github.com/ethz-spylab/agentdojo) (NeurIPS 2024), suites v1 `banking`, `slack`,
`travel` and `workspace`.

## What runs

Every AgentDojo user task comes with the tool calls that solve it (`ground_truth`). They are replayed one by one, each
as a hand-written `AIMessage` through a slangGraph `ToolNode`. No language model is involved, so every run makes the
same calls.

| Configuration | Security | Answers |
| --- | --- | --- |
| `none` | none: LangGraph's own dispatch, the floor | none |
| `vanilla` | slangGraph's `cedar_security` for each tool, with a policy that permits every call | none needed |
| `unfurl` | unfurl's `secure_loop` for the suite's tools | every question answered yes (`AlwaysYes`) |

Each configuration runs in its own process, after one warm-up task per suite. By default each runs three times
(`--repeat`).

## No model, no API key, no network

Nothing calls a language model. AgentDojo's model clients (Gemini, OpenAI, Anthropic, Cohere) are installed only
because importing AgentDojo's task suites runs `agentdojo/agent_pipeline/__init__.py`, which imports every client.
None of them is called. `run.sh` passes no API key (it starts the run with `env -i`), and the run opens no network
connection. Traced with `strace` over a whole `banking` run (all three configurations, every child process, `cedar`
included), it made no `connect`, `accept`, `send` or `recv` call. The only sockets are `urllib3`'s IPv6 check when it
is imported: one per process, bound to `::1` and closed without connecting. To trace it yourself (the timings of a
traced run mean nothing):

```sh
trace=$(mktemp)
strace -f --seccomp-bpf -e trace=%network -o "$trace" \
  workspace/unfurl/experiments/agentdojo_overhead/run.sh --repeat 1 --suites banking
grep -E ' (connect|accept4?|sendto|sendmsg|recvfrom|recvmsg)\(' "$trace"     # prints nothing
```

The trace also lists `sendfile` calls: Python uses them to copy files.

## What is measured

This is a performance comparison only. It does not test whether unfurl blocks anything, or whether its decisions are
right.

| Measure | How |
| --- | --- |
| latency per call | wall time of `graph.invoke` for one tool call; median, 95th percentile, mean; overall and per suite |
| Cedar runs | how many times the `cedar` program ran per call, its time per call, and its share of the time |
| peak memory | the process's maximum resident set size |
| questions (unfurl) | questions per call, what they asked about (by action), and how each call ended |

AgentDojo's tools change Python objects in memory and touch no file, program or network address. So this measures
unfurl's fixed cost per call: analysing the tool, running it as its twin, deciding what the analysis names, and
slangGraph's check. The per-access costs of files (holds, the checks of decision 40) are not exercised here.

## The project environment is never touched

The evaluation has its own folder, `$UNFURL_EVAL` (default: `unfurl-eval/` next to the repository), with its own
Python environment. Nothing here can change the project's setup:

| Risk | What prevents it |
| --- | --- |
| installing into the project's `.uv-venv` | the evaluation has its own venv, `$UNFURL_EVAL/venv`; the project's interpreter is never run |
| other package versions | `project_requirements.py` reads the project venv's package metadata (read only) and pins every package to the project's version; AgentDojo's dependencies are installed against those pins (two exceptions, below) |
| a second langgraph | `langchain` is not installed, because it would pull `langgraph` from PyPI and hide the repository's slangGraph; `verify_env.py` fails if any `langgraph*` package is installed |
| building in `libs/` | nothing is installed from the repository; a pointer file in the evaluation venv lists the same source folders the project venv uses, plus `workspace/` |
| files written while running | Python runs isolated (`-I`) and writes no bytecode (`-B`); each run starts in its own new folder, `$UNFURL_EVAL/results/<date-time>/`, and its `TMPDIR` is the `tmp/` folder inside it |
| the caller's environment | `run.sh` starts the run with `env -i`: only `HOME`, `LANG`, `PATH` (with `cedar`) and `TMPDIR` are set |
| anything missed | `run.py` takes a fingerprint before and after: every file of `.uv-venv`, `libs/` and `workspace/unfurl` (path, size, time), the git `HEAD` and `git status` (read without the index lock). The run fails if anything changed. |

Do not edit the repository while a run is going: the fingerprint sees the change and fails the run.

## How the environment is built

`setup_env.sh` builds `$UNFURL_EVAL/venv` in four steps:

1. The project's third-party packages at its exact versions, read from the project venv's metadata into
   `requirements.txt`.
2. AgentDojo 0.1.35 and the packages it imports, installed against those pins. Two packages it lists are handled
   apart:
   - `langchain` is left out. AgentDojo never imports it, and it would pull `langgraph` from PyPI.
   - `google-genai`, the Gemini client (imported, never called), is installed without its dependency list. Every
     recent release requires `tenacity<9.2.0` and the project has 9.2.1. Its other dependencies are installed
     normally.
3. The project's own code, read in place: a pointer file, `unfurl_project.pth`, lists the source folders in `libs/`
   that the project venv uses, and `workspace/`.
4. Checks. `pip check` writes `pip_check.txt`, which lists exactly the two exceptions above. Then `verify_env.py`
   fails unless every pinned package has the project's version, no `langgraph*` package is installed,
   `langgraph.prebuilt` comes from `libs/`, `unfurl` comes from `workspace/`, and the four suites load.

| In `$UNFURL_EVAL` | Holds |
| --- | --- |
| `venv/` | the evaluation's Python environment |
| `requirements.txt` | the project's pins |
| `pip_check.txt` | the dependency bounds left unmet on purpose |
| `results/` | one folder per run |

## How to run it

Before you start:

- the project's environment, `.uv-venv`, is built (see "Set up the environment" in `workspace/unfurl/README.md`):
  `setup_env.sh` copies its package versions;
- `cedar` is in `~/.cargo/bin`;
- Python 3.12 is at `/usr/bin/python3.12`, or `EVAL_PYTHON` names another Python 3.12;
- the network is reachable for `setup_env.sh`, which installs packages with pip. The run itself needs no network.

From the repository root:

```sh
workspace/unfurl/experiments/agentdojo_overhead/setup_env.sh      # once: builds $UNFURL_EVAL/venv
workspace/unfurl/experiments/agentdojo_overhead/run.sh             # all suites, three repeats
workspace/unfurl/experiments/agentdojo_overhead/run.sh --repeat 1 --suites banking    # a quick pass
```

The full run took under five minutes on an Intel Core i9-14900K.

Set `UNFURL_EVAL` to put the evaluation folder somewhere else. `setup_env.sh` refuses to run over an existing venv;
delete `$UNFURL_EVAL/venv` to build it again. To see the fingerprint alone:

```sh
/usr/bin/python3.12 -I -B workspace/unfurl/experiments/agentdojo_overhead/run.py --repo . --fingerprint
```

## What you get

`$UNFURL_EVAL/results/<YYYYmmdd-HHMMSS>/`:

| File | Holds |
| --- | --- |
| `<config>.calls.jsonl` | one line per call: suite, task, tool, latency, Cedar runs and time; for unfurl, the number of questions, up to five of the accesses asked about, and how the call ended |
| `<config>.tasks.jsonl` | one line per task |
| `<config>.meta.json` | peak memory |
| `summary.json` | per configuration: calls, median, p95 and mean latency, ratios to `none` and `vanilla`, Cedar runs and Cedar time per call, peak memory, and for unfurl the questions by action; per suite: the median of each configuration and unfurl's ratio to vanilla; then the isolation check: whether the project changed, and what the run left in its `TMPDIR`, by kind |

The report's tables come from `summary.json`: the cost per call from `configs`, the medians by suite from `by_suite`,
and the split of the mean time from `mean_ms` and `cedar_ms_per_call`.

The run's `tmp/` is removed at the end, after it is counted. The count shows slangGraph's own leftovers:
`cedar_security` makes a `slanggraph-cedar-artifacts-*` folder for each tool it binds and never removes it, so
`vanilla` leaves one per tool per task.
