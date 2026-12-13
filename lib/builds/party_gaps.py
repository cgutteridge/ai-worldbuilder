"""Close the sliver of ground between two shops of one run (#567, I-084).

OSM footprints of neighbouring shops often leave a gap of 0.5 to 1 m along their party wall. A footprint
is rasterised by block centre, so on a diagonal party wall 1 or 2 columns per row fall in no footprint:
no wall, floor or roof is built there and the owner sees a staircase-shaped slit between the shops
(Portswood Road, combined run ``w113615216``: 14 columns between two shops, 76 across the run).
Axis-aligned party walls rarely show it.

A column that belongs to no building and lies in a gap of at most ``MAX_WIDTH`` between two buildings of
the same plan (the outlines on opposite sides of it) is given to the nearer one, so the pair share a
continuous party wall. Real passages stay open: on Portswood Road the sliver gaps measure 1.0 to 1.6 m
across and the ginnels 2.5 m or more. A column near only one building, beside a building outside the
plan, or at the corner where two shops meet the street is left alone.
"""
from __future__ import annotations

import math
from typing import Iterable

MAX_WIDTH = 1.8      # metres across the gap, measured through the column centre


def _closest(x: float, z: float, ring) -> tuple[float, float, float]:
    """The point on a ring's outline nearest to (x, z), as ``(distance, px, pz)``."""
    best = (math.inf, x, z)
    for (x1, z1), (x2, z2) in zip(ring, ring[1:] + ring[:1]):
        dx, dz = x2 - x1, z2 - z1
        length2 = dx * dx + dz * dz
        t = 0.0 if length2 == 0 else max(0.0, min(1.0, ((x - x1) * dx + (z - z1) * dz) / length2))
        px, pz = x1 + t * dx, z1 + t * dz
        d = math.hypot(x - px, z - pz)
        if d < best[0]:
            best = (d, px, pz)
    return best


def _dist(x: float, z: float, ring) -> float:
    """Distance from a point to a ring's outline."""
    return _closest(x, z, ring)[0]


def party_gap_columns(owned: dict, rings: dict, covered: Iterable) -> dict:
    """Unowned columns between two buildings of the plan, each with the label that takes it.

    A column counts only when the two outlines are on opposite sides of it, so it is a gap in a party
    wall. A column beside the corner where two shops meet the street has both outlines on the same side
    and stays open.

    @param owned: ``{label: set of (x, z)}`` columns each plan building already owns
    @param rings: ``{label: [outer ring points, ...]}`` footprint outlines, in block units
    @param covered: every column inside any map footprint (the plan's, or a neighbour's)
    @returns: ``{(x, z): (taker, other)}``; the nearer outline takes it, a tie goes to the lower label
    """
    covered = set(covered)
    candidates = {(x + dx, z + dz) for cells in owned.values() for x, z in cells
                  for dx in (-1, 0, 1) for dz in (-1, 0, 1)} - covered
    out = {}
    for x, z in sorted(candidates):
        cx, cz = x + 0.5, z + 0.5
        near = []
        for label in sorted(rings):
            hits = [_closest(cx, cz, ring) for ring in rings[label]]
            d, px, pz = min(hits, default=(math.inf, cx, cz))
            if d <= MAX_WIDTH:
                near.append((d, label, px - cx, pz - cz))
        near.sort()
        if (len(near) >= 2 and near[0][0] + near[1][0] <= MAX_WIDTH
                and near[0][2] * near[1][2] + near[0][3] * near[1][3] < 0):
            out[(x, z)] = (near[0][1], near[1][1])
    return out


def fill_party_gaps(by_no: dict, buildings, ways: dict, covered: Iterable) -> list[str]:
    """Give each party-wall gap column to a plan building; returns one report line per pair.

    @param by_no: ``{label: set of (x, z)}``, updated in place
    @param buildings: the index's ``(rings, props)`` list
    @param ways: the spec's ``{way id: label}``
    @param covered: every column inside any map footprint
    @returns: report lines like ``party-wall gaps closed: 14 columns between f and g``
    """
    rings: dict[str, list] = {}
    for outline, props in buildings:
        label = ways.get(str(props.get('osm_way_id') or props.get('osm_id')))
        if label is not None:
            rings.setdefault(label, []).append(list(outline[0]))
    if len(rings) < 2:
        return []
    owned = {label: by_no.get(label, set()) for label in rings}
    gaps = party_gap_columns(owned, rings, covered)
    pairs: dict[tuple[str, str], int] = {}
    for cell, (label, other) in gaps.items():
        by_no.setdefault(label, set()).add(cell)
        key = tuple(sorted((label, other)))
        pairs[key] = pairs.get(key, 0) + 1
    return [f'party-wall gaps closed: {n} columns between {a} and {b}' for (a, b), n in sorted(pairs.items())]
