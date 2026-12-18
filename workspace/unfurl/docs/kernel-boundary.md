# The kernel boundary

> **Status, 2026-12-09.** This page records the experiments that came before the loop. What was built from
> them (Phases B and C: stepping a program with seccomp user notification, the base lists, the stand-in,
> windows of held calls) is described in [programs.md](programs.md). Read §8's "not built" table below as of
> 2026-12-07.

**Role, as decided by the user on 2026-12-07 ([DESIGN.md](../DESIGN.md) §4.0,
decisions 4 to 6):** the seccomp supervisor described here is a *discovery*
tool. It is used to find out what code we cannot read would do, with every read
asked first and every effect staged. It is not the run-time enforcer: after the
user's answers, Cedar decides and the run is enforced with Landlock (slangGraph's
`LandlockSandboxExecutor`) plus class adapters. Sections 5 and 6 below were
written before that decision. Where they describe answering held calls during a
real run, read them as the design that was replaced. The facts and experiments
still hold.

**Status (2026-12-07):** designed and tested in experiments only. It is not part
of the engine yet; that is phase 2A in [DESIGN.md](../DESIGN.md) §9. Today the
engine enforces with the audit-hook monitor ([monitor.md](monitor.md)), which
native code can get around.

## 1. What it is for

The engine has two jobs, done by two different parts:

| Job | Part | When |
| --- | --- | --- |
| Work out what a call will need, so questions can be asked early and in order | the analyzer ([analyzer.md](analyzer.md)) | before the tool runs |
| Make sure nothing happens that was not allowed | the kernel boundary (this page) | while the tool runs |

The analyzer can be wrong or incomplete: it cannot read C code, and its lists
can miss things ([catalogue.md](catalogue.md)). The user's rule is that nothing
may go through unidentified ([DESIGN.md](../DESIGN.md) §4.0). The kernel
boundary is what makes that rule hold, because it sits at a point every request
to the operating system must pass, whichever language or library made it.

## 2. Background: how a program asks the operating system for something

- **Process.** A running program. The tool runs inside one.
- **Kernel.** The core of the operating system. It owns the files, the network
  and the other processes. A process cannot touch any of them directly.
- **System call.** The request a process makes to the kernel: "open this
  file", "connect to this address", "start this program", "delete this file".
  Linux has a few hundred kinds, each with a number (`openat` is 257 on this
  machine's architecture).
- **File descriptor (handle).** A small number the kernel gives back when it
  grants an `open` or `connect`. Later reads and writes use the number, not the
  name.

Every way of reaching a file ends in the same system call. In the experiment
([kernel_probe.py](../experiments/kernel_boundary/kernel_probe.py)), four tools
read the same file in four different ways. All four reached the kernel as
`openat(".../data.txt")`.

| Tool | How it reads the file |
| --- | --- |
| `builtin_open` | Python's `open` |
| `via_ctypes` | the C library's `open`, called through `ctypes` |
| `via_extension` | a compiled C extension that calls `open` itself |
| `via_openssl` | OpenSSL, told to load the file as a certificate bundle |

**Permission is checked when a name becomes a handle, not when a handle is
used.** That is how the kernel behaves; the engine does not rely on it. A handle
that already exists is never assumed to be allowed: workers start with none, and
using a handle the tool was given counts as an access to the resource behind it
([DESIGN.md](../DESIGN.md) §4.0, decision 5). A file was opened, then its permissions were set to "nobody may write".
Writing through the handle that was already open still worked; opening the file
again was refused (experiment of 2026-12-07, in [DEVLOG.md](../DEVLOG.md)). So
the calls that matter are the ones that turn a name into a handle: `open`,
`connect`, `execve` and a few others.

## 3. The mechanism: seccomp with user notification

- **seccomp** is a Linux feature. A process installs a filter on its own system
  calls. The filter stays for the rest of the process's life, survives starting
  a new program (`execve`), and is inherited by every child process. It cannot
  be removed.
- **The filter** is a tiny program (written in BPF, a small instruction set the
  kernel runs). For every system call, it looks at the call's number and returns
  one of: allow, refuse, kill the process, or **notify**.
- **Notify ("user notification")** means: the kernel pauses the thread that made
  the call and hands the call to a **supervisor**, another process that holds the
  filter's **listener** (a file descriptor for receiving these calls). This
  machine's kernel offers it (`/proc/sys/kernel/seccomp/actions_avail` lists
  `user_notif`).
