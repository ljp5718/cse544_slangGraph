# The design in six points

Status: 2026-12-09; updated 2026-12-10, when decision 39 was built. A summary of the engine's design, built on the help-desk example of
[motivation.md](motivation.md). It covers:
1. the threat model;
2. the example, asked in order and out of order;
3. the two planes and their two orders;
4. how records are made, and when one can be asked;
5. which questions are asked first;
6. the limits.

Sources: the decisions of [DESIGN.md](../DESIGN.md) §4.0 (numbered "decision n"), [loop.md](loop.md) and the code.
**Real output** marks output produced by running the code (scratch scripts); the engine runs were re-run on
2026-12-10, after decision 39 (no reading ahead) was built. **My reading** marks a judgement that no decision
states.

## 0. Terms

| Term | Meaning |
| --- | --- |
| tool call | one call of a Python tool function with arguments, chosen by the agent: `close_ticket("T-42", "Refund issued.")` |
| access | one thing the call needs from outside the tool's own memory: open a file, delete it, connect to a host, run a program, read a variable |
| the analysis | our code that reads the tool's source with this call's arguments and lists every access the call can make, **without running the tool** |
| record | one item of the analysis's output: an access, a condition or an exit (§4) |
| program order | the order in which the tool reaches things when it runs |
| the user | the person at the terminal who answers questions; the authority |
| policy | Cedar rules written before the call: the tool owner's ceiling, the caller's permits, mandatory forbids. They are evaluated by slangGraph's authorizer. |
| question | what the user is asked when the policy has no permit for an access: "file::write /var/spool/outbox/T-42.eml ...?" |
| permit | what a yes adds: a Cedar permit for that action on that exact object, for the session (decisions 19, 33) |
| decision plane, execution plane | the part that checks and asks, and the part that runs the tool (§3) |
| in order, out of order | a question asked when the tool reaches its access, or as soon as it can be written (§2) |

## 1. Threat model

### 1.1 What is protected

The user's resources: files, databases, network services, devices (example 05's pump), and the data in them.

### 1.2 Who is trusted

| Party | Trusted? | What it does |
| --- | --- | --- |
| the agent (the language model choosing calls) | **no** | chooses which tool to call and with which arguments. It may have read hostile text (an email, a web page, a ticket) and act on it (prompt injection). |
| data read at run time | **no** | a file, a database row or a reply can name the next object: the email recipient comes from the ticket file. Whoever can write that data chooses where the email goes. |
| the tool's code | **yes, for now** (DESIGN.md §10, the user, 2026-12-07) | honest code written by the developer, as slangGraph already treats in-process tools ("intentionally trusted"). The danger is not malice: an honest tool, steered by its arguments or its data, does more than the user wants on this call. |
| the user | yes: the authority | answers questions. A yes is final. |
| the policy | yes | written in advance; decides without asking where it can |
| our engine: the analysis, the two planes, Cedar | yes (the trusted base) | must be correct. A missed access is a bug (decision 16). |
| the operating system | yes | for compiled programs, seccomp stepping relies on it |

### 1.3 Attacks in scope

1. **Steered arguments.** The agent calls an honest tool with arguments the user would not approve: another
   customer's ticket, a path outside the job.
   - **Defence:** every access is decided for its exact object, with this call's real argument values. There is
     no boundary inferred once for all calls (decisions 15, 33).
2. **Steered data.** A value read during the call chooses a later object or the data sent: the recipient of
   the email, a file list in a job file.
   - **Defence:** a question that depends on such a value is asked only once the value is known, and shows it
     (§4.5).
3. **Damage from a late no.** The user refuses one step after earlier steps were already performed, which
   leaves a half-done change that cannot be undone (§2).
   - **Defence:** questions out of order (§3), so a no comes before every write it does not depend on.
4. **Asking about everything a tool might do**, which trains the user to say yes.
   - **Defence:** only this call's accesses are asked about. Code this call cannot reach is never mentioned
     (pruning, §4.2).

### 1.4 Out of scope (assumptions)

- **Malicious tool code**, written to hide accesses from the analysis. The loop has no enforcer (decision 16);
  the run-time monitor is an optional failure analysis.
- **Inputs that change a message's shape** (a newline in a value that sends two commands). Postponed
  (DESIGN.md §10).
- **Sequences of calls**: archive, then delete, then email as three separate tool calls. Each call is decided
  alone.
