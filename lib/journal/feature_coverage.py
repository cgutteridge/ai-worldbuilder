"""Lazy column membership for landed feature geometry during candidate discovery."""
from __future__ import annotations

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
        self._cell_size = registry.cell_size
        self._plans = defaultdict(set)
        self._columns = {}
        entries = registry.entries()
        eligible = {e.plan for e in entries if e.kind == 'build' and e.pass_ == 'feature'
                    and not e.undone and e.status == 'landed'}
        latest = {e.plan: e for e in entries if e.kind == 'build' and not e.undone}
        for name in eligible:
            for cell in latest[name].cells:
                self._plans[tuple(cell)].add(name)

    def __contains__(self, column):
        for name in self._plans.get(cellmath.cell_of(*column, size=self._cell_size), ()):
            if name not in self._columns:
                self._columns[name] = {(x, z) for x, _y, z in
                                       (self.registry.recorded(name) or {})}
            if column in self._columns[name]:
                return True
        return False
