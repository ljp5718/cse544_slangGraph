"""The system-call tables of the program stepper (Linux x86_64): which calls are held, and which pass.

Specification: docs/loop.md §10 and docs/kernel-boundary.md §4. `programs.py` builds the seccomp filter from
these tables and decodes each held call with them. Nothing here touches the system.

Three groups, and a rule for the rest:

- `INTERNAL`: allowed, never held. A call that names nothing outside the process: memory, clocks, signals,
  futexes, process control, and any call on a descriptor the program already has (`write`, `close`, `dup`,
  `fcntl`, `ioctl`, `accept`, `recv*`, ...). A descriptor is a grant: what it reaches was decided when it
  was made.
- `WATCH`: held, and decoded into one or two records. A call that names a path, an address, a program or
  another process.
- `FD_USE`: held only to find out whether the descriptor is a stand-in (loop.md §10). It is allowed outright
  when stand-ins are off. A call on any other descriptor continues at once.
- Every call in none of the three is held and decided as `unknown::call`, named by the call: the
  conservative default (decision 16). A question rather than a silent refusal.

Placed by judgement, not by rule (each is a limit the reviewer should see):

- `ioctl`, `fcntl`, `fchmod`, `fchown`, `ftruncate`, `fallocate`, `f*xattr`: calls on a descriptor the program
  has are internal, although some ioctls are strong (`TIOCSTI`). The grant is the descriptor.
- `send*` is held and decoded: a call that carries an address names it. With no address it continues.
- `kill` and the calls that take a process number are held, and continue when the number is the program's own
  (`SELF_PID`): `abort` and `raise` signal themselves.
- `sync`, `getrandom`, `memfd_create`, `prctl`, `personality` and the `sched_*` calls without a process
  number name nothing outside: internal.
- `socketpair`, `pipe*`, `eventfd*`, `timerfd*`, `epoll*`, `inotify_init*`, `signalfd*` make descriptors that
  only reach the process itself: internal. `socket` is held (it makes a handle to the outside).
- `setuid` and the other credential calls, `io_uring_*`, `seccomp`, `bpf`, `unshare`, `setns`, `mount`-like
  calls, SysV IPC, `process_vm_*`, `pidfd_*`, `capget` and everything newer than the table: held, decided as
  `unknown::call`.
"""

from __future__ import annotations

from typing import NamedTuple

__all__ = [
    "NAMES",
    "NUMBERS",
    "Watch",
    "WATCH",
    "INTERNAL",
    "FD_USE",
    "SELF_PID",
    "BASE_READS",
    "BASE_STATS",
    "BASE_ENV",
    "WINDOW_END",
    "WINDOW_WAIT",
    "WINDOW_FD",
    "WINDOW_HELD",
    "name_of",
    "allowed_numbers",
    "problems",
]

