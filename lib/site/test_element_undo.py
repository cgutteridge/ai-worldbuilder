"""element_undo: journal Undo for any element (feature / ground / trees / decor).

Seam: ``element_undo.run`` over MemoryBlocks via ``journal_testkit.LiveApplyCase``
(``run_apply`` / live journal Undo). No Minecraft.

#123 also covers ``site_kit.diff_against_before`` / post-undo before_<plan> check.
"""
from __future__ import annotations

import contextlib
import io
import json
import time
import unittest
from types import SimpleNamespace
from unittest import mock

import element_undo
import site_kit
import site_lock
from cell_journal import Build, CellRegistry
from journal_testkit import AIR, FakePaced, LiveApplyCase

CELL = (48, -44)
X0, Z0 = 6150, -5600
ORIGIN = (X0, 60, Z0)
GREY = 'minecraft:light_gray_concrete'


class ElementUndoCase(LiveApplyCase):
    """LiveApplyCase plus a claimed lock so ``site_kit.undo`` gates pass."""

    def setUp(self):
        super().setUp()
        policy = mock.patch('readiness_evidence.policy_for', return_value=SimpleNamespace(
            check=lambda *args, **kw: {'ready': True}))
        policy.start()
        self.addCleanup(policy.stop)
        self.blocks.write((X0, 60, Z0), 'minecraft:dirt')
        self.blocks.flush()
        hb = time.time()
        site_lock.LOCK.write_text(json.dumps({
            'owner': 'alice', 'task': 't', 'claimed': hb, 'heartbeat': hb,
            'claimed_at': 'x', 'heartbeat_at': 'x',
        }))

    def run_live(self, **kw):
        with mock.patch.object(site_lock, 'check', lambda owner=None: None):
            return element_undo.run(**kw)


class TestFeatureUndo(ElementUndoCase):
    def test_apply_named_plan_erases_blocks_and_clears_feature(self):
        plan = site_kit.Plan('house')
        plan.set(X0, 60, Z0, 'minecraft:bricks')
        self.run_apply(plan)
        self.assertEqual(self.blocks.read((X0, 60, Z0)), 'minecraft:bricks')
        self.assertEqual([f.id for f in self.reg().cell(CELL).features], ['house'])

        self.assertEqual(self.run_live(plan='house', live=True), 0)

        # setUp dirt is journalled as prior; undo restores it (not air).
        # #128: undo clears the build only; house stays on the cell plan as planned.
        self.assertEqual(self.blocks.read((X0, 60, Z0)), 'minecraft:dirt')
        self.assertEqual([(f.id, f.status) for f in self.reg().cell(CELL).features],
                         [('house', 'planned')])

    def test_dry_run_named_plan_does_not_mutate(self):
        plan = site_kit.Plan('house')
        plan.set(X0, 60, Z0, 'minecraft:bricks')
        self.run_apply(plan)

        self.assertEqual(element_undo.run(plan='house', live=False), 0)

        self.assertEqual(self.blocks.read((X0, 60, Z0)), 'minecraft:bricks')
        self.assertEqual([f.id for f in self.reg().cell(CELL).features], ['house'])

    def test_refuse_when_plan_missing(self):
        with self.assertRaises(SystemExit) as ctx:
            element_undo.run(plan='missing', live=False)
        self.assertIn('nothing to undo', str(ctx.exception))

    def test_unready_neighbour_refuses_before_undo_and_force_bypasses(self):
        plan = site_kit.Plan('edge_house')
        plan.set(X0, 60, Z0, 'minecraft:bricks')
        plan.set(X0 + 128, 60, Z0, 'minecraft:bricks')
        self.run_apply(plan)
        before = self.reg().entries()
        check = mock.Mock(side_effect=lambda c, op, **kw: {'ready': c == CELL,
                         'blockers': ['validation stale', 'aerial coverage: 0%']})
        with mock.patch('readiness_evidence.policy_for', return_value=SimpleNamespace(check=check)):
            with self.assertRaisesRegex(SystemExit, 'undo refused before writes: needs-prep'):
                self.run_live(plan='edge_house', live=True)
            self.assertEqual(self.reg().entries(), before)
            self.assertEqual({c.args[0] for c in check.call_args_list}, {CELL, (49, -44)})
            self.assertEqual(self.run_live(plan='edge_house', live=True, force=True), 0)

    def test_undo_may_pass_the_mismatch_it_removes(self):
        plan = site_kit.Plan('edge_house')
        plan.set(X0, 60, Z0, 'minecraft:bricks')
        self.run_apply(plan)
        check = mock.Mock(return_value={'ready': True})
        with mock.patch('readiness_evidence.policy_for', return_value=SimpleNamespace(check=check)):
            self.assertEqual(self.run_live(plan='edge_house', live=True), 0)
        self.assertEqual({tuple(c.kwargs['redoing']) for c in check.call_args_list}, {('edge_house',)})

    def test_whole_cell_checks_feature_neighbour_before_first_pass(self):
        feature = site_kit.Plan('edge_house')
        feature.set(X0, 60, Z0, 'minecraft:bricks')
        feature.set(X0 + 128, 60, Z0, 'minecraft:bricks')
        self.run_apply(feature)
        ground = site_kit.Plan('g')
        ground.set(X0 + 5, 59, Z0, 'grass_block')
        self.run_apply(ground, stage='ground', cell=CELL)
        before = self.reg().entries()
        check = lambda c, op, **kw: {'ready': c == CELL, 'blockers': ['validation stale']}
        with mock.patch('readiness_evidence.policy_for', return_value=SimpleNamespace(check=check)):
            with self.assertRaisesRegex(SystemExit, '49,-44'):
                self.run_live(cell=CELL, live=True)
        self.assertEqual(self.reg().entries(), before)


