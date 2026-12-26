"""Preserve small neighbour fringes without silently truncating a building plan."""
from __future__ import annotations

from collections import Counter
import contextlib
import itertools
import json
import os
import shlex


MAX_PRESERVED_CELLS = 4
PREVIEW_UNDONE_ENV = 'AIWB_PREVIEW_UNDONE_PLANS'


def preview_undone() -> tuple[str, ...]:
    """Layer plans a checked reapply dry run has scheduled for undo; empty outside one."""
    raw = os.environ.get(PREVIEW_UNDONE_ENV)
    return tuple(json.loads(raw)) if raw else ()


@contextlib.contextmanager
def previewing_undone(plans):
    """Let in-process planning treat ``plans`` as already undone. Never wrap an apply in this."""
    previous = os.environ.get(PREVIEW_UNDONE_ENV)
    os.environ[PREVIEW_UNDONE_ENV] = json.dumps(list(plans))
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop(PREVIEW_UNDONE_ENV, None)
        else:
            os.environ[PREVIEW_UNDONE_ENV] = previous


def doorway_clearance_owners(cells, exclude=()) -> dict:
    """Voxels of ``cells`` (planned positions to block) inside a landed feature door's clearance.

    The journal does not own this air, so ownership alone cannot protect it. The space is
    :func:`entrance_approach.door_clearance` above the sill and treads, derived from one owner's blocks
    at a time. The foot of a flight is left out: a facing house's own sill or step stands there.

    @param cells: ``(x, y, z)`` positions a plan would fill
    @param exclude: plan names whose doors do not count
    @returns: ``{pos: plan}``, the door's owning plan
    """
    from cell_registry import view_registry
    from cellmath import cell_of
    from entrance_approach import FLIGHT_MAX, door_clearance

    cells = set(cells)
    if not cells:
        return {}
    reach = FLIGHT_MAX + 1      # a door's flight and foot can start this many columns away
    around = set()
    for x, z in {(x, z) for x, _y, z in cells}:
        (west, north), (east, south) = cell_of(x - reach, z - reach), cell_of(x + reach, z + reach)
        around.update(itertools.product(range(west, east + 1), range(north, south + 1)))
    by_plan = {}
    for q, (owner, state) in view_registry().owners(around, exclude=exclude, landed_features_only=True).items():
        by_plan.setdefault(owner, {})[q] = state
    return {q: owner for owner, states in sorted(by_plan.items())
            for q in door_clearance(states, foot=False)[0] & cells}


