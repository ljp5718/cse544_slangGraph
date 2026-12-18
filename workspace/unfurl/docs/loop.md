# The loop: the analysis finds every access, Cedar decides, the tool stops only where a question must wait

Status: design, fourth version, 2026-12-08. Built for Python tools the same day (Phase A of
[DESIGN.md](../DESIGN.md) §9, following [implementation-plan.md](implementation-plan.md)): the modules
are described in [records.md](records.md), [planes.md](planes.md),
[judge-answer-session.md](judge-answer-session.md) and [analyzer.md](analyzer.md) §11. Programs, scripts
and windows (§10) and domain classes (§11) were built the same evening (Phases B and C; see
[DEVLOG.md](../DEVLOG.md)). The algorithm has been dry-run on
the user's own examples, with Cedar real and one program stepped for real:
[loop-examples.md](loop-examples.md) (code:
[experiments/loop_dryrun/](../experiments/loop_dryrun/)).

Decision 39 (the user, 2026-12-09; built 2026-12-10): the decision plane works out of order, the
execution plane strictly in order, and **nothing is read ahead**. §3 and §4 say what that changed;
the earlier text of §4 is kept there as history.

Versions:
- **First** (2026-12-07): an access was a record of eleven fields. The user
  found it "doing too much and very easy to get wrong".
- **Second** (2026-12-07): two tuples, and a gate in front of every call in the
  tool's code as the enforcer.
- **Third** (2026-12-08): the user's decisions 15-26 (DESIGN.md §4.0). There
  is no enforcer in the loop; the analysis must find every access.
- **Fourth** (this one, 2026-12-08): decisions 27-37. The tuples and the rules
  are stated formally (§2, §3); the loop is two planes, one that decides and
  one that performs (§3); every open is asked about at the open; one session;
  programs are stepped in windows (§10). §16 lists what changed.
- **Fourth, with decision 39** (2026-12-10): no reading ahead; three messages
  between the planes; rule R6 dropped (§3, §4).

## 1. The parts, and who writes them

| Part | What it does | Who writes it |
| --- | --- | --- |
| the analysis | reads the tool's code with this call's arguments and outputs one **access record** (§2) for every access the call can make: named, or of the class `unknown`. It must find every access; a miss is a bug in our implementation (decision 16). | us: [specialize.py](../specialize.py), [catalog.py](../catalog.py), [vocab.py](../vocab.py) |
| the judge | decides each access with slangGraph's checks: the tool owner's ceiling, the caller's permits, the mandatory forbids, all evaluated by the `cedar` program | slangGraph ([object_policy.py:622-653](../../../libs/prebuilt/langgraph/prebuilt/security/object_policy.py#L622)); we call it |
| the loop | orders the records, asks Cedar, asks the user, and stops the tool where a question must wait (§3); it never performs anything ahead of the tool | us |
| the answerer | asks the person on standard input; in development and tests, answers yes to everything (decision 20) | us |
| failure analysis (optional) | looks, at run time, for accesses the analysis did not find: the audit-hook monitor ([monitor.py](../monitor.py)) or seccomp. It is not part of the loop. What it finds is a bug to fix in the analysis (decision 16). | us; switched on only to measure the analysis |

The loop has **no enforcer**. Nothing checks, at run time, an access the
analysis did not find. Two decisions make that acceptable: the tool is trusted
(DESIGN.md §10, threat model), and the analysis is required to be complete.

A **stop** is not an enforcer. The loop places it at one record's `where`,
before the tool runs. It is where the two planes of §3 meet, and it does one
of two things there:
- waits for an answer, when the record's question could not be asked before
  the tool got there (§3);
- performs a repeatable read itself, at the tool's own place, and hands the
  tool that very value (pinned, §4).

Three consequences:
- **An answer is a policy.** A yes adds a permit to the caller's policy set,
  and Cedar then allows the access, now and for the rest of the session (§3.2).
  So earlier answers are reused with no extra machinery.
- **There is no circle.** Cedar is asked once per access, by the loop, before
  the tool performs it. (The second version also asked again at a gate while
  the tool ran.)
- **"Step through with Cedar on defined resource classes"** is this loop. The
  classes turn each record into a Cedar request: the catalogue says which class
  operation a call is, and the class's normalizer gives the object its
  canonical name.

## 2. What the analysis outputs

The analysis outputs a **sequence** `S`, in program order: the order in which
the tool reaches things on this call. Each item is one of three tuples
(decisions 17, 23 and 27):

```
access     a = ⟨where, action, resource, context, when⟩
condition  c = ⟨where, test⟩
exit       x = ⟨where, when⟩
```

| Field | Meaning | Example |
| --- | --- | --- |
| where | the place in the code (file, the start and end of the expression) and the loop pass; for a program, the system call. It names the item: `@1` is short for a `where`. | `cleanup.py:7`, item 2 |
| action | `class::operation` | `file::delete` |
| resource | the object, by its canonical, absolute name | `/srv/data/b.csv` |
| context | what else the question shows: the data written, a statement, a program's arguments | `"removed 2 files"` |
| test | the expression an `if`, `while`, `match` or `except` decides on | `@1 == "full"` |
| when | what must hold for the item to happen; see below | `{c1 = true, after @1}` |

**Expressions.** `resource`, `context` and `test` are expressions. An
expression is either a value the analysis has, or a text with its **reads**:
the accesses whose results it is computed from, written `@n`. Example:
`/srv/data/<each line of @1>`; such a record becomes one record per item once
`@1` is known. `reads` may also hold the mark `run`: a value only the running
tool has, such as the clock.

**`when`** is a set of requirements, of two kinds:

