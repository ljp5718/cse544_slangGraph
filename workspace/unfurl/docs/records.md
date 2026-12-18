# The shared types: `records.py`

Code: [records.py](../records.py). Tests: [tests/test_records.py](../tests/test_records.py),
with the fixtures [tests/loop_fixtures.py](../tests/loop_fixtures.py) and the reference loop
[tests/loop_reference.py](../tests/loop_reference.py).

Implements: decisions 16, 17, 23, 24, 26, 27, 28, 29, 32, 37 and 39 of
[DESIGN.md](../DESIGN.md) §4.0, and [loop.md](loop.md) §2 (the tuples and what is derived
from them), §3 (the rules R5 and R7, as far as they can be written as functions of the
records; R6 was dropped by decision 39) and §9 (a socket create is asked together with the call that uses it). The
formal statement is [implementation-plan.md](implementation-plan.md) §2 and §5.

## 1. What this module is for

The engine has three parts that must agree on one vocabulary:

- the **analysis** ([analyzer.md](analyzer.md)) reads a tool's code and says what the call can do;
- the **decision plane** ([planes.md](planes.md) §2) decides whether each of those things is allowed;
- the **execution plane** ([planes.md](planes.md) §3) performs them.

`records.py` is that vocabulary. It holds the types the three share, and a set of small
functions that work out, from those types alone, things such as "which of these accesses
can be asked about now". **Nothing in it touches a file, a socket or the user.** It imports
only the standard library. This is on purpose: the decision plane can be tested with no
files at all, because it is a function of the records.

## 2. Words used on this page

