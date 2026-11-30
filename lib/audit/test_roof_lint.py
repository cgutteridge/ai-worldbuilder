#!/usr/bin/env python3
"""Unit tests for the roof ridge-jog and stair-shape lint (no world / OSM access).

  python3 scripts/run_tests.py --only test_roof_lint
"""
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from roof_geometry import stair_shape_from_neighbours
from roof_lint import (
    live_rule_mismatches,
    live_stair_cells,
    main as lint_main,
    plan_vs_live_shapes,
    ridge_jogs,
    report_plan,
    roof_cells,
    roof_gap_count,
    roof_gaps,
    stair_shape_mismatches,
)

T = 'minecraft:deepslate_tile'


def gable(cells, ridge_x, z0, z1, y=50, half=4, cap=f'{T}s'):
    """A ridge-on-x gable over rows z0..z1: stairs rising to a full-block ridge at ridge_x."""
    for z in range(z0, z1 + 1):
        cells[(ridge_x, y, z)] = cap
        for d in range(1, half + 1):
            cells[(ridge_x - d, y - d, z)] = f'{T}_stairs[facing=east,half=bottom]'
            cells[(ridge_x + d, y - d, z)] = f'{T}_stairs[facing=west,half=bottom]'
    return cells


class RidgeJogTest(unittest.TestCase):
    def test_woodland_plants_do_not_hide_a_roof_ridge(self):
        cells = gable({}, 10, 0, 8)
        for z, state in enumerate(('short_dry_grass', 'tall_dry_grass', 'bush',
                                   'leaf_litter[facing=east,segment_amount=4]')):
            cells[(10, 51, z)] = f'minecraft:{state}'
        self.assertEqual(ridge_jogs(cells), [])

    def test_straight_gable_is_clean(self):
        self.assertEqual(ridge_jogs(gable({}, 10, 0, 8)), [])

    def test_stepped_segments_jog(self):
        # one pair squared as segments whose ridge moves 2 east
        cells = gable(gable({}, 10, 0, 4), 12, 5, 9)
        jogs = ridge_jogs(cells)
        self.assertEqual(len(jogs), 1)
        self.assertEqual((jogs[0]['axis'], jogs[0]['shift']), ('x', -2))

    def test_party_wall_stagger_is_allowed(self):
        # terrace houses may stagger at a 2-wide brick parapet across the ridge
        cells = gable({}, 10, 0, 4)
        for d in (0, 1):
            cells[(10 + d, 50, 5)] = 'minecraft:bricks'
        for d in range(1, 5):
            cells[(10 - d, 50 - d, 5)] = f'{T}_stairs[facing=east,half=bottom]'
            cells[(11 + d, 50 - d, 5)] = f'{T}_stairs[facing=west,half=bottom]'
        gable(cells, 12, 6, 9)
        self.assertEqual(ridge_jogs(cells), [])

    def test_chimney_does_not_hide_a_jog(self):
        cells = gable(gable({}, 10, 0, 4), 12, 5, 9)
        cells[(10, 51, 4)] = 'minecraft:bricks'
        self.assertEqual(len(ridge_jogs(cells)), 1)

    def test_ridge_that_drifts_a_block_every_two_rows_is_a_rotated_roof_not_a_jog(self):
        cells = {}
        for z, ridge_x in enumerate((10, 10, 11, 11, 12, 12, 13, 13)):
            gable(cells, ridge_x, z, z)
        self.assertEqual(ridge_jogs(cells), [])

    def test_one_block_step_between_two_straight_runs_is_still_a_jog(self):
        cells = gable(gable({}, 10, 0, 4), 11, 5, 9)
        self.assertEqual(len(ridge_jogs(cells)), 1)

    def test_diagonal_crest_edge_stair_or_slab_is_not_a_jog(self):
        """West Building: one 3-wide crest at x 10..12 in both rows. The crest edge is a stair
        in one row and a corner slab in the next, so the stair ends sit a block apart."""
        up = f'{T}_stairs[facing=east,half=bottom]'
        down = f'{T}_stairs[facing=west,half=bottom]'
        slab = f'{T}_slab[type=bottom]'
        cells = {}
        for z, (left, right) in ((0, (up, slab)), (1, (slab, down))):
            cells[(10, 50, 0 + z)] = left
            cells[(11, 50, z)] = f'{T}s'
            cells[(12, 50, z)] = right
            for d in (1, 2):
                cells[(10 - d, 50 - d, z)] = up
                cells[(12 + d, 50 - d, z)] = down
        # the lone stair at crest height counts as the ridge's end in row 0 and the slab does in row 1
        self.assertEqual(ridge_jogs(cells), [])

    def test_ridge_along_x_is_checked_too(self):
        cells = {}
        for x, rz in ((0, 10), (1, 10), (2, 13), (3, 13)):
            cells[(x, 50, rz)] = f'{T}s'
            for d in range(1, 5):
                cells[(x, 50 - d, rz - d)] = f'{T}_stairs[facing=south,half=bottom]'
                cells[(x, 50 - d, rz + d)] = f'{T}_stairs[facing=north,half=bottom]'
        self.assertEqual([j['axis'] for j in ridge_jogs(cells)], ['z'])


