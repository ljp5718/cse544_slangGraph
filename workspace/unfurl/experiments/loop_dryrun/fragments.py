"""Print the record tables (markdown) and the dry-run transcripts, for docs/loop-examples.md."""
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import examples as ex  # noqa: E402
from algorithm import Run, Store, always_yes  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))


def code(text):
    return f"`{text}`"


def table(records):
    run = Run("t", "alice", "s", records(), {}, always_yes, Store("/nonexistent"))
    rows = ["| id | where | action | resource | context | when | waits | hops |", "| --- | --- | --- | --- | --- | --- | --- | --- |"]
    for r in run.live():
        if r.is_exit:
            rows.append(f"| {r.id} | {r.where} | exit | `{r.resource.text}` | | {code(r.when.text) if r.when else 'always'} | "
                        f"{','.join(sorted(run.waits(r))) or '-'} | |")
            continue
        res = code(r.resource.text) + (" (one record per item)" if r.each else "")
        when = [code(r.when.text)] if r.when else []
        if r.group:
            when.append(f"`after {r.group}`")   # goes through the handle r.group opened: delays only the performing
        rows.append(f"| {r.id} | {r.where} | `{r.action}` | {res} | {code(r.context.text) if r.context else ''} | "
                    f"{', '.join(when) or 'always'} | {','.join(sorted(run.waits(r))) or '-'} | {run.hops(r)} |")
    return "\n".join(rows)


for name in ("e1", "e2", "e3", "e4", "e5", "e6", "e7"):
    print(f"==== TABLE {name}")
    print(table(getattr(ex, f"{name}_records")))
text = open(os.path.join(HERE, "out", "dryrun_examples.txt")).read()
for block in text.split("\n### ")[0:]:
    block = block.strip()
    if not block:
        continue
    title, _, body = block.partition("\n")
    lines = [l for l in body.splitlines() if l.strip() and not l.startswith("    @") and not l.startswith("    id ")
             and "access records (the analysis output)" not in l and not l.startswith("call ")]
    print(f"==== RUN {title.lstrip('# ')}")
    print("\n".join(lines))
