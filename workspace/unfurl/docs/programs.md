# Compiled programs: stepping and windows

Status: 2026-12-09. This page says how a compiled program (a binary you cannot read as source) is handled by the
code as it is now. Every line number was checked against [programs.py](../programs.py),
[syscalls.py](../syscalls.py), [execute.py](../execute.py), [catalog.py](../catalog.py) and
[decide.py](../decide.py). Every transcript was produced by running the code (the scripts are listed in §9).

Read [how-it-works.md](how-it-works.md) §5 first for where this part sits. [loop.md](loop.md) §10 is the design;
this page is the implementation.

Words used on this page, once, so that you can look them up:

| Word | Meaning here |
| --- | --- |
| program | a compiled executable that a Python tool starts, for example with `subprocess.run` |
| system call | a request a process makes to the kernel (the core of the operating system): "open this file", "connect to this address". A process cannot touch a file or the network in any other way |
| descriptor | the small number the kernel gives back when it grants an `open` or a `socket`. Later `read` and `write` calls name the number, not the file |
| record | one thing a program does to something outside it: an action (`file::write`), the object (`/tmp/out.txt`) and a context. The type is `Access` ([records.py](../records.py), see [records.md](records.md)) |
| decide | the decision plane's job: ask Cedar (the policy engine) whether the record is allowed, and ask the person if the policy has no answer ([decide.py](../decide.py)). A no raises `Refused` |
| supervisor | the Python code in `programs.py` that runs next to the program and answers each held system call |

## 1. The idea

The analysis ([analyzer.md](analyzer.md)) reads the tool's Python source. It cannot read a binary. So for a binary
the kernel tells us what the program asks for, one system call at a time.

