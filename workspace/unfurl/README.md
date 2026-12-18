# unfurl: a host executor for slangGraph

unfurl runs a Python function (a *tool*) and asks you before the tool reads, writes, deletes or runs anything that is
not allowed yet. It asks each question as soon as it can be asked, often before the tool starts, while the tool still
runs in its own order, and it acts on files through the handles it held when deciding. This page shows how to set it
up, run tools through it, and reproduce the evaluation in the report.

The code is on the `unfurl-engine` branch of <https://github.com/ljp5718/cse544_slangGraph>, in `workspace/unfurl/`.

1. [Set up the environment](#1-set-up-the-environment)
2. [Run tools through the executor](#2-run-tools-through-the-executor)
3. [Reproduce the evaluation](#3-reproduce-the-evaluation)
4. [What is in this folder](#4-what-is-in-this-folder)
5. [Where a session's files are](#5-where-a-sessions-files-are)

## 1. Set up the environment

You need Linux (unfurl uses `O_PATH`, `/proc/self/fd` and `renameat2`), Python 3.12, git,
[uv](https://docs.astral.sh/uv/) and Rust's `cargo` ([rustup](https://rustup.rs)).

1. Get the code, on the `unfurl-engine` branch:

   ```sh
   git clone --branch unfurl-engine https://github.com/ljp5718/cse544_slangGraph.git
   cd cse544_slangGraph
   ```

2. Make the project's virtual environment, `.uv-venv`, and install the libraries in `libs/` into it:

   ```sh
   python3.12 -m venv .uv-venv
   source .uv-venv/bin/activate
   make install        # installs every library in libs/ into the active environment, with uv
   ```

   `make install` also creates a `.venv` folder that nothing uses; it can be deleted.

3. Install the Cedar command-line tool (the evaluation used version 4.15.0):

   ```sh
   cargo install cedar-policy-cli --version 4.15.0    # puts cedar in ~/.cargo/bin
   ```

4. In each new terminal, from the repository root:

   ```sh
   export PATH="$HOME/.cargo/bin:/usr/local/bin:/usr/bin:/bin:$PATH"   # finds cedar
   export PYTHONPATH="$PWD/workspace"                                    # finds the unfurl package
   ```

5. Check the setup:

   ```sh
   .uv-venv/bin/python workspace/unfurl/examples/graph_01_quickstart.py --yes        # one example, yes to everything
   .uv-venv/bin/python -m unittest discover -s workspace/unfurl/tests -t workspace   # the test suite
   ```

All commands on this page are run from the repository root.

## 2. Run tools through the executor

### The example tools

`examples/loop_demo.py` runs seven example tools, `e1` to `e7`, through a slangGraph `ToolNode`, two calls each. Their
files live in a temporary folder that is removed at the end.

```sh
.uv-venv/bin/python workspace/unfurl/examples/loop_demo.py                           # you answer each question
.uv-venv/bin/python workspace/unfurl/examples/loop_demo.py --yes                     # yes to every question
.uv-venv/bin/python workspace/unfurl/examples/loop_demo.py --only e3 e6              # only these (lower case)
.uv-venv/bin/python workspace/unfurl/examples/loop_demo.py --keep /tmp/unfurl-runs   # keep the session files
```

With `--keep DIR`, each example's session files stay in a new folder, `DIR/<example>-<YYYYmmdd>-<HHMMSS>`, so running
it again never touches an earlier run ([section 5](#5-where-a-sessions-files-are)).

### Examples with a slangGraph graph

Three short programs in the style of the original examples (`workspace/0*_quickstart.py`): a `@tool`, a `ToolNode`,
`builder.compile(security=security)`, a `Principal`, and a hand-written `AIMessage` with the tool call. The difference
is where `security` comes from: `secure_loop`, with no manifest or policy written by hand.

| File | Shows |
| --- | --- |
| `examples/graph_01_quickstart.py` | a call that asks before it reads; the same call again asks nothing; the manifest, the session folder and `performed.jsonl`, read from code |
| `examples/graph_02_refusals.py` | two calls in one message, one refused before it starts (an error message to the model); a no while a tool runs (`HostExecutionError` raised out of the graph, nothing deleted) |
| `examples/graph_03_policy.py` | a Cedar policy and a forbid given to the engine: the policy's reads ask nothing, the forbidden read is refused with no question, and only the rest is asked |

```sh
.uv-venv/bin/python workspace/unfurl/examples/graph_01_quickstart.py     # add --yes to answer yes to everything
.uv-venv/bin/python workspace/unfurl/examples/graph_02_refusals.py       # answers come from a rule in the code
.uv-venv/bin/python workspace/unfurl/examples/graph_03_policy.py         # add --yes to answer yes to everything
```

### Your own tool

Write the tool as a plain Python function in a `.py` file and call it with `call_tool`. The tool and the code that
calls it can be in the same file:

```python
# my_run.py
from unfurl.answer import StdinAnswerer
from unfurl.engine import call_tool
from unfurl.judge import Judge
from unfurl.records import Caller
from unfurl.session import SessionStore


def word_count(path: str) -> int:
    with open(path) as f:
        return len(f.read().split())


store = SessionStore()  # one session
outcome = call_tool(
    word_count,  # the tool
    {"path": "workspace/unfurl/README.md"},  # its arguments
    who=Caller("alice", session="s-1"),  # who the call is for
    judge=Judge(),
    answerer=StdinAnswerer(),  # asks on the terminal
    store=store,
)
print(outcome.end, outcome.value)
```

```sh
.uv-venv/bin/python path/to/my_run.py
```

A question looks like this. The path is the resolved one; the last column is the line of your file that makes the
access:

```
[unfurl] word_count (alice, session s-1) wants to:
    read file <repository>/workspace/unfurl/README.md        my_run.py:10
  Allow for this session? [y/N]
```

- Only `y` or `yes` allows. Anything else, an empty line or the end of input is a no, and the call is refused.
- A yes lasts for the session: later calls with the same `store` do not ask about the same access again.
- To answer without typing, pipe the answers in (`printf 'y\n' | .uv-venv/bin/python path/to/my_run.py`), or pass
  `answerer=AlwaysYes()` (from `unfurl.answer`) to allow everything.

`call_tool` does not raise when a call is refused or the tool fails. Read what happened from `outcome`:

| Field | Holds |
| --- | --- |
| `end` | `"returned"`, `"refused before running"`, `"refused at a stop"` or `"raised"` |
| `value` | what the tool returned |
| `error`, `reason` | what went wrong, when the tool did not return |
| `questions` | every question asked, in order |
| `writes` | every write the tool made, in order |

### Inside a slangGraph graph

To run tools through slangGraph's `ToolNode`, take its security settings from `secure_loop`. `examples/loop_demo.py`
and the `graph_0*` examples show whole graphs.

```python
from langchain_core.tools import StructuredTool
from langgraph.prebuilt import ToolNode
from unfurl.loop_executor import secure_loop

tool = StructuredTool.from_function(word_count, description="Count the words in a file.")
security, executor = secure_loop([tool], answerer=StdinAnswerer(), store=SessionStore())
node = ToolNode([tool], security=security)
...  # build and run the graph
executor.close()  # ends the session and removes its files
```

## 3. Reproduce the evaluation

The evaluation in the report is a performance comparison. It replays the 339 reference tool calls of the 97 tasks in
[AgentDojo](https://github.com/ethz-spylab/agentdojo) through a slangGraph `ToolNode` in three configurations (no
security; vanilla slangGraph with a policy that permits every call; unfurl answering yes to every question) and
measures the cost per call. It does not test whether unfurl blocks anything.

It runs in its own environment, `unfurl-eval/` next to the repository (set `UNFURL_EVAL` to put it elsewhere). It never
changes `.uv-venv`, `libs/` or `workspace/unfurl`, and checks that it did not. It needs no API key. Setting it up needs
the network, for pip; the run does not.

After section 1:

```sh
workspace/unfurl/experiments/agentdojo_overhead/setup_env.sh                          # once: builds unfurl-eval/venv
workspace/unfurl/experiments/agentdojo_overhead/run.sh                                # all four suites, three repeats
workspace/unfurl/experiments/agentdojo_overhead/run.sh --repeat 1 --suites banking    # a quick pass
```

- `setup_env.sh` uses Python 3.12 at `/usr/bin/python3.12`; set `EVAL_PYTHON` to use another.
- The full run took under five minutes on an Intel Core i9-14900K.
- Results go to a new folder, `unfurl-eval/results/<YYYYmmdd-HHMMSS>/`. Its `summary.json` holds the numbers in the
  report's tables.

[experiments/agentdojo_overhead/README.md](experiments/agentdojo_overhead/README.md) says what is measured, what each
file holds, and how the evaluation's environment is kept apart from the project's.

## 4. What is in this folder

| Path | Holds |
| --- | --- |
| `*.py` | the engine. Entry points: `secure_loop` in `loop_executor.py` (slangGraph's host executor) and `call_tool` in `engine.py` |
| `examples/` | the example tools and graphs of section 2 |
| `tests/` | the unit tests |
| `experiments/agentdojo_overhead/` | the evaluation of section 3 |
| `DESIGN.md` | the design and its numbered decisions |
| `DEVLOG.md`, `docs/` | the development log, and notes on each part of the engine |

## 5. Where a session's files are

Each `SessionStore` keeps everything it records in one folder, `store.root`. The folder is always new and named with
the session's start time, so a run never overwrites another:

| Made with | Folder |
| --- | --- |
| `SessionStore()` | `<tmp>/unfurl-session-<YYYYmmdd>-<HHMMSS>-<random>` |
| `SessionStore(root="runs/mine")` | `runs/mine-<YYYYmmdd>-<HHMMSS>` (`-2`, `-3`, ... if two start in the same second); `runs/mine` itself is never written to |
| `loop_demo.py --keep DIR` | `DIR/<example>-<YYYYmmdd>-<HHMMSS>` |

All of these are inside it:

| File | Holds |
| --- | --- |
| `permits.cedar` | one Cedar permit per yes |
| `lines.jsonl` | one manifest line per yes |
| `classes.slp` | the class declarations the manifest lines use |
| `log.jsonl` | every event, as it happens: when each call starts and ends (`call`, `end`), verdicts, questions, answers |
| `performed.jsonl` | what actually happened: one line per access performed, as it is performed, with who performed it and whether it worked |
| `artifacts/` | the Cedar files of each check, one folder per call, named by the call's number (slangGraph graphs only) |

Every line has the call's number (`call`), so the files can be read side by side:

```sh
jq -c 'select(.event=="call" or .event=="end")' log.jsonl     # how each call started and ended
jq -r '"\(.call).\(.n) \(.by): \(.action) \(.object) \(if .ok then "ok" else .error end)"' performed.jsonl
```

The folder is removed, whole, when the session ends: at `store.end()` or `executor.close()`, or when the program
exits. It is kept, and its path printed, when something went wrong: a call raised, the engine failed, or the program
ended with an uncaught exception. To keep it always, give the store a name, drop its exit handler, and do not end it:

```python
import atexit

store = SessionStore(root="runs/mine")   # the folder is runs/mine-<YYYYmmdd>-<HHMMSS>
atexit.unregister(store.end)
print(store.root)
```
