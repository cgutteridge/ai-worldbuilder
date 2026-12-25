"""Synthetic journal regressions for building plans meeting earlier owners."""
from contextlib import ExitStack, redirect_stdout
import io
import json
from pathlib import Path
import shlex
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

from build_ownership import preserve_real_owners, preserved_report, preview_undone, previewing_undone
from cell_journal import Undo
from feature_build_fixtures import _StoneWorld, build_spec
import feature_build as F
import house_build as H
from journal_testkit import JournalWorld


class PreserveOwnersTest(unittest.TestCase):
    def plan(self, count=8, state='minecraft:bricks'):
        return SimpleNamespace(name='new_house', cells={(x, 60, 0): state for x in range(count)})

    def test_significant_loss_names_each_owner_and_exact_undo_without_mutation(self):
        plan = self.plan()
        before = dict(plan.cells)
        with JournalWorld() as world:
            world.build('old_house', 'feature', {q: 'minecraft:stone' for q in list(before)[:5]})
            world.build('old roof', 'feature', {q: 'minecraft:stone' for q in list(before)[5:]})
            journal = world.reg.journal_path.read_bytes()
            with mock.patch('active_world.world_root', return_value=Path('/synthetic/test-world')), \
                    self.assertRaises(SystemExit) as caught:
                preserve_real_owners(plan)
            message = str(caught.exception)
            self.assertIn('refusing to drop 8 planned cells', message)
            self.assertIn('old_house: 5 cells', message)
            self.assertIn('old roof: 3 cells', message)
            for name in ('old_house', 'old roof'):
                command = shlex.join(['python3', 'scripts/element_undo.py', '--world',
                                      'test-world', name, '--apply'])
                self.assertIn(command, message)
            self.assertEqual(world.reg.journal_path.read_bytes(), journal)
            self.assertEqual(plan.cells, before)

    def test_a_scheduled_layer_undo_is_discounted_only_inside_the_preview(self):
        plan = self.plan()
        before = dict(plan.cells)
        with JournalWorld() as world:
            world.build('old_house', 'feature', {q: 'minecraft:stone' for q in plan.cells})
            with previewing_undone(['old_house']):
                preserve_real_owners(plan)
            self.assertEqual(plan.cells, before)
            self.assertEqual(preview_undone(), ())
            with mock.patch('active_world.world_root', return_value=Path('/synthetic/test-world')), \
                    self.assertRaisesRegex(SystemExit, 'refusing to drop 8 planned cells'):
                preserve_real_owners(plan)

    def test_optional_columns_are_dropped_without_counting_toward_the_limit(self):
        """Party-wall gap columns (#567) never block a build: the optional fill gives way quietly."""
        plan = self.plan(count=8)
        optional = {(x, 0) for x in range(8)}
        with JournalWorld() as world:
            world.build('old_house', 'feature', {q: 'minecraft:stone' for q in plan.cells})
            preserve_real_owners(plan, optional_columns=optional)
            self.assertEqual(plan.cells, {})

    def test_required_columns_still_count_beside_optional_ones(self):
        plan = self.plan(count=8)
        optional = {(x, 0) for x in range(3)}
        with JournalWorld() as world:
            world.build('old_house', 'feature', {q: 'minecraft:stone' for q in plan.cells})
            with mock.patch('active_world.world_root', return_value=Path('/synthetic/test-world')), \
                    self.assertRaises(SystemExit) as caught:
                preserve_real_owners(plan, optional_columns=optional)
            self.assertIn('refusing to drop 5 planned cells', str(caught.exception))

    def test_small_roof_fringe_preserves_the_neighbour(self):
        plan = self.plan(count=4, state='minecraft:brick_slab[type=bottom]')
        positions = set(plan.cells)
        with JournalWorld() as world:
            world.build('neighbour_roof', 'feature', {q: 'minecraft:stone_slab[type=bottom]' for q in plan.cells})
            preserve_real_owners(plan)
            self.assertEqual(plan.cells, {})
            self.assertEqual(len(world.reg.owned(positions)), 4)

    def test_intentional_overlap_keeps_replacement_even_with_an_under_owner(self):
        plan = self.plan()
        before = dict(plan.cells)
        with JournalWorld() as world:
            world.build('under_owner', 'feature', {q: 'minecraft:stone' for q in before})
            world.build('intentional_overlap', 'feature', {q: 'minecraft:gold_block' for q in before},
                        modifies=('under_owner',))
            preserve_real_owners(plan, modifies=['intentional_overlap'])
            self.assertEqual(plan.cells, before)

    def test_modifies_only_authorizes_replacement_inside_supplied_footprint(self):
        plan = self.plan(count=4)
        with JournalWorld() as world:
            world.build('earlier_house', 'feature', dict.fromkeys(plan.cells, 'minecraft:stone'))
            preserve_real_owners(plan, modifies=['earlier_house'], modifiable_columns={(0, 0)})
            self.assertEqual(plan.cells, {(0, 60, 0): 'minecraft:bricks'})
            self.assertEqual(preserved_report(plan)['positions'], 3)

    def test_margin_water_is_preserved_even_with_keep_and_modifies_without_loss_limit(self):
        plan = self.plan(state='minecraft:air')
        before = dict(plan.cells)
        with JournalWorld() as world:
            world.build('pond', 'feature', dict.fromkeys(before, 'minecraft:water[level=3]'))
            preserve_real_owners(plan, keep=before, modifies=['pond'], modifiable_columns=set())
            self.assertEqual(plan.cells, {})
            self.assertEqual(preserved_report(plan)['positions'], 8)
            self.assertEqual(len(preserved_report(plan)['margin_water_columns']), 8)
            self.assertEqual(plan._preserved_owner_cells, {})
            # Shell and late-detail filtering must count each preserved position once.
            plan.cells.update(before)
            preserve_real_owners(plan, modifies=['pond'], modifiable_columns=set())
            self.assertEqual(preserved_report(plan)['positions'], 8)

    def test_same_state_same_plan_undone_ghost_and_kept_cells_do_not_count(self):
        for reason in ('same_state', 'same_plan', 'undone', 'ghost', 'keep'):
            with self.subTest(reason=reason), JournalWorld() as world:
                plan = self.plan()
                before = dict(plan.cells)
                name = plan.name if reason == 'same_plan' else 'earlier_house'
                state = 'minecraft:bricks' if reason == 'same_state' else 'minecraft:stone'
                if reason == 'ghost':
                    world.build('ghost_0_0_ground', 'ghost-ground', {q: state for q in before}, cell=(0, 0))
                else:
                    world.build(name, 'feature', {q: state for q in before})
                if reason == 'undone':
                    world.reg.change(Undo(name), world.apply)
                preserve_real_owners(plan, keep=before if reason == 'keep' else ())
                self.assertEqual(plan.cells, before)

    def test_loss_accumulates_across_shell_and_late_details_without_double_counting(self):
        plan = self.plan()
        before = dict(plan.cells)
        with JournalWorld() as world:
            world.build('earlier_house', 'feature', {q: 'minecraft:stone' for q in before})
            plan.cells = dict(list(before.items())[:4])
            preserve_real_owners(plan)
            # Re-adding an already preserved position does not increase the loss count.
            plan.cells = dict(list(before.items())[:4])
            preserve_real_owners(plan)
            plan.cells = dict(list(before.items())[4:])
            with self.assertRaisesRegex(SystemExit, 'refusing to drop 8 planned cells'):
                preserve_real_owners(plan)


