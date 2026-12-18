# The two planes, the twin, the loop and the engine

Code: [decide.py](../decide.py) (decision plane), [execute.py](../execute.py) and
[twin.py](../twin.py) (execution plane), [loop.py](../loop.py) (the messages),
[engine.py](../engine.py) (the composition).
Tests: [tests/test_decide.py](../tests/test_decide.py), [tests/test_execute.py](../tests/test_execute.py),
[tests/test_twin.py](../tests/test_twin.py), [tests/test_loop.py](../tests/test_loop.py).
The types they share are in [records.md](records.md).

Implements: decisions 12, 16, 18, 24, 28, 29, 34, 37 and 39 of [DESIGN.md](../DESIGN.md) §4.0, and
[loop.md](loop.md) §3 (the two planes and the rules R1-R5 and R7), §4 (pinning; there is no reading ahead since
decision 39), §13 (the properties P1-P6) and §15 (limitations). The plan they follow is
[implementation-plan.md](implementation-plan.md) §2.5-§2.7, §2.10 and §7.

## 1. What these parts are for

**The problem.** A tool may delete files, write to a database or start a program. Before it
does any of that, the person must be asked, and a "no" must stop it. But the tool's own
code decides what it does and in what order, and some questions can only be written once a
result is in hand (a job file says which files to delete). So two jobs are done, and they
are done in two different orders.

| | Decision plane | Execution plane |
| --- | --- | --- |
| Job | decide each record: Cedar first, then the person | perform each access |
| Works on | records (`S`) | real calls |
| Its order | by readiness (hops); ties in program order | program order, always; nothing ahead of the tool |
| Owns | the permits, the questions and answers, `refused` | `known`: the results |
| May touch a resource | never | yes, and nothing else does |
| Code | [decide.py](../decide.py) | [execute.py](../execute.py), [twin.py](../twin.py) |

Between them sits [loop.py](../loop.py), which only passes three messages. [engine.py](../engine.py)
puts the three together with the analysis, the judge, the answerer and the session store.

**Words used on this page.**

| Word | Plain meaning |
| --- | --- |
| acquire | a record is acquired when Cedar allows it, or the person says yes. A yes adds a permit, so Cedar allows the same access afterwards. |
| ask | print the question and read the answer on standard input ([judge-answer-session.md](judge-answer-session.md) §3) |
| stop | a place in the tool's code where the execution plane takes control: before each call the analysis listed |
| pin | the engine performs a read itself when the tool reaches it, keeps the result, and hands the tool that very result |
| twin | a copy of the tool's function, compiled from the same syntax tree, in which every call goes through a stop |
| refused | the call is over: a no, a forbid or an object that cannot be named. From then on nothing more is performed. |

## 2. The decision plane: `decide.py`

