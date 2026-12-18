# The vocabulary and the analyzer's values

Files: [vocab.py](../vocab.py) (165 lines) and [values.py](../values.py) (115 lines).
Naming is tested in [tests/test_vocab.py](../tests/test_vocab.py). The rest is
tested through the analyzer, the monitor and the generated classes ([tests](../tests/)).

These two small files are the shared words of the package. Everything else
uses them: the analyzer, the run-time monitor ([monitor.md](monitor.md)) and
the generated slangGraph classes.

- `vocab.py` answers: what counts as a resource, and what is it called?
- `values.py` answers: while the analyzer walks a tool's code without running it,
  what does it hold in each variable?

## 1. What they are for, and where they sit

One tool call goes through four steps ([DESIGN.md](../DESIGN.md) section 3):
analyse, decide, declare, run. These files serve three of them.

| Step | Who uses `vocab.py` | Who uses `values.py` |
| --- | --- | --- |
| 1. analyse (the analyzer, [specialize.py](../specialize.py)) | names each access with `normalize_object` ([specialize.py:1136](../specialize.py#L1136)); skips `INTERNAL_DEVICES` ([specialize.py:1142](../specialize.py#L1142)); marks `CODE_CLASSES` as code ([specialize.py:2071](../specialize.py#L2071)) | every expression the analyzer evaluates is a `Known` or an `Unknown` |
| 3. declare ([runtime_classes.py](../runtime_classes.py)) | writes one slangGraph `class` block per entry of `VOCAB` (`class_declaration`, [runtime_classes.py:34](../runtime_classes.py#L34)) | no |
| the optional failure analysis ([monitor.py](../monitor.py)) | `Op` and `normalize_object` name every event | no |

So the one rule "an object has one canonical name, produced by one function"
is what lets a plan line (`file::read /data/a.txt`), a Cedar grant and a
run-time event be compared with `==`.

## 2. Words used on this page

| Term | Meaning |
| --- | --- |
| Resource class | A kind of resource. There are six (section 3). |
| Operation | What is done to a resource: `read`, `write`, `connect`, ... Each class has its own short list. |
| Object | The particular thing: one path, one variable, one address. |
| Canonical name | The one agreed spelling of an object, so that two ways of writing the same thing compare equal. |
| Symlink | A file that is a pointer to another path. "Resolving" it replaces it with the real path it points to. |
| Normalizer | A function that turns whatever the tool passed (a string, bytes, a tuple, a URL) into the canonical name. Here it is `normalize_object`. |
| Abstract value | A stand-in for a real value. The analyzer never runs the tool; it carries `Known` and `Unknown` values through the code. |
| Origin | Where a value came from: an argument of the call, or the content of a resource (section 7). |
| Pivot, blind | A pivot is an access whose result decides a later name or branch. A blind access has a name that is not known yet, because it waits on a pivot ([DESIGN.md](../DESIGN.md) section 2). |
| Opaque, code class | An access to code: a program or `eval`. What that code touches is not visible in the tool's source. |

[DESIGN.md](../DESIGN.md) section 2.1 proposes new terms (principal, action,
resource, context). They are not adopted. In those terms an `Op` is the
(action, resource) pair: `cls::op` is the action and `obj` is the resource.

## 3. The vocabulary ([vocab.py](../vocab.py))

### 3.1 The six classes

`VOCAB` ([vocab.py:29](../vocab.py#L29)) maps each class name to a `ClassSpec`
([vocab.py:18](../vocab.py#L18)).

| Class | Operations | Object | Read-only operations | Defined at |
| --- | --- | --- | --- | --- |
| `file` | `read`, `write`, `delete`, `list`, `stat` | a path | `read`, `list`, `stat` | [vocab.py:32](../vocab.py#L32) |
| `env` | `read`, `write` | a variable name | `read` | [vocab.py:39](../vocab.py#L39) |
| `net` | `connect`, `listen` | `host:port` | none | [vocab.py:46](../vocab.py#L46) |
| `proc` | `exec` | a program | none | [vocab.py:53](../vocab.py#L53) |
| `db` | `open` | a SQLite database | none | [vocab.py:60](../vocab.py#L60) |
| `code` | `exec` | code that exists only at run time | none | [vocab.py:67](../vocab.py#L67) |

`ClassSpec` also has `doc` (a sentence) and `read_only` (the operations that do
not change anything). I searched the package for uses of `read_only` and `doc`
and found none outside `vocab.py`. They are documentation today.
`runtime_classes.py` uses `name`, `operations` and `object_kind` only
([runtime_classes.py:36-41](../runtime_classes.py#L36)).

Only these six classes exist. A thing that fits none of them is not a resource
as far as unfurl is concerned. DESIGN.md section 4.0 says this must change
("an unknown class is never a reason to allow") and section 10 proposes
discovering classes on the go. Neither is built.

### 3.2 `Op`: one operation on one object

`Op(cls, op, obj)` ([vocab.py:89](../vocab.py#L89)) is a frozen dataclass: it
cannot be changed and can be a dictionary key or a set member. It sorts, and
it prints as `cls::op obj`.

```
>>> print(Op("file", "read", "/a/b"))
file::read /a/b
>>> repr(Op("file", "read", "/a/b"))
"Op(cls='file', op='read', obj='/a/b')"
```

Creating an `Op` checks the class and the operation
([vocab.py:97](../vocab.py#L97)), and nothing else. It does not check the
object. Two checks I ran:

```
Op("file", "exec", "/x")   -> ValueError: class 'file' has no operation 'exec'
Op("socket", "read", "/x") -> ValueError: unknown resource class: 'socket'
```

Because the object is not checked, the monitor can build `Op("proc", "exec", "<fork>")`
and similar pseudo-objects ([monitor.py:376](../monitor.py#L376)). A real
`normalize_object` would never return those.

### 3.3 `normalize_object`: how each class names its objects

`normalize_object(cls, raw)` ([vocab.py:119](../vocab.py#L119)) takes the value
the tool passed and returns the canonical name, or raises `ValueError` if that
value cannot name an object of the class. The analyzer treats the
`ValueError` as "cannot name the object" and records a note on the access
([specialize.py:1135-1138](../specialize.py#L1135)). The monitor treats it as
"record, do not enforce" ([monitor.py:419-422](../monitor.py#L419)).

The rules:

| Class | Rule | Line |
| --- | --- | --- |
| `file` | take text or bytes or a path object; refuse an integer (a file descriptor), `None` and the empty string; then call `os.path.realpath(text)`, which makes the path absolute against the current folder and resolves symlinks, applying each `..` after the link before it, as the kernel does | [vocab.py:131-139](../vocab.py#L131) |
| `db` | the same as `file`, except that `:memory:` stays `:memory:` | [vocab.py:132-133](../vocab.py#L132) |
| `env` | must be a non-empty `str`; returned unchanged | [vocab.py:140-143](../vocab.py#L140) |
| `net` | a tuple `(host, port, ...)`, a URL with `://`, or the string `host:port`; the host is lower-cased; the port is an integer; a URL without a port takes the default of its scheme (`http` 80, `https` 443, `ftp` 21, `ws` 80, `wss` 443) | [vocab.py:144-153](../vocab.py#L144), [:86](../vocab.py#L86), [:108](../vocab.py#L108) |
| `proc` | a program or the first item of a list; if it has a path separator, resolve it with `os.path.realpath`; if it is a bare name, look it up on the current process's `PATH` and resolve symlinks; if not found, keep the bare name | [vocab.py:154-162](../vocab.py#L154) |
| `code` | `str(raw)`, or `<dynamic>` for an empty or `None` value | [vocab.py:163-164](../vocab.py#L163) |

The file system is asked about symlinks and the current folder, but the file
is not opened.

The `..` rule matters. `os.path.abspath` removes `..` by looking at the text
only. The kernel does not: it follows a symlink first, and `..` then means the
parent of the link's target. Until 2026-12-07 `normalize_object` called
`abspath` first and so named a different file from the one the kernel opened
(V1, fixed). The docstring of `normalize_object` ([vocab.py:122-125](../vocab.py#L122))
now says this.

I ran the function on a folder with a symlink `link` that points to `real`
(`vocab_demo.py`):

```
$ cd cse544_slangGraph   # the repository root
$ PYTHONPATH=workspace .uv-venv/bin/python vocab_demo.py
file   '$D/link/../real/a.txt'                          -> '$D/real/a.txt'
file   '$D/deep/../a.txt'                               -> '$D/real/a.txt'
file   'notes/./x.txt'                                  -> '$D/notes/x.txt'
file   '$D/link/a.txt'                                  -> '$D/real/a.txt'
file   b'/etc/hosts'                                    -> '/etc/hosts'
file   3                                                -> ValueError: a file descriptor or None does not name a file
file   ''                                               -> ValueError: empty path
file   None                                             -> ValueError: a file descriptor or None does not name a file
file   '~/x'                                            -> '$D/~/x'
env    'HOME'                                           -> 'HOME'
env    ''                                               -> ValueError: an environment variable name must be a non-empty string
env    5                                                -> ValueError: an environment variable name must be a non-empty string
env    b'X'                                             -> ValueError: an environment variable name must be a non-empty string
net    ('Example.COM', 443)                             -> 'example.com:443'
net    'https://Example.com/path'                       -> 'example.com:443'
net    'http://example.com:8080/x'                      -> 'example.com:8080'
net    'Example.com:25'                                 -> 'example.com:25'
net    'ftp2://example.com'                             -> ValueError: URL has no port and an unknown scheme: 'ftp2://example.com'
net    'example.com'                                    -> ValueError: cannot read a network endpoint from 'example.com'
net    '[::1]:80'                                       -> ValueError: cannot read a network endpoint from '[::1]:80'
net    ('::1', 80, 0, 0)                                -> '::1:80'
net    'http://[::1]:8080/'                             -> '::1:8080'
proc   'ls'                                             -> '/usr/bin/ls'
proc   'sh'                                             -> '/usr/bin/dash'
proc   ['ls', '-l']                                     -> '/usr/bin/ls'
proc   './tool'                                         -> '$D/tool'
proc   'no-such-program-xyz'                            -> 'no-such-program-xyz'
proc   ''                                               -> ValueError: a program must be a non-empty string or path
db     'data.sqlite'                                    -> '$D/data.sqlite'
db     ':memory:'                                       -> ':memory:'
code   'mod.py'                                         -> 'mod.py'
code   ''                                               -> '<dynamic>'
code   None                                             -> '<dynamic>'
socket 'x'                                              -> ValueError: unknown resource class: 'socket'
```

(The script prints the class, `repr` of the input and `repr` of the output. It
ran in a fresh temporary folder, which is the current folder and which I wrote
as `$D`. I re-aligned the columns and nothing else.)

Things the table shows:

- Two spellings of one file give one name (rows 1 and 4).
- Row 2 is the `..` case: `$D/deep` is a symlink to `$D/real/sub`, so `deep/..` is `$D/real`, as the kernel sees it. The old code returned `$D/a.txt`.
- `~` is not expanded. That matches `open`, which does not expand it either.
- A symlinked program is named by its target: `sh` becomes `/usr/bin/dash`.
  A grant for `/usr/bin/sh` would not match.
- `net` accepts an IPv6 tuple or a URL but not `[::1]:80` as a string. A bare
  host with no port is an error, not a guess.
- A Unix socket is not a `net` name here. The monitor names it `unix:/path`
  itself ([monitor.py:276-284](../monitor.py#L276)).
- `proc` for a bare name depends on the `PATH` of the process doing the
  naming. The analyzer and the monitor run in the same process, so they agree.

### 3.4 `INTERNAL_DEVICES` and `CODE_CLASSES`

`INTERNAL_DEVICES` ([vocab.py:82](../vocab.py#L82)) is a set of
(operation, path) pairs that hold nothing of anyone's:

```
('read', '/dev/null'), ('write', '/dev/null'), ('read', '/dev/urandom'), ('read', '/dev/random')
```

The analyzer drops any access that matches ([specialize.py:1142](../specialize.py#L1142)),
so a plan never lists them. The monitor builds its own read and write
lists from the same set ([monitor.py:144-145](../monitor.py#L144)), so the two
cannot drift (V3, fixed).

`CODE_CLASSES` ([vocab.py:79](../vocab.py#L79)) is `frozenset({'proc', 'code'})`.
An access to one of these classes is marked "opaque" in the walker's node list
([specialize.py:2071](../specialize.py#L2071)), because the program or code it
starts may touch more than the tool's source shows. An in-memory database
(`db :memory:`) is also dropped by the analyzer ([specialize.py:1144](../specialize.py#L1144)),
but that is in `specialize.py`, not here.

## 4. The analyzer's values ([values.py](../values.py))

The analyzer does not run the tool. It walks the code (its abstract syntax
tree, the structure Python parses source into) and keeps, for every variable
and expression, either the real value or a marker that says "not available
yet". Those are the two kinds of value.

| Value | Means | Defined at |
| --- | --- | --- |
| `Known(value, origin, parts)` | the analyzer has the real Python value | [values.py:30](../values.py#L30) |
| `Unknown(deps, why, origin, of, parts)` | the value cannot be had before the call runs | [values.py:47](../values.py#L47) |
| `Handle(node, cls, obj, mode)` | an open resource: the result of `open` or `connect`. It is stored inside a `Known`. | [values.py:72](../values.py#L72) |

`Value` is `Known | Unknown` ([values.py:68](../values.py#L68)). All three
classes are frozen and use `slots` (they cannot change, and they use less memory).

### 4.1 `Known`

A `Known` holds the real value. It exists because the value follows from the
call's arguments, from constants in the code, or from a resource that was
read earlier ("unfurled").

| Field | Meaning |
| --- | --- |
| `value` | the real Python object |
| `origin` | a frozen set saying where the value came from (section 7); empty means the tool's own code |
| `parts` | for a list or tuple written out in the code whose items are all known: one `Value` per item. Excluded from comparison and from `repr`. Any value computed from the list has `parts=None`. |

`repr` shortens long values: `Known('aaaa...)` ([values.py:43](../values.py#L43)).

### 4.2 `Unknown`

| Field | Meaning |
| --- | --- |
| `deps` | the ids of the resource accesses in the plan whose results this value was computed from. These are the reads still to be done ("unfurled"). Empty if the value is unknown for another reason. |
| `why` | a short reason, for people: `.strip()`, `operator`, `Random.choice() is not modelled` |
| `origin` | as for `Known` |
| `of` | the type of the value, when that much is known. Example: a `pathlib.Path` built from an unknown string is `Unknown(of=Path)`, so `.read_text()` on it can still be recognised as a file read. |
| `parts` | the items of a list or tuple when only some are unknown. Excluded from comparison and from `repr`, as for `Known` (since 2026-12-07). |

### 4.3 `Handle`

An open file or connection. `node` is the id of the plan access that opened
it; `cls` and `obj` say what was opened (`obj` is `None` if the name was not
known); `mode` is the text the tool passed, or `""`. A method call on a handle
(`f.read()`) is mapped back to that access instead of being a new resource
([DESIGN.md](../DESIGN.md) section 4.2). A handle is always wrapped in `Known`.

`Handle.mode` is set at [specialize.py:1175](../specialize.py#L1175). I
searched the package and found nothing that reads it (V4).

### 4.4 The helper functions

| Function | Returns | Line |
| --- | --- | --- |
| `is_handle(value)` | true if the value is a `Known` holding a `Handle` | [values.py:81](../values.py#L81) |
| `deps_of(*values)` | the union of the `deps` of the unknowns, plus the node of every handle | [values.py:85](../values.py#L85) |
| `origin_of(*values)` | the union of the origins | [values.py:96](../values.py#L96) |
| `plain(*values)` | true if every value is `Known` and none is a `Handle` | [values.py:104](../values.py#L104) |
| `unknown_from(*values, why, of, parts)` | an `Unknown` whose `deps` and `origin` are the unions of the inputs | [values.py:111](../values.py#L111) |

The rule behind `unknown_from`: if any input is unknown, the result is
unknown, and it waits on everything its inputs waited on. This is how a name
built from a not-yet-read file (`base + suffix`) ends up depending on that
file.

`deps_of` counts a handle as a dependency because using an open resource's
result needs a read of it.

## 5. Worked example: one value of each kind

The tools are in a file (the analyzer reads their source, so they cannot be typed
into an interactive prompt). `plan_of(tool, args, name=...)` from
[tests/walker.py](../tests/walker.py) returns the walker's node list, and
`plan.returned` is the value the tool returns, as the analyzer sees it.
Script `values_demo.py`, tools only:

```python
import pathlib, random
from unfurl.tests.walker import plan_of

def constant():               return "/data/fixed.txt"
def from_arg(name):           return name.upper()
def list_mixed(who):          return ["/bin/echo", who]
def read_name(cfg):
    with open(cfg) as f:
        target = f.read().strip()
    return target
def path_of_unknown(cfg):     return pathlib.Path(open(cfg).read())
def library_unknown():        return random.choice(["a", "b"])
def handle_back(p):           return open(p)
def two_sources(cfg, suffix): return open(cfg).read() + suffix
def branchy(cfg):
    if open(cfg).read() == "a":
        x = "/tmp/a.txt"
    else:
        x = "/tmp/b.txt"
    return x
def cmd(cfg, who):            return ["/bin/echo", open(cfg).read(), who]
```

The rest of the script calls `plan_of` on each tool with
`cfg="/etc/hostname"` (and `name="x.txt"`, `who="alice"`, `suffix=".bak"` where
a tool needs them) and prints the value, its `origin` and, for an `Unknown`, its
`deps`, `why` and `of`. Output, unedited (re-run on 2026-12-10):

```
$ cd cse544_slangGraph   # the repository root
$ PYTHONPATH=workspace .uv-venv/bin/python values_demo.py
constant: Known('/data/fixed.txt')  origin=[]
from_arg: Known('X.TXT')  origin=['arg:name']
list_mixed: Known(['/bin/echo', 'alice'])  origin=['arg:who']
    parts: [("Known('/bin/echo')", []), ("Known('alice')", ['arg:who'])]
read_name: Unknown({1}, .strip())  origin=['arg:cfg']
    deps=[1] why='.strip()' of=None
path_of_unknown: Unknown({1}, pathlib.Path())  origin=['arg:cfg']
    deps=[1] why='pathlib.Path()' of=<class 'pathlib.Path'>
library_unknown: Unknown({}, random.Random.choice() is known only when the tool runs)  origin=['run']
    deps=[] why='random.Random.choice() is known only when the tool runs' of=None
handle_back: Known(Handle(node=1, cls='file', obj='/etc/hostname', mode=''))  origin=['arg:p']
    is_handle: True  deps_of: [1]
two_sources: Unknown({1}, operator)  origin=['arg:cfg', 'arg:suffix']
    deps=[1] why='operator' of=None
branchy: Unknown({1}, differs between branches)  origin=[]
    deps=[1] why='differs between branches' of=None
cmd: Unknown({1}, collection with unknown items)  origin=['arg:cfg', 'arg:who']
    deps=[1] why='collection with unknown items' of=None
    parts: [("Known('/bin/echo')", []), ('Unknown({1}, .read())', ['arg:cfg']), ("Known('alice')", ['arg:who'])]
plain(a): True  plain(a, b): False  deps_of(a, b): {1}
origin_of(a, b): {1, 'arg:a'}  unknown_from(a, b, why='x'): Unknown({1}, x)
```

What each shows:

- `constant`: a value from the tool's own code. Empty origin.
- `from_arg`: computed from an argument, so the origin names that argument.
- `list_mixed`: the whole list has the origin `arg:who`, but `parts` keeps the
  items apart. The program `/bin/echo` came from the tool, only `who` from the
  caller. That is what lets a policy say the program is not caller-controlled
  ([values.py:35-38](../values.py#L35)).
- `read_name`: the file `cfg` is planned as read #1, but its content is not
  known. So the value is `Unknown` with `deps=[1]`. The `1` is the plan's node id.
- `path_of_unknown`: still unknown, but `of=Path` is kept, so a later
  `.read_text()` on it can still be recognised as a file read.
- `library_unknown`: no `deps`. `random.choice` touches nothing, but its value
  exists only when the tool runs (`catalog.RUN_VALUED`), so the origin is
  `run`; the reason is in `why`.
- `handle_back`: a `Known` that holds a `Handle`. `deps_of` of it is `[1]`.
- `two_sources`: the name depends on read #1, and its origin has both arguments.
- `branchy`: the two branches give different strings, and which one runs
  depends on read #1, so the result waits on #1
  ([specialize.py:1635](../specialize.py#L1635)). Its `origin` is empty: a
  branch condition's origin is kept separately (section 7).
- `cmd`: a list with one unknown item. `parts` keeps the known items and the
  unknown one apart.

The last two lines show the helper functions (the printed order of a set can vary between runs) on `a = Known("x", {"arg:a"})`
and `b = Unknown({1}, "demo", {1})`.

## 6. Unfurling: the same value after the file is read

The walker takes `known`, the results of the accesses performed so far, by
`where` ([specialize.py:159](../specialize.py#L159)). With the read's result in
it, the unknown becomes known. The same script, for `read_name` with the
content `b"box\n"` as the result of its read:

```python
S = analyse(read_name, {"cfg": "/etc/hostname"}, {})
known = {S.accesses[0].where: Result(b"box\n")}
v = _Specializer(known=known).run(read_name, {"cfg": "/etc/hostname"}, name="read_name").returned
```

```
after the read: Known('box') origin = {1, 'arg:cfg'}
```

(Until 2026-12-10 the first pipeline did this with `specialize(..., resolved=...)`,
keyed by the read operation; the result was the same.)

The `1` in the origin is the id of the plan node whose content the value was
computed from ([specialize.py:1181](../specialize.py#L1181)). That is the "data"
origin.

## 7. Origins: who chose it

An origin is a frozen set. Its members are:

- `"arg:<name>"`: the value was computed from that argument of the call;
- an integer: the id of a plan node whose content the value was computed from.

An empty origin means the tool's own code. The docstring says this
([values.py:10-14](../values.py#L10)). Checked by running: the integer
appears only after a read has been unfurled (section 6). For an unread
resource the node id is in `deps` and not in `origin` (see `read_name`
above). This is a small imprecision in the docstring, not a bug.

The origin feeds `ResourceNode.source` ([plan.py:85](../plan.py#L85)), which
gives each access one label:

| Label | When |
| --- | --- |
| `tool` | nothing outside the tool's code influenced the object or whether it runs |
| `caller` | an argument names the object or picks the branch |
| `data` | the content of some resource does |

The plan gets the inputs from `named_by=raw.origin | deps` (the name) and
`chosen_by=st.control` (the origins of the conditions that lead to this access)
([specialize.py:1158-1159](../specialize.py#L1158)). A branch condition's
origin goes into `chosen_by`, not into the origin of the values chosen inside
the branch. So `branchy` above returns a value with an empty origin.

A tool with four accesses, planned with `name="/tmp/n.txt"` and
`cfg="/etc/hostname"` (script `tools3.py`):

```
def combo(name, cfg):
    open("/var/log/app.log", "a").close()
    open(name).close()
    open(open(cfg).read().strip()).close()

1 known  file::write /var/log/app.log  | source: tool   | named_by: []
2 known  file::read  /tmp/n.txt        | source: caller | named_by: ['arg:name']
3 pivot  file::read  /etc/hostname     | source: caller | named_by: ['arg:cfg']
4 blind  file::read  None              | source: data   | named_by: ['3', 'arg:cfg']
```

Access 4 is `blind`: its object is `None`, because it is named by the content
of access 3, which is a pivot.

## 8. Known defects and surprises

On 2026-12-07 the lead fixed V1, V3 and V6. They stay in the table, marked
fixed. V2, V4 and V5 are open.

| Id | What | Status | Where now | Evidence |
| --- | --- | --- | --- | --- |
| V1 | `normalize_object("file", ...)` collapsed `..` before it resolved symlinks (`os.path.realpath(os.path.abspath(text))`). For `link/../a.txt`, where `link` points to `deep/sub`, the operating system opens `deep/a.txt` but the function returned `a.txt`. The monitor uses the same function, so a tool allowed to read `a.txt` could read `deep/a.txt` unseen. | **Fixed.** Files, databases and program paths now use `os.path.realpath(text)` alone. | [vocab.py:139](../vocab.py#L139), [:160](../vocab.py#L160) | tests `test_the_name_is_the_file_the_kernel_opens`, `test_the_monitor_refuses_the_file_really_opened`, `test_a_relative_name_uses_the_current_folder` ([test_vocab.py:14-50](../tests/test_vocab.py#L14)). I re-ran my probe: `normalize_object` returns `.../deep/a.txt`, and with only `a.txt` allowed the monitor refuses `file::read .../deep/a.txt`. The table in section 3.3 has a new row for it. |
| V2 | `proc` names a bare program by looking it up on the `PATH` of the process that does the naming, and resolves symlinks, so a grant written for the link name does not match. `sh` is `/usr/bin/dash` here. | **Open.** | [vocab.py:161-162](../vocab.py#L161) | table in section 3.3 |
| V3 | `INTERNAL_DEVICES` was documented as shared with the monitor but only the analyzer used it. | **Fixed.** The monitor builds `_DEV_READ` and `_DEV_WRITE` from it. | [monitor.py:144-145](../monitor.py#L144), [vocab.py:82](../vocab.py#L82) | `grep INTERNAL_DEVICES` finds `vocab.py`, `specialize.py` and `monitor.py`. Test `test_dev_null_write_is_internal` ([test_monitor.py:603](../tests/test_monitor.py#L603)). |
| V4 | `ClassSpec.read_only`, `ClassSpec.doc` and `Handle.mode` are never read. | **Open.** | [vocab.py:25-26](../vocab.py#L25), [values.py:78](../values.py#L78) | grep for `.mode`, `.read_only` and `.doc` over the package finds no reader. `Handle.mode` is stored ([specialize.py:1175](../specialize.py#L1175)) and nothing consults it. I did not re-run the grep after the 2026-12-07 changes. |
| V5 | `net` has no form for a bracketed IPv6 string, and an IPv6 name `::1:80` is ambiguous with an address that happens to end in `:80`. | **Open.** | [vocab.py:148-153](../vocab.py#L148) | table in section 3.3 |
| V6 | `Known.parts` was excluded from equality but `Unknown.parts` was included. | **Fixed.** `Unknown.parts` is `field(default=None, compare=False, repr=False)`. | [values.py:39](../values.py#L39), [:61](../values.py#L61) | re-ran: `Unknown(parts=(1,)) == Unknown(parts=(2,))` is `True`. I did not find a test for it. |

I did not find a case where `values.py` produced a wrong value.

## 9. Tests

`tests/test_vocab.py` ([test_vocab.py](../tests/test_vocab.py), 6 tests, all
pass) covers naming:

| Test class | Covers |
| --- | --- |
| `SymlinkThenDotDotTest` | `link/../a.txt`: the name is the file the kernel opens, the monitor refuses it, a relative name uses the current folder |
| `CompiledFilesOutsideImportsTest` | writing a `.pyc` file yourself is not internal |
| `OtherNamesTest` | the default port of a URL, a program path resolved like a file |

The rest is covered through the other test files:

```
cd cse544_slangGraph   # the repository root
PYTHONPATH=workspace .uv-venv/bin/python -m unittest discover -s workspace/unfurl/tests -t workspace -p 'test_vocab.py'
PYTHONPATH=workspace .uv-venv/bin/python -m unittest discover -s workspace/unfurl/tests -t workspace
```

Closest to the values: `test_specialize.py` (mentions `Known` and `Unknown`
throughout) and `test_runtime_classes.py` (which declares every class of
`VOCAB`). There is no `test_values.py`. The monitor's own tests are
described in [monitor.md](monitor.md) section 7.

## 10. File map

| File | Role |
| --- | --- |
| [vocab.py](../vocab.py) | the six classes, `Op`, `normalize_object`, `endpoint_from_url`, `INTERNAL_DEVICES`, `CODE_CLASSES` |
| [tests/test_vocab.py](../tests/test_vocab.py) | naming tests |
| [values.py](../values.py) | `Known`, `Unknown`, `Handle` and the five helpers |
| [specialize.py](../specialize.py) | the analyzer that creates the values and calls `normalize_object` |
| [plan.py](../plan.py) | `ResourceNode` and `Plan`; `source` and `kind` are computed from origins and deps |
| [runtime_classes.py](../runtime_classes.py) | writes slangGraph class blocks from `VOCAB` |
| [monitor.py](../monitor.py) | names run-time events with `normalize_object` ([monitor.md](monitor.md)) |
| [catalog.py](../catalog.py) | the table of known functions; see [catalogue.md](catalogue.md) |
