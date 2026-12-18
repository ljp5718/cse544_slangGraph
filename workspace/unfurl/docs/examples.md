# unfurl: the examples

This page explains the files in [`workspace/unfurl/examples/`](../examples/):

- [tools.py](../examples/tools.py): 36 small tool functions used to exercise the analyzer (§1);
- [loop_tools.py](../examples/loop_tools.py) and [loop_tools_live.py](../examples/loop_tools_live.py): the
  user's examples E1-E7 ([loop-examples.md](loop-examples.md)), the second with every path under `ROOT`
  so that tests and the demo can run them for real;
- [loop_demo.py](../examples/loop_demo.py): E1-E7 through a real slangGraph `ToolNode` at a terminal (§2);
- [motivation.py](../examples/motivation.py): the help-desk tool `close_ticket` of [motivation.md](motivation.md).

The first pipeline's demo, `demo.py` (nine calls through `UnfurlHostExecutor`), was removed on 2026-12-10
with that pipeline.

The table of §1 was produced on 2026-12-07 and re-checked against the walker on 2026-12-10. Commands are run from
the repository root, `/scratch/ljp5718/slanggraph`, with `.uv-venv/bin/python` (Python 3.12).

## Words used on this page

| Word | Meaning here |
| --- | --- |
| Tool | An ordinary Python function that an AI agent may call. |
| Call | One use of a tool with real arguments. |
| Resource | Something outside the function's own variables that a call reads or changes: a file, an environment variable, a network address, a program, a database, code made at run time. |
| Operation | One access to a resource, written `class::operation object`, for example `file::read /tmp/a.txt`. |
| Analyzer | the walker of `unfurl.specialize.analyse`. It reads a tool's source code and the arguments of one call, and works out which operations the call will perform, without running the tool. The plans below are its own node list, which `plan_of` in [tests/walker.py](../tests/walker.py) returns. |
| Plan | The walker's node list: a list of operations (nodes), each numbered `#1`, `#2`, .... Defined in [plan.py](../plan.py). The engine itself works on `S`, the records ([records.md](records.md)). |
| Hop | How many operations come before this one, counting from the start of the call. `hop 2` is the second access. |
| Kind | `known`: class, operation and object are all determined. `pivot`: determined, but what it returns decides a later name or branch (for example, a file whose content lists other files). `blind`: the object is not known yet because its name comes from a pivot. `opaque`: the operation runs code (a program, `eval`), and what that code touches cannot be seen in the tool's source. (the `kind` property, [plan.py:75](../plan.py#L75)). |
| Chosen by | Who decided this operation. `tool`: the tool's own code alone. `caller`: an argument of the call names the object or picks the branch. `data`: the content of some resource does. ([plan.py:85](../plan.py#L85)) |
| `only if #1` | A guard: the operation happens only on a path that depends on the result of operation #1. |
| `repeated` | The operation is inside a loop whose length is not known. |
| Pure | The plan has no operations: the call touches nothing. |
| Settled | Every operation is known and happens on every path, and no code was skipped. Nothing is left to read. |
| Complete | Settled, and every call in the tool was one the analyzer models. The operation list is claimed to be the whole story. |
| Not settled | At least one operation is a pivot, blind, opaque, or only on some paths. The first pipeline refused such a call; the loop asks what it can, and waits at a stop for the rest. |
| Monitor | Code that watches the tool while it really runs, through Python's audit hooks; today the optional failure analysis. ([monitor.py](../monitor.py)) |
| Unfurl | A pivot is read for real, when the tool reaches it, then the analysis runs again with its value. |
| `ToolNode` | The LangGraph component that runs tool calls. slangGraph adds a security layer to it. |
| Cedar | A policy language and engine. A policy is a list of rules such as "alice may write files in her own folder". The engine answers allow or deny. |
| Question | What the person is asked about: one record, or the writes through one handle with the access that opened it (decision 38). |

[DESIGN.md](../DESIGN.md) section 2.1 proposes simpler terms for some of these (principal, action,
resource, context, `when`). They are not adopted yet, so this page uses the code's current names.

## 1. examples/tools.py

The tools are written the way a tool author writes them: plain Python, no security
annotations. Each one can also run for real, against a folder chosen with the environment
variable `UNFURL_EXAMPLES_DIR` (default `/tmp/unfurl-examples`, called `BASE` below).
`test_twin.py` and `test_execute.py` run them this way, with the calls of
[tests/tool_cases.py](../tests/tool_cases.py) (see [tests.md](tests.md)).