**seccomp user notification, in two sentences.** The program installs a filter on its own system calls; for each
call the filter says "let it through" or "pause this thread and ask a supervisor process what to do". The supervisor
reads the call (its number and its arguments, including strings read from the paused program's memory) and
answers: carry it out, fail it with an error, pretend it worked, or carry it out itself and hand the result over.

```
 tool:  subprocess.run(["/usr/local/bin/push", "staging"])            (Python, in the engine's process)
          │
          ▼
 EXECUTION PLANE   execute.py  Execution._call ───► catalog.Sink.perform ───► programs.Stepper.run
          │                                                         │  decide the program's environment
          │                                                         ▼
          │                                                  programs.step(argv, ...)
          │                                                         │ fork; the child installs the seccomp filter
          │                                                         │ on itself, then execve's the program
          ▼                                                         ▼
 ┌──────────────────────────────────────────────┐        ┌──────────────────────────────┐
 │ SUPERVISOR  (programs._supervise, _Run)      │◄──────►│  THE PROGRAM  (a process)    │
 │ one loop, one held call at a time:           │ held   │  runs until a system call    │
 │  1 receive the call (number, 6 arguments)    │ call   │  is held; is paused there    │
 │  2 name it with syscalls.py                  │        │                              │
 │  3 read the path/address from its memory     │ answer │  calls passed by the filter  │
 │  4 make a record, or let it through          │───────►│  (syscalls.INTERNAL) never   │
 │  5 DECISION PLANE decides: Decisions.require │        │  reach the supervisor        │
 │  6 answer the kernel                         │        └──────────────────────────────┘
 └──────────────────────────────────────────────┘
        │ yes: continue, or open it ourselves and hand the descriptor over, or promise (§5)
        └ no : answer EACCES, kill the program, raise Refused out of subprocess.run
```

Three things the diagram leaves out, each explained below:

- the filter lets most calls through without a question (§2);
- a read-only open is not asked about when it happens, but at the first real use of the file (§4);
- a write is often not performed when the program asks for it, but kept until the program needs a real answer (§5).

How the program is started ([step](../programs.py#L1467)):

1. [step](../programs.py#L1467) finds the file `execve` will run ([_find_program](../programs.py#L1452)) and makes
   three in-memory files for standard input, output and error (`os.memfd_create`).
2. It forks with the C library's `fork` ([_fork](../programs.py#L190)), so that the audit-hook monitor does not
   count the supervisor's own fork as an access of the tool.
3. The child changes folder, connects standard input/output/error to the memory files, and installs the filter on
   itself ([_install_filter](../programs.py#L178): `no_new_privs`, then `seccomp(SET_MODE_FILTER,
   NEW_LISTENER)`). No root is needed. The filter is inherited by every child of the program and cannot be removed.
4. The child tells the parent the descriptor number of the listener (the file the notifications arrive on) through
   a pipe. The parent takes the listener out of the child with `pidfd_getfd` ([_pidfd_getfd](../programs.py#L206)).
   This needs permission to attach to its own child. On this machine `/proc/sys/kernel/yama/ptrace_scope` is `1`,
   and that is enough. If it is refused, [SteppingUnavailable](../programs.py#L118) is raised before the program has
   started (§7).
5. The parent writes one byte to the child; the child closes every descriptor above 2 except the ones the caller
   asked to keep (`pass_fds`) and calls `execve` with exactly the environment it was given.
6. [_supervise](../programs.py#L1617) loops: wait on the listener and on the process's `pidfd`; receive a call
   with `SECCOMP_IOCTL_NOTIF_RECV`; give it to [_Run.handle](../programs.py#L470). When the process has exited it
   returns. Time spent inside `decide` (a person may be answering) is not counted against `timeout`.

The supervisor is single-threaded: it answers one held call at a time. If the program has threads, their held
calls wait in the kernel's queue.

## 2. The tables in syscalls.py

The filter is built from [syscalls.py](../syscalls.py). Nothing in that file touches the system. Linux x86_64 only:
a call from any other architecture kills the program ([_filter_program](../programs.py#L154)).

`NAMES` ([syscalls.py:121](../syscalls.py#L121)) maps a call number to its name (373 calls, from `asm/unistd_64.h`;
[name_of](../syscalls.py#L125) gives `syscall_<n>` to a newer one). Every call is then in exactly one group:

| Group | Calls | What the filter does | What the supervisor does |
| --- | --- | --- | --- |
| `INTERNAL` ([L305](../syscalls.py#L305)) | 167 | lets it through: the supervisor never sees it | nothing |
| `WATCH` ([L152](../syscalls.py#L152)) | 81 | holds it | decodes it into 0, 1 or 2 records, by `kind` (table below) |
| `FD_USE` ([L272](../syscalls.py#L272)) | 11 | holds it (when stand-ins or windows are on) | looks at which descriptor it uses; usually continues at once (§4) |
| none of the three | 114 listed, and every call newer than the table | holds it | decides it as the record `unknown::call` |

`INTERNAL` is what names nothing outside the process: memory (`brk`, `mprotect`), clocks, signals, `futex`,
`fork`, `exit`, `getpid`, `getrandom`, `socketpair`, `pipe`, and every call on a descriptor the program already
has: `write`, `close`, `dup`, `fcntl`, `ioctl`, `accept`, `recv*`, `poll`. The reason, stated in the file's own
docstring: **a descriptor is a grant**. Whatever it reaches was decided when it was made. That is a judgement,
and the docstring lists the places where it is strongest (`ioctl` can do `TIOCSTI`; `fchmod`, `fchown`, `ftruncate`
on a descriptor opened for reading are in `INTERNAL`, so they pass with no write decision; DEVLOG's audit calls
this P2).

`WATCH` has one entry per call. The `kind` says how it is decoded. Argument fields are the indexes of the call's
six arguments ([Watch](../syscalls.py#L134)). The decoders are the `_do_<kind>` methods of `_Run`.

| `kind` | Calls (count) | Record made | Decoder |
| --- | --- | --- | --- |
| `open` | `open`, `openat`, `openat2`, `creat` | `file::read` and/or `file::write` by the flags; `file::list` for a folder opened for reading; `file::stat` for `O_PATH`. A read-only open of an existing regular file makes no record yet (§4) | [_do_open](../programs.py#L1138) |
| `stat` | `stat`, `lstat`, `newfstatat`, `statx`, `access`, `faccessat*`, `readlink*`, `statfs`, `getxattr`..., `chdir` (15) | `file::stat` | [_do_stat](../programs.py#L1292) |
| `write` | `truncate`, `chmod`, `chown`, `mkdir*`, `mknod*`, `link*`, `symlink*`, `utime*`, `setxattr`... (23) | `file::write` (for `link` and `symlink`: the new name) | [_do_write](../programs.py#L1305) |
| `delete` | `unlink`, `unlinkat`, `rmdir` | `file::delete` | [_do_delete](../programs.py#L1313) |
| `rename` | `rename`, `renameat`, `renameat2` | `file::delete` of the old name, then `file::write` of the new one (parts 0 and 1) | [_do_rename](../programs.py#L1320) |
| `socket` | `socket` | `socket::create`, the object is the kind (`unix/stream`, `inet/dgram`) | [_do_socket](../programs.py#L1359) |
| `connect`, `bind` | `connect`, `bind` | `net::connect`, `net::listen`; the object is `host:port` or `unix:<path>`; a family that is not decoded gives `unknown::call` | [_do_connect](../programs.py#L1398), [_do_bind](../programs.py#L1407) |
| `sendto`, `sendmsg`, `sendmmsg` | the three | one `net::send` per distinct address; no address (a connected socket) means no record and the call continues | [_sends](../programs.py#L1410) |
| `exec` | `execve`, `execveat` | `proc::exec` | [_do_exec](../programs.py#L1328) |
| `pid` | `kill`, `tkill`, `tgkill`, `getpgid`, `sched_*`, `prlimit64`... (19) | none when the target is the program itself ([SELF_PID](../syscalls.py#L248) says which argument holds the number); otherwise `unknown::call` with context `process <n>` | [_do_pid](../programs.py#L1341) |
| `unknown` | `ptrace`, `chroot`, `pivot_root`, `mount`, `umount2`, `inotify_add_watch` | `unknown::call`, with the path as context when the call has one | [_do_unknown](../programs.py#L1350) |

`FD_USE` is `read`, `pread64`, `readv`, `preadv`, `preadv2`, `fstat`, `lseek`, `mmap`, `sendfile`,
`copy_file_range`, `splice`. These are the first uses of a file. They are held only to see whether the descriptor
is a stand-in (§4) or, with windows on, a promise (§5). `mmap` is held only when it is not anonymous: the filter
tests the `MAP_ANONYMOUS` flag itself, so memory allocation does not reach the supervisor.

**Any other call.** A call in none of the three groups is held and decided as the record `unknown::call`, with the
call's name as the object and `system call number <n>` as the context ([_dispatch](../programs.py#L491), line 510).
This is decision 16, the conservative default: a question to the person rather than a silent refusal. A real run
(a C program calling `capget`, which is in no table, then `kill` on its parent, then `kill` on itself):

```
  HELD capget   [?]
        DECIDE  unknown::call  capget   context=system call number 125
        answer: CONTINUE  (the kernel performs the call as asked)
  HELD kill   [decoded]
        DECIDE  unknown::call  kill   context=process 151290
        answer: CONTINUE  (the kernel performs the call as asked)
  HELD kill   [decoded]                          <- its own process: no record
        answer: CONTINUE  (the kernel performs the call as asked)
```

A yes lets the call continue; a no ends the program like any other no. The calls in this group include `setuid`
and the other credential calls, `io_uring_*`, `seccomp`, `bpf`, `unshare`, `setns`, SysV IPC, `process_vm_*`,
`pidfd_*` and `capget`.

**The window tables** (§5): `WINDOW_END`, `WINDOW_WAIT`, `WINDOW_FD`, `WINDOW_HELD`
([L290-L303](../syscalls.py#L290)). They name calls that are in `INTERNAL`, and that are held only while windows are
on. [allowed_numbers](../syscalls.py#L372) gives the numbers the filter lets through: 177 with stand-ins and windows
both off (`INTERNAL` plus the ten `FD_USE` calls other than `mmap`), 167 with stand-ins on and windows off, and 123
with windows on (the 44 calls of `WINDOW_HELD` leave the list). [problems](../syscalls.py#L386) checks
that no call is in two groups; the tests expect none.

### What passes without a question: the base lists

Three lists in `syscalls.py` let things through with no record. Each is short on purpose: every entry is a
standing permit for every program.

**`BASE_READS`** ([L336](../syscalls.py#L336)): read-only paths that the loader and the C library open before
`main` runs: `/etc/ld.so.cache`, `/etc/ld.so.preload`, the system library folders (`/lib/x86_64-linux-gnu/`,
`/lib64/`, `/usr/lib/x86_64-linux-gnu/`), the locale folders, and the few files `libselinux` looks at when it
starts (`/proc/filesystems`, `/sys/fs/selinux/`, `/selinux`, `/etc/selinux/config`). A name ending in `/` is a
folder with everything under it. The path is matched after symlinks are resolved, so `/lib/...` and `/usr/lib/...`
are one ([_in_base](../programs.py#L634), [_base_entries](../programs.py#L1444)). It applies only when the open does
**not** write ([_do_open](../programs.py#L1177)). Why: `ls` makes 14 such calls before it touches its argument
(DEVLOG, 2026-12-08); asking would bury the person. Each path used is listed in `Stepped.base`.

**`BASE_STATS`** ([L356](../syscalls.py#L356)): `/usr/bin/`, `/bin/`, `/usr/sbin/`, `/sbin/`, `/usr/local/bin/`,
`/usr/local/sbin/`. A held call of kind `stat` (`stat`, `lstat`, `access`, `readlink`...) on anything under them
continues with no record. Why: a shell looks for a command in every folder of `PATH` before it starts it
(`stat /usr/local/bin/cp`, then `stat /usr/bin/cp`), and which system programs exist is not a secret. An `open` or a
`read` of these paths is decided as usual. The same rule covers a `stat` of a direct child of a folder named in the
program's own `PATH` ([step](../programs.py#L1568), `path_stats=True`; absolute entries only: a `.` in `PATH` is the
program's own folder, and that is asked about; [_do_stat](../programs.py#L1300)).

**`BASE_ENV`** ([L369](../syscalls.py#L369)): `PATH`, `LANG`, `LC_ALL`, `LC_CTYPE`, `LC_MESSAGES`, `TZ`, `TERM`. These
are the variables a program is given as they are, with no record. `PATH` is there because a shell cannot find a
program without it. A program reads its environment from its own memory, so no system call shows the read; the
only way to control it is to start the program with exactly the variables that were approved (§7, step 4).

Also not asked about: opens of `/dev/null` (read or write), `/dev/urandom` and `/dev/random` (read), because
`vocab.INTERNAL_DEVICES` says they hold nothing of anyone's ([_do_open](../programs.py#L1174)).

A real example of the base lists at work: `sh -c "cp in.txt out.txt"` through [step](../programs.py#L1467).
Four records reach the decision plane, plus the `proc::exec` of `cp`. Thirteen paths pass with no record:

```
  RECORD  proc::exec   /usr/bin/cp   | execve
  RECORD  file::stat   WORK/out.txt   | openat O_PATH
  RECORD  file::stat   WORK/in.txt   | newfstatat
  RECORD  file::read   WORK/in.txt   | fstat on the descriptor opened at call 22
  RECORD  file::write  WORK/out.txt   | openat O_WRONLY|O_CREAT|O_EXCL
Stepped.base (let through with no record):
    /etc/ld.so.preload  /etc/ld.so.cache  /usr/lib/x86_64-linux-gnu/libc.so.6
    /usr/local/bin/cp  /usr/bin/cp                         <- BASE_STATS: the shell's PATH lookup
    /usr/lib/x86_64-linux-gnu/libselinux.so.1  .../libacl.so.1.1.2302  .../libattr.so.1.1.2502
    .../libpcre2-8.so.0.11.2  /sys/fs/selinux  /selinux  /proc/filesystems  /etc/selinux/config
```

## 3. One held call, step by step

The program (written for this page) is:

```c
int fd = open("data.txt", O_RDWR);
write(fd, "X", 1);
unlink("old.txt");
```

Each held call is one trip through the steps below. They are followed for the first one, `open`, which the kernel
sees as `openat` (glibc turns `open` into `openat`).

**From the kernel to the handler**

1. The kernel pauses the thread at `openat`. The filter said "notify" because `openat` is not in the allowed list.
2. [_supervise](../programs.py#L1617) receives the notification: an id (`nid`), the thread id, the call number
   and six raw arguments ([line 1641](../programs.py#L1641)). It hands them to [_Run.handle](../programs.py#L470).
3. `handle` answers `EACCES` at once if the program was already killed ([L472](../programs.py#L472)). It lets
   everything through that the child does before its own `execve` (`bootstrapping`; the `execve` itself is the
   program's own start and is not decided here, [L476](../programs.py#L476)). Otherwise it calls
   [_dispatch](../programs.py#L491).
4. `_dispatch` first drains the window (§5), then checks the window tables, then `FD_USE`, then counts the call
   (`self.n += 1`: the call number that appears in the record's place, for example `rw:5`), then looks the name up
   in `WATCH` and calls `_do_<kind>`. For `openat` that is [_do_open](../programs.py#L1138).

**Reading the path out of the program**

5. A path argument is a pointer into the paused program's memory. [_read_string](../programs.py#L298) opens
   `/proc/<tid>/mem` and reads from that address a page at a time until the NUL byte (at most 4096 bytes; more is
   answered `ENAMETOOLONG`). A pointer that cannot be read is answered `continue`: the kernel then fails the call
   with `EFAULT` by itself ([handle](../programs.py#L486)).
6. [_locate](../programs.py#L617) makes the name absolute (a relative name is joined to `/proc/<tid>/cwd`, or to
   `/proc/<tid>/fd/<dirfd>` for the `...at` calls) and resolves symlinks by hand
   ([_canonical](../programs.py#L582): at most 40 links, then `ELOOP`; `/proc/self` means the program's own
   process, not the supervisor's). It returns two names: `real` (the canonical path, what will be opened) and
   `shown` (the name the record carries).

**Making the records**

7. `_do_open` reads the flags (for `openat2`, a 24-byte `struct open_how`), does an `lstat` of the real path, and
   works out `reads` (flags `O_RDONLY` or `O_RDWR`) and `writes` (anything but `O_RDONLY`, or `O_CREAT`/`O_TRUNC`).
   `O_RDWR` is both. It makes `file::read` (part 0) then `file::write` (part 1), both with the context
   `openat O_RDWR` and the place `rw:5` ([_access](../programs.py#L519)).
8. Special cases come first ([L1168-L1190](../programs.py#L1168)): `O_PATH` gives one `file::stat`; a device of
   `INTERNAL_DEVICES` or a read-only path in `BASE_READS` is let through; a folder opened for reading gives
   `file::list`. A read-only open of a regular file is turned into a stand-in (§4). An open for writing that
   qualifies is promised (§5). Neither applies to `O_RDWR`.

**Deciding**

9. [_decided](../programs.py#L522) first asks the kernel whether the call is still waiting
   ([_still_held](../programs.py#L256), `SECCOMP_IOCTL_NOTIF_ID_VALID`): the supervisor read the program's memory,
   and the thread may have died or been interrupted meanwhile. If there is an open window (§5) the records join it
   and the window is decided now. Otherwise each record goes, in order, to `decide`.
10. `decide` is the decision plane's [Decisions.require](../decide.py#L156), reached through
    [Stepper._decided](../programs.py#L1775), which also notes the record in the outcome's `performed` list as done
    by `program <argv[0]>`. `require` does this:
    1. `_check`: if the call was refused before, raise that `Refused` again.
    2. If the pair (action, object) was already decided during this call ([acquired](../decide.py#L123)), return.
    3. Otherwise [_acquire](../decide.py#L219): ask Cedar, through the judge, with the session's permits. The answer
       is `ALLOW` (acquired), `FORBID` or `UNNAMEABLE` (raise `Refused` with no question), or `NO_PERMIT`.
    4. On `NO_PERMIT`, [_ask](../decide.py#L280): count the question against the budget, ask the person, and on
       a no raise `Refused("no: ...")`. On a yes, store a Cedar permit for the session (plus the implied
       `file::stat` permit) and mark the pair acquired. Any later call in this session that makes the same record
       is then allowed by Cedar with no question.

**Answering**

11. **Yes.** `_do_open` now decides whether the supervisor can do the open itself
    ([L1227](../programs.py#L1227)): yes unless the flags say `O_NOFOLLOW`, `O_PATH` or `O_TMPFILE`, the call is
    `openat2` with `RESOLVE_*` flags, or the file is not a regular file (a device, a pipe: the kernel opens
    those, and a pipe may block). If it can:
    - [_perform_open](../programs.py#L1249) opens `real` with the program's flags and the program's umask
      ([_open_real](../programs.py#L1272); the umask is read from `/proc/<tid>/status`);
    - [_answer_fd](../programs.py#L230) calls `SECCOMP_IOCTL_NOTIF_ADDFD` with the `SEND` flag: the kernel
      installs our descriptor in the program's table and **returns its number as the result of the held call**;
    - the supervisor closes its own copy.

    So `open` returns a descriptor to **the path that was decided**: the path is read from the program's memory
    once, and no second read can swap it. Every call that is answered `continue` instead (`unlink`, `chmod`,
    `rename`, `execve`, a connect that is not promised, a device open) is carried out by the kernel, which reads
    the path from the program's memory **again**. A second thread could change the string in between. This is a
    stated limit, and the audit reproduced it (DEVLOG, 2026-12-09, P1).
12. **No.** `Refused` comes out of `require` through `_decided`, which stores it in `run.refused` and calls
    [_deny](../programs.py#L542): answer the held call with `EACCES`, then [kill](../programs.py#L547) the program
    (`SIGKILL` to its process group and to the process) and set `killed`, so that every later held call is answered
    `EACCES`. The program normally dies before it can look at the error.
13. When the process has exited, [step](../programs.py#L1467) returns a [Stepped](../programs.py#L130) with
    `returncode=None`, `refused` set, and `records` (the last one is the refused record).

The same program, run through the real engine with Cedar and a person who says yes, then no to the delete (the
engine added the two questions about the program itself; `rw_tool` is a one-line Python tool that calls
`subprocess.run([binary])`):

```
call 1  (a yes to everything)
  QUESTION: proc::exec   ROOT/rw       | '["ROOT/rw"]'                  <- decided before the program starts
  QUESTION: file::read   ROOT/rw       | 'to find the variables the program ROOT/rw may re...'   <- §7
  QUESTION: file::read   ROOT/data.txt | 'openat O_RDWR'                 <- the held openat, record 1
  QUESTION: file::write  ROOT/data.txt | 'openat O_RDWR'                 <- record 2 (asked on its own)
  QUESTION: file::delete ROOT/old.txt  | 'unlink'                        <- the held unlink
  end: returned | value: 0 | old.txt exists: False | data.txt: 'Xello\n'
call 2  (same session)
  end: returned | value: 0 | old.txt exists: False                      <- no question: the permits exist
call 1 with a no to file::delete
  ...                          QUESTION: file::delete ROOT/old.txt  -> NO
  end: refused at a stop | reason: no: file::delete ROOT/old.txt (rw:6) | old.txt exists: True | data.txt: 'Xello\n'
```

Note the last line: `data.txt` is `'Xello'`. The open and the write to it were allowed and done before the delete was
asked about. Without a window, stepping decides each call when the program reaches it. That is why windows exist
(§5), and it is a limit of any call that has no promise.

## 4. Read-only opens: the stand-in

Most programs open files and use them. Some open a file and never use it. The user's example (E2b,
[reader.c](../experiments/loop_dryrun/reader.c)) opens `abc.txt`, reads the variable `DEBUG`, and if it is `false`
exits without touching the file. A question at the `open` would be asked for nothing.

The rule ([_do_open](../programs.py#L1191), `plain_read`): an open that is read-only (`O_RDONLY` and no create or
truncate), of a file that exists and is a regular file, with no `O_DIRECTORY`, `O_NOFOLLOW` or `openat2` `RESOLVE_*`
flags, gets a **stand-in**:

1. [_make_standin](../programs.py#L1239) makes an empty in-memory file (`memfd_create("unfurl-standin-<id>")`) and
   remembers `(real path, shown name, flags, call number)` in `_standins`.
2. It hands that file to the program as the result of the `open`, through the same `ADDFD`+`SEND` answer as in §3.
   **No record is decided.** The program thinks it has `abc.txt` open.
3. The program goes on. The first call that **uses** the descriptor is held, because `read`, `pread64`, `readv`,
   `preadv*`, `fstat`, `lseek`, a file `mmap`, `sendfile`, `copy_file_range` and `splice` are the `FD_USE` calls.
   (`newfstatat(fd, "", AT_EMPTY_PATH)` is the same as `fstat` and is routed the same way,
   [_do_stat](../programs.py#L1294).)
4. [_dispatch](../programs.py#L499) calls [_use_standin](../programs.py#L1105). It reads the link
   `/proc/<tid>/fd/<fd>`. A stand-in is recognised by the name of its memory file
   (`/memfd:unfurl-standin-<id> (deleted)`), which `dup` and `fork` keep, so a stand-in used by a child process or
   after `dup2` is found too.
5. If it is a stand-in: make the record `file::read` for the real file, with the context
   `<call> on the descriptor opened at call <n>`, and decide it ([_decided](../programs.py#L522), as in §3 steps
   9 and 10).
6. On a yes: open the **real** file (`os.open(real, flags)`) and put it **at the same descriptor number**
   ([_put_fd](../programs.py#L250): `SECCOMP_ADDFD_FLAG_SETFD` replaces whatever is at that number), then answer
   `continue`. The program's `read` now runs against the real file. It never knew the descriptor was replaced.
7. On a no: `EACCES` and the program is killed (§3 step 12). If the real open fails now (the file was removed
   since), the program gets that error from the held call.
8. A descriptor that is not a stand-in (and, with windows, not a promise) continues at once.

What this changes: the question is asked at the first **use**, not at the open. A file that is opened and never
used is never asked about. (Without stand-ins, `step(standins=False)`, the open is decided at the open, and
the record's context says `openat`.) What it does not change: an `fstat` or an `mmap` counts as a use. A program
such as `cp` that only calls `fstat` on its source is asked "read" at that `fstat`, as in the `sh -c "cp ..."`
transcript in §2 (`fstat on the descriptor opened at call 22`).

### Transcript (a): E2b's reader, `DEBUG` false and true

The program, [reader.c](../experiments/loop_dryrun/reader.c): `fd = open("abc.txt", O_RDONLY); debug =
getenv("DEBUG"); if (debug == NULL || strcmp(debug, "false") == 0) return 0; read(fd, ...); printf(...)`.
The run is `programs.step([exe], decide=..., env={"DEBUG": ...}, cwd=...)`. `HELD` lines are what the supervisor
received (the bracket says which table the call is in); `DECIDE` is a record reaching the decision plane.
The folder name is shortened to `WORK`.

DEBUG = false:

```
  HELD read (descriptor 8)   [FD_USE]          <- the child's own read of the start-up pipe (before its execve)
        answer: CONTINUE  (the kernel performs the call as asked)
  HELD execve ('WORK/reader')   [decoded]       <- the program's own start: not decided
        answer: CONTINUE  (the kernel performs the call as asked)
  HELD access ('/etc/ld.so.preload')   [decoded]   <- the loader: BASE_READS, no record
        answer: CONTINUE  ...
  HELD openat ('/etc/ld.so.cache')   [decoded]
  HELD fstat (descriptor 3)   [FD_USE]          <- not a stand-in: continues
  HELD mmap (descriptor 3)   [FD_USE]
  HELD openat ('/lib/x86_64-linux-gnu/libc.so.6')   [decoded]
  ... 8 more FD_USE calls on descriptor 3 (read, pread64, fstat, pread64, 4 x mmap) ...
  HELD prlimit64   [decoded]                    <- a `pid` call on itself: continues
        answer: CONTINUE  ...
  HELD openat ('abc.txt')   [decoded]
        -> stand-in: an empty memory file stands for WORK/abc.txt; NO record yet
        answer: HAND OVER a descriptor the supervisor made
  HELD exit_group (arg0 0)   [WINDOW_HELD]      <- there is no window: continues
        answer: CONTINUE  ...
returncode 0 stdout b'' refused None
Stepped.base: ['/etc/ld.so.preload', '/etc/ld.so.cache', '/usr/lib/x86_64-linux-gnu/libc.so.6']
```

No `DECIDE` line: **`abc.txt` is never asked about.** The loader's 14 held calls are 3 base-list paths, 10 uses of
descriptor 3 (not a stand-in) and `prlimit64`.

DEBUG = true (the loader block is the same and is left out):

```
  ...
  HELD openat ('abc.txt')   [decoded]
        -> stand-in: an empty memory file stands for WORK/abc.txt; NO record yet
        answer: HAND OVER a descriptor the supervisor made
  HELD read (descriptor 3)   [FD_USE]           <- the first use of the stand-in
        DECIDE  file::read  WORK/abc.txt   context=read on the descriptor opened at call 5   where=reader:6
        answer: PUT the real file or socket at the program's descriptor number 3
        answer: CONTINUE  (the kernel performs the call as asked)
  HELD fstat (descriptor 1)   [FD_USE]          <- stdout: not a stand-in
  HELD exit_group (arg0 0)   [WINDOW_HELD]
returncode 0 stdout b'reader printed: line one of abc.txt\n' refused None
```

One question, at the first `read`, and the program printed the line. Through the engine there is one more question
than here, about the program's own file, which is read to find the variable names (§7; DEVLOG, 2026-12-09:
"E2b asks 3; 1; 0 through the engine ... not 2; 1; 0").

## 5. Windows (decision 36, Phase C)

Without windows, stepping asks about one call at a time, when the program reaches it. That does nothing for the
ordering rules of [loop.md](loop.md) §3 ("ask everything that can be asked, before doing anything"). A **window**
gives a program the same thing: a stretch of the program's own calls that are decided together, before any of them
happens.

**The rule** (decision 7 at the system-call boundary): a held call is not performed until the program needs
something real from outside. If it can be put off, the program is told "it worked" and goes on. The things put off
are the **promises**. They collect in a **window**. When the program needs something real, the window **ends**: its
records are decided together; on yes the promises are performed in order; on no none of them happens.

`step(..., windows=True)` is the default ([step](../programs.py#L1467), `windows`, `window_records=64`,
`window_bytes=1 << 20`). One window belongs to one process of the program ([_Run.windows](../programs.py#L459), by
`tgid`) and exists only while it holds something ([_window](../programs.py#L650)).

### 5.1 Which calls get a promise

| Held call | The promise | Condition |
| --- | --- | --- |
| `open` for writing | a private in-memory file at the program's descriptor. Its writes stay in memory. One record `file::write`, whose context carries the data written | `O_WRONLY` (not `O_RDWR`), writing, and the rule for existing files below ([_do_open](../programs.py#L1204)) |
| `socket` of a stream or datagram socket | one end of a private `socketpair`, given to the program as its socket. Record `socket::create` | the kind is in `JOINED_SOCKET_KINDS` (`unix`, `inet`, `inet6`, each `stream` or `dgram`), and the protocol is 0 or TCP/UDP ([_promise_socket](../programs.py#L753)) |
| `connect` on a promised socket | answered `0` at once; the address is kept. Record `net::connect` (after the create) | the first `connect` on it, with an address of a decoded family ([_promise_connect](../programs.py#L792)) |
| `sendto`, `sendmsg` on a promised socket | answered with the byte count; the bytes are kept. Record `net::send` (after the connect) | no ancillary data, no `MSG_OOB`, at most 64 MiB, an address that is decoded ([_promise_send](../programs.py#L809), [_take_send](../programs.py#L827)) |
| `write`, `writev`, `close` on a promised descriptor | none needed: they are in `INTERNAL`, not held. The bytes go into the memory file or the socket pair, and the supervisor collects the socket's bytes | [_drain_one](../programs.py#L877) |
| `setsockopt` on a promised socket | answered `0`; the option is kept and replayed on the real socket | at most 256 bytes ([_window_call](../programs.py#L910)) |

Everything else has **no promise**: `delete`, `rename`, `mkdir`, `exec`, `kill`, an open for reading that is not a
stand-in, a socket of another kind, a `connect` that is not promised, `unknown::call`. Such a call is handled below
(it ends the window).

**What the promise is, exactly.**

- *A file* ([_promise_open](../programs.py#L731)): `memfd_create("unfurl-promise-<id>")`, given to the program as
  the result of its `open` through `ADDFD`+`SEND`. The supervisor keeps **its own descriptor of the same open file**,
  so there is one offset for both. A [_PFile](../programs.py#L379) records the real path, the program's flags,
  the mode with the program's umask applied, and a slot in the window.
- *A socket* ([_promise_socket](../programs.py#L753)): `socket.socketpair(AF_UNIX, type)`. The program gets one end
  (`ADDFD`+`SEND`); the supervisor keeps the other, registers it with `poll` in
  [_supervise](../programs.py#L1622), and reads whatever the program writes ([_drain_one](../programs.py#L877)),
  so the program never blocks on a full buffer. A [_PSock](../programs.py#L392) holds the kind, the family and
  type, and the slots of its create, its connect, and its **one** stream record (all bytes of a stream are one
  `net::send`; each datagram is one record).

**The rule for existing files.** A file promise is made only when the buffer will be the file's whole new content
or exactly what is added:

- a file that does not exist and `O_CREAT` is given, or
- an existing **regular** file opened with `O_TRUNC` (the new content is the buffer) or `O_APPEND` (the buffer is
  what is added) ([L1217-L1220](../programs.py#L1217)).

Never for `O_EXCL`, `O_TMPFILE`, `O_DIRECTORY`, `O_PATH`, `O_NOFOLLOW`, an `openat2` with `RESOLVE_*`, or a path
under `/proc/`, `/dev/` or `/sys/`.

Why: an existing file opened to be written **in place** (no `O_TRUNC`, no `O_APPEND`) can be written at any offset
(`pwrite`, `lseek`). At the end of the window the supervisor replays the buffer from offset 0, which would overwrite
bytes the program never touched. A test program that opens `data.bin` write-only and does `pwrite(fd, "XY", 2, 6)`
would have zeroed the rest. The lead's review of Phase C found this; the fix is that such an open is decided at the
hold and performed for real, as without windows (`tests/test_windows.py`, `InPlaceWrite`: `0123456789` becomes
`012345XY89`, and a no leaves it as it was).

### 5.2 What ends a window

A window ends, and its records are decided and performed, at the **first** of these. Each is in the code; the
function that does it is named.

| # | What the program does | Where in the code |
| --- | --- | --- |
| 1 | **A first use of a stand-in** (a read of real data, §4). The `file::read` record joins the window as its last record | [_use_standin](../programs.py#L1120), then [_decided](../programs.py#L527) |
| 2 | **Any `FD_USE` call on a promised descriptor** (`read`, `pread*`, `readv`, `fstat`, `lseek`, `mmap` of a file, `sendfile`, `splice`...): it needs the real thing | [_use_promised](../programs.py#L682) |
| 3 | **A call that names something and has no promise** (it joins the window as its last records): an open that is not promised, `stat`, `unlink`, `rename`, `exec`, a socket of another kind, an unpromised `connect` or send, `unknown::call`... | [_decided](../programs.py#L526): if the window holds anything, `_flush(window, nid, accesses)` |
| 4 | **An open of a file the window holds a promise on** (the file must exist first) | [_do_open](../programs.py#L1156) |
| 5 | **Any other call on a promised descriptor**: those in `WINDOW_FD` (`fsync`, `fdatasync`, `ftruncate`, `fallocate`, `fchmod`, `fchown`, `flock`, `fcntl`, `ioctl`, `getsockname`, `getpeername`, `getsockopt`, `shutdown`, `listen`, `accept*`, `recvfrom`, `recvmsg`, `recvmmsg`, `dup`, `dup2`, `dup3`, `epoll_ctl` and more). A `write`, a `send` and a `close` are not held, so they do not end it | [_window_call](../programs.py#L924) |
| 6 | **A call that waits**: `poll`, `ppoll`, `select`, `pselect6`, `epoll_wait`, `epoll_pwait*`, when the window holds a promised **socket** (the program may be waiting for the reply; which descriptors it waits on is not looked at) | [_window_call](../programs.py#L921) |
| 7 | **A process that forks or ends**: `fork`, `vfork`, `clone`, `clone3` (a child would hold copies of the promised descriptors) and `exit_group` (an exiting program must have its promises performed). For `exit_group` the descriptors are not put back (`place=False`) | [_window_call](../programs.py#L919), [WINDOW_END](../syscalls.py#L290) |
| 8 | **A second `connect` on a promised socket, a send that cannot be kept** (ancillary data, an address not decoded), `sendmmsg` on a promised socket, a `setsockopt` of more than 256 bytes | [_promise_connect](../programs.py#L800), [_promise_send](../programs.py#L825), [_do_sendmmsg](../programs.py#L1436), [_window_call](../programs.py#L918) |
| 9 | **A limit**: when a new promise would be made and the window already holds `window_records` records (default 64) or `window_bytes` buffered bytes (default 1 MiB: memory-file sizes plus bytes kept for sends) | [_room](../programs.py#L707), [_buffered](../programs.py#L697) |

Before **every** held call the supervisor first drains the window's promised sockets
([_dispatch](../programs.py#L493)), so that what the program sent is in the window, in program order, before the
call that follows it.

A window with no slots does not exist; for it every call above just continues. Things that do **not** end a window:
a call in `INTERNAL`, a path let through by a base list, a `kill` on the program itself, an `FD_USE` or `WINDOW_FD`
call on a descriptor that is not a promise.

One window is one **hop** in the language of [loop.md](loop.md) §10: the stretch of a program between two real values
it needs.

### 5.3 How the records of a window are decided together

[_flush](../programs.py#L973) is the end of a window. In order:

1. Take the window out of `_Run.windows` (so no later call sees it).
2. [_drain](../programs.py#L872) the promised sockets, and take a [_snapshot](../programs.py#L954): the bytes in each
   promised file, its offset, and the bytes kept for each send.
3. Make a record from each slot, **in program order**, with [_slot_access](../programs.py#L933), and add the
   ending call's own records (`tail`) last:
   - a file slot: `file::write`, object = the real path, context = `<call> <flags>: <the data written>`, the data
     cut at 200 characters;
   - a `create` slot: `socket::create`, object = the kind;
   - a `connect` slot: `net::connect`, object = `host:port` or `unix:<path>`, with `After(create)` in its `when`;
   - a `send` slot: `net::send`, same object, context = the bytes, with `After(connect)` (or `After(create)` for an
     unconnected datagram socket). A send with nowhere to go gets no record and is not made.
4. Decide: `decide_window(Analysis(records))`. [Stepper._decide_window](../programs.py#L1779), which
   [execute.py](../execute.py#L460) wires in, does two things: `decisions.decide(S, {})`
   ([decide.py:137](../decide.py#L137)), the decision plane's own routine for a whole sequence, which
   refuses first if **any** ready record is forbidden, then asks about every record that has no permit, in program
   order (a socket's create, connect and send, and the domain request in them, are **one** question, decision 38);
   then `decisions.require` for any record that did not end acquired. Each decided record is added to
   `performed` as done by `program <argv[0]>`.
   Without a `decisions` object (unit tests) each record goes to `decide` in order ([_one_by_one](../programs.py#L1594)).
5. A no (`Refused`): store it in `refused`, answer the held call `EACCES`, kill the program. **Nothing** of the
   window was performed, not even a truncation of an existing file.
6. Drain and snapshot again. If anything changed, **refuse**: the program (a thread of it) went on writing while the
   window was being decided, and what was decided is no longer what would be done.
7. [_perform_window](../programs.py#L1005): see below.
8. In a `finally`, [_release](../programs.py#L1076) closes the supervisor's copies.

A forbid on any record of a window refuses before the window's first question. Run for real: the copy program of
§6(b) with a Cedar `forbid` on `file::write` asks the two questions about the program itself and then none about
the window:

```
  QUESTION 1  proc::exec   BIN/copy
  QUESTION 2  file::read   BIN/copy   | 'to find the variables the program BIN/cop'
end: refused at a stop | reason: mac:forbid:copy_tool:0 | out.txt exists: False
```

### 5.4 How a window is performed, in order

[_perform_window](../programs.py#L1005) runs [_perform_slot](../programs.py#L1038) for each slot, in program order:

- **file slot:** open the real file with the program's flags and the mode ([_open_real](../programs.py#L1272)),
  write the kept bytes, and (unless `O_APPEND`) `lseek` to the offset the program had reached;
- **create slot:** make the real socket (`socket.socket(family, type, proto)`, with a 30-second timeout,
  `_REAL_TIMEOUT`), and replay the kept `setsockopt`s;
- **connect slot:** `real.connect(address)`;
- **send slot:** `sendall` (a stream), `send` (a datagram to the connected address) or `sendto`.

Then, unless the window ended at the program's exit, each real file or socket is put **at the program's descriptor
number** with `SETFD` ([_put_fd](../programs.py#L250)): the program's in-memory file or socket pair is replaced.
(A descriptor the program has closed or re-used since is not touched: [_is_ours](../programs.py#L672).) Last, the
call that ended the window is answered `continue`, and it runs against the real thing. This is how the program's
`read` of the pump's reply reaches the real pump.

### 5.5 When a promised call fails for real

A promise is an assumed success. The program has already run on. If the real open or connect then fails (the folder
does not exist, the socket's server is not there), nobody can tell the program: it has believed `open` returned a
descriptor and may have written, closed, and reported success.

What the code does ([_fail](../programs.py#L1069)):

1. `_perform_window` catches the error (`OSError`, `ValueError`, `OverflowError`, `TypeError`) and calls `_fail`
   with `"<name>: <strerror>"`, for example `ROOT/nodir/out.txt: No such file or directory`.
2. `_fail` stores it in `_Run.failed`, answers the call that ended the window with `EIO`, and kills the program.
   Nothing after the failed slot is performed (slots before it were).
3. `step` returns `Stepped(returncode=None, failed="<path>: <strerror>", refused=None, ...)`.
4. [Stepper.run](../programs.py#L1834) copies `failed` to `Stepper.failed` and returns the result with
   `returncode=-9`, "what a real call reports for a killed program" ([L1836](../programs.py#L1836)).
5. [Execution._call](../execute.py#L481) adds the defect `a promise failed: <path>: <strerror>`.

What the Python tool sees. A real run (`FAIL_C`: opens `nodir/out.txt` for writing in a folder that does not exist,
writes to it, closes it, prints `it worked`, exits 0):

```
write_into_missing_folder:         end=returned value=-9            (subprocess.run(...).returncode)
write_into_missing_folder_checked: end=returned value='failed with -9'   (check=True: CalledProcessError(-9))
system_into_missing_folder:        end=returned value=9             (os.system: the status of a killed program)
write_into_missing_folder_output:  end=returned value=(-9, b'it worked\n')   (what the program printed first is kept)
   defects: ['a promise failed: ROOT/nodir/out.txt: No such file or directory']
```

So the tool is told the program was killed, and the person finds the cause in the outcome's defects. The program's
own output, written before the failure was found, is not lost.

## 6. Transcripts

All three were run on this machine (Linux, `cc`, Cedar). `HELD` lines are the supervisor's view of each call;
`DECIDE` is a record reaching the decision plane. The loader block of held calls (§4) is shortened to `...`.

### (a) E2b's reader

See §4: [DEBUG false and DEBUG true](#transcript-a-e2bs-reader-debug-false-and-true).

### (b) Probe 7's copy program: both yes, and a no to the write

The program ([tests/test_windows.py](../tests/test_windows.py), `COPY_C`): `open("out.txt", O_WRONLY|O_CREAT|O_TRUNC);
write(out, "header\n"); open("in.txt", O_RDONLY); read(in, buf); write(out, buf); close both`. `in.txt` holds
`body of in.txt`. The question this probe answers: when the person is asked about `out.txt`, does `out.txt`
exist yet? It must not.

Both yes (`programs.step` with a `decide_window` that prints the window):

```
  ...                                              (the loader)
  HELD openat ('out.txt')   [decoded]
        answer: ADD a descriptor (a promise)       <- a memory file at the program's descriptor 3; no record yet
  HELD openat ('in.txt')   [decoded]
        -> stand-in: an empty memory file stands for WORK/in.txt; NO record yet
        answer: HAND OVER a descriptor the supervisor made          <- descriptor 4
                                                   (the program's write(3, "header\n") is not a held call)
  HELD read (descriptor 4)   [FD_USE]              <- the first use of the stand-in: the window ends here
        === WINDOW DECIDED TOGETHER (2 records); out.txt exists now? False
            copy:5  file::write  WORK/out.txt   context=openat O_WRONLY|O_CREAT|O_TRUNC: header\n
            copy:7  file::read   WORK/in.txt    context=read on the descriptor opened at call 6
        answer: PUT the real file or socket at the program's descriptor number 3   <- out.txt, now written
        answer: PUT the real file or socket at the program's descriptor number 4   <- in.txt, the real file
        answer: CONTINUE  (the kernel performs the call as asked)                  <- the read runs
  HELD exit_group (arg0 0)   [WINDOW_HELD]
returncode 0 refused None failed ''
out.txt: 'header\nbody of in.txt\n'
```

The write and the read were decided in **one** window, in program order, before `out.txt` existed. The `file::read`
record is the ending call's own record (`tail`, §5.3 step 3).

A no to the write (the `decide_window` raises `Refused`):

```
  ...                                              (the same up to the read)
  HELD read (descriptor 4)   [FD_USE]
        === WINDOW DECIDED TOGETHER (2 records); out.txt exists now? False
            copy:5  file::write ...   copy:7  file::read ...
        answer: ERROR 13                           <- EACCES to the held read; the program is killed
returncode None refused no: file::write WORK/out.txt failed ''
out.txt exists: False
```

Nothing of the window happened. A no to the **read** also leaves `out.txt` unwritten, because a window is decided
as one unit (`test_a_no_to_the_read_leaves_nothing_too`), and an existing `out.txt` is not even truncated
(`test_an_existing_file_is_untouched_by_a_refused_window`).

The same program through the real engine, so that Cedar and the questions are real (`copy_tool` is
`subprocess.run([binary], capture_output=True).returncode`):

```
  QUESTION 1  (out.txt exists: False)   proc::exec   BIN/copy   | '["BIN/copy"]'
  QUESTION 2  (out.txt exists: False)   file::read   BIN/copy   | 'to find the variables the program BIN/cop'
  QUESTION 3  (out.txt exists: False)   file::write  ROOT/out.txt   | 'openat O_WRONLY|O_CREAT|O_TRUNC: header\n'
  QUESTION 4  (out.txt exists: False)   file::read   ROOT/in.txt    | 'read on the descriptor opened at call 6'
end: returned | value: 0 | out.txt: 'header\nbody of in.txt\n'
```

and with a no at question 3: `end: refused at a stop | reason: no: file::write ROOT/out.txt (copy:5)`, `out.txt`
does not exist, and question 4 is never asked. The file records are asked one by one (not as one question: only a
socket's records are grouped), but all before `out.txt` exists.

### (c) The pump client

`PUMP_C` ([tests/test_windows.py](../tests/test_windows.py)) is a compiled client of example 05's pump:
`s = socket(AF_UNIX, SOCK_STREAM); connect(s, <argv[1]>); write(s, "{\"device_id\": \"pump-1\", \"operation\":
\"calibrate\", \"value\": 2.5}\n"); read(s, buf); write(1, buf)`. The tool is
`subprocess.run([binary, path], capture_output=True, text=True)`. The engine knows the pump's domain class, so the
bytes of a send are also read as an operation request ([domain.py](../domain.py), [loop.md](loop.md) §11). The
simulated pump logs every command it receives. Run through `engine.call_tool` with Cedar and an answerer that says
yes and prints each question with the number of commands the pump had received:

```
QUESTION to the person (the pump has received 0 commands):
    proc::exec       BIN/pump   | ["BIN/pump", "TMP/pump.sock"]

QUESTION to the person (the pump has received 0 commands):
    file::read       BIN/pump   | to find the variables the program BIN/pump may read

  ...                                                     (the loader: 14 held calls, no record)
  HELD socket (arg0 1)   [decoded]
        answer: ADD a descriptor (a promise)              <- one end of a socketpair, as descriptor 3
  HELD connect (arg0 3)   [decoded]
        answer: PRETEND it succeeded 0                    <- nothing was connected
                                                          (the program's write(3, "{...}") is not held: the
                                                           supervisor collects the bytes from its end)
  HELD read (descriptor 3)   [FD_USE]                     <- the reply: needs the real thing; the window ends

QUESTION to the person (the pump has received 0 commands):
    pump::calibrate  pump-1   | value 2.5
    socket::create   unix/stream   | socket
    net::connect     unix:TMP/pump.sock   | connect
    net::send        unix:TMP/pump.sock   | {"device_id": "pump-1", "operation": "calibrate", "value": 2.5}

        answer: PUT the real file or socket at the program's descriptor number 3
        answer: CONTINUE  (the kernel performs the call as asked)
  HELD exit_group (arg0 0)   [WINDOW_HELD]
end: returned | value: {"device_id": "pump-1", "ok": true, "operation": "calibrate", "state": {"calibration_offse | pump received: 1 | defects: []
  performed by pump   : file::read BIN/pump
  performed by pump   : socket::create unix/stream
  performed by pump   : net::connect unix:TMP/pump.sock
  performed by pump   : net::send unix:TMP/pump.sock
  performed by tool   : proc::exec BIN/pump
```

Read it in order. The window collected the create, the connect and the send. It ended at the `read`. The decision
plane asked **one** question for all three, with the domain request first (`pump::calibrate pump-1`), while the pump
had received nothing. After the yes the supervisor made the real socket, connected it, sent the bytes, put it at
descriptor 3, and the program's `read` got the real reply. A no at that question: the pump receives nothing
(`test_a_no_the_pump_receives_nothing`). A Cedar `forbid` on `pump::calibrate`: no question about the socket, and the
pump receives nothing. A second call in the same session: no pump question at all. And a server that is not there
(`gone.sock`): the call fails for real at the end of the window, the program is killed, the tool sees `-9`, and the
defect is `a promise failed: unix:...: No such file or directory`.

## 7. From a Python tool's `subprocess.run` to a stepped program

A tool does not call `programs` directly. This is the path of one call, from the top.

1. **The analysis** finds the record `proc::exec <program>` at the call site (the catalogue's sink for
   `subprocess.run` and the others, [catalogue.md](catalogue.md)). This record is decided by the decision plane
   **before** the program starts, like any other. (See the first question in each engine transcript above.)
2. **The twin's stop.** The tool runs as its twin ([how-it-works.md](how-it-works.md) §4). At the call to
   `subprocess.run`, [Execution.at](../execute.py#L270) reaches [_stop](../execute.py#L353), which works out the real
   accesses, asks `reached` for each (step 6), and gets to step 8, "the tool's own call".
3. [Execution._call](../execute.py#L447) does the following:
   1. If the tool runs a shell script (`sh script`), it runs the pinned copy, as for scripts
      ([scripts.pinned_path](../scripts.py)); that is not part of this page.
   2. If there is a `proc::exec` access and the sink has a `perform` function
      ([Sink.perform](../catalog.py#L146): set for `subprocess.run`, `call`, `check_call`, `check_output` and
      `os.system`): [_cannot_step](../execute.py#L495) says why not if stepping is not possible
      (`programs.available()` is false: not Linux x86_64; or there is no decision plane).
   3. Otherwise build a [Stepper](../programs.py#L1680) with `decide = decisions.require`, `decisions =` the whole
      decision plane, a source of fresh places for the records the stepper makes itself
      ([_fresh_part](../execute.py#L502)), and the outcome's `performed` list.
   4. Call `sink.perform(live, stepper)`. That is [catalog._perform](../catalog.py#L2026), which calls
      [_emulate](../catalog.py#L1929).
4. **`_emulate`** reads the real call's arguments and turns them into a `Stepper.run(argv, env=, cwd=, stdin=,
   timeout=, merge_stderr=)`: `shell=True` becomes `["/bin/sh", "-c", text]` ([_argv_of](../catalog.py#L1900)),
   `input=` becomes standard input, `capture_output`, `stdout=PIPE`/`DEVNULL` and `stderr=STDOUT` are honoured,
   `env`/`cwd` default to the tool's. After `stepper.run` returns it builds what the real call would have
   returned: a `CompletedProcess`, an integer for `call`, `CalledProcessError` for `check`,
   `TimeoutExpired` for a timeout, `os.system`'s wait status ([_wait_status](../catalog.py#L1916)); output the tool
   did not capture goes to the tool's own `sys.stdout` or `sys.stderr` ([_deliver](../catalog.py#L1882)).
5. **[Stepper.run](../programs.py#L1795)**:
   1. Find the file `execve` will run ([_find_program](../programs.py#L1452)); raises what the real call raises
      (`FileNotFoundError`, `PermissionError`).
   2. `given` = the variables of `BASE_ENV` that the tool's environment has.
   3. Find the names the program could read ([_names](../programs.py#L1749)). For a shell given `-c` text or a
      pinned script, they are the variables written in the script ([shell_variables](../programs.py#L1668)); for any
      other program they are the capital-letter words in the program's own file
      ([environment_names](../programs.py#L1651), which over-reports: `GLIBC_2` and `GNU` too; a name the
      environment does not have costs nothing). Reading the program's own file is first a `file::read` record, because
      code stored in a resource is a resource ([_inspect](../programs.py#L1739)), unless the program is in a system
      folder of `BASE_STATS`.
   4. Each such name that the tool's environment has and that is not in `BASE_ENV` is a record `env::read <NAME>`,
      decided **before the program starts**. Only approved names are passed.
   5. Call [step](../programs.py#L1467) with `decide = deciding` (which decides, and notes the record in
      `performed` as done by `program <argv[0]>`) and `decide_window = _decide_window` (§5.3).
   6. A `Refused` from the program is raised out of `Stepper.run`, so out of the tool's `subprocess.run`
      (`Refused` is a `BaseException`: the tool's `except Exception` cannot catch it). `Execution._call` stores it
      with `self.refuse`, so every later stop of the call refuses too. The outcome ends `refused at a stop`.
   7. A `failed` result is returned with `returncode=-9` (§5.5).

A real run of the environment step (the reader of §4, a tool environment of `PATH`, `LANG`, `HOME`, `DEBUG` and
`AWS_SECRET`):

```
environment_names: ['ABI', 'DEBUG', 'ELF', 'GCC', 'GLIBC_2', 'GNU', 'PTE1', 'TMC', '_DYNAMIC', ...]
tool's environment: ['AWS_SECRET', 'DEBUG', 'HOME', 'LANG', 'PATH']
  DECIDE file::read WORK/reader   | to find the variables the program WORK/reader may read
  DECIDE env::read  DEBUG         | given to the program WORK/reader
  DECIDE file::read WORK/abc.txt  | read on the descriptor opened at call 5
```

`PATH` and `LANG` were passed with no record. `HOME` and `AWS_SECRET` are not in the binary's strings and are not
passed. `DEBUG` was asked about, and passed after the yes.

### When stepping is not possible: `not stepped`

[_call](../execute.py#L447) catches two things and then runs the tool's own call:

- [catalog.NotStepped](../catalog.py#L104), raised by `_emulate` for an argument it cannot honour;
- [SteppingUnavailable](../programs.py#L118), raised by `step` before the program starts (the filter or the attach
  is not possible here);

and, before either, `_cannot_step` returns a reason without trying. In all three cases the outcome gets the defect
`not stepped: <reason>` and the call runs as itself (`fn(*live.args, **live.kwargs)`), with the pinned script's
path if there is one. **The program is then decided as a whole**: only its `proc::exec` record (and its script's
records, for a script) were decided; what the program does inside is not seen.

The reasons `_emulate` gives ([catalog.py:1929-1993](../catalog.py#L1929)): the command is not a string
(`os.system`); the call is one the real function refuses (`check_output` with `check`, `capture_output` or `stdout`);
the arguments do not fit `Popen`; one of `preexec_fn`, `start_new_session`, `process_group`, `user`, `group`,
`extra_groups`, `umask`, `creationflags`, `startupinfo` is given; `close_fds=False`; `pass_fds` is given;
`capture_output` together with `stdout` or `stderr`; `stdin`, `stdout` or `stderr` is a file or a descriptor;
`input` is not of the type the mode takes; `executable` differs from the first argument; no program; the arguments
are not paths or strings.

A real run, with the same `/bin/echo` each time:

```
say_ok       (capture_output=True)          defects=[]                                          <- stepped
say          (stdout=<an open file>)        defects=['not stepped: `stdout` is a file or a descriptor']
say_ok  with stepping unavailable           defects=['not stepped: stepping needs Linux on x86_64']
popen        (subprocess.Popen)             defects=[]                                          <- no perform at all
```

`subprocess.Popen`, `getoutput`, `getstatusoutput`, `os.popen`, `os.posix_spawn` and `os.exec*` are never stepped
and give no `not stepped` defect (a test asserts there is none): they are one `proc::exec` question
(DEVLOG, audit item P8, "by design but not noted").

## 8. Limits

What this part does not do, from the code, its docstrings, `tests/test_windows.py` and DEVLOG's entries for
Phases B and C and the audit of 2026-12-09. Items marked "(DEVLOG)" were reproduced by the audit and are **not**
re-run for this page.

**Stepping, in general**

- **Linux x86_64 only.** Another architecture kills the program; where seccomp is not available a program is
  decided as a whole (§7). The attach needs `ptrace_scope` 0 or 1 (this machine: 1).
- **"Continue" is not "checked and used".** Every call answered `continue` after a yes is carried out by the kernel,
  which reads the path or address again from the program's memory. A second thread can change it between the
  decision and the call. Reproduced in 7 of 12 runs for a secret read through a base-list path, 5 of 12 for a
  refused delete (DEVLOG, P1). Only an `open` that the supervisor performs itself (§3 step 11) and the stand-in
  swap avoid this. It applies to the base-list opens, `/dev/null`, `O_PATH`, `O_NOFOLLOW`, `O_TMPFILE`, devices,
  `unlink`, `rename`, `chmod`, `exec`, `chdir`, and a connect that is not promised.
- **A descriptor is a grant.** `fchmod`, `fchown`, `futimens`, `fsetxattr` on a descriptor opened for reading pass
  with no write decision (DEVLOG, P2). `link()` is decided for the new name only (P3). `openat2` with
  `RESOLVE_IN_ROOT` asks about the path as given and opens relative to the directory descriptor (P4). An abstract Unix
  socket name is cut at its first NUL.
- **The program's own `execve` is not decided here**; the `proc::exec` record was decided before the program
  started. Every later `execve` the program makes (a shell starting `cp`) is decided.
- **The environment** is found from the binary's strings. A program that builds a variable name at run time is not
  seen. Only names that the tool's environment has cost a question.
- **Anything in `INTERNAL` is never seen** (§2): the supervisor is not told of it.
- **One call at a time, one question at a time.** Without a window a write is done before the next call is asked
  about (§3: `data.txt` became `Xello` before the delete was refused). Windows reduce this only for the promised
  calls.
- **Time.** `timeout` counts the program's time, not the time `decide` takes. A timeout kills the program;
  `Stepped.timed_out` is set and `returncode` is `None`. Standard output and error are collected whole, in memory.
- **`prctl(PR_SET_DUMPABLE, 0)`:** the supervisor then cannot read the program's memory and never answers; the call
  hangs until the timeout (3600 s by default) (DEVLOG, P7).
- **Not built:** warm runs of an already-approved program under Landlock without stepping, and the fall back to
  stepping (DEVLOG, "Plan items not built"). The base lists are Python tuples, not Cedar permits.

**Stand-ins**

- A stand-in is made only for a read-only open of a regular file that exists. A file that does not exist is decided at
  the open, and fails with `ENOENT` when performed.
- An `fstat` or an `mmap` counts as a use and is asked as a `file::read`.

**Windows**

- **A promise is an assumed success** (§5.5). The failure is found at the end of the window; the program has
  already run on; it is killed; the tool sees `-9`; what the program printed before is kept.
- Promises are only for opens for writing (with the rule for existing files, §5.1) and for stream and datagram
  sockets. A socket of another kind (`raw`, `packet`, `netlink`) or with another protocol is decided and made at the
  hold. `delete`, `rename`, `mkdir` and `exec` have no promise: they end the window (and join it as its last
  record), they are not kept.
- A promised `connect` is answered `0` at once, never `EINPROGRESS` (DEVLOG, Phase C limit).
- A window is per process: a `fork` ends it first, so a child never holds promised descriptors.
- `window_bytes` is checked only at held calls and only when a new promise is made. A program that only writes to a
  promised socket grows the supervisor's memory until its next held call or the timeout (DEVLOG, Phase C limit).
- With windows on, every program's `fcntl`, `ioctl`, `dup*`, `poll` and `recv*` calls go through the supervisor even
  when nothing is promised: a speed cost (DEVLOG, Phase C limit).
- A promised file is never written when the program's last thread ends with `SYS_exit` or the program dies by a
  signal, because `WINDOW_END` holds `exit_group` only; no report (DEVLOG, P5). `pwrite` on an `O_APPEND` promise is
  replayed with a hole of NUL bytes (P6).
- A thread that goes on writing while a window is decided makes the window refused (§5.3 step 6): safe, but the
  program is then killed.
- Windows revise decision 12 for programs, inside one window: with source, the engine looks ahead by reading code and
  performs each write at its own line; without source the only way to look ahead is to let the program run on, so a
  write waits unperformed until the window ends. The moment the program needs a reply or a row count, the held calls
  are performed for real first ([loop.md](loop.md) §10).

## 9. Where the transcripts came from

The scripts that produced them are in the session scratchpad (temporary), in
`/tmp/claude-6883905/s/238770695181/scratchpad/d2/`: `held_trace.py` (wraps the supervisor's handler and its answer
functions to print each held call, without changing the code), `run_reader.py`, `run_copy.py`, `run_rw.py`,
`run_rw_engine.py`, `run_copy_engine.py`, `run_copy_forbid.py`, `run_pump.py`, `run_fail.py`, `run_sh.py`,
`run_env.py`, `run_unk.py`, `run_notstepped.py`. The tests that cover each part are in
[tests/test_programs.py](../tests/test_programs.py) (stepping, stand-ins, tables, E2b) and
[tests/test_windows.py](../tests/test_windows.py) (windows, `PumpClient`, failed promises, `InPlaceWrite`).