class TestTreesUndoGate(ElementUndoCase):
    """A trees undo needs the cells an apply needs; leaf-only neighbours only no apply in flight (#753)."""

    EAST, SOUTH = (49, -44), (48, -43)

    def setUp(self):
        super().setUp()
        ground = site_kit.Plan('g')
        ground.set(X0 + 5, 59, Z0, 'minecraft:grass_block')
        self.run_apply(ground, stage='ground-layer', cell=CELL)
        trees = site_kit.Plan('t')
        trees.set(X0, 60, Z0, 'minecraft:oak_log')
        trees.set(X0 + 128, 64, Z0, 'minecraft:oak_leaves[persistent=true]')     # leaves only, east
        trees.set(X0, 60, Z0 + 128, 'minecraft:oak_log')                          # trunk, south
        self.run_apply(trees, stage='trees', cell=CELL)

    def refusals(self, target):
        """``rebuild_refusals`` with no cell ready; returns ``{cell: blockers}``."""
        policy = SimpleNamespace(check=lambda c, op, **kw: {'ready': False, 'blockers': ['validation stale']})
        return {cell: report['blockers'] for cell, report, _line
                in element_undo.rebuild_refusals(target, self.reg(), policy)}

    def test_leaf_only_neighbour_needs_no_readiness(self):
        for target in ((CELL, 'trees'), 't'):
            self.assertEqual(set(self.refusals(target)), {CELL, self.SOUTH}, target)

    def test_leaf_only_neighbour_still_refuses_an_unfinished_apply(self):
        CellRegistry(self.t, self.blocks).begin(
            Build('shed', 'feature', {(X0 + 130, 60, Z0): 'minecraft:bricks'}))
        refused = self.refusals((CELL, 'trees'))
        self.assertEqual(set(refused), {CELL, self.SOUTH, self.EAST})
        self.assertEqual(refused[self.EAST], ['recovery: unfinished apply'])

    def test_whole_cell_keeps_every_cell_another_pass_touches(self):
        house = site_kit.Plan('edge_house')
        house.set(X0 + 1, 60, Z0, 'minecraft:bricks')
        house.set(X0 + 129, 60, Z0, 'minecraft:oak_leaves[persistent=true]')
        self.run_apply(house)
        self.assertEqual(set(self.refusals((CELL, None))), {CELL, self.SOUTH, self.EAST})


class TestGroundUndo(ElementUndoCase):
    def test_apply_cell_pass_voids_ground(self):
        g = site_kit.Plan('g')
        g.set(X0 + 5, 59, Z0, 'minecraft:grass_block')
        self.run_apply(g, stage='ground-layer', cell=CELL)
        self.assertEqual(self.reg().cell(CELL).ground, 'generated')

        self.assertEqual(self.run_live(cell=CELL, pass_name='ground', live=True), 0)

        self.assertEqual(self.blocks.read((X0 + 5, 59, Z0)), AIR)
        self.assertEqual(self.reg().cell(CELL).ground, 'none')

    def test_refuse_when_pass_not_done(self):
        with self.assertRaises(SystemExit) as ctx:
            element_undo.run(cell=CELL, pass_name='ground', live=False)
        self.assertIn('nothing to undo', str(ctx.exception))


