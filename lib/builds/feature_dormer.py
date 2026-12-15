"""Dormer detail: a fitted gable on a sloped roof (#580).

A ``dormer`` detail row is a small gabled projection with a window in its front wall.
Its own roof is a stair gable with a horizontal ridge; the main roof climbs the slope
until it reaches that ridge, so the gable ends in two valleys, a roof cheek on each
side and no hovering blocks. Everything is measured from the finished roof (the
per-column roof tops the detail pass already has), so the same row works on any
roof the feature builder produced, and it stays out of ``feature_roof_fit`` (which
fits a roof, not a dormer on one).

Frame: ``face`` is the way the slope descends and the way the window looks. The
footprint box (``at`` min corner, ``size``) is ``width`` across the face by ``depth``
up the slope; the front wall is the footprint row nearest ``face``.
"""
from __future__ import annotations

from cellmath import DIRS
import block_reference
from roof_material import family_variants

# stair ``facing`` is the upslope (rising) direction, as in the pitched roofs
_FACING_WORD = {DIRS['N']: 'north', DIRS['S']: 'south', DIRS['W']: 'west', DIRS['E']: 'east'}

MIN_WIDTH = 3
MIN_WALL = 2


def _is_int(value) -> bool:
    return type(value) is int


def _axes(row: dict) -> tuple[int, int]:
    """Footprint (width, depth) in blocks for the row's face.

    @param row: dormer row with ``face`` and ``size``
    @returns: ``(width, depth)``; width runs across the face, depth up the slope
    """
    sx, _sy, sz = row['size']
    return (sx, sz) if row['face'] in ('N', 'S') else (sz, sx)


def validate_dormer(row: dict, context: str) -> None:
    """Validate a ``dormer`` detail row.

    Keys: ``face`` (N/S/E/W, the downslope and window side), ``at`` (min corner of the
    footprint; Y is not used, the dormer seats on the built roof), ``size`` ``[sx,
    sy, sz]`` (``sy`` is the front-wall height below the gable, >= 2; the footprint
    width across the face is odd and >= 3, its depth up the slope >= 2), and the
    optional ``material`` (wall block, default the feature wall), ``roof`` (stair
    family of the dormer roof, default the feature roof material; it needs a stair
    variant), ``window`` (glass block, default ``glass``) and ``window_width``
    (odd, at most the width minus 2, default 1).

    @param row: detail row (not modified)
    @param context: error prefix
    @raises SystemExit: on an invalid key or combination
    """
    if row.get('face') not in DIRS:
        raise SystemExit(f'{context}: dormer face must be one of N/S/E/W')
    width, depth = _axes(row)
    if width < MIN_WIDTH or width % 2 == 0:
        raise SystemExit(f'{context}: dormer width across its face must be odd and >= {MIN_WIDTH} '
                         f'(size {row["size"]}, face {row["face"]})')
    if depth < 2:
        raise SystemExit(f'{context}: dormer depth up the slope must be >= 2 '
                         f'(size {row["size"]}, face {row["face"]})')
    if row['size'][1] < MIN_WALL:
        raise SystemExit(f'{context}: dormer size[1] (front wall height) must be >= {MIN_WALL}')
    for key in ('material', 'window'):
        if key in row and (not isinstance(row[key], str) or not block_reference.known_block(row[key])):
            raise SystemExit(f'{context}: dormer {key} must be a known block id')
    if 'roof' in row:
        if not isinstance(row['roof'], str) or not row['roof']:
            raise SystemExit(f'{context}: dormer roof must be a roof material name')
        stairs = family_variants(row['roof']).get('stairs')
        if stairs is None or not block_reference.known_block(stairs):
            raise SystemExit(f'{context}: dormer roof {row["roof"]!r} has no stair variant')
    ww = row.get('window_width', 1)
    if not _is_int(ww) or ww < 1 or ww % 2 == 0 or ww > width - 2:
        raise SystemExit(f'{context}: dormer window_width must be an odd int from 1 to {width - 2}')


