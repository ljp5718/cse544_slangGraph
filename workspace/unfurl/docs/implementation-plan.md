# Implementation plan for the loop

Status: plan, 2026-12-08. Phase 0 and Phases A, B and C are built and reviewed, the same day; see
[DEVLOG.md](../DEVLOG.md).

**Changed on 2026-12-18**: **no budget of questions** (DESIGN.md decision 13). `Options` and
`max_questions` were removed: a call asks as many questions as its accesses need, and a refusal is a
no, a forbid or an object that cannot be named. The budget's mentions below are marked.

**Changed on 2026-12-10** (this plan is kept as written; the changes are marked where they apply):
- **No reading ahead** (DESIGN.md decision 39). Rule R6, the `fetch` message, `Decisions.wanted`,
  `fetching`, `fetch_order`, the fetch budget, `Execution.can_fetch` and `fetch`, and `records.clash`,
  `wanted_ahead`, `safe_ahead`, `decides_exit` and `decides_condition` were removed. The execution
  plane performs every access when the tool reaches it. Pinning (R7) stays: a repeatable read is
  performed once, by the engine at the tool's own place, and a script runs the copy that was read.
  With no read ahead, condition 5 of the claim (§2.8) holds trivially: every read is made in place.
- **The first pipeline is removed** (decision D9 is over): `specialize()` and `resolved=`, the walker's
  old mode, `executor.py`, `runtime_classes.build`, `examples/demo.py` and their tests. Line references
  below into `executor.py`, or into `specialize.py` for "what the code does today", point at code that
  no longer exists. This document wrote no engine code. It turns
[loop.md](loop.md) (third version, decisions 15-26 of
[DESIGN.md](../DESIGN.md) §4.0) into rules, modules, phases and tests.

How to read it:
- §1 defines the words.
- §2 is the core: the rules of the loop as one algorithm, a claim about what
  the loop preserves, and a check against every example.
- §3 lists the design choices this plan makes, each with its reason.
- §4-§10 are the build: modules, types, analysis, stops, slangGraph, storage,
  programs.
- §11-§12 are the phases and the tests.
- §13-§15 are risks, the open questions for the user, and a security review.
- §16 lists the facts checked in the code, and the probes that were run.

Baseline, checked on 2026-12-08: the 450 tests pass, 15 of them expected
failures (Python 3.12.3, cedar 4.15.0). Nothing under `libs/` changes; all
work is in `workspace/unfurl/`.

Corridor's `analyzePlan` tool, which CLAUDE.md asks for, is not available in
this session. §15 is a security review done by hand in its place. If the tool
becomes available, run this plan through it before Phase A starts.

## 1. Words

| Word | Meaning |
| --- | --- |
| access | one request by the tool to something outside it: open a file, read a variable, connect, run a program (decision 15) |
| action | `class::operation`, for example `file::delete` |
| read | an access that returns information and changes nothing: the operations `read`, `list`, `stat`, `recv` |
| write | any access that is not a read (decision 24). `db::open`, `proc::exec`, `net::connect` and `unknown::call` are writes for ordering. |
| result | what an access gives back: a value, or a failure (the exception it raised) |
| performed | the access has a result |
| permit | one Cedar rule that allows an access. A yes adds one (decision 19). |
| verdict | what slangGraph's checks say about one access: `allow`, `no permit`, or `forbid` |
| stop | a place in the tool, at a record the analysis found, where the loop takes control for a moment |
| pinned | a result the engine read ahead. The tool's own read gets the same result. |
| stand-in | for a stepped program only (§10): what a read-only open gets before the file is really opened |
| twin | a copy of the tool's function in which the known places call the loop first |
| program order | the order in which the tool reaches things on this call |
| session | the life of the answers. There is one: everything the engine does until it is closed (the user, 2026-12-08; §14) |

## 2. The formal statement

### 2.1 What the analysis outputs

The analysis outputs a **sequence** `S`, in program order. Each item is one of
three tuples:

```
access     a = ⟨where, action, resource, context, when⟩      (decision 17)
condition  c = ⟨where, test⟩                                  (decision 23)
exit       x = ⟨where, when⟩                                  (decision 17)
```

- `where` is a place in the code and the loop iteration. It names the item:
  `@1` in the examples is short for a `where`. Its exact form is in §5.