class StairShapeFromNeighboursTest(unittest.TestCase):
    """Seam: vanilla same-Y neighbour rule (#169)."""

    def test_outer_right_from_front_neighbour(self):
        adj = {'east': ('south', 'bottom'), 'west': None, 'north': None, 'south': None}
        self.assertEqual(
            stair_shape_from_neighbours('east', 'bottom', adj), 'outer_right')

    def test_outer_left_from_front_neighbour(self):
        adj = {'east': ('north', 'bottom'), 'west': None, 'north': None, 'south': None}
        self.assertEqual(
            stair_shape_from_neighbours('east', 'bottom', adj), 'outer_left')

    def test_inner_right_from_behind_neighbour(self):
        adj = {'west': ('south', 'bottom'), 'east': None, 'north': None, 'south': None}
        self.assertEqual(
            stair_shape_from_neighbours('east', 'bottom', adj), 'inner_right')

    def test_inner_left_from_behind_neighbour(self):
        adj = {'west': ('north', 'bottom'), 'east': None, 'north': None, 'south': None}
        self.assertEqual(
            stair_shape_from_neighbours('east', 'bottom', adj), 'inner_left')

    def test_straight_run_and_non_stair_neighbours(self):
        adj = {'east': ('south', 'bottom'), 'west': ('south', 'bottom'),
               'north': None, 'south': None}
        self.assertEqual(
            stair_shape_from_neighbours('south', 'bottom', adj), 'straight')
        adj_slab = {'east': None, 'west': ('south', 'bottom'),
                    'north': None, 'south': None}
        self.assertEqual(
            stair_shape_from_neighbours('south', 'bottom', adj_slab), 'straight')

    def test_conflicting_check_side_forces_straight(self):
        # Behind faces south, but south neighbour faces the same way as us.
        adj = {'west': ('south', 'bottom'), 'south': ('east', 'bottom'),
               'east': None, 'north': None}
        self.assertEqual(
            stair_shape_from_neighbours('east', 'bottom', adj), 'straight')

    def test_different_half_is_ignored(self):
        adj = {'east': ('south', 'top'), 'west': None, 'north': None, 'south': None}
        self.assertEqual(
            stair_shape_from_neighbours('east', 'bottom', adj), 'straight')