def _frame(row: dict):
    """Map a footprint cell to dormer coordinates.

    @param row: validated dormer row
    @returns: ``(cells, across, down)`` where ``cells`` is ``{(x, z): (u, v)}`` with ``u``
        the signed offset from the centre line and ``v`` the rows up the slope from the
        front wall, ``across`` the unit vector along the width and ``down`` the face vector
    """
    ax, _ay, az = row['at']
    sx, _sy, sz = row['size']
    fx, fz = DIRS[row['face']]
    across = (abs(fz), abs(fx))
    box = [(ax + dx, az + dz) for dx in range(sx) for dz in range(sz)]
    front = max(x * fx + z * fz for x, z in box)
    side = [x * across[0] + z * across[1] for x, z in box]
    centre = (min(side) + max(side)) // 2
    cells = {(x, z): (x * across[0] + z * across[1] - centre, front - (x * fx + z * fz))
             for x, z in box}
    return cells, across, (fx, fz)


def plan_dormer(row: dict, roof_tops: dict, wall: str, roof: str) -> tuple[dict, list[str]]:
    """Block states of one dormer seated on the built roof.

    The front wall stands on the roof at the front row with a window above the sill.
    Behind it the two cheek walls rise from the roof slope to the eave of the dormer
    roof, and the stair gable runs back with a horizontal ridge. A cell is only written
    where it is above the main roof, so the roof climbs into the dormer and the join is
    the intersection, with no hover. The ridge reaching the main roof inside the depth
    is the check that the dormer is fitted; if it does not, nothing is built.

    @param row: validated dormer row
    @param roof_tops: built roof top per ``(x, z)`` column, before any detail
    @param wall: wall block for front wall, cheeks and gable fill
    @param roof: dormer roof material (needs a stair variant)
    @returns: ``({(x, y, z): state}, report lines)``; the cells are empty when not built
    """
    label = f"detail dormer at ({row['at'][0]},{row['at'][1]},{row['at'][2]})"
    names = family_variants(roof)
    stairs, full = names.get('stairs'), names['full']
    if stairs is None:
        return {}, [f'{label}: roof {roof!r} has no stair variant; not built']
    cells, across, down = _frame(row)
    front = [c for c, (_u, v) in cells.items() if v == 0]
    off = sorted(c for c in front if c not in roof_tops)
    if off:
        return {}, [f'{label}: front wall columns off the roof={off}; not built']
    width, depth = _axes(row)
    half = width // 2
    wall_h = row['size'][1]
    y0 = max(roof_tops[c] for c in front) + 1       # front sill
    eave = y0 + wall_h                              # first layer of the dormer roof
    ridge = eave + half - 1
    window = row.get('window', 'glass')
    reach = row.get('window_width', 1) // 2

    def stair(u: int) -> str:
        toward = (-across[0] if u > 0 else across[0], -across[1] if u > 0 else across[1])
        return (f'{stairs}[facing={_FACING_WORD[toward]},half=bottom,shape=straight,'
                'waterlogged=false]')

    out: dict[tuple[int, int, int], str] = {}
    clipped = 0
    meets = False
    for (x, z), (u, v) in sorted(cells.items(), key=lambda kv: (kv[1][1], kv[1][0])):
        if (x, z) not in roof_tops:
            clipped += 1
            continue
        top = roof_tops[(x, z)]
        wanted: dict[int, str] = {}
        if v == 0:
            for y in range(top + 1, eave):
                glazed = abs(u) <= reach and y >= y0 + 1
                wanted[y] = window if glazed else wall
            for k in range(half - 1):               # gable fill above the front wall
                if abs(u) < half - k:
                    wanted[eave + k] = wall
        elif abs(u) == half:
            for y in range(top + 1, eave):
                wanted[y] = wall
        if u == 0:
            wanted[ridge] = full
        else:
            wanted[eave + half - abs(u)] = stair(u)
        for y, state in wanted.items():
            if y > top:
                out[(x, y, z)] = state
        if u == 0 and v == depth - 1 and top >= ridge:
            meets = True
    if not meets:
        return {}, [f'{label}: ridge y={ridge} does not meet the roof within depth {depth}; not built']
    lines = [f'{label}: face {row["face"]} sill y={y0} eave y={eave} ridge y={ridge}, '
             f'{len(out)} blocks']
    if clipped:
        lines.append(f'{label}: unsupported cells={clipped}; clipped')
    return out, lines
