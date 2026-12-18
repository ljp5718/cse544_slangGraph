"""A tool that motivates asking permissions out of order (docs/motivation.md).

`close_ticket` is the kind of business tool an agent is given: one call closes a support ticket, which takes five
accesses. Every path lies under `ROOT` so that the engine can run it in a temporary folder.
"""

from __future__ import annotations

import json
import os

#: Where the help desk's folders live. Set by the caller.
ROOT = "/"


def under(*parts: str) -> str:
    return os.path.join(ROOT, *parts)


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
