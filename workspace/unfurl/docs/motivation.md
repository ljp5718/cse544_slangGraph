# Why ask permissions out of order

Status: 2026-12-09. A motivating example for the permission plane of [loop.md](loop.md) §3 and decision 39 of
[DESIGN.md](../DESIGN.md) §4.0: **questions are asked out of order, as soon as each can be asked; the tool runs
strictly in order.**

## 1. The tool

[examples/motivation.py](../examples/motivation.py): one call of a help-desk tool closes a support ticket. It takes
five accesses.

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

Called as `close_ticket("T-42", "Refund issued.")`; the ticket's customer is `bob@example.com`. The person at the
terminal is happy to have tickets closed, but **does not want this agent to email customers**.

## 2. What each question needs

The analysis gives five records (real output of `specialize.analyse`):

| Access | Line | Record | Its question needs | Can be asked |
| --- | --- | --- | --- | --- |
| A1 | 23 | read `/srv/helpdesk/open/T-42.json` | the argument only | before running |
| A2 | 26 | write `/srv/helpdesk/closed/T-42.json` (the data is the ticket) | A1's content | once A1 is read |
| A3 | 28 | delete `/srv/helpdesk/open/T-42.json` | the argument only | before running |
| A4 | 29 | write `/var/spool/outbox/T-42.eml`: "To: bob@example.com ..." | A1's content (the customer) | once A1 is read |
| A5 | 31 | write `/var/log/helpdesk/audit.log` | constants only | before running |

Only A2 and A4 need anything from the run, and what they need comes from A1, the first line, before any write.

## 3. In order: ask each access when the tool reaches it

This is what a plain prompt at each access does (a permission dialog that pops up as the tool runs):

```
Q1  read /srv/helpdesk/open/T-42.json ?            yes  → the tool reads the ticket
Q2  write /srv/helpdesk/closed/T-42.json ?         yes  → the archived copy is written
Q3  delete /srv/helpdesk/open/T-42.json ?          yes  → the open ticket is deleted
Q4  write /var/spool/outbox/T-42.eml
    "To: bob@example.com ... Refund issued." ?     no   → the call is refused
```

What is left: the ticket is archived as closed and removed from the open tickets, but the customer was never told,
and the audit log has no line for it. The person refused one step, and got a half-closed ticket. Nothing can be
undone (decision 12): the open ticket is gone.

## 4. Out of order: ask each question as soon as it can be asked

The permission plane asks every question whose record is ready; the tool runs in order and stops only where a
question still waits:

```
before running        Q1 read the ticket ?                              yes
                      Q2 delete the open ticket ?                       yes
                      Q3 write the audit log ?                          yes
the tool runs line 23 (A1: reading the ticket is allowed) → the customer is now known
                      Q4 write the archived copy (the ticket's JSON) ?  yes
                      Q5 queue the email "To: bob@example.com ..." ?    no  → the call is refused
```

What is left: nothing. Only the ticket was read. The open ticket, the archive, the outbox and the audit log are as
they were. The same no, with no damage.

Real run of the engine (`engine.call_tool`, real Cedar, a no to the outbox), files after the call; re-run on
2026-12-10, after decision 39:

```
Q1: file::read /srv/helpdesk/open/T-42.json
Q2: file::delete /srv/helpdesk/open/T-42.json
Q3: file::write /var/log/helpdesk/audit.log
Q4: file::write /srv/helpdesk/closed/T-42.json
Q5: file::write /var/spool/outbox/T-42.eml
end: refused at a stop | performed: [('file::read', 'engine')]
files: open: ['T-42.json'], closed: [], outbox: [] | audit log: False
```

The tool reads the ticket itself, at line 23 (the engine performs that read at the tool's place and hands it the
copy, hence `'engine'`); the two questions that needed the ticket are asked inside that stop, and the no ends the
call there. Before decision 39 the engine read the ticket ahead of the tool, and the end was "refused before
running"; the questions and the files are the same.

## 5. Why the difference

The questions are the same five; only their timing relative to the writes changes. Writes already performed when
each question is asked:

| Question | In order | Out of order |
| --- | --- | --- |
| read the ticket | 0 | 0 |
| write the archive | 0 | 0 |
| delete the open ticket | 1 | 0 |
| queue the email | 2 | 0 |
| write the audit log | 3 | 0 |

A no is only harmless if it comes before the writes it would have prevented. In order, a question sits after
every write that precedes its access in the code. Out of order, it sits after only the writes whose results it
needs, here none.

## 6. Where out of order cannot help

A question whose value comes from a write's result, or from a read placed after a write (decision 39: the engine
does not read ahead), still waits for that write. In E6 the order file is decided by how many rows the `UPDATE`
changed, so that question comes after the `UPDATE`, in any scheme. Asking out of order moves every other question
to the front; it cannot move these.

## 7. Do real agent tools look like this?

Checked on 2026-12-09 against the source of public tool implementations (fetched from GitHub):

| Tool | Accesses in one call, in order |
| --- | --- |
| AutoGPT `write_to_file` (v0.4.7, `autogpt/commands/file_operations.py`) | read the operations log (to skip duplicates), create the folder, **overwrite the file**, **append a line to the operations log** |
| CrewAI `FileWriterTool` (`crewai_tools/tools/file_writer_tool`) | **create the folder**, then check whether the file exists, then **write the file**; the folder is created even when the write is then refused |
| MCP reference GitHub server `push_files` (archived, `src/github/operations/files.ts`) | GET the branch, **POST a tree**, **POST a commit**, **PATCH the branch** (with `force: true`, last) |
| MCP reference filesystem server `edit_file` | read the file, **overwrite it in place** |
| MCP reference filesystem server `move_file` | check the destination, **rename** (across disks: copy, then delete) |
| LangChain `MoveFileTool` | check the source, then `shutil.move` (one call that may copy and delete) |

What this shows, honestly:
- **Tools with several side effects in one call exist** in well-known projects: write-then-log (AutoGPT),
  create-then-write (CrewAI), a chain of remote writes ending in the one that matters (the GitHub push).
- **Most toolkit tools are thin**: one tool wraps one call (send this email, move this file). For them there is
  nothing to reorder inside the call.
- **The case for reordering is strongest in task tools written for one job** (close a ticket, deploy, clean up and
  report), the kind a course's evaluation programs and company-internal agents are made of, and in tools that run
  programs or scripts, where one call does many things (`git commit && git push`, `make deploy`).
- **Granularity matters.** In the GitHub push all four requests go to one endpoint (`api.github.com:443`), so
  at the level of network connections there is one question, and nothing to reorder; reordering would need the
  requests as domain operations ("move branch `main`, forced").
- **The same problem exists across calls**: an agent that calls `archive`, then `delete`, then `email` as three
  separate tools meets the same in-order trap, one level up. That is outside this engine, which works within one
  call.

How common the pattern is, as a share of real tools, is not measured here: that would need a survey (for
example, counting, across public tool repositories, the tools whose one call makes two or more side effects with
an independent one after an irreversible one).