_TABLE = """
0 read 1 write 2 open 3 close 4 stat 5 fstat 6 lstat 7 poll 8 lseek 9 mmap 10 mprotect 11
munmap 12 brk 13 rt_sigaction 14 rt_sigprocmask 15 rt_sigreturn 16 ioctl 17 pread64 18 pwrite64
19 readv 20 writev 21 access 22 pipe 23 select 24 sched_yield 25 mremap 26 msync 27 mincore 28
madvise 29 shmget 30 shmat 31 shmctl 32 dup 33 dup2 34 pause 35 nanosleep 36 getitimer 37 alarm
38 setitimer 39 getpid 40 sendfile 41 socket 42 connect 43 accept 44 sendto 45 recvfrom 46
sendmsg 47 recvmsg 48 shutdown 49 bind 50 listen 51 getsockname 52 getpeername 53 socketpair 54
setsockopt 55 getsockopt 56 clone 57 fork 58 vfork 59 execve 60 exit 61 wait4 62 kill 63 uname
64 semget 65 semop 66 semctl 67 shmdt 68 msgget 69 msgsnd 70 msgrcv 71 msgctl 72 fcntl 73 flock
74 fsync 75 fdatasync 76 truncate 77 ftruncate 78 getdents 79 getcwd 80 chdir 81 fchdir 82
rename 83 mkdir 84 rmdir 85 creat 86 link 87 unlink 88 symlink 89 readlink 90 chmod 91 fchmod
92 chown 93 fchown 94 lchown 95 umask 96 gettimeofday 97 getrlimit 98 getrusage 99 sysinfo 100
times 101 ptrace 102 getuid 103 syslog 104 getgid 105 setuid 106 setgid 107 geteuid 108 getegid
109 setpgid 110 getppid 111 getpgrp 112 setsid 113 setreuid 114 setregid 115 getgroups 116
setgroups 117 setresuid 118 getresuid 119 setresgid 120 getresgid 121 getpgid 122 setfsuid 123
setfsgid 124 getsid 125 capget 126 capset 127 rt_sigpending 128 rt_sigtimedwait 129
rt_sigqueueinfo 130 rt_sigsuspend 131 sigaltstack 132 utime 133 mknod 134 uselib 135
personality 136 ustat 137 statfs 138 fstatfs 139 sysfs 140 getpriority 141 setpriority 142
sched_setparam 143 sched_getparam 144 sched_setscheduler 145 sched_getscheduler 146
sched_get_priority_max 147 sched_get_priority_min 148 sched_rr_get_interval 149 mlock 150
munlock 151 mlockall 152 munlockall 153 vhangup 154 modify_ldt 155 pivot_root 156 _sysctl 157
prctl 158 arch_prctl 159 adjtimex 160 setrlimit 161 chroot 162 sync 163 acct 164 settimeofday
165 mount 166 umount2 167 swapon 168 swapoff 169 reboot 170 sethostname 171 setdomainname 172
iopl 173 ioperm 174 create_module 175 init_module 176 delete_module 177 get_kernel_syms 178
query_module 179 quotactl 180 nfsservctl 181 getpmsg 182 putpmsg 183 afs_syscall 184 tuxcall
185 security 186 gettid 187 readahead 188 setxattr 189 lsetxattr 190 fsetxattr 191 getxattr 192
lgetxattr 193 fgetxattr 194 listxattr 195 llistxattr 196 flistxattr 197 removexattr 198
lremovexattr 199 fremovexattr 200 tkill 201 time 202 futex 203 sched_setaffinity 204
sched_getaffinity 205 set_thread_area 206 io_setup 207 io_destroy 208 io_getevents 209
io_submit 210 io_cancel 211 get_thread_area 212 lookup_dcookie 213 epoll_create 214
epoll_ctl_old 215 epoll_wait_old 216 remap_file_pages 217 getdents64 218 set_tid_address 219
restart_syscall 220 semtimedop 221 fadvise64 222 timer_create 223 timer_settime 224
timer_gettime 225 timer_getoverrun 226 timer_delete 227 clock_settime 228 clock_gettime 229
clock_getres 230 clock_nanosleep 231 exit_group 232 epoll_wait 233 epoll_ctl 234 tgkill 235
utimes 236 vserver 237 mbind 238 set_mempolicy 239 get_mempolicy 240 mq_open 241 mq_unlink 242
mq_timedsend 243 mq_timedreceive 244 mq_notify 245 mq_getsetattr 246 kexec_load 247 waitid 248
add_key 249 request_key 250 keyctl 251 ioprio_set 252 ioprio_get 253 inotify_init 254
inotify_add_watch 255 inotify_rm_watch 256 migrate_pages 257 openat 258 mkdirat 259 mknodat 260
fchownat 261 futimesat 262 newfstatat 263 unlinkat 264 renameat 265 linkat 266 symlinkat 267
readlinkat 268 fchmodat 269 faccessat 270 pselect6 271 ppoll 272 unshare 273 set_robust_list
274 get_robust_list 275 splice 276 tee 277 sync_file_range 278 vmsplice 279 move_pages 280
utimensat 281 epoll_pwait 282 signalfd 283 timerfd_create 284 eventfd 285 fallocate 286
timerfd_settime 287 timerfd_gettime 288 accept4 289 signalfd4 290 eventfd2 291 epoll_create1
292 dup3 293 pipe2 294 inotify_init1 295 preadv 296 pwritev 297 rt_tgsigqueueinfo 298
perf_event_open 299 recvmmsg 300 fanotify_init 301 fanotify_mark 302 prlimit64 303
name_to_handle_at 304 open_by_handle_at 305 clock_adjtime 306 syncfs 307 sendmmsg 308 setns 309
getcpu 310 process_vm_readv 311 process_vm_writev 312 kcmp 313 finit_module 314 sched_setattr
315 sched_getattr 316 renameat2 317 seccomp 318 getrandom 319 memfd_create 320 kexec_file_load
321 bpf 322 execveat 323 userfaultfd 324 membarrier 325 mlock2 326 copy_file_range 327 preadv2
328 pwritev2 329 pkey_mprotect 330 pkey_alloc 331 pkey_free 332 statx 333 io_pgetevents 334
rseq 424 pidfd_send_signal 425 io_uring_setup 426 io_uring_enter 427 io_uring_register 428
open_tree 429 move_mount 430 fsopen 431 fsconfig 432 fsmount 433 fspick 434 pidfd_open 435
clone3 436 close_range 437 openat2 438 pidfd_getfd 439 faccessat2 440 process_madvise 441
epoll_pwait2 442 mount_setattr 443 quotactl_fd 444 landlock_create_ruleset 445
landlock_add_rule 446 landlock_restrict_self 447 memfd_secret 448 process_mrelease 449
futex_waitv 450 set_mempolicy_home_node 451 cachestat 452 fchmodat2 453 map_shadow_stack 454
futex_wake 455 futex_wait 456 futex_requeue 457 statmount 458 listmount 459 lsm_get_self_attr
460 lsm_set_self_attr 461 lsm_list_modules
"""