- **The supervisor reads the call.** It gets the call's number and its six raw
  arguments. A path is a pointer into the paused process's memory, so the
  supervisor reads the string from `/proc/<pid>/mem`
  ([seccomp_kit.py:36](../experiments/kernel_boundary/seccomp_kit.py#L36)).
- **The supervisor answers** in one of four ways
  ([seccomp_kit.py:93-113](../experiments/kernel_boundary/seccomp_kit.py#L93)):

| Answer | Effect in the paused program |
| --- | --- |
| continue | the kernel carries out the call as asked |
| error, for example "Permission denied" | the call fails; the program sees the error |
| pretend | the call "succeeds" and returns a value, but nothing happens |
| hand over a descriptor | the supervisor opened the file itself and gives the program that handle |

- **No root needed.** The process must first set `no_new_privs`, a flag that
  stops it from gaining privileges through setuid programs. Then any user may
  install the filter
  ([seccomp_kit.py:21-33](../experiments/kernel_boundary/seccomp_kit.py#L21)).

One held call, step by step:

```
tool process                      kernel                               engine (supervisor)
open("data.txt")   ──►  openat(...)  held, thread paused  ──notify──►   read the path from the tool's memory
     (waits)                                                            decide: allowed? infrastructure? ask?
                        ◄──────────────────────── answer ────────────   continue | refuse | pretend | give a handle
open() returns a handle, or raises PermissionError
```

## 4. Which system calls are held

The experiment holds these ([seccomp_kit.py:5](../experiments/kernel_boundary/seccomp_kit.py#L5)):

| System calls | Operation | Class |
| --- | --- | --- |
| `open`, `openat`, `openat2`, `creat` | read, or write when opened for writing, creating or truncating | `file` |
| `unlink`, `unlinkat`, `rmdir` | delete | `file` |
| `rename`, `renameat`, `renameat2` | delete the old name, write the new one | `file` |
| `mkdir`, `mkdirat`, `truncate`, `chmod`, `fchmodat`, `link`, `linkat`, `symlink`, `symlinkat` | write | `file` |
| `connect` | connect | `net` (an IP address and port, or a Unix socket path) |
| `bind` | listen | `net` |
| `execve`, `execveat` | exec | `proc` |
| `kill`, `ptrace` | act on another process | refused |

Everything else passes in the experiment. The engine must do the opposite, to
follow the conservative rule:

- **Calls that use a handle already granted** (`read`, `write`, `close`) need no new permission.
- **Calls internal to the process** (memory, clocks, threads) are not resources.
- **Every other call is refused.** In the engine this becomes a list of allowed
  calls, with refusal as the default. That list is not written yet.

Some held calls are **infrastructure**: names the tool never chose, opened by
the Python runtime or the system libraries on their own. Examples are Python's
modules, `libc.so`, locale files, and the login service's configuration when a
program looks up the current user. They are allowed by a rule set once per
deployment, not asked about
([dryrun_probe.py:30](../experiments/kernel_boundary/dryrun_probe.py#L30) has the
experiment's version).

## 5. How the engine would use it (phase 2A design)

1. **Plan and ask.** The analyzer plans the call; the questions are asked in
   control-flow order ([plan.md](plan.md)). The answers give the approved list.
2. **Start a worker process with nothing.** Its environment holds only what the
   engine passes; it inherits no handles; it imports the tool's module itself.
   The tool's code never runs in the engine's own process. An experiment showed
   why: replacing the built-in `len` in the engine's process broke the analyzer
   itself ([catalogue.md](catalogue.md) §4).
3. **Install the filter** in the worker, send the listener to the engine, then
   run the tool function.
4. **The engine answers every held call:**

   | Held call | Answer |
   | --- | --- |
   | on the approved list | the engine opens the file itself and hands over the handle, so the path cannot change between the check and the use; other approved calls continue |
   | infrastructure | continue |
   | anything else | pause and ask; the call simply waits until the answer comes |
   | the user says no | refuse and end the call ([DESIGN.md](../DESIGN.md) §2.1, rule 2) |

5. **Report back** to slangGraph the way the loop's dispatcher does (`_LoopDispatcher` in [loop_executor.py](../loop_executor.py)).

slangGraph already runs tools in a separate process for its Landlock sandbox
([landlock.py:162](../../../libs/prebuilt/langgraph/prebuilt/security/landlock.py#L162)),
so the worker step has a precedent in the library.

## 6. Seeing into a program before it runs: the staged dry run

**The problem.** Some tools start a program (rsync, a shell script). The
analyzer cannot read that program, so it cannot say what the program will touch.

**The idea.** Run the program once under the kernel boundary, with every effect
**staged**: held back so that nothing on disk changes. The supervisor does this
([dryrun_probe.py:50](../experiments/kernel_boundary/dryrun_probe.py#L50)):

| What the program does | What the dry run does |
| --- | --- |
| reads a file | in the experiment, lets the real read happen. **The user's rule (decision 4) is that it must ask first**, as the analysis of source code does |
| writes a file | opens a scratch copy and hands the program that handle |
| reads a file it wrote earlier | hands it the scratch copy |
| deletes or renames | pretends it succeeded |
| starts another program | lets it start; the filter follows it |
| connects to the network or to another running service | cannot stage it: refuses, and marks "the dry run stops seeing here" |

**The real run** then runs the same program for real, allowed exactly what the
dry run saw; anything else is refused
([dryrun_probe.py:97](../experiments/kernel_boundary/dryrun_probe.py#L97)).

The experiment ran a backup script that copies a report, deletes an old backup,
counts bytes, and sends to a network port:

```
DRY RUN: what the program would do
   exec     /bin/sh
   exec     /usr/bin/cp
   read     backup/report.txt
   read     data/report.txt
   write    backup/report.txt
   exec     /usr/bin/rm
   delete   backup/old.txt
   exec     /usr/bin/wc
   exec     /usr/bin/bash
   connect  unix:/var/run/nscd/socket  (cannot be staged: the dry run stops seeing here)
   read     /etc/nsswitch.conf
   read     /etc/centrifydc/centrifydc.conf
   read     /etc/centrifydc/uid.ignore
   connect  unix:/var/centrifydc/daemon2  (cannot be staged: the dry run stops seeing here)
   read     /etc/passwd
   connect  127.0.0.1:9  (cannot be staged: the dry run stops seeing here)
   disk unchanged: True  -> {'data/report.txt': 'report body', 'backup/old.txt': 'last week'}

REAL RUN, allowed exactly the dry run's list
   refused (not in the dry run): nothing
   disk now: {'data/report.txt': 'report body', 'backup/report.txt': 'report body'}
```

The lines from `connect unix:/var/run/nscd/socket` to `read /etc/passwd` are
bash looking up the current user through this machine's login service. That is
infrastructure.

Limits, all seen or checked:

- **Some effects cannot be staged.** A network send, or a request to another
  running service, cannot be held back. The dry run sees up to that point, and
  the real run must ask about it.
- **The dry run runs the program's code for real**, with effects held back. That
  is acceptable for trusted programs ([DESIGN.md](../DESIGN.md) §10).
- **The dry run and the real run can differ.** In one run out of three, the real
  run tried to read `~/.bashrc`, which the dry run never did, and the boundary
  refused it. My guess at the cause: in the dry run the login-service lookup was
  refused, so bash never learned the home folder. This is why the real run must
  stay checked.
- **Some calls are not held yet.** "Does this exist?" (`stat`) and directory
  listings are not held in the experiment, so they see the real disk, not the
  staged one.

**Prior work.** Dry runs with staged file changes exist for agent shell
commands. Tether stages through OverlayFS, a layered file system that needs
mount privileges ([arXiv 2611.25599](https://arxiv.org/abs/2611.25599), read in
part in an earlier round). This machine restricts those privileges for normal
users. Staging through the boundary itself, as here, does not need them.

## 7. Compared with the other two parts

The same eight tools, with nothing allowed
([kernel_probe.py](../experiments/kernel_boundary/kernel_probe.py)):

| Tool | Analyzer, before the run | Audit hooks, in the process | Kernel boundary |
| --- | --- | --- | --- |
| custom `open` that returns text from memory | nothing (it walked into the function) | nothing | nothing (correct: not a resource) |
| built-in `open` | file read | file read | file read |
| `ctypes` | "pure" (wrong) | native code, no file name | file read |
| compiled C extension | "pure" (wrong) | nothing | file read |
| OpenSSL loading the file | "pure" (wrong) | nothing | file read |
| `/bin/cat` on the file | runs a program | runs a program | the program, and its read of the file |
| `os.environ.get("HOME")` | env read | env read | nothing: the environment is in process memory |
| connect to a local port | net connect | net connect | net connect |

When the supervisor answered "no", the file read was refused in the four cases
where the tool opened the file itself; the tool saw "Permission denied".

The environment row is why the worker must start with nothing (§5, step 2). If
the tool's environment is empty and the engine supplies variables on request,
reading one becomes a request the engine sees.

## 8. Built and not built

| Piece | State |
| --- | --- |
| Filter, listener, reading arguments, the four answers | built in [seccomp_kit.py](../experiments/kernel_boundary/seccomp_kit.py) (experiment) |
| Staged dry run and checked real run of a program | built in [dryrun_probe.py](../experiments/kernel_boundary/dryrun_probe.py) (experiment) |
| Worker process that starts with nothing | not built |
| Default "refuse everything not listed" and the list of allowed calls | not built |
| Infrastructure rule set per deployment | experiment's version only |
| Asking while the call waits | not built (the experiment answers automatically) |
| Handing over engine-opened handles in real runs | only in the dry run |
| Plugging into the loop's execution plane (the audit-hook monitor is only failure analysis now) | not built |

How to run the experiments: [experiments/kernel_boundary/README.md](../experiments/kernel_boundary/README.md).
