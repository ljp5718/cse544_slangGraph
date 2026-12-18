"""unfurl example 1: a slangGraph tool that asks before it touches a file.

The tool reads the first line of a note. Nothing allows that yet, so when the call reaches the read, the engine
asks you on the terminal. Answer `y`. The same call is then made a second time: your yes is now a Cedar permit for
the rest of the session, so nothing is asked. At the end the script shows, from code, what the session recorded.

No manifest and no policy are written by hand, unlike the original examples: the engine reads the tool's code,
works out what it will touch, and asks for what nothing allows.

Run from the repository root, after the two `export` lines of workspace/unfurl/README.md:

    .uv-venv/bin/python workspace/unfurl/examples/graph_01_quickstart.py          # you answer
    .uv-venv/bin/python workspace/unfurl/examples/graph_01_quickstart.py --yes    # yes to every question

Try answering `n`: the model then gets an error message instead of the note, and the second call asks again.
"""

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
def read_note(path: str) -> str:
    """Return the first line of a note."""
    with open(path, encoding="utf-8") as note:
        return note.readline().strip()


# A small folder for the example to work in; it is removed at the end.
world = tempfile.mkdtemp(prefix="unfurl-example-")
note = os.path.join(world, "notes", "today.txt")
os.makedirs(os.path.dirname(note))
with open(note, "w", encoding="utf-8") as f:
    f.write("Water the plants.\n")

# The engine takes the place of slangGraph's host executor. It asks on the terminal (`StdinAnswerer`), and keeps
# what the session learns in a new folder (`SessionStore`; see the README).
answerer = AlwaysYes() if "--yes" in sys.argv else StdinAnswerer()
store = SessionStore()
security, executor = secure_loop([read_note], answerer=answerer, store=store)

builder = StateGraph(MessagesState)
builder.add_node("tools", ToolNode([read_note]))
builder.add_edge(START, "tools")
graph = builder.compile(security=security)

# This is the identity Cedar sees as `slangGraph::User::"alice"`.
principal = Principal("alice", frozenset(), frozenset(), "session-1")
config = with_principal({}, principal, modules=security.modules)

try:
    for number in (1, 2):
        result = graph.invoke(
            {
                "messages": [
                    AIMessage(
                        content="",
                        tool_calls=[
                            {
                                "name": "read_note",
                                "args": {"path": note},
                                "id": f"call-{number}",
                            }
                        ],
                    )
                ]
            },
            config=config,
        )
        message = result["messages"][-1]
        asked = len(executor.reports[-1].outcome.questions)
        print(f"call {number}: the model sees {message.content!r} ({message.status}); questions asked: {asked}")

    # What the session recorded, read from code.
    report = executor.reports[-1]
    print("\nThe manifest the engine handed to slangGraph for the last call, and its variable:")
    print(report.manifest.strip())
    print(report.bindings)
    print(f"\nThe session's folder, {store.root}, holds:")
    for name in sorted(os.listdir(store.root)):
        print(f"  {name}")
    performed = store.root / "performed.jsonl"
    if performed.exists():
        print("\nperformed.jsonl, what actually happened:")
        print(performed.read_text(encoding="utf-8").strip())
finally:
    executor.close()  # the session ends: its folder is removed, unless something went wrong in it
    shutil.rmtree(world, ignore_errors=True)
