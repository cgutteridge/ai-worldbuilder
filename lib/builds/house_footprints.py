"""Explicit house footprint rings in Minecraft coordinates, independent of map ways."""
from __future__ import annotations

import math

from coverage import scan_polygon


def footprint_columns(footprints):
    """Validate a reference-to-{label, rings} table and scan each polygon, preserving holes.

    Returns reference-to-column sets. Invalid or empty geometry raises ValueError.
    """
    if not isinstance(footprints, dict):
        raise ValueError('footprints must be a reference-to-{label, rings} object')
    out = {}
    for ref, row in footprints.items():
        if (not isinstance(ref, str) or not ref or not isinstance(row, dict)
                or not isinstance(row.get('label'), str) or not row['label']):
            raise ValueError('each footprint needs a reference and label')
        rings = row.get('rings')
        if not isinstance(rings, (list, tuple)) or not rings:
            raise ValueError(f'{ref}: needs a footprint ring')
        for ring in rings:
            if not isinstance(ring, (list, tuple)) or len(ring) < 3:
                raise ValueError(f'{ref}: footprint ring needs at least three points')
            for point in ring:
                if (not isinstance(point, (list, tuple)) or len(point) != 2
                        or any(isinstance(v, bool) or not isinstance(v, (float, int))
                               or not math.isfinite(v) for v in point)):
                    raise ValueError(f'{ref}: footprint points must be finite Minecraft X/Z pairs')
        xs, zs = zip(*(point for ring in rings for point in ring))
        bounds = (math.floor(min(xs)), math.floor(min(zs)), math.ceil(max(xs)), math.ceil(max(zs)))
        cols = set(scan_polygon(rings, bounds))
        if not cols:
            raise ValueError(f'{ref}: footprint contains no block columns')
        out[ref] = cols
    return out


# Slack for party walls mapped loosely, in blocks (so metres). A gap may be a real passage, so
# little is allowed; buildings cannot really overlap, so a little more is. Known limit: a gap
# over 0.2 and up to 0.5, or a like overlap, is ambiguous (a narrow passage or loose mapping)
# and is read as detached, with no needs-designer flag.
WALL_GAP = 0.2
WALL_OVERLAP = 0.25
# Outlines share a wall when a stretch at least this long lies on both.
WALL_MIN = 2.0


def shares_wall(rings_a, rings_b) -> bool:
    """Whether two mapped outlines have a stretch of wall in common.

    Block columns cannot tell: houses a side passage apart rasterise to touching columns.
    A shared wall runs between two outline points that each lie on both outlines, with its
    middle on both too. A corner contact, or a gap over ``WALL_GAP``, does not count; nor does
    an overlap over ``WALL_OVERLAP``, except that walls whose ends line up tolerate twice that.

    @param rings_a: rings of ``(x, z)`` points in Minecraft coordinates
    @param rings_b: the other outline's rings
    @returns: whether a common stretch of at least ``WALL_MIN`` blocks exists
    """
    edges_a, edges_b = _edges(rings_a), _edges(rings_b)
    points = [p for p, _q in edges_a if _on(p, edges_b)] + [p for p, _q in edges_b if _on(p, edges_a)]
    for i, p in enumerate(points):
        for q in points[i + 1:]:
            if math.dist(p, q) >= WALL_MIN:
                middle = ((p[0] + q[0]) / 2, (p[1] + q[1]) / 2)
                if _on(middle, edges_a) and _on(middle, edges_b):
                    return True
    return False


def _edges(rings) -> list:
    """Every outline segment, closing a ring that does not repeat its first point."""
    return [(ring[i], ring[(i + 1) % len(ring)]) for ring in rings for i in range(len(ring))]


def _on(point, edges) -> bool:
    """Whether a point lies on an outline, within ``WALL_GAP`` outside it or ``WALL_OVERLAP`` inside."""
    px, pz = point
    # even-odd rule over every ring, so a courtyard counts as outside
    inside = sum((az > pz) != (bz > pz) and px < ax + (pz - az) * (bx - ax) / (bz - az)
                 for (ax, az), (bx, bz) in edges) % 2
    reach = (WALL_OVERLAP if inside else WALL_GAP) + 1e-9
    for (ax, az), (bx, bz) in edges:
        dx, dz = bx - ax, bz - az
        denom = dx * dx + dz * dz
        t = 0.0 if denom == 0 else max(0.0, min(1.0, ((px - ax) * dx + (pz - az) * dz) / denom))
        if math.hypot(px - ax - t * dx, pz - az - t * dz) <= reach:
            return True
    return False


def register_footprints(ids):
    """Resolve building-register ids to explicit rings; return (table, missing references).

    Uses the optional building_register provider's building(id) lookup. Register
    outlines supply geometry only; appearance and height still use the usual evidence.
    """
    from world_provider import load_world_provider
    provider = load_world_provider('building_register', 'buildings.py', 'buildings', optional=True)
    footprints, missing = {}, []
    for identifier in dict.fromkeys(str(v).removeprefix('uos:') for v in ids):
        ref = 'uos:' + identifier
        rows = provider.building(identifier) if provider is not None else []
        row = rows[0] if len(rows) == 1 else {}
        entry = {'label': identifier, 'rings': row.get('rings')}
        try:
            footprint_columns({ref: entry})
        except ValueError:
            missing.append(ref)
        else:
            footprints[ref] = entry
    return footprints, missing


def footprint_labels(spec):
    """Labels owned by map ways or explicit footprint rings, for shared evidence tables."""
    return set((spec.get('ways') or {}).values()) | {
        row['label'] for row in (spec.get('footprints') or {}).values()}