| Word | Plain meaning |
| --- | --- |
| tool, call | a Python function an AI agent may use; one use of it with given arguments |
| principal | the user the call is made for, here `alice` |
| resource | something outside the tool that it needs from the operating system: a file, an environment variable, a network address, a program, a database |
| access | one place where the call uses a resource, written `class::operation object`, for example `file::delete /srv/data/a.csv`. A **read** only returns information (`read`, `list`, `stat`, `recv`); every other access is a **write** ([records.py:65](../records.py#L65)). |
| permission, permit | Cedar is a policy language. A `permit` rule says "this principal may do this action to this resource". An access is allowed when a permit covers it. See [judge-answer-session.md](judge-answer-session.md). |
| analysis | the part that reads the tool's code, with this call's arguments, and outputs `S` below. It never runs the tool. |
| `S` | the analysis output for one call: a sequence of items in the order the tool reaches them (program order) |
| record | an item of `S`. There are three kinds: an access, a condition, an exit. |
| `known` | the results of the accesses performed so far. The analysis is run again with `known`, so values it did not have become known. |
| stop | a place in the tool's code where the engine takes control for a moment ([planes.md](planes.md) §3) |

## 3. One call, as records

The tool is E3 `cleanup` ([examples/loop_tools_live.py:63](../examples/loop_tools_live.py#L63)): it
reads a job file that lists names, deletes each name under `/srv/data`, then writes a report
to the file the variable `REPORT_MODE` names.

```python
def cleanup(job_path: str) -> str:
    with open(job_path) as job:
        names = [line.strip() for line in job if line.strip()]
    for name in names:
        os.remove(under("srv/data", name))
    with open(os.environ["REPORT_MODE"], "a") as out:
        out.write(f"removed {len(names)} files\n")
    return "done"
```

This is the output of `specialize.analyse` for it, before anything is performed, abridged
(`@n` is the position in `S`; the paths are under a temporary folder `<root>`; produced on
2026-12-08 by a script run by hand, not by a test):

```
@1  loop_tools_live.py:64          file::read   <root>/home/alice/jobs/tonight.txt   when=[]   hops=0
@2  loop_tools_live.py:65, item each  cond      line.strip()
@3  loop_tools_live.py:67, item each  file::delete  <object of os.remove() computed from @1>   hops=1
@4  loop_tools_live.py:68          env::read    REPORT_MODE                           when=[]   hops=0
@5  loop_tools_live.py:68          file::write  <object of open() computed from @4>      hops=2
@6  loop_tools_live.py:70          exit
```

- `@1` and `@4` can be asked at once: nothing they name waits on a result (hops 0).
- `@3` is a template: "one delete for each name in the job". Its resource is a text that
  says which results it is computed from. It has one hop: the job read.
- `@5` is the report write. Its resource waits on `@4` (which file), and its data waits on
  `@1` (how many names: `len(names)`). Two accesses must be performed before it can be asked:
  hops 2.

Once the job read is in `known`, the analysis is run again, and the template is replaced by
one record per name. The job read has hops 0 and `@5` has hops 1:

```
@1  file::read   <root>/home/alice/jobs/tonight.txt   hops=0
@2  file::delete <root>/srv/data/a.csv   (item 1)     hops=0
@3  file::delete <root>/srv/data/b.csv   (item 2)     hops=0
@4  env::read    REPORT_MODE                          hops=0
@5  file::write  <object of open() computed from @4>      hops=1
@6  exit
```

## 4. The types

### 4.1 Markers and constants

| Name | Meaning | Code |
| --- | --- | --- |
| `MISSING` | the value of an expression the analysis does not have; false in a test | [records.py:55](../records.py#L55) |
| `RUN` | a mark in `Expr.reads`: the value only the running tool has (the clock, a random number, what a file object that was open before the call gives next). It is known at the access's own stop and nowhere earlier. | [records.py:59](../records.py#L59) |
| `EVERY` | in `Where.item`: a template record that stands for every pass of a loop whose items are not known yet | [records.py:62](../records.py#L62) |
| `READ_OPERATIONS` | `read list stat recv`: what `is_read` tests | [records.py:65](../records.py#L65) |
| `REPEATABLE` | `file::read file::list file::stat env::read`: reads the engine performs itself when the tool reaches them, by name, and hands the tool a pinned copy of (R7; [planes.md](planes.md) §3.3 step e) | [records.py:70](../records.py#L70) |
| `JOINED_SOCKET_KINDS` | the socket kinds whose create is asked together with the call that uses it | [records.py:73](../records.py#L73) |

`Refused` ([records.py:73](../records.py#L73)) is the exception raised inside the tool once a call
is refused. It derives from `BaseException`, so a tool's own `except Exception:` does not
swallow it ([planes.md](planes.md) §3.5).

### 4.2 A place: `Site` and `Where`

A `where` names an item of `S`. It is the "name" the other tuples use.

| Type | Fields | Meaning |
| --- | --- | --- |
| `Site` ([records.py:90](../records.py#L90)) | `file, line, col, end_line, end_col` | one node of the tool's syntax tree. The end position is part of the identity because two calls can start at the same column: `os.path.basename(p).upper()` (decision D8 of [implementation-plan.md](implementation-plan.md) §3). `str(site)` is `file.py:line`. |
| `Where` ([records.py:108](../records.py#L108)) | `site, via, item, part` | a site, plus: `via`, the call sites of the helper functions the analysis walked into (outermost first); `item`, one pass number per enclosing loop, counted from 1, or `EVERY` in a template; `part`, the index among the accesses one call makes (`shutil.copy` reads one file and writes another at one site) |

`Where.covers(other)` ([records.py:137](../records.py#L137)) is true when `other` is this place or
one pass of this template. The execution plane uses it to find the record for the pass the
tool is really in.

`str(where)` reads like `cleanup.py:7, item 1` or `cleanup.py:7, item each`
([records.py:123](../records.py#L123)). This is the text shown in a question.

### 4.3 An expression: `Expr`

`resource`, `context` and `test` are expressions ([records.py:148](../records.py#L148)):

| Field | Meaning |
| --- | --- |
| `text` | what to show: the value, or a description such as `<object of os.remove() computed from @1>` |
| `value` | the value, or `MISSING` |
| `reads` | the `Where` of every access whose result the value depends on, and possibly `RUN` |

If `value` is present, every access in `reads` has been performed: the analysis computed the
value from their results. If `value` is `MISSING`, the expression **waits** on `reads`.
`Expr.of(value, text, reads)` makes the first kind, `Expr.wait(text, reads)` the second.

### 4.4 Requirements: `Is` and `After`

`when` is a set of requirements ([loop.md](loop.md) §2). There are two kinds.

| Type | Meaning | Delays |
| --- | --- | --- |
| `Is(cond, value)` ([records.py:180](../records.py#L180)) | the condition record `cond` must have this value: `True` or `False` for `if`, `while`, `and`/`or`, `assert` and "the `try` body raised"; the number of the case, from 0, for `match` | the question, and so the performing |
| `After(access)` ([records.py:192](../records.py#L192)) | the access goes through the handle that `access` opens, so it cannot be performed before it | only the performing ("happens after"); not counted by `waits` or `hops` |

`always` is the empty set. `Is` names its condition by the condition's `where`, not by the
condition object, so requirements stay hashable and small (a choice the lead made while
writing the types; DEVLOG, Phase 0).

### 4.5 The three items

| Type | Fields | What it is |
| --- | --- | --- |
| `Access` ([records.py:206](../records.py#L206)) | `where, action, resource, context, when` | one access the call can make. `action` is `class::operation`; `cls` and `op` split it. `context` is what else the question shows: the data written, a statement, a program's arguments. |
| `Cond` ([records.py:228](../records.py#L228)) | `where, test` | one `if`, `while`, `match`, `assert` or `except` test. `test.value`, when present, is what the test came to: a bool, or for `match` the number of the case. |
| `Exit` ([records.py:240](../records.py#L240)) | `where, when` | a place where the call ends: a `return` of the tool, an uncaught `raise`, `sys.exit`. Its `when` holds `Is` requirements only. |

`Item` is any of the three ([records.py:250](../records.py#L250)).

### 4.6 Results and `S`

| Type | Meaning |
| --- | --- |
| `Result(value, failure)` ([records.py:254](../records.py#L254)) | what an access gave back: a snapshot of its value, or the failure it raised. A snapshot is plain data; it is never a live object (a cursor becomes its row count, [catalogue.md](catalogue.md) §8.4). `failed` is true when `failure` is set. |
| `Known` ([records.py:269](../records.py#L269)) | a mapping from `Where` to `Result`: every access performed so far. Not the same `Known` as in [values.py](../values.py), which is the analysis's own "known value". |
| `Analysis` ([records.py:273](../records.py#L273)) | `S`: the items in program order, with an index by `where`. Two items with the same `where` raise `ValueError`. It also carries `notes`. |

`Analysis` methods: `position`, `item` (by `where`), `accesses`, `conditions`, `exits`,
`before(where)` (every item earlier in program order), `sites()` (the places that carry an
access), and `matching(where)`, which gives the access at `where` or the template that
covers it ([records.py:322](../records.py#L322)).

### 4.7 The decision vocabulary

These carry no logic; the decision plane, the judge, the answerer and the session store all
use them ([judge-answer-session.md](judge-answer-session.md)).

| Type | Meaning |
| --- | --- |
| `VerdictKind`, `Verdict(kind, reason)` ([records.py:334](../records.py#L334), [records.py:342](../records.py#L342)) | what slangGraph's checks say about one record: `allow`, `no permit` (worth asking), `forbid` (refused, no question), `unnameable` (the object cannot be written as a name), with slangGraph's own reason |
| `Caller(user, roles, session)` ([records.py:350](../records.py#L350)) | who the call is for. There is one session (decision 30); `session` is a label. |
| `Scope(kind, text)` ([records.py:359](../records.py#L359)) | what a yes covers. Only `Scope.exact(name)` is built (decision 33). |
| `Question(who, tool, accesses)` ([records.py:371](../records.py#L371)) | one question: one record, or a socket create joined to its connect |
| `Answer(yes)` ([records.py:380](../records.py#L380)) | the reply |
| `Permit(user, session, tool, action, scope, where, origin)` ([records.py:385](../records.py#L385)) | one permit in the caller's policy, from a yes (`origin="answer"`) or written by the engine (`origin="call"`, decision 31) |
| `Line(tool, cls, op, obj, where)` ([records.py:400](../records.py#L400)) | one stored manifest line (decision 21), kept as fields |
| `LiveCall(fn, args, kwargs)` ([records.py:411](../records.py#L411)) | a call the tool is about to make, with its real arguments, as a stop sees it |

## 5. The derived functions

**Derived, never stored** (decision 28, and the user's rule "derive, don't store"): none of
these is a field. Each is computed from `S` and `known` when it is needed, so it cannot
drift from them.

### 5.1 Conditions and exits

| Function | Answers | Code |
| --- | --- | --- |
| `is_read(action)` | does this action only return information? | [records.py:420](../records.py#L420) |
| `holds(req, S)` | does the requirement `c = v` hold? `True`, `False`, or `None` while `c` has no value | [records.py:425](../records.py#L425) |
| `ruled_out(item, S)` | is some `Is` requirement of the item decided and false? | [records.py:443](../records.py#L443) |
| `taken(exit, S)` | is every requirement of the exit decided and true, so the call ends there? | [records.py:448](../records.py#L448) |
| `pruned(item, S)` | does it never happen on this call? True when a requirement is false, or an exit before it is taken, or it goes through the handle of a pruned access | [records.py:453](../records.py#L453) |

Example, E2 `summarize` (the tool opens `abc.txt`, reads `DEBUG`, and returns if it is
`"false"`). Output of the analysis, with the `DEBUG` read performed and its result `"false"`:

```
@3  cond   debug == 'false'    value=True
@4  exit   when=[@3=True]      taken=True
```

Everything after `@4` is pruned: the analysis does not even list it.

### 5.2 Dependencies

| Function | Answers | Code |
| --- | --- | --- |
| `needs(item, S)` | the accesses the item's question needs the value of: the reads of its resource and context, of the conditions in its `when`, and of the conditions of every exit before it that is not ruled out | [records.py:473](../records.py#L473) |
| `waits(item, S)` | the whole chain: `needs`, and what those need, and so on. Pruned accesses drop out. | [records.py:497](../records.py#L497) |
| `hops(item, S, known, at)` | how many accesses in `waits` are not performed yet. A `RUN` mark in the item's own fields adds one until the tool is at the item (`at` is its `where`). | [records.py:514](../records.py#L514) |
| `ready(item, S, known, at)` | `hops == 0`: its resource, its data and whether it happens are all known. It can be asked now. | [records.py:526](../records.py#L526) |
| `handle_of(access)` | the access whose handle this one goes through (its `After`), if any | [records.py:542](../records.py#L542) |

`After` is not in `needs`. Counting it would make every question wait for the access before
it, since any access may fail (decision 24, [loop.md](loop.md) §2).

Example, E6 `reserve` ([examples/loop_tools_live.py:95](../examples/loop_tools_live.py#L95)): it
opens a database, updates a stock row, and only writes the order file if the update changed
one row. Output of the analysis, cold (abridged):

```
@1  db::open     <root>/srv/shop/stock.db
@2  db::write    <root>/srv/shop/stock.db   when=[after @1]   context=UPDATE stock SET ... AND n > 0
@3  cond         cur.rowcount == 1          (no value yet)
@4  file::write  <root>/srv/shop/orders/x1.json   when=[@3=True]   hops=1
@5  exit         when=[@3=True]
@6  file::write  <root>/srv/shop/backorders.txt   when=[]          hops=1
@7  exit
```

- `@2` is `after @1`, and has hops 0: it can be *asked* with `@1`, but only performed after it.
- `@4` waits for the update (`@3` reads `cur.rowcount`, which is the result of `@2`).
- `@6` has `when=[]` but hops 1: it comes after the exit `@5`, which is not ruled out, and
  `needs` adds that exit's condition. The tool might have ended at `@5`, so asking about `@6`
  before `@2` is performed would be a wasted question.

### 5.3 Release

`released(access, S, known)` ([records.py:531](../records.py#L531)): every access before it in
program order is performed or pruned (rule R5). The execution plane uses its own version of
this test ([planes.md](planes.md) §3.6); it is here so the rule can be tested on its own.
Whether the call was refused is the execution plane's flag, not part of this test.

### 5.4 No reading ahead (decision 39)

Until 2026-12-10 this section held rule R6, when the engine may perform a read before the
tool reaches it: `wanted_ahead` (the decision plane's half: the read is acquired and a record
not yet acquired waits on it), `safe_ahead` (the execution plane's half: no handle, repeatable,
and no earlier access not yet performed may change what it reads, `clash`), and the two helpers
of the fetch order, `decides_exit` and `decides_condition`. Decision 39 dropped the rule, and
the functions were removed: the engine performs every access when the tool reaches it, so a
record that waits on a read is ready only once the tool has performed that read.

### 5.5 Sockets

A stream or datagram socket is created in one step and connected in another, and only the
second names something outside the process ([loop.md](loop.md) §9). So the create is not
asked alone; it is asked together with the connect, bind or send that uses it.

- `socket_kind(access)`: the kind (`unix/stream`, `inet6/dgram`, ...) of a `socket::create` whose
  resource is known ([records.py:551](../records.py#L551));
- `asked_alone(access)`: false for a stream or datagram create ([records.py:557](../records.py#L557)),
  true for every other access, including a raw, packet or netlink create, which is a power
  by itself;
- `joined_to(access, S)`: the create that this access's question carries along, found by
  following `After` back to the opener ([records.py:562](../records.py#L562)).

### 5.6 Checking an analysis

`validate(S, known)` ([records.py:576](../records.py#L576)) returns what is wrong with an analysis
output, as a list of messages (empty when it is well formed):

- every requirement names an earlier item of the right kind;
- every read names an earlier access;
- an expression with a value reads only performed accesses;
- an exit requires conditions only.

The loop does not call it; the tests call it after every result of every example. It is the
check that the analysis and the fixtures agree on what `S` may look like.

`values_of(known)` ([records.py:620](../records.py#L620)) gives the snapshot values of the performed
accesses that did not fail.

## 6. What it does not do

- **It does not decide anything.** Whether an access is allowed is the judge's job, asking is
  the answerer's, performing is the execution plane's.
- **It does not know what a name means.** It compares names as text; it does not resolve
  symlinks. The analysis and the execution plane give it canonical names
  ([vocab-and-values.md](vocab-and-values.md)).
- **`Analysis.sites()` and `values_of` are not used** by the engine today; they are part of the
  interface for later phases.
- **`validate` is a test aid**, not a run-time guard: a malformed `S` from the analysis would
  not be caught while the engine runs.

## 7. Tests

Run:

```
PYTHONPATH=workspace .uv-venv/bin/python -m unittest discover -s workspace/unfurl/tests -t workspace -p "test_records.py"
```

Result on 2026-12-10: `Ran 20 tests`, `OK`.

| Class in [test_records.py](../tests/test_records.py) | What it checks |
| --- | --- |
| `StartTablesTest` | `waits` and `hops` of every record of E1-E7 before anything is performed equal the tables of the fixtures; `After` is not counted |
| `WellFormedTest` | every fixture analysis is well formed (`validate`) before and after each result; `validate` finds the problems it should |
| `PruningTest` | a taken exit prunes what follows (E5); an exit ruled out does not; both branches of E6; a pruned access drops out of `waits`; what is after a pruned opener is pruned; the case numbers of `match` |
| `RunMarkTest` | a `RUN` mark counts one hop until the tool is at the item |
| `IsReadTest` | `is_read` |
| `WhereTest` | text and templates; two calls that start at one column |
| `SocketQuestionTest` | a stream create is joined to its connect |
| `RefusedTest` | `Refused` is not caught by `except Exception` |
| `ReferenceLoopTest` | the reference loop reproduces every expected run of every example (questions, writes, end), E6's third question comes right after the `UPDATE`, E3's deletes are asked before the first delete and its report after `REPORT_MODE` is read, E1 performs in program order |

**The fixtures** ([tests/loop_fixtures.py](../tests/loop_fixtures.py)) write E1-E7 by hand as
analyses in these types, with the questions and writes each run must produce. The
**reference loop** ([tests/loop_reference.py](../tests/loop_reference.py)) is the algorithm of
[loop.md](loop.md) §3 written as plain Python over the fixtures, with Cedar replaced by a set
of allowed pairs and the disk by a table. Like the engine, it never reads ahead (decision 39). It is the oracle that the real decision plane and
loop are checked against ([planes.md](planes.md) §7). [tests/loop_real.py](../tests/loop_real.py)
runs the same reference loop on the real analysis of the example tools, naming each real item
like its fixture, so that an extra question, an extra write or a missing record shows up as
a failure.