The last column shows the plan for one argument set (two for `save_note` and `publish`). I produced
it on 2026-12-07 with `specialize(tool, args)`, the first pipeline's entry point, on each tool with the
default `BASE` and neither environment variable set (`UNFURL_EXAMPLE_MODE`, `UNFURL_EXAMPLE_LEVEL`).
On 2026-12-10 every row was compared with the walker's node list (`plan_of`): the same, except
`export_table`, which now also lists the statement run through the connection. Each plan line is
`#id operation (kind, chosen by)`. The last word in bold is the state of the plan.

Tools marked "Known defect" are the ones the first pipeline's plan-versus-run test marked as expected
failures (that test was removed on 2026-12-10; the defects are listed in [DESIGN.md](../DESIGN.md) §7):
their plan is wrong or too big, and the table shows the wrong plan as it is.

| Tool | What it does | Feature it exercises | Arguments and plan |
| --- | --- | --- | --- |
| [`word_count`](../examples/tools.py#L20) | Counts the words in a text. | Early return: nothing is touched, so the plan is empty. | `word_count(text='a b c')`<br>nothing<br>**pure** |
| [`save_note`](../examples/tools.py#L25) | Saves a note in the tool's folder, but only if the name is plain letters and digits. | A check on an argument decides whether a write happens (pruning). | `save_note(name='abc', text='hi')`<br>#1 `file::write BASE/abc.txt` (known, caller)<br>**complete**<br><br>`save_note(name='no way!', text='hi')`<br>nothing<br>**pure** |
| [`publish`](../examples/tools.py#L33) | Writes a local copy, or (mode `upload`) reads a token file and runs `/bin/echo`. | A branch on an argument. The unused branch is never mentioned. A program is an opaque access. | `publish(name='n1')`<br>#1 `file::write BASE/published.txt` (known, tool)<br>**complete**<br><br>`publish(name='n1', mode='upload')`<br>#1 `file::read BASE/token` (known, caller)<br>#2 `proc::exec /usr/bin/echo` (opaque, caller)<br>**NOT settled** |
| [`read_file`](../examples/tools.py#L43) | Returns the text of the file the caller names. | The object comes straight from an argument (`= argument path`). | `read_file(path='/tmp/a.txt')`<br>#1 `file::read /tmp/a.txt` (known, caller)<br>**complete** |
| [`copy_text`](../examples/tools.py#L49) | Copies the text of one file into another. | Two arguments name two accesses, read then write, in order (hops 1 and 2). | `copy_text(src='/tmp/a.txt', dst='/tmp/b.txt')`<br>#1 `file::read /tmp/a.txt` (known, caller)<br>#2 `file::write /tmp/b.txt` (known, caller)<br>**complete** |
| [`price_of`](../examples/tools.py#L58) | Looks an item up in a table inside the code and appends to its own bill file. | A table in the code is evaluated, not an access. The bill is chosen by the tool, not the caller. | `price_of(item='apple')`<br>#1 `file::write BASE/bill.log` (known, tool)<br>**complete** |
| [`record_event`](../examples/tools.py#L71) | Appends an event line to the audit log through a helper function. | The analyzer walks into a helper defined in the same module. | `record_event(user='ann', action='login')`<br>#1 `file::write BASE/audit.log` (known, tool)<br>**complete** |
| [`read_many`](../examples/tools.py#L77) | Reads one note per name in a list. | A loop over a known list is unrolled: one access per item. | `read_many(names=['a', 'b'])`<br>#1 `file::read BASE/a.txt` (known, caller)<br>#2 `file::read BASE/b.txt` (known, caller)<br>**complete** |
| [`pick_target`](../examples/tools.py#L85) | Writes `debug.log` or `prod.log` depending on an environment variable. | An environment read is a pivot. Both branches are listed, each guarded by it. | `pick_target(no arguments)`<br>#1 `env::read UNFURL_EXAMPLE_MODE` (pivot, tool)<br>#2 `file::write BASE/debug.log` (known, data, only if #1)<br>#3 `file::write BASE/prod.log` (known, data, only if #1)<br>**NOT settled** |
| [`run_job`](../examples/tools.py#L94) | Concatenates the input files that a job file lists into the output file the job names. | Content decides names: the job file is a pivot, the later accesses are blind until it is read. | `run_job(job='job.json')`<br>#1 `file::read BASE/job.json` (pivot, caller)<br>#2 `file::read <named by #1>` (blind, data, only if #1, repeated)<br>#3 `file::write <named by #1>` (blind, data)<br>**NOT settled** |
| [`export_table`](../examples/tools.py#L105) | Reads all rows of a table in the SQLite database that a config file names. | Same, with the database class (`db::open`) as the blind access. | `export_table(config='cfg.json')`<br>#1 `file::read BASE/cfg.json` (pivot, caller)<br>#2 `db::open <named by #1>` (blind, data)<br>#3 `db::write <named by #1>` (blind, data): the `SELECT` through the connection, whose text is not known, counts as a write<br>**NOT settled** |
| [`say_hello`](../examples/tools.py#L115) | Greets someone by running `/bin/echo`. | A program is an opaque access, so the plan is not settled. | `say_hello(who='world')`<br>#1 `proc::exec /usr/bin/echo` (opaque, tool)<br>**NOT settled** |
| [`read_or_log`](../examples/tools.py#L121) | Reads a file; if that fails, writes a message to an error log. | An `except` branch: its access is guarded by `error`, so it is not certain. | `read_or_log(path='/tmp/a.txt')`<br>#1 `file::read /tmp/a.txt` (known, caller)<br>#2 `file::write BASE/errors.log` (known, tool, only if error)<br>**NOT settled** |
| [`archive_report`](../examples/tools.py#L131) | Reads a day's report and writes it into an archive folder. | Names built several ways (`os.path.join`, f-strings, the `/` operator). | `archive_report(day='mon')`<br>#1 `file::read BASE/report-mon.txt` (known, caller)<br>#2 `file::write BASE/archive/mon.txt` (known, caller)<br>**complete** |
| [`total_lines`](../examples/tools.py#L141) | Counts the lines of several notes with a nested helper and a list comprehension. | A function defined inside the tool and a comprehension are followed. | `total_lines(names=['a', 'b'])`<br>#1 `file::read BASE/a.txt` (known, caller)<br>#2 `file::read BASE/b.txt` (known, caller)<br>**complete** |
| [`toggle_flag`](../examples/tools.py#L150) | Deletes a flag file if it exists, otherwise creates it. | A `file stat` pivot (`os.path.exists`) decides which of two operations happens. It cannot be read yet (known defect). | `toggle_flag(name='x')`<br>#1 `file::stat BASE/x.flag` (pivot, caller)<br>#2 `file::delete BASE/x.flag` (known, data, only if #1)<br>#3 `file::write BASE/x.flag` (known, data, only if #1)<br>**NOT settled** |
| [`stage_files`](../examples/tools.py#L166) | Copies each named note into a `stage` folder with `shutil.copy`. | A library function (`shutil.copy`) is recognised as a read plus a write. `os.makedirs` with a literal path. | `stage_files(names=['a', 'b'])`<br>#1 `file::write BASE/stage` (known, tool)<br>#2 `file::read BASE/a.txt` (known, caller)<br>#3 `file::write BASE/stage/a.txt` (known, caller)<br>#4 `file::read BASE/b.txt` (known, caller)<br>#5 `file::write BASE/stage/b.txt` (known, caller)<br>**complete** |
| [`rotate_log`](../examples/tools.py#L176) | Renames the application log aside and starts a new empty one. | `os.rename` is a delete of the old name and a write of the new one. | `rotate_log(no arguments)`<br>#1 `file::delete BASE/app.log` (known, tool)<br>#2 `file::write BASE/app.log.1` (known, tool)<br>#3 `file::write BASE/app.log` (known, tool)<br>**complete** |
| [`list_notes`](../examples/tools.py#L183) | Names the note files in the tool's folder. | Listing a folder is `file::list`. | `list_notes(no arguments)`<br>#1 `file::list BASE` (known, tool)<br>**complete** |
| [`sum_numbers`](../examples/tools.py#L188) | Adds the numbers in a file and writes the total next to it. | A `for` loop over a file handle, and a name built from an argument plus a suffix. | `sum_numbers(path='/tmp/n.txt')`<br>#1 `file::read /tmp/n.txt` (known, caller)<br>#2 `file::write /tmp/n.txt.sum` (known, caller)<br>**complete** |
| [`delete_listed`](../examples/tools.py#L198) | Deletes the files that a job file lists, one name per line. | Deletes named by file content, in a loop: blind and repeated until the file is read. | `delete_listed(job='delete.job')`<br>#1 `file::read BASE/delete.job` (pivot, caller)<br>#2 `file::delete <named by #1>` (blind, data, only if #1, repeated)<br>**NOT settled** |
| [`level_from_env`](../examples/tools.py#L206) | Writes to a debug or a normal log depending on an environment variable with a default. | `os.getenv` with a default: still an environment read, so still a pivot. | `level_from_env(no arguments)`<br>#1 `env::read UNFURL_EXAMPLE_LEVEL` (pivot, tool)<br>#2 `file::write BASE/level-debug.log` (known, data, only if #1)<br>#3 `file::write BASE/level-normal.log` (known, data, only if #1)<br>**NOT settled** |
| [`repeat_lines`](../examples/tools.py#L215) | Appends numbered lines to a file the caller names, in a `while` loop. | A `while` loop with a known bound is unrolled: two iterations give two writes. | `repeat_lines(path='/tmp/r.txt', count=2)`<br>#1 `file::write /tmp/r.txt` (known, caller)<br>#2 `file::write /tmp/r.txt` (known, caller)<br>**complete** |
| [`tidy_up`](../examples/tools.py#L225) | Reads a note and always leaves a marker file, even if reading fails. | `try`/`finally`: the marker is certain. | `tidy_up(name='a')`<br>#1 `file::read BASE/a.txt` (known, caller)<br>#2 `file::write BASE/tidy.marker` (known, tool)<br>**complete** |
| [`scratch_file`](../examples/tools.py#L233) | Writes text into a temporary file with a random name inside the tool's folder. | A name the tool itself does not know yet (`tempfile.mkstemp`): blind, plus unmodelled calls (`os.write`, `os.close`). | `scratch_file(text='hi')`<br>#1 `file::write <not known before the run: name chosen at run time>` (blind, tool)<br>unmodelled `posix.write`<br>unmodelled `posix.close`<br>**NOT settled** |
| [`set_mode`](../examples/tools.py#L243) | Sets the deployment-mode environment variable and returns what it was. | Environment reads and writes (`env::read`, `env::write`). | `set_mode(mode='debug')`<br>#1 `env::read UNFURL_EXAMPLE_MODE` (known, tool)<br>#2 `env::write UNFURL_EXAMPLE_MODE` (known, tool)<br>**complete** |
| [`walk_tree`](../examples/tools.py#L250) | Counts the files under the tool's folder with `os.walk`. | Known defect: one call lists many folders, the plan has one line. | `walk_tree(no arguments)`<br>#1 `file::list BASE` (known, tool)<br>**complete** |
| [`snapshot_env`](../examples/tools.py#L255) | Counts the environment variables by copying the whole environment. | Known defect: reading every variable is not in the plan. | `snapshot_env(no arguments)`<br>nothing<br>**pure** |
| [`unset_mode`](../examples/tools.py#L260) | Removes the deployment-mode environment variable. | `del os.environ[...]` is an environment write. | `unset_mode(no arguments)`<br>#1 `env::write UNFURL_EXAMPLE_MODE` (known, tool)<br>**complete** |
| [`make_tree`](../examples/tools.py#L266) | Creates a nested folder `deep/<name>/leaf` in one call. | Known defect: `os.makedirs` also creates the parents. | `make_tree(name='one')`<br>#1 `file::write BASE/deep/one/leaf` (known, caller)<br>**complete** |
| [`copy_folder`](../examples/tools.py#L272) | Copies a whole folder to a new name with `shutil.copytree`. | Known defect: every file inside is touched, the plan names the folders. | `copy_folder(src='tree', dst='tree2')`<br>#1 `file::list BASE/tree` (known, caller)<br>#2 `file::read BASE/tree` (known, caller)<br>#3 `file::write BASE/tree2` (known, caller)<br>**complete** |
| [`find_notes`](../examples/tools.py#L280) | Finds note files at any depth with `Path.rglob`. | Known defect: subfolders are listed too. | `find_notes(no arguments)`<br>#1 `file::list BASE` (known, tool)<br>**complete** |
| [`remove_folder`](../examples/tools.py#L285) | Deletes a whole folder with `shutil.rmtree`. | `file::delete` of a folder covers everything below it (the monitor's rule). | `remove_folder(name='tree')`<br>#1 `file::delete BASE/tree` (known, caller)<br>**complete** |
| [`move_note`](../examples/tools.py#L293) | Renames a note with `shutil.move`. | Known defect: on one disk this is a rename, the planned read never happens. | `move_note(name='a')`<br>#1 `file::read BASE/a.txt` (known, caller)<br>#2 `file::delete BASE/a.txt` (known, caller)<br>#3 `file::write BASE/a.moved` (known, caller)<br>**complete** |
| [`link_note`](../examples/tools.py#L301) | Gives a note a second name with a hard link. | Known defect: the plan says the source is written, it is not. | `link_note(name='a')`<br>#1 `file::write BASE/a.txt` (known, caller)<br>#2 `file::write BASE/a.link` (known, caller)<br>**complete** |
| [`discard`](../examples/tools.py#L307) | Writes text to `/dev/null`. | `/dev/null` is treated as internal, not a resource. | `discard(text='x')`<br>nothing<br>**pure** |

The table is the output of a script (kept outside the repository) that called `specialize` and printed
each node; the 2026-12-10 check used `plan_of`. To get a plan in the same form yourself, see "Try your own function" below.

## 2. examples/loop_demo.py

The user's examples E1-E7 through a real slangGraph `ToolNode`, with real Cedar and real files in a
temporary folder (removed at the end), asking on standard input:

```
PATH=$HOME/.cargo/bin:$PATH PYTHONPATH=workspace .uv-venv/bin/python workspace/unfurl/examples/loop_demo.py
... --yes          answer yes to every question
... --only e3 e6   run some examples only
```

Each example runs two calls in one session: a cold call, then a second call that should ask nothing new.
E3 with `--yes`, run on 2026-12-10 (the temporary folder shortened to `<root>`):

```
=== E3 cleanup  (files under <root>)
--- call 1: cleanup(job_path='<root>/home/alice/jobs/tonight.txt')
    the model sees: 'done'
    end: returned; questions: 5; writes in order: ['file::delete /srv/data/a.csv', 'file::delete /srv/data/b.csv', 'file::write /srv/reports/cleanup.txt']
--- call 2: cleanup(job_path='<root>/home/alice/jobs/tonight.txt')
    the model sees: 'done'
    end: returned; questions: 0; writes in order: ['file::delete /srv/data/a.csv', 'file::delete /srv/data/b.csv', 'file::write /srv/reports/cleanup.txt']
    stored for this session: 9 permits, 5 manifest lines
```

Five questions: the job file and `REPORT_MODE` before the tool runs, the two deletes once the tool has read
the job file, and the report once it has read `REPORT_MODE`, after the deletes (nothing is read ahead,
decision 39). Without `--yes` each question is printed and the answer read from standard input; an empty
answer is a no, and the model then sees `Access denied by security: unfurl:refused:...`.

## Try your own function

The analyzer reads the function's source code, so the function must be defined in a file. A function
typed into `python -c` or the interactive prompt has no source: the plan then says "cannot read the
source of the tool" and has a blind `code::exec` access (I tried it).

Save this as `try_it.py` anywhere:

```python
from unfurl.tests.walker import plan_of
def my_tool(path, loud=False):
    text = open(path).read()
    if loud: open(path + ".bak", "w").write(text)
print(plan_of(my_tool, {"path": "/tmp/a.txt", "loud": True}).describe())
```

Run it from the repository root:

```
PYTHONPATH=workspace .uv-venv/bin/python try_it.py
```

Output (the path of `try_it.py` is shortened here; the real output shows its full path):

```
plan for my_tool(path='/tmp/a.txt', loud=True)
  #1  hop 1  known  file::read /tmp/a.txt  chosen by caller  = argument `path`  (try_it.py:3)
  #2  hop 2  known  file::write /tmp/a.txt.bak  chosen by caller  (try_it.py:4)
```

Change `loud` to `False` and the write disappears (pruning): I ran that too, and the plan has only the read. The result of `plan_of` is a
`Plan` ([plan.py:146](../plan.py#L146)); useful members are `.pure`, `.settled`, `.complete`,
`.nodes` and `.operations()`. The records the engine works on are `analyse(my_tool, args, {})` from
`unfurl.specialize` ([analyzer.md](analyzer.md) §10).

To also run the call through the engine, use `unfurl.engine.call_tool` ([planes.md](planes.md) §6), or copy
the structure of [loop_demo.py](../examples/loop_demo.py) (the tools, `secure_loop(TOOLS, policy=...)`, a
`ToolNode`).
