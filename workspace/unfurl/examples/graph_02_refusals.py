"""unfurl example 2: what the model sees when the answer is no.

There are two kinds of no, and slangGraph reports them differently:

1. No before the tool starts. One message asks for two deletes at once. The engine asks about each one; the answers
   below say yes to the old log and no to the important file. The graph returns two tool messages: one done, one an
   error that names what was refused. The important file is still there.
2. No while the tool runs. A tool reads a list of files and deletes them. Which files, the engine learns only from
   the list, so it asks when the tool reaches the deletes, about both before deleting either. A no to one of them
   ends the call: slangGraph raises `HostExecutionError` out of the graph, and neither file is deleted.

The answers come from a rule written in code (`Scripted`: no to any question naming one of these files), so the
example runs the same way every time. Use `StdinAnswerer()` instead to answer yourself.

Run from the repository root, after the two `export` lines of workspace/unfurl/README.md:

    .uv-venv/bin/python workspace/unfurl/examples/graph_02_refusals.py
"""

import json
import os
import shutil
import tempfile

from langchain_core.messages import AIMessage
from langchain_core.tools import tool
from langgraph.graph import START, MessagesState, StateGraph
from langgraph.prebuilt import ToolNode
from langgraph.prebuilt.security import HostExecutionError, Principal, with_principal

from unfurl.answer import Scripted
from unfurl.loop_executor import secure_loop
from unfurl.session import SessionStore


@tool
def delete_file(path: str) -> str:
    """Delete one file."""
    os.remove(path)
    return f"deleted {os.path.basename(path)}"


@tool
def delete_listed(list_path: str) -> str:
    """Delete every file named in a list file, from the list's own folder."""
    with open(list_path, encoding="utf-8") as listing:
        names = [line.strip() for line in listing if line.strip()]
    for name in names:
        os.remove(os.path.join(os.path.dirname(list_path), name))
    return f"deleted {len(names)} files"


# A small folder for the example to work in; it is removed at the end.
world = tempfile.mkdtemp(prefix="unfurl-example-")
files = {
    "tmp/old.log": "old\n",
    "keep/important.txt": "keep me\n",
    "cleanup/list.txt": "a.tmp\nb.tmp\n",
    "cleanup/a.tmp": "a\n",
    "cleanup/b.tmp": "b\n",
}
for name, text in files.items():
    os.makedirs(os.path.dirname(os.path.join(world, name)), exist_ok=True)
    with open(os.path.join(world, name), "w", encoding="utf-8") as f:
        f.write(text)
path = lambda name: os.path.join(world, name)  # noqa: E731
exists = lambda name: "still there" if os.path.exists(path(name)) else "deleted"  # noqa: E731

# Yes to every question except those naming the important file or b.tmp.
answerer = Scripted([path("keep/important.txt"), path("cleanup/b.tmp")])
store = SessionStore()
security, executor = secure_loop([delete_file, delete_listed], answerer=answerer, store=store)

builder = StateGraph(MessagesState)
builder.add_node("tools", ToolNode([delete_file, delete_listed]))
builder.add_edge(START, "tools")
graph = builder.compile(security=security)

principal = Principal("alice", frozenset(), frozenset(), "session-1")
config = with_principal({}, principal, modules=security.modules)

try:
    # 1. Two calls in one message; the answer to the second is no, before it starts.
    result = graph.invoke(
        {
            "messages": [
                AIMessage(
                    content="",
                    tool_calls=[
                        {"name": "delete_file", "args": {"path": path("tmp/old.log")}, "id": "call-1"},
                        {"name": "delete_file", "args": {"path": path("keep/important.txt")}, "id": "call-2"},
                    ],
                )
            ]
        },
        config=config,
    )
    print("1. Two deletes in one message:")
    for message in result["messages"][1:]:
        print(f"   {message.tool_call_id}: {message.status}: {message.content.replace(world, '<world>')}")
    print(f"   old.log is {exists('tmp/old.log')}; important.txt is {exists('keep/important.txt')}")

    # 2. A no while the tool runs: the call ends, and slangGraph raises it out of the graph.
    print("\n2. Delete what a list names, with a no to one of them:")
    try:
        graph.invoke(
            {
                "messages": [
                    AIMessage(
                        content="",
                        tool_calls=[
                            {"name": "delete_listed", "args": {"list_path": path("cleanup/list.txt")}, "id": "call-3"}
                        ],
                    )
                ]
            },
            config=config,
        )
    except HostExecutionError as exc:
        print(f"   the graph raised HostExecutionError: {str(exc).replace(world, '<world>')}")
    outcome = executor.reports[-1].outcome
    print(f"   the call ended {outcome.end!r} after {len(outcome.questions)} questions")
    print(f"   a.tmp is {exists('cleanup/a.tmp')}; b.tmp is {exists('cleanup/b.tmp')}")

    # How each call ended, as the session's log tells it.
    print("\nThe log's end events:")
    with open(store.root / "log.jsonl", encoding="utf-8") as log:
        for event in map(json.loads, log):
            if event["event"] == "end":
                print(f"   call {event['call']} ({event['tool']}): {event['end']}")
finally:
    executor.close()
    shutil.rmtree(world, ignore_errors=True)
