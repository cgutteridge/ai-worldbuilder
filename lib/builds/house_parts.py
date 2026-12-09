"""Conservative opt-in resolution of one evidenced, flat rear extension per house.

Geometry resolution is pure; the house builder supplies cached surface heights and
journal ownership. A refusal leaves the parent's legacy geometry intact.
"""
from __future__ import annotations

import math

from cellmath import DIRS, N4, N8, majority_cell
from feature_volumes import connected_pieces, polygon_columns
from roof_material import roof_blocks

MISSING_HEIGHT = 'missing/nonfinite lidar height context'
JUNCTION_SUPPORTS = frozenset({'extent', 'surface_height', 'roof_overhang', 'low_room'})
MAX_JUNCTION_COLUMNS = 64


def _evidence_supports(evidence):
    """Return the union of ``supports`` of well-formed evidence references, else raise."""
    if not isinstance(evidence, list) or not evidence:
        raise ValueError('evidence references required')
    supported = set()
    for ref in evidence:
        if (not isinstance(ref, dict) or not isinstance(ref.get('source'), str)
                or not ref['source'].strip() or not isinstance(ref.get('date'), str)
                or not ref['date'].strip() or not isinstance(ref.get('supports'), list)
                or any(not isinstance(a, str) for a in ref['supports'])):
            raise ValueError('each evidence reference needs source, date and supports')
        supported.update(ref['supports'])
    return supported


def junction_columns(row):
    """Validate an explicit ``junction`` request; return its columns or None when absent.

    Only the presence of the key opts in. Anything malformed, unproven or unresolved
    raises ``ValueError`` so the caller refuses the whole part before reading heights.
    """
    if 'junction' not in row:
        return None
    junction = row['junction']
    if not isinstance(junction, dict):
        raise ValueError('junction must be an object')
    if junction.get('kind') != 'roof_overhang':
        raise ValueError('junction kind must be roof_overhang')
    cols = junction.get('columns')
    if (not isinstance(cols, list) or not 1 <= len(cols) <= MAX_JUNCTION_COLUMNS
            or any(not isinstance(c, list) or len(c) != 2
                   or any(isinstance(v, bool) or not isinstance(v, int) for v in c) for c in cols)):
        raise ValueError(f'junction needs 1 to {MAX_JUNCTION_COLUMNS} explicit integer [x, z] columns')
    band = {tuple(c) for c in cols}
    if len(band) != len(cols):
        raise ValueError('junction columns must be unique')
    try:
        supported = _evidence_supports(junction.get('evidence'))
    except ValueError as exc:
        raise ValueError(f'junction {exc}') from None
    if not JUNCTION_SUPPORTS <= supported:
        raise ValueError('junction needs extent, surface_height, roof_overhang and low_room evidence')
    unresolved = junction.get('unresolved')
    if not isinstance(unresolved, list) or unresolved:
        raise ValueError('junction has unresolved evidence attributes (unresolved must be an empty list); omitted')
    return band


def _junction_geometry(band, body, part, front, blocked, owned, way_columns):
    """Raise ValueError unless the band is one bounded rear strip behind the parent body."""
    dx, dz = DIRS[front]
    rear = lambda c: -dx * c[0] - dz * c[1]
    if band & (body | part):
        raise ValueError('junction overlaps the parent body or the part')
    perp = ((dz, -dx), (-dz, dx))
    edge = {p for p in body if (p[0] - dx, p[1] - dz) not in body}
    mean = sum(map(rear, body)) / len(body)
    for c in band:
        if rear(c) <= mean:
            raise ValueError('junction must lie behind the parent body')
        near = [(c[0] + u, c[1] + v) for u, v in N4 if (c[0] + u, c[1] + v) in body]
        behind = (c[0] + dx, c[1] + dz) in body
        # Staircase notch: a rear-edge column beside it plus a second parent neighbour.
        notch = len(near) >= 2 and any(
            (c[0] + u, c[1] + v) in edge for u, v in perp)
        if not (behind or notch):
            raise ValueError('junction column is not one column behind the parent rear edge')
    if len(band) > len(edge):
        raise ValueError('junction is wider than the parent rear edge')
    if len(connected_pieces(band)) != 1 or not any(
            (c[0] + u, c[1] + v) in part for c in band for u, v in N4):
        raise ValueError('junction must be one connected piece touching the part')
    if band & (blocked | owned):
        raise ValueError('junction intersects neighbouring footprint, fringe or owned feature')
    if majority_cell(way_columns | part | band) != majority_cell(way_columns):
        raise ValueError('junction would move the plan home cell')


def requested_columns(row):
    """Rasterize a bounded explicit polygon, refusing malformed/unbounded input."""
    polygon = row.get('polygon')
    if (not isinstance(polygon, list) or len(polygon) < 3
            or any(not isinstance(p, list) or len(p) != 2
                   or any(isinstance(v, bool) or not isinstance(v, (int, float))
                          or not math.isfinite(v) for v in p) for p in polygon)):
        raise ValueError('polygon needs at least three finite [x, z] vertices')
    xs, zs = zip(*polygon)
    if (max(xs) - min(xs) + 2) * (max(zs) - min(zs) + 2) > 10000:
        raise ValueError('polygon bounding box exceeds 10000 columns')
    return polygon_columns(polygon)


