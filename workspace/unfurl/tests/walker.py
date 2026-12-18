"""The walker's own node list for one call, for the tests that check the walk itself.

`specialize.analyse` builds a `plan.Plan` while it walks (ids for the accesses, the reads each value depends on,
gaps, unmodelled calls) and drops it. These tests read it.
"""

from __future__ import annotations

from collections.abc import Mapping

from unfurl.plan import Plan
from unfurl.specialize import _Specializer


def plan_of(fn: object, args: Mapping[str, object], *, name: str | None = None) -> Plan:
    """The walker's node list for calling `fn(**args)` with nothing performed yet."""
    return _Specializer(known={}).run(fn, args, name=name)
