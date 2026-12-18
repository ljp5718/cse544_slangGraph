"""Run the reference loop on the REAL analysis of the example tools, named like the fixtures.

`RealExample(fixture, tool, args, fixture_def_line)` behaves like the fixture's `Example`,
except that `analyse(known)` is `unfurl.specialize.analyse(tool, args, known)`. Items of the
real analysis are given the fixture's names (`"@1"`, `"c1"`, `"x"`, `"@2[1]"`) by matching:

- the kind: `@` an access, `c` a condition, `x` an exit;
- the line, relative to the function's `def` line (the fixtures number lines as
  docs/loop-examples.md does, so the example tools must keep the same layout);
- the rank among items of that kind on that line, by column (E3's line 8 holds `open(` at
  column 9 and `os.environ[` at column 14);
- the loop passes (`item`) and the part.

An item of the real analysis with no fixture name raises `KeyError` when the reference loop
asks its name: an extra question, an extra write or a missing record shows up as a failure.
"""

from __future__ import annotations

import inspect
from collections.abc import Mapping

from unfurl.records import Access, Analysis, Cond, Exit, Item, Known, Where

from .loop_fixtures import Example


def _kind(item_or_name: Item | str) -> str:
    if isinstance(item_or_name, str):
        return item_or_name[0]
    if isinstance(item_or_name, Access):
        return "@"
    if isinstance(item_or_name, Cond):
        return "c"
    if isinstance(item_or_name, Exit):
        return "x"
    raise TypeError(item_or_name)


class RealExample(Example):
    def __init__(self, fixture: Example, tool: object, args: Mapping[str, object], fixture_def_line: int) -> None:
        from unfurl.specialize import analyse  # imported late: the analysis is built in Phase A1

        real_def_line = inspect.getsourcelines(inspect.unwrap(tool))[1]
        self.offset = real_def_line - fixture_def_line
        self.fixture = fixture
        self.tool_fn = tool
        self.args = dict(args)
        self._last: Analysis | None = None

        def run_analysis(known: Known) -> Analysis:
            self._last = analyse(tool, self.args, known, name=fixture.tool)
            return self._last

        self._fresh = lambda: analyse(tool, self.args, {}, name=fixture.tool)

        super().__init__(fixture.name, fixture.tool, dict(fixture.names), run_analysis, fixture.start, fixture.runs)
        # The fixture's key of each name: (kind, relative line, rank on the line, item, part).
        self._fixture_keys: dict[tuple, str] = {}
        for name, where in fixture.names.items():
            same = sorted(
                {(w.site.col, w.site.end_col) for n, w in fixture.names.items()
                 if _kind(n) == _kind(name) and w.site.line == where.site.line}
            )  # fmt: skip
            rank = same.index((where.site.col, where.site.end_col))
            self._fixture_keys[(_kind(name), where.site.line, rank, where.item, where.part)] = name

    def _real_key(self, where: Where, S: Analysis) -> tuple:
        item = S.item(where) or S.matching(where)
        if item is None:
            raise KeyError(f"{where} is not in the analysis")
        kind = _kind(item)
        same = sorted(
            {(i.where.site.col, i.where.site.end_col) for i in S.items
             if _kind(i) == kind and i.where.site.line == where.site.line and not i.where.via}
        )  # fmt: skip
        rank = same.index((where.site.col, where.site.end_col)) if not where.via else -1
        return (kind, where.site.line - self.offset, rank, where.item, where.part)

    def name_of(self, where: Where) -> str:
        S = self._last if self._last is not None else self._fresh()
        if S.item(where) is None and S.matching(where) is None:
            S = self._fresh()  # not stored as the latest analysis
        key = self._real_key(where, S)
        if key not in self._fixture_keys:
            raise KeyError(f"no fixture name for {where} (key {key}); fixture keys: {sorted(self._fixture_keys)}")
        return self._fixture_keys[key]

    def where(self, name: str) -> Where:
        """The real `where` of a fixture name, in the latest analysis."""
        S = self._last if self._last is not None else self._fresh()
        for item in S.items:
            try:
                if self.name_of(item.where) == name:
                    return item.where
            except KeyError:
                continue
        raise KeyError(name)

    def named(self, S: Analysis) -> dict[str, Item]:
        """The items of `S` that have a fixture name, by name."""
        out: dict[str, Item] = {}
        for item in S.items:
            try:
                out[self.name_of(item.where)] = item
            except KeyError:
                continue
        return out