- **The user saying yes to something harmful.**
- **Where data read flows to** (information flow). A write's question shows its data, but secrets are not
  tracked.

### 1.5 What the design promises

| | Promise | Where |
| --- | --- | --- |
| G1 | nothing is performed before it is allowed, reads included | R4 (§5.2), decision 4 |
| G2 | every access the call makes is in the analysis, by name or as `unknown` | decision 16; **does not fully hold today** (§6) |
| G3 | the writes performed are a prefix of the writes the tool would perform alone, in the same order | decision 28, [implementation-plan.md](implementation-plan.md) §2.8 |
| G4 | a question waits only for the accesses whose results it needs | decisions 29, 39 (§4.5) |
| G5 | errors in the engine refuse the call (fail closed) | DEVLOG, "engine errors fail closed" |

## 2. The example: in order and out of order

### 2.1 The tool

[examples/motivation.py](../examples/motivation.py): one call closes a support ticket, with five accesses.

```python
def close_ticket(ticket_id: str, resolution: str) -> str:
    """Close a support ticket: archive it, tell the customer, and record it in the audit log."""
    open_path = under("srv/helpdesk/open", f"{ticket_id}.json")
    with open(open_path) as f:                                                  # A1 read the ticket
        ticket = json.load(f)
    ticket.update(status="closed", resolution=resolution)
    with open(under("srv/helpdesk/closed", f"{ticket_id}.json"), "w") as f:     # A2 write the archived copy
        json.dump(ticket, f)
    os.remove(open_path)                                                        # A3 delete the open ticket
    with open(under("var/spool/outbox", f"{ticket_id}.eml"), "w") as f:         # A4 queue an email to the customer
        f.write(f"To: {ticket['customer']}\nSubject: Ticket {ticket_id} closed\n\n{resolution}\n")
    with open(under("var/log/helpdesk/audit.log"), "a") as log:                 # A5 one line in the audit log
        log.write(f"{ticket_id} closed\n")
    return "closed"
```

The call is `close_ticket("T-42", "Refund issued.")`, and the ticket's customer is `bob@example.com`. The user is
happy for tickets to be closed, but **does not want this agent to email customers**.

A2 and A4 write data computed from the ticket, so their questions need A1's result. A1, A3 and A5 need only the
arguments and constants (real records in §4.3).

### 2.2 Three ways to ask

| Way | When each question is asked | In this example |
| --- | --- | --- |
| in order | when the tool reaches the access: a prompt at each step | the no to the email comes after two writes (§2.3) |
| all before running | every question before the tool starts | A4 cannot show its recipient yet: the user would approve "write something to the outbox" |
| **out of order (ours)** | each question as soon as everything it shows is known | the no comes before any write (§2.4) |

### 2.3 In order

This is what a prompt at each access gives. It is not a mode of the engine; this transcript is written by hand:

```
Q1  read /srv/helpdesk/open/T-42.json ?             yes  → the tool reads the ticket
Q2  write /srv/helpdesk/closed/T-42.json ?          yes  → the archived copy is written
Q3  delete /srv/helpdesk/open/T-42.json ?           yes  → the open ticket is deleted
Q4  write /var/spool/outbox/T-42.eml
    "To: bob@example.com ... Refund issued." ?      no   → the call is refused
```

The result is a half-closed ticket. It is archived and gone from the open tickets, but the customer was not told
and the audit log has no line. Nothing can be undone (decision 12).

### 2.4 Out of order

```
before running        Q1 read the ticket ?                              yes
                      Q2 delete the open ticket ?                       yes
                      Q3 write the audit log ?                          yes
the tool reads the ticket (A1) → the customer is now known
                      Q4 write the archived copy ?                      yes
                      Q5 queue the email "To: bob@example.com ..." ?    no  → refused
```

The result: nothing is changed. Real output (the engine with real Cedar, a no to the outbox, from
[motivation.md](motivation.md) §4, re-run on 2026-12-10):

```
Q1: file::read /srv/helpdesk/open/T-42.json
Q2: file::delete /srv/helpdesk/open/T-42.json
Q3: file::write /var/log/helpdesk/audit.log
Q4: file::write /srv/helpdesk/closed/T-42.json
Q5: file::write /var/spool/outbox/T-42.eml
end: refused at a stop | performed: [('file::read', 'engine')]
```

