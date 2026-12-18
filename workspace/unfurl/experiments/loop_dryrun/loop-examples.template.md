# Worked examples of the loop: the user's ordering examples, dry-run

Status: design check, first run 2026-12-08; regenerated 2026-12-10 with the rules the engine follows today.
These are the examples the user gave between 2026-12-01 and 2026-12-08 for why questions must be ordered.
Each one is run through the algorithm of [loop.md](loop.md) §3.

> **What the 2026-12-10 run follows.** Questions are asked as soon as their record is ready, wherever it
> sits in the code; the tool performs every access in program order, and **nothing is read ahead**
> (decision 39). A question that waits on a result is asked as soon as that result is in, while the tool
> is still at that line (decision 29). Every open is asked about at the `open` (decision 32). Writes
> through one handle are one question with the access that opened it (decision 38). The questions of
> every run are the ones the engine asks ([tests/test_loop_examples.py](../tests/test_loop_examples.py),
> [tests/loop_fixtures.py](../tests/loop_fixtures.py)).
>
> The first run (2026-12-08) read ahead: the engine performed an allowed read before the tool reached it
> when other questions waited on it. With it, all five of E3's questions came before the first delete;
> without it, the report's question comes after the deletes (E3 below).
>
> One difference remains: here `when` is written as an expression over results; the engine names
> condition records instead (decision 27, [loop.md](loop.md) §2).

<!-- Generated from experiments/loop_dryrun/loop-examples.template.md by build_doc.py; edit the template. -->

**How this was produced.** The code is in
[experiments/loop_dryrun/](../experiments/loop_dryrun/); its README gives the
commands.
- The **access records** are written by hand from each tool's code
  ([examples.py](../experiments/loop_dryrun/examples.py)). They are what the
  analysis must output; the real analysis (`specialize.analyse`) produces them
  since Phase A.
- The **algorithm** is a dry-run version of loop.md §3
  ([algorithm.py](../experiments/loop_dryrun/algorithm.py)). Performing an
  access returns a value from a table, so nothing on disk changes.
- **Cedar is real.** Every check runs the `cedar` program (4.15.0) against the
  permits stored for alice in that session, and every yes writes a real permit.
- **The compiled program of E2b is stepped for real** with seccomp user
  notification ([binary_step.py](../experiments/loop_dryrun/binary_step.py)).
- **The stored manifests and permits were checked with slangGraph's own parser
  and authorizer** (§9).

Unless an example says otherwise, the principal is `alice`, the session is
`s-0001`, and every question is answered yes. That is the development default
(decision 20); on a terminal, the person types the answer.

## How to read an example

**The access record** (loop.md §2) is `⟨where, action, resource, context,
when⟩`. `@n` is the result of access `n`. The last two columns are derived when
the call starts:
- **waits** is every earlier access this one depends on, through its fields or
  through an exit before it, along the whole chain;
- **hops** is how many of those have not been performed yet. A record is ready
  to ask when hops is 0.

**The dry run** prints one line per event:

| Line | Meaning |
| --- | --- |
| `ask Qn` | a question on standard input, and the answer. Writes through one handle are one question with the access that opened it, joined by `+` (decision 38) |
| `cedar ... allow` | a stored permit allows it: no question |
| `perform ... by the tool` (or a program) | the tool does it while it runs, at its own line. For a read by name the engine performs it there and hands the tool the copy (loop.md §4) |
| `perform ... by the engine, at the shell's stop` | E7's script: read once, when the tool reaches the program that runs it; the program runs that copy |
| `result` | a result that other records wait on is in: they are decided now, while the tool is still at that line (decision 29) |
| `prune` | step 1: it will not happen on this call |
| `exit ... not taken` | an exit's condition turned out false |
| `expand` | a record over "each line of @n" becomes one record per line |
| `analyse` | new records found in a result: a script's own code |
| `stop` | the tool waits at a record whose question is still open |
| `end` | how the call ended, how many questions, and what was done besides reads |

On a terminal, each `ask` line is printed in full (loop.md §3.1):

```
[unfurl] cleanup (alice, session s-0001) wants to:
    delete file /srv/data/a.csv        cleanup.py:7, item 1 of the lines of /home/alice/jobs/tonight.txt
  Allow for this session? [y/N]
```

