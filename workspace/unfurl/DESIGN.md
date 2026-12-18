# unfurl: design and implementation

Work out what one tool call will touch before it runs, ask the user as little
as possible, and enforce exactly that while it runs.

Status on 2026-12-10: the loop of [docs/loop.md](docs/loop.md) (fourth version, with decision 39) is the only
pipeline, and it runs end to end through slangGraph's `ToolNode` and Cedar:
- the analysis outputs access, condition and exit records (`specialize.analyse`);
- the decision plane asks Cedar, then the user on standard input, in order of readiness (`decide.py`);
- the execution plane runs the tool as its twin and performs every access in program order (`execute.py`, `twin.py`);
  nothing is performed ahead of the tool (decision 39, built 2026-12-10);
- answers become per-session permits and manifest lines (`judge.py`, `session.py`);
- `loop_executor.secure_loop` plugs it into `ToolNode`; `examples/loop_demo.py` runs the user's seven examples at a terminal;
- domain classes are read from a tool's code (`domain.py`: example 05's `pump` class), and questions are asked in
  domain terms (Phase B);
- compiled programs are stepped one system call at a time with seccomp (`programs.py`, `syscalls.py`), shell
  scripts are read, analysed and run from the approved copy (`scripts.py`), and the audit-hook monitor is
  optional failure analysis (`failure_analysis.py`) (Phase B);
- a stepped program's calls that can be put off are held in windows and decided together before anything of
  the window is performed (decision 36, Phase C).

On 2026-12-17 decision 40 was recorded (hold, decide, act: what is decided is what a path leads to when it is used,
and the use goes through it). It is being built in Phase D (§9), with out-of-order questions kept exactly as they are.

1321 tests pass, none of them expected failures. On 2026-12-10 the first pipeline of phase 1 was removed: the plan
entry point `specialize()` with `resolved=`, the walker's old mode, `executor.py` (`UnfurlHostExecutor`, `secure`),
`runtime_classes.build` and `CallManifest`, `examples/demo.py`, and their tests (`test_executor.py`,
`test_executor_fixes.py`, `test_plan_vs_run.py`, and the old-mode tests of the walker). The walker still builds its
node list (`plan.py`) as its own working state. The audit-hook monitor stays, as the optional failure analysis
(`failure_analysis.py`). The daily record is in [DEVLOG.md](DEVLOG.md).

Later on 2026-12-07 the user set out the loop the engine must follow. It is
specified in [docs/loop.md](docs/loop.md). Its second version, written the same
evening after the user found the first one's record too big, put a gate in
front of every call in the tool's code.

On 2026-12-08 the user decided the core of the loop (§4.0, decisions 15-21, then
22-26 after reviewing the examples), and loop.md is now in its third version:
- the analysis must find every access, named or `unknown`;
- there is no enforcer in the loop; run-time checking is optional failure
  analysis;
- each access is a record `⟨where, action, resource, context, when⟩`, and the
  order of questions is derived from it;
- a yes adds a permit for the current session;
- questions are asked on standard input, and the tool waits in place.

The algorithm was dry-run on the user's own examples, with Cedar real and one
compiled program stepped for real:
[docs/loop-examples.md](docs/loop-examples.md). The phase plan is §9.

Later on 2026-12-08 the implementation plan was written
([docs/implementation-plan.md](docs/implementation-plan.md)), and the user
decided the points it raised (§4.0, decisions 27-37). loop.md is now in its
fourth version:
- the output of the analysis is a sequence of three tuples, and `when` has a
  fixed form;
- the loop is two planes: one decides, one performs;
- every open is asked about at the `open`; there is one session; a yes covers
  the exact object;
- programs without source are stepped in windows of held calls.

## Documents

Each component has its own document in [docs/](docs/README.md):

| Document | Component |
| --- | --- |
| [docs/loop.md](docs/loop.md) | the loop (design, fourth version, with decision 39): the analysis finds every access, Cedar decides, the tool stops only where a question must wait; the access record; the ordering algorithm; pinning (no reading ahead); what a yes adds and for how long; programs and scripts; unknown calls |
| [docs/loop-examples.md](docs/loop-examples.md) | the user's ordering examples, dry-run through the loop: code, access records, questions, binary stepping, stored manifests and permits |
| [docs/analyzer.md](docs/analyzer.md) | the analyzer (before the run) |
| [docs/catalogue.md](docs/catalogue.md) | the lists the analyzer uses: what they are, when they are made and used |
| [docs/plan.md](docs/plan.md) | the walker's own node list: accesses, kinds, gaps |
| [docs/vocab-and-values.md](docs/vocab-and-values.md) | resource classes, object names, known and unknown values |
| [docs/runtime-classes.md](docs/runtime-classes.md) | the class blocks, normalizer and owner's ceiling of every manifest |
| [docs/monitor.md](docs/monitor.md) | the audit-hook monitor (the optional failure analysis) |
| [docs/kernel-boundary.md](docs/kernel-boundary.md) | the kernel boundary (run time, planned) and the staged dry run of programs |
| [docs/input-shapes.md](docs/input-shapes.md) | checking that inputs stay in their slot |
| [docs/tests.md](docs/tests.md), [docs/examples.md](docs/examples.md) | tests and examples |

## 1. The idea

Permission prompts overwhelm users when a system asks about everything a tool
might ever do. This engine asks only about what this call will do:

1. Take the arguments of the call and push their real values through the
   tool's code, without running it. If the call returns before touching
   anything, there is nothing to ask.
2. Prune: code that this call cannot reach is never visited, so its resources
   are never mentioned.
3. Some resources follow from the code and the arguments ("known"). Others
   cannot: a name stored in a file, a program or script that runs other code.
   Those are the unknowns. Reading an unknown ("unfurling" it) can reveal more.
4. Work outward from the start of the call by hops: the nearest unknown first.
5. For whatever the call needs, create resource classes at run time and put a
   resource monitor around the call. Revised 2026-12-07 (decisions 9 and 13):
   - the classes, manifest lines and policies are stored, so the next call can
     be decided without asking;
   - the monitor becomes an optional module.

The current scope is step 1, 2, 4 (measured, not yet used for ordering) and 5
for known resources. Step 3 is modelled: unknowns are found and reported, but
the engine does not read them yet.

## 2. Terms

These are the terms of phase 1. The record that replaces them is defined in
[docs/loop.md](docs/loop.md) §2. There, a pivot or a blind access is simply where a forecast stops.

| Term | Meaning here |
| --- | --- |
| Resource | Anything outside the tool's own Python values that a call reads or changes. Concretely, an object of one of the six classes in §4. |
| Access | One resource operation in the code, such as `file::write /data/out.txt`. |
| Plan | What the analyzer works out for one call: a small graph of accesses. |
| Known | An access whose class, operation and object are all determined, and whose result decides nothing later. |
| Pivot | An access that is determined, but whose result decides a later object or branch. |
| Blind | An access whose object is not known yet, because its name comes from a pivot. |
| Opaque | An access to code: a program or `eval`. What that code touches is not visible in the tool's source. |
| Certain | The access happens on every path, and its object is known. |
| Guard | The pivots (or other unknowns) that decide whether an access happens. |
| Hop | The number of accesses between the start of the call and this one. Redefined 2026-12-07: the number of times the engine must stop and read something before it can ask about this access ([docs/loop.md](docs/loop.md) §2). |
| Gap | Code the analyzer could not follow. A gap means the plan is not trusted. |
| Source | Who chose an access: the tool's own code, the caller's arguments, or data read from a resource. |
| Unfurl | Read a pivot and continue the analysis with its real value. |

### 2.1 Proposed simpler terms (2026-12-07; superseded later that day by the access tuple of [docs/loop.md](docs/loop.md))

The user found the terms above too many and partly inaccurate. Proposal: each
access is written as a Cedar request, the same four parts slangGraph already
sends to Cedar (`object_policy._request`):

| Part | Meaning | Example: writing the report |
| --- | --- | --- |
| principal | who must be allowed (today always the caller) | alice |
| action | class and operation | `file::write` |
| resource | the object, by its canonical name (the handle is what the OS gives back once allowed) | `/home/alice/report.txt` |
| context | everything else the request carries: data written, bytes sent, program arguments | `"removed N files"` |

Each part is either known, or waits on given reads. Two more fields:

- **when**: `always`, or `only if` a condition on earlier reads;
- **order** (the user's rule, 2026-12-07; replaces the "round" proposed
  earlier the same day):
  1. Questions are asked in the order the tool would reach the accesses
     (control flow).
  2. A "no" aborts the whole call; nothing more is asked.
  3. A question waits until the values it needs have been read: its resource,
     its data, or whether it happens at all.
  So a batch is everything in control-flow order up to the first access that
  needs a value not yet read.

  Refined by the user later on 2026-12-07, for programs:
  - the order is the order of first *use*, not first *open*: an access whose
    result is not used yet waits, so it is never asked about if the program
    ends first;
  - when several values could be asked for, ask first for the one whose answer
    can end the program soonest. The engine reads those values (pinned), plans
  again, and continues. Rounds were wrong because they ignored rule 2: they
  would ask about later writes before the deletes that a refusal would make
  useless.

The old terms map onto this:
- a pivot is an access whose outcome a later question needs. Usually that is
  the value a read returns. It can also be whether a write or delete succeeded,
  when the tool branches on that (a `try`/`except` around it). Corrected
  2026-12-07: an earlier version said writes and deletes are never pivots;
- blind means the resource waits on a read;
- opaque is `proc::exec` or `code::exec` whose own accesses are unknown;
- a gap is an access with every part unknown;
- certain means `when: always` and round 0.

Two assumptions, made explicit:
1. A permission covers principal, action and resource; context is recorded but
   not decided on unless a policy asks for it.
2. `always` means "on the path where every earlier access is granted and
   succeeds". A refusal can end the call or, if the tool catches it, change
   what it does next; then the call is planned again.

## 3. One call, step by step

