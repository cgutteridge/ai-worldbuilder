"""CellRegistry at its interface: MemoryBlocks + a tmp world root (ADR 004). Cell size 16 keeps plans tiny."""
from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from block_store import MemoryBlocks
from cell_journal import (AIR, Build, CellRegistry, Clash, InFlight, JournalError, Mismatch, Note,
                          Refused, Undo, Writes)

GRASS = 'minecraft:grass_block'
STONE, DIRT, GREY, GLASS = 'minecraft:stone', 'minecraft:dirt', 'minecraft:gray_concrete', 'minecraft:glass'
FEATURE_GREY = 'minecraft:light_gray_concrete'


def P(tx: int, tz: int, i: int = 0, y: int = 64) -> tuple[int, int, int]:
    """A position inside cell (tx, tz) for cell size 16."""
    return (16 * tx + i, y, 16 * tz)


def plan(tx: int, tz: int, state: str, n: int = 3, y: int = 64) -> dict:
    return {P(tx, tz, i, y): state for i in range(n)}


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.blocks = MemoryBlocks(default=AIR, strict_flush=True)
        self.applied: list[Writes] = []
        self.reg = self.registry()

    def registry(self, ghosts=None, **kw) -> CellRegistry:
        return CellRegistry(self.root, self.blocks, ghosts, cell_size=16, **kw)

    def apply(self, w: Writes) -> None:
        self.applied.append(w)
        self.blocks.write_many(w.cells)

    def build(self, name, pass_, cells, reg=None, **kw):
        return (reg or self.reg).change(Build(name, pass_, cells, **kw), self.apply)

    def lines(self) -> list[dict]:
        return [json.loads(l) for l in (self.root / 'registry' / 'journal.jsonl').read_text().splitlines()]

    def real_cell(self, tx=0, tz=0):
        """Generated ground, trees and decor: a done cell."""
        self.build(f'ground_{tx}_{tz}', 'ground', plan(tx, tz, STONE, y=60), cell=(tx, tz))
        self.build(f'trees_{tx}_{tz}', 'trees', plan(tx, tz, 'minecraft:oak_log', y=61), cell=(tx, tz))
        self.build(f'decor_{tx}_{tz}', 'decor', plan(tx, tz, 'minecraft:poppy', y=62, n=1), cell=(tx, tz))
        self.build(f'labels_{tx}_{tz}', 'labels', {}, cell=(tx, tz), meta={'label_count': 0})


class CacheBoundsTest(Base):
    def test_undo_decodes_oversized_prior_once_without_retaining_it(self):
        prior = plan(0, 0, DIRT)
        self.blocks.write_many(prior)
        self.blocks.flush()
        self.build('box', 'feature', plan(0, 0, STONE))
        entry = self.reg._entries[self.reg.entries(plan='box')[0].seq]
        self.reg._blob_cache.clear()
        with mock.patch('cell_journal.MAX_CACHED_BLOB_BLOCKS', 1), mock.patch.object(
                self.reg, '_read_blob_bytes', wraps=self.reg._read_blob_bytes) as reads:
            prepared = self.reg._prepare(Undo('box'))
            self.assertEqual(prepared.writes.cells, prior)
            self.assertLessEqual(sum(map(len, self.reg._blob_cache.values())), 1)
            self.assertEqual(sum(call.args[0] == entry.prior for call in reads.call_args_list), 1)

    def test_multi_cell_reconcile_bounds_decoded_plans_and_ownership(self):
        for x in range(5):
            self.build(f'cell_{x}', 'feature', plan(x, 0, STONE), cell=(x, 0))
        reg = self.registry()
        with mock.patch('cell_journal.MAX_CACHED_BLOB_BLOCKS', 4):
            self.assertTrue(reg.reconcile().clean)
            self.assertLessEqual(sum(map(len, reg._blob_cache.values())), 4)
            self.assertLessEqual(len(reg._owner_cache), 1)
            self.assertEqual(reg._blob(reg._entries[reg.entries(plan='cell_0')[0].seq].blob), plan(0, 0, STONE))



class TestCrashSafety(Base):
    def test_begun_is_durable_before_blocks_change(self):
        seen = {}
        real_fsync = os.fsync

        def apply(w):
            seen['lines'] = self.lines()
            seen['fsyncs'] = fsync.call_count
            seen['block'] = self.blocks.read(P(0, 0))
            self.apply(w)

        with mock.patch('cell_journal.os.fsync', wraps=real_fsync) as fsync:
            rec = self.reg.change(Build('house', 'feature', plan(0, 0, STONE)), apply)
        self.assertEqual([l['op'] for l in seen['lines']], ['begin'])
        self.assertGreaterEqual(seen['fsyncs'], 1)
        self.assertNotEqual(seen['block'], STONE)
        self.assertEqual([l['op'] for l in self.lines()], ['begin', 'finish'])
        self.assertEqual(self.lines()[1]['status'], 'landed')
        self.assertEqual(rec.status, 'landed')

    def test_crash_after_begin_leaves_entry_in_flight_for_a_new_process(self):
        def boom(_w):
            raise RuntimeError('mcp died')

        with self.assertRaises(RuntimeError):
            self.reg.change(Build('house', 'feature', plan(0, 0, STONE)), boom)
        fresh = self.registry()
        v = fresh.cell((0, 0))
        self.assertEqual([f.plan for f in v.in_flight], ['house'])
        self.assertFalse(v.done)
        with self.assertRaises(InFlight):
            fresh.change(Build('other', 'feature', plan(0, 0, DIRT)), self.apply)

    def test_torn_last_line_is_ignored_and_healed_on_next_write(self):
        self.build('house', 'feature', plan(0, 0, STONE))
        before = self.reg.view()
        with open(self.root / 'registry' / 'journal.jsonl', 'ab') as fh:
            fh.write(b'{"op":"begin","seq":3,"kind":"build","pl')
        fresh = self.registry()
        self.assertEqual(fresh.view(), before)
        self.build('house2', 'feature', plan(1, 0, STONE), reg=fresh)
        self.assertEqual([l['seq'] for l in self.lines()], [1, 2, 3, 4])
        self.assertEqual(self.registry().cell((1, 0)).features[0].id, 'house2')

    def test_corrupt_middle_line_is_loud(self):
        self.build('a', 'feature', plan(0, 0, STONE))
        path = self.root / 'registry' / 'journal.jsonl'
        first, rest = path.read_bytes().split(b'\n', 1)
        path.write_bytes(first + b'\nnot json\n' + rest)
        with self.assertRaises(JournalError):
            self.registry().view()

    def test_journal_write_failure_means_no_blocks_and_no_line(self):
        with mock.patch('cell_journal.os.fsync', side_effect=OSError('disk full')):
            with self.assertRaises(JournalError):
                self.reg.change(Build('house', 'feature', plan(0, 0, STONE)), self.apply)
        self.assertEqual(self.applied, [])
        self.assertEqual(self.blocks.read(P(0, 0)), AIR)
        self.assertEqual(self.registry().view(), {})

    def test_seq_gap_is_loud(self):
        self.build('a', 'feature', plan(0, 0, STONE))
        path = self.root / 'registry' / 'journal.jsonl'
        first, second, _ = path.read_text().split('\n')
        path.write_text(first + '\n' + second.replace('"seq":2', '"seq":5') + '\n')
        with self.assertRaises(JournalError):
            self.registry().view()


class TestViews(Base):
    def test_layers_fold_into_a_done_cell(self):
        self.real_cell()
        v = self.reg.cell((0, 0))
        self.assertEqual((v.ground, v.trees, v.decor, v.done, v.left), ('generated', True, True, True, ()))

    def test_views_never_disagree(self):
        self.real_cell(0, 0)
        self.build('house', 'feature', {**plan(0, 1, STONE), **plan(1, 1, STONE)})
        self.reg.change(Note((1, 1), 'hold', 'wait for survey'))
        self.reg.change(Note((0, 0), 'marker', 'up'))
        whole = self.reg.view()
        for cell, v in whole.items():
            self.assertEqual(self.reg.view([cell])[cell], v)
            self.assertEqual(self.reg.cell(cell), v)
            self.assertEqual(self.registry().cell(cell), v)           # cold rebuild from the file
            self.assertEqual(v.done, not v.left)
        self.assertEqual(sorted(whole), [(0, 0), (0, 1), (1, 1)])

    def test_two_registries_on_one_journal_stay_in_step(self):
        other = self.registry()
        self.build('house', 'feature', plan(0, 0, STONE))
        self.assertEqual(other.cell((0, 0)).features[0].status, 'built')
        self.build('barn', 'feature', plan(1, 0, STONE), reg=other)
        self.assertEqual(self.reg.cell((1, 0)).features[0].id, 'barn')

    def test_view_of_unknown_cell_is_an_empty_default(self):
        v = self.reg.cell((9, 9))
        self.assertEqual((v.ground, v.trees, v.decor, v.features, v.in_flight, v.marker, v.hold, v.done),
                         ('none', False, False, (), (), False, None, False))
        self.assertEqual(v.left, ('ground=none',))

    def test_views_are_frozen(self):
        v = self.reg.cell((0, 0))
        with self.assertRaises(Exception):
            v.trees = True

    def test_feature_lifecycle_in_progress_then_built_and_reopen_keeps_trees_decor(self):
        self.real_cell()
        self.build('house', 'feature', plan(0, 0, GLASS, y=70))
        self.assertTrue(self.reg.cell((0, 0)).trees and self.reg.cell((0, 0)).decor)
        self.build('trees_0_0', 'trees', {}, cell=(0, 0))
        self.build('decor_0_0', 'decor', {}, cell=(0, 0))
        # reopen: a begun apply (crash) leaves the feature in progress; built layers stand (task 798)
        with self.assertRaises(RuntimeError):
            self.reg.change(Build('house', 'feature', plan(0, 0, GLASS, y=71)), lambda w: _raise())
        v = self.reg.cell((0, 0))
        self.assertEqual([(f.id, f.status) for f in v.features], [('house', 'in-progress')])
        self.assertTrue(v.trees and v.decor)
        self.assertFalse(v.done)
        self.assertIn('feature house=in-progress', v.left)

    def test_ground_rebuild_keeps_trees_and_decor(self):
        self.real_cell()
        self.build('ground_0_0', 'ground', plan(0, 0, DIRT, y=60), cell=(0, 0))
        v = self.reg.cell((0, 0))
        self.assertEqual((v.ground, v.trees, v.decor), ('generated', True, True))
        self.assertEqual(v.left, ())

    def test_non_strict_mismatch_is_journalled_and_blocks_flags(self):
        def drop_one(w):
            self.blocks.write_many({p: s for p, s in list(w.cells.items())[1:]})

        rec = self.reg.change(Build('ground_0_0', 'ground', plan(0, 0, STONE), cell=(0, 0)), drop_one)
        self.assertEqual((rec.status, rec.mismatches), ('mismatched', 1))
        self.assertEqual(self.reg.cell((0, 0)).ground, 'none')
        rec = self.reg.change(Build('house', 'feature', plan(1, 0, STONE)), drop_one)
        self.assertEqual(rec.status, 'mismatched')
        self.assertEqual(self.reg.cell((1, 0)).features[0].status, 'in-progress')

    def test_notes_marker_hold_coverage_and_issues(self):
        r = self.reg
        r.change(Note((0, 0), 'marker', 'up'))
        r.change(Note((1, 0), 'marker', 'up'))                      # the single marker moves
        self.assertEqual(r.marker_cell(), (1, 0))
        self.assertFalse(r.cell((0, 0)).marker)
        r.change(Note((1, 0), 'hold', 'owner asked'))
        r.change(Note((1, 0), 'coverage', 'Q1', ref='shops'))
        r.change(Note((1, 0), 'issue', 'roof wrong', ref='I-1'))
        v = r.cell((1, 0))
        self.assertEqual((v.marker, v.hold), (True, 'owner asked'))
        self.assertEqual([(n.kind, n.ref) for n in v.notes], [('coverage', 'shops'), ('issue', 'I-1')])
        self.assertIn('coverage warning shops', v.left)
        with self.assertRaises(Refused):
            r.change(Note((1, 0), 'coverage-dismiss', '  ', ref='shops'))
        with self.assertRaises(Refused):
            r.change(Note((1, 0), 'coverage-dismiss', 'ok', ref='nope'))
        r.change(Note((1, 0), 'coverage-dismiss', 'checked on site', ref='shops'))
        r.change(Note((1, 0), 'close', ref='I-1'))
        r.change(Note((1, 0), 'hold', ''))
        r.change(Note((1, 0), 'marker', 'none'))
        v = r.cell((1, 0))
        self.assertEqual((v.notes, v.hold, v.marker, r.marker_cell()), ((), None, False, None))


def _raise():
    raise RuntimeError('crash')


