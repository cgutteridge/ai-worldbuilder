"""Read-only description of a house entrance approach (#240).

Pure data, no world access, so ground, decor, trees and the frontage description can read it without
importing another builder. Import these helpers directly from this module.
"""
from __future__ import annotations

import re
from collections.abc import Mapping

from block_store import block_id  # noqa: E402
from site_kit import AIR_IDS
from cellmath import DIRS, FACING, OPP, cell_of  # noqa: E402
FACING_FACE = {'north': 'N', 'south': 'S', 'west': 'W', 'east': 'E'}   # door facing = outward
SCAN_DOWN = 5          # steps/landings are looked for this far below the door's floor
MAX_APPROACH = 8       # outward columns scanned for feature steps
FLIGHT_MAX = 16        # columns followed out from a door along its steps
HEADROOM = 2           # clear blocks a doorway needs above its sill and each tread
LOWER_REACH = 4        # columns past the stoop where stoop.step_out lowers higher ground to the floor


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


def _flight(states: Mapping[tuple[int, int, int], str], door: tuple[int, int, int], way: tuple[int, int],
            lidar_hm=None) -> tuple[list[tuple[int, int]], list[int]]:
    """:func:`step_flight` with heights.

    @returns: ``(columns, tops)``: the columns of :func:`step_flight` and the top block y of the sill and
        each tread, one per column from the door outward; a further last column is the foot
    """
    from layer_common import is_air
    from surface_probe import terrain_y

    x, y, z = door
    dx, dz = way
    level, columns, tops, last, stepped = y - 1, [], [], None, False
    uphill = next(name for name, way_of in FACING.items() if way_of == (-dx, -dz))
    for k in range(1, FLIGHT_MAX + 1):
        q = (x + k * dx, z + k * dz)
        columns.append(q)
        clear = {by: is_air(states.get((q[0], by, q[1]), 'minecraft:air')) for by in range(level - 1, level + 3)}
        top = next((by for by in (level, level - 1) if not clear[by]), None)
        if top is None or not (clear[top + 1] and clear[top + 2]):
            break
        state = str(states[q[0], top, q[1]])
        block = block_id(state, policy='read')
        stair = block.endswith('_stairs')
        if stair and ('half=top' in state or f'facing={uphill}' not in state):
            break
        step = stair or (block.endswith('_slab') and 'type=double' not in state)
        stepped = stepped or step
        if step or (stepped and top < level):
            last = (k, top, q)
        level = top
        tops.append(top)
    if last is None:
        return [], []
    k, top, q = last
    terrain = terrain_y(lidar_hm, *q)
    if terrain is not None and top - terrain > 2:
        return [], []
    return columns[:k + 1], tops[:k]


def step_flight(states: Mapping[tuple[int, int, int], str], door: tuple[int, int, int], way: tuple[int, int],
                lidar_hm=None) -> list[tuple[int, int]]:
    """Columns of one straight flight of stair or slab steps from a door down to the ground, and its foot.

    Each column outward must hold a feature block level with the last one or one lower, with two
    clear blocks above it. Stairs must rise back towards the door. A flight that ends well above the
    terrain, such as a balcony floor, gives nothing.

    @param states: ``{(x, y, z): block state}`` of landed features
    @param door: lower door half ``(x, y, z)``
    @param way: ``(dx, dz)`` from the door to the side being followed
    @param lidar_hm: lidar height map; without terrain at the last step the flight counts
    @returns: ``[(x, z), ...]`` from the door's neighbour to the foot; empty without a flight
    """
    return _flight(states, door, way, lidar_hm)[0]