`Decisions` is a function of `S`, `known` and the permits of the session
([decide.py:92](../decide.py#L92)). It never performs anything. It is built with a judge (Cedar), an
answerer (the person), a store (permits), the caller and the tool's name
([decide.py:95](../decide.py#L95)).

### 2.1 What it keeps

| Field | Holds |
| --- | --- |
| `_acquired` | the `(action, object)` pairs that Cedar allowed or the person said yes to, during this call ([decide.py:113](../decide.py#L113)). Cedar is the real source: which accesses are acquired is whatever Cedar says with the session's permits. This cache only remembers what was decided during this call. |
| `questions` | what was asked, in order |
| `refused` | set once, when the call is refused. From then on every method raises it again ([decide.py:309](../decide.py#L309)). |

Acquired is by action and object, not by `where`. So the second delete of the same file in
a loop is already acquired when it comes.

### 2.2 `decide`: rules R1, R2 and R3

`decide(S, known, at)` ([decide.py:137](../decide.py#L137)) goes through the accesses of `S` in
program order. It skips an access that is already performed, is a template, is pruned,
has no resource value yet, or is already acquired. For each of the rest:

| Case | What happens |
| --- | --- |
| not ready (`hops > 0`) | `_peek`: ask Cedar. A verdict of `allow` is kept (the record is acquired); anything else is ignored. Nothing is asked and nothing is refused, because the record may still be pruned (R2). With this, a second call in the same session does not settle again for a record that needs no question, and the record is declared to slangGraph before the run. |
| ready, and a stream or datagram socket create | skipped: it is asked with the call that uses it (§2.3) |
| ready | `_acquire` |

`_acquire(access, S)` ([decide.py:219](../decide.py#L219)) gets a verdict from the judge, and:

| Verdict | Result |
| --- | --- |
| `allow` | acquired |
| `no permit` | asked (below) |
| `forbid` or `unnameable` | the call is refused at once, with no question (a yes cannot answer a mandatory forbid away) |

`_ask` ([decide.py:280](../decide.py#L280)) builds a `Question` and asks
the answerer. There is no limit on the number of questions. A no refuses the call (`no: <accesses>`). A yes adds, for each access, the
permit the judge says a yes adds and the manifest line, and declares the class
([decide.py:296](../decide.py#L296)). If the permit cannot be written (for example a control
character in the name) the call is refused (`cannot be stored`). Then the access is acquired.

Ready records are checked **in program order** (rule R3). This is a tie-break only: a
record that is ready is asked about even if it comes late in the code (rule R2, decision 29).

### 2.3 Sockets: one question for the create and the connect

A stream or datagram socket is created and then connected, and only the connect names
something outside the process ([loop.md](loop.md) §9). When `decide` reaches a record whose
`joined_to` gives a create that is not acquired yet, `_acquire` judges both, and asks one
`Question` carrying both accesses ([decide.py:185](../decide.py#L185)). A create that Cedar already
allows is left out of the question. A forbidden create refuses the call before anything is
asked.

### 2.4 No reading ahead (decision 39)

The decision plane cannot ask for anything to be performed. A record that waits on a read stays
undecided until the tool performs that read, in program order; the result comes back as `result`,
and `decide` runs again. Until 2026-12-10 it had `wanted`, `fetching` and `fetch_order`, with which
the loop had the execution plane read ahead of the tool (rule R6); they were removed with that rule.
`Waiting.test_the_decision_plane_has_no_way_to_ask_for_a_read` checks that they are gone.

### 2.5 `require`: a stop sees an access the forecast did not have

`require(access)` ([decide.py:156](../decide.py#L156)) decides exactly one concrete access, with no
`S`: the execution plane calls it (through the loop) when the real call differs from the
forecast, or the forecast record had no resource value yet (decision 34). It raises
`Refused` unless the access ends acquired.

### 2.6 Refusal and the log

- There is no budget: a call asks as many questions as its accesses need. (`Options.max_questions`, 100 per
  call, was removed on 2026-12-18; DESIGN.md decision 13.)
- `_refuse(reason)` ([decide.py:313](../decide.py#L313)) sets `refused`, logs it and raises it.
- Every verdict (marked `peek` when it came from `_peek`), question, answer and
  refusal is written to the session log ([decide.py:267](../decide.py#L267), [decide.py:317](../decide.py#L317)).
- Around them, `engine.Call` writes each call's `call` and `end` events, and every access the execution plane
  performs goes to `performed.jsonl` the moment it is performed (`execute.Performed`; DESIGN.md decision 41).

### 2.7 What it does not do

- **It does not make anything happen early.** It decides what is ready and waits for the tool's next
  result for the rest.
- **A record whose resource has no value is skipped.** If it is a real access, it is decided
  at its stop (`require`).
- **A forbid on a record that is not ready is not noticed until it is ready.** `_peek` keeps
  only an `allow`.
- **It does not limit the number of questions.** A call asks as many as its accesses need; the
  person ends a long run of questions with a no.

## 3. The execution plane: `execute.py`

`Execution` runs the tool and performs every access, in the tool's own order
([execute.py:163](../execute.py#L163)). It owns `known`, the result of every access performed so
far. It never decides: it asks the decision plane through the loop
(`peer.reached`, `peer.result`).

### 3.1 What it keeps

| Field | Holds |
| --- | --- |
| `known` | the result of each performed access, by `where` ([execute.py:171](../execute.py#L171)) |
| `performed` | every access performed, in order, with the result and who performed it: `"engine"` (a read it did itself) or `"tool"` (the tool's own call) ([execute.py:175](../execute.py#L175)). The engine performs reads only; every write was performed by the tool (rule R5). |
| `refused` | set once the call is refused ([execute.py:180](../execute.py#L180)) |
| `defects` | what did not go as forecast: a real access that differs from its record, a record that was not made, a write reached while an earlier access was neither performed nor pruned ([execute.py:180](../execute.py#L180)). Decision 34: the real access is decided and the difference is logged. |
| `S` | the latest analysis, set by the loop |

### 3.2 The message from the decision plane

- `refuse(reason)` ([execute.py:202](../execute.py#L202)): perform nothing more. The first reason is kept.

Until 2026-12-10 there were two more, `can_fetch` and `fetch`, with which the engine read ahead of
the tool and pinned the result (rule R6). Decision 39 removed them: every access is performed when
the tool reaches it.

### 3.3 What a stop does: `at` and `_stop`

The twin ([§4](#4-the-twin-twinpy)) calls `Execution.at(key, fn, *args)` before every call in the tool. `key` is the
position of the call in the file. `at` ([execute.py:270](../execute.py#L270)):

1. If the call is refused, raise `Refused` ([execute.py:272](../execute.py#L272)). Nothing is performed,
   not even in the tool's own `except` or `finally` (R5).
2. Find the `Site` for `key` ([execute.py:281](../execute.py#L281)) and ask whether `S` lists an access
   there (a **place**). If not, `_beyond` ([execute.py:292](../execute.py#L292)): if the analysis walked
   into this helper function, run the helper as its own twin with the call site pushed on
   `via`; otherwise just make the call. **A place the analysis did not list is never checked.**
3. If it is a place, `_stop` ([execute.py:353](../execute.py#L353)):

| Step | What happens |
| --- | --- |
| a. name what the call really does | `_real` applies the catalogue entry of the real function to the real arguments ([execute.py:327](../execute.py#L327)). If it makes no access at all, the call is made, and a forecast access there is a defect. |
| b. compare with the forecast | `_access_for` ([execute.py:523](../execute.py#L523)) gives, per part, the record when it agrees. When the name or the action differs, the difference is a defect and the real access is the one decided. When the record had no name yet (it waited on a result), the real name is used and it is not a defect. A forecast part that the call does not make is a defect. |
| c. a script | a shell given a script: the engine reads the script once, after the decision plane allowed the read, and pins its bytes; the shell runs that copy ([execute.py:369](../execute.py#L369)) |
| d. ask | `_reached` for each access: the loop decides it if it is not acquired, or raises `Refused` ([execute.py:372](../execute.py#L372)) |
| e. a repeatable read the engine does itself (R7) | one access, a read in `REPEATABLE`, a sink with `replay`, no handle, a reader, not yet in `known`: the engine reads the snapshot itself, records it (`performed` by `"engine"`), calls `result`, and returns the replay. The tool never performs this read, and gets exactly what the analysis will see ([execute.py:375](../execute.py#L375)). If the reader fails (the file is missing, too large, or not a regular file), step f makes the tool's own call, which shows the real error. |
| f. the tool's own call | in the tool's own order. A write reached while an earlier access is neither performed nor pruned is logged as a defect (`_released`, [execute.py:599](../execute.py#L599)); the tool's order stands. The result goes into `known` and `performed`, then `_result` tells the decision plane. A failure is stored and raised again unchanged. |

Until 2026-12-10 a step between b and d handed the tool a result the engine had read ahead. It was
removed with reading ahead (decision 39).

For a pinned open, the tool gets a **real file object** of the type and mode it asked for,
over a private in-memory copy (`os.memfd_create`) that carries the original name
([catalogue.md](catalogue.md) §8.5). So `f.read()`, `for line in f` and `with` all work.

### 3.4 Passes and helper functions

The `item` of a `where` is the pass number of each loop around the call. The twin wraps each
`for` in `with __unfurl__.loop(KEY) as L:` and iterates over `L.each(iterable)`, and each
`while` condition becomes `L.tick() and (test)`. So the execution plane counts passes the
same way the analysis numbers them: from 1, outermost loop first ([execute.py:113](../execute.py#L113),
[execute.py:236](../execute.py#L236)). A comprehension's iterable goes through `Execution.each`
([execute.py:239](../execute.py#L239)). The `via` of a `where` is the stack of helper call sites that
`_enter` pushes ([execute.py:310](../execute.py#L310)).

### 3.5 Refusal

Once refused, every stop raises `Refused` and performs nothing. `Refused` derives from
`BaseException`, so `except Exception:` in the tool does not catch it; a `finally:` block still
runs, and its calls are stops that raise again ([execute.py:272](../execute.py#L272)). A `Refused` that
comes from inside a helper is not recorded as that call's failure ([execute.py:398](../execute.py#L398)).
What was already performed stays done: there is no undo (decision 12).

### 3.6 Release: rule R5

The engine never performs a write: the tool's own control flow *is* program order, and the
tool reaches a write only after running the code before it. `_released` ([execute.py:599](../execute.py#L599))
checks this at the write, and logs a defect when the analysis's order was wrong. It does not
count a template, an `unknown::code` record, or a record that depends on a condition not yet
decided, because they may not happen at all.

### 3.7 What it does not do

- **It does not follow threads the tool starts.** The current call is found through a context
  variable; a new thread has none, so what it does is passed through. Checked on 2026-12-08:
  a tool that starts a thread which calls `os.getcwd()` makes stops only for `Thread`, `start`
  and `join`. The analysis lists one `unknown::code` record at the `Thread(...)` call when the
  thread's function touches a resource ([analyzer.md](analyzer.md) §11.10), so that call is
  asked about; what the thread does is not stopped at.
- **A read whose catalogue entry has no `replay` is performed by the tool.** Reads such as
  `os.stat`, `Path.stat`, `os.scandir`, `Path.iterdir`, `gzip.open` have an action in
  `REPEATABLE` (or a reader) but no `replay`, so step e does not apply, and the tool performs the
  read itself, once (`ReviewFixesTest.test_a_read_the_engine_cannot_hand_back_is_performed_once`).
  Before decision 39 such a read could be performed twice: once ahead by the engine, then by the
  tool.
- **A tool that cannot be twinned is not turned into one `unknown::code` record.**
  `TwinError` for the tool itself reaches `Call.run` as an ordinary exception: the questions
  are asked, then the outcome is `raised`. Checked with a generator tool on 2026-12-08. For a
  helper, `_enter` refuses the call ([execute.py:315](../execute.py#L315)).
- **`unknown::code` is not stopped at**: it has no call to stop at. It is asked about before
  the tool runs, and its code runs unwatched ([execute.py:105](../execute.py#L105)).
- **A read through a file opened before the call** is decided at its own stop. Its `context`
  reads `RUN`, because what it returns depends on the file's position, which only the tool has
  ([analyzer.md](analyzer.md) §11.8).

## 4. The twin: `twin.py`

`twin_of(fn)` compiles a copy of the function in which the engine can take control before
each call ([twin.py:569](../twin.py#L569)). It is built from the analysis's own syntax tree
(`specialize._function_ast`), so a site means the same node to both ([twin.py:510](../twin.py#L510)).

### 4.1 What the rewrite does

The rewrite is `_Rewrite` ([twin.py:166](../twin.py#L166)). `KEY` is the node's `(line, col, end_line,
end_col)`: file lines, and columns of the dedented source.

| In the tool | In the twin | Code |
| --- | --- | --- |
| `f(a, *b, k=c, **d)` | `__unfurl__.at(KEY, f, a, *b, k=c, **d)`; the callee and the arguments are evaluated in the original order. `super()` and `globals()` with no arguments are left alone. | [twin.py:224](../twin.py#L224) |
| `x[k]` (read) | `__unfurl__.at(KEY, operator.getitem, x, k)` (this is how `os.environ["X"]` gets a stop) | [twin.py:232](../twin.py#L232) |
| `x[k] = v`, `x[k] += v`, `del x[k]` | `setitem`, `getitem` then `setitem`, `delitem` | [twin.py:271](../twin.py#L271), [twin.py:290](../twin.py#L290), [twin.py:308](../twin.py#L308) |
| `a in b`, `a not in b` | `operator.contains` through a stop, operands in the order written | [twin.py:238](../twin.py#L238) |
| `for t in xs:` | `with __unfurl__.loop(KEY) as L:` around `for t in L.each(xs):` (async: `aeach`) | [twin.py:326](../twin.py#L326) |
| `while test:` | `while L.tick() and (test):` | [twin.py:338](../twin.py#L338) |
| a comprehension's iterable | `__unfurl__.each(KEY, iterable)` | [twin.py:348](../twin.py#L348) |
| `locals()`, `vars()`, `dir()`, `eval(source)`, `exec(source)` | handled by the dispatcher from the tool's own frame | [twin.py:104](../twin.py#L104) |

`__unfurl__` (the dispatcher) and `__unfurl_op__` are looked up as globals of the tool's
module, so `_install` puts them there once ([twin.py:136](../twin.py#L136)). The dispatcher finds the
current call through a context variable (`CURRENT`, [twin.py:56](../twin.py#L56)). With no call in
progress it passes everything through, so a twin is the plain function until an
`Execution` is running it.

### 4.2 Building and running one

- `twin_code(fn)` builds the code once per code object and caches it ([twin.py:547](../twin.py#L547)).
  It compiles the tree twice, without and with the rewrite, and checks that the plain
  compilation matches the loaded function (`_shape`). If the file has changed since it was
  imported, the twin is refused (`TwinError`). Closures, `global` and `nonlocal` keep working,
  because the twin has the same free variables.
- `running_as_twin(fn)` ([twin.py:589](../twin.py#L589)) is for a decorated tool: for the length of the
  block, the code of the function under the decorators is swapped for the twin's, and put back
  afterwards, also on an error. The decorator itself runs as written. The swap is under a
  lock, re-entrant, and shared by threads.
- `Execution.run(fn, args)` ([execute.py:208](../execute.py#L208)) sets `CURRENT`, runs `fn(**args)` inside
  `running_as_twin`, and resets `CURRENT`. For an `async def` tool it returns a coroutine, and the call
  is current for the length of that coroutine.

### 4.3 Where a stop is not made

- A generator, an async generator, a generic function, and a function with no readable
  source cannot be twinned ([twin.py:510](../twin.py#L510), [twin.py:459](../twin.py#L459)).
- A single `a in b` is a stop; a chained `a in b in c` is not ([twin.py:240](../twin.py#L240)).
- A subscript store is a stop when it is the target of an assignment (`=`), of `+=`, or of
  `del`. It is not a stop as a loop or `with` target (`for d[k] in xs`, `with f() as d[k]`)
  ([twin.py:232](../twin.py#L232)). Checked on 2026-12-08: a tool with `for d["k"] in [1, 2]`,
  `d["a"] = 1` and `1 in [1] in [[1]]` made one stop, for `setitem` of `d["a"]`.
- A generator function nested in the tool is left without pass counters ([twin.py:216](../twin.py#L216)).
- A thread the tool starts is not followed (§3.7).
- A lambda cannot be twinned on its own (`Staleness.test_a_lambda_cannot_be_twinned_alone`); a
  lambda inside the tool is rewritten with the tool and its calls are stops (checked on
  2026-12-08).

## 5. The loop: `loop.py`

`Loop` passes the three messages and decides nothing ([loop.py:40](../loop.py#L40)).

| Message | From to | Where it is |
| --- | --- | --- |
| `reached(a)` | execution to decision | `Loop.reached` ([loop.py:78](../loop.py#L78)) |
| `result(a, r)` | execution to decision | `Loop.result` ([loop.py:90](../loop.py#L90)) |
| `refuse` | decision to execution | `Execution.refuse`, called when `Refused` goes by ([loop.py:112](../loop.py#L112)) |

```
settle(at):  S := analyse(tool, arguments, known)          # prune, unroll loops, use the results so far
             decide(S, known, at)                          # R1-R3: Cedar, then the person
             return S
begin():     settle()                           # before the tool runs: a Refused here means the tool never runs
reached(a):  if a is acquired, return; settle(at = a.where); if still not acquired, require(a)
result(a):   analyse; if a record that is not acquired waits on a, settle()
```

- **`settle`** ([loop.py:67](../loop.py#L67)) runs the analysis again each time, so pruning, unrolling and
  the use of the results so far all come from the analysis, not from state the loop keeps (decision
  D1 of the plan). It analyses once and decides once: nothing is fetched, so there is nothing to go
  round for (decision 39). Until 2026-12-10 it repeated, fetching one wanted read each time.
- **`reached`** is called from a stop for an access that is not acquired. It settles with `at`
  set to that `where`, which makes a value only the tool computes (`RUN`) count as known for
  that access, then falls back to `require` for the real access.
- **`result`** settles *inside the stop of the access* when a record that is not acquired waits
  on its result ([loop.py:90](../loop.py#L90)). In E6 the question about the order file is asked right after
  the `UPDATE` returns, before the next line, `con.commit()` (decision 29). In E3 the deletes are
  asked right after the tool reads the job file, and the report right after it reads `REPORT_MODE`.
- A `Refused` that passes through is sent to the execution plane once ([loop.py:112](../loop.py#L112)).

The execution plane's side is a `Protocol` ([loop.py:31](../loop.py#L31)): `known`, `S`, `refuse`. Tests use a
fake one.

## 6. The engine: `engine.py`

`call_tool(fn, args, who=, judge=, answerer=, store=)` runs one call through both planes
and returns an `Outcome` ([engine.py:188](../engine.py#L188)). It never raises for a refusal or the
tool's own error.

`Call` is the same in two steps, for a caller that must act between deciding and running
([engine.py:66](../engine.py#L66)):

```python
call = Call(fn, args, who=..., judge=..., answerer=..., store=...)
if call.begin():                 # the decision plane settles before the tool runs; False if refused
    granted = call.granted()     # the accesses acquired before running, one per (action, object)
    outcome = call.run()         # the tool runs as its twin; stops ask what is left
```

`Outcome` ([engine.py:36](../engine.py#L36)) holds: `end`, `value`, `error`, `reason`, `questions`,
`performed`, `defects`, `S`, and two properties, `writes` (every write performed, which is
only ever by the tool) and `asked`.

| `end` | When |
| --- | --- |
| `returned` | the tool returned |
| `refused before running` | a no, a forbid or an object that cannot be named in `begin`; the tool never ran |
| `refused at a stop` | a refusal at a stop, after the tool started. Also when the tool caught the `Refused` itself (`except BaseException`) and returned: nothing was performed after the refusal, but the call is still refused, because its value rests on an answer that was no ([engine.py:163](../engine.py#L163); added after the property tests of Phase A3 found it) |
| `raised` | the tool's own error, or a `TwinError` (§3.7) |

`fn` may be a decorated tool: the analysis reads the innermost function, and the call runs the
tool as written, with the innermost function's code replaced by its twin. An `async def` tool
is run with `asyncio.run` ([engine.py:156](../engine.py#L156)). `Execution.run` is tested with an async
tool (`Entry.test_an_async_tool_is_run_as_a_coroutine`); running one through `call_tool` was not checked
for this page. `asyncio.run` cannot be called from inside a running event loop.

### 6.1 One real run

The tool is E3 `cleanup` with two names in its job file, run with real Cedar and a questioner
that lists `srv/data` each time it is asked (a script run by hand on 2026-12-08):

```
asked: file::read   <root>/home/alice/jobs/tonight.txt   | files left in data: ['a.csv', 'b.csv']
asked: env::read    REPORT_MODE                          | files left in data: ['a.csv', 'b.csv']
asked: file::delete <root>/srv/data/a.csv                | files left in data: ['a.csv', 'b.csv']
asked: file::delete <root>/srv/data/b.csv                | files left in data: ['a.csv', 'b.csv']
asked: file::write  <root>/var/log/report.txt            | files left in data: ['a.csv', 'b.csv']
end: returned; files after: []; performed: engine reads of the job and REPORT_MODE, then tool delete, delete, write
```

All five questions come before the first delete is performed. With a no on the report write,
the outcome is `refused before running`, nothing was deleted, and `performed` holds only the
engine's two reads (the job and `REPORT_MODE`). E6 `reserve` with a no on the order file: the three questions are
asked in order (open, `UPDATE`, order file); the third comes after the `UPDATE` was performed
by the tool; the outcome is `refused at a stop`; the stock is unchanged (the `UPDATE` was not
committed) and no order file was written.

### 6.2 What it does not do

- **It is not the slangGraph host executor.** The docstring names `loop_executor.py`
  ([engine.py:5](../engine.py#L5)). That file is Phase A3 work (agent A7) and was still being written
  when this page was; it is not described here. `granted()` is the list it turns into a manifest
  ([implementation-plan.md](implementation-plan.md) §8.1).
- **`engine.py` does not write the `call` permit.** `judge.call_permit` exists
  ([judge-answer-session.md](judge-answer-session.md) §2.5), and `Call` never calls it. A call that
  reaches slangGraph's own authorizer with no resource lines needs one (decision 31). When this
  page was written, `loop_executor.py` called it ([loop_executor.py:229](../loop_executor.py#L229)).
- **No session end.** The store removes its files at exit (`atexit`), but `call_tool` does not
  end the session; the caller does (`loop_executor.py` closes it, per its docstring).
- **Programs without source** are handled by the stepper (`programs.py`, Phases B and C), started by the
  execution plane for `subprocess.run` and the like: see [programs.md](programs.md). (This line said they
  were not handled when the page was written, before Phase B.)

## 7. Properties and tests

The properties of [loop.md](loop.md) §13, and what checks each:

| Property | Checked by |
| --- | --- |
| P1 nothing before permission | `Refusal` (execute): a forbid before the first write leaves nothing; a refusal from the decision plane stops every later call |
| P2 no wasted question | `StartOrder.test_performed_pruned_and_template_records_are_skipped` (decide), and the fixtures run through `loop` |
| P3 a no stops at once | `ANoStopsEverything` (loop): a no at each question of each example asks nothing more, performs nothing more, and the writes are a prefix of the full run's |
| P4 questions before changes (only those that wait on a write, or on a read placed after one) | `FixturesAgainstTheReference` and `test_e3_the_report_is_asked_after_the_deletes` (loop); E3 and E6 with real Cedar (`WithRealCedar`) |
| P5 the next call asks nothing | the fixtures' warm runs; `Verdicts.test_a_stored_permit_answers_the_next_call_with_no_question` (decide); `WithRealCedar.test_a_stored_permit_is_found_by_cedar_on_the_next_call` |
| P6 each change happens once | `ProgramOrder.test_a_multi_part_call_is_reached_part_by_part_and_performed_once` and `Pinning.test_the_tool_sees_what_the_engine_read_at_the_stop` (execute); `ExampleTools` (execute, twin): with a decision plane that says go to everything, every tool leaves the same files and gives the same value as the plain tool |

Run (the counts are of 2026-12-10; all `OK`):

```
PYTHONPATH=workspace .uv-venv/bin/python -m unittest discover -s workspace/unfurl/tests -t workspace -p "test_<name>.py"
```

| File | Tests | What it checks |
| --- | --- | --- |
| [test_decide.py](../tests/test_decide.py) | 46 | `StartOrder` (what is asked first, per fixture, and that a second pass asks nothing); `Verdicts` (allow, forbid, unnameable, a no, a yes stores a permit, a line and the class; the log); `Sockets` (the create is asked with its connect); `Waiting` (E3's report is decided only once its name is read; the plane has no way to ask for a read); `Require` (a concrete access; every method raises after a refusal). With a fake judge. |
| [test_loop.py](../tests/test_loop.py) | 15 | `FixturesAgainstTheReference` (every run of E1-E7 matches the reference loop event for event; E3's report is asked after the deletes); `ANoStopsEverything`; `OnlyMessages` (the loop only passes messages; `result` settles only when a record waits on it); `WithRealCedar` (E3 and E6 with the real judge; a forbid refuses with no question) |
| [test_execute.py](../tests/test_execute.py) | 42 | `Pinning` (a repeatable read is performed by the engine at the stop and handed back; a failing or too large read is the tool's own call; no way to read ahead), `Refusal`, `ProgramOrder`, `Places`, `Passes` (item numbers match the analysis's, nested loops, `via` through helpers and methods), `Forecast` (a real access that differs is a defect and the real one is decided), `Environment`, `Entry` (decorated and async tools), `ExampleTools` (every tool and case behaves as the plain tool) |
| [test_twin.py](../tests/test_twin.py) | 36 | `Positions` (a stop exactly at the sites the analysis names), `PassThrough` (a twin with nothing listening is the plain function: closures, `global`, `super()`, `eval`), `Rewrites`, `Decorated`, `AsyncAndGenerators`, `Staleness` (a changed file is refused), `ExampleTools` |

**`engine.py`** is not covered by the four files above: `test_loop` and `test_execute` exercise the
loop and the execution plane with fakes of each other. When this page was first written, nothing
ran `call_tool` at all, and §6.1 was checked by running it by hand. The Phase A3 tests
([tests/test_loop_examples.py](../tests/test_loop_examples.py), [tests/test_loop_properties.py](../tests/test_loop_properties.py),
[tests/test_loop_failures.py](../tests/test_loop_failures.py)) now do; they were still being written, and are not
described here. `test_loop_properties.py` is organised by the properties of the table above
(classes `P1...` to `P6...`, and `ClaimOfSection28` for the claim of [implementation-plan.md](implementation-plan.md) §2.8).