#: x86_64 system call number -> name (from `asm/unistd_64.h`, Linux 6.x; newer numbers get `syscall_<n>`).
_WORDS = _TABLE.split()
NAMES: dict[int, str] = {int(n): name for n, name in zip(_WORDS[::2], _WORDS[1::2])}
NUMBERS: dict[str, int] = {name: number for number, name in NAMES.items()}


def name_of(number: int) -> str:
    """The name of a system call number as the kernel gives it in the notification (x32 calls have bit 30 set)."""
    if number in NAMES:
        return NAMES[number]
    if number & 0x40000000:
        return f"x32_syscall_{number & ~0x40000000}"
    return f"syscall_{number}"


class Watch(NamedTuple):
    """How a held call is decoded. Argument fields are indexes into the call's six arguments.

    `kind`: `open`, `stat`, `write`, `delete`, `rename`, `connect`, `bind`, `sendto`, `sendmsg`, `sendmmsg`,
    `exec`, `socket`, `pid`, `unknown`. `follow` is False when the last part of the path is not followed
    (`lstat`, `unlink`, the new name of a `link`). `flags` is where `AT_*` flags are (`AT_SYMLINK_NOFOLLOW`,
    `AT_EMPTY_PATH`). `dirfd2`/`path2` are the second path (`rename`).
    """

    kind: str
    path: int | None = None
    dirfd: int | None = None
    flags: int | None = None
    follow: bool = True
    path2: int | None = None
    dirfd2: int | None = None


