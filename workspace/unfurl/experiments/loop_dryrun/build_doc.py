"""Fill docs/loop-examples.md from its template with the dry run's real output.

Run after examples.py, binary_step.py and verify_slanggraph.py (README.md has the order):
    python3 -I fragments.py > out/fragments.txt
    python3 -I build_doc.py

Placeholders in the template:
    {{TABLE e1}}                 the access records of an example, as a markdown table
    {{RUN <title>}}              one dry run's transcript (without the records table)
    {{BINARY <n>}}               the n-th stepped run of the compiled program
    {{MANIFEST <tool>}}          the stored manifest lines, as a slangGraph tool block
    {{PERMITS <tool> <session>}} the stored permits: the first in full, the rest as a table
    {{VERIFY}}                   the output of verify_slanggraph.py
"""

import os
import re

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "out")
DOC = os.path.join(HERE, "..", "..", "docs", "loop-examples.md")
TEMPLATE = os.path.join(HERE, "loop-examples.template.md")


def sections(path, marker):
    found, key, body = {}, None, []
    for line in open(path).read().splitlines():
        if line.startswith(marker):
            if key is not None:
                found[key] = "\n".join(body).strip("\n")
            key, body = line[len(marker):].strip(), []
        elif key is not None:
            body.append(line)
    if key is not None:
        found[key] = "\n".join(body).strip("\n")
    return found


# `sections` reads up to the next line that starts with its own marker, so the last section of each kind runs on
# into the sections of the other kind. Cut both kinds at the next `====` line, whichever kind it is.
tables = {k: v.split("\n==== ")[0] for k, v in sections(os.path.join(OUT, "fragments.txt"), "==== TABLE ").items()}
runs = {k: v.split("\n==== ")[0] for k, v in sections(os.path.join(OUT, "fragments.txt"), "==== RUN ").items()}
binary = [b.strip("\n") for b in open(os.path.join(OUT, "dryrun_binary.txt")).read().split("### binary:")[1:]]


SHORT = (os.path.join(OUT, "bin"), "…/out/bin")


def manifest(tool):
    lines = open(os.path.join(OUT, tool, "manifests", f"{tool}.lines")).read().replace(*SHORT).splitlines()
    body = "".join(f"  {l}\n" for l in lines)
    return f"```\ntool {tool} {{\n  runs inprocess\n{body}  returns normal\n}}\n```"


def permits(tool, session):
    text = open(os.path.join(OUT, tool, "permits", "alice", f"{session}.cedar")).read().replace(*SHORT)
    blocks = [b for b in re.split(r"(?=@unfurl)", text) if b.strip()]
    first = blocks[0].strip()
    out = [f"```cedar\n{first}\n```"]
    if len(blocks) > 1:
        out.append("\nThe others are written the same way, one per yes:\n")
        out.append("| where | action | resource.selector |")
        out.append("| --- | --- | --- |")
        for b in blocks[1:]:
            where = re.search(r'@where\("([^"]*)"\)', b).group(1)
            action = re.search(r'slangGraph::Action::"([^"]*)"', b).group(1)
            sel = re.search(r'resource\.selector == "([^"]*)"', b).group(1)
            out.append(f"| {where} | `{action}` | `{sel}` |")
    return "\n".join(out)


def fill(match):
    kind, arg = match.group(1), match.group(2).strip()
    if kind == "TABLE":
        return tables[arg]
    if kind == "RUN":
        return runs[arg]
    if kind == "BINARY":
        text = binary[int(arg) - 1]
        return "\n".join(l for l in text.splitlines()[1:] if l.strip())
    if kind == "MANIFEST":
        return manifest(arg)
    if kind == "PERMITS":
        tool, session = arg.split()
        return permits(tool, session)
    if kind == "VERIFY":
        return open(os.path.join(OUT, "verify.txt")).read().strip("\n")
    raise KeyError(kind)


text = re.sub(r"\{\{(TABLE|RUN|BINARY|MANIFEST|PERMITS|VERIFY) ?([^}]*)\}\}", fill, open(TEMPLATE).read())
open(DOC, "w").write(text)
print(f"wrote {os.path.relpath(DOC, HERE)}: {len(text.splitlines())} lines")
