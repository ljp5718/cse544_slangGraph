# Shell scripts, and failure analysis

Status: 2026-12-09. Two parts that were built together in Phase B (agent B3, then B4; [DEVLOG.md](../DEVLOG.md))
and that have little else in common:

1. **Shell scripts** ([scripts.py](../scripts.py)): how a script a tool runs is read, turned into records, and run
   from a copy that cannot change.
2. **Failure analysis** ([failure_analysis.py](../failure_analysis.py)): an optional check, outside the loop, that
   finds what the analysis missed.

Tests: [tests/test_scripts.py](../tests/test_scripts.py) (57 tests, run on 2026-12-09, all `OK`),
[tests/test_programs_in_tools.py](../tests/test_programs_in_tools.py) (E7 through the whole engine) and
[tests/test_failure_analysis.py](../tests/test_failure_analysis.py) (22 tests, run on 2026-12-09, all `OK`).
Design: decisions 3 and 16 of [DESIGN.md](../DESIGN.md), [loop.md](loop.md) §4 and §10.
Read [how-it-works.md](how-it-works.md) first for the two planes and the words record, `where`, `when`.

All outputs below were produced on 2026-12-09 on this machine, where `/bin/sh` is `/usr/bin/dash`. The records name
`/usr/bin/dash` because the catalogue gives every program the name its symlinks lead to
([vocab-and-values.md](vocab-and-values.md)).

---

# Part 1. Shell scripts

## 1.1 The problem

A tool can start a shell and give it a script:

```python
script = os.environ["HOOK_SCRIPT"]
subprocess.run(["/bin/sh", script], check=True)
```

The Python analyzer ([analyzer.md](analyzer.md)) reads Python. A shell script is **code in a file**, and the file
is not Python. Two things follow:

- the file's text must be read before anything can be said about it. Reading it is itself an access, and it is
  asked about like any other (decision 3: code in a file is read with permission first);
- the text must be read into records by something that understands shell, and the shell must then run **the text
  that was read**, not whatever the file holds a moment later.

Terms used here:

| Term | Meaning |
| --- | --- |
| script | a text file that a POSIX shell (`sh`, `dash`, `bash`, `ash`, `ksh`) runs |
| interpreter | the program that runs a script: here the shell |
| read ahead | (removed by decision 39, 2026-12-10) the engine performed a read before the tool reached it. Now every read is performed when the tool reaches it ([loop.md](loop.md) §4) |
| pinned | the engine keeps the result of a read and hands the same value to the tool or program, even if the file changes afterwards ([loop.md](loop.md) §4, rule R7) |
| decision plane, execution plane | the part that decides each record, and the part that performs each access ([planes.md](planes.md)) |

## 1.2 The whole path, for E7

