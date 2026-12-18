# The judge, the answerer and the session store

Code: [judge.py](../judge.py), [answer.py](../answer.py), [session.py](../session.py).
Tests: [tests/test_judge.py](../tests/test_judge.py), [tests/test_answer.py](../tests/test_answer.py),
[tests/test_session.py](../tests/test_session.py).
They are used by the decision plane ([planes.md](planes.md) §2); the types they exchange
(`Verdict`, `Question`, `Answer`, `Permit`, `Line`) are in [records.md](records.md) §4.7.

Implements: decisions 19, 20, 21, 22, 30, 31 and 33 of [DESIGN.md](../DESIGN.md) §4.0, and
[loop.md](loop.md) §3.1 (asking on standard input), §3.2 (what a yes adds, and for how long)
and §6 (what is stored). The plan is [implementation-plan.md](implementation-plan.md) §8.2,
§8.3, §9 and §15.

## 1. What these three are for

When the decision plane has an access that is ready, it needs three things:

| Need | Who provides it |
| --- | --- |
| "Is this access allowed, or does it need a question, or is it forbidden?" | the **judge**, which asks slangGraph's own authorizer and Cedar |
| "Ask the person, and read the answer." | the **answerer** |
| "Remember the yes: as a permit that Cedar will find next time, and as a manifest line." | the **session store** |

**Words used on this page.**

| Word | Plain meaning |
| --- | --- |
| slangGraph | this repository's fork of LangGraph, with a security layer in `libs/prebuilt/langgraph/prebuilt/security/` |
| Cedar | a policy language and the `cedar` program that evaluates it. `permit (...)` allows; `forbid (...)` refuses. A forbid beats a permit. |
| manifest | slangGraph's text that says which accesses a tool may make: `tool cleanup { file delete @{unfurl_1} need ... }`. Each line is `class operation object need`. |
| authorizer | slangGraph's `CedarObjectAuthorizer`: it asks Cedar about every line of a manifest, and raises at the first line that fails |
| owner policy, caller policy, forbids | the three things slangGraph checks, in this order: what the tool's owner allows (the "ceiling"), what the caller's policy allows, and the mandatory forbids |
| envelope | slangGraph's name for the caller's check. A refusal `dac:envelope:...` means "no permit in the caller's policy matched". |
| session | the life of the engine. There is one (decision 30). A yes lasts for it. |

## 2. The judge: `judge.py`

### 2.1 What it does