class StairShapeMismatchLintTest(unittest.TestCase):
    def test_cli_reports_shape_mismatch_and_returns_failure(self):
        import roof_lint
        cells = {
            (0, 50, 0): f'{T}_stairs[facing=east,half=bottom,shape=straight]',
            (1, 50, 0): f'{T}_stairs[facing=south,half=bottom,shape=straight]',
        }
        output = io.StringIO()
        with mock.patch.object(sys, 'argv', ['roof_lint.py', 'unit-roof']), \
                mock.patch.object(roof_lint, '_load', return_value=cells), \
                redirect_stdout(output):
            self.assertEqual(roof_lint.main(), 1)
        self.assertIn('1 stair-shape mismatch(es)', output.getvalue())
        self.assertIn('expected=outer_right', output.getvalue())

    def test_matching_outer_plan_is_clean(self):
        cells = {
            (0, 50, 0): f'{T}_stairs[facing=east,half=bottom,shape=outer_right]',
            (1, 50, 0): f'{T}_stairs[facing=south,half=bottom,shape=straight]',
        }
        self.assertEqual(stair_shape_mismatches(cells), [])

    def test_wrong_planned_shape_is_reported(self):
        cells = {
            (0, 50, 0): f'{T}_stairs[facing=east,half=bottom,shape=straight]',
            (1, 50, 0): f'{T}_stairs[facing=south,half=bottom,shape=straight]',
        }
        bad = stair_shape_mismatches(cells)
        self.assertEqual(len(bad), 1)
        self.assertEqual(bad[0]['expected'], 'outer_right')
        self.assertEqual(bad[0]['planned'], 'straight')

    def test_straight_gable_plan_has_no_shape_mismatches(self):
        cells = gable({}, 10, 0, 4)
        # gable helper omits shape= → defaults to straight; same-Y neighbours face
        # the same way along each row, so expected is straight.
        self.assertEqual(stair_shape_mismatches(cells), [])


def _stair(facing, shape='straight', mat='brick'):
    return f'minecraft:{mat}_stairs[facing={facing},half=bottom,shape={shape},waterlogged=false]'


