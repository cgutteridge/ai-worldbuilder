"""Through-passage carve: open the shell at ground level and keep the roof above (#581).

``exclude`` removes whole columns, so the roof over a real through-passage (a
``tunnel=building_passage`` under a shop block) disappears with them. A
``passages`` row cuts only the walls, intermediate floors and windows from the
floor up to ``height`` air blocks and leaves everything above, so the roof
(or a ceiling slab) bridges the opening.

Spec: ``"passages": {"label": [{"box": [x0, z0, x1, z1], "height": 3,
"source": "street photo ...", "floor": "stone_bricks"}]}``. ``box`` is an
inclusive block-column box, ``height`` the number of air blocks above the
floor row, ``floor`` (optional) the paving block at the floor row (default: the
spec ``floor``). The carve runs after the shell, roof and windows are planned.
"""
from __future__ import annotations

import block_reference
from site_kit import AIR_IDS

STOREY_H = 3
ROW_KEYS = frozenset({'box', 'height', 'source', 'floor'})
MIN_HEIGHT = 2


def validate_passages(path, spec: dict, labels: set) -> None:
    """Validate the optional per-label ``passages`` rows.

    @param path: spec path (for error text)
    @param spec: feature spec being loaded
    @param labels: labels declared in ``ways``
    @raises SystemExit: on an invalid row
    """
    passages = spec.get('passages') or {}
    if not isinstance(passages, dict):
        raise SystemExit(f'{path}: passages must be an object')
    for lab, rows in passages.items():
        if lab not in labels:
            raise SystemExit(f'{path}: passages label {lab} has no way')
        if not isinstance(rows, list) or not rows:
            raise SystemExit(f'{path}: passages[{lab}] must be a non-empty list of rows')
        top = STOREY_H * int((spec.get('storeys') or {}).get(lab, 1))
        for i, row in enumerate(rows):
            ctx = f'{path}: passages[{lab}][{i}]'
            if not isinstance(row, dict):
                raise SystemExit(f'{ctx} must be an object')
            extra = sorted(set(row) - ROW_KEYS)
            if extra:
                raise SystemExit(f'{ctx} unknown keys {extra}; allowed {sorted(ROW_KEYS)}')
            box = row.get('box')
            if not (isinstance(box, list) and len(box) == 4
                    and all(isinstance(v, int) and not isinstance(v, bool) for v in box)
                    and box[0] <= box[2] and box[1] <= box[3]):
                raise SystemExit(f'{ctx}.box must be [x0, z0, x1, z1] ints, min <= max')
            h = row.get('height')
            if not isinstance(h, int) or isinstance(h, bool) or not MIN_HEIGHT <= h <= top:
                raise SystemExit(
                    f'{ctx}.height must be an int from {MIN_HEIGHT} to {top} '
                    f'(air blocks above the floor row; {STOREY_H} per storey)')
            if not isinstance(row.get('source'), str) or not row['source'].strip():
                raise SystemExit(f'{ctx}.source must be a non-empty string (evidence for the passage)')
            floor = row.get('floor')
            if floor is not None and (not isinstance(floor, str) or not block_reference.known_block(floor)):
                raise SystemExit(f'{ctx}.floor must be a known block id')


def passage_columns(build) -> set[tuple[int, int]]:
    """Footprint columns inside any passage box, plus the ring beside them (cached).

    The shop-front dressing and door placement skip these columns so the mouth of a
    passage on a street face stays open. The ring (4-neighbours) keeps a shop door
    from being placed next to the mouth, where its jamb would close the passage edge.

    @param build: ``feature_build.Build``
    @returns: set of ``(x, z)``
    """
    cached = getattr(build, '_passage_cols', None)
    if cached is None:
        cached = set()
        for lab, rows in (build.spec.get('passages') or {}).items():
            for row in rows:
                x0, z0, x1, z1 = row['box']
                inside = {c for f in build.features if f.no == lab for c in f.cells
                          if x0 <= c[0] <= x1 and z0 <= c[1] <= z1}
                cached |= inside | {(x + dx, z + dz) for x, z in inside
                                    for dx, dz in ((1, 0), (-1, 0), (0, 1), (0, -1))}
        build._passage_cols = cached
    return cached