WATCH: dict[str, Watch] = {
    # ---- open: `file::read`, `file::write` or `file::list`, by the flags
    "open": Watch("open", path=0, flags=1),
    "openat": Watch("open", dirfd=0, path=1, flags=2),
    "openat2": Watch("open", dirfd=0, path=1, flags=2),  # `flags` points at `struct open_how`
    "creat": Watch("open", path=0),
    # ---- look at a path: `file::stat`
    "stat": Watch("stat", path=0),
    "lstat": Watch("stat", path=0, follow=False),
    "newfstatat": Watch("stat", dirfd=0, path=1, flags=3),
    "statx": Watch("stat", dirfd=0, path=1, flags=2),
    "access": Watch("stat", path=0),
    "faccessat": Watch("stat", dirfd=0, path=1),
    "faccessat2": Watch("stat", dirfd=0, path=1, flags=3),
    "readlink": Watch("stat", path=0, follow=False),
    "readlinkat": Watch("stat", dirfd=0, path=1, follow=False),
    "statfs": Watch("stat", path=0),
    "getxattr": Watch("stat", path=0),
    "lgetxattr": Watch("stat", path=0, follow=False),
    "listxattr": Watch("stat", path=0),
    "llistxattr": Watch("stat", path=0, follow=False),
    "chdir": Watch("stat", path=0),
    # ---- change a path: `file::write`
    "truncate": Watch("write", path=0),
    "chmod": Watch("write", path=0),
    "fchmodat": Watch("write", dirfd=0, path=1),
    "fchmodat2": Watch("write", dirfd=0, path=1, flags=3),
    "chown": Watch("write", path=0),
    "lchown": Watch("write", path=0, follow=False),
    "fchownat": Watch("write", dirfd=0, path=1, flags=4),
    "mkdir": Watch("write", path=0, follow=False),
    "mkdirat": Watch("write", dirfd=0, path=1, follow=False),
    "mknod": Watch("write", path=0, follow=False),
    "mknodat": Watch("write", dirfd=0, path=1, follow=False),
    "link": Watch("write", path=1, follow=False),  # the new name; the old one is only named
    "linkat": Watch("write", dirfd=2, path=3, follow=False),
    "symlink": Watch("write", path=1, follow=False),  # the link; its target is text
    "symlinkat": Watch("write", dirfd=1, path=2, follow=False),
    "utime": Watch("write", path=0),
    "utimes": Watch("write", path=0),
    "futimesat": Watch("write", dirfd=0, path=1),  # a null path means the descriptor: continues
    "utimensat": Watch("write", dirfd=0, path=1, flags=3),
    "setxattr": Watch("write", path=0),
    "lsetxattr": Watch("write", path=0, follow=False),
    "removexattr": Watch("write", path=0),
    "lremovexattr": Watch("write", path=0, follow=False),
    # ---- remove: `file::delete`
    "unlink": Watch("delete", path=0, follow=False),
    "unlinkat": Watch("delete", dirfd=0, path=1, follow=False, flags=2),
    "rmdir": Watch("delete", path=0, follow=False),
    # ---- rename: `file::delete` of the old name, `file::write` of the new one
    "rename": Watch("rename", path=0, path2=1, follow=False),
    "renameat": Watch("rename", dirfd=0, path=1, dirfd2=2, path2=3, follow=False),
    "renameat2": Watch("rename", dirfd=0, path=1, dirfd2=2, path2=3, follow=False),
    # ---- addresses: `net::connect`, `net::listen`, `net::send`; `socket::create`
    "socket": Watch("socket"),
    "connect": Watch("connect", path=1),  # `path` is the address argument; the length follows it
    "bind": Watch("bind", path=1),
    "sendto": Watch("sendto", path=4),
    "sendmsg": Watch("sendmsg", path=1),
    "sendmmsg": Watch("sendmmsg", path=1),
    # ---- programs: `proc::exec`
    "execve": Watch("exec", path=0),
    "execveat": Watch("exec", dirfd=0, path=1, flags=4),
    # ---- other processes: `unknown::call`, unless the target is the program itself (`SELF_PID`)
    "kill": Watch("pid"),
    "tkill": Watch("pid"),
    "tgkill": Watch("pid"),
    "rt_sigqueueinfo": Watch("pid"),
    "rt_tgsigqueueinfo": Watch("pid"),
    "getpgid": Watch("pid"),
    "setpgid": Watch("pid"),
    "getsid": Watch("pid"),
    "sched_getaffinity": Watch("pid"),
    "sched_setaffinity": Watch("pid"),
    "sched_getparam": Watch("pid"),
    "sched_setparam": Watch("pid"),
    "sched_getscheduler": Watch("pid"),
    "sched_setscheduler": Watch("pid"),
    "sched_rr_get_interval": Watch("pid"),
    "sched_getattr": Watch("pid"),
    "sched_setattr": Watch("pid"),
    "prlimit64": Watch("pid"),
    "get_robust_list": Watch("pid"),
    "ptrace": Watch("unknown"),
    # ---- a path the call names but no action fits: `unknown::call`, with the path as context
    "chroot": Watch("unknown", path=0),
    "pivot_root": Watch("unknown", path=0),
    "mount": Watch("unknown", path=1),
    "umount2": Watch("unknown", path=0),
    "inotify_add_watch": Watch("unknown", path=1),
}

#: Which argument holds the process number of a `pid` call. A number that is 0 (except for `kill` and
#: `rt_sigqueueinfo`, where 0 is the process group), the program's own process id or its own thread id
#: names the program itself, and the call continues with no record.
SELF_PID: dict[str, int] = {
    "kill": 0,
    "tkill": 0,
    "tgkill": 0,
    "rt_sigqueueinfo": 0,
    "rt_tgsigqueueinfo": 0,
    "getpgid": 0,
    "setpgid": 0,
    "getsid": 0,
    "sched_getaffinity": 0,
    "sched_setaffinity": 0,
    "sched_getparam": 0,
    "sched_setparam": 0,
    "sched_getscheduler": 0,
    "sched_setscheduler": 0,
    "sched_rr_get_interval": 0,
    "sched_getattr": 0,
    "sched_setattr": 0,
    "prlimit64": 0,
    "get_robust_list": 0,
}

