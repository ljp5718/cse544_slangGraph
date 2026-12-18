# Domain classes made with a language model (design, not built)

Status: 2026-12-09. **A design only: no code is written for it.** The user observed that a deterministic parser of
HTTP requests and SQL statements cannot give proper classes, and asked for a language model that builds domain
models from docstrings, type annotations and the messages a tool sends. This page is the lead's design for that,
written at the user's request.

- It would revise one rule of the current design: "a language model may only name a class" (decision 36 of
  [DESIGN.md](../DESIGN.md) §4.0, [loop.md](loop.md) §10). §3 says how.
- It fits decision 39 (questions out of order, execution in order) and changes what a question waits for. §10
  says how.
- Two decisions are open for the user (§15).
- Facts about today's code were checked on 2026-12-09 and are linked. Facts about the Claude API (§12) come from
  the Claude API reference read on the same day. Everything else is a proposal, and "my reading" marks a
  judgement.

## 0. Terms

| Term | Meaning |
| --- | --- |
| record | an access record `⟨where, action, resource, context, when⟩` (decision 17, [records.md](records.md)). The analysis outputs one per access, in program order. |
| basic request | a record as Cedar sees it with the built-in classes: `file::write /srv/x`, `net::connect api.github.com:443`, `db::write helpdesk.db`. |
| domain class | a Cedar entity type with its actions, about the thing the tool works on: `pump`, `Branch`, `Ticket`. Today only [`domain.identify`](../domain.py#L169) finds one ([domain.md](domain.md)). |
| domain request | `⟨action, object, context⟩` in a domain class: `Branch::move` on `octo/site:main`, context `force true`. |
| carrier | the call that sends a request: `requests.patch(...)`, `cursor.execute(...)`, `sock.sendall(...)`. |
| template | the shape of the requests one carrier can send: constant parts, and holes filled at run time. |
| hole | a part of a template filled at run time. Its **range** is *finite* (a `bool`, a `Literal`, an `Enum`, a set the code checks) or *open*. Its **source** is an argument, the result of an earlier access, or a value known only at run time (`time.time()`). |
| object holes | the holes that say *what* is affected. They form the domain request's object. |
| switch holes | the finite holes. They are always part of the operation (§8, rule 4). |
| content holes | open holes the permit does not bind: file text, an email body, a commit id. |
| bound holes | open holes the permit binds by value. This is the default (§8, rule 6). |
| template table | for one version of a tool: each template with its `⟨action, entity type, object holes, content holes, label⟩`. It is stored. |
| install time / call time | install time: once per version of a tool, before it is ever called. Call time: each call. |
| `needs`, `ready` | [records.py:473](../records.py#L473), [records.py:526](../records.py#L526): what a record's question needs (the reads behind its fields and its conditions), and whether all of it is performed, so the question can be asked now. |

## 1. Why: what today's classes cannot say

What today's code records for the calls that matter here (checked 2026-12-09):

| Call in a tool | Record today | Lost |
| --- | --- | --- |
| `requests.get/post/patch/...(url, json=...)` | `net::connect api.github.com:443`: the URL, named by its host and port, and no context ([catalog.py:226](../catalog.py#L226), mapped at [catalog.py:821](../catalog.py#L821)) | the method, the path, the body |
| `urllib.request.urlopen(url)` | the same, or a file read for `file:` URLs ([catalog.py:230](../catalog.py#L230)) | the method, the path, the body |
| `http.client.HTTPSConnection(host)`, then `conn.request(method, path, body)` | `net::connect host:443` for the connection ([catalog.py:811](../catalog.py#L811)); `conn.request(...)` adds no record | the requests made on it |
| `httpx.*` | not catalogued: `unknown::call` | everything |
| `cursor.execute(sql, params)` (sqlite3) | `db::read` or `db::write` on the connection ([catalog.py:1270](../catalog.py#L1270); read or write from the statement's first word, [catalog.py:1183](../catalog.py#L1183)) | the table, the columns, the rows |
| `sock.sendall(json_bytes)` | `net::send <address>` with the message as context; a domain class only when `identify` finds one ([domain.md](domain.md) §2) | nothing, but only JSON messages are understood ([domain.md](domain.md) §7) |

Checked by running `specialize.analyse` on the push tool of §10.1 and on an `http.client` version of its last
request (2026-12-09, scratch files): the push tool gives four records, each `net::connect 'api.github.com:443'`
with no context and no reads; the `http.client` version gives one.

Docstrings are read today ([domain.py:639](../domain.py#L639)), but only for the one-line reason shown in a
question and for a check that the prose names no operation the code lacks.

**What a parser can say, and what it cannot.** A parser can turn a request into
`PATCH /repos/octo/site/git/refs/heads/main {"sha": "...", "force": true}`, or a statement into
`UPDATE tickets SET status='closed' WHERE id=?`. It cannot say:
- that the first moves branch `main` and can drop commits;
- that its object is the branch `octo/site:main`, not the repository `octo/site`;
- that the second means "close ticket T-42".

That is meaning, and it takes reading the docstrings, the annotations and the names. A language model can do
that reading. The user is right on this point.

## 2. The split

| Who | What it says | When |
| --- | --- | --- |
| the analysis (deterministic, exists) | what is sent, and when each part of it is known | install time (with marker arguments) and call time (with the real arguments) |
| the model (new) | what it means: the names, the entity types, which holes are the object, which are content | install time only |
| fixed rules (new, deterministic) | which requests count as the same operation; whether a request reads or writes | install time |
| the decision plane (exists) | Cedar, the questions, the permits | call time, with no model |

**Why the model must not classify each call.** This is where my reading differs from "an LLM classifies the
requests":
1. **Injection.** At call time the model would see the agent's arguments and data read at run time. A string
   placed there could choose its own class.
2. **Grouping is a decision, not a name.** Requests filed under the same action are covered by the same permit.
   If `force: true` and `force: false` are both filed under `push`, a yes to an ordinary push also allows a
   forced one. So the model may propose names, but the grouping is fixed by a rule (§8, rule 4).

## 3. What this changes in the current design

The current rule (decision 36, [loop.md](loop.md) §10, [domain.md](domain.md) §6): "A language model may only
name the class and write the explanation; the permit stays bound to the parsed bytes", and "sending a program's
strings to a model outside the machine is off unless the user switches it on". Decisions 11 and 25 say that domain
classes come from the code's own words (names, annotations, docstrings, constant sets, the message built), before
any checking or asking.

This design keeps decisions 11 and 25 and changes decision 36's rule in one way. **The model would model, not
only name.** It chooses the entity type, and which holes are the object and which are content. Those choices
decide what a permit covers, so:
- every choice that can be checked is checked (§8);
- the one that cannot be checked fully, calling a hole "content", is shown in a one-time review (§8, rule 7);
- the rest of the rule stays: off unless switched on, and the permit is bound to the parsed request, not to the
  model's words.

## 4. Where it sits

```
INSTALL TIME (once per tool version)
  tool source ─► 1 analysis with marker arguments ─► templates ─┐
  docstrings, annotations, policy's names ──────────────────────┴─► 2 dossier
                                                                       │
                                 3 the model proposes (structured JSON) ◄┘
                                                │
                     4 deterministic checks ────┴─► template table (stored, keyed by a hash of the source)
                                                                     │
CALL TIME (every call: what is built today, plus one lookup)         │
  analysis with the real arguments ─► records (each hole an Expr that knows its reads)
                                          │                          │
                                          └─► lens: record + template table
                                                 = domain request ⟨action, object, switches⟩
  permission plane: asks every question that has what it needs   (out of order, decision 39)
  execution plane:  performs in program order; at each carrier the real request must match (§9)
```

The analysis runs twice. The model sees only what install time produces, and never sees a call.

## 5. Step 1: templates (the analysis; deterministic)

This is the prerequisite, and it is useful even with no model: it gives better basic questions too.

**The carrier keeps the parsed request.** The carrier's record keeps, besides its basic fields, the template it
comes from and **one `Expr` per hole**. Each `Expr` has its own `reads`, so the analysis knows the source of each
hole separately. Today the whole message is one `Expr`, so one unknown part makes the whole message unknown
(that is why [`request_of`](../domain.py#L117) needs `context.has_value`).
- **HTTP**: taken at the catalogued call (`requests.*`, `urlopen`, `http.client` requests), where the method, URL
  and body are plain arguments, before any encryption.
  - The URL is split into scheme, host, port, path segments and query.
  - A JSON body is flattened into field paths (`body.force`, `body.tree[].path`).
  - Header names are kept and their values dropped, since they hold credentials.
- **SQL**: the statement text with its `?` placeholders. A parser for the common shapes gives the kind, the
  tables, the columns set, and the columns compared in `WHERE`. A statement it cannot parse gets no template.
  The standard library has no SQL parser, so this is a choice to make when it is built.
- **JSON over a socket**: as `identify` reads it today ([domain.md](domain.md) §2), with the message's fields as
  holes.

**How a template is made.** The tool is analysed once with marker arguments, as
[`_confirm`](../domain.py#L769) does today: a distinct marker in each argument, so each hole can be traced to the
argument that fills it. The walk goes both ways at a condition the markers leave undecided (as it does now), so
one run reaches every carrier the tool can reach. A hole's range comes from the code:
- `bool`, `Literal`, `Enum` annotations, or a set the code checks, as
  [`_operations_checked`](../domain.py#L460) and [`_annotated`](../domain.py#L528) find today, make it finite;
- anything else makes it open.

An example: a Python tool like the MCP GitHub server's `push_files` (§10.1), its last request:

```
T4  carrier  requests.patch at line 13
    PATCH https://api.github.com/repos/{owner}/{repo}/git/refs/heads/{branch}
    body {"sha": {body.sha}, "force": true}
    owner, repo, branch : open, from arguments
    body.sha            : open, from the result of line 11 (T3, a POST)
    body.force          : the constant true: part of the template, not a hole
```

**Compiled programs get no HTTP templates.** A stepped program's bytes are seen at the socket ([programs.md](programs.md)),
and for HTTPS they are already encrypted there: TLS runs inside the process. The kernel's own TLS could change
that, but it is off by default. Python tools are not affected, because their requests are taken at the library
call.

## 6. Step 2: the dossier (what the model sees)

All of it is static, and fixed before any call:
- the templates of step 1, with their holes, ranges and sources;
- the tool's source and the source of the tool's own functions it calls, with line numbers;
- docstrings, annotations (including Pydantic field descriptions, `Literal` and `Enum` values) and constants;
- the entity types and actions the given policy already names (the course's policies may fix names).

What it never contains: real argument values, data read at run time, or anything from a call. So nothing an agent
or a stored file supplies at run time can reach the model.

The dossier is written to disk next to the template table, so the user can see exactly what was sent. Sending it
to a model outside the machine is off unless the user switches it on, as today's rule says. Constants that look
like credentials are left out.

## 7. Step 3: the model's proposal

For each template the model returns one tuple:

```
⟨template, action, entity type, object holes, content holes, label, evidence⟩
```

For each entity type it returns `⟨name, how its id is built from holes, one line saying what it is⟩`. Evidence is
a list of `⟨line, quoted text⟩`.

Nothing else comes from the model. Switch holes are not in the tuple: they are all the finite holes, found by the
analysis. Bound holes are the open holes that are neither object nor content.

For T4:

```json
{
  "entity_types": [
    {"name": "Branch", "id": "{owner}/{repo}:{branch}",
     "description": "A branch of a GitHub repository.",
     "evidence": [{"line": 3, "quote": "branch: str"},
                  {"line": 4, "quote": "Push files to a branch in one commit."}]}
  ],
  "templates": [
    {"template": "T4", "action": "move", "entity_type": "Branch",
     "object_holes": ["owner", "repo", "branch"],
     "content_holes": ["body.sha"],
     "label": "Move branch {branch} of {owner}/{repo} to the new commit",
     "evidence": [{"line": 13, "quote": "requests.patch(f\"{base}/refs/heads/{branch}\""}]}
  ],
  "unclassified": []
}
```

The schema is flat, with no recursion, so it fits the limits of structured outputs (§12).

## 8. Step 4: the checks (the model proposes, the rules decide)

1. **Schema.** The answer matches the schema. Structured outputs guarantee this; it is checked again in code.
2. **Evidence.** Every cited line exists, and the quoted text appears on it.
3. **Coverage.** Every template gets exactly one action, or is in `unclassified`. Every hole named exists in its
   template, and no hole is both object and content.
4. **Switch rule.** Every finite hole is part of the operation, whatever the model says. The domain request
   carries its value (`force true`), and a permit binds it. The model cannot merge `force: true` with
   `force: false`, so the grouping is never the model's choice.
5. **Read or write comes from the protocol, never from the model.** GET, HEAD and `SELECT` read; POST, PUT,
   PATCH, DELETE and the other statements write. The question shows this beside the model's label. A docstring
   that says "check the status" cannot hide a PATCH.
6. **Open holes are bound by default.** An open hole goes unbound (content) only when the model calls it content
   and cites evidence for that. *This default is an open decision (§15).*
7. **The one-time review** (per tool version, at install time) shows:
   - every hole called content;
   - every template mapped onto an action the given policy already names. Such a mapping decides which existing
     permits apply, so it is a decision, not a name. Without a yes to it, the template gets a fresh action name,
     and its first call is asked.
8. **Stability.** The model is run three times. If the answers differ in partition, object or content, the
   differences go into the review.

**On failure**, the template gets no class. The call is decided on its basic records alone (`net::connect`,
`db::write`), as for any call with no class today. It is never a guess.

## 9. Step 5: call time (no model)

1. The analysis, with the real arguments, gives the records. A carrier with a template carries the template's
   name and one `Expr` per hole.
2. **The lens** looks up the template and builds the domain request:
   - action: from the table;
   - object: the object holes, built into the entity's id;
   - context: the switch values and the bound holes.

   Its `needs` are the reads behind those holes only. Content holes are not among them.
3. **The carrier's basic record needs only where the request goes**: its host and port, or the connection. It
   does not need its bytes; the bytes are checked at step 6. For `requests.*` this already holds today. For a
   socket's `net::send` it is a change, since today its context is the whole message.
4. **Decided as today**: both the basic and the domain request must be allowed ([decide.py:134](../decide.py#L134)).
5. **The question** shows:
   - the label;
   - the effect from the protocol;
   - the switch values;
   - the raw request, as far as it is known. A content hole not yet known is shown as "from the result of
     line 11".
6. **When the execution plane reaches the carrier**, the real request is parsed. It must match the template's
   constant parts and carry the decided object, switches and bound holes. If it does not, the real request is
   asked about (decision 34); it never goes through on the decision made for the forecast. This would also close
   the open defect L2 ([domain.md](domain.md) §7): today, a message with one unknown value makes no domain
   request at all, so a `forbid` on the domain action is not applied.

A yes stores a permit for the action, the object, the switch values and the bound holes. As today with the pump's
offset, it covers any content.

## 10. How it fits the reordering (decision 39)

When a question can be asked is still decided by `needs` ([records.py:473](../records.py#L473)): the reads behind
the record's fields and conditions must all be performed. The model does not touch this. What it changes is
**which holes are among those fields**:
- a basic record needs its resource and its whole data;
- a domain request needs its object, switch and bound holes, and not its content.

### 10.1 The GitHub push, three ways

A Python version of the MCP GitHub server's `push_files` ([motivation.md](motivation.md) §7), written for this
page. It is not in `examples/`.

```python
API = "https://api.github.com"

def push_files(owner: str, repo: str, branch: str, files: list[dict], message: str) -> str:
    """Push files to a branch in one commit."""
    base = f"{API}/repos/{owner}/{repo}/git"
    parent = requests.get(f"{base}/refs/heads/{branch}").json()["object"]["sha"]              # R1 GET  the branch
    tree = requests.post(f"{base}/trees", json={                                              # R2 POST a tree
        "base_tree": parent,
        "tree": [{"path": f["path"], "mode": "100644", "type": "blob", "content": f["content"]} for f in files],
    }).json()["sha"]
    commit = requests.post(f"{base}/commits", json={                                          # R3 POST a commit
        "message": message, "tree": tree, "parents": [parent]}).json()["sha"]
    requests.patch(f"{base}/refs/heads/{branch}", json={"sha": commit, "force": True})        # R4 PATCH the branch
    return commit
```

When each question can be asked:

| Request | Its data comes from | (a) basic, today | (b) every hole bound (also: a lens that needs the whole message, as `request_of` does) | (c) templates, content unbound |
| --- | --- | --- | --- | --- |
| R1 GET the branch | arguments | one question for all four, before running: "connect to api.github.com:443?" | before running | before running |
| R2 POST a tree | arguments + R1's result (`base_tree`) | | after R1, a read | before running |
| R3 POST a commit | R2's result (`tree`), R1's (`parents`) | | after R2 is **performed**, a write | before running |
| R4 PATCH the branch, `force: true` | R3's result (`sha`) | | after R2 and R3 are **performed** | before running |

- **(a)** One question that says nothing about what is pushed. There is nothing to reorder. (Real output of
  today's analysis: four `net::connect 'api.github.com:443'` records, all known before running; a yes covers the
  exact object, so one question.)
- **(b)** The question about the forced move comes after two writes on the server. That is in-order again, for
  the request that matters most.
- **(c)** The model calls `base_tree`, `tree`, `parents` and `sha` content: they are ids made by the server. Then
  every question can be asked before anything runs:

```
before running   connect to api.github.com:443 ?                                        yes
                 read branch main of octo/site ?                (GET   .../refs/heads/main)  yes
                 create a tree in octo/site: a.py, b.py ?       (POST  .../trees)            yes
                 create a commit in octo/site: "fix typo" ?     (POST  .../commits)          yes
                 move branch main of octo/site, force: true ?   (PATCH .../refs/heads/main)  no  → refused
nothing is performed
```

This transcript is what the design would give. It has not been run: nothing here is built.

### 10.2 What it takes

1. **Two changes are needed for (c).**
   - The lens must work on a partly known request: one `Expr` per hole, found through the template (§5, §9 step 2).
   - The carrier's basic record must not need its bytes (§9 step 3).

   Without both, the model gives better questions, but none earlier.
2. **The open-hole default and the reordering are one decision.** Every bound hole goes into `needs`. The more a
   permit binds, the later its question can be asked: (b) is (c) with every hole bound. The price of (c): the
   user approves "move `main`, forced" without seeing the commit id. The question can show only what goes into
   the commit (the files, the message).

### 10.3 Where it does not fit neatly

- **Which template applies must itself be known.** If an `if` on a read's result chooses between an `UPDATE` and
  a `DELETE`, that condition waits, and so do both questions. This is the same as for basic records today.
- **A question that needs a value read after a write still comes after that write.** This is decision 39's limit
  ([motivation.md](motivation.md) §6). Templates do not change it when the needed hole is an object, switch or
  bound hole.
- **Requests the analysis cannot see before running get no record until they are reached, so they are asked in
  order.** See §11.
- **One record is one request, but here the meaningful operation is four requests.** Templates give four
  questions. One question, "push 2 files to `main`, forced", would need a template that spans several requests.
  That is not designed here, and whether requests may be merged into one question would be a rule, like
  decision 38, not a choice of the model.

## 11. What it cannot do, and the risk that remains

| Case | What happens |
| --- | --- |
| The caller chooses the operation (an SQL text or URL passed in by the agent, or built from data read at run time) | no template. Only the protocol's own parse is available: the statement kind and table, or the method and path. The model cannot name in advance what the tool's author did not fix. |
| The tool calls an API through a client library (PyGithub, boto3) | library code is not walked ([specialize.py:2551](../specialize.py#L2551); [loop.md](loop.md) §7), so the request is never seen: `unknown::call`. No template until library code is walked. |
| `httpx` | not catalogued today: `unknown::call`. Adding it is like `requests`. |
| A string the server reads as a switch, typed as plain `str` (`merge_method: "squash"`) | it looks open to the analysis. Bound by default it is safe; if the model calls it content, a permit covers every value. The review (§8, rule 7) lists it. **This is the risk that remains.** |
| Deceptive docstrings | they can only mislead the words. Read or write comes from the protocol, switches come from the code, and the question shows the raw request. A deceptive "content" claim is the case in the row above. |
| Compiled programs | no HTTP templates (§5): HTTPS is encrypted at the socket. |
| A message with a value known only at run time (`time.time()`) | an open hole whose source is the run. As content: no effect on asking. As bound: asked when the tool reaches it. |

## 12. Calling the model

From the Claude API reference, read 2026-12-09:
- **Model**: `claude-opus-5-5`. It runs once per tool version, offline, where quality matters more than cost.
- **Structured outputs**: `client.messages.parse` with a Pydantic schema (or `output_config.format` with a JSON
  schema). Recursive schemas are not supported, and every object needs `additionalProperties: false`; the schema
  of §7 fits. The API's citations feature cannot be combined with structured outputs. Evidence is therefore plain
  fields, checked by §8 rule 2.
- **Thinking and effort**: thinking cannot be turned off on this model. Effort defaults to `medium`; this step sets
  `high`.
- **Determinism**: this model rejects sampling settings such as `temperature`, so the API has no deterministic
  mode. Determinism comes from storage instead. The model is run once, the result is checked, and the table is
  stored, keyed by a hash of the tool's source, the dossier, the prompt's version and the model's name. Every
  call uses the stored table. Stability is measured by §8 rule 8.
- **Prompt caching**: the fixed part goes first (instructions, the schema, worked examples such as example 05's
  pump class), the dossier after. The smallest prefix that is cached on this model is 512 tokens. Caching pays on
  the three stability runs, and across the tools of one toolkit.
- **Many tools at once**: the Message Batches API costs half as much and works with structured outputs.
- **Failures**: a refusal (`stop_reason` `refusal`) or a cut-off answer (`max_tokens`) means no class for that
  tool.

## 13. How to test it

Ground truths that exist or are cheap to write:
- example 05's pump: the model's table must give what `identify` gives today ([domain.md](domain.md) §3);
- the push tool of §10.1, labelled by hand;
- the help-desk tool of [motivation.md](motivation.md), moved to SQLite (`SELECT`, then `UPDATE tickets ...`);
- a deceptive tool: its docstring says "check the status", but it sends a PATCH with a `force` argument. It must
  come out as a write, with `force` as a switch.

Measures:
- **false merges**: two operations a person keeps apart under one action. This must be zero;
- whether the object holes are right;
- content claims that a person would bind;
- stability over the three runs;
- for (c), whether each question comes before the writes, against §10.1's table.

## 14. Build order, if approved

1. Templates for `requests`, `urlopen`, `http.client` and sqlite3, with one `Expr` per hole (§5). This is useful
   alone: better basic questions.
2. The template table, the checks of §8 and the lens of §9, tested with hand-written proposals and no model at all.
3. The dossier and the model call, with the stored table (§6, §7, §12). Off unless switched on.
4. The call-time changes of §9 (steps 3 and 6), then the reordering gain of §10, measured on §10.1.

Each step would follow the usual way of working: briefs for agents in phases of at most three, with the lead
reviewing.

## 15. Open decisions for the user

1. **Open holes: bound or content by default?** Bound (proposed) is safer but asks later and more often (§10.2).
   Content by default asks earlier, but trusts the model more.
2. **Mapping onto actions the policy already names**: one yes per tool version at install time (proposed), or
   always fresh names, so that the first call of each is asked.
3. Whether to build it at all, and when, given decision 39 is not implemented yet either.