class LiveStairAuditTest(unittest.TestCase):
    """The apply readback ignores stair shape; the live audit compares it with the plan and the rule."""

    def plan(self):
        # an outer corner: a north-facing stair with a west-facing stair in front (north) of it
        return {(5, 60, 5): _stair('north', 'outer_left'), (5, 60, 4): _stair('west'), (9, 60, 9): 'minecraft:bricks'}

    def test_live_reader_collects_only_stairs_in_the_box_around_the_plan(self):
        world = {**self.plan(), (6, 60, 5): _stair('south', mat='stone'), (30, 60, 30): _stair('east')}
        live = live_stair_cells(self.plan(), lambda x, y, z: world.get((x, y, z)))
        self.assertEqual(set(live), {(5, 60, 5), (5, 60, 4), (6, 60, 5)})     # any material, near the plan only

    def test_a_world_that_matches_the_plan_and_the_rule_is_clean(self):
        planned = self.plan()
        live = live_stair_cells(planned, lambda x, y, z: planned.get((x, y, z)))
        self.assertEqual(plan_vs_live_shapes(planned, live), [])
        self.assertEqual(stair_shape_mismatches(live), [])

    def test_a_rewritten_shape_and_a_lost_stair_are_reported(self):
        planned = self.plan()
        world = dict(planned)
        world[5, 60, 5] = _stair('north', 'straight')          # game rewrote the corner
        world[5, 60, 4] = 'minecraft:air'                      # and a stair went missing
        live = live_stair_cells(planned, lambda x, y, z: world.get((x, y, z)))
        drift = {(m['x'], m['y'], m['z']): m for m in plan_vs_live_shapes(planned, live)}
        self.assertEqual(drift[5, 60, 5]['live'], ('north', 'bottom', 'straight'))
        self.assertEqual(drift[5, 60, 4]['live'], None)

    def test_a_live_stair_next_to_another_materials_stair_is_judged_by_the_rule(self):
        # a stone stair in front, turned west, must make the brick stair an outer corner: material is irrelevant
        live = {(5, 60, 5): _stair('north', 'straight'), (5, 60, 4): _stair('west', mat='stone')}
        expected = {(m['x'], m['y'], m['z']): m['expected'] for m in stair_shape_mismatches(live)}
        self.assertEqual(expected[5, 60, 5], 'outer_left')

    def test_a_stair_at_the_edge_of_the_box_is_not_judged_against_neighbours_that_were_never_read(self):
        planned = {(5, 60, 5): _stair('north')}
        # a correctly shaped outer corner two cells away from the plan, whose neighbour sits outside the box
        world = {(5, 60, 5): _stair('north'), (5, 60, 7): _stair('north', 'outer_left'), (5, 60, 6): _stair('west')}
        live = live_stair_cells(planned, lambda x, y, z: world.get((x, y, z)))
        near = {(m['x'], m['y'], m['z']) for m in live_rule_mismatches(planned, live)}
        self.assertNotIn((5, 60, 7), near)

    def test_the_whole_box_is_warmed_once_and_a_state_without_properties_is_not_a_stair(self):
        planned = self.plan()
        warmed = []
        world = {**planned, (6, 60, 5): 'minecraft:brick_stairs'}      # no properties: not read as a stair here
        live = live_stair_cells(planned, lambda x, y, z: world.get((x, y, z)), prefetch=warmed.extend)
        self.assertEqual(len(warmed), len(set(warmed)))
        self.assertIn((5, 60, 5), warmed)
        self.assertNotIn((6, 60, 5), live)

    def test_the_live_command_reports_drift_and_exits_nonzero(self):
        planned = self.plan()
        world = dict(planned)
        world[5, 60, 5] = _stair('north', 'straight')
        fake = mock.Mock(block=lambda x, y, z: world.get((x, y, z)), prefetch=lambda positions: None)
        out = io.StringIO()
        with mock.patch('roof_lint._load', return_value=planned), \
                mock.patch('site_kit.fresh_planning_world', return_value=fake) as fresh, \
                mock.patch.object(sys, 'argv', ['roof_lint.py', '--live', 'demo']), redirect_stdout(out):
            code = lint_main()
        self.assertEqual(code, 1)
        self.assertTrue(fresh.call_args.kwargs.get('strict'))        # a failed flush must stop the audit
        self.assertIn('1 differ from the plan', out.getvalue())
        self.assertIn('planned=(\'north\', \'bottom\', \'outer_left\') live=(\'north\', \'bottom\', \'straight\')',
                      out.getvalue())
        world[5, 60, 5] = planned[5, 60, 5]
        out = io.StringIO()
        with mock.patch('roof_lint._load', return_value=planned), \
                mock.patch('site_kit.fresh_planning_world', return_value=fake), \
                mock.patch.object(sys, 'argv', ['roof_lint.py', '--live', 'demo']), redirect_stdout(out):
            self.assertEqual(lint_main(), 0)