class TestOwnership(Base):
    def test_later_build_wins_and_air_cancels(self):
        self.build('a', 'feature', {P(0, 0, 0): STONE, P(0, 0, 1): STONE})
        self.build('b', 'feature', {P(0, 0, 0): DIRT, P(0, 0, 1): AIR}, modifies=('a',))
        got = self.reg.owned([P(0, 0, 0), P(0, 0, 1)])
        self.assertEqual(got, {P(0, 0, 0): ('b', DIRT)})
        self.assertEqual(self.reg.owned([P(0, 0, 0)], exclude=['b']), {P(0, 0, 0): ('a', STONE)})

    def test_clash_with_an_unlisted_earlier_owner(self):
        self.build('a', 'feature', {P(0, 0): STONE})
        with self.assertRaises(Clash) as ctx:
            self.build('b', 'feature', {P(0, 0): DIRT})
        self.assertEqual(ctx.exception.clashes, {P(0, 0): ('a', STONE, DIRT)})
        self.assertEqual(len(self.lines()), 2)                      # nothing journalled for the refusal

    def test_payload_keep_may_overwrite_earlier_owner(self):
        """#143: door opening cells on plan.keep skip the journal clash."""
        self.build('a', 'feature', {P(0, 0): STONE})

        class _Payload:
            keep = {P(0, 0)}

        self.build('b', 'feature', {P(0, 0): DIRT}, payload=_Payload())
        self.assertEqual(self.reg.owned([P(0, 0)]), {P(0, 0): ('b', DIRT)})

    def test_same_state_is_not_a_clash_and_own_plan_may_rebuild(self):
        self.build('a', 'feature', {P(0, 0): STONE})
        self.build('b', 'feature', {P(0, 0): STONE})
        self.build('a', 'feature', {P(0, 0): DIRT}, modifies=('b',))   # a may overwrite itself; b listed

    def test_ghost_owners_yield_and_never_clash(self):
        self.reg.change(Build('ghost_0_0_ground', 'ghost-ground', plan(0, 0, GREY, y=60), cell=(0, 0)), self.apply)
        self.build('house', 'feature', {P(0, 0, 0, 60): GLASS})       # over ghost ground, no modifies needed
        self.assertEqual(self.reg.owned([P(0, 0, 0, 60)]), {P(0, 0, 0, 60): ('house', GLASS)})
        self.build('ground_0_0', 'ground', plan(0, 0, STONE, y=60), cell=(0, 0), modifies=('house',))
        self.assertEqual(self.reg.owned([P(0, 0, 0, 60)]), {P(0, 0, 0, 60): ('ground_0_0', STONE)})

    def test_ghost_build_never_overwrites_real_work(self):
        self.build('house', 'feature', {P(0, 0): STONE})
        with self.assertRaises(Clash):
            self.reg.change(Build('ghost_0_0_ground', 'ghost-ground', {P(0, 0): GREY}, cell=(0, 0)), self.apply)

    def test_protect_refuses_before_anything_is_journalled(self):
        self.blocks.write((0, 64, 0), 'minecraft:chest')
        self.blocks.flush()
        with self.assertRaises(Refused) as ctx:
            self.build('a', 'feature', {(0, 64, 0): STONE}, protect=lambda p, s: s == 'minecraft:chest')
        self.assertEqual(ctx.exception.detail, {(0, 64, 0): 'minecraft:chest'})
        self.assertFalse((self.root / 'registry' / 'journal.jsonl').exists())


class TestRules(Base):
    def feature_dirties(self, cell):
        entries = [e for e in self.reg.entries(cells=[cell]) if e.pass_ == 'decor' and e.cell == cell]
        layer = max(entries, key=lambda e: e.finish_seq)
        return any(c['kind'] == 'feature' for c in self.reg.layer_changes(cell, layer.seq, layer.finish_seq))

    def test_feature_rebuild_keeps_landed_layers_in_previous_and_current_cells(self):
        """Feature changes keep landed layers; readiness decides dirty state (#610)."""
        self.real_cell(0, 0)
        self.real_cell(1, 0)
        # y=61 is ground+1: substantive footprint/foundation, not roof fringe.
        mods = ('trees_0_0', 'trees_1_0', 'decor_0_0', 'decor_1_0')
        self.build('bridge', 'feature', {P(0, 0, y=61): STONE, P(1, 0, y=61): STONE},
                   modifies=mods)
        for tx in (0, 1):
            self.build(f'trees_{tx}_0', 'trees', {}, cell=(tx, 0))
            self.build(f'decor_{tx}_0', 'decor', {}, cell=(tx, 0))
        self.build('bridge', 'feature', {P(0, 0, y=61): STONE}, cell=(0, 0),
                   modifies=mods)
        for v in self.registry().view([(0, 0), (1, 0)]).values():
            self.assertTrue(v.trees and v.decor)
            self.assertTrue(self.feature_dirties(v.cell))

    def _finished_neighbour(self, tx: int, tz: int = 0, *, ground_y: int = 60) -> None:
        """Done neighbour with ground on every column (avoids sparse-ground classification props)."""
        self.build(f'ground_{tx}_{tz}', 'ground', plan(tx, tz, STONE, n=16, y=ground_y),
                   cell=(tx, tz))
        self.build(f'trees_{tx}_{tz}', 'trees',
                   plan(tx, tz, 'minecraft:oak_log', y=ground_y + 1), cell=(tx, tz))
        self.build(f'decor_{tx}_{tz}', 'decor',
                   plan(tx, tz, 'minecraft:poppy', y=ground_y + 2, n=1), cell=(tx, tz))
        self.build(f'labels_{tx}_{tz}', 'labels', {}, cell=(tx, tz))

    def test_five_block_roof_overhang_keeps_neighbour_trees_decor(self):
        """#234: roof/eaves beyond the ground footprint leave a finished neighbour intact."""
        self.real_cell(0, 0)
        self._finished_neighbour(1, 0)
        cells = {P(0, 0, i, y=61): STONE for i in range(16)}
        for i in range(5):
            cells[(16 + i, 70, 0)] = 'minecraft:brick_slab[type=bottom]'
        self.build('house', 'feature', cells, cell=(0, 0),
                   modifies=('trees_0_0', 'decor_0_0'))
        self.assertTrue(self.reg.cell((0, 0)).trees and self.reg.cell((0, 0)).decor)
        neighbour = self.reg.cell((1, 0))
        self.assertTrue(neighbour.trees and neighbour.decor)
        self.assertTrue(neighbour.done)
        self.assertFalse(self.feature_dirties((1, 0)))
        self.assertTrue(self.feature_dirties((0, 0)))

    def test_footprint_into_finished_neighbour_dirties_trees_decor(self):
        """#234: ground footprint / foundation entering a neighbour still marks trees/decor stale."""
        self.real_cell(0, 0)
        self._finished_neighbour(1, 0)
        self.build('house', 'feature', {
            P(0, 0, 15, y=61): STONE,
            P(1, 0, 5, y=61): STONE,
        }, cell=(0, 0))
        for tx in (0, 1):
            v = self.reg.cell((tx, 0))
            self.assertTrue(v.trees and v.decor)
            self.assertTrue(self.feature_dirties((tx, 0)))

    def test_ground_level_change_into_neighbour_dirties_trees_decor(self):
        """#234: a ground-level write in the neighbour is substantive overlap, not fringe."""
        self.real_cell(0, 0)
        self._finished_neighbour(1, 0)
        self.build('house', 'feature', {
            P(0, 0, 15, y=61): STONE,
            P(1, 0, 5, y=60): DIRT,
        }, cell=(0, 0), modifies=('ground_1_0',))
        self.assertTrue(self.reg.cell((1, 0)).trees and self.reg.cell((1, 0)).decor)
        self.assertTrue(self.feature_dirties((1, 0)))

    def test_wall_into_neighbour_with_dropped_ground_dirties_trees_decor(self):
        """#234: own-plan footprint still invalidates when neighbour terrain drops by 2+."""
        self.real_cell(0, 0)
        self._finished_neighbour(1, 0, ground_y=58)
        self.build('house', 'feature', {
            P(0, 0, 15, y=61): STONE,
            P(1, 0, 5, y=61): STONE,
        }, cell=(0, 0))
        self.assertTrue(self.reg.cell((1, 0)).trees and self.reg.cell((1, 0)).decor)
        self.assertTrue(self.feature_dirties((1, 0)))

    def test_low_eave_over_rising_neighbour_keeps_trees_decor(self):
        """#234: eaves above feature ground stay fringe even when neighbour ground rises under them."""
        self.real_cell(0, 0)
        self._finished_neighbour(1, 0, ground_y=69)
        cells = {P(0, 0, i, y=61): STONE for i in range(16)}
        cells[(20, 70, 0)] = 'minecraft:brick_slab[type=bottom]'
        self.build('house', 'feature', cells, cell=(0, 0),
                   modifies=('trees_0_0', 'decor_0_0'))
        neighbour = self.reg.cell((1, 0))
        self.assertTrue(neighbour.trees and neighbour.decor)
        self.assertTrue(neighbour.done)
        self.assertFalse(self.feature_dirties((1, 0)))

    def test_successful_trees_generation_preserves_landed_decor(self):
        for initial_trees in (False, True):
            with self.subTest(initial_trees=initial_trees):
                tx = int(initial_trees)
                self.build(f'g{tx}', 'ground', plan(tx, 0, STONE, y=60), cell=(tx, 0))
                if initial_trees:
                    self.build(f't{tx}', 'trees', {}, cell=(tx, 0))
                self.build(f'd{tx}', 'decor', {}, cell=(tx, 0))
                ticket = self.reg.begin(Build(f't{tx}', 'trees', {}, cell=(tx, 0)))
                self.assertTrue(self.registry().cell((tx, 0)).decor)
                ticket.abandon('rolled back')
                self.assertTrue(self.registry().cell((tx, 0)).decor)
                # Recovery finishes the same durable entry, just as a successful apply does.
                ticket = self.reg.begin(Build(f't{tx}', 'trees', {}, cell=(tx, 0)))
                self.registry().ticket(ticket.seq).finish({})
                v = self.registry().cell((tx, 0))
                self.assertTrue(v.trees)
                self.assertTrue(v.decor)

    def test_ground_redo_preserves_landed_trees_and_decor_after_reload(self):
        self.real_cell()
        self.build('ground_0_0', 'ground', plan(0, 0, DIRT, y=60), cell=(0, 0))
        v = self.registry().cell((0, 0))
        self.assertEqual((v.ground, v.trees, v.decor, v.done), ('generated', True, True, True))

    def test_trees_and_decor_need_generated_ground(self):
        for p in ('trees', 'decor'):
            with self.assertRaises(Refused):
                self.build('x', p, plan(0, 0, STONE), cell=(0, 0))
        self.assertEqual(self.applied, [])

    def test_ground_layer_work_refused_on_ghost_only_cell(self):
        """#327: bay lines on a ghost-only cell are refused and write nothing."""
        self.reg.change(Build('ghost_0_0_ground', 'ghost-ground', plan(0, 0, GREY, y=60), cell=(0, 0)), self.apply)
        before = len(self.applied)
        lines = {P(0, 0, i, 61): 'minecraft:white_concrete' for i in range(3)}
        for pass_ in ('feature', 'other'):
            with self.assertRaises(Refused) as ctx:
                self.build('dressing', pass_, lines, ground_layer=True, cell=(0, 0))
            self.assertIn('landed ground pass', str(ctx.exception))
        self.assertEqual(len(self.applied), before)
        self.assertEqual(self.reg.owned(list(lines)), {})

    def test_ground_layer_work_checks_every_cell_written_not_just_primary(self):
        self.build('ground_0_0', 'ground', plan(0, 0, STONE, y=60), cell=(0, 0))
        before = len(self.applied)
        spans = {P(0, 0, 0, 61): 'minecraft:white_concrete', P(1, 0, 0, 61): 'minecraft:white_concrete'}
        with self.assertRaises(Refused) as ctx:
            self.build('dressing', 'feature', spans, ground_layer=True, cell=(0, 0))
        self.assertIn('[1, 0]', str(ctx.exception))
        self.assertEqual(len(self.applied), before)
        self.build('ground_1_0', 'ground', plan(1, 0, STONE, y=60), cell=(1, 0))
        self.build('dressing', 'feature', spans, ground_layer=True, cell=(0, 0))

    def test_ground_layer_flag_does_not_block_the_ground_pass_or_plain_features(self):
        self.build('ground_0_0', 'ground', plan(0, 0, STONE, y=60), ground_layer=True, cell=(0, 0))
        self.build('house', 'feature', {P(1, 0, 0, 61): GLASS}, cell=(1, 0))      # features need only ghost/none

    def test_approval_records_layers_and_refusal_names_them(self):
        self.assertEqual(self.reg.approved_layers((0, 0)), frozenset())
        self.reg.change(Note((0, 0), 'approval', 'ghost,buildings'))
        self.assertEqual(self.reg.approved_layers((0, 0)), {'ghost', 'buildings'})
        self.assertEqual(self.registry().approved_layers((0, 0)), {'ghost', 'buildings'})   # survives reload
        with self.assertRaises(Refused) as ctx:
            self.build('dressing', 'feature', {P(0, 0, 0, 61): GLASS}, ground_layer=True, cell=(0, 0))
        self.assertIn("approved=['buildings', 'ghost']", str(ctx.exception))
        for bad in ('', 'ground,sky'):
            with self.assertRaises(Refused):
                self.reg.change(Note((0, 0), 'approval', bad))

    def test_empty_decor_pass_can_finish_a_cell(self):
        """Part (5): a genuine no-furniture cell may journal an empty decor land (#127)."""
        self.build('ground_0_0', 'ground', plan(0, 0, STONE), cell=(0, 0))
        self.build('trees_0_0', 'trees', plan(0, 0, STONE, y=65), cell=(0, 0))
        self.build('decor_0_0', 'decor', {}, cell=(0, 0))
        v = self.reg.cell((0, 0))
        self.assertTrue(v.decor)
        self.assertFalse(v.done)
        self.build('labels_0_0', 'labels', {}, cell=(0, 0), meta={'label_count': 0})
        self.assertTrue(self.reg.cell((0, 0)).done)
        with self.assertRaises(Refused):
            self.build('feature_empty', 'feature', {}, cell=(0, 0))

    def test_bad_requests_are_refused_loudly(self):
        with self.assertRaises(Refused):
            self.build('x', 'bogus', plan(0, 0, STONE))
        with self.assertRaises(Refused):
            self.build('x', 'feature', {})
        with self.assertRaises(Refused):
            self.reg.change(Build('x', 'feature', plan(0, 0, STONE)))        # blocks change, no apply
        with self.assertRaises(Refused):
            self.reg.change(Note((0, 0), 'nonsense'))
        self.assertFalse((self.root / 'registry' / 'journal.jsonl').exists())

    def test_strict_mismatch_leaves_entry_begun(self):
        def bad(w):
            self.blocks.write_many({**w.cells, P(0, 0, 1): DIRT})

        with self.assertRaises(Mismatch) as ctx:
            self.reg.change(Build('ground_0_0', 'ground', plan(0, 0, STONE), strict=True, cell=(0, 0)), bad)
        self.assertEqual(ctx.exception.mismatches, 1)
        self.assertEqual([l['op'] for l in self.lines()], ['begin'])
        self.assertEqual(self.reg.cell((0, 0)).ground, 'none')
        self.assertEqual(len(self.reg.cell((0, 0)).in_flight), 1)

    def test_strict_readback_accepts_dirt_where_grass_was_planned(self):
        grass = 'minecraft:grass_block'

        def decay(w):
            self.blocks.write_many({**w.cells, P(0, 0, 0): DIRT})

        receipt = self.reg.change(
            Build('ground_0_0', 'ground', plan(0, 0, grass), strict=True, cell=(0, 0)), decay)
        self.assertEqual((receipt.status, receipt.mismatches, receipt.dirt_grass), ('landed', 0, 1))

        def wrong(w):
            self.blocks.write_many({**w.cells, P(1, 0, 0): STONE})

        with self.assertRaises(Mismatch):
            self.reg.change(Build('ground_1_0', 'ground', plan(1, 0, grass), strict=True, cell=(1, 0)), wrong)

    def test_mask_makes_mismatch_strict(self):
        with self.assertRaises(Mismatch):
            self.reg.change(Build('t', 'feature', plan(0, 0, STONE), mask={'cell': [0, 0]}), lambda w: None)
        self.assertEqual([l['op'] for l in self.lines()], ['begin'])
        self.assertTrue(self.lines()[0]['mask'])

    def test_in_flight_blocks_new_work_but_only_in_its_cells(self):
        with self.assertRaises(RuntimeError):
            self.reg.change(Build('a', 'feature', plan(0, 0, STONE)), lambda w: _raise())
        with self.assertRaises(InFlight) as ctx:
            self.build('b', 'feature', plan(0, 0, DIRT))
        self.assertEqual(ctx.exception.cells, ((0, 0),))
        self.assertEqual(ctx.exception.seqs, (1,))
        self.build('c', 'feature', plan(5, 5, DIRT))                  # elsewhere is fine

    def test_ticket_api_finish_once_and_blocks_after_begin(self):
        t = self.reg.begin(Build('a', 'feature', plan(0, 0, STONE)))
        self.assertEqual(t.writes.cells, plan(0, 0, STONE))
        self.blocks.write_many(t.writes.cells)
        self.blocks.flush()
        rec = t.finish(self.blocks.read_many(t.writes.cells))
        self.assertEqual(rec.status, 'landed')
        with self.assertRaises(Refused):
            t.finish({})

    def test_reset_starts_a_fresh_journal(self):
        self.build('a', 'feature', plan(0, 0, STONE))
        archived = self.reg.reset()
        self.assertTrue(archived.exists())
        self.assertEqual(self.reg.view(), {})
        self.build('b', 'feature', plan(0, 0, DIRT))                  # owner 'a' is forgotten: no clash
        self.assertEqual([l['seq'] for l in self.lines()], [1, 2])