def _plan_solid(build, x: int, y: int, z: int) -> bool:
    """True when the plan itself holds a non-air block here (no live-world fallback).

    A passage lid must be planned geometry: a live block above an unplanned cell is not
    something this build owns or rebuilds.
    """
    state = build.p.cells.get((x, y, z))
    return bool(state) and not _is_air(state)


def carve_passages(build) -> None:
    """Cut the planned passages into a finished shell plan; keep the roof above.

    For each column of each box that belongs to the label's footprint: the floor
    row becomes the passage paving and the ``height`` rows above it become air.
    Height counts from each column's own ground (``zone_ground`` when zoned), while
    storey slabs sit at the median ground, so on sloping ground a cut can remove a
    slab: the row above the cut must then still be solid in the plan. The cut rows are
    recorded on ``build._passage_cuts`` for :func:`passage_report`.

    @param build: ``feature_build.Build`` after shell, roof and windows
    @raises SystemExit: when a box covers no footprint column or has no lid
    """
    build._passage_cuts = []
    for lab, rows in (build.spec.get('passages') or {}).items():
        feats = [f for f in build.features if f.no == lab]
        owner_of = {c: f for f in feats for c in f.cells}
        for row in rows:
            x0, z0, x1, z1 = row['box']
            height = row['height']
            floor_block = row.get('floor') or build.floor_mat
            cols = sorted(c for c in owner_of if x0 <= c[0] <= x1 and z0 <= c[1] <= z1)
            if not cols:
                raise SystemExit(f'{build.name}: passages[{lab}] box {row["box"]} covers no footprint column '
                                 f'(excluded or outside {lab})')
            lidless, bases = [], {}
            for x, z in cols:
                base = bases[(x, z)] = build._column_floor(owner_of[(x, z)], (x, z))
                build.set(x, base, z, floor_block)
                for y in range(base + 1, base + height + 1):
                    build.set(x, y, z, 'air')
                if not _plan_solid(build, x, base + height + 1, z):
                    lidless.append((x, z))
            if lidless:
                raise SystemExit(
                    f'{build.name}: passages[{lab}] box {row["box"]} height {height} leaves no roof or '
                    f'ceiling above at {len(lidless)} column(s), first {lidless[0]}; lower height')
            build._passage_cuts.append((lab, row, cols, bases))


def passage_report(build) -> list[str]:
    """Dry-run lines for the passages, read from the FINAL plan.

    Run at the end of planning, after shop fronts, doors and details. A cut cell that is
    no longer air gets a WARNING naming the block and cell; a planned door inside a
    passage is also reported (the carve removed it).

    @param build: ``feature_build.Build`` after ``carve_passages``
    @returns: report lines (empty without ``passages``)
    """
    lines: list[str] = []
    for lab, row, cols, bases in getattr(build, '_passage_cuts', ()):
        height = row['height']
        floor_block = row.get('floor') or build.floor_mat
        bad = []
        for x, z in cols:
            for y in range(bases[(x, z)] + 1, bases[(x, z)] + height + 1):
                state = build.p.cells.get((x, y, z))
                if state is not None and not _is_air(state):
                    bad.append((state.removeprefix('minecraft:'), x, y, z))
        ends = sum(1 for x, z in cols
                   if any((x + dx, z + dz) not in build.owner for dx, dz in ((1, 0), (-1, 0), (0, 1), (0, -1))))
        note = '' if ends >= 2 else f' WARNING only {ends} column(s) touch the outside; is it a through-passage?'
        lines.append(f'passage {lab} box {row["box"]}: {len(cols)} columns, {height} blocks clear '
                     f'above floor, roof kept above, floor={floor_block}, source={row["source"]}.{note}')
        doors = sorted(set(cols) & {c for f in build.features if f.no == lab for c in build._door_keepout(f)})
        for x, z in doors:
            lines.append(f'WARNING passage {lab} box {row["box"]} removes the planned door at {x},{z}; '
                         'move the entrance or the passage box')
        for block, x, y, z in bad[:5]:
            lines.append(f'WARNING passage {lab} box {row["box"]} overwritten by {block} at {x},{y},{z} '
                         '(shop front/detail); the passage is not clear')
        if len(bad) > 5:
            lines.append(f'WARNING passage {lab} box {row["box"]}: {len(bad) - 5} more overwritten cells')
    return lines


def _is_air(state: str) -> bool:
    """True when a planned state is air."""
    return state.removeprefix('minecraft:').split('[', 1)[0] in AIR_IDS
