"""Read-only description of a house entrance approach (#240).

Pure data, no world access, so ground, decor and the frontage description can read it without
importing either builder. Import these helpers directly from this module.
"""
from __future__ import annotations

import re

from site_kit import AIR_IDS
from cellmath import DIRS, OPP  # noqa: E402
FACING_FACE = {'north': 'N', 'south': 'S', 'west': 'W', 'east': 'E'}   # door facing = outward
SCAN_DOWN = 5          # steps/landings are looked for this far below the door's floor
MAX_APPROACH = 8       # outward columns scanned for feature steps


def entrance_approach(door, front, *, approach_cells=(), base_y=None, generated=True, headroom=2,
                      evidence_ids=()):
    """Read-only description of a house entrance approach for ground and decor (#240).

    The feature owns the door, threshold and any external landing or steps (``approach_cells``, the
    columns outside the footprint it generated). Ground joins its onward route to ``connection`` (the
    outer end of the approach, or the door's outward neighbour when there is none); decor keeps the
    ``clearance`` open. Built from current geometry on each call, so a rebuild cannot leave a stale
    endpoint. ``generated`` marks a door the builder placed rather than one observed in evidence; a
    generated door is never reported as a verified connection.

    @param door: ``(x, z)`` door column, or None when a legacy build records no door
    @param front: ``'N'``/``'S'``/``'E'``/``'W'``, the side the door faces (outward)
    @param approach_cells: ``(x, z)`` columns of feature-generated landing/steps outside the footprint
    @param base_y: Y of the surface at the connection, when known
    @param generated: True when the door position came from the builder, False when observed
    @param headroom: blocks of clear space owned by nobody that ground/decor must keep open
    @param evidence_ids: registry evidence ids backing an observed door
    @returns: ``{door, approach, connection, clearance, provenance}``; ``connection`` is None with a
        ``reason`` when the endpoint is unavailable
    """
    import provenance as prov

    if door is None or front not in DIRS:
        return {'door': None, 'approach': [], 'connection': None, 'clearance': None,
                'reason': 'no recorded door or facing (legacy build); endpoint unavailable',
                'provenance': prov.provenance_record(
                    source='inference', confidence='low', evidence_ids=evidence_ids,
                    unresolved_reason='entrance endpoint unavailable')}
    dx, dz = DIRS[front]
    cells = [tuple(c) for c in approach_cells]
    end = max(cells, key=lambda c: (c[0] - door[0]) * dx + (c[1] - door[1]) * dz) if cells else tuple(door)
    out = (end[0] + dx, end[1] + dz)
    return {
        'door': {'cell': list(door), 'origin': 'generated' if generated else 'observed'},
        'approach': [list(c) for c in cells],
        'connection': {'cell': list(out), 'y': base_y, 'direction': front,
                       'verified': not generated},
        'clearance': {'columns': [list(c) for c in cells + [out]], 'headroom': int(headroom)},
        'provenance': prov.provenance_record(
            source='inference' if generated else 'vector_map',
            confidence='low' if generated else 'medium', evidence_ids=evidence_ids),
    }


INWARD_LOOKAHEAD = 3     # a squared shop line stands up to MAX_SHOP_STEP (2) cells off the footprint, plus the wall


def _footprint_distance(fp: set, cell: tuple, face: str) -> int:
    """Cells from ``cell`` to the first footprint column in direction ``face`` (beyond the lookahead: large).

    @param fp: footprint ``(x, z)`` columns
    @param cell: door column
    @param face: direction letter
    @returns: ``1..INWARD_LOOKAHEAD``, or ``INWARD_LOOKAHEAD + 1`` when none is reached
    """
    dx, dz = DIRS[face]
    for k in range(1, INWARD_LOOKAHEAD + 1):
        if (cell[0] + dx * k, cell[1] + dz * k) in fp:
            return k
    return INWARD_LOOKAHEAD + 1


def _door_leaves(blocks, fp):
    """Yield each lower door leaf's column, Y and exterior direction.

    Shop door states face into the building (#513). Detect these from the adjacent footprint
    or, for a squared shop front outside it, the direction that reaches the footprint first.
    """
    for (x, y, z), b in blocks.items():
        if not b or '_door[' not in b:
            continue
        m = re.match(r'(?:minecraft:)?(\w+_door)\[(.*)\]', b)
        if not m or 'half=lower' not in m.group(2):
            continue
        f = re.search(r'facing=(\w+)', m.group(2))
        if f and f.group(1) in FACING_FACE:
            face = FACING_FACE[f.group(1)]
            ahead = _footprint_distance(fp, (x, z), face)
            behind = _footprint_distance(fp, (x, z), OPP[face])
            if ((x, z) in fp and ahead == 1 and behind != 1) or ((x, z) not in fp and ahead < behind):
                face = OPP[face]
            yield (x, z), y, face


def doorway_sill_columns(blocks, footprint):
    """Find immediate exterior approach columns in landed ownership states.

    The journal drops ownership of ordinary air clears. Both building planners mark the
    immediate exterior passage with a smooth-stone sill one block below the lower door leaf.
    Check every leaf at its own Y, including the leaves of a grouped entrance.
    """
    out = set()
    for (x, z), y, face in _door_leaves(blocks, footprint):
        dx, dz = DIRS[face]
        if blocks.get((x + dx, y - 1, z + dz)) in ('smooth_stone', 'minecraft:smooth_stone'):
            out.add((x + dx, z + dz))
    return out


def entrances_from_blocks(blocks, footprint=()):
    """Reconstruct entrances from a landed plan's blocks (read-only; legacy builds with no recorded door).

    Feature-generated steps/landing are the consecutive outward columns (outside ``footprint``)
    that hold a block between the door's floor and ``SCAN_DOWN`` below it. Two leaves of one double
    door give one entrance. The blocks cannot establish provenance, so every result is ``generated``.

    @param blocks: ``{(x, y, z): block id with properties}`` from the journal's recorded plan
    @param footprint: ``(x, z)`` footprint columns; approach scanning stops at them
    @returns: list of ``entrance_approach`` dicts, ordered by door column
    """
    fp = {tuple(c) for c in footprint}
    column: dict = {}
    for (x, y, z), b in blocks.items():
        column.setdefault((x, z), []).append((y, b))
    doors = sorted(_door_leaves(blocks, fp))
    out, used = [], set()
    for cell, y, face in doors:
        if cell in used:
            continue
        lat = (1, 0) if face in 'NS' else (0, 1)
        for k in (1, -1):
            other = (cell[0] + lat[0] * k, cell[1] + lat[1] * k)
            if any(c == other and f == face and abs(yy - y) <= 1 for c, yy, f in doors):
                used.add(other)                         # the other leaf of a double door, same facing
        dx, dz = DIRS[face]
        approach, base = [], None
        for k in range(1, MAX_APPROACH + 1):
            col = (cell[0] + dx * k, cell[1] + dz * k)
            if col in fp:
                break
            ys = [yy for yy, bb in column.get(col, ()) if y - 1 - SCAN_DOWN <= yy <= y and bb and
                  not re.match(rf'(?:minecraft:)?({"|".join(AIR_IDS)})\b', bb)]
            if not ys:
                break
            approach.append(col)
            base = max(ys)
        out.append(entrance_approach(cell, face, approach_cells=approach,
                                     base_y=(base + 1) if base is not None else y, generated=True))
    return out