class TestUndo(Base):
    def test_undo_feature_erases_blocks_voids_state_and_reveals_earlier_owner(self):
        self.build('base', 'feature', {P(0, 0): STONE})
        self.build('house', 'feature', {P(0, 0): GLASS, P(0, 0, 1): GLASS}, modifies=('base',))
        rec = self.reg.change(Undo('house'), self.apply)
        self.assertEqual(rec.status, 'landed')
        self.assertEqual(self.blocks.read(P(0, 0)), STONE)             # the earlier owner is put back
        self.assertEqual(self.blocks.read(P(0, 0, 1)), AIR)
        self.assertEqual(self.reg.owned([P(0, 0), P(0, 0, 1)]), {P(0, 0): ('base', STONE)})
        # #128: undo clears the build only; house stays on the cell plan as planned
        self.assertEqual([(f.id, f.status) for f in self.reg.cell((0, 0)).features],
                         [('base', 'built'), ('house', 'planned')])

    def test_undo_by_cell_and_pass_clears_the_flag(self):
        self.real_cell()
        self.reg.change(Undo(((0, 0), 'trees')), self.apply)
        v = self.reg.cell((0, 0))
        self.assertEqual((v.ground, v.trees, v.decor, v.left), ('generated', False, True, ('trees',)))
        self.assertEqual(self.blocks.read(P(0, 0, 0, 61)), AIR)

    def test_undo_real_ground_brings_back_ghost_ground(self):
        self.reg.change(Build('ghost_0_0_ground', 'ghost-ground', plan(0, 0, GREY, y=60), cell=(0, 0)), self.apply)
        self.build('ground_0_0', 'ground', plan(0, 0, STONE, y=60), cell=(0, 0))
        self.assertEqual(self.reg.cell((0, 0)).ground, 'generated')
        self.reg.change(Undo('ground_0_0'), self.apply)
        self.assertEqual(self.reg.cell((0, 0)).ground, 'ghost')
        self.assertEqual(self.blocks.read(P(0, 0, 0, 60)), GREY)

    def test_undo_leaves_blocks_of_a_later_owner_alone(self):
        self.build('a', 'feature', {P(0, 0): STONE, P(0, 0, 1): STONE})
        self.build('b', 'feature', {P(0, 0): GLASS}, modifies=('a',))
        self.reg.change(Undo('a'), self.apply)
        self.assertEqual(self.blocks.read(P(0, 0)), GLASS)
        self.assertEqual(self.blocks.read(P(0, 0, 1)), AIR)

    def test_undo_nothing_is_refused_and_strict_failure_stays_begun(self):
        with self.assertRaises(Refused):
            self.reg.change(Undo('missing'), self.apply)
        self.build('a', 'feature', {P(0, 0): STONE})
        with self.assertRaises(Mismatch):
            self.reg.change(Undo('a'), lambda w: None)                # blocks not erased
        self.assertEqual(len(self.reg.cell((0, 0)).in_flight), 1)
        self.assertEqual(self.reg.cell((0, 0)).features[0].id, 'a')   # still counted until the undo lands

    def drifting(self, changes):
        """A writer after which the game changes ``changes`` before the readback."""
        def write(w):
            self.apply(w)
            self.blocks.write_many(changes)
        return write

    def grass_dirt_air(self):
        """A landed build over grass, dirt and air, so its undo writes all three back."""
        where = [P(0, 0, i) for i in range(3)]
        self.blocks.write_many({where[0]: 'minecraft:grass_block', where[1]: DIRT})
        self.blocks.flush()
        self.build('house', 'feature', dict.fromkeys(where, STONE))
        return where

    def mismatched_undo(self):
        """``house`` over ``base``, undone non-strict with one position (``late``) never written."""
        under, open_, late = P(0, 0), P(0, 0, 1), P(0, 0, 2)
        self.build('base', 'feature', {under: GLASS})
        self.build('house', 'feature', dict.fromkeys((under, open_, late), STONE), modifies=('base',))

        def write(w):
            self.apply(w)
            self.blocks.write(late, STONE)

        receipt = self.reg.change(Undo('house', strict=False), write)
        self.assertEqual((receipt.status, receipt.mismatches), ('mismatched', 1))
        return receipt.seq, under, open_, late

    def entry_status(self, seq):
        entry = next(e for e in self.reg.entries() if e.seq == seq)
        return entry.status

    def test_fix_neither_lands_nor_rewrites_a_mismatched_undo(self):
        from cell_registry import format_drift
        seq, under, open_, late = self.mismatched_undo()
        writes, lines, landing = len(self.applied), len(self.lines()), []
        for fix in (False, True, True):
            drift = self.reg.reconcile(fix=fix, apply=self.apply, on_undo_land=landing.append)
            self.assertEqual([(i.kind, i.seq, i.count, i.plans, i.fixed) for i in drift],
                             [('mismatched-undo', seq, 1, ('house',), False)])
            self.assertEqual((drift.upgraded, drift.clean), (0, False))
        self.assertEqual((len(self.applied), len(self.lines()), landing), (writes, lines, []))
        self.assertEqual(tuple(map(self.blocks.read, (under, open_, late))), (GLASS, AIR, STONE))
        self.assertEqual(self.reg.owned([late]), {late: ('house', STONE)})
        report = format_drift(drift, registry=self.reg, fix=True)
        self.assertIn('site_lock.py --world <world> run reconcile', report)
        self.assertIn('element_undo.py --world <world> house --apply', report)

    def test_fix_lands_a_mismatched_undo_once_its_writes_read_back(self):
        from cell_registry import format_drift
        seq, under, open_, late = self.mismatched_undo()
        self.blocks.write(late, 'minecraft:water[level=3]')          # accepted where air was written
        self.blocks.flush()
        dry = self.reg.reconcile()
        self.assertEqual([(i.kind, i.count, i.flowing_water) for i in dry], [('mismatched-undo', 0, 1)])
        self.assertIn('reconcile 0,0 --fix', format_drift(dry, registry=self.reg))
        self.assertEqual(self.entry_status(seq), 'mismatched')

        def landing(entry):
            self.assertEqual((entry.seq, self.entry_status(seq)), (seq, 'mismatched'))

        drift = self.reg.reconcile(fix=True, apply=self.apply, on_undo_land=landing)
        self.assertEqual((list(drift), drift.cleared), ([], (('undo:house', seq),)))
        self.assertIn('accepted 1 flowing-water position(s)', format_drift(drift, registry=self.reg, fix=True))
        self.assertEqual(self.entry_status(seq), 'landed')
        self.assertEqual(self.reg.owned([under, open_, late]), {under: ('base', GLASS)})

    def test_failed_bookkeeping_leaves_the_undo_as_it_was(self):
        def fail(_entry):
            raise OSError('mask archive')

        seq, _under, _open, late = self.mismatched_undo()
        self.blocks.write(late, AIR)
        self.blocks.flush()
        with self.assertRaisesRegex(OSError, 'mask archive'):
            self.reg.reconcile(fix=True, apply=self.apply, on_undo_land=fail)
        self.assertEqual(self.entry_status(seq), 'mismatched')
        ticket = self.reg.begin(Undo('house'))
        self.apply(ticket.writes)
        with self.assertRaisesRegex(OSError, 'mask archive'):
            self.reg.reconcile(fix=True, apply=self.apply, on_undo_land=fail)
        self.assertEqual(self.entry_status(ticket.seq), 'begun')
        landing = []
        self.assertTrue(self.reg.reconcile(fix=True, apply=self.apply, on_undo_land=landing.append).clean)
        self.assertEqual([e.seq for e in landing], [ticket.seq])
        self.assertEqual(self.entry_status(ticket.seq), 'landed')

    def test_running_the_undo_again_clears_a_mismatched_undo(self):
        seq, under, open_, late = self.mismatched_undo()
        self.assertEqual(self.reg.change(Undo('house'), self.apply).status, 'landed')
        drift = self.reg.reconcile(fix=True, apply=self.apply)
        self.assertEqual((list(drift), drift.upgraded), ([], 0))
        self.assertEqual(self.entry_status(seq), 'mismatched')
        self.assertEqual(self.reg.owned([under, open_, late]), {under: ('base', GLASS)})

    def test_partial_rebuild_leaves_only_the_uncovered_writes_to_read_back(self):
        seq, under, open_, late = self.mismatched_undo()
        self.blocks.write(late, AIR)                                 # straggler cleared, then redesigned
        self.blocks.flush()
        self.build('house', 'feature', {late: GLASS}, modifies=('base',))
        self.assertEqual([(i.kind, i.count) for i in self.reg.reconcile()], [('mismatched-undo', 0)])
        drift = self.reg.reconcile(fix=True, apply=self.apply)
        self.assertEqual((list(drift), drift.upgraded), ([], 1))
        self.assertEqual(self.entry_status(seq), 'landed')
        self.assertEqual(tuple(map(self.blocks.read, (under, open_, late))), (GLASS, AIR, GLASS))
        self.assertEqual(self.reg.owned([under, open_, late]), {under: ('base', GLASS), late: ('house', GLASS)})

    def test_undoing_a_partial_rebuild_does_not_bring_back_a_straggler_it_covered(self):
        _seq, under, open_, late = self.mismatched_undo()           # the straggler is still standing
        self.build('house', 'feature', {late: GLASS}, modifies=('base',))
        self.assertEqual(self.reg.reconcile(fix=True, apply=self.apply).upgraded, 1)
        self.reg.change(Undo('house'), self.apply)
        self.assertEqual(tuple(map(self.blocks.read, (under, open_, late))), (GLASS, AIR, AIR))

    def test_mismatched_undo_names_a_newer_build_that_running_it_again_would_remove(self):
        from cell_registry import format_drift
        _seq, _under, open_, _late = self.mismatched_undo()
        report = format_drift(self.reg.reconcile(), registry=self.reg)
        self.assertNotIn('newer build', report)
        self.build('house', 'feature', {open_: GLASS}, modifies=('base',))       # ``late`` still fails
        drift = self.reg.reconcile(fix=True, apply=self.apply)
        self.assertEqual([(i.kind, i.count, i.newer) for i in drift], [('mismatched-undo', 1, ('house',))])
        report = format_drift(drift, registry=self.reg, fix=True)
        self.assertIn('also removes the newer build of house', report)
        self.assertIn("run reconcile 'undo house' -- python3 scripts/element_undo.py", report)

    def test_mismatched_undo_is_dropped_once_later_builds_cover_all_it_wrote(self):
        seq, under, open_, late = self.mismatched_undo()
        self.build('house', 'feature', dict.fromkeys((under, open_, late), STONE), modifies=('base',))
        drift = self.reg.reconcile(fix=True, apply=self.apply)
        self.assertEqual((list(drift), drift.upgraded), ([], 0))
        self.assertEqual(self.entry_status(seq), 'mismatched')

    def test_undo_readback_counts_grass_dirt_swaps_and_flowing_water(self):
        grass, dirt, air = self.grass_dirt_air()
        receipt = self.reg.change(Undo('house', strict=True), self.drifting(
            {grass: DIRT, dirt: 'minecraft:grass_block', air: 'minecraft:water[level=3]'}))
        self.assertEqual((receipt.status, receipt.mismatches, receipt.flowing_water, receipt.dirt_grass),
                         ('landed', 0, 1, 2))

    def test_undo_readback_refuses_a_water_source(self):
        _grass, _dirt, air = self.grass_dirt_air()
        with self.assertRaises(Mismatch) as ctx:
            self.reg.change(Undo('house', strict=True), self.drifting({air: 'minecraft:water[level=0]'}))
        self.assertEqual(ctx.exception.mismatches, 1)

    def test_build_readback_accepts_grass_for_dirt_and_flags_flowing_water(self):
        receipt = self.reg.change(Build('pit', 'feature', {P(0, 0): AIR, P(0, 0, 1): DIRT}), self.drifting(
            {P(0, 0): 'minecraft:water[level=3]', P(0, 0, 1): 'minecraft:grass_block'}))
        self.assertEqual((receipt.status, receipt.mismatches, receipt.flowing_water, receipt.dirt_grass),
                         ('mismatched', 1, 0, 1))

    def test_reconcile_reads_an_in_flight_undo_as_the_undo_does(self):
        from cell_registry import format_drift
        grass, dirt, air = self.grass_dirt_air()
        ticket = self.reg.begin(Undo('house'))
        self.apply(ticket.writes)
        self.blocks.write_many({grass: DIRT, dirt: 'minecraft:grass_block', air: 'minecraft:water[level=3]'})
        self.blocks.flush()
        drift = self.reg.reconcile([(0, 0)])
        item = drift.by_kind('in-flight')[0]
        self.assertEqual((item.count, item.flowing_water, item.dirt_grass), (0, 1, 2))
        report = format_drift(drift, registry=self.reg)
        self.assertIn('every planned block is present or accepted by tolerance  plans undo:house', report)
        self.assertIn('accepted 1 flowing-water position(s) where air was written', report)
        self.assertIn('accepted 2 dirt/grass swap(s)', report)
        self.blocks.write(air, 'minecraft:water[level=0]')
        self.blocks.flush()
        item = self.reg.reconcile([(0, 0)]).by_kind('in-flight')[0]
        self.assertEqual((item.count, item.flowing_water), (1, 0))

    def test_reconcile_reads_an_in_flight_build_like_apply(self):
        a, b = P(0, 0), P(0, 0, 1)
        ticket = self.reg.begin(Build('garden', 'feature', {a: DIRT, b: GRASS}))
        self.blocks.write_many({a: GRASS, b: DIRT})
        self.blocks.flush()
        item = self.reg.reconcile([(0, 0)]).by_kind('in-flight')[0]
        self.assertEqual((item.count, item.flowing_water, item.dirt_grass), (0, 0, 2))
        drift = self.reg.reconcile([(0, 0)], fix=True, apply=lambda _: self.fail('unexpected write'))
        self.assertTrue(drift.clean)
        self.assertEqual(drift.dirt_grass, 2)
        self.assertEqual(self.entry_status(ticket.seq), 'landed')

    def test_reconcile_landed_dirt_grass_swaps_reports_clean_without_writes(self):
        from cell_registry import format_drift

        a, b = P(0, 0), P(0, 0, 1)
        self.build('garden', 'feature', {a: DIRT, b: GRASS})
        self.blocks.write_many({a: GRASS, b: DIRT})
        self.blocks.flush()
        for fix in (False, True):
            with self.subTest(fix=fix):
                drift = self.reg.reconcile([(0, 0)], fix=fix, apply=lambda _: self.fail('unexpected write'))
                self.assertEqual((drift.clean, list(drift), drift.dirt_grass), (True, [], 2))
                report = format_drift(drift, registry=self.reg, fix=fix).splitlines()
                self.assertIn('reconcile: clean', report[0])
                self.assertEqual(len(report), 2)
                self.assertIn('accepted 2 dirt/grass swap(s)', report[1])

    def test_reconcile_reports_coarse_dirt_and_accepts_swaps_after_repair(self):
        a, b = P(0, 0), P(0, 0, 1)
        coarse = 'minecraft:coarse_dirt'
        self.build('garden', 'feature', {a: coarse, b: DIRT})
        self.blocks.write_many({a: GRASS, b: coarse})
        self.blocks.flush()
        drift = self.reg.reconcile([(0, 0)])
        self.assertEqual((drift.dirt_grass, drift.by_kind('foreign')[0].count), (0, 2))
        drift = self.reg.reconcile([(0, 0)], fix=True, apply=self.drifting({b: GRASS}))
        self.assertTrue(drift.clean)
        self.assertEqual((drift.dirt_grass, self.blocks.read(a)), (1, coarse))

    def test_reconcile_upgrades_mismatched_build_with_dirt_grass_swaps(self):
        a, b = P(0, 0), P(0, 0, 1)
        receipt = self.reg.change(Build('garden', 'feature', {a: DIRT, b: GRASS}),
                                  self.drifting({a: STONE, b: GLASS}))
        self.assertEqual(receipt.status, 'mismatched')
        self.blocks.write_many({a: GRASS, b: DIRT})
        self.blocks.flush()
        drift = self.reg.reconcile([(0, 0)])
        self.assertEqual((drift.by_kind('mismatched')[0].count, drift.dirt_grass), (0, 2))
        drift = self.reg.reconcile([(0, 0)], fix=True, apply=lambda _: self.fail('unexpected write'))
        self.assertEqual((drift.upgraded, drift.dirt_grass), (1, 2))
        self.assertEqual(self.entry_status(receipt.seq), 'landed')

    def test_keep_changed_restores_grass_and_dirt_that_swapped(self):
        a, b, c = P(0, 0), P(0, 0, 1), P(0, 0, 2)
        self.build('garden', 'feature', {a: DIRT, b: GRASS, c: GRASS})
        coarse = 'minecraft:coarse_dirt'
        self.blocks.write_many({a: GRASS, b: DIRT, c: coarse})
        self.blocks.flush()
        receipt = self.reg.change(Undo('garden', keep_changed=True), self.apply)
        self.assertEqual((receipt.status, receipt.mismatches, receipt.dirt_grass), ('landed', 0, 2))
        self.assertEqual(self.blocks.read_many([a, b, c]), {a: AIR, b: AIR, c: coarse})

    def test_report_of_an_exact_in_flight_undo_names_no_tolerance(self):
        from cell_registry import format_drift
        self.grass_dirt_air()
        ticket = self.reg.begin(Undo('house'))
        self.apply(ticket.writes)
        self.blocks.flush()
        report = format_drift(self.reg.reconcile([(0, 0)]), registry=self.reg)
        self.assertIn('every planned block is present  plans undo:house', report)
        self.assertNotIn('accepted', report)

    def in_flight_undo(self, **kw):
        """A half-written undo of ``house`` over ``base``: one position restored, two still to do."""
        under, open_, late = P(0, 0), P(0, 0, 1), P(0, 0, 2)
        self.build('base', 'feature', {under: GLASS})
        self.build('house', 'feature', dict.fromkeys((under, open_, late), STONE), modifies=('base',))
        ticket = self.reg.begin(Undo('house', **kw))
        return ticket, under, open_, late

    def test_dry_run_does_not_report_the_plan_of_an_in_flight_undo_as_drift(self):
        _ticket, under, open_, late = self.in_flight_undo()
        self.blocks.write_many({under: GLASS, open_: AIR})           # two restored, ``late`` not yet
        self.blocks.flush()
        drift = self.reg.reconcile([(0, 0)])
        self.assertEqual([(i.kind, i.count) for i in drift], [('in-flight', 1)])
        self.assertFalse(drift.clean)

    def test_in_flight_undo_hides_no_drift_of_other_plans(self):
        self.in_flight_undo()                                       # nothing restored yet
        self.build('shed', 'feature', {P(1, 0): STONE})             # same cell, not being undone
        self.blocks.write(P(1, 0), DIRT)
        self.blocks.flush()
        self.assertEqual({(i.kind, i.plans, i.count) for i in self.reg.reconcile()},
                         {('in-flight', ('undo:house',), 3), ('foreign', ('shed',), 1)})

    def test_fix_leaves_an_undo_that_still_mismatches_in_flight(self):
        ticket, under, open_, late = self.in_flight_undo()

        def write(w):                                                # ``late`` never takes the write
            self.apply(w)
            self.blocks.write(late, DIRT)

        drift = self.reg.reconcile([(0, 0)], fix=True, apply=write)
        self.assertEqual([(i.kind, i.count, i.fixed) for i in drift], [('in-flight', 1, False)])
        self.assertEqual((self.blocks.read(under), self.blocks.read(open_), self.blocks.read(late)),
                         (GLASS, AIR, DIRT))                         # the undone plan is not written back
        self.assertEqual([w.plan for w in self.applied[2:]], [ticket.writes.plan])
        self.assertEqual([e.status for e in self.reg.entries(plan=ticket.writes.plan)], ['begun'])
        self.assertEqual(self.reg.owned([late]), {late: ('house', STONE)})
        drift = self.reg.reconcile([(0, 0)], fix=True, apply=self.apply)
        self.assertTrue(drift.clean)
        self.assertEqual(self.reg.owned([under, open_, late]), {under: ('base', GLASS)})

    def test_in_flight_undo_that_keeps_a_hand_change_never_reports_or_rewrites_it(self):
        where = [P(0, 0), P(0, 0, 1)]
        self.build('house', 'feature', dict.fromkeys(where, STONE))
        self.blocks.write(where[0], GLASS)                           # changed by hand
        self.blocks.flush()
        self.reg.begin(Undo('house', keep_changed=True))
        self.assertEqual([i.kind for i in self.reg.reconcile()], ['in-flight'])
        drift = self.reg.reconcile(fix=True, apply=lambda w: None)    # the other position stays
        self.assertEqual([(i.kind, i.fixed) for i in drift], [('in-flight', False)])
        self.assertEqual(self.blocks.read(where[0]), GLASS)

    def test_strict_undo_mismatch_counts_what_was_tolerated(self):
        grass, _dirt, air = self.grass_dirt_air()
        with self.assertRaises(Mismatch) as ctx:
            self.reg.change(Undo('house', strict=True), self.drifting(
                {grass: DIRT, air: 'minecraft:water[level=0]'}))
        self.assertEqual((ctx.exception.mismatches, ctx.exception.flowing_water, ctx.exception.dirt_grass),
                         (1, 0, 1))

    def test_undo_restores_prior_blob_when_no_under_owner(self):
        # Unowned world dirt is journalled as prior at begin; undo puts it back (not air).
        self.blocks.write(P(0, 0), DIRT)
        self.blocks.flush()
        self.build('house', 'feature', {P(0, 0): STONE, P(0, 0, 1): GLASS})
        begin = next(l for l in self.lines() if l.get('kind') == 'build' and l.get('plan') == 'house')
        self.assertIn('prior', begin)
        self.reg.change(Undo('house'), self.apply)
        self.assertEqual(self.blocks.read(P(0, 0)), DIRT)
        self.assertEqual(self.blocks.read(P(0, 0, 1)), AIR)           # prior was air / default

    def test_undo_without_prior_blob_still_falls_back_to_air(self):
        # Legacy begin lines with no prior key keep today's rule (under-owner else air).
        self.build('house', 'feature', {P(0, 0): STONE})
        lines = self.lines()
        begin = next(l for l in lines if l.get('op') == 'begin' and l.get('plan') == 'house')
        finish = next(l for l in lines if l.get('op') == 'finish' and l.get('ref') == begin['seq'])
        begin.pop('prior', None)
        path = self.root / 'registry' / 'journal.jsonl'
        path.write_text(''.join(json.dumps(l, separators=(',', ':')) + '\n' for l in (begin, finish)))
        fresh = self.registry()
        fresh.change(Undo('house'), self.apply)
        self.assertEqual(self.blocks.read(P(0, 0)), AIR)

    # --- #704: plain-air clears own nothing but are still changes to undo ---------------------
    def test_undo_restores_earlier_owner_under_a_plain_air_clear(self):
        self.build('base', 'feature', {P(0, 0): STONE})
        self.build('house', 'feature', {P(0, 0): AIR, P(0, 0, 1): GLASS}, modifies=('base',))
        self.reg.change(Undo('house'), self.apply)
        self.assertEqual(self.blocks.read(P(0, 0)), STONE)
        self.assertEqual(self.blocks.read(P(0, 0, 1)), AIR)
        self.assertEqual(self.reg.owned([P(0, 0)]), {P(0, 0): ('base', STONE)})
        self.assertTrue(self.reg.reconcile([(0, 0)]).clean)

    def test_undo_restores_prior_block_cleared_with_plain_air(self):
        self.blocks.write(P(0, 0), DIRT)
        self.blocks.flush()
        self.build('house', 'feature', {P(0, 0): AIR, P(0, 0, 1): GLASS})
        self.reg.change(Undo('house'), self.apply)
        self.assertEqual(self.blocks.read(P(0, 0)), DIRT)
        self.assertEqual(self.blocks.read(P(0, 0, 1)), AIR)

    def test_undo_of_a_clear_only_build_restores_both_kinds(self):
        self.blocks.write(P(0, 0, 1), DIRT)
        self.blocks.flush()
        self.build('base', 'feature', {P(0, 0): STONE})
        self.build('strip', 'other', {P(0, 0): AIR, P(0, 0, 1): AIR}, modifies=('base',))
        self.reg.change(Undo('strip'), self.apply)
        self.assertEqual(self.blocks.read(P(0, 0)), STONE)
        self.assertEqual(self.blocks.read(P(0, 0, 1)), DIRT)

    def test_undo_skips_air_written_over_air(self):
        self.build('house', 'feature', {P(0, 0): AIR, P(0, 0, 1): GLASS})
        self.reg.change(Undo('house'), self.apply)
        self.assertEqual(self.applied[-1].cells, {P(0, 0, 1): AIR})

    def test_undo_leaves_a_later_clear_or_block_alone(self):
        self.blocks.write_many({P(0, 0): DIRT, P(0, 0, 1): DIRT})
        self.blocks.flush()
        self.build('a', 'feature', {P(0, 0): AIR, P(0, 0, 1): AIR})
        self.build('b', 'feature', {P(0, 0): AIR, P(0, 0, 1): GLASS})
        self.reg.change(Undo('a'), self.apply)
        self.assertEqual(self.blocks.read(P(0, 0)), AIR)
        self.assertEqual(self.blocks.read(P(0, 0, 1)), GLASS)

    def test_undo_restores_a_clear_once_the_later_clear_is_undone(self):
        self.blocks.write(P(0, 0), DIRT)
        self.blocks.flush()
        self.build('a', 'feature', {P(0, 0): AIR})
        self.build('b', 'feature', {P(0, 0): STONE})
        self.reg.change(Undo('b'), self.apply)
        self.assertEqual(self.blocks.read(P(0, 0)), AIR)              # a's clear stands again
        self.reg.change(Undo('a'), self.apply)
        self.assertEqual(self.blocks.read(P(0, 0)), DIRT)

    def test_undo_rebuild_that_cleared_an_earlier_block_restores_the_first_prior(self):
        self.blocks.write(P(0, 0), DIRT)
        self.blocks.flush()
        self.build('g', 'ground', {P(0, 0): STONE}, cell=(0, 0))
        self.build('g', 'ground', {P(0, 0): AIR}, cell=(0, 0), modifies=('g',))
        self.reg.change(Undo(((0, 0), 'ground')), self.apply)
        self.assertEqual(self.blocks.read(P(0, 0)), DIRT)

    def test_undo_keep_changed_leaves_a_hand_block_in_a_cleared_position(self):
        self.blocks.write_many({P(0, 0): DIRT, P(0, 0, 1): DIRT})
        self.blocks.flush()
        self.build('house', 'feature', {P(0, 0): AIR, P(0, 0, 1): AIR})
        self.blocks.write(P(0, 0), GLASS)
        self.blocks.flush()
        self.reg.change(Undo('house', keep_changed=True), self.apply)
        self.assertEqual(self.blocks.read(P(0, 0)), GLASS)
        self.assertEqual(self.blocks.read(P(0, 0, 1)), DIRT)
        self.assertEqual(self.applied[-1].kept, {P(0, 0)})

    # --- #711: a feature undo keeps hand blocks in cleared space without being asked ------------
    def test_feature_undo_keeps_a_hand_block_in_a_cleared_position(self):
        self.blocks.write_many({P(0, 0): DIRT, P(0, 0, 1): DIRT})
        self.blocks.flush()
        self.build('house', 'feature', {P(0, 0): AIR, P(0, 0, 1): AIR, P(0, 0, 2): STONE})
        self.blocks.write_many({P(0, 0): GLASS, P(0, 0, 2): GLASS})
        self.blocks.flush()
        self.reg.change(Undo('house'), self.apply)
        self.assertEqual(self.blocks.read(P(0, 0)), GLASS)            # hand block in cleared space
        self.assertEqual(self.blocks.read(P(0, 0, 1)), DIRT)          # untouched clear restored
        self.assertEqual(self.blocks.read(P(0, 0, 2)), AIR)           # placed block: as before #711
        self.assertEqual(self.applied[-1].kept, {P(0, 0)})
        self.assertEqual(self.lines()[-2]['meta']['kept'], [list(P(0, 0))])

    def test_feature_undo_does_not_count_an_already_restored_block(self):
        self.blocks.write(P(0, 0), DIRT)
        self.blocks.flush()
        self.build('house', 'feature', {P(0, 0): AIR})
        self.blocks.write(P(0, 0), DIRT)
        self.blocks.flush()
        self.reg.change(Undo('house'), self.apply)
        self.assertEqual(self.applied[-1].kept, frozenset())
        self.assertEqual(self.blocks.read(P(0, 0)), DIRT)

    def test_feature_undo_restores_over_what_physics_moved_into_cleared_space(self):
        arrivals = ('minecraft:water[level=1]', 'minecraft:water[level=8]', 'minecraft:water[level=0]',
                    'minecraft:lava[level=2]', 'minecraft:snow[layers=1]', 'minecraft:sand',
                    'minecraft:gravel', 'minecraft:red_concrete_powder', 'minecraft:fire')
        where = [P(0, 0, i) for i in range(len(arrivals))]
        solid = P(0, 0, len(arrivals))                                # a full block, not a layer
        self.blocks.write_many(dict.fromkeys([*where, solid], STONE))
        self.blocks.flush()
        self.build('house', 'feature', dict.fromkeys([*where, solid], AIR))
        self.blocks.write_many({**dict(zip(where, arrivals)), solid: 'minecraft:snow_block'})
        self.blocks.flush()
        self.reg.change(Undo('house'), self.apply)
        self.assertEqual({self.blocks.read(p) for p in where}, {STONE})
        self.assertEqual(self.applied[-1].kept, {solid})

    def test_feature_undo_refuses_before_journalling_when_cleared_space_is_unreadable(self):
        self.blocks.write(P(0, 0), DIRT)
        self.blocks.flush()
        self.build('house', 'feature', {P(0, 0): AIR})
        before = self.lines()
        with mock.patch.object(self.blocks, 'read_many', side_effect=lambda ps: dict.fromkeys(ps)):
            with self.assertRaisesRegex(Refused, 'cannot be read'):
                self.reg.change(Undo('house'), self.apply)
        self.assertEqual(self.lines(), before)
        self.reg.change(Undo('house'), self.apply)                     # still there to retry
        self.assertEqual(self.blocks.read(P(0, 0)), DIRT)

    def test_feature_undo_restore_cleared_restores_over_a_hand_block(self):
        self.blocks.write(P(0, 0), DIRT)
        self.blocks.flush()
        self.build('house', 'feature', {P(0, 0): AIR})
        self.blocks.write(P(0, 0), GLASS)
        self.blocks.flush()
        self.reg.change(Undo('house', restore_cleared=True), self.apply)
        self.assertEqual(self.blocks.read(P(0, 0)), DIRT)
        self.assertEqual(self.applied[-1].kept, frozenset())

    def test_preview_of_a_feature_undo_reads_no_blocks(self):
        self.blocks.write(P(0, 0), DIRT)
        self.blocks.flush()
        self.build('house', 'feature', {P(0, 0): AIR})
        with mock.patch.object(self.blocks, 'read_many', side_effect=AssertionError('read')):
            self.assertEqual(self.reg.preview_undo('house').cells, {P(0, 0): DIRT})

    def test_undo_removes_a_light_block_the_build_placed(self):
        # light cancels ownership like air, so it went unrestored the same way.
        light = 'minecraft:light[level=15]'
        self.build('house', 'feature', {P(0, 0): light})
        self.reg.change(Undo('house'), self.apply)
        self.assertEqual(self.blocks.read(P(0, 0)), AIR)

    def test_undo_without_prior_blob_restores_under_owner_of_a_clear(self):
        self.build('base', 'feature', {P(0, 0): STONE})
        self.build('house', 'feature', {P(0, 0): AIR, P(0, 0, 1): AIR}, modifies=('base',))
        lines = self.lines()
        for line in lines:
            line.pop('prior', None)
        path = self.root / 'registry' / 'journal.jsonl'
        path.write_text(''.join(json.dumps(l, separators=(',', ':')) + '\n' for l in lines))
        fresh = self.registry()
        fresh.change(Undo('house'), self.apply)
        self.assertEqual(self.applied[-1].cells, {P(0, 0): STONE})

    # --- #704: a prior snapshot may hold the block of a build that has been undone since ---------
    def _house_over_trees(self):
        leaf = 'minecraft:oak_leaves[persistent=true]'
        self.build('g', 'ground', {P(0, 0, 0, 63): STONE}, cell=(0, 0))
        self.build('t', 'trees', {P(0, 0): leaf, P(0, 0, 1): leaf}, cell=(0, 0))
        self.build('house', 'feature', {P(0, 0): AIR, P(0, 0, 1): STONE, P(0, 0, 2): STONE}, modifies=('t',))

    def test_undo_does_not_bring_back_trees_undone_before_the_feature(self):
        self._house_over_trees()
        self.reg.change(Undo(((0, 0), 'trees'), keep_changed=True), self.apply)
        self.reg.change(Undo('house'), self.apply)
        self.assertEqual(self.blocks.read(P(0, 0)), AIR)              # cleared by the house
        self.assertEqual(self.blocks.read(P(0, 0, 1)), AIR)           # overwritten by the house

    def test_undo_does_not_bring_back_trees_redone_before_the_feature_undo(self):
        self._house_over_trees()
        self.reg.change(Undo('t'), self.apply)
        self.build('t', 'trees', {P(0, 0, 3): 'minecraft:oak_log'}, cell=(0, 0))
        self.reg.change(Undo('house'), self.apply)
        self.assertEqual(self.blocks.read(P(0, 0)), AIR)
        self.assertEqual(self.blocks.read(P(0, 0, 1)), AIR)

    def test_undo_in_build_order_does_not_bring_back_the_first_build(self):
        self.build('a', 'feature', {P(0, 0): STONE, P(0, 0, 1): STONE})
        self.build('b', 'feature', {P(0, 0): AIR, P(0, 0, 1): GLASS}, modifies=('a',))
        self.reg.change(Undo('a'), self.apply)
        self.reg.change(Undo('b'), self.apply)
        self.assertEqual(self.blocks.read(P(0, 0)), AIR)
        self.assertEqual(self.blocks.read(P(0, 0, 1)), AIR)

    def test_undo_in_build_order_follows_the_chain_to_the_first_prior(self):
        self.blocks.write(P(0, 0), DIRT)
        self.blocks.flush()
        self.build('a', 'feature', {P(0, 0): STONE})
        self.build('b', 'feature', {P(0, 0): GLASS}, modifies=('a',))
        self.build('c', 'feature', {P(0, 0): AIR}, modifies=('a', 'b'))
        for name in ('a', 'b', 'c'):
            self.reg.change(Undo(name), self.apply)
        self.assertEqual(self.blocks.read(P(0, 0)), DIRT)

    def test_undo_unwinds_dirt_grass_swaps_to_the_undone_builds_recorded_prior(self):
        a, b, c = P(0, 0), P(0, 0, 1), P(0, 0, 2)
        coarse = 'minecraft:coarse_dirt'
        self.blocks.write_many({a: STONE, b: GREY, c: STONE})
        self.blocks.flush()
        self.build('a', 'feature', {a: GRASS, b: DIRT, c: GRASS})
        self.blocks.write_many({a: DIRT, b: GRASS, c: coarse})
        self.blocks.flush()
        self.build('b', 'feature', {a: GLASS, b: GLASS, c: GLASS}, modifies=('a',))
        self.reg.change(Undo('a'), self.apply)

        receipt = self.reg.change(Undo('b'), self.apply)

        self.assertEqual(self.applied[-1].unwound, {a, b})
        self.assertEqual(self.blocks.read_many([a, b, c]), {a: STONE, b: GREY, c: coarse})
        self.assertEqual((receipt.status, receipt.dirt_grass), ('landed', 2))

    def test_undo_keeps_a_prior_block_the_undone_build_did_not_put_there(self):
        self.build('a', 'feature', {P(0, 0): STONE})
        self.blocks.write(P(0, 0), GLASS)                             # by hand, after a
        self.blocks.flush()
        self.build('b', 'feature', {P(0, 0): AIR}, modifies=('a',))
        self.reg.change(Undo('a'), self.apply)
        self.reg.change(Undo('b'), self.apply)
        self.assertEqual(self.blocks.read(P(0, 0)), GLASS)

    def test_undo_keeps_a_prior_block_of_a_build_undone_before_the_snapshot(self):
        self.build('a', 'feature', {P(0, 0): STONE})
        self.reg.change(Undo('a'), self.apply)
        self.blocks.write(P(0, 0), STONE)                             # by hand, same block
        self.blocks.flush()
        self.build('b', 'feature', {P(0, 0): AIR})
        self.reg.change(Undo('b'), self.apply)
        self.assertEqual(self.blocks.read(P(0, 0)), STONE)

    def test_cells_at_returns_entry_blob(self):
        self.build('house', 'feature', {P(0, 0): STONE})
        seq = self.reg.entries(plan='house')[0].seq
        self.assertEqual(self.reg.cells_at(seq), {P(0, 0): STONE})
        self.assertIsNone(self.reg.cells_at(9999))

    def test_cell_pass_undo_of_rebuilt_layer_restores_world_before_first_build(self):
        # #138 / #133: no owner underneath — for any N, rebuilds then cell-pass undo
        # leave the world equal to the start (earliest targeted prior, not latest).
        from journal_testkit import setup_layer_rebuilds

        materials = (STONE, GREY, GLASS, DIRT, 'minecraft:cobblestone')
        for n in (1, 2, 3, 5):
            with self.subTest(n=n):
                journal = self.root / 'registry' / 'journal.jsonl'
                if journal.exists():
                    journal.write_text('')
                self.blocks = MemoryBlocks(default=AIR, strict_flush=True)
                self.applied = []
                self.reg = self.registry()
                origin = P(0, 0)

                def land(name, pass_, cells, *, cell=None, modifies=()):
                    return self.build(name, pass_, cells, cell=cell, modifies=modifies)

                info = setup_layer_rebuilds(
                    land, cell=(0, 0), origin=origin,
                    shapes=tuple(['same'] * n),
                    with_base=False, blocks=self.blocks,
                    start_block=DIRT, rebuild_blocks=materials[:n],
                )
                self.reg.change(Undo(((0, 0), 'ground')), self.apply)
                for pos, want in info['start'].items():
                    self.assertEqual(self.blocks.read(pos), want)
                self.assertEqual(self.blocks.read(P(0, 0, 1)), AIR)

    def test_cell_pass_undo_wider_rebuild_uses_each_position_earliest_prior(self):
        # Column only the second build touched must restore that build's prior, not
        # fall through to the first build's prior (which never covered it).
        far = P(0, 0, 2)
        self.blocks.write(P(0, 0), DIRT)
        self.blocks.write(far, GREY)
        self.blocks.flush()
        self.build('g', 'ground', {P(0, 0): STONE}, cell=(0, 0))
        self.build('g', 'ground', {P(0, 0): GLASS, far: GLASS}, cell=(0, 0), modifies=('g',))
        self.reg.change(Undo(((0, 0), 'ground')), self.apply)
        self.assertEqual(self.blocks.read(P(0, 0)), DIRT)
        self.assertEqual(self.blocks.read(far), GREY)


