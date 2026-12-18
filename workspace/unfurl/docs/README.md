# unfurl documents

One document per component. [DESIGN.md](../DESIGN.md) holds the decisions and
the plan; [DEVLOG.md](../DEVLOG.md) records what was built, day by day.

**New here? Start with [how-it-works.md](how-it-works.md)**: the whole thing in pictures, and which name means what
(analyzer, executor, loop executor, engine, planes).

There is one pipeline: the loop, `LoopHostExecutor` in [loop_executor.py](../loop_executor.py), plugged into
slangGraph's `ToolNode`. The first pipeline of phase 1 (`UnfurlHostExecutor` in `executor.py`, the plan with
`specialize()`, the manifest from `runtime_classes.build`) was removed on 2026-12-10.

[loop-examples.md](loop-examples.md) runs the loop on the user's own examples.

## One tool call through the loop, and which document covers each part

```
   the tool's code, this call's arguments, and `known` (the results so far)
                                  │
                                  ▼
            analysis: analyse()  ──►  S: access, condition and exit records, in program order
            [analyzer.md] §11, [catalogue.md] §8. The types, and what is derived from them: [records.md]
                                  │   (both planes read S)
                 ┌────────────────┴────────────────┐
                 ▼                                 ▼
        decision plane                      execution plane
        decide.py                           execute.py, twin.py
        asks the judge (Cedar), then        performs every access in program order,
        the person; the session store       as the tool's twin, never ahead of it;
        keeps each yes; decides every       hands the tool a pinned copy of what
        record that is ready, out of        it read [planes.md] §3, §4
        program order
        [judge-answer-session.md], [planes.md] §2
                 ▲                                 │
                 └──── reached, result ────────────┘      loop.py passes the three messages:
                 ──── refuse ─────────────────────►       reached and result go up, refuse goes down
                                                          ([planes.md] §5); engine.py joins everything ([planes.md] §6)
```

## Reading order

For someone new to the project, in this order:

1. [how-it-works.md](how-it-works.md): the whole thing in pictures: one call through the loop, the two planes, and which name means what.
2. [loop.md](loop.md): what the loop does and why, in plain terms, with the user's rules.
3. [loop-examples.md](loop-examples.md): the algorithm on the seven examples E1-E7.
4. [records.md](records.md): the types, and how "ready", "pruned" and "hops" are worked out.
5. [analyzer.md](analyzer.md) §11 and [catalogue.md](catalogue.md) §8: how `S` is produced.
6. [judge-answer-session.md](judge-answer-session.md): how an access is checked, asked about and remembered.
7. [planes.md](planes.md): the two planes, the twin, the loop and the engine.
8. [implementation-plan.md](implementation-plan.md): the formal rules, the module map and the phases.

[analyzer.md](analyzer.md) §1 to §10 and [catalogue.md](catalogue.md) §1 to §7 describe the walk that the analysis
is built on (it was first written for the first pipeline); [plan.md](plan.md) is the walker's own node list;
[monitor.md](monitor.md) is the optional failure analysis.

## The documents