def preserve_real_owners(plan, *, keep=(), modifies=(), optional_columns=(), modifiable_columns=None,
                         doorways=False) -> None:
    """Preserve at most four conflicting positions; refuse larger planned-cell loss.

    ``modifies`` authorizes replacement inside ``modifiable_columns`` when supplied,
    while ``keep`` retains the builders' door, interior-clear and stoop exceptions.
    Counts accumulate across shell and late
    detail filtering of the same plan, counting each position once. Refusal leaves
    the current cells intact and never writes to the world or journal.

    ``optional_columns`` are ``(x, z)`` columns the plan added on its own initiative (party-wall gap
    fill, #567): a conflict there is dropped without counting toward the limit, so an optional fill
    never blocks a build.

    Water owned by a neighbour outside ``modifiable_columns`` is never cleared to air,
    even through ``keep`` or ``modifies``. Such margin clears are optional, do not count
    toward the small-fringe limit, and are reported separately from planned writes.

    ``doorways`` also protects the clearance of earlier landed doors
    (:func:`doorway_clearance_owners`): a planned block there is dropped like an owned cell and
    counts toward the same limit. Clearing to air stays allowed, as does a door owner that
    ``modifies`` authorizes. A ``keep`` block at the lower level of the clearance is a step the
    player can climb, so it stays (facing houses share their approach). A ``keep`` block at head
    height (a door leaf, jamb or raised sill) refuses the plan, because dropping part of an entrance
    would break it.
    """
    from cell_registry import view_registry

    owned = view_registry().owned(plan.cells, exclude={plan.name, *preview_undone()}, real_only=True)
    allowed, kept, optional = set(modifies), set(keep), set(optional_columns)
    columns = None if modifiable_columns is None else set(modifiable_columns)
    margin_water = {q: owner for q, (owner, state) in owned.items()
                    if columns is not None and (q[0], q[2]) not in columns
                    and state.removeprefix('minecraft:').split('[', 1)[0] == 'water'
                    and plan.cells[q].removeprefix('minecraft:') == 'air'}
    conflicts = {q: owner for q, (owner, state) in owned.items()
                 if not (owner in allowed and (columns is None or (q[0], q[2]) in columns))
                 and q not in kept and q not in margin_water and plan.cells[q] != state}
    blocked = {}
    if doorways:
        from layer_common import is_air
        # A voxel an earlier build already fills is not open air; ownership above decides it.
        fills = [q for q, state in plan.cells.items()
                 if not is_air(state) and (q not in owned or is_air(owned[q][1]))]
        # The voxel under each kept block tells a step on the doorway floor from a block at head height.
        under = {(x, y - 1, z) for x, y, z in fills if (x, y, z) in kept}
        near = doorway_clearance_owners({*fills, *under}, {plan.name, *preview_undone()})
        blocked = {q: near[q] for q in fills if q in near
                   and not (near[q] in allowed and (columns is None or (q[0], q[2]) in columns))
                   and not (q in kept and (q[0], q[1] - 1, q[2]) not in near)}
        entrance = {q: owner for q, owner in blocked.items() if q in kept}
        if entrance:
            lines = [f'{plan.name}: refusing to put {len(entrance)} door or step cells in the '
                     'doorway clearance of earlier builds.']
            for owner, count in sorted(Counter(entrance.values()).items()):
                at = min(q for q in entrance if entrance[q] == owner)
                lines.append(f'  {owner}: {count} cells, first at {at}; {_undo_hint(owner)}')
            lines.append('For an intentional overlap, list the owning plan in the spec\'s modifies array.')
            raise SystemExit('\n'.join(lines))
    dropped = {q: owner for q, owner in {**conflicts, **blocked}.items() if (q[0], q[2]) not in optional}
    previous = getattr(plan, '_preserved_owner_cells', {})
    losses = {**previous, **dropped}
    if len(losses) > MAX_PRESERVED_CELLS:
        counts = Counter(losses.values())
        held = 'owned by earlier builds' + (' or in their doorway clearance' if blocked else '')
        lines = [f'{plan.name}: refusing to drop {len(losses)} planned cells {held} '
                 f'(small-fringe limit: {MAX_PRESERVED_CELLS}).']
        for owner, count in sorted(counts.items()):
            lines.append(f'  {owner}: {count} cells; {_undo_hint(owner)}')
        scope = ' inside the footprint' if columns is not None else ''
        lines.append(f'For an intentional overlap{scope}, list the owning plan in the spec\'s modifies array.')
        raise SystemExit('\n'.join(lines))
    preserved = getattr(plan, 'preserved_neighbours', {})
    for q in conflicts.keys() | margin_water.keys():
        owner, state = owned[q]
        preserved[q] = {'owner': owner, 'state': state,
                        'reason': 'margin water' if q in margin_water else 'earlier owner'}
        del plan.cells[q]
    for q, owner in blocked.items():
        preserved[q] = {'owner': owner, 'state': 'minecraft:air', 'reason': 'doorway clearance'}
        plan.cells.pop(q, None)
    plan.preserved_neighbours = preserved
    plan._preserved_owner_cells = losses


def _undo_hint(owner: str) -> str:
    """The exact command that removes an earlier owner before a rebuild.

    @param owner: plan name
    @returns: one clause for a refusal line
    """
    from active_world import world_root

    command = shlex.join(['python3', 'scripts/element_undo.py', '--world', world_root().name, owner, '--apply'])
    return f'undo before rebuilding: {command}'


def preserved_report(plan) -> dict:
    """Describe expected neighbour positions excluded from writes and readback."""
    preserved = {q: row for q, row in getattr(plan, 'preserved_neighbours', {}).items()
                 if q not in plan.cells}
    water_columns = {}
    for (x, y, z), row in sorted(preserved.items()):
        if row['reason'] == 'margin water':
            water_columns.setdefault((x, z, row['owner']), []).append(y)
    return {
        'positions': len(preserved),
        'owners': dict(sorted(Counter(row['owner'] for row in preserved.values()).items())),
        'sample': {str(q): row for q, row in sorted(preserved.items())[:60]},
        'margin_water_columns': [dict(x=x, z=z, owner=owner, ys=ys)
                                 for (x, z, owner), ys in sorted(water_columns.items())],
    }