```
tool call (name, arguments)
   │
   ▼  1. analyse    specialize.analyse(fn, args, known): walk the source with the argument
   │                values and the results performed so far → S, the Access, Cond and Exit
   │                records in program order
   │
   ▼  2. decide     decide.py: every record that is ready and not acquired, wherever it sits
   │                in S: Cedar first (a forbid refuses, a permit allows), then the user;
   │                a yes stores a permit and a manifest line for the session
   │
   ▼  3. declare    loop_executor.py: one `need` line per record acquired so far, objects as
   │                bound variables; slangGraph's CedarObjectAuthorizer checks the call again
   │
   ▼  4. run        execute.py, twin.py: the tool runs as its twin, in program order. At each
                    record it reaches: decide it if it is not acquired (`reached`), perform it,
                    analyse again with its result and decide what became ready (`result`).
                    Nothing is performed ahead of the tool (decision 39).
```

Code: `engine.py` (`call_tool`, `Call`), `loop.py`, `decide.py`, `execute.py`,
`loop_executor.py` (`LoopHostExecutor`, `secure_loop`). Nothing in `libs/` is
changed: the executor builds the same public objects a hand-written setup would,
per call instead of once.

Until 2026-12-10 this section showed the first pipeline of phase 1: plan with
`specialize()`, refuse a plan that is not settled, declare with
`runtime_classes.build()`, decide with Cedar, run under the audit-hook monitor
(`executor.py`). It was removed that day; the loop replaced every step of it.

## 4. What is a resource, and what type it is

### 4.0 Decisions of 2026-12-07 (the user's)

1. **Be conservative.** No access may go through because we failed to
   identify it, and an unknown class is never a reason to allow. Identification
   can fail; enforcement must not.
2. **A resource is anything the tool needs from the OS**, plus domain
   semantics when they can be recovered (a write of `start` to a socket is
   presented as "start pump-1").
3. **Code stored in a resource is a resource first.** A script or program in a
   file is read only after permission to read that file; then its code is walked.

4. **Nothing is accessed before permission, not even a read during
   discovery** (2026-12-07, later). A dry run of a program asks before each
   read, exactly like the analysis of source code; only effects are staged.
   (Staging was dropped by decision 12. The first sentence stands.)
5. **An open handle is never assumed to be allowed.** Workers start with no
   inherited handles, so every handle is opened under the rules. Using a handle
   that the tool was given (a database connection, a socket) is an access to
   the resource behind it and is checked per operation (for SQLite, per
   statement).
6. **Roles.** (Revised by decision 9: the seccomp supervisor and Landlock
   become choices of an optional module. Cedar still decides.)
   - The seccomp supervisor is for *discovering* what code we cannot read does:
     watch, hold, ask.
   - Cedar *decides*.
   - After approval, the run is enforced with Landlock (slangGraph's
     `LandlockSandboxExecutor`, once connected to our per-call grants), plus
     class adapters for what Landlock cannot express.
   - The goal is that Cedar policies written from the user's answers take
     over, so later calls are decided without asking.
7. **Compiled programs are interpreted**, not run, to plan them. An access is
   deferred until its result is first used. The engine asks at the first point
   where a real value is needed. Among the values it could ask for, it asks
   first for the one that can end the program soonest.

Decisions 8-14 came later on 2026-12-07, from the user's loop. Their details
are in [docs/loop.md](docs/loop.md).

8. **Creating a socket is an access**: `socket::create`, whose object is the
   kind of socket (`unix/stream`, `inet/stream`, `packet/raw`, ...). The outside
   object appears later:
   - `connect`, `bind` and `sendto` name it (`net::connect`, `net::listen`,
     `net::send`);
   - `send` and `recv` go through the handle.

   For stream and datagram sockets, the create is asked together with the
   connect it serves. Raw, packet and netlink sockets are asked about on their
   own. The user: "model it as socket::create or socket::open resource+operation".
   See loop.md §9.
9. **Catching the analyzer's mistakes at run time is an optional module**
   ("not our moat"): none, the audit-hook monitor (today), Landlock, or
   seccomp. Without it, the engine's own gates still check, with real values,
   every access at a place the engine knows about. What it cannot see is a
   stated limit. Two consequences:
   - an unmodelled call can no longer be left to the monitor; it becomes a
     record of the generic class `unknown`, asked about or covered by a policy;
   - this revises decision 6 and the §10 entry on unmodelled calls.

   Revised by decision 16 (2026-12-08): there are no gates either. The
   analysis must find every access, and the optional module is failure
   analysis.
10. **A handle that exists before the call is asked about**, unless a Cedar
    policy covers it. This applies to arguments, globals and closure variables.
    - The resource is named from the process's own records, without touching
      it: `/proc/self/fd/N` for a file, `getpeername` for a socket.
    - Each operation through the handle is a record.
    - This strengthens decision 5.
    - The probe of 2026-12-07 shows the hole today: a tool wrote through a log
      file opened at import, under a policy that allows no file access.
11. **Domain classes come from the code's own words**: names, type annotations,
    docstrings, constant sets (`OPERATIONS`), and the message the code builds.
    - They name the class, and explain why the access is needed.
    - The data flow binds them to the basic access.
    - The bytes sent are checked.
    - The target is to rebuild example 05's hand-written `pump` class from its
      code (loop.md §11).
12. **Approved actions are performed for real during the analysis; nothing is
    staged.**
    - The engine performs approved reads early, so it can decide the rest.
    - The tool makes approved changes itself, when it reaches them.
    - Undo is a stated limitation: a later refusal does not undo earlier changes.
    - This revises the staging in decision 4 and the dry run of
      [docs/kernel-boundary.md](docs/kernel-boundary.md).
13. **What a call learns is stored**: the class declarations, the manifest
    lines, and one Cedar permit per yes. The next call checks the policies
    first, and asks only what they do not cover. The loop ends in one of two
    ways:
    - the tool returns;
    - a refusal (a no, a forbid, or an object that cannot be named).
    - There is no limit on the number of questions in a call: the person ends a
      long run of questions by saying no. (A budget of 100 questions per call,
      refused with the reason `budget`, was removed on 2026-12-18.)
14. **The loop is defined on tuples.** The first version had an eleven-field
    record; the user found it "doing too much and very easy to get wrong".
    The second version has two tuples:
    - an access, `⟨where, action, resource, context⟩`: a Cedar request at a
      place in the code;
    - a forecast, `⟨accesses, stop⟩`: the accesses the tool will certainly
      make next, and why the forecast stops (`end`, `needs` a result, or
      `unknown`).

    The forecast stops at the first value it does not have, so guards,
    pruning predicates and hop counts are no longer stored. The same tuples are
    used for programs, with more stops (loop.md §2, §10).

    Revised by decision 17 (2026-12-08): `when` is back, the forecast tuple
    is gone, and the analysis lists every access.

Decisions 15-21 are the user's, of 2026-12-08. Their details are in
[docs/loop.md](docs/loop.md) (third version), and the dry run of the
algorithm on the user's examples is in
[docs/loop-examples.md](docs/loop-examples.md).

15. **A resource is anything we need permission for.** The user answered "yes"
    to "if we need permission for something, it is a resource".
    - A resource is a name the tool needs someone else to resolve. The class is
      who resolves it: the file system, the network, the loader, the database.
    - A granted handle can resolve names of its own, and those form a deeper
      class: SQLite resolves table names, the pump socket resolves device ids.
      That is where a domain class comes from (loop.md §11).
    - Decision 2 still holds: what the tool needs from the OS, plus domain
      semantics.
    - This adopts the §10 proposal "Resources must be discovered on the go".
16. **The analysis must find every access**, named or of the class `unknown`.
    - A miss is a bug in our implementation.
    - There is no enforcer in the loop. The user: "we do not need an enforcer
      for that though, like i said the enforcer is optional module to check
      where our analysis fell short as a failure analysis but not a part of the
      core loop".
    - The audit-hook monitor and seccomp become that optional failure analysis.
    - The loop places stops only at records the analysis found (loop.md §1).
    - This revises decision 9 and the second version of loop.md, which had a
      gate in front of every call.
    - Today the executor runs a plan with unmodelled calls without a question
      (`settled` instead of `complete`, executor.py:309, plan.py:180-183);
      Phase A fixes this. (Fixed in Phase A; the first pipeline's executor was
      removed on 2026-12-10.)
17. **The access record** is `⟨where, action, resource, context, when⟩` (the
    user: "yes the tuple list is fine").
    - Any of `resource`, `context` and `when` may name the result of an earlier
      access. The analysis also outputs exits, each with its `when`.
    - Derived, never stored:
      - **waits(a)**, the whole chain of earlier accesses `a` depends on;
      - **hops(a)**, the number of those not yet performed;
      - **ready**, hops is 0;
      - **pruned**, its `when` is false or an exit before it is taken.
    - Hops counts accesses, not reads, as the user suggested, because a write's
      result can be waited on too. The user proposed `len(waits(a))`; that holds
      when `waits` is the whole chain, so that an access two steps away counts 2.
    - This replaces decision 14's forecast tuple. Because the analysis lists
      every access, "looking past a stop" is settled.
18. **The ordering algorithm** (loop.md §3), written for the user's review and
    dry-run on their examples:
    1. prune;
    2. check each ready record with Cedar;
    3. ask the no-permit ones in program order;
    4. read ahead one allowed read at a time, the one an exit depends on first;
    5. run the tool.

    The tool stops only where a question waits on a result that cannot be had
    before it runs: a write's result, a read that cannot be done early, or a
    value only the tool computes.

    Step 4 was dropped by decision 39 (built 2026-12-10): the engine never reads
    ahead, so the tool stops wherever a question waits on any result it has not
    produced yet.