def resolve(row, *, cells, front, floor, eave, way_columns, blocked, owned, heights):
    """Return resolved body/part/join columns or a whole-part refusal.

    Heights are DSM block Y, owned/blocked are protected columns, and way_columns
    includes every original house footprint for the plan's home-cell check.
    """
    try:
        part = requested_columns(row)
        band = junction_columns(row) or set()
        if row.get('kind') != 'rear_extension':
            raise ValueError('only rear_extension is supported')
        evidence = row.get('evidence')
        if not isinstance(evidence, list) or not evidence:
            raise ValueError('outline, height and connection evidence required')
        supported = _evidence_supports(evidence)
        if not {'outline', 'height', 'parent', 'rear', 'connection'} <= supported:
            raise ValueError('outline, height, parent, rear and connection evidence required')
        if row.get('unresolved'):
            raise ValueError('unresolved evidence attributes; omitted')
        height = row.get('wall_height')
        if isinstance(height, bool) or not isinstance(height, int) or height not in (3, 4):
            raise ValueError('single-storey wall_height must be 3 or 4 blocks')
        roof = row.get('roof', {})
        if not isinstance(roof, dict) or roof.get('kind') != 'flat':
            raise ValueError('only flat roofs supported; pitched joins omitted')
        material = roof.get('material')
        if not isinstance(material, str):
            raise ValueError('roof needs a supported explicit material')
        resolved = roof_blocks(material, 'flatish')
        if not resolved['ok'] or not resolved['known'] or not resolved['full']:
            raise ValueError('roof needs a catalogue material with a full block')
        if floor + height >= eave:
            raise ValueError('extension roof must be below main eave')
        body = cells - part
        if (not part or not body or len(connected_pieces(part)) != 1
                or len(connected_pieces(body)) != 1):
            raise ValueError('part and remaining main body must each be connected and nonempty')
        if part & (blocked | owned):
            raise ValueError('part intersects neighbouring footprint, fringe or owned feature')
        if majority_cell(way_columns | part) != majority_cell(way_columns):
            raise ValueError('part would move the plan home cell')
        if band:
            _junction_geometry(band, body, part, front, blocked, owned, way_columns)
        low = part | band
        conn = row.get('connection')
        if (not isinstance(conn, list) or len(conn) != 2
                or any(not isinstance(c, list) or len(c) != 2
                       or any(isinstance(v, bool) or not isinstance(v, int) for v in c) for c in conn)):
            raise ValueError('connection needs adjacent [main, part] column coordinates')
        a, b = map(tuple, conn)
        dx, dz = DIRS[front]
        if a not in body or b not in low or b != (a[0] - dx, a[1] - dz):
            raise ValueError('connection must cross the rear main-to-part boundary')
        rear = lambda c: -dx * c[0] - dz * c[1]
        if (any(rear(c) < rear(b) for c in low)
                or sum(map(rear, low)) / len(low) <= sum(map(rear, body)) / len(body)):
            raise ValueError('ambiguous rear intersection; part must be behind its connection')
        union = body | low
        inner = {c for c in union if all((c[0] + u, c[1] + v) in union for u, v in N8)}
        if a not in inner or b not in inner:
            raise ValueError('connection has no usable interior clearance')
        # Every low column needs a supported height, not merely a median low patch.
        for c in part:
            h = heights.get(c)
            if h is None or not math.isfinite(h):
                raise ValueError(MISSING_HEIGHT)
            if abs(h - (floor + height)) > 1:
                raise ValueError('lidar height conflicts with requested flat roof')
        # Band columns are observed at main-roof height: finite and between the part
        # roof and the parent eave (plus one block of DSM tolerance).
        band_heights = {}
        for c in band:
            h = heights.get(c)
            if h is None or not math.isfinite(h):
                raise ValueError(MISSING_HEIGHT)
            if not floor + height + 2 <= h <= eave + 2:
                raise ValueError('junction height is not a main-roof overhang surface')
            band_heights[c] = h
        h = heights.get(a)
        if h is None or not math.isfinite(h) or h < floor + height + 2:
            raise ValueError('main/part height separation unresolved')
        upper = {c for c in body if any((c[0] + u, c[1] + v) in low for u, v in N8)}
        return {'body': body, 'part': part, 'junction': band, 'junction_heights': band_heights,
                'low': low, 'upper': upper, 'connection': (a, b),
                'height': height, 'material': material, 'reason': None}
    except (ValueError, TypeError, KeyError) as exc:
        return {'reason': str(exc)}


def surface_heights(columns):
    """Read cached DSM block heights only; missing context stays unknown."""
    import lidar_provider as lp
    from world_frame import load_frame
    if not columns:
        return {}
    xs, zs = zip(*columns)
    x0, z0, x1, z1 = min(xs), min(zs), max(xs), max(zs)
    lidar = lp.tile_client(download=False)
    if lidar.missing('DSM', *lp.mc_box_en(x0, z0, x1, z1)):
        return {}
    # Require float sampling: tile presence does not guarantee valid DSM pixels.
    grid = lp.mc_heights_float(lidar, x0, z0, x1, z1, geocraft=False)['dsm']
    offset = load_frame().y_offset
    return {c: float(grid[c[0] - x0, c[1] - z0]) + offset for c in columns}
