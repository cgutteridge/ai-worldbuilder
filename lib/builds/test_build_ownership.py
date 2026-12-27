"""Synthetic journal regressions for building plans meeting earlier owners."""
import contextlib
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
from floaters import cell_glitches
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

    def test_owned_tree_conflicts_still_count_for_margin_fills_and_footprint_clears(self):
        for state, columns in (('minecraft:bricks', set()),
                               ('minecraft:air', {(x, 0) for x in range(8)})):
            with self.subTest(state=state), JournalWorld() as world:
                plan = self.plan(state=state)
                world.seed((0, 0), ground=True, y=59)
                world.build('planted_birches', 'trees', dict.fromkeys(plan.cells, 'minecraft:birch_log'))
                with self.assertRaisesRegex(SystemExit, 'planted_birches: 8 cells'):
                    preserve_real_owners(plan, modifiable_columns=columns)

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


# (west-facing column, west-facing floor) to the refused step for order (A, B), then (B, A); see
# BuilderOwnershipTest.build_facing. Step 1 is the second house, step 2 the first house's reapply, so
# at step 2 both stand with clear doors. None: the order builds and reapplies.
UNEQUAL = {(18, 49): (2, 1), (18, 51): (1, 2), (19, 49): (2, 1), (19, 51): (1, 2),
           (20, 49): (None, None), (20, 51): (1, 2)}


