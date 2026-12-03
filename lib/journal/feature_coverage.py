"""Lazy column membership for landed feature geometry during candidate discovery."""
from __future__ import annotations

from bisect import bisect_right
from collections import defaultdict

import cellmath


class FeatureCoverage:
    """Index journal metadata first; decode only plans touched by membership queries.

    Matches the historical union of ``recorded(plan)`` for every live landed feature
    entry, including its latest live geometry when a plan has subsequently changed.
    Construct a fresh instance for each candidate audit, so undo/reapply cannot stale it.
    """

    def __init__(self, registry):
        self.registry = registry
        self._cell_size = registry.cell_size or cellmath.cell_size()
        self._plans = defaultdict(set)
        self._columns = {}
        entries = registry.entries()
        eligible = {e.plan for e in entries if e.kind == 'build' and e.pass_ == 'feature'
                    and not e.undone and e.status == 'landed'}
        latest = {e.plan: e for e in entries if e.kind == 'build' and not e.undone}
        for name in eligible:
            for cell in latest[name].cells:
                self._plans[tuple(cell)].add(name)

    def _plan_columns(self, name):
        if name not in self._columns:
            self._columns[name] = {(x, z) for x, _y, z in
                                   (self.registry.recorded(name) or {})}
        return self._columns[name]

    def count_spans(self, spans):
        """Count covered columns in disjoint polygon row spans without expanding them.

        Index membership selects only plans overlapping the span cells. Latest live
        recorded geometry and union semantics match individual column queries.
        """
        rows = defaultdict(list)
        names = set()
        for z, lo, hi in spans:
            rows[z].append((lo, hi))
            for tx in range(lo // self._cell_size, hi // self._cell_size + 1):
                names.update(self._plans.get((tx, z // self._cell_size), ()))
        for intervals in rows.values():
            intervals.sort()
        columns = set()
        for name in names:
            columns.update(self._plan_columns(name))
        total = 0
        for x, z in columns:
            intervals = rows.get(z, ())
            i = bisect_right(intervals, (x, float('inf'))) - 1
            if i >= 0 and x <= intervals[i][1]:
                total += 1
        return total

    def __contains__(self, column):
        for name in self._plans.get(cellmath.cell_of(*column, size=self._cell_size), ()):
            if column in self._plan_columns(name):
                return True
        return False
