"""Fascia band detail: brick-family material, wall-following columns and course height (#582).

A ``fascia_band`` detail row stays a concrete (``fascia_colour``) or terracotta
box unless it opts in with any of ``material``, ``path`` or ``course``. Those
keys let a band read as a brick course on a diagonal wall.
"""
from __future__ import annotations

import block_reference

# course -> (block kind it needs, rendered height in blocks; 1 block = 1 m)
COURSES = {
    'block': 'full block, 1 m (the historical band)',
    'half': 'slab of the brick family, 0.5 m',
    'thin': 'flat trapdoor, 3/16 m (closest vanilla height to a ~0.2 m brick course)',
}
SIDES = ('bottom', 'top')


def _base_id(block: str) -> str:
    return block.replace('minecraft:', '').split('[', 1)[0]


def is_brick_family(block: str) -> bool:
    """Whether a block id is a brick block, slab, stairs or wall (any ``*brick*`` id)."""
    return 'brick' in _base_id(block)


def brick_slab(block: str) -> str | None:
    """Slab id for a brick-family block, or None when no slab exists.

    ``bricks`` -> ``brick_slab``; ``stone_bricks`` -> ``stone_brick_slab``;
    a slab id returns itself.

    @param block: brick-family block id (state and namespace ignored)
    @returns: slab block id, or None
    """
    base = _base_id(block)
    for suffix in ('_stairs', '_wall'):
        if base.endswith(suffix):
            base = base[: -len(suffix)]
    if base.endswith('_slab'):
        return base if block_reference.known_block(base) else None
    candidates = [f'{base}_slab']
    if base.endswith('s'):
        candidates.insert(0, f'{base[:-1]}_slab')
    return next((c for c in candidates if block_reference.known_block(c)), None)


def validate_fascia_band(row: dict, context: str) -> None:
    """Validate the optional brick-family keys of a ``fascia_band`` row.

    Keys: ``material`` (brick-family block id, or a trapdoor id with ``course:
    thin``), ``path`` (adjacent ``[x, z]`` wall columns, 8-connected so a
    diagonal wall needs no per-run rows), ``course`` (``block``, ``half``,
    ``thin``) and ``course_side`` (``bottom``/``top``). With ``path``, ``at[1]``
    and ``size[1]`` give the Y range and the ``at``/``size`` X and Z are
    ignored. A ``half`` or ``thin`` course is one row (``size[1]`` must be 1).

    @param row: detail row (not modified)
    @param context: error prefix
    @raises SystemExit: on an invalid key or combination
    """
    course = row.get('course', 'block')
    if course not in COURSES:
        raise SystemExit(f'{context}: fascia_band course must be one of {sorted(COURSES)}')
    if 'course_side' in row:
        if row['course_side'] not in SIDES:
            raise SystemExit(f'{context}: fascia_band course_side must be bottom or top')
        if course == 'block':
            raise SystemExit(f'{context}: fascia_band course_side needs course half or thin')
    material = row.get('material')
    if material is not None:
        if 'fascia_colour' in row:
            raise SystemExit(f'{context}: fascia_band material and fascia_colour are exclusive')
        if not isinstance(material, str) or not block_reference.known_block(material):
            raise SystemExit(f'{context}: fascia_band material must be a known block id')
        if course == 'thin':
            if not _base_id(material).endswith('_trapdoor'):
                raise SystemExit(f'{context}: fascia_band thin course material must be a trapdoor')
        elif not is_brick_family(material):
            raise SystemExit(f'{context}: fascia_band material must be a brick-family block id')
        elif course == 'half' and brick_slab(material) is None:
            raise SystemExit(f'{context}: fascia_band material {material!r} has no slab for a half course')
    elif course != 'block':
        raise SystemExit(f'{context}: fascia_band course {course} needs a material')
    if course != 'block' and row['size'][1] != 1:
        raise SystemExit(f'{context}: fascia_band course {course} is one row; size[1] must be 1')
    if 'path' in row:
        points = row['path']
        if (not isinstance(points, list) or not points
                or any(not isinstance(p, (list, tuple)) or len(p) != 2
                       or any(type(v) is not int for v in p) for p in points)):
            raise SystemExit(f'{context}: fascia_band path must be a non-empty list of [x, z] ints')
        if any(max(abs(a[0] - b[0]), abs(a[1] - b[1])) > 1 for a, b in zip(points, points[1:])):
            raise SystemExit(f'{context}: fascia_band path must follow adjacent wall columns')


def band_cells(row: dict) -> list[tuple[int, int, int]]:
    """Cells a band covers: the ``path`` columns over the Y range, else the box.

    @param row: validated detail row
    @returns: ``(x, y, z)`` list without duplicates, in a stable order
    """
    ax, ay, az = row['at']
    sx, sy, sz = row['size']
    if 'path' in row:
        columns = list(dict.fromkeys((int(x), int(z)) for x, z in row['path']))
    else:
        columns = [(ax + dx, az + dz) for dx in range(sx) for dz in range(sz)]
    return [(x, ay + dy, z) for dy in range(sy) for x, z in columns]


def band_block(row: dict, concrete: str) -> str:
    """Block state for a band row.

    Without ``material`` the historical ``concrete`` block is used, so existing
    specs are unchanged. A ``half`` course is the brick slab, a ``thin`` course
    is a flat trapdoor; ``course_side`` picks the bottom (default) or top.

    @param row: validated detail row
    @param concrete: fallback concrete/terracotta block
    @returns: block id or state
    """
    material = row.get('material')
    if material is None:
        return concrete
    side = row.get('course_side', 'bottom')
    course = row.get('course', 'block')
    if course == 'half':
        return f'{brick_slab(material)}[type={side}]'
    if course == 'thin':
        return f'{_base_id(material)}[half={side},open=false]'
    return _base_id(material) if '[' not in material else material
