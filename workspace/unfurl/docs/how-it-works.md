# How unfurl works, in pictures

Status: 2026-12-10. **Start here.** This page shows how the parts fit together and which name means what.
The other documents go into one part each; this one says where each part sits.

## 1. One pipeline: the analysis and the loop

There is **one executor**, the loop's, fed by **one analysis**. (Until 2026-12-10 a first pipeline from phase 1,
`UnfurlHostExecutor` in `executor.py`, sat beside it; it was removed. Older entries of DEVLOG.md still talk about it.)

```
                           THE ANALYSIS  (one walker: specialize.py, class `_Specializer`)
            reads the tool's source code with this call's argument values, the way you trace code on paper;
                                    it never runs the tool
                                               │ analyse(fn, args, known)
                                               ▼
                         S: a list of records  (records.py)
                         Access, Cond (condition), Exit, in the order the tool reaches them
                                               │
                                               ▼
                    ┌──────────────────────────────────────────────────────┐
                    │ THE LOOP   LoopHostExecutor   loop_executor.py       │
                    │ made by  secure_loop(...)                            │
                    │ • asks Cedar, then the person, as soon as each       │
                    │   record can be asked, wherever it is in the code    │
                    │ • runs the tool as its "twin", in program order: it  │
                    │   stops only at the places the analysis found, and   │
                    │   nothing is performed ahead of the tool             │
                    │ • remembers each yes for the session                 │
                    │ docs: loop.md, planes.md, records.md,                │
                    │   judge-answer-session.md                            │
                    └──────────────────────────┬───────────────────────────┘
                                               │
                                 slangGraph's ToolNode (its host executor)
```

```python
security, executor = secure_loop(TOOLS, policy=POLICY)  # loop_executor.py
ToolNode(TOOLS, security=security)
```

### Which name means what

| You will read | It is | File |
| --- | --- | --- |
| the analyzer, the analysis, the walker | the code reader in `specialize.py`; its entry point is `analyse()` | [specialize.py](../specialize.py) |
| `analyse()`, `S`, records | the analysis output the engine works on | [specialize.py](../specialize.py), [records.py](../records.py) |
| the plan | the walker's own node list while it walks; dropped by `analyse()`, read by the walker's tests | [plan.py](../plan.py) |
| the loop executor, `LoopHostExecutor`, `secure_loop()` | the loop, plugged into `ToolNode` | [loop_executor.py](../loop_executor.py) |
| the engine, `Call`, `call_tool()` | the loop for one call, without slangGraph (tests use it directly) | [engine.py](../engine.py) |
| the decision plane, `Decisions` | decides each record: Cedar, then the person | [decide.py](../decide.py) |
| the execution plane, `Execution` | performs each access, in the tool's own order | [execute.py](../execute.py) |
| the loop, `Loop` | passes three messages between the two planes, nothing else | [loop.py](../loop.py) |
| the twin | a copy of the tool's function whose calls go through a stop | [twin.py](../twin.py) |
| the judge | asks Cedar about one record, through slangGraph's own authorizer | [judge.py](../judge.py) |
| the answerer | asks the person on standard input (or always says yes, in tests) | [answer.py](../answer.py) |
| the session store | keeps each yes as a Cedar permit for the session | [session.py](../session.py) |
| the stepper | runs a compiled program one system call at a time | [programs.py](../programs.py) |
| the monitor | optional failure analysis: what really happened, seen through Python's audit hooks | [monitor.py](../monitor.py), [failure_analysis.py](../failure_analysis.py) |

## 2. One call through the loop, from the top

```
 the agent asks:  cleanup(job_path="/home/alice/jobs/tonight.txt")
        │
        ▼
 ToolNode  (slangGraph)                                       tool_node.py:1612 hands the call to the host executor
        │
        ▼
 LoopHostExecutor.invoke                                      loop_executor.py:215
        │
        ├─ 1 decide   engine.Call.begin()                     before the tool runs: ask everything that can be
        │             (picture 3)                             asked now. A no here → the model sees
        │                                                     "Access denied by security: unfurl:refused:..."
        │                                                     and the tool never starts.
        │
        ├─ 2 declare  engine.Call.granted()                   one manifest line per record already allowed
        │
        ├─ 3 check    slangGraph's ObjectPolicyHostExecutor   the same lines, decided once more by slangGraph;
        │                                                     all were allowed one by one, so all pass
        │
        └─ 4 run      engine.Call.run()                       the tool runs as its twin; a stop asks only
                      (picture 4)                             what could not be asked before
        │
        ▼
 ToolMessage with the tool's result back to the agent
```

## 3. Before the tool runs, and after each result: "settle"