**What is stored.**
- **One permit per yes**, in alice's policy for that session (loop.md §3.2). Each
  example shows its first permit in full and lists the others.
- **The manifest lines**, per tool (loop.md §6). They are shown as a slangGraph
  tool block with the objects written out; the engine binds them as variables
  ([runtime_classes.py](../runtime_classes.py), module docstring).
- **The classes**, declared the way the engine declares them today
  ([runtime_classes.py](../runtime_classes.py), `class_declaration`):

```
class file {
  operations read write delete list stat
  object path
  normalizer unfurl.exact
  attrs source
  enforced_by framework
}
```

`env`, `proc` and `db` are declared the same way, from [vocab.py](../vocab.py)
(`db` has `open`, `read` and `write`).

The tool owner's side of each check is generated from the records and never
says no ([runtime_classes.py:48-65](../runtime_classes.py#L48)). For `cleanup`
it is:

```cedar
permit (principal, action == slangGraph::Action::"call", resource == slangGraph::Tool::"cleanup");
permit (principal, action == slangGraph::Action::"env::read", resource) when { context.tool == slangGraph::Tool::"cleanup" };
permit (principal, action == slangGraph::Action::"file::delete", resource) when { context.tool == slangGraph::Tool::"cleanup" };
permit (principal, action == slangGraph::Action::"file::read", resource) when { context.tool == slangGraph::Tool::"cleanup" };
permit (principal, action == slangGraph::Action::"file::write", resource) when { context.tool == slangGraph::Tool::"cleanup" };
```

## Summary

| Example | The user's rule | First call | Later calls |
| --- | --- | --- | --- |
| [E1](#e1-an-open-that-is-never-used-export_report) | an open whose only use is in a branch not taken is never asked about; decision 32 replaced it for Python tools: every open is asked at the `open` | 3 questions | 0 |
| [E2](#e2-ask-first-what-can-end-the-tool-summarize) | read first the value that can end the tool; here it comes first in the code anyway | 2 | 0 in the same session; 2 in a new one |
| [E2b](#e2b-the-same-example-as-a-compiled-program-stepped-for-real) | the same, for a compiled program, stepped for real | 2 | 1 (the file, first read), then 0 |
| [E3](#e3-hops-follow-dependencies-not-position-cleanup) | hops follow dependencies: the deletes are asked before any delete; the report, whose name is read after them, after them | 5 | 0; a no to the second delete leaves nothing deleted, a no to the report leaves both deletes done |
| [E4](#e4-a-write-waits-for-the-read-its-data-comes-from-count_lines) | a write waits for the read its data comes from | 2 | 0; 2 in a new session |
| [E5](#e5-an-early-exit-ends-the-questions-deploy) | an early exit ends the questions | 1 | 2 when the exit is not taken |
| [E6](#e6-the-next-step-depends-on-a-writes-success-reserve) | the next step depends on a write's success: asked right after the `UPDATE` returns | 2: the connect and the `UPDATE` as one, the order file at a stop | 1, for the other branch |
| [E7](#e7-a-variable-names-a-script-run_hook) | a variable names a script: read it at the shell's stop, analyse it, run that copy | 4 (7 accesses) | 0 |

## E1. An open that is never used (`export_report`)

**The user's words** (2026-12-05): "first in the unconditional path ask access
to unknowns read them and minimze the accesses like weay open a resource then
just do nothing with in a branch depending on the first unknown and ince we have
access to first unknowns we enter that branch and find we dont even need that
file so never even ask for its access even though it was clearly being opened"

```python
 1  import os
 2  def export_report(name: str) -> str:
 3      tpl = open("/srv/templates/header.txt")             # @0: asked at the open (decision 32)
 4      style = os.environ.get("REPORT_STYLE", "brief")      # @1
 5      body = render(name)                                  # pure: no access
 6      if style == "full":
 7          body = tpl.read() + body                         # through @0's handle: no record of its own
 8      with open(f"/srv/reports/{name}.txt", "w") as out:   # @3
 9          out.write(body)
10      return "ok"
```

Called as `export_report("q3")` with `REPORT_STYLE=brief`.

**Access records:**

{{TABLE e1}}

`@3` waits on `@0` and `@1` because, in full mode, its data contains the header. Its hops is 2: two
accesses must happen before it can be asked.

The user's rule was that an open whose only use is in a branch not taken is never asked about. The first
dry run placed the read-only open at its first use (line 7) and pruned it in brief mode. Decision 32 chose
the simpler rule for Python tools: the open is asked about at the `open`, because the tool's own `open`
runs there. A stepped program still gets a stand-in at a read-only open (E2b).

**Dry run:**

```
{{RUN E1, REPORT_STYLE=brief: cold run}}
```

- The open and `REPORT_STYLE` are asked before the tool starts. The report waits on both, so it is asked
  once the tool has read `REPORT_STYLE`, at line 4, before it reaches line 8.

**Again, in the same session, with `REPORT_STYLE=full`:**

```
{{RUN E1, REPORT_STYLE=full: same session}}
```

Every access is covered by a permit of the first call: nothing is asked.

**Stored:**

{{MANIFEST export_report}}

{{PERMITS export_report s-0001}}

## E2. Ask first what can end the tool (`summarize`)

**The user's words** (2026-12-07): "for a program for which we have binary and
not the source code: we might need to do an interpret approach and we can be
smart about it. like binary says open ("abc.txt") read env["debug'] if
env["debug']==false then exit so be smart and not really ask for opening
"abc.txt" and just get "debug" first as it has the same start point but could
be shorter path end to the program."

This is the Python version of that example. E2b is the compiled program.

```python
1  import os
2  def summarize() -> str | None:
3      f = open("/srv/app/abc.txt")       # @0: asked at the open (decision 32)
4      debug = os.environ["DEBUG"]        # @1
5      if debug == "false":
6          return None                    # exit @x
7      return f.read()[:100]              # through @0's handle: no record of its own
```

**Access records:**

{{TABLE e2}}

The exit waits on `@1`. Both reads are ready at the start, so both are asked before the tool runs.
The first dry run placed the open at its first use (line 7), where it waited on `DEBUG` through the exit,
and read `DEBUG` ahead: one question with `DEBUG=false`. Asked at the `open` (decision 32), the file is a
question too; and `DEBUG` comes first in the code, so there is nothing to read ahead.

**Dry run, `DEBUG=false`:**

```
{{RUN E2, DEBUG=false}}
```

**`DEBUG=true`, same session:**

```
{{RUN E2, DEBUG=true (same session)}}
```

**In a new session, `DEBUG=true`:**

```
{{RUN E2, DEBUG=true (new session)}}
```

**Stored** (the permits are per session; both sessions store the same two lines):

{{MANIFEST summarize}}

{{PERMITS summarize s-0001}}

## E2b. The same example as a compiled program, stepped for real

The program ([reader.c](../experiments/loop_dryrun/reader.c)), compiled with
`cc`. The analysis does not read this source: it steps the compiled program.

```c
int main(void) {
    int fd = open("abc.txt", O_RDONLY);           /* opened first */
    const char *debug = getenv("DEBUG");           /* no system call: the environment is in memory */
    if (debug == NULL || strcmp(debug, "false") == 0)
        return 0;                                   /* ends here: abc.txt is never used */
    char buf[128];
    ssize_t n = read(fd, buf, sizeof buf - 1);      /* first use of abc.txt */
    if (n > 0) { buf[n] = 0; printf("reader printed: %s", buf); }
    return 0;
}
```

How the stepping works (loop.md §10):
- **At exec.** `proc::exec` is asked before the program starts. The program
  starts with an empty environment. The engine looks for variable names in the
  binary's strings, keeps those the tool's environment has (here only `DEBUG`),
  and asks about each one.
- **While it runs.** Each system call that names a resource is held.
  - The loader's reads fall under the base policy and are not asked about.
  - A read-only open gets a stand-in (`/dev/null`) and is not asked about.
  - The first `read` on that stand-in is asked. On yes, the real file is put at
    the same descriptor number, and the read goes on.

A record for a program has the system call as its `where`. Paths are shortened
to `…/out/bin`.

**`DEBUG=false`:**

```
{{BINARY 1}}
```

**`DEBUG=true`, same session:**

```
{{BINARY 2}}
```

**`DEBUG=true` again, same session:**

```
{{BINARY 3}}
```

**Stored:**

{{MANIFEST reader}}

{{PERMITS reader s-0001}}

## E3. Hops follow dependencies, not position (`cleanup`)

**The user's words** (2026-12-07): "for hops, i did not really mean execution
order. i meant the control flow. because user could refuse access to
OPEN(env["REPORT_MODE"]) so even though it is really down in the execution
order, if user refuses it, we cannot run the tool and we should abort."

```python
 1  import os
 2  DATA = "/srv/data"
 3
 4  def cleanup(job_path: str) -> str:
 5      names = [l.strip() for l in open(job_path) if l.strip()]   # @1
 6      for name in names:
 7          os.remove(os.path.join(DATA, name))                     # @2, one per name
 8      with open(os.environ["REPORT_MODE"], "a") as out:           # @3 the variable, @4 the file it names
 9          out.write(f"removed {len(names)} files\n")
10      return "done"
```

Called with `job_path=/home/alice/jobs/tonight.txt`. The job lists `a.csv` and
`b.csv`, and `REPORT_MODE` is `/srv/reports/cleanup.txt`.

**Access records:**

{{TABLE e3}}

The report write `@4` is the last thing the tool does, but it does not wait on
the deletes before it. It waits only on the job read (for its data) and on
`REPORT_MODE` (for its path): its hops is 2. The deletes wait only on the job
read. So the job read and `REPORT_MODE` are asked before the tool starts; the
deletes once the tool has read the job, before the first delete; and the report
once the tool has read `REPORT_MODE`. That read is at line 8, after the deletes,
and nothing is read ahead (decision 39), so the report's question comes after
the deletes.

**Dry run:**

```
{{RUN E3, every answer yes}}
```

**The report write refused** (a new session, so nothing is stored yet; the
answerer says no to `@4`):

```
{{RUN E3, the report write refused (new session)}}
```

Both files are deleted when the no comes. This is the cost of not reading ahead
(decision 39, [loop.md](loop.md) §15): the first dry run read `REPORT_MODE` ahead
of the tool and asked the report before any delete.

**The second delete refused** (a new session; the answerer says no to `@2[2]`):

```
{{RUN E3, the second delete refused (new session)}}
```

**The same refusal without the ordering.** Here each access is asked only when
the tool reaches it, which is what a plain run-time prompt does:

```
{{RUN E3, the second delete refused, without the ordering (each access asked when the tool reaches it)}}
```

With the ordering, both deletes are asked as soon as the job is read, so a no to
either comes before anything is deleted. Without it, `a.csv` is already gone
when the no comes.

The user named E3 as the model for writes (decision 24). Questions come early,
but the deletes and the report write are performed by the tool in program
order. If a delete failed, the tool would raise as it normally does, and the
count of removed files would never be written. This dry run does not simulate
failures.

**The next call, same session:**

```
{{RUN E3, warm: same session}}
```

**Stored:**

{{MANIFEST cleanup}}

{{PERMITS cleanup s-0001}}

## E4. A write waits for the read its data comes from (`count_lines`)

**The user's words** (2026-12-07): "and then again if it has a data dependency
on something earlier, like writing data that depends on len(names) then
ofcourse even though it is higher up in hops control flow, we still should not
ask user for it right now until its data dependency is asked first."

```python
1  STATS = "/srv/stats/lines.txt"
2
3  def count_lines(path: str) -> int:
4      n = sum(1 for _ in open(path))        # @1
5      with open(STATS, "a") as out:         # @2: its data needs n
6          out.write(f"{path} {n}\n")
7      return n
```

Called with `path=/home/alice/notes.txt`, a file of 42 lines.

**Access records:**

{{TABLE e4}}

`@2`'s path is a constant, so it is known at once. Its data is not: it waits on
`@1`. So it is asked once the tool has read `@1`, and the question shows the data
that will be written. The probe of 2026-12-08 asked such a write in the first round, which
broke this rule.

**Dry run:**

```
{{RUN E4, cold run}}
```

**The next call, same session:**

```
{{RUN E4, warm: same session}}
```

**A new session asks again** (a yes lasts for its session, decision 19):

```
{{RUN E4, a new session asks again}}
```

**Stored:**

{{MANIFEST count_lines}}

{{PERMITS count_lines s-0001}}

## E5. An early exit ends the questions (`deploy`)

**The user's words** (2026-12-07): "basically with hops i want to see if
something stops tool execution let us just stop it before asking for more
permissions that may not be needed."

```python
 1  import json, subprocess
 2
 3  def deploy(env_name: str) -> str:
 4      allowed = json.load(open("/etc/deploy/allowed.json"))      # @1
 5      if env_name not in allowed:
 6          return "refused: unknown environment"                   # exit @x
 7      subprocess.run(["/usr/local/bin/push", env_name], check=True)  # @2
 8      with open("/var/log/deploy.log", "a") as log:              # @3
 9          log.write(f"deployed {env_name}\n")
10      return "deployed"
```

Called with `env_name="staging"`. The allow-list holds only `prod`.

**Access records:**

{{TABLE e5}}

**Dry run:**

```
{{RUN E5, env_name="staging" is not allowed}}
```

**After `staging` is added to the allow-list (same session):**

```
{{RUN E5, the file now allows "staging" (same session)}}
```

**Stored:**

{{MANIFEST deploy}}

{{PERMITS deploy s-0001}}

## E6. The next step depends on a write's success (`reserve`)

**The user's words** (2026-12-07): "'A write or a delete is never a pivot.' a
further action could still depend on success of that write/delete etc??" And
(2026-12-07): "we cannot really stage writes because what if there is a
database write and my next stpe denepnds on its success?"

```python
 1  import json, sqlite3
 2  DB = "/srv/shop/stock.db"
 3
 4  def reserve(item: str) -> str:
 5      con = sqlite3.connect(DB)                                                         # @1
 6      cur = con.execute("UPDATE stock SET n = n - 1 WHERE id = ? AND n > 0", (item,))   # @2
 7      con.commit()
 8      if cur.rowcount == 1:
 9          with open(f"/srv/shop/orders/{item}.json", "w") as f:                         # @3
10              json.dump({"item": item}, f)
11          return "reserved"                                                             # exit @x
12      with open("/srv/shop/backorders.txt", "a") as f:                                  # @4
13          f.write(item + "\n")
14      return "backordered"
```

Called with `item="sku-7"`.

**Access records:**

{{TABLE e6}}

`@3` and `@4` wait on `@2`'s result, so their questions wait until the tool has
done the `UPDATE`. They are decided as soon as it returns, while the tool is still
at line 6, before the commit (decision 29).

**`@2` waits for `@1`, but only to be performed** (the user, 2026-12-08;
decision 26). The `UPDATE` runs through the connection `@1` opens, so the tool
does it only after the connect. Its question does not wait: both records are
ready (hops 0). A write through a handle is asked in one question with the access
that opened it (decision 38), so the connect and the `UPDATE` are one question,
before running. `waits` lists only what a question needs, so it shows `-` for
`@2`; the "happens after" edge is `after @1` in `when` (decision 23).

**Dry run, the `UPDATE` changes one row:**

```
{{RUN E6, the UPDATE changes 1 row}}
```

**Out of stock, same session: the `UPDATE` changes no row:**

```
{{RUN E6, out of stock: the UPDATE changes 0 rows (same session)}}
```

**Stored:**

{{MANIFEST reserve}}

{{PERMITS reserve s-0001}}

## E7. A variable names a script (`run_hook`)

**The user's words** (2026-12-01): "there could also be cases where a tool
reads a file and then executes data within it". And (2026-12-03): "now it could
happen that the environment variable specifies a file name which we have to read
and execute ... what happens if we need to read from table whose name is for eg
in an environment variable but then it changes between runs". Then: "for the
environment variables and config files and rows: let us pin them from the dry
run".

```python
1  import os, subprocess
2
3  def run_hook() -> str:
4      script = os.environ["HOOK_SCRIPT"]                    # @1
5      subprocess.run(["/bin/sh", script], check=True)       # @2 read the script first, @3 run it
6      return "ok"
```

`HOOK_SCRIPT` is `/srv/hooks/nightly.sh`, which holds:

```sh
1  cp /srv/in/daily.csv /srv/out/daily.csv
2  echo 'hook done' >> /var/log/hooks.log
```

**Access records** before the script is read:

{{TABLE e7}}

Once `@2` is read, the analysis of the script adds `@4` to `@7`, each `after @3`
(it happens once the shell runs). Here that shell analysis is written by hand;
the engine has one since Phase B (`scripts.py`,
[scripts-and-failure-analysis.md](scripts-and-failure-analysis.md)).

**Dry run:**

```
{{RUN E7, cold run}}
```

- `HOOK_SCRIPT` is asked before the tool starts, and the script read once the
  tool has read `HOOK_SCRIPT`.
- The script is read when the tool reaches `subprocess.run`, by the engine, once.
  Its records are analysed at once, and decided at that stop, before the shell
  starts: the exec of `/bin/sh`, the exec of `cp` and the two writes as one
  question (decision 38), the read of the input on its own.
- `/bin/sh` runs the copy that was read and analysed (pinned, loop.md §4). If
  the file changes after the questions, the changed version does not run.

**The next call, same session:**

```
{{RUN E7, warm: same session}}
```

**Stored:**

{{MANIFEST run_hook}}

{{PERMITS run_hook s-0001}}

## 9. Checked with slangGraph

[verify_slanggraph.py](../experiments/loop_dryrun/verify_slanggraph.py)
gives slangGraph each tool's stored lines, with the class declarations above.
It checks three things:
- slangGraph's parser accepts the stored lines (`parse_security_manifest`);
- slangGraph's authorizer (`CedarObjectAuthorizer.authorize`), given the owner
  ceiling and alice's permits for session `s-0001`, keeps every line;
- in another session, which has no answers yet, the same call is refused.

```
{{VERIFY}}
```

- Every stored manifest parses.
- In session `s-0001` every line is kept.
- In another session every call is refused at the caller's check
  (`dac:envelope`). So a yes lasts for its session.
- **Kept lines from another session.** In the first dry run (2026-12-08),
  `summarize` asked only about `DEBUG` in session `s-0001` (`DEBUG=false`, the
  open placed at its first use), and its call in session `s-0002`
  (`DEBUG=true`) kept `file read /srv/app/abc.txt` in the tool's manifest.
  - As a `need` line, that line refused a session-1 call that never read the
    file.
  - As a `want` line, slangGraph dropped it and kept the rest.
  - This led to a proposal to authorize each call on its own lines (`need`) and
    keep the rest as `want`. The user chose something simpler (decision 22):
    learned lines live for one session and are removed when it ends, and only
    one session is assumed.

  Since decision 32 the open is asked in both sessions, so both store the same
  lines and the 2026-12-10 run no longer shows this.
- **A session with no answers yet cannot be handed to slangGraph at all.**
  `CedarPolicySet` refuses an empty caller policy
  ([object_policy.py:466](../../../libs/prebuilt/langgraph/prebuilt/security/object_policy.py#L466)).
  The check above therefore gives that session one unrelated permit (for `bob`).
  The engine must ask before it calls slangGraph.

## 10. What the dry run changed in the design

1. **Question order inside a round** was first "the records an exit depends on
   first, then program order".
   - In E6 that asked about the `UPDATE` before the connection it runs on.
   - A no to any question ends the call, so no order of questions saves
     questions.
   - The rule moved to step 4, where it picked which read to do first; the reads
     an exit depends on can prune later questions. Questions are now in program
     order. (Step 4, reading ahead, was removed by decision 39 on 2026-12-10.)
2. **A write whose data comes from a read waits for that read** (E4). The probe
   of 2026-12-08 had asked such a write early; that broke the user's rule.
3. **Kept manifest lines** (§9) live for one session (decision 22), so lines
   from another session never reach a call.
4. **An empty session** cannot be given to slangGraph (§9).
5. **A program's environment** is decided at exec, from the names in its
   strings (E2b). This is a heuristic: a name built at run time is missed.
6. **The stand-in and the swap at the first read** work on this kernel (E2b).
   This is the binary version of "a read-only open sits at its first use".
7. **The user's E6 rule** (decision 26): `@2` is performed only after `@1`, but
   it is asked with `@1`; since decision 38 the two are one question. Failures
   of allowed accesses are not simulated (decision 24).
8. **Regenerated on 2026-12-10** with decisions 29, 32, 38 and 39. Without
   reading ahead, E3's report is asked after the deletes; E1 asks 3 questions and
   E2 asks 2 (the open is asked at the `open`); E6 asks 2 (the connect and the
   `UPDATE` as one); E7 asks 4 (the shell's exec, `cp`'s exec and the script's
   writes as one). Every count is the engine's.