class TestSkipChangedUndo(ElementUndoCase):
    """#677: ``--skip-changed`` leaves hand-changed blocks in the world when the undo is applied."""

    A, B, C, D = ((X0 + i, 61, Z0) for i in range(4))
    LANTERN = 'minecraft:lantern'
    STONE = 'minecraft:stone'

    def setUp(self):
        super().setUp()
        import mask_undo
        import pass_mask
        self.pm = pass_mask
        self.masks = self.t / 'masks'
        mp = lambda p, c, d=None: self.masks / f'{p}-{c[0]}_{c[1]}.mask.json'
        real_shared = pass_mask.shared_positions
        for patch in (mock.patch.object(mask_undo, 'mask_path', mp),
                      mock.patch('pass_mask.mask_path', mp),
                      mock.patch.object(mask_undo, 'shared_positions', lambda m: real_shared(m, self.masks)),
                      mock.patch.object(mask_undo, 'World', site_kit.World),
                      mock.patch.object(mask_undo, 'ignored_builds', lambda c: ())):
            patch.start()
            self.addCleanup(patch.stop)
        ground = site_kit.Plan('g')
        ground.set(X0 + 5, 59, Z0, 'minecraft:grass_block')
        self.run_apply(ground, stage='ground-layer', cell=CELL)

    def landed_decor(self, *positions, mask=True):
        plan = site_kit.Plan('dp')
        for p in positions:
            plan.set(*p, self.LANTERN)
        self.run_apply(plan, stage='decor', cell=CELL)
        if mask:
            self.pm.write_mask(self.pm.build_mask('decor', CELL, 'dp', dict(plan.cells), lambda p: True),
                               self.masks)

    def hand(self, pos, state):
        self.blocks.write(pos, state)
        self.blocks.flush()

    def undo_decor(self, **kw):
        return self.run_live(cell=CELL, pass_name='decor', live=True, skip_changed=True, **kw)

    def owner(self, pos):
        return self.reg().owned([pos]).get(pos)

    def test_hand_changed_block_survives_and_is_no_longer_owned(self):
        self.landed_decor(self.A, self.B)
        self.hand(self.A, self.STONE)

        self.assertEqual(self.undo_decor(), 0)

        self.assertEqual(self.blocks.read(self.A), self.STONE)
        self.assertEqual(self.blocks.read(self.B), AIR)
        self.assertIsNone(self.owner(self.A))
        self.assertIsNone(self.owner(self.B))
        self.assertFalse(self.reg().cell(CELL).decor)
        entry = self.reg().entries()[-1]
        self.assertEqual((entry.kind, entry.status, entry.meta['kept']), ('undo', 'landed', [list(self.A)]))
        self.assertEqual(self.reg().cells_at(entry.seq), {self.B: AIR})
        self.assertFalse((self.masks / 'decor-48_-44.mask.json').exists())

    def test_mask_undo_accepts_both_dirt_grass_swaps_once(self):
        grass, dirt = 'minecraft:grass_block', 'minecraft:dirt'
        plan = site_kit.Plan('dp')
        for pos, state in {self.A: dirt, self.B: grass}.items():
            plan.set(*pos, state)
        self.run_apply(plan, stage='decor', cell=CELL)
        self.pm.write_mask(self.pm.build_mask('decor', CELL, 'dp', plan.cells, lambda p: True), self.masks)
        self.hand(self.A, grass)
        self.hand(self.B, dirt)

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(self.undo_decor(), 0)

        self.assertEqual(self.blocks.read_many([self.A, self.B]), {self.A: AIR, self.B: AIR})
        self.assertIn('conflicts 0', out.getvalue())
        self.assertEqual(out.getvalue().count('accepted 2 dirt/grass swap(s)'), 1)
        self.assertEqual(self.reg().entries()[-1].status, 'landed')

    def test_every_block_hand_changed_lands_an_empty_undo(self):
        self.landed_decor(self.A, self.B)
        self.hand(self.A, self.STONE)
        self.hand(self.B, self.STONE)

        self.assertEqual(self.undo_decor(), 0)

        self.assertEqual([self.blocks.read(p) for p in (self.A, self.B)], [self.STONE, self.STONE])
        self.assertEqual(self.reg().entries()[-1].status, 'landed')
        self.assertFalse(self.reg().cell(CELL).decor)

    def test_preview_matches_apply_for_every_kind_of_drift(self):
        from layer_planning import plan_after_undo

        positions = (self.A, self.B, self.C, self.D)          # hand, later build, air, untouched
        self.landed_decor(*positions)
        later = site_kit.Plan('later')
        later.set(*self.B, 'minecraft:bricks')
        self.run_apply(later, stage='other', cell=CELL, modifies=('dp',))
        self.hand(self.A, self.STONE)
        self.hand(self.C, AIR)
        preview = plan_after_undo('decor', CELL, site_kit.World(), mask_dir=self.masks, skip_changed=True)
        planned = {p: preview.world.block(*p) for p in positions}

        self.assertEqual(self.undo_decor(), 0)

        actual = {p: self.blocks.read(p) for p in positions}
        self.assertEqual(actual, {self.A: self.STONE, self.B: 'minecraft:bricks', self.C: AIR, self.D: AIR})
        self.assertEqual(planned, actual)
        self.assertEqual(self.owner(self.B)[0], 'later')
        self.assertIsNone(self.owner(self.C))

    def test_hand_changed_shared_position_keeps_the_block_and_the_other_owner(self):
        other = site_kit.Plan('neighbour')
        other.set(*self.A, self.LANTERN)
        self.run_apply(other, stage='other', cell=CELL)
        self.landed_decor(self.A, self.B)
        self.pm.write_mask(self.pm.build_mask('decor', (49, -44), 'neighbour', {self.A: self.LANTERN},
                                              lambda p: True), self.masks)
        self.hand(self.A, self.STONE)

        self.assertEqual(self.undo_decor(), 0)

        self.assertEqual(self.blocks.read(self.A), self.STONE)
        self.assertEqual(self.owner(self.A)[0], 'neighbour')

    def test_without_a_mask_the_journal_undo_keeps_the_hand_change(self):
        self.landed_decor(self.A, self.B, mask=False)
        self.hand(self.A, self.STONE)

        self.assertEqual(self.undo_decor(), 0)

        self.assertEqual([self.blocks.read(p) for p in (self.A, self.B)], [self.STONE, AIR])

    def test_undo_by_plan_name_keeps_the_hand_change(self):
        self.landed_decor(self.A, self.B)
        self.hand(self.A, self.STONE)

        self.assertEqual(self.run_live(plan='dp', live=True, skip_changed=True), 0)

        self.assertEqual([self.blocks.read(p) for p in (self.A, self.B)], [self.STONE, AIR])

    def test_unknown_live_block_is_not_written(self):
        self.landed_decor(self.A, self.B, mask=False)
        read_many = self.blocks.read_many
        with mock.patch.object(self.blocks, 'read_many',
                               lambda ps: {p: None if p == self.A else s for p, s in read_many(ps).items()}):
            writes = self.reg_with_blocks().preview_undo((CELL, 'decor'), keep_changed=True)
        self.assertEqual(writes.cells, {self.B: AIR})

    def reg_with_blocks(self):
        import cell_registry
        return cell_registry.open_registry(blocks=self.blocks)