The analyzer runs again after every new result, so what it knows grows. The decision plane asks about every
record that is **ready**: everything its question needs is known (in the documents' terms, its hops are 0),
wherever the record sits in the code. Nothing is read ahead of the tool (decision 39): a new result comes only
from the tool's own progress.

```
 analyse(tool, arguments, known)  ──►  S, the records
     │
     ▼
 DECISION PLANE (decide.py): each ready record, in program order
     Cedar allows it   ──► fine
     Cedar forbids it  ──► the call is refused
     no permit yet     ──► ask the person:  yes ──► a permit is stored for the session
                                            no  ──► the call is refused
     │
     ▼
 before the run: the tool may start.  After a result: the tool goes on from where it stopped.
```

Example E3, `cleanup` (the job file lists `a.csv` and `b.csv`; the report's name is in `REPORT_MODE`, read at
line 8, after the deletes):

| When | What the analyzer knows | Asked |
| --- | --- | --- |
| before the tool runs | the job file and `REPORT_MODE` are named; the deletes need the job's lines; the report needs `REPORT_MODE` | Q1 read the job file, Q2 read `REPORT_MODE` |
| the tool has read the job file | the deletes are now named: `a.csv`, `b.csv` | Q3 delete `a.csv`, Q4 delete `b.csv` |
| the tool has deleted both and read `REPORT_MODE` | the report's file and text are known | Q5 write the report |

Four questions come before the first delete. Q5 comes after both deletes, because the name it needs is read
after them: a no to Q5 leaves the deletes done. That is the cost of not reading ahead
([design-points.md](design-points.md) §6).

## 4. While the tool runs: the twin and its stops

The tool does not run as written. It runs as its **twin**: the same code, but every call goes through
`__unfurl__.at(...)` first. `at` stops only where the analysis put a record, and passes everything else
straight through.

```
 tool source:     os.remove(path)
 twin (twin.py):  __unfurl__.at(SITE, os.remove, path)
                          │
                          ▼
 EXECUTION PLANE: Execution.at                                   execute.py:300
     the call was refused earlier?            ──► raise Refused (nothing more happens)
     no record at this place?                 ──► just call os.remove(path)
     not allowed yet?                         ──► tell the decision plane ("reached"): it may ask now
     a read the engine can do itself?        ──► the engine reads, the tool gets the copy (pinned)
     otherwise                                ──► call os.remove(path) for real, keep the result, and tell the
                                                  decision plane ("result"): what waited on it may be asked now
```

The two planes talk only through three messages. `loop.py` passes them:

```
          DECISION PLANE (decide.py)                      EXECUTION PLANE (execute.py, twin.py)
          decides, out of program order;                  performs, in program order;
          never touches a file                            never decides
                     ▲  │                                            │  ▲
     reached, result │  │ refuse                                     │  │
                     │  └────────────────────────────────────────────┘  │
                     └──────────────────────────────────────────────────┘
```

There is no message to perform something early: the decision plane can only wait for the tool's next result.

Example E6, `reserve` (an `UPDATE`, then a file that depends on whether it changed a row):

```
 DECISION PLANE                                  EXECUTION PLANE                       the tool's line
 ──────────────                                  ───────────────                       ───────────────
 Q1: open stock.db and run the UPDATE            (the tool has not started)
     (writes through one handle: one question,
     decision 38)  → yes
                                                 connect to stock.db                   reserve.py:5
                                                 UPDATE → it changed 1 row             reserve.py:6
                 ◄───── result: 1 row ─────────
 Q2: write orders/sku-7.json → yes
     (asked here, before the commit, because
     only now is it known that this file is
     written)
                 ─────────── go on ───────────►
                                                 commit                                reserve.py:7
                                                 write orders/sku-7.json              reserve.py:9
```

A no to Q2: the tool stops inside line 6, the commit never runs, and the database throws the `UPDATE` away.

## 5. Compiled programs: stepped by the kernel

The analyzer cannot read a compiled program. When a tool runs one (`subprocess.run`), the execution plane runs
it under the **stepper**: the kernel holds each system call that names something outside the program (open a
file, connect, delete), and the stepper turns it into a record.

```
 tool:  subprocess.run(["/usr/local/bin/push", "staging"])
          │   the analyzer sees one record: run the program push
          ▼
 EXECUTION PLANE → programs.Stepper (programs.py) runs push under seccomp
          │
          │  each held system call becomes a record
          ▼
 WINDOW (Phase C): opens for writing, sockets and connects are held with a "promise"; what the program
                   then writes or sends to them stays in that promise
                   (the program goes on as if they worked; nothing happens outside yet)
                   ... until the program needs something real, such as a read
          │
          ▼
 DECISION PLANE decides the whole window at once
          ├── no  ──► nothing of the window happens; the program is stopped
          └── yes ──► the window is performed, in order; the program goes on
```

Example: a compiled pump client asks `pump::calibrate pump-1`, with its socket's create, connect and send, as
**one** question, before the pump receives a single byte.

## 6. The parts and their documents

```
 slangGraph ToolNode
       │
 loop_executor.py  LoopHostExecutor ............................... (this page §2)
       │
 engine.py  Call: begin → granted → run ............................ planes.md §6
       │
       ├── specialize.py  analyse() → S ............................. analyzer.md §11
       │      ├── catalog.py  which Python call touches what ........ catalogue.md (§8 for the loop)
       │      ├── vocab.py, values.py  names and values ............. vocab-and-values.md
       │      ├── handles.py  files opened before the call .......... analyzer.md §11
       │      ├── domain.py  domain classes (pump) .................. domain.md
       │      └── scripts.py  shell scripts ......................... scripts-and-failure-analysis.md
       │
       ├── records.py  the record types and the rules ............... records.md
       │
       ├── loop.py  the three messages .............................. planes.md §5
       ├── decide.py  DECISION PLANE ................................ planes.md §2
       │      ├── judge.py  Cedar, through slangGraph ................ judge-answer-session.md
       │      ├── answer.py  the person, on standard input ........... judge-answer-session.md
       │      └── session.py  the session's permits .................. judge-answer-session.md
       └── execute.py  EXECUTION PLANE .............................. planes.md §3, §4
              ├── twin.py  the tool's twin ........................... planes.md §4
              └── programs.py, syscalls.py  stepping programs ........ programs.md
```

How each part is implemented, step by step and on the examples: [analyzer.md](analyzer.md) §12 (how the
records are made), [domain.md](domain.md), [programs.md](programs.md),
[scripts-and-failure-analysis.md](scripts-and-failure-analysis.md). No language model is used anywhere: everything
is read from the code, and Cedar decides.

For the rules behind all this (why questions come in this order, why writes keep the tool's order), read
[loop.md](loop.md) §2 and §3.