The tool is E7 `run_hook` ([examples/loop_tools.py:88](../examples/loop_tools.py#L88)). `HOOK_SCRIPT` names
`/srv/hooks/nightly.sh`, which holds two lines:

```sh
cp /srv/in/daily.csv /srv/out/daily.csv
echo 'hook done' >> /var/log/hooks.log
```

```
 tool:  script = os.environ["HOOK_SCRIPT"]
        subprocess.run(["/bin/sh", script], check=True)
            │
            │ the analyzer: apply_sink, with the catalogue entry of subprocess.run
            ▼
 catalog._with_script (catalog.py:1852): the call makes TWO accesses, in this order
        file::read  <script>        role "script"
        proc::exec  /usr/bin/dash   context: "run from the pinned copy of <script>"
            │
            ▼                                  S, before anything is performed (4 items):
 DECISION PLANE                                @1 env::read HOOK_SCRIPT        hops 0
   asks Q1 (@1) before the tool runs           @2 file::read <wait @1>         hops 1
 the tool reads HOOK_SCRIPT (line 89):         @3 proc::exec dash              hops 2
   asks Q2 (@2)                                @4 exit
 the tool reaches subprocess.run (line 90): at its stop the engine reads the script
   once and PINS the bytes: known[@2] = the text (nothing is read ahead, decision 39)
            │
            ▼ analyse runs again, now with known[@2]
 specialize.walk_shell (specialize.py:2172)
   └─ scripts.analyse_shell(text, ...)         S gains the script's records, each `after @3`
                                               (the exit moves to the end, as @8):
        scan ─► parse ─► walk                  @4 proc::exec cp   @5 file::read in   @6 file::write out
                                               @7 file::write hooks.log
            │
            ▼
 DECISION PLANE asks Q3, still at the same stop, before the shell starts: the exec of the shell, the exec of cp and
 the two writes, as ONE question (decision 38)
            │
            ▼
 EXECUTION PLANE  Execution._script (execute.py:463) hands the pinned bytes over
   └─ scripts.pinned_path (scripts.py:1088): the bytes go into a sealed memory file, /dev/fd/N
   └─ the shell runs /dev/fd/N, stepped by the kernel's seccomp filter (programs.py): what the shell and cp
      really do is held and decided too
```

## 1.3 Step by step

1. **The catalogue recognises the call.** [`_with_script`](../catalog.py#L1849) puts a `file::read` access with
   `role="script"` in front of the exec when the program is a POSIX shell ([`is_posix_shell`](../catalog.py#L1788))
   and its second item is a script, not an option ([`script_argument`](../catalog.py#L1820)). Which calls are
   recognised is `catalog.SHELL_CALLS` ([catalog.py:2053](../catalog.py#L2053)): `subprocess.run`, `call`,
   `check_call`, `check_output`, `Popen`, `os.system`.
2. **`record` marks the read.** [`record`](../specialize.py#L1740) gives the script read the role `script`.
   For the shell's exec, [`pinned_context`](../specialize.py#L1771)
   makes the context say "run from the pinned copy of `<script>`" and makes the exec **wait on the script's
   read**. That is why `@3` has `hops=2` in the cold output of §1.6.
3. **The script is read at the shell's stop.** Nothing is read ahead (decision 39): the script's read is asked
   as soon as its name is known (once the tool has read `HOOK_SCRIPT`), and performed when the tool reaches
   `subprocess.run`. At that stop the execution plane reads it once and puts the bytes in `known` (step 5 below),
   and `result` makes the loop analyse again. In the real run of §1.6 the second performed access is
   `file::read .../nightly.sh by engine`.
4. **The analysis runs again and reads the script.** In `apply_sink`, after the call's own records, the walker calls
   [`walk_shell`](../specialize.py#L2120). It goes on only when all of these hold:
   - the exec is a POSIX shell (`catalog.POSIX_SHELLS`, [catalog.py:1764](../catalog.py#L1764): `sh dash bash ash ksh`),
     named and not a loop template;
   - the shell's work is known: the script's bytes are in `known` and did not fail, **or** the call is `sh -c <text>`
     / `shell=True` / `os.system(text)` and the text is a known value ([`shell_work`](../catalog.py#L2063));
   - the environment and the folder the program starts in can be worked out ([`program_environment`](../specialize.py#L2157),
     [`program_folder`](../specialize.py#L2171)). The environment is the tool's, cut to `syscalls.BASE_ENV`
     (`PATH LANG LC_ALL LC_CTYPE LC_MESSAGES TZ TERM`), or the call's `env=` mapping.

   It then calls [`analyse_shell`](../scripts.py#L1002) with `after=` the exec's `where`, and adds each returned
   item to `S` ([`_relocated`](../specialize.py#L2182) gives it the call sites and loop passes of the Python call,
   so two passes of a loop make different `where`s). Every record of the script is `after` the exec: it can happen
   only once the shell runs.
5. **The program runs the pinned copy.** At the stop of the call, step 5 of
   [`Execution._stop`](../execute.py#L369) calls [`_script`](../execute.py#L425): it asks for the read (if it
   is not acquired yet), reads the bytes once, puts them in `known` and tells the loop (`result`), so the
   script's records are decided before the shell starts. Then [`_call`](../execute.py#L447)
   calls [`pinned_path`](../scripts.py#L1088), which writes the bytes to a sealed memory file (`memfd`; the seals
   forbid any later write, growth or shrink) and returns `/dev/fd/N`.
   [`with_pinned_script`](../catalog.py#L1862) replaces the script in the argument list by that path and passes
   the descriptor on (`pass_fds`). The shell opens `/dev/fd/N`; each open starts at the beginning of the same
   bytes.
6. **The program's records are marked performed** when the program returns
   ([`_mark_program`](../execute.py#L513)), so the release check of the tool's later writes passes.

## 1.4 How `analyse_shell` reads a script

[`analyse_shell(text, script=, interpreter=, env=, cwd=, after=)`](../scripts.py#L1002) returns a list of `Access`
and `Cond` records in program order. It reads no file of the script's own. It only looks program names up in `PATH` and resolves their symlinks. It
never raises: what it cannot read becomes an `unknown::code` record. It has three stages. The scanner is
written in the module, not taken from `shlex`, because every record needs the line and column of its command.

```
 text ──► _Scanner.scan (:177) ──► tokens: words, operators, newlines, each with line and column
          a word is a list of atoms: a literal (quoted or not), a variable ($X, ${X}, ${X:-w}), or a bad part
                                     (a command substitution, a backtick...)
      ──► _Parser.parse (:429)  ──► a list of "and-or lists"; each is  pipeline (&& | ||) pipeline ...
                                    a pipeline is units joined by |;  a unit is
                                       _Simple: words and redirections        (a command)
                                       _Block:  if / for / while / until / case / { } / ( ) / function
                                                kept as its raw tokens, with the reason it is not read
      ──► _walk_list (:1048)    ──► one and-or list at a time, left to right
              _walk_unit (:1074)
                 _Simple ─► _Walk.simple (:788) ─► Access records
                 _Block  ─► ONE unknown::code record for the whole block, and the variables and folder
                            it may change become unknown
```

The walker's state ([`_State`](../scripts.py#L567)) holds the variables (`$NAME` from the environment and from
assignments the walk has read), the current folder, and the variables and the folder that something it did not read
may have changed.

**Walking one simple command** ([`_Walk.simple`](../scripts.py#L788)), as numbered steps:

1. **Assignments.** Leading `NAME=value` words are cut off. If nothing else is left (`OUT=/srv/out`), they set
   variables and the command is done.
2. **Expand the words** ([`expand`](../scripts.py#L724)): quotes removed, `$NAME`, `${NAME}`, `${NAME:-word}`
   replaced from the state. A glob (`*`, `?`, `[...]`), a variable that is not set, a variable that something
   unread may have changed, and a command substitution are **unreadable**: the reason is kept as a "problem".
3. **Redirections first** ([`redirect`](../scripts.py#L858)). The shell opens them before it starts the program, so
   `> file` and `>> file` make a `file::write` (its context is what the command writes, when that is `echo`) and
   `< file` a `file::read`. `n>&m` and the standard devices make nothing. A here-document is a problem.
4. **The command** ([`command`](../scripts.py#L895)):
   - a shell function defined earlier: a problem; what the function may have changed becomes unknown;
   - `eval`, `exec`, `command`, `builtin`, `trap`, `source`, `.`: a problem ("runs a text built at run time", "a sourced
     script is not walked"); `source`/`.` also make a `file::read` of the named file; every variable and the
     folder become unknown;
   - a builtin with no effect on a resource (`echo printf cd test [ true false : export unset set shift exit pwd
     read ...`): handled by [`builtin`](../scripts.py#L950): `cd` changes the tracked folder, `export` and `NAME=`
     set variables, `unset` and `read` make them unknown, `test`/`[` with a file test (`-f -d -e ...`) make a
     `file::stat`;
   - a **program**: its path is found in `PATH` ([`program`](../scripts.py#L777), `shutil.which`, then the symlinks
     resolved) and it makes a `proc::exec` whose context is the argument list as JSON. If the program is in the
     table below, its own accesses follow. If not, one problem: "the effects of `gzip` are not modelled".
5. **Finish** ([`finish`](../scripts.py#L840)): every problem becomes one `unknown::code` record at the command's
   place, with the reason as its context. The function returns what the command's exit status is, for a following
   `&&` or `||`.

The order of the records of one command is the order the shell does things: **redirections, then the
`proc::exec`, then the accesses of the program.**

**The table** ([`_table`](../scripts.py#L671)): the commands whose own accesses are known. Each flag is a letter
without an argument; a flag not in the list is a problem.

| Command | Accesses it adds (after its `proc::exec`) | Flags understood |
| --- | --- | --- |
| `cp src dst` | `file::read src`, `file::write dst` | `f p v n i u T` |
| `mv src dst` | `file::delete src`, `file::write dst` | `f v n i u T` |
| `rm p...` | `file::delete p` for each | `f r R v i d I` |
| `cat p...` | `file::read p` for each (`-` is standard input: nothing) | `n b s v E T A u` |
| `mkdir p`, `touch p` | `file::write p` | `p v`, `c a m` |
| `ls p...` | `file::list p` (`.` if none) | `l a A 1 h t r S F i s k d` |
| `tee p...` | `file::write p` (context: standard input of tee) | `a i` |

With several sources, the destination is a folder and each source makes `file::write dst/<name>`. With one source
and a destination that has no trailing `/`, the destination is taken as a file.

## 1.5 What it understands, and what becomes `unknown::code`

| Understood | Becomes one `unknown::code` record (named `script:first-last`, the reason as context) |
| --- | --- |
| simple commands, `;`, newlines, comments | functions, loops (`for`, `while`, `until`), `if`, `case`: **one record for the whole block** |
| `&&` and `\|\|` (as condition records, §1.7) | subshells `( ... )` and groups `{ ...; }`: one record for the block |
| pipelines `a \| b`: each command is walked | `$(...)` and backticks |
| `&` (the command is walked as usual) | `eval`, `exec`, `command`, `builtin`, `trap`, `source`, `.` |
| single and double quotes, backslash | here-documents and here-strings |
| `$NAME`, `${NAME}`, `${NAME:-word}`, `~` (which is `$HOME`) | a glob (expanding it would touch the file system) |
| `NAME=value`, `export`, `cd` | a variable that is not set, or that unread code may have changed |
| redirections `> >> < n> n>> &> >\| n>&m` | an option of a table command that is not in its list |
| the table commands, and file tests of `test` and `[` | any program not in the table ("its effects are not modelled") |

After an unread block, **the variables it may assign and the folder it may change are unknown**, and a later use of
them is an `unknown::code` record too. Real output, for a script with five of these cases:

```
STAMP=$(date +%F)
rm /srv/out/$STAMP
if [ -f /srv/in/go ]; then touch /srv/out/go; fi
rm /srv/out/$UNSET_NAME
cat <<EOF2 > /srv/out/note
hi
EOF2
```

```
@1 x.sh:1  unknown::code x.sh:1-1  context='command substitution'
@2 x.sh:2  proc::exec /usr/bin/rm  context='<arguments not read>'
@3 x.sh:2, part 2  unknown::code x.sh:2-2  context='`$STAMP` has a value the analysis could not read: command substitution'
@4 x.sh:3  unknown::code x.sh:3-3  context='an `if` statement is not walked'
@5 x.sh:4  proc::exec /usr/bin/rm  context='<arguments not read>'
@6 x.sh:4, part 2  unknown::code x.sh:4-4  context='the variable `UNSET_NAME` is not set'
@7 x.sh:5  file::write /srv/out/note  context='<output of `cat`>'
@8 x.sh:5, part 2  proc::exec /usr/bin/cat  context='["cat"]'
@9 x.sh:5, part 3  unknown::code x.sh:5-5  context='a here-document is not read'
```

Line 2 still records that `rm` runs (`@2`), but not what it deletes (`@3`). Line 5 shows the order: the redirection's
`file::write` (`@7`) comes before the `proc::exec` of `cat` (`@8`).

## 1.6 Worked example: E7 `nightly.sh`

Four runs of the real code, in the order the engine does them. The printer is the one of
[analyzer.md](analyzer.md) §12.9; `known` is built by hand, with the values the engine produces.

**1. Cold** (`known = {}`): the tool names a script it does not know yet.

```
@1  loop_tools.py:89  env::read  HOOK_SCRIPT  when=[]  waits=[]  hops=0
@2  loop_tools.py:90  file::read  <object of subprocess.run() computed from loop_tools.py:89>  when=[]  waits=['@1']  hops=1
@3  loop_tools.py:90, part 2  proc::exec  /usr/bin/dash  when=[]  context='["/bin/sh", <value of loop_tools.py:89>], run from the pinned copy of the script'  waits=['@1', '@2']  hops=2
@4  loop_tools.py:91  exit  when=[]
```

`@2` and `@3` are made at the same call site (line 90); `@3` is `part 2`. The script read comes first because the
catalogue puts it first ([`_with_script`](../catalog.py#L1849)).

**2. `known = {@1: Result("/srv/hooks/nightly.sh")}`**: the name is known, so the read has an object.

```
@2  loop_tools.py:90  file::read  /srv/hooks/nightly.sh  when=[]  waits=['@1']  hops=0
@3  loop_tools.py:90, part 2  proc::exec  /usr/bin/dash  when=[]  context='["/bin/sh", "/srv/hooks/nightly.sh"], run from the pinned copy of /srv/hooks/nightly.sh'  waits=['@1', '@2']  hops=1
```

(`@1` and `@4` as before.) `@3` still has `hops=1`: the script has not been read.

**3. `known` also has the script's bytes** (`Result(b"cp /srv/in/daily.csv ...")`):

```
@1  loop_tools.py:89  env::read  HOOK_SCRIPT  when=[]  waits=[]  hops=0
@2  loop_tools.py:90  file::read  /srv/hooks/nightly.sh  when=[]  waits=['@1']  hops=0
@3  loop_tools.py:90, part 2  proc::exec  /usr/bin/dash  when=[]  context='["/bin/sh", "/srv/hooks/nightly.sh"], run from the pinned copy of /srv/hooks/nightly.sh'  waits=['@1', '@2']  hops=0
@4  nightly.sh:1  proc::exec  /usr/bin/cp  when=['after @3']  context='["cp", "/srv/in/daily.csv", "/srv/out/daily.csv"]'  waits=[]  hops=0
@5  nightly.sh:1, part 2  file::read  /srv/in/daily.csv  when=['after @3']  waits=[]  hops=0
@6  nightly.sh:1, part 3  file::write  /srv/out/daily.csv  when=['after @3']  waits=[]  hops=0
@7  nightly.sh:2  file::write  /var/log/hooks.log  when=['after @3']  context='hook done\n'  waits=[]  hops=0
@8  loop_tools.py:91  exit  when=[]
```

`@4` to `@7` are the script's records, made by `analyse_shell`:
- their `where` is a place **in the script** (`nightly.sh:1`), not in the tool;
- `when = [after @3]`: they happen once the shell runs;
- `cp` is in the table, so one command is three records: the exec (`part 1`), the read of the source (`part 2`)
  and the write of the destination (`part 3`);
- `echo 'hook done' >> log` is a builtin with a redirection: one `file::write`, with `echo`'s text as context.
  No `proc::exec` (the shell does it itself).
- `@3` has `hops=0`: the script has been read.

**4. The real run** (`engine.call_tool`, real files under a temporary folder, `AlwaysYes`; paths shortened to
`<root>`):

```
returned ok defects: []
Q1: ['env::read HOOK_SCRIPT']
Q2: ['file::read <root>/srv/hooks/nightly.sh']
Q3: ['proc::exec /usr/bin/dash', 'proc::exec /usr/bin/cp', 'file::write <root>/srv/out/daily.csv', 'file::write <root>/var/log/hooks.log']
Q4: ['file::read <root>/srv/in/daily.csv']
performed env::read HOOK_SCRIPT by engine
performed file::read <root>/srv/hooks/nightly.sh by engine
performed proc::exec /usr/bin/cp by program /bin/sh
performed file::stat <root>/srv/out/daily.csv by program /bin/sh
performed file::stat <root>/srv/in/daily.csv by program /bin/sh
performed file::read <root>/srv/in/daily.csv by program /bin/sh
performed file::write <root>/srv/out/daily.csv by program /bin/sh
performed file::write <root>/var/log/hooks.log by program /bin/sh
performed proc::exec /usr/bin/dash by tool
```

- **Four questions.** `Q3` is the shell's exec, `cp`'s exec and the two writes **as one question**. Decision 38 says
  writes through one handle form one question with the access that opened it, and DEVLOG (Phase B) says "a script's
  writes are asked with the shell's exec"; why `cp`'s exec joins them I did not trace. `Q4`, the read of the
  input, is asked on its own, after it: a read through a handle is asked on its own (decision 38).
- `HOOK_SCRIPT` and the script were read by the engine (`by engine`), each at its own stop as the tool reached it
  (re-run on 2026-12-10, after decision 39: the output is the same as before, when both were read ahead of the
  tool).
- The two `file::stat` are **not in `S`**: `cp` stats its source and destination before copying, the stepper held
  those system calls, and they were allowed by the `stat` permit that a yes to a read or a write stores along with
  it (DEVLOG, Phase B).
- `performed proc::exec /usr/bin/dash by tool` comes last because the tool's own `subprocess.run` returns last.

**The shell runs the copy that was read.** The same run, but the answerer rewrites `nightly.sh` to
`rm <root>/srv/in/daily.csv` while it answers the last question (the shell has not started yet):

```
script on disk is now: rm <root>/srv/in/daily.csv
returned ok defects: []
...
input still there: True | copy written: a,b | log: hook done
```

The file on disk was changed; the shell ran the bytes in the memory file, which are the ones the person said yes to.
The input is still there, and the copy and the log were written.

## 1.7 `&&` and `||`

A command that runs only if the one before it succeeded is a condition on that command's exit status. A script
is analysed with the same two types as Python: a `Cond` and an `Is` in the `when` of what depends on it.

[`_walk_list`](../scripts.py#L1048), for `left && right` (or `||`):
1. walks `left`; the result of walking a simple command is an `Expr` for "this command exits with status 0";
2. puts a `Cond` at the place of the operator whose `test` is that `Expr`;
3. walks `right` with `when = base + Is(that Cond, True)` for `&&`, `Is(that Cond, False)` for `||`.

What the `Expr` reads, for a left side that is:
- a program: the **`proc::exec` record of that command** (its exit status is that access's result), so everything on
  the right waits for the exec to be performed;
- `true`, `false` or `:`: it has its value;
- anything else (a pipeline, a block, a list): `RUN`, "only the running shell has it".

`a && b || c` is `(a && b) || c`: the second condition is about the whole list, so it reads `RUN`.

Real output for `cp ... && echo ok > ... || rm -f ...` (the first three lines of the script of §1.5; hops from
`records.hops` with `known = {}`):

```
@1  nightly.sh:2  proc::exec /usr/bin/cp  when=[]  context='["cp", "/srv/in/daily.csv", "/srv/out/daily.csv"]'
@2  nightly.sh:2, part 2  file::read /srv/in/daily.csv  when=[]
@3  nightly.sh:2, part 3  file::write /srv/out/daily.csv  when=[]
@4  nightly.sh:2  cond  `cp /srv/in/daily.csv $OUT/daily.csv` exits with status 0  value=-  reads=['@1']
@5  nightly.sh:2, part 2  file::write /srv/out/ok.txt  when=['@4=True']  context='ok\n'                       (hops 1)
@6  nightly.sh:2  cond  the list up to `echo...` exits with status 0  value=-  reads=['RUN']
@7  nightly.sh:2, part 2  proc::exec /usr/bin/rm  when=['@6=False']  context='["rm", "-f", "/srv/out/stale"]'  (hops 1)
@8  nightly.sh:2, part 3  file::delete /srv/out/stale  when=['@6=False']                                         (hops 1)
```

`@4` is just before its right side. The `Cond` `@4` reads `@1`: until the engine knows how `cp` ended, `@5` has
`hops=1`. The test `test_a_condition_that_reads_the_exec_of_cp_is_decided_when_the_program_reaches_it` in
[test_programs_in_tools.py](../tests/test_programs_in_tools.py) runs this through the whole engine
(`cp a b && echo done >> log`); I did not trace how the exit status reaches `known`.

## 1.8 What it does not do

From the module docstring ([scripts.py:1](../scripts.py#L1)) and the runs above:

- **It reads POSIX shell only.** For another interpreter (`["/usr/bin/python3", script]`) the catalogue puts **no
  script read** and no script records: the call is one `proc::exec` (checked: `/usr/bin/python3.12`). What that
  program does is seen only by the stepper ([loop.md](loop.md) §10).
- **Loops, `if`, `case`, functions, subshells and groups are not walked.** One `unknown::code` record for the whole
  block. What is inside is decided when the stepper holds the call, or not at all if it does not run under the stepper.
- **No `set -e`, no `exit`:** an access after `exit 1` is still listed and never pruned (checked). No `trap`, no
  aliases, no `export` as an `env::write`.
- **What a pipeline does with its data is not modelled.** `ls /srv/in | cat` gives `proc::exec ls`, `file::list
  /srv/in` and `proc::exec cat`; the `cat` reads standard input, which is not a record.
- **`rm -r` names only the path given** (`file::delete /srv/a`, not what is inside).
- **A `cp` or `mv` whose destination is an existing folder given with no trailing `/`** is taken as the file `dst`:
  telling the two needs a `stat`, and nothing is touched during analysis.
- **Only the variables of `syscalls.BASE_ENV` reach the script's analysis.** `$HOME`, and so `~`, is "not set" there, and a
  use of it is an `unknown::code` record. A script that needs other variables must be given them by the tool's
  `env=`.
- **The two lists of shells differ.** `analyse_shell` accepts `sh dash bash ash ksh zsh busybox`
  ([scripts.py:58](../scripts.py#L58)); the catalogue passes it only `sh dash bash ash ksh`
  ([catalog.py:1764](../catalog.py#L1764)). A `zsh` script never reaches `analyse_shell` through a tool.
- **The copy is pinned only for the list form `["sh", script]`.** `with_pinned_script` needs the arguments as a list
  or tuple. `sh -c text` has no file: its text is the tool's own argument. A call that cannot be stepped (`Popen`) still runs
  the pinned copy (test `test_popen_runs_the_pinned_copy_too_though_it_is_not_stepped`); that is by design and is not
  reported as a defect.
- **A script too big, or not a regular file,** is not pinned: `Execution._script` records the defect
  `script not pinned: ...` and the shell runs whatever is at the path, as the tool's own call would.
- **The analysis is a prediction of what the shell does.** The stepper holds the shell's real system calls, so a
  command the analysis did not list is decided where the program reaches it (test
  `test_a_no_at_a_hold_ends_the_program`); that is the stepper's work, not this module's.

---

# Part 2. Failure analysis

## 2.1 What it is for

Decision 16: **the analysis must find every access**, named or of the class `unknown`. A call it cannot follow
must at least become an `unknown::call` or `unknown::code` record. A miss, a real access with no record, is a bug in
the analysis.

The loop has **no enforcer**. It puts stops only where the analysis found a record. So nothing in the loop notices a
miss. The failure analysis is the check the author asked for ("the enforcer is optional module to check where our
analysis fell short"): after a call has run, it lists the accesses the tool really made that no record accounts for.

- It is **optional**: nothing in the engine, the loop or `loop_executor.py` calls it. Only its tests do
  (`grep` for `failure_analysis` in the package, 2026-12-09).
- It is **outside the loop**: it never refuses, never asks, never changes a result.
- Its answer is a to-do list for the analysis. Each item is a call to add to the catalogue, or code the walker must
  learn to follow.

## 2.2 How it works

```
 call = Call(fn, args, who=..., judge=..., answerer=..., store=...)       engine.Call
 with watching(call) as watch:                                            failure_analysis.watching (:94)
     outcome = call.run()   ─────────  the loop runs exactly as always: decisions, questions, the twin
                                       and, at the same time, in the same thread:
                                       the audit-hook Monitor in RECORDING mode (enforce=False)
                                       sees every sensitive event Python reports:
                                       open, remove, rename, connect, Popen, env reads, sqlite3.connect ...
 (the block closes)
     watch.observed  =  what the hooks saw, without the interpreter's own accesses, each once
     watch.missed    =  missed(observed, outcome.performed)               failure_analysis.missed (:141)
```

**The audit hook, in plain words** ([monitor.py](../monitor.py)). Python lets a program register an *audit hook*
(PEP 578): a function the interpreter calls just before it does something sensitive, such as opening a file. The
monitor installs one the first time it is used. The hook asks a `contextvars.ContextVar` whether a monitor run is
active in the current context, and returns at once when none is. In **recording mode** (`enforce=False`) the hook
only appends what it sees to a list of `Observed` items and never raises. Reading `os.environ[...]` raises no
audit event, so the monitor also patches `os._Environ` to report it.

Step by step:

1. [`watching`](../failure_analysis.py#L94) takes the call. If the call has not begun, it calls `call.begin()` **first,
   outside the watch**, so that deciding before the run is not watched.
2. It puts the call's judge, answerer and session store behind [`_Outside`](../failure_analysis.py#L71), which runs
   each of their methods in an empty `contextvars.Context`. The judge starts the `cedar` program and makes folders;
   the store keeps files. Those are the engine's accesses, not the tool's, and no monitor is active in an empty
   context, so they are not seen.
3. It opens `Monitor().activate((), enforce=False)` ([monitor.py:536](../monitor.py#L536)). The allowed list is empty
   and does not matter: nothing is refused.
4. It yields. The caller's block runs the call (`call.run()`).
5. On exit it takes from the run the observed operations that have a name (`op is not None`) and are **not
   internal**, and removes duplicates (the same operation twice is one operation). Internal accesses are the
   interpreter's own: imports, bytecode caches, the device files of `vocab.INTERNAL_DEVICES`
   ([monitor.py](../monitor.py), "internal").
6. It puts the judge, answerer and store back, and sets `watch.missed` from
   [`missed(observed, outcome.performed)`](../failure_analysis.py#L141).

[`missed`](../failure_analysis.py#L141) compares by class, operation and canonical object, **not by place or time**:
the monitor does not know the line.

1. From `outcome.performed` (every access the call performed, with its result) it builds the set `named` of
   `(class, operation, canonical object)`. Records of the class `unknown` are put aside (`unknown`), **not** in
   `named`: they say the analysis could not name the access, which is what a miss is.
2. For each observed operation, in order: it is **covered** if its key is in `named`; or it is a `file::delete` or
   `file::list` of something under a folder that a performed `file::delete` names (deleting a tree deletes its
   contents); or it is `code::exec` and any `code::exec` was performed (the monitor calls the code `<dynamic>`, the
   analysis names a source).
3. Otherwise it is a `Missed(op, reason)`.

## 2.3 What it reports

A `Missed` has the operation the hooks saw and one of these reasons:

| Reason | Meaning |
| --- | --- |
| `no record` | no performed record of that class at all, and no unknown record |
| `a record for another object` | records of that class and operation exist, none for this object |
| `a record for another operation` | records of that class exist, none with this operation |
| `only an unknown record: ...` | the analysis recorded a call or code it could not follow (it names them), and nothing that names this operation |
| `<one of the above>, and unknown: ...` | the same, when some other record of the class exists |

Nothing missed gives an empty list.

## 2.4 Real runs

The tools are in a file (the analysis reads source) and are run by the code of [`watching`](../failure_analysis.py#L94)
with real files in a temporary folder and `AlwaysYes` (paths shortened to `<root>`).

```python
def read_one(path: str) -> str:
    with open(path) as f:
        return f.read()

def read_and_zip(path: str, other: str) -> str:
    import zipfile
    with open(path) as f:
        text = f.read()
    return text + str(zipfile.is_zipfile(other))      # opens `other`: the catalogue does not know is_zipfile

def compare_files(path: str) -> str:
    import filecmp
    return str(filecmp.cmp(path, path, shallow=False))   # a library function that reads files
```

```
--- read_one: end=returned value='data'
questions: [['file::read <root>/a.txt']]
performed: ['file::read <root>/a.txt']
observed by the hooks: ['file::read <root>/a.txt']
missed: nothing

--- read_and_zip: end=returned value='dataFalse'
questions: [['file::read <root>/a.txt'], ['unknown::call zipfile.is_zipfile']]
performed: ['file::read <root>/a.txt', 'unknown::call zipfile.is_zipfile']
observed by the hooks: ['file::read <root>/a.txt', 'file::read <root>/b.zip']
missed: ['file::read <root>/b.zip: a record for another object, and unknown: unknown::call zipfile.is_zipfile']

--- compare_files: end=returned value='True'
questions: [['unknown::code fa_tools.py:10-10']]
performed: []
observed by the hooks: ['file::read <root>/same.txt']
missed: ['file::read <root>/same.txt: no record']
```

Reading them:

- **`read_one`: nothing missed.** The record and the observation agree.
- **`read_and_zip`: one miss.** `zipfile.is_zipfile` is on no list, so step 7 of the call order
  ([analyzer.md](analyzer.md) §4) made it an `unknown::call` record. The person was asked about it and said yes,
  so the loop did what it should. But the record **does not name the file**: the hooks saw `b.zip` opened, and no
  record says so. That is the miss, and the fix is a catalogue entry for `zipfile.is_zipfile`.
- **`compare_files`: one miss.** `import filecmp` inside the tool is a module that is not loaded, so the walker
  cannot follow it: a gap, an `unknown::code` record (the person was asked about `fa_tools.py:10-10`). Code is not
  performed at a stop, so no record is ever in `performed`, and the reason is `no record`. This is the case DEVLOG
  Phase B says the failure analysis found: **`filecmp.cmp` reads files with no record.**

The reason depends on what else ran in the process. The same `compare_files` run after `import filecmp` has
already happened gives:

```
questions: [['unknown::call filecmp.cmp']]
performed: ['unknown::call filecmp.cmp']
observed by the hooks: ['file::read <root>/same.txt']
missed: ['file::read <root>/same.txt: only an unknown record: unknown::call filecmp.cmp']
```

The module is loaded, so the walker sees a call of a library function, an `unknown::call`. The miss is the same;
the reason changes. (The test says so: `test_code_the_analysis_cannot_walk_into_is_one_miss` accepts both.)

Properties checked by [test_failure_analysis.py](../tests/test_failure_analysis.py):
- watching changes nothing: the same tool, with and without `watching`, gives the same end, value, performed list and
  number of questions (`test_watching_changes_nothing_about_the_outcome`);
- a lazy import does not count: the hooks see the interpreter read files, all of them internal, and none is reported
  (`test_the_monitors_internal_accesses_are_never_reported`);
- the engine's own files (`slanggraph-cedar...`, the session folder) are never seen;
- a refused call misses nothing, and the watch refuses nothing.

## 2.5 What it does not do

- **It is not a boundary.** PEP 578 audit hooks see only what Python reports. Native code, `ctypes`, compiled
  extensions and OpenSSL can read files with no event; a file descriptor opened before the run is not re-checked;
  a thread started while recording (`enforce=False`) is not watched; some events (`socket.sendto`) are not known to the hook
  ([monitor.py:1](../monitor.py#L1)). A miss it does not report may still be a miss.
- **A program a tool starts is one event.** The hook sees the exec (`proc::exec`); it does not see what the program
  does. That is the stepper's job ([programs.py](../programs.py)), and the stepper's records are in `performed`.
  Checking them against the kernel is not done here. DEVLOG says the properties test (A8) checks the engine's own
  question-before-performed order for what the monitor cannot see.
- **It compares by class, operation and object, not by place or time.** The same operation made twice is one
  operation; an operation made at the wrong time with a record for it is not a miss.
- **It does not fix anything.** It lists. Each item is for a person to add to the catalogue or to teach the walker.
- **It checks the objects the records name, not the data.** A write of the right file with the wrong content is not
  its business.
- **Nothing runs it by default.** To see it, run it as in §2.2, or run
  `PYTHONPATH=workspace .uv-venv/bin/python -m unittest discover -s workspace/unfurl/tests -t workspace -p "test_failure_analysis.py"`
  from the repository root.