19. **A yes adds a permit to the caller's policy**, when Cedar finds no permit
    (`dac:envelope`). The user: "yes when this happens as part of cedar checks".
    - **It lasts for the current session** (the user: "a yes lasts for the
      current session id"). That is slangGraph's `Principal.session_id`; the
      loop keeps permits per user and session.
    - The owner's ceiling and the mandatory forbids cannot be answered away.
20. **Questions are asked on standard input**, and the tool waits in place.
    - This is optional. The user: "in regular development and testing we
      assume a 'yes' is given to each question".
    - `interrupt()` and replay are dropped.
21. **Manifest lines are kept**, including names learned during a run. The
    user: "we can retain it in the manifest as the user already allowed for
    this access to happen".
    - Proposal on top (loop.md §6, for the user): authorize each call on its
      own lines as `need`, and keep the rest as `want`.
    - Reason: the dry run showed a kept `need` line refusing a call in another
      session.

    Revised by decision 22: lines are kept for the session only, so the
    `need`/`want` proposal is no longer needed.

Decisions 22-26 came later on 2026-12-08, from the user's review of the
examples. The planning agent is to state 23 and 24 formally.

22. **Learned manifest lines live for one session.** The user: "let this just
    be one session-wise. after a session is done, we can remove session-1's
    lines. for now, let us assume there will be only one session."
    - Lines and permits from a session are removed when it ends.
    - Not supporting reuse across sessions is a stated limitation (loop.md §15).
23. **`when` says what must hold before an access**, as the user proposed:
    - **condition records**, one per `if`/`else`/`match` (switch) condition the
      access sits under. Each access names the conditions that must be true, or
      the value one must have;
    - **the code that must have run first**, such as the `open` that a read or
      write goes through.

    Smallest form, and what is derived instead of stored: for the planning
    agent (minimal-formalism rule).
24. **Ask early, perform in program order.** Permission may be asked for as
    soon as a record is ready. Writes happen only in program order.
    - A write (any access that is not a read) is performed only when the tool
      has executed everything before it in program order. E3 is the model: the
      count of removed files is not written if a delete failed, because normal
      execution would have raised first.
    - When a record C depends on an earlier write A, the tool runs in program
      order up to and including A, and only then is C decided.
    - If an allowed access fails (for example, the file does not exist), the
      tool behaves as it would normally: it raises, and no later write happens.
    - The user suggested acquire/release semantics as the formal frame: asking
      acquires a permission early; a write is released only after everything
      before it has run.
25. **Domain classes are identified before any checking or asking**, best
    effort. The sources are the tool's source, the source of the code it
    depends on, docstrings, annotations, and constant sets (decision 11). The
    questions and permits are then written in domain terms.
26. **In E6, the `UPDATE` (`@2`) must wait for the connection (`@1`)**: it runs
    through the handle `@1` opens. Settled by the user the same day: "the actual
    write waits but since both are hop 0 and ready to be asked we should just ask
    in program order".
    - It is a "happens after" dependency. It delays only the performing, which is
      in program order anyway (decision 24). It does not delay the question.
    - So the dry run's E6 transcript stands: both questions come before running,
      connect first.

Decisions 27-37 came later on 2026-12-08, from the implementation plan and the
user's answers to it. 27 and 28 are the formal statement of 23 and 24; the
rest are the user's. Details: [docs/loop.md](docs/loop.md) (fourth version)
§2, §3 and §10, and [docs/implementation-plan.md](docs/implementation-plan.md)
§2.

27. **The tuples.** The analysis outputs a sequence `S` in program order. Each
    item is one of:
    - access `⟨where, action, resource, context, when⟩`;
    - condition `⟨where, test⟩`;
    - exit `⟨where, when⟩`.

    `resource`, `context` and `test` are expressions: a value, or a text with
    the accesses it reads. `when` is a set of requirements of two kinds:
    `c = v` (condition `c` must have value `v`) and `after @n` (access `@n`
    must have been performed: the handle this access goes through). `always`
    is the empty set. Program order is the position in `S`; it is not stored.
    Derived, never stored: needs, waits, hops, ready, pruned, released.
28. **Two kinds of dependency, and seven rules.**
    - "Needs the value of" delays the question. `waits` and `hops` count only
      this kind.
    - "Happens after" (program order, `after @n`) delays only the performing.
    - R1 acquire (a yes or a Cedar allow; it only adds a permit); R2 ask when
      ready; R3 ties in program order; R4 nothing is performed before it is
      acquired; R5 a write is performed only by the tool, in program order;
      R6 the engine may read ahead under fixed conditions; R7 each access is
      performed once, and the tool gets the pinned result.
    - R6 was dropped by decision 39 (built 2026-12-10). R7 stays: a repeatable
      read is performed once, by the engine at the tool's own place, and the
      tool gets that copy; a script runs the copy that was analysed.
    - Claim: the writes performed are a prefix of the writes the tool would
      perform alone, in the same order, given the pinned reads. The argument
      is in the plan, §2.8. It does not depend on the analysis being complete.
29. **A question is asked as soon as its record is ready**, even ahead of
    program order. The user: "we may ask this question before program order
    also, depending on that questions current hop value and waits, when".
    - Records that are ready together are asked in program order.
    - Asking never skips code. The user: "if we do a write on line 9 or line
      12, and we have asked permission for this line9/12, then all reads and
      writes before it should happen". The tool runs them itself.
    - In E6 the third question comes right after the `UPDATE` returns. After a
      no there, the commit does not run.
30. **One session.** The user: "let us just assume everything that happens is
    one session id". The session is the life of the engine.
    `Principal.session_id` is a label on permits and is never compared. This
    simplifies decisions 19 and 22.
31. **The engine writes the `call` permit** that slangGraph requires for a
    call with no resource lines (object_policy.py:604-612). No question.
32. **Every open is asked about at the `open`**, read-only ones too. The user:
    "just ask permission the header/open if it makes implementation logic
    easy".
    - The tool runs its own `open` at its line, and fails there if the file is
      missing.
    - No stand-ins for Python tools. This replaces loop.md's earlier rule "a
      read-only open sits at its first use", and with it the user's rule of
      2026-12-05 for Python tools.
    - E1 asks 3 questions, then 0. E2 asks 2.
    - A stepped program keeps the placeholder for a read-only open.
33. **A yes covers the exact object.** The user: "exact file unless the
    permission asks for the directory". A folder is an object like a file:
    `mkdir` is for that one folder. The folder-wide scope of loop.md §5 is not
    built in Phase A.
34. **A stop that sees a different access than the forecast** asks about the
    real one and logs an analysis defect.
35. **Relative paths are resolved against the folder the tool is in at that
    line.** The analysis follows `os.chdir`. The name asked about and stored
    is absolute and canonical. The arguments the tool receives are not
    rewritten.
36. **Programs without source: windows of held calls** (Phase C). The user:
    "create and hold access records upto some transaction length ... and then
    ask user permissions".
    - A held system call that can be put off gets a promise: a private buffer
      for an open for writing, a private socket for a connect, a placeholder
      for an open for reading.
    - The window ends when the program needs a real value, at a limit, or at
      exit. Then every record is decided, in program order, and only then
      performed, in program order. One window is one hop.
    - Classes: a fixed table of system calls for the basic ones; the held
      bytes for a domain class. A language model may only name a class; it is
      off unless switched on.
    - This revises decision 12 for programs, inside one window: a write waits
      unperformed until the window ends. A promise is an assumed success; if
      the real call then fails, the program is ended.
    - It implements decision 7 at the system-call boundary. Interpreting
      instructions is not planned.
37. **Two planes.** The user: "we have a decision plane where we check for
    permissions and an execution plane where code is actually executed and the
    order for both differs".
    - The decision plane works on records, in order of readiness. It owns the
      permits and the answers. It never touches a resource.
    - The execution plane performs accesses, in program order. It owns the
      results.
    - They exchange four messages: `reached` and `result` from execution;
      `fetch` and `refuse` from decision (loop.md §3). Decision 39 removed
      `fetch`: three messages since 2026-12-10.

What became of the second version's proposals (2026-12-08):
- **Three roles with a gate:** replaced by decision 16.
- **Reading ahead:** kept (decision 12), now with pinning (loop.md §4). Dropped by decision 39.
- **The scope of a yes from the code:** still open; the exact object is the
  default.
- **Unknown calls resolved before running:** kept. What is left is an
  `unknown::call` record (decision 16).
- **Programs stepped with seccomp:** kept.
  - The stepping is how a program is analysed (loop.md §10).
  - The stand-in, the swap at the first read, and the environment decided at
    exec were stepped for real (loop-examples.md, E2b).
  - Warm runs under Landlock: kept.
- **Replay after `interrupt()`:** dropped (decision 20).

Decision 38 came later on 2026-12-08, from the user's review of the Phase B questions.

38. **Writes through one handle form one question; a read through a handle is asked on its own.**
    The user, on "accesses on one handle form one question": "no it actually depends on the exact
    operation we are doing on that resource. if we are doing writes, then yes one should be
    sufficient".
    - The question holds the access that opened the handle and every ready write through it.
    - My reading of the second half: a read through the handle (a `SELECT`, a socket's reply)
      discloses something of its own, so it stays a separate question.
    - E6: the connect and the `UPDATE` become one question (2 questions in the first call instead of
      3). This revises the two questions of decision 26; the `UPDATE` is still performed only after
      the connect.
    - Example 05's pump command: the domain request with the socket's create, connect and send is
      one question, and the read of the reply a second one.
39. **The permission plane works out of order; the execution plane works strictly in order. The engine
    does not read ahead** (the user, 2026-12-09, decided; built 2026-12-10). The user: "just keep
    out of order permission plane and in order execution plane", and then "for now, our idea does not
    do read-ahead. we stick to in order execution".
    - Questions are still asked as soon as their record is ready (decision 29), wherever the record
      sits in the code.
    - Nothing is performed out of order, reads included: the values that later questions need come
      only from the tool's own execution, in program order. This drops rule R6 (the engine reading an
      allowed read early and pinning it, loop.md §4) and decision 12's "the engine performs approved
      reads early".
    - The discussion that led here: whether an earlier write can change a later read cannot be known
      from our side (a send to a socket can reach a process that writes the very file or database we
      would read early; a file can be a pipe or be watched by a daemon). Heuristics for it were
      rejected, and so was an exception for environment variables.
    - The consequence, measured on the engine on 2026-12-10: a question whose value comes from a read
      placed after a write in the code is asked after that write. In E3 the report's question (it needs
      `REPORT_MODE`, read at line 8) comes after the deletes; a no to it then leaves the deletes done
      ("refused at a stop"). Every other example keeps its questions before its writes, because their
      reads come first.
    - Two runs ask one question fewer, because a question that waits on a read the tool never reaches
      is never asked: E1 with the header missing asks 2 (the report waits on `REPORT_STYLE`, and the
      open of the header fails first); E3 with `b.csv` missing asks 4 (the tool raises at the second
      delete, before it reads `REPORT_MODE`).
    - A question that waits on a read is asked when the tool has performed that read, at a stop: in a
      cold session, E4's write is asked at its stop, after the read; a policy or a warm session that
      already allows it still lets it through before the run (the decision plane looks at records
      that are not ready, and keeps an allow).
    - Pinning remains where its reason is not read-ahead: a script runs the copy that was analysed, and
      a repeatable read (`file::read`, `file::list`, `file::stat`, `env::read` by name) is performed
      once by the engine when the tool reaches it, and handed to the tool as a pinned copy (step 7 of a
      stop), so the value the analysis works with is the value the tool gets.
    - In the code: the loop has three messages (`reached`, `result`, `refuse`); `Decisions.wanted`,
      `fetching`, `fetch_order` and the fetch budget, `Execution.can_fetch` and `fetch`, and
      `records.clash`, `wanted_ahead`, `safe_ahead`, `decides_exit`, `decides_condition` are gone.

