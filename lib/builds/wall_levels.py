"""Roof level either side of a shared wall: one physical building, or neighbours (#567).

Touching footprints of one kind are not always separate buildings. A flat-roofed block can be mapped as
three shops (International Foods, Kovan & Ramo's and a barber on Portswood Road) and still be one
building with one roof level, one upper storey and one parapet; built as three it looks muddled (I-061).
The map cannot say, but lidar can: where two shops share a wall, a building has the same roof height
on both sides of it, and neighbours of different heights step.

For each touching pair this module reads the lidar rise above ground at the columns either side of the
wall (each column of one building within ``REACH`` of the other, matched to its nearest column across) and
calls the pair by the median height difference across those matched columns, so the comparison is made at the
same place along the wall, not between whole-building averages (a shop is often a tall front and a low rear):

* ``level``   the step is at most ``LEVEL_MAX`` metres: one roof level, so possibly one building
* ``step``    at least ``STEP_MIN`` metres: a real roof step, so separate buildings
* ``unclear`` between the two (a pitched roof, a parapet, a tree, lidar noise)

A step is strong evidence of separate buildings. A level pair is only a candidate for one building: a
uniform terrace of separate shops shares one eave height too (on Portswood Road 11 of 13 pairs in the
combined run read level). Street photos or the owner settle which level groups are one building. Only a ``step`` inside a level group is flagged; an ``unclear`` pair in one is not. The
thresholds come from one owner-confirmed pair (International Foods | Kovan & Ramo's, 0.1 m) and the steps of
its row neighbours (1.9 to 2.4 m). Read-only; the lidar reader is injected so the pure parts run without a
tile cache.
"""
from __future__ import annotations

import itertools
import math
from typing import Callable, Iterable

LEVEL_MAX = 0.6      # metres of roof step still read as one level
STEP_MIN = 1.5       # metres of roof step read as separate buildings
REACH = 2            # columns: a column of A is in the strip when a column of B lies this close
MIN_WALL = 6         # distinct columns on each side of a wall before a pair is measured (a corner touch is not a wall)
LEVEL, STEP, UNCLEAR = 'level', 'step', 'unclear'


def verdict(step: float) -> str:
    """Call a roof step: ``level``, ``step`` or ``unclear``."""
    if step <= LEVEL_MAX:
        return LEVEL
    return STEP if step >= STEP_MIN else UNCLEAR


def _median(values: list[float]) -> float:
    values = sorted(v for v in values if not math.isnan(v))
    if not values:
        return math.nan
    mid = len(values) // 2
    return values[mid] if len(values) % 2 else (values[mid - 1] + values[mid]) / 2


def _across(cells: set, other: set) -> list[tuple[tuple[int, int], tuple[int, int]]]:
    """Each column of ``cells`` within ``REACH`` of ``other``, with its nearest column of ``other``."""
    span = [(dx, dz) for dx in range(-REACH, REACH + 1) for dz in range(-REACH, REACH + 1)]
    span.sort(key=lambda d: (d[0] * d[0] + d[1] * d[1], d))
    out = []
    for c in sorted(cells):
        for dx, dz in span:
            if (c[0] + dx, c[1] + dz) in other:
                out.append((c, (c[0] + dx, c[1] + dz)))
                break
    return out


def wall_steps(cells_by_ref: dict[str, set], rise_at: Callable[[tuple[int, int]], float]) -> list[dict]:
    """Roof level either side of each shared wall.

    @param cells_by_ref: ``{building ref: set of (x, z)}`` footprint columns
    @param rise_at: roof height above ground in metres at a column (NaN where lidar has none)
    @returns: ``[{a, b, pairs, level_a, level_b, step, verdict}]`` for each touching pair with at least
        ``MIN_WALL`` distinct columns on each side of the wall, sorted by refs; ``level_a``/``level_b`` are the median heights at the
        matched columns, ``step`` the median absolute difference between matched columns
    """
    out = []
    for a, b in itertools.combinations(sorted(cells_by_ref), 2):
        across = set(_across(cells_by_ref[a], cells_by_ref[b]))
        across |= {(c, o) for o, c in _across(cells_by_ref[b], cells_by_ref[a])}
        if (len({c for c, _ in across}) < MIN_WALL or len({o for _, o in across}) < MIN_WALL):
            continue
        matched = [(rise_at(c), rise_at(o)) for c, o in sorted(across)]
        matched = [(ra, rb) for ra, rb in matched if not (math.isnan(ra) or math.isnan(rb))]
        if len(matched) < MIN_WALL:
            continue
        step = _median([abs(ra - rb) for ra, rb in matched])
        out.append({'a': a, 'b': b, 'pairs': len(matched),
                    'level_a': round(_median([ra for ra, _ in matched]), 1),
                    'level_b': round(_median([rb for _, rb in matched]), 1),
                    'step': round(step, 2), 'verdict': verdict(step)})
    return out