def door_clearance(states: Mapping[tuple[int, int, int], str],
                   lidar_hm=None, *, foot=True) -> tuple[set[tuple[int, int, int]], set[tuple[int, int]]]:
    """Space that stays empty so every landed door and its steps can be walked.

    Every lower door leaf counts, at any height, on both sides along its axis (shop door states face
    inward, #513). Clear: ``HEADROOM`` blocks above the sill, above each tread of its step flight
    (:func:`step_flight`), above the ground at the foot of the flight and above its lowered approach
    (:func:`lowered_treads`). The journal does not own this air, so a layer that fills air must ask for it here.

    @param states: ``{(x, y, z): block state}`` of landed features (``neighbour_owned_states``)
    @param lidar_hm: lidar height map for the flight and its foot
    @param foot: False leaves out the ground at the foot of the flight, keeping only the space above
        the sill and treads
    @returns: ``(voxels, doorsteps)``: clear ``(x, y, z)`` positions, and the ``(x, z)`` columns directly
        beside each door
    """
    from surface_probe import terrain_y

    voxels: set[tuple[int, int, int]] = set()
    doorsteps: set[tuple[int, int]] = set()
    for (x, y, z), state in states.items():
        face = _lower_door_facing(state)
        if face is None:
            continue
        dx, dz = DIRS[face]
        for side in (-1, 1):
            way = (side * dx, side * dz)
            sill = (x + way[0], z + way[1])
            doorsteps.add(sill)
            voxels.update((sill[0], y + dy, sill[1]) for dy in range(HEADROOM))
            columns, tops = _flight(states, (x, y, z), way, lidar_hm)
            for (a, b), top in zip(columns, tops):
                voxels.update((a, top + dy, b) for dy in range(1, HEADROOM + 1))
            for a, b in columns[len(tops):] if foot else ():   # the foot: from the ground to head height off the last step
                terrain = terrain_y(lidar_hm, a, b)
                low = tops[-1] if terrain is None else min(terrain + 1, tops[-1])
                voxels.update((a, by, b) for by in range(low, tops[-1] + HEADROOM))
            for (a, b), top in lowered_treads(states, (x, y, z), way, lidar_hm):
                voxels.update((a, top + dy, b) for dy in range(1, HEADROOM + 1))
    return voxels, doorsteps


def lowered_treads(states: Mapping[tuple[int, int, int], str], door: tuple[int, int, int],
                   way: tuple[int, int], lidar_hm=None) -> list[tuple[tuple[int, int], int]]:
    """The approach ``stoop.step_out`` cuts into higher ground, which need hold no step (:func:`step_flight`).

    Stone at sill height, clear above, on up to ``LOWER_REACH`` columns past the stoop, then optionally
    a stone stair one higher that rises away from the door (the ledge stair). Columns already at floor
    level hold nothing and are passed over, so past ``LOWER_REACH`` the ledge stair may stand alone.
    As for :func:`step_flight`, an approach that ends well above the terrain gives nothing.

    @param lidar_hm: lidar height map; without terrain at the last column the approach counts
    @returns: ``[((x, z), top block y), ...]``
    """
    from layer_common import is_air
    from surface_probe import terrain_y

    x, y, z = door
    dx, dz = way
    sill = y - 1
    away = next(name for name, way_of in FACING.items() if way_of == way)
    out: list[tuple[tuple[int, int], int]] = []
    for k in range(2, FLIGHT_MAX + 1):      # k = 1 is the stoop
        q = (x + k * dx, z + k * dz)
        low, mid, high = (states.get((q[0], by, q[1]), 'minecraft:air') for by in (sill, sill + 1, sill + 2))
        if (out or k > 1 + LOWER_REACH) and mid.startswith('minecraft:stone_stairs[') and f'facing={away}' in mid and 'half=bottom' in mid:
            out.append((q, sill + 1))
            break
        if not (is_air(mid) and is_air(high)):
            break
        if k <= 1 + LOWER_REACH and low == 'minecraft:stone':
            out.append((q, sill))
        elif not is_air(low):
            break
    if out:
        terrain = terrain_y(lidar_hm, *out[-1][0])
        if terrain is not None and out[-1][1] - terrain > 2:
            return []
    return out


def door_step_treads(states: Mapping[tuple[int, int, int], str]) -> dict[tuple[int, int], set[int]]:
    """Sill and treads of every landed door's step flight (:func:`step_flight`) and lowered approach
    (:func:`lowered_treads`), on both sides of the leaf.

    A layer that surfaces mapped ground must not cover them: ``HEADROOM`` blocks above each stay clear.
    No terrain test applies, so a raised flight such as a balcony floor is listed too.

    @param states: ``{(x, y, z): block state}`` of landed features (``neighbour_owned_states``)
    @returns: ``{(x, z): {top block y, ...}}``
    """
    treads: dict[tuple[int, int], set[int]] = {}
    for door, state in states.items():
        face = _lower_door_facing(state)
        if face is None:
            continue
        dx, dz = DIRS[face]
        for side in (-1, 1):
            way = (side * dx, side * dz)
            for q, top in [*zip(*_flight(states, door, way)), *lowered_treads(states, door, way)]:
                treads.setdefault(q, set()).add(top)
    return treads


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
