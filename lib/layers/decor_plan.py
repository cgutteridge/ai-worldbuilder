#!/usr/bin/env python3
"""Decor plan read from aerial, photos, map and designer (#150).

Each barrier or furniture item carries shared ``provenance``
(``lib/site/provenance.py``). Items that cannot be placed are kept on the plan
with a non-empty ``unresolved_reason`` — never silently dropped. The decor
layer builds only resolved rows. Furniture requires a mapped point or an imagery/street-view
observation; road class, lighting tags and area conventions never create furniture.

Sources (cheapest first; later still listed when they add something new):

  * vector map barriers and furniture points
  * garden plot barriers (convention / aerial hedge)
  * aerial dark-green rings immediately outside building footprints
  * aerial dark-green thin strips standing free of buildings (lidar-confirmed when given)
  * designer ``reference/decor-furniture.json`` (and optional observations)
  * photo observations that name a kind but no coordinate → unresolved
  * ``rejected_items`` in that file: a column inside a false furniture or
    outbuilding item lists it unresolved (``owner:``, ``agent:`` or ``unknown: not real``,
    by who rejected it) and it is not built
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Any

import barrier_vocab as bv
import cellmath
import outbuildings as ob
import provenance as prov

FACINGS = ('north', 'south', 'east', 'west')   # Minecraft: north is -z, south +z, east +x, west -x


def shelf_block(plank: str, facing: str | None) -> str:
    """Wooden shelf block state for a plank-style panel column, or the solid plank when no out is known.

    A shelf has a ``facing`` (its open front looks that way) and does not fill the square, so a panel
    run stops reading as a row of crates. Geometry (``template_shelf_body`` in the client assets, a
    north-facing shelf; the other facings are rotations): a solid back board 3/16 thick, flush with
    the block edge OPPOSITE the facing, plus a 2/16 lip at the top and bottom, 4/16 and 16/16 -- the
    whole thing is 5/16 deep and the open compartments face the way it points. So ``facing=<out>`` puts
    the board on the INNER (garden) edge of the boundary column and leaves 11/16 of the column empty
    on the outward side. Facing inward would hide the board's back to the street and put the open
    side in the garden. The shelf wood follows the plank tone (``oak_planks`` ->
    ``oak_shelf``, ``pale_oak_planks`` -> ``pale_oak_shelf``). With no outward direction on the item
    there is nothing to face, so the solid plank stays (labelled ``solid plank`` in the placement report).

    @param plank: plank block id from the tone table (``minecraft:`` prefix allowed)
    @param facing: ``north`` / ``south`` / ``east`` / ``west`` or None
    @returns: block state string, e.g. ``oak_shelf[facing=north]``
    """
    name = plank.removeprefix('minecraft:')
    if facing not in FACINGS or not name.endswith('_planks'):
        return name
    return f"{name.removesuffix('_planks')}_shelf[facing={facing}]"


TRACED_RUN_BASIS = 'traced run: fixed side, no plot evidence'
# A traced fence has no plot, so ``panel_runs`` gets an owner id no column carries and a far-off
# centre: every column votes alike, and a run's side does not depend on where it lies. The first
# centre (west) is the usual one: a north-south run faces east, an east-west row south, and a shallow
# sloping east-west run north or south by its slope. The others are tried in order only when the
# boards of that run do not join.
_NO_PLOT = -1
_TRACED_RUN_CENTRES = ((-10 ** 9, 0), (0, -10 ** 9), (10 ** 9, 0), (0, 10 ** 9))


def _traced_run(cells: list[tuple[int, int]], closed: set[tuple[int, int]]) -> dict[str, Any]:
    """Panel run for one connected traced piece: one side when its boards join, else turned at corners.

    @param cells: 8-connected traced columns
    @param closed: columns no added closer may stand on
    @returns: the first joined one-side run, else ``turned_run`` preferring each straight stretch's usual side
    """
    import garden_sources as gs

    def one_side(cols, centre):
        return gs.panel_runs(cols, _NO_PLOT, 'front', {}, closed, centre, fit=False)

    for centre in _TRACED_RUN_CENTRES:
        run = one_side(cells, centre)
        if gs.boards_joined(run):
            return run
    path = gs.walk(cells)
    ends = [path.index(q) for q in gs.simplify(path)]
    prefer: dict[tuple[int, int], str] = {}
    for i, j in zip(ends, ends[1:]):
        stretch = one_side(path[i:j + 1], _TRACED_RUN_CENTRES[0])
        for q in path[i:j + 1]:
            key = f'{q[0]},{q[1]}'
            if key not in stretch['cross']:
                prefer.setdefault(q, stretch['facing'][key])
    return gs.turned_run(cells, prefer, closed)


def _panel_traced_fences(items: list[dict[str, Any]], closed: set[tuple[int, int]],
                         beside_built: set[tuple[int, int]]) -> None:
    """Give designer-traced plank fence items their per-column panel facing, in place.

    Traced columns are not moved. The columns of all the items are panelled together, so items that
    touch join as one run; each connected piece picks its sides on its own (:func:`_traced_run`).
    Closer columns may be added; an added closer goes to an item it touches, an
    ``allow_against_build`` one first. A single-column item that touches no other has no run to join
    and stays a solid plank.

    @param items: ``plank_fence`` barrier items with ``cells``
    @param closed: columns no added closer may stand on
    @param beside_built: columns on or next to a build; open only beside an ``allow_against_build`` item
    """
    owner = {(int(x), int(z)): n for n, item in enumerate(items) for x, z in item['cells']}
    taken = set(owner)
    facing: dict[str, str] = {}
    basis: dict[str, str] = {}
    closers: set[tuple[int, int]] = set()
    for piece in sorted(map(sorted, cellmath.components(owner, cellmath.N8)), key=min):
        if len(piece) < 2 and len(items[owner[piece[0]]]['cells']) < 2:
            basis[f'{piece[0][0]},{piece[0][1]}'] = 'solid plank'
            continue
        allowed = {(x + a, z + b) for x, z in piece if items[owner[x, z]].get('allow_against_build')
                   for a in (-1, 0, 1) for b in (-1, 0, 1)}
        run = _traced_run(piece, closed | (beside_built - allowed) | (taken - set(piece)))
        taken.update(run['cells'])
        closers.update(run['closers'])
        facing.update(run['facing'])
        basis.update({key: run['basis'][key] if key in run['cross'] else TRACED_RUN_BASIS
                      for key in run['facing']})
        own = {q: owner[q] for q in piece}          # an added closer goes to an item of its own piece
        left = sorted(set(map(tuple, run['closers'])) - set(own))
        while left:                                 # a closer may touch only closers: those take owners first
            for q in left:
                near = [own[n] for a, b in cellmath.N8 if (n := (q[0] + a, q[1] + b)) in own]
                if near:
                    own[q] = min(near, key=lambda m: (not items[m].get('allow_against_build'), m))
            rest = [q for q in left if q not in own]
            if len(rest) == len(left):
                raise ValueError(f'closer columns touch no column of their run: {rest}')
            left = rest
        owner.update(own)
    for n, item in enumerate(items):
        cells = sorted(q for q, m in owner.items() if m == n)
        keys = [f'{x},{z}' for x, z in cells]
        item['cells'] = [list(q) for q in cells]
        item['facing_basis'] = {key: basis[key] for key in keys}
        if any(key in facing for key in keys):
            item['closers'] = [list(q) for q in cells if q in closers]
            item['facing'] = {key: facing[key] for key in keys}


MIN_BORDER_CELLS = 4
MAX_FREE_HEDGE_WIDTH = 3
HEDGE_RAISE = (1, 3)
MIN_RAISED_SHARE = 0.5


def _item_id(prefix: str, *parts: Any) -> str:
    body = '-'.join(str(p).replace(',', 'm') for p in parts)
    return f'{prefix}-{body}'


def aerial_building_border_hedges(
    footprint: set[tuple[int, int]],
    rgb: Mapping[tuple[int, int], Any],
    canopy: set[tuple[int, int]] | None = None,
    *,
    lidar_hm: Mapping[str, Any] | None = None,
    min_cells: int = MIN_BORDER_CELLS,
    evidence_ids: Sequence[str] = (),
    root=None,
) -> list[dict[str, Any]]:
    """Hedge plan items from dark-green aerial columns immediately outside footprints.

    A column counts only when its aerial colour is green (``is_hedge_green``); dark blue-grey
    building shadow does not. When a lidar heightmap is given, a strip must also stand 1-3
    blocks above bare terrain, else it is listed unresolved (never built).

    Tree-canopy columns are ignored. Components shorter than ``min_cells`` are
    still returned, marked unresolved, so the gap is listed rather than skipped.

    @param footprint: building footprint columns
    @param rgb: aerial colour samples ``{(x, z): rgb}``
    @param canopy: lidar/nDSM tree-canopy columns to ignore
    @param lidar_hm: optional DSM/DTM heightmap confirming the strip is raised
    @param min_cells: minimum connected columns for a resolved hedge strip
    @param evidence_ids: evidence ids attached to each item's provenance
    @param root: world root for evidence id checks; ``None`` skips the check
    @returns: hedge barrier items (resolved and unresolved)
    """
    from ground_sources import is_hedge_green
    use_lidar = bool(lidar_hm) and 'terrain' in lidar_hm

    skip = canopy or set()
    shade: set[tuple[int, int]] = set()
    for x, z in footprint:
        for dx, dz in cellmath.N4:
            q = (x + dx, z + dz)
            if q in footprint or q in skip or q not in rgb:
                continue
            if is_hedge_green(rgb[q]):
                shade.add(q)
    if not shade:
        return []

    out: list[dict[str, Any]] = []
    for i, group in enumerate(sorted(cellmath.components(shade, cellmath.N8), key=lambda g: (min(g), len(g)))):
        cells = sorted(group)
        item: dict[str, Any] = {
            'id': _item_id('hedge-border', i, cells[0][0], cells[0][1]),
            'kind': 'hedge',
            'role': 'barrier',
            'cells': [list(c) for c in cells],
            'block': bv.HEDGE_BLOCK,
            'height': bv.DEFAULT_HEIGHT['hedge'],
            'height_source': 'default',
            'allow_against_build': True,
            'note': 'aerial dark-green strip against building footprint',
        }
        reason = ''
        if len(cells) < min_cells:
            reason = f'too short for a hedge strip ({len(cells)} < {min_cells} columns)'
        elif use_lidar and _raised_fraction(lidar_hm, cells) < MIN_RAISED_SHARE:
            reason = 'lidar shows no 1-3 block vegetation along the strip (colour alone is not a hedge)'
        prov.attach_provenance(
            item,
            source='aerial',
            confidence='low' if reason else 'medium',
            evidence_ids=evidence_ids,
            unresolved_reason=reason,
            root=root,
        )
        out.append(item)
    return out


def _lidar_raises(hm: Mapping[str, Any], cells: Iterable[tuple[int, int]]) -> list[int]:
    """DSM minus DTM (blocks) for each of ``cells`` inside the grid; tree, roof, structure and no-data columns are skipped."""
    from lidar_heightmap import TREE, TREE_OVER_ROOF, ROOF, STRUCTURE

    out: list[int] = []
    for x, z in cells:
        i, j = x - int(hm['x0']), z - int(hm['z0'])
        if 0 <= i < hm['h'].shape[0] and 0 <= j < hm['h'].shape[1]:
            if hm['kind'][i, j] in (TREE, TREE_OVER_ROOF, ROOF, STRUCTURE) or hm['terrain'][i, j] <= 0:
                continue
            out.append(int(hm['h'][i, j] - hm['terrain'][i, j]))
    return out


def _raised_fraction(hm: Mapping[str, Any], cells: Iterable[tuple[int, int]]) -> float:
    """Share of ``cells`` whose DSM stands 1-3 blocks above the DTM (tree and roof columns never count)."""
    cells = list(cells)
    lo, hi = HEDGE_RAISE
    return sum(lo <= r <= hi for r in _lidar_raises(hm, cells)) / len(cells)


def lidar_barrier_height(hm: Mapping[str, Any] | None, cells: Iterable[tuple[int, int]]) -> int | None:
    """Barrier height hinted by lidar, or ``None`` when lidar gives no clear reading.

    At least ``MIN_RAISED_SHARE`` of the columns must stand 1-3 blocks above bare terrain
    (tree and roof columns excluded); the hint is the median of those raises. Lidar only
    sizes a barrier something else already named; it never makes one.
    """
    cells = list(cells)
    if not hm or 'terrain' not in hm or not cells:
        return None
    lo, hi = HEDGE_RAISE
    raises = sorted(r for r in _lidar_raises(hm, cells) if lo <= r <= hi)
    if len(raises) / len(cells) < MIN_RAISED_SHARE:
        return None
    return raises[len(raises) // 2]


def aerial_free_hedges(
    footprint: set[tuple[int, int]],
    rgb: Mapping[tuple[int, int], Any],
    canopy: set[tuple[int, int]] | None = None,
    taken: set[tuple[int, int]] | None = None,
    *,
    lidar_hm: Mapping[str, Any] | None = None,
    min_cells: int = MIN_BORDER_CELLS,
    max_width: int = MAX_FREE_HEDGE_WIDTH,
    evidence_ids: Sequence[str] = (),
    root=None,
) -> list[dict[str, Any]]:
    """Hedge items from thin dark-green aerial strips standing free of buildings (I-035).

    Shade columns outside footprints, canopy and ``taken`` barrier columns are
    grouped; only elongated groups (at least ``min_cells`` long, mean width at
    most ``max_width``) count, so a shaded lawn patch is not a hedge. When a
    lidar heightmap is given, at least ``MIN_RAISED_SHARE`` of the strip must stand 1-3 blocks
    above bare terrain (medium confidence); without lidar the item is low.

    @param footprint: building footprint columns
    @param rgb: aerial colour samples ``{(x, z): rgb}``
    @param canopy: tree-canopy columns to ignore
    @param taken: columns already planned as barriers
    @param lidar_hm: optional DSM/DTM heightmap confirming the strip is raised
    @param evidence_ids: evidence ids attached to each item's provenance
    @param root: world root for evidence id checks
    @returns: resolved hedge barrier items
    """
    from ground_sources import is_hedge_green

    skip = (canopy or set()) | (taken or set()) | footprint
    shade = {q for q, c in rgb.items() if q not in skip and is_hedge_green(c)}
    use_lidar = bool(lidar_hm) and 'terrain' in lidar_hm
    out: list[dict[str, Any]] = []
    for group in sorted(cellmath.components(shade, cellmath.N8), key=min):
        xs, zs = [q[0] for q in group], [q[1] for q in group]
        length = max(max(xs) - min(xs), max(zs) - min(zs)) + 1
        if length < min_cells or len(group) / length > max_width:
            continue
        if use_lidar and _raised_fraction(lidar_hm, group) < MIN_RAISED_SHARE:
            continue
        cells = sorted(group)
        out.append(_barrier_item(
            'hedge', cells,
            source='aerial', confidence='medium' if use_lidar else 'low',
            evidence_ids=evidence_ids, root=root,
            note='aerial dark-green strip away from buildings',
            item_id=_item_id('hedge-free', cells[0][0], cells[0][1]),
        ))
    return out


def _barrier_item(
    kind: str,
    cells: Iterable[tuple[int, int]],
    *,
    source: str,
    confidence: str,
    evidence_ids: Sequence[str] = (),
    allow_against_build: bool = False,
    note: str = '',
    block: str | None = None,
    height: int | None = None,
    item_id: str = '',
    root=None,
) -> dict[str, Any]:
    ordered = sorted({(int(x), int(z)) for x, z in cells})
    item: dict[str, Any] = {
        'id': item_id or _item_id(kind, ordered[0][0], ordered[0][1]) if ordered else _item_id(kind, 'empty'),
        'kind': kind,
        'role': 'barrier',
        'cells': [list(c) for c in ordered],
        'block': block or bv.DEFAULT_BLOCK[kind],
        'height': int(height if height is not None else bv.DEFAULT_HEIGHT[kind]),
        'height_source': 'default' if height is None else 'explicit',
        'allow_against_build': bool(allow_against_build),
    }
    if note:
        item['note'] = note
    prov.attach_provenance(
        item,
        source=source,
        confidence=confidence,
        evidence_ids=evidence_ids,
        root=root,
    )
    return item


def _furniture_item(
    x: int,
    z: int,
    kind: str,
    *,
    source: str,
    confidence: str,
    evidence_ids: Sequence[str] = (),
    note: str = '',
    root=None,
    rotation: int | None = None,
    rotation_source: str = 'default',
) -> dict[str, Any]:
    """Furniture plan item at an anchor column.

    A multi-block kind (``street_furniture.FOOTPRINTS``) carries ``rotation`` (0, 90, 180 or 270 degrees
    clockwise from above, default 0) and ``rotation_source``. Table anchors are centre columns; a bench
    anchor is one observed seat, and its second-seat offset and stair facing rotate together.
    """
    import street_furniture as sf

    item: dict[str, Any] = {
        'id': _item_id(kind, x, z),
        'kind': kind,
        'role': 'furniture',
        'cell': [int(x), int(z)],
    }
    if kind in sf.FOOTPRINTS:
        item['rotation'] = int(rotation or 0)
        item['rotation_source'] = rotation_source
    if note:
        item['note'] = note
    prov.attach_provenance(
        item,
        source=source,
        confidence=confidence,
        evidence_ids=evidence_ids,
        root=root,
    )
    return item


# Cross-source association reach: the anchor column or one of its eight neighbours.
FURNITURE_MATCH_REACH = 1
# Suppression sources that are real observations of an object.
OBSERVED_SOURCES = ('aerial', 'photo_read')


def _observation_ref(item: Mapping[str, Any]) -> dict[str, Any]:
    return {'id': item.get('id'), 'kind': item.get('kind'), 'cell': list(item['cell'])}


def _column_distance(a: Sequence[int], b: Sequence[int]) -> float:
    return round(((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2) ** 0.5, 2)


def _suppression(*, kind, cell, source, evidence_ids, note, winners, distance, reason) -> dict[str, Any]:
    """Record of an observation that places nothing because another item stands for it."""
    return {'kind': kind, 'cell': list(cell), 'source': source,
            'evidence_ids': [str(e) for e in evidence_ids or ()], 'note': note,
            'winners': [_observation_ref(w) for w in winners],
            'distance': distance, 'reason': reason}


def _conflict(kind_of_conflict, item, mapped, outcome, reason) -> dict[str, Any]:
    return {'type': kind_of_conflict, **_observation_ref(item),
            'mapped': [{**_observation_ref(m),
                        'distance': _column_distance(item['cell'], m['cell'])} for m in mapped],
            'outcome': outcome, 'reason': reason}


def associate_furniture(items: Sequence[dict[str, Any]], suppressed: Sequence[Mapping[str, Any]] = ()):
    """Associate resolved designer/photo furniture with same-kind mapped points nearby.

    Only mapped-to-observed pairs within :data:`FURNITURE_MATCH_REACH` are associated. Mapped
    points are never merged or dropped, and each absorbs at most one observation off its own
    column, so a further aerial observation stays a separate item.

    @param items: decor plan items
    @param suppressed: suppressions already made at identical anchors (their mapped winners are taken)
    @returns: ``(kept items, new suppression records, conflict records)``; a conflict is
        ``ambiguous`` (several mapped candidates, or the only ones already matched) or
        ``different_kind`` (a mapped item of another kind in reach; both are kept)
    """
    def resolved(item):
        return (item.get('role') == 'furniture' and item.get('cell')
                and not prov.is_unresolved(item.get(prov.PROVENANCE_KEY)))

    def source(item):
        return item[prov.PROVENANCE_KEY]['source']

    def reach(item, other):
        return max(abs(a - b) for a, b in zip(item['cell'], other['cell'])) <= FURNITURE_MATCH_REACH

    mapped = [i for i in items if resolved(i) and source(i) == 'vector_map']
    taken = {(w['kind'], tuple(w['cell'])) for row in suppressed for w in row['winners']
             if w['kind'] == row['kind'] and row['source'] in OBSERVED_SOURCES}
    pairs = []
    for item in items:
        if not resolved(item) or source(item) == 'vector_map':
            continue
        near = [m for m in mapped if reach(item, m)]
        near.sort(key=lambda m: (_column_distance(item['cell'], m['cell']), m['cell']))
        if near:
            pairs.append((item, [m for m in near if m['kind'] == item['kind']],
                          [m for m in near if m['kind'] != item['kind']]))
    # Observations with the fewest candidates choose first, then the closest.
    pairs.sort(key=lambda p: (len(p[1]), _column_distance(p[0]['cell'], p[1][0]['cell']) if p[1] else 0,
                              p[0]['cell']))
    dropped: set[int] = set()
    records, conflicts = [], []
    for item, same, different in pairs:
        outcome = 'kept'
        exact = [m for m in same if m['cell'] == item['cell']]
        free = exact or [m for m in same if (m['kind'], tuple(m['cell'])) not in taken]
        if free:
            outcome = 'suppressed'
            dropped.add(id(item))
            taken.add((free[0]['kind'], tuple(free[0]['cell'])))
            winners = exact[:1] or same
            if len(winners) > 1:
                reason = 'same kind within reach of several mapped points; counted as one of that group'
                conflicts.append(_conflict('ambiguous', item, winners, outcome, reason))
            else:
                reason = ('same kind at the mapped anchor' if exact
                          else 'same kind adjacent to a mapped point')
            record = _suppression(
                kind=item['kind'], cell=item['cell'], source=source(item),
                evidence_ids=item[prov.PROVENANCE_KEY].get('evidence_ids'),
                note=item.get('note', ''), winners=winners,
                distance=_column_distance(item['cell'], winners[0]['cell']), reason=reason)
            record['id'] = item.get('id')
            if 'rotation' in item:
                record['rotation'] = item['rotation']
            records.append(record)
        elif same:
            conflicts.append(_conflict(
                'ambiguous', item, same, outcome,
                'mapped points in reach already match another observation; kept as separate'))
        if different:
            conflicts.append(_conflict('different_kind', item, different, outcome,
                                       'mapped item of a different kind within reach'))
    return [i for i in items if id(i) not in dropped], records, conflicts


def _footprint_columns(cell: tuple[int, int]) -> set[tuple[int, int]]:
    """Building footprint columns that touch the cell (live OSM index)."""
    from osm_footprints import OSMIndex

    x0, z0, x1, z1 = cellmath.bounds(cell)
    return {
        q for q in OSMIndex().cells()
        if x0 <= q[0] <= x1 and z0 <= q[1] <= z1
    }


def _lidar_components(hm, footprint, canopy) -> list[list[tuple[int, int]]]:
    """Connected DSM-above-DTM columns outside footprints, canopy, trees and roofs."""
    from lidar_heightmap import TREE, TREE_OVER_ROOF, ROOF

    if not hm or 'terrain' not in hm:
        return []
    columns = set()
    for i in range(hm['h'].shape[0]):
        for j in range(hm['h'].shape[1]):
            q = (int(hm['x0']) + i, int(hm['z0']) + j)
            if q in footprint or q in canopy or hm['kind'][i, j] in (TREE, TREE_OVER_ROOF, ROOF):
                continue
            if hm['terrain'][i, j] > 0 and hm['h'][i, j] > hm['terrain'][i, j]:
                columns.add(q)
    return sorted((sorted(g) for g in cellmath.components(columns, cellmath.N8)), key=min)


def _group_height(hm, group) -> int:
    """Tallest DSM-above-DTM rise (blocks) over a group of lidar columns."""
    return max(int(hm['h'][a - hm['x0'], b - hm['z0']] - hm['terrain'][a - hm['x0'], b - hm['z0']])
               for a, b in group)


def lidar_objects(hm, footprint, canopy, observations, *, root=None, components=None):
    """Plan items for lidar objects that a photo or aerial label names; lone lumps are ignored.

    Lidar is a guide, never a trigger: a DSM-above-DTM group with no label on it adds
    nothing, not even an unresolved row. Labels use the existing observation schema:
    ``kind``, ``cell: [x,z]``, optional ``source`` (photo_read or aerial), evidence_ids and
    note. A label must lie on the object. Conflicting, unknown and transient labels never
    authorize placement (unresolved), and a labelled object vetoes map/designer points on it.
    Returns plan items plus the columns of the labelled objects.
    """
    import street_furniture as sf

    out = []
    columns: set[tuple[int, int]] = set()
    for group in (_lidar_components(hm, footprint, canopy) if components is None else components):
        group = set(group)
        labels = [o for o in observations if o.get('cell') and tuple(o['cell']) in group]
        if not labels:
            continue
        columns |= group
        valid = [o for o in labels if o.get('kind') in sf.FURNITURE_KINDS
                 and o.get('source', 'photo_read') in ('photo_read', 'aerial')
                 and not o.get('unresolved_reason')]
        # Any incompatible label blocks the whole component, including a vehicle
        # touching an otherwise plausible furniture observation.
        kinds = {o.get('kind') for o in labels}
        resolved = bool(valid) and len(kinds) == 1 and len(valid) == len(labels)
        label = valid[0] if resolved else {}
        x, z = tuple(label['cell']) if resolved else min(group)
        kind = str(label.get('kind') or 'unknown')
        rotation, rotation_error = sf.parse_rotation(label.get('rotation'))
        item = _furniture_item(
            x, z, kind, source=label.get('source', 'photo_read') if resolved else 'inference',
            confidence='medium' if resolved else 'low',
            evidence_ids=label.get('evidence_ids') or (), root=root,
            note=str(label.get('note') or 'lidar surface above bare terrain'),
            rotation=rotation, rotation_source='observation',
        )
        item['id'] = _item_id('lidar-object', *min(group))
        item['lidar_cells'] = [list(q) for q in sorted(group)]
        item['lidar_height'] = _group_height(hm, group)
        if not resolved:
            item['provenance']['unresolved_reason'] = (
                'lidar object needs an unambiguous photo/aerial permanent furniture label')
        elif rotation_error and kind in sf.FOOTPRINTS:
            item['provenance']['unresolved_reason'] = rotation_error
        out.append(item)
    return out, columns


def _lidar_hints(items, hm, components) -> None:
    """Add lidar size hints, in place, to items something else already named.

    Barriers whose height is only the kind's default take a height from :func:`lidar_barrier_height`
    (an explicit garden or designer height wins); furniture standing on a lidar
    object carries ``lidar_height`` and ``lidar_cells`` for the placer.
    """
    if not hm or 'terrain' not in hm:
        return
    by_cell = {q: g for g in components for q in g}
    for item in items:
        if item.get('role') == 'barrier' and item.get('height_source') == 'default':
            hint = lidar_barrier_height(hm, (tuple(c) for c in item.get('cells') or []))
            if hint is not None:
                item['height'] = hint
                item['height_source'] = 'lidar'
        elif item.get('role') == 'furniture' and item.get('cell') and 'lidar_cells' not in item:
            group = by_cell.get(tuple(item['cell']))
            if group:
                item['lidar_cells'] = [list(q) for q in sorted(group)]
                item['lidar_height'] = _group_height(hm, group)


def _apply_rejections(items: Sequence[dict[str, Any]], rejected) -> None:
    """Mark furniture and outbuildings that contain a rejected column.

    Barriers are left alone. The reason replaces any earlier unresolved reason:
    someone has judged the item not real.

    @param items: decor plan items, mutated in place
    @param rejected: rejection entries (:func:`street_furniture.rejected_items`)
    """
    import street_furniture as sf

    if not rejected:
        return
    for item in items:
        if item.get('role') not in ('furniture', ob.KIND):
            continue
        reason = sf.veto_reason(item, rejected)
        if not reason:
            continue
        provenance = item.get(prov.PROVENANCE_KEY)
        if isinstance(provenance, dict):
            provenance['unresolved_reason'] = reason
        else:
            prov.attach_provenance(
                item, source='inference', confidence='low', unresolved_reason=reason)


def build_decor_plan(
    cell: tuple[int, int],
    *,
    map_barriers: Mapping[str, set[tuple[int, int]]] | None = None,
    map_furniture: Sequence[tuple[int, int, str]] = (),
    designer_items: Sequence[Mapping[str, Any]] = (),
    photo_observations: Sequence[Mapping[str, Any]] = (),
    lidar_hm: Mapping[str, Any] | None = None,
    garden: Sequence[Mapping[str, Any]] | None = None,
    rgb: Mapping[tuple[int, int], Any] | None = None,
    canopy: set[tuple[int, int]] | None = None,
    footprint: set[tuple[int, int]] | None = None,
    free_hedges: bool = False,
    openings: set[tuple[int, int]] | None = None,
    frontages: Sequence[Mapping[str, Any]] | None = None,
    outbuilding_footprints: Sequence[Mapping[str, Any]] = (),
    lidar_rise: Mapping[str, Any] | None = None,
    plot_owner: Mapping[tuple[int, int], int] | None = None,
    building_columns: set[tuple[int, int]] | None = None,
    water: set[tuple[int, int]] | None = None,
    rejected_items: Sequence = (),
    way: set[tuple[int, int]] | None = None,
    owned_columns: set[tuple[int, int]] | None = None,
    evidence_ids: Sequence[str] = (),
    root=None,
) -> dict[str, Any]:
    """Build a decor plan for one cell from map, garden, aerial and photos.

    @param cell: ``(tx, tz)``
    @param map_barriers: optional ``{'hedge'|'wall'|'fence': set[(x,z)]}``; fetched when omitted
    @param map_furniture: ``(x, z, kind)`` triples from the vector map
    @param designer_items: rows from ``decor-furniture.json`` (may include ``evidence``)
    @param photo_observations: photo/aerial kind/note rows; cell coordinates label lidar objects
    @param lidar_hm: DSM/DTM heightmap; omitted means no lidar candidates
    @param garden: optional garden barrier items with provenance; ``garden_barriers(cell)`` when omitted
    @param rgb: optional aerial colours; fetched when omitted
    @param canopy: optional tree-canopy columns
    @param footprint: optional building columns; OSM index when omitted
    @param free_hedges: also plan free-standing aerial hedges (off: on 48,-45 it found only
        carriageway shadow and missed the hedges OSM maps)
    @param openings: entrance-gap columns reserved in garden boundaries; read from the garden
        report when ``garden`` is built here
    @param frontages: shared residential frontage descriptions (``garden_sources``); echoed in
        the plan as ``frontages`` (compact) for the report
    @param outbuilding_footprints: mapped outbuildings (``outbuildings.mapped_outbuilding_footprints``)
    @param lidar_rise: raw nDSM (``outbuildings.lidar_rise``); ``None`` plans no lidar outbuildings
    @param plot_owner: ``{(x, z): plot id}``; read from the garden report when ``garden`` is built here
    @param building_columns: every building column near the cell (outbuilding blobs keep one column
        clear of them); ``footprint`` when omitted
    @param water: mapped water columns; no lidar outbuilding candidate is proposed on them (#324)
    @param rejected_items: rejections (:func:`street_furniture.rejected_items`); a column inside
        a furniture or outbuilding item lists it unresolved (``owner:``, ``agent:`` or
        ``unknown: not real``, by who rejected it)
    @param way: road, path, water and railway columns; a traced fence adds no closer on them
    @param owned_columns: columns of other builds; treated as buildings for added fence closers
    @param evidence_ids: default evidence ids for aerial-derived rows
    @param root: world root for provenance evidence checks
    @returns: ``{'cell': [tx, tz], 'items': [...], 'reserved': {...}, 'frontages': [...],
        'suppressed_observations': [...], 'observation_conflicts': [...]}`` (the last two from
        identical anchors and :func:`associate_furniture`)
    """
    from ground_sources import OSMGround, aerial_rgb
    import garden_sources as gs
    import street_furniture as sf

    items: list[dict[str, Any]] = []
    seen_barrier: set[tuple[int, int]] = set()
    seen_furniture: set[tuple[int, int]] = set()
    anchored: dict[tuple[int, int], dict[str, Any]] = {}   # the item holding each furniture anchor
    suppressed: list[dict[str, Any]] = []
    conflicts: list[dict[str, Any]] = []
    traced_fences: set[str] = set()                       # designer-traced plank fence item ids

    vmap = None
    if map_barriers is None or garden is None:
        vmap = OSMGround(cell)
    if map_barriers is None:
        assert vmap is not None
        map_barriers = {'hedge': set(vmap.hedge), 'wall': set(vmap.wall), 'fence': set(vmap.fence)}
    if not map_furniture and vmap is not None:
        map_furniture = list(vmap.furniture)
    route: set[tuple[int, int]] = set()
    garden_report: dict[str, Any] = {}
    if garden is None:
        garden = gs.garden_barriers(cell, rgb=rgb, report=garden_report,
                                   map_columns=set().union(*(set(c) for c in map_barriers.values())))
        if openings is None:
            openings = {tuple(q) for q in garden_report.get('openings', ())}
            route = {tuple(q) for q in garden_report.get('route_reserved', ())}
        if frontages is None:
            frontages = garden_report.get('frontages', [])
        if plot_owner is None:
            plot_owner = garden_report.get('plots')
    if rgb is None:
        rgb = aerial_rgb(cell)
    if canopy is None:
        canopy = gs.tree_canopy_columns(cell)
    if footprint is None:
        footprint = _footprint_columns(cell)

    kind_map = {'hedge': 'hedge', 'wall': 'brick_wall', 'fence': 'iron_bars'}
    for key, kind in kind_map.items():
        cols = map_barriers.get(key) or set()
        if not cols:
            continue
        for group in sorted(map(sorted, cellmath.components(cols, cellmath.N8)), key=min):
            for q in group:
                seen_barrier.add(q)
            items.append(_barrier_item(
                kind, group,
                source='vector_map', confidence='high',
                evidence_ids=evidence_ids, root=root,
                item_id=_item_id(f'map-{kind}', min(group)[0], min(group)[1]),
            ))

    district_items = []
    for garden_item in garden:
        if garden_item.get('kind') not in bv.BARRIER_KINDS:
            items.append(mark_unplaced(
                garden_item, f"unknown barrier kind {garden_item.get('kind')!r}"))
            continue
        if (garden_item.get('scope') or {}).get('layer') == 'district':
            district_items.append(garden_item)       # area inference follows every observed source
            continue
        cols = [tuple(q) for q in garden_item['cells'] if tuple(q) not in seen_barrier]
        if not cols:
            continue
        seen_barrier.update(cols)
        items.append({**garden_item, 'cells': [list(q) for q in cols]})

    border_items = aerial_building_border_hedges(
        footprint, rgb, canopy, lidar_hm=lidar_hm,
        evidence_ids=evidence_ids, root=root,
    )
    for item in border_items:
        cells = [tuple(c) for c in item.get('cells') or []]
        fresh = [c for c in cells if c not in seen_barrier]
        if not fresh and not prov.is_unresolved(item.get('provenance')):
            continue
        if fresh and len(fresh) != len(cells):
            item['cells'] = [list(c) for c in sorted(fresh)]
            reason = ''
            if not prov.is_unresolved(item.get('provenance')):
                if len(fresh) < MIN_BORDER_CELLS:
                    reason = (f'too short for a hedge strip after map overlap '
                              f'({len(fresh)} < {MIN_BORDER_CELLS} columns)')
                elif (lidar_hm and 'terrain' in lidar_hm
                      and _raised_fraction(lidar_hm, fresh) < MIN_RAISED_SHARE):
                    reason = 'lidar shows no 1-3 block vegetation along the strip after barrier overlap'
            if reason:
                item['provenance'] = prov.provenance_record(
                    source='aerial',
                    confidence='low',
                    evidence_ids=evidence_ids,
                    unresolved_reason=reason,
                    root=root,
                )
        for c in fresh:
            seen_barrier.add(c)
        items.append(item)

    for x, z, kind in map_furniture:
        if kind not in sf.FURNITURE_KINDS or (x, z) in seen_furniture:
            continue
        seen_furniture.add((x, z))
        anchored[x, z] = _furniture_item(
            x, z, kind,
            source='vector_map', confidence='high',
            evidence_ids=evidence_ids, root=root,
        )
        items.append(anchored[x, z])

    for raw in designer_items:
        kind = raw.get('kind')
        if kind in ob.DESIGNER_KINDS:
            continue                                  # outbuilding traces: planned below, after lidar
        if kind not in sf.FURNITURE_KINDS:
            # Designer may propose barrier strips with cells.
            if kind in bv.BARRIER_KINDS and raw.get('cells'):
                cells = [(int(c[0]), int(c[1])) for c in raw['cells']]
                fresh = [c for c in cells if c not in seen_barrier]
                if not fresh:
                    continue
                for c in fresh:
                    seen_barrier.add(c)
                src, conf = sf.designer_source(raw)
                items.append(_barrier_item(
                    kind, fresh,
                    source=src, confidence=conf,
                    evidence_ids=evidence_ids, root=root,
                    allow_against_build=bool(raw.get('allow_against_build', kind == 'hedge')),
                    note=str(raw.get('note') or ''),
                    item_id=_item_id(f'designer-{kind}', fresh[0][0], fresh[0][1]),
                ))
                if kind == 'plank_fence':
                    traced_fences.add(items[-1]['id'])
            continue
        try:
            x, z = int(raw['x']), int(raw['z'])
        except (KeyError, TypeError, ValueError):
            items.append(prov.attach_provenance(
                {
                    'id': _item_id('designer', kind, 'missing-xy'),
                    'kind': kind,
                    'role': 'furniture',
                    'note': str(raw.get('note') or ''),
                },
                source='aerial',
                confidence='low',
                evidence_ids=evidence_ids,
                unresolved_reason='designer furniture row has no x,z',
                root=root,
            ))
            continue
        src, conf = sf.designer_source(raw, require_observation=True)
        if (x, z) in seen_furniture:
            winner = anchored[x, z]
            same = winner['kind'] == kind
            reason = (f"{'same' if same else 'different'} kind at an anchor already taken "
                      f"by a {winner[prov.PROVENANCE_KEY]['source']} item")
            suppressed.append(_suppression(
                kind=kind, cell=(x, z), source=src,
                evidence_ids=raw.get('evidence_ids') or evidence_ids,
                note=str(raw.get('note') or ''), winners=[winner], distance=0.0, reason=reason))
            if not same:
                conflicts.append(_conflict('different_kind', {'id': _item_id(kind, x, z), 'kind': kind,
                                                              'cell': [x, z]},
                                           [winner], 'suppressed', reason))
            continue
        if src != 'inference':
            seen_furniture.add((x, z))
        rotation, rotation_error = sf.parse_rotation(raw.get('rotation'))
        rotation_error = str(raw.get('rotation_error') or rotation_error) if kind in sf.FOOTPRINTS else ''
        item = _furniture_item(
            x, z, kind,
            source=src, confidence=conf,
            evidence_ids=raw.get('evidence_ids') or evidence_ids, root=root,
            note=str(raw.get('note') or ''),
            rotation=rotation, rotation_source='designer',
        )
        if src == 'inference':
            item['provenance']['unresolved_reason'] = 'furniture needs an imagery or street-view observation'
        elif rotation_error:
            item['provenance']['unresolved_reason'] = rotation_error
        if src != 'inference':
            anchored[x, z] = item
        items.append(item)

    # Last of the barrier sources: designer and map rows outrank aerial inference.
    for item in (aerial_free_hedges(
        footprint, rgb, canopy, seen_barrier, lidar_hm=lidar_hm,
        evidence_ids=evidence_ids, root=root,
    ) if free_hedges else ()):
        seen_barrier.update(tuple(c) for c in item['cells'])
        items.append(item)

    lidar_groups = _lidar_components(lidar_hm, footprint, canopy)
    object_items, object_columns = lidar_objects(
        lidar_hm, footprint, canopy, photo_observations, root=root, components=lidar_groups)
    # A lidar component supersedes generic map/designer points: a map bench
    # must not resurrect a component identified as a parked vehicle.
    items = [item for item in items
             if not (item.get('role') == 'furniture'
                     and tuple(item.get('cell') or ()) in object_columns)]
    # The lidar object label supersedes these anchors, along with their duplicates.
    suppressed = [r for r in suppressed if tuple(r['cell']) not in object_columns]
    conflicts = [r for r in conflicts if tuple(r['cell']) not in object_columns]
    _lidar_hints(items, lidar_hm, lidar_groups)
    # A raised column already planned as a barrier is that barrier, not an unknown object.
    items.extend(o for o in object_items
                 if not all(tuple(c) in seen_barrier for c in o['lidar_cells']))
    outbuilding_items, door_targets = _outbuilding_items(
        cell, footprints=outbuilding_footprints, designer=designer_items, rise=lidar_rise,
        building_columns=building_columns if building_columns is not None else footprint,
        taken=object_columns, canopy=canopy, rgb=rgb, route=route,
        plot_owner=plot_owner, evidence_ids=evidence_ids, root=root, water=water or set(),
        rejected=rejected_items)
    items.extend(outbuilding_items)
    for i, obs in enumerate(photo_observations):
        if obs.get('cell') and tuple(obs['cell']) in object_columns:
            continue
        kind = str(obs.get('kind') or 'unknown')
        reason = str(obs.get('unresolved_reason') or '').strip() or (
            'photo observation has no MC coordinate'
        )
        item = {
            'id': _item_id('photo', kind, i),
            'kind': kind,
            'role': 'furniture' if kind in sf.FURNITURE_KINDS else 'barrier',
            'note': str(obs.get('note') or ''),
        }
        if obs.get('cell') is not None:
            item['cell'] = [int(obs['cell'][0]), int(obs['cell'][1])]
        if obs.get('cells'):
            item['cells'] = [[int(c[0]), int(c[1])] for c in obs['cells']]
        src = 'photo_read'
        if kind in sf.FURNITURE_KINDS:
            src = obs.get('source', 'photo_read')
            if src not in ('photo_read', 'aerial'):
                src = 'inference'
        # Resolved photo rows (have coords) keep empty unresolved_reason.
        if item.get('cell') or item.get('cells'):
            reason = str(obs.get('unresolved_reason') or '').strip()
        if src == 'inference':
            reason = 'furniture needs an imagery or street-view observation'
        if kind in sf.FOOTPRINTS:                      # a table's rotation counts on this path too
            rotation, rotation_error = sf.parse_rotation(obs.get('rotation'))
            item['rotation'], item['rotation_source'] = rotation or 0, 'observation'
            if rotation_error and not reason:
                reason = rotation_error
        prov.attach_provenance(
            item,
            source=src,
            confidence='low' if reason else 'medium',
            evidence_ids=list(obs.get('evidence_ids') or evidence_ids),
            unresolved_reason=reason,
            root=root,
        )
        items.append(item)

    observed_columns = seen_barrier | seen_furniture
    for item in items:
        observed_columns.update(tuple(c) for c in item.get('cells', ()))
        if item.get('cell'):
            observed_columns.add(tuple(item['cell']))
    for item in district_items:
        fresh = [list(c) for c in item['cells'] if tuple(c) not in observed_columns]
        if fresh:
            items.append({**item, 'cells': fresh})
            observed_columns.update(map(tuple, fresh))

    items, records, found = associate_furniture(items, suppressed)
    suppressed += records
    conflicts += found
    keep_clear = (set(openings or ()) | set(route)
                  | gs.reserved_openings(frontages or ()) | gs.reserved_route(frontages or ()))
    reserved = reserve_openings(items, keep_clear)
    _apply_rejections(reserved['items'], rejected_items)
    # Panel facings last: an added closer must keep off every other item and every opening.
    built = set(footprint) | set(building_columns or ()) | set(owned_columns or ())
    beside_built = {(x + a, z + b) for x, z in built for a in (-1, 0, 1) for b in (-1, 0, 1)}
    closed = keep_clear | set(way or ()) | set(water or ()) | built
    traced = []
    for item in reserved['items']:
        if prov.is_unresolved(item.get(prov.PROVENANCE_KEY)):
            continue
        if item.get('id') in traced_fences:
            traced.append(item)
        else:
            closed |= sf.item_columns(item)
    _panel_traced_fences(traced, closed, beside_built)
    plan = {'cell': [int(cell[0]), int(cell[1])], 'items': reserved['items'],
            'reserved': {'openings': sorted([int(x), int(z)] for x, z in keep_clear),
                         'conflicts': reserved['conflicts']},
            'suppressed_observations': suppressed,
            'observation_conflicts': conflicts,
            'frontages': [compact_frontage(f) for f in frontages or ()],
            'frontage_coverage': garden_report.get('frontage_coverage', {}),
            # Dropped before the dry-run report: tuple keys are not written out.
            'outbuilding_shift': {
                'plot_owner': dict(plot_owner or {}),
                'targets': [tuple(t) for t in door_targets],
            }}
    return plan


# --- land classes for woodland decor -----------------------------------------------------
PARK_UMBRELLA_OVER = ('rural', 'natural')   # nested land that a park polygon still reads as park (#322)


def park_umbrella_columns(idx, box: tuple[int, int, int, int]) -> set[tuple[int, int]]:
    """Columns of ``box`` inside any park-class use polygon, however small a polygon nests inside it.

    The coverage rule gives a column to the smallest use polygon, so a path through a
    ``landuse=meadow`` patch inside ``leisure=park`` reads as rural (#322). Land
    inside a park still belongs to that park: the park polygon is the umbrella. Park-class cover
    polygons (``landuse=grass``) are not an umbrella; they only classify columns no use polygon holds.

    @param idx: ``OSMIndex`` (reads ``idx.areas``)
    @param box: inclusive ``(x0, z0, x1, z1)``
    @returns: set of ``(x, z)`` columns
    """
    from coverage import osm_tags, scan_polygon
    import land_use

    cols: set[tuple[int, int]] = set()
    for rings, props in idx.areas:
        hit = land_use.area_class(osm_tags(props))
        if hit and hit['kind'] == 'use' and hit['class'] == 'park':
            cols.update(scan_polygon(rings, box))
    return cols


def land_class_columns(idx, box: tuple[int, int, int, int]) -> dict[tuple[int, int], str]:
    """Land-use class (#253) of each column in ``box`` that a polygon or building classifies.

    Area polygons by the coverage rule (smallest use polygon, then cover), except that a park polygon
    is an umbrella over nested rural or natural land (#322, :func:`park_umbrella_columns`), then each
    building's own class over its footprint. Columns nothing classifies are absent (``unknown``
    claims nothing). Woodland decor reads this map; the coverage rule itself is unchanged.

    @param idx: ``OSMIndex``
    @param box: inclusive ``(x0, z0, x1, z1)``
    @returns: ``{(x, z): class id}``
    """
    from coverage import area_classes, building_land_use

    classes = area_classes(idx, box)
    out = {q: v[0] for q, v in classes.items() if v[0] != 'unknown'}
    for q in park_umbrella_columns(idx, box):
        if out.get(q) in PARK_UMBRELLA_OVER:
            out[q] = 'park'
    x0, z0, x1, z1 = box
    by_building: dict[int, str] = {}
    for q, i in idx.cells().items():
        if not (x0 <= q[0] <= x1 and z0 <= q[1] <= z1):
            continue
        if i not in by_building:
            rings, props = idx.buildings[i]
            by_building[i] = building_land_use(idx, rings, props, classes)['class']
        if by_building[i] != 'unknown':
            out[q] = by_building[i]
    return out


def _outbuilding_items(
    cell: tuple[int, int],
    *,
    footprints: Sequence[Mapping[str, Any]],
    designer: Sequence[Mapping[str, Any]],
    rise: Mapping[str, Any] | None,
    building_columns: set[tuple[int, int]],
    taken: set[tuple[int, int]],
    canopy: set[tuple[int, int]],
    rgb: Mapping[tuple[int, int], Any],
    route: set[tuple[int, int]],
    plot_owner: Mapping[tuple[int, int], int] | None,
    evidence_ids: Sequence[str],
    root=None,
    water: set[tuple[int, int]] = frozenset(),
    rejected=(),
) -> tuple[list[dict[str, Any]], list]:
    """Outbuilding plan items in evidence order: mapped, lidar blob, designer trace (#251).

    Mapped water columns never take a lidar blob (#324): the placer refuses them, so a blob
    there (a boat or pontoon on a river) would only show as an unresolved item.
    ``rejected`` is the rejection list: a column inside an item lists that item unresolved.

    @param rejected: rejection entries (:func:`street_furniture.rejected_items`)
    @returns: ``(items, door targets)``; the targets are the house and route columns a
        shifted footprint uses to recompute its door
    """

    mapped_cols = {tuple(c) for f in footprints for c in f['cells']}
    houses = set(building_columns) - mapped_cols
    targets = sorted(houses | set(route))
    common = {'rise': rise, 'targets': targets, 'plot_owner': plot_owner}
    ring = {(x + a, z + b) for x, z in building_columns for a in (-1, 0, 1) for b in (-1, 0, 1)}
    mapped = ob.mapped_items(footprints, evidence_ids=evidence_ids, root=root, rejected=rejected, **common)
    lidar = ob.lidar_items(
        rise, exclude=ring | taken | set(water), canopy=canopy, rgb=rgb, cell_box=cellmath.bounds(cell),
        evidence_ids=evidence_ids, root=root, targets=targets, plot_owner=plot_owner, rejected=rejected)
    traced = ob.designer_items(
        [r for r in designer if r.get('kind') in ob.DESIGNER_KINDS],
        default_evidence=evidence_ids, root=root, rejected=rejected, **common)
    return ob.merge_sources(mapped, lidar, traced), targets


def reserve_openings(items: Sequence[dict[str, Any]], openings) -> dict[str, Any]:
    """Keep entrance gaps clear of every barrier source (#240).

    Inferred, convention, designer and aerial barrier columns inside an opening are dropped (an
    emptied item goes with them). A mapped (``vector_map``) boundary is explicit observation and
    stays; the overlap is reported in ``conflicts`` instead of silently erased.

    @param items: decor plan items
    @param openings: reserved ``(x, z)`` columns
    @returns: ``{'items': kept items, 'conflicts': [{item, cells, reason}]}``
    """
    gap = {tuple(q) for q in openings}
    kept: list[dict[str, Any]] = []
    conflicts: list[dict[str, Any]] = []
    for item in items:
        cells = [tuple(c) for c in item.get('cells') or ()]
        hit = [c for c in cells if c in gap]
        if item.get('role') != 'barrier' or not hit:
            kept.append(item)
            continue
        if (item.get('provenance') or {}).get('source') == 'vector_map':
            conflicts.append({'item': item.get('id'), 'cells': [list(c) for c in hit],
                              'reason': 'mapped boundary crosses a reserved entrance opening; '
                                        'kept as explicit observation'})
            kept.append(item)
            continue
        rest = [c for c in cells if c not in gap]
        conflicts.append({'item': item.get('id'), 'cells': [list(c) for c in hit],
                          'reason': 'entrance opening reserved; barrier columns dropped'})
        if rest:
            kept.append({**item, 'cells': [list(c) for c in rest]})
    return {'items': kept, 'conflicts': conflicts}


def compact_frontage(f: Mapping[str, Any]) -> dict[str, Any]:
    """Report-sized view of a frontage description (no per-column lists)."""
    return {'id': f.get('id'), 'scope': f.get('scope'), 'eligible': f.get('eligible'),
            'reason': f.get('reason') or (f.get('provenance') or {}).get('unresolved_reason', ''),
            'open_frontage': f.get('open_frontage'), 'door': f.get('door'),
            'connection': f.get('connection'), 'opening': f.get('opening'),
            'opening_evidence': f.get('opening_evidence'),
            'land_use': f.get('land_use'), 'private_surface': f.get('private_surface'),
            'pavement_columns': len(f.get('pavement') or ()),
            'forecourt_columns': len(f.get('forecourt') or ()),
            'provenance': f.get('provenance'), 'coverage': f.get('coverage')}


def unresolved_items(plan: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """Plan items whose provenance names a non-empty unresolved reason.

    @param plan: decor plan from :func:`build_decor_plan`
    @returns: unresolved items in plan order
    """
    return [i for i in plan.get('items') or [] if prov.is_unresolved(i.get(prov.PROVENANCE_KEY))]


def resolved_barriers(
    plan: Mapping[str, Any],
    unplaced: list[dict[str, Any]] | None = None,
    sources: dict[tuple[int, int], Mapping[str, Any]] | None = None,
) -> dict[tuple[int, int], tuple[str, str, int]]:
    """Resolved barrier columns → ``(kind, block, height)`` for the decor layer.

    Later items win when two resolved barriers share a column. ``sources``
    receives that winning item so the placer can keep facing and provenance.

    @param plan: decor plan
    @param unplaced: optional list receiving skipped unresolved or unknown-kind items, with reasons
    @param sources: optional map filled with the plan item that owns each column
    @returns: column map ready for placement
    """
    out: dict[tuple[int, int], tuple[str, str, int]] = {}
    for item in plan.get('items') or []:
        if item.get('role') != 'barrier':
            continue
        provenance = item.get(prov.PROVENANCE_KEY)
        if prov.is_unresolved(provenance):
            if unplaced is not None and item.get('kind') != 'none':
                unplaced.append(mark_unplaced(
                    item, 'barrier skipped: provenance carries an unresolved reason: '
                    f"{provenance['unresolved_reason']}"))
            continue
        kind = item.get('kind')
        if kind not in bv.BARRIER_KINDS:
            if unplaced is not None:
                unplaced.append(mark_unplaced(item, f'unknown barrier kind {kind!r}'))
            continue
        block = bv.placed_block(item.get('block') or bv.DEFAULT_BLOCK[kind])
        height = int(item.get('height') or bv.DEFAULT_HEIGHT[kind])
        for c in item.get('cells') or []:
            key = (int(c[0]), int(c[1]))
            out[key] = (kind, block, height)
            if sources is not None:
                sources[key] = item
    return out


def print_unresolved_barriers(items: Sequence[Mapping[str, Any]]) -> None:
    """Print one bounded warning for barrier runs skipped because of provenance.

    @param items: plan items, including unresolved rows retained by the decor report
    """
    skipped = [i for i in items if i.get('role') == 'barrier' and i.get('kind') != 'none'
               and prov.is_unresolved(i.get(prov.PROVENANCE_KEY))]
    if skipped:
        ids = ', '.join(str(i.get('id') or '<unnamed>') for i in skipped[:5])
        more = ', ...' if len(skipped) > 5 else ''
        print(f'  {len(skipped)} barrier runs skipped as unresolved: {ids}{more}')


def resolved_furniture(plan: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Resolved furniture rows as ``{x,z,kind,source,...}`` for :func:`place_furniture`.

    @param plan: decor plan
    @returns: furniture item dicts
    """
    out: list[dict[str, Any]] = []
    for item in plan.get('items') or []:
        if item.get('role') != 'furniture' or prov.is_unresolved(item.get(prov.PROVENANCE_KEY)):
            continue
        cell = item.get('cell')
        if not cell:
            continue
        row = {
            'x': int(cell[0]),
            'z': int(cell[1]),
            'kind': item['kind'],
            'source': (item.get(prov.PROVENANCE_KEY) or {}).get('source', 'inference'),
            'plan_id': item.get('id'),
            'allow_against_build': bool(item.get('allow_against_build')),
        }
        if item.get('note'):
            row['note'] = item['note']
        if 'rotation' in item:
            row['rotation'] = int(item['rotation'])
        out.append(row)
    return out


def fallback_furniture(plan: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Suppressed neighbour observations, to place only if none of their mapped winners places.

    Same-anchor and unobserved suppressions are never fallbacks. Nor is one with an
    rejected winner: the rejection covers the physical object, so its other observations stay
    suppressed.

    @param plan: decor plan
    @returns: furniture rows as from :func:`resolved_furniture`, plus ``winners``: ``[(kind, x, z)]``
    """
    import street_furniture as sf

    vetoed = {i.get('id') for i in unresolved_items(plan)
              if i[prov.PROVENANCE_KEY]['unresolved_reason'] in sf.NOT_REAL_REASONS}
    out: list[dict[str, Any]] = []
    for record in plan.get('suppressed_observations') or []:
        if (not record.get('distance') or record.get('source') not in OBSERVED_SOURCES
                or any(w.get('id') in vetoed for w in record['winners'])):
            continue
        row = {'x': int(record['cell'][0]), 'z': int(record['cell'][1]), 'kind': record['kind'],
               'source': record['source'], 'plan_id': record.get('id'), 'allow_against_build': False,
               'winners': [(w['kind'], int(w['cell'][0]), int(w['cell'][1])) for w in record['winners']]}
        if record.get('note'):
            row['note'] = record['note']
        if 'rotation' in record:
            row['rotation'] = int(record['rotation'])
        out.append(row)
    return out


def print_furniture_association(plan: Mapping[str, Any]) -> None:
    """Print the count of suppressed furniture observations and observation conflicts.

    @param plan: decor plan
    """
    suppressed = len(plan.get('suppressed_observations') or ())
    conflicts = len(plan.get('observation_conflicts') or ())
    if suppressed or conflicts:
        print(f'  furniture observations: {suppressed} suppressed, {conflicts} conflicts')


def mark_unplaced(item: Mapping[str, Any], reason: str) -> dict[str, Any]:
    """Copy a plan item with ``unresolved_reason`` set after a failed place attempt.

    Accepts full plan items or thin furniture rows (``x``/``z``/``kind``/``source``).

    @param item: original plan item or furniture row
    @param reason: why placement failed
    @returns: new item dict with updated provenance
    """
    out = dict(item)
    prev = dict(item.get(prov.PROVENANCE_KEY) or {})
    source = prev.get('source') or item.get('source') or 'inference'
    # Furniture rows use legacy source labels (map/designer); map them onto SOURCES.
    if source == 'map':
        source = 'vector_map'
    elif source == 'designer':
        source = 'aerial'
    if source not in prov.SOURCES:
        source = 'inference'
    out[prov.PROVENANCE_KEY] = prov.provenance_record(
        source=source,
        confidence=prev.get('confidence') or 'low',
        evidence_ids=prev.get('evidence_ids') or (),
        unresolved_reason=reason,
    )
    return out