class TestStreamWaterIsAboveGhost(unittest.TestCase):
    """#726: stream water is off the cell plan, but a whole-cell undo still removes it."""

    def test_ground_with_stream_and_stream_only(self):
        from cell_registry import cells_above_ghost, is_empty
        from cell_journal import Undo
        from journal_testkit import JournalWorld
        for ground in (True, False):
            with self.subTest(ground=ground), JournalWorld() as jw:
                jw.seed(CELL, ghost_ground=True)
                if ground:
                    jw.seed(CELL, ground=True)
                jw.build('stream_w1_48_m44', 'feature', {(X0 + 9, 60, Z0 + 9): 'minecraft:water'}, cell=CELL,
                         meta={'kind': 'stream_water', 'way': 'w1'})
                order = element_undo.passes_above_ghost(CELL, jw.reg)
                self.assertEqual(set(order), {'feature', 'ground'} if ground else {'feature'})
                self.assertFalse(is_empty(jw.reg.cell(CELL)))
                self.assertEqual(cells_above_ghost(jw.reg)['totals']['features'], 1)
                for pass_ in order:
                    jw.reg.change(Undo((CELL, pass_)), jw.apply)
                self.assertEqual(element_undo.passes_above_ghost(CELL, jw.reg), [])
                self.assertEqual(cells_above_ghost(jw.reg)['totals']['cells'], 0)


class TestPlanNameUndoArchivesMasks(ElementUndoCase):
    """#570: undoing a trees/decor plan by name must retire its mask, like the cell-path route."""

    def setUp(self):
        super().setUp()
        import mask_undo
        import pass_mask
        self.pm = pass_mask
        self.masks = self.t / 'masks'
        mp = lambda p, c, d=None: self.masks / f'{p}-{c[0]}_{c[1]}.mask.json'
        for patch in (mock.patch.object(mask_undo, 'mask_path', mp),
                      mock.patch('pass_mask.mask_path', mp)):
            patch.start()
            self.addCleanup(patch.stop)
        ground = site_kit.Plan('g')
        ground.set(X0 + 5, 59, Z0, 'minecraft:grass_block')
        self.run_apply(ground, stage='ground-layer', cell=CELL)

    def landed_trees(self, name='tp'):
        plan = site_kit.Plan(name)
        plan.set(X0, 61, Z0, 'minecraft:oak_leaves')
        self.run_apply(plan, stage='trees', cell=CELL)
        mask = self.pm.build_mask('trees', CELL, name, dict(plan.cells), lambda p: True)
        self.pm.write_mask(mask, self.masks)
        return self.masks / 'trees-48_-44.mask.json'

    def test_apply_archives_the_mask(self):
        live = self.landed_trees()
        self.assertTrue(live.exists())
        self.assertEqual(self.run_live(plan='tp', live=True), 0)
        self.assertFalse(live.exists())
        self.assertEqual(len(list((self.masks / 'undone').glob('*.mask.json'))), 1)
        self.assertEqual(self.blocks.read((X0, 61, Z0)), AIR)

    def test_repeated_plan_name_undo_preserves_both_archives(self):
        live = self.landed_trees()
        first = live.read_bytes()
        self.run_live(plan='tp', live=True)
        archives = list((self.masks / 'undone').glob('*.mask.json'))
        self.assertEqual(len(archives), 1)
        first_path = archives[0]

        live = self.landed_trees()
        second_mask = self.pm.build_mask('trees', CELL, 'tp',
                                         {(X0, 61, Z0): 'minecraft:oak_leaves'},
                                         lambda p: True, created='second-build')
        self.pm.write_mask(second_mask, self.masks)
        second = live.read_bytes()
        self.run_live(plan='tp', live=True)

        archives = list((self.masks / 'undone').glob('*.mask.json'))
        self.assertEqual(len(archives), 2)
        self.assertEqual(first_path.read_bytes(), first)
        self.assertEqual({p.read_bytes() for p in archives}, {first, second})

    def test_dry_run_leaves_the_mask(self):
        live = self.landed_trees()
        self.assertEqual(element_undo.run(plan='tp', live=False), 0)
        self.assertTrue(live.exists())

    def test_mask_kept_while_another_plan_still_builds_the_pass(self):
        live = self.landed_trees('tp')
        other = site_kit.Plan('tp2')
        other.set(X0 + 2, 61, Z0, 'minecraft:oak_leaves')
        self.run_apply(other, stage='trees', cell=CELL)
        self.assertEqual(self.run_live(plan='tp', live=True), 0)
        self.assertTrue(live.exists())


