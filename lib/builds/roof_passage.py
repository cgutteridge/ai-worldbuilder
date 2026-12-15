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


def carve_passages(build) -> list[str]:
    """Cut the planned passages into a finished shell plan; keep the roof above.

    For each column of each box that belongs to the label's footprint: the floor
    row becomes the passage paving and the ``height`` rows above it become air.
    The row just above the cut must stay solid (the roof or a ceiling), else
    the build is refused: the passage would open a hole in the roof.

    @param build: ``feature_build.Build`` after shell, roof and windows
    @returns: dry-run report lines (empty without ``passages``)
    @raises SystemExit: when a box covers no footprint column or has no lid
    """
    passages = build.spec.get('passages') or {}
    lines: list[str] = []
    for lab, rows in passages.items():
        feats = [f for f in build.features if f.no == lab]
        for row in rows:
            x0, z0, x1, z1 = row['box']
            height = row['height']
            floor_block = row.get('floor') or build.floor_mat
            cols = sorted(c for f in feats for c in f.cells
                          if x0 <= c[0] <= x1 and z0 <= c[1] <= z1)
            if not cols:
                raise SystemExit(f'{build.name}: passages[{lab}] box {row["box"]} covers no footprint column '
                                 f'(excluded or outside {lab})')
            owner_of = {c: f for f in feats for c in f.cells}
            lidless = []
            for x, z in cols:
                base = build._column_floor(owner_of[(x, z)], (x, z))
                build.set(x, base, z, floor_block)
                for y in range(base + 1, base + height + 1):
                    build.set(x, y, z, 'air')
                if not build._is_solid(x, base + height + 1, z):
                    lidless.append((x, z))
            if lidless:
                raise SystemExit(
                    f'{build.name}: passages[{lab}] box {row["box"]} height {height} leaves no roof or '
                    f'ceiling above at {len(lidless)} column(s), first {lidless[0]}; lower height')
            ends = sum(1 for x, z in cols
                       if any((x + dx, z + dz) not in build.owner for dx, dz in ((1, 0), (-1, 0), (0, 1), (0, -1))))
            note = '' if ends >= 2 else f' WARNING only {ends} column(s) touch the outside; is it a through-passage?'
            lines.append(f'passage {lab} box {row["box"]}: {len(cols)} columns, {height} blocks clear '
                         f'above floor, roof kept above, floor={floor_block}, source={row["source"]}.{note}')
    return lines
