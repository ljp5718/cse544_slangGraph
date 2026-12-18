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

| id | where | action | resource | context | when | waits | hops |
| --- | --- | --- | --- | --- | --- | --- | --- |
| @0 | export_report.py:3 | `file::read` | `/srv/templates/header.txt` |  | always | - | 0 |
| @1 | export_report.py:4 | `env::read` | `REPORT_STYLE` |  | always | - | 0 |
| @3 | export_report.py:8 | `file::write` | `/srv/reports/q3.txt` | `<report q3>, after the content of @0 in full mode` | always | @0,@1 | 2 |

`@3` waits on `@0` and `@1` because, in full mode, its data contains the header. Its hops is 2: two
accesses must happen before it can be asked.

The user's rule was that an open whose only use is in a branch not taken is never asked about. The first
dry run placed the read-only open at its first use (line 7) and pruned it in brief mode. Decision 32 chose
the simpler rule for Python tools: the open is asked about at the `open`, because the tool's own `open`
runs there. A stepped program still gets a stand-in at a read-only open (E2b).

**Dry run:**

```
  -- before running --
  ask Q1   export_report wants file::read /srv/templates/header.txt (export_report.py:3). Allow for session s-0001? [y/N] -> yes
  ask Q2   export_report wants env::read REPORT_STYLE (export_report.py:4). Allow for session s-0001? [y/N] -> yes
  -- the tool runs --
  perform @0 file::read /srv/templates/header.txt by the tool -> '<header>'
  perform @1 env::read REPORT_STYLE by the tool -> 'brief'
  result  @1 is in: the tool waits at export_report.py:4 while what waited on it is decided
  ask Q3   export_report wants file::write /srv/reports/q3.txt (export_report.py:8; data: '<report q3>'). Allow for session s-0001? [y/N] -> yes
  perform @3 file::write /srv/reports/q3.txt by the tool -> True
  end: returned; questions: 3; done besides reads: file::write /srv/reports/q3.txt
```

- The open and `REPORT_STYLE` are asked before the tool starts. The report waits on both, so it is asked
  once the tool has read `REPORT_STYLE`, at line 4, before it reaches line 8.

**Again, in the same session, with `REPORT_STYLE=full`:**

```
  -- before running --
  cedar   @0 file::read /srv/templates/header.txt: allow (stored permit)
  cedar   @1 env::read REPORT_STYLE: allow (stored permit)
  -- the tool runs --
  perform @0 file::read /srv/templates/header.txt by the tool -> '<header>'
  perform @1 env::read REPORT_STYLE by the tool -> 'full'
  result  @1 is in: the tool waits at export_report.py:4 while what waited on it is decided
  cedar   @3 file::write /srv/reports/q3.txt: allow (stored permit)
  perform @3 file::write /srv/reports/q3.txt by the tool -> True
  end: returned; questions: 0; done besides reads: file::write /srv/reports/q3.txt
```

Every access is covered by a permit of the first call: nothing is asked.

**Stored:**

```
tool export_report {
  runs inprocess
  file read /srv/templates/header.txt need
  env read REPORT_STYLE need
  file write /srv/reports/q3.txt need
  returns normal
}
```

```cedar
@unfurl("answer")
@session("s-0001")
@where("export_report.py:3")
permit (
  principal == slangGraph::User::"alice",
  action == slangGraph::Action::"file::read",
  resource
) when {
  context.tool == slangGraph::Tool::"export_report" &&
  resource.selector == "/srv/templates/header.txt"
};
```

The others are written the same way, one per yes:

| where | action | resource.selector |
| --- | --- | --- |
| export_report.py:4 | `env::read` | `REPORT_STYLE` |
| export_report.py:8 | `file::write` | `/srv/reports/q3.txt` |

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

| id | where | action | resource | context | when | waits | hops |
| --- | --- | --- | --- | --- | --- | --- | --- |
| @0 | summarize.py:3 | `file::read` | `/srv/app/abc.txt` |  | always | - | 0 |
| @1 | summarize.py:4 | `env::read` | `DEBUG` |  | always | - | 0 |
| @x | summarize.py:6 | exit | `return None` | | `@1 == "false"` | @1 | |

The exit waits on `@1`. Both reads are ready at the start, so both are asked before the tool runs.
The first dry run placed the open at its first use (line 7), where it waited on `DEBUG` through the exit,
and read `DEBUG` ahead: one question with `DEBUG=false`. Asked at the `open` (decision 32), the file is a
question too; and `DEBUG` comes first in the code, so there is nothing to read ahead.

**Dry run, `DEBUG=false`:**

```
  -- before running --
  ask Q1   summarize wants file::read /srv/app/abc.txt (summarize.py:3). Allow for session s-0001? [y/N] -> yes
  ask Q2   summarize wants env::read DEBUG (summarize.py:4). Allow for session s-0001? [y/N] -> yes
  -- the tool runs --
  perform @0 file::read /srv/app/abc.txt by the tool -> '<text>'
  perform @1 env::read DEBUG by the tool -> 'false'
  end: returned at summarize.py:6 (return None); questions: 2; done besides reads: nothing
```