class DryPlanLintTest(unittest.TestCase):
    """Lint real Build plans with synthetic inputs; never require a recorded/live build."""

    def setUp(self):
        from feature_build_fixtures import start_lidar_fixture, stop_lidar_fixture
        start_lidar_fixture()
        self.addCleanup(stop_lidar_fixture)

    def build(self):
        from feature_build import Build
        from feature_build_fixtures import _StoneWorld, build_spec
        self.spec = build_spec(kind='pitched', material='deepslate_tile')
        with redirect_stdout(io.StringIO()):
            return Build(self.spec, footprints={'A': {(x, z) for x in range(9) for z in range(7)}},
                         world=_StoneWorld(), aerial_rgb={}).build()

    def test_reports_a_build_plan_before_any_apply(self):
        plan = self.build()
        out = io.StringIO()
        with redirect_stdout(out), \
                mock.patch('site_kit.apply', side_effect=AssertionError('apply')), \
                mock.patch('roof_lint._load', side_effect=AssertionError('journal plan')):
            self.assertFalse(report_plan(plan.name, plan.cells,
                                         roof=roof_cells(plan.cells, self.spec['roofs'])))
        self.assertIn('0 gap column(s) where stairs meet', out.getvalue())

    def test_bad_dry_plan_uses_the_recorded_diagnostics_and_gap_detector(self):
        plan = self.build()
        plan.cells.update(gable(gable({}, 30, 0, 4, y=80), 32, 5, 9, y=80))
        plan.cells.update({(60, 80, 0): _stair('east', mat='deepslate_tile'),
                           (61, 80, 0): _stair('south', mat='deepslate_tile')})
        # Back-to-back stairs leave a half-block slot inside a level layer.
        slot = {(70, 80, 0): _stair('west', mat='deepslate_tile'),
                (71, 80, 0): _stair('east', mat='deepslate_tile')}
        plan.cells.update(slot)
        self.assertEqual(roof_gaps(slot), {(70, 0), (71, 0)})
        self.assertEqual(roof_gap_count(slot), 4)
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertTrue(report_plan(plan.name, plan.cells,
                                        roof=roof_cells(plan.cells, self.spec['roofs'])))
        self.assertIn('1 ridge jog(s)', out.getvalue())
        self.assertIn('1 stair-shape mismatch(es)', out.getvalue())
        self.assertIn('facing=east planned=straight expected=outer_right', out.getvalue())
        self.assertRegex(out.getvalue(), r'[1-9][0-9]* gap column\(s\) where stairs meet')

    def test_spec_cli_constructs_build_from_saved_regions_without_apply_or_flush(self):
        import feature_build
        from feature_build_fixtures import _StoneWorld, valid_spec
        real_build = feature_build.Build
        spec = valid_spec()
        spec['roofs']['A'] = {'kind': 'pitched', 'material': 'brick'}
        made = []

        def fixture_build(spec, *, world):
            builder = real_build(spec, footprints={'A': {(x, z) for x in range(9) for z in range(7)}},
                                 world=world, aerial_rgb={})
            made.append(builder)
            return builder

        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / 'fixture.json'
            path.write_text(json.dumps(spec))
            out = io.StringIO()
            with mock.patch('feature_build.Build', side_effect=fixture_build), \
                    mock.patch('site_kit.planning_world', return_value=_StoneWorld()) as saved, \
                    mock.patch('site_kit.fresh_planning_world', side_effect=AssertionError('flush')), \
                    mock.patch('site_kit.apply', side_effect=AssertionError('apply')), \
                    mock.patch('roof_lint._load', side_effect=AssertionError('recorded plan')), \
                    mock.patch.object(sys, 'argv', ['roof_lint.py', '--spec', str(path)]), \
                    redirect_stdout(out):
                self.assertEqual(lint_main(), 0)
        self.assertEqual(len(made), 1)
        saved.assert_called_once_with()
        self.assertIn('demo: 0 gap column(s)', out.getvalue())
        self.assertIn('1 build(s): no ridge jogs, 0 stair-shape mismatches', out.getvalue())

    def test_spec_cannot_silently_select_recorded_or_live_modes(self):
        for args in (['--live'], ['--all'], ['recorded']):
            with self.subTest(args=args), \
                    mock.patch.object(sys, 'argv', ['roof_lint.py', '--spec', 'fixture.json', *args]), \
                    mock.patch('roof_lint._load_spec') as load, \
                    mock.patch('sys.stderr', io.StringIO()), self.assertRaises(SystemExit) as error:
                lint_main()
            self.assertEqual(error.exception.code, 2)
            load.assert_not_called()

    def test_repeatable_spec_reports_each_plan_and_fails_for_a_gap(self):
        import roof_lint
        plan = self.build()
        slot = {(70, 80, 0): _stair('west'), (71, 80, 0): _stair('east')}
        out = io.StringIO()
        with mock.patch.object(sys, 'argv', ['roof_lint.py', '--spec', 'a.json', '--spec', 'b.json']), \
                mock.patch.object(roof_lint, '_load_spec', side_effect=[(plan, {}), (plan, slot)]) as load, \
                redirect_stdout(out):
            self.assertEqual(lint_main(), 1)
        self.assertEqual(load.call_args_list, [mock.call('a.json'), mock.call('b.json')])
        self.assertIn('0 gap column(s)', out.getvalue())
        self.assertIn('2 gap column(s)', out.getvalue())

    def test_spec_logging_keeps_the_feature_name_from_the_named_spec(self):
        from step_log import route_args
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            path = root / 'site/builds/fixture.json'
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps({'name': 'unit_feature'}))
            target = route_args('roof_lint.py', ['--world', 'fixture', '--spec',
                                               'site/builds/fixture.json'], root=root)
        self.assertEqual(target['feature'], 'unit_feature')

    def test_roof_selection_includes_overrides_and_excludes_other_materials(self):
        cells = {(0, 0, 0): 'minecraft:bricks', (1, 0, 0): _stair('east', mat='stone_brick'),
                 (2, 0, 0): 'minecraft:deepslate_tile_slab[type=bottom]',
                 (3, 0, 0): 'minecraft:glass'}
        roofs = {'A': {'material': 'brick', 'zone_materials': {'44': 'stone_brick'},
                        'material_regions': [{'material': 'deepslate_tile'}]}}
        self.assertEqual(set(roof_cells(cells, roofs)), set(cells) - {(3, 0, 0)})

    def load_fixture(self, spec, footprints, zone_data):
        """Exercise the spec loader and real Build with injected synthetic evidence."""
        import feature_build
        import roof_lint
        from feature_build_fixtures import _StoneWorld
        real_build = feature_build.Build

        def fixture_build(spec, *, world):
            return real_build(spec, footprints=footprints, world=world,
                              zone_data=zone_data, aerial_rgb={})

        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / 'fixture.json'
            path.write_text(json.dumps(spec))
            with mock.patch('feature_build.Build', side_effect=fixture_build), \
                    mock.patch('site_kit.planning_world', return_value=_StoneWorld()), \
                    mock.patch('site_kit.fresh_planning_world', side_effect=AssertionError('flush')), \
                    mock.patch('feature_roof_zones.metres_aod_to_y', side_effect=int), \
                    mock.patch('feature_volumes.y_to_metres_aod', side_effect=float), \
                    redirect_stdout(io.StringIO()):
                return roof_lint._load_spec(path)

    def test_material_region_without_override_lints_a_real_build(self):
        from feature_build_fixtures import PitchedZonesFixture
        fixture = PitchedZonesFixture()
        fixture.setUp()
        spec = fixture._spec('pitched', [48], material='deepslate_tile')
        spec['roofs']['A']['material_regions'] = [
            {'level': 48, 'polygon': [[10, 20], [19, 20], [19, 25], [10, 25]]}]
        plan, roof = self.load_fixture(spec, {'A': fixture.cells}, fixture.ridge_zone_data)
        self.assertTrue(roof)
        self.assertTrue(set(roof) <= set(plan.cells))
        self.assertTrue(all('deepslate_tile' in state for state in roof.values()))

    def test_spec_lint_includes_pitched_volume_override_material(self):
        import numpy as np
        from feature_build_fixtures import valid_spec
        spec = valid_spec()
        spec['volumes'] = {'A': [{'polygon': [[15, 21], [19, 21], [19, 24], [15, 24]],
                                  'kind': 'pitched', 'storeys': 2, 'material': 'deepslate_tile'}]}
        data = {'A.v1': {'dsm': np.full((7, 8), 52.5),
                         'ground_y': np.full((7, 8), 50), 'x0': 13, 'z0': 19}}
        plan, roof = self.load_fixture(
            spec, {'A': {(x, z) for x in range(10, 15) for z in range(20, 25)}}, data)
        volume_roof = {pos: state for pos, state in plan.cells.items() if 'deepslate_tile' in state}
        self.assertTrue(volume_roof)
        self.assertTrue(any('_stairs' in state for state in volume_roof.values()))
        self.assertEqual({pos: state for pos, state in roof.items() if 'deepslate_tile' in state},
                         volume_roof)


if __name__ == '__main__':
    unittest.main()