| Document | Component | Code | Status |
| --- | --- | --- | --- |
| [how-it-works.md](how-it-works.md) | the whole thing in pictures: one call through the loop, the two planes, programs; which name means what | all | overview (2026-12-09; one pipeline since 2026-12-10) |
| [motivation.md](motivation.md) | why questions are asked out of order: a help-desk tool where a no asked in order leaves a half-closed ticket; and whether real agent tools look like this | [examples/motivation.py](../examples/motivation.py) | example (2026-12-09) |
| [design-points.md](design-points.md) | the design in six points, on the help-desk example: threat model; in order and out of order; the two planes and their orders; how access, condition and exit records are made and when one can be asked; which questions are asked first; limits | all | summary (2026-12-09), with real runs |
| [slides/design-points-slides.tex](slides/design-points-slides.tex) | Beamer slides on the idea: questions out of order, execution in program order. One 16-line program (`close_ticket`) pinned on the left of the code slides; its records and three engine runs are real output | design-points.md | slides (2026-12-10, third version after the user's review); compiled by the user on Overleaf (pdfLaTeX), not here |
| [loop.md](loop.md) | the loop the engine follows: the analysis finds every access, Cedar decides, the tool stops only where a question must wait; the access record; the ordering algorithm; pinning (no reading ahead since decision 39); what a yes adds and for how long; programs and scripts; unknown calls | the modules of the rows below | design (fourth version, with decision 39). Built, for tools with Python source (Phases 0, A1, A2): the tuples and the two planes (§2, §3), pinning at the tool's own place (§4; reading ahead was built, then removed on 2026-12-10), what a yes adds and stores (§3.2, §6), `unknown` records, handles opened before the call and sockets (§7 to §9). Programs, scripts and windows (§10) and domain classes (§11) were built in Phases B and C; see the rows below. Not built: a scope wider than the exact object (§5), walking library code and reading C extensions (§7, beyond the catalogue's lists). |
| [loop-examples.md](loop-examples.md) | the user's ordering examples run through the loop: each tool's code, its access records, the questions, a compiled program stepped for real, the stored manifest and permits | [experiments/loop_dryrun/](../experiments/loop_dryrun/) | dry run (Cedar real; analysis output written by hand); regenerated 2026-12-10 with decisions 29, 32, 38 and 39, so its questions are the engine's |
| [implementation-plan.md](implementation-plan.md) | how the loop is built: the formal rules for `when`, the two kinds of dependency and acquire/release; a claim that the order of writes is preserved; modules, phases and agents, tests | all the modules below | plan (2026-12-08); Phases 0, A1 and A2 done, A3 in progress; the user's answers are in its §14 |
| [records.md](records.md) | the shared types of the loop (access, condition, exit, `where`, `Expr`, `known`, `Analysis`, the decision vocabulary) and the functions derived from them (`waits`, `hops`, `ready`, `pruned`, `released`) | [records.py](../records.py) | built (Phase 0); the read-ahead functions removed 2026-12-10 |
| [planes.md](planes.md) | the decision plane, the execution plane and the twin, the loop that passes the three messages, and the engine that joins them; what a stop does; refusal; limitations | [decide.py](../decide.py), [execute.py](../execute.py), [twin.py](../twin.py), [loop.py](../loop.py), [engine.py](../engine.py) | built (Phase A2, and the engine by the lead); `engine.py` is run end to end by the Phase A3 tests, which are still being written |
| [judge-answer-session.md](judge-answer-session.md) | the judge (slangGraph's authorizer, one record at a time, two probes), the answerer (standard input, escaping, defaults), and the session store (permits, lines, classes, log) | [judge.py](../judge.py), [answer.py](../answer.py), [session.py](../session.py) | built (Phase A1) |
| [domain.md](domain.md) | domain classes: how `identify` finds a class such as `pump` in a tool's code, step by step; how one message becomes `pump::calibrate pump-1`; how the decision plane uses it; no language model | [domain.py](../domain.py) | built (Phase B) |
| [domain-llm.md](domain-llm.md) | domain classes made with a language model, from docstrings, annotations and the requests a tool sends: templates from the analysis, the model's proposal, the checks that fix the grouping, call time with no model, and how it lets questions about HTTP requests come before the writes | none yet | design (2026-12-09); not built; two decisions open for the user |
| [programs.md](programs.md) | compiled programs: stepping with seccomp, the held and internal system calls, the base lists, the stand-in, windows of held calls; real transcripts | [programs.py](../programs.py), [syscalls.py](../syscalls.py) | built (Phases B, C) |
| [scripts-and-failure-analysis.md](scripts-and-failure-analysis.md) | shell scripts read, analysed and run from the approved copy; the optional failure analysis | [scripts.py](../scripts.py), [failure_analysis.py](../failure_analysis.py) | built (Phase B) |
| [analyzer.md](analyzer.md) | the analyzer: works out what a call will touch, before it runs. §1 to §10: the walk and its node list; §11: `analyse()`, which outputs the loop's records, takes `known`, and names handles opened before the call | [specialize.py](../specialize.py), [handles.py](../handles.py) | built; §11 added in Phases A1 and A2; one mode since 2026-12-10 |
| [catalogue.md](catalogue.md) | the lists the analyzer looks calls up in; when they are made and used. §8: the loop's entries (sockets, statements, snapshot, read and replay, calls only the running tool can value) | [catalog.py](../catalog.py) | built; §8 added in Phases 0 to A2 |
| [plan.md](plan.md) | the walker's own node list: accesses, kinds, gaps | [plan.py](../plan.py) | built; working state of the walk, not an output of the engine |
| [vocab-and-values.md](vocab-and-values.md) | the six resource classes, how objects are named, known and unknown values | [vocab.py](../vocab.py), [values.py](../values.py) | built |
| [runtime-classes.md](runtime-classes.md) | the class blocks, the normalizer and the owner's ceiling every manifest of the engine uses | [runtime_classes.py](../runtime_classes.py) | built; `build` and `CallManifest` removed 2026-12-10 |
| [monitor.md](monitor.md) | the in-process run-time check, with Python audit hooks: the optional failure analysis | [monitor.py](../monitor.py) | built; misses native code |
| [kernel-boundary.md](kernel-boundary.md) | the planned run-time check at the system-call level, and the staged dry run of programs | [experiments/kernel_boundary/](../experiments/kernel_boundary/) | experiments only |
| [input-shapes.md](input-shapes.md) | checking that an input stayed in its slot (one command stays one command) | [experiments/kernel_boundary/shape_check.py](../experiments/kernel_boundary/shape_check.py) | decided; experiment only |
| [tests.md](tests.md) | what each test file checks, and the known defects they record | [tests/](../tests/) | built |
| [examples.md](examples.md) | the example tools and the loop's demo | [examples/](../examples/) | built |

## Words used everywhere

| Word | Meaning |
| --- | --- |
| tool | a Python function an AI agent can call |
| resource | something outside the tool that it needs from the operating system: a file, an environment variable, a network address, a program, a database |
| access | one place where a call asks for a resource, written `class::operation object`, for example `file::write /home/alice/report.txt` |
| plan | the walker's own list of the accesses one call can make ([plan.md](plan.md)); the engine works on `S` |
| unfurl | perform a read that later questions depend on, then analyse again; since decision 39 only the tool's own progress does it |
| access record (in [loop.md](loop.md)) | `⟨where, action, resource, context, when⟩`: one access the call can make, at a place in the code; any field may depend on the result of an earlier access (`@n`) |
| waits, hops | waits: every earlier access a record depends on, along the whole chain; hops: how many of those have not been performed yet |
| ready, pruned | ready: hops is 0, so it can be asked now; pruned: it will not happen on this call, so it is never asked |
| stop | a place where the tool waits for an answer. It is where the two planes meet. |
| twin | a copy of the tool's function, compiled from the same syntax tree, in which every call goes through a stop ([planes.md](planes.md) §4) |
| acquired | a record is acquired when Cedar allows it or the user says yes ([planes.md](planes.md) §2) |
| fetch | removed on 2026-12-10 (decision 39): the decision plane asked the execution plane to perform a read ahead of the tool. Nothing is performed ahead of the tool now. |
| verdict | what slangGraph's checks say about one record: `allow`, `no permit`, `forbid` or `unnameable` ([judge-answer-session.md](judge-answer-session.md) §2) |
| snapshot, replay | a snapshot is the plain-data copy of an access's result that `known` keeps; a replay builds what the call returns to the tool from the pinned snapshot ([catalogue.md](catalogue.md) §8.4) |
| decision plane, execution plane | the part that decides each record (Cedar, then the user), in order of readiness; and the part that performs each access, in program order. They exchange three messages ([loop.md](loop.md) §3). |
| condition record, exit | `⟨where, test⟩`: one `if`, `while`, `match` or `except` test; `⟨where, when⟩`: a place where the call ends |
| window, promise | for a program without source: the system calls held until the program needs a real value; a promise is the result a held call is given meanwhile ([loop.md](loop.md) §10) |
| pinned | a value the engine read for the tool at the tool's own place (or a script it read before a shell runs it); the tool gets that very value |
| session | there is one: the life of the engine. A yes lasts for it. |
| Cedar | the policy language slangGraph uses to decide each access |
