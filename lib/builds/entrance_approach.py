"""Read-only description of a house entrance approach (#240).

Pure data, no world access, so ground, decor and the frontage description can read it without
importing either builder. Import these helpers directly from this module.
"""
from __future__ import annotations

import re

from site_kit import AIR_IDS
from cellmath import DIRS, OPP, cell_of  # noqa: E402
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


def _lower_door_facing(state):
    """Facing letter of a lower door leaf, or None for other states."""
    if not state or '_door[' not in state:
        return None
    match = re.fullmatch(r'(?:minecraft:)?\w+_door\[(.*)\]', state)
    if match is None or 'half=lower' not in match[1]:
        return None
    facing = re.search(r'facing=(\w+)', match[1])
    return FACING_FACE.get(facing[1]) if facing else None


def landed_doorway_sills(cell, states, exclude=()):
    """Read sill columns from current landed feature ownership and recorded opening clears.

    Both building planners write a smooth-stone sill and two blocks of air on the approach.
    Read both sides along each leaf's axis because shop door states face inward (#513).
    The journal drops ownership of ordinary air, so verify the clears in the landed entry
    that wrote the leaf. A sill must still belong to that same feature.

    @returns: ``{(x, z): {sill y, ...}}``; the opening is the two blocks above each sill
    """
    from cell_registry import view_registry

    wanted = tuple(cell)
    smooth_stone = ('smooth_stone', 'minecraft:smooth_stone')
    candidates = []
    for (x, y, z), state in states.items():
        face = _lower_door_facing(state)
        if face is None:
            continue
        dx, dz = DIRS[face]
        for side in (-1, 1):
            sill = (x + side * dx, y - 1, z + side * dz)
            if states.get(sill) in smooth_stone and cell_of(sill[0], sill[2]) == wanted:
                candidates.append(((x, y, z), sill))
    if not candidates:
        return {}

    registry = view_registry()
    cells = {wanted} | {cell_of(door[0], door[2]) for door, _ in candidates}
    owners = registry.owners(cells, exclude=exclude, landed_features_only=True)
    by_plan = {}
    for door, sill in candidates:
        if door in owners and owners.get(sill) == (owners[door][0], states[sill]):
            by_plan.setdefault(owners[door][0], {}).setdefault(door, []).append(sill)
    if not by_plan:
        return {}

    air = set(AIR_IDS) | {'minecraft:' + name for name in AIR_IDS}
    out = {}
    for entry in reversed(registry.entries(cells=cells)):
        doors = by_plan.get(entry.plan)
        if not doors or entry.kind != 'build' or entry.pass_ != 'feature' or entry.status != 'landed' or entry.undone:
            continue
        blocks = registry.cells_at(entry.seq)
        for door in list(doors):
            if blocks.get(door) != owners[door][1]:
                continue
            for x, y, z in doors.pop(door):
                if (blocks.get((x, y, z)) in smooth_stone
                        and all(blocks.get((x, y + dy, z)) in air for dy in (1, 2))):
                    out.setdefault((x, z), set()).add(y)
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
    doors = []
    for (x, y, z), state in blocks.items():
        face = _lower_door_facing(state)
        if face is None:
            continue
        cell = (x, z)
        ahead = _footprint_distance(fp, cell, face)
        behind = _footprint_distance(fp, cell, OPP[face])
        if (cell in fp and ahead == 1 and behind != 1) or (cell not in fp and ahead < behind):
            face = OPP[face]
        doors.append((cell, y, face))
    doors.sort()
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
