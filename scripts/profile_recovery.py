#!/usr/bin/env python3
"""Profile real recovery logic against generated journals and MemoryBlocks only.

No world argument, source-journal input, live factory or default restorer is accepted.
Output must be a new directory, holding fixtures, JSONL stage records and cProfiles.
"""
from __future__ import annotations

import argparse
import cProfile
import json
import math
import os
import shutil
from pathlib import Path
from unittest import mock

import script_env  # noqa: F401
from unit_test_world import unit_test_world

CELL = (0, 0)


def profile_recovery(output: Path, *, history=832, cells=389, history_blocks=256,
                     plan_blocks=16384, metadata_bytes=25000, notes=1120, slow_seconds=120.) -> dict:
    """Generate and profile three isolated recovery paths; fail if outcomes differ.

    Fixture generation is excluded from recovery timing. ``slow_seconds`` makes the
    reported multi-minute symptom red-capable without a brittle unit-test budget.
    All stage times are inclusive, so nested rows must not be summed.
    """
    if min(history, cells, history_blocks, plan_blocks) < 1 or metadata_bytes < 0 or notes < 0:
        raise ValueError('fixture counts must be positive; metadata bytes and note count must be nonnegative')
    if max(history_blocks, plan_blocks) > 16384:
        raise ValueError('block footprints must fit one 128 by 128 cell')
    if not math.isfinite(slow_seconds) or slow_seconds <= 0:
        raise ValueError('slow threshold must be finite and positive')
    output.mkdir(parents=True, exist_ok=False)
    # This context binds all world-dependent module imports to disposable config.
    with unit_test_world():
        import cell_registry
        import site_kit
        import site_lock
        import site_recover
        from block_store import MemoryBlocks
        from cell_journal import AIR, Build, CellRegistry, Note, Undo
        from journal_testkit import JournalWorld

        def footprint(cell, count, y, state):
            return {(cell * 128 + i % 128, y, i // 128): state for i in range(count)}

        base = output / 'fixture'
        with JournalWorld(base) as world:
            for i in range(history):
                cell = i % cells
                world.build(f'history_{cell}', 'other',
                            footprint(cell, history_blocks, 60, 'minecraft:stone'),
                            meta={'profile_padding': 'x' * metadata_bytes})
            world.build('ground', 'ground', {(0, 59, 0): 'minecraft:grass_block'}, cell=CELL)
            for i in range(notes):
                world.reg.change(Note((i % cells, 0), 'review', 'synthetic history note'))
            initial_blocks = dict(world.blocks._blocks)
        journal = base / 'registry' / 'journal.jsonl'
        summary = {'fixture': {'history': history, 'cells': cells, 'history_blocks': history_blocks,
                               'plan_blocks': plan_blocks, 'metadata_bytes': metadata_bytes, 'notes': notes,
                               'journal_bytes': journal.stat().st_size,
                               'journal_lines': len(journal.read_bytes().splitlines())},
                   'slow_seconds': slow_seconds, 'scenarios': []}
        for scenario in ('no-inflight', 'matching-plan', 'interrupted-redo'):
            root = output / scenario
            shutil.copytree(base, root)
            blocks = MemoryBlocks(initial_blocks, default=AIR)
            reg = CellRegistry(root, blocks, None)
            plans = footprint(0, plan_blocks, 61, 'minecraft:oak_leaves')
            snapshots = {}
            if scenario == 'matching-plan':
                ticket = reg.begin(Build('pending', 'feature', plans, cell=CELL))
                blocks.write_many(ticket.writes.cells)
            elif scenario == 'interrupted-redo':
                reg.change(Build('trees', 'trees', plans, cell=CELL), lambda w: blocks.write_many(w.cells))
                snapshots['before-undo'] = {p: blocks.read(p) for p in plans}
                reg.change(Undo((CELL, 'trees'), meta={'structure': {'name': 'before-undo', 'from': [0, 61, 0], 'to': [127, 61, 127]}}),
                           lambda w: blocks.write_many(w.cells))
                snapshots['before-apply'] = {p: blocks.read(p) for p in plans}
                ticket = reg.begin(Build('pending', 'trees', {p: 'minecraft:oak_log' for p in plans}, cell=CELL,
                                         meta={'structure': {'name': 'before-apply', 'from': [0, 61, 0], 'to': [127, 61, 127]}}))
                blocks.write_many(dict(list(ticket.writes.cells.items())[:plan_blocks // 2]))
            blocks.flush()
            before_journal = (root / 'registry/journal.jsonl').read_bytes()
            before_blocks = dict(blocks._blocks)
            records = []
            original_owners = CellRegistry._cell_owners

            def owners(registry, *args, **kwargs):
                with site_recover.timing_stage('ownership', observe):
                    return original_owners(registry, *args, **kwargs)

            def restore(struct, positions):
                assert struct['from'] == [0, 61, 0]
                cells = {p: snapshots[struct['name']][p] for p in map(tuple, positions)}
                blocks.write_many(cells)
                return cells

            with (root / 'stages.jsonl').open('w') as stream:
                def observe(event):
                    records.append(event)
                    print(json.dumps(event), file=stream, flush=True)

                profiler = cProfile.Profile()
                with mock.patch.dict(os.environ, {cell_registry.REGISTRY_ROOT_ENV: str(root)}), \
                        mock.patch.object(site_lock, 'LOCK', root / 'LOCK.json'), \
                        mock.patch.object(site_kit, 'ensure_region_matches_open_world', lambda region=None: None), \
                        mock.patch.object(CellRegistry, '_cell_owners', owners):
                    profiler.enable()
                    try:
                        with site_recover.timing_stage('recover', observe):
                            result = site_recover.recover(CELL, apply=scenario == 'interrupted-redo',
                                                          flush=blocks.flush, world_factory=lambda: blocks,
                                                          restorer=restore, observe=observe)
                    finally:
                        profiler.disable()
                        profiler.dump_stats(str(root / 'recovery.prof'))
            expected = {'no-inflight': 'none', 'matching-plan': 'would-applied',
                        'interrupted-redo': 'rolled-back'}[scenario]
            assert result['action'] == expected, result
            if scenario != 'interrupted-redo':
                assert (root / 'registry/journal.jsonl').read_bytes() == before_journal
                assert blocks._blocks == before_blocks
            if scenario == 'interrupted-redo':
                assert blocks.read_many(plans) == plans, 'redo must restore the pre-undo trees'
                assert reg.entries(plan='pending')[-1].status == 'abandoned'
                assert not reg.entries(plan='trees')[-1].undone
                assert reg.owned(plans) == {p: ('trees', state) for p, state in plans.items()}
            total = next(r for r in records if r['stage'] == 'recover' and r['event'] == 'finish')
            row = {'scenario': scenario, 'action': result['action'], 'wall_s': total['wall_s'],
                   'cpu_s': total['cpu_s'], 'slow_reproduced': total['wall_s'] >= slow_seconds}
            summary['scenarios'].append(row)
        (output / 'summary.json').write_text(json.dumps(summary, indent=2) + '\n')
        return summary


def main(argv=None) -> int:
    """Write a reproducible fixture/profile and return 1 when recovery exceeds the budget."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', required=True, type=Path, help='new local directory')
    for name, default in (('history', 832), ('cells', 389), ('history-blocks', 256),
                          ('plan-blocks', 16384), ('metadata-bytes', 25000), ('notes', 1120)):
        parser.add_argument('--' + name, type=int, default=default)
    parser.add_argument('--slow-seconds', type=float, default=120.)
    args = vars(parser.parse_args(argv))
    output = args.pop('output')
    summary = profile_recovery(output, **args)
    print(json.dumps(summary))
    return int(any(row['slow_reproduced'] for row in summary['scenarios']))


if __name__ == '__main__':
    raise SystemExit(main())
