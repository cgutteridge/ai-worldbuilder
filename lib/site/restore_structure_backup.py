#!/usr/bin/env python3
"""Restore a site_kit apply backup structure into the live world.

Uses the structure recorded with the first cell journal entry of that build (site_kit.apply),
and writes back every position any build entry of that name wrote inside it. The backup file is
read from disk and written with the normal block writer: the game cannot load these templates
after a restart (#730).
Restoring blocks bypasses the journal: follow it with a journal Undo or a re-apply.

  python3 scripts/restore_structure_backup.py cell_48_m44_foliage
  SITE_OWNER=you python3 scripts/restore_structure_backup.py cell_48_m44_foliage --apply
"""
from __future__ import annotations

import argparse

from script_env import ROOT  # noqa: E402

from mc_paced import Paced  # noqa: E402


def load_record(build: str) -> dict:
    """First-apply structure backup of a build, from its first cell journal entry.

    @param build: kit plan name
    @returns: {'structure', 'from', 'to', 'positions'} and 'tiles' for a tiled backup
    """
    from cell_registry import view_registry
    registry = view_registry()
    entries = registry.entries(plan=build)
    for e in entries:
        st = e.meta.get('structure')
        if st:
            # later re-applies may have written more than the first one did
            written = {p for x in entries if x.kind == 'build' for p in (registry.cells_at(x.seq) or {})}
            result = {'structure': st['name'], 'from': st['from'], 'to': st['to'],
                      'positions': sorted(written)}
            if st.get('tiles'):
                result['tiles'] = st['tiles']
            return result
    raise SystemExit(f'no structure backup recorded for {build!r} in the cell journal')


def split_covered(structure_meta, positions) -> tuple[list, list]:
    """``(inside, outside)``: which positions lie within the backup's saved box or tiles."""
    boxes = [(t['from'], t['to']) for t in structure_meta.get('tiles') or [structure_meta]]
    inside, outside = [], []
    for p in map(tuple, positions):
        held = any(all(lo[i] <= p[i] <= hi[i] for i in range(3)) for lo, hi in boxes)
        (inside if held else outside).append(p)
    return inside, outside


def check_restored(restored, blocks) -> list[str]:
    """SystemExit unless every restored position now holds the backup's block id.

    The failure message ends with the ``tolerance_notes`` of the positions that did pass by tolerance.

    Ids only: properties the game derives from neighbours must not leave a rollback stuck.
    Dirt/grass and flowing water over restored air pass too (``restore_mismatches``).

    @param restored: ``{pos: state}`` from :func:`restore_positions`
    @param blocks: store read after the writes were saved
    @returns: report lines for the positions accepted by tolerance (``tolerance_notes``)
    """
    from block_store import restore_mismatches, tolerance_notes
    actual = blocks.read_many(restored)
    bad, flowing, swapped = restore_mismatches({p: s.split('[')[0] for p, s in restored.items()}, actual)
    wrong = list(bad)
    if wrong:
        sample = '; '.join(f'{p} expected {restored[p]}, read {actual.get(p)}' for p in wrong[:5])
        noted = ''.join(f'; {note}' for note in tolerance_notes(flowing, swapped))
        raise SystemExit(f'{len(wrong)} of {len(restored)} positions did not read back as restored: {sample}{noted}')
    return tolerance_notes(flowing, swapped)


def restore_positions(structure_meta, positions, m=None) -> dict:
    """Write a backup's blocks and block entity data back at ``positions``.

    Reads the template file from disk, so it works whether or not the game still holds the
    template. Only ``positions`` are written, so unplanned blocks inside the saved box stay as
    they are. No journal entry is created. The caller holds the lock and saves the world.

    @param structure_meta: ``{'name', 'from', 'to'}``, with ``tiles`` for a tiled backup
    @param positions: the journalled positions to restore
    @param m: optional Paced-like client (tests)
    @returns: ``{pos: state}`` written
    @raises SystemExit: the backup file is missing, or a position lies outside the saved box
    """
    from mc_paced import Paced
    from cell_journal import Writes
    from site_kit import McpWriter, load_before_block_entities, load_before_structure_blocks
    client = m or Paced()
    name = structure_meta['name']
    before = load_before_structure_blocks(structure_meta, m=client)
    inside, outside = split_covered(structure_meta, positions)
    if outside:
        raise SystemExit(f'backup {name} does not cover {len(outside)} positions, e.g. {outside[0]}')
    cells = {p: before.get(p, 'minecraft:air') for p in inside}
    if cells:
        data = load_before_block_entities(structure_meta, m=client)
        McpWriter(client)(Writes('rollback_' + name, 'feature', cells, kind='repair',
                                 block_nbt=tuple((p, data[p]) for p in sorted(data) if p in cells)))
    return cells


def restore(build: str, *, apply: bool) -> None:
    """Restore the positions of ``build`` from its ``before_<build>`` structure.

    @param build: kit plan name
    @param apply: when False, print intent only
    """
    rec = load_record(build)
    name = rec['structure']
    print(f'restore {len(rec["positions"])} positions from {name}, box {rec["from"]}..{rec["to"]}')
    if not apply:
        print('dry-run: pass --apply with SITE_OWNER lock held')
        return
    import site_kit
    import site_lock

    site_lock.check()
    site_kit.ensure_region_matches_open_world()
    meta = {'name': name, 'from': rec['from'], 'to': rec['to']}
    if rec.get('tiles'):
        meta['tiles'] = rec['tiles']
    inside, outside = split_covered(meta, rec['positions'])
    client = Paced()
    restored = restore_positions(meta, inside, m=client)
    blocks = site_kit.live_blocks()
    blocks.flush()
    notes = check_restored(restored, blocks)
    print(f'restored {len(restored)} positions')
    for note in notes:
        print(note)
    if outside:
        print(f'{len(outside)} positions written by a later apply lie outside this backup: not restored')


if __name__ == '__main__':
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('build', help='plan name, e.g. cell_48_m44_foliage')
    ap.add_argument('--apply', action='store_true')
    args = ap.parse_args()
    restore(args.build, apply=args.apply)
