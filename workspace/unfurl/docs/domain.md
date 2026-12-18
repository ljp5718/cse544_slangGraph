# Domain classes: how the code finds them and how the decision plane uses them

Status: 2026-12-09. Code: [domain.py](../domain.py) (823 lines), with the uses in [decide.py](../decide.py),
[judge.py](../judge.py), [engine.py](../engine.py), [session.py](../session.py) and
[loop_executor.py](../loop_executor.py). Tests: [tests/test_domain.py](../tests/test_domain.py).

Implements: decisions 11, 15 and 25 of [DESIGN.md](../DESIGN.md) §4.0 and [loop.md](loop.md) §11.
Every output on this page was produced by running the code on 2026-12-09 (example 05's pump, and the
pump simulator for the end-to-end runs). Where the code and [loop.md](loop.md) §11 disagree, §9 says so.

## 1. What a domain class is, and why

The analysis reads a tool's code and finds **basic accesses**: `file::read`, `net::connect`, `net::send` and
so on. They say what the operating system is asked to do. They do not say what the bytes **mean**.

Example 05's pump tool opens a Unix socket and sends one line of JSON. The basic record is
`net::send unix:/tmp/pump.sock`. The same socket can carry `inspect` (harmless) and `calibrate` (changes the
pump). The basic record cannot tell them apart.

A **domain class** is a name for what a handle resolves. The socket is a handle. The pump behind it
resolves device names (`pump-1`) and operations on them (`calibrate`). So the pump is a second kind of
resource, on top of the socket. Decision 15 of DESIGN.md puts it this way: "a resource is a name the tool
needs someone else to resolve"; the pump socket resolves device ids, and that is where a domain class
comes from.

Words used below:

| Word | Meaning |
| --- | --- |
| carrier | the call in the tool's code that sends the message: `connection.sendall(...)`. Its basic record is the **carrier access**. |
| message | the bytes the carrier sends. Here: one JSON object and a newline. |
| domain class | a `DomainClass` ([domain.py:73](../domain.py#L73)): a name (`pump`), its operations, the kind of its object (`device`), and where in the message the operation and the object are |
| domain request | the access that one concrete message makes in domain terms: `pump::calibrate pump-1`. It is a record of the same type as a basic access. |
| lens | what [decide.py](../decide.py) does with a domain class: it looks at each carrier access through the class and, if the message is a request, decides the request as well. The analysis and the execution plane never see a domain class. |
| class block | the text that tells slangGraph (the policy engine of this repository) that a class exists: its name, operations and object kind |
| Cedar | the policy language and the program `cedar`. A `permit` rule says yes to one (who, action, object). A `forbid` rule says no and always wins. |
| manifest | slangGraph's list of what one call needs, one line per access |

```
 the tool's code                                     what the engine makes of it
 ───────────────                                     ───────────────────────────
 control_pump(device_id="pump-1", operation="calibrate", value=2.5)
   └─ adapter.execute(...)
        ├─ if device_id != DEVICE_ID: raise          ┐ checks that identify() reads
        ├─ if operation not in OPERATIONS: raise     ┘ (once per tool, before any call)
        ├─ request = {"device_id": ..., "operation": ..., "value": ...}
        └─ connection.sendall((json.dumps(request) + "\n").encode())
                    │
                    ▼  the analysis (one call, these arguments)
        BASIC RECORD     net::send unix:/tmp/pump.sock
                         context: {"device_id": "pump-1", "operation": "calibrate", "value": 2.5}\n
                    │
                    ▼  domain.request_of(classes, record)     decide.py asks this for every record
        DOMAIN REQUEST   pump::calibrate pump-1               context: value 2.5
                    │
                    ▼  DECISION PLANE: both are decided, one question shows both
        Cedar: permit / forbid / no permit yet  ──► ask the person ──► a permit for each
```

Why it matters: a person asked "may `control_pump` send on `/tmp/pump.sock`?" cannot tell what they allow.
Asked "may it `calibrate` `pump-1`?", they can. A policy can then say `permit ... pump::inspect` for one
user and `pump::calibrate` for another, as example 05's hand-written policy does.

### The two steps

Everything is in two pure steps. Neither reads a file or runs the tool.

| Step | When | What it returns |
| --- | --- | --- |
| [`identify(fn)`](../domain.py#L169) | once per tool, before any call is checked or asked (decision 25) | the tool's domain classes, a tuple; `()` when there are none |
| [`request_of(classes, access)`](../domain.py#L111) | for each carrier access of each call | the domain request, or `None` |

[engine.py:94](../engine.py#L94) calls `domain.identify(fn)` when a call is made, and hands the result to
`Decisions` as `classes=`. That is the only place `identify` is called.

## 2. `identify(fn)`, step by step

`identify` reads **code**, not a run. It walks the tool's source (and the source of the functions and
methods the tool calls) with Python's `ast` module, looking for a place that sends a JSON message, then asks
four questions about it: which field is the operation, which is the object, what is the class called, does
the prose agree. At the end it runs the analysis once to check its own answer.

**It is best effort.** Any step that does not find what it needs, or finds something that disagrees, gives
no class for that carrier. The tool then gets no domain class, and the basic accesses are asked as they are.
Nothing is ever guessed.

```
 identify(fn)                                        domain.py:169
   │  cached per tool (weak reference); any exception → ()
   ▼
 _inner(fn)          the plain function under decorators / bound methods / a tool object's .func
   ▼
 _identify           ┌─ _frame ───────── parse the tool's source into a frame
   │                 ├─ _walk ────────── go into helpers and methods; collect carriers
   │                 │     └─ _carrier ─ is this call a send of json.dumps(...) (+ newline)?
   │                 │           └─ _dict_fields ─ the keys of the dict that is dumped
   │                 └─ for each carrier: _class_of
   ▼
 _class_of           ┌─ _trace ───────── each field → the tool's argument it comes from
   │                 ├─ _operations_checked / _annotated ─ the operation field and its fixed set
   │                 ├─ _object_checked ─ the object field and the one value allowed
   │                 ├─ _docstrings + _prose_disagrees ─ does the prose list another operation?
   │                 ├─ _confirm ─────── analyse the tool once with placeholders
   │                 ├─ _name ────────── the class name
   │                 └─ _reason, _value_notes ─ the explanation and the evidence
   ▼
 DomainClass (frozen)   or None
```

### 2.1 Before the walk

1. **[`identify`](../domain.py#L169)** looks the tool up in a cache (`_CACHE`, keyed by the plain function,
   weakly). On a miss it runs `_identify` inside `try/except Exception` and stores the result, `()`
   included. So a tool is read once, and a bug in the reading can never stop a call: it gives `()`.
2. **[`_inner`](../domain.py#L187)** finds the plain function: a bound method gives its `__func__`,
   `inspect.unwrap` removes decorators, a tool object (such as a langchain `StructuredTool`) gives its
   `.func`. Anything else (`len`, `42`) gives `None` and `identify` returns `()`.
3. **[`_identify`](../domain.py#L240)** makes the first frame, walks, then calls `_class_of` on each carrier
   found. Two classes with the same name and the same operations count once. Two with the same name and
   different operations cannot both be declared, so the result is `()`.
4. **[`_frame`](../domain.py#L259)** takes a function's parsed source from the analyzer's own cache
   (`specialize._function_ast`) and builds a `_Fr` ([domain.py:209](../domain.py#L209)): the syntax tree, the
   function's globals and closure, the file and line offset (for `file:line` in the evidence), the frame
   that called it (`up`), `bind` (a parameter of this function, to the plain name the caller passed),
   `env` (names known to hold an object, such as `self`), `alias` (`a = b` inside the function) and `owner`
   (the class, when the function was reached as a method). No source (a built-in, a compiled function) gives
   `None`.

### 2.2 The walk: from the tool into helpers and methods

[`_walk`](../domain.py#L274) visits one frame, then each user function it calls, to a depth of 5
(`_MAX_DEPTH`, [domain.py:67](../domain.py#L67)).

1. For every call in the frame's tree (`ast.walk`, nested functions included), ask `_carrier` (2.3). If it
   is a carrier, keep it and do not go into it.
2. Otherwise, if the depth limit is not reached, find what is called with
   [`_resolve`](../domain.py#L310). `_resolve` finds an object **without running any code**: a constant, a
   name in the frame's `env`, closure or globals, an attribute of a module, a class attribute
   (`inspect.getattr_static`), or an attribute of an instance of the tool's own class
   (`specialize._instance_attribute`: the instance `__dict__` or a plain function of the class; never a
   property or any other descriptor, because that would run code).
3. A bound method gives its function and the object (`__self__`). Only a plain function that
   `specialize._is_user_function` accepts is entered: a function of the user's code, not of the standard
   library or of an installed package. A function already seen (`seen`, by code object) is skipped.
4. The callee's frame is built. If the call was a method call, the first parameter's `env` entry is the
   object and `owner` is its class. For each argument that is a plain name, the callee's `bind` records
   which name the caller used; for each argument `_resolve` can find, `env` records the object.
5. Walk the callee.

In example 05 the walk goes: `control_pump` → `adapter.execute(device_id, operation, value)` (`adapter` is
a closure variable of the tool; `_resolve` finds the instance, so the call is the bound method
`PumpSocketAdapter.execute`, `owner` is `PumpSocketAdapter`) → inside `execute`, the call
`connection.sendall(...)` is a carrier. `ValueError(...)`, `_bounded_number(...)` and the other calls are
looked at too; none is a carrier.

### 2.3 What makes a call a carrier

[`_carrier`](../domain.py#L335) says yes only when all of these hold:

1. The call is `something.send(...)`, `.sendall(...)` or `.sendto(...)` (`_SENDS`,
   [domain.py:58](../domain.py#L58)) with at least one argument. The data is the first argument.
2. The data, after [`_value_of`](../domain.py#L358) (a plain name is replaced by the expression last
   assigned to it, up to 4 times; "last" means the last assignment met when walking the tree, not the one
   the program would run last), is a sum of parts. [`_terms`](../domain.py#L373) splits
   `(json.dumps(request) + "\n").encode()` into `[json.dumps(request), "\n"]`: `.encode()` is looked
   through, `+` is split. Anything else gives no terms.
3. The first term is `json.dumps(...)` ([`_is_dumps`](../domain.py#L383): the name `json` must really be
   the `json` module in the function's globals or closure; a bare `dumps` must be `json.dumps`).
4. With one term, the format is `json`. With two, and the second is a newline
   ([`_is_newline`](../domain.py#L394): `"\n"` or `b"\n"`), the format is `json-line`. Anything else
   (three terms, another second term) is not a carrier.
5. `json.dumps` has an argument, and after `_value_of` it is a dict literal or `dict(key=value, ...)`
   ([`_dict_fields`](../domain.py#L398)). It returns the keys and, for each, the plain name that is its
   value, or `None` when the value is not a plain name (a constant, a call). Any key that is not a string
   literal, or a `**` unpack, gives no fields, so no carrier.

For example 05 this gives the format `json-line` and the fields
`{"device_id": "device_id", "operation": "operation", "value": "value"}`.

### 2.4 From a message field back to the tool's argument

[`_trace(fr, name)`](../domain.py#L417) answers: where does this value come from? It goes up the chain of
frames: at each frame it follows `alias` (`a = b`), records `(frame, name)`, and uses `bind` to get the
name the caller passed. At the tool (the frame with no `up`) the name is the tool's **argument** if it is
one of the tool's parameters. A step that is not a plain name (`op.upper()`, an expression) ends the trace
with no argument. It returns every `(frame, name)` on the way (the places where code may check the value)
and the argument, or `None`.

For `operation` in example 05: in `execute` the name is `operation`; `execute` was called with the plain
name `operation`, so it is the tool's `operation`, a parameter. The argument is `operation`. The same holds
for `device_id` and `value`.

Only fields whose value is a plain name are traced. A field whose value is a constant or an expression
cannot be the operation or the object field.

### 2.5 The operation field and its fixed set

[`_class_of`](../domain.py#L561) runs, in this order, the steps below (the numbers in its comments follow
[loop.md](loop.md) §11).

**Operation (comment 3).** For every traced field, look for the **fixed set** its value is checked
against, with [`_operations_checked`](../domain.py#L460) and, failing that, [`_annotated`](../domain.py#L528).
A field with a set is a candidate. If no field is a candidate, there is no class. If several are, the ones
named `operation`, `op`, `action`, `command`, `cmd`, `method` or `verb` (`_OPERATION_HINTS`) come first; the
first of those, else the first candidate, is the operation field. Every operation must look like
`[a-z][a-z0-9_]*`, or there is no class.

The three ways a set can be found:

1. **A constant set the code checks** ([`_operations_checked`](../domain.py#L460)). It looks, in every
   frame where the value has a name (from `_trace`), for an `if` or `assert` whose test is one comparison
   of that name ([`_checks`](../domain.py#L442)). It accepts `if x not in SET: ... raise ...` (a `raise`
   anywhere in the `if` body) and `assert x in SET`. The set is the object the comparator names
   (`_resolve`), or a literal written in the comparison. It must be a non-empty set, frozenset, list,
   tuple or dict of strings (a dict gives its keys). An `if x in SET:` with no `raise` is **not** a check;
   `if x == "a"` is not either.
2. **A `Literal`** ([`_annotated`](../domain.py#L528)). `typing.get_type_hints` of a function on the trace;
   if the parameter's annotation is `Literal["a", "b"]` with only strings, those are the operations.
3. **An `Enum`**. If the annotation is an `Enum` class whose member **values** are all strings, those are
   the operations.

**Order.** A `frozenset` has no order, but a class block lists operations in a fixed order, and example
05's lists them as written. [`_literal_order`](../domain.py#L507) therefore reads the source file again
(`_module_tree`), finds the assignment `OPERATIONS = frozenset({...})`, reads the strings in written order
([`_literal`](../domain.py#L479), which also looks through `frozenset(...)`, `set(...)`, `tuple(...)`,
`list(...)`) and uses that order **only if** it holds exactly the same strings as the value the name really
has. If not, the operations are sorted. The evidence says which: `OPERATIONS at 05_custom_class_quickstart.py:35`.

### 2.6 The object field

(Comment 4.) An **identifier key** is a key that is `id`, ends in `_id`, or ends in `Id`
(`_ID_KEY`, [domain.py:558](../domain.py#L558)). Among the traced keys other than the operation field:

1. For each, [`_object_checked`](../domain.py#L547) looks for `if x != CONSTANT: raise ...` where the
   constant resolves to a non-empty string. That string is **the one value the code allows** for the object
   (`DEVICE_ID`, `"pump-1"`).
2. Keys that are checked are preferred; if none is checked, all identifier keys stay.
3. **Exactly one** key must remain. Zero or two or more give no class (an ambiguous message is not guessed).
4. The object kind is the key without `_id`/`Id`, in lower case (`device_id` → `device`; a key named just
   `id` → `object`). It must match `[a-z][a-z0-9]*`.

### 2.7 The tool's arguments that reach the two fields

(Comment 7.) `operation_arg` and `object_arg` are the arguments `_trace` found for the two fields, or
`None`. For example 05 they are `operation` and `device_id`. They matter for one thing: `manifest_lines()`
(section 3). If the tool's call is `adapter.execute("pump-1", "calibrate", offset)`, the message is built
from constants, the arguments are `None`, and there is nothing a `map` line could select on.

### 2.8 Prose that disagrees

(Comment 8.) [`_docstrings`](../domain.py#L639) collects the docstrings of the tool, of each function on the
way to the sender, and of the sender's class. [`_prose_disagrees`](../domain.py#L668) looks in them for a
sentence of the form `Operations: a, b, c`, `commands are ...`, `actions include ...` (`_LISTED`,
[domain.py:664](../domain.py#L664); the list ends at the first `.` or newline). It splits the list at
commas, `/`, `or` and `and`. A word that looks like an operation and is **not** in the code's set (and is
not `none`, `all`, `etc`, `see`, ...) means the prose and the code disagree, and there is **no class**. The
reasoning (loop.md §11): a name that the code and the docs disagree about is not safe to put in a policy.
Only docstrings are read; comments are not.

### 2.9 The confirmation

[`_confirm`](../domain.py#L769) checks everything found so far by running the analysis once, the way a
call would be analysed, with placeholder arguments:

1. For each operation of the class, in order, and for each filler in `None`, `1.0`, `"x"`:
2. Build the arguments from the tool's signature: the operation argument gets the operation; the object
   argument gets the one allowed value (or `"x-object"` if the code does not say); every other parameter
   without a default gets the filler.
3. Run `analyse(fn, args, {})` ([specialize.py:159](../specialize.py#L159)). If it raises, try the next
   filler, then the next operation.
4. Look among the accesses for a `net::send` at the **same file and line** as the carrier. Parse its
   context in the class's format. If there is one:
   - the message's operation field must equal the operation just passed, and be one of the class's;
   - the object field must equal the placeholder (when there is an object argument or an allowed value);
   - otherwise (the names disagree: the tool changed the value on the way) the result is **no class**.
5. If all agree, return the access's resource (the endpoint, `unix:/tmp/pump.sock`). The endpoint is used
   to name the class. If nothing ever matches, no class.

Note what `_confirm` does not check: it tries operations only until one works, so it confirms one
operation, not all of them.

### 2.10 The name

(Comment 5.) [`_name`](../domain.py#L745) takes the name from **identifiers first, prose last**. It makes a
list of identifiers, in this order:

1. the name of the sender's class (`PumpSocketAdapter`), when the sender is a method;
2. the stem of the socket file in the endpoint (`/tmp/pump.sock` → `pump`), when the endpoint starts with `unix:`;
3. the tool's function name;
4. the sender function's name.

For each, [`_head`](../domain.py#L739) splits it into words (`_words`: camel case, snake case, digits) and
takes the **last word that is not generic** (`_GENERIC`, [domain.py:61](../domain.py#L61): `socket`, `adapter`,
`client`, `controller`, `tool`, `run`, `send`, `execute`, ...). `PumpSocketAdapter` → `pump`. The first head
that matches `[a-z][a-z0-9]*` and is **not a class of the vocabulary** (`code db env file net proc socket
unknown`) wins; the evidence says where it came from.

Only if no identifier gives a name, the **prose**: for each docstring, the first sentence, its words minus
`_STOP` (`a an the one of ...`) and `_GENERIC`, and the last word, if it is a valid name and not in the
vocabulary. If still none, there is no class.

### 2.11 The reason and the evidence

(Comment 6.) These do not change what is decided. They are what a person reads.

- [`_reason`](../domain.py#L679): the first paragraph of the tool's own docstring, in one line; else the
  first docstring found (the sender's class first, then each function back towards the tool); else
  `Send one <name> command to a <kind>.`
- [`_value_notes`](../domain.py#L688): looks in the sender for `if <operation> == "set_flow": value =
  _bounded_number(value, "flow rate", 0.0, 100.0)` and writes `set_flow: `value` is a flow rate, between 0
  and 100 (file:144)`. It looks for an `if` on the operation name whose body calls something with a plain
  name that is another field of the message, a string label, and up to two numbers.
- The evidence list collects: the set and where the check is, where the message is built and sent, where
  the object is checked, where the name came from, and the value notes.

### 2.12 What makes `identify` give up

| Step | Looks at | Gives no class when |
| --- | --- | --- |
| `_inner`, `_frame` | the tool object, its source | it has no Python function, or no source (compiled, built-in) |
| `_walk` | calls in the tool and in the user functions it reaches, depth 5 | the sender is more than 5 calls down, is in library code, or is reached through something `_resolve` cannot find (a property, a computed name, `getattr`) |
| `_carrier` | the data of a send | it is not `json.dumps(...)` alone or plus a newline; the dumped value is not a dict literal or `dict(...)` with string keys; the message is built in another function than the send (the data is then a bare name) |
| `_trace` | where each field comes from | the value of a field is not a plain name: that field cannot be the operation or the object (with no such field left, no class) |
| `_operations_checked`, `_annotated` | a fixed set of strings | no field is checked against one: no `raise`, a set that is not all strings, a comparison with a call, an annotation that is not `Literal` or `Enum` of strings |
| `_object_checked` / `_ID_KEY` | the identifier keys | zero or several identifier keys remain |
| `_prose_disagrees` | docstrings | an operation is listed that the code does not have |
| `_confirm` | one analysis with placeholders | the analysis fails for every placeholder, finds no `net::send` at the carrier's line, or the message does not carry the placeholders in those fields |
| `_name` | identifiers, then prose | no usable word |
| duplicate names | all carriers of the tool | two classes with one name and different operations |

Here are real results. Each tool is 8 to 12 lines of Python that checks a valve id and an action and sends
one JSON line; only the difference named in the left column changes. (Probes run on 2026-12-09.)

```
 case                                                              identify gives
 ───────────────────────────────────────────────────────────────   ────────────────────────────────────────
 checks both, sends in the tool itself                             valve  ('open', 'close')  action / valve_id
 sends through a helper _send(line); the message is built in the   ()
   tool, the dumps/newline are not in the same function as send
 action is never checked against a set                             ()
 `if action in OPS:` with no raise and no assert                   ()
 text line f"{action} {valve_id}\n", no JSON                       ()
 two identifier keys (valve_id, line_id), neither checked          ()
 no identifier key (`thing`)                                       ()
 docstring says "Operations: open, close, flush."                  ()
 action = action.upper() before the send                           ()   (_confirm: the message says OPEN)
 annotation command: Literal["raise", "lower"], no check           class, ('raise', 'lower')
 annotation command: an Enum with values "up", "down"              class, ('up', 'down')
```

## 3. The worked example: example 05

Run on the tool that [`build_demo`](../../05_custom_class_quickstart.py#L202) makes (the same function the
tests build, without the decorators), with the socket at `/tmp/pump.sock`:

```
name: 'pump'
operations: ('inspect', 'start', 'stop', 'set_flow', 'calibrate')
object_kind: 'device'
carrier: 'net::send'
fmt: 'json-line'
operation_field: 'operation'
object_field: 'device_id'
operation_arg: 'operation'
object_arg: 'device_id'
reason: 'Perform one operation on a simulated pump.'
evidence:
   - OPERATIONS at 05_custom_class_quickstart.py:35
   - operation checked at 05_custom_class_quickstart.py:139
   - message built at 05_custom_class_quickstart.py:148 (json-line) and sent at 05_custom_class_quickstart.py:157
   - object checked against DEVICE_ID at 05_custom_class_quickstart.py:137
   - name from the class PumpSocketAdapter
   - set_flow: `value` is a flow rate, between 0 and 100 (05_custom_class_quickstart.py:144)
   - calibrate: `value` is a calibration offset, between -10 and 10 (05_custom_class_quickstart.py:146)
```

Each field, and the step of section 2 that found it:

| Field | Value | Found by |
| --- | --- | --- |
| `fmt`, `carrier` | `json-line`, `net::send` | `_carrier`: line 157, `(json.dumps(request) + "\n").encode()`. (`carrier` is always the text `net::send`: [domain.py:627](../domain.py#L627).) |
| `operation_field` | `operation` | `_operations_checked`: line 139, `if operation not in OPERATIONS: raise`; the key is also in `_OPERATION_HINTS` |
| `operations` | `inspect start stop set_flow calibrate` | `OPERATIONS` (line 35), in written order by `_literal_order` |
| `object_field`, `object_kind` | `device_id`, `device` | `_object_checked`: line 137, `if device_id != DEVICE_ID: raise`; the key minus `_id` |
| `operation_arg`, `object_arg` | `operation`, `device_id` | `_trace`: `execute(device_id, operation, value)` is called with plain names |
| `name` | `pump` | `_name`: `PumpSocketAdapter` → words `pump socket adapter` → `socket` and `adapter` are generic |
| `reason` | the tool's docstring | `_reason` |
| the two `value` notes | evidence only | `_value_notes` |

### `class_block()` and `manifest_lines()` next to the hand-written ones

[`class_block()`](../domain.py#L88) and [`manifest_lines()`](../domain.py#L100) print:

```
class pump {
  operations inspect start stop set_flow calibrate
  object device
  normalizer unfurl.exact
  attrs source
  enforced_by framework
}

map operation=inspect pump inspect @{device_id} need
map operation=start pump start @{device_id} need
map operation=stop pump stop @{device_id} need
map operation=set_flow pump set_flow @{device_id} need
map operation=calibrate pump calibrate @{device_id} need
```

Example 05 writes the same by hand ([lines 48-82](../../05_custom_class_quickstart.py#L48)), as `CLASSES`
and `MANIFEST` (comments left out):

```
class pump {
  operations inspect start stop set_flow calibrate
  object device
  normalizer identity
  attrs
  enforced_by trusted_tool
}

runs inprocess
map operation=inspect   pump inspect   @{device_id} need
map operation=start     pump start     @{device_id} need
map operation=stop      pump stop      @{device_id} need
map operation=set_flow  pump set_flow  @{device_id} need
map operation=calibrate pump calibrate @{device_id} need
returns sensitive
```

| Part | Hand-written | `identify` | Same? |
| --- | --- | --- | --- |
| class name, `operations`, `object` | `pump`, five operations in this order, `device` | the same | yes (a test compares them) |
| the five `map` lines | as shown | the same text, spaces aside | yes (a test compares them) |
| `normalizer` | `identity` | `unfurl.exact` | no. Both say "the name is already canonical". `unfurl.exact` is the loop's own ([runtime_classes.py:24](../runtime_classes.py#L24)). |
| `attrs` | none | `source` | no. `source` is the label the loop gives each object: who chose it. |
| `enforced_by` | `trusted_tool` (reviewed adapter code) | `framework` (the engine) | no. In the loop the engine is what enforces. |

The three differences come from [`class_block`](../domain.py#L88) using the same constants as the six
built-in classes ([runtime_classes.py:21-26](../runtime_classes.py#L21)), so slangGraph treats a domain
class like any other of the loop. A test checks that slangGraph's own parser accepts the block.

**A fact about `manifest_lines()`.** It is not called by the loop. It is only called in
[tests/test_domain.py](../tests/test_domain.py). The loop does not write `map` lines: its manifest has
one line per basic access (section 5, 5.5). `manifest_lines()` shows that the example's hand-written `map`
lines can be rebuilt from the code.

## 4. `request_of(classes, access)`: one send becomes `pump::calibrate pump-1`

[`request_of`](../domain.py#L111) is pure: it reads only the access it is given. It is called for **each**
record the decision plane looks at, so it must say `None` quickly for everything that is not a carrier.

Take the carrier access of a call `control_pump("pump-1", "calibrate", 2.5)`. The analysis gives (real
output, with `net::recv` left out):

```
socket::create unix/stream     (05_custom_class_quickstart.py:154) | ctx: None
net::connect unix:/tmp/pump.sock (05_custom_class_quickstart.py:156) | ctx: None
net::send unix:/tmp/pump.sock  (05_custom_class_quickstart.py:157) | ctx: {"device_id": "pump-1", "operation": "calibrate", "value": 2.5}
```

1. If there are no classes, or the access has no context, or its context has no value yet
   (`Expr.has_value`: the analysis does not know the bytes), return `None`. A message that is not known
   cannot be read.
2. For each class: skip it unless the access's action equals the class's carrier (`net::send`).
3. Parse the context in the class's format with [`_parse`](../domain.py#L141): bytes are decoded as UTF-8
   (a decode error gives `None`); `json-line` needs the text to **end with a newline**; `json` does not;
   `text-line` and anything else gives `None` (reserved, section 9); then `json.loads`; the result must be a
   dict.
4. Read `message[operation_field]` and `message[object_field]`. The operation must be a string **in the
   class's operations**; the object must be a **non-empty string**. Otherwise this class does not match, and
   the next class is tried.
5. Every other key whose value is not `None` goes into the **context**, written `key value` and joined by
   `, ` (a string as it is, anything else as JSON). Here: `value 2.5`. With no other key, no context.
6. Return an `Access` at the **same place** (`where`) and with the **same `when`** as the carrier, with
   the action `<class>::<operation>`, the object the target, and that context.

Real output, for each record of the call above:

```
socket::create -> None | context: None
net::connect   -> None | context: None
net::send      -> pump::calibrate pump-1 (05_custom_class_quickstart.py:157) | context: value 2.5
net::recv      -> None
```

The request is built, used and dropped. It is never part of `S` (the analysis output) and the execution
plane never performs it; a test checks that `S` holds no access of class `pump`.

## 5. How the decision plane uses it

The decision plane is [decide.py](../decide.py), class `Decisions`. This section follows one call,
`control_pump("pump-1", "calibrate", 2.5)` for `alice`, through the places that touch domain classes. The
full picture of the plane is in [planes.md](planes.md) §2.

```
 engine.Call.__init__          classes = domain.identify(fn)                         engine.py:94
        │
        ▼
 Decisions.__init__            for each class: judge.declare(class_block)            decide.py:103
        │
        ▼
 Decisions.decide(S, known)                                                          decide.py:148
   1. _refuse_forbidden        each ready record: its domain request first, then the record itself
        │                      a FORBID on either → refused, nothing asked
   2. for each ready record not yet acquired:
        │      _acquire        records = the record + the others on its socket       decide.py:249
        │                      requests = request_of(...) of each
        │                      members  = requests first, then records, no duplicates
        │                      judge.verdict(member) for each:
        │                         ALLOW → acquired      NO_PERMIT → pending          FORBID → refused
        ▼
 _ask(pending)                 ONE Question with the pending members, requests first decide.py:310
        │   no  → refused, nothing is stored
        │   yes → for each member: store.declare(class_block) if a domain request,
        │                          then a permit (and a Line) for the member
        ▼
 acquired(record)              the record is acquired only if its request is too     decide.py:134
```

### 5.1 Declaring the class

1. [`Decisions.__init__`](../decide.py#L95) keeps `classes` and, if the judge has a `declare` method, calls
   `judge.declare(cls.class_block())` for each class, and builds `_by_name` (name → class).
2. [`Judge.declare`](../judge.py#L198) reads the name and the operations from the block text, refuses a
   name that is a class of the vocabulary, keeps the text, and ignores the same text declared again. A
   different text for the same name raises `ValueError`.
3. From then on [`Judge.verdict`](../judge.py#L228) accepts `pump::...`: the class must be in `VOCAB` or
   declared. [`_operation`](../judge.py#L321) checks that the class has the operation (else the verdict is
   `UNNAMEABLE`, which refuses the call). [`_manifest`](../judge.py#L333) builds the text slangGraph is
   asked about: **every** class block of the vocabulary, **then every declared domain block**, then
   `tool control_pump { runs inprocess  pump calibrate @{unfurl_x} need  returns normal }`. Why the block
   is needed: a Cedar policy (or a `forbid`) that names the action `pump::calibrate` fails slangGraph's
   validation if the class is not declared.

### 5.2 Both must be allowed; a forbid on either refuses

[`_refuse_forbidden`](../decide.py#L247) runs first in every `decide`. For each **ready** record (one whose
object is known), it takes the domain request, then the record itself, and asks the judge. A `FORBID` (or
`UNNAMEABLE`) refuses the whole call at once, **before any question**, even for a record that comes
earlier in program order: the call could never finish, and an answer given to an earlier question could
only lead to changes that cannot be undone (decision 12).

Real output. A `forbid` rule on `pump::calibrate` only (the basic socket accesses are not forbidden):

```
forbid (principal, action == slangGraph::Action::"pump::calibrate", resource);

result: Access denied by security: unfurl:refused:mac:forbid:control_pump:0
questions: 0
pump log lines: 2        (the same two lines as before: the pump received nothing)
```

### 5.3 One question shows both

[`_acquire`](../decide.py#L219) does these steps:

1. `_group` gives the records asked together with this one. For a stream socket that is the socket's
   `socket::create`, `net::connect` and `net::send` (decision 38 and loop.md §9: one question per socket).
   The reply, `net::recv`, is a read, and is asked on its own.
2. `requests` is `request_of(...)` of each record of the group.
3. `members` is the requests first, then the records in program order, with duplicates removed (the key is
   the action and the object).
4. For each member, `judge.verdict`. `ALLOW`: the member is acquired. `NO_PERMIT`: it goes in `pending`.
   `FORBID` or `UNNAMEABLE`: the call is refused, no question.
5. If `pending` is not empty, [`_ask`](../decide.py#L280) makes **one** `Question` from it.

The text the person reads is [`answer.describe`](../answer.py#L59). Real output (`alice`, a new session,
`calibrate`, no policy):

```
[unfurl] control_pump (alice, session s1) wants to:
    calibrate pump pump-1        05_custom_class_quickstart.py:157; data: value 2.5
    create socket unix/stream        05_custom_class_quickstart.py:154
    connect net unix:/tmp/pump.sock        05_custom_class_quickstart.py:156
    send net unix:/tmp/pump.sock        05_custom_class_quickstart.py:157; data: {"device_id": "pump-1", "operation": "calibrate", "value": 2.5}\x0a
  Allow for this session? [y/N]

[unfurl] control_pump (alice, session s1) wants to:
    recv net unix:/tmp/pump.sock        05_custom_class_quickstart.py:182, item 1
  Allow for this session? [y/N]
```

Each line is `operation class object`, so the domain request reads `calibrate pump pump-1`: the same as
`pump::calibrate pump-1`, written the way every line is. The request is **first**; its `data:` is the
context from `request_of` (`value 2.5`), the carrier's `data:` is the raw bytes. **Without** the classes
(`classes=()`), the same call asks the same two questions with the first line missing.

### 5.4 What a yes stores

[`_ask`](../decide.py#L280) on a yes, for each member of the question:

1. If the member's class is a domain class (`_by_name`), `store.declare(class_block)`
   ([session.py:129](../session.py#L129)): the session keeps the class block in its `classes.slp`. For a
   basic class it declares the vocabulary's block after the permit instead.
2. `judge.candidate` makes the permit: this user, this session, this tool, this action, this **exact**
   object.
3. `store.add(permit, Line(...))` keeps the permit and a visible line for it. A yes to a read, write,
   delete or list of a file also adds an implied `file::stat` permit.
4. The member is marked acquired.

After the first call, the session's permits include `pump::calibrate` on `pump-1`, `socket::create`,
`net::connect`, `net::send` and `net::recv` (the permit for the request, as stored):

```
permit (
  principal == slangGraph::User::"alice",
  action == slangGraph::Action::"pump::calibrate",
  resource
) when {
  context.tool == slangGraph::Tool::"control_pump" &&
  resource.selector == "pump-1"
};
```

A second call in the same session, `inspect`: the socket permits are already there, so only the **request**
is new, and only it is asked:

```
[unfurl] control_pump (alice, session s1) wants to:
    inspect pump pump-1        05_custom_class_quickstart.py:157
  Allow for this session? [y/N]
```

So the permit for `calibrate` does not cover `inspect`: the person is asked again for each operation, and
a policy can allow some operations and not others.

### 5.5 What slangGraph sees after the loop has decided

After `decide`, `LoopHostExecutor` hands the call to slangGraph once more
([loop_executor.py:274](../loop_executor.py#L274)). The manifest it builds comes from
[`Call.granted()`](../engine.py#L128), which lists the acquired records **of `S`**. A domain request is not in
`S`, so the manifest has the basic lines only. Real output, after the `calibrate` call above:

```
tool control_pump {
  runs inprocess
  socket create @{unfurl_1} need
  net connect @{unfurl_2} need
  net send @{unfurl_3} need
  net recv @{unfurl_4} need
  returns normal
}
```

The class blocks put before it come from [`_class_blocks`](../loop_executor.py#L325): the six built-in ones,
then those in the session's `classes.slp`. After the `calibrate` yes they were `pump`, `socket`, `net`.

### 5.6 `_peek`, and why `acquired` looks at the request

[`acquired`](../decide.py#L123) says a record is acquired only when its request is too
(`request is None or _key(request) in self._acquired`). Two messages to the same endpoint are therefore
decided on their own: the permit for the socket does not decide `start` after `calibrate`.
[`_peek`](../decide.py#L166) (for a record that is not ready yet but whose object is known) does the same
for a warm session: only an `ALLOW` of **both** the record and its request marks it acquired; nothing is
asked and nothing refused in `_peek`.

## 6. Is a language model used? No.

Nothing in the code calls a language model. I checked this twice on 2026-12-09:

```
grep -rn -i -w "anthropic\|openai\|llm\|gemini\|ollama\|language model\|ChatModel" --include=*.py . 
```

over the whole package, tests aside: no hit. (A plain `llm` search also matches `fullmatch` and
`CallManifest`; those are not it.) And over the modules this page is about:

```
grep -n -i "http\|urllib\|requests" domain.py decide.py judge.py engine.py answer.py session.py loop_executor.py
```

The only hits are the word "requests" in comments about domain requests, and slangGraph's "requests"
artifacts. The only import from `langchain_core` is `BaseTool`, as the type of a tool, in
[loop_executor.py](../loop_executor.py) (and, until 2026-12-10, the first pipeline's `executor.py`). `domain.py` imports `ast`,
`enum`, `inspect`, `json`, `os`, `re`, `textwrap`, `types`, `typing`, `weakref`, and the package's own
`records`, `runtime_classes` and `vocab`; `specialize` is imported inside three functions (`_identify`,
`_class_of`, `_confirm`). `programs.py`, `syscalls.py` and `scripts.py` do not import `domain`.

So identification is:

1. **static reading** of the code: names (the class, the socket file, the tool), constants (`OPERATIONS`,
   `DEVICE_ID`), annotations (`Literal`, `Enum`), docstrings, and the shape of the message the code builds;
2. **one confirming analysis** (`_confirm`) with placeholder arguments.

The design allowed a model in **one** place only. [loop.md](loop.md) §10 ("Classes from a window") and
decision 36 of DESIGN.md say: for a compiled program with no source, a domain class would come from the
bytes it sends in a held window, and "a language model may only name the class and write the
explanation; the permit stays bound to the parsed bytes". Sending a program's strings to a model outside
the machine would be **off unless the user switches it on**. That is **not built**: `domain.py` has no
model call and no switch for one, and nothing in `programs.py` produces a domain class at all.

A design for using a model to build domain classes for HTTP requests and SQL statements, from docstrings,
annotations and the requests a tool sends, is in [domain-llm.md](domain-llm.md) (2026-12-09, not built).

## 7. Limits

What `identify` and `request_of` cannot do, as found in the code and in
[DEVLOG.md](../DEVLOG.md) (Phase B, the audit entry L2):

| Limit | What happens |
| --- | --- |
| A format other than JSON | no carrier. `FORMATS` ([domain.py:54](../domain.py#L54)) lists `text-line`, but it is reserved: no code is recognised as one, and `_parse` gives `None` for it. A protocol of lines such as `calibrate pump-1 2.5\n`, bytes with a header, protobuf, HTTP: no class. |
| The operation is not checked against a fixed set | no class. A tool that forwards any string to the device has nothing for a policy to name. |
| The set check is not an `if ... not in ...: raise` or an `assert ... in ...` | no class (for example `if op in OPS:` that only prints, or `if op == "a" or op == "b"`). |
| The message is built in another function than the send, or is not a dict literal | no class (the probe with the `_send(line)` helper). |
| The code is not Python source we can read, or the sender is more than 5 calls from the tool | no class. A compiled program (stepped, [loop.md](loop.md) §10) gets **no** domain class: nothing in `programs.py` calls `identify`. |
| Prose disagrees (a docstring lists an operation the code does not have) | no class. |
| Two identifier keys, or none | no class. |
| A message with a value that is not known at the time (`time.time()` in the message) | `request_of` gives `None`: the request is **not made**, and the basic records are decided alone. See the next paragraph. |
| Two JSON lines in one send | `None`. |
| A key written twice in the JSON | read as its last value (`json.loads`). |
| The other fields (`value`) | they are only context, shown in the question. A permit is for the operation and the object, never for the offset: a yes to `calibrate pump-1` covers any offset. |

**When there is no class, or no request,** nothing is broken: the call is decided on the basic records
alone, asked as they are (`socket::create`, `net::connect`, `net::send`, `net::recv`). The run in section 5.3
with `classes=()` shows it: the same two questions, minus the `calibrate pump pump-1` line. What is lost is
the domain meaning. What stays is every basic permission.

**The request is a lens on the forecast.** A domain request is built from what the analysis says the
message will be. DEVLOG L2 (open): `request_of` gives no request when the analysis does not have the
message, and at a stop the engine keeps the forecast's context, not the real bytes. With a `forbid` on
`pump::calibrate`, and a calibrate message that also holds `time.time()`, one allowed `inspect` in the
session was followed by a calibrate sent with no question.

## 8. Tests

[tests/test_domain.py](../tests/test_domain.py) has these groups: `identify` on example 05 (fields, order of
the operations, the evidence, the class block and `map` lines against the hand-written ones, slangGraph
accepts the block, once per tool, decorated and tool-object forms, a helper in between, arguments that do not
flow); `identify` on other code (a valve, a `Literal` gate, an unchecked message, prose that disagrees);
`request_of` (calibrate, no context, an operation outside the set, malformed messages, bytes); the decision
plane with the real judge and the real `cedar` (one question with the request first, a yes stores a permit
and declares the class, the next call asks nothing, `calibrate` does not cover `start`, a forbid on either
refuses with no question, the example's own policy); and end to end with example 05's simulator (a yes
delivers `calibrate`, a no and a forbid deliver nothing).

## 9. Where the code and loop.md §11 disagree

Found while writing this page. [loop.md](loop.md) §11 was written before the code; none of these is in the
text of §11 as built.

1. **A bug: a policy that allows the domain request makes slangGraph refuse the call.** When Cedar allows
   `pump::calibrate` by the policy, with no question, nothing declares the class to the **session**
   (`store.declare` is only called on a yes, [decide.py:294](../decide.py#L294)), so
   [`_class_blocks`](../loop_executor.py#L325) leaves the `pump` block out of the manifest the loop hands to
   slangGraph, and slangGraph's validation fails. Real run: `bob` and example 05's own `POLICY`
   (`bob` may `pump::calibrate`), through `secure_loop` and a `ToolNode`:

   ```
   [unfurl] control_pump (bob, session s-1) wants to:        <- only the socket's records are asked
       create socket ...   connect net ...   send net ... data: {"device_id": "pump-1", "operation": "calibrate", "value": 1.5}\x0a
   ...
   result: Access denied by security: object_policy:cedar:validation:envelope
   classes.slp declared: ['class socket {', 'class net {']      <- no `class pump`
   ```

   When the class block was put into the session store first (a check of the cause), the same call
   returned the pump's reply with `calibration_offset: 1.5`. `tests/test_domain.py` decides with
   `engine.call_tool` and the judge, not through `secure_loop`, so it does not see this.
   **Fixed on 2026-12-09:** `LoopHostExecutor._class_blocks` now always declares the tool's own domain
   classes (`domain.identify`) in the manifest it hands to slangGraph. Regression test:
   `tests/test_review_fixes.py`, `DomainPolicyThroughToolNode` (through a real `ToolNode`, Bob under
   example 05's `POLICY`).
2. **Step 2 and 3 of loop.md §11** say the message is "the message the analysis computed for this call",
   parsed "with the parsers of the input-shape check". The class is **found from the code before any
   call**, with `ast`; the analysis runs only once, with placeholder arguments, to confirm. The per-call
   message is parsed by `request_of` with `json.loads`.
3. **Step 5** says the object is "the endpoint, refined by an identifier field". The class's object is the
   value of the identifier field (`pump-1`). The endpoint is used only to help name the class.
4. **Step 8** says that, on a disagreement, the question shows "the basic accesses and the mismatch, with
   no domain label". The code shows the basic accesses with no label and **no mismatch text**: the class is
   just not made.
5. **Effect**, "its yes stores a permit for the domain action, and one for each basic access under it. The
   basic permits hold only for that domain action." The code stores separate permits. A basic permit (for
   example `net::send unix:/tmp/pump.sock`) is **not** tied to the domain action. What protects the
   domain meaning is that every message that `request_of` reads as a request must also have its request
   allowed. A message that is not a request (unknown operation, an unreadable or unknown message)
   is covered by the basic permits alone.
6. **Effect**, "the engine writes the class block and the `map` lines". The loop writes the class block
   (on a yes, into the session) and never writes `map` lines: `manifest_lines()` is called by the tests only.
7. **The question** is shown as "calibrate pump-1, offset 2.5" in §11. The real text is
   `calibrate pump pump-1 ...; data: value 2.5`, and then the basic lines.
8. [docs/README.md](README.md) (row for loop.md) still says "Not built: ... domain classes (§11)", and
   DEVLOG's "Documents behind the code" says there is no component document for `domain.py`. Domain
   classes are built (Phase B, B1); this page is the component document.
