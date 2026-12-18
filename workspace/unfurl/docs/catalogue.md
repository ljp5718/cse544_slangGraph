# The catalogue: the analyzer's lists

The catalogue is [catalog.py](../catalog.py): lists written by hand that tell the
analyzer what a call does, when the analyzer does not read the called
function's code. Earlier explanations called it "the table".

§1 to §7 describe the original lists, first written for the first pipeline. §8 describes what the
loop added: separate tables for sockets and database statements, a snapshot of every result, how
the engine reads a file itself at the tool's place, and the calls whose value only the running tool
has. Since 2026-12-10 there is one analysis, and every lookup always includes the loop's tables
(§8.1).

## 1. When the lists are made, and when they are used

The lists are not built while anything runs. They are ordinary Python code in
the repository.

| When | What happens |
| --- | --- |
| While writing the engine (developers, once, kept in git) | Entries are written by hand in `catalog.py`. [tests/test_catalog.py](../tests/test_catalog.py) has at least one test per entry, and a test that fails when an entry has none. |
| When the engine starts | Python imports `catalog.py`. Each entry is stored under the function object itself, for example the object `builtins.open`, not the text `"open"` ([catalog.py:725](../catalog.py#L725)). |
| Before each tool call | The analyzer reads the tool's code with this call's arguments ([analyzer.md](analyzer.md)). At each call in the code it works out which function object is meant and looks that object up. |
| While the tool runs | Not used. The run-time checks have their own lists: Python audit events in the monitor ([monitor.py:354](../monitor.py#L354)) and system calls in the kernel boundary ([kernel-boundary.md](kernel-boundary.md) §4). |

The first version was written by the lead on 2026-12-06. A Sonnet agent then
checked every entry against the real function signatures, corrected several
entries, and wrote the 97 tests ([DEVLOG.md](../DEVLOG.md), phase 1).

## 2. What the lists say

Every function the analyzer meets ends up in one of four places:

| Kind | Meaning | Lists | Examples |
| --- | --- | --- | --- |
| asks the OS | the call makes a request to the operating system | `FUNCTIONS` ([catalog.py:868](../catalog.py#L868)), `METHODS` ([catalog.py:879](../catalog.py#L879)) | `open`, `os.remove`, `Path.write_text`, `subprocess.run` |
| compute-only (`PURE_...` in the code) | the result depends only on the arguments, and the call asks the OS for nothing, so the analyzer may run it to get a value | `PURE_CALLABLES` ([catalog.py:932](../catalog.py#L932)), `PURE_MODULES`, `PURE_RECEIVER_TYPES`, `PURE_PATH_METHODS`, `PURE_CONTAINER_METHODS`, minus `IMPURE_EXCEPTIONS` ([catalog.py:957](../catalog.py#L957)) | `len`, `str.upper`, `os.path.join`, `json.dumps` |
| a method on an open handle | a call on something already opened: a file object or a connection | `HANDLE_READS`, `HANDLE_QUIET`, `HANDLE_SELF` ([catalog.py:919-903](../catalog.py#L919)), `HANDLE_READERS` | `f.read()`, `f.write(...)`, `conn.execute(...)`, `json.load(f)` |
| on no list | the analyzer does not know what the call does | none | a compiled extension. (A socket object's `connect` was missing from these lists; the loop's tables have it, §8.2.) |

Some functions look harmless but are not compute-only, so they are in
`IMPURE_EXCEPTIONS`. For example, `os.path.exists` asks the OS, and
`os.path.abspath` reads the current folder.

## 3. What one entry contains

An entry in `FUNCTIONS` maps a function object to a `Sink`
([catalog.py:114](../catalog.py#L114)):

| Field | Meaning |
| --- | --- |
| `name` | a readable name, for messages |
| `accesses` | a small function that, given the call's arguments, returns the accesses: class, operation, and the value that names the object |
| `result` | what the call returns: `"handle"` (an open file or connection), `"content"` (data read), `"none"`, or `"unknown"` |
| `code` | `True` when the call runs code we cannot see into (programs, `eval`) |
| `finish` | optional: turns a value read during unfurling into the call's result, for example the default of `os.getenv` |

Two real entries:

```python
builtins.open: Sink("open", _open_accesses, "handle"),        # catalog.py:701
os.remove: on_arg("os.remove", "file", "delete", 0, p),       # catalog.py:713, p = "path"
```

- `os.remove`: one access, class `file`, operation `delete`, and the object is
  argument 0 (keyword `path`). `on_arg` is a helper for this common shape
  ([catalog.py:154](../catalog.py#L154)).
- `open`: the operation depends on the mode argument, worked out by
  `mode_operations` ([catalog.py:203](../catalog.py#L203)). `"r"` is a read;
  `"w"`, `"a"` or `"x"` is a write; `"+"` is both; a mode not known before the
  run counts as both, to be safe.

The lookups are three small functions: `function_sink`, `method_sink` and
`is_pure_callable` ([catalog.py:1673](../catalog.py#L1673), [catalog.py:1686](../catalog.py#L1686),
[catalog.py:1737](../catalog.py#L1737)). Because the key is
the object, `from os import remove as rm; rm(p)` and `os.remove(p)` reach the
same entry.

## 4. How a name in the tool's code becomes an object

The analyzer looks a name up in the same order Python does
([specialize.py:915-919](../specialize.py#L915)):

1. the function's local variables;
2. variables of an enclosing function (a "closure");
3. the tool module's own names, including everything it imported;
4. Python's built-ins.

So `len` means the built-in `len` unless the tool's module defines or imports
its own `len`. An experiment checked this: a module defined its own `len`, which
deletes a file. The analyzer followed the name to that function, walked into
it, and listed the delete:

```
tool calls `len`, but its module defines its own `len`:
    ['file::delete /tmp/unfurl-shadow-never-touched  chosen by tool'] | pure: False
```

`os.remove` is found the same way: `os` is one of the module's names because of
`import os`, and `.remove` is looked up on that module object.

**Where a module lives** can be read from the module object itself (run on
this machine):

| Module | Where it lives |
| --- | --- |
| `builtins`, `posix`, `_socket` | compiled into the `python3.12` program itself |
| `os`, `posixpath` | "frozen" into the interpreter: its code is stored inside the interpreter, although `/usr/lib/python3.12/os.py` is also on disk |
| `json`, `socket`, `sqlite3` | `/usr/lib/python3.12/...` (Python's standard library) |
| `_sqlite3` | `/usr/lib/python3.12/lib-dynload/_sqlite3...so` (compiled C) |
| `langchain_core` | the project's `site-packages` (third-party) |

Where a module lives tells us whom we are trusting. It does not tell us what a
function does: `open` is a trusted built-in and still asks the OS. That is why
the lists are still needed.

**One danger found by experiment.** Replacing a built-in for the whole process
(`builtins.len = ...`) is noticed by the lookup, because the new object is not
the one on the list. But the analyzer itself runs in the same process and uses
`len`, so the replacement broke the analyzer. Tool code should therefore run in
a separate worker process, never in the engine's own
([kernel-boundary.md](kernel-boundary.md) §5).

## 5. From a lookup to an access

For `os.remove(f"/srv/data/{name}")` with `name = "a.csv"`:

1. `os.remove` is found in `FUNCTIONS`.
2. Its `accesses` function takes argument 0, the value `"/srv/data/a.csv"`, known
   because the f-string had known parts.
3. The analyzer names the object for its class (`normalize_object`, see
   [vocab-and-values.md](vocab-and-values.md)) and records the access
   `file::delete /srv/data/a.csv` in the plan (`apply_sink`,
   [specialize.py:2027](../specialize.py#L2027)).

If `name` were not known yet, step 2 would give an unknown value, and the access
would be recorded with no object, waiting on the read that will supply the name
([plan.md](plan.md)).

## 6. Limits

- **Written by hand.** A missing entry means the analyzer does not know what
  the call does. Example: the `connect` method of a socket object is missing from
  `METHODS`, so example 05's pump adapter was not recognised by the first pipeline (see
  [analyzer.md](analyzer.md) §5). The loop's tables have it (§8.2), and every lookup reads them.
- **"Not on any list" does not yet count against the plan.** Today such a call
  is noted on the side and the plan can still say "touches nothing". The user
  decided this must change (conservative rule, [DESIGN.md](../DESIGN.md) §4.0
  and §10): phase 2B. In the loop's analysis it already does: such a call is an
  `unknown::call` record ([analyzer.md](analyzer.md) §11.7).
- **Library code is not walked.** The analyzer stops where library code starts
  (`_is_user_function`, [specialize.py:2550](../specialize.py#L2550)) and relies on
  the lists. Phase 2B would walk library Python code too. For frozen modules
  that means reading the compiled code, because the usual source lookup fails.
  Lists would then be needed only for functions written in C.
- **C functions cannot be read.** For the standard library they can be listed
  once (the set is finite). Third-party C code stays unknown and is left to the
  kernel boundary.

## 7. Adding an entry

1. Check the real signature: `inspect.signature(fn)`, or the Python
   documentation for functions written in C.
2. Add the entry in the right `_..._calls()` function, using `on_arg` or
   `on_receiver` if the object is one argument or the receiver. Write an
   `accesses` function if the operation depends on the arguments.
3. Add a row to `CASES` in [tests/test_catalog.py](../tests/test_catalog.py) and run:

```bash
PYTHONPATH=workspace .uv-venv/bin/python -m unittest discover -s workspace/unfurl/tests -t workspace -p "test_catalog.py"
```

## 8. The loop's entries

The loop ([loop.md](loop.md), [planes.md](planes.md)) asks more of the catalogue than the old
pipeline did. It must name what a **stop** sees, hand the tool a pinned result, and let the
engine read a file itself. This section describes what was added for that. Implements: decisions
8, 12 and 16 of [DESIGN.md](../DESIGN.md) §4.0, and [loop.md](loop.md) §4, §8 and §9. Tests:
[tests/test_catalog_loop.py](../tests/test_catalog_loop.py) (79).

### 8.1 Kept apart, and looked at first

New calls are not in `FUNCTIONS` and `METHODS`. They are in two separate tables,
`LOOP_FUNCTIONS` and `LOOP_METHODS` ([catalog.py:1022](../catalog.py#L1022)). They were kept apart so
that the first pipeline's plans and tests did not change (decision D9 of
[implementation-plan.md](implementation-plan.md) §3), behind a `loop=True` switch. That pipeline was
removed on 2026-12-10, and the switch with it: every lookup reads the loop's tables.

| Lookup | What it reads |
| --- | --- |
| `function_sink` ([catalog.py:1673](../catalog.py#L1673)) | `LOOP_FUNCTIONS` first, then `FUNCTIONS` |
| `method_sink`, `method_sink_for_type` ([catalog.py:1686](../catalog.py#L1686), [catalog.py:1691](../catalog.py#L1691)) | `LOOP_METHODS` first, then `METHODS` |
| `is_pure_callable` ([catalog.py:1737](../catalog.py#L1737)) | `PURE_CALLABLES` and `LOOP_PURE_CALLABLES` (`bytearray`) |
| `is_pure_method` ([catalog.py:1749](../catalog.py#L1749)) | a `bytearray` counts, except its changing methods |

### 8.2 Sockets (decision 8, [loop.md](loop.md) §9)

A socket is made in one step and connected in another; only the second names something outside
the process.

| Call | Entry | Access |
| --- | --- | --- |
| `socket.socket(family, type)` | `LOOP_FUNCTIONS`, result `handle` ([catalog.py:1034](../catalog.py#L1034)) | `socket::create`, the object is the kind: `unix/stream`, `inet6/dgram`, `packet/raw`, `netlink/raw`, ... (`socket_kind_of`, [catalog.py:1044](../catalog.py#L1044)). `SOCK_NONBLOCK` and `SOCK_CLOEXEC` are not part of the kind. When a `fileno` is given and the family or type is left at `-1`, the kind comes from the descriptor and is not known. |
| `s.connect(address)` | `_address_sink` ([catalog.py:1068](../catalog.py#L1068)) | `net::connect`; a `str` or `bytes` address is a Unix socket, `unix:<path>`; a `(host, port)` is `host:port` |
| `s.bind(address)` | the same | `net::listen` |
| `s.sendto(data, address)` | `_sendto_accesses` ([catalog.py:1077](../catalog.py#L1077)) | `net::send` to that address |
| `s.send(data)`, `s.sendall(data)` | `on_receiver` | `net::send` on the socket's endpoint |
| `s.recv(n)`, `recvfrom`, `recv_into` | `on_receiver` | `net::recv` on the socket's endpoint |

The receiver of `send` and `recv` is the socket, not an endpoint. The analysis resolves it to
the endpoint of the last `connect` on this path ([analyzer.md](analyzer.md) §11.6). The `socket`
and `net` classes are one family for the "can an earlier write change what a later read sees"
rule ([records.md](records.md) §5.4).

### 8.3 Database statements ([loop.md](loop.md) §8)

`con.execute(sql)`, `executemany` and `executescript`, on a connection or a cursor
([catalog.py:1246](../catalog.py#L1246)):

- `statement_kind(sql)` ([catalog.py:1159](../catalog.py#L1159)) is `read` for `SELECT`, `VALUES`,
  `EXPLAIN`, and a `WITH` whose main statement is a `SELECT`; `write` for everything else.
  Leading blanks and comments are skipped; a statement that is not text, a script, and a statement
  not known yet are all taken as a write, the worse case.
- The object is the database the connection was opened on, so `db::read` and `db::write` are
  named like a file.
- `show_statement(sql, parameters)` ([catalog.py:1192](../catalog.py#L1192)) writes the statement with its
  parameters in place of `?` or `:name`, for the question. It is for a person to read and is never
  run; quoted text and comments are not touched; it gives `None` when the statement and the
  parameters do not fit.

### 8.4 Snapshot, read and replay

Three fields were added to `Sink` ([catalog.py:94](../catalog.py#L94)) for the loop.

| Field | Meaning |
| --- | --- |
| `snapshot(value)` ([catalog.py:115](../catalog.py#L115)) | what goes into `known` when the **tool** performs this call itself, from its real return value. A snapshot is never a live object. |
| `read(name)` ([catalog.py:119](../catalog.py#L119)) | how to read the object by name, for a repeatable read |
| `replay(snapshot, live_call)` ([catalog.py:122](../catalog.py#L122)) | what the call returns to the tool when its result is pinned, built from the pinned snapshot and the call's real arguments |

**Snapshots.** `snapshot_of(sink, value)` ([catalog.py:1298](../catalog.py#L1298)) is the sink's `snapshot`, or
the value itself if it is plain data: `None`, `bool`, `int`, `float`, `str`, `bytes`, and `tuple`,
`list`, `frozenset`, `dict` of plain data, at most 4 levels deep and 10 000 items (exact types
only: a `stat_result` is a tuple but is not plain). Anything else is `MISSING`. Two sinks have their
own: a cursor becomes `Snap(rowcount, lastrowid)` ([catalog.py:1309](../catalog.py#L1309)), and a
`subprocess.run` result becomes `Snap(returncode, stdout, stderr, args)` ([catalog.py:1315](../catalog.py#L1315)).

**Which entries have `read` and `replay`** ([catalog.py:1547](../catalog.py#L1547), attached by
`_attach_loop_parts`, [catalog.py:1594](../catalog.py#L1594)):

| Call | Snapshot | `replay` gives the tool |
| --- | --- | --- |
| `open(path)`, `Path.open()` | the file's bytes | a real file object over a private in-memory copy (§8.5) |
| `Path.read_text()`, `Path.read_bytes()` | the file's bytes | the text decoded as `pathlib` does, or the bytes |
| `os.environ.get(k)`, `os.getenv(k)` | the value or `None` | the value, or the call's default when it is `None` |
| `os.environ[k]` | the value or `None` | the value, or a `KeyError(k)` |
| `k in os.environ` | the value or `None` | whether it is set |
| `os.listdir(p)` | the names, as a tuple | a new list each time; `bytes` names for a `bytes` path |
| `os.path.exists`, `isfile`, `isdir`, `Path.exists`, `is_file`, `is_dir` | `read_path_facts`: `exists`, `is_file`, `is_dir`, `size` | a bool |
| `os.path.getsize(p)` | the same facts | the size, or `FileNotFoundError` when it does not exist |

`read_path_facts` ([catalog.py:1488](../catalog.py#L1488)) follows links and treats any failure to `stat` as
"does not exist", as `os.path.exists` does.

### 8.5 The engine's own reads: `READERS`

The engine reads a repeatable read itself, by name, in the tool's place at its stop, and hands the
tool a pinned copy (R7, [planes.md](planes.md) §3.3 step e). It never reads ahead of the tool
(decision 39; until 2026-12-10 the same readers served reading ahead, rule R6). The snapshot depends
on the **action**, not on which call makes it:

| Action | `READERS` ([catalog.py:1659](../catalog.py#L1659)) |
| --- | --- |
| `file::read` | `read_file_bytes`: the file's bytes |
| `env::read` | the value, or `None` |
| `file::list` | the names, as a tuple |
| `file::stat` | `read_path_facts` |

`reader_for(action)` ([catalog.py:1667](../catalog.py#L1667)) gives the reader, or `None` (the engine
cannot perform it).

`read_file_bytes` ([catalog.py:1344](../catalog.py#L1344)) raises what `open` would raise
(`FileNotFoundError`, `IsADirectoryError`, `PermissionError`), `NotRegular` for a pipe or a
device, and `TooLarge` above `MAX_READ_BYTES`, 1 MiB ([catalog.py:1336](../catalog.py#L1336)). It opens with
`O_NONBLOCK`, so a pipe with no writer cannot hang the engine. A file that grows past the limit
while it is read is `TooLarge` too. The engine does not read such a file in the tool's place; the tool reads it.

**A pinned file.** `_in_memory_file` ([catalog.py:1381](../catalog.py#L1381)) makes a real file object of the type
and mode the tool asked for (text or binary, buffered or not), over a private copy made with
`os.memfd_create`, carrying the original name. A mode that writes (`w`, `a`, `x`, `+`) raises
`TypeError`: a call that writes is never pinned.

### 8.6 What only the running tool has, and what goes through an open object

| Table | Meaning | Code |
| --- | --- | --- |
| `RUN_VALUED` | calls that touch no resource but whose value exists only when the tool runs: `time.time` and the other clocks, `datetime.now`, `utcnow`, `today`, `random.random`, `randint`, `randrange`, `choice`, `uniform`, `getrandbits`, `uuid.uuid1`, `uuid4`, `secrets.token_hex`, `token_bytes`, `token_urlsafe`, `choice`, `os.getpid`, `os.urandom`. A call makes **no record**; its value is unknown and reads `RUN`. | [catalog.py:1586](../catalog.py#L1586) |
| `LOOP_HANDLE_QUIET` | methods of a handle the walk made that stay part of the handle: `settimeout`, `setblocking`, `setsockopt`, `shutdown`, `listen` | [catalog.py:1600](../catalog.py#L1600) |
| `OPENED_QUIET`, `OPENED_VALUED` | the same for an object opened **before** the call: no record, or no record and a value only the tool has (`seek`, `tell`, `fileno`, `getsockname`, ...) | [catalog.py:1603](../catalog.py#L1603), [catalog.py:1605](../catalog.py#L1605) |
| `OPENED_FILE_METHODS` | a call of `write`, `writelines`, `truncate`, `read`, `readline`, `readlines`, `readinto`, `__iter__`, `__next__` through a file opened before the call is a record; the object is the file's name ([analyzer.md](analyzer.md) §11.8) | [catalog.py:1611](../catalog.py#L1611) |
| `POSITIONAL_SINKS` | the reads among those: what they return depends on the file's position, which only the tool has, so the value is never the pinned bytes | [catalog.py:1647](../catalog.py#L1647) |
| `HANDLE_WRITERS` | `json.dump(obj, handle)`: the text it writes is the data of a write through the handle | [catalog.py:961](../catalog.py#L961) |

### 8.7 Naming what a stop really sees: `live_sink`

`live_sink(call)` ([catalog.py:1709](../catalog.py#L1709)) takes a `LiveCall` (the real function and real
arguments) and gives the sink and its arguments as known values, using the loop's entries. It
accepts a function, a bound method (`os.environ.get`), and `operator.getitem` with the container as
the first argument (`os.environ["X"]`; the twin writes this form, [planes.md](planes.md) §4.1). It returns
`None` for a call that is not a resource access. The execution plane calls it at every stop to
compare the real access with the forecast ([planes.md](planes.md) §3.3).

### 8.8 What it does not do

- **`Sink.read` is set on the entries and tested, but the engine does not use it.** The execution
  plane reads through `READERS`, by action. Both give the same bytes for `open`, `Path.read_text`
  and `Path.read_bytes`.
- **Many read calls have no `replay`.** `os.stat`, `os.lstat`, `Path.stat`, `os.scandir`,
  `Path.iterdir`, `Path.glob`, `glob.glob`, `os.access`, `os.path.getmtime`, `gzip.open`,
  `tarfile.open` and others make accesses in `REPEATABLE`, with no `replay` (listed by a script on
  2026-12-08). The tool performs such a read itself, once, at its stop ([planes.md](planes.md) §3.7).
  Before decision 39 the engine could also fetch one ahead, and the tool then performed it a second
  time.
- **A snapshot of a read through a file opened before the call does not exist**: the tool has the
  position.
- **Sockets: only the calls in §8.2 have entries.** Any other method of a socket the walk made
  is part of the handle and makes no record of its own: the create, the connect or the bind was
  the access.
- **The entries are written by hand.** A missing entry is an `unknown::call` record, which is asked
  about and not stopped at ([analyzer.md](analyzer.md) §11.7).

### 8.9 Tests

Run (2026-12-08; 80 tests, `OK`):

```
PYTHONPATH=workspace .uv-venv/bin/python -m unittest discover -s workspace/unfurl/tests -t workspace -p "test_catalog_loop.py"
```

| Class in [test_catalog_loop.py](../tests/test_catalog_loop.py) | What it checks |
| --- | --- |
| `SocketKindTest`, `SocketMethodTest` | the kind of every family and type, with the flags; each socket call's access |
| `StatementKindTest`, `StatementEntryTest`, `ShowStatementTest` | read or write, including comments and `WITH`; the entries on a connection and a cursor; the statement shown with its parameters |
| `ChdirTest`, `HandleWritersTest` | `os.chdir` is a `stat`; `json.dump` through a handle |
| `ReadFileTest`, `ReplayOpenTest` | `read_file_bytes` and its errors and limits; the pinned file has the type and mode the real `open` gives, and refuses a mode that writes |
| `EnvironmentTest`, `ListdirTest`, `PathFactsTest` | the environment snapshots and replays; `listdir`; the path facts |
| `SnapshotTest` | the plain-data rule, the cursor and the process snapshots |
| `LiveSinkTest` | `live_sink` for functions, bound methods and the `operator` forms |
| `RunValuedTest`, `PureInTheLoopTest`, `OpenedObjectTest` | the run-valued calls; `bytearray`; the tables for objects opened before the call |