class TestResolveTarget(unittest.TestCase):
    def test_plan_name(self):
        self.assertEqual(element_undo.resolve_target(plan='house'), 'house')

    def test_cell_and_pass(self):
        self.assertEqual(
            element_undo.resolve_target(cell=(48, -44), pass_name='ground'),
            ((48, -44), 'ground'),
        )

    def test_cell_alone_is_whole_cell(self):
        self.assertEqual(
            element_undo.resolve_target(cell=(48, -44)),
            ((48, -44), None),
        )

    def test_reject_ambiguous(self):
        with self.assertRaises(SystemExit):
            element_undo.resolve_target(plan='house', cell=(0, 0), pass_name='ground')
        with self.assertRaises(SystemExit):
            element_undo.resolve_target()


class TestWholeCellUndo(ElementUndoCase):
    """#134: one command undoes everything above ghost in fixed order."""

    def _seed_above_ghost(self):
        """Ground + feature + trees + decor in CELL (build order)."""
        g = site_kit.Plan('g')
        g.set(X0, 59, Z0, 'minecraft:grass_block')
        self.run_apply(g, stage='ground-layer', cell=CELL)
        house = site_kit.Plan('house')
        house.set(X0, 60, Z0, 'minecraft:bricks')
        self.run_apply(house)
        trees = site_kit.Plan('t')
        trees.set(X0 + 1, 61, Z0, 'minecraft:oak_log')
        self.run_apply(trees, stage='trees', cell=CELL)
        decor = site_kit.Plan('d')
        decor.set(X0 + 2, 61, Z0, 'minecraft:poppy')
        self.run_apply(decor, stage='decor', cell=CELL)
        v = self.reg().cell(CELL)
        self.assertEqual(v.ground, 'generated')
        self.assertTrue(v.trees)
        self.assertTrue(v.decor)
        self.assertEqual([f.id for f in v.features], ['house'])

    def test_dry_run_lists_undo_order_without_mutating(self):
        self._seed_above_ghost()
        with mock.patch('builtins.print') as printed:
            self.assertEqual(element_undo.run(cell=CELL, live=False), 0)
        text = '\n'.join(str(c.args[0]) for c in printed.call_args_list if c.args)
        self.assertIn('decor', text)
        self.assertIn('trees', text)
        self.assertIn('feature', text)
        self.assertIn('ground', text)
        # Fixed order: decor before trees before feature before ground
        self.assertLess(text.index('decor'), text.index('trees'))
        self.assertLess(text.index('trees'), text.index('feature'))
        self.assertLess(text.index('feature'), text.index('ground'))
        self.assertIn('dry run', text.lower())
        v = self.reg().cell(CELL)
        self.assertEqual(v.ground, 'generated')
        self.assertTrue(v.trees and v.decor)
        self.assertEqual([f.id for f in v.features], ['house'])
        self.assertEqual(self.blocks.read((X0, 60, Z0)), 'minecraft:bricks')

    def test_apply_undoes_all_above_ghost_in_order(self):
        self._seed_above_ghost()
        self.assertEqual(self.run_live(cell=CELL, live=True), 0)
        v = self.reg().cell(CELL)
        self.assertEqual(v.ground, 'none')
        self.assertFalse(v.trees)
        self.assertFalse(v.decor)
        self.assertEqual([(f.id, f.status) for f in v.features],
                         [('house', 'planned')])
        self.assertEqual(self.blocks.read((X0, 60, Z0)), 'minecraft:dirt')
        self.assertEqual(self.blocks.read((X0, 59, Z0)), AIR)
        self.assertEqual(self.blocks.read((X0 + 1, 61, Z0)), AIR)
        self.assertEqual(self.blocks.read((X0 + 2, 61, Z0)), AIR)

    def test_stops_at_first_refusal_and_reports_what_is_left(self):
        self._seed_above_ghost()
        before = f'{site_kit.STRUCTURE_NS}:before_house'
        FakePaced.structures[before][(X0, 60, Z0)] = 'minecraft:gold_block'

        with mock.patch('builtins.print') as printed:
            with self.assertRaises(SystemExit) as ctx:
                self.run_live(cell=CELL, live=True)
        msg = str(ctx.exception).lower()
        text = '\n'.join(str(c.args[0]) for c in printed.call_args_list if c.args)
        combined = f'{msg}\n{text}'.lower()
        self.assertTrue('left' in combined or 'remaining' in combined)
        self.assertIn('feature', combined)
        self.assertIn('ground', combined)
        # decor + trees already undone; feature refused; ground untouched
        v = self.reg().cell(CELL)
        self.assertFalse(v.decor)
        self.assertFalse(v.trees)
        self.assertEqual([f.id for f in v.features], ['house'])
        self.assertEqual(v.ground, 'generated')
        self.assertEqual(self.blocks.read((X0, 60, Z0)), 'minecraft:bricks')
        self.assertEqual(self.blocks.read((X0, 59, Z0)), 'minecraft:grass_block')

    def test_refuse_when_nothing_above_ghost(self):
        with self.assertRaises(SystemExit) as ctx:
            element_undo.run(cell=CELL, live=False)
        self.assertIn('nothing', str(ctx.exception).lower())