#: Calls held only to see whether the descriptor is a stand-in: name -> the argument that holds the descriptor.
#: `mmap` is held only when it is not anonymous (the filter tests `MAP_ANONYMOUS`).
FD_USE: dict[str, int] = {
    "read": 0,
    "pread64": 0,
    "readv": 0,
    "preadv": 0,
    "preadv2": 0,
    "fstat": 0,
    "lseek": 0,
    "mmap": 4,
    "sendfile": 1,
    "copy_file_range": 0,
    "splice": 0,
}

#: Calls held only while windows are on (loop.md §10, decision 36). Each is also in `INTERNAL`, which is what it is with
#: windows off. A held call here is decoded by `programs.py` against the window of the calling process; none is a record.
#: `WINDOW_END`: a process that forks, or exits, ends its window (the child would hold copies of the promised
#: descriptors, and an exiting process must have its promises performed), then the call goes on.
WINDOW_END: frozenset[str] = frozenset("fork vfork clone clone3 exit_group".split())
#: Calls that wait: a program that waits while its window holds a promised socket may be waiting for the reply, so the
#: window ends (without looking at which descriptors are waited on).
WINDOW_WAIT: frozenset[str] = frozenset("poll ppoll select pselect6 epoll_wait epoll_pwait epoll_pwait2".split())
#: Calls on one descriptor, name -> the argument that holds it. On a promised descriptor each ends the window (a write
#: or a send, and `close`, do not: they are not held). `setsockopt` is the one call that is kept and replayed.
WINDOW_FD: dict[str, int] = {
    "fsync": 0, "fdatasync": 0, "ftruncate": 0, "fallocate": 0, "fchmod": 0, "fchown": 0, "flock": 0, "fcntl": 0,
    "ioctl": 0, "fadvise64": 0, "readahead": 0, "sync_file_range": 0, "fstatfs": 0, "fgetxattr": 0, "fsetxattr": 0,
    "flistxattr": 0, "fremovexattr": 0, "getsockname": 0, "getpeername": 0, "getsockopt": 0, "shutdown": 0,
    "listen": 0, "accept": 0, "accept4": 0, "recvfrom": 0, "recvmsg": 0, "recvmmsg": 0, "dup": 0, "dup2": 0,
    "dup3": 0, "epoll_ctl": 2,
}  # fmt: skip
WINDOW_HELD: frozenset[str] = frozenset(WINDOW_END | WINDOW_WAIT | set(WINDOW_FD) | {"setsockopt"})

INTERNAL: frozenset[str] = frozenset(
    """
    brk munmap mprotect mremap msync mincore madvise mlock mlock2 munlock mlockall munlockall mbind
    set_mempolicy get_mempolicy remap_file_pages pkey_mprotect pkey_alloc pkey_free membarrier memfd_create
    memfd_secret cachestat
    fork vfork clone clone3 exit exit_group wait4 waitid getpid getppid gettid getpgrp setsid getuid geteuid
    getgid getegid getresuid getresgid getgroups umask uname sysinfo getrlimit setrlimit getrusage times
    personality prctl arch_prctl set_tid_address set_robust_list rseq futex futex_waitv futex_wake futex_wait
    futex_requeue sched_yield sched_get_priority_max sched_get_priority_min getcpu set_thread_area
    get_thread_area modify_ldt restart_syscall getrandom
    gettimeofday time clock_gettime clock_getres clock_nanosleep nanosleep getitimer setitimer alarm
    timer_create timer_settime timer_gettime timer_getoverrun timer_delete timerfd_create timerfd_settime
    timerfd_gettime
    rt_sigaction rt_sigprocmask rt_sigreturn rt_sigpending rt_sigtimedwait rt_sigsuspend sigaltstack pause
    signalfd signalfd4
    write writev pwrite64 pwritev pwritev2 close close_range dup dup2 dup3 pipe pipe2 fcntl ioctl flock fsync
    fdatasync syncfs sync sync_file_range fallocate ftruncate fchmod fchown fchdir getdents getdents64 getcwd
    fstatfs fgetxattr fsetxattr flistxattr fremovexattr fadvise64 readahead eventfd eventfd2 epoll_create
    epoll_create1 epoll_ctl epoll_wait epoll_pwait epoll_pwait2 poll ppoll select pselect6 inotify_init
    inotify_init1 inotify_rm_watch tee vmsplice io_setup io_destroy io_getevents io_submit io_cancel
    io_pgetevents
    socketpair listen accept accept4 shutdown getsockname getpeername setsockopt getsockopt recvfrom recvmsg
    recvmmsg
    """.split()
)

