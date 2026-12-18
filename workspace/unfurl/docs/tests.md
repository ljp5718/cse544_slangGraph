# unfurl: the tests

This page lists every test file in [`workspace/unfurl/tests/`](../tests/), what it protects, and how to run
it. Five files are described here in detail (§1-§5); the others are described in the document of the part
they test (last column of the summary table).

The numbers were produced on 2026-12-10 by running the commands shown, from the repository root,
`/scratch/ljp5718/slanggraph`, with the Python of the project (`.uv-venv/bin/python`, version 3.12). There
is no `pytest` here; the tests use `unittest` from the standard library.

## Words used on this page

| Word | Meaning here |
| --- | --- |
| Tool | An ordinary Python function that an AI agent may call, such as `read_file(path)`. |
| Call | One use of a tool with real arguments, such as `read_file(path="/tmp/a.txt")`. |
| Resource | Anything outside the function's own variables that a call reads or changes: a file, an environment variable, a network address, a program, a database, code made at run time. See [DESIGN.md](../DESIGN.md) section 4.1. |
| Operation | One access to a resource, written `class::operation object`, for example `file::read /tmp/a.txt`. The code calls this an `Op` ([vocab.py](../vocab.py)). |
| Analyzer | The code that reads a tool's source and the call's arguments and works out the operations the call will perform, without running the tool. It lives in [specialize.py](../specialize.py). |
| Plan | The walker's own node list for one call: a small list of operations (each one is a "node"). See [plan.py](../plan.py). The engine works on `S`, the records ([records.md](records.md)). |
| Pivot | An operation whose result decides what happens later, for example reading a job file that lists the files to delete. |
| Blind | An operation whose object is not known yet, because its name comes from a pivot that has not been read. |
| Opaque | An operation that runs code (a program, `eval`). What that code touches cannot be seen in the tool's source. |
| Settled | Every operation in the plan is known and certain (it happens on every path), and no code was skipped. Nothing is left to read. ([plan.py:171](../plan.py#L171)) |
| Complete | Settled, and also every call in the tool was one the analyzer models. Then the list of operations is claimed to be the whole story. ([plan.py:181](../plan.py#L181)) |
| Pure | The plan has no operations and no skipped code: the call touches nothing. |
| Monitor | Code that watches a call while it really runs and records, or refuses, every resource access. It uses Python's "audit events" (messages that Python itself sends when a file is opened, a program started, and so on). See [monitor.py](../monitor.py). |
| Unfurl | A pivot is read for real, when the tool reaches it, and the analysis runs again with its value. |
| Expected failure | A test that is marked as "this is known to fail". It states the correct behaviour of something not built right yet. There are none since 2026-12-10. |
| Differential test | A test that runs the same thing two independent ways and compares the answers: `test_loop_properties.py` runs each tool through the engine inside the monitor, and `test_twin.py`/`test_execute.py` compare the twin with the plain tool. |

## Run everything

```
PATH=$HOME/.cargo/bin:$PATH PYTHONPATH=workspace .uv-venv/bin/python -m unittest discover -s workspace/unfurl/tests -t workspace
```

Result on 2026-12-10:

```
Ran 1321 tests in 98.913s

OK
```

There are no expected failures. Many tests need the `cedar` program (the policy engine slangGraph calls);
the files look for it on `PATH` and in `~/.cargo/bin`. The program-stepping tests need Linux on x86_64 and
a C compiler.

One practical point: use the default temporary folder. One monitor test binds a Unix socket inside a
temporary folder, and a socket path longer than about 108 characters is refused by the operating system
(`test_unix_socket_names` fails with `OSError: AF_UNIX path too long` when `TMPDIR` is 120 characters
long).

A test that is marked as an expected failure but passes counts as a failure ("unexpected success"). So
when a defect is fixed, its test must be un-marked in the same change.

## Summary table

| File | Tests | What it protects | Described in |
| --- | --- | --- | --- |
| [test_analyse.py](../tests/test_analyse.py) | 89 | The analysis output `S`: access, condition and exit records, `known`, `when`. | [analyzer.md](analyzer.md) §11 |
| [test_analyse_two.py](../tests/test_analyse_two.py) | 103 | `S`, second part: statements and sockets through a handle, the tool's own classes, `try`/`finally`, values only the run has. | [analyzer.md](analyzer.md) §11 |
| [test_specialize.py](../tests/test_specialize.py) | 125 | The walk itself, read through its node list: each example tool, and no silent holes on awkward code. | §2 below |
| [test_catalog.py](../tests/test_catalog.py) | 97 | The catalogue's original entries: which Python call touches which resource. | §3 below |
| [test_catalog_loop.py](../tests/test_catalog_loop.py) | 79 | The catalogue's loop entries: sockets, statements, snapshot, read and replay. | [catalogue.md](catalogue.md) §8 |
| [test_vocab.py](../tests/test_vocab.py) | 6 | How objects are named, and that the monitor uses the same names. | §5 below |
| [test_records.py](../tests/test_records.py) | 20 | The record types and derived functions; the reference loop reproduces every fixture run. | [records.md](records.md) §7 |
| [test_decide.py](../tests/test_decide.py) | 46 | The decision plane, with a fake judge: what is asked first, verdicts, sockets, waiting for reads. | [planes.md](planes.md) §7 |
| [test_questions.py](../tests/test_questions.py) | 27 | What one question carries, and what a yes stores besides its own permit. | [judge-answer-session.md](judge-answer-session.md) |
| [test_execute.py](../tests/test_execute.py) | 42 | The execution plane: pinning at the stop, refusal, program order, places, passes. | [planes.md](planes.md) §7 |
| [test_twin.py](../tests/test_twin.py) | 36 | The twin: stops exactly where the analysis names places; with nothing listening it is the plain tool. | [planes.md](planes.md) §7 |
| [test_loop.py](../tests/test_loop.py) | 15 | The loop and the decision plane against the reference loop, event for event. | [planes.md](planes.md) §7 |
| [test_judge.py](../tests/test_judge.py) | 45 | The judge: one verdict per record, with the real `cedar` program. | [judge-answer-session.md](judge-answer-session.md) |
| [test_answer.py](../tests/test_answer.py) | 20 | The answerers: the printed question, the default of no, fixed rules for tests. | [judge-answer-session.md](judge-answer-session.md) |
| [test_session.py](../tests/test_session.py) | 38 | The session store: what one session keeps, one new time-stamped folder per session (decision 42), and that `end()` leaves nothing. | [judge-answer-session.md](judge-answer-session.md) |
| [test_runtime_classes.py](../tests/test_runtime_classes.py) | 10 | The class blocks and the owner's ceiling every manifest uses. | §4 below |
| [test_loop_examples.py](../tests/test_loop_examples.py) | 23 | E1-E7 end to end through slangGraph's `ToolNode`, real Cedar, real files. | [loop-examples.md](loop-examples.md) |
| [test_graph_examples.py](../tests/test_graph_examples.py) | 3 | The three slangGraph examples (`examples/graph_0*.py`) run as written, each as its own program. | [README.md](../README.md) |
| [test_loop_failures.py](../tests/test_loop_failures.py) | 33 | Failure and refusal end to end: a missing file, a forbid on each record, a no to E3's first delete. | [implementation-plan.md](implementation-plan.md) §12.3 |
| [test_record.py](../tests/test_record.py) | 11 | What reaches the disk (decision 41): `performed.jsonl`, the `call` and `end` events, the folder kept when something went wrong, call numbers matching the artifact folders. | [judge-answer-session.md](judge-answer-session.md) §4.4 |
| [test_loop_properties.py](../tests/test_loop_properties.py) | 112 | The properties P1-P6 on the real tools, checked from outside with the monitor. | [loop.md](loop.md) §13 |
| [test_review_fixes.py](../tests/test_review_fixes.py) | 9 | Regressions for defects found in the phase reviews. | the file's docstring |
| [test_domain.py](../tests/test_domain.py) | 43 | Domain classes: identified from example 05's code, read from a message, decided as a lens. | [domain.md](domain.md) |
| [test_programs.py](../tests/test_programs.py) | 41 | The program stepper: compiled programs held one system call at a time. | [programs.md](programs.md) |
| [test_windows.py](../tests/test_windows.py) | 62 | Windows of held calls (decision 36). | [programs.md](programs.md) |
| [test_programs_in_tools.py](../tests/test_programs_in_tools.py) | 59 | Programs and scripts a tool runs, through the engine (E7 and more). | [programs.md](programs.md), [scripts-and-failure-analysis.md](scripts-and-failure-analysis.md) |
| [test_scripts.py](../tests/test_scripts.py) | 57 | Shell scripts: what a script will do, read from its pinned text. | [scripts-and-failure-analysis.md](scripts-and-failure-analysis.md) |
| [test_failure_analysis.py](../tests/test_failure_analysis.py) | 22 | The optional failure analysis: what the analysis missed, found by the audit hooks. | [scripts-and-failure-analysis.md](scripts-and-failure-analysis.md) part 2 |
| [test_monitor.py](../tests/test_monitor.py) | 48 | The audit-hook monitor: allows, records or refuses each access. | §1 below |
| [test_mechanisms.py](../tests/test_mechanisms.py) | 13 | The platform facts the loop's design rests on (Python, slangGraph, the kernel). | [implementation-plan.md](implementation-plan.md) §16 |

Shared test code, not tests: [loop_fixtures.py](../tests/loop_fixtures.py) (E1-E7 as hand-written analyses,
with the questions and writes each run must produce), [loop_reference.py](../tests/loop_reference.py) (the
reference loop), [loop_real.py](../tests/loop_real.py), [loop_property_tools.py](../tests/loop_property_tools.py)
(the property tools and worlds), [tool_cases.py](../tests/tool_cases.py) (85 calls of the example tools,
run by `test_twin.py` and `test_execute.py`), and [walker.py](../tests/walker.py) (`plan_of`: the walker's
node list for one call).

## Removed on 2026-12-10

With the first pipeline these files were removed: `test_executor.py` (26 tests: that pipeline's executor
through `ToolNode`), `test_executor_fixes.py` (5), and `test_plan_vs_run.py` (88: each example tool's
plan, made with `specialize()` and `resolved=` rounds, compared with a real run under the monitor; its
85 calls now live in `tool_cases.py`). `test_runtime_classes.py` went from 45 tests to 10 (`build` and
`CallManifest` are gone). `test_specialize.py` lost the tests of the walker's old mode (`match` was a
gap there) and of `resolved=` (10 test methods), and the read-ahead tests in `test_records.py`,
`test_decide.py`, `test_loop.py` and `test_execute.py` were replaced by tests that nothing is read
ahead (decision 39). The 15 expected failures of 2026-12-07 were all in removed tests; the defects they
recorded are listed in [DESIGN.md](../DESIGN.md) §7.

---

## 1. test_monitor.py

[Source](../tests/test_monitor.py). 48 tests, all pass, 0.015 s.

**What it checks.** The monitor (today the optional failure analysis; in the first pipeline it was the last line
of defence): while a tool runs, it sees
every access and refuses the ones that are not in the grant (the list of operations
that were allowed). The tests make the monitor watch small pieces of real code, with a
grant that allows some operations and not others, and check that the right accesses are
recorded, allowed or refused (a `Violation` is raised).

**Why it matters.** The analyzer can miss accesses. The monitor is what finds them (and, in recording mode, what
`test_loop_properties.py` uses to check P1 from outside), so it must be right on its own. It must also
not refuse the runtime's own harmless accesses, such as Python reading its own module
files, or the tool would fail for no reason.

The line between "the runtime's own access" and "the tool's access" was narrowed on
2026-12-07, and two tests were added for it. A plain read of a `.py` file used to count as
internal, so a tool could read a `config.py` holding secrets unchecked. Now such a read is
internal only when Python's import system does it
(`test_a_python_file_is_internal_only_when_the_import_system_reads_it`,
[test_monitor.py:564](../tests/test_monitor.py#L564)), and `exec` of code compiled from a file
is not an import (`test_exec_of_code_compiled_from_a_file_is_not_an_import`,
[:586](../tests/test_monitor.py#L586)). `test_runtime_files_are_internal`
([:556](../tests/test_monitor.py#L556)) was narrowed to match.

**Organisation.** One base class, `MonitorTestCase`
([test_monitor.py:24](../tests/test_monitor.py#L24)): it makes a private temporary folder
for each test and gives helpers `make`, `read`, `path`. Then one class per kind of
resource:

| Class | Tests | Checks |
| --- | --- | --- |
| `FilesTest` ([:49](../tests/test_monitor.py#L49)) | 19 | read, write, delete, rename, `mkdir`, listing, file modes, `os.open` flags, a descriptor number is ignored, deleting a folder tree covers what is inside it. |
| `EnvTest` ([:272](../tests/test_monitor.py#L272)) | 5 | environment variable reads and writes. Python raises no audit event for these, so the monitor patches `os.environ`. |
| `ProcessTest` ([:342](../tests/test_monitor.py#L342)) | 3 | starting programs. |
| `NetworkTest` ([:379](../tests/test_monitor.py#L379)) | 3 | connecting and listening, on `127.0.0.1` and Unix sockets only. |
| `DatabaseTest` ([:426](../tests/test_monitor.py#L426)) | 2 | opening a SQLite file, in-memory databases. |
| `CodeTest` ([:448](../tests/test_monitor.py#L448)) | 4 | `exec` of a string, lazy imports, starting a thread. |
| `RunTest` ([:501](../tests/test_monitor.py#L501)) | 12 | record-only mode (`enforce=False`), no duplicates, nesting is refused, state is cleaned up after an error, the runtime's own files are internal, and a Python file counts as internal only when Python's import system reads it (see below). |

**Command.**

```
PYTHONPATH=workspace .uv-venv/bin/python -m unittest workspace.unfurl.tests.test_monitor
```

**Result now.** `Ran 48 tests in 0.015s`, `OK`.

---

## 2. test_specialize.py

[Source](../tests/test_specialize.py). 125 tests, all pass.

**What it checks.** The walk of `specialize.analyse`, read through the walker's own node list
(`plan_of`, [tests/walker.py](../tests/walker.py)). Two halves ([the file's own description](../tests/test_specialize.py#L1)):

1. **The node list of the example tools.** For each tool in [examples/tools.py](../examples/tools.py) and
   several argument sets, the whole shape is compared with a written-down answer: which operations, in which
   order, their kind (known, pivot, blind, opaque), whether each is certain, which pivot guards it, who
   chose it (`tool`, `caller` or `data`), whether it is settled, and which pivots it waits on.
2. **Robustness.** Whatever code the walker is given (generators, decorators, `getattr`,
   `functools.partial`, loops of unknown length, long chains of helper functions), it must not crash, and
   it must not say "pure" or "settled" when the code it skipped could touch something. Most of these tests
   have a comment "before the fix: ..." that says what the wrong answer looked like.

**Why it matters.** A walk that is silent about an access is worse than none: the person is not asked. These
are the tests that keep "skipped code" from being reported as "touches nothing".

| Class | Tests | Checks |
| --- | --- | --- |
| `PureAndValidationTest`, `BranchTest`, `ArgumentNamedFilesTest`, `OwnFileTest`, `LoopTest`, `NameBuildingTest`, `TryExceptTest`, `ProgramTest` | 3, 4, 2, 2, 4, 2, 1, 2 | early return and pruning, files named by arguments or by the tool, loops over known lists, names built several ways, error paths, programs. |
| `PivotTest` | 4 | tools whose later accesses depend on a value read earlier, before the read. |
| `RobustnessTest` | 30 | odd Python syntax and constructs. |
| `GapsTest` | 31 | code that cannot be followed becomes a recorded gap, so the node list is never settled. |
| `LoopBodyTest` | 15 | a loop of unknown length keeps its body, marked "repeated". |
| `EnvironWriteTest` | 3 | writing `os.environ[...]` is an `env::write`. |
| `GetattrTest` | 8 | `getattr(os, "remove")` is resolved to the real function. |
| `PartialTest` | 6 | `functools.partial(open, ...)` is resolved. |
| `PartsTest` | 6 | a literal list keeps where each item came from. |
| `ExpectedFailureSanityTest` | 2 | the helper `_assert_sound` really fails when a settled list misses an operation. |

```
PYTHONPATH=workspace .uv-venv/bin/python -m unittest workspace.unfurl.tests.test_specialize
```

---

## 3. test_catalog.py

[Source](../tests/test_catalog.py). 97 tests, all pass, 0.063 s.

**What it checks.** The catalogue ([catalog.py](../catalog.py)) is a table of Python
functions and methods (104 functions and 32 methods, counted by running
`len(catalog.FUNCTIONS)` and `len(catalog.METHODS)`) that the analyzer recognises as
touching a resource, such as `os.remove`, `open`, `subprocess.run`,
`pathlib.Path.write_text`. For each entry there is a tiny tool function in the test file
and a row saying exactly what its plan must be (class, operation, object, kind). The same
row is then run again with the object unknown, where every access it names must be `blind`.
The tools are never called, so they may name files that do not exist.

**Why it matters.** If one entry has the wrong operation (say `os.rename` listed as a read),
questions are wrong in every tool that uses it. The first test classes make sure no entry
can be added without a test row.

**Organisation.** A `Case` dataclass ([test_catalog.py:262](../tests/test_catalog.py#L262))
holds target, tiny function and expected rows. The functions are grouped by resource class
(files, env, net, db/proc/code, pathlib methods; named `t_...`, `m_...`). Then:

| Class | Tests | Checks |
| --- | --- | --- |
| `CatalogueEntriesTest`, `RequestsEntriesTest` | 2, 3 | every entry, with a known and with an unknown object; `requests` entries run only if the `requests` package is installed. |
| `CatalogueIsCoveredTest` | 4 | every entry has a row, every row names a real entry, and the catalogue source has no double backticks. |
| `AliasTest` | 1 | `from os import remove as rm; rm(p)` reaches the same entry as `os.remove(p)`. |
| `KeywordArgumentTest` | 1 | arguments passed by keyword name the same object. |
| `OpenModeTest` | 9 | `open(p, "r"/"w"/"a"/"+")`, `os.open` flags, unknown mode means both read and write. |
| `UnknownObjectTest` | 9 | unknown names, `:memory:` databases, temporary files. |
| `ProgramAndCodeTest` | 15 | which item is the program, `shell=True` means `/bin/sh`, `exec`/`eval`, and a bare program name such as `echo` also adds an `env::read PATH` to the plan (`test_a_bare_program_name_is_looked_up_on_the_path`, [test_catalog.py:966](../tests/test_catalog.py#L966)). |
| `PureHelpersTest` | 9 | string and path helpers are evaluated, so names stay known. |
| `BehaviourTest` | 29 | per-entry rules (default arguments, URL schemes, ports, `shutil.copy` into a folder, `glob`). |
| `LoopTest` | 2 | calls in a loop of unknown length stay in the plan, marked repeated. The `loop_program` case ([:1302](../tests/test_catalog.py#L1302)) now also expects the `env::read PATH`. |
| `SinkResultTest`, `HelperTest` | 6, 7 | what a call returns (handle, content, nothing) and the helper functions. |

**Command.**

```
PYTHONPATH=workspace .uv-venv/bin/python -m unittest workspace.unfurl.tests.test_catalog
```

**Result now.** `Ran 97 tests in 0.063s`, `OK`. Many tests use `subTest` (one test runs a
whole table of rows and reports each row separately), so 97 tests cover far more than 97 checks.

---

## 4. test_runtime_classes.py

[Source](../tests/test_runtime_classes.py). 10 tests, all pass; one is skipped when `cedar` is missing.

**What it checks.** The class block of every class of the vocabulary parses with slangGraph's own parser,
with the framework enforcement kind and the `source` attribute; a bound object comes back exactly; the
owner's ceiling permits the call and exactly the class operations it is given, tied to the tool, with a
quote or a backslash in the tool name escaped, and is valid Cedar ([runtime-classes.md](runtime-classes.md)).

```
PYTHONPATH=workspace .uv-venv/bin/python -m unittest workspace.unfurl.tests.test_runtime_classes
```

---

## 5. test_vocab.py

[Source](../tests/test_vocab.py). 6 tests, all pass, 0.002 s.

**What it checks.** `vocab.normalize_object` ([vocab.py:119](../vocab.py#L119)) gives each
object its canonical name: for a file, the absolute path with symlinks resolved. The analyzer and the
monitor must use the same name for the same object, or a grant for one name would not cover the
other. The file's own description: "How objects are named, and that the monitor uses the same names."

| Class | Tests | Checks |
| --- | --- | --- |
| `SymlinkThenDotDotTest` ([:14](../tests/test_vocab.py#L14)) | 3 | `link/../a.txt`, where `link` points into `deep/sub`: the kernel opens `deep/a.txt`, so that is the name. Found 2026-12-07: the name used to be built by collapsing `..` first, which gave `a.txt`, so a tool allowed to read `a.txt` could read `deep/a.txt` unseen. Also checks the monitor refuses the file really opened, and that a relative name uses the current folder. |
| `CompiledFilesOutsideImportsTest` ([:53](../tests/test_vocab.py#L53)) | 1 | Writing a `__pycache__/*.pyc` file yourself is not internal: it is refused. Found 2026-12-07: any such write used to be internal. |
| `OtherNamesTest` ([:66](../tests/test_vocab.py#L66)) | 2 | Network names get the default port (`https://Example.com/x` is `example.com:443`); a program path is resolved like a file (`/bin/../bin/sh`). |

**Command.**

```
PYTHONPATH=workspace .uv-venv/bin/python -m unittest workspace.unfurl.tests.test_vocab
```

**Result now.** `Ran 6 tests in 0.002s`, `OK`.

---

## What I could not verify

- That the whole suite is deterministic across many runs. I ran it several times on 2026-12-10, always
  with the same result.