class TestDiffAgainstBefore(unittest.TestCase):
    """Pure seam: compare a footprint to an expected before_<plan> map."""

    def test_clean_when_equal(self):
        cells = {(1, 2, 3): 'minecraft:dirt', (1, 3, 3): AIR}
        rep = site_kit.diff_against_before(cells, cells)
        self.assertEqual(rep['mismatches'], 0)
        self.assertEqual(rep['checked'], 2)

    def test_accepts_grass_and_dirt_swaps_but_reports_coarse_dirt(self):
        a, b, c = (0, 60, 0), (1, 60, 0), (2, 60, 0)
        grass, dirt = 'minecraft:grass_block', 'minecraft:dirt'
        rep = site_kit.diff_against_before({a: dirt, b: grass, c: 'minecraft:coarse_dirt'},
                                           {a: grass, b: dirt, c: grass})
        self.assertEqual((rep['mismatches'], rep['dirt_grass']), (1, 2))
        self.assertEqual(set(rep['mismatch_sample']), {str(c)})

    def test_reports_pit_as_mismatch(self):
        # #123 symptom: undo wrote air where before_<plan> had solid substrate
        expected = {(X0, 58, Z0): GREY, (X0, 59, Z0): GREY, (X0, 60, Z0): GREY}
        actual = {(X0, 58, Z0): AIR, (X0, 59, Z0): AIR, (X0, 60, Z0): AIR}
        rep = site_kit.diff_against_before(expected, actual)
        self.assertEqual(rep['mismatches'], 3)
        self.assertIn(str((X0, 58, Z0)), rep['mismatch_sample'])