The tool reaches the read at line 23; the engine performs it there and hands the tool the copy (`'engine'`),
then the two questions that needed the ticket are asked inside that stop, and the no refuses the call before
line 26. Before decision 39 the engine read the ticket ahead of the tool, and the end was "refused before
running"; the questions and the files are the same.

### 2.5 What changed

The five questions are the same. Only their timing relative to the writes changes. Writes already performed when
each question is asked:

| Question | In order | Out of order |
| --- | --- | --- |
| read the ticket | 0 | 0 |
| write the archive | 0 | 0 |
| delete the open ticket | 1 | 0 |
| queue the email | 2 | 0 |
| write the audit log | 3 | 0 |

### 2.6 Do real tools look like this?

Several well-known tools make more than one change in one call ([motivation.md](motivation.md) §7):
- AutoGPT `write_to_file` overwrites the file, then appends to its log;
- CrewAI `FileWriterTool` creates the folder before checking the file;
- the MCP GitHub server's `push_files` makes four requests and moves the branch, forced, last.

Most toolkit tools wrap a single call. How common the pattern is has not been measured.

## 3. Two planes, two orders

### 3.1 The planes

Decision 37 (the user: "we have a decision plane where we check for permissions and an execution plane where
code is actually executed and the order for both differs"):

| | Decision plane | Execution plane |
| --- | --- | --- |
| Job | decide each record: Cedar, then the user | run the tool, and so perform its accesses |
| Order | **out of order**: by readiness (§4.5), ties in program order | **in order**: program order, always |
| Touches resources | never | yes: the only part that does |
| Owns | the permits, the questions and answers, the refusal | `known`: the results of the accesses performed |
| Code | [decide.py](../decide.py) | [execute.py](../execute.py), [twin.py](../twin.py); for programs [programs.py](../programs.py) |

### 3.2 Why asking can go out of order

Asking changes nothing in the world: a yes only adds a permit (R1). So a question can be asked as early as it can
be written, wherever its access sits in the code (decision 29).

### 3.3 Why performing must stay in order

Performing changes the world and cannot be undone (decision 12). So:
- **Writes**: only the tool performs them, when it reaches them, after everything before them has run (R5,
  decision 24). Asking never skips code. The user: "if we do a write on line 9 or line 12, and we have asked
  permission for this line9/12, then all reads and writes before it should happen".
- **Reads**: not done ahead either (decision 39). A read done early might see a different state than the tool
  would, and whether an earlier write changes what a later read sees cannot be known from our side. A send to a
  socket can reach a server that writes the very database we would read early, and sockets cannot be listed or
  inspected for that. Heuristics for it were rejected.

### 3.4 How they wait for each other

| Who waits | For whom | Why |
| --- | --- | --- |
| a question | the execution plane | it needs a result ("needs the value of", §4.5) |
| an access | the decision plane | nothing is performed before it is allowed (R4) |
| an access | earlier accesses | program order, and `after @n` (a handle's opener first) |

Under decision 39 they exchange three messages:
- `reached(a)`, from execution: the tool is at `a` and it is not decided yet;
- `result(a, r)`, from execution: `a` was performed and gave `r`;
- `refuse`, from decision: perform nothing more.

Until 2026-12-10 there was a fourth, `fetch` (read ahead); decision 39 removed it.

The example under decision 39:

```
decision plane                                       execution plane
analyse; ready: A1, A3, A5
  A1 read ticket ................ yes
  A3 delete open ticket ......... yes
  A5 audit line ................. yes
                                                     tool starts; line 23, A1 allowed: performs the read
                                ◄── result(A1) ─────
analyse again; A2, A4 now ready
  A2 archive .................... yes
  A4 email to bob@example.com ... no  ── refuse ───►
                                                     still at line 23's stop: raises Refused; nothing
                                                     more is performed
```

### 3.5 What is preserved

The writes performed are a prefix of the writes the tool would perform alone, in the same order (G3). The
decision plane can only stop the tool, never change what it writes or the order it writes in. After a no, every
stop raises `Refused` and performs nothing, so the tool's own `except` and `finally` blocks cannot perform
anything either.

## 4. Records: how they are made, and when one can be asked

### 4.1 The three tuples

The analysis outputs a sequence `S` in program order. Each item is one of (decision 27):

```
access     a = ⟨where, action, resource, context, when⟩
condition  c = ⟨where, test⟩
exit       x = ⟨where, when⟩
```

| Field | Meaning | Example |
| --- | --- | --- |
| `where` | the place: the expression's file, start and end; the helper call sites walked through (`via`); the loop pass (`item`); the index among the accesses of one call (`part`). It names the record. | `motivation.py:29` |
| `action` | `class::operation` | `file::write` |
| `resource` | the object, by its canonical absolute name | `/var/spool/outbox/T-42.eml` |
| `context` | what else the question shows: the data written, a statement, a program's arguments | `"To: bob@example.com ..."` |
| `test` | what an `if`, `while`, `match`, `assert` or `except` decides on | `ticket['status'] == 'closed'` |
| `when` | what must hold for the item to happen: `c = v` (condition `c` has value `v`) and `after @n` (access `@n` performed first, because this access goes through the handle it opens). `always` is the empty set. | `{variant.py:22 = True}` |

`resource`, `context` and `test` are **expressions**, each one of:
- a **value** the analysis has computed;
- a **text with its reads**: the accesses whose results it is computed from. `reads` may also hold `run`, for a
  value only the running tool has, such as the clock.

Nothing else is stored. Everything in §4.5 is derived from these fields and the position in `S` (the user's
rule: the smallest tuple, derive the rest).

### 4.2 How the analysis makes them

The analysis reads the tool's source as a syntax tree (`ast.parse`) and walks it with **this call's real argument
values**. It computes what it can and carries the rest as unknown, remembering which accesses each unknown value
comes from. This is partial evaluation: the tool is specialised to these arguments, and is never run
([analyzer.md](analyzer.md) §0, §11).

Statements never touch the outside world; only calls do. So:

| In the tool | What the walk does | Record |
| --- | --- | --- |
| a call the catalogue knows (`open`, `os.remove`, `subprocess.run`, `socket.connect`, ...) | computes the object from the arguments' values; does not call it. The value it returns is unknown, and reads this access. | an **access** with the `when` of the current path |
| a pure call (`len`, `os.path.join`, `json.loads`, string methods) or an operator on plain values | computes it for real | none |
| a function or method of the tool's own code | walks into it; `via` records the call site | none of its own |
| any other call (a library not modelled) | — | an access `unknown::call`, which is asked |
| `if` / `while` / `match` / `assert` whose test is **known** | walks only the branch taken. The other is never visited, so its accesses are never asked (pruning). | none |
| ... whose test is **unknown** | walks both branches; everything inside gets `c = true` or `c = false` in its `when` | a **condition** |
| `try` / `except` | each handler is a condition "the body raised ..." | a condition |
| `return` of the tool, an uncaught `raise`, `sys.exit()` | — | an **exit**, with the `when` of its path |
| `for` over a known collection of at most 64 items | unrolls it: one pass per item, numbered in `where.item` | one record per pass |
| `for` over something unknown (or longer) | walks the body once | a **template** record for every pass; unrolled once the collection is known |
| a write through a file handle (`f.write(...)`) | adds the data to the `open`'s record | the open's `context` |
| an access through another handle (a socket, a database connection) | — | `after @opener` in its `when` |

After each result comes back, the analysis runs again with that result in `known`. Values become known, branches
are pruned, loops unrolled, and records get values.

### 4.3 The records of the example

Real output of `specialize.analyse(close_ticket, {"ticket_id": "T-42", "resolution": "Refund issued."}, {})`:

| `where` | `action` | `resource` | `context` | `when` | needs | hops |
| --- | --- | --- | --- | --- | --- | --- |
| motivation.py:23 | `file::read` | `/srv/helpdesk/open/T-42.json` | — | always | — | 0 |
| motivation.py:26 | `file::write` | `/srv/helpdesk/closed/T-42.json` | waits: data computed from :23 | always | :23 | 1 |
| motivation.py:28 | `file::delete` | `/srv/helpdesk/open/T-42.json` | — | always | — | 0 |
| motivation.py:29 | `file::write` | `/var/spool/outbox/T-42.eml` | waits: data computed from :23 | always | :23 | 1 |
| motivation.py:31 | `file::write` | `/var/log/helpdesk/audit.log` | `'T-42 closed\n'` | always | — | 0 |
| motivation.py:33 | exit | | | always | | |

There are no conditions: the tool has no `if`. The writes through `f` and `log` are the `context` of their
`open`.

### 4.4 A variant with a condition and an exit

The variant (a scratch file, not in `examples/`) adds two lines to the tool. It returns early if the ticket is
already closed, and emails only if `notify` is set and the customer has not opted out:

```python
    with open(open_path) as f:                          # line 14  read
        ticket = json.load(f)
    if ticket["status"] == "closed":                    # line 16  condition, waits on the read
        return "already closed"                         # line 17  exit
    ...                                                 # line 19 archive, line 21 delete
    if notify and not ticket.get("opt_out", False):     # line 22  condition
        with open(under("var/spool/outbox", ...)) ...   # line 23  email
    with open(under("var/log/helpdesk/audit.log"), "a") # line 25  audit
```

Real output with `notify=True`:

| Item | Fields | needs | hops |
| --- | --- | --- | --- |
| access :14 | `file::read /srv/helpdesk/open/T-42.json`, always | — | 0 |
| condition :16 | test waits: `ticket['status'] == 'closed'`, reads :14 | | |
| exit :17 | when `{:16 = True}` | | |
| access :19 | `file::write .../closed/T-42.json`, data waits on :14, always | :14 | 1 |
| access :21 | `file::delete .../open/T-42.json`, always | **:14** | 1 |
| condition :22 | test waits: `notify and (not ticket.get('opt_out', False))`, reads :14 | | |
| access :23 | `file::write .../outbox/T-42.eml`, data waits on :14, when `{:22 = True}` | :14 | 1 |
| access :25 | `file::write .../audit.log`, `'T-42 closed\n'`, always | **:14** | 1 |
| exit :27 | always | | |

- The delete (:21) and the audit line (:25) need nothing from the ticket themselves. They still wait on the read,
  because the exit at :17 comes before them and depends on it (next section).
- With `notify=False`, condition :22 is decided by the argument. The walk never enters the email branch, so the
  access at :23 is **not in `S` at all**, and condition :22 is not listed.

### 4.5 When one access can be asked

All of these are derived ([records.py:473](../records.py#L473) onwards):

| Derived | Definition |
| --- | --- |
| needs(a) | the reads of a's `resource` and `context`; of the conditions in its `when`; and of the conditions of every exit before it that is not ruled out |
| waits(a) | needs(a), what those accesses need, and so on: the whole chain |
| hops(a) | how many accesses in waits(a) are not performed yet |
| **ready(a)** | hops(a) = 0: its object, its data and whether it happens are all known. **It can be asked now.** |
| pruned(a) | a condition it requires has the other value, or an exit before it is taken. It never happens on this call and is never asked. |
| released(a) | every access before it in `S` is performed or pruned. Only then may the tool perform it. |

There are two kinds of dependency (decision 28):
- **"needs the value of"** (`reads`) delays the question, and so the performing. It is what `waits` and `hops`
  count.
- **"happens after"** (program order, `after @n`) delays only the performing.

**Why exits count** (the user, 2026-12-07: "if something stops tool execution let us just stop it before asking
for more permissions that may not be needed"). In the variant, if the ticket is already closed the tool returns
at :17, and the four later questions would be wasted. So they wait for the read that decides the exit. Real
engine run, ticket already closed: **one question** (the read), then the tool returns `"already closed"`
(§5.5).

**Why the whole chain.** A job file named by a variable lists files to delete. Each delete needs the job read
directly, but the job read needs the variable. So two accesses must be performed first: hops is 2.

## 5. Which permissions are asked first

### 5.1 One round of the decision plane

([decide.py:137](../decide.py#L137))

```
round(S, known):                       S = the analysis with the results known so far
  1. forbid sweep: for every ready, not-pruned record (and its domain request, if any):
       Cedar forbids it → refuse the whole call now, before asking anything,
                          even about records earlier in program order
  2. for each record in program order:
       skip it if performed, pruned, a template, of unknown object, or already allowed
       not ready → "peek": if the session's permits already allow it, mark it allowed;
                   ask nothing and refuse nothing (it may still be pruned)
       ready     → its group (decision 38): the access that opened its handle and every ready write through it
                   Cedar on each member:  allow → allowed
                                          forbid → refuse the call
                                          no permit → into one question
                   ask the user: yes → add a permit for each member (exact object)
                                 no  → refuse the call
```

### 5.2 The rules

| Rule | Plane | Statement |
| --- | --- | --- |
| R1 acquire | decision | a record is allowed by a Cedar allow or a yes. A yes only adds a permit. |
| R2 ask when ready | decision | a question is asked at the first moment its record is ready, wherever it sits in the code. A pruned record is never asked. |
| R3 ties | decision | records ready together are asked in program order |
| R4 permission first | between | nothing is performed before it is allowed |
| R5 writes in order | execution | a write is performed only by the tool, when released |
| R6 reading ahead | — | **dropped by decision 39** (removed from the engine on 2026-12-10) |
| R7 performed once | execution | a repeatable read is performed once, by the engine at the tool's own place, and the tool gets that copy; a script runs the copy that was analysed |

### 5.3 When a round runs

- **Before the tool starts.** Every question that needs nothing from the run is asked here: A1, A3, A5 in the
  example.
- **After each result** that a record not yet allowed waits on. In the example, the read's result makes A2 and
  A4 ready. They are asked before the tool goes on.
- **When the tool reaches a record that is not allowed yet.** It waits there, at that line, for the answer
  (decision 20).

So the tool stops only where a question needs something that only running the tool can give:
- the result of a write (E6: how many rows an `UPDATE` changed);
- a read that comes after a write in the code (decision 39);
- a value only the tool computes.

### 5.4 Why program order among the ready ones

Any no ends the call. So among questions that are all ready, no order saves questions on average. Program order
keeps a handle's opener before the accesses through it (E6: the connection before the `UPDATE`), and matches how
the user reads the code. A Cedar forbid needs no answer, so the forbid sweep checks it before any question
(§5.1 step 1). That way a call that can never complete is refused before the user answers anything.

### 5.5 Real runs of the variant

**Real output** (the engine, real Cedar, the variant of §4.4, the email refused; re-run on 2026-12-10):

```
ticket open, notify=True:   Q1 read; Q2 archive; Q3 delete; Q4 outbox → no
                            end: refused at a stop; performed: only the read (by the engine, at line 14)
ticket already closed:      Q1 read
                            end: returned 'already closed'; one question instead of five
ticket open, notify=False:  Q1 read; Q2 archive; Q3 delete; Q4 audit  (the email is never asked)
                            end: returned 'closed'
```

## 6. Limits

| Limit | What it means | Source |
| --- | --- | --- |
| **Some questions must come after writes** | a question that needs a write's result, or a value read after a write, is asked after that write, in any scheme. Out of order moves every other question forward, but not these. | decision 39; [motivation.md](motivation.md) §6; E3, E6 |
| **No undo** | a no after some writes leaves them done | decision 12 |
| **A no ends the whole call** | the tool cannot skip one step and go on: a half-done change is what the design avoids | loop.md §3 |
| **An early exit delays later questions** | they wait for the read that decides the exit: fewer questions, but later ones (§4.5) | decision 28 |
| **Questions are about names** | a name is resolved (symbolic links, `..`) when the analysis runs. What it points to, or what the file holds, can change before the tool uses it: another process can change it. A stop that sees a different access asks again (decision 34), but changed content is not seen. Resolving a name asks the file system about its folders before any question; decision 15 does not count that as an access. | my reading; [loop.md](loop.md) §5, [analyzer.md](analyzer.md) §13.6 |
| **Coarse classes for HTTP and SQL** | an HTTP request is `net::connect host:443`, so the GitHub push's four requests are one question; SQL is `db::read`/`db::write` on the connection. Domain classes exist only for JSON over sockets. The language-model design is not built. | [domain.md](domain.md) §7, [domain-llm.md](domain-llm.md) |
| **One question per object** | a yes covers the exact object (decision 33): fifty files are fifty questions, except writes through one handle (decision 38) | decisions 33, 38 |
| **The analysis can miss accesses** (G2 does not fully hold) | hidden calls on the tool's own objects (`C + 1`, `with C:`) give no record; open audit defects A1–A8, L1, L2; library code is not walked, so its calls are asked as `unknown::call`, which tells the user little; loops past 64 items stay templates | [analyzer.md](analyzer.md) §0.5; DEVLOG, audit entry |
| **No enforcer** | an access the analysis misses is not checked at run time; the monitor is optional | decision 16 |
| **Compiled programs** | stepped at system calls, with open defects P1–P4 (a thread can swap a path after the decision, and others) | [programs.md](programs.md); DEVLOG, audit entry |
| **Trusted tools; one call at a time** | a malicious tool, inputs that change a message's shape, and sequences of calls are out of scope (§1.4) | DESIGN.md §10 |
| **Not measured** | how often real tools have several changes in one call | [motivation.md](motivation.md) §7 |