**`DEBUG=true`, same session:**

```
  -- before running --
  cedar   @0 file::read /srv/app/abc.txt: allow (stored permit)
  cedar   @1 env::read DEBUG: allow (stored permit)
  -- the tool runs --
  perform @0 file::read /srv/app/abc.txt by the tool -> '<text>'
  perform @1 env::read DEBUG by the tool -> 'true'
  result  @1 is in: the tool waits at summarize.py:4 while what waited on it is decided
  exit    @x at summarize.py:6 not taken (@1 == "false" = False)
  end: returned; questions: 0; done besides reads: nothing
```

**In a new session, `DEBUG=true`:**

```
  -- before running --
  ask Q1   summarize wants file::read /srv/app/abc.txt (summarize.py:3). Allow for session s-0002? [y/N] -> yes
  ask Q2   summarize wants env::read DEBUG (summarize.py:4). Allow for session s-0002? [y/N] -> yes
  -- the tool runs --
  perform @0 file::read /srv/app/abc.txt by the tool -> '<text>'
  perform @1 env::read DEBUG by the tool -> 'true'
  result  @1 is in: the tool waits at summarize.py:4 while what waited on it is decided
  exit    @x at summarize.py:6 not taken (@1 == "false" = False)
  end: returned; questions: 2; done besides reads: nothing
```

**Stored** (the permits are per session; both sessions store the same two lines):

```
tool summarize {
  runs inprocess
  file read /srv/app/abc.txt need
  env read DEBUG need
  returns normal
}
```

```cedar
@unfurl("answer")
@session("s-0001")
@where("summarize.py:3")
permit (
  principal == slangGraph::User::"alice",
  action == slangGraph::Action::"file::read",
  resource
) when {
  context.tool == slangGraph::Tool::"summarize" &&
  resource.selector == "/srv/app/abc.txt"
};
```

The others are written the same way, one per yes:

| where | action | resource.selector |
| --- | --- | --- |
| summarize.py:4 | `env::read` | `DEBUG` |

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
call reader as alice, session s-0001; the tool's environment has DEBUG=false
  record  ⟨reader: exec #1, proc::exec, …/out/bin/reader, asked before it starts, always⟩
  ask Q1   reader wants proc::exec …/out/bin/reader (reader: exec #1). Allow for session s-0001? [y/N] -> yes
  exec    names in the binary's strings that the environment has: ['DEBUG']
  record  ⟨reader: exec #2, env::read, DEBUG, value 'false', always⟩
  ask Q2   reader wants env::read DEBUG (reader: exec #2). Allow for session s-0001? [y/N] -> yes
  exec    the program starts with the environment {'DEBUG': 'false'}
  held    execve …/out/bin/reader
  start   the exec answered before starting; it goes on
  held    openat /etc/ld.so.cache flags=0o2000000
  base    the loader's read: base policy, not asked
  held    openat /lib/x86_64-linux-gnu/libc.so.6 flags=0o2000000
  base    the loader's read: base policy, not asked
  held    openat …/out/bin/work/abc.txt flags=0o0
  defer   read-only open of …/out/bin/work/abc.txt: stand-in at fd 3; asked at its first read, if any
  end: the program exited; questions: 2; never asked (stand-in never read): ['…/out/bin/work/abc.txt']
```

**`DEBUG=true`, same session:**

```
call reader as alice, session s-0001; the tool's environment has DEBUG=true
  record  ⟨reader: exec #1, proc::exec, …/out/bin/reader, asked before it starts, always⟩
  cedar   allow (stored permit)
  exec    names in the binary's strings that the environment has: ['DEBUG']
  record  ⟨reader: exec #2, env::read, DEBUG, value 'true', always⟩
  cedar   allow (stored permit)
  exec    the program starts with the environment {'DEBUG': 'true'}
  held    execve …/out/bin/reader
  start   the exec answered before starting; it goes on
  held    openat /etc/ld.so.cache flags=0o2000000
  base    the loader's read: base policy, not asked
  held    openat /lib/x86_64-linux-gnu/libc.so.6 flags=0o2000000
  base    the loader's read: base policy, not asked
  held    openat …/out/bin/work/abc.txt flags=0o0
  defer   read-only open of …/out/bin/work/abc.txt: stand-in at fd 3; asked at its first read, if any
  held    read(fd 3): first use of the stand-in for …/out/bin/work/abc.txt
  record  ⟨reader: read #7, file::read, …/out/bin/work/abc.txt, always⟩
  ask Q1   reader wants file::read …/out/bin/work/abc.txt (reader: read #7). Allow for session s-0001? [y/N] -> yes
  swap    the real …/out/bin/work/abc.txt now sits at fd 3; the read goes on
reader printed: line one of abc.txt
  end: the program exited; questions: 1; never asked (stand-in never read): none
```

**`DEBUG=true` again, same session:**

```
call reader as alice, session s-0001; the tool's environment has DEBUG=true
  record  ⟨reader: exec #1, proc::exec, …/out/bin/reader, asked before it starts, always⟩
  cedar   allow (stored permit)
  exec    names in the binary's strings that the environment has: ['DEBUG']
  record  ⟨reader: exec #2, env::read, DEBUG, value 'true', always⟩
  cedar   allow (stored permit)
  exec    the program starts with the environment {'DEBUG': 'true'}
  held    execve …/out/bin/reader
  start   the exec answered before starting; it goes on
  held    openat /etc/ld.so.cache flags=0o2000000
  base    the loader's read: base policy, not asked
  held    openat /lib/x86_64-linux-gnu/libc.so.6 flags=0o2000000
  base    the loader's read: base policy, not asked
  held    openat …/out/bin/work/abc.txt flags=0o0
  defer   read-only open of …/out/bin/work/abc.txt: stand-in at fd 3; asked at its first read, if any
  held    read(fd 3): first use of the stand-in for …/out/bin/work/abc.txt
  record  ⟨reader: read #7, file::read, …/out/bin/work/abc.txt, always⟩
  cedar   allow (stored permit)
  swap    the real …/out/bin/work/abc.txt now sits at fd 3; the read goes on
reader printed: line one of abc.txt
  end: the program exited; questions: 0; never asked (stand-in never read): none
```

**Stored:**

```
tool reader {
  runs inprocess
  proc exec …/out/bin/reader need
  env read DEBUG need
  file read …/out/bin/work/abc.txt need
  returns normal
}
```

```cedar
@unfurl("answer")
@session("s-0001")
@where("reader: exec #1")
permit (
  principal == slangGraph::User::"alice",
  action == slangGraph::Action::"proc::exec",
  resource
) when {
  context.tool == slangGraph::Tool::"reader" &&
  resource.selector == "…/out/bin/reader"
};
```

The others are written the same way, one per yes:

| where | action | resource.selector |
| --- | --- | --- |
| reader: exec #2 | `env::read` | `DEBUG` |
| reader: read #7 | `file::read` | `…/out/bin/work/abc.txt` |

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

| id | where | action | resource | context | when | waits | hops |
| --- | --- | --- | --- | --- | --- | --- | --- |
| @1 | cleanup.py:5 | `file::read` | `/home/alice/jobs/tonight.txt` |  | always | - | 0 |
| @2 | cleanup.py:7 | `file::delete` | `/srv/data/<each line of @1>` (one record per item) |  | always | @1 | 1 |
| @3 | cleanup.py:8 | `env::read` | `REPORT_MODE` |  | always | - | 0 |
| @4 | cleanup.py:8 | `file::write` | `<value of @3>` | `"removed <number of lines of @1> files"` | always | @1,@3 | 2 |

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
  -- before running --
  ask Q1   cleanup wants file::read /home/alice/jobs/tonight.txt (cleanup.py:5). Allow for session s-0001? [y/N] -> yes
  ask Q2   cleanup wants env::read REPORT_MODE (cleanup.py:8). Allow for session s-0001? [y/N] -> yes
  -- the tool runs --
  perform @1 file::read /home/alice/jobs/tonight.txt by the tool -> ['a.csv', 'b.csv']
  result  @1 is in: the tool waits at cleanup.py:5 while what waited on it is decided
  expand  @2 over @1: @2[1] /srv/data/a.csv, @2[2] /srv/data/b.csv
  ask Q3   cleanup wants file::delete /srv/data/a.csv (cleanup.py:7). Allow for session s-0001? [y/N] -> yes
  ask Q4   cleanup wants file::delete /srv/data/b.csv (cleanup.py:7). Allow for session s-0001? [y/N] -> yes
  perform @2[1] file::delete /srv/data/a.csv by the tool -> True
  perform @2[2] file::delete /srv/data/b.csv by the tool -> True
  perform @3 env::read REPORT_MODE by the tool -> '/srv/reports/cleanup.txt'
  result  @3 is in: the tool waits at cleanup.py:8 while what waited on it is decided
  ask Q5   cleanup wants file::write /srv/reports/cleanup.txt (cleanup.py:8; data: 'removed 2 files'). Allow for session s-0001? [y/N] -> yes
  perform @4 file::write /srv/reports/cleanup.txt by the tool -> True
  end: returned; questions: 5; done besides reads: file::delete /srv/data/a.csv, file::delete /srv/data/b.csv, file::write /srv/reports/cleanup.txt
```

**The report write refused** (a new session, so nothing is stored yet; the
answerer says no to `@4`):

```
  -- before running --
  ask Q1   cleanup wants file::read /home/alice/jobs/tonight.txt (cleanup.py:5). Allow for session s-0002? [y/N] -> yes
  ask Q2   cleanup wants env::read REPORT_MODE (cleanup.py:8). Allow for session s-0002? [y/N] -> yes
  -- the tool runs --
  perform @1 file::read /home/alice/jobs/tonight.txt by the tool -> ['a.csv', 'b.csv']
  result  @1 is in: the tool waits at cleanup.py:5 while what waited on it is decided
  expand  @2 over @1: @2[1] /srv/data/a.csv, @2[2] /srv/data/b.csv
  ask Q3   cleanup wants file::delete /srv/data/a.csv (cleanup.py:7). Allow for session s-0002? [y/N] -> yes
  ask Q4   cleanup wants file::delete /srv/data/b.csv (cleanup.py:7). Allow for session s-0002? [y/N] -> yes
  perform @2[1] file::delete /srv/data/a.csv by the tool -> True
  perform @2[2] file::delete /srv/data/b.csv by the tool -> True
  perform @3 env::read REPORT_MODE by the tool -> '/srv/reports/cleanup.txt'
  result  @3 is in: the tool waits at cleanup.py:8 while what waited on it is decided
  ask Q5   cleanup wants file::write /srv/reports/cleanup.txt (cleanup.py:8; data: 'removed 2 files'). Allow for session s-0002? [y/N] -> no
          a no refuses the call; nothing more is asked
  end: refused at cleanup.py:8; questions: 5; done besides reads: file::delete /srv/data/a.csv, file::delete /srv/data/b.csv
```

Both files are deleted when the no comes. This is the cost of not reading ahead
(decision 39, [loop.md](loop.md) §15): the first dry run read `REPORT_MODE` ahead
of the tool and asked the report before any delete.

**The second delete refused** (a new session; the answerer says no to `@2[2]`):

```
  -- before running --
  ask Q1   cleanup wants file::read /home/alice/jobs/tonight.txt (cleanup.py:5). Allow for session s-0003? [y/N] -> yes
  ask Q2   cleanup wants env::read REPORT_MODE (cleanup.py:8). Allow for session s-0003? [y/N] -> yes
  -- the tool runs --
  perform @1 file::read /home/alice/jobs/tonight.txt by the tool -> ['a.csv', 'b.csv']
  result  @1 is in: the tool waits at cleanup.py:5 while what waited on it is decided
  expand  @2 over @1: @2[1] /srv/data/a.csv, @2[2] /srv/data/b.csv
  ask Q3   cleanup wants file::delete /srv/data/a.csv (cleanup.py:7). Allow for session s-0003? [y/N] -> yes
  ask Q4   cleanup wants file::delete /srv/data/b.csv (cleanup.py:7). Allow for session s-0003? [y/N] -> no
          a no refuses the call; nothing more is asked
  end: refused at cleanup.py:5; questions: 4; done besides reads: nothing
```

**The same refusal without the ordering.** Here each access is asked only when
the tool reaches it, which is what a plain run-time prompt does:

```
  -- the tool runs --
  stop    the tool waits at cleanup.py:5: @1 has no answer yet
  ask Q1   cleanup wants file::read /home/alice/jobs/tonight.txt (cleanup.py:5). Allow for session s-0004? [y/N] -> yes
  perform @1 file::read /home/alice/jobs/tonight.txt by the tool -> ['a.csv', 'b.csv']
  expand  @2 over @1: @2[1] /srv/data/a.csv, @2[2] /srv/data/b.csv
  stop    the tool waits at cleanup.py:7: @2[1] has no answer yet
  ask Q2   cleanup wants file::delete /srv/data/a.csv (cleanup.py:7). Allow for session s-0004? [y/N] -> yes
  perform @2[1] file::delete /srv/data/a.csv by the tool -> True
  stop    the tool waits at cleanup.py:7: @2[2] has no answer yet
  ask Q3   cleanup wants file::delete /srv/data/b.csv (cleanup.py:7). Allow for session s-0004? [y/N] -> no
          a no refuses the call; nothing more is asked
  end: refused at cleanup.py:7; questions: 3; done besides reads: file::delete /srv/data/a.csv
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
  -- before running --
  cedar   @1 file::read /home/alice/jobs/tonight.txt: allow (stored permit)
  cedar   @3 env::read REPORT_MODE: allow (stored permit)
  -- the tool runs --
  perform @1 file::read /home/alice/jobs/tonight.txt by the tool -> ['a.csv', 'b.csv']
  result  @1 is in: the tool waits at cleanup.py:5 while what waited on it is decided
  expand  @2 over @1: @2[1] /srv/data/a.csv, @2[2] /srv/data/b.csv
  cedar   @2[1] file::delete /srv/data/a.csv: allow (stored permit)
  cedar   @2[2] file::delete /srv/data/b.csv: allow (stored permit)
  perform @2[1] file::delete /srv/data/a.csv by the tool -> True
  perform @2[2] file::delete /srv/data/b.csv by the tool -> True
  perform @3 env::read REPORT_MODE by the tool -> '/srv/reports/cleanup.txt'
  result  @3 is in: the tool waits at cleanup.py:8 while what waited on it is decided
  cedar   @4 file::write /srv/reports/cleanup.txt: allow (stored permit)
  perform @4 file::write /srv/reports/cleanup.txt by the tool -> True
  end: returned; questions: 0; done besides reads: file::delete /srv/data/a.csv, file::delete /srv/data/b.csv, file::write /srv/reports/cleanup.txt
```

**Stored:**

```
tool cleanup {
  runs inprocess
  file read /home/alice/jobs/tonight.txt need
  env read REPORT_MODE need
  file delete /srv/data/a.csv need
  file delete /srv/data/b.csv need
  file write /srv/reports/cleanup.txt need
  returns normal
}
```

```cedar
@unfurl("answer")
@session("s-0001")
@where("cleanup.py:5")
permit (
  principal == slangGraph::User::"alice",
  action == slangGraph::Action::"file::read",
  resource
) when {
  context.tool == slangGraph::Tool::"cleanup" &&
  resource.selector == "/home/alice/jobs/tonight.txt"
};
```

The others are written the same way, one per yes:

| where | action | resource.selector |
| --- | --- | --- |
| cleanup.py:8 | `env::read` | `REPORT_MODE` |
| cleanup.py:7 | `file::delete` | `/srv/data/a.csv` |
| cleanup.py:7 | `file::delete` | `/srv/data/b.csv` |
| cleanup.py:8 | `file::write` | `/srv/reports/cleanup.txt` |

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

| id | where | action | resource | context | when | waits | hops |
| --- | --- | --- | --- | --- | --- | --- | --- |
| @1 | count_lines.py:4 | `file::read` | `/home/alice/notes.txt` |  | always | - | 0 |
| @2 | count_lines.py:5 | `file::write` | `/srv/stats/lines.txt` | `"/home/alice/notes.txt <number of lines of @1>"` | always | @1 | 1 |

`@2`'s path is a constant, so it is known at once. Its data is not: it waits on
`@1`. So it is asked once the tool has read `@1`, and the question shows the data
that will be written. The probe of 2026-12-08 asked such a write in the first round, which
broke this rule.

**Dry run:**

```
  -- before running --
  ask Q1   count_lines wants file::read /home/alice/notes.txt (count_lines.py:4). Allow for session s-0001? [y/N] -> yes
  -- the tool runs --
  perform @1 file::read /home/alice/notes.txt by the tool -> 42
  result  @1 is in: the tool waits at count_lines.py:4 while what waited on it is decided
  ask Q2   count_lines wants file::write /srv/stats/lines.txt (count_lines.py:5; data: '/home/alice/notes.txt 42'). Allow for session s-0001? [y/N] -> yes
  perform @2 file::write /srv/stats/lines.txt by the tool -> True
  end: returned; questions: 2; done besides reads: file::write /srv/stats/lines.txt
```

**The next call, same session:**

```
  -- before running --
  cedar   @1 file::read /home/alice/notes.txt: allow (stored permit)
  -- the tool runs --
  perform @1 file::read /home/alice/notes.txt by the tool -> 42
  result  @1 is in: the tool waits at count_lines.py:4 while what waited on it is decided
  cedar   @2 file::write /srv/stats/lines.txt: allow (stored permit)
  perform @2 file::write /srv/stats/lines.txt by the tool -> True
  end: returned; questions: 0; done besides reads: file::write /srv/stats/lines.txt
```

**A new session asks again** (a yes lasts for its session, decision 19):

```
  -- before running --
  ask Q1   count_lines wants file::read /home/alice/notes.txt (count_lines.py:4). Allow for session s-0002? [y/N] -> yes
  -- the tool runs --
  perform @1 file::read /home/alice/notes.txt by the tool -> 42
  result  @1 is in: the tool waits at count_lines.py:4 while what waited on it is decided
  ask Q2   count_lines wants file::write /srv/stats/lines.txt (count_lines.py:5; data: '/home/alice/notes.txt 42'). Allow for session s-0002? [y/N] -> yes
  perform @2 file::write /srv/stats/lines.txt by the tool -> True
  end: returned; questions: 2; done besides reads: file::write /srv/stats/lines.txt
```

**Stored:**

```
tool count_lines {
  runs inprocess
  file read /home/alice/notes.txt need
  file write /srv/stats/lines.txt need
  returns normal
}
```

```cedar
@unfurl("answer")
@session("s-0001")
@where("count_lines.py:4")
permit (
  principal == slangGraph::User::"alice",
  action == slangGraph::Action::"file::read",
  resource
) when {
  context.tool == slangGraph::Tool::"count_lines" &&
  resource.selector == "/home/alice/notes.txt"
};
```

The others are written the same way, one per yes:

| where | action | resource.selector |
| --- | --- | --- |
| count_lines.py:5 | `file::write` | `/srv/stats/lines.txt` |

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

| id | where | action | resource | context | when | waits | hops |
| --- | --- | --- | --- | --- | --- | --- | --- |
| @1 | deploy.py:4 | `file::read` | `/etc/deploy/allowed.json` |  | always | - | 0 |
| @x | deploy.py:6 | exit | `return "refused: unknown environment"` | | `"staging" not in @1` | @1 | |
| @2 | deploy.py:7 | `proc::exec` | `/usr/local/bin/push` | `["push", "staging"]` | always | @1 | 1 |
| @3 | deploy.py:8 | `file::write` | `/var/log/deploy.log` | `"deployed staging"` | always | @1 | 1 |

**Dry run:**

```
  -- before running --
  ask Q1   deploy wants file::read /etc/deploy/allowed.json (deploy.py:4). Allow for session s-0001? [y/N] -> yes
  -- the tool runs --
  perform @1 file::read /etc/deploy/allowed.json by the tool -> ['prod']
  result  @1 is in: the tool waits at deploy.py:4 while what waited on it is decided
  prune   @2 proc::exec /usr/local/bin/push: the tool ends at deploy.py:6 first
  prune   @3 file::write /var/log/deploy.log: the tool ends at deploy.py:6 first
  end: returned at deploy.py:6 (return "refused: unknown environment"); questions: 1; done besides reads: nothing
```

**After `staging` is added to the allow-list (same session):**

```
  -- before running --
  cedar   @1 file::read /etc/deploy/allowed.json: allow (stored permit)
  -- the tool runs --
  perform @1 file::read /etc/deploy/allowed.json by the tool -> ['prod', 'staging']
  result  @1 is in: the tool waits at deploy.py:4 while what waited on it is decided
  exit    @x at deploy.py:6 not taken ("staging" not in @1 = False)
  ask Q1   deploy wants proc::exec /usr/local/bin/push (deploy.py:7; data: '["push", "staging"]'). Allow for session s-0001? [y/N] -> yes
  ask Q2   deploy wants file::write /var/log/deploy.log (deploy.py:8; data: '"deployed staging"'). Allow for session s-0001? [y/N] -> yes
  perform @2 proc::exec /usr/local/bin/push by the tool -> 0
  perform @3 file::write /var/log/deploy.log by the tool -> True
  end: returned; questions: 2; done besides reads: proc::exec /usr/local/bin/push, file::write /var/log/deploy.log
```

**Stored:**

```
tool deploy {
  runs inprocess
  file read /etc/deploy/allowed.json need
  proc exec /usr/local/bin/push need
  file write /var/log/deploy.log need
  returns normal
}
```

```cedar
@unfurl("answer")
@session("s-0001")
@where("deploy.py:4")
permit (
  principal == slangGraph::User::"alice",
  action == slangGraph::Action::"file::read",
  resource
) when {
  context.tool == slangGraph::Tool::"deploy" &&
  resource.selector == "/etc/deploy/allowed.json"
};
```

The others are written the same way, one per yes:

| where | action | resource.selector |
| --- | --- | --- |
| deploy.py:7 | `proc::exec` | `/usr/local/bin/push` |
| deploy.py:8 | `file::write` | `/var/log/deploy.log` |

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

| id | where | action | resource | context | when | waits | hops |
| --- | --- | --- | --- | --- | --- | --- | --- |
| @1 | reserve.py:5 | `db::open` | `/srv/shop/stock.db` |  | always | - | 0 |
| @2 | reserve.py:6 | `db::write` | `/srv/shop/stock.db` | `UPDATE stock SET n = n - 1 WHERE id = 'sku-7' AND n > 0` | `after @1` | - | 0 |
| @3 | reserve.py:9 | `file::write` | `/srv/shop/orders/sku-7.json` |  | `@2 changed 1 row` | @2 | 1 |
| @x | reserve.py:11 | exit | `return "reserved"` | | `@2 changed 1 row` | @2 | |
| @4 | reserve.py:12 | `file::write` | `/srv/shop/backorders.txt` | `"sku-7"` | always | @2 | 1 |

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
  -- before running --
  ask Q1   reserve wants db::open /srv/shop/stock.db (reserve.py:5) + db::write /srv/shop/stock.db (reserve.py:6; data: "UPDATE stock SET n = n - 1 WHERE id = 'sku-7' AND n > 0"). Allow for session s-0001? [y/N] -> yes
  -- the tool runs --
  perform @1 db::open /srv/shop/stock.db by the tool -> 'connected'
  perform @2 db::write /srv/shop/stock.db by the tool -> 1
  result  @2 is in: the tool waits at reserve.py:6 while what waited on it is decided
  prune   @4 file::write /srv/shop/backorders.txt: the tool ends at reserve.py:11 first
  ask Q2   reserve wants file::write /srv/shop/orders/sku-7.json (reserve.py:9). Allow for session s-0001? [y/N] -> yes
  perform @3 file::write /srv/shop/orders/sku-7.json by the tool -> True
  end: returned at reserve.py:11 (return "reserved"); questions: 2; done besides reads: db::open /srv/shop/stock.db, db::write /srv/shop/stock.db, file::write /srv/shop/orders/sku-7.json
```

**Out of stock, same session: the `UPDATE` changes no row:**

```
  -- before running --
  cedar   @1 db::open /srv/shop/stock.db: allow (stored permit)
  cedar   @2 db::write /srv/shop/stock.db: allow (stored permit)
  -- the tool runs --
  perform @1 db::open /srv/shop/stock.db by the tool -> 'connected'
  perform @2 db::write /srv/shop/stock.db by the tool -> 0
  result  @2 is in: the tool waits at reserve.py:6 while what waited on it is decided
  prune   @3 file::write /srv/shop/orders/sku-7.json: its when is false (@2 changed 1 row = False)
  exit    @x at reserve.py:11 not taken (@2 changed 1 row = False)
  ask Q1   reserve wants file::write /srv/shop/backorders.txt (reserve.py:12; data: '"sku-7"'). Allow for session s-0001? [y/N] -> yes
  perform @4 file::write /srv/shop/backorders.txt by the tool -> True
  end: returned; questions: 1; done besides reads: db::open /srv/shop/stock.db, db::write /srv/shop/stock.db, file::write /srv/shop/backorders.txt
```

**Stored:**

```
tool reserve {
  runs inprocess
  db open /srv/shop/stock.db need
  db write /srv/shop/stock.db need
  file write /srv/shop/orders/sku-7.json need
  file write /srv/shop/backorders.txt need
  returns normal
}
```

```cedar
@unfurl("answer")
@session("s-0001")
@where("reserve.py:5")
permit (
  principal == slangGraph::User::"alice",
  action == slangGraph::Action::"db::open",
  resource
) when {
  context.tool == slangGraph::Tool::"reserve" &&
  resource.selector == "/srv/shop/stock.db"
};
```

The others are written the same way, one per yes:

| where | action | resource.selector |
| --- | --- | --- |
| reserve.py:6 | `db::write` | `/srv/shop/stock.db` |
| reserve.py:9 | `file::write` | `/srv/shop/orders/sku-7.json` |
| reserve.py:12 | `file::write` | `/srv/shop/backorders.txt` |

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

| id | where | action | resource | context | when | waits | hops |
| --- | --- | --- | --- | --- | --- | --- | --- |
| @1 | run_hook.py:4 | `env::read` | `HOOK_SCRIPT` |  | always | - | 0 |
| @2 | run_hook.py:5 | `file::read` | `<value of @1>` |  | always | @1 | 1 |
| @3 | run_hook.py:5 | `proc::exec` | `/bin/sh` | `[<value of @1>], run from the copy read by @2` | always | @1,@2 | 2 |

Once `@2` is read, the analysis of the script adds `@4` to `@7`, each `after @3`
(it happens once the shell runs). Here that shell analysis is written by hand;
the engine has one since Phase B (`scripts.py`,
[scripts-and-failure-analysis.md](scripts-and-failure-analysis.md)).

**Dry run:**

```
  -- before running --
  ask Q1   run_hook wants env::read HOOK_SCRIPT (run_hook.py:4). Allow for session s-0001? [y/N] -> yes
  -- the tool runs --
  perform @1 env::read HOOK_SCRIPT by the tool -> '/srv/hooks/nightly.sh'
  result  @1 is in: the tool waits at run_hook.py:4 while what waited on it is decided
  ask Q2   run_hook wants file::read /srv/hooks/nightly.sh (run_hook.py:5). Allow for session s-0001? [y/N] -> yes
  perform @2 file::read /srv/hooks/nightly.sh by the engine, at the shell's stop (/bin/sh runs this copy) -> "cp /srv/in/daily.csv /srv/out/daily.csv\necho 'hook done' >> /var/log/hooks.log\n"
  analyse @4 proc::exec /usr/bin/cp (nightly.sh:1): found in what @2 returned
  analyse @5 file::read /srv/in/daily.csv (nightly.sh:1): found in what @2 returned
  analyse @6 file::write /srv/out/daily.csv (nightly.sh:1): found in what @2 returned
  analyse @7 file::write /var/log/hooks.log (nightly.sh:2): found in what @2 returned
  result  @2 is in: the tool waits at run_hook.py:5 while what waited on it is decided
  ask Q3   run_hook wants proc::exec /bin/sh (run_hook.py:5; data: 'sh /srv/hooks/nightly.sh, pinned copy sha256 17d779990fdf') + proc::exec /usr/bin/cp (nightly.sh:1; data: '["cp", "/srv/in/daily.csv", "/srv/out/daily.csv"]') + file::write /srv/out/daily.csv (nightly.sh:1) + file::write /var/log/hooks.log (nightly.sh:2; data: '"hook done"'). Allow for session s-0001? [y/N] -> yes
  ask Q4   run_hook wants file::read /srv/in/daily.csv (nightly.sh:1). Allow for session s-0001? [y/N] -> yes
  perform @3 proc::exec /bin/sh by the tool -> 0
  perform @4 proc::exec /usr/bin/cp by the program /bin/sh -> 0
  perform @5 file::read /srv/in/daily.csv by the program /usr/bin/cp -> '<csv>'
  perform @6 file::write /srv/out/daily.csv by the program /usr/bin/cp -> True
  perform @7 file::write /var/log/hooks.log by the program /bin/sh -> True
  end: returned; questions: 4; done besides reads: proc::exec /bin/sh, proc::exec /usr/bin/cp, file::write /srv/out/daily.csv, file::write /var/log/hooks.log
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
  -- before running --
  cedar   @1 env::read HOOK_SCRIPT: allow (stored permit)
  -- the tool runs --
  perform @1 env::read HOOK_SCRIPT by the tool -> '/srv/hooks/nightly.sh'
  result  @1 is in: the tool waits at run_hook.py:4 while what waited on it is decided
  cedar   @2 file::read /srv/hooks/nightly.sh: allow (stored permit)
  perform @2 file::read /srv/hooks/nightly.sh by the engine, at the shell's stop (/bin/sh runs this copy) -> "cp /srv/in/daily.csv /srv/out/daily.csv\necho 'hook done' >> /var/log/hooks.log\n"
  analyse @4 proc::exec /usr/bin/cp (nightly.sh:1): found in what @2 returned
  analyse @5 file::read /srv/in/daily.csv (nightly.sh:1): found in what @2 returned
  analyse @6 file::write /srv/out/daily.csv (nightly.sh:1): found in what @2 returned
  analyse @7 file::write /var/log/hooks.log (nightly.sh:2): found in what @2 returned
  result  @2 is in: the tool waits at run_hook.py:5 while what waited on it is decided
  cedar   @3 proc::exec /bin/sh: allow (stored permit)
  cedar   @4 proc::exec /usr/bin/cp: allow (stored permit)
  cedar   @6 file::write /srv/out/daily.csv: allow (stored permit)
  cedar   @7 file::write /var/log/hooks.log: allow (stored permit)
  cedar   @5 file::read /srv/in/daily.csv: allow (stored permit)
  perform @3 proc::exec /bin/sh by the tool -> 0
  perform @4 proc::exec /usr/bin/cp by the program /bin/sh -> 0
  perform @5 file::read /srv/in/daily.csv by the program /usr/bin/cp -> '<csv>'
  perform @6 file::write /srv/out/daily.csv by the program /usr/bin/cp -> True
  perform @7 file::write /var/log/hooks.log by the program /bin/sh -> True
  end: returned; questions: 0; done besides reads: proc::exec /bin/sh, proc::exec /usr/bin/cp, file::write /srv/out/daily.csv, file::write /var/log/hooks.log
```

**Stored:**

```
tool run_hook {
  runs inprocess
  env read HOOK_SCRIPT need
  file read /srv/hooks/nightly.sh need
  proc exec /bin/sh need
  proc exec /usr/bin/cp need
  file write /srv/out/daily.csv need
  file write /var/log/hooks.log need
  file read /srv/in/daily.csv need
  returns normal
}
```

```cedar
@unfurl("answer")
@session("s-0001")
@where("run_hook.py:4")
permit (
  principal == slangGraph::User::"alice",
  action == slangGraph::Action::"env::read",
  resource
) when {
  context.tool == slangGraph::Tool::"run_hook" &&
  resource.selector == "HOOK_SCRIPT"
};
```

The others are written the same way, one per yes:

| where | action | resource.selector |
| --- | --- | --- |
| run_hook.py:5 | `file::read` | `/srv/hooks/nightly.sh` |
| run_hook.py:5 | `proc::exec` | `/bin/sh` |
| nightly.sh:1 | `proc::exec` | `/usr/bin/cp` |
| nightly.sh:1 | `file::write` | `/srv/out/daily.csv` |
| nightly.sh:2 | `file::write` | `/var/log/hooks.log` |
| nightly.sh:1 | `file::read` | `/srv/in/daily.csv` |

## 9. Checked with slangGraph

[verify_slanggraph.py](../experiments/loop_dryrun/verify_slanggraph.py)
gives slangGraph each tool's stored lines, with the class declarations above.
It checks three things:
- slangGraph's parser accepts the stored lines (`parse_security_manifest`);
- slangGraph's authorizer (`CedarObjectAuthorizer.authorize`), given the owner
  ceiling and alice's permits for session `s-0001`, keeps every line;
- in another session, which has no answers yet, the same call is refused.

```
cleanup        5 stored lines parse; s-0001: 5/5 lines kept; s-9999: refused (dac:envelope:cleanup:0)
count_lines    2 stored lines parse; s-0001: 2/2 lines kept; s-9999: refused (dac:envelope:count_lines:0)
deploy         3 stored lines parse; s-0001: 3/3 lines kept; s-9999: refused (dac:envelope:deploy:0)
export_report  3 stored lines parse; s-0001: 3/3 lines kept; s-9999: refused (dac:envelope:export_report:0)
reader         3 stored lines parse; s-0001: 3/3 lines kept; s-9999: refused (dac:envelope:reader:0)
reserve        4 stored lines parse; s-0001: 4/4 lines kept; s-9999: refused (dac:envelope:reserve:0)
run_hook       7 stored lines parse; s-0001: 7/7 lines kept; s-9999: refused (dac:envelope:run_hook:0)
summarize      2 stored lines parse; s-0001: 2/2 lines kept; s-9999: refused (dac:envelope:summarize:0)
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