| Requirement | Meaning |
| --- | --- |
| `c = v` | condition `c` must evaluate to `v`: `true` or `false` for `if`, `while`, `and`/`or`, `assert` and "the `try` body raised"; the number of the case for `match` |
| `after @n` | access `@n` must have been performed, because this access goes through the handle it opens. In E6 the `UPDATE` is `after` the connect (decision 26). |

- `always` is the empty set.
- An access names every condition it sits under, so a condition needs no
  `when` of its own.
- An exit is a place where the call ends: a `return` of the tool, an uncaught
  `raise`, `sys.exit`. Its `when` holds conditions only. A `return` inside a
  helper, a `break` and a `continue` are turned into conditions.
- Nothing else about order is stored. "Everything before this has run"
  follows from `S` being a sequence.

The principal and the tool are the same for every record of a call (`alice`,
`cleanup`). The loop adds them to every Cedar request, the way slangGraph
builds one
([object_policy.py:1404-1424](../../../libs/prebuilt/langgraph/prebuilt/security/object_policy.py#L1404)).

**Derived, never stored.** `known` is the map from performed accesses to their
results (a value, or a failure).

| Derived | Definition |
| --- | --- |
| needs(a) | the reads of a's resource, of its context, of the conditions in its `when`, and of the conditions of every exit before it that is not ruled out |
| waits(a) | needs(a), and what those accesses need, and so on: the whole chain |
| hops(a) | the number of accesses in waits(a) not performed yet (the user: count accesses, not reads, because a write's result can be waited on too) |
| ready(a) | hops(a) = 0: its resource, its data and whether it happens are all known. It can be asked now. |
| pruned(a) | a condition it requires is false, or an exit before it is taken. It never happens on this call and is never asked. |
| released(a) | every access before `a` in `S` is performed or pruned, and the call is not refused |

**Why the whole chain.** Suppose a job file is named by an environment variable
and lists the files to delete. Each delete names only the job read directly, but
the job read waits on the variable. So two accesses must happen before a delete
can be asked: hops is 2. Counting only direct dependencies would give 1.

**Two kinds of dependency** (decisions 26 and 28):

| | "needs the value of" | "happens after" |
| --- | --- | --- |
| Meaning | the question about `a` cannot be written without the result of `b` | `a` cannot be performed until `b` has been performed |
| Comes from | `reads` | program order, and `after @n` |
| Delays | the question, and so the performing | only the performing |
| Counted by `waits` and `hops` | yes | no |

One dependency of the second kind is left out of `waits` on purpose: any
access may fail, and a failure ends the call. Counting it would make every
question wait for the access before it. Decision 24 settles it: ask early, and
let a failure show when the tool performs the access.

**Two placement rules:**
1. **Every open sits at the `open`**, read-only ones too (decision 32; the
   third version put a read-only open at its first use). The tool runs its own
   `open` at its own line, and if the file is missing it fails there. For a
   stepped program a read-only open still waits for its first read (§10).
2. **Writes through one handle form one question; reads are asked on their own**
   (decision 38, the user: "it actually depends on the exact operation we are
   doing on that resource. if we are doing writes, then yes one should be
   sufficient").
   - The question holds the access that opened the handle and every ready write
     through it: creating a socket, connecting it and sending through it (§9);
     connecting to a database and an `UPDATE` (E6); a domain operation and the
     bytes that carry it (§11).
   - A read through a handle (a `SELECT`, the reply read back from a socket) is a
     question of its own: what it discloses is a separate decision.
   - Writes through a file handle were never separate: they are the context of
     the open's record.

## 3. The loop: two planes

Checking permissions and running code are two different jobs, and they happen
in two different orders (decision 37). The loop keeps them apart.

| | Decision plane | Execution plane |
| --- | --- | --- |
| Job | decide each record: Cedar, then the user | perform each access |
| Works on | records | real calls |
| Its order | by readiness (hops), ties in program order | program order, always; nothing ahead of the tool |
| Owns | the permits, the questions and answers, `refused` | `known`: the results |
| May touch a resource | never | yes: it is the only part that does |
| Code | `decide.py` | `execute.py`, `twin.py`; for programs `programs.py` |

The analysis is a third, pure part: from the code, the arguments and `known`
it gives `S`. Both planes read `S`.

**How the planes interact.** Each waits for the other in exactly one way:

| Who waits | For whom | Why | Name |
| --- | --- | --- | --- |
| a decision | an execution | the question needs a result | "needs the value of" (`waits`, `hops`) |
| an execution | a decision | nothing is performed before it is allowed | permission first |
| an execution | an execution | the tool's own order | "happens after": program order, `after @n` |
| a decision | a decision | only as a tie-break | program order among ready records |

They exchange three messages, and nothing else:

| Message | From → to | Meaning |
| --- | --- | --- |
| `reached(a)` | execution → decision | the tool is at `a`, with its real arguments; may it go on? The answer is `go` or `refused`. |
| `result(a, r)` | execution → decision | `a` was performed and gave `r`. Records that waited on it may now be ready. |
| `refuse` | decision → execution | perform nothing more |

Until 2026-12-10 there was a fourth, `fetch(r)` (decision → execution: perform this read now, ahead of
the tool, and pin it). Decision 39 removed it: the decision plane cannot make anything happen early; it
can only wait for the tool's next result.

**The rules.**

Decision plane:
- **R1, acquire.** A record is acquired when Cedar allows it or the user says
  yes. A yes adds a permit (§3.2). Nothing outside the engine changes.
- **R2, acquire when ready.** A question is asked at the first moment its
  record is ready, wherever the record sits in the code (decision 29). A
  pruned record is never asked.
- **R3, ties.** Records that are ready together are asked in program order.

Execution plane:
- **R5, writes in program order.** A write (any access that is not a read) is
  performed only by the tool, and only when released. The engine never
  performs a write.
- **R7, pin.** Each access is performed once. A repeatable read is performed
  by the engine when the tool reaches it, and the tool gets that very result;
  a script runs the copy that was read and analysed (§4).

Between them:
- **R4, permission first.** Execution performs a record only after the
  decision plane has acquired it.
- **R6, reading ahead: dropped** (decision 39). Until 2026-12-10 the decision
  plane could ask for a read ahead of the tool (`fetch`). Now nothing is
  performed ahead of the tool: a value a question needs comes only from the
  tool's own progress, in program order.

```
decision plane                                    execution plane

decide(S, known):                                 gate(a):       refused       → raise Refused
  for each a in S, ready, not acquired,                          otherwise     → reached(a); then perform it
        in program order:                                                        (a repeatable read: the engine
     Cedar allow     → acquired                                                  reads it and hands the tool the
     Cedar forbid    → refuse                                                    copy; anything else: the tool's
     no permit       → ask; no → refuse                                          own call); known[a] := result;
                            yes → add the permit and the manifest line           result(a, ...)

the loop, which only passes messages:

settle():  S := analyse(tool, arguments, known)                # prune, unroll loops, analyse scripts read so far
           decide(S, known)
call():    settle()                                             # before the tool runs
           run the tool; each known place calls gate(a)
           reached(a)   → settle()        if a is not acquired yet
           result(a, r) → settle()        if a record that is not acquired waits on a
```

Each step answers one of the user's examples. They are dry-run in
[loop-examples.md](loop-examples.md):

| Step | The user's rule | Example |
| --- | --- | --- |
| prune | "we dont even need that file so never even ask for its access" (2026-12-05) | E1's header was the example; since decision 32 it is asked at its `open`. E5's program and log are pruned. |
| ready, through `when` and exits | "if something stops tool execution let us just stop it before asking for more permissions that may not be needed" (2026-12-07) | E5 |
| ready, through the data | "writing data that depends on len(names) ... we still should not ask user for it right now until its data dependency is asked first" (2026-12-07) | E4 |
| hops by dependency, not by position | `OPEN(env["REPORT_MODE"])`: "even though it is really down in the execution order, if user refuses it, we cannot run the tool and we should abort" (2026-12-07) | E3 |
| (dropped by decision 39) `fetch`, the read an exit depends on first | the binary that opens `abc.txt` and then exits on `debug`: "just get 'debug' first as it has the same start point but could be shorter path end to the program" (2026-12-07). E2's reads come first in its code, so its questions are the same without it. | E2 |
| `result` of a write | "what if there is a database write and my next step depends on its success?" (2026-12-07) | E6 |
| the analysis continues from a result; pinning | a variable names a script to run; "let us pin them" (2026-12-03) | E7 |

**When does the tool stop?** When a record's question waits on a result the
tool has not produced yet:
- the result of a write (E6);
- a read: any read, since nothing is read ahead (decision 39). E3's report
  waits on `REPORT_MODE`, which the tool reads after the deletes; E4's write
  waits on the file it counts;
- a value only the tool computes.

Every other question is asked before the tool starts. A question that waits
on a result is asked as soon as that result is in, while the tool is still
inside that line (decision 29). In E6 the question about the order file
comes right after the `UPDATE` returns. After a yes the tool goes on and runs
the commit and everything else before the write itself.

**Asking never skips code.** Asking only adds a permit. Every line before a
write is run by the tool, in order, before it reaches the write (R5).

**A no refuses the call.** The decision plane sends `refuse`. From then on
every stop raises `Refused` and performs nothing, so the tool's own `except`
and `finally` blocks cannot perform anything either. What the tool already did
stays done: there is no undo (decision 12). The ordering makes that rare when
the values a question needs come before the first write in the code. In E3 a no
to the second delete comes before any delete; asked only as the tool reached
each access, the first delete would already have happened. A no to E3's report
comes after both deletes, because the report's name is read after them
(decision 39).

**If an allowed access fails**, for example because the file does not exist,
the engine does nothing special: the tool gets its own error at its own line.
If it does not catch it, no later write happens; in E3 the count of removed
files is never written if a delete failed (decision 24). If it does catch it,
the `except` block's accesses are records under the condition "the body
raised", and are decided then.

**What is preserved.** The writes the loop performs are a prefix of the writes
the tool would perform alone, in the same order, given the pinned reads. The
decision plane cannot change what is written, only stop it. The argument is in
[implementation-plan.md](implementation-plan.md) §2.8.

**Question order inside one round** is program order. Any no ends the call, so
no other order saves questions on average. The dry run first tried "the
records an exit depends on first". In E6 that asked about the `UPDATE` before
the connection it runs on, so it was kept only for choosing which read to fetch
first, and went with reading ahead (decision 39).

### 3.1 Asking: standard input, and the tool waits in place (decision 20)

- The loop prints the question to the terminal and reads the answer from
  standard input. The tool waits in place, frozen in the stop, then continues
  from exactly where it stopped. Nothing runs twice.
- This is optional. In development and tests the answerer says yes to every
  question; the dry runs use that.
- LangGraph's `interrupt()` is not used. The graph "resumes from the start of
  the node, **re-executing** all logic"
  ([types.py:902](../../../libs/langgraph/langgraph/types.py#L902)), so a delete
  made before the question would happen twice (demo, DEVLOG 2026-12-07).

The question, as printed:

```
[unfurl] cleanup (alice, session s-0001) wants to:
    delete file /srv/data/a.csv        cleanup.py:7, item 1 of the lines of /home/alice/jobs/tonight.txt
  Allow for this session? [y/N]
```

### 3.2 What a yes adds, and for how long (decision 19)

- **What it adds.** Cedar finds no permit when slangGraph's `dac:envelope`
  check fails
  ([object_policy.py:635-644](../../../libs/prebuilt/langgraph/prebuilt/security/object_policy.py#L635)).
  Then a yes adds one permit to the caller's policy set (`principal_permits`,
  [object_policy.py:564-568](../../../libs/prebuilt/langgraph/prebuilt/security/object_policy.py#L564)),
  and one manifest line (§6).
- **What a yes cannot change.**
  - The tool owner's ceiling is generated from the analysis and never says no
    ([runtime_classes.py:48-66](../runtime_classes.py#L48)).
  - A mandatory forbid (`mac:forbid`) cannot be answered away: it refuses the
    call without a question.
- **How long it lasts: the session, and there is one** (decision 30): the
  life of the engine. Everything that happens is taken as one session.
  - slangGraph's `Principal` carries a `session_id`
    ([types.py:99-112](../../../libs/prebuilt/langgraph/prebuilt/security/types.py#L99)).
    It is written on each permit as an annotation, and never compared.
  - When the engine is closed, the permits and lines are removed.
- **The `call` permit.** slangGraph requires a caller-side `call` permit for a
  call with no resource lines
  ([object_policy.py:604-612](../../../libs/prebuilt/langgraph/prebuilt/security/object_policy.py#L604)).
  The engine writes it itself, with no question (decision 31).
- **A new session starts with no answers.** slangGraph refuses to build an
  authorizer whose caller policy set is empty
  ([object_policy.py:466](../../../libs/prebuilt/langgraph/prebuilt/security/object_policy.py#L466),
  `_require_policy_effect` at line 1500). The loop must ask before it hands
  slangGraph the policies (found by the dry run).

The permit for one yes. The scope is the exact object (§5):

```cedar
@unfurl("answer")
@session("s-0001")
@where("cleanup.py:7")
permit (
  principal == slangGraph::User::"alice",
  action == slangGraph::Action::"file::delete",
  resource
) when {
  context.tool == slangGraph::Tool::"cleanup" &&
  resource.selector == "/srv/data/a.csv"
};
```

## 4. Pinning, and why there is no reading ahead

**No reading ahead** (decision 39, the user, 2026-12-09: "just keep out of order permission plane
and in order execution plane"; built 2026-12-10). The engine performs every access when the tool
reaches it, in program order, reads included. Questions are still asked as soon as their record is
ready, wherever it sits in the code; but a question that needs the value of a read waits until the
tool has performed that read.

Why: whether an earlier write changes a later read cannot be known from our side. A message sent on
a socket can reach a process that writes the very file we would read early; a file can be a pipe, or
be watched by a daemon. Heuristics for it were rejected, and so was an exception for environment
variables.

What it costs: a question whose value comes from a read placed after a write in the code is asked
after that write. In E3 the report's name is read at line 8, after the deletes, so its question comes
after both deletes, and a no to it leaves them done. A chain of reads (a read whose name comes from an
earlier read) is decided one link at a time, as the tool reaches each link.

**Pinning** (the user, 2026-12-03: "for the environment variables and config files and rows: let us
pin them") stays where its reason is not reading ahead:
- A repeatable read (`file::read`, `file::list`, `file::stat`, `env::read`, by name, not through a
  handle, with a `replay` in the catalogue) is performed by the engine when the tool reaches it, and
  the tool gets that very value: the value the analysis works with is the value the tool sees. A
  read that fails, or a file too large or not regular, is the tool's own call.
- A script is read once, with permission, when the tool reaches the program that runs it; the
  program runs that copy, even if the file changes afterwards (E7).

**Before decision 39** (the fourth version's text, built in Phase A and removed on 2026-12-10):
`fetch` was the one reordering in the execution plane. When an allowed read was one that records
not yet acquired waited on, the decision plane asked for it, and the engine performed it at once,
instead of waiting for the tool (decision 12). The conditions (R6) were: the read is allowed and
waited on; it does not go through a handle and can be repeated; no access before it can change what
it reads (`records.clash`). One read was fetched at a time, first one that an exit's condition
reads, then program order. With it, all five of E3's questions came before the first delete.

## 5. What a yes covers: the scope comes from the code

**Decided (decision 33): a yes covers the exact object.** A folder is an
object like a file: a yes to `mkdir /srv/out/new` covers that one folder, not
what is inside it. The wider scope described below, a whole folder offered
from the code's expression, is kept as a design and is not built in Phase A.

**What a yes is.** It writes one Cedar permit, for this user, this tool and this
session, so that the same access is allowed again without asking. The question
is how much that permit should allow.

**The problem.** `cleanup` deletes different files every night, because the
names come from that night's job file.
- If a yes allows only the exact file (`/srv/data/a.csv`), then tomorrow's job,
  which lists `c.csv`, asks again.
- If a yes allows too much ("`cleanup` may delete anything"), the user has
  approved things they never saw.

**The idea.** The code itself shows which part of a name is fixed and which
part changes:
- `cleanup` builds each name as `os.path.join(DATA, name)`;
- `DATA = "/srv/data"` is fixed in the code, and only `name` comes from the job.

So the code can only ever delete things inside `/srv/data/`, and the question
can offer exactly that width. The analysis knows the expression that computed
each resource, not only its value:

| The code builds the resource from | Offered | Example |
| --- | --- | --- |
| a constant | that object | `/srv/reports/cleanup.txt` |
| an argument | that object, or its folder | `/home/alice/jobs/tonight.json`, or `/home/alice/jobs/*` |
| a constant folder and a value that was read | that folder | `os.path.join(DATA, entry)` gives `/srv/data/*` |

The question would explain the scope in the code's own terms: "allow
`cleanup` to delete files in `/srv/data/`? It builds each name from an entry
of the job file." The dry runs use the exact object.

The folder permit was checked with `cedar authorize` (cedar 4.15.0, DEVLOG
2026-12-07):

```cedar
@unfurl("answer")
@scope("from the code: os.path.join(DATA, <entry of the job file>)")
permit (
  principal == slangGraph::User::"alice",
  action == slangGraph::Action::"file::delete",
  resource
) when {
  context.tool == slangGraph::Tool::"cleanup" &&
  resource.selector like "/srv/data/*"
};
```

| `cleanup` asks to delete | permit for the exact file | permit for the folder |
| --- | --- | --- |
| `/srv/data/a.csv` (tonight) | ALLOW | ALLOW |
| `/srv/data/c.csv` (tomorrow) | DENY: asked again | ALLOW: no question |
| `/srv/data/../../etc/passwd`, from a bad job file (canonical name `/etc/passwd`) | DENY | DENY |
| `/srv/reports/cleanup.txt` | DENY | DENY |

A selector is the canonical path: symlinks and `..` are resolved by
`vocab.normalize_object`. So `/srv/data/../etc/passwd` is named `/etc/passwd`,
and does not match. `*` also matches `/`, so the permit includes the folders
under `/srv/data`.

## 6. When the loop ends, what is stored, and the next call

| End | When | Stored |
| --- | --- | --- |
| complete | the tool returned | the permits and manifest lines from the yeses |
| refused | a no, or a forbid | the permits and lines from the yeses given before it |

There is no budget of questions or stops: a call asks as many questions as its accesses need (the budget row was
removed on 2026-12-18; DESIGN.md decision 13).

Stored:
- **permits**, per user and session (§3.2);
- **manifest lines**: one line per yes, kept for later calls in the same
  session. This includes names learned during the run, such as each file
  listed in a job file, "as the user already allowed for this access to happen"
  (the user, 2026-12-08; decision 21). When the session ends, its lines and
  permits are removed. Only one session at a time is assumed (decision 22). Such a name cannot be written as a reusable
  `@{...}` line, because `@{...}` binds only the tool's arguments
  ([manifests.md:281](../../../docs/security/manifests.md#L281)). A fixed name
  that is not an argument is a literal line, and slangGraph accepts it (probe,
  DEVLOG 2026-12-08);
- **the class declarations**: the basic classes, `unknown`, and any domain
  class (§11).

**How kept lines were to be used across sessions** (a proposal, verified in
[loop-examples.md](loop-examples.md) §9). It is superseded by decision 22:
lines do not outlive their session.
- Each call is authorized on the lines its own analysis produced, as `need`.
- When the stored manifest itself is handed to slangGraph, the kept lines are
  `want`. A kept `need` line refuses a call that does not use it, whenever the
  current session has no permit for it.
- In the dry run, `summarize` was run with `DEBUG=true` in session s-0002, which
  kept `file read /srv/app/abc.txt`. A session-1 call that never reads the file
  was then refused (`dac:envelope:summarize:1`). As `want`, slangGraph dropped
  that line and kept the rest.

**The next call** is analysed again. Cedar allows every record covered by the
session's permits, so a call whose records are all covered asks nothing (E3,
E4 and E7 asked 0 questions the second time). A new session asks again (E4).

## 7. Unknown calls: resolve before running

The analysis must output a record for every call it cannot resolve:
`⟨where, unknown::call, the function, its arguments, when⟩`. Like any record,
it is asked on standard input, or allowed by a permit.

The first pipeline's executor did not do this. It checked `plan.settled`, not
`plan.complete` ([plan.py:180-183](../plan.py#L180)), so a call the analyzer could
not follow ran without a question. Phase A fixed this, and that executor was
removed on 2026-12-10.

"Unknown" is what is left after trying the steps below. All of them happen
before running, and none touches anything.

1. **By identity.** Look up the real function or method in the catalogue. Many
   unmodelled calls were simply missing entries:
   - `TextIOWrapper.write` is a write through a file handle (§8);
   - `socket.socket` is `socket::create` (§9).
2. **Python source.** Walk it. Library code is not walked today
   (`_is_user_function`, [specialize.py:1255](../specialize.py#L1255)); walking
   it is a later phase.
3. **C code compiled into the interpreter.** Keep a hand-made table of C
   functions: OS primitives versus pure. In this interpreter, `zlib`, `_socket`
   and `math` are compiled in, so there is no separate file to inspect.
4. **A C extension in its own file.** Read the functions it imports, and those
   of the libraries it loads (probe, DEVLOG 2026-12-07):
   - `_json` imports no function that reaches the OS, so it is pure, proven
     without running it;
   - `_sqlite3` reaches `open64`, `unlink`, `getenv` and others;
   - `_hashlib` "reaches" `connect` and `socket`, because `libcrypto` contains
     network code, although hashing never connects anywhere.

   The check works per library, not per function, so it proves purity only for
   small libraries.
5. **What is left** becomes an `unknown::call` record.

## 8. Handles opened before the call (decision 10)

A file, socket or database connection may be opened before the call: an
argument, a module global, a closure variable. It is named without touching the
resource:
- a file: `os.readlink(f"/proc/self/fd/{f.fileno()}")`;
- a socket: `getpeername()` or `getsockname()`;
- an SQLite connection: `PRAGMA database_list`.

Why the SQLite case needed checking:
- Cedar policies are about the database file, not about a Python variable, so
  the record needs the file's path.
- `sqlite3.Connection` has no attribute that gives it.
- The only way is the query `PRAGMA database_list` on that connection. So the
  question was whether naming the file is already an access.

It is not (probe, DEVLOG 2026-12-07):
- the query made 0 read system calls;
- it still answered after every page of the database had been overwritten with
  junk;
- a `SELECT` on the same connection then failed with "file is not a database".

Each operation through the handle is a record. For example, `LOG.write(...)`
is `⟨where, file::write, the path of LOG, the data, always⟩`. For SQLite, SQLite's own
authorizer can split each statement into its table operations before it runs
(decision 5). E6 writes a statement as `db::write` on the database file, with
the statement as context; the vocabulary has only `db::open` today
([vocab.py:60-66](../vocab.py#L60)).

## 9. Sockets (decision 8)

A socket is made in two steps, and only the second names something outside the
process:
- Python's audit event for `socket.socket(...)` carries only the family, type
  and protocol (`[1, 1, 0]`);
- the path appears at `connect`.

| Call | Access | Asked |
| --- | --- | --- |
| `socket.socket(family, type)` | `socket::create`; the object is the kind of socket: `unix/stream`, `inet/stream`, `inet6/dgram`, `packet/raw`, `netlink/raw`, ... | for stream and datagram sockets, in one question with the `connect`, `bind` or `sendto` that uses it; on their own for raw, packet and netlink sockets, which are a power by themselves (a packet socket can read all traffic on an interface) |
| `s.connect(address)` | `net::connect`; the object is the endpoint | yes |
| `s.bind(address)`, then `s.listen()` | `net::listen` | yes |
| `s.sendto(data, address)` | `net::send` to that endpoint | yes, once per new endpoint |
| `s.send`, `s.sendall` | `net::send`; the bytes are the context | inside the `connect` question |
| `s.recv` | `net::recv` | covered by the `connect` answer |
| `socket.socketpair()` | `socket::create`, with no outside endpoint | not asked; internal, like `/dev/null` |

Files already follow the rule behind this table. The access is the call that
*names* the outside object (`open`, `connect`). What goes through the handle
afterwards (`write`, `send`) is covered by it, and shown as context.

## 10. Programs and scripts

**A script** (shell, Python) is code in a file. It is read with permission
first (decision 3). The analysis then walks it, and its records join the loop.
The program runs the pinned copy that was read (§4). E7's dry run did this with
the shell analysis written by hand; since Phase B, `scripts.py` analyses shell scripts
([scripts-and-failure-analysis.md](scripts-and-failure-analysis.md)), and the real E7 asks 4 questions.

**A compiled program** is analysed by stepping it with seccomp user
notification:
- each system call that names a resource is held;
- it becomes a record `⟨program: system call #n, action, resource, context,
  always⟩`;
- Cedar decides it; with no permit, it is asked on standard input while the
  program waits.

For a program, stepping is how the analysis sees its accesses at all. So a
held call is a stop, not an enforcer.

Stepped for real on this machine (E2b in [loop-examples.md](loop-examples.md),
[binary_step.py](../experiments/loop_dryrun/binary_step.py)):
- **At exec.** `proc::exec` is asked before the program starts. A program reads
  its environment from its own memory, which seccomp cannot see. So it starts
  with a small fixed environment (`PATH`, `LANG`, `LC_*`, `TZ`, `TERM`: the visible
  base list `syscalls.BASE_ENV`, as built in Phase B), and the only other variables
  passed are those the binary names in its strings, that the tool's environment
  has, and that were approved. For the user's example this was `DEBUG` alone.
- **The loader's reads** (`/etc/ld.so.cache`, `libc.so.6`) fall under a fixed
  base policy and are not asked about. `ls` makes 14 such calls before it
  touches its argument (DEVLOG 2026-12-08), so asking would bury the user.
- **A read-only open** is answered with a stand-in descriptor (an empty in-memory
  file in the code; the dry run's experiment used `/dev/null`),
  and not asked about. The program's first `read` on that descriptor is held
  and asked. On yes, the real file is put at the same descriptor number
  (`SECCOMP_ADDFD_FLAG_SETFD`), and the read goes on.
  - With `DEBUG=false` the program exited and `abc.txt` was never asked about.
  - With `DEBUG=true` the first read was asked, and the program printed the
    file's line.

**Warm runs** need no stepping: once the permits exist, the program can run
under Landlock with exactly those permits. Landlock cannot hold a call and ask;
it can only refuse.

**Windows of held calls** (decision 36; Phase C; built 2026-12-08, `programs.step(..., windows=True)`). Stepping
alone asks about one access at a time, when the program reaches it, so the
ordering of §3 does nothing for a program. A window gives a program its hops.

- **Rule:** a held call is not performed until the program needs something
  real from outside. This is decision 7, applied at the system-call boundary.
- A held call that can be put off gets a **promise**: a result the program can
  go on with, while nothing happens outside.

  | Held call | Promise |
  | --- | --- |
  | open for reading | a placeholder, as above |
  | open for writing (create, truncate, append) | a private in-memory file; the program's writes go into it |
  | connect, and the sends after it | a private socket; the bytes are kept |
  | delete, rename, `mkdir`, exec, `kill`, anything else | none: it ends the window, and joins it as its last record (decided with it; a no stops it) |

- The held calls collect in a **window**. Each is an access record.
- The window **ends** at the first of: a read of real data; a call with no
  promise; a call that a held one could change, or any call on a held handle
  other than a write or send; a limit on records or buffered bytes; the
  program's exit.
- At the end, the two planes do what they always do: the decision plane
  decides every record of the window, asking in program order; then the
  execution plane performs them, in program order. A no means nothing of the
  window is performed, and the program is ended.
- **One window is one hop**: the stretch of a program between two real values
  it needs.
- **Classes from a window.** Basic classes come from a fixed table of system
  calls. A domain class comes from the bytes held in the window (§11): for a
  socket the whole request is known before anything is sent. A language model
  may only name the class and write the explanation; the permit stays bound to
  the parsed bytes. Sending a program's strings to a model outside the machine
  is off unless the user switches it on.

What a window costs:
- **A promise is an assumed success.** If the real open then fails, the
  program has already run on and cannot be told. It is ended, and the failure
  is reported. That is why only opens for writing and connects get a promise.
- **It revises decision 12 for programs, inside one window.** With source, the
  engine looks ahead by reading code, and the tool performs each write for
  real at its own line. Without source, the only way to look ahead is to let
  the program run on, so a write waits, unperformed, until the window ends.
  The user's objection of 2026-12-07 still holds: the moment the program needs
  a reply or a row count, the held calls are performed for real first.

**Interpreting a program's instructions** (emulation, symbolic execution) is
not planned: it is large, slow, and wrong in ways that are hard to see. Where
seccomp is not available (macOS, Windows), a program is asked about as a
whole, before it starts.

## 11. Domain classes (decision 11)

> **As built (Phase B, 2026-12-08), this section's design differs from the code in several places**:
> the class is found from the code before any call (not from the per-call message), the object is the
> identifier field's value, a disagreement gives no class and no mismatch text, the question reads
> `calibrate pump pump-1 ...; data: value 2.5`, no `map` lines are written, and the basic permits are
> **not** limited to the domain action (a message the lens cannot read as a request is covered by the basic
> permits alone). The code, step by step, and each difference: [domain.md](domain.md), §9.

**Target.** Example 05 has a hand-written domain class and manifest
([05_custom_class_quickstart.py:48-82](../../05_custom_class_quickstart.py#L48)):
- the class `pump`;
- the operations `inspect start stop set_flow calibrate`;
- the object `device`;
- one `map` line per operation.

The test of the procedure below is to produce the same class and manifest from
the example's code.

**When.** Domain classes are identified before anything is checked or asked
(decision 25), best effort. The sources are the tool's source, the source of the
code it calls, docstrings, annotations, and constant sets. Questions and
permits are then written in domain terms.

**Where a domain class comes from** (decision 15). A resource is anything we
need permission for: a name someone else resolves for the tool. A granted
handle can resolve names of its own. The pump socket resolves device ids, so
the device ids form a class of their own on top of the socket.

**Procedure.**
1. Take an access that carries a message: a `net::send`, a write to a device
   or command file, or a database statement.
2. Take the message the analysis computed for this call. In example 05 it is
   the JSON of `device_id`, `operation` and `value`, plus a newline
   ([lines 148-157](../../05_custom_class_quickstart.py#L148)).
3. Parse the message in the format the code uses, with the parsers of the
   input-shape check ([input-shapes.md](input-shapes.md)).
4. Find the **operation**: the field whose value the code checks against a
   fixed set, or a constant the code puts there. The set can be:
   - a constant (`OPERATIONS`,
     [line 35](../../05_custom_class_quickstart.py#L35), checked at
     [line 139](../../05_custom_class_quickstart.py#L139));
   - a `Literal[...]` annotation;
   - an `Enum`.
5. Find the **object**: the endpoint, refined by an identifier field
   (`device_id`).
6. Take the **class name** from identifiers first (`PumpSocketAdapter`,
   `pump.sock`), and from prose last.
7. Take the **reason** shown in the question from docstrings and code:
   - the docstring "Perform one operation on a simulated pump";
   - `_bounded_number(value, "calibration offset", -10.0, 10.0)`, which says
     what the value is and its range.
8. **Check** that an operation named in prose matches the one in the message.
   If they differ, show the basic accesses and the mismatch, with no domain
   label.

**Effect.**
- The domain access replaces the basic accesses in the question ("calibrate
  pump-1, offset 2.5").
- Its yes stores a permit for the domain action, and one for each basic access
  under it. The basic permits hold only for that domain action.
- The engine writes the class block and the `map` lines, as example 05 writes
  them by hand.

In short: names explain, and the data flow binds.

## 12. Worked examples

[loop-examples.md](loop-examples.md) runs the algorithm on the user's examples:
- the code of each tool;
- the access records the analysis must output;
- the dry run, step by step, with the questions as asked on standard input
  (regenerated on 2026-12-10 with decisions 29, 32, 38 and 39; its questions are
  the engine's);
- the stored manifest and alice's permits;
- a second call in the same session.

| Example | The user's rule | Questions, first call | Second call |
| --- | --- | --- | --- |
| E1 `export_report` | every open is asked at the `open` (decision 32; earlier: an open that is never read is never asked) | 3 | 0 |
| E2 `summarize` | an exit's read comes first in the code (it was fetched first before decision 39) | 2 (`DEBUG=false`) | 0 with `DEBUG=true` |
| E2b compiled `reader` | the same, for a binary, stepped for real | 2 | 1 new (the file), then 0 |
| E3 `cleanup` | hops by dependency: the deletes are asked before any delete; the report, whose name is read after them, after them (decision 39) | 5 | 0 |
| E4 `count_lines` | a write waits for the read its data comes from | 2 | 0; 2 in a new session |
| E5 `deploy` | an early exit: one question, then the tool returns | 1 | 2 when the exit is not taken |
| E6 `reserve` | the next step depends on a write's success: a stop | 2 (the connect and the `UPDATE` as one question before running, decision 38; the order file at the stop) | 1 for the other branch |
| E7 `run_hook` | a variable names a script; the script is read at the shell's stop, analysed, pinned | 4 (7 accesses: the shell's exec, `cp`'s exec and the script's writes as one question) | 0 |

## 13. Properties

Phase A tests these.

- **P1, nothing before permission.** Every access the analysis found is allowed
  by Cedar, or asked, before it is performed. The engine's own reads, at the
  tool's place, are of acquired records. P1 rests on the analysis being complete (decision 16). Failure
  analysis, when switched on, finds the accesses it missed.
- **P2, no wasted question.** A record is asked only when it is ready. A pruned
  record is never asked.
- **P3, a no stops at once.** Nothing after it is asked, and the tool goes no
  further.
- **P4, questions before changes.** A question is asked before the tool starts
  unless it waits on a result the tool has not produced yet. So a question is
  asked after the first write only when it waits on a write, or on a read
  placed after a write in the code (decision 39; E3's report).
- **P5, the next call asks nothing** in the same session when the session's
  permits cover its records.
- **P6, each change happens once.** The tool waits in place, and nothing is run
  again.

## 14. Open points for the user

Closed on 2026-12-08:
- looking past a stop (the analysis lists every access; decision 17);
- waiting in place or `interrupt()` (standard input, in place; decision 20);
- who answers, including about unknown functions (the person at standard input;
  decision 20);
- how long a yes lasts (the session; decision 19).

Closed later on 2026-12-08 (decisions 27-37):
- the formal statement of `when` and of asking early (§2, §3);
- read-only opens: asked at the `open`; no stand-ins for Python tools (§2);
- the scope of a yes: the exact object (§5);
- the session: one, the life of the engine (§3.2);
- the `call` permit: written by the engine (§3.2);
- a stop that sees a different access than the forecast: the real one is
  asked about, and an analysis defect is logged (decision 34);
- relative paths: resolved against the folder the tool is in at that line
  (decision 35);
- programs: windows of held calls (§10).

Nothing is open. The tie-break of R3 is a small, replaceable function
(decision 18); the choice of which read is fetched first went with decision 39.

## 15. Limitations

- **Undo.** Changes made before a later no stay in place (decision 12).
- **A question that needs a read placed after a write comes after that write**
  (decision 39). A no to it leaves the earlier writes done (E3's report). A
  chain of reads falls back to program order, one link at a time.
- **One session.** There is one session, the life of the engine (decision 30).
  Permits and learned manifest lines are removed when it ends. Reusing them
  later is not supported (decision 22).
- **No enforcer.** An access the analysis misses is not checked. That is a bug
  in the analysis, found by failure analysis when it is switched on.
- **A file that is opened but never read is still asked about** (E1, E2;
  decision 32). For a stepped program, a read-only open waits for its first
  read, so a read that would have failed fails later, or not at all.
- **A promise is an assumed success** (§10): a program whose held open then
  fails is ended.
- **Pinning.** A repeatable read is performed once, by the engine at the tool's
  own place, so the analysis and the tool see the same value. A script runs the
  copy that was analysed, even if the file changed since.
- **Without seccomp, a program is asked about as a whole** (§10).
- **The check of a C extension's imports works per library**, not per function
  (§7).
- **The environment of a program is found from its strings**, a heuristic: a
  name built at run time is missed, and the program sees no value for it.

## 16. What changed

From the fourth version (decision 39, built 2026-12-10):
- **No reading ahead.** `fetch` and rule R6 are gone; three messages between
  the planes. Every access is performed when the tool reaches it.
- **Three runs change** (measured on the engine): E3's report is asked after
  the deletes; E1 with the header missing asks 2; E3 with `b.csv` missing asks 4.
- **Pinning** stays at the tool's own place and for scripts.

From the third version (decisions 27-37):
- **The tuples are stated formally** (§2): the output is a sequence of access,
  condition and exit; `when` is a set of `c = v` and `after @n`.
- **Two planes** (§3): one decides, one performs; four messages between them (three since decision 39).
- **Every open is asked about at the `open`.** Stand-ins are gone for Python
  tools. E1 now asks 3 questions and then 0; E2 asks 2.
  [loop-examples.md](loop-examples.md) was regenerated with these rules on
  2026-12-10 (and with decisions 38 and 39).
- **A question that waits on a write** is asked as soon as the write returns.
- **One session**; the engine writes the `call` permit; a yes covers the exact
  object.
- **Programs** are stepped in windows (§10).

From the second version:
- **Roles.**
  - The analysis must find every access, named or `unknown`.
  - There is no gate and no enforcer in the loop.
  - The audit-hook monitor and seccomp are optional failure analysis.
  - Stops are placed by the loop at known records.
- **The record** has five fields: `when` is back. Waits, hops, ready and
  pruned are derived. The forecast tuple `⟨accesses, stop⟩` is gone, because
  the analysis lists every access instead of stopping at the first unknown.
- **The algorithm** is written as steps, and dry-run on the user's examples.
- **Questions** go to standard input, and the tool waits in place.
  `interrupt()` and replay are dropped.
- **A yes** adds a permit to the caller's policy and lasts for the session.
  Manifest lines are kept, including names learned during the run.
- **Programs**: the stand-in, the swap at first read, and the environment
  decided at exec were stepped for real.

From the first pipeline's code (written before Phase A; that pipeline was removed on 2026-12-10):

| Piece | Today | Phase A |
| --- | --- | --- |
| what the analyzer returns | a plan of nodes with guards | access records `⟨where, action, resource, context, when⟩`, plus exits |
| unmodelled calls | noted, and still run: the executor checks `settled` ([executor.py:309](../executor.py#L309)), which ignores them, while `complete` ([plan.py:180-183](../plan.py#L180)) is read only by tests | an `unknown::call` record, asked like any other (§7) |
| sockets | only `socket.create_connection` ([catalog.py:762](../catalog.py#L762)) | §9 |
| handles opened before the call | not seen | §8 |
| values read | `specialize(..., resolved=...)`, for `file read` and `env read` only | `known`, by record, for any result (reads ahead were pinned until decision 39 removed reading ahead) |
| run time | the audit-hook monitor around the whole call | stops at known records; the monitor becomes optional failure analysis |
| a plan that is not settled | refused | the loop: ask, stop where a question must wait |
| policies | generated for each call, never stored | permits from answers, per session; manifest lines kept per tool |
| the owner's ceiling | generated from the plan; "it can never say no" ([runtime_classes.py:48-66](../runtime_classes.py#L48)) | unchanged |