- `resource`, `context` and `test` are **expressions**. An expression is either
  a value the analysis has, or a text with `reads`: the set of accesses whose
  results it is computed from. This is today's `Known` and `Unknown(deps)`
  ([values.py:29-61](../values.py#L29)).
- `reads` may also hold the mark `run`. It means "a value only the running
  tool has", such as the clock. Today this is an `Unknown` with no deps
  ([specialize.py:1371-1374](../specialize.py#L1371)).
- An exit is a place where the call ends: a `return` of the tool function, an
  uncaught `raise`, `sys.exit`. A `return` inside a helper function, a `break`
  and a `continue` are not exits. The analysis turns them into conditions on
  the items they skip.

The user's draft of the condition record had three fields: where, expression,
and the records it reads. The third is `reads(test)`. Every expression carries
its `reads` the same way, so it is not a separate field.

Program order is the position in `S`. It is derived from `S` being a sequence;
no field stores it. When a branch is undecided, both sides are in `S`, the
`if` side first.

### 2.2 The form of `when`

`when` is a set of requirements. A requirement is one of two things:

| Requirement | Written | Meaning |
| --- | --- | --- |
| a condition with a value | `c = v` | the test of condition `c` must evaluate to `v` |
| an access | `after @n` | access `@n` must have been performed: this access goes through the handle it opens |

- `always` is the empty set.
- For `if`, `elif`, `while`, `and`/`or`, a conditional expression, a
  comprehension filter and `assert`, `v` is `true` or `false`.
- For `match`, the test is the subject and `v` is the number of the case.
- For `try`, each `except` clause has a condition whose test is "the body
  raised this kind of error". Its `reads` are the accesses in the body.
- An access names **every** condition it sits under, not only the innermost.
  So a condition record needs no `when` of its own.
- An exit's `when` holds conditions only.

What is **not** stored, because it follows from program order:
- "everything before this in the code has run" (decision 24);
- which exits come before an access;
- that an access after a failed access does not happen (§2.7).

Only one "must have run first" fact is stored: the handle an access goes
through. The loop needs it for three things: grouping accesses on one handle
into one question (loop.md §2), deciding whether the engine may read ahead
(§2.5), and showing it in the question. Nothing else about order is stored.

Example, E6 (`reserve`):

```
@1  ⟨reserve.py:5,  db::open,    /srv/shop/stock.db,          -,           always⟩
@2  ⟨reserve.py:6,  db::write,   /srv/shop/stock.db,          UPDATE ...,  {after @1}⟩
c1  ⟨reserve.py:8,  "@2 changed 1 row"⟩                       reads {@2}
@3  ⟨reserve.py:9,  file::write, /srv/shop/orders/sku-7.json, -,           {c1 = true}⟩
x   ⟨reserve.py:11, {c1 = true}⟩
@4  ⟨reserve.py:12, file::write, /srv/shop/backorders.txt,    "sku-7",     always⟩
```

### 2.3 What is derived

`known` is the map from performed accesses to their results. Everything below
is computed from `S` and `known`, and never stored.

| Derived | Definition |
| --- | --- |
| value(e) | the expression evaluated by the analysis. It exists when every access in `reads(e)` is in `known`, and `run` is not in `reads(e)`. |
| decided(c) | value(test of c) exists |
| ruled out (an exit x) | some requirement `c = v` of x is decided and false |
| taken (an exit x) | every requirement of x is decided and true |
| needs(a) | `reads(resource)` ∪ `reads(context)` ∪ the reads of every condition in `when(a)` ∪ the reads of every condition of every exit before `a` that is not ruled out |
| waits(a) | the closure of needs: everything in needs(a), and what those accesses need, and so on |
| hops(a) | the number of members of waits(a) that are not in `known` (a `run` mark counts as one until the tool is at `a`) |
| ready(a) | hops(a) = 0 |
| pruned(a) | a requirement `c = v` of `a` is decided and false, or an exit before `a` is taken |
| before(a) | every item earlier than `a` in `S` |
| released(a) | every access in before(a) is performed or pruned, and the call is not refused |

When an access is ready, its resource and context have values, and every
condition and exit that decides whether it happens is decided. So it is either
pruned, or it can be asked about in full.

### 2.4 Two kinds of dependency

| | "needs the value of" | "happens after" |
| --- | --- | --- |
| Meaning | the question about `a` cannot be written without the result of `b` | `a` cannot be performed until `b` has been performed |
| Where it comes from | `reads` of a's resource, context and conditions, and of the exits before it | program order (derived), and `after @n` in `when` (the handle) |
| What it delays | the **question**, and so also the performing | only the **performing** |
| Counted by `waits` and `hops` | yes | no |

`waits` and `hops` count only the first kind (decision 26). In E6, `@2` is
`after @1`, yet waits(@2) is empty and hops(@2) is 0: both are asked before
the tool starts. `@3` needs the result of `@2`, so waits(@3) = {@2} and
hops(@3) = 1. `@1` is not in waits(@3): hops is the number of results a
*question* is missing, not the number of steps before the access.

One "happens after" dependency is left out of `waits` on purpose: **every
access could fail, and a failure ends the call.** Strictly, every later access
depends on every earlier one succeeding. If `waits` counted that, every
question would wait for the access before it, and E3 would ask about the
report only after both deletes. Decision 24 settles it: ask early, and let
the failure show when the tool performs the access. The cost is a question
that was asked for nothing, in the runs where something fails.

### 2.5 Acquire and release

Seven rules. "The engine" is the loop; "the tool" is the tool's own code,
running as its twin.

- **R1, acquire.** An access is acquired when Cedar allows it or the user says
  yes. Acquiring changes one thing: a yes adds a permit. Nothing outside the
  engine changes.
- **R2, acquire when ready.** A question is asked at the first moment its
  record is ready and the engine has control. The engine has control before
  the tool starts, and inside every stop. A pruned record is never asked.
- **R3, order of questions.** Ready records are checked and asked in program
  order.
- **R4, permission first.** An access the analysis found is performed only
  after it is acquired.
- **R5, release of writes.** A write is performed only by the tool, and only
  when released: everything before it in program order is performed or
  pruned, and the call is not refused. The engine never performs a write.
- **R6, reading ahead** (dropped by decision 39 on 2026-12-10; kept here as
  written). The engine may perform a read before the tool reaches
  it only if all of these hold:
  1. it is acquired;
  2. another record that is not yet acquired waits on it;
  3. its `when` has no `after` requirement (the engine can do it from the name
     alone);
  4. it can be repeated: a regular file, a folder listing, a `stat`, an
     environment variable. Not a pipe, a device or a socket;
  5. no unperformed access before it can change what it reads (the `clash`
     rule of §5).

  The result is pinned. One read is done at a time; among several, the one
  an exit's condition reads goes first, then program order (decision 18).
- **R7, pin.** Each access is performed at most once. When the tool reaches a
  read that was done ahead, the stop hands it the pinned result. A pinned
  failure is raised again at the same place.

In a Python tool, R5 costs nothing to implement. The tool's own control flow
*is* program order: it reaches a write only after running the code before it.
The engine has to do three things only: never perform a write itself, return
control to exactly the place it took it, and stop everything after a refusal
(§2.7). For a compiled program, the kernel holds the system call, and R5 is
the moment the supervisor lets it continue (§10).

### 2.6 The algorithm

The state is small: `known` (results), the session's permits, and one flag,
`refused`. Which accesses are acquired is not state: it is whatever Cedar says
with the session's permits.

```
settle():                                  # runs before the tool starts, and inside stops
  repeat
    S := analyse(tool, arguments, known)   # 1 prune, expand loops, analyse scripts read so far
    for each access a in S, in program order, ready, not performed:      # R2, R3
        verdict(a) = allow      → acquired
        verdict(a) = forbid     → refuse the call
        verdict(a) = no permit  → ask;  no → refuse the call
                                        yes → add the permit and the manifest line
    r := the read to do ahead, if any (R6)  # removed by decision 39: settle analyses and decides once
    if there is none: return
    known[r] := perform r now; pinned       # 4 unlock

call():
  settle()                                  # before the tool runs
  run the twin. At the stop of access a, with the tool's real arguments:
    refused               → raise Refused                              (§2.7)
    a in known            → hand the pinned result                      (R7)
    otherwise             → a is now ready: complete it from the real arguments;
                            if not acquired, settle() decides it
                            perform it (the tool's own call); known[a] := its result
                            if some unacquired record waits on a: settle()   (R2)
                            give the result back to the tool
```

Three points about it:

- **Pruning is done by analysing again.** With a result in `known`, the
  analysis walks only the branch that is taken and unrolls the loop over the
  real items. It already does this for values it knows
  ([specialize.py:341-349](../specialize.py#L341),
  [367-381](../specialize.py#L340)). So a pruned record is one that is no
  longer in `S`. The definition of `pruned` in §2.3 is what that must equal,
  and Phase A tests it.
- **The tool being at `a` makes `a` ready.** Everything before it has been
  performed, and the stop has the real arguments of the call. So a value "only
  the tool computes" is in hand there.
- **A question that waits on a write is asked as soon as the write has a
  result**, inside the stop of that write, before the tool moves on. This
  follows from R2. In E6 the question about the order file comes right after
  the `UPDATE` returns, before `con.commit()` on the next line. See §2.9 for
  what this changes in the transcript. The user confirmed it (§14).

### 2.7 Failure and refusal

**Refusal** is a no, a forbid, or a budget that runs out (the budget was removed on 2026-12-18).
- Before the tool starts: the tool never runs. Nothing was performed except
  reads done ahead.
- At a stop: `refused` is set, and the stop raises `Refused` inside the tool.
  From then on, every stop raises `Refused` again and performs nothing. This
  matters because the tool's own `except` and `finally` blocks still run while
  the error travels up. `Refused` is not a subclass of `Exception`, so an
  ordinary `except Exception` does not catch it.
- Later records are never asked (P3). What was performed stays (decision 12).
  The permits from earlier yeses stay for the session (loop.md §6).
- Bytes still in the buffer of a file the tool already opened for writing are
  written when that file is closed. They belong to the write that was
  performed before the refusal.

**Failure** is an allowed access that raises, for example because the file
does not exist.
- The engine does nothing special. The stop records the failure as the result
  and lets the exception continue into the tool, unchanged.
- If the tool does not catch it, the call ends with the tool's own error. No
  later write happens. Records after it may have been asked early; their
  permits stay, unused. E3: a failed delete means the report is never written.
- If the tool catches it, the `except` block's accesses are records under the
  condition "the body raised". They need the result of the failed access, so
  they are decided after it, at a stop. The tool then does what it always
  does.
- A `finally` block runs in both cases, as it does without the engine.
- A read done ahead can fail too. The failure is pinned. The analysis, run
  again, drops everything after it, so those questions are never asked. The
  tool still runs up to that read and gets the same error there.

### 2.8 The claim

**Reference run.** Let `ρ` be the pinned results of this call. The reference
run is the tool run alone, with no engine, in which each read in `ρ` returns
its pinned result, and every other access is performed in program order.

**Claim.**
1. The writes the loop performs are a prefix of the writes of the reference
   run: the same actions on the same resources with the same data, in the same
   order.
2. If nothing is refused, they are all of them.
3. No access is performed after a refusal.
4. After an allowed access fails, the tool continues exactly as in the
   reference run. If it does not catch the failure, no later write happens.
5. If the conditions of R6 hold and nothing else changes the resources during
   the call, each pinned result is what the tool would have read itself. Then
   the reference run is the plain tool.

**Assumptions.**
- A1. The tool's next step depends only on its arguments and the results it
  has received. Clock and random values count as part of the run. One thread.
- A2. During the call, only the call's own writes change the resources.
- A3. A read done ahead changes nothing (R6, condition 4).
- A4. The twin is the tool's code, except that the known places call the loop
  first (§7).

**Argument.** Compare the two runs step by step. Suppose they have received
the same results so far. By A1 and A4 the tool is at the same place with the
same values, so its next access is the same in both.
- A read in `ρ`: both runs give the pinned result (R7).
- Any other access: the loop either performs the tool's own call with the
  tool's own arguments, or refuses. If it performs it, the resources are in
  the same condition as in the reference run. The same writes came before it,
  by this same argument; reads change nothing (A3); nothing else interferes
  (A2). So it has the same result, value or failure.
- A refusal ends the comparison. By the rule of §2.7 nothing more is
  performed, so what was performed is a prefix. That gives 1 and 3.
- With no refusal, the comparison runs to the end. That gives 2.
- A failure is a result like any other, so the tool's handling of it is the
  same in both runs. That gives 4.
- For 5: R6's fifth condition says no access before the read can change what
  it reads, so reading early and reading in place give the same result.

Two things the claim shows:

- **It does not depend on the analysis being complete.** An access the
  analysis missed has no stop, so it happens in both runs alike. What a miss
  costs is P1 (nothing before permission), which decision 16 makes the
  analysis's duty. It does not cost the order of writes.
- **A read-only open is asked about at the `open`** (the user, 2026-12-08:
  "just ask permission for the header/open if it makes implementation logic
  easy"). The tool then runs its own `open` at its own line, and if the file
  is missing it fails there, as it does alone. So Python tools need no
  stand-in, and the claim holds against the plain tool with no exception. The
  price is one question: E1 and E2 ask about the file they open even on the
  calls that never read it. Stand-ins remain only for stepped programs (§10).

The user's sentence "no write follows a failure" is true when the tool does
not catch the failure. When the tool catches it and writes in its handler,
that write happens with or without the engine. The claim says the engine adds
no write and reorders none.

### 2.9 Check against the examples

Each example of [loop-examples.md](loop-examples.md) was walked through §2.6
by hand. The question counts and the stored lines and permits are unchanged,
except in E1 and E2 (item 5 below).

| Example | Items in `S` at the start | Result |
| --- | --- | --- |
| E1 | `@0` the header, at the `open` on line 3, always; `@1`; `c1 = ⟨:6, @1 == "full"⟩`; `@3`, context reads `{@0, @1}` | **changed**: 3 questions (header, `REPORT_STYLE`, report), then 0 in full mode. |
| E2 | `@0` `abc.txt`, at the `open` on line 3, always; `@1`; `c1 = ⟨:5, @1 == "false"⟩`; exit when `{c1 = true}` | **changed**: 2 questions (`abc.txt`, `DEBUG`) with `DEBUG=false`. Neither is read ahead: nothing unacquired waits on them (R6.2). |
| E2b | one record per held system call, each ready when it appears | same. Nothing is asked early: a stepped program has no `S` in advance. |
| E3 | `@1`; `@2` one per line of `@1`; `@3`; `@4`, resource reads `{@3}`, context reads `{@1}` | same. `@3` may be read ahead past the two deletes: a `file` write cannot change an `env` value (R6.5). 5 questions, all before the first delete. **Since decision 39**: `@3` is read when the tool reaches it, after the deletes, so `@4` is asked after both deletes. |
| E4 | `@1`; `@2`, context reads `{@1}` | same |
| E5 | `@1`; `c1 = ⟨:5, env_name not in @1⟩`; exit when `{c1 = true}`; `@2`; `@3` | same. In the second call the log write is asked before the program runs, and performed after it (R5). |
| E6 | as in §2.2 | same questions, same order. One line of the transcript moves; see below. |
| E7 | `@1`; `@2`, resource reads `{@1}`; `@3`, context reads `{@1, @2}`; then the script's records | same. `@5` is not read ahead: a program runs before it (R6.5). |

What changes:

1. **The records tables of E1, E2, E5 and E6.** The `when` column now names
   condition records (`c1 is true`), and each table gains a row for `c1`.
   In E6, `@2`'s `when` becomes `after @1`. loop-examples.md already says this
   edge "is written in `when`", but its table still shows `always`.
2. **One transcript line in E6, in both runs.** Today: `stop the tool waits at
   reserve.py:9: @3 has no answer yet`. With R2: the tool waits at
   `reserve.py:6`, inside the stop of `@2`, right after its result. The
   question, its number and its answer are the same. The user confirmed this
   on 2026-12-08 (§14).
3. **New transcripts for failures**, which the dry run did not simulate: E3
   with a delete that fails, E6 with a connect that fails, E1 with a missing
   header file.
4. **On disk, a stored line is fields, not text** (§9). The manifest shown in
   the examples is how it is rendered. A manifest line cannot hold a name with
   a space ([manifests.md:95-96](../../../docs/security/manifests.md#L95)),
   so the engine passes names as bound variables, as it does today
   ([runtime_classes.py:119-127](../runtime_classes.py#L119)).
5. **E1 and E2 ask one more question in their first call**, because a
   read-only open is now asked about at the `open`. Their records lose the
   "placed at its first use" note. E2b, the compiled program, keeps its
   stand-in and its counts.
6. **E2's note** "the manifest holds the lines of both sessions" no longer
   applies (decision 22).

One defect in the generated document, outside this plan's write scope:
loop-examples.md lines 940-1165 print every run's transcript inside E7's
records table. In [build_doc.py:39](../experiments/loop_dryrun/build_doc.py#L39)
the tables are not cut at the next `====` marker; line 40 does cut the runs.
Agent A9 fixes it (§11).

### 2.10 Two planes

The user's observation (decision 37): checking permissions and running code
are two jobs, done in two different orders. The rules of §2.5 and the
algorithm of §2.6 split along that line with nothing left over.

| | Decision plane | Execution plane |
| --- | --- | --- |
| Job | decide each record: Cedar, then the user | perform each access |
| Works on | records | real calls |
| Its order | readiness (hops); ties in program order | program order, always |
| Owns | the permits, the questions and answers, `refused` | `known`: results, pinned ones included |
| Touches a resource | never | yes, and nothing else does |
| Rules | R1, R2, R3 | R5, R7 |
| Module | `decide.py` | `execute.py`, `twin.py`; for programs, `programs.py` |

The analysis is a third, pure part: `(code, arguments, known) → S`. Both
planes read `S`.

**Each plane waits for the other in exactly one way.** These are the
dependencies of §2.4, sorted by which plane waits for which:

| Who waits | For whom | Why | Where it is in the rules |
| --- | --- | --- | --- |
| a decision | an execution | the question needs a result | "needs the value of": `waits`, `hops`, R2 |
| an execution | a decision | permission first | R4 |
| an execution | an execution | the tool's own order | "happens after": program order and `after @n`, R5 |
| a decision | a decision | a tie-break only | R3 |

**Four messages cross between them, and nothing else does.**

| Message | From → to | Meaning | Rule |
| --- | --- | --- | --- |
| `reached(a)` | execution → decision | the tool is at `a`, with its real arguments. The answer is `go` or `refused`. | R4 |
| `result(a, r)` | execution → decision | `a` was performed and gave `r` | R2: records waiting on `a` may be ready now |
| `fetch(r)` | decision → execution | perform this read now, ahead of the tool, and pin it (removed by decision 39) | R6 |
| `refuse` | decision → execution | perform nothing more | §2.7 |

R6 is the one rule that needs both: the decision plane knows that a read is
acquired and wanted (conditions 1 and 2); the execution plane knows whether it
can be done ahead safely (conditions 3 to 5).

The same algorithm as §2.6, arranged by plane:

```
decision plane (decide.py)                        execution plane (execute.py)

decide(S, known) -> the read it wants, or none    fetch(r):  known[r] := perform the read r now
  for each a in S, ready, not acquired,           gate(a):   refused      → raise Refused
        in program order:                                    a in known   → hand the pinned result
     allow     → acquired                                    otherwise    → reached(a)
     forbid    → refuse                                                     perform the tool's own call
     no permit → ask; no → refuse                                           known[a] := its result
                      yes → permit, line                                    result(a, ...)

loop.py, which only passes messages:
  settle():      repeat  S := analyse(tool, arguments, known)
                         r := decide(S, known)
                         if there is no r, or execution cannot fetch it: return
                         fetch(r)
  reached(a):    settle()  if a is not acquired
  result(a, r):  settle()  if a record that is not acquired waits on a
```

What the split buys:
- **The decision plane can be tested with no files at all.** It is a function
  of `S`, `known` and the permits. The fixtures of Phase 0 are enough.
- **The execution plane can be tested with no questions at all.** Give it a
  decision plane that says `go` to everything, and the twin must behave as the
  plain tool on every example tool.
- **The claim of §2.8 is a statement about the execution plane alone.** Its
  order is program order, and the decision plane has no way to perform
  anything. All it can do to what is written is stop it.
- **Programs fit without a new idea.** For a stepped program, `gate` is the
  held system call. For a window (§10.1), the execution plane holds several
  calls, sends `reached` for all of them at the end of the window, and then
  performs them in order.
- **The two orders can be seen side by side** in the log: one line per
  decision, one line per performed access, each with its `where`.

## 3. Design choices made here

Each is a choice within the fixed decisions. The user can overrule any of
them; the ones that are real questions are repeated in §14.

| # | Choice | Reason |
| --- | --- | --- |
| D1 | The loop keeps no table of record states. After each new result it runs the analysis again with `known`. | The analysis already prunes and unrolls with known values. State that is derived cannot drift from what it is derived from. `known` is keyed by record, not by resource, so a file read twice with a write between is handled. |
| D2 | Stops are placed by rewriting the tool's call sites from its syntax tree (§7). | It is the only one of four ways that can put a stop exactly at the analysis's places *and* hand back a different value. Probed. |
| D3 | A verdict comes from slangGraph's own `CedarObjectAuthorizer`, once per record, with two probes (§8). | slangGraph stays the judge. The second probe tells `no permit` from `forbid` and works for a session with no permits. Probed. |
| D4 | The engine writes the caller's `call` permit for a tool itself (§8). | slangGraph demands one for a call with no resource lines ([object_policy.py:604-612](../../../libs/prebuilt/langgraph/prebuilt/security/object_policy.py#L604)). A call that touches nothing has nothing to ask about. Confirmed by the user (§14). |
| D5 | A question that waits on a write is asked inside that write's stop (R2). | "As soon as a record is ready" (decision 24). In E6 a no then comes before the commit. |
| D6 | A stop decides the access the tool really makes. If it differs from the forecast, the difference is logged as an analysis defect, and the real access is checked and, if needed, asked. | The stop has the real arguments anyway: it needs them for values only the tool computes. Cedar is not asked again when the forecast was right. Confirmed by the user (§14). |
| D7 | A region of code the analysis cannot follow is a record `unknown::code`, next to `unknown::call`. | Today such a region is a "gap" ([specialize.py:1203-1207](../specialize.py#L1203)). Decision 16 wants a record for it, and "a call" would describe it wrongly. |
| D8 | A place is a start and an end position, not a line and a column. | In `os.path.basename(p).upper()` both calls start at the same column (probe 3). Today's `Site` keeps only the start ([plan.py:36-45](../plan.py#L36)). |
| D9 | The old pipeline stays. `specialize()` still returns a `Plan`, and `UnfurlHostExecutor` is untouched. The loop is a second executor. (Ended on 2026-12-10: the old pipeline was removed.) | The 450 tests keep passing while the loop is built, and the two can be compared. |

## 4. Module map

All paths are under `workspace/unfurl/`. "New" means the file does not exist.

| Module | Owns | Implements | Phase |
| --- | --- | --- | --- |
| `records.py` (new) | the shared types and every derived function of §2.3 | decisions 17, 23; loop.md §2 | 0, lead |
| `specialize.py` (changed) | `analyse()`: the sequence `S` for one call | decisions 16, 23; loop.md §2, §7, §8 | A1, A2 |
| `values.py` (changed) | the `run` mark; results in `known` | loop.md §2 | A1 |
| `catalog.py` (changed) | sockets, database statements, handle methods; how a pinned result is replayed; what the engine may read | loop.md §4, §7, §8, §9 | A1 |
| `vocab.py` (changed) | classes `socket` and `unknown`; new operations of `net` and `db`; the `clash` families | decisions 8, 16 | A1 |
| `runtime_classes.py` (changed) | class blocks for the new classes; the attribute `via` | loop.md §11 | A1 |
| `judge.py` (new) | the verdict on one record; the candidate permit | decision 19; loop.md §3.2 | A1 |
| `answer.py` (new) | the question; the answerers | decision 20; loop.md §3.1 | A1 |
| `session.py` (new) | the single session's permits, lines, classes; their removal | decisions 19, 21, 22; loop.md §6 | A1 |
| `decide.py` (new) | the decision plane (§2.10): `decide`, the ordering policy, the budget of questions (removed on 2026-12-18), `refused` | decisions 18, 29, 37; R1-R3 | A2 |
| `loop.py` (new) | the message passing between the planes: `settle`, `reached`, `result` | decision 37; loop.md §3 | A2 |
| `twin.py` (new) | the twin of a function | loop.md §1 (stops) | A2 |
| `execute.py` (new) | the execution plane (§2.10): `gate`, `fetch`, the pins, refusing after `refuse` | decisions 24, 37; R5-R7; loop.md §4 | A2 |
| `handles.py` (new) | naming a handle opened before the call | decision 10; loop.md §8 | A2 |
| `loop_executor.py` (new) | `LoopHostExecutor`, `secure_loop()`: the loop inside `ToolNode` | loop.md §1, §3.2, §6 | A3 |
| `examples/loop_tools.py` (new) | E1-E7 as real tools | loop-examples.md | A3 |
| `domain.py` (new) | domain classes from the code | decisions 11, 25; loop.md §11 | B |
| `programs.py` (new) | stepping a program with seccomp; warm runs under Landlock | loop.md §10 | B |
| `scripts.py` (new) | reading, pinning and analysing scripts | decision 3; loop.md §10 | B |
| `failure_analysis.py` (new) | the audit-hook monitor as an optional report | decision 16 | B |

Public interfaces (signatures; types are in §5):

```python
# specialize.py
def analyse(fn, args: Mapping[str, object], known: Mapping[Where, Result], *,
            name: str | None = None) -> Analysis: ...

# judge.py
class Judge:
    def __init__(self, *, base_policy: str = "", mac_forbids: str = "", owner: str = "application",
                 executable: str | Path = "cedar") -> None: ...
    def verdict(self, who: Caller, access: Access, permits: str) -> Verdict: ...
    def candidate(self, who: Caller, access: Access, scope: Scope) -> Permit: ...

# answer.py
class Answerer(Protocol):
    def ask(self, question: Question) -> Answer: ...
class StdinAnswerer: ...        # prints, reads standard input, default No
class AlwaysYes: ...            # development and tests (decision 20)
class Scripted: ...             # tests: a fixed set of noes

# session.py
class SessionStore:
    def __init__(self, root: Path | None = None) -> None: ...     # None: a private temporary folder
    def add(self, permit: Permit, line: Line) -> None: ...
    def permits_text(self) -> str: ...
    def lines(self, tool: str | None = None) -> list[Line]: ...
    def classes_text(self) -> str: ...
    def manifest_text(self, tool: str) -> tuple[str, dict[str, str]]: ...   # text and bound variables
    def end(self) -> None: ...                                     # removes everything of the session

# decide.py: the decision plane. It never touches a resource.
class Decisions:
    def __init__(self, judge: Judge, answerer: Answerer, store: SessionStore, options: Options) -> None: ...
    def decide(self, items, known) -> Access | None: ...           # R1-R3; returns the read it wants next; may raise Refused
    def acquired(self, access: Access) -> bool: ...
    refused: bool

# execute.py: the execution plane. Nothing else performs an access.
class Execution:
    known: dict[Where, Result]
    def can_fetch(self, read: Access, items) -> bool: ...          # R6, conditions 3 to 5
    def fetch(self, read: Access) -> Result: ...                   # performs the read now; pinned
    def gate(self, where: Where, live: LiveCall) -> object: ...    # called by the twin at a known place
    # the three entry points the twin calls; bound to one call through a context variable
    def at(self, site, fn, /, *args, **kwargs): ...
    def each(self, site, iterable): ...                            # counts loop passes
    def enter(self, site, fn, /, *args, **kwargs): ...             # a helper function: runs its twin

# twin.py
def twin_of(fn) -> Callable: ...                                   # cached per function

# loop.py: passes the four messages of §2.10
class Loop:
    def __init__(self, analyse, decisions: Decisions, execution: Execution) -> None: ...
    def begin(self, fn, args, who: Caller) -> Analysis: ...        # settle() before the tool runs
    def reached(self, access: Access) -> None: ...                 # execution → decision; may raise Refused
    def result(self, access: Access, result: Result) -> None: ...  # execution → decision
    def outcome(self) -> Outcome: ...

# loop_executor.py
def secure_loop(tools, *, policy: str = "", answerer: Answerer | None = None, store: SessionStore | None = None,
                **options) -> tuple[SecurityConfig, LoopHostExecutor]: ...
```

## 5. Shared types, written by the lead first

`records.py`, with `tests/test_records.py` and `tests/loop_fixtures.py`. No
agent starts before these exist and pass.

```python
RUN = "run"                                   # the mark for a value only the running tool has

@dataclass(frozen=True)
class Site:                                   # one node of the tool's syntax tree (D8)
    file: str; line: int; col: int; end_line: int; end_col: int

@dataclass(frozen=True)
class Where:
    site: Site
    via: tuple[Site, ...] = ()                # the call sites that led into a helper function
    item: tuple[int, ...] = ()                # loop passes, outermost first; -1 means "every item"
    # str(): "cleanup.py:7, item 2"

@dataclass(frozen=True)
class Expr:
    text: str                                 # as shown in a question
    value: object = MISSING                   # set when the analysis has it
    reads: frozenset = frozenset()            # of Where, or RUN

@dataclass(frozen=True)
class Cond:   where: Where; test: Expr
@dataclass(frozen=True)
class After:  access: Where
Req = tuple[Cond, object] | After

@dataclass(frozen=True)
class Access: where: Where; action: str; resource: Expr; context: Expr | None; when: frozenset[Req]
@dataclass(frozen=True)
class Exit:   where: Where; when: frozenset[tuple[Cond, object]]

@dataclass(frozen=True)
class Result: value: object = None; failure: BaseException | None = None

@dataclass(frozen=True)
class Analysis:
    items: tuple[Access | Cond | Exit, ...]   # S, in program order
    places: Mapping[tuple[Site, tuple[Site, ...]], Place]   # which sites are stops on this call, and of what kind
    notes: tuple[str, ...] = ()

class Verdict(Enum): ALLOW; NO_PERMIT; FORBID; UNNAMEABLE     # each carries slangGraph's reason
@dataclass(frozen=True)
class Scope:    kind: Literal["exact", "under"]; text: str; why: str = ""
@dataclass(frozen=True)
class Question: who: Caller; tool: str; access: Access; scopes: tuple[Scope, ...]; detail: str
@dataclass(frozen=True)
class Answer:   yes: bool; scope: Scope | None = None
@dataclass(frozen=True)
class Permit:   user: str; session: str; tool: str; action: str; scope: Scope; where: str   # .cedar() gives the text
@dataclass(frozen=True)
class Line:     tool: str; cls: str; op: str; obj: str; where: str
@dataclass(frozen=True)
class Caller:   user: str; roles: frozenset[str]; session: str
```

Notes:
- The access record still has exactly five fields.
- `Result.value` is a **snapshot**: what the analysis may safely compute with.
  For a read it is the content. For a database statement it is the row count.
  For a program it is the exit code. The analysis never calls a method on a
  live object. The catalogue says what the snapshot of each call is (§6).
- `Verdict.UNNAMEABLE` is for a name slangGraph cannot carry at all, such as
  one containing `}`
  ([object_policy.py:1607-1609](../../../libs/prebuilt/langgraph/prebuilt/security/object_policy.py#L1607)).
  It refuses the call with that reason, and is not shown as a forbid.

Derived functions, all pure, all in `records.py`:

```python
def reads_of(access, items) -> frozenset          # needs(a), §2.3
def waits(access, items) -> frozenset
def hops(access, items, known, at: Where | None = None) -> int
def ready(access, items, known, at=None) -> bool
def is_read(action: str) -> bool
def clash(earlier: Access, read: Access) -> bool
def may_read_ahead(read, items, known, acquired: Callable[[Access], bool]) -> bool      # R6
def released(access, items, known) -> bool                                               # R5
def group(access, items) -> tuple[Access, ...]    # the accesses asked in one question (loop.md §2, rule 2)
```

`clash(b, r)` is true when the earlier access `b` may change what the read `r`
reads. It is true when `b` is a write and any of these holds:
- `b` is `unknown::call`, `unknown::code` or `code::exec`;
- `b` is `proc::exec` and `r` is not an `env` read (a child process cannot
  change this process's environment);
- `b` and `r` are in the same family (`file` and `db` are one family, because
  a database is named like a file), and either `b`'s resource is not known
  yet, or one of the two names is the other or lies inside it.

`tests/loop_fixtures.py` holds the records of E1-E7 in this form, ported from
[examples.py](../experiments/loop_dryrun/examples.py). `tests/test_records.py`
checks the `waits` and `hops` columns of loop-examples.md against them, and
the properties of §2.3.

## 6. The analysis

Owner: `specialize.py`, with `catalog.py`, `vocab.py`, `values.py`.

### 6.1 Domain classes first (decision 25; loop.md §11)

`domain.identify(fn)` runs once per tool, before any call is analysed, and
returns zero or more domain classes:

```
⟨name, operations, object kind, carrier, format, operation field, object field⟩
```

- For example 05 the target is `⟨pump, {inspect start stop set_flow calibrate},
  device, net::send on the adapter's socket, JSON line, "operation",
  "device_id"⟩`, from `OPERATIONS`
  ([05_custom_class_quickstart.py:35](../../05_custom_class_quickstart.py#L35)),
  the check at line 139, the message at lines 148-157, and the class name
  `PumpSocketAdapter` (line 126).
- `analyse()` receives these. When a record carries a message in a known
  format, it parses the message of this call and adds the domain access, with
  the basic accesses under it.
- It is best effort. If it finds nothing, or the names in prose disagree with
  the message, the basic accesses are asked about as they are.
- Until Phase B, `identify` returns nothing. Phase A is built so that a domain
  access is just one more record; no interface changes later.

### 6.2 From today's plan to records

| Today | Where | Becomes |
| --- | --- | --- |
| a node, of kind known, pivot, blind or opaque ([plan.py:74-82](../plan.py#L74)) | [specialize.py:1146-1164](../specialize.py#L1146) | an `Access`. The kind is derived: blind means the resource has `reads`; pivot means another record needs it. |
| `guard`: the accesses a branch depends on, without the test or its value ([plan.py:58](../plan.py#L58)) | set at [specialize.py:352-353](../specialize.py#L352) | a `Cond` emitted at the `if`; the two forks carry `c = true` and `c = false` |
| `exit_guard`, and the join rules ([specialize.py:1649-1678](../specialize.py#L1649)) | `s_Return`, `s_Raise`, `s_Assert` ([272-302](../specialize.py#L250)) | an `Exit` for the tool function; for a helper, `break` and `continue`, the opposite condition on what follows |
| `ON_ERROR` guard for a handler | [specialize.py:422](../specialize.py#L422) | a `Cond` "the body raised", with the body's accesses as `reads` |
| `obj_deps` ([plan.py:57](../plan.py#L57)) | [specialize.py:1132-1141](../specialize.py#L1132) | `resource.reads` |
| `preds` and the hop count by distance ([plan.py:186-210](../plan.py#L186)) | | gone: order is the sequence; hops is §2.3 |
| `repeated` ([plan.py:60](../plan.py#L60)) | `loop_once`, [389-406](../specialize.py#L362) | a record with `item = -1`, one for every pass |
| an unmodelled call ("opaque call") | [specialize.py:1197-1201](../specialize.py#L1197), called at 963 and 1076 | an `Access` `unknown::call`; resource is the function's full name; context is its arguments |
| a gap | [specialize.py:1203-1207](../specialize.py#L1203) | an `Access` `unknown::code`; resource is `file:lines` (D7) |
| `resolved`, keyed by resource, for file and env reads only | [specialize.py:152](../specialize.py#L152), used at 1001 and 1211 | `known`, keyed by `Where`, for any result |
| no `match` statement (it is a gap) | [specialize.py:203-214](../specialize.py#L203) | `s_Match`: one `Cond` on the subject |
| the executor refuses a plan that is not `settled`, and never looks at `complete` | [executor.py:309](../executor.py#L309), [plan.py:170-183](../plan.py#L170) | the loop: nothing is refused for being unknown; it is asked |

The walker keeps emitting the old `Plan` too (D9). `specialize()` is
unchanged for its callers; `analyse()` returns the new `Analysis` from the
same walk.

After an `unknown::code` region, the values it may have changed are marked
`run`. The records that use them are completed at their stops.

### 6.3 The specific cases

- **`unknown::call`** (loop.md §7). Steps 1 to 4 of loop.md §7 stay: look up
  by identity, walk Python source, the table of C functions, the imports of
  an extension. What is left becomes the record. It is a write for ordering,
  it clashes with every later read, and its return value is marked with its
  own `where`, so what depends on it waits for it.
- **Read-only opens** (the user, 2026-12-08). `open(p)` in a read mode is a
  `file::read` record at the `open`, as the analyzer places it today
  ([specialize.py:1146-1164](../specialize.py#L1146)). Reads through the
  handle belong to it. This replaces loop.md §2's rule "a read-only open sits
  at its first use" for Python tools: no stand-in, and no tracking of first
  uses along each path. A write-mode open sits at the `open` too.
- **Relative paths and the current folder** (the user, 2026-12-08). The name
  asked about and stored is always absolute and canonical. A relative path is
  resolved against the folder the tool will be in **at that line**, not the
  folder at analysis time.
  - Today `normalize_object` uses the process's folder when the analysis runs
    ([vocab.py:139](../vocab.py#L139)), and `os.chdir` is not in the
    catalogue at all. That is the relative-path defect of DESIGN.md §7.
  - The walker keeps the current folder as one more value in its state.
    `os.chdir(x)` sets it. `normalize_object` takes it as an argument.
  - If the folder is not known yet (it comes from a read, or an
    `unknown::call` ran, which may have changed it), every relative resource
    after it reads that access, so its question waits, like any other
    dependency.
  - The tool's arguments are **not** rewritten. The tool receives what the
    caller passed; only the name in the record is made absolute. Rewriting an
    argument would change what the tool does with it, for example what it
    prints or stores.
- **Loops over results.** A loop over a value not yet known emits one record
  with `item = -1` whose resource reads that value. When the value is in
  `known`, the next analysis unrolls it into one record per item
  ([specialize.py:340-354](../specialize.py#L340)). Past 64 items
  ([specialize.py:54](../specialize.py#L54)) the record stays a template, and
  each pass is decided at its stop.
- **Sockets** (loop.md §9). Today only `socket.create_connection` is known
  ([catalog.py:762](../catalog.py#L762)). Add:
  - `socket.socket(family, type)`: `socket::create`, resource `unix/stream`
    and so on;
  - `connect`, `bind`, `sendto`: `net::connect`, `net::listen`, `net::send`,
    each `after` the create;
  - `send`, `sendall`: `net::send`, `after` the connect, bytes as context;
  - `recv`: `net::recv`, `after` the connect; never read ahead (R6);
  - `group()` puts a stream or datagram create, its connect and its sends in
    one question. Raw, packet and netlink creates are asked alone.
- **Database statements** (loop.md §8). `execute` is today a method that
  returns the handle and records nothing
  ([catalog.py:881](../catalog.py#L881)). It becomes `db::read` for a `SELECT`
  and `db::write` otherwise, `after` the connect, with the statement as
  context and the row count as snapshot. Splitting a statement into table
  operations with SQLite's authorizer is Phase B.
- **Handles opened before the call** (loop.md §8). When the walker meets a
  file, socket or connection object that it did not see opened (an argument,
  a global, a closure variable), `handles.name_of(obj)` names the resource
  without touching it: `/proc/self/fd/N`, `getpeername()`, `PRAGMA
  database_list`. Each operation through it is a record with no `after`.
  This fixes the defect of DESIGN.md §7 where a write through a log file
  opened at import ran with no question.
- **Scope of a yes** (the user, 2026-12-08). A yes covers the exact object.
  A folder is an object like a file: a yes to `mkdir /srv/out/new` or to
  listing `/srv/data` covers that one folder, not what is inside it. The
  wider scope of loop.md §5, a whole folder offered from the code's
  expression, is not built in Phase A; the `Scope` type leaves room for it.

### 6.4 What the catalogue must say for each call

Each entry gains three optional parts. The lead fixes their signatures in
Phase 0.

| Part | Meaning | Example |
| --- | --- | --- |
| `snapshot(result)` | what goes into `known` when the tool performs the call | a cursor gives its `rowcount` |
| `read(resource)` | how the engine performs this read itself (R6) | read the bytes of a regular file, up to a size limit |
| `replay(pinned, args)` | what the call returns when its result is pinned | `open(p, encoding=...)` gives a real file object over a private copy |

A read with no `read` and `replay` is never done ahead. The tool does it, and
whatever waits on it is asked at a stop. Phase A covers `open` in read modes,
the `Path` readers, `os.environ` and `os.getenv`, `os.listdir`, and the
`os.path` existence checks. The last one removes the expected failure
`test_toggle_flag_can_be_unfurled`.

## 7. Stops for Python tools

A stop must do three things at a known place and nothing anywhere else: wait
for an answer, hand a pinned value, and hold a write until the code before it
has run. (The fourth, handing a stand-in, is no longer needed for Python
tools; see §2.8.)

### 7.1 Four ways compared

| Way | How | Wait | Pin | Only at known places | Verdict |
| --- | --- | --- | --- | --- | --- |
| A. rewrite the call sites | compile a twin of the tool from its syntax tree; each call site calls the loop first | yes | yes | yes, by construction | **recommended** |
| B. wrap the callables | replace `builtins.open`, `os.remove`, ... for the length of the call | yes | yes | no: it catches every caller in the process, including library code and other threads. Methods of built-in types (`file.write`, `connection.execute`, `socket.connect`) cannot be replaced at all. | rejected |
| C. `sys.monitoring` call events | register for the calls made by the tool's code objects | yes | **no** | yes | rejected: probe 4 shows the callback's return value is ignored |
| D. seccomp around the tool | hold system calls | yes | partly | no: the kernel does not know the tool's places | this is failure analysis, and how programs are stepped (§10) |

B with a filter on the calling frame would respect "only at known places",
but it still cannot reach methods of built-in types, and it changes
process-wide names.

### 7.2 The twin (way A)

- `twin_of(fn)` parses the function's source the way the analysis does (the
  same cache, [specialize.py:1222-1243](../specialize.py#L1222)), so a site
  means the same node to both.
- In the twin, every call `f(a, b)` in the tool's own code becomes
  `__unfurl__.at(SITE, f, a, b)`. Every `x[k]` that is read becomes the same
  with `operator.getitem`; this is how `os.environ["X"]` gets a stop. The
  callee and the arguments are evaluated in the original order.
- `at` looks the site up in the `places` of the current call. **A site that is
  not a place is passed through untouched**: `at` calls `f(a, b)` and returns.
  So the twin is compiled once per function, and each call only brings its
  own table.
- A loop that contains a place gets `__unfurl__.each(SITE, iterable)` around
  its iterable, which counts passes. That gives the `item` of `Where` exactly.
- A call to a helper function the analysis walked becomes
  `__unfurl__.enter(SITE, helper, ...)`, which runs the helper's twin and
  records the site in `via`.
- The current call is found through a context variable. With no call in
  progress, everything passes through.
- The twin keeps the tool's globals and closure cells, so `global` and
  `nonlocal` behave as before. Errors report the original file and line.
- A tool with its own decorators is run as written. For the length of the
  call, the inner function's code is replaced by the twin's code, under a
  lock (probe 5). If that is not possible, the decorated tool is one
  `unknown::code` record.
- Before use, `twin_of` checks that the source still matches the loaded
  function. If the file changed after import, the tool is one `unknown::code`
  record.

Probes 3 and 5 ran this on a tool with a closure, a module global and a
decorator: the pinned values arrived, the write and the delete ran once and in
order, a refusal was not caught by `except Exception`, and the traceback named
the original line.

### 7.3 What a stop does

`at` builds the access from the real call: it applies the catalogue entry of
the real function to the real arguments, the same code the analysis uses
([catalog.py:954-967](../catalog.py#L954)). Then `Execution.gate`:

| Case | The stop |
| --- | --- |
| the call was refused earlier | raises `Refused` (§2.7) |
| the record's result is pinned | returns `replay(pinned, args)`, or raises the pinned failure (R7) |
| the access is acquired | lets the call go on; records the result |
| the access is not acquired | waits: `settle()` decides it, asking on standard input if needed; then as above, or `Refused` |
| the real access differs from the forecast | logs the difference; treats the real one as not acquired (D6) |

After a write returns, if a record that is not acquired waits on it, the loop
calls `settle()` before returning to the tool (D5).

**A pinned file** is a real file object, of the type and mode the tool asked
for, over a private in-memory copy
(`os.memfd_create`), carrying the original name (probes 3 and 6).

**Holding a write** needs no code beyond the above: see R5 in §2.5. The stop
also notes when a write is reached while an earlier record of `S` is neither
performed nor pruned. That means the forecast order was wrong; it is logged
for failure analysis, and the tool's order stands.

## 8. Plugging into slangGraph

### 8.1 The path of one call

`ToolNode` hands a call to the host executor
([tool_node.py:1612-1614](../../../libs/prebuilt/langgraph/prebuilt/tool_node.py#L1612)).
The executor must have `validate_tools`, `invoke`, `ainvoke` and
`confirm_termination`
([execution.py:63-90](../../../libs/prebuilt/langgraph/prebuilt/security/execution.py#L63)).
`LoopHostExecutor.invoke(principal, call, constraints)` does this:

1. Nothing is done about the session: there is one, the life of the engine
   (the user, 2026-12-08). `principal.session_id` is written on each permit
   as a label and is never compared.
2. `loop.begin(fn, args, who)`: `settle()` before the tool runs. A refusal
   raises `HostExecutionDenied("unfurl:refused:<where>")`; `ToolNode` turns
   that into "Access denied by security: ..."
   ([tool_node.py:1691-1694](../../../libs/prebuilt/langgraph/prebuilt/tool_node.py#L1691)).
3. Build the manifest of **this call's own** acquired records, as `need` lines
   with bound variables, and the owner's ceiling from the same records
   ([runtime_classes.py:48-65](../runtime_classes.py#L48)).
4. Hand them to slangGraph's `ObjectPolicyHostExecutor`
   ([object_policy.py:768](../../../libs/prebuilt/langgraph/prebuilt/security/object_policy.py#L768))
   with the caller policy = the given base policy + the session's permits. It
   authorizes the whole call once more and issues the grant. Every line
   passes, because each was acquired one by one.
5. Its dispatcher runs the twin. Each known place calls the execution
   plane's `gate`. A record decided at
   a stop gets its own grant from the same authorizer; these are kept in the
   call's report beside the first grant.
6. The receipt lists the lines of the first grant, as slangGraph requires
   ([object_policy.py:913-920](../../../libs/prebuilt/langgraph/prebuilt/security/object_policy.py#L913)).

This uses `ObjectPolicyHostExecutor` through its public interface, which the
course staff prefer ([staff-answers.md](../../notes/staff-answers.md), answer
4). It also keeps slangGraph's artifacts (schema, policies, requests) for
every decision, which the handout asks for.

An async tool runs in a worker thread, as today
([executor.py:138-140](../executor.py#L138)), so waiting on standard input
does not block the event loop. A coroutine tool is Phase A3, tested, not
assumed.

### 8.2 Per record, not per call

`CedarObjectAuthorizer.authorize` decides a whole manifest and raises at the
first failing `need` line
([object_policy.py:622-655](../../../libs/prebuilt/langgraph/prebuilt/security/object_policy.py#L622)).
The loop needs a verdict per record, and the records of a call are not all
known at once. So the judge calls it **once per record**, with a manifest of
that one line, and reads the outcome:

| Outcome of `authorize` | Verdict |
| --- | --- |
| the line is kept | `allow` |
| `dac:envelope:...` (line 644) | no permit matched: go to the second probe |
| `mac:forbid:...` (line 653) | `forbid` |
| `invalid_object:...` | `unnameable` |

The check order is owner, caller, forbids. A record with no permit fails at
the caller's check, so the forbids are never reached. The **second probe**
asks again with the caller policy plus the candidate permit, the one a yes
would add:
- kept: the verdict is `no permit`, and the question is asked;
- `mac:forbid`: the verdict is `forbid`. The call is refused with no question,
  as loop.md §3.2 requires.

The second probe also proves, before the question is asked, that slangGraph
accepts the permit that a yes would store.

Verdicts are cached per call by (permits, action, resource). Probe 2 measured
about 0.07 s per verdict.

### 8.3 A session with no permits yet

`CedarPolicySet` refuses an empty caller policy
([object_policy.py:466](../../../libs/prebuilt/langgraph/prebuilt/security/object_policy.py#L466),
[1500-1503](../../../libs/prebuilt/langgraph/prebuilt/security/object_policy.py#L1500)).
The judge never builds one:
- with no permits, the first probe is skipped: nothing can match;
- the second probe always has at least the candidate permit.

Probe 2 ran this: an empty session gave `no permit` for an ordinary file and
`mac:forbid` for a forbidden one, both through slangGraph's own authorizer.

At step 4 of §8.1 the policy must be non-empty too. And slangGraph requires a
caller-side `call` permit when a call has no resource lines
([object_policy.py:604-612](../../../libs/prebuilt/langgraph/prebuilt/security/object_policy.py#L604);
probe 2 got `dac:envelope_call`). A call can reach step 4 with no lines: it
touches nothing, or everything it touches is decided at a stop. So the engine
adds a `call` permit for this user and tool to the session, marked
`@unfurl("call")` (D4). Forbids on `call` still apply.

### 8.4 What the receipt means

The generated classes stay `enforced_by framework`
([runtime_classes.py:21-22](../runtime_classes.py#L21)), and the loop reports
itself as the enforcer, as the monitor does today
([executor.py:203-220](../executor.py#L203)). What that covers: the stops, at
the places the analysis found. It does not cover a place the analysis missed
(decision 16). The receipt's digest names the mechanism `unfurl-loop`, so a
reviewer can tell.

### 8.5 What Cedar cannot see

slangGraph's request carries only the tool and `need`/`want` as context
([object_policy.py:1404-1424](../../../libs/prebuilt/langgraph/prebuilt/security/object_policy.py#L1404)).
So a record's `context` (the data written, a statement) is shown in the
question and kept in the permit's annotations, but a policy cannot test it.
What a policy must test is given as a resource attribute, the way `source` is
today. Phase B adds `via` for domain classes that way.

## 9. Storage for the single session

`SessionStore` keeps one folder for the current session:

| File | Holds | Form |
| --- | --- | --- |
| `permits.cedar` | one permit per yes, and the `call` permits | Cedar text, as in loop.md §3.2, with `@unfurl`, `@session`, `@where`, and `@scope` when wider than exact |
| `lines.jsonl` | one line per yes: tool, class, operation, object, where | fields; rendered to a tool block on request |
| `classes.slp` | the class blocks in use: the basic classes, `unknown`, `socket`, domain classes | slangGraph text |
| `log.jsonl` | every question, answer and verdict, with its reason | evidence for the handout's "explainability" |

Rules:
- There is one folder, for the one session. A permit still names its user.
- By default the root is a private temporary folder (mode 0700). A root can be
  given to inspect the files.
- `end()` removes the folder. It is called when the executor is closed and
  at process exit, and by tests that need a fresh start. slangGraph has no
  session-end event (§16).
- `manifest_text(tool)` renders the stored lines for a reviewer, and for
  Landlock (§10). It is **never** given to slangGraph as the manifest of a
  later call: each call is authorized on its own lines (§8.1, step 3). So the
  `summarize` problem of loop-examples.md §9, a kept line refusing a call that
  does not use it, cannot occur.
- Every value put into Cedar text is escaped, and the permit is validated by
  the second probe before it is stored (§15).

## 10. Programs (Phase B)

A compiled program has no source to analyse. Stepping is the analysis.

- **Stepping.** `programs.step(argv, env, loop)` generalizes
  [binary_step.py](../experiments/loop_dryrun/binary_step.py), on top of
  [seccomp_kit.py](../experiments/kernel_boundary/seccomp_kit.py). Each held
  system call that names a resource becomes a record
  `⟨program: call #n, action, resource, context, always⟩` and goes to
  the execution plane's `gate`. It is ready when it appears. R5 is the supervisor's
  "continue".
- **Open by the supervisor.** For an `open`, the supervisor opens the file
  itself and gives the program the descriptor, so the path that was checked is
  the path that is opened. The experiment's "continue" lets the kernel read
  the path a second time from the program's memory.
- **The base policy for the loader.** A fixed, reviewed list of read-only
  prefixes that are never asked about: `/etc/ld.so.cache`, the system library
  folders ([binary_step.py:36](../experiments/loop_dryrun/binary_step.py#L36)).
  It is stored as a Cedar permit set marked `@unfurl("base")`, so it is
  visible and can be edited. `ls` makes 14 such calls before it touches its
  argument.
- **The environment, decided at exec.** The program starts with an empty
  environment. The variable names found in the binary's strings, that the
  tool's environment has, become `env::read` records asked before the start
  ([binary_step.py:138-146](../experiments/loop_dryrun/binary_step.py#L138)).
- **Stand-in and swap.** As E2b: a read-only open gets `/dev/null`; the first
  `read` is held and decided; the real file is put at the same number. This
  is kept for programs: it already works, and it is the only way a program's
  question can be put off (the user's `DEBUG` example). It is a switch.
- **The call list.** The experiment holds 25 system calls and lets the rest
  pass. The engine must refuse what it does not know; that list is written in
  Phase B. `openat2` is watched but not decoded
  (`seccomp_kit.describe`); fix it first.
- **Scripts.** `scripts.py`: the `file::read` of the script is a record like
  any other (decision 3). Once read ahead, the content is pinned; Python is
  walked by `analyse`, shell by a small parser for simple commands and
  redirections. The interpreter is started on the pinned copy. Anything the
  parser cannot read is `unknown::code`. E7 is the test.
- **Warm runs under Landlock.** When Cedar allows every record of a program
  that was stepped before in this session, it can run without stepping, under
  Landlock rules made from the session's lines. slangGraph's
  `LandlockSandboxExecutor`
  ([landlock.py:162](../../../libs/prebuilt/langgraph/prebuilt/security/landlock.py#L162))
  takes tool profiles, not per-call grants, and nothing connects the two
  today. Phase B first tries to produce a profile from the stored lines; if
  that does not fit, `programs.py` applies Landlock to the child itself.
  Landlock can only refuse, not ask, so a refusal there falls back to
  stepping.
- **Without seccomp**, a program is one `proc::exec` record, asked as a whole.
  Phase A does exactly this for every program.

### 10.1 Phase C: windows of held calls

Status: decided by the user on 2026-12-08 (decision 36), from their idea
"create and hold access records up to some transaction length ... and then
ask". It revises decision 12 for programs, inside one window (see "What it
costs" below). Probe 7 ran the core of it.

**The problem it solves.** A stepped program (above) is asked about one access
at a time, each when the program reaches it. So a no can come after earlier
writes, and the ordering of §2 does nothing for programs.

**The idea: do not perform a held call until the program needs something real
from outside.** This is decision 7 ("an access is deferred until its result is
first used"), applied at the system-call boundary. The program runs natively;
only its system calls are interpreted, lazily.

- A held call that can be put off gets a **promise**: a result the program can
  go on with, while nothing happens outside.
- The held calls collect in a **window**. Each is an access record, ready when
  it appears.
- The window **ends** when the program needs a real value, at a limit, or at
  exit. Then the loop does what §2.6 does: check every record with Cedar, ask
  the missing ones in program order, and only then perform them, in program
  order (R5).
- A no means nothing of this window is performed, and the program is ended.

**One window is one hop.** Hops count the real values that must arrive before
a question can be asked (§2.3). A window is the stretch of a program between
two such values. So lazy system calls recover, for a program without source,
the structure the analysis gets from source: the questions of a hop are asked
together, before any of that hop's writes.

What gets a promise, and what ends the window:

| Held call | Promise | When the window ends |
| --- | --- | --- |
| open for reading | a placeholder (as E2b) | performed at its first read: the real file is put at the same number |
| open for writing (create, truncate, append) | a private in-memory file; the program's writes go into it | the real open is performed, the buffered bytes are written, the real file is put at the same number |
| connect, and the sends after it | a private socket; the bytes are kept | the real connect and sends are performed. The whole request is known **before** anything is sent. |
| everything else that names a resource: delete, rename, `mkdir`, `chmod`, exec, `kill`, an open for both reading and writing | none | it ends the window, and joins it as its last record |

The window ends at the first of:
- a read of real data: the first read on a placeholder, a `recv`, a `stat`;
- a call with no promise (last row);
- a call that could be changed by a held one (the `clash` rule of §5), or any
  call on a held handle other than a write or send;
- the limit: a number of records, or of buffered bytes (the user's
  "transaction length");
- the program's exit.

Probe 7, a small copy program that opens its output first, writes a header,
then opens and reads its input:

```
held    open out.txt for writing -> a private buffer; out.txt exists: False
held    open in.txt for reading -> placeholder
window ends: the program needs real data (first read). Held: write out.txt, read in.txt
ask     file::write out.txt -> yes
ask     file::read in.txt -> yes
perform file::write out.txt: created for real, 7 buffered bytes written
perform file::read in.txt: real file opened
end. out.txt: 'header\nbody of in.txt\n'
```

With a no to `out.txt`, the file is never created. Plain stepping would have
created and truncated it before the second question.

**Classes from a window.**
- Basic classes come from a fixed table of system calls, the program-side
  catalogue: `openat` for writing is `file::write`, `connect` is
  `net::connect`, and so on (`seccomp_kit.describe` is the start of it).
- A domain class comes from the bytes held in the window, as in loop.md §11:
  parse the message in a known format (a line, JSON, SQL, HTTP), find the
  operation and the object. For a program there are no docstrings; the words
  come from the program's own strings.
- A language model may be asked to **name** the class and the operation and to
  write the explanation, from those strings and the parsed message. It decides
  nothing. The permit is bound to the parsed bytes (decision 11: "the bytes
  sent are checked"), and the question shows the basic access beside the
  suggested meaning. Note that the plan's domain step for Python tools (§6.1)
  uses no model: it reads names, annotations and constants from the code.
- Sending a program's strings or a message to a model outside the machine
  discloses them. It must be switched on by the user, and off by default.

**What it costs.**
1. **A promise is an assumed success.** A held open for writing is promised to
   work. If the real open then fails, the program has already run on. It
   cannot be told afterwards, so it is ended, and the failure is reported. A
   failure the program would have handled becomes an abort. This is why only
   opens for writing and connects get a promise: calls whose failure programs
   often handle (`mkdir` on an existing folder, deleting a missing file) are
   performed for real.
2. **It revises decision 12 inside a window.** Decision 12 says nothing is
   staged, after the user's objection of 2026-12-07: "what if there is a
   database write and my next step depends on its success?" A window respects
   that objection: the moment the program needs a real value, such as a reply
   or a row count, the window ends and the held calls are performed for real
   first. What is new is that a write waits, unperformed, until then.
3. **The order of writes is still a prefix of the plain program's** (§2.8):
   held calls are performed in program order and stop at the first that
   fails. What differs from the plain program is point 1.
4. **A held handle is not the real one yet.** `fstat` on it would show the
   private file. That is why any call on a held handle other than a write or
   send ends the window.

**Not proposed: interpreting the instructions** (emulation, or symbolic
execution of the binary). It would forecast further, but it is large, slow,
and wrong in ways that are hard to see. The window gets most of the benefit
with the stepping that Phase B builds anyway.

Prior work, from memory and not checked today; a search is owed before
anything here is called new: Speculator (Nightingale, Chen, Flinn, SOSP
2005), "Rethink the Sync" (Nightingale et al., OSDI 2006: output is held
until the state it depends on is safe), and TxOS (Porter et al., SOSP 2009:
transactions over system calls). The setting here differs in what ends the
hold: a permission question, not durability.

## 11. Phases and agents

Rules for every phase:
- at most three Sonnet agents at once, on disjoint files;
- each agent gets a self-contained brief: this plan's section numbers, the
  files it owns, the files it may read, and the tests it must pass;
- each agent ends with a report: what it did, what it could not do, every
  test's result;
- the lead reads every report and every diff, runs the whole suite, and
  writes the result in [DEVLOG.md](../DEVLOG.md) before the next phase;
- the old suite (450 tests) must still pass after every phase;
- every design decision that comes up goes back to the lead.

Test command, from the repository root:
`PYTHONPATH=workspace .uv-venv/bin/python -m unittest discover -s workspace/unfurl/tests -t workspace`

### Phase 0: the lead alone

| Deliverable | Done when |
| --- | --- |
| `records.py` (§5) | `tests/test_records.py` passes: the `waits` and `hops` columns of every example; `clash`; `may_read_ahead`; `released` |
| `tests/loop_fixtures.py`: E1-E7 as records, with a table of results standing in for the disk | used by `test_records.py` |
| the catalogue entry's three new parts, as signatures (§6.4) | reviewed against three entries: `open`, `os.environ.get`, `Connection.execute` |
| the six probes of §16 as `tests/test_mechanisms.py` | pass |
| the user's answers of §14 | done on 2026-12-08: DESIGN.md §4.0, decisions 27-37 |

### Phase A1: the three foundations

| Agent | Owns | Reads | Delivers | Tests | Done when |
| --- | --- | --- | --- | --- | --- |
| A1 analysis core | `specialize.py`, `values.py`, `tests/test_analyse.py`, `tests/test_specialize.py` | `records.py`, §2.1-§2.3, §6.2 | `analyse()` returning `S`: accesses, conditions with values, exits, `Where` with `via` and `item`, `known` by record, `unknown::call`, `unknown::code`, `match`, `try` conditions. `specialize()` unchanged. | for each of E1, E3-E6 written as a real function: `analyse()` equals the fixture; after each result is added to `known`, the pruned set equals §2.3's definition | old `test_specialize.py` still passes; new tests pass |
| A2 judge, answers, session | `judge.py`, `answer.py`, `session.py`, their three test files | `records.py`, §8.2, §8.3, §9, probe 2 | the two-probe verdict; the candidate permit, for the exact object; the three answerers; the store and its removal | the four verdicts on real Cedar; an empty session; a forbidden file is never asked; names with quotes, spaces and `*`; a name with `}` is `unnameable`; `end()` leaves nothing, and the store is empty after it | all pass with the real `cedar` |
| A4 catalogue and classes | `catalog.py`, `vocab.py`, `runtime_classes.py`, their three test files | §6.3, §6.4, loop.md §8, §9 | classes `socket`, `unknown`; `net::send`, `net::recv`; `db::read`, `db::write`; sinks for handle methods; `snapshot`, `read`, `replay` for the Phase A list; class blocks; `os.chdir`, and `normalize_object` taking the current folder | every new entry checked against the real signature, as the existing catalogue tests do; `replay` returns the same type as the real call | old tests pass; new pass |

### Phase A2: the loop and its stops

| Agent | Owns | Reads | Delivers | Tests | Done when |
| --- | --- | --- | --- | --- | --- |
| A3 the decision plane and the loop | `decide.py`, `loop.py`, `tests/test_decide.py`, `tests/test_loop.py` | `records.py`, fixtures, §2.5-§2.7, [algorithm.py](../experiments/loop_dryrun/algorithm.py) | `decide`, the ordering policy as two small replaceable functions, the budget (removed on 2026-12-18), `refuse`; `settle` and the four messages of §2.10 | on the fixtures with a fake analysis and a fake disk: the transcript of every run in loop-examples.md, event for event, with the one E6 difference of §2.9; a scripted no | all pass |
| A5 the execution plane | `twin.py`, `execute.py`, `tests/test_twin.py`, `tests/test_execute.py` | §7, probes 3, 5, 6 | the twin; pass-through for sites that are not places; `each`, `enter`; pin; the code swap for decorated tools; the source check | closures, globals, `nonlocal`, comprehensions, nested helpers, loops, `with`, `try`/`finally`, a decorated tool, an async tool; a twin with an empty table behaves like the original on all 36 example tools | all pass |
| A6 analysis, second part | `specialize.py`, `handles.py`, `tests/test_analyse_handles.py` | A4's catalogue, §6.3 | read-only opens as records at the `open`; handles opened before the call; socket and database records with `after`; loop templates; the current folder in the walker's state (§6.3) | the E1 and E2 fixtures; the `note` tool of DESIGN.md §7 now has a record; example 05's adapter gives create, connect, send, recv with the right `after` | all pass |

A3 needs only `records.py`. A5 needs the catalogue (A4). A6 needs A1 and A4.

### Phase A3: end to end

| Agent | Owns | Reads | Delivers | Tests | Done when |
| --- | --- | --- | --- | --- | --- |
| A7 the executor and the examples | `loop_executor.py`, `examples/loop_tools.py`, `tests/test_loop_examples.py` | §8, [executor.py](../executor.py), loop-examples.md | `LoopHostExecutor`, `secure_loop`; E1-E7 as tools on a temporary folder | §12.1 | every example passes through a real `ToolNode` |
| A8 properties and failures | `tests/test_loop_properties.py`, `tests/test_loop_failures.py` | §2.7, §2.8, loop.md §13 | tests only | §12.2, §12.3 | all pass, or each failure is reported to the lead with a reproduction |
| A9 documents | `docs/*.md` except this file, `experiments/loop_dryrun/build_doc.py` and its template | every report so far | the component documents brought up to date; loop-examples.md generated from the engine's real transcripts; the defect of §2.9 fixed | the generated document's question counts equal the tests' | the lead has read each document |

### Phase B: meaning and programs

| Agent | Owns | Builds from | Done when |
| --- | --- | --- | --- |
| B1 domain classes | `domain.py`, `tests/test_domain.py` | loop.md §11, §6.1 | from example 05's code alone: the class block and the five `map` lines equal the hand-written ones ([05_custom_class_quickstart.py:48-82](../../05_custom_class_quickstart.py#L48)); the question reads "calibrate pump-1, offset 2.5"; a tool whose docstring and message disagree gets basic questions |
| B2 programs | `programs.py`, `tests/test_programs.py` | §10 | E2b's three transcripts through the engine; the supervisor opens files itself; an unknown system call is refused (as built: decided as an `unknown::call`, so the person is asked); a warm run under Landlock; a Landlock refusal falls back to stepping |
| B3 scripts and failure analysis | `scripts.py`, `failure_analysis.py`, their tests | §10; the monitor in its recording mode ([monitor.py:536-544](../monitor.py#L536)) | E7: 7 questions, then 0; the pinned copy runs although the file changed; the report lists an access that a deliberately crippled analysis missed |

### Phase C: later

- Windows of held calls for programs (§10.1, decision 36): one agent,
  `programs.py` and its tests, after Phase B's stepping exists. Done when
  probe 7's two transcripts pass through the engine, a promise that fails ends
  the program with a report, and the pump request of example 05, sent by a
  small compiled client, is asked about as one domain question before
  anything is sent.
- Walking library code, many objects in one call, `stat` and `list` reads,
  who chose it. As in DESIGN.md §9.

## 12. Tests and acceptance

### 12.1 Every example, end to end

Each example runs through a real `ToolNode`, real Cedar, and real files in a
temporary folder (the `/srv/...` paths are placed under it).

| Example | Calls | Questions | Also checked |
| --- | --- | --- | --- |
| E1 | brief; then full | 3; 0 | the first question is the header, at its `open` |
| E2 | `DEBUG=false`; `DEBUG=true`; `DEBUG=true` after `end()` | 2; 0; 2 | `abc.txt` is asked about at its `open` |
| E3 | yes to all; again; a no to the report after `end()` | 5; 0; 5 | all 5 come before the first delete; after the no, both files still exist |
| E4 | first; again; after `end()` | 2; 0; 2 | the question shows the line count |
| E5 | not allowed; allowed | 1; 2 | the program is not started in the first call |
| E6 | in stock; out of stock | 3; 1 | 2 questions before the tool starts; the third after the `UPDATE` returns and before the commit; after the yes, the commit and the order file both happen, in that order; after a no, neither does |
| E7, Phase A | first; again | 2; 0 | the variable, then `/bin/sh` with the script as one program: no script analysis yet |
| E7, Phase B | first; again | 7; 0 | the pinned copy runs |
| E2b, Phase B | false; true; true | 2; 1; 0 | as loop-examples.md |

For each: the stored lines and permits equal those of loop-examples.md, up to
the temporary folder.

The counts differ from loop-examples.md in three places: E1 and E2 ask one
more question in their first call (§2.9, item 5), and E7 reaches its 7
questions only in Phase B, when scripts are read and analysed.

### 12.2 The properties of loop.md §13

| Property | Test |
| --- | --- |
| P1 nothing before permission | each example runs with the audit-hook monitor recording. Every access it sees was acquired before it was performed. |
| P2 no wasted question | with every answer yes and no failure: every asked record is performed. E1, E2, E5: the pruned records are never asked. |
| P3 a no stops at once | a no at each question of each example in turn: no later question, no later access |
| P4 questions before changes | each question that comes after the first write waits on a write, on a read that cannot be done ahead, or on a `run` value. E6's third is the only one in the examples. Since decision 39: on a write, on a read placed after a write, or on a `run` value; E3's report joins E6's third. |
| P5 a warm call asks nothing | the second identical call of every example: 0 questions, same result |
| P6 each change once | every example's effects are counted: one delete per file, one appended line, one `UPDATE` |
| the claim of §2.8 | for every example: the list of writes with the engine equals the list from running the plain tool on a copy of the same folder, with the pinned reads served. Under a no, it is a prefix. |

### 12.3 Failure and refusal

| Case | Expected |
| --- | --- |
| E3, the second file to delete is missing | all 5 questions asked; `a.csv` deleted; the tool raises `FileNotFoundError`; the report is not written |
| E3 with the delete inside `try`/`except` that logs | the log write is a record under "the body raised"; it is asked at a stop after the failed delete |
| E6, the database folder is missing | the connect fails; no `UPDATE`; no file written |
| E4, the file to count is missing | the read ahead fails; the write is never asked; the tool raises at line 4 (since decision 39 the read fails at its stop, as the tool's own call; the rest is the same) |
| E1, the header is missing, either mode | the header is asked about; the tool raises at line 3, as it does alone; no report is written |
| a no at a stop, inside `try`/`finally` whose `finally` deletes a file | the delete does not happen; the call is reported refused |
| a tool that catches everything and carries on after a no | every later stop refuses; the call is reported refused whatever the tool returns |
| `os.chdir("/srv/out")` then `open("report.txt", "w")` | one question, naming `/srv/out/report.txt`; no forecast difference is logged |
| the same, with the folder read from a file | the write's question waits for that read |
| a forbid on one of five records | the call is refused with no question about that record |
| the budget of questions is reached (removed on 2026-12-18) | refused; the permits so far stay |

### 12.4 slangGraph accepts what is stored

For every example, as
[verify_slanggraph.py](../experiments/loop_dryrun/verify_slanggraph.py) does:
- `parse_security_manifest` accepts the rendered manifest and the class
  blocks;
- `CedarObjectAuthorizer.authorize`, given the owner's ceiling and the
  session's permits, keeps every line;
- after `end()` the same call is refused;
- the permit file passes `cedar validate` against the generated schema.

### 12.5 Acceptance

Phase A is done when §12.1 (Phase A rows) to §12.4 pass, the 450 old tests
pass, workspace examples 01-05 still run unmodified, and the demo runs the
seven examples at a terminal with real questions.

## 13. Risks and limitations

| # | Risk or limitation | Tied to | What the plan does |
| --- | --- | --- | --- |
| 1 | **No undo.** A change made before a later no stays. | decision 12 | ask early (R2), so most noes come before any change. Stated. |
| 2 | **One session.** Answers and lines die with the session; a second session at the same time is not supported. | decision 22 | there is one session, the life of the engine. Stated. |
| 3 | **No enforcer.** An access the analysis misses is not checked. | decision 16 | failure analysis reports misses (B3). The claim of §2.8 still holds for it. |
| 4 | **A file that is opened but never read is still asked about** (E1, E2). For stepped programs the stand-in avoids that, and moves a failure to the first read. | §2.8, §10 | the user chose the simpler rule for Python tools. Stated. |
| 5 | **Pinning.** The tool sees what the questions were based on, even if the file changed since. A pinned file's descriptor is a private copy, so `os.fstat` on it differs. | loop.md §4 | stated; the name is kept. |
| 6 | **Outside changes during a call** break assumption A2: a result may differ from the forecast. | §2.8 | D6: the stop decides the real access. |
| 7 | **Threads and tasks** have no single program order. | assumption A1 | starting a thread is an `unknown::call`; stated. |
| 8 | **The twin may not behave like the tool** in some corner: frame inspection, `super()` without arguments, generators. | §7.2 | A5's tests run all 36 example tools through an empty twin; a tool that cannot be rewritten is one `unknown::code`. |
| 9 | **Source and loaded code can differ.** | §7.2 | checked; then `unknown::code`. |
| 10 | **A question asked for nothing** when an earlier access fails. | decision 24, §2.4 | accepted by the decision; P2 is stated for runs without failures. |
| 11 | **Cedar is slow per record**: about 0.07 s, twice for a new record. | §8.2 | a cache; E7 costs about 1 s. Measured again in A2. |
| 12 | **Names slangGraph rejects** (`}`, `@{`) cannot be asked about at all. | DESIGN.md §7 | `unnameable`: refused with the reason. |
| 13 | **Aliases the names do not show**: hard links, two mounts of one folder. | R6.5 | `clash` compares resolved paths only; stated. |
| 14 | **Large or endless reads** cannot be read ahead. | R6.4 | a size limit; then the tool reads, and the questions wait for a stop. |
| 15 | **`context` is not visible to Cedar.** | §8.5 | shown and recorded; attributes where a policy needs it. |
| 16 | **Scripts**: the shell parser is small. | loop.md §10 | what it cannot read is `unknown::code`. |
| 17 | **Programs**: the environment is found from strings; stepping needs Linux x86_64 with seccomp; a stepped program is never asked early. | loop.md §10, §15 | stated; without seccomp a program is asked as a whole. |
| 18 | **Landlock and per-call grants are not connected** in slangGraph. | §10 | B2 tries a profile first, then its own Landlock call. |
| 19 | **Phase A1's analysis agent has the largest task.** | §11 | it is split in two (A1, A6); the fixtures give it an exact target. |
| 20 | **The domain class is best effort.** | decision 25 | on doubt, the basic questions are asked. |

## 14. Questions for the user

### Answered on 2026-12-08

| Question | The user's answer | Effect on the plan |
| --- | --- | --- |
| When is a question that waits on a write asked? | "as per our ordering algorithm ... we may ask this question before program order also, depending on that question's current hop value and waits, when" | R2 stands: a question is asked when its record is ready (hops 0), wherever it sits in the code. In E6 that is right after the `UPDATE` returns. |
| Does asking early skip code? | "if we do a write on line 9 or line 12, and we have asked permission for this line 9/12, then all reads and writes before it should happen" | It is R5. Asking only adds a permit. After a yes the stop returns to the tool, and the tool itself runs lines 7 and 8, the commit included, before it reaches the write on line 9. A test checks this in E6 (§12.1). |
| The session | "let us just assume everything that happens is one session id" | One session, the life of the engine. `principal.session_id` is a label on permits, never compared (§8.1, §9). |
| The `call` permit | "the engine should write" it | D4 stands (§8.3). |

| Read-only opens | "just ask permission the header/open if it makes implementation logic easy" | A read-only open is asked about at the `open`; the tool runs it in order and fails there if the file is missing. No stand-ins for Python tools (§2.8, §6.3). E1 and E2 ask one more question. |
| The scope of a yes | "exact file unless the permission asks for the directory" | The exact object. A folder is an object like a file (§6.3). |
| A stop that sees a different access than the forecast | "yes" to asking about the real one and logging an analysis defect | D6 stands. |
| Relative paths | resolve them as after the `chdir`; "the input arguments should be normalized properly and made absolute paths" | The record's name is absolute and resolved against the folder at that line (§6.3). The arguments the tool receives are not rewritten. |

| Programs without source | agreed to windows of held calls, and that a write may wait unperformed until the window ends | §10.1; decision 36 |
| Two planes | "a decision plane where we check for permissions and an execution plane where code is actually executed and the order for both differs" | §2.10; `decide.py` and `execute.py`; decision 37 |

The decisions are recorded in DESIGN.md §4.0 as 27-37, and loop.md (fourth
version) carries the tuples and the two planes.

One consequence of the first answer, stated so that it is not a surprise: if
the answer to E6's third question is **no**, the tool is stopped on line 6.
The commit on line 7 does not run, so SQLite discards the `UPDATE`. Asking at
line 9 instead would leave the stock reduced with no order file.

### Still open

Nothing needs an answer. One point stays replaceable if the user wants
another rule: the tie-break inside a round (ready questions in program order,
R3) and which read goes ahead first (the one an exit's condition reads, R6).
They are two small functions (decision 18).

## 15. Security review of this plan

Done by hand, because Corridor's `analyzePlan` is not available here.

| Concern | Where | Guidance for the implementation |
| --- | --- | --- |
| Text put into a Cedar policy | `judge.py`, `session.py` | Escape every user, tool, action, selector and annotation value. The dry run escapes only the selector ([algorithm.py:120-127](../experiments/loop_dryrun/algorithm.py#L120)). In a folder scope, escape `*` in the fixed part. Validate each permit through the second probe before storing it. |
| A user or session name used as a file name | `session.py` | no such name is put into a path; the one folder has a generated name |
| Who can read or change the stored permits | `session.py` | folder mode 0700; write a temporary file, then rename |
| A question that lies | `answer.py` | resource names come from files the tool read. Print them with control characters escaped, so a name cannot draw a fake prompt. Cut long data. |
| A yes nobody gave | `answer.py` | the default is no: on an empty line, end of input, or no terminal. `AlwaysYes` is chosen in code, never by an environment variable. |
| The name checked is not the object used | `execute.py`, `programs.py` | the stop names the resource from the real arguments (D6). For programs the supervisor opens the file itself (§10). A symlink swapped between check and use remains possible for in-process writes; stated. |
| Pinned copies of scripts and files | `execute.py`, `scripts.py` | in-memory descriptors, not files in a shared folder |
| Running code built from source | `twin.py` | the twin is compiled only from the source of the loaded function, after the match check. Nothing from arguments or files reaches `compile`. |
| The analysis touching live objects | `specialize.py` | only snapshots enter `known`; no method of a live handle is called by the analysis |
| The base policy growing quietly | `programs.py` | a fixed, reviewed list, stored as visible permits |
| A tool that swallows the refusal | `execute.py` | every later stop refuses; the outcome is refused whatever the tool returns |
| Too many questions or reads | `loop.py` | budgets: questions per call (removed on 2026-12-18), stops per call, bytes read ahead, loop passes unrolled |
| Secrets in the log | `session.py` | the log holds names and the first bytes of data, with a limit; pinned content is not logged |

## 16. Facts checked, and probes

Checked in the code on 2026-12-08:

| Fact | Where |
| --- | --- |
| the executor refuses a plan that is not `settled`; `complete` is not used | [executor.py:309](../executor.py#L309), [plan.py:170-183](../plan.py#L170) |
| a known test walks one branch; an unknown one walks both with the same guard | [specialize.py:341-354](../specialize.py#L341) |
| there is no handler for `match` | [specialize.py:203-214](../specialize.py#L203) |
| library functions are not walked | [specialize.py:1255-1263](../specialize.py#L1255) |
| a place is a line and a start column | [specialize.py:1214-1217](../specialize.py#L1214) |
| `resolved` is keyed by resource and used for file and env reads | [specialize.py:964-967](../specialize.py#L964), [1210-1215](../specialize.py#L1176) |
| `db` has only `open`; `net` has no `send` | [vocab.py:46-66](../vocab.py#L46) |
| `authorize` checks owner, then caller, then forbids, per line | [object_policy.py:622-655](../../../libs/prebuilt/langgraph/prebuilt/security/object_policy.py#L622) |
| an empty caller policy is refused | [object_policy.py:466](../../../libs/prebuilt/langgraph/prebuilt/security/object_policy.py#L466) |
| a call with no lines needs a caller `call` permit | [object_policy.py:604-612](../../../libs/prebuilt/langgraph/prebuilt/security/object_policy.py#L604) |
| the Cedar request's context is the tool and the requirement | [object_policy.py:1404-1424](../../../libs/prebuilt/langgraph/prebuilt/security/object_policy.py#L1404) |
| `session_id` does not occur in `object_policy.py`; no session-end hook exists in the security package | search of `libs/prebuilt/langgraph/prebuilt/security/` |
| manifest variables bind tool arguments; a pattern cannot hold whitespace | [manifests.md:281-288](../../../docs/security/manifests.md#L281), [95-96](../../../docs/security/manifests.md#L95) |
| in-process tools are "intentionally trusted" | [manifests.md:205-206](../../../docs/security/manifests.md#L205) |
| the monitor has a recording mode | [monitor.py:536-544](../monitor.py#L536) |
| `LandlockSandboxExecutor` takes profiles and starts a fresh worker | [landlock.py:162-180](../../../libs/prebuilt/langgraph/prebuilt/security/landlock.py#L162) |

Probes run on 2026-12-08, outside the repository. Phase 0 turns them into
`tests/test_mechanisms.py`.

| # | Probe | Result |
| --- | --- | --- |
| 1 | the 450 tests | pass, 15 expected failures |
| 2 | verdicts through `CedarObjectAuthorizer`, one line each, two probes | empty session, ordinary file: `no permit`; forbidden file: `mac:forbid`; with the permit: `allow`; a folder permit covers a new file; a name with `{1}`: `invalid_object`; no lines and no `call` permit: `dac:envelope_call`; 7 verdicts in 0.5 s |
| 3 | a twin made by rewriting call sites, on a tool with a closure and a global | pinned `os.environ[...]` and pinned file content arrive; the write and delete run once, in order; `Refused` passes `except Exception`; the traceback names the original line; two chained calls share a start column |
| 4 | `sys.monitoring` call events | a callback can raise, but its return value does not replace the call's result |
| 5 | a decorated tool run through its twin by swapping the inner code | the decorator runs once; closure intact; with no call in progress the twin passes everything through |
| 6 | a stand-in file object over an unreadable descriptor, swapped at first use | same type and name as a real open; a read before the swap raises "Bad file descriptor"; after `os.dup2` the real lines, or the pinned copy, are read |
| 7 | a window for a compiled program: an open for writing held as a private buffer, asked together with the next read, then performed in order | yes to both: the file is created only after the answers, with the buffered bytes and then the copied ones; no to the write: the file is never created |

The probe scripts are in
`/tmp/claude-6883905/s/238770695181/scratchpad/plan_probes/` (probe 7 in `phase_c/` beside it). That folder is
temporary; the results above are the record.
