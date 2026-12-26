#!/usr/bin/env python3
"""Undo one tree or decor pass from its mask — HANDOFF-LAYERED-PASSES §3.

Trees and decor only ever place into air, so the undo is exact: every masked position goes
back to air. Steps: integrity check, conflict check against the live world (any position that
no longer holds the masked block stops the undo with nothing written), then one air plan.

Run it through element_undo (this module stays a library):

  python3 scripts/element_undo.py --world <world> --cell tx,tz --pass trees
  SITE_OWNER=<owner> python3 scripts/element_undo.py --world <world> --cell tx,tz --pass trees --apply

Undo order is the reverse of the pass order: decor first, then trees.
The erase is a journal Undo of the cell's pass (``site_kit.undo``): the cell journal computes the
blocks from the recorded pass plan and voids it, so the cell shows the pass as not done. On a
clean readback the mask file is archived (masks/undone/). Any failure raises (fail-closed); see
site_recover.py for an aborted run.
"""
from __future__ import annotations

import os
from pathlib import Path

from block_store import block_id
from script_env import ROOT

from layer_common import ignored_builds
from place_config import plan_name
from pass_mask import mask_path, mask_placements, read_mask, shared_positions, stream_positions, verify_integrity
from site_kit import Plan, World, apply, same, undo, warm_reads


def finish_undo(cell: tuple[int, int], pass_name: str, name: str, mask_dir: Path | None = None) -> Path | None:
    """Bookkeeping after a clean undo: archive the mask (moved to <mask_dir>/undone/, not deleted). Idempotent.

    The archived copy lets site_recover.py put the mask back if the re-apply after the undo aborts
    and is rolled back. Shared with recovery of an aborted undo. The journal Undo itself already
    voided the pass.

    @param cell: (tx, tz)
    @param pass_name: trees | decor
    @param name: undo plan name (archive file stem)
    @param mask_dir: mask directory override
    @returns: archived mask path, or None when there was no mask
    """
    import shutil

    path = mask_path(pass_name, cell, mask_dir) if mask_dir else mask_path(pass_name, cell)
    backup = archive_path(path, name)
    if path.exists():
        backup.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, backup)
        path.unlink()
    return backup if backup.exists() else None


def archive_path(path: Path, name: str) -> Path:
    """Where ``finish_undo`` archives a mask.

    @param path: live mask path
    @param name: undo plan name
    @returns: ``<mask dir>/undone/<name>.mask.json``
    """
    return path.parent / 'undone' / f'{name}.mask.json'


def finish_journal_undo(entry, *, registry=None) -> None:
    """Mask bookkeeping of a journal Undo that read back, for recovery and ``reconcile --fix``.

    Call it before the entry is journalled ``landed``, so a failure can be retried.

    @param entry: the undo's :class:`cell_journal.EntryView`
    @param registry: cell journal holding the entry (default: the active world's)
    """
    if entry.meta.get('undo_plan'):
        finish_undo(entry.cell, entry.pass_, entry.meta['undo_plan'])
    else:
        finish_plan_undo(entry.seq, registry=registry)


def finish_plan_undo(seq: int, *, registry=None) -> None:
    """Archive masks left stale by a named journal Undo, including during recovery.

    Target build entries supply every owning cell/pass, even for a plan spanning
    several passes. Ignore those targets when checking for remaining live builds:
    a recovering Undo has not voided them yet. The durable Undo sequence makes
    archive names unique across rebuilds and stable across recovery retries.

    @param seq: journal sequence of the named Undo
    @param registry: cell journal holding the Undo (default: the active world's)
    """
    if registry is None:
        import cell_registry

        registry = cell_registry.view_registry()
    entries = registry.entries()
    entry = next(e for e in entries if e.seq == seq)
    targets = set(entry.targets)
    pairs = {(e.cell, e.pass_) for e in entries if e.seq in targets
             and e.pass_ in ('trees', 'decor')}
    for cell, pass_ in sorted(pairs):
        others = sorted({e.plan for e in registry.entries(cells=[cell])
                         if e.kind == 'build' and e.pass_ == pass_ and e.cell == cell
                         and not e.undone and e.status != 'begun' and e.seq not in targets})
        if others:
            print(f'kept {pass_} mask for {cell[0]},{cell[1]}: still built by {", ".join(others)}')
            continue
        archived = finish_undo(cell, pass_, f'undo_{seq}_{cell[0]}_{cell[1]}_{pass_}')
        if archived:
            print(f'archived {pass_} mask for {cell[0]},{cell[1]}: {archived}')