class TestGhosts(Base):
    def planner(self, cell, layer):
        tx, tz = cell
        if layer != 'ground':
            raise AssertionError(f'unexpected layer {layer!r}')
        return plan(tx, tz, GREY, y=60)

    def test_ghost_features_build_is_refused_and_ghost_ground_not_over_real(self):
        with self.assertRaises(Refused) as ctx:
            self.reg.change(Build('ghost_0_0_features', 'ghost-features', {P(0, 0, 0, 61): FEATURE_GREY}), self.apply)
        self.assertIn('withdrawn', str(ctx.exception))
        self.build('ground_0_0', 'ground', plan(0, 0, STONE, y=60), cell=(0, 0))
        with self.assertRaises(Refused):
            self.reg.change(Build('ghost_0_0_ground', 'ghost-ground', plan(0, 0, GREY, y=60), cell=(0, 0)), self.apply)

    def test_ghost_ground_then_real_ground_supersedes(self):
        # Ghost fills three columns at y=60 plus substrate below column 0; real ground writes only column 0.
        ghost = {P(0, 0, i, 60): GREY for i in range(3)}
        ghost[P(0, 0, 0, 58)] = GREY
        ghost[P(0, 0, 0, 59)] = GREY
        ghost[P(0, 0, 0, 61)] = GREY                   # above the eventual real top
        self.reg.change(Build('ghost_0_0_ground', 'ghost-ground', ghost, cell=(0, 0)), self.apply)
        self.assertEqual(self.reg.cell((0, 0)).ground, 'ghost')
        v = self.reg.cell((0, 0))
        self.assertEqual((v.ground, v.ghost.ground), ('ghost', True))
        self.build('ground_0_0', 'ground', {P(0, 0, 0, 60): STONE}, cell=(0, 0))
        v = self.reg.cell((0, 0))
        self.assertEqual((v.ground, v.ghost.ground), ('generated', False))
        self.assertEqual(self.reg.owned([P(0, 0, 0, 60)]), {P(0, 0, 0, 60): ('ground_0_0', STONE)})
        self.assertEqual(self.reg.owned([P(0, 0, 0, 61)]), {})        # above real top in written column: dropped
        self.assertEqual(self.reg.owned([P(0, 0, 0, 58)]), {P(0, 0, 0, 58): ('ghost_0_0_ground', GREY)})
        self.assertEqual(self.reg.owned([P(0, 0, 1, 60)]), {P(0, 0, 1, 60): ('ghost_0_0_ground', GREY)})
        self.assertEqual(self.reg.owned([P(0, 0, 2, 60)]), {P(0, 0, 2, 60): ('ghost_0_0_ground', GREY)})

    def test_undo_feature_restores_ghost_substrate_when_real_ground_is_elsewhere(self):
        # Cause of #123: feature over ghost, real ground only in other columns → undo must not write air.
        ghost = {
            P(0, 0, 0, 58): GREY, P(0, 0, 0, 59): GREY, P(0, 0, 0, 60): GREY,  # under the feature
            P(0, 0, 5, 60): GREY,                                               # elsewhere in the cell
        }
        self.reg.change(Build('ghost_0_0_ground', 'ghost-ground', ghost, cell=(0, 0)), self.apply)
        self.build('house', 'feature', {P(0, 0, 0, 60): GLASS, P(0, 0, 0, 61): GLASS})
        self.build('ground_0_0', 'ground', {P(0, 0, 5, 60): STONE}, cell=(0, 0))
        v = self.reg.cell((0, 0))
        self.assertEqual((v.ground, v.ghost.ground), ('generated', False))
        self.assertEqual(self.reg.owned([P(0, 0, 0, 58)]), {P(0, 0, 0, 58): ('ghost_0_0_ground', GREY)})
        self.assertEqual(self.reg.follow_ups(), ())                   # no re-queue of ghost ground
        self.assertTrue(self.reg.reconcile([(0, 0)]).clean)
        self.reg.change(Undo('house'), self.apply)
        self.assertEqual(self.blocks.read(P(0, 0, 0, 60)), GREY)      # ghost top restored, not air
        self.assertEqual(self.blocks.read(P(0, 0, 0, 61)), AIR)
        self.assertEqual(self.blocks.read(P(0, 0, 0, 58)), GREY)
        self.assertEqual(self.reg.owned([P(0, 0, 0, 60)]), {P(0, 0, 0, 60): ('ghost_0_0_ground', GREY)})

    def test_undo_feature_built_before_ghost_restores_ghost_height_not_a_pit(self):
        # Feature built while the cell had no ghost: the ghost plan later skips the feature's
        # columns (they were owned), so undo would fall to the prior (air) and dig a pit.
        ghost = {P(0, 0, 0, 58): GREY, P(0, 0, 0, 59): GREY, P(0, 0, 0, 60): GREY,
                 P(0, 0, 5, 60): GREY}
        reg = self.registry(ghosts=lambda cell, layer: dict(ghost))
        self.reg = reg
        reg.change(Build('house', 'feature', {P(0, 0, 0, 60): GLASS, P(0, 0, 0, 61): GLASS}), self.apply)
        reg.change(reg._ghost_build((0, 0), 'ground'), self.apply)         # skips the house's column
        self.assertEqual(reg.cell((0, 0)).ground, 'ghost')
        reg.change(Undo('house'), self.apply)
        self.assertEqual(self.blocks.read(P(0, 0, 0, 60)), GREY)
        self.assertEqual(self.blocks.read(P(0, 0, 0, 61)), AIR)

    def _house_before_ghost(self, ghost, state_before=None, **kw):
        """Feature over unghosted columns, then the cell's ghost; returns the registry."""
        reg = self.registry(ghosts=lambda cell, layer: dict(ghost), **kw)
        self.reg = reg
        if state_before:
            self.blocks.write(P(0, 0, 0, 59), state_before)
            self.blocks.flush()
        reg.change(Build('house', 'feature', {P(0, 0, 0, 60): GLASS, P(0, 0, 0, 59): GLASS}), self.apply)
        reg.change(reg._ghost_build((0, 0), 'ground'), self.apply)
        return reg

    def test_undo_ghost_fill_records_filled_positions_and_ignores_air_above(self):
        ghost = {P(0, 0, 0, 59): GREY, P(0, 0, 0, 60): GREY, P(0, 0, 5, 60): GREY}
        reg = self._house_before_ghost(ghost)
        reg.change(Undo('house'), self.apply)
        w = self.applied[-1]
        self.assertEqual(w.ghost_filled, {P(0, 0, 0, 59), P(0, 0, 0, 60)})
        self.assertEqual(self.blocks.read(P(0, 0, 0, 61)), AIR)

    def test_undo_ghost_fill_treats_cave_air_prior_as_air(self):
        ghost = {P(0, 0, 0, 59): GREY, P(0, 0, 0, 60): GREY, P(0, 0, 5, 60): GREY}
        reg = self._house_before_ghost(ghost, state_before='minecraft:cave_air')
        reg.change(Undo('house'), self.apply)
        self.assertEqual(self.blocks.read(P(0, 0, 0, 59)), GREY)

    def test_undo_ghost_fill_keeps_non_air_prior(self):
        ghost = {P(0, 0, 0, 59): GREY, P(0, 0, 0, 60): GREY, P(0, 0, 5, 60): GREY}
        reg = self._house_before_ghost(ghost, state_before=DIRT)
        reg.change(Undo('house'), self.apply)
        self.assertEqual(self.blocks.read(P(0, 0, 0, 59)), DIRT)
        self.assertEqual(self.blocks.read(P(0, 0, 0, 60)), GREY)

    def test_undo_ghost_fill_legacy_begin_without_prior(self):
        ghost = {P(0, 0, 0, 59): GREY, P(0, 0, 0, 60): GREY, P(0, 0, 5, 60): GREY}
        self._house_before_ghost(ghost)
        path = self.root / 'registry' / 'journal.jsonl'
        lines = self.lines()
        for l in lines:
            l.pop('prior', None)
        path.write_text(''.join(json.dumps(l, separators=(',', ':')) + '\n' for l in lines))
        fresh = self.registry(ghosts=lambda cell, layer: dict(ghost))
        fresh.change(Undo('house'), self.apply)
        self.assertEqual(self.blocks.read(P(0, 0, 0, 60)), GREY)

    def test_undo_without_ghost_planner_result_stays_air(self):
        reg = self.registry(ghosts=lambda cell, layer: None)
        self.reg = reg
        reg.change(Build('ghost_0_0_ground', 'ghost-ground', {P(0, 0, 5, 60): GREY}, cell=(0, 0)), self.apply)
        reg.change(Build('house', 'feature', {P(0, 0, 0, 60): GLASS}), self.apply)
        reg.change(Undo('house'), self.apply)
        self.assertEqual(self.blocks.read(P(0, 0, 0, 60)), AIR)
        self.assertEqual(self.applied[-1].ghost_filled, frozenset())

    def test_undo_in_real_ground_cell_does_not_ghost_fill(self):
        ghost = {P(0, 0, 0, 60): GREY}
        reg = self.registry(ghosts=lambda cell, layer: dict(ghost))
        self.reg = reg
        self.build('ground_0_0', 'ground', {P(0, 0, 5, 60): STONE}, cell=(0, 0))
        self.build('house', 'feature', {P(0, 0, 0, 60): GLASS})
        reg.change(Undo('house'), self.apply)
        self.assertEqual(self.blocks.read(P(0, 0, 0, 60)), AIR)

    def test_undo_feature_spanning_two_cells_fills_only_the_ghosted_one(self):
        ghost = {P(0, 0, 0, 60): GREY, P(0, 0, 5, 60): GREY}
        reg = self.registry(ghosts=lambda cell, layer: dict(ghost) if cell == (0, 0) else None)
        self.reg = reg
        reg.change(Build('house', 'feature', {P(0, 0, 0, 60): GLASS, P(1, 0, 0, 60): GLASS}), self.apply)
        reg.change(reg._ghost_build((0, 0), 'ground'), self.apply)
        reg.change(Undo('house'), self.apply)
        self.assertEqual(self.blocks.read(P(0, 0, 0, 60)), GREY)
        self.assertEqual(self.blocks.read(P(1, 0, 0, 60)), AIR)

    def test_undoing_a_ghost_plan_erases_it(self):
        ghost = {P(0, 0, 0, 60): GREY}
        reg = self.registry(ghosts=lambda cell, layer: dict(ghost))
        self.reg = reg
        reg.change(Build('ghost_0_0_ground', 'ghost-ground', dict(ghost), cell=(0, 0)), self.apply)
        reg.change(Undo('ghost_0_0_ground'), self.apply)
        self.assertEqual(self.blocks.read(P(0, 0, 0, 60)), AIR)

    def test_real_feature_does_not_queue_ghost_feature_strips(self):
        self.reg.change(Build('ghost_0_0_ground', 'ghost-ground', plan(0, 0, GREY, y=60), cell=(0, 0)), self.apply)
        rec = self.build('house', 'feature', {P(0, 0, 0, 61): GLASS, P(0, 0, 0, 62): GLASS})
        self.assertEqual([b.plan for b in rec.follow_ups if 'strip' in b.plan], [])
        self.assertEqual(self.reg.follow_ups(), ())

    def test_frontier_is_ring_two_around_cells_with_real_work(self):
        self.assertEqual(self.reg.frontier(), frozenset())
        self.build('ground_3_3', 'ground', plan(3, 3, STONE, y=60), cell=(3, 3))
        ring = self.reg.frontier()
        self.assertEqual(self.reg.seeds(), [(3, 3)])
        self.assertEqual(len(ring), 25)
        self.assertIn((1, 1), ring)
        self.assertIn((5, 5), ring)
        self.assertNotIn((6, 3), ring)
        self.assertEqual(len(self.reg.frontier(ring=1)), 9)
        self.assertEqual(self.reg.follow_ups(), ())                   # no planner: nothing to ensure

    def test_ensure_plants_ghost_ground_across_the_frontier(self):
        reg = self.registry(ghosts=self.planner)
        rec = reg.change(Build('ground_0_0', 'ground', plan(0, 0, STONE, y=60), cell=(0, 0)), self.apply)
        self.assertEqual({b.plan for b in rec.follow_ups}, {f'ghost_{x}_{z if z >= 0 else "m" + str(-z)}_ground'
                                                            for x in range(-2, 3) for z in range(-2, 3)
                                                            if (x, z) != (0, 0)})
        done = reg.ensure(self.apply)
        self.assertEqual({r.status for r in done}, {'landed'})
        self.assertEqual(reg.cell((2, 2)).ground, 'ghost')
        self.assertEqual(reg.cell((0, 0)).ground, 'generated')
        self.assertFalse(reg.cell((0, 0)).ghost.ground)
        self.assertEqual(reg.ensure(self.apply), [])                  # idempotent
        self.assertEqual(self.blocks.read(P(-2, -2, 0, 60)), GREY)
        # a cell that already has ghost ground is not re-listed
        self.assertNotIn((2, 2), [c for c, _ in reg._ghost_needs()])

    def test_ensure_announces_ghost_generation_once_across_rounds(self):
        reg = self.registry(ghosts=self.planner)
        reg.change(Build('ground_0_0', 'ground', plan(0, 0, STONE, y=60), cell=(0, 0)), self.apply)
        err = io.StringIO()
        with mock.patch('sys.stderr', err):
            reg.ensure(self.apply)
        lines = err.getvalue().splitlines()
        self.assertEqual(len(lines), 1)
        self.assertIn('generating 24 ghost cells', lines[0])
        self.assertIn('will take a while', lines[0])
        err = io.StringIO()
        with mock.patch('sys.stderr', err):
            reg.ensure(self.apply)                                # nothing pending: silent
        self.assertEqual(err.getvalue(), '')

    def test_announce_ghost_generation_wording(self):
        from cell_journal import announce_ghost_generation
        for n, want in ((0, ''), (1, 'generating 1 ghost cell '), (2, 'generating 2 ghost cells ')):
            err = io.StringIO()
            with mock.patch('sys.stderr', err):
                announce_ghost_generation(n)
            self.assertIn(want, err.getvalue())

    def test_change_cascade_applies_follow_ups_and_ghost_never_covers_real_blocks(self):
        reg = self.registry(ghosts=self.planner)
        rec = reg.change(Build('ground_0_0', 'ground', plan(0, 0, STONE, y=60), cell=(0, 0)), self.apply,
                         cascade=True)
        self.assertGreater(len(rec.followed), 20)
        self.assertEqual(reg.follow_ups(), ())
        self.assertEqual(reg.cell((-1, 0)).ground, 'ghost')

    def test_empty_planner_result_is_a_landed_no_op_and_none_is_unfixable(self):
        reg = self.registry(ghosts=lambda c, l: {} if c == (0, 0) else None, ring=0)
        self.build('ground_0_0', 'ground', plan(0, 0, STONE, y=60), cell=(0, 0), reg=reg)
        reg.ensure(self.apply)
        # seed cell already has real ground; ring 0 frontier is only the seed → nothing to ghost
        self.assertEqual(reg.cell((0, 0)).ground, 'generated')
        self.assertEqual(reg.follow_ups(), ())


