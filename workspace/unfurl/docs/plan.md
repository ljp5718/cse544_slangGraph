# The plan: the walker's node list

Code: [plan.py](../plan.py). The walker of the analysis ([analyzer.md](analyzer.md))
builds one plan per walk, as its own working state: ids for the accesses, the reads
each value depends on, the gaps and the unmodelled calls. `specialize.analyse` turns
the walk into `S`, the records the engine works on ([records.md](records.md)), and
drops the plan. The tests read it through [tests/walker.py](../tests/walker.py)
(`plan_of`).

Until 2026-12-10 the plan was also the output of the first pipeline: its executor
asked about `ask_now()`, refused a plan that was not `settled`, and wrote the
manifest from it. That pipeline was removed. The methods in §4 are still there and
tested, but nothing in the engine reads them.

## 1. What a plan is

A plan is everything the analyzer worked out about one call before it runs:

- **accesses**: each place where the call will ask the operating system for
  something (`ResourceNode`, [plan.py:49](../plan.py#L49));
- **gaps**: code the analyzer could not follow (`Gap`, [plan.py:123](../plan.py#L123));
- **unmodelled calls**: library calls on no list, noted but not followed
  (`OpaqueCall`, [plan.py:138](../plan.py#L138)).

The running example is this tool:

```python
def nightly(job: str, out: str) -> str:
    mode = os.environ.get("REPORT_MODE", "local")              # 1
    names = json.load(open(job))                               # 2
    for name in names:
        os.remove(f"/srv/data/{name}")                         # 3
    if mode == "upload":
        subprocess.run(["/usr/bin/rsync", out, "backup:/reports/"])   # 4
    Path(out).write_text(f"removed {len(names)} files\n")      # 5
    with open("/srv/tool/audit.log", "a") as f:                # 6
        f.write("nightly ran\n")
```

Its plan for `job=/srv/jobs/nightly.json`, `out=/home/alice/report.txt`, before
anything is read (real output of `plan_of`, re-run on 2026-12-10):

```
#1  hop 1  pivot   env::read REPORT_MODE                chosen by tool
#2  hop 2  pivot   file::read /srv/jobs/nightly.json    chosen by caller   = argument `job`
#3  hop 3  blind   file::delete <named by #2>           chosen by data     only if #2  repeated
#4  hop 3  opaque  proc::exec /usr/bin/rsync            chosen by data     only if #1
#5  hop 3  known   file::write /home/alice/report.txt   chosen by caller   = argument `out`
#6  hop 4  known   file::write /srv/tool/audit.log      chosen by tool
```

## 2. The fields of one access

| Field | Meaning | In #3 |
| --- | --- | --- |
| `id` | number in the plan | 3 |
| `cls`, `op` | class and operation | `file`, `delete` |
| `obj` | the object's canonical name, or none if not known yet | none |
| `obj_deps` | reads whose values name the object | {2} |
| `guard` | what decides whether it happens: read ids, `error` (only if something in a `try` failed), `?` (something not modelled) | {2} |
| `preds` | the accesses that come right before it in the code | {2} |
| `repeated` | inside a loop | yes |
| `code` | runs code we cannot see into | no |
| `arg` | the argument whose value is exactly the object | none |
| `named_by`, `chosen_by` | origins of the object and of the branch, used for `source` | {2} |
| `hops` | position in execution order (see §5) | 3 |
| `site` | file and line in the tool | the `os.remove` line |

## 3. The four kinds, as the code defines them

`kind` ([plan.py:75](../plan.py#L75)) is decided in this order:

| Kind | Rule | In the example |
| --- | --- | --- |
| blind | the object is not known yet | #3 (which files to delete comes from the job file) |
| opaque | it runs code we cannot see into (a program, `eval`) | #4 rsync |
| pivot | a later access waits on what it returns, for a name or a branch | #1 (its value picks the branch), #2 (its content names files) |
| known | none of the above | #5, #6 |

Other terms used in the printout:

- **certain** ([plan.py:70](../plan.py#L70)): the object is known and there is no
  guard. Here #1, #2, #5 and #6 are certain.
- **only if #n**: the guard.
- **chosen by** (`source`, [plan.py:85](../plan.py#L85)): `tool` if nothing outside
  the tool's code influenced the access, `caller` if an argument did, `data` if
  something read did.

A pivot is usually a read. A write or delete can also be one when the tool
branches on whether it succeeded, for example in a `try`/`except`. The code
marks those later accesses with the guard `error`, which cannot be known before
the run.

## 4. What the plan can answer

| Question | Method |
| --- | --- |
| Does the call touch nothing? | `pure` ([plan.py:162](../plan.py#L162)): no accesses and no gaps |
| Is everything known, with nothing left to read? | `settled` ([plan.py:171](../plan.py#L171)): every access known and certain, no gaps |
| Is the list the whole story? | `complete` ([plan.py:181](../plan.py#L181)): settled, and no unmodelled calls |
| Which accesses are certain now? | `ask_now()`, `operations()` |
| What does each uncertain access wait on? | `waiting()` |
| Which reads should be done next? | `next_to_unfurl()` |

`finalize()` ([plan.py:186](../plan.py#L186)) fills in `kind` and `hops` after the walk.

Unmodelled calls do not stop a plan from being `settled`. In `S` each one is an
`unknown::call` record, which is decided like any other ([DESIGN.md](../DESIGN.md)
decision 16).

## 5. What replaced the plan

The question order this section once proposed (questions in the order the tool
reaches the accesses, a no ends the call, a question waits for the values it
needs) and the Cedar-shaped record it proposed were built differently: each
access is a record `⟨where, action, resource, context, when⟩` in `S`, a question
is asked as soon as its record is ready, and the tool performs every access in
program order, with nothing read ahead (DESIGN.md decisions 27-29 and 39;
[records.md](records.md), [loop.md](loop.md) §2-§3). For `nightly` the engine
asks about `REPORT_MODE` and the job file before the tool runs, and about the
deletes, the report and the log once the tool has read the job file.

Tests: [tests/test_specialize.py](../tests/test_specialize.py) checks the
walker's plans field by field; see [tests.md](tests.md).