def run(cell: tuple[int, int], pass_name: str, live: bool, skip_changed: bool = False) -> int:
    """Plan (and with ``live`` apply) the undo. Returns 0 on success.

    Fail-closed: a conflict, a failed flush, or a readback mismatch raises SystemExit instead of
    returning, so a calling script cannot carry on and overwrite the mask. After a mismatch the
    journal Undo entry stays 'begun' (site_recover.py).

    ``skip_changed`` (element_undo ``--skip-changed``): masked positions that no longer hold their masked block are
    listed and the rest is undone. A hand-changed block and a later build's block (e.g. a roof over an old crown)
    are left in the world; a position that is already air is undone as usual. A kept hand-changed block is no
    longer owned by this pass. Without the flag any such position stops the undo (an aborted run goes through
    site_recover.py, not through this flag).

    @param cell: ``(tx, tz)``
    @param pass_name: trees or decor
    @param live: when True, write the undo; otherwise dry-run
    @param skip_changed: leave hand-changed and later-build blocks instead of stopping
    @returns: 0 on success
    @raises SystemExit: conflict, flush failure, or readback mismatch
    """
    tx, tz = cell
    path = mask_path(pass_name, cell)
    if not path.exists():
        print(f'no {pass_name} mask for {tx},{tz} at {path.relative_to(ROOT)}: nothing to undo')
        return 0
    mask = read_mask(path)
    try:
        from mc_paced import Paced
        Paced().call('server_save_all_worlds', {})
    except Exception as exc:                              # noqa: BLE001
        if live:
            raise SystemExit(f'could not flush the world before reading it (stale reads give false conflicts): {exc}')
        print(f'  (could not flush the world before reading: {exc})')
    world = World()
    if not verify_integrity(mask):
        raise SystemExit('mask integrity check failed; file does not match its sha256')
    to_air, conflicts = [], []
    shared = shared_positions(mask)          # a crown merged with another cell's: that mask still owns it
    from cell_registry import view_registry
    streams = stream_positions(mask, view_registry()) - shared
    if streams:
        print(f'{pass_name} {tx},{tz}: {len(streams)} mask position(s) hold stream water now and stay')
    shared |= streams
    placements = mask_placements(mask)
    # Known mask positions: one batched warm, not one MCP scan per crown voxel.
    warm_reads(world, (pos for pos in placements if pos not in shared))
    for pos, expected in sorted(placements.items()):
        if pos in shared:
            continue
        live_block = world.block(*pos)
        if live_block and same(expected, live_block):
            to_air.append(pos)
        else:
            conflicts.append((pos, expected, block_id(live_block, policy='read')))
    print(f'{pass_name} {tx},{tz}: mask {mask["count"]} blocks, undo {len(to_air)}, left (shared with another mask) {len(shared)}, conflicts {len(conflicts)}')
    for pos, want, got in conflicts[:10]:
        print(f'  CONFLICT {pos}: mask says {want}, live is {got}')
    if conflicts and skip_changed:
        print(f'  --skip-changed: {len(conflicts)} position(s) no longer hold their masked block (air or another build) and are left in place')
    elif conflicts:
        raise SystemExit(f'STOP: {len(conflicts)} position(s) differ from the mask; nothing written, mask kept.')
    name = plan_name((tx, tz), f'{pass_name}_undo')
    plan = Plan(name, input_cells=[(tx, tz)])
    for pos in to_air:
        plan.set(*pos, 'air')
    owner_plan = mask['plan']
    mods = (owner_plan,) + tuple(ignored_builds(cell))
    if not live:
        apply(plan, dry=True, modifies=mods)
        return 0
    if not os.environ.get('SITE_OWNER'):
        raise SystemExit('SITE_OWNER is not set; claim the lock first (scripts/site_lock.py claim <owner> ...)')
    rec = undo((cell, pass_name), strict=True, keep_changed=skip_changed,
               meta={'undo_plan': name, 'mask_backup': str(archive_path(path, name))})
    print(f'readback: {rec.planned} planned, {rec.mismatches} mismatches')
    finish_undo(cell, pass_name, name)
    print(f'{pass_name} undone; mask archived')
    return 0
