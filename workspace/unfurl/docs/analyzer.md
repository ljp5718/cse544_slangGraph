# The analyzer

Code: [specialize.py](../specialize.py). Entry point:

- `analyse(fn, args, known)` ([specialize.py:159](../specialize.py#L159)): the walk, whose output is `S`, the
  sequence of access, condition and exit records of [loop.md](loop.md) §2. §11 describes it.

Until 2026-12-10 there was a second entry point, `specialize(fn, args, resolved=None)`, the original
analyzer of the first pipeline, whose output was a `Plan`, and the walker had two modes. Both were
removed: the walker has one mode (the loop's), and it still builds its node list (`plan.Plan`) as its
own working state, which the walker's tests read through [tests/walker.py](../tests/walker.py).

Implements, for `analyse`: decisions 10, 16, 17, 23, 26, 27, 32 and 35 of [DESIGN.md](../DESIGN.md)
§4.0, and [loop.md](loop.md) §2, §7, §8 and §9.

```
                  the tool's source + this call's arguments + `known` (the results so far)
                                              │
                         _Specializer: walks the code, never runs it
                         (catalog.py says which Python call touches what)
                                              │
                                   analyse(fn, args, known)
                                              │
                                              ▼
                         S (records.py): Access, Cond, Exit records in program order;
                         run again after every result the tool produces
                                              │
                                              ▼
                         the loop: decide.py and execute.py, through engine.py and
                         loop_executor.py (§11 below, and planes.md)
```

§1 to §10 below describe the walk itself, with the words of its node list (plan, node, pivot); they were
first written for the first pipeline. §11 describes what `analyse()` outputs: the records, conditions,
exits and `known`.

## 0. How the walk works, and why it is enough (and where it is not)

### 0.1 Yes: it walks Python's syntax tree

The analyzer never runs the tool. It reads the tool's source text and lets Python's own parser turn it into
a **syntax tree** (`ast.parse`, the standard library's `ast` module): one node per statement and per
expression, nested the way the code is nested ([specialize.py:2475-2477](../specialize.py#L2475)).

```
 source text                                syntax tree (what ast.parse gives)

 def cleanup(job_path):                     FunctionDef cleanup
     names = [...]                            ├─ Assign      names = ListComp(...)
     for name in names:                       ├─ For         target=name, iter=Name names
         os.remove(join(DATA, name))          │    └─ Expr   Call os.remove(Call join(...))
     with open(env["R"], "a") as out:         ├─ With        Call open(Subscript env["R"], "a")
         out.write(...)                       │    └─ Expr   Call out.write(JoinedStr ...)
     return "done"                            └─ Return      Constant "done"
```

### 0.2 Why a handful of kinds covers every program

Python's grammar is closed. Every Python program, however large, parses into nodes of a **fixed, small set
of kinds**. In Python 3.12 there are exactly **28 kinds of statement** and **27 kinds of expression**
(checked by listing the `ast` module's node classes), plus a few helper nodes (function arguments, `except`
clauses, `with` items, `match` patterns). There is no other statement a tool can contain.

| What a statement does | Kinds | Handled by the walker |
| --- | --- | --- |
| gives a name a value | `Assign`, `AnnAssign`, `AugAssign`, `Delete`, `Import`, `ImportFrom`, `Global`, `Nonlocal`, `FunctionDef`, `AsyncFunctionDef`, `ClassDef`, `TypeAlias` | all except `ClassDef` and `TypeAlias` |
| chooses a path or repeats | `If`, `Match`, `While`, `For`, `AsyncFor`, `Try`, `TryStar`, `Assert`, `With`, `AsyncWith` | all except `TryStar` (`except*`) |
| leaves | `Return`, `Raise`, `Break`, `Continue` | all |
| does something for its effect | `Expr` (an expression on its own line: nearly always a call), `Pass` | all |

All 27 expression kinds are handled (names, constants, operators, comparisons, calls, attributes,
subscripts, comprehensions, f-strings, `lambda`, `await`, ...). A statement of a kind the walker does not
handle is not skipped silently: it becomes an `unknown::code` record, and what it may have changed becomes
unknown ([specialize.py:349](../specialize.py#L349)).

### 0.3 The walk is a loop and a lookup by kind

```
 block(statements):                                        specialize.py:359
     for each statement, in order:
         if the path has already left (return, raise, break): stop
         handler = the method named  "s_" + the node's kind     ── s_Assign, s_If, s_For, s_Return, ...
         no such method?  →  unknown::code record
         else             →  handler(statement)   (it calls eval for its expressions,
                                                    and block again for the bodies it contains)

 eval(expression):                                         specialize.py:926
     handler = the method named  "e_" + the node's kind        ── e_Name, e_BinOp, e_Call, e_Subscript, ...
     → a value: Known(the real value)  or  Unknown(which accesses it depends on)
```

So `if x: ...` reaches `s_If`, which evaluates `x`; `os.remove(p)` reaches `e_Call`
([specialize.py:1319](../specialize.py#L1319)), which evaluates the callee and the arguments and then looks
the callee up.

### 0.4 Why statements, values and calls are all it needs

The reason this is enough is a property of Python, not of our code:

- **Statements never touch the outside world themselves.** An `if`, a `for`, an assignment only move values
  around and choose paths. So the walker turns statements into **paths**: a `Cond` record where a path
  splits, an `Exit` where the call can end, `when` on everything under a split.
- **Expressions compute values.** With the call's real arguments, most values can be computed exactly
  (`os.path.join(DATA, name)` is a string). The ones that cannot (what a file contains) are carried as
  `Unknown`, remembering which accesses they come from. That is what becomes `reads`, `waits` and `hops`.
- **Only calls reach the outside world**, and every call goes to one of four places:

```
 e_Call: what is being called?
   ├─ a function the catalogue knows (open, os.remove, subprocess.run, ...)   → an Access record
   ├─ a pure function (len, str.upper, os.path.join, json.loads, ...)         → run it on known values
   ├─ the tool's own Python code (a helper, a method of its own class)        → walk into it (`via`)
   └─ anything else (a library we do not model)                               → an unknown::call record
```

That is why the catalogue exists: every road to a file, a variable, a socket or a program ends, at the
bottom, in a function written in C that the operating system answers (`open`, `unlink`, `connect`). The
catalogue names those by the function object itself, never by spelling.

This technique has a name: **partial evaluation** (running a program on the inputs you know, and keeping the
rest symbolic). That is where `specialize` comes from: the tool is *specialised* to this call's arguments.

### 0.5 Where this reasoning does not hold yet: hidden calls

Python also calls code **without a call in the source**. `a + b` calls `type(a).__add__`; `obj.size` can
run a property's code; `with obj:` calls `__enter__` and `__exit__`; `for x in obj` calls `__iter__`;
`x == y` calls `__eq__`; `obj[k]` calls `__getitem__`; `if obj:` may call `__bool__`.

For built-in types (numbers, strings, lists, paths) the walker computes these itself, and for the types it
models (`os.environ`, open files, database connections) it treats them as the accesses they are. **For an
object of the tool's own class it does not:** the result is simply unknown, with no record. A probe on
2026-12-09, with a class whose `__add__` writes a file, whose property deletes a file, whose `__enter__`
reads a variable and whose `__iter__` opens a file:

| The tool does | Records the analysis gives |
| --- | --- |
| `C.__add__(2)` (an explicit call) | `file::write /tmp/unfurl-implicit-add.txt` |
| `C + 1` | none |
| `C.size` (a property) | none |
| `with C:` | none |
| `[w for w in C]` | none |

This is a gap against decision 16 ("the analysis must find every access, named or `unknown`"): the access
is neither named nor marked `unknown`. The fix follows the same four-way rule as `e_Call`: when an operator,
attribute, `with`, loop, comparison, subscript or truth test meets an object whose class defines that
special method in Python code, walk that method like a method call; if the class is not the tool's own and
not modelled, make an `unknown::call` record.

## 1. What it does

Before a tool call runs, the analyzer works out what the call will ask the
operating system for: which files, environment variables, network addresses,
programs and databases. It reads the tool's source code with the real argument
values of this call, the way you would trace a program on paper. **It never runs
the tool.** Its output is a **plan** ([plan.md](plan.md)): the list of accesses
the call will make, and what is still unknown.

It is the first step of every call ([how-it-works.md](how-it-works.md) §2):

```
tool call ──► analysis: S ──► Cedar, then the person, for each ready record ──► the tool runs as its twin, in
              program order; after each result the analysis runs again
```

It is a **prediction**. What actually happens is checked while the tool runs
([monitor.md](monitor.md), [kernel-boundary.md](kernel-boundary.md)).

## 2. Known and unknown values

While it walks the code, the analyzer keeps a value for every variable
([values.py](../values.py), details in [vocab-and-values.md](vocab-and-values.md)):

- **Known(value)**: the real Python value. It comes from the call's arguments,
  constants in the code, or computations on them.
- **Unknown**: a value that does not exist before the run, such as the content
  of a file or an environment variable. It records which reads it depends on
  (`deps`) and why it is unknown (`why`).

Every value also carries its **origin**: which argument it came from
(`arg:job`), or which read. That is how the plan can say who chose each object
(`chosen by tool / caller / data`).

Example, from the tool `nightly` used throughout these documents:

```python
mode = os.environ.get("REPORT_MODE", "local")   # Unknown: needs read #1
names = json.load(open(job))                     # Unknown: needs read #2
path = f"/srv/data/{name}"                       # Known if `name` is known, else Unknown
```

## 3. Walking the code

The analyzer goes through the function's statements in order (`block`,
[specialize.py:332](../specialize.py#L332)).

| Code | What the analyzer does |
| --- | --- |
| `x = ...` | computes the value (known or unknown) and remembers it |
| `if cond:` with a known condition | visits only the branch that will run; the other is **pruned**: its accesses are never mentioned ([specialize.py:490](../specialize.py#L490)) |
| `if cond:` with an unknown condition | visits both branches; their accesses get a **guard**, "only if #n" |
| `return` early | stops this path, so nothing after it is mentioned |
| `for x in xs:` over a known list | unrolls the loop, one pass per item, up to 64 items ([specialize.py:514](../specialize.py#L514)) |
| `for x in xs:` over something unknown | visits the body once as "zero or more times"; variables changed in the loop are forgotten; accesses inside are marked `repeated` ([specialize.py:568](../specialize.py#L568)) |
| `while cond:` | followed while the condition is known, up to 32 passes; then once as "zero or more times". Being cut off is a gap ([specialize.py:588](../specialize.py#L588)) |
| `try` / `except` | the handler's accesses get the guard `error`: they happen only if something in the `try` fails ([specialize.py:649](../specialize.py#L649)) |
| `with open(...) as f:` | `f` becomes a handle that remembers which access opened it |
| a call to a function defined in the tool | walks into that function, up to 6 levels; recursion is a gap |
| f-strings, arithmetic, comparisons, lists, dicts, comprehensions | computed for real when all parts are known |

Constructs it does not handle (`match`, a `class` inside the function,
generators) are **gaps**: the plan then says it cannot be trusted (§7). In the loop's mode
(§11) `match` is analysed: each case is a value of a condition record.

## 4. Calls: the decision order

The important part is what happens at a call. The analyzer first works out
which function object is called, using the same name lookup as Python
([catalogue.md](catalogue.md) §4). Then it tries these in order (`call_value`,
[specialize.py:1470](../specialize.py#L1470)):

| Step | If the called function is ... | The analyzer ... |
| --- | --- | --- |
| 1 | not known (for example it came from a file) | records a gap: it could be anything |
| 2 | `getattr`, `functools.partial`, `globals`, `setattr` | handles it specially: `getattr` on a known module and name is evaluated; the others are gaps |
| 3 | on the "asks the OS" list ([catalogue.md](catalogue.md)) | **records an access** ([specialize.py:1527](../specialize.py#L1527)) |
| 4 | a reader such as `json.load` on a file already read | parses the content |
| 5 | on the compute-only list | runs it on the known values, so names and branches stay known ([specialize.py:1544](../specialize.py#L1544)) |
| 6 | defined in the tool's own code | walks into it ([specialize.py:1557](../specialize.py#L1557)) |
| 7 | anything else | notes it as an "unmodelled call" and carries on ([specialize.py:1559](../specialize.py#L1559)) |

Method calls (`x.m(...)`) follow the same idea in `call_method`
([specialize.py:1355](../specialize.py#L1355)):

- on an open handle: part of that handle's access;
- on a module: the function it names;
- on a value the list knows: an access;
- on a value that only computes: run it;
- otherwise: unmodelled.

## 5. Why some calls end in "touches nothing"

Step 7 is where two failures come from.

**A function on no list.** The tool calls `nativeio.read_first_byte(DATA)`, a
compiled C function that opens a file. It is in neither list, so it falls to
step 7. The analyzer writes its name on the side and carries on as if the call
did nothing. With nothing else in the tool, the final answer is "touches
nothing". The kernel saw the file being read ([kernel-boundary.md](kernel-boundary.md) §7).
The honest answer would have been "I do not know what this call touches".

**The raw socket.** The same address can be reached two ways. The analyzer's
answers, from a run:

```
helper_style  analyzer's list of accesses: ['net::connect 10.0.0.5:7000  chosen by caller']   verdict pure=False
raw_style     analyzer's list of accesses: ['(nothing)']   unlisted calls it skipped: ['socket.socket']   verdict pure=True
```

Step by step for the raw style:

```python
s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)   # 1
s.connect((addr, 7000))                                 # 2
```

1. `socket.socket` is a class on no list, so step 7 applies. Its result, the
   socket object, becomes an **unknown value**: the analyzer does not know
   what `s` is.
2. `s.connect(...)` is a method call on an unknown value. The analyzer cannot
   look a method up on something whose type it does not know, so it records
   nothing ([specialize.py:1360-1367](../specialize.py#L1360)).
3. No access was recorded anywhere, so the plan says "touches nothing" (`pure`).

Example 05's pump adapter connects this way
([05_custom_class_quickstart.py:154-157](../../05_custom_class_quickstart.py#L154)).
So for the pump tool, the analyzer says "touches nothing", although the call
connects to the pump and sends it a command.

**The fix** follows the user's conservative rule ([DESIGN.md](../DESIGN.md) §4.0):

- a call at step 7 must make the plan say "not fully known", instead of being
  skipped;
- the socket method must be added to the list.

Until then, the run-time check is what catches these accesses. Today that check
is the audit-hook monitor, which misses native code; later it will be the
kernel boundary. This is phase 2B.

**Fixed in the loop's mode (§11).** `analyse` makes `socket.socket(...)` a handle and its
`connect`, `bind`, `send` and `recv` records of their own (`socket::create`, `net::connect`,
`net::send`, ...), and every call at step 7 becomes an `unknown::call` record that is asked
about like any other. (The old entry point `specialize()`, which behaved as described here, was removed on
2026-12-10.)

## 6. Recording an access

`apply_sink` ([specialize.py:2027](../specialize.py#L2027)) adds one entry to the
plan per access:

- **what**: class and operation;
- **which object**: its canonical name. If it is not known yet, the entry has no
  object and lists the reads it waits on;
- **guard**: which unknowns decide whether it happens;
- **position**: which accesses come before it;
- **who chose it**: from the origins.

Field by field: [plan.md](plan.md).

## 7. Gaps

A gap is code the analyzer did not follow and that may touch resources. A plan
with a gap is neither "touches nothing" nor "fully known"
([plan.py:162-183](../plan.py#L162)). The analyzer records one for:

- statements or expressions it does not handle (`match`, a `class` inside the
  function, `yield`);
- calling a generator;
- recursion, or more than 6 levels of calls;
- more than 20,000 steps;
- a `while` loop cut off after 32 passes;
- a call to an unknown function;
- `globals()`, `vars()`, `setattr` on a module;
- arguments that do not fit the tool's signature;
- an unmodelled call that is handed a function that touches resources, for
  example `map(open, paths)` or `sorted(names, key=lambda n: open(n).read())`.

## 8. Unfurling

When the tool performs a read, its result goes into `known`, and the analysis is
run again with it (§11.5). Values that were unknown become known, branches can be
pruned, and the records grow. Nothing is read ahead of the tool (decision 39): a
result comes only when the tool reaches the read. For `nightly`, with the job
file listing `a.csv` and `b.csv` and `REPORT_MODE` unset:

```
before:  #3  blind  file::delete <named by #2>  only if #2  repeated
         #4  opaque proc::exec /usr/bin/rsync   only if #1
after:   #3  known  file::delete /srv/data/a.csv  chosen by data
         #4  known  file::delete /srv/data/b.csv  chosen by data
         (rsync is gone: that branch cannot happen)
```

Until 2026-12-10 the first pipeline did this with `specialize(..., resolved=...)`,
for `file read` and `env read` only, and its executor refused a plan that still had
unknowns. The loop does it for any result: `analyse` takes `known`, the results of the
accesses performed so far, and is run again after each result (§11.5;
[planes.md](planes.md) §5).

## 9. Known defects and limits

- Library code is not walked; the analyzer relies on the lists ([catalogue.md](catalogue.md) §6).
- Step 7 is an `unknown::call` record in `S` (§11.7); the walker's node list only notes it
  as an unmodelled call.
- The other defects, such as one call touching many objects (`os.walk`, `shutil.copytree`),
  are in [DESIGN.md](../DESIGN.md) §7.
- The data a call writes is not recorded, and "certain" assumes every earlier
  access is allowed ([plan.md](plan.md) §5).

## 10. Try it

Save this as a file (the analyzer reads source code, and functions typed into an
interactive session have none), then run
`PYTHONPATH=workspace .uv-venv/bin/python try_it.py` from the repository root.

```python
# try_it.py
import os
from unfurl.specialize import analyse

def tool(path, mode="read"):
    if mode == "read":
        return open(path).read()
    os.remove(path)

for args in ({"path": "/tmp/x"}, {"path": "/tmp/x", "mode": "delete"}):
    print(args, [str(a) for a in analyse(tool, args, {}).accesses])
```

Output (re-run on 2026-12-10):

```
{'path': '/tmp/x'} ['file::read /tmp/x (try_it.py:7)']
{'path': '/tmp/x', 'mode': 'delete'} ['file::delete /tmp/x (try_it.py:8)']
```

The read and the delete never appear together: each call's argument decides the
branch, and the other branch is pruned.

Tests: [tests/test_specialize.py](../tests/test_specialize.py), which checks the walker's
node list through [tests/walker.py](../tests/walker.py). What the engine does against a real run
is checked by [tests/test_loop_properties.py](../tests/test_loop_properties.py) (P1, with the
monitor). See [tests.md](tests.md).

## 11. The loop's analysis: `analyse()`

Code: `analyse` ([specialize.py:159](../specialize.py#L159)); the walker is the same `_Specializer`
([specialize.py:245](../specialize.py#L245)), which has one mode since 2026-12-10. Tests:
[tests/test_analyse.py](../tests/test_analyse.py) and [tests/test_analyse_two.py](../tests/test_analyse_two.py).
The types it outputs are in [records.md](records.md).

### 11.1 What it is for

The loop ([planes.md](planes.md)) needs more than a plan. It needs, for this call:

- every access the call can make, **in the order the tool reaches them**, with the place in the
  code, and for each one what it still waits on;
- the tests the tool makes (`if`, `while`, `match`, `except`), so a question can be skipped
  when a test rules an access out;
- the places where the call can end.

So `analyse(fn, args, known)` returns an `Analysis`, `S`, whose items are `Access`, `Cond`
and `Exit` records ([records.md](records.md) §4.5). It walks the tool exactly as `specialize`
does, never runs it, and builds the old `Plan` along the way and drops it
([specialize.py:174](../specialize.py#L174)).

`known` is the new input: the results of the accesses performed so far, by `where`. Run again
with more results, `analyse` knows more values, prunes more branches and unrolls more loops.
That is how the loop "unfurls" ([loop.md](loop.md) §3; §8 above is the old, one-shot version).

### 11.2 What each piece of code becomes

| In the tool | In `S` | Code |
| --- | --- | --- |
| a call on the catalogue (`os.remove(p)`, `open(p)`) | an `Access`, with the `when` of the path it is on | `record` ([specialize.py:1740](../specialize.py#L1740)) |
| `if`, `while`, `assert`, and `match` | a `Cond` whose `test` has the truth of the test (or the number of the case), or waits on what it reads; the code under it gets `Is(cond, value)` in its `when` | `condition` ([specialize.py:1710](../specialize.py#L1710)), `s_If` ([specialize.py:490](../specialize.py#L490)), `s_Match` ([specialize.py:725](../specialize.py#L725)) |
| `try` / `except` | a `Cond` "the body raised ..." for each handler. If the body's accesses are performed and none failed, the handler is false and is not walked. | `handler_condition` ([specialize.py:702](../specialize.py#L702)) |
| `return` of the tool, an uncaught `raise`, `sys.exit()` | an `Exit` | `exit_item` ([specialize.py:1725](../specialize.py#L1725)) |
| `return` inside a helper, `break`, `continue` | no item of their own: the code after them gets the requirements of the path that is still live | `_join` ([specialize.py:3020](../specialize.py#L3020)) |
| `for x in xs` over a known collection of at most 64 items | one pass per item; `where.item` is the pass number, from 1 | `s_For` ([specialize.py:514](../specialize.py#L514)) |
| `for` over something not known yet, or longer than 64 | the body once, with `item = EVERY`: a **template** record that stands for every pass. Once the collection is known, the next `analyse` unrolls it. | `loop_once` ([specialize.py:568](../specialize.py#L568)) |
| `while` | followed with known tests up to 32 passes. A test that is not known gives a template at once; one that is still known after 32 passes gives a template and a gap. | `s_While` ([specialize.py:588](../specialize.py#L588)) |
| a call into the tool's own function | walked; `where.via` holds the call site | `enter` ([specialize.py:1621](../specialize.py#L1621)) |
| a method of the tool's own class | walked like a helper, with the instance as `self` | `call_method` ([specialize.py:1355](../specialize.py#L1355)) |

A `Cond` is kept in `S` only if its test has no value yet, or some access or exit requires it
([specialize.py:2001](../specialize.py#L2001)). A test that was decided and that nothing depends on is
not listed.

**A place.** `where(node, frame)` makes the `Where` from the node's start and end
positions, the `via` stack, the loop passes and a part ([specialize.py:1662](../specialize.py#L1662)).
Two items of the same kind at the same `where` are one (the walk evaluated the same
expression twice); two of different kinds take the next free part (`if os.path.exists(p):` is
both an access and a condition at one node) ([specialize.py:1665](../specialize.py#L1665)).

### 11.3 Values, and what a record waits on

Each value the walker holds has an origin: the arguments and the accesses it came from. For a
record, `reads_of(value)` turns the origin into the `Where` of those accesses, and adds `RUN`
for a value only the running tool has ([specialize.py:1684](../specialize.py#L1684)):

- if every access a value depends on is in `known`, the expression has a value and lists those
  accesses in `reads`;
- if not, the expression waits: its `text` says what it is computed from
  (`<object of os.remove() computed from loop_tools_live.py:64>`) and `reads` names them.

A read through a file the walk opened is not a record of its own: it is part of the `open`'s
access. The open's result in `known` is the file's bytes, and `f.read()`, `for line in f` and
`json.load(f)` are computed from it (`content_of`, [specialize.py:1453](../specialize.py#L1453)).

### 11.4 Writes: the data goes into the open's `context`

`out.write(data)` through a file the walk opened adds `data` to the `context` of the access that
opened it for writing (`record_write`, [specialize.py:1849](../specialize.py#L1849);
`writes_context`, [specialize.py:1880](../specialize.py#L1880)). So the question at the open can show
"data: removed 2 files", and the record waits on what the data reads. The context of a
database statement is the SQL, with its `?` filled in when the parameters are known
(`statement_expr`, [specialize.py:1804](../specialize.py#L1804)); of a program, its arguments
(`argv_expr`, [specialize.py:1833](../specialize.py#L1833)). Data that reads an access placed after the
open in `S` cannot be asked about at the open, so those reads become `RUN` (`earlier_only`,
[specialize.py:1911](../specialize.py#L1911)).

### 11.5 Results come back in: `known`

When a call's accesses are in `known`, `apply_sink` gives the call its value
(`performed_result`, [specialize.py:2372](../specialize.py#L2372)):

- if the sink has a `replay` (`os.path.exists`, `os.listdir`, `open`, `Path.read_text`,
  `os.environ.get`; [catalogue.md](catalogue.md) §8.4), the value is what `replay` builds from the
  pinned snapshot. If `replay` raises, the call raises there, as a failed access does;
- if the sink has no `replay`, the value is the snapshot itself;
- if the result is `MISSING` (no snapshot), or the call is a read through a file whose position
  only the tool has, the value is unknown and reads `RUN`.

**A failed access.** If `known` holds a failure for an access, the walk raises it at that
call: nothing after it on that path happens. If a `try` has a handler that takes the failure
(first match wins, by the class of the exception), the walk goes on there; if it may take it
(the class is not known), both are kept; otherwise the call ends, and the end is an `Exit` placed
after the call's accesses (`fail`, [specialize.py:1926](../specialize.py#L1926)).

### 11.6 Handles opened by the walk

A database connection or a socket that the walk sees made is a handle, and what goes through it
is a record that comes `after` the access that opened it ([specialize.py:2203](../specialize.py#L2203),
[specialize.py:2217](../specialize.py#L2217)):

| Call | Record |
| --- | --- |
| `sqlite3.connect(path)` | `db::open path` |
| `con.execute(sql)`, `cursor.execute(sql)` | `db::read` (a `SELECT`, `VALUES`, `EXPLAIN`, or a `WITH` whose main statement is a `SELECT`) or `db::write` (anything else, or a statement not known yet) on the database the connection was opened on, with the statement as `context`, `after` the open |
| `socket.socket(family, type)` | `socket::create`, whose object is the kind (`unix/stream`, `inet6/dgram`, `packet/raw`, ...) |
| `s.connect(addr)`, `s.bind(addr)`, `s.sendto(data, addr)` | `net::connect`, `net::listen`, `net::send`, `after` the create |
| `s.send(data)`, `s.recv(n)` | `net::send`, `net::recv` on the endpoint of the last `connect` on this path, `after` that connect (an unknown endpoint when it is not known) |
| `cursor.rowcount`, `.lastrowid` | the value of the statement's result, once it is in `known` |

`s.settimeout`, `setsockopt`, `shutdown`, `listen` and the like make no record: the connect or the
bind was the access.

### 11.7 Calls the analysis cannot resolve

The analysis must output a record for everything it cannot follow (decision 16: a miss is a bug).

| What | Record | Code |
| --- | --- | --- |
| a call that is on no list and is not the tool's own code (`zlib.compress`, a method of a library object) | `unknown::call`, the object is the function's full name, the context its arguments | `unknown_call` ([specialize.py:1975](../specialize.py#L1975)), `opaque` ([specialize.py:2420](../specialize.py#L2420)) |
| code the walk could not follow: a gap (a statement or expression it does not handle, a decorated inner function, a generator, a recursive call, calls nested more than 6 deep, 20 000 steps, a `while` cut off at 32 passes, `globals()`, a module that is not loaded, a source that cannot be read, an unmodelled call handed a function that touches resources) | `unknown::code`, the object is `file.py:first-last`, the context the reason | `gap` ([specialize.py:2435](../specialize.py#L2435)) |
| a tool with no readable source | one `unknown::code` record, `<no source>` | `_blind_everything` ([specialize.py:320](../specialize.py#L320)) |

The result of an `unknown::call` is an unknown value that depends on the record, so whatever uses
it waits for the record. These are asked about like any other record, and **not stopped at**
([planes.md](planes.md) §3.7).

A call whose value only the running tool has, and which touches no resource, is **not** a record:
the clock, a random number, a process id (`catalog.RUN_VALUED`, [catalogue.md](catalogue.md) §8.6). Its value
is unknown and reads `RUN`. Making an exception object, `print`, and `sys.exit` are not
unknown calls either.

### 11.8 Handles opened before the call (decision 10)

A file, socket or database connection can reach the tool as an argument, a module global, a
closure variable or an attribute. The analysis did not see it opened, so it asks the object what
it is attached to, without touching it (`handles.py`, [handles.py:38](../handles.py#L38)):

| Object | How it is named |
| --- | --- |
| a file | the kernel's name for the descriptor, `os.readlink("/proc/self/fd/N")` ([handles.py:72](../handles.py#L72)); a pipe, a socket, or a deleted file gives `None` |
| a socket | `getpeername()`, or `getsockname()` if it is not connected; an abstract Unix name, an unnamed socket and an empty host give `None` ([handles.py:81](../handles.py#L81)) |
| an SQLite connection or cursor | the `main` row of `PRAGMA database_list` ([handles.py:107](../handles.py#L107)). The probe of 2026-12-07 showed this query makes no read system call: naming the database is not an access to it. An in-memory database has no file, gives `None`, and is not an outside resource. |

What goes through such an object is a record with **no** `After` (nothing opened it in this
call). `OPENED_FILE_METHODS`, `OPENED_QUIET` and `OPENED_VALUED` in the catalogue say which
methods are records, which are quiet, and which give a value only the tool has
([catalogue.md](catalogue.md) §8.6). A read through a file opened before the call reads `RUN`: its value
depends on the file's position, which only the tool has, so it is decided at its own stop, and the
engine never reads such a file by name ([specialize.py:1759](../specialize.py#L1759)).

### 11.9 The current folder (decision 35)

The walk keeps the current folder in its state (`_CWD`, [specialize.py:236](../specialize.py#L236)): it
starts as the process's folder, `os.chdir` changes it, `os.getcwd()` gives it, and a helper
runs in the folder its caller is in. A relative path given to a file, database, `proc` or Unix
socket sink is joined to the folder at that line before it is named (`rooted`,
[specialize.py:2274](../specialize.py#L2274)); `os.path.abspath` and `realpath` are computed against it
(`absolute`, [specialize.py:2320](../specialize.py#L2320)). The arguments the tool receives are not
rewritten; only the name in the record is absolute. If the folder is not known, the name waits
on whatever the folder waits on.

### 11.10 What it does not do

- **Library code is not walked.** A call into library Python code that is not in the
  catalogue is an `unknown::call` ([catalogue.md](catalogue.md) §6).
- **A gap is a record, and it is not stopped at.** The tool's code inside it runs unwatched
  ([planes.md](planes.md) §3.7).
- **Common library calls that are not modelled** (other than the `RUN_VALUED` ones) become
  `unknown::call` records, and would be asked about.
- **A `match` pattern that is not a value, a singleton, a capture or an `|`** (a sequence,
  mapping or class pattern) cannot be decided: every case is walked, under its own condition
  value ([specialize.py:780](../specialize.py#L780)).
- **Threads the tool starts** are not followed. If the function a thread runs touches a
  resource, the analysis lists one `unknown::code` record at the `threading.Thread(...)` call
  (an unmodelled call handed such a function), so it is asked about; what the thread does is not
  listed access by access, and `t.start()` makes no record (checked on 2026-12-08).
- **A statement that is not known yet is taken as a write** (the worse case), so a `SELECT`
  built from data is asked as a write until the data is known.
- **A loop of more than 64 items, or a `while` of more than 32 passes**, stays a template for
  the extra passes.
- **The analysis is a prediction.** It is run on the values at the time. If the world changes
  between a read and the tool's use of it, the tool is given the pinned value, so it sees what the
  questions were about ([loop.md](loop.md) §4).

### 11.11 Tests

Run (2026-12-08; all `OK`):

```
PYTHONPATH=workspace .uv-venv/bin/python -m unittest discover -s workspace/unfurl/tests -t workspace -p "test_analyse.py"
PYTHONPATH=workspace .uv-venv/bin/python -m unittest discover -s workspace/unfurl/tests -t workspace -p "test_analyse_two.py"
```

| File | Tests | Classes |
| --- | --- | --- |
| [test_analyse.py](../tests/test_analyse.py) | 92 | `TestExamples` (the start tables of E1-E7 against the fixtures), `TestWhere` (the site of a call, `via`), `TestItem` (an unrolled loop counts passes from 1), `TestPart` (the index among the accesses of one call), `TestConditions`, `TestJoins` (the code after both branches has the earlier `when`), `TestExits`, `TestFailure` (a failed access, handlers), `TestMatch` (the case number), `TestUnknown` (`unknown::call` with the function name and its arguments; `unknown::code`), `TestContext` (writes through a handle are the context of the open), `TestContent`, `TestRun` (an unknown with no dependencies reads `RUN`), `TestWalkIsStable` (the same call gives the same `where`s whatever is known) |
| [test_analyse_two.py](../tests/test_analyse_two.py) | 106 | `TestStatements` (a statement is `after` the open and names the database the open named), `TestCursorAttributes`, `TestSockets` (create, connect, send, recv, each `after` the one before), `TestUserMethods` (a method is walked with the instance as `self`), `TestExample05` (example 05's pump tool: create, connect, send, recv, and no unknown call), `TestOpenedBefore`, `TestName` (`handles.name_of`), `TestCurrentFolder` (`os.chdir`), `TestPinnedValues` (`os.path.exists` gives a bool, not the facts), `TestTryFinally` (the rest of a `try` body carries the negated condition of a `return`), `TestRunValued` (a clock call makes no record, and its value reads `RUN`), `TestAfterUnknownCode` |

The example tools of [loop-examples.md](loop-examples.md) are in [examples/loop_tools.py](../examples/loop_tools.py)
(the document's exact lines) and [examples/loop_tools_live.py](../examples/loop_tools_live.py) (the same seven
tools with paths under a `ROOT`, so they can be run for real). [tests/loop_real.py](../tests/loop_real.py)
names each real item like its hand-written fixture, so the reference loop can run on the real
analysis ([records.md](records.md) §7).

## 12. A walk, step by step

§11 says what each piece of code becomes. This section shows **how**, on three real tools, with the output of
the code. All line numbers of `specialize.py` below are those of 2026-12-09. All outputs were produced by the
script of §12.9, run from the repository root; `@n` is the position of an item in `S`, counted from 1 (the
script's own numbering, not a stored field).

The tools are [E6 `reserve`, E3 `cleanup` and E1 `export_report`](../examples/loop_tools.py) of
[loop-examples.md](loop-examples.md). They are only read, never run, so it does not matter that their paths (`/srv/...`) are
not on this machine.

### 12.1 The walker's main loop

```
 analyse(fn, args, known)                                           specialize.py:159
      │   makes a _Specializer(known=known), calls run, then analysis()
      ▼
 run                                                                :278
      │   reads the tool's source, binds each argument to Known(value, origin={"arg:<name>"})
      ▼
 block(stmts)                                                       :332
      │   one statement at a time, in order; stops when the path has ended (return, failed access)
      │   for each statement it calls the method named  s_<kind of statement>
      │
      ├─ s_Assign :367, s_Expr :363, s_With :638 ───────► eval(expression)
      │
      ├─ s_If :490 ─► eval(test) ─► condition :1710 ───► a Cond into S
      │      test has a value:  walk the one branch that runs,        when = before + Is(cond, truth)
      │      test has none:     walk both branches,                   when = before + Is(cond, True) / Is(cond, False)
      │                         then merge the two states:            _join :3020
      │   s_For :514 / s_While :588 / s_Match :725 / s_Try :649 do the same with their own tests
      │
      └─ s_Return :396 ─► exit_item :1725 ─────────────► an Exit into S

 eval(node) :892 ─► e_<kind of expression>;  for a call:  e_Call :1319
      │
      ├─ x.m(...) ─► call_method :1355 ─┐
      └─ f(...)   ─► call_value  :1470 ─┤  first the special cases (a function of the tool itself is walked:
                                        │  call_user :1598 ─► enter :1621)
                                        ▼
                      the catalogue lookup:  catalog.function_sink (line 1564) / catalog.method_sink (line 1414);
                      a call through a handle the walk made: handle_call :2203
                                        ▼
                      apply_sink :2027 ─► record :1740 ─► an Access into S
                                        ▼
                      the call's value: a Handle, or performed_result :2372 (the result is in `known`),
                      or an Unknown that waits for the access; or fail :1926 (`known` holds a failure)

 every item goes through _add :1665 into one list, in the order the walk reaches it
      ▼
 analysis() :2001   turns the list into S: drops a Cond that has a value and that no `when` names,
                    gives each open its written data as `context`
```

Step by step:

1. [`analyse`](../specialize.py#L159) makes the walker, hands it `known` (what §12.7
   explains), runs it, and returns what [`analysis`](../specialize.py#L2001) builds. Nothing is run.
2. [`run`](../specialize.py#L278) finds the tool's source and syntax tree, binds the arguments, and calls
   `block` on the body with an empty state (`_State`: the variables, the current `when`, the flow).
3. [`block`](../specialize.py#L332) goes through the statements. For each it calls the method named
   `s_` plus the node's class (`s_If` for `ast.If`). If the state's `flow` is no longer `NEXT` (the path
   returned, or an access failed), it stops. A statement with no method is a gap:
   [`unsupported`](../specialize.py#L349) puts an `unknown::code` record.
4. A statement method gets values with [`eval`](../specialize.py#L892), which calls `e_` plus the node's
   class. Only calls make accesses. Names, constants, f-strings and arithmetic only compute values.
5. [`e_Call`](../specialize.py#L1319) evaluates the receiver and the arguments, then calls
   [`call_method`](../specialize.py#L1355) (`x.m(...)`) or [`call_value`](../specialize.py#L1470)
   (`f(...)`). They try the special cases of §4 in order. When none applies, they ask the catalogue
   ([catalogue.md](catalogue.md)) whether this callable touches a resource.
6. A hit goes to [`apply_sink`](../specialize.py#L2027). The catalogue says which accesses the call makes. For
   each one `apply_sink` names the object, then [`record`](../specialize.py#L1740) builds the access
   (`where`, `action`, `resource`, `context`, `when`) and [`_add`](../specialize.py#L1665) appends it.
7. `apply_sink` then decides what the call **returns**. If `known` has a failure for it, it calls
   [`fail`](../specialize.py#L1926) (the check is at [line 2136](../specialize.py#L2136)). If `known` has a result,
   [`performed_result`](../specialize.py#L2372) builds the value. Otherwise the value is an `Unknown` that
   waits for the access.
8. At a test, [`condition`](../specialize.py#L1710) appends a `Cond` and returns its `where`.
   [`_requires`](../specialize.py#L2626) turns it into `Is(cond, value)`, which goes into the `when` of
   everything walked under it. When both branches were walked, [`_join`](../specialize.py#L3020) merges them.
9. A `return` of the tool itself ([`s_Return`](../specialize.py#L396)) calls
   [`exit_item`](../specialize.py#L1725), which appends an `Exit` whose `when` is the path's `when`.
10. [`analysis`](../specialize.py#L2001) walks the list once and builds `S`.

### 12.2 Four words used below

| Word | Meaning here |
| --- | --- |
| value | what the walker holds for a variable: `Known(value, origin)` when it has the real value, `Unknown(deps, why, origin)` when it does not ([values.py](../values.py), [vocab-and-values.md](vocab-and-values.md)). The **origin** says where it came from: `"arg:item"` for a tool argument, or the number of the access whose result it was computed from. A constant in the tool's own code has no origin. |
| `reads` | in an `Expr` of an item: the `where` of every access its value was computed from. [`reads_of`](../specialize.py#L1684) makes it from the origins; it adds `RUN` for a value only the running tool has. A tool argument gives **no** read (the caller chose it, nothing needs performing). |
| `when` | the requirements of an item: `Is(cond, v)` ("the condition record `cond` must have value `v`") and `After(a)` ("this goes through the handle that access `a` opened"). Defined in [records.md](records.md) §4.4. |
| `waits`, `hops` | derived from `S`, never stored ([records.md](records.md) §5.2). `waits(item)` is every access whose result the question about `item` needs: the reads of its own fields, the reads of the conditions in its `when`, the conditions of earlier exits, and what those need. `hops` counts those that are not in `known`. 0 means "can be asked now". |

### 12.3 E6 `reserve`, line by line

The tool, with its line numbers in [loop_tools.py](../examples/loop_tools.py):

```python
74  def reserve(item: str) -> str:
75      con = sqlite3.connect(DB)
76      cur = con.execute("UPDATE stock SET n = n - 1 WHERE id = ? AND n > 0", (item,))
77      con.commit()
78      if cur.rowcount == 1:
79          with open(f"/srv/shop/orders/{item}.json", "w") as f:
80              json.dump({"item": item}, f)
81          return "reserved"
82      with open("/srv/shop/backorders.txt", "a") as f:
83          f.write(item + "\n")
84      return "backordered"
```

The call is `reserve(item="sku-7")`, with `known = {}` (nothing performed yet). Here is the real order of
calls, from a trace of the walker (`sys.setprofile` around `analyse`; the number in brackets is the line of the
function in `specialize.py`; only the functions of §12.1 are shown; lines 82 to 84 are cut):

```
run [302]
  block [359]
    s_Assign [394]  <- tool line 75
      call_method [1389]
        call_value [1507]
          apply_sink [2068]
            record [1779]
            remember_handle [2310]
    s_Assign [394]  <- tool line 76
      call_method [1389]
        handle_call [2255]
          apply_sink [2068]
            reached_by [2269]
            record [1779]
            remember_handle [2310]
    s_Expr [390]  <- tool line 77
      call_method [1389]
        handle_call [2255]
          handle_method [1461]
    s_If [517]  <- tool line 78
      statement_attribute [1003]
      condition [1748]
      block [359]
        s_With [665]  <- tool line 79
          call_value [1507]
            apply_sink [2068]
              record [1779]
              remember_handle [2310]
          block [359]
            s_Expr [390]  <- tool line 80
              call_method [1389]
                call_value [1507]
                  record_handle_writer [1916]
                    record_write [1890]
        s_Return [423]  <- tool line 81
          exit_item [1763]
      block [359]
      _join [3072]
    s_With [665]  <- tool line 82
...
analysis [2042]
```

**Line 75, `con = sqlite3.connect(DB)`**
- `s_Assign` calls `eval`; `e_Call` sees that the function is an attribute, evaluates `sqlite3` (a module) and
  `DB` (a global: `Known("/srv/shop/stock.db")`, **no origin**, it is the tool's own constant), and calls
  `call_method`. The receiver is a module, so it takes `connect` from it and goes on in `call_value`.
- `call_value` finds the catalogue entry of `sqlite3.connect`, so `apply_sink` runs. The entry says: one access,
  class `db`, operation `open`, object the first argument. `rooted` (§11.9) makes the path absolute and
  `normalize_object` gives it its canonical name.
- `record` emits **@1** `db::open /srv/shop/stock.db`. `where` = this node, no `via`, no `item`, `part` 0.
  `when` = `[]` (no `if` above). `resource.reads` = `[]`: a constant has no origin.
- The call returns a `Handle`; `remember_handle` notes that this handle reaches that database. `con` is bound
  to it.

**Line 76, `cur = con.execute("UPDATE ...", (item,))`**
- The receiver `con` is a `Handle`, so `call_method` calls `handle_call`. A database handle has its own
  catalogue entries (§11.6), so it goes to `apply_sink` with `through=con`.
- `reached_by` gives the object: the database the connection was opened on, and says this access comes
  `after` @1.
- `record` emits **@2** `db::write /srv/shop/stock.db`. `when` = `[After(@1)]`. The `context` comes from
  [`statement_expr`](../specialize.py#L1804): the SQL with the `?` filled in from `(item,)`, which is known
  because `item` is. The action is `write` because the statement is not a `SELECT`
  (`catalog.statement_kind`, [catalog.py:1183](../catalog.py#L1183)). `reads` = `[]` for both fields:
  `item` is an argument.
- The call returns a handle for the cursor: `cur` stands for the **result of @2**.

**Line 77, `con.commit()`**
- `handle_call` finds no catalogue entry for `commit`, so [`handle_method`](../specialize.py#L1426) answers:
  `commit` is in `catalog.HANDLE_QUIET` (the access was the `UPDATE`). **No item.**

**Line 78, `if cur.rowcount == 1:`**
- `s_If` evaluates the test. `e_Attribute` calls `attribute`, which sees a database handle and the name
  `rowcount`, and asks [`statement_attribute`](../specialize.py#L969). With `known = {}` there is no result
  for @2, so it answers `None`, and the attribute becomes `Unknown(deps={@2's node}, ".rowcount")`. The
  comparison with `1` is an `Unknown` too.
- `_truth` is `None`: the test has no value. [`condition`](../specialize.py#L1710) emits **@3**
  `cond  cur.rowcount == 1`. `test.value` is missing, and `test.reads` = `[@2]`, because the `Unknown` depends
  on @2.
- No value, so `s_If` walks **both** branches. The body gets `when = [Is(@3, True)]`. The `else` (empty here)
  gets `when = [Is(@3, False)]`. Both start from the same variables.

**Line 79, `with open(f"/srv/shop/orders/{item}.json", "w") as f:`**
- `s_With` evaluates the `open(...)`. `e_JoinedStr` builds the path from `item`; the origin of the text is
  `arg:item`. `call_value` finds `open` in the catalogue; `apply_sink` and `record` emit **@4**
  `file::write /srv/shop/orders/sku-7.json`. `when` = `[Is(@3, True)]`, the `when` of the state. `reads` of the
  resource = `[]` (the name comes from an argument).
- It returns a write handle, and `record` has given it an empty list `writes` (the data written through it).
  `f` is bound to the handle.

**Line 80, `json.dump({"item": item}, f)`**
- `call_value` sees a function in `catalog.HANDLE_WRITERS` whose second argument is a handle, and calls
  [`record_handle_writer`](../specialize.py#L1875). It makes the JSON text of the dict and passes it to
  [`record_write`](../specialize.py#L1849), which appends `(data, when, unsure)` to the `writes` of @4.
  **No new item.** The data joins @4 when `analysis()` runs (§12.1, last step); until then @4 has no
  `context`.

**Line 81, `return "reserved"`**
- [`s_Return`](../specialize.py#L396): the walk is at depth 0 (not inside a helper), so
  [`exit_item`](../specialize.py#L1725) emits **@5** `exit`, `when` = `[Is(@3, True)]`. The state's flow
  becomes `RETURN`, so `block` stops walking the body of the `if`.

**After the `if`: `_join`**
- [`_join`](../specialize.py#L3020) merges the two states. The body ended with an `Exit`; the `else` is still
  live. The code after the `if` gets `when = []`, **not** `[Is(@3, False)]`. The code says why: a path that
  ended with an `Exit` in `S` carries its own condition, so the later code does not repeat the negation.
- The price: the later code must still wait for @3. That is not stored in its `when`; it comes from `needs`,
  which adds the condition of every earlier exit that is not ruled out ([records.md](records.md) §5.2).

**Lines 82 to 84** are walked the same way. **@6** `file::write /srv/shop/backorders.txt`, `when` = `[]`;
`f.write(item + "\n")` goes through `handle_call` and `handle_method` (`write` is quiet) to `record_write`, so
no new item; `return` emits **@7** `exit`, `when` = `[]`.

**Last: `analysis()`**
- [`analysis`](../specialize.py#L2001) first collects the conditions that some `when` names: `{@3}`. Then it
  walks the list. An access becomes an `Access`, with its `context` rebuilt from its `writes`
  ([`writes_context`](../specialize.py#L1880)): `{"item": "sku-7"}` for @4, `sku-7\n` for @6. A `Cond` is kept
  only if its test has no value, or some `when` names it. @3 has no value, so it stays.

The result, as printed (the script of §12.9 with `reads=True` adds the second line of each access):

```
@1  loop_tools.py:75  db::open  /srv/shop/stock.db  when=[]  waits=[]  hops=0
      reads: resource=[] context=None
@2  loop_tools.py:76  db::write  /srv/shop/stock.db  when=['after @1']  context="UPDATE stock SET n = n - 1 WHERE id = 'sku-7' AND n > 0"  waits=[]  hops=0
      reads: resource=[] context=[]
@3  loop_tools.py:78  cond  cur.rowcount == 1  value=(no value)  reads=['@2']
@4  loop_tools.py:79  file::write  /srv/shop/orders/sku-7.json  when=['@3=True']  context='{"item": "sku-7"}'  waits=['@2']  hops=1
      reads: resource=[] context=[]
@5  loop_tools.py:81  exit  when=['@3=True']
@6  loop_tools.py:82  file::write  /srv/shop/backorders.txt  when=[]  context='sku-7\n'  waits=['@2']  hops=1
      reads: resource=[] context=[]
@7  loop_tools.py:84  exit  when=[]
```

How to read it:
- **No access has any `reads`.** Everything they name comes from the argument `item` or from constants. What
  makes @4 and @6 wait is **not** their own fields: it is the condition @3 (in @4's `when`) and the exit @5
  (before @6). `waits` follows `reads` of @3, which is @2. So `waits=['@2']` and `hops=1`: the `UPDATE` is not
  performed.
- @2 has `hops=0` although it is `after @1`: `After` is not counted. It can be asked at once, and performed
  after @1.

### 12.4 How S changes when `known` gains the `UPDATE`'s result

The execution plane performs the `UPDATE` and reports its result. For a statement the result is a
`Snap(rowcount=..., lastrowid=...)` (§12.7). The real engine put exactly this into `known` for a run of the live
`reserve`: `db::open` gave `MISSING` (a connection is not plain data), the `UPDATE` gave
`Snap(rowcount=1, lastrowid=0)`.

`analyse` is then run **again from the start** with that `known`. Only three things differ from the cold walk:

1. At line 78, `statement_attribute` finds the result of @2 in `known` and answers `Known(1, origin={@2})`. The
   comparison is `True`, with origin @2.
2. `condition` makes the same `Cond` (same `where`), now with `test.value = True` and `test.reads = [@2]`,
   all of which are performed.
3. `s_If` has a truth value, so it walks **only the body**. The `else` and everything after the `if` are not
   walked. In the body, `return` makes the `Exit`, `flow` is `RETURN`, and `block` stops.

**`known` has the `UPDATE` with 1 row:**

```
@1  loop_tools.py:75  db::open  /srv/shop/stock.db  when=[]  waits=[]  hops=0
@2  loop_tools.py:76  db::write  /srv/shop/stock.db  when=['after @1']  context="UPDATE stock SET n = n - 1 WHERE id = 'sku-7' AND n > 0"  waits=[]  hops=0
@3  loop_tools.py:78  cond  cur.rowcount == 1  value=True  reads=['@2']
@4  loop_tools.py:79  file::write  /srv/shop/orders/sku-7.json  when=['@3=True']  context='{"item": "sku-7"}'  waits=['@2']  hops=0
@5  loop_tools.py:81  exit  when=['@3=True']
```

- @4 now has `hops=0`: `waits` is still `['@2']`, but @2 is in `known`. It can be asked.
- The backorder file and the second `return` are **gone**: the walk never reached them. (In the trace, the
  second half stops after `exit_item`: no `_join`, no line 82.)
- @3 stays in `S` because @4 and @5 name it in their `when`.

**`known` has the `UPDATE` with 0 rows** (`Snap(rowcount=0, lastrowid=0)`):

```
@1  loop_tools.py:75  db::open  /srv/shop/stock.db  when=[]  waits=[]  hops=0
@2  loop_tools.py:76  db::write  /srv/shop/stock.db  when=['after @1']  context="UPDATE stock SET n = n - 1 WHERE id = 'sku-7' AND n > 0"  waits=[]  hops=0
@3  loop_tools.py:82  file::write  /srv/shop/backorders.txt  when=[]  context='sku-7\n'  waits=[]  hops=0
@4  loop_tools.py:84  exit  when=[]
```

- The test is `False`, so `s_If` walks only the empty `else`: **the order file and its exit are gone**. The
  state's `when` is put back to what it was before the `if`, so the backorder write has `when = []`.
- The `Cond` of the cold walk is **gone** too. It has a value, and no item names it in its `when`, so
  [`analysis`](../specialize.py#L2001) drops it. This is the "decided conditions that nothing needs" of §11.2.
- The backorder write has `waits=[]`, `hops=0`: nothing before it can end the call any more, and its fields do
  not read anything.

In the real run with 1 row (§12.7) the engine asked two questions: `db::open` together with the `UPDATE` (one
question, decision 38), then the order file. The second can only be asked once the `UPDATE` has a result,
which is what the walk above shows: before it, @4 has `hops=1`. A `no` to the second stops the tool at the
`UPDATE`'s stop, before `commit` ([how-it-works.md](how-it-works.md) §4).

### 12.5 E3 `cleanup`: a loop over a file's lines

```python
45  def cleanup(job_path: str) -> str:
46      names = [l.strip() for l in open(job_path) if l.strip()]
47      for name in names:
48          os.remove(os.path.join(DATA, name))
49      with open(os.environ["REPORT_MODE"], "a") as out:
50          out.write(f"removed {len(names)} files\n")
51      return "done"
```

The call is `cleanup(job_path="/home/alice/jobs/tonight.txt")`.

**Cold walk** (`known = {}`), from the real trace:

| Line | What the walker does | Item |
| --- | --- | --- |
| 46 | `open(job_path)` is evaluated first (a comprehension evaluates its first iterable outside). `apply_sink` and `record`: a read, named by the argument. The handle is iterated: [`handle_method`](../specialize.py#L1426) asks [`content_of`](../specialize.py#L1453), which finds no result for @1, so the iteration is an `Unknown` that depends on @1. The comprehension is walked **once**, with `item = EVERY`. Its `if l.strip()` goes to `condition`. | @1 `file::read` (job file). @2 `cond l.strip()`, `where.item` = each, no value, `reads` = `[@1]`. `names` is an `Unknown` that depends on @1. |
| 47-48 | [`s_For`](../specialize.py#L514): `names` is not `Known`, so [`_finite`](../specialize.py#L2731) gives `None`, and [`loop_once`](../specialize.py#L568) walks the body once, with `where.item = EVERY`, and `name` an `Unknown`. `os.path.join` computes only on known values: its result is an `Unknown` that depends on @1. `os.remove` is in the catalogue: `record`, with a resource that is not known. A `for` has **no** `Cond` of its own: the template stands for "zero or more passes". | @3 `file::delete`, a **template** (`item each`). Its `resource` is `<object of os.remove() computed from loop_tools.py:46>` with `reads` = `[@1]`. `when` = `[]`. |
| 49 | `os.environ["REPORT_MODE"]`: [`e_Subscript`](../specialize.py#L984) takes the catalogue entry of `os.environ.__getitem__` and calls `apply_sink`: an `env::read`. [`performed_result`](../specialize.py#L2372) finds nothing in `known`, so the value is an `Unknown` that depends on @4. Then `open(<that>, "a")` is an access whose object waits on @4. | @4 `env::read REPORT_MODE`, `reads` = `[]`. @5 `file::write`, `resource.reads` = `[@4]`. |
| 50 | `out.write(...)` goes to `record_write`. The f-string uses `len(names)`, an `Unknown` that depends on @1. | no new item; @5 gets `context` `<data computed from loop_tools.py:46>`, `context.reads` = `[@1]`. |
| 51 | `return`: `exit_item`. | @6 `exit`, `when` = `[]`. |

```
@1  loop_tools.py:46  file::read  /home/alice/jobs/tonight.txt  when=[]  waits=[]  hops=0
@2  loop_tools.py:46, item each  cond  l.strip()  value=(no value)  reads=['@1']
@3  loop_tools.py:48, item each  file::delete  <object of os.remove() computed from loop_tools.py:46>  when=[]  waits=['@1']  hops=1
@4  loop_tools.py:49  env::read  REPORT_MODE  when=[]  waits=[]  hops=0
@5  loop_tools.py:49  file::write  <object of open() computed from loop_tools.py:49>  when=[]  context='<data computed from loop_tools.py:46>'  waits=['@1', '@4']  hops=2
@6  loop_tools.py:51  exit  when=[]
```

Note @5: its `resource` waits on @4 and its `context` on @1, so `waits=['@1', '@4']` and `hops=2`.

**With the job file in `known`.** The execution plane read it (a file read's result is its bytes):
`known = {@1: Result(b"a.csv\nb.csv\n")}`.

- Line 46: `content_of` turns the bytes into text, `handle_method` into `["a.csv\n", "b.csv\n"]`. The
  comprehension is unrolled in two passes. `condition` is called per pass, now with a value (`True`).
- Lines 47-48: `names` is `Known(["a.csv", "b.csv"])`, so `s_For` unrolls: two passes, `where.item` = 1 and 2.
  In each pass `os.path.join(DATA, name)` is computed for real, and `os.remove` gets a name.
- Both `Cond`s of the comprehension have values and nothing names them: `analysis()` drops them.
- Line 50: `len(names)` is `2`: `context` = `removed 2 files\n`.

```
@1  loop_tools.py:46  file::read  /home/alice/jobs/tonight.txt  when=[]  waits=[]  hops=0
@2  loop_tools.py:48, item 1  file::delete  /srv/data/a.csv  when=[]  waits=['@1']  hops=0
@3  loop_tools.py:48, item 2  file::delete  /srv/data/b.csv  when=[]  waits=['@1']  hops=0
@4  loop_tools.py:49  env::read  REPORT_MODE  when=[]  waits=[]  hops=0
@5  loop_tools.py:49  file::write  <object of open() computed from loop_tools.py:49>  when=[]  context='removed 2 files\n'  waits=['@1', '@4']  hops=1
@6  loop_tools.py:51  exit  when=[]
```

The template @3 became two records with `item 1` and `item 2`. Their `reads` still name the job read (the
name was computed from it), but it is performed, so `hops=0`. @5 has `hops=1`: only @4 is missing. When
`REPORT_MODE` is in `known` too (`"/var/log/report.txt"`), `performed_result` gives the value, and @5 is
`file::write /var/log/report.txt` with `hops=0`.

### 12.6 E1 `export_report`: a condition only data depends on

```python
24  def export_report(name: str) -> str:
25      tpl = open("/srv/templates/header.txt")
26      style = os.environ.get("REPORT_STYLE", "brief")
27      body = render(name)
28      if style == "full":
29          body = tpl.read() + body
30      with open(f"/srv/reports/{name}.txt", "w") as out:
31          out.write(body)
32      return "ok"
```

The test at line 28 depends on an environment variable, so **no argument decides it**: only a result can.

**Cold walk** (`name="q3"`):
- 25: `open` is an access: **@1** `file::read` of the header. The value is a handle (the content is not known).
- 26: `os.environ.get` goes through `call_method` to `apply_sink`: **@2** `env::read REPORT_STYLE`. `style` is an
  `Unknown` that depends on @2.
- 27: `render` is a function of the tool, so `call_user` walks into it ([`enter`](../specialize.py#L1621)). It
  only builds a string, so there is no item. `body` is `Known("<report q3>")` with origin `arg:name`.
- 28: the test is `Unknown`, so **@3** is a `Cond` with no value, `reads` = `[@2]`, and `s_If` walks both
  branches. In the body, `tpl.read()` asks `content_of`, which has nothing: `Unknown` that depends on @1. So
  `body` is `Unknown` in that branch and `Known` in the other.
- After the `if`, `_join` merges the two variable sets. `body` becomes an `Unknown` that depends on **both** @1
  and @2 (the branch's reason is added). Neither branch ended, so the `when` after the `if` is the one before it.
- 30-31: the write is **@4**, `when = []`, its `context` waits on @1 and @2 through `body`.

```
@1  loop_tools.py:25  file::read  /srv/templates/header.txt  when=[]  waits=[]  hops=0
@2  loop_tools.py:26  env::read  REPORT_STYLE  when=[]  waits=[]  hops=0
@3  loop_tools.py:28  cond  style == 'full'  value=(no value)  reads=['@2']
@4  loop_tools.py:30  file::write  /srv/reports/q3.txt  when=[]  context='<data computed from loop_tools.py:25, loop_tools.py:26>'  waits=['@1', '@2']  hops=2
@5  loop_tools.py:32  exit  when=[]
```

@3 is kept although no `when` names it, because it has no value. It is what lets the decision plane read
`REPORT_STYLE` first ([records.md](records.md) §5.4, `decides_condition`).

**`REPORT_STYLE` in `known`, `"brief"`, then `"full"`:**

```
@1  loop_tools.py:25  file::read  /srv/templates/header.txt  when=[]  waits=[]  hops=0
@2  loop_tools.py:26  env::read  REPORT_STYLE  when=[]  waits=[]  hops=0
@3  loop_tools.py:30  file::write  /srv/reports/q3.txt  when=[]  context='<report q3>'  waits=[]  hops=0
@4  loop_tools.py:32  exit  when=[]

@1  loop_tools.py:25  file::read  /srv/templates/header.txt  when=[]  waits=[]  hops=0
@2  loop_tools.py:26  env::read  REPORT_STYLE  when=[]  waits=[]  hops=0
@3  loop_tools.py:30  file::write  /srv/reports/q3.txt  when=[]  context='<data computed from loop_tools.py:25>'  waits=['@1']  hops=1
@4  loop_tools.py:32  exit  when=[]
```

- `"brief"`: the test is `False`, `s_If` walks only the (empty) else, so `tpl.read()` is never reached. The
  write's data is `<report q3>`, with no reads: `hops=0`. The header read @1 is still in `S` (every open is
  asked about at the open, decision 32), but no other record waits on it.
- `"full"`: the body is walked, `tpl.read()` has no content yet, so the data waits on @1: `hops=1`.
- In both, the `Cond` is gone: it has a value and nothing names it.

### 12.7 `known`: how a result comes back in

`known` is a mapping from a `where` to a `Result(value, failure)` ([records.py:254](../records.py#L254)). The
execution plane owns it ([execute.py](../execute.py), `Execution.known`); the loop hands it to `analyse` after
every result ([loop.py:118](../loop.py#L118)). `analyse` only reads it, and starts from the top each time. That
works because the `where`s are stable: the same call gives the same `where` whatever `known` holds
(`TestWalkIsStable` in [tests/test_analyse.py](../tests/test_analyse.py)).

The walker finds a result through `node_where`, the map from the plan node of a call to the `where` of its
record. What is in the `Result.value` is a snapshot (plain data, never a live object;
[`snapshot_of`](../catalog.py#L1322)):

| What the access gave | In `known` | Used by | What the walk makes of it |
| --- | --- | --- | --- |
| the bytes of a file read | `Result(b"a.csv\nb.csv\n")` | [`content_of`](../specialize.py#L1453), called by [`handle_method`](../specialize.py#L1426) (`read`, `readlines`, `for line in f`) and by `call_value` for a reader such as `json.load(f)` | the text (decoded unless the mode has `b`), its lines, the parsed JSON. The value's origin names the read, so `reads` does. |
| a database statement | `Result(Snap(rowcount=1, lastrowid=0))` | [`statement_attribute`](../specialize.py#L969), called by `attribute` | `cur.rowcount` and `cur.lastrowid` become `Known` |
| the value of an environment variable, or `None` | `Result("...")`, `Result(None)` | [`performed_result`](../specialize.py#L2372) | the sink's `replay` builds what the call returns (`os.environ["X"]` the string, or `KeyError` for `None`; `os.path.exists(p)` a bool) |
| no snapshot (a connection, a file object; the real run of `reserve` gave `MISSING` for `db::open` and for `file::write`) | `Result(MISSING)` | `performed_result`, `content_of` | the value stays `Unknown`, and reads `RUN`: only the running tool has it |
| a failure | `Result(failure=exc)` | `apply_sink` ([line 2136](../specialize.py#L2136)) and `performed_result`, both calling [`fail`](../specialize.py#L1926) | the path ends here; see below |
| nothing: not performed yet | no entry | | the value is an `Unknown` that waits for the access |

**`content_of`, `performed_result` and `statement_attribute`** were shown in 12.4 and 12.5. The three
branches of `performed_result` ([specialize.py:2372](../specialize.py#L2372)) are: a sink with a `replay` gives
what `replay` builds; a sink with no `replay` gives the snapshot; no snapshot, or a read through a file whose
position only the tool has, gives an `Unknown` with `RUN`.

**A failure: `fail`.** Real outputs, for the tools above:

```
E6, known = {@1: Result(MISSING), @2: Result(failure=sqlite3.OperationalError("no such table: stock"))}
@1  loop_tools.py:75  db::open  /srv/shop/stock.db  when=[]  waits=[]  hops=0
@2  loop_tools.py:76  db::write  /srv/shop/stock.db  when=['after @1']  context="UPDATE ... AND n > 0"  waits=[]  hops=0
@3  loop_tools.py:76, part 2  exit  when=[]

E3, the job file is missing (FileNotFoundError):
@1  loop_tools.py:46  file::read  /home/alice/jobs/tonight.txt  when=[]  waits=[]  hops=0
@2  loop_tools.py:46, part 2  exit  when=[]

E3, REPORT_MODE is not set (the read gave None; the replay of os.environ["X"] raises KeyError):
@1 ... @3  (the job read and the two deletes, as before)
@4  loop_tools.py:49  env::read  REPORT_MODE  when=[]  waits=[]  hops=0
@5  loop_tools.py:49, part 2  exit  when=[]
```

The steps in `fail`:
1. It sets the state's `flow` to `RAISE`. `block` then stops walking this path: nothing after the call is
   mentioned. That is why the report write and the final `return` are gone from the last output.
2. For each enclosing `try` of the walk, innermost first, it asks [`classify`](../specialize.py#L1942) which
   handlers take this exception (first match wins, by class). If any handler takes it, or may take it (its class
   is not known), `fail` returns, and `s_Try` goes on in that handler.
3. If none does, it calls `exit_item` with `part=len(made)`: the `Exit` is placed **after** the accesses of the
   failing call. In the outputs it is the `part 2` of the same line.

### 12.8 What the walk does not do

Beyond §11.10:

- **It does not remember anything between two runs of `analyse`.** All it knows is `fn`, `args` and `known`.
  Two calls with the same three give the same `S`.
- **A `for` makes no `Cond`.** Over an unknown collection the body is walked once as a template
  (`item = EVERY`); `where.item` is what tells the template from a pass. A `for` over a collection that is
  known but has more than 64 items stays a template for the extra passes ([`MAX_UNROLL`](../specialize.py#L58)).
- **A result that is not plain data cannot come back** (`MISSING`): a connection, a file object. What is
  computed from it is `RUN`, and is decided at the tool's own stop ([loop.md](loop.md) §3).
- **A test whose value is an `Unknown` is never guessed.** Both branches are walked, and the `Cond` has no
  value. The walk does not pick one; it waits for the result to be in `known`, and the next run of `analyse`
  decides the test.
- **`@n` is not stored.** The position of an item in `S` is only a name for printing. The stable name is the
  `where`.

### 12.9 Try it

Save as `try_walk.py` (the analyzer reads source code, so the tool must be in a file), then run
`PYTHONPATH=workspace .uv-venv/bin/python try_walk.py` from the repository root.

```python
from unfurl import records
from unfurl.catalog import Snap
from unfurl.examples import loop_tools as tools
from unfurl.records import Access, Cond, Is, Result, hops, waits
from unfurl.specialize import analyse


def show(S, known, reads=False):
    at = lambda w: "RUN" if w == records.RUN else f"@{S.position(w) + 1}"
    names = lambda e: [at(w) for w in sorted(e.reads, key=lambda w: S.position(w) or 0)] if e is not None else None
    for n, item in enumerate(S.items, 1):
        if isinstance(item, Access):
            when = [f"{at(r.cond)}={r.value}" if isinstance(r, Is) else f"after {at(r.access)}" for r in item.when]
            more = f"  context={str(item.context)!r}" if item.context is not None else ""
            wait = [at(w) for w in sorted(waits(item, S), key=S.position)]
            line = f"@{n}  {item.where}  {item.action}  {item.resource}  when={when}{more}  waits={wait}  hops={hops(item, S, known)}"
            if reads:
                line += f"\n      reads: resource={names(item.resource)} context={names(item.context)}"
            print(line)
        elif isinstance(item, Cond):
            value = item.test.value if item.test.has_value else "(no value)"
            print(f"@{n}  {item.where}  cond  {item.test.text}  value={value}  reads={names(item.test)}")
        else:
            when = [f"{at(r.cond)}={r.value}" for r in item.when]
            print(f"@{n}  {item.where}  exit  when={when}")


args = {"item": "sku-7"}
S = analyse(tools.reserve, args, {})                 # known = {}: nothing performed yet
show(S, {}, reads=True)
opened, update = S.items[0].where, S.items[1].where
for rows in (1, 0):                                  # the UPDATE changed 1 row, then 0 rows
    known = {opened: Result(records.MISSING), update: Result(Snap(rowcount=rows, lastrowid=0))}
    print()
    show(analyse(tools.reserve, args, known), known)
```

Try also `tools.cleanup` with `{"job_path": "/home/alice/jobs/tonight.txt"}` and
`known = {S.items[0].where: Result(b"a.csv\nb.csv\n")}`, and `tools.export_report` with `{"name": "q3"}`.

## 13. One small tool, from source to records, every field

A complete walk of the real analyzer on a seven-line tool: the source, its syntax tree, the `eval` calls, and
every field of every record, before and after the engine learns one result. Reproduce it with
`specialize.analyse(cleanup, {"job": "/srv/jobs/tonight.txt"}, known)`.

### 13.1 The source

```python
import os

def cleanup(job):                                        # line 3
    names = open(job).read().split()                     # line 4
    for name in names:                                   # line 5
        if name.endswith(".csv"):                        # line 6
            os.remove(os.path.join("/srv/data", name))   # line 7
    return len(names)                                    # line 8
```

Called as `cleanup(job="/srv/jobs/tonight.txt")`.

### 13.2 The syntax tree

`ast.parse` gives a tree of objects. The function node's `body` is a **list** of three statements; the `For`
node has its own `body` list, and so on down:

```
FunctionDef cleanup
 ├─ Assign (4)   target Name('names')   value Call(Attribute(Call(Attribute(Call(Name('open'), [Name('job')]), 'read')), 'split'))
 ├─ For (5)      target Name('name')    iter Name('names')
 │   └─ If (6)   test Call(Attribute(Name('name'), 'endswith'), [Constant('.csv')])
 │       └─ Expr (7)  Call(Attribute(Name('os'), 'remove'), [Call(Attribute(Attribute(Name('os'),'path'),'join'), [Constant, Name('name')])])
 └─ Return (8)   Call(Name('len'), [Name('names')])
```

There are two families of nodes. **Statements** (`Assign`, `For`, `If`, `Expr`, `Return`) do something and
have no value. **Expressions** (`Call`, `Attribute`, `Name`, `Constant`, ...) have a value. A large expression
is made of smaller ones, down to `Name` and `Constant` at the leaves.

### 13.3 Two recursive functions: `block` and `eval`

```
 block(list of statements)        specialize.py:359      runs statements in order; no value
     → s_<Kind>(statement)        s_Assign, s_For, s_If, s_Expr, s_Return, ...
          calls eval(...) on the expressions inside the statement
          calls block(...) on the statement lists inside it (a for's body, an if's body)

 eval(one expression)             specialize.py:926      returns the expression's value
     → e_<Kind>(expression)       e_Name, e_Constant, e_Call, e_BinOp, ...
          calls eval(...) on its child expressions first, then combines their values
          (never block: expressions contain no statements)
```

The walk of this tool: `block` gets the function's three statements. `s_Assign` (line 4) evaluates the
right-hand side and stores it in `env` (the walker's own table from variable name to value, filled at the
start with the call's arguments). `s_For` (line 5) calls `block` on its body, which reaches `s_If` (line 6),
which calls `block` on its body, which reaches `s_Expr` (line 7). Then `s_Return` (line 8).

The real `eval` calls for line 4, printed from inside the analyzer (indentation is nesting):

```
eval Call  open(job).read().split()          ← s_Assign asks for its right-hand side
  eval Call  open(job).read()                ← to call .split(), first the object it is called on
    eval Call  open(job)                     ← to call .read(), first the object it is called on
      eval Name  open   = Known(<built-in function open>)      found in the builtins
      eval Name  job    = Known('/srv/jobs/tonight.txt')       found in env: the argument
      = Known(Handle(node=1, file, '/srv/jobs/tonight.txt'))   ← open is in the catalogue:
                                                                 access record #1 is made here
    = Unknown(depends on {1}, ".read()")     ← the file's content does not exist yet
  = Unknown(depends on {1}, ".split()")      ← split of an unknown is unknown, same dependency
```

`s_Assign` then sets `env["names"] = Unknown(depends on access 1)`. The rest of the walk:
- `s_For`: `names` is unknown, so the body is walked once as a **template** (`item = -1`: it stands for every
  pass), with `name = Unknown(depends on 1)`;
- `s_If`: the test is unknown → **condition record #2**, waiting on access 1. Both branches are walked; the
  `if` branch carries `Is(#2, True)`;
- `s_Expr` → `eval` of `os.remove(...)`: `os` is found in the module's globals, `os.remove` is in the catalogue,
  its argument is unknown → **access record #3**, waiting on access 1;
- `s_Return` → **exit record #4**.

### 13.4 The records, walk 1 (`known = {}`)

```
#1 Access
   where    = Where(site=Site(line=4, col=12, end_line=4, end_col=21), via=(), item=(), part=0)
   action   = 'file::read'
   resource = Expr(text='/srv/jobs/tonight.txt', value='/srv/jobs/tonight.txt', reads=[])
   context  = None
   when     = {}  (always)
   derived:  waits = []  hops = 0        → can be asked now

#2 Cond
   where    = Where(site=Site(line=6, col=11, end_line=6, end_col=32), via=(), item=(-1,), part=0)
   test     = Expr(text="name.endswith('.csv')", value=MISSING, reads=[line 4])

#3 Access
   where    = Where(site=Site(line=7, col=12, end_line=7, end_col=54), via=(), item=(-1,), part=0)
   action   = 'file::delete'
   resource = Expr(text='<object of os.remove() computed from full_tool.py:4>', value=MISSING, reads=[line 4])
   context  = None
   when     = {Is(#2, True)}
   derived:  waits = [line 4]  hops = 1  → cannot be asked yet: it needs the read's result

#4 Exit
   where    = Where(site=Site(line=8, col=4, end_line=8, end_col=21), via=(), item=(), part=0)
   when     = {}  (always)
```

| Field | Where it comes from |
| --- | --- |
| `where.site` | the expression node's start and end position: `open(job)` spans columns 12 to 21 of line 4 |
| `where.via` | the call sites of the tool's own helpers the walk went through (none here) |
| `where.item` | the loop pass, from 1; `-1` is a template for every pass, while the items are not known |
| `where.part` | which access of one call (`shutil.copy` makes two); 0 here |
| `action` | the catalogue entry of the function object: `os.remove` → `file::delete` |
| `resource` | the evaluated argument: `value` is the real name when known, else `MISSING`; `reads` are the accesses it came from (access 1 is the read on line 4) |
| `context` | data written, or a program's arguments; none for a read or a delete |
| `when` | the conditions of the path the walker was on when it made the record |
| `waits`, `hops` | derived from the records, never stored (records.md) |

### 13.5 Walk 2: one result comes back

The read was allowed, and the tool runs until it reaches it; the engine performs it at the tool's own place
and gets `b"a.csv b.txt\n"` (nothing is read ahead, decision 39). The analysis runs the **same walk again
from the top** with `known = {access #1: that content}`. Now `.read()` is
`Known('a.csv b.txt\n')`, `.split()` is `Known(['a.csv', 'b.txt'])`, and `s_For` walks the body once per item:

```
#1 Access   (as before)
#2 Cond     where = ...line 6..., item=(1,)    test = Expr(value=True, reads=[line 4])
#3 Access   where = ...line 7..., item=(1,)
            action   = 'file::delete'
            resource = Expr(text='/srv/data/a.csv', value='/srv/data/a.csv', reads=[line 4])
            when     = {Is(#2 pass 1, True)}
            derived:  waits = [line 4]  hops = 0     → now it is asked: "delete /srv/data/a.csv?"
#4 Exit     (as before)
```

On pass 2, `name` is `Known('b.txt')`, the test evaluates to `False`, and the `if` body is not walked: no delete
record for `b.txt`. Its condition is decided and nothing depends on it, so it is dropped.

### 13.6 What the walker computes, and what it never does

**`open(job)` is not run.** Both `open` and `job` are known, so the walker *could* call it; what stops it is
that `open` is in the catalogue. For a catalogued function, `apply_sink` makes the record and returns a
stand-in instead of calling it: a `Handle`, "the file that would be opened"
([specialize.py:2113](../specialize.py#L2113)). Reading from a `Handle` gives the file's content only if that
read is in `known`; otherwise `Unknown`. The real `open` runs later, in the execution plane, after the
question.

**`2 + 2` is computed, for real.** `e_BinOp` ([specialize.py:1096](../specialize.py#L1096)) evaluates both
sides (`Known(2)`, `Known(2)`) and `binary` ([specialize.py:1101](../specialize.py#L1101)) applies Python's own
`operator.add` to them: `Known(4)`. It does so only when both values are of built-in data types (numbers,
strings, bytes, tuples, lists, dicts, sets, paths; `_SAFE_TYPES`), whose operators cannot touch anything
outside the process. Likewise, a function on the pure list (`len`, `os.path.join`, `str.endswith`,
`json.loads`, ...) is called on known arguments ([specialize.py:1544](../specialize.py#L1544)).

**The tool's own function is walked, not run.** `call_user` ([specialize.py:1598](../specialize.py#L1598))
parses the helper's source, binds its parameters to the evaluated arguments, and calls `block` on its body
with the same walker. Its calls go through the same four ways as the tool's: catalogue, pure, walk, unknown.

**So is this interpreting the tool?** Yes, for the part that is pure computation. This is partial evaluation:
the walker interprets the tool on the values it knows, really computing what is safe to compute (arithmetic,
string work, pure library functions), and stopping at everything that would touch the outside world, which
becomes a record instead. It never performs an access. The tool will redo the same pure computations when it
runs; that duplication is harmless, because they have no effect.

**Why not let the execution plane run the tool up to each point instead?** Running the tool performs its
accesses, including writes, and they cannot be undone (decision 12). The point of the analysis is to know the
questions *before* the accesses they are about: in E3 the deletes are asked before the first delete. The
analyzer therefore runs only what has no effect. Where it needs a real result, it waits for the tool to
produce it, in its own order, and the question is asked as soon as the result is in: the job file's content
above, E6's order file after the `UPDATE` returns. Nothing is read ahead (decision 39), so a question that
needs a read placed after a write comes after that write (E3's report).

One caveat: naming a file resolves its symlinks, which asks the file system about the path's folders. This is
done during the analysis. It reads no file's content, and decision 15 does not count it as an access.