#: Read-only paths that are never asked about: what the loader and the C library read before `main`.
#: A name ending in `/` is a folder (everything under it); any other is that one path. Matched on the path
#: with symlinks resolved, so `/lib/...` and `/usr/lib/...` are one. Short on purpose: every entry is a
#: standing permit for every program. `/proc/filesystems`, `/sys/fs/selinux/`, `/selinux` and
#: `/etc/selinux/config` are what `libselinux` looks at when it starts (`ls` links it).
BASE_READS: tuple[str, ...] = (
    "/etc/ld.so.cache",
    "/etc/ld.so.preload",
    "/lib/x86_64-linux-gnu/",
    "/lib64/",
    "/usr/lib/x86_64-linux-gnu/",
    "/usr/lib/locale/",
    "/usr/share/locale/",
    "/proc/filesystems",
    "/sys/fs/selinux/",
    "/selinux",
    "/etc/selinux/config",
)


#: A `stat` (not an open, not a read) of anything under these folders is never asked about: a shell looks for a program
#: in every folder of `PATH` before it starts it, and which system programs exist is not a secret. Held calls of the
#: kind `stat` only (`stat`, `lstat`, `access`, `readlink`...); an open or a read of these paths is decided as usual.
#: Every entry is a folder (everything under it), matched on the path with symlinks resolved, and listed in
#: `Stepped.base` when it was used. `/usr/local/sbin/` is here because it is first in the usual `PATH`.
BASE_STATS: tuple[str, ...] = (
    "/usr/bin/",
    "/bin/",
    "/usr/sbin/",
    "/sbin/",
    "/usr/local/bin/",
    "/usr/local/sbin/",
)

#: The environment variables a stepped program is given as they are, with no record: the locale and the terminal,
#: and `PATH` (a shell cannot find a program without it; Python read it first, see `catalog._program_accesses`).
#: Every other variable the program could read is an `env::read` record, decided before the program starts, and
#: passed only when it was approved (DESIGN.md decision 7).
BASE_ENV: tuple[str, ...] = ("PATH", "LANG", "LC_ALL", "LC_CTYPE", "LC_MESSAGES", "TZ", "TERM")


def allowed_numbers(*, standins: bool, windows: bool = False) -> list[int]:
    """The system call numbers the filter lets through. `mmap` is not here: the filter tests it by its flags.

    With `windows`, the calls of `WINDOW_HELD` are held, and so are those of `FD_USE` (a promised descriptor is
    found by the same check as a stand-in)."""
    names = set(INTERNAL)
    if windows:
        names -= WINDOW_HELD
    if not (standins or windows):
        names |= set(FD_USE)
    names.discard("mmap")
    return sorted(NUMBERS[n] for n in names)


def problems() -> list[str]:
    """Faults in the tables themselves (the tests expect none): a name that is no system call, or in two groups."""
    found: list[str] = []
    groups = {"INTERNAL": set(INTERNAL), "WATCH": set(WATCH), "FD_USE": set(FD_USE)}
    for group, names in groups.items():
        found += [f"{group}: {n} is not a system call" for n in sorted(names) if n not in NUMBERS]
    for a in groups:
        for b in groups:
            if a < b:
                found += [f"{n} is in {a} and {b}" for n in sorted(groups[a] & groups[b])]
    found += [f"WINDOW_HELD: {n} is not in INTERNAL" for n in sorted(WINDOW_HELD - INTERNAL)]
    found += [f"WINDOW_FD: {n} is not a system call" for n in sorted(WINDOW_FD) if n not in NUMBERS]
    found += [f"SELF_PID: {n} is not a pid call" for n in SELF_PID if WATCH.get(n, Watch("")).kind != "pid"]
    found += [f"WATCH pid call {n} has no SELF_PID entry" for n, w in WATCH.items() if w.kind == "pid" and n not in SELF_PID]
    return found
