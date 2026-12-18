# The audit-hook monitor

File: [monitor.py](../monitor.py). Tests: [tests/test_monitor.py](../tests/test_monitor.py).

The monitor watches a tool function while it runs. It compares each thing the
function touches with a list of what is allowed, and stops the function when it
tries something that is not on the list.

**Status (2026-12-10).** The monitor enforced the answer in the first pipeline
(`executor.py`), which was removed on 2026-12-10. In the loop it is optional
failure analysis (DESIGN.md decision 16): [failure_analysis.py](../failure_analysis.py)
and the property tests ([tests/test_loop_properties.py](../tests/test_loop_properties.py))
run it in recording mode (`enforce=False`) around a call, to find accesses the
analysis missed. Sections 3.7 and 6 still describe its use by the removed executor.
It is not a security boundary: code that goes around Python's own checkpoints is
not seen (section 5).
[DESIGN.md](../DESIGN.md) section 9 (phase 2A) plans a kernel-level boundary
(seccomp) to replace it for enforcement. See [kernel-boundary.md](kernel-boundary.md).
The monitor would then stay as a second, cheaper check inside the tool's process.
That last point is my reading, not something DESIGN.md says.

## 1. What it is for, and where it sits

In the first pipeline (removed on 2026-12-10) one tool call went through five steps,
and the monitor was step 5:

```
1. plan      the analyzer predicts which resources the call will touch
2. stop?     refuse the call if the prediction is not settled
3. declare   write the prediction down as a per-call manifest
4. decide    Cedar (slangGraph's policy engine) says yes or no per operation
5. run       the tool function runs INSIDE THE MONITOR   <- this page
```

In the loop it sits beside the call, not in it: switched on for failure analysis,
in recording mode, it reports what really happened, and the analysis is fixed
where the two differ.

The analysis is a prediction made by reading source code. It can be wrong. The tool
may call a library the analyzer does not know, or build a file name in a way the
analyzer could not follow. The monitor does not predict. It looks at what really
happens, and it compares that with the operations Cedar allowed.

The monitor does not use the analyzer's catalogue ([DESIGN.md](../DESIGN.md)
section 4.3). It has its own table, which maps Python's own events to the same
six resource classes ([vocab-and-values.md](vocab-and-values.md)). So it can
find things the analyzer missed.

## 2. Words used on this page

| Term | Meaning |
| --- | --- |
| Resource, `Op` | A thing outside the tool's own Python values, and one operation on it, written `file::read /data/a.txt`. See [vocab-and-values.md](vocab-and-values.md). |
| Allowed list | The set of `Op` values the monitor lets through for one run. The first pipeline's executor built it from the lines Cedar granted; in recording mode it is empty and nothing is refused. |
| Audit hook, audit event | Python (PEP 578, Python 3.8 and later) announces many sensitive actions as named "audit events": `open` before a file opens, `socket.connect` before a connection, `subprocess.Popen` before a program starts. A program can register an "audit hook", a function the interpreter calls with the event name and its arguments just before the action. If the hook raises an exception, the action does not happen. A hook cannot be removed once registered. |
| Context variable | A `contextvars.ContextVar` is a variable whose value belongs to the current "context" (roughly: the current thread or asyncio task). Setting it in one context does not change it in another. The monitor uses one to remember "a monitored run is active here". |
| Canonical name | One agreed spelling of an object. `/data/../data/a.txt` and `/data/a.txt` are the same file; the canonical name is the single form used for comparison (`normalize_object`). |
| Symlink | A file that is a pointer to another path. Resolving it means replacing it with its target. |
| File descriptor (fd) | A small integer that stands for an already-open file. Once you hold one, using it does not name a path again. |
| Native code | Code that is not Python: C libraries, compiled extension modules, anything called through `ctypes`. It can make system calls without Python announcing them. |
| Internal access | A read or write that Python's own machinery makes (importing a module, writing a bytecode cache). The monitor records it and never refuses it (section 3.5). |
| Enforce | If true (the default), a not-allowed operation raises `Violation` inside the tool. If false, the operation is only recorded. |