class TestUndoMatchesBeforeStructure(ElementUndoCase):
    """After undo, footprint must match the apply-time before_<plan> structure (#123)."""

    def test_undo_restores_world_matching_before_structure(self):
        plan = site_kit.Plan('house')
        plan.set(X0, 60, Z0, 'minecraft:bricks')
        plan.set(X0, 61, Z0, 'minecraft:bricks')
        footprint = list(plan.cells)
        self.run_apply(plan)
        before = f'{site_kit.STRUCTURE_NS}:before_house'
        self.assertIn(before, FakePaced.structures)
        snap = FakePaced.structures[before]

        self.assertEqual(self.run_live(plan='house', live=True), 0)

        for p in footprint:
            want = snap.get(p) or AIR
            self.assertEqual(self.blocks.read(p), want)

    def test_undo_feature_over_ghost_matches_before_not_air_pit(self):
        # Cause of #123: real ground elsewhere must not leave a pit under the feature.
        import cell_registry
        from cell_journal import Build

        ghost_cells = {
            (X0, 58, Z0): GREY, (X0, 59, Z0): GREY, (X0, 60, Z0): GREY,
            (X0 + 5, 60, Z0): GREY,
        }
        for p, s in ghost_cells.items():
            self.blocks.write(p, s)
        self.blocks.flush()
        reg = cell_registry.open_registry(blocks=self.blocks)
        reg.change(
            Build('ghost_48_m44_ground', 'ghost-ground', ghost_cells, cell=CELL),
            lambda w: self.blocks.write_many(w.cells),
        )

        plan = site_kit.Plan('house')
        plan.set(X0, 60, Z0, 'minecraft:bricks')
        plan.set(X0, 61, Z0, 'minecraft:bricks')
        footprint = list(plan.cells)
        self.run_apply(plan)
        before = f'{site_kit.STRUCTURE_NS}:before_house'
        snap = dict(FakePaced.structures[before])

        g = site_kit.Plan('cell_48_m44_ground')
        g.set(X0 + 5, 60, Z0, 'minecraft:stone')
        self.run_apply(g, stage='ground-layer', cell=CELL)

        self.assertEqual(self.run_live(plan='house', live=True), 0)

        self.assertEqual(self.blocks.read((X0, 60, Z0)), GREY)
        self.assertEqual(self.blocks.read((X0, 58, Z0)), GREY)
        for p in footprint:
            want = snap.get(p) or AIR
            self.assertEqual(self.blocks.read(p), want)

    def test_undo_restores_plain_air_clears_and_passes_the_before_check(self):
        base = site_kit.Plan('base')
        base.set(X0, 60, Z0, 'minecraft:stone')
        self.run_apply(base)
        self.blocks.write((X0 + 1, 60, Z0), 'minecraft:dirt')
        self.blocks.flush()
        plan = site_kit.Plan('house')
        plan.set(X0, 60, Z0, 'minecraft:air')
        plan.set(X0 + 1, 60, Z0, 'minecraft:air')
        plan.set(X0, 61, Z0, 'minecraft:bricks')
        self.run_apply(plan, modifies=['base'])

        self.assertEqual(self.run_live(plan='house', live=True), 0)

        self.assertEqual(self.blocks.read((X0, 60, Z0)), 'minecraft:stone')
        self.assertEqual(self.blocks.read((X0 + 1, 60, Z0)), 'minecraft:dirt')
        self.assertEqual(self.blocks.read((X0, 61, Z0)), AIR)

    def _cleared_house_with_a_hand_block(self):
        self.blocks.write((X0 + 1, 60, Z0), 'minecraft:dirt')
        self.blocks.flush()
        plan = site_kit.Plan('house')
        plan.set(X0, 60, Z0, 'minecraft:air')
        plan.set(X0 + 1, 60, Z0, 'minecraft:air')
        self.run_apply(plan)
        self.blocks.write((X0, 60, Z0), 'minecraft:glass')
        self.blocks.flush()

    def test_undo_keeps_a_hand_block_in_cleared_space_and_prints_the_count(self):
        self._cleared_house_with_a_hand_block()

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(self.run_live(plan='house', live=True), 0)

        text = out.getvalue()
        self.assertIn(f'left 1 hand-changed block(s) in place at ({X0},60,{Z0})', text)
        self.assertIn('meta.kept of registry/journal.jsonl entry', text)
        self.assertIn('--restore-cleared', text)
        self.assertEqual(self.blocks.read((X0, 60, Z0)), 'minecraft:glass')
        self.assertEqual(self.blocks.read((X0 + 1, 60, Z0)), 'minecraft:dirt')

    def test_restore_cleared_flag_reaches_named_pass_and_whole_cell_undo(self):
        for argv in (['house'], ['--cell', f'{CELL[0]},{CELL[1]}', '--pass', 'feature'],
                     ['--cell', f'{CELL[0]},{CELL[1]}']):
            with self.subTest(argv=argv):
                self._cleared_house_with_a_hand_block()
                dry = io.StringIO()
                with contextlib.redirect_stdout(dry):
                    element_undo.main(argv)
                self.assertIn('--restore-cleared restores over them', dry.getvalue())
                with mock.patch.object(site_lock, 'check', lambda owner=None: None), \
                        contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(element_undo.main([*argv, '--apply', '--restore-cleared']), 0)
                self.assertEqual(self.blocks.read((X0, 60, Z0)), 'minecraft:dirt')

    def test_undo_in_build_order_passes_the_before_check(self):
        base = site_kit.Plan('base')
        base.set(X0, 60, Z0, 'minecraft:stone')
        base.set(X0 + 1, 60, Z0, 'minecraft:stone')
        self.run_apply(base)
        plan = site_kit.Plan('house')
        plan.set(X0, 60, Z0, 'minecraft:air')
        plan.set(X0 + 1, 60, Z0, 'minecraft:bricks')
        self.run_apply(plan, modifies=['base'])

        self.assertEqual(self.run_live(plan='base', live=True), 0)
        self.assertEqual(self.run_live(plan='house', live=True), 0)

        self.assertEqual(self.blocks.read((X0, 60, Z0)), 'minecraft:dirt')    # setUp dirt, under base
        self.assertEqual(self.blocks.read((X0 + 1, 60, Z0)), AIR)

    def test_undo_fails_closed_when_erase_differs_from_before(self):
        plan = site_kit.Plan('house')
        plan.set(X0, 60, Z0, 'minecraft:bricks')
        self.run_apply(plan)
        before = f'{site_kit.STRUCTURE_NS}:before_house'
        # Poison the snapshot so the erase plan (restore dirt) disagrees with before_<plan>
        FakePaced.structures[before][(X0, 60, Z0)] = 'minecraft:gold_block'

        with self.assertRaises(SystemExit) as ctx:
            self.run_live(plan='house', live=True)
        msg = str(ctx.exception).lower()
        self.assertIn('before_', msg)
        self.assertTrue('differ' in msg or 'mismatch' in msg)
        # Refused before write: feature still built, block still bricks, undo abandoned
        self.assertEqual(self.blocks.read((X0, 60, Z0)), 'minecraft:bricks')
        self.assertEqual([f.id for f in self.reg().cell(CELL).features], ['house'])
        undos = [e for e in self.reg().entries() if e.kind == 'undo']
        self.assertEqual({e.status for e in undos}, {'abandoned'})
        self.assertTrue(all(e.undone for e in undos))

    def test_cell_pass_undo_of_rebuilt_ground_compares_against_earliest_before(self):
        # Rebuild over a live build: the second before_<plan> holds the first build,
        # but a cell-pass undo erases both back to the base ghost under them.
        info = self.setup_layer_rebuilds(
            cell=CELL, origin=ORIGIN, shapes=('same', 'same'),
            rebuild_blocks=('minecraft:grass_block', 'minecraft:stone'),
        )

        self.assertEqual(self.run_live(cell=CELL, pass_name='ground', live=True), 0)

        self.assertEqual(self.blocks.read(ORIGIN), info['start'][ORIGIN])

    def test_cell_pass_undo_of_rebuilt_ground_with_no_base_restores_start(self):
        # #138: no owner underneath — journal priors alone must restore the start
        # world (the 2026-10-27 bent fixture hid this behind a ghost base).
        info = self.setup_layer_rebuilds(
            cell=CELL, origin=ORIGIN, shapes=('same', 'same', 'same'),
            with_base=False,
            rebuild_blocks=('minecraft:grass_block', 'minecraft:stone', 'minecraft:dirt'),
        )

        self.assertEqual(self.run_live(cell=CELL, pass_name='ground', live=True), 0)

        self.assertEqual(self.blocks.read(ORIGIN), info['start'][ORIGIN])

    def test_rebuild_wider_than_first_build_still_undoes(self):
        # The rebuild covers a column the first build never wrote; that column must
        # use the second build's before_<plan>, not be forced to air or an earlier box.
        far = (X0 + 20, 60, Z0)
        self.setup_layer_rebuilds(
            cell=CELL, origin=ORIGIN, shapes=('same',),
            rebuild_blocks=('minecraft:grass_block',),
        )
        # FakePaced snapshots the whole world into every structure; poison the first
        # snapshot at ``far`` so a box-based check would disagree — writer membership
        # must keep ``far`` on the second before_<plan> only (#138).
        FakePaced.structures[f'{site_kit.STRUCTURE_NS}:before_g'][far] = 'minecraft:gold_block'
        # Widen in a second rebuild (helper already landed base+first; far was not in
        # the base, so seed it then rebuild wider over ghost + self).
        self.blocks.write(far, GREY)
        self.blocks.flush()
        second = site_kit.Plan('g')
        second.set(X0, 60, Z0, 'minecraft:stone')
        second.set(*far, 'minecraft:stone')
        self.run_apply(second, stage='ground-layer', cell=CELL, modifies=['ghost', 'g'])

        self.assertEqual(self.run_live(cell=CELL, pass_name='ground', live=True), 0)

        self.assertEqual(self.blocks.read((X0, 60, Z0)), GREY)
        self.assertEqual(self.blocks.read(far), GREY)
        undo = [e for e in self.reg().entries() if e.kind == 'undo']
        self.assertEqual([e.status for e in undo], ['landed'])

    def test_interleaved_feature_inside_earlier_ground_box_still_undoes(self):
        # Feature sits inside the first ground's structure box but was never written
        # by that build — only the rebuild covers it. Box-based check would use
        # before_g1 (predates the feature) and refuse; writer membership uses
        # before_g2 (#138).
        left, mid, right = (X0, 60, Z0), (X0 + 1, 60, Z0), (X0 + 2, 60, Z0)
        base = site_kit.Plan('ghost')
        for p in (left, mid, right):
            base.set(*p, GREY)
        self.run_apply(base, stage='other', cell=CELL)
        first = site_kit.Plan('g')
        first.set(*left, 'minecraft:grass_block')
        first.set(*right, 'minecraft:grass_block')  # box spans mid without writing it
        self.run_apply(first, stage='ground-layer', cell=CELL, modifies=['ghost'])
        house = site_kit.Plan('house')
        house.set(*mid, 'minecraft:bricks')
        self.run_apply(house, modifies=['ghost'])
        second = site_kit.Plan('g')
        second.set(*left, 'minecraft:stone')
        second.set(*mid, 'minecraft:stone')
        second.set(*right, 'minecraft:stone')
        self.run_apply(second, stage='ground-layer', cell=CELL, modifies=['ghost', 'house'])

        self.assertEqual(self.run_live(cell=CELL, pass_name='ground', live=True), 0)

        self.assertEqual(self.blocks.read(left), GREY)
        self.assertEqual(self.blocks.read(right), GREY)
        # mid restores the interleaved feature (under-owner / g2 prior), not ghost
        self.assertEqual(self.blocks.read(mid), 'minecraft:bricks')
        undo = [e for e in self.reg().entries() if e.kind == 'undo']
        self.assertEqual([e.status for e in undo], ['landed'])

    def test_shared_column_with_interleaved_under_owner_still_undoes(self):
        # Shared column written by g1 → house → g2. Journal erase restores house
        # (under-owner); earliest live writer's before_g1 predates house and would
        # false-refuse if the footprint check bound that column (#138).
        mid = ORIGIN
        self.setup_layer_rebuilds(
            cell=CELL, origin=ORIGIN, shapes=('same', 'same'),
            rebuild_blocks=('minecraft:grass_block', 'minecraft:stone'),
            interleaved={'name': 'house', 'pos': mid, 'block': 'minecraft:bricks', 'after': 0},
        )

        self.assertEqual(self.run_live(cell=CELL, pass_name='ground', live=True), 0)

        self.assertEqual(self.blocks.read(mid), 'minecraft:bricks')
        undo = [e for e in self.reg().entries() if e.kind == 'undo']
        self.assertEqual([e.status for e in undo], ['landed'])