class BuilderOwnershipTest(unittest.TestCase):
    """Exercise both complete planners against landed synthetic owners."""

    def plan(self, builder, modifies=()):
        cells = {(x, z) for x in range(10, 17) for z in range(20, 27)}
        with ExitStack() as stack:
            stack.enter_context(redirect_stdout(io.StringIO()))
            stack.enter_context(mock.patch('floor_reference.floor_reference', return_value=50))
            stack.enter_context(mock.patch('floor_reference.outside_ground',
                                           side_effect=lambda ps, *args: dict.fromkeys(ps, 49)))
            if builder == 'feature':
                spec = build_spec(floor_y=50)
                spec['modifies'] = list(modifies)
                return F.build(spec, footprints={'A': cells}, world=_StoneWorld())
            index = mock.Mock()
            index.cells.return_value = dict.fromkeys(cells, 0)
            index.buildings = [(None, {'osm_way_id': 99})]
            stack.enter_context(mock.patch.object(H.osm_footprints, 'OSMIndex', return_value=index))
            stack.enter_context(mock.patch.object(H.osm_footprints, 'guard', return_value={'outside': {}}))
            stack.enter_context(mock.patch.object(H, 'fresh_planning_world', return_value=_StoneWorld()))
            spec = {'name': 'new_house', 'ways': {'99': 'A'}, 'roofs': {'A': 'brick'},
                    'groups': [{'nos': ['A'], 'front': 'S'}], 'floor_min': 50,
                    'modifies': list(modifies)}
            temp = stack.enter_context(tempfile.TemporaryDirectory())
            path = Path(temp) / 'house.json'
            path.write_text(json.dumps(spec))
            return H.build(H.load_spec(path))

    def test_both_planners_refuse_a_registered_overlapping_build(self):
        for builder in ('house', 'feature'):
            with self.subTest(builder=builder), JournalWorld() as world:
                base = self.plan(builder)
                positions = [q for q, st in base.cells.items()
                             if st != 'minecraft:air' and q not in base.keep][:8]
                self.assertEqual(len(positions), 8)
                world.build('earlier_terrace', 'feature', dict.fromkeys(positions, 'minecraft:gold_block'))
                journal = world.reg.journal_path.read_bytes()
                with self.assertRaisesRegex(SystemExit, 'earlier_terrace: 8 cells'):
                    self.plan(builder)
                self.assertEqual(world.reg.journal_path.read_bytes(), journal)

    def test_both_planners_discount_a_scheduled_ground_undo_and_never_apply_with_it(self):
        for builder, module in (('house', H), ('feature', F)):
            with self.subTest(builder=builder), JournalWorld() as world:
                base = self.plan(builder)
                positions = [q for q, st in base.cells.items()
                             if st != 'minecraft:air' and q not in base.keep][:8]
                world.seed((0, 0), ghost_ground=True)
                world.build('ground_0', 'ground', dict.fromkeys(positions, 'minecraft:gold_block'),
                            cell=(0, 0))
                with self.assertRaisesRegex(SystemExit, 'ground_0: 8 cells'):
                    self.plan(builder)
                with previewing_undone(['ground_0']):
                    self.assertEqual(self.plan(builder).cells, base.cells)
                    path = world.root / 'spec.json'
                    path.write_text('{}')
                    with mock.patch.object(module, 'load_spec', return_value={'name': base.name}), \
                            mock.patch('building_joins.recorded', return_value=[]), \
                            mock.patch('building_joins.require_ready'), \
                            self.assertRaisesRegex(SystemExit, 'dry-run preview only'):
                        module.run(path, do_apply=True)

    def test_feature_margin_water_survives_and_readback_expects_preservation(self):
        from site_kit import readback
        margin = {(8, y, z): f'minecraft:water[level={y - 51}]'
                  for y in (51, 52) for z in range(20, 24)}
        inside = (10, 52, 20)
        with JournalWorld() as world:
            pond = {**margin, inside: 'minecraft:water'}
            world.build('pond', 'feature', pond)
            output = io.StringIO()
            with mock.patch('floor_reference.floor_reference', return_value=50), redirect_stdout(output):
                spec = build_spec(floor_y=50)
                spec['modifies'] = ['pond']
                plan = F.build(spec, footprints={'A': {(x, z) for x in range(10, 17)
                                                      for z in range(20, 27)}}, world=_StoneWorld())
            self.assertTrue(margin.keys().isdisjoint(plan.cells))
            self.assertNotEqual(plan.cells[inside], 'minecraft:water')
            self.assertIn('preserved neighbours: 8 expected positions', output.getvalue())
            for z in range(20, 24):
                self.assertIn(f'margin water skipped: x=8, z={z}; y=[51, 52]; owner=pond', output.getvalue())
            receipt = world.build(plan.name, 'feature', plan.cells, payload=plan, modifies=('pond',))
            self.assertEqual(receipt.mismatches, 0)
            self.assertEqual(world.blocks.read_many(margin), margin)
            self.assertEqual(world.blocks.read(inside), plan.cells[inside])
            report = readback(plan, SimpleNamespace(block=lambda x, y, z: world.blocks.read((x, y, z))))
            self.assertEqual(report['mismatches'], 0)
            self.assertEqual(report['expected_preserved']['positions'], 8)
            self.assertEqual(report['expected_preserved']['owners'], {'pond': 8})
            self.assertEqual(report['planned'], len(plan.cells))

    def test_both_planners_allow_beside_intentional_same_plan_and_undone_builds(self):
        for builder in ('house', 'feature'):
            for reason in ('beside', 'intentional', 'same_plan', 'undone'):
                with self.subTest(builder=builder, reason=reason), JournalWorld() as world:
                    base = self.plan(builder)
                    positions = [q for q, st in base.cells.items()
                                 if st != 'minecraft:air' and q not in base.keep][:8]
                    name = base.name if reason == 'same_plan' else 'earlier_terrace'
                    old = (dict.fromkeys(((x + 40, y, z) for x, y, z in positions), 'minecraft:gold_block')
                           if reason == 'beside' else dict.fromkeys(positions, 'minecraft:gold_block'))
                    world.build(name, 'feature', old)
                    if reason == 'undone':
                        world.reg.change(Undo(name), world.apply)
                    result = self.plan(builder, modifies=[name] if reason == 'intentional' else [])
                    self.assertEqual(result.cells, base.cells)