## 3. How it works, step by step

### 3.1 Setting up

`Monitor()` ([monitor.py:510](../monitor.py#L510)) does two things.

1. It works out which directories belong to the Python runtime (the standard
   library, `site-packages`, the virtual environment, the user's
   site-packages) and stores them as "roots" ([monitor.py:511-527](../monitor.py#L511)).
   For this project they are (`<repository>` is the repository root):
   ```
   ~/.local/lib/python3.12/site-packages/
   <repository>/.uv-venv/
   <repository>/.uv-venv/lib/python3.12/ ... (site-packages, dist-packages)
   /usr/lib/python3.12/
   ```
   The base prefix is left out on purpose, because it is often `/usr`.
   A virtual environment's own prefix is included.
2. It calls `_install()` ([monitor.py:470](../monitor.py#L470)), which runs
   once per process. `_install` patches the environment (section 3.4) and calls
   `sys.addaudithook(_audit_hook)`. Every later `Monitor` shares that one hook.

### 3.2 Turning it on for one call

```python
with monitor.activate(allowed_ops) as run:
    tool_function(**args)
```

`activate` ([monitor.py:536](../monitor.py#L536)) returns a context manager.
On entry it creates a `MonitorRun` ([monitor.py:80](../monitor.py#L80)) and stores
it in the context variable `_CURRENT` ([monitor.py:123](../monitor.py#L123)). On
exit it puts the old value back. Entering while a run is already active raises
`RuntimeError("monitor is already active")` ([monitor.py:489-490](../monitor.py#L489)).
Runs do not nest.

`MonitorRun` holds:

| Field | Meaning |
| --- | --- |
| `allowed` | the `Op` values that may happen |
| `enforce` | raise or only record |
| `observed` | a list of `Observed(op, event, allowed, internal)`, in order ([monitor.py:66](../monitor.py#L66)) |
| `violations` | the not-allowed operations seen, in order, without duplicates ([monitor.py:96](../monitor.py#L96)) |

### 3.3 What happens at each audit event

The hook is `_audit_hook` ([monitor.py:408](../monitor.py#L408)). For every
audit event in the whole process it does this:

1. Read `_CURRENT`. If no run is active, if the event is not one the monitor
   knows, or if the hook is already busy on this thread, return at once
   ([monitor.py:410-411](../monitor.py#L410)). The "busy" flag stops the hook's
   own work (for example asking the file system about a path) from being
   counted as the tool's work.
2. If the event is in `_RECORD_ONLY` ([monitor.py:331](../monitor.py#L331)),
   append an `Observed` with no operation and return. These events are only
   logged, because something else already checks them. Example: `shutil.rmtree`
   is recorded, and the `os.remove` calls inside it are checked.
3. Otherwise call the handler for the event ([monitor.py:354](../monitor.py#L354)).
   It returns the `Op` values the event stands for, each flagged internal or not.
   If the handler cannot name the object (`ValueError`, `TypeError` or
   `OSError`), the event is recorded with no operation and is never refused
   ([monitor.py:419-422](../monitor.py#L419)).
4. `_apply` ([monitor.py:391](../monitor.py#L391)) checks each operation.
   Internal ones are recorded as allowed. For the others it asks
   `run.permits(op)`. A not-allowed one is recorded. If `enforce` is true and
   at least one was refused, it raises `Violation` for the first of them.

`Violation` ([monitor.py:56](../monitor.py#L56)) is a subclass of
`PermissionError`. It has the attribute `op`, the refused operation.

The events and what they mean:

| Audit event | Operation produced | Handler |
| --- | --- | --- |
| `open` | `file::read`, `file::write` (both for modes with `+`), or `file::list` when the path is a directory | [monitor.py:202](../monitor.py#L202) |
| `os.remove`, `os.rmdir` | `file::delete` | [monitor.py:226](../monitor.py#L226) |
| `os.rename` | `file::delete` of the source and `file::write` of the target | [monitor.py:233](../monitor.py#L233) |
| `os.mkdir` | `file::write` | [monitor.py:240](../monitor.py#L240) |
| `os.truncate`, `os.chmod`, `os.chown`, `os.utime` | `file::write` | [monitor.py:245](../monitor.py#L245) |
| `os.link`, `os.symlink` | `file::write` of the new name only | [monitor.py:253](../monitor.py#L253), [:257](../monitor.py#L257) |
| `os.listdir`, `os.scandir` | `file::list` | [monitor.py:261](../monitor.py#L261) |
| `os.putenv`, `os.unsetenv` | `env::write` | [monitor.py:269](../monitor.py#L269) |
| `socket.connect`, `socket.bind` | `net::connect`, `net::listen` (a Unix socket is `unix:/path`) | [monitor.py:287](../monitor.py#L287), [:291](../monitor.py#L291) |
| `subprocess.Popen`, `os.exec`, `os.posix_spawn` | `proc::exec` of the program | [monitor.py:295](../monitor.py#L295), [:306](../monitor.py#L306) |
| `os.system` | `proc::exec /bin/sh` | [monitor.py:302](../monitor.py#L302) |
| `os.fork`, `os.forkpty` | `proc::exec <fork>` | [monitor.py:376](../monitor.py#L376) |
| `os.kill`, `os.killpg` | `proc::exec <signal>` | [monitor.py:378](../monitor.py#L378) |
| `sqlite3.connect` | `db::open` (the file, or `:memory:`) | [monitor.py:317](../monitor.py#L317) |
| `exec` (also raised by `eval`) | `code::exec <dynamic>`, unless the import system or an import in progress runs it (section 3.5) | [monitor.py:321](../monitor.py#L321) |
| `_thread.start_new_thread` | `code::exec <thread>` | [monitor.py:382](../monitor.py#L382) |
| `ctypes.dlopen`, `ctypes.dlsym`, `ctypes.call_function` | `code::exec <native>` | [monitor.py:383](../monitor.py#L383) |
| environment read (patched, section 3.4) | `env::read name`, or `env::read *` for the whole environment | [monitor.py:429](../monitor.py#L429) |

`<fork>`, `<signal>`, `<dynamic>`, `<thread>` and `<native>` are fixed
pseudo-names, not canonical names of real objects. The `Op` class accepts them
because it checks only the class and the operation.

The recorded-only events are `import`, `compile`, `socket.getaddrinfo`,
`socket.gethostbyname`, `urllib.Request`, `http.client.connect`,
`http.client.send`, `glob.glob`, `os.walk`, `os.chdir`, `shutil.copyfile`,
`shutil.copytree`, `shutil.move`, `shutil.rmtree`, `tempfile.mkstemp`,
`tempfile.mkdtemp` and `sqlite3.connect/handle`.

How `open` decides read or write ([monitor.py:183](../monitor.py#L183)): it
uses both the mode letters and the numeric flags. `w`, `a`, `x` mean write;
`+` means read and write; flags `O_APPEND`, `O_CREAT`, `O_TRUNC` mean write.
A read-write open needs both operations on the list (test
`test_read_write_mode_needs_both`).

### 3.4 Environment variables

Reading `os.environ["HOME"]` raises no audit event. So the monitor patches
two methods of the class `os._Environ` once ([monitor.py:441](../monitor.py#L441)):

- `__getitem__` records `env::read key`. `os.environ.get`, `os.getenv`, `in`
  and `pop` all go through it.
- `__iter__` records `env::read *`. So `dict(os.environ)` and `.copy()` need
  `env::read *`.

Writing or deleting a variable is different: it raises the real events
`os.putenv` and `os.unsetenv`, handled by `_h_env_write`.

Two consequences, both checked by running the code (section 4 and probes in
section 5):

- The patch sees a read only if it goes through those two methods.
- Library code that reads the environment is checked like the tool. Running
  `subprocess.run(["true"])` with a bare program name reads `PATH` and was
  refused with `env::read PATH is not allowed`, although the program itself was
  allowed. The analyzer now lists that read in the plan (defect D3, fixed).

### 3.5 Internal accesses

While a tool runs, Python itself reads files. A first `import json` opens
`json/__init__.py` and a cache file under `__pycache__`. If the monitor
refused those, every tool would need the whole standard library on its list.
So these accesses are "internal": recorded with `internal=True`, always
allowed. Their users leave them out (the first pipeline's executor did, and
`failure_analysis.py` does).

**Who asked.** Since 2026-12-07 the monitor does not decide by the file name
alone. `_by_import_system` ([monitor.py:149](../monitor.py#L149)) looks at the
call stack. It skips the frames in `monitor.py` and looks at the first frame
outside it. If that frame belongs to Python's import machinery
(`<frozen importlib...>` or `<frozen zipimport>`), the import system is
asking. If it is the tool's own code, it is the tool asking, and the file name
no longer makes the access internal.

What counts as internal:

| Rule | Where |
| --- | --- |
| A read of `/dev/null`, `/dev/urandom`, `/dev/random`. The list is built from `vocab.INTERNAL_DEVICES`. | [monitor.py:144](../monitor.py#L144) |
| A read of a path ending in `.py`, `.pyc`, `.pyo`, `.so`, `.pth`, only when the import system is the caller | [monitor.py:142](../monitor.py#L142), [:557](../monitor.py#L557) |
| A read of anything under a runtime root (section 3.1), whoever asks | [monitor.py:548](../monitor.py#L548), [:556](../monitor.py#L556) |
| A write to `/dev/null` (device list from `vocab.INTERNAL_DEVICES`) | [monitor.py:145](../monitor.py#L145), [:222](../monitor.py#L222) |
| A write, delete or rename of a `.pyc` file inside a folder named `__pycache__`, or creating a folder named `__pycache__`, only when the import system is the caller | [monitor.py:222](../monitor.py#L222), [:230](../monitor.py#L230), [:236](../monitor.py#L236), [:242](../monitor.py#L242) |
| Listing a directory under a runtime root, or a directory on `sys.path` | [monitor.py:560](../monitor.py#L560) |
| `exec` when the import system is the caller, or while a module is being imported | [monitor.py:324](../monitor.py#L324), [:326](../monitor.py#L326), [:569](../monitor.py#L569) |

The last row needs a word. Some standard library modules run `exec` on a string
when they are imported (`collections.namedtuple`, `dataclasses`).
`exec_during_import` walks up the call stack: if only runtime-library frames
lie between the `exec` and the import system, it is part of the import. If the
tool's own function is found first, it is not. Before 2026-12-07 an `exec` of
a code object whose file name existed on disk also counted as an import. It
no longer does: the file name is not looked at.

`Monitor(extra_runtime_roots=[...])` adds more directories to the roots.

The third row is still broad: the roots include the whole virtual environment
and the standard library, and any caller may read them (section 5.2).

### 3.6 One extension: deleting a tree

Deleting a directory with `shutil.rmtree` lists it, deletes every file and
sub-directory inside, then deletes the directory. The plan holds one line,
`file::delete /tree`. So `MonitorRun.permits` ([monitor.py:104](../monitor.py#L104))
treats `file::delete D` as also allowing `file::delete` and `file::list` of
anything under `D`. It compares whole directory names, so `/tree2` is not under
`/tree`. Reads under `D` are not allowed by this rule (tests
`test_rmtree_delete_extension` and `test_delete_extension_does_not_reach_siblings_or_reads`).

### 3.7 How the first pipeline's executor used it (removed on 2026-12-10)

This section describes `executor.py`, which was removed with the first pipeline;
the line references point at code that no longer exists. Today the monitor runs
only in recording mode, in `failure_analysis.py` and the property tests.

`_MonitorDispatcher.invoke` ([executor.py:115](../executor.py#L115)) builds the
allowed list from Cedar's grant, calls the tool inside `activate`
([executor.py:119](../executor.py#L119)), and turns a `Violation` into a failed
call with the evidence ([executor.py:174](../executor.py#L174)).

Before it activates, the executor calls `Monitor.busy()`
([monitor.py:532](../monitor.py#L532)). If a run is already active in this
context (a tool that calls another secured tool), it refuses the call with
`unfurl:monitor_busy` instead of raising `RuntimeError`
([executor.py:161](../executor.py#L161); test `test_a_call_made_while_the_monitor_is_active_is_refused_cleanly`
in [test_executor_fixes.py:94](../tests/test_executor_fixes.py#L94)).

Because `Violation` is a `PermissionError`, a tool can catch it with
`except PermissionError` or `except OSError` and carry on. The run still
records it. So after the function returns, the executor checks
`run.violations` and fails the call anyway ([executor.py:131](../executor.py#L131)).
Without that check, a swallowed violation would look like a clean run.

## 4. Worked example

The script (`demo_monitor.py`) has a tool that reads one file, reads an
environment variable the plan did not mention, and writes another file.

```python
import os, tempfile
from unfurl.monitor import Monitor, Violation
from unfurl.vocab import Op, normalize_object

def make_report(src, out):
    text = open(src).read()
    token = os.environ.get("API_TOKEN")      # the plan did not mention this
    open(out, "w").write(text.upper())
    return "done"

folder = tempfile.mkdtemp()
src = os.path.join(folder, "notes.txt")
out = os.path.join(folder, "report.txt")
open(src, "w").write("hello")

allowed = [Op("file", "read", normalize_object("file", src)),
           Op("file", "write", normalize_object("file", out))]
monitor = Monitor()

print("1. enforce (the default)")
try:
    with monitor.activate(allowed) as run:
        make_report(src, out)
except Violation as exc:
    print("   stopped:", exc, "| exc.op =", repr(exc.op))
print("   report written?", os.path.exists(out))
for o in run.observed:
    print("   seen:", o.op, "| event:", o.event, "| allowed:", o.allowed)

print("2. enforce=False (dry run)")
with monitor.activate(allowed, enforce=False) as run:
    print("   result:", make_report(src, out))
print("   violations:", [str(v) for v in run.violations])

print("3. the same call with env::read API_TOKEN on the list")
with monitor.activate(allowed + [Op("env", "read", "API_TOKEN")]) as run:
    print("   result:", make_report(src, out), "| violations:", run.violations)
```

Command and output:

```
$ cd cse544_slangGraph   # the repository root
$ PYTHONPATH=workspace .uv-venv/bin/python demo_monitor.py
1. enforce (the default)
   stopped: env::read API_TOKEN is not allowed | exc.op = Op(cls='env', op='read', obj='API_TOKEN')
   report written? False
   seen: file::read /tmp/tmp70er7llm/notes.txt | event: open | allowed: True
   seen: env::read API_TOKEN | event: env | allowed: False
2. enforce=False (dry run)
   result: done
   violations: ['env::read API_TOKEN']
3. the same call with env::read API_TOKEN on the list
   result: done | violations: []
```

Read it like this. In run 1 the file read was allowed. The environment read
was not, so `Violation` was raised inside the tool before the third line. The
report file was never written. In run 2 nothing is raised and the violation is
listed afterwards. That is how to dry-run a tool and learn what its grant
should contain.

A second example shows the swallowed violation. A tool wraps its read in
`except PermissionError`:

```
tool swallowed: file::read /tmp/tmpzekcquk_/other.db is not allowed
violations recorded: ['file::read /tmp/tmpzekcquk_/other.db']
```

The tool carried on, and the run still lists the violation. `os.walk` does the
same inside the standard library: it swallows `OSError` from `scandir`, so a
refused listing came back as an empty list (`list(os.walk(d))` returned `[]`
with `file::list` recorded as not allowed).

## 5. Limits

### 5.1 Not a security boundary

PEP 578 audit hooks are for auditing. They run inside the process that is being
watched, and they see only what Python announces. This is what I confirmed by
running probes (scripts kept in the scratchpad, not in the repository):

| Escape | What I ran | Result |
| --- | --- | --- |
| Native code through `ctypes` | allow only `code::exec <native>`, then call `open`, `read` from libc on an unlisted file | the file's text came back, no file event ([monitor.py:383](../monitor.py#L383) refuses `ctypes` only if it is not allowed) |
| A compiled extension doing its own file work | `sqlite3.connect(":memory:")` then `ATTACH DATABASE '/tmp/.../other.db'` and `CREATE TABLE` | `other.db` was created; the only event seen was `db::open :memory:` |
| OpenSSL, other C libraries | not re-run | [DESIGN.md](../DESIGN.md) section 4.0 reports a seccomp probe that saw file reads made through `ctypes`, a compiled extension and OpenSSL, two of which the audit hooks did not see. I did not repeat it. |
| A thread | allow `code::exec <thread>`, start a thread that reads an unlisted file | the thread read it; nothing recorded. A new thread has its own empty context, so `_CURRENT` is `None` there. |
| Any event the monitor does not list | `socket.sendto` over UDP, `os.mkfifo` | no event seen, nothing refused |
| Anything that only asks about a file | `os.path.exists`, `os.stat`, `os.access` on an unlisted file | answered, nothing seen. The vocabulary has `file::stat`, but the monitor never produces it. |
| DNS | `socket.getaddrinfo` | recorded only ([monitor.py:335](../monitor.py#L335)), never refused |
| An already-open descriptor | not run; read from the code and the test `test_file_descriptor_is_ignored` | events whose first argument is an integer are skipped ([monitor.py:204](../monitor.py#L204), [:247](../monitor.py#L247)); the descriptor was checked when it was obtained, which may have been before the run |
| Environment read around the patch | `os.environ._data` | returned the whole environment, nothing seen |

Reading the environment before the run and keeping the value, or reading it in
another thread, is also unseen. That follows from the code (the patch looks at
`_CURRENT`), and I did not run it.

The code's own docstring says the same ([monitor.py:29-34](../monitor.py#L29)):
this is a check on honest tools that make mistakes, and a kernel boundary is
what stops a hostile or buggy native library. [DESIGN.md](../DESIGN.md) section
10 says tools are trusted for now. The kernel boundary is still wanted with
honest tools, because it covers the analyzer's blind spots.

### 5.2 What "internal" still gives away

Internal accesses are not checked because Python needs them to run at all.
Before 2026-12-07 the rules were broad: any `.py` file anywhere could be read
(defect D1, now fixed). What is left:

- Any read of a file under a runtime root is internal, whoever asks. The roots
  include the whole virtual environment (`sys.prefix`) and the standard
  library (section 3.1). Probe: with an empty list, a tool read
  `pyvenv.cfg` in the virtual environment and `os.__file__` without a violation.
  The test `test_runtime_files_are_internal`
  ([test_monitor.py:556](../tests/test_monitor.py#L556)) asserts the second on purpose.
- A directory on `sys.path` can be listed. With `PYTHONPATH=workspace` that
  includes the `workspace` folder (probe not run; read from
  [monitor.py:560](../monitor.py#L560) and the test
  `test_list_of_a_sys_path_directory_is_internal`).

### 5.3 Other limits of the design

- It watches the current context. A function run with `asyncio.to_thread` is
  watched (the context is copied), but starting the thread needs
  `code::exec <thread>` first. Probe: `to_thread` raised `Violation code::exec <thread>`.
- Child processes are not watched. `proc::exec` is the gate; what the program
  then does is invisible to the monitor.
- Only Linux is supported for relative names with a `dir_fd`: the monitor reads
  `/proc/self/fd/N` ([monitor.py:173](../monitor.py#L173)).
- Names are as given. A connection to `localhost` is named `localhost:PORT`, not
  `127.0.0.1:PORT`. Probe: with only `net::connect 127.0.0.1:PORT` allowed, a
  connect to `("localhost", PORT)` was refused. This is safe but may surprise.

## 6. Known defects and surprises

Found while writing this page. On 2026-12-07 the lead fixed D1 to D4, D6 and
D8; those rows stay, marked fixed. D5 and D7 are open.

| Id | What | Status | Where now | Evidence |
| --- | --- | --- | --- | --- |
| D1 | Any file ending in `.py`, `.pyc`, `.pyo`, `.so`, `.pth` could be read from anywhere without being on the list, for example `config.py` with credentials. | **Fixed.** Such a read is internal only when the first frame outside `monitor.py` is the import system (`_by_import_system`). | [monitor.py:149](../monitor.py#L149), [:557](../monitor.py#L557) | test `test_a_python_file_is_internal_only_when_the_import_system_reads_it` ([test_monitor.py:564](../tests/test_monitor.py#L564)). I re-ran my probe: `secret.py` with an empty list is now refused, `allowed False, internal False`. Reads under the runtime roots are still internal (section 5.2). |
| D2 | `exec` of a code object whose `co_filename` was an existing file was treated as an import. | **Fixed.** `_h_exec` no longer looks at the file name; it asks `_by_import_system` and `exec_during_import`. (The variable `filename` at [monitor.py:323](../monitor.py#L323) is now unused.) | [monitor.py:321-328](../monitor.py#L321) | test `test_exec_of_code_compiled_from_a_file_is_not_an_import` ([test_monitor.py:586](../tests/test_monitor.py#L586)). Re-ran `exec(compile("x = 1", __file__, "exec"))`: now `Violation code::exec <dynamic>`. |
| D3 | A subprocess started by bare name reads `PATH`, which the plan did not list, so the real call would be stopped. | **Fixed in the analyzer** ([catalog.py:232-233](../catalog.py#L232)): a bare program name adds `env::read PATH` to the plan. The monitor is unchanged. | [catalog.py:232](../catalog.py#L232) | test `test_a_bare_program_name_is_looked_up_on_the_path` ([test_catalog.py:966](../tests/test_catalog.py#L966)). Re-ran `specialize`: `bare` gives `['proc::exec /usr/bin/true', 'env::read PATH']`; with both on the list the monitored run gives no violation. Not run through the executor. |
| D4 | A write, delete or rename of `anything/__pycache__/x.pyc` was internal for any caller. | **Fixed.** Internal only when the import system is the caller. | [monitor.py:177](../monitor.py#L177), [:222](../monitor.py#L222), [:230](../monitor.py#L230), [:236](../monitor.py#L236), [:242](../monitor.py#L242) | test `test_writing_a_pyc_file_yourself_is_not_internal` ([test_vocab.py:54](../tests/test_vocab.py#L54)). Re-ran: the write is refused. I did not re-run the delete, rename and `mkdir` forms. |
| D5 | If the handler cannot name an object (`ValueError`, `TypeError`, `OSError`) the event is recorded and not refused. By design for an empty SQLite name and for `dir_fd` names, but it also means an address the code cannot parse is not enforced. | **Open.** | [monitor.py:419-422](../monitor.py#L419), [:280](../monitor.py#L280) | test `test_events_that_cannot_be_named_are_recorded_not_enforced` ([test_monitor.py:619](../tests/test_monitor.py#L619)); I did not look for other triggers |
| D6 | `INTERNAL_DEVICES` was documented as shared with the monitor, but the monitor kept its own list and a hard-coded `/dev/null`. | **Fixed.** `_DEV_READ` and `_DEV_WRITE` are built from `vocab.INTERNAL_DEVICES`. | [monitor.py:144-145](../monitor.py#L144), [:222](../monitor.py#L222) | `grep INTERNAL_DEVICES` now finds `monitor.py` as well. Test `test_dev_null_write_is_internal` ([test_monitor.py:603](../tests/test_monitor.py#L603)). |
| D7 | A violation can be swallowed by the tool. It is caught afterwards by the executor, but the operations before it already happened, and the tool may have acted on a wrong result. | **Moot since 2026-12-10**: nothing enforces with the monitor any more (recording mode only). | the removed `executor.py` | section 4 |
| D8 | `normalize_object` collapsed `..` before resolving symlinks, so the monitor named the wrong file for `link/../a.txt`. | **Fixed.** `normalize_object` now uses `os.path.realpath(text)` alone. See [vocab-and-values.md](vocab-and-values.md), V1. | [vocab.py:139](../vocab.py#L139) | tests in [test_vocab.py:14-50](../tests/test_vocab.py#L14). Re-ran my probe: the monitor now refuses `deep/a.txt` with only `a.txt` allowed. |

## 7. Running the tests

```
cd cse544_slangGraph   # the repository root
PYTHONPATH=workspace .uv-venv/bin/python -m unittest discover -s workspace/unfurl/tests -t workspace -p 'test_monitor.py'
```

On 2026-12-07, after the fixes, this ran 48 tests, all passing, in 0.016 s. There is no pytest in
this environment; the tests use `unittest`. They use temporary folders and
`127.0.0.1` only.

| Test class | Tests | Covers |
| --- | --- | --- |
| `FilesTest` | 19 | read, write, `+` modes, `os.open` flags, descriptors, delete, rename, mkdir, listing, `dir_fd`, directory open, the delete-tree extension |
| `EnvTest` | 5 | `getenv`, `[]`, `in`, `get`, missing variable, iteration and copy, writes |
| `ProcessTest` | 3 | `subprocess`, `os.system`, fork and kill |
| `NetworkTest` | 3 | connect, bind, Unix socket names |
| `DatabaseTest` | 2 | SQLite file and `:memory:` |
| `CodeTest` | 4 | `exec` and `eval` of strings, lazy imports, two fresh imports, threads |
| `RunTest` | 12 | `enforce=False`, no duplicates, nesting, state cleared after an error, internal accesses, extra roots |

`test_vocab.py` (6 tests, passing) covers the naming fix and the `.pyc` write:
`SymlinkThenDotDotTest`, `CompiledFilesOutsideImportsTest`, `OtherNamesTest`.

Not covered by any test I found: native code, `socket.sendto`, `os.mkfifo`,
threads reading files, the swallowed `os.walk`, and the delete, rename and
`mkdir` forms of the `__pycache__` rule.

## 8. File map

| File | Role |
| --- | --- |
| [monitor.py](../monitor.py) | the whole monitor: `Violation`, `Observed`, `MonitorRun`, `Monitor`, handlers, the hook and the environment patch |
| [vocab.py](../vocab.py) | `Op` and `normalize_object`, used to name every object ([vocab-and-values.md](vocab-and-values.md)) |
| [failure_analysis.py](../failure_analysis.py) | runs it in recording mode around a call and compares what it saw with what the call performed |
| [tests/loop_property_tools.py](../tests/loop_property_tools.py) | runs it in recording mode around each property case (P1) |
| [tests/test_monitor.py](../tests/test_monitor.py) | the 48 tests |
| [tests/test_vocab.py](../tests/test_vocab.py) | naming tests that also run the monitor |
| [kernel-boundary.md](kernel-boundary.md) | the planned replacement for enforcement |
| [../DESIGN.md](../DESIGN.md) | sections 3, 4.3, 7 and 10 describe the monitor's place and limits |

DESIGN.md section 2.1 proposes new terms (principal, action, resource,
context). They do not change the monitor; its `Op` is the (action, resource)
pair.