class TestReconcile(Base):
    def landed(self):
        self.build('house', 'feature', {P(0, 0, 0): STONE, P(0, 0, 1): STONE, P(0, 0, 2): STONE})

    def test_clean_world_has_no_drift(self):
        self.landed()
        self.assertEqual(len(self.reg.reconcile()), 0)
        self.assertTrue(self.reg.reconcile().clean)

    def test_detects_missing_and_foreign(self):
        self.landed()
        self.blocks.write(P(0, 0, 0), AIR)
        self.blocks.write(P(0, 0, 1), DIRT)
        drift = self.reg.reconcile()
        self.assertEqual({i.kind: i.count for i in drift}, {'missing': 1, 'foreign': 1})
        self.assertEqual(drift.by_kind('missing')[0].plans, ('house',))
        self.assertEqual(drift.by_kind('foreign')[0].sample, {'1,64,0': [STONE, DIRT]})
        self.assertFalse(drift.clean)
        self.assertEqual(self.applied[-1].plan, 'house')              # report only: no re-write happened
        self.assertEqual(len(self.applied), 1)

    def test_scope_limits_the_findings(self):
        self.landed()
        self.blocks.write(P(0, 0, 0), AIR)
        self.assertEqual(len(self.reg.reconcile([(7, 7)])), 0)
        self.assertEqual(len(self.reg.reconcile([(0, 0)])), 1)

    def test_fix_recommits_recorded_plan_from_current_owner(self):
        self.landed()
        self.build('patch', 'feature', {P(0, 0, 2): GLASS}, modifies=('house',))
        self.blocks.write(P(0, 0, 0), AIR)
        self.blocks.write(P(0, 0, 2), DIRT)
        drift = self.reg.reconcile(fix=True, apply=self.apply)
        self.assertTrue(drift.clean)
        self.assertEqual(self.blocks.read(P(0, 0, 0)), STONE)
        self.assertEqual(self.blocks.read(P(0, 0, 2)), GLASS)          # the later owner's state, not house's
        self.assertEqual(len(self.reg.reconcile()), 0)
        self.assertIn('repair', [l['op'] for l in self.lines()])

    def test_fix_needs_an_apply_callable(self):
        with self.assertRaises(Refused):
            self.reg.reconcile(fix=True)

    def test_in_flight_entry_with_blocks_already_written_lands_without_rewriting(self):
        t = self.reg.begin(Build('house', 'feature', plan(0, 0, STONE)))
        self.blocks.write_many(t.writes.cells)                         # crash after the fills, before finish
        before = len(self.applied)
        drift = self.reg.reconcile(fix=True, apply=self.apply)
        self.assertEqual([(i.kind, i.fixed) for i in drift], [('in-flight', True)])
        self.assertEqual(len(self.applied), before)
        self.assertEqual(self.reg.cell((0, 0)).features[0].status, 'built')
        self.assertEqual(self.reg.cell((0, 0)).in_flight, ())

    def test_in_flight_with_attachments_rewrites_even_when_blocks_match(self):
        sign = (P(0, 0, 0, 65), ['Hi', '', '', ''], 'black', False)
        t = self.reg.begin(Build('house', 'feature', plan(0, 0, STONE), signs=(sign,)))
        self.blocks.write_many(t.writes.cells)
        self.blocks.flush()
        before = len(self.applied)
        drift = self.reg.reconcile(fix=True, apply=self.apply)
        self.assertTrue(drift.clean)
        self.assertEqual(len(self.applied), before + 1)
        self.assertEqual(self.applied[-1].signs, (sign,))

    def test_in_flight_entry_with_blocks_missing_is_recommitted(self):
        with self.assertRaises(RuntimeError):
            self.reg.change(Build('house', 'feature', plan(0, 0, STONE)), lambda w: _raise())
        self.assertEqual(self.reg.reconcile().by_kind('in-flight')[0].count, 3)
        self.assertEqual(self.blocks.read(P(0, 0)), AIR)
        drift = self.reg.reconcile(fix=True, apply=self.apply)
        self.assertTrue(drift.clean)
        self.assertEqual(self.blocks.read(P(0, 0)), STONE)
        self.build('next', 'feature', plan(0, 0, GLASS, y=70))         # the cell accepts work again

    def test_strict_mismatch_entry_is_fixed_by_reconcile(self):
        with self.assertRaises(Mismatch):
            self.reg.change(Build('ground_0_0', 'ground', plan(0, 0, STONE), strict=True, cell=(0, 0)),
                            lambda w: self.blocks.write(P(0, 0), STONE))
        drift = self.reg.reconcile(fix=True, apply=self.apply)
        self.assertTrue(drift.clean)
        self.assertEqual(self.reg.cell((0, 0)).ground, 'generated')

    def test_mismatched_entry_is_upgraded_once_blocks_read_back(self):
        rec = self.reg.change(Build('house', 'feature', plan(0, 0, STONE)), lambda w: None)
        self.assertEqual(rec.status, 'mismatched')
        drift = self.reg.reconcile(fix=True, apply=self.apply)
        self.assertEqual(drift.upgraded, 1)
        self.assertEqual(self.reg.cell((0, 0)).features[0].status, 'built')

    def test_fix_reads_back_a_mismatched_clear_that_owns_no_positions(self):
        self.blocks.write_many(plan(0, 0, STONE))                    # standing blocks the clear misses
        self.blocks.flush()
        rec = self.reg.change(Build('clearing', 'feature', plan(0, 0, AIR)), lambda w: None)
        self.assertEqual((rec.status, self.reg.owned_count(rec.seq)), ('mismatched', 0))
        for fix in (False, True, True):
            drift = self.reg.reconcile(fix=fix, apply=self.apply)
            self.assertEqual([(i.kind, i.seq, i.count, i.fixed) for i in drift],
                             [('mismatched', rec.seq, 3, False)])
            self.assertEqual(drift.upgraded, 0)
        self.assertEqual(self.reg.cell((0, 0)).features[0].status, 'in-progress')
        self.blocks.write_many(plan(0, 0, AIR))
        self.blocks.flush()
        self.assertEqual([(i.kind, i.count) for i in self.reg.reconcile()], [('mismatched', 0)])
        drift = self.reg.reconcile(fix=True, apply=self.apply)
        self.assertEqual((list(drift), drift.cleared), ([], (('clearing', rec.seq),)))
        self.assertEqual(self.reg.cell((0, 0)).features[0].status, 'built')

    def half_cleared(self) -> tuple[int, dict]:
        """A build that places one block and clears two, finished mismatched with nothing written."""
        self.blocks.write_many(plan(0, 0, DIRT))                     # standing blocks to clear
        self.blocks.flush()
        cells = {**plan(0, 0, AIR), P(0, 0): STONE}
        rec = self.reg.change(Build('house', 'feature', cells), lambda w: None)
        self.assertEqual(rec.status, 'mismatched')
        return rec.seq, cells

    def put(self, i: int, state: str) -> None:
        self.blocks.write(P(0, 0, i), state)
        self.blocks.flush()

    def test_fix_reads_the_cleared_positions_of_a_mismatch_that_also_owns_some(self):
        seq, cells = self.half_cleared()
        drift = self.reg.reconcile(fix=True, apply=self.apply)       # re-writes the owned block only
        self.assertEqual([(i.kind, i.count, i.fixed) for i in drift.by_kind('mismatched')],
                         [('mismatched', 2, False)])
        self.assertEqual((drift.upgraded, self.reg.cell((0, 0)).features[0].status), (0, 'in-progress'))
        self.build('house', 'feature', cells)                        # the way out: a redo clears them
        self.assertEqual(self.reg.reconcile(fix=True, apply=self.apply).cleared, (('house', seq),))
        self.assertEqual(self.reg.cell((0, 0)).features[0].status, 'built')

    def test_fix_accepts_fluid_in_cleared_space(self):
        seq, _cells = self.half_cleared()
        self.put(0, STONE)
        self.put(1, 'minecraft:water[level=3]')
        self.put(2, 'minecraft:lava[level=0]')
        self.assertEqual([(i.count, i.fluids) for i in self.reg.reconcile().by_kind('mismatched')], [(0, 2)])
        drift = self.reg.reconcile(fix=True, apply=self.apply)
        self.assertEqual((drift.cleared, drift.fluids), ((('house', seq),), 2))

    def test_a_redo_whose_cleared_source_refills_can_still_be_landed(self):
        for fluid in ('minecraft:water[level=0]', 'minecraft:lava[level=0]'):
            for owned in (True, False):
                with self.subTest(fluid=fluid, owned=owned):
                    refill = {P(0, 0, 1): fluid}
                    cells = {P(0, 0, 1): AIR, **({P(0, 0): STONE} if owned else {})}
                    self.blocks.write_many(refill)                   # the source stands before the clear
                    self.blocks.flush()

                    def apply(w):
                        self.apply(w)
                        self.blocks.write_many(refill)               # and re-forms after it

                    for _ in range(2):                               # build, then the printed redo
                        rec = self.reg.change(Build('house', 'feature', cells), apply)
                        self.assertEqual(rec.status, 'mismatched')
                        drift = self.reg.reconcile(fix=True, apply=apply)
                        self.assertEqual((list(drift), drift.cleared), ([], (('house', rec.seq),)))
                        self.reg.change(Undo('house'), self.apply)

    def test_fix_lands_a_mismatch_another_plan_built_over_its_failed_clears(self):
        seq, cells = self.half_cleared()
        self.build('shed', 'feature', {p: GLASS for p, s in cells.items() if s == AIR}, modifies=('house',))
        self.assertEqual(self.reg.reconcile(fix=True, apply=self.apply).cleared, (('house', seq),))

    def test_fix_reads_an_older_build_of_a_rebuilt_plan_on_its_owned_blocks_only(self):
        seq, _cells = self.half_cleared()
        self.build('house', 'feature', {P(0, 0, 5): STONE})           # redesigned: the clears are dropped
        self.assertIn(('house', seq), self.reg.reconcile(fix=True, apply=self.apply).cleared)

    def test_fix_lands_an_older_build_that_owns_nothing_over_dropped_clears(self):
        seq, _cells = self.half_cleared()
        self.build('house', 'feature', {P(0, 0): STONE})              # takes all the old build owned
        self.assertEqual(self.reg.reconcile(fix=True, apply=self.apply).cleared, (('house', seq),))

    def test_fix_lands_a_mismatched_build_another_plan_wholly_superseded(self):
        rec = self.reg.change(Build('house', 'feature', plan(0, 0, STONE)), lambda w: None)
        self.build('shed', 'feature', plan(0, 0, GLASS), modifies=('house',))
        drift = self.reg.reconcile(fix=True, apply=self.apply)
        self.assertEqual((list(drift), drift.cleared), ([], (('house', rec.seq),)))
        self.assertEqual([(f.id, f.status) for f in self.reg.cell((0, 0)).features],
                         [('house', 'built'), ('shed', 'built')])

    def test_superseded_mismatch_does_not_leave_an_identical_rebuild_stale(self):
        from cell_readiness import stale_ground
        rec = self.reg.change(Build('house', 'feature', plan(0, 0, STONE)), lambda w: None)
        self.build('house', 'feature', plan(0, 0, STONE))            # rebuilt without an undo
        self.assertEqual(self.reg.reconcile(fix=True, apply=self.apply).cleared, (('house', rec.seq),))
        self.build('ground_0_0', 'ground', plan(0, 0, DIRT, y=60), cell=(0, 0))
        self.build('house', 'feature', plan(0, 0, STONE))
        self.assertEqual(self.reg.cell((0, 0)).features[0].status, 'built')
        self.assertIsNone(stale_ground(self.reg, (0, 0)))

    def test_feature_with_game_reshaped_stair_reaches_built(self):
        # pitched roof plans outer_left; game stores straight — same_state must ignore shape (#161)
        planned = 'minecraft:oak_stairs[facing=east,half=bottom,shape=outer_left]'
        reshaped = 'minecraft:oak_stairs[facing=east,half=bottom,shape=straight]'

        def place_reshaped(w):
            self.blocks.write_many({p: reshaped for p in w.cells})

        rec = self.reg.change(Build('roof', 'feature', {P(0, 0): planned}), place_reshaped)
        self.assertEqual(rec.status, 'landed')
        self.assertEqual(self.reg.cell((0, 0)).features[0].status, 'built')
        self.assertTrue(self.reg.reconcile().clean)

    def test_ghost_missing_reported_with_a_planner_and_fixed(self):
        reg = self.registry(ghosts=lambda c, l: plan(*c, GREY, y=60) if l == 'ground' else {}, ring=1)
        self.build('ground_0_0', 'ground', plan(0, 0, STONE, y=60), cell=(0, 0), reg=reg)
        drift = reg.reconcile()
        self.assertEqual(len(drift.by_kind('ghost-missing')), 8)       # 8 ring cells lack ghost ground
        fixed = reg.reconcile(fix=True, apply=self.apply)
        self.assertTrue(fixed.clean)
        self.assertEqual(len(reg.reconcile()), 0)
        self.assertEqual(len(self.registry(ring=1).reconcile()), 0)    # without a planner nothing is claimed missing



