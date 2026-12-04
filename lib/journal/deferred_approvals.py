"""Recorded owner approval of a cell's deferred house groups (task 553).

The apply gate asks once per apply. An owner can instead approve a cell's exact set of
deferred groups once, in an interactive terminal (``cell_registry.py approve-deferred``).
The record lives beside the registry journal and is keyed by cell plus a digest of the
group refs, so any change to a cell's deferred groups makes the old approval stop matching.
"""
import hashlib
import json
import os
from pathlib import Path
import time

FILE = 'deferred-approvals.jsonl'


def _path(root=None):
    if root is None:
        # Same root as the registry journal: the test override, else the active world.
        root = os.environ.get('AI_WORLDBUILDER_REGISTRY_ROOT')
    if root is None:
        from active_world import world_root
        root = world_root()
    return Path(root) / 'registry' / FILE


def group_digest(groups):
    """Stable identity of a cell's deferred groups: kind and sorted refs, order-free."""
    items = sorted((str(g.get('kind') or ''), tuple(sorted(str(r) for r in g.get('refs') or [])))
                   for g in groups)
    return hashlib.sha256(json.dumps(items).encode()).hexdigest()[:16]


def _by_cell(deferred):
    cells = {}
    for item in deferred:
        cells.setdefault(str(item.get('cell') or ''), []).append(item)
    return cells


def _approved(root=None):
    path = _path(root)
    if not path.is_file():
        return set()
    out = set()
    for line in path.read_text().splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and isinstance(row.get('cell'), str) and isinstance(row.get('digest'), str):
            out.add((row['cell'], row['digest']))
    return out


def covers(deferred, root=None):
    """True when every deferred cell has an approval matching its current groups."""
    cells = _by_cell(deferred)
    if not cells or '' in cells:
        return False
    approved = _approved(root)
    return all((cell, group_digest(groups)) in approved for cell, groups in cells.items())


def record(cell, groups, *, root=None):
    """Append one approval for ``cell`` and its exact groups; returns the row."""
    row = {'cell': cell, 'digest': group_digest(groups), 'groups': len(groups),
           'houses': sum(len(g.get('refs') or []) for g in groups),
           'approved_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}
    path = _path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a') as handle:
        handle.write(json.dumps(row, sort_keys=True) + '\n')
    return row