def one_building_groups(steps: Iterable[dict]) -> list[dict]:
    """Refs joined by ``level`` pairs, as groups of two or more (same roof level: candidates for one building).

    A chain of level pairs is one group, but a measured ``step`` between two members of it is a conflict
    (A | B level, B | C level, A | C a step): the group is reported with those pairs so nobody takes it as settled.

    @returns: ``[{'refs': [...], 'conflicts': [(a, b), ...]}]`` sorted by refs
    """
    steps = list(steps)
    parent: dict[str, str] = {}

    def find(ref: str) -> str:
        parent.setdefault(ref, ref)
        while parent[ref] != ref:
            parent[ref] = parent[parent[ref]]
            ref = parent[ref]
        return ref

    for pair in steps:
        if pair['verdict'] == LEVEL:
            parent[find(pair['a'])] = find(pair['b'])
    groups: dict[str, list[str]] = {}
    for ref in list(parent):
        groups.setdefault(find(ref), []).append(ref)
    out = []
    for members in groups.values():
        if len(members) < 2:
            continue
        refs = sorted(members)
        conflicts = [(p['a'], p['b']) for p in steps
                     if p['verdict'] == STEP and p['a'] in refs and p['b'] in refs]
        out.append({'refs': refs, 'conflicts': conflicts})
    return sorted(out, key=lambda g: g['refs'])


def lidar_rise(cells_by_ref: dict[str, set]) -> Callable[[tuple[int, int]], float]:
    """Roof height above ground at a column, from the cached lidar tiles: float DSM minus float DTM.

    The ``ground_y`` block row is a truncated DTM (up to 1 m low), so the DTM itself is used. A provider
    with no float option gives whole metres, which cannot resolve the 0.6 m and 1.5 m thresholds.

    @returns: ``rise(cell)`` in metres, NaN where either grid has no data
    @raises SystemExit: the lidar DTM or DSM cache is missing, or the provider has no float heights
    """
    import lidar_provider as lp
    xs = [x for cells in cells_by_ref.values() for x, _ in cells]
    zs = [z for cells in cells_by_ref.values() for _, z in cells]
    x0, x1, z0, z1 = min(xs) - 2, max(xs) + 2, min(zs) - 2, max(zs) + 2
    lidar = lp.tile_client(download=False)
    e0, n0, e1, n1 = lp.mc_box_en(x0, z0, x1, z1)
    if lidar.missing('DTM', e0, n0, e1, n1) or lidar.missing('DSM', e0, n0, e1, n1):
        raise SystemExit(f'wall levels: lidar DTM/DSM cache missing for bbox ({x0},{z0})-({x1},{z1})')
    heights = lp.mc_heights_float(lidar, x0, z0, x1, z1)
    dsm, dtm = heights['dsm'], heights['dtm']
    if getattr(dsm, 'dtype', None) is not None and dsm.dtype.kind not in 'f':
        raise SystemExit('wall levels: the lidar provider has no float heights; whole metres cannot resolve a roof step')

    def rise(cell: tuple[int, int]) -> float:
        i, j = cell[0] - x0, cell[1] - z0
        return float(dsm[i][j]) - float(dtm[i][j])
    return rise


def report_lines(steps: list[dict], names: dict[str, str] | None = None) -> list[str]:
    """One line per measured pair, then the one-building groups."""
    names = names or {}

    def label(ref: str) -> str:
        return f'{ref} {names[ref]}' if names.get(ref) else ref

    lines = [f"{label(p['a'])} | {label(p['b'])}: roof {p['level_a']} m vs {p['level_b']} m, "
             f"step {p['step']} m ({p['verdict']}; {p['pairs']} matched columns)" for p in steps]
    for group in one_building_groups(steps):
        line = 'same roof level (one building, or a uniform terrace): ' + ', '.join(label(r) for r in group['refs'])
        if group['conflicts']:
            line += ' (but ' + '; '.join(f'{a} | {b} is a step' for a, b in group['conflicts']) + ': not settled)'
        lines.append(line)
    return lines