Decision 40 came on 2026-12-17, from a review of the gaps between checking a path and using it (time of check to
time of use, TOCTOU).

40. **Hold, decide, act: what is decided is what a path leads to when it is used, and the use goes through it**
    (the user, 2026-12-11 to 2026-12-17; decided 2026-12-17: "write the full rules into DESIGN.md as a decision, and
    then start implementing them", and "ensure that we still have the out of order permissions work because that is
    flagship"). The reason: every use of a path makes the kernel walk it again, entry by entry. Between a question and
    the use someone can change an entry, and the second walk ends at another file. Reproduced on 2026-12-11 (DEVLOG):
    a symbolic link re-pointed while a question was open led to files being written, deleted and read that were never
    asked about.
    - **Words.**
      - A *file* holds content and has a number: its device and inode.
      - A *folder* is a file whose content is a list of *entries*: name → file. A *path* is walked entry by entry.
      - A *symbolic link* is a file whose content is a path; the walk continues along it.
      - A *hard link* is a second entry for the same file.
      - To *hold* is to open the end of a walk with `O_PATH`. That gives a handle on the file itself that reads
        nothing, writes nothing, runs no device or pipe code, and needs no read permission (probed 2026-12-11).
        Holding is not an access, any more than resolving a name is (decision 15).
    - **Two kinds of action.**
      - A *content action* (read, write a file that exists, list, stat, change permissions, run a program) reaches the
        file at the end of the path. A symbolic link in the last part is followed.
      - An *entry action* (create, delete, rename, make a folder or a link) changes one line of a folder. The walk
        stops at the folder, and the last name is taken as written, never followed. The user: "entry action is also
        a content action on the path excluding last name".
      - Which kind a call is, is a fact of the catalogue's function, as `syscalls.Watch.follow` is for a system call.
        The access record carries it in the field `follow`.
      - An `open` that may create is a content action. When nothing is there, the walk holds the folder and the last
        name instead.
    - **What is decided.**
      - The resolved path, read from the held handle (`/proc/self/fd/N`). For an entry action it is the folder's path
        plus the last name.
      - What is there: a file, by its number, or nothing. A descriptor's number is never compared (the user: "compare
        the file number, not the descriptor number").
      - The resource is the path. For an entry action the last name is part of it (the user: "you have converted it
        into resource itself").
      - The bytes inside a file are not compared: T7 stays parked (the user: "let us keep it write per session, as it
        is").
    - **Out-of-order questions are unchanged** (decisions 29, 39; the user: "that is flagship").
      - Questions are asked as soon as their record is ready, in batches, before the run or at a stop, exactly as
        before.
      - On a yes, the engine walks the path the way the action will and records the path and what is there.
      - The handle is kept for the session, so that the file's number cannot be given to another file while it is
        recorded.
      - At the use, the batch's answer stands whenever the path still holds what was recorded. A call whose files do
        not change asks exactly the questions, at exactly the moments, that it asked before this decision.
    - **The engine's own changes.**
      - When the engine itself performs an approved create or rename into a path, it records the new file's number for
        that path. The number is taken from the file the engine made, not by looking again.
      - This keeps a batch answer valid for a file the tool makes and then uses. A read asked before the run, about a
        file that did not exist yet, is not asked again after the tool's own write made it. Nor is a read after the
        tool's own save (temporary file, then rename).
      - A change made by anyone else does not update the record.
      - This part was proposed by the lead on 2026-12-17, as part of the whole rule the user asked to write down.
    - **At the use** (a stop in the tool, or a held system call of a program) the engine walks once more, holds, and
      decides:
      ```
      the path is forbidden                                        → refuse
      the path has a record:   what is there = the record           → go on
                               otherwise                            → ask again: the file at this path changed
      no record, but a policy permits the path:
                               nothing there, or a file with 1 name → go on
                               a file with more names               → ask (another of its names may be forbidden)
      nothing permits the path                                      → ask
      ```
      - The same check runs when a record is decided in a batch, ahead of the tool: a path this session allowed whose
        file has changed since is asked again in the batch, before any write, not only at its stop. Then the stop
        checks once more (built 2026-12-17: `Decisions._changed` in the batch, `Decisions.confirm` at the stop).
      - A yes at the use records what is there.
      - A question about a file with more than one name says so. It also lists the names the engine has recorded for
        that file; the kernel gives only their count.
      - Why "ask again" when the file changed, rather than going on when the new file has one name (the user: "just
        ask again to be safe"): a file *moved* onto the path keeps a single name, and may be someone else's file
        (probe S12, 2026-12-17).
    - **What is compared for an action that goes through a folder** (an entry action, or a create of a file that is
      not there yet): the user's matrix, 2026-12-17 ("if one of the things remain same as per our earlier questions,
      we ask again"). First the folder, then the line.

      | The folder | at the same resolved path | at another resolved path |
      | --- | --- | --- |
      | the same folder (number) | go on to the line | ask: the folder was moved or is reached through a re-pointed link. Its meaning comes from where it is, because other programs find folders by path: `/srv/data` moved to `~/.ssh` turns "create authorized_keys" into a new SSH login (probe A) |
      | another folder | ask: its own setgid group, default ACL or mounted file system decide what happens to a file made in it, while the line shows no change (probe B: the new report became readable by another group) | ask: a folder never asked about |

      | The line, in the same folder | |
      | --- | --- |
      | the same file, or still nothing | go on |
      | another file, or something where there was nothing, or nothing where there was a file | ask: a hard link to a secret, a file moved in, someone else's save, a file planted where a new one goes |

      - For an entry action the line's path is the folder's path plus the last name as written, so a line cannot reach
        a new path unless its folder did (level 1).
      - For a content action the last part is followed: see the next point, the file's own table.
      - Built, for every action (2026-12-17, "can we now ensure this is implemented?"):
        - level 1 is `There.folder` and `There.folder_path`: the folder of the last name as written (for a create, the
          folder the file would be made in). A content action holds that folder and walks to the file from it, so
          both levels come from one walk;
        - level 2 is the file's number, and its resolved path, which is the record's key;
        - `There.same` compares level 1 and the file's number. A record the engine wrote after its own create or
          rename names no folder.
      - The same checks hold between the hold and every act: the engine's own read, a script's read, the tool's call
        (`Execution._steady`). `hold.moved` reads the paths of the file's handle and of its folder's; for a delete
        or a rename, the line's number is checked just before. Something moved while its question was open is
        walked and decided again.
      - One test per cell: `tests/test_hold.py` class `Matrix`, and `tests/test_toctou.py` through the engine.
    - **What is compared for a content action on a file** (read, write a file that exists, change its permissions,
      run it): the user's 2×2 for files, 2026-12-17. Level 1 is the folder of the last name, as above. Level 2 is the
      file at the end of the walk, which follows a symbolic link in the last name:

      | The file | at the same resolved path | at a new resolved path |
      | --- | --- | --- |
      | the same number | ① go on. Its bytes may have been rewritten in place: they are not compared (T7) | ② ask: the same file, moved, or reached by another of its names. Its meaning comes from where it is (probe C: `notes.txt` moved to `~/.ssh/authorized_keys`, and appending to it adds an SSH key). For a read the bytes are the approved ones: it is asked to keep one rule, and so that a forbid on the new place refuses |
      | another number | ③ ask: someone else's save, a hard link to a secret, a file moved in, the file made again. A read would reveal another file, a write would change one. Except a change the engine itself made under a yes: the record follows it | ④ ask: the last name is a link re-pointed to another file (`notes.txt` → `~/.ssh/id_rsa`): a resource never asked about, which Cedar decides by its own path |

      - **Which number and which path, when the last name is a symbolic link** (the user: "the symlink will be a
        different file number though"). The link has its own number. A content action follows the link: the number
        compared is that of the file the link leads to, and the path is where that file is. An entry action does not
        follow: it compares the link's own number, at the folder's path plus the last name. Probed on 2026-12-17,
        with `notes.txt` moved to `~/.ssh/authorized_keys` and a link left at `/srv/data/notes.txt`:

        | | number | resolved path |
        | --- | --- | --- |
        | at the yes, `notes.txt` | …368 | `/srv/data/notes.txt` |
        | at the use, a content action (`O_PATH`, follows) | …368, the same file: cell ② | `~/.ssh/authorized_keys` |
        | at the use, an entry action (`O_PATH \| O_NOFOLLOW`) | …369, the link's own | `/srv/data/notes.txt` |

      - **One handle gives both facts** (the user: "does the O_PATH descriptor help us both resolve path name and get
        the file number?"). Yes:
        - `fstat(handle)` gives the number and the count of names;
        - `readlink("/proc/self/fd/<handle>")` gives the resolved path the kernel arrived at.

        Both come from the same handle, so they describe the same object, with no second walk between them.
      - **Where a link's own number matters: an entry action on the link.** Suppose a delete of the link
        `/srv/data/notes.txt` was approved, and at the use a new link stands at that name, even one leading to the
        same file. The line's own number changed (cell ③ of the line's table), so it is asked again.
      - **The rule against Cedar: the engine can make Cedar's answer stricter, never looser.**
        - A forbid refuses.
        - An allow on a path whose record names another file (or folder) is asked again, with the note "changed since
          it was allowed".
        - A yes then updates the record and adds no Cedar permit (the path permit exists already). A no refuses, and
          leaves both as they were.
        - Probed with four calls in one session, 2026-12-17: Cedar allowed calls 2-4, call 2 was asked and refused,
          call 3 asked and allowed, call 4 asked nothing.
      - Built:
        - `hold._content`: `O_PATH`, following, from the held folder;
        - `hold._entry`: `O_PATH | O_NOFOLLOW`;
        - `hold._there` (`fstat`) and `hold._name` (`readlink`) take the same handle.

        Tests: `tests/test_hold.py` (`Holding`: one handle for both facts, a link followed or not; `Matrix`: cells
        ①-④ and a link replaced under an entry action), `tests/test_toctou.py` (`CedarAllowsButTheFileChanged`).
    - **Act through what was held, never through the name again** (the user: "once we hold the O_PATH fd we use it in
      the tool and not let the tool go through it again").
      - Python tools: the stop makes the tool's own call, told to use the handle: `open(..., opener=...)`, `dir_fd=`,
        a descriptor, or `/proc/self/fd/N`.
      - Creates: the engine adds `O_EXCL` ("only if nothing is there"), so a create can make only the new file the
        record says, in the held folder. If something appeared there, the call fails and the engine decides again.
      - Programs: the supervisor performs the held call itself, through the handle, and gives the program the result.
        It no longer answers "continue" for a call that names a path. This also closes the thread race of audit
        defect P1.
      - Probed: after a check, walking the path again reached the wrong file 22 times in 20 000 against a fast swap;
        acting through the handle, 0 times.
    - **Where it applies.**
      - The tool's own calls at a stop, and the engine's pinned reads.
      - A program's held calls.
      - A program's read-only open that is given a stand-in: held at the open, decided at the first read.
      - A window's promises: held at the open, decided at the end of the window.
      - Starting a program: found with the call's own `PATH` and folder, held, and started from the handle (T1).
      - A shell script: read through the handle (T9).
      - Calls of one session run one at a time, so two calls cannot cross their questions and answers (T3; the user:
        "T3 fix sounds good").
    - **Limits.**
      - Delete and rename name a line in the held folder, and Linux has no call that deletes exactly one file. The
        check just before them narrows the gap to microseconds.
      - A program's own `execve` cannot be performed by the supervisor. What started is compared with what was
        decided, at the program's next held call.
      - Library calls that walk many paths themselves (`shutil.copytree`, `os.walk`), and calls with no adapter
        (`sqlite3.connect`), have no single handle. They are checked again just before the call, made by name, and
        listed in `Execution.by_name`. A write such a call made is known only by looking again afterwards.
      - A policy that permits a folder covers whatever is moved into it.
    - **A path a policy allows.** On 2026-12-18 the user asked whether the matrix checks the reads that example 3's
      policy allows. It was probed with that example's policy and forbid, with no code change.
      - The matrix compares a use with what a yes recorded. A path a policy allows gets no question, so nothing is
        recorded for it.
      - At the use, the rule for it is `hold.at_use`: go on when the file has one name, and ask when it has more.

      | Case | What happened |
      | --- | --- |
      | `docs/guide.txt`, which the policy allows | read, with no question |
      | the same path, replaced by another file between two calls | the new file read, with no question |
      | `docs/link.txt`, a symbolic link to `secrets/key.txt` | refused by the forbid, with no question: the decision is on the path the link leads to |
      | `docs/hard.txt`, a second name of `secrets/key.txt` | asked, with the note "has 2 names"; a no refused it |
      | for contrast, `notes/todo.txt` after a yes, then replaced | asked again, with the note "changed since it was allowed" |

      So, for a path a policy allows:
      - What holds: the link rule, the rule for a file with more than one name, and hold, decide, act within a call.
      - What does not: across calls, a different file at an allowed name is used with no question. That is the limit
        above. The policy is a statement about names, and decision 40 adds checks only where a yes recorded a file.
    - **Not decided here:**
      - descriptors a program receives from another process (the user's idea: decide at the first use);
      - empty standard input for programs that are not stepped;
      - deciding a hard link's creation as a read and a write of its source (audit defect P3);
      - a read of a file that was there when approved and is gone at the use: cell ③, so it is asked today, although
        the read can only fail (offered 2026-12-17);
      - pinning only what was analysed (T9);
      - recording what was at a path a policy allows, at its first use, and asking when a later call finds another file
        there (the second case in the table above). The cost would be a question each time an allowed file is
        legitimately replaced, such as an updated document. Offered 2026-12-18; the user: "for now, we can just capture
        this in the design.md".
    - Built in Phase D (§9).

Decision 41 came on 2026-12-18, from reading a kept session folder. What a call actually did was only in memory,
nothing recorded how a call ended, and the exit handler removed the files exactly when something had gone wrong.

41. **What happened is written as it happens, and kept when something goes wrong** (the user, 2026-12-18: "can we
    also write this 'what actually happened' as a file to disk?" and "can we ensure all logs are written to disk in
    case of exceptions or errors so we can actually understand even partially what was done?").
    - **`performed.jsonl`**, a new file in the session folder. It has one line per access performed, appended the
      moment the access is performed, in order. The fields are:
      - `call`: the call's number in the session;
      - `n`: the access's place in that call;
      - `tool` and `user`;
      - `by`: `engine`, `tool`, or `program <argv[0]>`;
      - `action`, `object` and `where`;
      - `ok`, and `error` (the exception's type and message) when the access failed.

      What an access returned is not written. The log's rule holds: it keeps names and the first bytes of data,
      never pinned content.
    - **Two new events in `log.jsonl`:**
      - `call`, when a call starts: its number, tool, user and arguments;
      - `end`, when it finishes, on every path, an exception included: how it ended (`returned`, `refused before
        running`, `refused at a stop`, `raised`), the reason, the error, and how many questions and accesses it
        had.

      A `call` with no `end` was cut off, for example by `SIGKILL`.
    - **Kept when something went wrong.** Something went wrong when:
      - a call raised;
      - the engine failed (`engine error`);
      - slangGraph refused a call unfurl had allowed;
      - or the program ends with an uncaught exception.

      Then ending the session (`store.end()`, `executor.close()`, or the exit handler) does not remove its files. It
      writes a `kept` event with the reason, prints the folder's path, and leaves the folder. A session where nothing
      went wrong is removed at its end, as before (decisions 21, 22), and `--keep` keeps any session. A refusal (a
      no, a forbid) is not something going wrong.
    - Nothing reads these files back. They are for a person reviewing the run, and a kept `permits.cedar` grants
      nothing to a later session.
    - Each line is appended at once (`O_APPEND`, no buffer), so a program that dies leaves everything written up to
      that moment. A failure to write a line is noted among the call's defects and never stops the tool.
    - The store writes all its files outside any watched context, so a monitor watching the tool (recording or
      enforcing) never sees these writes as the tool's, and never refuses them.
    - The folder `artifacts/<n>-<tool>` now carries the call's number, the same `call` as in both files, so a call
      refused before slangGraph's check leaves a gap in the folder numbers.

42. **One new folder per session, named with its start time, and everything the session records is inside it** (the
    user, 2026-12-18: "for both sessionstore and --keep, let us just append timestamp so we never overwrite. also
    ensure the artifacts/ folder is also inside this parent folder. like all logging files and folders should be
    inside this folder").
    - **The reason.** Reproduced on 2026-12-18: a second run given the same folder
      - appended to the first run's logs (the call numbers read 1 2 1 2);
      - replaced its permits, lines and classes;
      - silently failed to save its own Cedar files (`0001-cleanup` existed).

      A third run that ended cleanly then deleted both runs' logs.
    - **A session's folder is always new.**
      - `SessionStore(root=X)` makes `X-<YYYYmmdd>-<HHMMSS>`, with `-2`, `-3`, ... added when that name is taken.
      - With no `root`, the folder is `<tmp>/unfurl-session-<YYYYmmdd>-<HHMMSS>-<random>`.
      - Either way it is made by one `mkdir`, which fails when the name exists, so no session writes into a folder
        that was there before, and `X` itself is never written to.
      - `X` is made absolute when the store is made, so a tool that changes the working folder does not move it.
    - **`--keep DIR`** therefore keeps each example's session in `DIR/<example>-<YYYYmmdd>-<HHMMSS>`, and running it
      again adds new folders.
    - **Everything the session records is inside its folder:** `permits.cedar`, `lines.jsonl`, `classes.slp`,
      `log.jsonl`, `performed.jsonl` and `artifacts/`. The folder belongs to the session, so a clean `end()` removes it
      whole, `artifacts/` included. Before, a folder the caller gave kept `artifacts/` and anything else put there.
    - **Outside the folder** there is only slangGraph's own working folder for a Cedar check
      (`<tmp>/slanggraph-cedar-artifacts-…`), and only while the check runs. The loop copies the bundle it keeps into
      `artifacts/`, and the folder is removed after the check. Where slangGraph makes it is decided in libs/, which
      this work does not change.

Open points (loop.md §14), after decisions 27-42: none. The tie-break among
ready questions stays replaceable (decision 18); the choice of which read is
fetched first went with decision 39.

Closed on 2026-12-08:
- the formal statement of decisions 23 and 24 (decisions 27, 28);
- stand-ins (decision 32); the scope of a yes (33); the session (30);
- looking past a stop (decision 17);
- who decides unknown functions, and who answers (decision 20);
- waiting in place (decision 20).

What follows from them (verified on 2026-12-07; probe in DEVLOG.md):

- **Identification happens at two layers.**
  - At run time, the ground truth is the system-call boundary. The kernel sees
    an `open` whatever the Python function was called. A seccomp supervisor
    caught file reads made through `ctypes`, through a compiled extension and
    inside OpenSSL. Our analyzer called all three "pure", and our audit hooks
    saw nothing for two of them. The supervisor could refuse each one, and the
    tool saw `Permission denied`.
  - Before the run, the analyzer predicts, so questions can be asked early and
    in batches. It resolves every call to the real object it refers to, never
    by name. A Python function is walked, whatever it is called. A C function
    is a leaf: it is either a known OS primitive, known pure, or unknown. An
    unknown leaf is a gap.
- **"Needs from the OS" is only complete if the tool starts with nothing**: its
  own process, an empty environment, no inherited handles. Environment
  variables live in process memory, and the kernel saw no request when one was
  read. A handle opened before the call needs no permission to use (Unix checks
  at `open`).
- **Not every system call is a resource.** Calls that name something outside
  the process (`open`, `connect`, `execve`, `unlink`, `kill`, ...) are. Calls
  that use a handle already granted (`read`, `write`) are covered by that
  grant. Calls internal to the process (memory, clocks, threads) are not
  resources. Any call on none of these lists is refused.
- **Semantics sit on top, never instead.** The OS-level request (connect to
  the socket, these bytes) is what is enforced. A domain name such as
  `pump start pump-1` can be granted only if the bytes actually sent are
  checked to be exactly that command. Docstrings can name the class; the
  message built by the code says which operation it is.


### 4.1 The vocabulary decides what counts

A resource is whatever falls into one of six classes, defined in
[vocab.py](vocab.py). Nothing outside these classes is treated as a resource.

| Class | Operations | Object, and how it is named |
| --- | --- | --- |
| `file` | read, write, delete, list, stat | absolute path, symlinks resolved |
| `env` | read, write | variable name |
| `net` | connect, listen | `host:port`, host in lower case, default port from the URL scheme |
| `proc` | exec | the program's real path (`shutil.which` for a bare name) |
| `db` | open | a SQLite database file, named like a file |
| `code` | exec | code that exists only at run time (`eval`, `exec`, a module loaded by name) |

`proc` and `code` are "code classes": an access to them is always opaque.

### 4.2 Before the run: the catalogue recognises accesses

The analyzer does not guess from names. [catalog.py](catalog.py) is a table
keyed by the Python function object itself: `builtins.open`, `os.remove`,
`subprocess.run`, `pathlib.Path.write_text` and so on (104 functions and 32
methods, each checked against its real signature and tested). When the walk reaches a call, the analyzer first works out
which function object the call refers to, following imports, aliases and
attribute access. `from os import remove as rm; rm(p)` and `os.remove(p)` reach
the same entry.

Each entry says:

- which class and operation the call performs;
- which argument names the object (or the receiver, for `Path(p).read_text()`);
- what the call returns: an open handle, content read from the resource, or nothing.

Some entries compute the operation from argument values:

- `open(p, mode)`: `r` gives read, `w`/`a`/`x` give write, `+` gives both, and an unknown mode gives both;
- `os.open(p, flags)`: the same, from the flags;
- `subprocess.run(..., shell=True)`: the program is `/bin/sh`.

The object is then named by `normalize_object` for its class. If the value that
names it is not known, the access is blind.

What happens to every other call:

| The call is to | The analyzer |
| --- | --- |
| a catalogued function or method | records an access (a node in the plan) |
| a pure function (on an allow-list: `len`, `str.upper`, `os.path.join`, `json.loads`, ...) | runs it on the known values, so names and branches stay known |
| a function defined in the tool's own module | walks into its source |
| a method on an open handle (`f.read()`, `conn.execute()`) | attributes it to the handle's access; it is not a new resource |
| anything else (a library we do not model) | records an "opaque call": not a resource in the plan, but watched by the monitor at run time |

The last row is the main limit: an unmodelled library that writes a file is
not in the plan. The monitor still catches it at run time (demo call 7).

### 4.3 While the run happens: the monitor's own definition

[monitor.py](monitor.py) does not use the catalogue. It uses Python's audit
events (PEP 578): `open`, `os.remove`, `socket.connect`, `subprocess.Popen`,
`sqlite3.connect`, `exec` and others, mapped to the same six classes. Reading an
environment variable raises no audit event, so `os.environ` is patched to
report reads. Python's own accesses (imports, bytecode caches) are recognised
and never checked. So the monitor finds resources the catalogue missed, from
the other side. Audit hooks are not a security boundary: native code and
`ctypes` can go around them. A kernel sandbox (Landlock) is the real boundary
against a hostile tool.

### 4.4 Classes created at run time

[runtime_classes.py](runtime_classes.py) turns the certain accesses of a plan
into slangGraph input for that call:

- a `class` block for each of the six classes, with `enforced_by framework`
  (the monitor), a normalizer that accepts the analyzer's canonical names, and
  one attribute, `source`;
- a tool block with one `need` line per operation; objects are passed as bound
  variables, so a path with spaces cannot break the manifest;
- a label per object with who chose it, so a Cedar policy can say
  `resource.source == "caller"`;
- the owner's side of the check (generated, permits the planned operations);
  the caller's Cedar policy is where the decision is made.

These are fixed classes declared per call. The engine does not yet invent new
domain classes (such as a `pump` behind a socket, as in example 05).

### 4.5 The plan

Since 2026-12-10 the plan is only the walker's own working state: `specialize.analyse`
builds it while it walks and drops it; the tests read it through `tests/walker.py`.
The engine works on `S` (docs/records.md). What follows is the phase 1 description.

For each access the plan records ([plan.py](plan.py)):

- **kind**: known, pivot, blind or opaque (§2);
- **guard**: which pivots decide whether it happens;
- **hops** from the start of the call;
- **source**: `tool` if nothing outside the tool's code influenced it, `caller`
  if an argument names the object or picks the branch, `data` if the content of
  a resource does.

The plan answers:

| Question | Method |
| --- | --- |
| Does the call touch anything? | `pure` |
| Can it be decided without reading anything? | `settled` |
| Is the operation list the whole story (no unmodelled calls either)? | `complete` |
| What can be asked now, with no risk of asking for something unused? | `ask_now()` |
| Which pivots should be read next, nearest first? | `next_to_unfurl()` (used by nothing since 2026-12-10) |
| Which unknown is nearest? | `nearest_unknown()` |

## 5. Early return and pruning

Wherever every operand is known, the analyzer computes the real result. A
branch whose condition is known is the only one visited; a loop over a known
list is unrolled. So:

- `lookup(key="red")` returns from a built-in table: the plan is empty, nothing is asked;
- `export(report="q4")` in local mode never mentions the token file or the upload program.

When a condition is not known, both branches are visited, and their accesses
carry a guard instead of being certain.

## 6. What has been built (summary)

The state on 2026-12-10, one pipeline (the loop). Test counts are per test module.

| Part | File | Tests |
| --- | --- | --- |
| Vocabulary and naming | `vocab.py` | `test_vocab.py`: 6 |
| Values with origins | `values.py` | through the others |
| The walker's node list | `plan.py` | through `test_specialize.py` |
| Analysis (`S`) | `specialize.py`, `handles.py` | `test_analyse.py`: 89, `test_analyse_two.py`: 103, `test_specialize.py` (the walk itself): 125 |
| Records and derived functions | `records.py` | `test_records.py`: 20 |
| Catalogue | `catalog.py` | `test_catalog.py`: 97, `test_catalog_loop.py`: 79 |
| Decision plane | `decide.py`, `judge.py`, `answer.py`, `session.py` | `test_decide.py`: 47, `test_questions.py`: 27, `test_judge.py`: 45, `test_answer.py`: 20, `test_session.py`: 36 |
| Class blocks and the owner's ceiling | `runtime_classes.py` | `test_runtime_classes.py`: 10 |
| Execution plane and twin | `execute.py`, `twin.py` | `test_execute.py`: 42, `test_twin.py`: 36 |
| The loop and the engine | `loop.py`, `engine.py`, `loop_executor.py` | `test_loop.py`: 16, `test_loop_examples.py`: 23, `test_loop_failures.py`: 34, `test_loop_properties.py`: 112, `test_review_fixes.py`: 9 |
| Domain classes | `domain.py` | `test_domain.py`: 43 |
| Programs and scripts | `programs.py`, `syscalls.py`, `scripts.py` | `test_programs.py`: 41, `test_programs_in_tools.py`: 59, `test_scripts.py`: 57, `test_windows.py`: 62, `test_mechanisms.py`: 13 |
| Optional failure analysis | `monitor.py`, `failure_analysis.py` | `test_monitor.py`: 48, `test_failure_analysis.py`: 22 |
| Examples | `examples/loop_tools.py`, `examples/loop_tools_live.py`, `examples/loop_demo.py`, `examples/tools.py`, `examples/motivation.py` | |

Total: 1321 tests, all pass. Run them with
`PYTHONPATH=workspace .uv-venv/bin/python -m unittest discover -s workspace/unfurl/tests -t workspace`.

The phase 1 table (2026-12-07: 450 tests, 15 expected failures) listed the first pipeline's executor
(`executor.py`), its plan-versus-real-run test over the 36 example tools, and its demo (`examples/demo.py`). All
three were removed on 2026-12-10. The example tools stay: `tests/tool_cases.py` keeps their calls, which
`test_twin.py` and `test_execute.py` run.

## 7. Known defects

This list was written for the first pipeline (phase 1, 2026-12-07). Entries that name `executor.py`,
`settled` or the plan describe code removed on 2026-12-10; the loop's own open defects are in the last
audit entry of DEVLOG.md.

The defects found on 2026-12-06 (skipped code reported as "touches nothing",
loops losing their body, recursion, `getattr`, `map(open, ...)`) were fixed in
phase 1. What remains, most serious first:

- **One call, many objects, one line in the plan** (sound only thanks to the
  monitor): `os.walk` and `Path.rglob` list every subfolder; `shutil.copytree`
  reads and writes every file inside; `os.makedirs` also creates the missing
  parent folders. The plan names only the top folder or the leaf. For
  `makedirs`, a legitimate call is stopped by the monitor while running.
- **Reading the whole environment** (`dict(os.environ)`) is not in the plan.
- **Wasted questions**: `shutil.move` on one disk never reads the source;
  `os.link` does not write its source. Both are planned anyway.
- **`os.path.exists` pivots cannot be resolved**: unfurling accepts reads only (phase 3, with the other unfurling work).
- **A write call's return value is unknown** (`r = shutil.copy(p, d); open(r)`),
  so using it turns the write into a pivot.
- **Relative paths are resolved when the plan is made**; a tool that calls
  `os.chdir` gets a wrong absolute name in the plan (the monitor catches the access).
- **Library calls that read the environment** (`os.path.expanduser`,
  `tempfile.gettempdir`) are not modelled.
- **slangGraph rejects some file names after a variable is bound**
  (`object_policy._bind` in `libs/`): names containing `}`, `@{x`, `{x}` or `{}`.
  A lone `{` is accepted. It fails closed: such a file cannot be used, and the
  report now says "refused before running" with slangGraph's reason.
- **A handle opened before the call is used with no question at all** (found
  2026-12-07).
  - The tool `note` writes through a log file opened when its module loads.
  - The analyzer finds no access, only the unmodelled calls
    `TextIOWrapper.write` and `TextIOWrapper.flush`.
  - The executor runs the tool, because the plan is "settled".
  - The monitor sees nothing, because a write through an open file raises no
    audit event.
  - The text was written under a policy that allows no file access. Fixed by
    decision 10 (Phase A).
- **Unmodelled library calls run without a question.** The executor refuses
  only plans that are not `settled` ([executor.py:309](executor.py#L309)), and
  `settled` ignores unmodelled calls (`complete`, [plan.py:183](plan.py#L183),
  does not, but only tests read it). Such calls are watched only by the audit
  hooks, which miss native code (`ctypes`, compiled extensions, OpenSSL). This
  goes against §4.0. Fixed by decision 9: the call becomes an `unknown` record
  (Phase A).
- **A raw socket is not recognised**: `socket.socket(...).connect(path)`, which
  example 05 uses, is an unmodelled call today, and the plan says "pure". The
  probe of 2026-12-07:
  - `socket.socket` is the only unmodelled call listed;
  - the `connect` and `sendall` on its result are not listed at all;
  - the plan is "settled", so the executor runs it;
  - only the monitor stopped the connect, and the pump received nothing.

  Without the optional module, nothing would stop it. Fixed by decision 8
  (Phase A).
- **The monitor does not refuse an event whose object it cannot name**; it only
  records it (fails open). It also sees nothing for:
  - `socket.sendto` over UDP;
  - `os.stat`, `os.access` and other existence checks;
  - SQLite `ATTACH DATABASE`;
  - a thread once started;
  - `os.environ._data`.
  And anything under Python's own folders (standard library, site-packages,
  the virtual environment) still counts as internal whoever reads it.
  The kernel boundary does not have these gaps ([docs/monitor.md](docs/monitor.md) §5, §6).
- **The analyzer and the monitor can name one endpoint differently**: the
  analyzer may say `localhost:PORT` where the monitor sees the address
  `127.0.0.1:PORT`. This gives a false refusal.
- **The `source` label is per object, not per operation.** If a tool reads a
  file and the caller names the same file for a write, Cedar sees `caller` for
  both ([docs/runtime-classes.md](docs/runtime-classes.md)).
- **A program is named by its resolved path** (`sh` is `/usr/bin/dash` here),
  so a hand-written policy must use that name ([docs/vocab-and-values.md](docs/vocab-and-values.md)).

Fixed on 2026-12-07, found while writing the component documents:
- naming `link/../a.txt` after the wrong file;
- any `.py` or `.pyc` file being exempt from checks, which let a tool read a
  `config.py`;
- `exec` of code compiled from an existing file being exempt;
- a bare program name's `PATH` read missing from the plan;
- five executor defects: the busy monitor, decorators not run, a report mix-up
  under concurrency, wrong outcome wording, and `build` failures leaving
  "pending".

## 8. Correctness properties and how they are tested

Phase 1 stated four properties of the first pipeline's plan: sound (a `complete`
plan lists everything the real run touches), no wasted question, fail closed (a
plan that is not settled is not run), and enforced (the monitor refuses an access
outside the grant). They were tested by running each example tool under the
monitor (`tests/test_plan_vs_run.py`), which was removed with that pipeline on
2026-12-10. The loop's own versions are P1 and P2 below, checked from outside by
the monitor in `tests/test_loop_properties.py`.

The loop adds six properties, P1-P6 in [docs/loop.md](docs/loop.md) §13:
- nothing is accessed before permission;
- no wasted question when every answer is yes;
- a no stops at once;
- the fewest rounds under the user's ordering rules;
- the next call asks nothing when its accesses fall inside stored permits;
- each change happens once, even when LangGraph re-runs the tool.

"Fail closed" becomes "pause at the stop". "Enforced" belongs to the gates for
the tool's own code, and to the optional module for library code.

## 9. Plan, in phases

Each phase has at most three Sonnet agents working at once, on disjoint files.
At the end of a phase the lead reads every report, runs every test, and fixes or
sends back anything wrong before the next phase starts.

### Phase D (planned 2026-12-17): hold, decide, act (decision 40)

Status: D1 and D2 done on 2026-12-17 (Python tools; DEVLOG.md). D3 (programs) and D4 (documents) are next.

**The gate for every step.** The user: "ensure that we still have the out of order permissions work because that is
flagship". After each step:
- the whole suite passes (baseline on 2026-12-17: 1321 tests, OK);
- the out-of-order trace of E1-E7 is unchanged: every question, in the same batch, asked at the same moment (before
  the run, or after the same performed access). The baseline is in the session scratchpad (`gate/baseline.txt`), made
  by `gate/ooo_trace.py`. E3's two deletes, for example, are asked together after the job file is read and before
  either delete;
- `examples/loop_demo.py --yes` gives the same counts: E1 3/0, E2 2/0, E3 5/0, E4 2/0, E5 5/0, E6 2/1, E7 3/0.

| Step | Who | Owns | Task | Done when |
| --- | --- | --- | --- | --- |
| D1 the model | lead | `hold.py`, `records.py` (the field `follow`), `tests/test_hold.py` | Walk once and hold (`reach`); the name read from the handle; what is there (number, count of names); the session's records and the engine's own changes; the check at the use, as a pure function; acting through a handle (open, create with `O_EXCL`, delete and rename after an identity check, list, stat). | The review's scenarios (S1-S14) pass as unit tests on real files. |
| | agent D1a | `catalog.py` (`follow` on the catalogue's access), `vocab.py`, `specialize.py` (the name and the record's `follow`), their tests | An entry action is named by the folder's resolved path plus the last name, not followed (T2). | `os.remove(link)` names the link; every entry action in the catalogue has `follow=False`; the gate holds. |
| D2 Python tools | lead | `execute.py`, `decide.py`, `loop.py`, `session.py` | Hold at the stop; record at a yes; the check at the use; act through the handle; the engine's own changes; check again, and log a defect, for a call that has no adapter. | The review's TOCTOU runs touch no file outside the question; the gate holds. |
| | agent D2a | `catalog.py` (an adapter per function; the engine's readers through a handle), `tests/test_through.py` | The tool's call made through the handle: `open`; `Path.open`, `read_*`, `write_*`; `os.remove`, `unlink`, `rmdir`, `mkdir`, `rename`, `replace`; `Path.unlink`, `rmdir`, `mkdir`, `rename`, `replace`, `touch`; `os.listdir`, `scandir`, `stat`, `lstat`, `chmod`. | Each adapter reaches the held file after a swap. |
| | agent D2b | `loop_executor.py`, `answer.py`, `engine.py`, `tests/test_one_call.py` | One call at a time per session (T3); the answerer prints and reads under a lock. | Two threads: questions never interleave; the T3 probe answers the right call. |
| D3 programs | at most 3 agents | `programs.py`, `syscalls.py`, `catalog.py` (`_emulate`), `scripts.py`, `vocab.py` (finding a program) | The supervisor holds, decides and performs through the handle. Stand-ins and windows hold at the open. Base-list opens are performed by the supervisor. An `execve` is checked at the next hold. A program is found with the call's `PATH` and folder, held, and started from the handle. A script is read through the handle. | The review's program probes (rm, cat, promised create, open then swap, helper by `env` and `cwd`); the gate holds. |
| D4 documents | agent | `docs/*.md` | planes.md, loop.md §4, programs.md, catalogue.md, design-points.md §6, how-it-works.md. | |

**Security review.** Corridor's `analyzePlan` (CLAUDE.md) is not available in this session, so the review is written
by hand, as it was for Phase A:
- Every `O_PATH` handle is closed when its use ends, or at the end of the session for a recorded one. The tool gets
  no handle except the file it asked for.
- Fail closed (decision 1). A walk that fails (permission, a loop of links) gives the tool the error its own call
  would have raised. An engine error at a use refuses the call.
- Every create the engine performs for a record that says "nothing" uses `O_EXCL`. A rename onto a path recorded
  "nothing" uses `RENAME_NOREPLACE`.
- Records hold numbers and paths only, never file content.
- `/proc/self/fd/N` is read only for handles the engine holds.
- Names in questions stay escaped (`answer.describe`).

### Phase 1 (done 2026-12-07): make the known part trustworthy

| Agent | Owns | Task |
| --- | --- | --- |
| 1A analyzer soundness | `specialize.py`, `values.py`, `tests/test_specialize.py` | Record gaps for skipped code; fix the loop-body loss, recursion, the `while` cut-off, `getattr`, sinks passed as values; per-item origins for literal lists. Turn the known-defect tests into passing tests. |
| 1B catalogue review | `catalog.py`, `tests/test_catalog.py` | Check every entry against the real signature; test each one; take the program from the first list item. |
| 1C end-to-end tests | `tests/test_plan_vs_run.py`, `tests/test_executor.py`, `tests/test_runtime_classes.py` | Plan versus real run for every example tool; the executor through `ToolNode` and Cedar; the generated manifests. |

Gate: all tests pass, or each remaining failure is a documented defect with a
reproduction. Result: 437 tests pass, 15 of them documented expected
failures. Review notes are in DEVLOG.md. The executor and the plan-versus-run
test of 1C were removed on 2026-12-10 with the first pipeline.

### Phases A-C (proposed 2026-12-07, later): the loop

These replace phases 2-4 below. Each phase has at most three Sonnet agents.

Revised on 2026-12-08 for the third version of loop.md: no gates, the record
`⟨where, action, resource, context, when⟩`, questions on standard input,
permits per session. A planning agent is to turn this table into a full
implementation plan, from loop.md and loop-examples.md; the prompt was given to
the user on 2026-12-08.

**The full plan is [docs/implementation-plan.md](docs/implementation-plan.md)**
(2026-12-08). It states decisions 23 and 24 as formal rules, with a claim
about what the loop preserves, and gives the modules, the agents of each
phase, and the tests. Where it and the table below differ, the plan is the
later one: it splits Phase A into three steps of three agents each, and
it follows decisions 27-37.

Before Phase A starts, the lead writes the shared types:
the record, exits, results, and derived fields. All three agents build on that
interface.

**Phase A: the loop on Python tools.** Done on 2026-12-08, in the phases of [docs/implementation-plan.md](docs/implementation-plan.md) §11 (0, A1, A2, A3); see DEVLOG.md.

| Agent | Owns | Task |
| --- | --- | --- |
| A1 the analysis output | `specialize.py`, `catalog.py`, `vocab.py`, their tests | Records with `when` and exits, for every access, named or `unknown::call` (decision 16; loop.md §7). Read-only opens placed at their first use; loops over a result become one record per item. Sockets (loop.md §9); handles opened before the call (§8). |
| A2 Cedar, answers and storage | new `permits.py`, `answer.py`, their tests | The verdict on each record in slangGraph's three checks (allow, no permit, forbid). The standard-input answerer and the always-yes answerer. Permits and learned manifest lines per session, removed when it ends (decision 22). An empty session must not reach slangGraph (object_policy.py:466). |
| A3 the loop and stops | new `loop.py`, `tests/test_loop.py` | Steps 1-4 of loop.md §3, then the run, with writes only in program order (decision 24). Stops at known records only: wait for an answer, hand a stand-in, hand a pinned value. The examples of loop-examples.md as end-to-end tests. A second call that asks nothing (P5). |

A1 and A2 can start together; A3 starts with stubs of both. The dry run in
[experiments/loop_dryrun/](experiments/loop_dryrun/) is the reference for A3's
behaviour.

**Phase B: meaning and programs.**

| Agent | Task |
| --- | --- |
| B1 domain classes | loop.md §11: rebuild example 05's `pump` class and manifest from its code. |
| B2 programs | Step a program with the seccomp supervisor (loop.md §10), each system call that names something outside as a record. The base policy for the loader; the stand-in and the swap at the first read; the environment decided at exec. The dry run's [binary_step.py](experiments/loop_dryrun/binary_step.py) does this for one program. Run warm runs under Landlock with the stored permits (old phase 2A). |
| B3 scripts and failure analysis | Read scripts with permission, pin them, then walk them: Python with the analyzer, shell with a small parser. Package the audit-hook monitor as optional failure analysis that reports accesses the analysis missed. |

**Phase C: forecasting programs, and the rest.**
- Forecast programs by interpreting them, after the prior-work searches the
  research rules require.
- Walk library Python code (old phase 2B).
- The old phase 3 items that remain: many objects in one call, and `stat` and
  `list` reads.
- The old phase 4: who chose it.

Where the old phase 2 went:
- 2A's seccomp supervisor becomes how programs are stepped (B2), and its
  staging is dropped (decision 12);
- 2B's identity down to the leaves continues later; until then, unknown leaves
  become `unknown` records;
- 2C becomes B2 and B3.

### Phase 2 (proposed 2026-12-07, superseded by Phases A-C): conservative resource identification

| Agent | Task |
| --- | --- |
| 2A discovery and enforcement | Discovery: the seccomp supervisor runs code we cannot read (programs, unmodelled native code) with every read asked first and every effect staged. Enforcement: connect our per-call grant to slangGraph's `LandlockSandboxExecutor` (workers start with nothing; files and TCP ports by Landlock; environment by what the worker is given), with class adapters for what Landlock cannot express (network hosts, Unix sockets such as the pump, database tables). |
| 2B identity down to the leaves | Resolve every call to its object; walk Python functions, including library code; build the table of C leaves (OS primitives in `posix`, `_io`, `_socket`, `_ssl`, `_sqlite3`, `_posixsubprocess`, ... and pure ones); an unknown leaf or an unmodelled call is a gap. Raw sockets. The executor asks the certain operations before the run and lets the boundary ask for the rest. |
| 2C semantics and code in files | For sockets, compute the bytes the code sends for this call and map them to a domain operation (docstrings and comments give names; an unknown protocol stays at the OS level); check the bytes at run time. Code in a file: ask to read it, pin the content, walk it (Python with this analyzer, SQL with SQLite's authorizer); other languages fall back to asking at the boundary. |

### Phase 3: unfurl for real (superseded: now Phase A, and the rest in Phase C)

- The executor reads the certain pivots (after asking, or when policy allows
  the read), runs the analysis again with their values, and repeats until the
  plan settles or a read is refused. The values read are pinned.
- Questions: batches ordered by hops; `stat` and `list` pivots; the measures
  "no wasted question" and "fewest stages"; an evaluation against a static list
  up front, ask at each use, and dry run then approve.
- The many-objects defects of §7.

### Phase 4: who chose it (now in Phase C)

Use the `source` label for the rule from the research notes: an access chosen
by data is allowed only if everyone who could have written that data may
perform it.

## 10. Open decisions

- **Inputs that change a message's shape (decided 2026-12-07: we build it, and
  do not claim it as new).** A tool may
  be honest and still be steered by an input: `set_flow {value}` with the value
  `5\ncalibrate 9` writes two commands. General check:
  1. Find each message the tool sends that contains outside input (data
     written, SQL, a shell command, a path, bytes on a socket).
  2. Build it a second time with a harmless stand-in for each outside input.
  3. Parse both with a parser for the message's format (lines, JSON, SQL
     tokens, shell tokens, path components) and compare their shapes.
  4. A different shape means the input left its slot: refuse, or ask, showing
     the real structure ("two commands: set_flow 5, calibrate 9").
  The probe caught a newline in a command file, `' OR '1'='1` in SQL, `; rm`
  in a shell command, and `../` in a path. It passed the JSON version, because
  `json.dumps` keeps the input inside a string. The format comes from the code
  (`json.dumps`, a trailing `\n`, `shell=True`, `sqlite3.execute`), and
  docstrings can confirm it ("one command per line"). Prior work: CANDID
  (CCS 2007, "programmer-intended query structure" mined with benign candidate
  inputs), Diglossia (CCS 2013, shadow values, isomorphic parse trees), Su and
  Wassermann (POPL 2006, input confined to its place in the parse tree). Those
  are for SQL in web applications.

- **Threat model (the user, 2026-12-07): tools are trusted for now**, as
  slangGraph already does for in-process tools ("intentionally trusted",
  `docs/security/manifests.md`). Their inputs are not: the handout asks whether
  "hostile inputs can escape inferred resource boundaries". An honest tool can
  still be steered by an input (`send_command` writes `f"{operation} {value}\n"`,
  so a value with a newline sends two commands). Checking the bytes sent is for
  that case and is postponed. The kernel boundary is still needed with honest
  tools, because it covers our analyzer's blind spots, not tool malice.

- **Resources must be discovered on the go (requirement, 2026-12-07).** The
  call starts with no resources and no permissions. Today a resource is
  whatever fits the six classes of §4.1, which is fixed in advance. The
  proposal below was adopted on 2026-12-08 (decision 15):
  - A resource is a name the tool needs someone else to resolve: a path (the
    file system), an address (the network), a program (the loader), a variable
    (the engine, if the environment is served), a table (the database).
  - Permission is needed at the moment of resolution. Unix checks a file's
    permission when it is opened, not when an open handle is used (verified).
  - The class is the namespace the name lives in, that is, who resolves it.
  - Discover by giving the tool nothing (own process, empty environment, no
    inherited handles) and standing in the middle of every resolution: the
    first time a name is resolved, that is a new resource.
  - The catalogue becomes a predictor (to ask before running, in batches); the
    boundary becomes the definition.
  - Deeper classes appear when a granted handle resolves names of its own:
    SQLite resolves table names, a pump socket resolves device ids.
  - Names chosen by library internals (the C library's `/etc/hosts`, CA
    certificates, the loader's `libc.so`) are infrastructure, decided once per
    deployment, not asked about.

- **Unmodelled library calls: decided 2026-12-07, conservative.** An unmodelled
  call is a gap in the plan. Such a call may run only under the system-call
  boundary, which asks or refuses at each new resolution. The current executor
  does not do this yet: it runs settled plans that contain unmodelled calls
  under the audit-hook monitor, which misses native code (phase 2A, 2B).
  Revised later the same day (decision 9). The boundary is optional, so an
  unmodelled call becomes a record of the generic class `unknown`. Like any
  other record, it is asked about or covered by a policy. Confirmed on
  2026-12-08 (decision 16): the analysis must output that record. Run-time
  checking is only failure analysis.
- **Who answers the questions (decided 2026-12-08, decisions 19 and 20).**
  ADR 0005 says approval "can add a restrictive fact but never grant missing
  authority".
  - The person at standard input answers. In development and tests, every
    question is answered yes.
  - In slangGraph's three steps for each line
    ([docs/loop.md](docs/loop.md) §3.2), a yes adds a permit to the caller's
    policy (`dac:envelope`), for the current session.
  - The owner's ceiling and the mandatory forbids cannot be answered away.
- **New domain classes.** The engine declares the six fixed classes. Inferring
  a class such as `pump` from a socket protocol is the professor's idea 1.
  Brought into scope on 2026-12-07 (decision 11, Phase B2).
