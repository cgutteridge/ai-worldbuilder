"""Datum-explicit lidar evidence for specs; no building design decisions."""
from __future__ import annotations

import json
import math
from pathlib import Path
import re

import numpy as np

from house_footprints import footprint_labels


def measure(dsm, dtm, cells):
    """Summarise paired raw metre samples keyed by footprint column.

    Eave/ridge are p25/p90 estimates, not detected roof edges. Subtract DTM
    at each column before taking percentiles, including on sloping terrain.
    Missing pairs are omitted; less than half the footprint is unavailable.
    """
    pairs = [(dsm[c], dtm[c]) for c in cells if c in dsm and c in dtm
             and math.isfinite(dsm[c]) and math.isfinite(dtm[c])]
    if not cells or len(pairs) * 2 < len(cells):
        return None
    surface, terrain = np.asarray(pairs, dtype=float).T
    eave, ridge = np.percentile(surface - terrain, [25, 90])
    return {'datum': 'above_ground', 'eave_m': float(eave), 'ridge_m': float(ridge),
            'method': 'p25/p90 of DSM minus DTM per column', 'columns': len(pairs),
            'raw_dsm_m': [float(v) for v in np.percentile(surface, [25, 90])],
            'dtm_m': float(np.median(terrain)),
            'dtm_range_m': [float(terrain.min()), float(terrain.max())]}


def cached_measure(cells):
    """Read only cached lidar for a footprint; return None when unavailable."""
    import lidar_provider as lp
    if not cells:
        return None
    x0, z0 = min(x for x, z in cells), min(z for x, z in cells)
    x1, z1 = max(x for x, z in cells), max(z for x, z in cells)
    try:
        client = lp.tile_client(download=False)
        box = lp.mc_box_en(x0, z0, x1, z1)
        if any(client.missing(kind, *box) for kind in ('DTM', 'DSM')):
            return None
        grids = lp.mc_heights_float(client, x0, z0, x1, z1)
    except (LookupError, OSError, RuntimeError):
        return None
    samples = []
    for kind in ('dsm', 'dtm'):
        grid = np.asarray(grids[kind])  # provider grids are [x, z]
        samples.append({(x, z): float(grid[x - x0, z - z0]) for x, z in cells
                        if x - x0 < grid.shape[0] and z - z0 < grid.shape[1]})
    return measure(*samples, cells)


def _number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def validate_notes(spec, context):
    """Refuse ambiguous or mixed datums in optional per-label lidar_heights.

    Above-ground values are DSM minus DTM. Raw DSM claims must retain raw DTM
    and the Y offset; world-Y ground is never an operand for raw DSM.
    Legacy prose is reported by audit(), without rewriting existing specs.
    """
    table = spec.get('lidar_heights', {})
    if not isinstance(table, dict):
        raise ValueError(f'{context}: lidar_heights must be an object')
    for label, row in table.items():
        error = f'{context}: lidar_heights[{label}]'
        if label not in footprint_labels(spec) or not isinstance(row, dict):
            raise ValueError(f'{error}: needs a known label and height record')
        datum = row.get('datum')
        if datum not in ('above_ground', 'raw_dsm'):
            raise ValueError(f'{error}: datum must be above_ground or raw_dsm')
        allowed = {'datum', 'eave_m', 'ridge_m', 'method', 'columns', 'raw_dsm_m',
                   'dtm_m', 'dtm_range_m', 'y_offset'}
        if set(row) - allowed:
            raise ValueError(f'{error}: unknown height fields; raw DSM cannot use world-Y ground')
        if not all(_number(row.get(key)) for key in ('eave_m', 'ridge_m')):
            raise ValueError(f'{error}: eave_m and ridge_m must be finite metres')
        if row['ridge_m'] < row['eave_m']:
            raise ValueError(f'{error}: ridge_m must be >= eave_m')
        if datum == 'raw_dsm' and not all(_number(row.get(k)) for k in ('dtm_m', 'y_offset')):
            raise ValueError(f'{error}: raw_dsm needs raw dtm_m and y_offset')


