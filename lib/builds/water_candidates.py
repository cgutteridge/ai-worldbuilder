"""Named-cell water candidates with whole-body connectivity on compact row spans."""
from __future__ import annotations

from collections import defaultdict
import heapq

import cellmath
from cell_features import COVERED_FRAC
from coverage import scan_polygon_spans
from water_body import (CLIP_REACH, MIN_WATER_COLUMNS, bank_columns_in_cell,
                        clip_candidate, water_body_plan_item)

WHOLE = (-10**9, -10**9, 10**9, 10**9)


def _overlaid_rows(polygons):
    """Union spans, preserving the last polygon's reference on overlaps."""
    rows = defaultdict(list)
    for order, (rings, ref) in enumerate(polygons):
        for z, a, b in scan_polygon_spans(rings, WHOLE):
            rows[z].append((a, b, order, ref))
    for z, spans in sorted(rows.items()):
        events = defaultdict(list)
        for i, (a, b, order, ref) in enumerate(spans):
            events[a].append((True, i))
            events[b + 1].append((False, i))
        active, heap = set(), []
        previous = None
        for x, changes in sorted(events.items()):
            while heap and heap[0][1] not in active:
                heapq.heappop(heap)
            if heap and previous is not None:
                yield z, previous, x - 1, spans[heap[0][1]][3]
            for adding, i in changes:
                if adding:
                    active.add(i)
                    heapq.heappush(heap, (-spans[i][2], i))
                else:
                    active.remove(i)
            previous = x


def _components(polygons):
    """N8 components of inclusive runs, without expanding their column interiors."""
    nodes, parents = [], []

    def root(i):
        while parents[i] != i:
            parents[i] = parents[parents[i]]
            i = parents[i]
        return i

    previous, current, row = [], [], None
    cursor = 0
    for z, a, b, ref in _overlaid_rows(polygons):
        if z != row:
            previous = current if row is not None and z == row + 1 else []
            current, row, cursor = [], z, 0
        i = len(nodes)
        nodes.append((z, a, b, ref))
        parents.append(i)
        if current and nodes[current[-1]][2] + 1 >= a:
            parents[root(i)] = root(current[-1])
        while cursor < len(previous) and nodes[previous[cursor]][2] + 1 < a:
            cursor += 1
        j = cursor
        while j < len(previous) and nodes[previous[j]][1] <= b + 1:
            parents[root(i)] = root(previous[j])
            j += 1
        current.append(i)
    groups = defaultdict(list)
    for i, span in enumerate(nodes):
        groups[root(i)].append(span)
    return sorted(groups.values(), key=lambda spans: min((a, z) for z, a, _b, _ref in spans))


def polygon_water_candidates(polygons, cell, covered):
    """Return exactly the column-based water candidates, expanding only cell/bank scope.

    ``polygons`` is the ordered ``(rings, ref)`` subset selected by the evidence
    adapter. Connectivity, size, ordering and refs use whole polygons, including
    connections outside the cell and ref overwrites on overlaps. Holes use the
    shared even-odd scanline test. Only returned outlines materialize columns.
    """
    x0, z0, x1, z1 = cellmath.bounds(cell)
    nx0, nz0, nx1, nz1 = cellmath.bounds(cell, margin=CLIP_REACH)
    out = []
    for spans in _components(polygons):
        area = sum(b - a + 1 for _z, a, b, _ref in spans)
        if area < MIN_WATER_COLUMNS:
            continue
        bx0, bz0 = min(a for _z, a, _b, _ref in spans), min(z for z, *_ in spans)
        bx1, bz1 = max(b for _z, _a, b, _ref in spans), max(z for z, *_ in spans)
        refs = sorted({ref for _z, _a, _b, ref in spans if ref})
        if not refs:
            refs = [f'water_{bx0}_{bz0}']
        near = sorted((x, z) for z, a, b, _ref in spans if nz0 <= z <= nz1
                      for x in range(max(a, nx0), min(b, nx1) + 1))
        if not near:
            continue
        body = water_body_plan_item(label=f'pond ({area} columns)', outline=near, cell=cell,
                                    refs=refs, source='vector_map',
                                    unresolved_reason='water level and bank not yet read')
        body.update(street=None, portals=[], pictures=[])
        if cellmath.cell_of(bx0, bz0) != cellmath.cell_of(bx1, bz1):
            body = clip_candidate(body, cell)
            if body is None:
                continue
        inside = [(x, z) for x, z in near if x0 <= x <= x1 and z0 <= z <= z1]
        if not inside:
            if 'clip' not in body:
                continue
            inside = bank_columns_in_cell(body['outline'], cell)
        if inside and sum(q in covered for q in inside) >= COVERED_FRAC * len(inside):
            continue
        out.append(body)
    return out
