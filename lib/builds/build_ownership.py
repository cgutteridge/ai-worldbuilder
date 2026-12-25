"""Preserve small neighbour fringes without silently truncating a building plan."""
from __future__ import annotations

from collections import Counter
import contextlib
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


def preserve_real_owners(plan, *, keep=(), modifies=(), optional_columns=(), modifiable_columns=None) -> None:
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
    """
    from active_world import world_root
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
    dropped = {q: owner for q, owner in conflicts.items() if (q[0], q[2]) not in optional}
    previous = getattr(plan, '_preserved_owner_cells', {})
    losses = {**previous, **dropped}
    if len(losses) > MAX_PRESERVED_CELLS:
        counts = Counter(losses.values())
        lines = [f'{plan.name}: refusing to drop {len(losses)} planned cells owned by earlier builds '
                 f'(small-fringe limit: {MAX_PRESERVED_CELLS}).']
        for owner, count in sorted(counts.items()):
            command = shlex.join(['python3', 'scripts/element_undo.py', '--world',
                                  world_root().name, owner, '--apply'])
            lines.append(f'  {owner}: {count} cells; undo before rebuilding: {command}')
        scope = ' inside the footprint' if columns is not None else ''
        lines.append(f'For an intentional overlap{scope}, list the owning plan in the spec\'s modifies array.')
        raise SystemExit('\n'.join(lines))
    preserved = getattr(plan, 'preserved_neighbours', {})
    for q in conflicts.keys() | margin_water.keys():
        owner, state = owned[q]
        preserved[q] = {'owner': owner, 'state': state,
                        'reason': 'margin water' if q in margin_water else 'earlier owner'}
        del plan.cells[q]
    plan.preserved_neighbours = preserved
    plan._preserved_owner_cells = losses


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