slangGraph's `authorize` decides a whole manifest and stops at the first line that fails. The
loop needs a verdict for **one record at a time**, and it does not know all the records at once.
So the judge hands the authorizer a manifest of **one line** and reads the outcome
([judge.py:246](../judge.py#L246)).

`Judge(base_policy="", mac_forbids="", owner="application", executable="cedar", timeout_s=5.0)`
([judge.py:164](../judge.py#L164)):

- `base_policy`: a reviewed Cedar permit text that is always part of the caller's policy;
- `mac_forbids`: the mandatory forbid text (an operator's rules that no yes can answer away);
- `owner`: the tool owner's name, as slangGraph asks for it;
- `executable`: the `cedar` program.

| Method | Meaning |
| --- | --- |
| `verdict(who, tool, access, permits)` ([judge.py:228](../judge.py#L228)) | the `Verdict` for one record, given the session's permits as Cedar text. Raises `ValueError` for a record whose resource has no value, or a class that is not in the vocabulary. |
| `candidate(who, tool, access)` ([judge.py:216](../judge.py#L216)) | the `Permit` a yes to this access would add: for this user, tool and action, with the exact object as its scope |
| `cache_clear()` ([judge.py:195](../judge.py#L195)) | forget the cached verdicts |

### 2.2 The two probes

The order of slangGraph's checks (owner, caller, forbids) means that one question to the
authorizer cannot tell "no permit" from "forbidden": a record with no permit fails at the
caller's check, so the forbids are never reached. So the judge asks up to twice
([judge.py:246](../judge.py#L246)):

1. **Probe 1**: ask with the caller's policy as it is. If the line is kept: `allow`. If the
   refusal is `dac:envelope:...`, no permit matched: go to probe 2. Any other outcome is the
   verdict.
2. **Probe 2**: ask again with the permit a yes would add, appended to the caller's policy. If
   the line is kept: `no permit` (the question is worth asking, and slangGraph accepts the
   permit that a yes will store). If the refusal is a forbid: `forbid`.

How slangGraph's outcomes map to verdicts ([judge.py:301](../judge.py#L301)):

| `authorize` | Verdict |
| --- | --- |
| the line is kept | `allow` (the reason is `kept:<line id>`) |
| `dac:envelope:...` | `no permit` (probe 1), carrying slangGraph's text |
| `mac:...` or `dac:owner:...` | `forbid`, refused with no question |
| `invalid_object...`, or a `ValueError` while building the manifest | `unnameable` |
| anything else | not a verdict: it is raised as an engine error |

The second probe also proves, *before* the question is asked, that slangGraph accepts the
permit that a yes will store. Without it, a yes that cannot be stored would only be found
afterwards.

Output on 2026-12-08 (abridged), with a session that has no permits, then after storing the permit
for `a.csv` (E3's delete, [records.md](records.md) §3):

```
verdict(file::delete /srv/data/a.csv), no permits  → no permit   dac:envelope:no permit in the caller's policy
verdict(file::delete /srv/data/a.csv), after a yes → allow       kept:cleanup:0
verdict(file::delete /srv/data/b.csv), after a yes → no permit   dac:envelope:cleanup:0
verdict(file::delete /srv/data/b.csv), with a forbid on /srv/data/* → forbid   mac:forbid:cleanup:0
verdict(file::delete "/srv/data/x\ny")             → unnameable  invalid_object:...must be non-empty text without controls
```

A yes to `a.csv` does not cover `b.csv`: the scope is the exact object (decision 33).

### 2.3 A session with no permits

slangGraph refuses to build a policy set whose caller policy is empty, or has only comments
([object_policy.py:466](../../../libs/prebuilt/langgraph/prebuilt/security/object_policy.py#L466)). The
judge never builds one: when the caller's policy is blank, probe 1 is skipped (nothing can
match), and probe 2 always has at least the candidate permit ([judge.py:277](../judge.py#L277)).

### 2.4 How one probe is built

`_probe` ([judge.py:268](../judge.py#L268)) builds, for one `(tool, class, operation)`:

- the owner policy, `runtime_classes.owner_ceiling(tool, [op])`: the tool may be called and may
  use this class operation. It is generated from the record itself, so it **can never say no**
  ([runtime_classes.py:48](../runtime_classes.py#L48)); the caller's policy is where a record is refused;
- a manifest with every class of the vocabulary declared, and one line,
  `<class> <op> @{unfurl_x} need` ([judge.py:333](../judge.py#L333)). Every class is declared because
  slangGraph validates the forbid text against the schema, and a forbid that names an action
  of an undeclared class fails validation;
- the object is passed as the bound variable `unfurl_x`, never written into the manifest text,
  so a path with spaces or quotes cannot change the manifest's syntax;
- `CedarObjectAuthorizer.authorize(principal_id, roles, tool_name, tool_owner, call_id, arguments)`.

The authorizer makes a private folder in the temporary directory and never removes it. The
judge removes it after each probe ([judge.py:312](../judge.py#L312)). slangGraph wants an enforcer for
each enforcement kind; `_Enforcer` ([judge.py:56](../judge.py#L56)) says yes to everything and does
nothing, because the judge only decides.

### 2.5 Permits as text

`permit_text(permit)` ([judge.py:75](../judge.py#L75)) writes the Cedar text of one permit, in the
form of [loop.md](loop.md) §3.2:

```cedar
@unfurl("answer")
@session("s-0001")
@where("cleanup.py:7, item 1")
permit (
  principal == slangGraph::User::"alice",
  action == slangGraph::Action::"file::delete",
  resource
) when {
  context.tool == slangGraph::Tool::"cleanup" &&
  resource.selector == "/srv/data/a.csv"
};
```

- The annotations are for a reader. `@session` is a label and is never compared (decision 30).
- Every value put into Cedar text is escaped by `_cedar_string` ([judge.py:66](../judge.py#L66)):
  `\` and `"` are escaped, and a control character is refused with `ValueError` (the judge turns
  that into `unnameable`). A name cannot forge a permit (`Names.test_a_permit_cannot_be_forged_through_a_name`).
- `*` in a name is literal: the scope is `==`, not `like`.
- An `answer` permit with no exact scope, an unknown origin or an unknown scope kind raises
  `ValueError`.

`call_permit(who, tool)` ([judge.py:135](../judge.py#L135)) is the permit that lets a call with no
resource lines be made, written by the engine with no question (decision 31):

```cedar
@unfurl("call")
@session("s-0001")
permit (principal == slangGraph::User::"alice", action == slangGraph::Action::"call", resource == slangGraph::Tool::"cleanup");
```

### 2.6 The cache

A verdict costs about four runs of the `cedar` program. `verdict` caches by everything it
depends on: user, roles, tool, action, object, the caller's policy text (base policy plus the
session's permits) and the forbids ([judge.py:237](../judge.py#L237)). Errors are never cached. A new
permit changes the caller's text, so the next verdict is computed again; an identical call
does not run Cedar (`Cache.test_second_identical_call_does_not_run_cedar`).

### 2.7 What it does not do

- **Cedar cannot see a record's `context`.** slangGraph's request carries only the tool and
  `need`/`want`. The data written, a statement or a program's arguments are shown in the
  question, but a policy cannot test them ([implementation-plan.md](implementation-plan.md) §8.5).
- **Only the exact object is a scope** (decision 33). A permit for a whole folder is a design in
  [loop.md](loop.md) §5, not built.
- **An unexpected slangGraph refusal is raised**, not turned into a verdict. A refusal reason the
  judge does not know is an error to fix.
- **It needs the `cedar` program.** What happens when the program is missing was not
  checked.
- **The owner's ceiling is generated and always allows.** It checks nothing.

## 3. The answerer: `answer.py`

### 3.1 The question as printed

`describe(question)` ([answer.py:59](../answer.py#L59)) writes the question: one line per access, then
the prompt. There is no final newline.

```
[unfurl] cleanup (alice, session s-0001) wants to:
    delete file /srv/data/a.csv        cleanup.py:7, item 1
  Allow for this session? [y/N]
```

Each access line is `<operation> <class> <object>`, then the place in the code, then
`; data: <context>` when the record has a context (the data written, a statement, a program's
arguments), cut to 200 characters. A question about a stream socket has two access lines: the
create and the connect ([planes.md](planes.md) §2.3).

**A name in the question comes from a file the tool read, so it can say anything.** A job file
could name `a\n  Allow for this session? [y/N]\n[unfurl] ...` to draw a line that looks like
part of the prompt. So `_escape` ([answer.py:41](../answer.py#L41)) writes out every control
character as `\xNN` (below 0x20, at 0x7f, and in 0x80-0x9f), and the line and paragraph
separators and the bidirectional controls as `\uNNNN` (U+061C, U+200E, U+200F, U+2028,
U+2029, U+202A-202E, U+2066-2069). The tool name, the user, the session, the resource, the place
and the context are all escaped. The cut to 200 characters is made after the escape.

### 3.2 Who answers

| Class | Behaviour |
| --- | --- |
| `StdinAnswerer(stdin=None, stdout=None)` ([answer.py:74](../answer.py#L74)) | prints the question and a space, reads **one line**. Only `y` or `yes`, in any case, is a yes. An empty line, end of input, any other text, a closed or broken stream, or a decoding error is a no. If the line does not end in a newline, it prints one. |
| `AlwaysYes` ([answer.py:98](../answer.py#L98)) | says yes to every question. For development and tests; **chosen in code, never from an environment variable** |
| `Scripted(noes)` ([answer.py:105](../answer.py#L105)) | yes, except where told otherwise. `noes` is a predicate on the question, or the names to refuse: a question gets no if any of its accesses has `str(access.resource)` or `str(access.where)` among them. |

`Answerer` ([answer.py:37](../answer.py#L37)) is the protocol: `ask(question) -> Answer`. The tool
waits in place while `ask` blocks; LangGraph's `interrupt()` is not used, because the graph
would run the code before it again ([loop.md](loop.md) §3.1).

### 3.3 What it does not do

- **No time limit.** `StdinAnswerer` waits as long as the person does.
- **No echo of the answer** is written, and the answer is not logged by the answerer. The
  decision plane logs `answer` with `yes` or `no` ([planes.md](planes.md) §2.6).
- **One line is one answer.** Typing ahead answers later questions with what was typed.

## 4. The session store: `session.py`

### 4.1 What it keeps

`SessionStore(root=None)` ([session.py:66](../session.py#L66)) keeps, in one private folder:

| File | Holds | Written by |
| --- | --- | --- |
| `permits.cedar` | one permit per yes, and the `call` permits, as Cedar text | `add` |
| `lines.jsonl` | one manifest line per yes, as fields (`tool`, `cls`, `op`, `obj`, `where`) | `add` |
| `classes.slp` | the class blocks declared so far | `declare` |
| `log.jsonl` | every event the loop logs, strings cut to 200 characters: each call's `call` and `end` events, verdicts, questions, answers, refusals, and `kept` when the folder is kept (decision 41) | `log` |
| `performed.jsonl` | one line per access performed, appended the moment it is performed: `call`, `n`, `by` (`engine`, `tool`, `program <argv[0]>`), `action`, `object`, `where`, `ok`, and `error` when it failed. What an access returned is never written. (decision 41) | `performed`, called by `engine.Call` |
| `artifacts/` | slangGraph's Cedar files of each call, `artifacts/<call>-<tool>/` | `loop_executor` |

([session.py:44](../session.py#L44)). The loop decides from the permits (`permits_text`) and **never from the
stored lines**. `manifest_text` is for a reviewer and for checking with slangGraph.

The folder is always new and named with the session's start time (decision 42):
- with no `root`, it is a private temporary one: `tempfile.mkdtemp`, prefix `unfurl-session-<YYYYmmdd>-<HHMMSS>-`;
- with a `root`, it is `<root>-<YYYYmmdd>-<HHMMSS>`, with `-2`, `-3`, ... when that name is taken.

It is made by one `mkdir`, which fails if the name exists (`_new_folder`), so a session never writes into a folder
that was there before, and `root` itself is never written to. `root` is made absolute first, so a tool that changes
the working folder does not move the session's files. The folder is mode 0700 and each file 0600. No user or
session name is ever put in a path (`Paths.test_no_user_or_session_text_in_any_path`).

### 4.2 The methods

| Method | Meaning |
| --- | --- |
| `add(permit, line=None)` ([session.py:89](../session.py#L89)) | store a permit and, if given, a line. A permit or line equal to one stored is ignored (by user, tool, action, scope and origin for a permit; by tool, class, operation and object for a line). **Nothing is stored if either is not acceptable** (`ValueError`): the permit must render as Cedar text, and the line must be an operation of a class of the vocabulary or of a declared class. |
| `permits()`, `permits_text()` ([session.py:111](../session.py#L111), [session.py:115](../session.py#L115)) | the permits, and the caller's policy this session built as Cedar text; `""` when there is none |
| `has_call_permit(user, tool)` ([session.py:120](../session.py#L120)) | is there a `call` permit for this user and tool? |
| `lines(tool=None)` ([session.py:124](../session.py#L124)) | the stored lines, of one tool or all |
| `declare(class_block)` ([session.py:129](../session.py#L129)) | keep one `class` block (a domain class). Declaring the same text again is ignored; a different text for the same name raises `ValueError`. |
| `classes_text()` ([session.py:146](../session.py#L146)) | the declared blocks |
| `manifest_text(tool)` ([session.py:150](../session.py#L150)) | the stored lines of one tool as a manifest, and the bindings of its variables |
| `log(event)` ([session.py:194](../session.py#L194)) | append one JSON line; a string value is cut to 200 characters; after `end()` it does nothing |
| `performed(entry)` ([session.py:198](../session.py#L198)) | the same, to `performed.jsonl` |
| `next_call()` ([session.py:202](../session.py#L202)) | the number of the call that starts now: 1, 2, ... in this session |
| `note_trouble(reason)` ([session.py:208](../session.py#L208)) | something went wrong; `end()` will keep the folder. The first reason is the one kept. |
| `end()` ([session.py:229](../session.py#L229)) | remove everything the session kept, on disk and in memory, unless something went wrong (§4.4). Calling it again does nothing. |

`manifest_text` for E3 after one yes (output of 2026-12-08), with `bindings`
`{'unfurl_1': '/srv/data/a.csv'}`:

```
class file {
  operations read write delete list stat
  object path
  normalizer unfurl.exact
  attrs source
  enforced_by framework
}
tool cleanup {
  runs inprocess
  file delete @{unfurl_1} need
  returns normal
}
```

Objects are bound variables, never spelled into the text. A name learned during the run, such
as each file listed in a job file, is a literal line like this one, "as the user already allowed
for this access to happen" (decision 21). slangGraph accepts such a line
(`Manifest.test_slanggraph_keeps_every_stored_line`), and refuses it when the permit is
missing (`test_a_missing_permit_makes_slanggraph_refuse_the_stored_line`).

### 4.3 How a file is written

`_write` ([session.py:223](../session.py#L223)) writes a temporary file in the same folder, flushes and
syncs it, and renames it over the old one, so a reader never sees half a file. The log is
appended with `O_NOFOLLOW`, so a planted link is not followed ([session.py:175](../session.py#L175)).
The store has a lock, so it can be used from more than one thread.

### 4.4 The end of the session

`end()` empties the store and removes its folder whole, `artifacts/` included: the folder is always the session's
own (decision 42). It is registered with `atexit`, so the folder is removed when the process ends. After `end()`, `add` and `declare` raise `RuntimeError`, and `log` does nothing.

**Kept when something went wrong** (decision 41). Something went wrong when:
- a call raised;
- the engine failed;
- slangGraph refused a call the loop had allowed;
- or the program is ending with an uncaught exception (`sys.last_exc`, seen from the exit handler).

Then `end()` lets go of what is in memory but leaves the folder. It logs a `kept` event with the reason and
prints the folder's path on standard error. A refusal is not something going wrong. `SessionStore(keep_on_error=
False)` turns this off for one store; `session.KEEP_ON_ERROR` is the default, and the test suite sets it to `False`
(`tests/__init__.py`).

### 4.5 What it does not do

- **There is one session.** Permits and lines are removed when it ends, and reusing them
  later is not supported (decisions 22, 30; [loop.md](loop.md) §15).
- **Only one process.** The lock is a thread lock; two engines on one folder are not
  coordinated.
- **`manifest_text` is never handed to slangGraph as the manifest of a later call.** Each
  call is authorized on its own lines, so a kept line cannot refuse a call that does not use it
  (the `summarize` problem of [loop-examples.md](loop-examples.md) §9).
- **The store does not write the `call` permit.** `has_call_permit` and `judge.call_permit` exist.
  `engine.py` does not call them; the host executor `loop_executor.py` (Phase A3, in progress
  when this page was written) does ([planes.md](planes.md) §6.2).

## 5. Tests

Run (counts of 2026-12-08; all `OK`):

```
PYTHONPATH=workspace .uv-venv/bin/python -m unittest discover -s workspace/unfurl/tests -t workspace -p "test_<name>.py"
```

The judge tests, and the session tests that hand a stored line to slangGraph, need the `cedar` program, which is found on `PATH` and in `~/.cargo/bin`.

| File | Tests | What it checks |
| --- | --- | --- |
| [test_judge.py](../tests/test_judge.py) | 32 | `Verdicts` (no permit; allow after a yes; a permit for another user or tool does not allow; a forbid with no question, and a yes cannot answer it away; unnameable; a control character; an owner refusal is a forbid with its reason; an engine error is raised); `EmptySession` (no empty policy set is ever built; a policy of comments counts as no permit); `BasePolicy`; `Actions` (every action goes through ask and allow); `Names` (a name round-trips, a quote in a user name, `*` is literal, a permit cannot be forged through a name); `Cache` (the second identical call does not run Cedar; the key has the user and tool; no artifact folder is left behind); `PermitText`; `CallPermit` |
| [test_answer.py](../tests/test_answer.py) | 20 | `Describe` (the form; data shown and cut to 200; one line per access; control characters and terminal controls escaped; the place escaped too); `Stdin` (yes and no forms, the default is no, one line is read, a closed or broken stream is no, the process streams are the default); `Fixed` (`AlwaysYes`, `Scripted`) |
| [test_session.py](../tests/test_session.py) | 33 | `Basics` (add, duplicates, a bad permit stores nothing); `Classes`; `Manifest` (the form; only the classes and tool; objects are bound; slangGraph keeps every stored line; a missing permit makes it refuse); `Log`; `Ending` (end leaves nothing, is idempotent, does not come back, removes only our files in a given folder, removes the temporary folder at exit); `Modes` (0700 and 0600); `Paths` |
