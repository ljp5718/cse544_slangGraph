"""unfurl example 3: a Cedar policy decides first; the engine asks only about the rest.

The application hands the engine a policy and a forbid, written in Cedar as in the original examples:

- POLICY lets alice read anything under docs/ through `read_file`. Those reads are allowed with no question.
- FORBIDS refuses any read under secrets/. Those are refused with no question either: no answer can allow them.

Anything else is asked. One message asks for three reads at once: docs/guide.txt (the policy allows it),
notes/todo.txt (asked: answer `y`), and secrets/key.txt (forbidden). At the end the script prints what your yes
added to the session's policy: a permit for that read, and the `file::stat` permit that comes with it.

Run from the repository root, after the two `export` lines of workspace/unfurl/README.md:

    .uv-venv/bin/python workspace/unfurl/examples/graph_03_policy.py          # you answer
    .uv-venv/bin/python workspace/unfurl/examples/graph_03_policy.py --yes    # yes to every question
"""

import json
import os
import shutil
import sys
import tempfile

from langchain_core.messages import AIMessage
from langchain_core.tools import tool
from langgraph.graph import START, MessagesState, StateGraph
from langgraph.prebuilt import ToolNode
from langgraph.prebuilt.security import Principal, with_principal

from unfurl.answer import AlwaysYes, StdinAnswerer
from unfurl.loop_executor import secure_loop
from unfurl.session import SessionStore


@tool
def read_file(path: str) -> str:
    """Return the first line of a text file."""
    with open(path, encoding="utf-8") as f:
        return f.readline().strip()


# A small folder for the example to work in; it is removed at the end.
world = tempfile.mkdtemp(prefix="unfurl-example-")
for name, text in {"docs/guide.txt": "Read me first.\n", "notes/todo.txt": "Buy milk.\n", "secrets/key.txt": "hunter2\n"}.items():
    os.makedirs(os.path.dirname(os.path.join(world, name)), exist_ok=True)
    with open(os.path.join(world, name), "w", encoding="utf-8") as f:
        f.write(text)

# Objects are named by their canonical path in `resource.selector`; `like` with `*` also matches `/`, so the
# pattern covers every file under the folder.
POLICY = f"""
permit (
  principal == slangGraph::User::"alice",
  action == slangGraph::Action::"file::read",
  resource
) when {{
  context.tool == slangGraph::Tool::"read_file" &&
  resource.selector like {json.dumps(os.path.join(world, "docs") + "/*")}
}};
"""

FORBIDS = f"""
forbid (
  principal,
  action == slangGraph::Action::"file::read",
  resource
) when {{
  resource.selector like {json.dumps(os.path.join(world, "secrets") + "/*")}
}};
"""

answerer = AlwaysYes() if "--yes" in sys.argv else StdinAnswerer()
store = SessionStore()
security, executor = secure_loop([read_file], policy=POLICY, mac_forbids=FORBIDS, answerer=answerer, store=store)

builder = StateGraph(MessagesState)
builder.add_node("tools", ToolNode([read_file]))
builder.add_edge(START, "tools")
graph = builder.compile(security=security)

principal = Principal("alice", frozenset(), frozenset(), "session-1")
config = with_principal({}, principal, modules=security.modules)

wanted = ["docs/guide.txt", "notes/todo.txt", "secrets/key.txt"]
try:
    result = graph.invoke(
        {
            "messages": [
                AIMessage(
                    content="",
                    tool_calls=[
                        {"name": "read_file", "args": {"path": os.path.join(world, name)}, "id": f"call-{number}"}
                        for number, name in enumerate(wanted, 1)
                    ],
                )
            ]
        },
        config=config,
    )
    # The calls of one message run one at a time, in no fixed order: match each report to its path.
    asked = {report.args["path"]: len(report.outcome.questions) for report in executor.reports}
    for name, message in zip(wanted, result["messages"][1:]):
        content = message.content.replace(world, "<world>")
        print(f"{name}: questions asked: {asked[os.path.join(world, name)]}; the model sees ({message.status}) {content!r}")

    print("\nWhat your yes added to the session's policy:")
    print(store.permits_text().replace(world, "<world>"))
finally:
    executor.close()
    shutil.rmtree(world, ignore_errors=True)