class BuilderOwnershipTest(unittest.TestCase):
    """Exercise both complete planners against landed synthetic owners."""

    def plan(self, builder, modifies=(), *, name='new_house', x0=10, z0=20, neighbours=(), front='S',
             floor=50):
        cells = {(x, z) for x in range(x0, x0 + 7) for z in range(z0, z0 + 7)}
        with ExitStack() as stack:
            stack.enter_context(redirect_stdout(io.StringIO()))
            stack.enter_context(mock.patch('floor_reference.floor_reference', return_value=floor))
            stack.enter_context(mock.patch('floor_reference.outside_ground',
                                           side_effect=lambda ps, *args: dict.fromkeys(ps, 49)))
            if builder == 'feature':
                spec = build_spec(floor_y=50)
                spec['modifies'] = list(modifies)
                return F.build(spec, footprints={'A': cells}, world=_StoneWorld())
            index = mock.Mock()
            index.cells.return_value = {**dict.fromkeys(cells, 0), **dict.fromkeys(neighbours, 1)}
            index.buildings = [(None, {'osm_way_id': 99}), (None, {'osm_way_id': 100})]
            stack.enter_context(mock.patch.object(H.osm_footprints, 'OSMIndex', return_value=index))
            stack.enter_context(mock.patch.object(H.osm_footprints, 'guard', return_value={'outside': {}}))
            stack.enter_context(mock.patch.object(H, 'fresh_planning_world', return_value=_StoneWorld()))
            spec = {'name': name, 'ways': {'99': 'A'}, 'roofs': {'A': 'brick'},
                    'groups': [{'nos': ['A'], 'front': front}], 'floor_min': floor,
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

    def test_a_later_house_plan_leaves_the_earlier_doorway_open_and_names_it(self):
        from entrance_approach import door_clearance
        footprint = {(x, z) for x in range(10, 17) for z in range(20, 27)}
        with JournalWorld() as world:
            first = self.plan('house', name='first_house')
            world.build(first.name, 'feature', first.cells)
            clearance, _ = door_clearance(world.reg.owner_states([(0, 0)]), foot=False)
            journal = world.reg.journal_path.read_bytes()
            output = io.StringIO()
            with mock.patch('house_build.print', create=True,
                            side_effect=lambda *args: output.write(' '.join(map(str, args)) + '\n')):
                # Its wall crosses the first front door's approach; its own doors stand clear of it.
                later = self.plan('house', name='later_house', x0=12, z0=28, neighbours=footprint)
            self.assertEqual([q for q in clearance if later.cells.get(q, 'air').removeprefix('minecraft:') != 'air'],
                             [])
            dropped = [q for q, row in later.preserved_neighbours.items()
                       if row['reason'] == 'doorway clearance']
            self.assertTrue(dropped)
            self.assertLessEqual(set(dropped), clearance)
            self.assertEqual(preserved_report(later)['owners']['first_house'], len(later.preserved_neighbours))
            self.assertIn(f'doorway clearance kept: {len(dropped)} planned cells dropped '
                          'for the door of first_house', output.getvalue())
            self.assertEqual(world.reg.journal_path.read_bytes(), journal)

    def build_facing(self, x0, floor, order):
        """Build and reapply two facing houses; after each build, patrol every landed door.

        @returns: the step (0-3 along ``order`` twice) refused for a doorway, or None when all build
        """
        def cells(west):
            return {(x, z) for x in range(west, west + 7) for z in range(20, 27)}

        houses = {'A': dict(x0=10, front='E', neighbours=cells(x0)),
                  'B': dict(x0=x0, front='W', floor=floor, neighbours=cells(10))}
        doors = {}
        with JournalWorld() as world:
            for step, name in enumerate(order * 2):
                try:
                    plan = self.plan('house', name=name, **houses[name])
                except SystemExit as refusal:
                    self.assertIn('doorway clearance', str(refusal))
                    return step
                world.build(name, 'feature', plan.cells, modifies=('A', 'B'))
                doors.update({q: state for q, state in plan.cells.items()
                              if '_door[' in state and 'half=lower' in state})
                read = lambda x, y, z: world.blocks.read((x, y, z))
                self.assertEqual([row for q in doors for row in cell_glitches(read, *q, read(*q))
                                  if row['kind'] == 'door_to_wall'], [], f'after step {step} ({name})')
        return None

    def test_level_facing_houses_build_in_either_order_with_clear_doors(self):
        for x0 in (18, 19, 20, 21):
            for order in (('A', 'B'), ('B', 'A')):
                with self.subTest(x0=x0, order=order):
                    self.assertIsNone(self.build_facing(x0, 50, order))

    def test_unequal_facing_houses_refuse_the_order_that_would_block_a_door(self):
        # (gap column, west-facing floor): the step refused for each order.
        for (x0, floor), expected in UNEQUAL.items():
            for order, step in zip((('A', 'B'), ('B', 'A')), expected):
                with self.subTest(x0=x0, floor=floor, order=order):
                    self.assertEqual(self.build_facing(x0, floor, order), step)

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

    def test_feature_clears_unowned_margin_without_erasing_neighbour_trees_or_decor(self):
        from site_kit import PlannedWorld, readback

        footprint = {(x, z) for x in range(10, 17) for z in range(128, 135)}
        trees = {(x, 51, 127): 'minecraft:birch_log' for x in range(10, 16)}
        trees.update({(x, 52, 127): 'minecraft:birch_leaves[persistent=true]' for x in range(10, 16)})
        decor = {(x, 51, 126): 'minecraft:lantern' for x in range(10, 16)}
        ordinary_clear = (16, 51, 127)
        inside = (10, 52, 128)
        spec = build_spec(floor_y=50)
        spec['modifies'] = ['planted_birches']
        with JournalWorld() as world, mock.patch('floor_reference.floor_reference', return_value=50), \
                redirect_stdout(io.StringIO()):
            world.seed((0, 0), ground=True)
            tree_plan = {**trees, inside: 'minecraft:birch_leaves[persistent=true]'}
            world.build('planted_birches', 'trees', tree_plan, cell=(0, 0))
            world.build('street_furniture', 'decor', decor, cell=(0, 0))
            world.blocks.write_many({ordinary_clear: 'minecraft:cobweb'})
            saved = PlannedWorld(SimpleNamespace(cells={**tree_plan, **decor, ordinary_clear: 'minecraft:cobweb'}),
                                 _StoneWorld())
            plan = F.build(spec, footprints={'A': footprint}, world=saved)
            self.assertTrue(trees.keys().isdisjoint(plan.cells))
            self.assertTrue(decor.keys().isdisjoint(plan.cells))
            self.assertEqual({(x, z) for x, _y, z in plan.cells if (x, z) in footprint}, footprint)
            self.assertEqual(plan.cells[inside], 'minecraft:bricks')
            self.assertEqual(plan.cells[ordinary_clear], 'minecraft:air')
            receipt = world.build(plan.name, 'feature', plan.cells, payload=plan, modifies=spec['modifies'])
            self.assertEqual(receipt.mismatches, 0)
            self.assertEqual(world.blocks.read_many(trees.keys() | decor.keys()), trees | decor)
            self.assertEqual(world.blocks.read(ordinary_clear), 'minecraft:air')
            report = readback(plan, SimpleNamespace(block=lambda x, y, z: world.blocks.read((x, y, z))))
            self.assertEqual(report['mismatches'], 0)
            self.assertEqual(report['expected_preserved']['owners'], {'planted_birches': 12, 'street_furniture': 6})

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


class DoorwayClearanceTest(unittest.TestCase):
    """A landed west-facing door, its sill and one step down, met by a later plan."""

    DOOR = 'minecraft:spruce_door[facing=west,half={},hinge=left,open=false]'
    STEP = 'minecraft:stone_brick_stairs[facing=east,half=bottom]'
    OWNED_AIR = (20, 61, 0)
    EARLIER = {(10, 61, 0): DOOR.format('lower'), (10, 62, 0): DOOR.format('upper'),
               (9, 60, 0): 'minecraft:smooth_stone', (8, 59, 0): STEP, OWNED_AIR: 'minecraft:air'}
    SILL = ((9, 61, 0), (9, 62, 0))
    TREAD = ((8, 60, 0), (8, 61, 0))
    FOOT = ((7, 59, 0), (7, 60, 0))

    def later(self, *positions, state='minecraft:bricks'):
        return SimpleNamespace(name='house_b', cells=dict.fromkeys(positions, state))

    @contextlib.contextmanager
    def landed(self):
        with JournalWorld() as world, \
                mock.patch('active_world.world_root', return_value=Path('/synthetic/test-world')):
            world.build('house_a', 'feature', dict(self.EARLIER))
            yield world

    def test_a_small_wall_through_the_sill_or_steps_is_dropped_and_reported(self):
        unrelated = {self.OWNED_AIR, (9, 63, 0), (9, 61, 1)}
        for positions in (self.SILL, self.TREAD):
            with self.subTest(positions=positions), self.landed() as world:
                plan = self.later(*positions, *unrelated)
                journal = world.reg.journal_path.read_bytes()
                preserve_real_owners(plan, doorways=True)
                self.assertEqual(set(plan.cells), unrelated)
                report = preserved_report(plan)
                self.assertEqual(report['owners'], {'house_a': 2})
                self.assertEqual({row['reason'] for row in report['sample'].values()}, {'doorway clearance'})
                self.assertEqual(world.reg.journal_path.read_bytes(), journal)

    def test_a_wall_beyond_the_fringe_limit_is_refused_before_any_write(self):
        with self.landed() as world:
            world.build('house_c', 'feature', {(x, y, z + 8): state for (x, y, z), state in self.EARLIER.items()})
            plan = self.later(*self.SILL, *self.TREAD, (9, 61, 8), (9, 62, 8))
            before = dict(plan.cells)
            journal = world.reg.journal_path.read_bytes()
            with self.assertRaisesRegex(SystemExit, r'doorway clearance(.|\n)*house_a: 4 cells(.|\n)*house_c: 2 cells'):
                preserve_real_owners(plan, doorways=True)
            self.assertEqual(plan.cells, before)
            self.assertEqual(world.reg.journal_path.read_bytes(), journal)

    def test_a_later_door_or_step_in_the_clearance_refuses_and_names_modifies(self):
        for position in (*self.SILL, *self.TREAD):
            with self.subTest(position=position), self.landed() as world:
                plan = self.later(position)
                before = dict(plan.cells)
                journal = world.reg.journal_path.read_bytes()
                with self.assertRaisesRegex(SystemExit, r'door or step cells(.|\n)*house_a: 1 cells'
                                                        r'(.|\n)*modifies array'):
                    preserve_real_owners(plan, keep={position}, doorways=True)
                self.assertEqual(plan.cells, before)
                self.assertEqual(world.reg.journal_path.read_bytes(), journal)
                preserve_real_owners(plan, keep={position}, modifies=['house_a'], doorways=True)
                self.assertEqual(plan.cells, before)

    def test_blocks_at_the_foot_of_a_flight_stay(self):
        for keep in (True, False):
            with self.subTest(keep=keep), self.landed():
                plan = self.later(*self.FOOT)
                before = dict(plan.cells)
                preserve_real_owners(plan, keep=before if keep else (), doorways=True)
                self.assertEqual(plan.cells, before)

    def test_stoop_support_exception_is_unchanged(self):
        with self.landed():
            plan = self.later((9, 60, 0))
            preserve_real_owners(plan, keep={(9, 60, 0)}, doorways=True)
            self.assertEqual(plan.cells, {(9, 60, 0): 'minecraft:bricks'})

    def test_clearing_air_authorised_overlaps_and_departed_doors_are_not_protected(self):
        for reason in ('air', 'modifies', 'same_plan', 'undone', 'preview_undone', 'not_asked'):
            with self.subTest(reason=reason), self.landed() as world:
                plan = self.later(*self.SILL, state='minecraft:air' if reason == 'air' else 'minecraft:bricks')
                if reason == 'same_plan':
                    plan.name = 'house_a'
                if reason == 'undone':
                    world.reg.change(Undo('house_a'), world.apply)
                before = dict(plan.cells)
                with previewing_undone(['house_a'] if reason == 'preview_undone' else []):
                    preserve_real_owners(plan, modifies=['house_a'] if reason == 'modifies' else [],
                                         doorways=reason != 'not_asked')
                self.assertEqual(plan.cells, before)