class TestCutOverAdditions(Base):
    """Interface added for the site_kit cut-over (task 42)."""

    def test_meta_is_journalled_and_listed_by_entries(self):
        self.build('house', 'feature', plan(0, 0, STONE), meta={'structure': {'name': 's'}})
        (e,) = self.reg.entries(plan='house')
        self.assertEqual((e.kind, e.status, e.meta, e.n),
                         ('build', 'landed', {'structure': {'name': 's'}, 'covered_features': {}}, 3))
        self.assertEqual(self.reg.entries(cells=[(5, 5)]), ())

    def test_ticket_reopens_an_in_flight_entry_and_finishes_it(self):
        def boom(_w):
            raise RuntimeError('mcp died')
        with self.assertRaises(RuntimeError):
            self.reg.change(Build('house', 'feature', plan(0, 0, STONE)), boom)
        reg = self.registry()
        (e,) = reg.entries()
        t = reg.ticket(e.seq)
        self.assertEqual(dict(t.writes.cells), plan(0, 0, STONE))
        self.blocks.write_many(t.writes.cells)
        self.blocks.flush()
        self.assertEqual(t.finish(self.blocks.read_many(t.writes.cells)).status, 'landed')
        with self.assertRaises(Refused):
            reg.ticket(e.seq)

    def test_abandon_voids_an_in_flight_entry(self):
        self.build('house', 'feature', plan(0, 0, STONE))
        ticket = self.reg.begin(Build('house', 'feature', plan(0, 0, GLASS)))
        ticket.abandon('rolled back')
        self.assertEqual([x.status for x in self.reg.entries()], ['landed', 'abandoned'])
        self.assertEqual(self.reg.cell((0, 0)).features[0].status, 'built')     # the earlier version stands
        self.assertEqual(set(self.reg.owned(plan(0, 0, STONE)).values()), {('house', STONE)})
        self.assertEqual(self.registry().view(), self.reg.view())               # cold fold agrees
        with self.assertRaises(Refused):
            ticket.abandon()

    def test_owned_real_only_and_whole_cell_owners(self):
        self.build('ghost_0_0_ground', 'ghost-ground', plan(0, 0, GREY, y=60), cell=(0, 0))
        self.build('wall', 'feature', plan(0, 0, STONE, n=1))
        everything = self.reg.owners([(0, 0)])
        self.assertEqual(len(everything), 4)
        self.assertEqual(set(self.reg.owners([(0, 0)], real_only=True)), {P(0, 0)})
        self.assertEqual(self.reg.owned(plan(0, 0, GREY, y=60), real_only=True), {})
        self.assertEqual(set(self.reg.owners([(0, 0)], exclude={'wall'})), set(plan(0, 0, GREY, y=60)))

    def test_recorded_and_touched_follow_the_latest_live_entry(self):
        self.build('house', 'feature', plan(0, 0, STONE, n=1))
        self.build('house', 'feature', plan(0, 0, STONE, n=2))
        self.build('ghost_1_0_ground', 'ghost-ground', plan(1, 0, GREY), cell=(1, 0))
        self.assertEqual(self.reg.recorded('house'), plan(0, 0, STONE, n=2))
        self.assertIsNone(self.reg.recorded('nope'))
        self.assertEqual(self.reg.touched(), {'house': {(0, 0), (1, 0)}})
        self.reg.change(Undo('house'), self.apply)
        self.assertIsNone(self.reg.recorded('house'))

    def test_touched_reads_columns_without_expanding_blocks(self):
        """#745: the runs of a blob already name its columns; blocks are not expanded to find them."""
        tall = {(x, y, 0): STONE for x in (0, 1) for y in (60, 61, 63)}
        self.build('tower', 'feature', tall)
        with mock.patch('cell_journal._decode_runs', side_effect=AssertionError('expanded')):
            self.assertEqual(self.registry().touched(), {'tower': {(0, 0), (1, 0)}})
        key = self.reg._entries[self.reg.entries(plan='tower')[0].seq].blob
        for path in (self.root / 'registry' / 'blobs').glob(f'{key}*'):
            path.write_bytes(b'broken')
        with self.assertRaises(JournalError):
            self.registry().touched()

    def test_other_pass_owns_blocks_without_progress(self):
        self.real_cell()
        self.build('cell_marker_0_0', 'other', plan(0, 0, 'minecraft:black_wool', y=90))
        v = self.reg.cell((0, 0))
        self.assertTrue(v.done)
        self.assertEqual(v.features, ())
        self.assertEqual(set(self.reg.owned(plan(0, 0, 'minecraft:black_wool', y=90)).values()),
                         {('cell_marker_0_0', 'minecraft:black_wool')})

    def test_open_issue_note_does_not_block_done(self):
        """#121: journal issue/close notes are historical; they do not block DONE."""
        self.real_cell()
        self.reg.change(Note((0, 0), 'issue', 'roof wrong', ref='I-001'))
        v = self.reg.cell((0, 0))
        self.assertTrue(v.done)
        self.assertNotIn('issue I-001', v.left)
        self.reg.change(Note((0, 0), 'close', ref='I-001'))
        self.assertTrue(self.reg.cell((0, 0)).done)


