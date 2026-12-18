# unfurl development log

A dated record of what was built, by whom, what was tested, and what went wrong.
The design and the plan are in [DESIGN.md](DESIGN.md).

"Me" is the lead (Claude, Opus/Mythos sessions). "Agent" is a Sonnet sub-agent
working from a written brief; its work is reviewed before it counts.

## 2026-12-06: first build

**Asked for.** A design and implementation document for "do not overwhelm the
user with permission questions", then start implementing the known parts:

- propagate the call's real argument values through the tool's code, and notice
  when the call returns before touching any resource;
- prune what the call cannot reach;
- separate resources inferred from the code (known) from those that cannot be
  (code run at run time, names that come from data);
- count hops from the start of the call;
- create resource classes at run time so a resource monitor can enforce them.

**Built by me.**

| File | What it is |
| --- | --- |
| `vocab.py` | The six resource classes and their operations; how each object is named (`normalize_object`). |
| `values.py` | `Known` / `Unknown` values with an origin (which argument or which resource read they came from), and `Handle` for open files and connections. |
| `plan.py` | The plan for one call: resource nodes, their kind (`known`, `pivot`, `opaque`, `blind`), guards, hops, and who chose each one (`tool`, `caller`, `data`). |
| `catalog.py` (first version) | The catalogue of known resource calls: about 35 functions and 20 methods. |
| `specialize.py` | The analyzer. Walks the tool's source with the call's values, never runs it. |
| `runtime_classes.py` | Generates slangGraph `class` blocks, a manifest and labels for one call. |
| `executor.py` | `UnfurlHostExecutor`: plan, refuse if unknowns remain, generate classes, let Cedar decide, run under the monitor. |
| `examples/demo.py` | Nine guided calls through a real `ToolNode`. |

**Built by agents.**

| Agent | Files | Result |
| --- | --- | --- |
| Monitor | `monitor.py`, `tests/test_monitor.py` | Done. 46 tests pass. Reviewed by me. |
| Catalogue | `catalog.py` (extended to 103 functions, 33 methods) | Cut off by a usage limit before writing `tests/test_catalog.py` or a report. Entries not yet reviewed. |
| Examples and analyzer tests | `examples/tools.py`, `tests/test_specialize.py` | Cut off before `tests/test_plan_vs_run.py` and its report. 64 tests: 49 pass, 14 are marked as known defects, 1 fails. |

**Fixes I made after review.**

- `monitor.py` treated everything under `sys.base_prefix` as Python's own files.
  Here that is `/usr`, so reads of `/usr/...` were never checked. Narrowed to the
  standard library and site-packages folders. The 46 tests still pass.
- `specialize.py`, from the first trial run:
  - a branch decided by an argument no longer marks every later access as
    "chosen by the caller";
  - `os.getenv(name, default)` returns the default when the variable is unset;
  - a `Path` built from an unknown string keeps its type, so `.write_text()` on
    it is still recognised;
  - in `subprocess.run([...])`, the program is the first item of the list, even
    when a later item is unknown.
- `executor.py`: a refusal by the monitor is reported to `ToolNode` as a failed
  call (`HostExecutionError`), because earlier operations already happened.
- `runtime_classes.py`: every class is declared for every call, so one Cedar
  policy can mention any class.

**Demo results** (`examples/demo.py`, real `ToolNode` and Cedar):

