"""Preserve small neighbour fringes without silently truncating a building plan."""
from __future__ import annotations

from collections import Counter
import shlex


MAX_PRESERVED_CELLS = 4


def preserve_real_owners(plan, *, keep=(), modifies=()) -> None:
    """Preserve at most four conflicting positions; refuse larger planned-cell loss.

    ``modifies`` authorizes replacement, while ``keep`` retains the builders' door,
    interior-clear and stoop exceptions. Counts accumulate across shell and late
    detail filtering of the same plan, counting each position once. Refusal leaves
    the current cells intact and never writes to the world or journal.
    """
    from active_world import world_root
    from cell_registry import view_registry

    owned = view_registry().owned(plan.cells, exclude={plan.name}, real_only=True)
    allowed, kept = set(modifies), set(keep)
    dropped = {q: owner for q, (owner, state) in owned.items()
               if owner not in allowed and q not in kept and plan.cells[q] != state}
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
        lines.append('For an intentional overlap, list the owning plan in the spec\'s modifies array.')
        raise SystemExit('\n'.join(lines))
    for q in dropped:
        del plan.cells[q]
    plan._preserved_owner_cells = losses