class TestRevive(Base):
    """Recover that restores a pre-undo world must clear journal undone (#53)."""

    def test_revive_clears_undone_and_cancels_the_undo(self):
        self.build('house', 'feature', plan(0, 0, STONE))
        self.reg.change(Undo('house'), self.apply)
        (build, undo) = self.reg.entries()
        self.assertTrue(build.undone)
        self.reg.revive(undo.targets, undo_seq=undo.seq)
        fresh = self.registry()
        (build2, undo2) = fresh.entries()
        self.assertFalse(build2.undone)
        self.assertTrue(undo2.undone)
        self.assertEqual(fresh.cell((0, 0)).features[0].status, 'built')


class TestAttachments(Base):
    """Signs and entities ride on the journal so reconcile/recover can rewrite them (#52)."""

    SIGN = (P(0, 0, 0, 65), ['Hi', '', '', ''], 'black', False)
    ENTITY = ('minecraft:armor_stand', P(0, 0, 1, 65), '{Invisible:1b}')

    def test_begin_journals_signs_and_entities_onto_writes(self):
        ticket = self.reg.begin(Build(
            'house', 'feature', plan(0, 0, STONE),
            signs=(self.SIGN,), entities=(self.ENTITY,)))
        self.assertEqual(ticket.writes.signs, (self.SIGN,))
        self.assertEqual(ticket.writes.entities, (self.ENTITY,))
        begin = self.lines()[0]
        self.assertEqual(begin['signs'], [[list(self.SIGN[0]), self.SIGN[1], 'black', False]])
        self.assertEqual(begin['entities'], [[self.ENTITY[0], list(self.ENTITY[1]), self.ENTITY[2]]])

    def test_payload_plan_attachments_are_picked_up(self):
        sign, entity = self.SIGN, self.ENTITY

        class FakePlan:
            signs = [sign]
            entities = [entity]

        ticket = self.reg.begin(Build(
            'house', 'feature', plan(0, 0, STONE), payload=FakePlan()))
        self.assertEqual(ticket.writes.signs, (self.SIGN,))
        self.assertEqual(ticket.writes.entities, (self.ENTITY,))

    def test_ticket_and_reconcile_fix_replay_attachments(self):
        def boom(_w):
            raise RuntimeError('mcp died')

        with self.assertRaises(RuntimeError):
            self.reg.change(
                Build('house', 'feature', plan(0, 0, STONE),
                      signs=(self.SIGN,), entities=(self.ENTITY,)),
                boom)
        fresh = self.registry()
        t = fresh.ticket(fresh.entries()[0].seq)
        self.assertEqual(t.writes.signs, (self.SIGN,))
        self.assertEqual(t.writes.entities, (self.ENTITY,))
        # in-flight fix with missing blocks rewrites the full plan (signs + entities)
        before = len(self.applied)
        drift = fresh.reconcile(fix=True, apply=self.apply)
        self.assertTrue(drift.clean)
        self.assertEqual(self.applied[before].signs, (self.SIGN,))
        self.assertEqual(self.applied[before].entities, (self.ENTITY,))
        # partial cell repair keeps signs but skips entities (avoid re-summon duplicates)
        self.blocks.write(P(0, 0), AIR)
        self.blocks.flush()
        before = len(self.applied)
        drift = fresh.reconcile(fix=True, apply=self.apply)
        self.assertTrue(drift.clean)
        self.assertEqual(self.applied[before].signs, (self.SIGN,))
        self.assertEqual(self.applied[before].entities, ())