1. `lookup(key="red")` touches nothing: no question, runs.
2. Same tool, `table="sizes"`: one file read, chosen by the caller; runs.
   (First run failed: the demo had not created `sizes.json`, and the report
   called the tool's own error a policy refusal. Both fixed 2026-12-07.)
3. `export(report="q4")` in local mode: one write; the token file and the upload
   program are never mentioned (pruned).
4. `export(mode="upload")`: runs a program, so the plan has an opaque node; refused before running.
5. `save_report` to the caller's folder: two writes, one chosen by the caller and
   one by the tool (its bill); both allowed.
6. Hardy's attack, `out=bill.log`: the caller-chosen write to the bill is refused by Cedar; the bill is unchanged.
7. `sneaky` reads a file through `getattr`: the plan misses it, the monitor stops it at run time.
8. `clean(job=...)`: the job file decides what is deleted. The plan wrongly
   shows only the read (the loop defect below), so it counts as settled; Cedar
   then refused the read. Without that refusal the monitor would have stopped
   the deletes at run time.
9. The same, with the job file's content supplied: two deletes, chosen by data, plan settled.

**Known defects** (from the agent's tests; reproduced by me where noted):

- Soundness: when the analyzer cannot follow code, it adds a note but no node,
  so the plan says "touches nothing" (`pure`) or "nothing left to find out"
  (`settled`). Cases: `match`, a `class` inside the function, generators,
  recursion, `getattr(os, "remove")`, `map(open, ...)`, `functools.partial(open, ...)`.
- Soundness, reproduced by me: a loop whose length is unknown loses its body.
  Cause: `os.remove(...)` is mistaken for `list.remove` on a variable named
  `os`, so `os` is forgotten inside the loop.
- A `while` loop longer than 32 passes is cut off but the plan still says settled.
- An `os.path.exists` pivot can never be resolved: `resolved=` accepts only reads.
- In `subprocess.run(["/bin/echo", who])` the program is reported as chosen by
  the caller, because the whole list's origin is attached to it.
- Arguments that do not fit `*args` give no note.

**Process notes.**

- Corridor's `analyzePlan` step from `CLAUDE.md` was skipped: that tool is not
  available in these sessions.
- With `TMPDIR` set to a long folder, one monitor test fails with "AF_UNIX path
  too long". Run the tests with the default temp folder.

## 2026-12-07: documentation and phase 1

- Wrote `DESIGN.md`: the design, a summary of the state above, and a phased plan
  with at most three agents per phase.
- Added the gap API to `plan.py` (`Gap`, `Plan.gaps`, `Plan.complete`) so the
  phase-1 agents code against one interface. Tests unchanged: 110 run,
  1 failure, 14 known defects.
- `executor.py`: a tool's own exception is now reported as "tool raised an
  error", not as a policy refusal. `examples/demo.py` now creates `sizes.json`.
- Phase 1 started: see DESIGN.md §9.

## 2026-12-07: requirement, resources discovered on the go

The user: "we NEED to discover potential resources on the go. we start with no
resources and no permissions to do anything." The fixed vocabulary of §4.1
does not meet this. Probe run (session scratchpad `discover/`, not in the
repository), one tool function at a time, nothing allowed:

- `fetch` (urllib to localhost):
  - Python audit boundary: environment reads (`*`, `REQUEST_METHOD`,
    `SSLKEYLOGFILE`) and the connect.
  - System-call boundary: the C library's resolver files (`/etc/hosts`,
    `/etc/resolv.conf`, `/etc/nsswitch.conf`, `/etc/host.conf`, the nscd
    socket), `/usr/lib/ssl/cert.pem`, and the connect.
- `configured` (an environment variable, then a config file naming a data
  file): both boundaries see the two files; only the Python boundary sees the
  variable, which is in process memory.
- `shell_cat` (`/bin/cat` on a file): the Python boundary sees one `exec`; the
  system-call boundary also sees the child's loader files and its read of the file.
- `clean` (a `DELETE` through an SQLite connection opened at import): the
  Python boundary sees nothing. The system-call boundary sees writes into the
  already-open database and a new journal file. A handle held from before the
  call is invisible authority.
- A write through a handle opened before `chmod 000` succeeds; opening the file
  again is refused. Unix checks permission at open, not at use.
- SQLite's authorizer reports the name `orders` with the delete action
  (code 9) when the statement is only compiled.
- `/proc/sys/kernel/seccomp/actions_avail` lists `user_notif`. Pausing a system
  call for a supervisor to answer is available on this kernel; not tried yet.

Proposal recorded in DESIGN.md §10; not adopted until the user agrees.

## 2026-12-07: phase 1 results and review

Three Sonnet agents worked in parallel on separate files; all three reported.

| Agent | Result |
| --- | --- |
| 1A analyzer | Gaps recorded for unsupported statements, generators, recursion and the step budget, a cut-off `while`, an unknown callee, and code passed into an unmodelled call (`map(open, ...)`, `sorted(key=open)`). Loop-body loss fixed (`_assigned_names` now forgets only local containers). `getattr` and `functools.partial` evaluated. `os.environ[k] = v` and `del os.environ[k]` are `env write`. Per-item origins for literal lists. Also closed a hole where the analyzer itself called a function passed as an argument (`sorted(xs, key=open)`). `test_specialize.py`: 135 tests, 1 expected failure (stat pivot, phase 2). |
| 1B catalogue | Every entry checked against its real signature; 104 functions and 32 methods. Corrections include the `os.path.isdir` keyword (`s`), `samefile` and copy results that used to prune branches (`Known(None)`), `shutil.copy` into a folder naming the file, `glob` naming the folder, `file:` URLs as file reads, `executable=` in `subprocess`, `exec*` not searching `PATH`. `Path.resolve` removed as an access (now evaluated). `test_catalog.py`: 97 tests, all pass; four deliberate mutations were all caught. |
| 1C end-to-end | `test_plan_vs_run.py` (88 tests over 31 tools, 20 added), `test_executor.py` (26, through `ToolNode` and Cedar), `test_runtime_classes.py` (45). Found 7 soundness cases (`os.walk`, `rglob`, `makedirs`, `copytree`, `dict(os.environ)`), wasted questions (`shutil.move`, `os.link`, `/dev/null`), a refusal swallowed by the tool reported as a clean run, and slangGraph rejecting file names with braces. |

**My review.** Ran every test and the demo. Checked independently, outside the
agents' tests: the loop, `map`, recursion and `sorted(key=open)` fixes; the
`getattr` fix; and the three soundness cases `os.walk`, `os.makedirs`,
`dict(os.environ)`, which all reproduce. Confirmed nothing under `libs/` changed.

**Fixes I made during review.**

- `executor.py`:
  - a refusal the tool catches itself (`linecache` swallows `OSError`) now ends
    the call as "stopped while running", not "ran";
  - slangGraph's own denial reason is kept in the report.
- `specialize.py`: arguments that do not fit the tool's signature are a gap, not
  a note. Before this the plan said "touches nothing".
- `vocab.py` and `specialize.py`: `/dev/null`, `/dev/urandom` and
  `/dev/random` are not resources, the same rule the monitor uses.
- `examples/demo.py` call 7: the analyzer now sees through `getattr`, so the
  hidden read uses `tokenize.open`, which is not in the catalogue. A first try
  with `filecmp.cmp` never opened the secret, because it returns early when the
  sizes differ.
- Updated the three tests these changes resolve or change.

**State after review:** 437 tests, all pass, 15 expected failures. Each one is
listed in DESIGN.md §7.

## 2026-12-07: decisions on resource identification

The user decided (DESIGN.md §4.0):
- be conservative: nothing goes through unidentified;
- a resource is anything the tool needs from the OS, plus semantics when available;
- code stored in a file is read with permission first, then walked.

**Probe** (session scratchpad `kernel_boundary/`, not in the repository). Eight
small tools, each run three ways: the analyzer, the audit-hook monitor, and a
seccomp user-notification supervisor (written with `ctypes` and raw BPF; the
tool runs in a forked child; every watched system call is held until the
parent answers).

| Tool | Analyzer | Audit hooks | Kernel boundary |
| --- | --- | --- | --- |
| custom `open` that returns text from memory | nothing (walked into it) | nothing | nothing (correct: not a resource) |
| built-in `open` | file read | file read | read |
| `libc.open` through `ctypes` | "pure" (unmodelled calls) | `code::exec <native>`, no name | read of the file |
| a compiled C extension calling `open` | "pure" | nothing | read of the file |
| `ssl.create_default_context(cafile=...)` | "pure" | nothing | read of the file |
| `/bin/cat` on the file | `proc::exec` | `proc::exec` | exec, and the child's read |
| `os.environ.get("HOME")` | env read | env read | nothing (in memory) |
| connect to a local port | net connect | net connect | connect |

Answering "no" at the kernel boundary refused all four kinds of file read
(`Permission denied` reached the tool). This kernel lists `user_notif`; it
works unprivileged after `PR_SET_NO_NEW_PRIVS`.

**Precision fix in `specialize.py`.** Joining two paths used to add the branch's
or loop's reasons to every unknown variable, even ones neither path changed.
In the example, `mode` (from `REPORT_MODE`) picked up a dependency on the job
file. `_join_value` now keeps a value that is the same object on both paths.
All 437 tests still pass.

**Found:** the catalogue has no entry for a raw socket's `connect`, so example
05's pump adapter shows up as "pure".

Phase 2 re-planned around identification (DESIGN.md §9). Not started.

## 2026-12-07: terms questioned

The user asked about the terms and the example plan. What they found, all correct:

- **#4 (rsync) had hop 3 although it depends only on #1.** Hops counted
  execution order (#1, then #2, then the loop, then #4). For deciding what to
  read next, the right measure is dependency. Computed from the same plan:
  #1, #2, #5, #6 are round 0; #3 waits on #2 and #4 waits on #1, so both are
  round 1.
- **#5 (the report) was called "known" though its content depends on the job
  file.** Two hidden assumptions:
  - the plan judged only operation and object, never the data;
  - "certain" assumed every earlier access is granted. If the job read is
    refused, the tool stops before #5.
  Both are now written down in DESIGN.md §2.1.
- **"pure", "leaf", "known OS request" were used without definitions.**

Proposal recorded in DESIGN.md §2.1: write each access as a Cedar request
(principal, action, resource, context), each part known or waiting on reads,
plus `when` and `round`. Threat model recorded in §10: trusted tools,
untrusted inputs. Not implemented.

## 2026-12-07: ordering rule, lists, input shapes

- **Ordering decided by the user.** Questions go in control-flow order, a
  refusal aborts the call, and a question waits for the values it needs. This
  replaces the "round" measure; DESIGN.md §2.1.
- **Where the lists are.** `catalog.py`:
  - `FUNCTIONS`, line 817, built by `_file_calls` (669), `_env_calls`,
    `_net_calls`, `_db_calls`, `_proc_calls` and `_code_calls`;
  - `METHODS`, line 828;
  - the compute-only lists `PURE_CALLABLES` (881), `PURE_MODULES` (896),
    `IMPURE_EXCEPTIONS` (906) and the receiver and method lists after them.
  `monitor.py` maps audit events to operations (`_HANDLERS`, line 339). All are
  written by hand: by me, then reviewed and tested by a phase-1 agent.
- **`os.path.join` is frozen into the interpreter** (`<frozen posixpath>`):
  `inspect` finds no source although `posixpath.py` is on disk. Its bytecode
  shows it uses only string operations. `len`, `os.fspath` and `str.endswith`
  are C, with no Python code at all. Walking library code therefore needs
  bytecode or the frozen module's file. C functions need a list.
- **Raw socket, shown side by side.**
  `socket.create_connection((addr, 7000))` gives `net::connect`.
  `socket.socket(...).connect((addr, 7000))` gives nothing, and the plan says
  pure.
- **Input-shape probe** (`kernel_boundary/shape_check.py`, scratchpad): the
  "build again with a stand-in, compare shapes" test flagged a newline in a
  command, SQL `' OR '1'='1`, shell `; rm`, and `../`. It passed JSON and a
  harmless value. Proposal recorded in DESIGN.md §10.

## 2026-12-07: documents, staged dry run

- **Decided:** the input-shape check is built, and not claimed as new.
- **Pivot definition corrected.** A write or delete can also be a pivot, when
  the tool branches on whether it succeeded.
- **`len` and `os` lookups.** The analyzer resolves names the way Python does:
  locals, then enclosing functions, then the module's names, then built-ins. A
  tool module that defines its own `len` is followed into that function (tested).
- **Replacing a built-in for the whole process breaks the analyzer itself,**
  because it runs in the same process. This is another reason to run tool code
  in a worker process.
- **Staged dry run of a program**
  (`experiments/kernel_boundary/dryrun_probe.py`). A shell script ran under the
  seccomp supervisor:
  - reads were real;
  - writes went to scratch copies, handed over as descriptors the supervisor
    opened itself;
  - deletes were pretended;
  - network and service connections were refused as "cannot be staged".
  The disk was unchanged. The real run, allowed exactly the dry run's list,
  matched it in three of four runs. In one run it also tried to read
  `~/.bashrc`, and the boundary refused that. Probable cause: in the dry run,
  the login-service lookup had been refused.
- **Experiments copied into the repository** under `experiments/kernel_boundary/`
  (the compiled extension is built by a command in its README, not committed).
- **Documents.** `docs/` has one document per component; the lead wrote
  `analyzer.md`, `catalogue.md`, `plan.md`, `kernel-boundary.md`,
  `input-shapes.md` and `README.md`, and three Sonnet agents wrote the rest.
- **`plan.py`:** the `ask_now` docstring no longer claims no answer can be
  wasted.

## 2026-12-07: defects found while documenting

The three documentation agents read the code closely and found real defects.
Each was reproduced by the lead before it was fixed.

| Defect | Effect | Fix | Test |
| --- | --- | --- | --- |
| `normalize_object` collapsed `..` before resolving symlinks | a tool allowed `a.txt` read `deep/a.txt` through `link/../a.txt`, and the monitor saw nothing | `os.path.realpath(text)` alone | `test_vocab.py` |
| any `.py`/`.pyc`/`.so` read was internal | a tool could read a `config.py` holding secrets | internal only when the first frame outside the monitor is the import system | `test_monitor.py`, 2 tests |
| any `__pycache__/*.pyc` write or delete was internal | a tool could write or delete such files | same rule | `test_vocab.py` |
| `exec` of a code object whose file exists counted as an import | `exec(compile(src, existing_file))` ran with nothing allowed | same rule | `test_monitor.py` |
| a bare program name reads `PATH`, missing from the plan | a legitimate call was refused | `catalog.py` adds `env::read PATH`; such a read is not marked as code | `test_catalog.py` |
| executor: `run` unbound when the monitor was already active | `UnboundLocalError`, report "refused by policy" | `_activate` checks `Monitor.busy()` first | `test_executor_fixes.py` |
| executor: decorators not run | the tool ran without its decorators | run the function as given; analyse the unwrapped one; note decorators as unmodelled | `test_executor_fixes.py` |
| executor: `_denied` read `reports[-1]` | wrong report under concurrency | pass the call's own report | covered by the wording tests |
| executor: every slangGraph refusal called "refused by policy" | misleading | "refused before running" unless the reason is a Cedar `dac:`/`mac:` decision | `test_executor_fixes.py` |
| executor: `build` outside the `try` | a failure left "pending" | moved inside | - |
| monitor kept its own device list | could drift from the analyzer's | built from `vocab.INTERNAL_DEVICES` | existing tests |
| `Unknown.parts` took part in equality | inconsistent with `Known.parts` | `compare=False` | - |

A guard added to `runtime_classes.build` (refuse unsettled plans) broke 15
tests that build manifests from such plans on purpose. It was reverted; a
comment now explains that the executor refuses those plans first.

Open defects found the same way are listed in DESIGN.md §7.

**Suite:** 450 tests, all pass, 15 expected failures. The demo shows every
call as its title says.

The three documentation agents were asked to re-check their line links against
the changed code and mark the fixed defects in their documents. The lead
re-checked the links in the documents the lead wrote.

## 2026-12-07: decisions on roles, handles and programs

The user decided (DESIGN.md §4.0, decisions 4 to 7):
- no access before permission, including reads during discovery;
- an open handle is never assumed to be allowed;
- seccomp is for discovering what unreadable code does;
- Cedar decides;
- Landlock enforces after approval;
- Cedar policies written from the user's answers should take over;
- compiled programs are interpreted, deferring accesses until first use and
  asking first for the value that can end the program soonest.

The question order in §2.1 is refined to "order of first use".

Phase 2A is re-planned as discovery plus enforcement. `docs/kernel-boundary.md`
says at the top that the supervisor is now a discovery tool, and that the
experiment's real reads break decision 4.

Probe for the explanation: one planned call through slangGraph's
`CedarObjectAuthorizer`, printing what Cedar receives:
- each object is an entity of type `slangGraph::FilePath`, whose id is a hash,
  with attributes `selector` (the path) and `source`;
- each request carries principal, `Action::"file::write"`, that entity, and a
  context holding `tool` and `requirement`;
- the call itself is a separate `Action::"call"` request on the `Tool` entity.

## 2026-12-07: the loop formalized

The user set out the loop the engine must follow, and asked for every access
to be a record of fields, with the pruning and the order defined on those
records. The design is in `docs/loop.md`. The decisions are DESIGN.md §4.0,
8-14, and the new phases A-C are in DESIGN.md §9. No code changed today.

Three probes, run before writing. The scripts are throwaway files in the
session scratchpad: `socket_and_handles.py`, `holes2.py`, `holes3.py`.

1. **What Python reports for a socket.** `socket.socket(AF_UNIX, SOCK_STREAM)`
   raises the audit event `socket.__new__ [1, 1, 0]`, which holds the family,
   type and protocol and names nothing. The path appears only at
   `socket.connect`.
2. **Handles that exist before the call can be named without touching them.**
   `os.readlink("/proc/self/fd/N")` gave `fd 3 -> .../app.db` and
   `fd 4 -> .../notes.txt`. A `sqlite3.Connection` has no attribute that names
   its file.
3. **Two holes in today's engine.**
   - A tool that calls `socket.socket(...)`, then `connect` and `sendall`.
     The plan has no access. `socket.socket` is the only unmodelled call
     listed. The plan is "settled", so the executor ran it. The monitor
     stopped the connect (`unfurl:outside_grant:net::connect unix:...`), and the
     pump received nothing.
   - A tool `note` that writes through a log file opened when its module
     loads. The plan has no access, only the unmodelled calls
     `TextIOWrapper.write` and `TextIOWrapper.flush`. The executor ran it
     under a policy that allows no file access. The monitor saw nothing,
     because writes through an open file raise no audit event. The text was
     written.

   Both come from the same rule: the executor refuses only plans that are not
   `settled`, and `settled` ignores unmodelled calls. Both are now listed in
   DESIGN.md §7.

Also checked:
- The permits the loop would store parse with `cedar check-parse`
  (cedar 4.15.0), including custom annotations and `.contains`.
- slangGraph decides each manifest line in three steps
  (`object_policy.py:629-653`): the owner ceiling, the user's envelope, and
  mandatory forbids. Only the second can be answered by a yes.
- Our owner ceiling is generated from the plan, and "can never say no"
  (`runtime_classes.py:80-97`).

What the formalization showed, beyond what was asked:
- **Analysis and execution become one run.** Approved actions are performed for
  real (decision 12), so the first call cannot be analysed first and run
  afterwards without making its changes twice. The engine therefore:
  - reads approved values early, to decide the rest before running;
  - runs the tool through gates, which pause it where only running can tell.

  The gates apply the engine's own rules, with real values. They are not the
  optional module.
- **Reading early lets every question come before any change.** In the
  `cleanup` example, all six questions are answered before the tool starts.
  With asking at each access, a no to the last question would come after the
  deletes.
- **The tie-break almost never has a choice in sequential code.** A batch holds
  only certain records, so no answer in it can make another one unneeded.
  Order of first use settles the rest. The tie-break is kept for threads and
  for interpreted programs.
- **One proposed exception to control-flow order** (loop.md §5.6): before the
  tool performs a change, ask whatever is already certain. Without it, a later
  no can leave the pump calibrated with nothing recorded. It is left to the
  user, together with three other open points (loop.md §12).

Checking the worked examples against today's analyzer (`run_loop_examples.py`,
scratchpad):
- **`cleanup`.** With `specialize(..., resolved=...)` the records match
  loop.md §10.2 at each of the three states. First: the job file is a pivot,
  the delete waits on it, `REPORT_MODE` is a pivot, and both writes are guarded
  by it. Then two known deletes. Then everything is settled.
- **`summarize`.** Today's analyzer lists the `abc.txt` read and the `DEBUG`
  read as certain. It still lists `abc.txt` after `DEBUG=false` is supplied,
  because it treats the `open` as the access, and `f.read()` as the use of an
  allowed handle. So it would ask two questions where the design asks one. The
  order of first use needs uses with positions and guards (Phase A1).

## 2026-12-07: the loop, second version

The user questioned the first version of `docs/loop.md`. Their points:
- Why does "the monitor" ask about `unknown`, and why not resolve it before
  running?
- What is the SQLite problem?
- Programs could be run under Landlock or seccomp to build the flow until a
  value is needed from the user.
- Why would the tool run again?
- Staging a write is wrong when the next step depends on its success.
- Checking Cedar in the analysis and again at run time looks circular. How are
  earlier policies reused? Could the tool be stepped through with Cedar? They
  asked for "an intelligent thing".
- The eleven-field record is "doing too much and very easy to get wrong".

`docs/loop.md` was rewritten as "Cedar steps the tool, the analyzer forecasts":
- **Three roles.** Cedar judges, a gate in front of every call in the tool's
  code enforces, the analyzer forecasts. A yes adds a permit; it never allows
  directly. Cedar answers the same in the forecast and at the gate, so there is
  no circle, and earlier permits are reused.
- **Two tuples.** An access is `⟨where, action, resource, context⟩`; a forecast
  is `⟨accesses, stop⟩`.
- **Reading ahead**, so that questions come before changes.
- **The scope of a yes is offered from the code's own expression** for the
  resource.
- **Replay** after a LangGraph `interrupt()`.
- **Programs.** They are stepped with seccomp; Landlock is for warm runs.
- **Unknown calls** go through resolution steps before running.

Probes (throwaway scripts in the session scratchpad: `sqlite_name.py`,
`so_imports.py`, `cedar_scope/`):
1. **Naming an SQLite connection reads nothing.** On a connection opened before
   the call, `PRAGMA database_list` returned the file's path with 0 read system
   calls (counted with `/proc/self/io`). It still answered after every page of
   the file had been overwritten with junk, while `SELECT` on the same
   connection failed with "file is not a database".
2. **The imported functions of a C extension show which OS functions it can
   reach**, but only per library:
   - `_json`: none, so it is pure;
   - `_sqlite3` with `libsqlite3`: `open64`, `stat64`, `unlink`, `mkdir`,
     `readlink`, `getenv`, `dlopen`;
   - `_ssl` and `_hashlib`, through `libcrypto`: `connect`, `socket`,
     `getaddrinfo`, `fopen`, ... — even for hashing;
   - `zlib`, `_socket` and `math` are compiled into this interpreter, with no
     separate file.

   My first version of the probe read the wrong column of `readelf`. It showed
   no OS function for `libsqlite3`; the fix was to read the symbol name from
   column 8.
3. **A permit scoped from the code works as intended.** A permit with
   `resource.selector like "/srv/data/*"`, scoped to the tool, gave ALLOW for
   `/srv/data/c.csv` and DENY for `/srv/reports/cleanup.txt`
   (`cedar authorize`, cedar 4.15.0).
4. **LangGraph re-runs a node after an interrupt.**
   `libs/langgraph/langgraph/types.py:902` says "The graph resumes from the
   start of the node, **re-executing** all logic". So a gate that asks through
   `interrupt()` must replay the accesses already performed, or the changes
   happen twice.

DESIGN.md: decision 14 now holds the two tuples. The other changes of this
version are listed as proposals awaiting the user. Phase A is re-planned:
- A1, the forecast;
- A2, Cedar and permits;
- A3, gates and the loop.

## 2026-12-07: explaining the roles, `interrupt()`, and the scope of a yes

The user asked for the judge, enforcer and forecaster to be explained again,
asked why `interrupt()` would be needed, and did not follow the "smart yes".
`docs/loop.md` §1, §3.1 and §5 now carry the explanations given.

Two demos (throwaway scripts in the session scratchpad: `interrupt_demo.py`
and `cedar_scope/`):

1. **`interrupt()` runs the node again.** A LangGraph node "deleted" a file,
   called `interrupt()`, and was resumed with `Command(resume="yes")`.
   - The node's body ran twice, and the deletion was recorded twice.
   - This confirms `types.py:902`.
   - Waiting in place is now the default; `interrupt()` with replay is needed
     only inside a server.
2. **A permit for the exact file against a permit for the folder.** For the
   delete requests:

   | Request | Exact-file permit | Folder permit |
   | --- | --- | --- |
   | `/srv/data/a.csv` | ALLOW | ALLOW |
   | `/srv/data/c.csv` | DENY | ALLOW |
   | `/srv/data/../../etc/passwd` | DENY | DENY |
   | `/srv/reports/cleanup.txt` | DENY | DENY |

   `vocab.normalize_object` gives `/srv/data/../../etc/passwd` the canonical
   name `/etc/passwd`, which is why the folder permit refuses it.

## 2026-12-08: the user's loop, restated; option B

The user wrote out the loop in their own words:
- start from the tool, an empty manifest and an empty Cedar policy;
- analyse, prune, and order by control and data dependency;
- ask Cedar about each access; if no permit matches, ask the user;
- a yes adds a permit and a manifest line;
- the tool runs while this happens;
- a program it starts is analysed or stepped in turn;
- a second run finds every permit and asks nothing.

This is option B of the previous answer: the tool runs, and it pauses at an
access that nothing allows yet. Recommendation changed from A to B.

Reason: in B every access passes a gate that asks Cedar when it happens. The
analysis therefore only predicts, and can be wrong without being unsafe:
- a missed access becomes a late question;
- a predicted access that never comes costs at most one question.

Probe (throwaway, session scratchpad `unfurl_dev/user_loop/loop_probe.py`).
The setup:
- a `cleanup(job_path)` tool;
- a gate written as an audit hook that asks the `cedar` CLI;
- a forecast hand-written for this one tool;
- a simulated user who says yes inside `data/` and no outside it.

| Run | Result | Questions |
| --- | --- | --- |
| 1, empty policy | stop at the job read: read and log write asked; stop at the first delete: the paused tool's `entries` are visible, both deletes asked | 4, all before the first write |
| 2, same job | every access allowed by the run-1 permits | 0 |
| 3, job lists `a.txt`, `../outside.txt`; gate only | `a.txt` deleted (permitted), then `../outside.txt` resolves outside `data/`, the user says no, the call is refused | 1; `a.txt` already gone |
| 3 again, with look-ahead | the forecast from the live `entries` includes the outside delete, which is asked first and refused | 1; nothing deleted |

Other checks:
- `strace` on `ls target` shows 14 file system calls before the first one on
  `target/`: the loader cache, libc, libselinux, libpcre2, the locale archive
  and `/proc/filesystems`.
- In Python, importing `json`, `csv`, `sqlite3` and `urllib.request` opens 59
  files.
- Both are reasons the empty policy needs a fixed base policy for the
  runtime's own reads.
- Manifest variables bind only to the tool's arguments, and manifests have no
  globs (`docs/security/manifests.md:281`, `:288`). A file named inside
  `job.txt` therefore cannot be a manifest line; it exists only as a permit,
  checked by the gate.

Corrections given to the user's version:
1. The tool performs its own writes. "Do the operation here" means letting
   the paused tool continue.
2. The ordering (the user's "min-heap") orders questions, not the tool's
   actions.
   - Rule proposed: before the tool makes a write, ask every question that
     can be asked at that point.
   - A refusal can then leave earlier writes in place only in three cases:
     the refused access depends on a write's result; it depends on a read
     that cannot be done early; or the forecast missed it.
3. `exec`: the class is known (`proc::exec`, `code::exec`, vocab.py:54-79).
   What is unknown is what the program does, and each of its accesses still
   passes the gate.
4. The empty policy needs a base policy for the runtime's own reads.

Awaiting the user:
- B confirmed;
- the ask-before-write rule;
- how long a yes lasts (this call, this session, always);
- who may answer. A yes adds a permit to the caller's policy, which slangGraph
  checks as `dac:envelope` (object_policy.py:564-568, 635-644). The owner
  ceiling is generated from the plan and never says no
  (runtime_classes.py:80-98). The reply first said the reverse; corrected
  the same day.

## 2026-12-08: recall of the resource definition, the tuple and the ordering examples

The user restated the core:
- the static analysis must identify every resource access, named or
  `unknown`;
- for domain classes it writes the class and the manifest;
- known values are propagated, and fully known, allowed accesses are performed;
- the order of checking and asking follows hops and dependencies;
- pauses ask for permission.

This is decisions 1, 9, 11, 12 and 13. The previous reply had put the gate at
the centre; decision 9 puts it at the places the analysis finds.

Recalled for the user, from the transcripts:
- the user's definition of a resource (decision 2);
- the proposed refinement in §10 (a name resolved by someone else);
- the ordering examples of 2026-12-05 to 2026-12-08: the unused open in a
  branch, `REPORT_MODE`, `len(names)`, the binary with `debug`, a write's
  success, a table name in an environment variable.

Probe (session scratchpad `unfurl_dev/manifest_const/const_line.py`):
- slangGraph's `parse_security_manifest` accepts `fs read abc.txt need`, a
  fixed name that is not an argument;
- `expand` resolves it against the working directory (`fs.realpath`,
  object_policy.py:1553-1559);
- it refuses the whole call when the file does not exist:
  `invalid_object:fs:read:path does not exist or cannot be resolved`.

What cannot be a reusable line is a name learned during the run, because
`@{...}` binds only arguments (manifests.md:281). The engine writes such a name
into the per-call manifest once it is known.

Proposed to the user:
- the access tuple gets `when` back: `⟨where, action, resource, context, when⟩`,
  where any field may name the result of an earlier access;
- readiness, certainty, hops and pruning are derived;
- this settles loop.md §14's "looking past a stop", since the analysis now
  lists every access.

## 2026-12-08: the user's decisions on the loop; dry run on their examples

The user decided (DESIGN.md §4.0, decisions 15-21):
- a resource is anything we need permission for (adopting the §10 proposal);
- the analysis must find every access, named or `unknown`, and a miss is our
  bug;
- there is no enforcer in the loop; run-time checking is optional failure
  analysis;
- the record is `⟨where, action, resource, context, when⟩`;
- hops counts accesses: `len(waits(a))`, with `waits` the whole chain;
- a yes adds a permit to the caller's policy, for the current session id;
- questions go to standard input; in development and tests every answer is
  yes;
- learned names are kept in the manifest.

docs/loop.md was rewritten as its third version. The new
docs/loop-examples.md is generated from a dry run of the algorithm on the
user's ordering examples (experiments/loop_dryrun/).

What the dry run is:
- the access records are written by hand from each tool's code;
- results come from a table;
- Cedar is real (the CLI, permits per session);
- one compiled program is stepped for real with seccomp.

Results:

| Example | First call | Later |
| --- | --- | --- |
| E1 `export_report` (unused open in a branch) | 2 questions; the header file never asked | 1 for the other branch |
| E2 `summarize` (`DEBUG`) | 1 | 2 with `DEBUG=true`, new session |
| E2b compiled `reader`, stepped | 2 (exec, `DEBUG` at exec); `abc.txt` behind a stand-in, never asked | 1 at the first read (real file swapped in at fd 3), then 0 |
| E3 `cleanup` (`REPORT_MODE`) | 5, all before running | 0; a no to the report write leaves nothing deleted, while asking at each access leaves both files deleted |
| E4 `count_lines` (data from `len`) | 2, the write after the read | 0; 2 in a new session |
| E5 `deploy` (early exit) | 1 | 2 when not exited |
| E6 `reserve` (write success) | 3, one at a stop after the `UPDATE` | 1 for the other branch |
| E7 `run_hook` (script named by a variable) | 7, the script's accesses found after it was read | 0 |

Found by the dry run:
- **Question order inside a round.** "Exit-deciding records first" asked about
  the `UPDATE` before its connection, and cannot save questions. It now picks
  only which read goes first; questions are in program order.
- **A write whose data comes from a read** waits for that read (E4). The
  2026-12-08 probe had broken this rule.
- **slangGraph refuses an empty caller policy set** (object_policy.py:466).
  A new session must not reach slangGraph before its first yes.
- **Kept manifest lines.** In slangGraph's own authorizer, a `need` line kept
  from another session refused a call that never uses it
  (`dac:envelope:summarize:1`). As `want`, it was dropped and the rest kept.
  Proposal: `need` for this call's lines, `want` for the rest.
- **Everything checks out in slangGraph.** All stored manifests parse; in
  session s-0001 every line is kept; in another session every call is
  refused.
- **Stepping a program works on this kernel.** The stand-in and the swap at
  the first read work here (`SECCOMP_ADDFD_FLAG_SETFD`). The environment was
  decided at exec from the binary's strings.

loop.md's second version had the gate as the safety piece; the user rejected
that framing (decision 16).

## 2026-12-08: the user's review of the examples (decisions 22-26)

- **Learned manifest lines live for one session** and are removed when it
  ends. Only one session is assumed, and cross-session reuse is a stated
  limitation (loop.md §15). This drops the `need`/`want` proposal.
- **`when` holds** condition records (one per `if`/`else`/`match`, with the
  value required) and the code that must have run first, such as the `open` a
  read or write goes through.
- **Ask early, perform writes in program order** (acquire/release, as the user
  framed it). A record that depends on a write waits until the tool has run up
  to that write. A failed access makes the tool raise as usual, so no later
  write happens. E3 is the model.
- **Domain classes are identified before anything is checked or asked.**
- **E6:** the `UPDATE` (`@2`) must wait for the connection (`@1`). The dry-run
  records missed this edge; the note is in loop-examples.md.

The formal statement of 23 and 24 is assigned to the planning agent. Its prompt
was updated with all of this and with the list of design documents.

E6, settled (decision 26): "the actual write waits but since both are hop 0 and
ready to be asked we should just ask in program order". A "happens after" edge
delays only the performing, so the dry-run transcript of E6 stands.

## 2026-12-08: the implementation plan, and decisions 27-37

The plan is [docs/implementation-plan.md](docs/implementation-plan.md). No
engine code was written. The baseline was confirmed first: 450 tests pass, 15
of them expected failures.

What the plan settles, with the user's answers (DESIGN.md §4.0, 27-37):
- **The tuples** (27): the analysis outputs a sequence of access, condition
  and exit. `when` is a set of `c = v` and `after @n`.
- **The rules** (28): two kinds of dependency; R1-R7; the claim that the
  writes performed are a prefix of the tool's own, in the same order.
- **Ask as soon as ready** (29), even ahead of program order. Asking never
  skips code. In E6 the third question comes right after the `UPDATE`.
- **One session** (30), the life of the engine. **The engine writes the
  `call` permit** (31).
- **Every open is asked at the `open`** (32): no stand-ins for Python tools.
  E1 asks 3 then 0; E2 asks 2. Chosen because it makes the logic simple.
- **A yes covers the exact object** (33); a folder is an object.
- **A stop that sees a different access** asks about the real one and logs an
  analysis defect (34). **Relative paths** follow `os.chdir` (35).
- **Programs without source: windows of held calls** (36), Phase C.
- **Two planes** (37): `decide.py` decides records in order of readiness;
  `execute.py` performs accesses in program order; four messages between them.

Seven probes were run outside the repository; the plan's §16 records them:
1. the test suite;
2. a verdict per record through slangGraph's own authorizer, with a second
   probe that tells "no permit" from "forbid" and works for an empty session;
3. a twin of a tool made by rewriting its call sites: pinned values arrive,
   writes run once and in order, a refusal is not caught by `except Exception`;
4. `sys.monitoring` cannot replace a call's result;
5. a decorated tool run through its twin by swapping the inner code;
6. a placeholder file object swapped at first use (now only for programs);
7. a window for a compiled program: an open for writing held as a private
   buffer, asked together with the next read, then performed in order.

Found on the way:
- a place needs its end position: in `os.path.basename(p).upper()` both calls
  start at the same column;
- slangGraph requires a caller `call` permit for a call with no lines;
- `os.chdir` is not in the catalogue, which is the relative-path defect of §7;
- docs/loop-examples.md lines 940 onward repeat every transcript inside E7's
  table (`build_doc.py:39` does not cut the tables). Not fixed yet; the plan
  gives it to agent A9. A note at the top of that document says what the
  later decisions change in it.

Corridor's `analyzePlan` was not available; the plan's §15 is a security
review done by hand.

Documents updated: DESIGN.md (decisions 27-37), docs/loop.md (fourth version:
§2 the tuples, §3 the two planes, §10 windows), docs/README.md (glossary).

Next: Phase 0. The lead writes `records.py`, the fixtures and the mechanism
tests, then Phase A1 starts.

## 2026-12-08: Phase 0 (the lead)

Built, before any agent starts (implementation-plan.md §11, Phase 0):
- `records.py`: the shared types (`Site`, `Where`, `Expr`, `Is`, `After`, `Access`, `Cond`, `Exit`,
  `Result`, `Analysis`, `Verdict`, `Caller`, `Question`, `Answer`, `Permit`, `Line`, `LiveCall`,
  `Refused`) and every derived function (`needs`, `waits`, `hops`, `ready`, `pruned`, `released`,
  `clash`, `wanted_ahead`, `safe_ahead`, `decides_exit`, `decides_condition`, `joined_to`, `validate`).
- `tests/loop_fixtures.py`: E1-E7 as stand-in analyses under the fourth version, with their expected
  runs (questions, writes, end), including the failure runs of plan §12.3.
- `tests/loop_reference.py`: a reference loop over the fixtures, the oracle for `decide.py`/`loop.py`.
- `tests/loop_real.py`: the same runs on the real analysis, items named like the fixtures.
- `tests/test_records.py` (27) and `tests/test_mechanisms.py` (13: probes 2-7 of plan §16).
- `vocab.py`: classes `socket` (`create`) and `unknown` (`call`, `code`); `net` gains `send`, `recv`;
  `db` gains `read`, `write`. These names appear in Cedar policies, so the lead fixes them.
- `catalog.py`: `Sink` gains `snapshot`, `read`, `replay` (no behaviour yet); `LOOP_FUNCTIONS`,
  `LOOP_METHODS` and `loop=True` on the lookups; `live_sink` declared.

Decisions taken while writing the types (within the plan; reviewable):
- `when` names a condition by its `where` (`Is(cond, value)`), not by the condition object, so that
  requirements stay hashable and small.
- `Where` has a fourth field, `part`: one call can make two accesses (`shutil.copy`).
- The read fetched first is one an exit depends on, then one a condition depends on, then program
  order. The middle rank is new: in E1 it fetches `REPORT_STYLE` before the header, so the header is
  never read ahead in brief mode. Still decision 18's replaceable policy.
- Items after an `if` whose body leaves the tool do not repeat the negated condition: the exit record
  carries it (`needs` includes the conditions of exits before an item).
- A file read's snapshot is its bytes; the engine performs repeatable reads itself and hands the tool a
  pinned copy, so the analysis can always use a read's content.

Result: 490 tests pass, 15 of them the old expected failures. The reference loop reproduces every
expected run of the fixtures.

## 2026-12-08: Phase A1 (agents A1, A2, A4), reviewed

- **A1, the analysis core.** `specialize.analyse()` outputs `S`: accesses, conditions with values, exits,
  `Where` with `via`/`item`/`part`, `known` by `Where`, failures (a failed access raises in the walk and
  takes the matching handler), `unknown::call`, `unknown::code`, `match`, contexts written through a
  handle. `examples/loop_tools.py` holds E1-E7 as real tools. 92 tests; E1-E5 and E7 reproduce every
  fixture run through `loop_real` and `loop_reference`. `specialize()` is unchanged.
- **A2, judge, answers, session.** `judge.Judge` (two probes through slangGraph's own authorizer, cached),
  `answer` (standard input with no as default, always-yes, scripted; control characters escaped),
  `session.SessionStore` (one private folder, removed at the end). 85 tests.
- **A4, catalogue.** Loop-only entries for sockets, SQLite statements, `os.chdir`; `read`/`replay` for the
  repeatable reads; `snapshot_of`; `live_sink`; `HANDLE_WRITERS`. 65 tests.
- **Lead:** `catalog.READERS`/`reader_for`, one reader per repeatable action.

Review (the lead ran the suite and probed the analysis by hand): 732 tests pass, 15 expected failures.
Found:
1. A `return` inside `try`/`finally` is placed after the `finally`, but the rest of the `try` body does
   not carry the negated condition, so in `if c: return` followed by a delete, the delete is asked
   before `c` is known. Wasted question (P2), not unsafe. To A6.
2. `con.execute(...)` makes no record yet: the walker treats it as a plain handle method and does not
   look at the new database entries. To A6 (E6).
3. A snapshot is per action (`os.path.exists` pins a facts dict), but the code expects the call's own
   value. The analysis must turn a pinned snapshot into the call's value with the sink's `replay`. To A6.
4. slangGraph's `CedarObjectAuthorizer` leaves a folder in `/tmp` per instance. The judge and the probe
   test now remove theirs; the old executor's tests still leave 32 per run (old pipeline, not changed).
5. Common library calls the catalogue does not model (`time.time`, `random.randint`) become
   `unknown::call` and would be asked. To A6: values only the running tool has (`RUN`), no record.

## 2026-12-08: Phase A2 (agents A3, A5, A6), reviewed

- **A3, the decision plane and the loop.** `decide.Decisions` (R1-R3, the fetch order, budgets, the joined
  socket question, `require` for a concrete access at a stop) and `loop.Loop` (the four messages).
  Matches the reference loop event for event on every fixture run; real Cedar on E3 and E6. 61 tests.
  Deviation accepted: `decide` "peeks" at records that are not ready yet and keeps only a Cedar ALLOW, so a
  warm call does not read ahead what a stored permit already covers (E4, E7). Nothing is asked early.
- **A5, the execution plane and the twin.** `twin.py` (call sites, subscripts, `in`, loops rewritten; the
  twin is built from the analysis's own syntax tree, so sites match exactly; decorated tools by a code
  swap) and `execute.Execution` (steps 1-8 of plan §7.3). Every example tool behaves the same through a
  twin that says go to everything. 87 tests. Constructs it cannot preserve are listed in its report:
  threads the tool starts are not followed; some subscript stores and chained `in` are not stops.
- **A6, the analysis, second part.** Statements and sockets through a handle with `After`; bound methods
  of user classes walked; handles opened before the call named without touching them (`handles.py`);
  the current folder tracked through `os.chdir`; a pinned snapshot turned into the call's own value by
  the sink's `replay`; `return` inside `try`/`finally` fixed; `RUN_VALUED` calls (clock, random) make no
  record. E6 now reproduces every fixture run; example 05's tool gives create, connect, send, recv with
  their `After` chain and no unknown call. 106 + 15 tests.

The lead's review:
- Fixed a hazard A6 reported: a read through a file opened before the call had a known path and no
  `After`, so the engine could have read the whole file by name ahead of the tool. Its data now reads
  `RUN`: it is decided at its own stop and never read ahead.
- Added `Execution.performed` (every access performed, in order, and by whom) and `engine.py`
  (`Call`: decide, then run; `call_tool`), the composition both the executor and the tests use.
- Ran both planes together on real files and real Cedar (E3, E6): five questions before the first
  delete, and a no to the report leaves both files; in E6 the third question comes after the `UPDATE`
  and before the commit (another connection still sees the old stock), and a no leaves the stock
  unchanged and writes no order file. No defects reported by the execution plane.

1001 tests pass, 15 expected failures.

## 2026-12-08: Phase A3 (agents A7, A8, A9), reviewed; Phase A done

- **A7, the slangGraph executor.** `loop_executor.LoopHostExecutor` and `secure_loop`: `engine.Call.begin()`,
  then a manifest of the records acquired before running (bound variables, owner ceiling, the session's
  permits; the `call` permit written by the engine when there are no lines), handed to slangGraph's
  `ObjectPolicyHostExecutor`; the dispatcher runs the twin. slangGraph's authorization artifacts are kept
  under the session folder and removed with it. 23 tests: every example end to end through a real
  `ToolNode` with real files, SQLite, shell scripts and Cedar; every question count matches plan §12.1.
- **A8, properties and failures.** 146 tests: P1 (checked against the audit-hook monitor in recording mode,
  and the engine's own question-before-performed order for what the monitor cannot see), P2-P6, the claim
  of plan §2.8 (the engine's writes are a prefix of the plain tool's, run on a copy of the same folder,
  for every answer pattern), and every failure row of §12.3.
- **A9, documents.** See its report and docs/README.md.

The lead's review:
- A8 found a defect in `engine.Call.run`: a tool that catches `BaseException` swallows the refusal and
  returns, and the call was reported as returned. The execution plane had refused every later stop, so
  nothing more was performed; only the report was wrong. Fixed: after a normal return, `run` checks
  whether the call was refused. The expected failure that documented it now passes.
- Workspace examples 01-05 run unchanged (03 and 04 allow alice and deny bob; 05's automated demo passes
  against the pump simulator).
- `examples/loop_demo.py` (lead): the seven examples at a terminal through a real `ToolNode`, with real
  questions on standard input (`--yes` for the development default). Checked with typed answers: a no to
  E3's report refuses the call before any delete.

Known limits, for the next phases:
- A refusal at a stop (after the tool started) leaves the graph as `HostExecutionError`, as the old
  executor's "stopped while running" did; the model sees a message only for refusals before running.
- `/bin/sh` is named by its resolved path (`/usr/bin/dash` here); docs/loop-examples.md still says `/bin/sh`.
- `await asyncio.sleep(0)` in an async tool is an `unknown::call` question.
- The old executor's tests still leave 32 `slanggraph-cedar-artifacts-*` folders in `/tmp` per run.

1170 tests pass, 15 expected failures (the old ones).

A9's review (documents) found three more defects, fixed by the lead:
- **A read the engine could fetch but not hand back was performed twice** (`os.stat`, `Path.iterdir`, ...
  have a reader for their action but no `replay`): the answers rested on the engine's read, and the tool
  read again. `records.Analysis` now carries `replayable`, the reads whose call has a `replay`; the
  execution plane fetches only those.
- **A tool that cannot be run as its twin** (a generator, a source changed since loading) was asked about
  and then failed. `engine.Call.begin` now refuses it before anything is asked ("not twinnable"). This is
  safer than plan §7.2's single `unknown::code` record, which would have let it run with no stop.
- docs/loop-examples.md repeated every transcript inside E7's table; `build_doc.py` fixed by A9, the
  document regenerated by the lead (226 duplicated lines removed, nothing else changed).
`tests/test_review_fixes.py` holds a regression test for each defect the reviews found.

## 2026-12-08 (later): engine errors fail closed (the lead, after Phase A)

Found by running `examples/loop_demo.py` without `cedar` on `PATH`. Every call failed closed (nothing
performed), but:
- `engine.Call.begin` caught only `Refused` and `TwinError`, so an engine error (Cedar missing, a policy
  Cedar rejects, a bug in the analysis) crashed the graph instead of denying the call;
- `Outcome.end` started as `"returned"`, so such a call was reported as returned;
- at a stop, the execution plane passed an engine error from the decision plane into the tool as an
  ordinary exception. A tool's own `except Exception` could swallow it and go on. Nothing undecided was
  performed (the stop raises before the tool's call), but the call went on, and its report blamed the tool.

Fixed (decision 1: a failure of the engine is never a reason to go on):
- an engine error before running refuses the call: "refused before running", reason `engine error: ...`;
  the model sees `Access denied by security: unfurl:refused:engine error: ...`;
- at a stop it becomes a `Refused` (not an `Exception`), so every later stop refuses and the tool cannot
  catch it with `except Exception`;
- `Outcome.end` starts as `"pending"` and becomes `"returned"` only when the tool returned.
Regression tests: `tests/test_review_fixes.py` (5 to 8). 1178 tests pass, 15 expected failures.

## 2026-12-08: Phase B, first step (agents B1, B2, B3), reviewed

- **B1, domain classes** (`domain.py`; extends `decide.py`, `judge.py`). The lead's design: a domain class is
  a lens in the decision plane, not a record. When a record carries a message in a known format (a JSON
  line sent on a socket), the lens parses the real bytes; if they name an operation of the class, the
  domain request (`pump::calibrate pump-1`) must be allowed as well as the basic record. The analysis and
  the execution plane do not change. `identify(fn)` rebuilt example 05's hand-written class from its code:
  the `pump` block's operations and object, and all five `map` lines, match the example's text. With the
  pump simulator: a yes delivers `calibrate`, a no delivers nothing, a forbid on `pump::calibrate`
  refuses before any question. 62 tests.
- **B2, programs** (`programs.py`, `syscalls.py`). Steps a compiled program one held system call at a time
  with seccomp user notification: every call that names something is a record decided by
  `Decisions.require`; the loader's reads fall under a visible base list; a read-only open gets a
  placeholder and is decided at its first use (E2b); the supervisor performs an approved open itself; any
  system call in neither the held nor the internal table is decided as `unknown::call`. Needs ptrace
  permission over the child (`pidfd_getfd`; this machine's `ptrace_scope` is 1). 41 tests.
- **B3, scripts and failure analysis** (`scripts.py`, `failure_analysis.py`). A shell script read from its
  pinned text gives records in program order (E7's four), with a condition record for `&&`/`||`;
  what it cannot read is `unknown::code`. `pinned_path` runs a sealed in-memory copy. The failure analysis
  runs the audit-hook monitor in recording mode and lists what the analysis missed (it found
  `filecmp.cmp`, which reads files with no record). 79 tests.

The lead's review: 1360 tests pass. A stepped `sh -c "cp a b; rm a; echo > c"` with a no to the delete
was killed before `rm`; `a` stayed and `c` was never written. Decisions for the next step:
- a shell's `PATH` lookups (`stat /usr/bin/cp`) became records: `stat` under the system program folders
  joins the base list;
- a yes to read, write, delete or list an object also stores an implied `file::stat` permit for it
  (visible, marked `implied`): `cp` stats its source and destination before copying;
- one question per socket (loop.md §9: the send goes "inside the connect question"), so example 05's
  command asks once. Not for database connections: E6's two questions were confirmed by the user
  (decision 26);
- a program receives `PATH`, `LANG`, `LC_*`, `TZ`, `TERM` from a visible base list; other variables only
  when asked.

## 2026-12-08: Phase B, second step (B4, B5, B6) and decision 38, reviewed; Phase B done

- **B4, programs and scripts in Python tools.** `subprocess.run`, `call`, `check_call`, `check_output` and
  `os.system` are emulated by stepping the program (`Sink.perform`, `programs.Stepper`); forms that cannot
  be emulated run unstepped with a defect `not stepped: ...` (the program is then decided as a whole). A
  program gets `PATH`, `LANG`, `LC_*`, `TZ`, `TERM` (`syscalls.BASE_ENV`) and only the other variables it was
  asked about. A shell script is a `file::read` record at the exec's site, read ahead, analysed with
  `scripts.analyse_shell`, and run from its pinned copy (a test rewrote the script to `rm <input>` after the
  questions: the input stayed, the approved copy ran). `stat` of system program folders and of the
  program's own `PATH` folders is in the base list. 59 tests.
- **B5, quieter questions.** One question per socket; a yes to read, write, delete or list a file also stores
  an implied `file::stat` permit (visible, `@unfurl("implied")`). The lead then gave `Permit` an `implies`
  field instead of B5's encoding of the source action in `where`.
- **Decision 38 (the user):** writes through one handle form one question with the access that opened it; a
  read through a handle is asked on its own. The lead applied it in `decide._group` for every handle (not
  only sockets) and in the reference loop. E6 asks 2 questions instead of 3; example 05's command asks 2
  (the request with the socket's writes, then the reply); a script's writes are asked with the shell's exec
  (E7: 4 questions for the real `nightly.sh`). B6 updated the expectations (every change listed in its
  report; no defect found).
- **The lead, from B6's report:** a forbidden later read (the reply) was found only after the writes before
  it had been answered. Now any ready record that is forbidden, or whose domain request is, refuses the call
  before anything is asked: the call could never complete, and earlier answers could only lead to changes
  that cannot be undone.

1455 tests pass, 15 expected failures. `examples/loop_demo.py`: E1 3/0, E2 2/0, E3 5/0, E4 2/0, E5 5/0
(its push program is now stepped), E6 2/1, E7 3/0 (the demo's hook only echoes).

## 2026-12-08: Phase C (agent C1, windows of held calls), reviewed

The first run of C1 was cut off, together with the lead's context, after it had written the window code in
`programs.py` and `syscalls.py` but no tests and no report. The suite then had one stale expectation. On
resuming, the lead read this log and the file times against the phase backups, checked by hand that probe 7's
program already worked with windows, kept a snapshot (`unfurl-C1-interrupted.tgz`), and relaunched C1 with a
note to finish and not start over.

- **C1, windows (decision 36).** `programs.step(..., windows=True, window_records=64, window_bytes=1 MiB,
  decide_window=...)`, on by default when stepping.
  - An open for writing gets a private in-memory file at the program's descriptor; a socket, its connect and its
    sends get a private socket; a read-only open keeps its placeholder.
  - A window ends at a read of real data, a call with no promise, any other call on a promised descriptor, a
    limit, `fork`, or the program's exit.
  - Its records are then decided together (`Decisions.decide` on an `Analysis` of the window, then `require`
    for what is left), and only then performed, in program order.
  - A promised call that fails for real kills the program (`Stepped.failed`); the tool sees what a killed program
    gives (`CalledProcessError(-9)` with `check=True`).
  - 60 tests in `tests/test_windows.py`. One expectation changed: a `write` on a connected socket is now a
    `net::send` record of its window. It had no record before, because a plain `write` was not held.
  - The compiled pump client run by a Python tool asks `pump::calibrate pump-1` together with its socket's create,
    connect and send, as one question, before the pump receives anything. A yes delivers the command; a no
    delivers nothing.

The lead's review found one defect, fixed:
- An existing file opened for writing in place (no `O_TRUNC`, no `O_APPEND`) got a promise, and the buffer was
  replayed from offset 0 at the end of the window. A `pwrite` at a high offset would then have zeroed bytes the
  program never touched. Such an open now gets no promise: it is decided at the hold and performed for real, as
  before windows. A promise is kept only when the buffer is the file's whole new content (a new file, or
  `O_TRUNC`) or exactly what is added (`O_APPEND`). Regression tests: `test_windows.InPlaceWrite`.

Limits C1 reported, kept as known limits:
- With windows on, every program's `fcntl`, `ioctl`, `dup*`, `poll` and `recv*` calls go through the supervisor
  even when nothing is promised: a speed cost.
- Bytes a program writes to a promised socket are drained into the supervisor's memory. `window_bytes` is checked
  only at held calls, so a program that only writes grows that memory until the next held call or the timeout.
- A promised `connect` answers 0 at once, never `EINPROGRESS`.

1517 tests pass, 15 expected failures (the old ones). `examples/loop_demo.py` gives the counts of the Phase B entry.

## 2026-12-09: audit of the build against the implementation plan (the lead and three read-only auditors)

The user asked for a check of [docs/implementation-plan.md](docs/implementation-plan.md) against what was built.
No engine code was changed. The lead read the core (`records`, `decide`, `loop`, `execute`, `twin`, `engine`, `judge`,
`answer`, `session`, `loop_executor`) and ran its own probes. Three Sonnet auditors, each forbidden to write to the
repository, checked the analysis (§6), programs and windows (§10), and the tests (§12, with 17 mutations on a copy). The
lead ran every reproduction named below again before writing it here.

The suite: 1517 tests pass, 15 expected failures. `examples/loop_demo.py --yes`: E1 3/0, E2 2/0, E3 5/0, E4 2/0, E5 5/0,
E6 2/1, E7 3/0.

**What matches the plan.** The three tuples and every derived function of §2.3; R1-R7 for a named access that has a stop;
the two probes of the judge, the escaping and the `unnameable` verdict; the store (0700, 0600, rename, the log cut to 200
characters); the default no and the escaping of the question; the twin (source check, pass-through, code swap); refusal
(`Refused` is not an `Exception`, every later stop refuses, a swallowed refusal is still reported); the `call` permit;
D6 (a stop decides the real name); R6 condition 5 (a read after a write to the same file, also through a symlink, is not
read ahead); stepping by default-hold (an unknown system call is decided, another architecture is killed); children and
threads of a program are held; the pinned script runs; the environment decided at exec; windows (probe 7, both noes).
42 shapes of "an access through an implicit call" written by the lead all produced a record and a question.

**The result in one sentence.** For the paths the examples take, the loop does what the plan says; but P1 (nothing before
permission) and decision 16 (every access found) do not hold in general: each item marked **open** below was reproduced
with an answerer that says no to everything, and the access happened.

### Defects: an access happens with no decision

Analysis (`specialize.py`, `catalog.py`); plan §6, §15 "the analysis never calls a method on a live object":
- **A1, open. The analysis performs the access itself.** `catalog.is_pure_callable` (catalog.py:1740-1749) calls any
  callable whose module is in `PURE_MODULES`. `operator.methodcaller("unlink")(pathlib.Path(p))` deletes the file during
  `analyse()`; no record. Same family: `methodcaller("write_bytes" | "touch" | "mkdir" | "rename")`, `base64.encode(f, g)`,
  and `list(f)`, `itertools.islice(f, 1)`, `hashlib.file_digest(f)` on a live file.
- **A2, open. The analysis runs code of arguments, globals and helpers**: `__str__`, `__len__`, `__iter__`, `__hash__`,
  `__fspath__`, `__eq__`, `__lt__`, `__format__`, `__copy__`, and `json.dump(default=helper)`. A live file argument was
  consumed by the analysis, so the tool returned 0 lines instead of 3. `re.match("(a+)+$", ...)` and
  `math.factorial(10**7)` on known values hang the analysis.
- **A3, open. No record** for code of an existing user object reached without a written call (a property, `__getitem__`,
  `with obj`, `for x in obj`, `__bool__`, a setter); for a user exception's `__init__` (specialize.py:1530-1535); for a
  decorator that uses `functools.wraps`, on a helper or on the tool itself (the wrapper is never walked).
- **A4, open. A method call on an unknown receiver has no record** (specialize.py:1394-1401): `LOG.buffer.write(b)`,
  `PROC.stdin.write(b)`, `logger.handlers[0].stream.write(...)`.
- **A5, open. `print(..., file=f)` is ignored** (specialize.py:97).
- **A6, open. The whole environment**: `dict(os.environ)`, `list(os.environ)`, `for k in os.environ`, `{**os.environ}`
  have no record (`.items()`, `.copy()`, `.get()` do). The old limit "many objects in one call" (`os.walk`, `rglob`,
  `copytree`, `makedirs`) is unchanged in the loop: one record for the top object, and no defect is logged at run time.
- **A7, open. An in-memory SQLite database** makes no record, but `ATTACH` and `VACUUM INTO` write real files
  (specialize.py:2418-2423).
- **A8, open. The name asked about is not the object used**: `dir_fd=` is ignored (the question named a path that does
  not exist, another file was deleted, no defect logged); `open(p, "w", opener=f)` (asked `ok.txt`, wrote `elsewhere.txt`).
- A9, low. A stale name after code the walker does not follow, and a relative path after `contextlib.chdir` or
  `os.fchdir`: the first question names the wrong object; the stop then asks about the real one and logs the defect
  (decision 34 works).

The loop (`decide.py`, `execute.py`, `domain.py`); R4:
- **L1, open. A record with no stop is never decided unless it is ready before the tool gets there.** `unknown::code` is
  not a place (execute.py:103); `decide` skips template records (decide.py:156); `hops` waits for the tool to be "at" a
  record whose `when` reads `run` (records.py:528). So nothing ever decides:
  - unknown code behind a run-time value: `if time.time() > 0: list(map(os.remove, [p]))`; the same after an early
    `return` that tests a run-time value; the same inside a helper;
  - unknown code inside a loop of more than 64 passes (no run-time value needed): `for i in range(100): list(map(...))`;
  - a named access in a helper reached through `functools.partial(helper, p + run_time_suffix)()`: `_beyond`
    (execute.py:322-328) passes the call through when it cannot follow a callee the analysis walked.
  The plan has a gap here too: §2.6 says "the tool being at `a` makes `a` ready", and §7 gives `unknown::code` no stop.
- **L2, open. The domain lens fails open.** `domain.request_of` gives no request when the analysis does not have the
  message (domain.py:117), and the stop keeps the forecast's context, not the real bytes. With `forbid pump::calibrate`
  and a `calibrate` message that also holds `time.time()`: after one allowed `inspect` in the session, the calibrate was
  sent with no question. Two JSON lines in one send also give no request; a key written twice is read as its last value.

Programs (`programs.py`, `syscalls.py`); plan §10 "the path that was checked is the path that is opened":
- **P1, open. "Continue" after a decision.** The kernel reads the path or address again from the program's memory, and a
  second thread can change it in between: a secret was read with no decision in 7 of 12 runs (through a base-list path),
  a refused file was deleted in 5 of 12. A pointer the supervisor cannot read is also answered "continue"
  (programs.py:486-487): 5 of 15. It applies to base-list opens, `/dev/null`, `O_PATH`, `O_NOFOLLOW`, `O_TMPFILE`,
  devices, `unlink`, `rename`, `chmod`, `exec`, `chdir` and a connect that is not promised.
- **P2, open.** `fchmod`, `fchown`, `futimens`, `fsetxattr` on a descriptor opened for reading pass with no write
  decision (they are in `INTERNAL`, syscalls.py:321-322).
- **P3, open.** `link()` is decided for the new name only: a forbidden file was overwritten through it.
- **P4, open.** `openat2` with `RESOLVE_IN_ROOT` asks about `/etc/hostname` and opens `<dirfd>/etc/hostname`. An abstract
  Unix socket name is cut at its first NUL.
- P8, by design but not noted. `subprocess.Popen`, `getoutput`, `getstatusoutput`, `os.popen`, `os.posix_spawn` and
  `os.exec*` are never stepped: one `proc::exec` question, and no `not stepped` defect (a test asserts there is none).

### Defects: wrong behaviour, no access without a decision

- P5. A promised file is never written when the program's last thread ends with `SYS_exit` or the program dies by a
  signal (`WINDOW_END` has `exit_group` only, syscalls.py:290). No report.
- P6. `pwrite` on an `O_APPEND` promise is replayed with a hole of NUL bytes.
- P7. After `prctl(PR_SET_DUMPABLE, 0)` the supervisor cannot read the program's memory and never answers: the call hangs
  until the timeout (3600 s by default).
- S1. `SessionStore.end()` with a root the caller gave leaves `artifacts/`, with `envelope.cedar` holding the session's
  permits. With the default temporary root everything is removed.

### Plan items not built, or changed with no entry in this log

- Warm runs under Landlock, and the fall back to stepping (§10; B2 "done when"). Not built.
- The base list is a Python tuple (syscalls.py:336-363), not Cedar permits marked `@unfurl("base")` (§10).
- A record decided at a stop has no grant in the report and no slangGraph artifacts (§8.1 step 5): `judge._probe`
  removes its folder; only `log.jsonl` has the verdict.
- No budget of stops per call; bytes read ahead are limited per file only (§15).
- The attribute `via` (§4, §8.5). The context is not in the permit's annotations (§8.5).
- `os.chdir` is itself asked (`file::stat` of the folder, catalog.py:1549): §12.3's "one question" is two, and three
  when the folder comes from a file. No engine test for these two rows.
- E2b asks 3; 1; 0 through the engine (the program's own binary is read to find variable names), not 2; 1; 0 (§12.1).
- `test_toggle_flag_can_be_unfurled` is still an expected failure (§6.4 says Phase A removes it); `analyse` does handle
  the tool, with no test.
- The pump question shows `value 2.5`, not "offset 2.5" (B1 "done when").
- Small: `Analysis.places` is `sites()`; `normalize_object` has no folder argument (the walker joins it);
  `tests/test_analyse_handles.py` is `tests/test_analyse_two.py`.

### Tests

All 16 planned mutations were noticed by at least one test (R4, refusal, R3, D5, forbid, the second probe, the default
answer, `end()`, escaping, the swallowed refusal, the budget, the source check, `hops`). Where the tests are thin:
- R7 (a pinned read is not performed again) and R6 conditions 2 and 5 are caught by unit tests only; no example has a
  clash, and no end-to-end test says which reads are done ahead.
- E4's "the question shows the line count": removing the data from every question failed nothing in the example,
  property and failure tests.
- No test compares the stored lines and permits with loop-examples.md (§12.1's last sentence).
- "After `end()` the same call is refused" is asserted for one tool. P5's warm call runs without the monitor.
- No test runs two threads against a held call (P1), and none covers A1-A8 or L1-L2.

### Documents behind the code

- [docs/loop-examples.md](docs/loop-examples.md) is still the dry run (A9: "generated from the engine's real
  transcripts"). Its summary says E1 2, E2 1, E6 3, E7 7; the engine asks 3, 2, 2, 4.
- No component document for `domain.py`, `programs.py`, `syscalls.py`, `scripts.py`, `failure_analysis.py`.
  [docs/planes.md](docs/planes.md) line 408 says there is no `programs.py`; [docs/README.md](docs/README.md) says programs
  and domain classes are not built.

### Where the reproductions are

In the session scratchpad, which is temporary: `/tmp/claude-6883905/s/697022647749/scratchpad/` with `lead/p/` (L1, L2,
S1: `run_gap.py`, `run_gap2.py`, `run_helper.py`, `run_pump2.py`, `artifacts.py`), `audit_analysis/` (`repro_*.py`,
`p5.py`), `audit_programs/` (`race_*.py`, `probe2.py`, `inroot.py`, `poptest.py`, `lens.py`) and `audit_tests/` (`m1.py`
to `m17.py`, `probes/`). Nothing is fixed yet; each open item should become a test in `tests/test_review_fixes.py` when
it is.

## 2026-12-09: documents of the implementation; a domain-class bug found by them

The user found the documents hard to follow ("some places say it is analyzer, some places say we have the
unfurlexecutor") and asked how the implementation works.
- `docs/how-it-works.md` (lead): the first pipeline (`UnfurlHostExecutor`) and the loop (`LoopHostExecutor`)
  side by side, fed by one analyzer; one call through the loop; settle; the twin and its stops; E6 across the
  two planes; programs and windows; which name means what. executor.md, analyzer.md and README.md now say
  which pipeline they describe.
- Documentation agents: D1 `docs/domain.md`; D2 `docs/programs.md`; D3 `docs/analyzer.md` §12 (a walk, step by
  step) and `docs/scripts-and-failure-analysis.md`.
- No language model is used anywhere in the code (checked by search). The design allowed one only to name a
  class for compiled programs, off by default; it is not built.

D1 found a bug while running example 05 through `secure_loop` and a real `ToolNode`: Bob, under example 05's
own `POLICY` (Bob may `pump::calibrate`), was refused with `object_policy:cedar:validation:envelope`. When the
policy allows the domain request, no question declares the `pump` class to the session, and the executor left
the class block out of the manifest handed to slangGraph, so Cedar rejected a policy naming `pump::calibrate`.
Fixed by the lead: `_class_blocks` always declares the tool's own domain classes. Regression test
`tests/test_review_fixes.py` `DomainPolicyThroughToolNode` (fails without the fix, passes with it). The domain
tests had decided through `engine.call_tool`, never through `ToolNode`.

D1 also found that loop.md §11 differs from the code in several places (marked there, listed in domain.md §9).
One is a weaker guarantee than designed, left for the user to decide: the basic permits a yes stores are not
limited to the domain action, so a message the lens cannot read as a request goes through on the basic permits.

Later the same day (2026-12-09):
- D2 wrote `docs/programs.md` and D3 wrote `docs/analyzer.md` §12 and `docs/scripts-and-failure-analysis.md`, with real
  runs. They found stale statements, fixed by the lead: loop.md §10 (the stand-in is an in-memory file, not
  `/dev/null`; a program gets `BASE_ENV`, not an empty environment; a call with no promise joins the window as its
  last record; the shell analyser exists), how-it-works.md §5 (plain writes on a promised socket are kept, not
  held), planes.md ("there is no `programs.py`"), the plan's B2 row (an unknown system call is asked, not refused),
  kernel-boundary.md (a status note), README.md (rows for the three new documents; domain classes, programs and
  windows are built).
- Code links: the documents written at the end of Phase A pointed at lines that later phases moved. The lead
  re-anchored them by looking up each link's old line (backup `unfurl-after-phaseA2.tgz`) in today's code: 120
  moved automatically, 8 by hand. All 1747 links in docs/ now resolve.
- Noted, not changed: `scripts._POSIX_SHELLS` includes `zsh` and `busybox`, `catalog.POSIX_SHELLS` does not, so a
  zsh script run by a tool is stepped as a program but not read and analysed as a script.

1518 tests pass, 15 expected failures (the old ones).

## 2026-12-09: how the walk works; a gap in it (hidden calls)

The user asked how the analyzer can sort every statement into a few kinds. `docs/analyzer.md` §0 (lead) now
explains: the walk is over Python's syntax tree (`ast.parse`); Python 3.12 has exactly 28 statement kinds and 27
expression kinds; the walker handles 25 statements (not `ClassDef`, `TryStar`, `TypeAlias`, which become
`unknown::code`) and all 27 expressions, dispatching by the node's kind (`s_<Kind>`, `e_<Kind>`); statements only
make paths, expressions compute values, and only calls reach the outside world.

Found while checking that claim (probe in the session scratchpad, `implicit/`): Python's hidden calls on an object
of the tool's own class are not followed. `C + 1` (`__add__`), a property, `with C:` (`__enter__`/`__exit__`) and
`for x in C` (`__iter__`), each touching a file or a variable, give no record at all; `C.__add__(2)` written as a
call gives the right record. This is a gap against decision 16. Not fixed yet: the user is reviewing the design
first. Proposed fix in analyzer.md §0.5.

## 2026-12-09: decision 39, out-of-order permissions, in-order execution, no read-ahead (decided, not implemented)

The user asked whether the engine should read ahead at all. Discussion: their in-order idea; a refinement that
reads ahead only past writes; the observation that whether an earlier write changes a later read cannot be known
(a send can reach a process that writes the file or database we would read early); a rule treating sends,
programs and special files as changing every read, which the lead began to implement and the user stopped ("these
are not good heuristic"), and an environment-variable exception, which the user rejected. The interrupted
change to `records.py`, `tests/test_records.py` and `tests/test_review_fixes.py` was reverted from the backup taken
before it; their tests pass. Decision 39 (DESIGN.md §4.0): questions out of order, execution strictly in order, the
engine never reads ahead. Not implemented yet (the user: "do not begin implementation").
- Motivation (lead, 2026-12-09): `examples/motivation.py` (`close_ticket`: read, archive, delete, queue an email,
  audit) and `docs/motivation.md`. In order, a no to the customer email leaves a half-closed ticket (2 writes done);
  out of order, the same no comes before any write (real engine run: refused before running, only the read done).
  Checked real tools' source: several effects in one call exist (AutoGPT write-then-log, CrewAI mkdir-then-write,
  the MCP GitHub server's four-request push) but most toolkit tools wrap one call; frequency not measured.

## 2026-12-09: design of domain classes made with a language model (not built)

The user: a deterministic parser of HTTP requests and SQL statements cannot give proper classes; a language model
should build domain models from docstrings, type annotations and the messages sent. The lead wrote the design into
`docs/domain-llm.md` at the user's request ("do not implement"); nothing else changed but links (docs/README.md,
domain.md §6).
- The split: the analysis says what is sent and when each part is known (templates with holes, made with marker
  arguments at install time); the model, once per tool version, names actions and entity types and picks object
  and content holes; fixed rules decide the grouping (every finite hole is part of the operation) and read or
  write (from the protocol); call time uses the stored table and no model.
- It would revise decision 36's "a language model may only name a class": the model would also choose the object
  and content holes. Those choices are checked, and the "content" ones shown in a one-time review.
- Fit with decision 39: a domain question needs only its object, switch and bound holes, so with content unbound
  the forced move of the GitHub push can be asked before running, instead of after two remote writes. Needs two
  changes (one `Expr` per hole; a carrier's basic record not needing its bytes). The reach-time match of the real
  request would also close L2.
- Checked by running today's analysis on a Python version of the push (scratch only): four records, each
  `net::connect 'api.github.com:443'`, no context; `http.client`'s `conn.request(...)` adds no record.
- Open for the user: open holes bound or content by default; whether mapping onto policy-named actions takes one
  install-time yes; whether and when to build it.

## 2026-12-09: the design in six points (docs/design-points.md)

The user asked for the major points of the design, built on the help-desk example: threat model; the example in
order and out of order; the two planes and their orders; how access and condition records are made, their fields,
and when one can be asked; which questions come first; limits. Written by the lead as `docs/design-points.md`,
linked from docs/README.md. No code changed.
- New real output: a variant of `close_ticket` (scratch only) with an early `return` if the ticket is already
  closed and an `if notify and not opt_out` around the email. Its records show a condition waiting on the read,
  an exit that makes the delete and the audit line wait on the read too (needs counts conditions of earlier
  exits), and, with `notify=False`, no email record at all. Through the real engine and Cedar: a no to the email
  refuses before running (only the read performed, by the engine); an already-closed ticket gives one question
  instead of five; `notify=False` never asks about the email.
- The page states the threat model from DESIGN.md §10 (tools trusted, agent and run-time data not) and five
  promises; it marks that G2 (the analysis finds every access) does not fully hold today, and that decision 39 is
  not built (today's engine still reads ahead).

## 2026-12-10: slides for the design in six points

The user asked for LaTeX slides of `docs/design-points.md` with figures and little text, to compile on Overleaf.
Written by the lead: `docs/slides/design-points-slides.tex` (Beamer, 16:9, 21 frames; TikZ, pgfplots,
fontawesome5, listings, adjustbox; every figure is drawn in TikZ). Not compiled here: this machine's TeX has no
TikZ, and the user asked to compile it on Overleaf. A static check passed (braces and environments balanced, the
code frame is fragile). Every figure sits in an `adjustbox` with a maximum width and height, so an oversize figure
is scaled down rather than running off the slide.

## 2026-12-10: slides, second version (more professional)

The user compiled the first version on Overleaf (`CSE544.pdf` in the repository root) and found it too
unprofessional. Rendered and inspected (scratch images): bare default theme, clip-art icon tiles in many colours,
hyphenated words in narrow boxes, overlapping cards on the out-of-order slide, a chart legend over the axis,
figures shrunk to different sizes, doubled spaces after colons, and three icons that render blank on Overleaf
(`\faFileAlt`, `\faShieldAlt`, `\faTicketAlt`).
Rewritten by the lead: metropolis theme with Fira Sans/Fira Mono (pdfLaTeX), section pages, assertion titles,
a palette with one meaning per colour (blue asking/ready, amber waiting, red refusal/untrusted, green outcome),
thin borders, no hyphenation (`\hyphenpenalty=10000`), `\frenchspacing`, tables (booktabs) instead of icon tiles,
equal-height panels, and only three icons (arrow, check, cross). Sizes checked by arithmetic against the first
version's rendering; not compiled here (no TikZ on this machine). Static check passed.

## 2026-12-10: slides, third version (the user's review of the second)

The user compiled the second version (`CSE544.pdf`, rendered and inspected in scratch) and asked for: a modern theme;
the threat model first, on one slide; the code pinned on the left of the slides (A1-A5 alone were confusing), with
dependencies highlighted in it; in-order and out-of-order on separate slides with that code; the moat stated as
"critical questions earlier, so the tool can be stopped", not "nothing changed"; a system architecture (input,
catalog, decision plane containing the analysis, Cedar policy and user, what a yes stores, with real examples);
the analysis as a high-level diagram with the same program and its records; one clear slide for the ordering
rule; no `variant.py`.
- Rewritten by the lead (`docs/slides/design-points-slides.tex`, 15 frames): custom theme on the default base
  (dark title slide with the idea drawn, section label above each title, cards with soft shadows), Fira fonts.
- One program, `close_ticket(tid)`, 16 lines, run for real (scratch, `deck/`): `specialize.analyse` gives accesses
  at lines 5, 8, 10, 12, 14, a condition at 11 and an exit at 16; the engine with real Cedar in a temporary root
  gives, for a no to the email, Q1-Q5 and refused before running with only the read performed; for a customer who
  opted out, four questions and the email never asked; for all yes, five questions and five permits stored. The
  Cedar permit and the manifest on the slides are that run's output (session `s-slides`).
- Checked: braces and environments balance; the program typeset on the slides equals the analysed file line for
  line; layout by arithmetic (Fira Sans about 1.53 mm per character at 9 pt, measured on the user's PDF).
- The user's threat model for the slides: the agent is trusted to make the right tool calls; the tool code may
  reach further than the task needs, so it is the untrusted part. DESIGN.md section 10 and docs/design-points.md
  section 1 still say the opposite (tools trusted, agent and run-time data not); not changed, asked the user.


## 2026-12-10: slides, arrow fixes

The user compiled the third version and pointed at the arrows. Rendered at 200 dpi and inspected: on the threat
model, architecture and analysis slides several arrows were 4-6 mm long with labels wider than the gap, so the
labels sat on box borders ("tool call", "performs", "check", "ask"); "runs", "yes" and "performs" were stubs; the
two "lookup" links were a stray tick and a stray diagonal. Fixed by re-laying out those slides so each arrow is at
least 6-7 mm and each label fits its gap (widths from the measured 1.53 mm per character): the threat model keeps
its layout with wider gaps, one-line User and Cedar boxes with side labels, and a one-line tool-code box; the
architecture slide moves the catalog and resources to the left column, with a routed "lookup" arrow; the analysis
slide puts the catalog beside the call table with a horizontal "lookup" arrow; the ordering slide spaces its steps
further apart. The two-planes slide was fine and is unchanged. Static checks pass; not compiled here.

## 2026-12-10: slides, analysis before the architecture; staging compared

The user asked to put the analysis explanation before the system architecture. Moved "Inside the analysis",
"The records of close_ticket" and "The ordering rule" to just before "System architecture" (all under the
Design label). Checked: the same lines in a new order, braces and environments balanced; not compiled here.
The user also asked how the idea differs from staging or delaying writes. Answered in chat from the project's
own record: the staged dry run of docs/kernel-boundary.md section 6 (some effects cannot be staged; the dry run
and the real run can differ, seen in one run of three), decision 4's staging dropped by decision 12, and held
calls with promises kept only inside windows for compiled programs (decision 36).

## 2026-12-10: slides, "Inside the analysis" rewritten

The user found the slide unclear and asked to say that the walk decides whether each value is known or unknown,
and to show the catalog as kinds of resource instead of Python functions. Rewritten as "Inside the analysis: each
value is known or unknown": five real lines of close_ticket (lines 2, 5, 6, 11, 16), what the walk decides for
each (known from tid; a file access in the catalog; unknown, waits for L5; unknown test, walk both; the call can
end here) and what it emits (no record, access L5, no record, condition L11, exit L16). The catalog is a row of
kinds (files, network, subprocesses, environment variables, databases); other calls and "never runs the tool"
are two lines of notes. Static checks pass; not compiled here.

## 2026-12-10: slides, Limits rebuilt

The user asked to drop the Precision and Status cards and to state, instead, that asking falls back to program
order after the first round because the whole chain before a needed result must run. New Limits slide: a wide
card "After the first round, asking follows program order" with a four-access example (A1 write log, A2 delete
file, A3 read config, A4 send to X; A4 needs X from A3, so A1 to A3 run first) and three lines of explanation;
below it, "No undo" and "Soundness". The first Ordering bullet (a question that needs a write's result waits for
it) is folded into the new card. Also fixed: the brace needs the TikZ library decorations.pathreplacing, which
the preamble no longer loaded; added. Static checks pass; not compiled here. With the Status card gone, the deck
no longer says that decision 39 is not built (today's engine reads the ticket ahead of the tool); told the user.

## 2026-12-10: slides, a better example for the in-order fallback

The user found the four-box example (write log, delete file, read config, send) a poor illustration of asking
falling back to program order, and asked for a smaller program that still asks some questions early but then
looks in order. New slide "Limit: a chain of reads falls back to program order" with a five-line tool
(scratch only, deck/chain/escalate.py):
    def escalate(tid):
        os.remove(f"/lock/{tid}")                 # A1, needs nothing
        owner = open(f"/ticket/{tid}").read()     # A2, needs nothing
        boss = open(f"/user/{owner}").read()      # A3, needs A2
        open(f"/mail/{boss}", "w").write(tid)     # A4, needs A3 (hops 2)
Real `specialize.analyse` output confirms the needs and hops. A table shows, per question, what has already run
when it is asked, in order and in ours: A2 earlier, A3 and A4 the same as in order, and the email question
after the delete. No undo and Soundness moved to a new "Other limits" slide. Static checks pass, and the program
on the slide equals the analysed file; not compiled here.
Real engine run (today's engine, real Cedar, no to the email): it reads /ticket/T-7 and /user/ann ahead of the
tool, asks all four questions before running, and refuses before the delete. So the fallback shown is a
property of decision 39 (no reading ahead), not of today's engine; told the user.

## 2026-12-10: decision 39 built (no reading ahead); the first pipeline removed

The user: "for now, our idea does not do read-ahead. we stick to in order execution. also, remove the unused
unfurlexecutor that was old. we only use the new analysis pipeline."

**The first pipeline is gone.** Removed: `executor.py` (`UnfurlHostExecutor`, `secure`, `CallReport`),
`examples/demo.py`, the plan entry point `specialize()` with `resolved=`, the walker's old mode (the `loop` flag of
`_Specializer` and about 50 branches on it; the walker now always runs the loop's mode), the `loop=` switch of the
catalogue lookups (`function_sink`, `method_sink`, `method_sink_for_type`, `is_pure_callable`, `is_pure_method`
always read the loop's tables), and `runtime_classes.build` and `CallManifest` (`class_declaration`,
`owner_ceiling`, `exact_normalizer` and the constants stay). The walker still builds its node list (`plan.Plan`)
as working state; `analyse()` drops it. Tests: `test_executor.py` (26), `test_executor_fixes.py` (5) and
`test_plan_vs_run.py` (88) deleted; its 85 example calls moved to `tests/tool_cases.py`, which `test_twin.py` and
`test_execute.py` use. `tests/walker.py` (`plan_of`) gives the walker's node list to `test_specialize.py` and
`test_catalog.py`; 10 walker tests of the old mode (`match` was a gap) or of `resolved=` were deleted, and three
expectations moved to the one mode (`export_table` lists its statement as `db::write`; `uuid4` is a run value, so
the opaque-call test uses `platform.node`). `test_runtime_classes.py` rewritten for what is left (45 tests to 10).
Five `test_analyse*` tests that only checked the old mode was unchanged were deleted. `kernel_probe.py` (an
experiment) now calls `_Specializer(known={}).run`.

**Decision 39 is built.** Removed: `Loop.settle`'s fetch loop (it now analyses and decides once), the `fetch`
message (three messages now), `Decisions.wanted`, `fetching`, `fetch_order`, `fetches` and the fetch budget
(`Options.max_fetches`), `Execution.can_fetch`, `fetch` and `_too_large`, step 5 of a stop (hand back a result read
ahead), `records.clash`, `wanted_ahead`, `safe_ahead`, `decides_exit`, `decides_condition`, `Analysis.replayable`
and the walker's `_replayable`. Kept: step 7 of a stop (a repeatable read with a `replay` is performed by the engine
at the tool's own place and handed back as a pinned copy) and the script pinning at the shell's stop.

What changed in behaviour, the same in the reference loop (`tests/loop_reference.py`, no fetch either) and on the
real engine:
- E3, a no to the report: the report's name (`REPORT_MODE`) is read after the deletes, so the question comes
  after both deletes, which stay done ("refused at a stop"). P4 now reads: only questions that wait on a write,
  or on a read placed after a write, come after the first write (E3's fifth joins E6's second).
- E1 with the header missing asks 2, not 3; E3 with `b.csv` missing asks 4, not 5 (a question that waits on a read
  the tool never reaches is never asked).
- Questions that wait on a read are now asked at the read's stop, so they are not in the manifest declared before
  the run (E4 cold: 1 line instead of 2; a warm session still declares both, through `_peek`). The forbid on
  `five_records`' `out.txt`, the question budget on E3 and a no to `cp` in E7 now end "refused at a stop", with
  nothing written. E4 with the file missing: the failing read is the tool's own call (`by tool`).
- E2, E5, E6, E7 ask the same questions in the same order; the E7 transcript of the scripts document is unchanged.
- The help-desk example (`close_ticket`, a no to the outbox) and the variant of design-points.md: same questions and
  files, end "refused at a stop" instead of "refused before running". The `escalate` chain of the slides now does
  on the engine what the slide says: the lock is deleted, then the no.

Tests: fixtures E1 and E3 updated with the three runs above; read-ahead tests replaced by tests that nothing is
read ahead (`Waiting` in test_decide, `test_e3_the_report_is_asked_after_the_deletes` in test_loop, two in
test_records, `Pinning` in test_execute rewritten for pinning at the stop). Full suite: 1321 tests, OK, no expected
failures (was 1518 with 15 expected failures; the difference is the removed old-pipeline tests).

Docs updated: DESIGN.md (status, §3 as one pipeline, decisions 16, 18, 28, 37 and 39 marked, §4.5, §6 rewritten as
today's state, §7 and §8 notes), loop.md (§1, §3 messages, rules and pseudocode, §4 rewritten as "Pinning, and why
there is no reading ahead", §12, §13 P1 and P4, §14, §15, §16), planes.md, records.md (§5.4), how-it-works.md (one
pipeline; E3 table), README.md (index), analyzer.md (one entry point; try-it re-run with `analyse`), catalogue.md
(§8.1, §8.5), plan.md (the walker's node list), runtime-classes.md (rewritten for what is left), executor.md
(deleted), examples.md (loop_demo section; table re-checked against the walker, only `export_table` differs),
tests.md (rewritten for the 28 current files), monitor.md (optional failure analysis), vocab-and-values.md
(examples re-run with the walker), scripts-and-failure-analysis.md (the script is read at the shell's stop),
implementation-plan.md (status note and markers), loop-examples.md and its template (note), design-points.md and
motivation.md (engine runs re-run), domain.md and kernel-boundary.md (links). Line references into the changed
files were remapped from the old line numbers with a diff (scratch script); references into removed lines were
fixed by hand. The slides needed no change: their three runs give the same questions and files.

## 2026-12-10: the dry run updated to the engine's rules; loop-examples.md regenerated

The user asked to update the dry-run experiment and regenerate docs/loop-examples.md, whose transcripts still
showed reading ahead.

`experiments/loop_dryrun/algorithm.py`: step 4 ("unlock", reading ahead) and the `pinned` branch removed, with the
`ahead` field; `settle` analyses and decides once. After the tool performs an access that an open record waits on,
the loop decides again while the tool is still at that line (decision 29; printed as a `result` line when it leads
to a question or a prune). A record may name the access whose handle it goes through (`group`): writes through one
handle are one question with the opener, a read through it is asked alone (decision 38). Answerers take the list
of accesses of a question. `examples.py`: E1 and E2 ask the read-only open at the `open` (decision 32; the read
through the handle has no record); E6's `UPDATE` and E7's script records name their handle; E7's script is read by
the engine at the shell's stop; E2 gains a same-session run; E3's runs are: all yes, warm, a no to the report, a no
to the second delete, and the same no without the ordering. `fragments.py` shows `after @n` in the tables.

The regenerated runs ask what the engine's fixtures ask, run for run (compared by a scratch script): E1 3 then 0;
E2 2, 0, 2; E3 5 then 0, and a no to the report leaves both deletes done; E4 2, 0, 2; E5 1 then 2; E6 2 (the
connect and the `UPDATE` as one) then 1; E7 4 questions for 7 accesses, then 0. E2b (the stepped binary) is
unchanged. slangGraph accepts every stored manifest and keeps every line in session `s-0001`; `summarize` no longer
shows the kept-line problem of the first run (both sessions now store the same lines), so §9 tells it as history.
The template's prose was rewritten to match; loop.md §12 and §16, docs/README.md and the experiment's README
updated. The first version of the experiment and the previous document are in the session scratchpad
(`dryrun-backup/`).

## 2026-12-17: decision 40 recorded; Phase D planned; step D1 built (the lead and agent D1a), reviewed

The user, after the TOCTOU review of 2026-12-11 to 2026-12-17 (the engine decided about one file and the tool or a
program then used another, because every use walks a path again): "write the full rules into DESIGN.md as a decision,
and then start implementing them", and, while it was being written, "ensure that we still have the out of order
permissions work because that is flagship".

- **Decision 40** is in DESIGN.md §4.0 (hold, decide, act), and the plan is §9 Phase D (D1-D4), with a security review
  written by hand: Corridor's `analyzePlan` is not available in this session.
- **The out-of-order gate.** Before any change: the suite (1321 tests, OK, 106 s); `examples/loop_demo.py --yes` (E1
  3/0, E2 2/0, E3 5/0, E4 2/0, E5 5/0, E6 2/1, E7 3/0); and a trace of every question of E1-E7 with the moment it is
  asked. The trace is now a test, `tests/test_out_of_order.py` (7 tests): for each question, "before the run" or
  "after N performed (last: ...)". It passed on the code as it was, and every step of Phase D must leave it unchanged.
  Backup before any change: session scratchpad `backups/unfurl-before-decision40.tgz` (workspace/unfurl is untracked).
- **D1, the lead:**
  - `hold.py`: `reach(path, follow)` walks once and holds the end with `O_PATH` (the file; or the folder and the last
    name for an entry action, or when nothing is there); `There` (a file's number and count of names, or `NOTHING`;
    `UNSURE` never matches); `Records` (per session: what was at each path at a yes, the handles that keep the numbers,
    the engine's own changes); `at_use` (decision 40's table); acting through a hold: `open_through` (a create adds
    `O_EXCL`), `remove_through` and `rename_through` (an identity check just before; `RENAME_NOREPLACE` onto a path
    recorded as nothing), `mkdir_through`, `listdir_through`, `stat_through`;
  - `tests/test_hold.py` (38 tests): `O_PATH` needs no read permission and does not release a pipe's writer; the
    review's scenarios S1-S14 (S12, a file moved onto the path, asks again; S4, the engine's own save, does not);
    acting through a hold after the path was re-pointed. The first run found a bug in `look()`: it followed links for
    entry actions and not for content actions; fixed;
  - `records.Access.follow` (a fact of the function, not compared) and `records.Question.note`;
  - `session.SessionStore.records` (let go by `end()`) and `one_at_a_time` (the lock for T3, used in D2).
- **D1a (Sonnet):** an entry action is named by the folder resolved plus the last name as written (T2):
  `vocab.normalize_object(..., follow=)`; `catalog.Access.follow` and `follow=False` on `os.remove`, `unlink`, `rmdir`,
  `mkdir`, `makedirs`, `rename`, `replace`, `renames`, `removedirs`, `symlink`, `link` (destination), `shutil.move`,
  `shutil.rmtree`, `os.lstat`, `os.path.lexists`, `os.path.islink`, and the `pathlib` equivalents (and when
  `follow_symlinks=False` is given); `specialize` and `scripts` (`rm`, `mv`, `mkdir`) name and record with it;
  `execute._real` names with it; the monitor and `failure_analysis` too. `tests/test_follow.py` (17 tests), among them
  `os.remove(link)` through the engine: the question names the link, the link goes and the target stays.
- **Review by the lead:** read the whole diff of D1a against the backup; it is what the brief asked. One choice to
  know: `shutil.move` reads its source as the link itself (a link is moved as a link).
- **Result:** 1383 tests, OK (1321 + 38 + 17 + 7). The gate test passes unchanged.

## 2026-12-17: Phase D step D2 built (the lead, agents D2a and D2b), reviewed

Python tools now follow decision 40 end to end: each path of a call is walked once at the stop and held, decided on
what is held, and the tool's own call goes through the hold.

- **The lead:**
  - `execute.py`: the stop holds each file or database path (`_hold`) and names it from the hold. `reached(access,
    held)` decides, then the decision plane checks the hold against the session's record. The engine's own reads
    and a script's bytes are read through the hold (`_read`, `_script`). The tool's call goes through
    `Sink.through` (`_through`): if an entry changed between the decision and the call (`hold.Changed`, or
    `hold.Appeared` for a create that finds something there), the paths are walked and decided again, at most three
    times, then the call is refused. A call with no adapter is checked once more, made by name, listed in
    `Execution.by_name`, and its writes are looked at afterwards (`_looked_after`) so the records follow them.
  - `decide.py`: a yes records what is at the path (`_remember`; the stop's own hold when there is one).
    `confirm(access, held)` is the check at the use. `_changed` runs the same check in the batch, so a path
    allowed earlier in the session whose file changed is asked again before any write: out of order, not at its
    stop.
  - `loop.py`: `reached` carries the hold; the new message `made` records the engine's own creates and renames.
  - `hold.py`: `Appeared`; a delete of nothing still reaches the kernel (its own error, and the audit event the
    monitor expects); a create through a held folder opens `/proc/self/fd/<folder>/<name>`, so the audit hook names
    it (`dir_fd=` has no audit field).
  - `monitor.py`: an `O_PATH` open is not an access.
  - `tests/test_toctou.py` (7): the review's runs through the whole engine, all passing:
    - a write while the folder link is re-pointed during its question reaches the file asked about;
    - a delete under two swaps deletes only what the person approved;
    - a read swapped for a link to a secret returns the ordinary note;
    - a hard link planted where a new file goes is asked again, the victim untouched;
    - the tool's own save (temporary file, then rename) is not asked again;
    - a policy-permitted path holding a hard link is asked, with "2 names".
- **Interim, until D3:** accesses a program or script performs (records `After` an exec, and anything decided while
  a stepped program runs) are left out of the records. The stepper does not yet act through holds or record its own
  creates, so without this, every file a program made would be asked again in the next call.
- **D2a (Sonnet):** `catalog.NotThrough`, `Sink.through`, `reader_through`. Adapters for `open`, `io.open`,
  `os.open`, `Path.open`, `read_*`, `write_*`, `os.remove`, `unlink`, `rmdir`, `mkdir`, `rename`, `replace`,
  `Path.unlink`, `rmdir`, `mkdir`, `rename`, `replace`, `touch`, `os.listdir`, `stat`, `lstat`, `Path.stat`,
  `lstat`, `os.chmod`, `Path.chmod`. `tests/test_through.py` (85).
- **D2b (Sonnet):** one call at a time per session (`LoopHostExecutor.invoke` and `engine.call_tool` hold
  `store.one_at_a_time`); the answerer prints and reads under a lock and shows a question's note.
  `tests/test_one_call.py` (8), `tests/test_answer.py` (+4).
- **Review by the lead:** read the diffs of both agents. One thing to know from D2b: its own test found that
  something else already serializes two `call_tool` threads, so the `engine.py` lock is not tested on its own.
  Everything is as briefed.
- **One visible change, decided by decision 40:** E3's second call asks 2 questions instead of 0. Between the calls
  the example makes `a.csv` and `b.csv` again (new files at the same paths), so the deletes are asked again, with the
  note "changed since it was allowed". They are still asked out of order: together, after the job file is read,
  before either delete. `tests/test_out_of_order.py`, `tests/test_loop_examples.py` (E3) and the property P5 (which
  builds a fresh world between its calls) were updated to say so. Every other question of E1-E7 is unchanged, in
  number and moment, and so is every demo count but that one.
- **Result:** 1487 tests, OK (98 s).
- **Next:** D3 (programs: the supervisor holds, decides and performs through the hold, and records its own changes;
  the interim exclusion goes; programs found with the call's `PATH` and folder and started from the held file), then
  D4 (documents).

## 2026-12-17: the user's matrix for actions through a folder; two gaps closed

The user asked for a decision matrix for entry actions: first the folder (its number × its resolved path), then the
line (its number × its path), and for the exploits behind "same number, new path". It is now in decision 40 (DESIGN.md
§4.0). Probes in the session scratchpad (`probes9/run_matrix.py`), all through the real engine:

- **A**: the same folder at a new path. `/srv/data` is moved to `~/.ssh`, and `/srv/data` becomes a link to it, before
  the stop. The built engine already asked about the new path, and refused under a forbid on `~/.ssh/*`.
- **C**: for a content action, the same file at a new path. `notes.txt` is moved to `~/.ssh/authorized_keys`. Already
  asked or refused.
- **B**: another folder at the same path. **A gap.** The replacement folder was setgid to group `e5-cse-insr` with a
  default ACL for that group. The engine did not ask, and the new report was created readable by that group. Fixed:
  `There.folder` records the folder's number for an action through a folder, and `There.same` compares it.
- **The same checks during a question asked at the stop: a second gap.** The hold kept the create from being
  redirected, but the held folder or file itself could be moved while its question was open, and the engine acted on
  it at its new path. Fixed: `hold.moved` (one `readlink` of the handle) is checked before each act in
  `Execution._through`; something moved is walked and decided again.
- Tests: `test_hold.py` +4 (another folder at the same path, for a create and for a delete; the same folder and line
  go on; an engine-made record names no folder); `test_toctou.py` +3 (B through the engine; a file and a folder moved
  to `~/.ssh` while their question is open).
- Result: 1494 tests, OK; `test_out_of_order.py` unchanged.

## 2026-12-17: the matrix enforced for every action and every act

The user: "can we now ensure this is implemented?" An audit of the matrix against the code found three gaps, all now
closed.

- **Audit before the change:** entry actions and creates had both levels. A content action on a file that exists
  (read, write in place) did not record level 1:
  - the folder's number was never compared;
  - the folder's path was compared only through the file's path, which stays the same when the last name is a link
    to an absolute path.
  - Third gap: the check for "moved while its question was open" ran before the tool's call only, not before the
    engine's own reads or a script's read.
- **Fixes:**
  - `There.folder_path` is added, and `There.same` compares level 1 (folder number and path) and the file's number.
  - A content action holds the last name's folder and walks to the file from it (`hold._content`), so both levels
    come from one walk.
  - `hold.moved` checks the file's path and its folder's.
  - `Records.record` keeps the folder's handle too.
  - `Execution._steady` runs before every act (`_stop_held` step 7, `_script_at`, `_through`).
- **Tests:**
  - `tests/test_hold.py` class `Matrix`: one test per cell, for a delete, a read and a create (level 1:
    same/same, same number with a new path for an entry action and for a content action whose file did not move, a
    new number at the same path for each, both new; level 2: the four cells), plus `moved` seeing the folder of a
    held file.
  - `tests/test_toctou.py`: level 1 for a read through the engine (the folder replaced by one holding a second name
    of the same note: asked again).
  - Changed: the note swapped for a link to a secret while its question is open is now asked again by the secret's
    own name (a no refuses). Before, the engine read the held original, which had been deleted in the meantime.
- **Result:** 1508 tests, OK; `tests/test_out_of_order.py` unchanged.

## 2026-12-17: the content-action matrix and the link rule written down and tested

The user: "document this in DESIGN.md and ensure this is implemented", after the 2×2 for content actions on files and
the question "the symlink will be a different file number though?".

- **DESIGN.md**, decision 40, new point "What is compared for a content action on a file":
  - the 2×2 (① go on; ② same file at a new path; ③ another file at the same path, except the engine's own change;
    ④ another file at another path);
  - which number and path count when the last name is a link: a content action follows it, an entry action holds
    the link itself; the probe's numbers are in the table;
  - one `O_PATH` handle gives both facts (`fstat`, and `readlink` of `/proc/self/fd/N`);
  - where a link's own number matters (an entry action on the link);
  - the rule against Cedar: stricter, never looser.
  - Not decided, and listed there: a read of a file that is gone at the use (asked today, although it can only fail).
- **Implemented already** (checked against the code): `hold._content` opens with `O_PATH`, following, from the held
  folder; `hold._entry` opens with `O_PATH | O_NOFOLLOW`; `_there` and `_name` take the same handle; the record and
  the check are as before.
- **New tests**, so that each point has one:
  - `test_hold.Holding.test_one_handle_gives_the_number_and_the_path`;
  - `test_hold.Holding.test_a_content_action_compares_the_file_a_link_leads_to_and_an_entry_action_the_link`;
  - `test_hold.Matrix.test_c2_a_file_moved_and_followed_by_a_link_is_the_same_file_at_a_new_path`;
  - `test_hold.Matrix.test_an_entry_action_on_a_link_replaced_by_another_link_to_the_same_file`;
  - `test_toctou.CedarAllowsButTheFileChanged`: four calls; Cedar allows calls 2-4; call 2 asked and refused, call 3
    asked and allowed with no new permit, call 4 nothing asked.
- **Result:** 1513 tests, OK (113 s); `tests/test_out_of_order.py` unchanged.

## 2026-12-18: the question budget removed

The user asked whether the logic limits the number of questions, then: "can we please remove the budget?"

- **Removed:**
  - `decide.Options`, which held `max_questions`: 100 per call, and a call that needed a 101st question was
    refused with the reason `budget`;
  - the check for it in `Decisions._ask`;
  - the `options` parameter of `Decisions`, `engine.Call`, `engine.call_tool`, `LoopHostExecutor`, `Execution`
    (never used there) and `tests/loop_property_tools.run_engine`.
- **Behaviour:** a call asks as many questions as its accesses need. It ends when the tool returns or when the call is
  refused: a no, a forbid, or an object that cannot be named. The person ends a long run of questions with a no; with
  `AlwaysYes` nothing ends it. The analysis keeps its own step limit (`specialize.py`, "analysis budget used up"). That
  limit is on how far the analysis follows code, not on questions.
- **Tests:**
  - removed: the budget tests in `test_decide.py` (one), `test_loop.py` (`Budgets`, one) and `test_loop_failures.py`
    (`BudgetOfQuestions`, two);
  - kept as a new test: the first E3 test in `test_loop_failures.py` checked more than the budget (refused at a stop,
    nothing performed, the folder unchanged, the permits of the earlier yeses kept). It is now `NoToTheFirstDelete`,
    with the same checks and a no to the third question (the first delete);
  - `test_execute.py`'s refusal test now uses a "no" reason instead of "a budget ran out".
- **Documents:**
  - DESIGN.md decision 13: a call ends in two ways, and there is no limit on questions;
  - docs/planes.md: the glossary, `_ask`, §2.6, §2.7, the `end` table and the test counts;
  - docs/loop.md §6 (the budget row), docs/programs.md (`_ask`), docs/tests.md (the counts);
  - docs/implementation-plan.md: a dated note at the top, and every mention of the budget marked.
- **Result:** 1510 tests, OK (111 s). That is 1513, minus the four budget tests, plus the new one.
  `tests/test_out_of_order.py` is unchanged and passes. `examples/loop_demo.py --yes` prints the same questions and
  results for E1-E7 as before the change.

## 2026-12-18: decision 41, what happened is written as it happens and kept when something goes wrong

The user, after reading a kept session folder: "can we also write this 'what actually happened' as a file to disk?"
and "can we ensure all logs are written to disk in case of exceptions or errors so we can actually understand even
partially what was done?".

What was found first:
- Each logged event already reached `log.jsonl` at once (appended, not buffered).
- But only the decision plane logged: verdicts, questions, answers, "changed at the use" and refusals. Nothing
  recorded a call's start or end, what was performed, a tool's exception, or an engine error (that one was only in
  the outcome, in memory).
- The exit handler (`atexit` → `end()`) removed the files when the program died with an exception. This was
  reproduced: a temporary folder and a given folder were both gone after an uncaught `RuntimeError`.

Built (DESIGN.md decision 41):
- **`performed.jsonl`.** `execute.Performed` is the execution plane's list of accesses performed; a program's stepper
  appends to the same list. `engine.Call` sets its `sink`, so each entry becomes a line the moment it is appended:
  call, n, tool, user, by, action, object, where, ok, and error when it failed. Values are never written.
- **`call` and `end` events.**
  - `engine.Call.begin` numbers the call (`SessionStore.next_call`) and logs `call` with its arguments.
  - `Call.finish` logs `end` once, on every path: the refusals before running, `run`'s three ends, an interrupt
    or exit passing through (logged, then passed on), and the slangGraph paths in `LoopHostExecutor._invoke`.
  - An unknown tool gets both events too.
- **Kept when something went wrong.**
  - `Call.finish` calls `SessionStore.note_trouble` when the tool raised, when the engine failed, when the call was
    cut off, or when slangGraph refused a call the loop had allowed.
  - `end()` also notes an uncaught exception, which it reads from `sys.last_exc`, set only for one.
  - With trouble and `keep_on_error` on (default `session.KEEP_ON_ERROR`), `end()` logs `kept`, prints the path on
    standard error, lets go of memory, and leaves the files.
  - `tests/__init__.py` turns the default off for the suite.
- **Artifact folders** are numbered by the call (`0002-cleanup` is call 2); before, they followed their own counter.
- **Tests:** `tests/test_record.py`, 11 tests:
  - `performed.jsonl` against `outcome.performed`, a failed delete, and E7's `program /bin/sh`;
  - the `call`/`end` events for two calls, a no, and an engine error;
  - kept versus removed for each `keep_on_error` and trouble combination;
  - a subprocess that dies;
  - call numbers through slangGraph.
- **Documents:** DESIGN.md decision 41, README (files and `jq` commands), docs/judge-answer-session.md §4, docs/planes.md
  §2.6, docs/tests.md.
- **Checked by hand:**
  - E3 with `b.csv` missing: the folder was kept, the failed delete was in `performed.jsonl`, and both `end` events
    were in the log;
  - `loop_demo.py --yes --only e3 --keep DIR`: `performed.jsonl` has five lines per call.
- **Found by the full suite:** 11 failures in `test_failure_analysis`, because the monitor saw the new writes as the
  tool's accesses.
  - First, `Call` used its own reference to the store, which `failure_analysis.watching` cannot swap for its
    "outside" wrapper. `Call.store` is now the decision plane's store.
  - Second, a watch given only an outcome still saw the writes. The store now makes all its file writes in an empty
    context (`session._outside_any_watch`, the same escape as `failure_analysis._Outside`), so no monitor, recording
    or enforcing, sees or refuses them. `test_it_also_takes_an_outcome` (`missed == []`) now checks this too.
- **Result:** 1521 tests, OK (121 s). That is 1510 plus the 11 of `tests/test_record.py`. `tests/test_out_of_order.py` is
  unchanged and passes.

## 2026-12-18: decision 42, one new time-stamped folder per session, with everything inside it

The user: "for both sessionstore and --keep, let us just append timestamp so we never overwrite. also ensure the
artifacts/ folder is also inside this parent folder. like all logging files and folders should be inside this folder".

- **Reproduced first:** two `--keep` runs into one folder, then a third run on it that ended cleanly.
  - The second run appended to the first run's log and `performed.jsonl` (the call numbers read 1 2 1 2).
  - It replaced `permits.cedar`.
  - It silently failed to save its own artifacts: `copytree` into an existing `0001-cleanup` fails, and the
    `OSError` is swallowed.
  - The third run's `end()` deleted both runs' logs.
- **Built:**
  - `session._new_folder` makes `<root>-<YYYYmmdd>-<HHMMSS>`, with `-2`, ... when the name is taken, by one exclusive
    `mkdir`.
  - The default temporary folder is `unfurl-session-<YYYYmmdd>-<HHMMSS>-<random>`.
  - `end()` removes the session's folder whole, since it is always the session's own. `_FILES` and `_temporary` are
    gone.
  - `loop_demo.py --keep DIR` keeps `DIR/<example>-<time>`.
- **Closed on the way:** a relative `root` was used as given, so a tool that changed the working folder would have
  moved where the log was written. It is made absolute now.
- **`artifacts/` was already inside the session folder.** Outside it there is only slangGraph's working folder for a
  Cedar check, which libs/ makes in the system temporary folder and which is removed after each check.
- **Tests:** in `test_session.py`, two tests that assumed a given folder is reused were replaced, and two were added
  (the temporary folder's name, a relative name made absolute). It now has 38 tests.
- **Documents:** DESIGN.md decision 42, README, docs/judge-answer-session.md §4.1 and §4.4, docs/tests.md, and the
  demo's docstring and `--keep` help.
- **Result:** 1523 tests, OK (127 s).
- **Checked by hand:** `--keep DIR` twice gave `e3-20261218-085303` and `e3-20261218-085305`. Each holds all six
  entries, the first was byte for byte unchanged by the second, and nothing was left in /tmp.

## 2026-12-18: three slangGraph examples in the style of the original ones

The user: "can you write a few proper examples on how to use our executor in a slanggraph program, much like the
original examples gave like a crafted AIMessage and so on. just 2-3 examples would work".

- **The examples** are in the shape of `workspace/0*_quickstart.py`: a `@tool`, `ToolNode`,
  `builder.compile(security=security)`, a `Principal`, `with_principal`, and a hand-written `AIMessage`. The
  `security` comes from `secure_loop`.
  - `examples/graph_01_quickstart.py`: one read, asked on the terminal (`--yes` answers yes); the same call again
    asks nothing. Then, from code: the manifest given to slangGraph, its bindings, the session folder, and
    `performed.jsonl`.
  - `examples/graph_02_refusals.py`: two deletes in one message, one refused before it starts, which the model sees
    as an error `ToolMessage`. Then a no while a tool runs (a delete named in a list), which slangGraph raises out of
    the graph as `HostExecutionError`; neither listed file is deleted. Last, the log's `end` events.
  - `examples/graph_03_policy.py`: a Cedar `policy` (alice may read under docs/) and a `mac_forbids` (no reads under
    secrets/) given to `secure_loop`. One message with three reads: 0 questions, 1 question, and 0 questions
    (forbidden). Last, the two permits the yes added.
- **Probed first:**
  - `compile(security=...)` works with `secure_loop`'s config, as `ToolNode(..., security=...)` does;
  - a refusal before running reaches the model as an error `ToolMessage`;
  - a refusal at a stop is raised out of `graph.invoke` as `HostExecutionError`;
  - the policy's `like` pattern on `resource.selector` covers subfolders.
- **Tests:** `tests/test_graph_examples.py` runs each example as its own program and checks what it prints (3 tests).
- **Documents:** a README section listing the three examples; docs/tests.md.
- **Each example removes its folder and its session; nothing is left in /tmp.**
- **Result:** 1526 tests, OK (123 s).

## 2026-12-18: what decision 40 checks for a path a policy allows, written down

The user asked whether the matrix also checks the reads example 3's policy allows ("no code change for now"), then:
"for now, we can just capture this in the design.md".

- **Probed** with example 3's policy and forbid, through `call_tool`:
  - a read the policy allows: no question;
  - the same path replaced by another file between calls: the new file read, with no question;
  - a symbolic link from docs/ into secrets/: refused by the forbid, with no question;
  - a second name (hard link) of the secret in docs/: asked, with the note "has 2 names";
  - for contrast, a file answered yes and then replaced: asked again.
- **Written down:** the table and what follows from it are under decision 40 in DESIGN.md, after its limits. The
  option of recording what was at a policy-allowed path at its first use is listed under "Not decided here".
- **Also done:** the examples were committed as f076efdb4. The 3573 old `slanggraph-cedar-artifacts-*` folders in
  /tmp, dated 2026-11-27 to 2026-12-10 and left by slangGraph's authorizer in earlier runs, were deleted at the user's
  request.