class VerifyEraseMatchesBefore(unittest.TestCase):
    """The #123 guard: ghost-filled positions are exempt, lost ground is not."""

    AIR, GREY, STONE = 'minecraft:air', 'minecraft:gray_concrete', 'minecraft:stone'

    def setUp(self):
        import site_kit

        class M:
            structures = {'before_x': {(0, 59, 0): self.AIR, (1, 59, 0): self.STONE}}

        self.kit, self.m = site_kit, M()
        self.fp = [('x', {'name': 'before_x', 'from': (0, 59, 0)}, [(0, 59, 0), (1, 59, 0)])]

    def test_ghost_fill_over_air_snapshot_passes(self):
        erase = {(0, 59, 0): self.GREY, (1, 59, 0): self.STONE}
        self.kit.verify_erase_matches_before(self.fp, erase, self.m, ghost_filled=frozenset({(0, 59, 0)}))

    def test_non_ghost_non_air_over_air_snapshot_still_refused(self):
        erase = {(0, 59, 0): self.GREY, (1, 59, 0): self.STONE}
        with self.assertRaises(SystemExit):
            self.kit.verify_erase_matches_before(self.fp, erase, self.m)

    def test_lost_ground_still_refused(self):
        erase = {(0, 59, 0): self.AIR, (1, 59, 0): self.AIR}
        with self.assertRaises(SystemExit):
            self.kit.verify_erase_matches_before(self.fp, erase, self.m, ghost_filled=frozenset({(0, 59, 0)}))


if __name__ == '__main__':
    unittest.main()