class TestBlobStorage(Base):
    """Plan blobs are stored compressed; legacy uncompressed ``.json`` blobs still load."""

    def blob_files(self):
        return sorted((self.root / 'registry' / 'blobs').iterdir())

    def test_blob_is_compressed_and_round_trips(self):
        self.build('ground_0_0', 'ground', plan(0, 0, STONE, y=60), cell=(0, 0))
        blobs = self.blob_files()
        self.assertGreaterEqual(len(blobs), 1)                        # plan blob (+ optional prior)
        self.assertTrue(all(b.suffix in ('.zst', '.gz') for b in blobs))
        fresh = self.registry()
        self.assertEqual(fresh.recorded('ground_0_0'), plan(0, 0, STONE, y=60))

    def test_legacy_plain_json_blob_referenced_by_old_key_still_loads(self):
        self.build('ground_0_0', 'ground', plan(0, 0, STONE, y=60), cell=(0, 0))
        begin = next(l for l in self.lines() if l.get('op') == 'begin' and l.get('plan') == 'ground_0_0')
        new_key = begin['blob']
        old_key = 'a' * 32
        for p in self.blob_files():
            if p.name.startswith(new_key):
                p.unlink()
        v1 = {f'{x},{y},{z}': st for (x, y, z), st in plan(0, 0, STONE, y=60).items()}
        (self.root / 'registry' / 'blobs' / f'{old_key}.json').write_text(json.dumps(v1))
        journal = self.root / 'registry' / 'journal.jsonl'
        journal.write_text(journal.read_text().replace(new_key, old_key))
        fresh = self.registry()
        self.assertEqual(fresh.recorded('ground_0_0'), plan(0, 0, STONE, y=60))

    def test_storing_the_same_plan_twice_keeps_one_blob(self):
        cells = plan(0, 0, STONE, y=60)
        self.assertEqual(self.reg._store_blob(cells), self.reg._store_blob(dict(cells)))
        self.assertEqual(len(self.blob_files()), 1)

    def test_gzip_is_written_and_read_when_zstd_is_unavailable(self):
        with mock.patch('cell_journal._zstd', None):
            key = self.reg._store_blob(plan(0, 0, STONE, y=60))
            (blob,) = self.blob_files()
            self.assertEqual(blob.name, f'{key}.json.gz')
            self.assertEqual(self.registry()._blob(key), plan(0, 0, STONE, y=60))

    def test_zst_blob_without_zstd_is_a_clear_journal_error(self):
        key = self.reg._store_blob(plan(0, 0, STONE, y=60))
        if not any(p.suffix == '.zst' for p in self.blob_files()):
            self.skipTest('this Python writes gzip, not zstd')
        with mock.patch('cell_journal._zstd', None):
            with self.assertRaisesRegex(JournalError, r'needs Python 3\.14'):
                self.registry()._blob(key)

    def corrupt(self, key, suffix, data):
        blobs = self.root / 'registry' / 'blobs'
        blobs.mkdir(parents=True, exist_ok=True)
        for p in blobs.iterdir():
            p.unlink()
        (blobs / f'{key}.json{suffix}').write_bytes(data)
        return self.registry()

    def test_corrupt_or_truncated_blobs_raise_journal_error(self):
        import gzip
        good = gzip.compress(b'{"rle":[[0,0,1,2,"minecraft:stone"]]}')
        cases = [('.gz', b'not gzip at all'), ('.gz', good[:-6]), ('.zst', b'not zstd at all'),
                 ('', b'{"rle": [[1, 2'), ('', b'{"rle": [[0, 0, 1]]}'), ('', b'{"rle": 5}'),
                 ('', b'[1, 2]'), ('', b'{"1,2": "x"}')]
        for suffix, data in cases:
            with self.subTest(suffix=suffix, data=data[:24]):
                reg = self.corrupt('b' * 32, suffix, data)
                with self.assertRaises(JournalError):
                    reg._blob('b' * 32)

    def test_empty_plan_blob_round_trips(self):
        key = self.reg._store_blob({})
        self.assertEqual(self.registry()._blob(key), {})

    def test_column_runs_round_trip_with_gaps_mixed_states_and_negatives(self):
        from cell_journal import _decode_runs, _encode_runs
        cells = {(-3, 5, -7): STONE, (-3, 6, -7): STONE, (-3, 8, -7): STONE,
                 (-3, 9, -7): 'minecraft:dirt', (4, 5, -7): STONE, (-3, 5, 2): STONE}
        runs = _encode_runs(cells)
        self.assertEqual(len(runs), 5)  # y5-6 merge; gap at y7, state change at y9, two more columns
        self.assertEqual(_decode_runs(runs), cells)
        self.assertEqual(_encode_runs({}), [])


class TestCellPlan(Base):
    """#128: cell plan keeps features after undo; houses stay until built or dismissed."""

    def test_undo_keeps_feature_planned_and_recorded_house_until_built_or_dismissed(self):
        import registry_next as N

        self.real_cell()
        self.build('jubilee', 'feature', plan(0, 0, STONE))
        self.reg.change(Undo('jubilee'), self.apply)
        v = self.reg.cell((0, 0))
        self.assertIn(('jubilee', 'planned'), [(f.id, f.status) for f in v.features])
        self.assertIn('feature jubilee=planned', v.left)
        self.assertFalse(v.done)
        from cell_readiness import ReadinessPolicy
        from journal_testkit import RegistryEvidence
        evidence = RegistryEvidence()
        evidence.facts = lambda c: {'revision': 'fixture', 'clip_coverage': 1.,
                                    'aerial_coverage': 1., 'lidar_missing': []}
        evidence.candidates = lambda reg, cell: []
        policy = ReadinessPolicy(self.reg, evidence)
        policy.validate((0, 0))
        task = N.next_task(self.reg, root=self.root, policy=policy)
        self.assertEqual((task['kind'], task['feature'], task['status']),
                         ('feature', 'jubilee', 'planned'))

        self.reg.change(Note((0, 0), 'plan_feature', 'University Road (6 houses)',
                             ref='houses_university_road'))
        v = self.reg.cell((0, 0))
        self.assertIn(('houses_university_road', 'planned'), [(f.id, f.status) for f in v.features])
        self.assertIn('feature houses_university_road=planned', v.left)
        # #492: the bare street ID alone cannot identify which buildings are dismissed.
        builds = self.root / 'site' / 'builds'
        builds.mkdir(parents=True)
        (builds / 'houses_university_road.json').write_text(json.dumps({'ways': {'1': 'car park'}}))

        with self.assertRaises(Refused):
            self.reg.change(Note((0, 0), 'plan_feature-dismiss', '', ref='houses_university_road'))
        with self.assertRaises(Refused):
            self.reg.change(Note((0, 0), 'plan_feature-dismiss', '  ', ref='houses_university_road'))
        self.reg.change(Note((0, 0), 'plan_feature-dismiss', 'car park, not a building',
                             ref='houses_university_road'))
        v = self.reg.cell((0, 0))
        self.assertNotIn('houses_university_road', [f.id for f in v.features])
        self.assertIn(('jubilee', 'planned'), [(f.id, f.status) for f in v.features])

        # Dismissing is deliberate: propose-features --record must not undo it when
        # missing_features still proposes the same candidate (e.g. a car park).
        import cell_registry as CR
        car_park = {
            'kind': 'houses', 'label': 'University Road (6 houses)', 'street': 'University Road',
            'refs': ['w1'],
        }
        self.assertEqual(CR.record_feature_candidates(self.reg, '0,0', [car_park]), [])
        v = self.reg.cell((0, 0))
        self.assertNotIn('houses_university_road', [f.id for f in v.features])

        self.build('jubilee', 'feature', plan(0, 0, STONE))
        v = self.reg.cell((0, 0))
        self.assertIn(('jubilee', 'built'), [(f.id, f.status) for f in v.features])
        self.assertFalse(any(x.startswith('feature jubilee=') for x in v.left))


if __name__ == '__main__':
    unittest.main()