def note_line(label, row):
    """Format height evidence with its datum beside the quoted values."""
    datum = ('above ground (DSM minus DTM per column)' if row['datum'] == 'above_ground'
             else f"raw DSM (DTM {row['dtm_m']:g} m; y_offset {row['y_offset']:g})")
    method = row.get('method') or 'claimed heights'
    return (f"{label}: lidar eave {row['eave_m']:.1f} m, ridge {row['ridge_m']:.1f} m {datum}; "
            f'{method}; edge/clutter uncertainty applies')


def audit(spec, measurements, *, tolerance_m=1.0, y_offset=None):
    """Report stale/missing notes and claims that cached measurements cannot reproduce.

    Raw DSM percentiles are compared to raw DSM, never reduced by a single
    terrain value on a hill. The supplied world offset checks raw provenance.
    """
    try:
        validate_notes(spec, spec.get('name', 'spec'))
    except ValueError as exc:
        return [str(exc)]
    gaps = []
    table = spec.get('lidar_heights', {})
    if not table and re.search(r'\b(?:eave|ridge)\b', spec.get('notes', ''), re.I):
        gaps.append('legacy eave/ridge prose: datum/claims unverified; record lidar_heights per label')
    for label in footprint_labels(spec):
        measured, claimed = measurements.get(label), table.get(label)
        if claimed is None:
            gaps.append(f'{label}: missing datum-explicit lidar_heights')
            continue
        if measured is None:
            gaps.append(f'{label}: cached DSM/DTM unavailable; claim unverified')
            continue
        raw = claimed['datum'] == 'raw_dsm'
        expected = measured['raw_dsm_m'] if raw else [measured['eave_m'], measured['ridge_m']]
        for key, value in zip(('eave_m', 'ridge_m'), expected):
            if abs(claimed[key] - value) > tolerance_m:
                gaps.append(f'{label}: {key} claim {claimed[key]:g} does not reproduce '
                            f'({value:.1f} m {claimed["datum"]})')
        if raw and abs(claimed['dtm_m'] - measured['dtm_m']) > tolerance_m:
            gaps.append(f'{label}: raw dtm_m does not reproduce')
        if raw and y_offset is not None and claimed['y_offset'] != y_offset:
            gaps.append(f'{label}: y_offset differs from world frame')
    return gaps


def measure_ways(ways, index):
    """Measure each labelled map footprint through the cache-only boundary."""
    from feature_evidence import _way_id
    footprints = {}
    by_index = {}
    for column, i in index.cells().items():
        by_index.setdefault(i, set()).add(column)
    for i, (rings, props) in enumerate(index.buildings):
        way = _way_id(props.get('osm_way_id') or props.get('osm_id'))
        footprints.setdefault(way, set()).update(by_index.get(i, set()))
    return {label: cached_measure(footprints.get(_way_id(way), set()))
            for way, label in ways.items()}


def main(argv=None):
    """Check explicit spec paths against cached lidar, printing findings without writes."""
    from script_env import make_parser
    from osm_footprints import OSMIndex
    from world_frame import load_frame
    parser = make_parser(__doc__)
    parser.add_argument('specs', nargs='+', type=Path)
    args = parser.parse_args(argv)
    index = OSMIndex(read_only=True)
    failed = False
    for path in args.specs:
        spec = json.loads(path.read_text())
        measurements = measure_ways(spec.get('ways', {}), index)
        from house_footprints import footprint_columns
        measurements.update({spec['footprints'][ref]['label']: cached_measure(cols)
                             for ref, cols in footprint_columns(spec.get('footprints', {})).items()})
        gaps = audit(spec, measurements, y_offset=load_frame().y_offset)
        for label, row in measurements.items():
            if row is not None:
                print(f'{path}: {note_line(label, row)}')
        for gap in gaps:
            print(f'{path}: CHECK: {gap}')
        failed |= bool(gaps)
    return int(failed)
