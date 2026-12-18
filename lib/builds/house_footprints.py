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
