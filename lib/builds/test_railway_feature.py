"""Railway feature workflow and normal journal/apply safety, with synthetic inputs."""
from __future__ import annotations

import io
import json
import unittest
from types import SimpleNamespace
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path
from unittest import mock

import numpy as np

import cellmath
from block_store import same_state
import railway_feature as F
import railway_plan as R
import structure_evidence as se
import structure_fixtures as fixtures
from railway_evidence import Line, LevelCrossing, Way, build_lines, classify
from journal_testkit import FakePaced, JournalWorld, LiveApplyCase
from site_kit import Plan, full


def ground(x0=-50, z0=-50, width=180, depth=120):
    terrain = np.full((width, depth), 30.)
    return {'x0': x0, 'z0': z0, 'terrain': terrain, 'h': terrain.copy()}


def line(points=((10, 10), (30, 10)), *, crossings=()):
    return Line('line-one', (tuple(points),), (('w1',),), crossings, (), ())


def spec():
    return F.plan_feature([line()], ground(), (0, 0))


class TestRailwaySpec(unittest.TestCase):
    def test_cell_cli_refuses_osgb_in_each_extract_before_projection(self):
        fixture = Path(__file__).resolve().parents[1] / 'sources/fixtures/railway/osgb-input.geojson'
        with JournalWorld() as jw:
            wgs84 = jw.root / 'wgs84.geojson'
            wgs84.write_text(json.dumps({'type': 'FeatureCollection', 'features': []}))
            for option in ('--railway-extract', '--points-extract', '--roads-extract'):
                with self.subTest(option=option):
                    argv = ['--world', 'unit-test', '--cell', '0,0']
                    for flag in ('--railway-extract', '--points-extract', '--roads-extract'):
                        argv += [flag, str(fixture if flag == option else wgs84)]
                    out = io.StringIO()
                    with mock.patch('script_env.activate_world_from_args'), \
                            mock.patch('world_frame.load_frame', side_effect=AssertionError('projection reached')), \
                            redirect_stderr(out), self.assertRaises(SystemExit) as error:
                        F.main(argv)
                    self.assertEqual(error.exception.code, 2)
                    self.assertIn('EPSG:27700', out.getvalue())
                    self.assertIn('WGS84', out.getvalue())
                    self.assertIn('reference/vector_map/rail_trial_384/*', out.getvalue())
                    self.assertFalse((jw.root / 'site/builds').exists())

    def test_failures_and_invalid_geometry_are_rejected_before_apply(self):
        raw = spec()
        raw['plans'][0]['failures'] = [{'where': [1, 2], 'reason': 'missing ground'}]
        with mock.patch('site_kit.apply') as apply, self.assertRaisesRegex(ValueError, 'missing ground'):
            F.build(raw)
        apply.assert_not_called()
        raw['plans'][0]['failures'] = []
        raw['plans'][0]['rails'][0][3] = 'north_south'
        with self.assertRaisesRegex(ValueError, 'invalid railway plan'):
            F.build(raw)

    def test_plan_is_jsonable_road_surface_and_power_are_preserved(self):
        raw = F.plan_feature([line()], ground(), (0, 0), road_surfaces={(20, 11): 'tarmac'})
        plan = F.build(json.loads(json.dumps(raw)))
        self.assertEqual(plan.cells[(20, 30, 11)], 'minecraft:gray_concrete')
        self.assertEqual(plan.cells[(20, 30, 10)], 'minecraft:stone')
        self.assertEqual(plan.cells[(20, 30, 12)], 'minecraft:gravel')
        self.assertEqual(plan.cells[(20, 29, 10)], 'minecraft:redstone_torch')
        self.assertEqual(plan.cells[(20, 28, 10)], 'minecraft:stone')
        from site_kit import full
        self.assertEqual(plan.cells[(20, 31, 10)], full('powered_rail[shape=east_west,powered=true]'))

    def test_planting_passes_the_readback_comparison_for_a_game_normalised_leaf(self):
        """#469: the game re-labels leaf distance/waterlogged; plan only what it keeps."""
        from site_kit import same
        game_leaf = 'minecraft:oak_leaves[distance=7,persistent=true,waterlogged=false]'
        raw = spec()
        plan_row = raw['plans'][0]
        x, z, surface = next((c[0], c[1], c[3]) for c in plan_row['columns'])
        plan_row['planting'] = [[x, surface + 1, z, 'bush']]
        plan = F.build(json.loads(json.dumps(raw)))
        planted = plan.cells[(x, surface + 1, z)]
        self.assertTrue(same(planted, game_leaf))
        self.assertFalse(same(full('oak_leaves[persistent=true,distance=1]'), game_leaf))

    def test_gaps_write_nothing_and_retain_two_join_ends(self):
        crossing = LevelCrossing('n2', 'line-one', 0, (20, 10), 10, None, None, None, None, None)
        raw = F.plan_feature([line(crossings=(crossing,))], ground(), (0, 0),
                             crossing_roads={'n2': {'highway': 'residential', 'width': '4'}})
        plan = F.build(raw)
        gap = raw['plans'][0]['gaps'][0]
        self.assertEqual(len(gap['ends']), 2)
        omitted = {tuple(q) for q in gap['columns']}
        self.assertFalse({(x, z) for x, _y, z in plan.cells} & omitted)
        saved = F.metadata(json.loads(json.dumps(raw)))['gaps'][0]
        self.assertEqual(saved['line_id'], 'line-one')
        self.assertEqual(saved['ends'], gap['ends'])

    def test_cell_proposal_uses_stable_feature_id_and_not_a_way_as_name(self):
        import world_frame as wf
        frame = wf.WorldFrame({'crs': 'EPSG:27700', 'offsets': {'easting': 440000, 'northing': 110000},
                               'y_offset': 0, 'cell': {'size': 128, 'home': [0, 0]}})
        coords = []
        for x, z in ((10, 10), (30, 10)):
            lat, lon = wf.mc_to_wgs84(x, z, frame)
            coords.append([lon, lat])
        with JournalWorld() as jw:
            path = jw.root/'railway.geojson'
            path.write_text(json.dumps({'type': 'FeatureCollection', 'features': [
                {'type': 'Feature', 'properties': {'railway': 'rail', 'osm_id': '12'},
                 'geometry': {'type': 'LineString', 'coordinates': coords}}]}))
            rows = F.proposal((0, 0), jw.reg, source=path, frame=frame)
            self.assertEqual(rows[0]['id'], 'railway_0_0')
            import cell_registry
            self.assertEqual(cell_registry.candidate_plan_id(rows[0]), 'railway_0_0')
            records = cell_registry.record_feature_candidates(jw.reg, '0,0', rows)
            self.assertEqual([r['id'] for r in records], ['railway_0_0'])

    def test_partial_edge_cell_still_needs_the_next_feature(self):
        with JournalWorld() as jw:
            raw = spec()
            jw.build(raw['name'], 'feature', {(10, 30, 10): 'minecraft:gravel'}, meta=F.metadata(raw))
            self.assertTrue(F.covered((0, 0), jw.reg))
            self.assertFalse(F.covered((-8, 0), jw.reg))

    def test_no_railway_cell_does_not_open_box_extract(self):
        with JournalWorld() as jw:
            path = jw.root / 'empty.geojson'
            path.write_text(json.dumps({'type': 'FeatureCollection', 'features': []}))
            with mock.patch('railway_evidence.extract_railway_box') as box:
                self.assertEqual(F.proposal((0, 0), jw.reg, source=path), [])
            box.assert_not_called()

    def test_covered_neighbour_skips_before_loading_any_evidence_and_undo_clears_it(self):
        raw = spec()
        with JournalWorld() as jw:
            jw.build(raw['name'], 'feature', F.build(raw).cells, cell=(0, 0), meta=F.metadata(raw))
            with mock.patch('world_frame.load_frame', side_effect=AssertionError('must skip')):
                self.assertEqual(F.proposal((1, 0), jw.reg, source=jw.root/'missing'), [])
            self.assertTrue(F.reserved_columns((0, 0), jw.reg))
            from cell_journal import Undo
            jw.reg.change(Undo(raw['name']), jw.apply)
            self.assertFalse(F.covered((1, 0), jw.reg))
            self.assertEqual(F.reserved_columns((0, 0), jw.reg), set())

    def test_neighbouring_box_resumes_recorded_rail_level(self):
        g = ground(x0=-960, width=4096)
        evidence = line(((0, 0), (700, 0)))
        first = F.plan_feature([evidence], g, (0, 0))
        with JournalWorld() as jw:
            jw.build(first['name'], 'feature', F.build(first).cells, cell=(0, 0), meta=F.metadata(first))
            second = F.plan_feature([evidence], g, (2, 0), reg=jw.reg)
            end = first['plans'][0]['joins'][0]['tracks'][0]
            start = second['plans'][0]['rails'][0]
            self.assertEqual(start[:3], [*end['next'][:1], end['level'], end['next'][1]])
            plan = F.build(second)
            self.assertTrue(all(x > first['plans'][0]['box'][2] for x, _y, _z in plan.cells))

    def test_changed_extract_way_membership_keeps_the_recorded_boundary_level(self):
        from railway_evidence import Way, THROUGH, build_lines
        w1 = Way('w1', THROUGH, ((0, 0), (400, 0)), (('railway', 'rail'),))
        w2 = Way('w2', THROUGH, ((400, 0), (800, 0)), (('railway', 'rail'),))
        before_line = build_lines([w1])[0]
        after_line = build_lines([w1, w2])[0]
        self.assertNotEqual(before_line.id, after_line.id)
        g = ground(x0=-960, width=4096)
        first = F.plan_feature([before_line], g, (0, 0))
        end = first['plans'][0]['joins'][0]['tracks'][0]
        with JournalWorld() as jw:
            jw.build(first['name'], 'feature',
                     {(end['at'][0], end['level'], end['at'][1]):
                      'minecraft:powered_rail[shape=east_west,powered=true]'},
                     cell=(0, 0), meta=F.metadata(first))
            g['terrain'][:] = g['h'][:] = 35
            second = F.plan_feature([after_line], g, (2, 0), reg=jw.reg)
            plan = F.build(second)
            rails = sorted(p for p, state in plan.cells.items() if 'rail[' in state)
            self.assertEqual(rails[0], (end['next'][0], end['level'], end['next'][1]))

    def test_changed_extract_cannot_accept_an_unsolvable_ten_block_boundary_jump(self):
        from railway_evidence import Way, THROUGH, build_lines
        w1 = Way('w1', THROUGH, ((0, 0), (400, 0)), (('railway', 'rail'),))
        w2 = Way('w2', THROUGH, ((400, 0), (800, 0)), (('railway', 'rail'),))
        g = ground(x0=-960, width=4096)
        first = F.plan_feature(build_lines([w1]), g, (0, 0))
        with JournalWorld() as jw:
            jw.build(first['name'], 'feature', {(319, 31, 0):
                     'minecraft:powered_rail[shape=east_west,powered=true]'},
                     cell=(0, 0), meta=F.metadata(first))
            g['terrain'][:] = g['h'][:] = 40
            with self.assertRaisesRegex(ValueError, 'join|profile'):
                F.plan_feature(build_lines([w1, w2]), g, (2, 0), reg=jw.reg)

    def test_changed_extract_remaps_paired_track_indices_by_members_and_boundary(self):
        from railway_evidence import Way, THROUGH, build_lines
        w1 = Way('w1', THROUGH, ((0, 0), (400, 0)), (('railway', 'rail'),))
        w2 = Way('w2', THROUGH, ((400, 0), (800, 0)), (('railway', 'rail'),))
        w3 = Way('w3', THROUGH, ((0, 4), (400, 4)), (('railway', 'rail'),))
        before_line = build_lines([w1, w3])[0]
        after_line = build_lines([w1, w2, w3])[0]
        self.assertIn('w1', before_line.track_way_ids[0])
        self.assertIn('w1', after_line.track_way_ids[1])
        g = ground(x0=-960, width=4096)
        first = F.plan_feature([before_line], g, (0, 0))
        with JournalWorld() as jw:
            jw.build(first['name'], 'feature',
                     {(319, 31, z): 'minecraft:powered_rail[shape=east_west,powered=true]'
                      for z in (0, 4)}, cell=(0, 0), meta=F.metadata(first))
            g['terrain'][:] = g['h'][:] = 35
            second = F.plan_feature([after_line], g, (2, 0), reg=jw.reg)
            for track in second['plans'][0]['tracks']:
                self.assertEqual(track['path'][0][0], 320)
                self.assertEqual(track['levels'][0] + 1, 31)

    def test_rail_placement_preserves_a_nonfalling_road_carrier(self):
        plan = Plan('crossing-fixture')
        plan.set(20, 30, 10, 'gray_concrete')
        F.place_rails(plan, [[20, 31, 10, 'east_west',
                             'minecraft:powered_rail[shape=east_west,powered=true]']],
                      [[20, 29, 10]], [[20, 28, 10]])
        self.assertEqual(plan.cells[(20, 30, 10)], 'minecraft:gray_concrete')
        self.assertEqual(plan.cells[(20, 29, 10)], 'minecraft:redstone_torch')

    def test_lidar_mosaic_preserves_offsets_across_cell_edges(self):
        class Cached:
            def heightmap(self, cell):
                tx, tz = cell
                t = np.full((128, 128), 30 + tx + tz)
                return {'x0': tx*128, 'z0': tz*128, 'terrain': t, 'h': t+5,
                        'kind': np.zeros(t.shape, dtype=int)}
        g = F.ground_for_box((120, 120, 130, 130), world=Cached())
        self.assertEqual(g['terrain'].shape, (11, 11))
        self.assertTrue(g['have'].all())
        self.assertEqual(g['terrain'][0, 0], 30)
        self.assertEqual(g['terrain'][-1, -1], 32)
        self.assertEqual(g['h'][-1, -1], 37)

    def test_registry_check_validates_typed_specs(self):
        from cell_journal import Note
        from registry_verify import check_feature_specs
        with JournalWorld() as jw:
            raw = spec()
            jw.reg.change(Note((0, 0), 'plan_feature', 'railway', raw['name']))
            folder = jw.root/'site/builds'
            folder.mkdir(parents=True)
            (folder/(raw['name']+'.json')).write_text(json.dumps(raw))
            self.assertEqual(check_feature_specs(jw.reg, jw.root), [])
            raw['plans'][0]['rails'][0][4] = 'minecraft:air'
            (folder/(raw['name']+'.json')).write_text(json.dumps(raw))
            self.assertTrue(any(r['id'] == 'invalid-spec:'+raw['name'] for r in check_feature_specs(jw.reg, jw.root)))


class TestRailwayChain(unittest.TestCase):
    """A line longer than one 512 box is built by a chain of features (#464)."""

    def setUp(self):
        self.g = ground(x0=-300, width=1700, depth=110)

    @staticmethod
    def east(x0, x1, z=0):
        return Line('east', (((x0, z), (x1, z)),), (('w1',),), (), (), ())

    def land(self, jw, raw):
        jw.build(raw['name'], 'feature', F.build(raw).cells, cell=tuple(raw['cell']), meta=F.metadata(raw))

    def join_cell(self, raw):
        return tuple(raw['plans'][0]['joins'][0]['cell'])

    def test_four_features_cover_the_line_once_and_each_continues_the_last(self):
        evidence = self.east(-100, 1000)
        specs = []
        with JournalWorld() as jw:
            cell = (0, 0)
            while True:
                raw = F.plan_feature([evidence], self.g, cell, reg=jw.reg)
                specs.append(raw)
                joins = raw['plans'][0]['joins']
                if not joins:
                    break
                self.land(jw, raw)
                cell = tuple(joins[0]['cell'])
        self.assertEqual(len(specs), 4)
        owned = [sorted(x for (x, _y, _z), state in F.build(raw).cells.items() if 'rail[' in state)
                 for raw in specs]
        flat = [x for xs in owned for x in xs]
        self.assertEqual(flat, list(range(-100, 1001)))
        levels = {r[1] for raw in specs for r in raw['plans'][0]['rails']}
        self.assertEqual(levels, {31})

    def test_replanning_a_landed_feature_keeps_its_strip_under_a_neighbours_planner_box(self):
        """#575: a neighbour's 512 box overlaps the feature's own territory but it built only part of it."""
        evidence = self.east(-100, 1000)
        with JournalWorld() as jw:
            first = F.plan_feature([evidence], self.g, (0, 0), reg=jw.reg)
            self.land(jw, first)
            second = F.plan_feature([evidence], self.g, self.join_cell(first), reg=jw.reg)
            self.land(jw, second)
            # The neighbour's planner box starts well inside the first feature's territory...
            self.assertLess(second['plans'][0]['box'][0], first['plans'][0]['joins'][0]['tracks'][0]['next'][0] - 100)
            # ...but it built only from the join onwards.
            built = {x for (x, _y, _z) in jw.reg.recorded(second['name'])}
            self.assertEqual(min(built), first['plans'][0]['joins'][0]['tracks'][0]['next'][0])
            from cell_journal import Undo
            jw.reg.change(Undo(first['name']), jw.apply)
            again = F.plan_feature([evidence], self.g, (0, 0), reg=jw.reg)
            self.assertEqual(F.build(again).cells, F.build(first).cells)
            self.assertEqual(again['exclude_boxes'], F.built_boxes(
                next(F.active_railways(jw.reg)), jw.reg))
            for x0, _z0, x1, _z1 in again['exclude_boxes']:
                self.assertGreaterEqual(x0, min(built))

    def land_chain(self, jw, evidence, *, phantom_at=None):
        """Land A, B and C in a chain; ``phantom_at`` adds to B a join at its planner-box edge over A's ground."""
        first = F.plan_feature([evidence], self.g, (0, 0), reg=jw.reg)
        self.land(jw, first)
        second = F.plan_feature([evidence], self.g, self.join_cell(first), reg=jw.reg)
        meta = F.metadata(second)
        if phantom_at is not None:
            # What railway_53_m32 recorded over railway_54_m34 (#590): the track left B's box over ground B
            # excluded, so the join sits where B built nothing and points back into A's territory.
            level = first['plans'][0]['joins'][0]['level']
            record = {'track_index': 0, 'side': 'start', 'at': [phantom_at, 0], 'next': [phantom_at - 1, 0],
                      'level': level, 'direction': 'west', 'run': 8, 'way_ids': ['w1']}
            meta['joins'].append({'line_id': 'east', 'cell': list(cellmath.cell_of(phantom_at - 1, 0)), 'side': 'start',
                                  'level': level, 'direction': 'west', 'tracks': [record]})
        jw.build(second['name'], 'feature', F.build(second).cells, cell=tuple(second['cell']), meta=meta)
        third = F.plan_feature([evidence], self.g, self.join_cell(second), reg=jw.reg)
        self.land(jw, third)
        return first, second, third

    def test_replanning_the_first_feature_keeps_its_strip_when_neighbours_landed_over_its_box(self):
        """#590: B and C landed over boxes overlapping A but built only from the join on; A re-plans whole."""
        from cell_journal import Undo
        evidence = self.east(-100, 1000)
        with JournalWorld() as jw:
            first = F.plan_feature([evidence], self.g, (0, 0), reg=jw.reg)
            nxt = first['plans'][0]['joins'][0]['tracks'][0]['next'][0]
            box_edge = F.plan_feature([evidence], self.g, self.join_cell(first), reg=jw.reg)['plans'][0]['box'][0]
            self.assertLess(box_edge, nxt - 100)  # B's planner box reaches well into A's territory
            first, second, third = self.land_chain(jw, evidence, phantom_at=box_edge)
            landed = len(F.build(first).cells)
            self.assertEqual(landed, len(jw.reg.recorded(first['name'])))
            jw.reg.change(Undo(first['name']), jw.apply)
            prior = list(F.active_railways(jw.reg))
            owned = {e.plan: F.built_columns(e, jw.reg) for e in prior}
            # Without the built-column rule the phantom join would lead A's re-plan in and cut its strip.
            self.assertTrue(F._incoming_joins(evidence, prior, (0, 0)))
            self.assertEqual(F._incoming_joins(evidence, prior, (0, 0), owned), [])
            again = F.plan_feature([evidence], self.g, (0, 0), reg=jw.reg)
            plan = F.build(again)
            self.assertEqual(plan.cells, F.build(first).cells)
            report = F.position_report(again, plan, jw.reg)
            self.assertEqual((report['planned'], report['landed'], report['shrunk']), (landed, landed, False))
            self.assertNotIn('SHRUNK', report['text'])
            self.assertEqual(report['dropped'], 0)

    def test_position_report_attributes_a_drop_to_the_neighbour_that_built_it(self):
        from cell_journal import Undo
        evidence = self.east(-100, 1000)
        with JournalWorld() as jw:
            first = F.plan_feature([evidence], self.g, (0, 0), reg=jw.reg)
            self.land(jw, first)
            old = F.build(first).cells
            second = F.plan_feature([evidence], self.g, self.join_cell(first), reg=jw.reg)
            cells = dict(F.build(second).cells)
            taken = {pos: state for pos, state in old.items() if 0 <= pos[0] < 40 and pos[2] != 0}
            self.assertTrue(taken)
            cells.update(taken)  # the neighbour really rebuilt part of A's verge, beside the track
            jw.build(second['name'], 'feature', cells, cell=tuple(second['cell']), meta=F.metadata(second))
            jw.reg.change(Undo(first['name']), jw.apply)
            again = F.plan_feature([evidence], self.g, (0, 0), reg=jw.reg)
            plan = F.build(again)
            report = F.position_report(again, plan, jw.reg)
            self.assertEqual(report['planned'], len(old) - len(taken))
            self.assertEqual(report['dropped'], len(taken))
            self.assertEqual(report['rebuilt'], {second['name']: len(taken)})
            self.assertEqual(report['unexplained'], 0)
            self.assertFalse(report['shrunk'])
            self.assertIn(f"{second['name']} {len(taken):,}", report['text'])
            # A drop under nobody's built columns is still loud.
            smaller = Plan('x')
            smaller.cells = dict(list(plan.cells.items())[:len(plan.cells) // 2])
            lost = F.position_report(again, smaller, jw.reg)
            self.assertTrue(lost['shrunk'])
            self.assertEqual(lost['unexplained'], len(old) - len(smaller.cells) - len(taken))

    def test_position_report_explains_dropped_positions_by_the_recorded_relevel_rules(self):
        """#593: a re-levelled bed moves the foundation base and the slope fringe; the report names both, gross."""
        evidence = self.east(-100, 1000)
        with JournalWorld() as jw:
            first = F.plan_feature([evidence], self.g, (0, 0), reg=jw.reg)
            replan = F.build(first)
            old = dict(replan.cells)
            state = next(iter(old.values()))
            columns = {(x, z) for x, _y, z in old}
            x, z = next(iter(sorted(columns)))
            lowest = min(y for px, y, pz in old if (px, pz) == (x, z))
            reach = max(pz for _px, pz in columns) + 10  # inside SLOPE_MAX of the bed, outside the planned columns
            far = reach + R.SLOPE_MAX + 5
            self.assertNotIn((5, reach), columns)
            foundation, fringe, stray = (x, lowest - 1, z), (5, 29, reach), (5, 29, far)
            landed = {**old, foundation: state, fringe: state}
            jw.build(first['name'], 'feature', landed, cell=tuple(first['cell']), meta=F.metadata(first))
            new = Plan('x')
            new.cells = {**old, **{(900 + i, 40, 0): state for i in range(3)}}  # three new positions elsewhere
            report = F.position_report(first, new, jw.reg)
            self.assertEqual((report['dropped'], report['elsewhere'], report['regraded'], report['released'],
                              report['unaccounted']), (2, 2, 1, 1, 0))
            self.assertEqual((report['unexplained'], report['shrunk']), (0, False))
            self.assertIn('1 re-levelled foundation', report['text'])
            self.assertIn('1 positions within reach of the re-levelled bed; cause not verified per column', report['text'])
            self.assertIn('undone first', report['text'])
            self.assertNotIn('!!!', report['text'])
        # Gross unaccounted loss blocks apply even when added positions mask it.
        with JournalWorld() as jw:
            first = F.plan_feature([evidence], self.g, (0, 0), reg=jw.reg)
            jw.build(first['name'], 'feature', {**old, stray: state}, cell=tuple(first['cell']), meta=F.metadata(first))
            new = Plan('x')
            new.cells = {**old, (900, 40, 0): state, (901, 40, 0): state}
            report = F.position_report(first, new, jw.reg)
            self.assertEqual((report['elsewhere'], report['regraded'], report['released'], report['unaccounted']),
                             (1, 0, 0, 1))
            self.assertFalse(report['shrunk'])
            self.assertIn('1 unaccounted', report['text'])
            self.assertIn('!!! 1 landed positions are in no neighbour', report['text'])
            with mock.patch.object(F, 'load_spec', return_value=first), \
                    mock.patch.object(F, 'build', return_value=new), mock.patch('site_kit.apply') as apply, \
                    redirect_stdout(io.StringIO()):
                F.run('fixture.json', reg=jw.reg)
                apply.assert_called_once()
                apply.reset_mock()
                with self.assertRaisesRegex(SystemExit, 'unaccounted dropped positions'):
                    F.run('fixture.json', reg=jw.reg, do_apply=True)
                apply.assert_not_called()
                F.run('fixture.json', reg=jw.reg, do_apply=True, accept_shrink=True)
                apply.assert_called_once()

    def test_regraded_rule_is_bounded_and_released_warning_requires_a_live_entry(self):
        from cell_journal import Undo
        first = spec()
        plan = Plan(first['name'])
        plan.set(10, 30, 10, 'stone')
        dropped = {(10, y, 10) for y in (29, 27, 26, -20)}
        self.assertEqual(F._explain_dropped(dropped, first, plan), (2, 0))
        with JournalWorld() as jw:
            jw.build(first['name'], 'feature', {(10, 29, 20): 'minecraft:stone'},
                     cell=tuple(first['cell']), meta=F.metadata(first))
            self.assertIn('undone first', F.position_report(first, plan, jw.reg)['text'])
            jw.reg.change(Undo(first['name']), jw.apply)
            report = F.position_report(first, plan, jw.reg)
            self.assertEqual(report['released'], 1)
            self.assertNotIn('undone first', report['text'])

    def test_column_boxes_cover_exactly_the_given_columns(self):
        for columns in (
                {(x, z) for x in range(5) for z in range(3)},
                {(i, i + k) for i in range(30) for k in range(3)},
                {(0, 0), (0, 1), (0, 5), (1, 0), (1, 1), (2, 5), (4, 4)},
                {(7, 7)}):
            boxes = F.column_boxes(columns)
            covered = [(x, z) for a, b, c, d in boxes for x in range(a, c + 1) for z in range(b, d + 1)]
            self.assertEqual(sorted(covered), sorted(columns))
        self.assertEqual(F.column_boxes({(x, z) for x in range(5) for z in range(3)}), [[0, 0, 4, 2]])
        self.assertEqual(F.column_boxes(set()), [])

    def test_built_boxes_fall_back_to_planner_boxes_without_a_recorded_plan(self):
        class NoRecord:
            def recorded(self, plan):
                return None
        entry = SimpleNamespace(plan='railway_0_0', meta={'boxes': [[1, 2, 3, 4], [5, 6, 7, 8]]})
        self.assertEqual(F.built_boxes(entry, NoRecord()), [[1, 2, 3, 4], [5, 6, 7, 8]])

    def test_position_report_names_a_shrunken_replan_and_apply_refuses_it(self):
        evidence = self.east(-100, 1000)
        with JournalWorld() as jw:
            first = F.plan_feature([evidence], self.g, (0, 0), reg=jw.reg)
            self.land(jw, first)
            landed = len(F.build(first).cells)
            fresh = F.position_report(first, F.build(first), jw.reg)
            self.assertEqual((fresh['planned'], fresh['landed'], fresh['shrunk']), (landed, landed, False))
            smaller = Plan('x')
            smaller.cells = dict(list(F.build(first).cells.items())[:landed // 2])
            report = F.position_report(first, smaller, jw.reg)
            self.assertTrue(report['shrunk'])
            self.assertIn('SHRUNK RE-PLAN', report['text'])
            self.assertIn(f'{landed - landed // 2:,} fewer', report['text'])
            other = dict(first, name='railway_9_9')
            self.assertEqual(F.position_report(other, smaller, jw.reg)['landed'], None)

    def test_a_spent_join_inside_the_new_box_is_ignored(self):
        evidence = self.east(-100, 1000)
        with JournalWorld() as jw:
            first = F.plan_feature([evidence], self.g, (0, 0), reg=jw.reg)
            self.land(jw, first)
            second = F.plan_feature([evidence], self.g, self.join_cell(first), reg=jw.reg)
            self.land(jw, second)
            # Cell 3,0 is centred between the first join (x 320, spent) and the second (x 576).
            third = F.plan_feature([evidence], self.g, (3, 0), reg=jw.reg)
            end = second['plans'][0]['joins'][0]['tracks'][0]
            start = third['plans'][0]['rails'][0]
            self.assertEqual(start[:3], [end['next'][0], end['level'], end['next'][1]])

    def test_a_hole_between_two_built_features_is_refused_with_both_join_coordinates(self):
        evidence = self.east(-100, 1500)
        with JournalWorld() as jw:
            self.land(jw, F.plan_feature([evidence], self.g, (0, 0), reg=jw.reg))
            far = F.plan_feature([evidence], self.g, (8, 0), reg=jw.reg)
            self.land(jw, far)
            with self.assertRaisesRegex(ValueError, r'\[320, 0\] and \[831, 0\]|\[831, 0\] and \[320, 0\]'):
                F.plan_feature([evidence], self.g, (4, 0), reg=jw.reg)

    def test_a_box_that_meets_an_earlier_one_with_no_recorded_join_is_refused(self):
        evidence = self.east(-100, 1000)
        with JournalWorld() as jw:
            jw.build('railway_0_0', 'feature', {(x, 30, 0): 'minecraft:gravel' for x in range(64, 320)}, cell=(0, 0),
                     meta={'kind': 'railway', 'boxes': [[-192, -192, 319, 319]], 'joins': [], 'gaps': []})
            with self.assertRaisesRegex(ValueError, 'no recorded join leads into this box'):
                F.plan_feature([evidence], self.g, (2, 0), reg=jw.reg)

    def test_a_cell_whose_line_lies_only_in_the_covered_strip_is_not_proposed(self):
        import world_frame as wf
        frame = wf.WorldFrame({'crs': 'EPSG:27700', 'offsets': {'easting': 440000, 'northing': 110000},
                               'y_offset': 0, 'cell': {'size': 128, 'home': [0, 0]}})

        def clip(root, name, a, b):
            coords = []
            for x, z in (a, b):
                lat, lon = wf.mc_to_wgs84(x, z, frame)
                coords.append([lon, lat])
            path = root / name
            path.write_text(json.dumps({'type': 'FeatureCollection', 'features': [
                {'type': 'Feature', 'properties': {'railway': 'rail', 'osm_id': '12'},
                 'geometry': {'type': 'LineString', 'coordinates': coords}}]}))
            return path
        with JournalWorld() as jw:
            raw = F.plan_feature([self.east(-100, 100)], self.g, (0, 0))
            jw.build(raw['name'], 'feature', {(0, 30, 0): 'minecraft:gravel'}, cell=(0, 0), meta=F.metadata(raw))
            self.assertFalse(F.covered((-2, 0), jw.reg))
            # Cell -2,0 spans x -256..-129; the box covers -192..-129 of it.
            inside = clip(jw.root, 'in.geojson', (-190, 10), (-140, 10))
            outside = clip(jw.root, 'out.geojson', (-250, 10), (-140, 10))
            self.assertEqual(F.proposal((-2, 0), jw.reg, source=inside, frame=frame), [])
            self.assertEqual([r['id'] for r in F.proposal((-2, 0), jw.reg, source=outside, frame=frame)],
                             ['railway_m2_0'])

    def test_a_junction_that_begins_on_the_incoming_join_is_the_next_features_with_the_join_as_first_end(self):
        side = Line('side', (((-100, 4), (1000, 4)),), (('s1',),), (), (), ())
        main = Line('main', (((320, -40), (320, 40)), ((324, -40), (324, 40))), (('m1',), ('m2',)), (), (), ())
        with JournalWorld() as jw:
            first = F.plan_feature([side], self.g, (0, 0), reg=jw.reg)
            self.land(jw, first)
            join = first['plans'][0]['joins'][0]
            self.assertEqual(join['tracks'][0]['next'], [320, 4])
            second = F.plan_feature([side, main], self.g, tuple(join['cell']), reg=jw.reg)
            plans = {p['line_id']: p for p in second['plans']}
            self.assertEqual(plans['main']['gaps'], [])
            (gap,) = plans['side']['gaps']
            self.assertEqual((gap['kind'], gap['source'], gap['where']), ('junction', 'main', [320, 4]))
            self.assertEqual(gap['columns'][-1], [324, 4])
            joined, after = gap['ends']
            self.assertEqual((joined['at'], joined['from_join'], joined['direction']), ([319, 4], True, 'east'))
            self.assertEqual(after['at'], [325, 4])
            self.assertEqual(plans['side']['rails'][0][0], 325)
            self.land(jw, second)
            listed = F.metadata(second)['junctions']
            self.assertEqual([(j['line_id'], j['where']) for j in listed], [('side', [320, 4])])

    def test_a_junction_over_the_outgoing_cut_fails_loudly_and_says_how_to_move_the_box(self):
        side = Line('side', (((-100, 4), (1000, 4)),), (('s1',),), (), (), ())
        main = Line('main', (((319, -40), (319, 40)), ((315, -40), (315, 40))), (('m1',), ('m2',)), (), (), ())
        with self.assertRaisesRegex(ValueError, r'covers the box join of side at \[319, 4\].*choose a start cell'):
            F.plan_feature([side, main], self.g, (0, 0))


class TestRailwayDeckGap(unittest.TestCase):
    """The footbridge near MC 6872,-4194 (way 28019377): lidar gives no deck height (#451)."""

    def setUp(self):
        data = fixtures.load_footbridge()
        self.ground, self.roads = data['ground'], data['roads']
        self.ways = [Way(w['osm_id'], classify(w['tags']), tuple(map(tuple, w['points'])),
                         tuple(w['tags'].items())) for w in data['rail_ways']]
        self.lines = build_lines(self.ways, overhead=self.roads)
        self.cell = cellmath.cell_of(6875, -4195)
        rails = [{'osm_id': w.osm_id, 'tags': dict(w.tags), 'points': list(w.points)}
                 for w in self.ways]
        self.structures = se.by_osm_id(se.build_structures(self.roads + rails, self.ground))

    def test_both_lines_pass_under_the_footbridge(self):
        self.assertEqual(len(self.lines), 2)
        for line in self.lines:
            self.assertEqual([o.osm_id for o in line.overhead], [fixtures.FOOTBRIDGE_ID])

    def test_without_deck_evidence_the_corridor_is_refused_as_in_the_trial(self):
        for line in self.lines:
            with self.assertRaisesRegex(ValueError, 'less than 5 blocks rail clearance'):
                F.plan_feature([line], self.ground, self.cell)

    def test_unknown_footbridge_deck_is_a_gap_and_the_rest_of_the_corridor_plans(self):
        raw = F.plan_feature(self.lines, self.ground, self.cell, structures=self.structures)
        self.assertEqual(len(raw['plans']), 2)
        for plan in raw['plans']:
            self.assertEqual(plan['failures'], [])
            self.assertGreater(len(plan['rails']), 200)
            self.assertEqual([d['status'] for d in plan['decks']], ['unknown'])
            self.assertEqual(sorted(g['track_index'] for g in plan['gaps']), [0, 1])
            for gap in plan['gaps']:
                self.assertEqual((gap['kind'], gap['source']), ('overhead', fixtures.FOOTBRIDGE_ID))
                self.assertEqual(len(gap['ends']), 2)
                self.assertEqual(len({e['level'] for e in gap['ends']}), 1)
                self.assertTrue(abs(gap['where'][0] - 6866) <= 12 and abs(gap['where'][1] + 4196) <= 6)
        wanted = {(6872, -4194), (6875, -4193)}
        gap_columns = {tuple(c) for plan in raw['plans'] for g in plan['gaps'] for c in g['columns']}
        self.assertTrue(wanted <= gap_columns)
        placed = {(r[0], r[2]) for plan in raw['plans'] for r in plan['rails']}
        self.assertFalse(placed & gap_columns)

    def test_spec_with_deck_gaps_round_trips_and_builds_nothing_in_the_gap(self):
        raw = json.loads(json.dumps(
            F.plan_feature(self.lines, self.ground, self.cell, structures=self.structures)))
        spec = F.load_spec_dict(raw)
        plan = F.build(spec)
        gap_columns = {tuple(c) for p in spec['plans'] for g in p['gaps'] for c in g['columns']}
        self.assertFalse({(x, z) for x, _y, z in plan.cells} & gap_columns)
        meta = F.metadata(spec)
        self.assertEqual({g['source'] for g in meta['gaps']}, {fixtures.FOOTBRIDGE_ID})
        self.assertTrue(all(len(g['ends']) == 2 for g in meta['gaps']))

    def test_measured_footbridge_deck_would_plan_through_with_its_clearance(self):
        columns = {tuple(p) for line in self.lines for o in line.overhead for p in o.deck}
        ground = {**self.ground, 'h': self.ground['h'].copy(), 'kind': self.ground['kind'].copy()}
        for x, z in columns:
            ground['h'][x - ground['x0'], z - ground['z0']] = 30
            ground['kind'][x - ground['x0'], z - ground['z0']] = 4
        rails = [{'osm_id': w.osm_id, 'tags': dict(w.tags), 'points': list(w.points)} for w in self.ways]
        evidence = se.by_osm_id(se.build_structures(self.roads + rails, ground))
        self.assertEqual(evidence[fixtures.FOOTBRIDGE_ID].height.status, 'measured')
        raw = F.plan_feature(self.lines, ground, self.cell, structures=evidence)
        self.assertTrue(all(p['gaps'] == [] and p['failures'] == [] for p in raw['plans']))
        low = {k: v for k, v in ground.items()}
        low['h'] = ground['h'].copy()
        for x, z in columns:
            low['h'][x - ground['x0'], z - ground['z0']] = 19
        evidence = se.by_osm_id(se.build_structures(self.roads + rails, low))
        self.assertEqual(evidence[fixtures.FOOTBRIDGE_ID].height.status, 'measured')
        with self.assertRaisesRegex(ValueError, 'less than 5 blocks rail clearance'):
            F.plan_feature(self.lines, low, self.cell, structures=evidence)


class JunctionKit:
    """Shared fixtures for the junction tests."""

    @staticmethod
    def L(line_id, *tracks):
        return Line(line_id, tuple(tuple(t) for t in tracks), tuple((f'{line_id}-{i}',) for i in range(len(tracks))),
                    (), (), ())

    def plan(self, *lines):
        return F.plan_feature(list(lines), ground(), (0, 0))

    def by_id(self, raw):
        return {p['line_id']: p for p in raw['plans']}

    def columns(self, plan):
        return {(r[0], r[2]) for r in plan['rails']}

    def assert_resolved_round_trip(self, raw):
        """No shared rail column remains, and the saved spec loads and builds."""
        seen = set()
        for p in raw['plans']:
            self.assertFalse(seen & self.columns(p))
            seen |= self.columns(p)
        saved = json.loads(json.dumps(raw))
        built = F.build(F.load_spec_dict(saved))
        self.assertTrue(built.cells)
        return built


class TestRailwayJunctions(JunctionKit, unittest.TestCase):
    """Lines that share rail columns: the main line keeps them, the side track leaves a gap (#452)."""

    def test_t_junction_keeps_the_double_track_main_and_gaps_the_side_track(self):
        main = self.L('main-line', [(10, 10), (90, 10)], [(10, 14), (90, 14)])
        side = self.L('side-line', [(50, 50), (50, 10)])
        alone = self.plan(main)['plans'][0]
        raw = self.plan(side, main)
        plans = self.by_id(raw)
        self.assertEqual(plans['main-line']['rails'], alone['rails'])
        self.assertEqual(plans['main-line']['gaps'], [])
        gap, = plans['side-line']['gaps']
        # The side track crosses the second main track, runs three cells between the two
        # main tracks (a stub that joins nothing) and ends on the first one: one gap.
        self.assertEqual((gap['kind'], gap['source']), ('junction', 'main-line'))
        self.assertEqual((gap['where'], gap['columns'][-1], len(gap['columns'])), ([50, 14], [50, 10], 5))
        end, = gap['ends']
        self.assertEqual((end['track_index'], end['at'], end['level'], cellmath.FACING[end['direction']]),
                         (0, [50, 15], 31, (0, -1)))
        self.assertEqual(self.columns(plans['side-line']) & {tuple(c) for c in gap['columns']}, set())
        self.assertEqual(plans['side-line']['joins'], [])
        self.assert_resolved_round_trip(raw)
        # Nothing of the side track is written in the gap columns.
        solo = {**raw, 'plans': [plans['side-line']]}
        written = {(x, z) for x, _y, z in F.build(solo).cells}
        self.assertFalse(written & {tuple(c) for c in gap['columns']})
        listed = F.metadata(json.loads(json.dumps(raw)))['junctions']
        self.assertEqual([(j['line_id'], j['main_line_id'], j['where'], j['last']) for j in listed],
                         [('side-line', 'main-line', [50, 14], [50, 10])])

    def test_crossing_lines_gap_the_shorter_line_at_the_crossing_with_two_ends(self):
        across = self.L('across', [(10, 30), (90, 30)])
        down = self.L('down', [(50, 10), (50, 50)])
        raw = self.plan(down, across)
        plans = self.by_id(raw)
        self.assertEqual(plans['across']['gaps'], [])
        gap, = plans['down']['gaps']
        self.assertEqual((gap['kind'], gap['where'], len(gap['columns'])), ('junction', [50, 30], 1))
        self.assertEqual([e['at'] for e in gap['ends']], [[50, 29], [50, 31]])
        self.assertEqual({e['level'] for e in gap['ends']}, {31})
        self.assert_resolved_round_trip(raw)

    def test_equal_tracks_and_rails_choose_the_lowest_line_id(self):
        a = self.L('a-line', [(10, 10), (50, 10)])
        b = self.L('b-line', [(50, 10), (90, 10)])
        raw = self.plan(b, a)
        plans = self.by_id(raw)
        self.assertEqual(plans['a-line']['gaps'], [])
        gap, = plans['b-line']['gaps']
        self.assertEqual((gap['where'], len(gap['columns']), len(gap['ends'])), ([50, 10], 1, 1))
        self.assertEqual(gap['ends'][0]['at'], [51, 10])
        self.assert_resolved_round_trip(raw)

    def test_more_rail_columns_beat_the_line_id_on_equal_tracks(self):
        long_line = self.L('z-line', [(10, 30), (90, 30)])
        short_line = self.L('a-line', [(50, 30), (50, 60)])
        plans = self.by_id(self.plan(short_line, long_line))
        self.assertEqual(plans['z-line']['gaps'], [])
        self.assertEqual([g['source'] for g in plans['a-line']['gaps']], ['z-line'])

    def test_one_column_touch_leaves_a_single_column_gap(self):
        main = self.L('main-line', [(10, 10), (90, 10)])
        spur = self.L('spur', [(50, 10), (50, 40)])
        raw = self.plan(main, spur)
        gap, = self.by_id(raw)['spur']['gaps']
        self.assertEqual((gap['kind'], gap['columns'], len(gap['ends'])), ('junction', [[50, 10]], 1))
        self.assert_resolved_round_trip(raw)

    def test_three_lines_in_one_column_keep_the_best_ranked_and_gap_the_others(self):
        a = self.L('a-line', [(10, 10), (50, 10)])
        b = self.L('b-line', [(50, 10), (90, 10)])
        c = self.L('c-line', [(50, 10), (50, 50)])
        raw = self.plan(c, b, a)
        plans = self.by_id(raw)
        self.assertEqual(plans['a-line']['gaps'], [])
        for other in ('b-line', 'c-line'):
            gap, = plans[other]['gaps']
            self.assertEqual((gap['source'], gap['where']), ('a-line', [50, 10]))
        self.assert_resolved_round_trip(raw)

    def test_a_line_entirely_inside_another_fails_loudly_with_coordinates(self):
        one = self.L('a-line', [(10, 10), (50, 10)])
        two = self.L('b-line', [(10, 10), (50, 10)])
        with self.assertRaisesRegex(ValueError, r'b-line lies entirely inside rails of other lines.*\[10, 10\]'):
            self.plan(one, two)

    def test_unresolved_overlaps_and_disagreeing_plans_still_refuse_at_build(self):
        a = self.plan(self.L('a-line', [(10, 10), (50, 10)]))
        b = self.plan(self.L('b-line', [(30, 10), (70, 10)]))
        with self.assertRaisesRegex(ValueError, 'overlapping railway lines need a human'):
            F.build({**a, 'plans': a['plans'] + b['plans']})
        c = self.plan(self.L('c-line', [(10, 10), (50, 10)]))
        d = self.plan(self.L('d-line', [(10, 13), (50, 13)]))
        for row in d['plans'][0]['surfaces']:
            if row[:2] == [20, 11]:
                row[2] = 'tarmac'
        with self.assertRaisesRegex(ValueError, 'disagree in their overlapping footprint'):
            F.build({**c, 'plans': c['plans'] + d['plans']})

    def test_parallel_lines_with_different_ground_on_a_shared_column_get_one_owner(self):
        c = self.L('c-line', [(10, 10), (50, 10)])
        d = self.L('d-line', [(10, 13), (50, 13)])
        bumpy = ground()
        bumpy['h'][:, 62:] = bumpy['terrain'][:, 62:] = 33  # the ground rises 3 blocks from z=12
        raw = F.plan_feature([c, d], bumpy, (0, 0))
        for column in ((20, 11), (20, 12)):  # inside both beds, built at different heights
            owners = [p['line_id'] for p in raw['plans'] if column in {(r[0], r[1]) for r in p['columns']}]
            self.assertEqual(owners, ['c-line'])
        self.assert_resolved_round_trip(raw)


class TestRailwayJunctionCorners(JunctionKit, unittest.TestCase):
    """A run-end cell that another track joins is a corner, not a straight (#480)."""

    ROWS = 51

    def rail(self, plan, x, z):
        return next(r for r in plan['rails'] if (r[0], r[2]) == (x, z))

    def torches(self, plan, x, z):
        return [t for t in plan['torches'] if (t[0], t[2]) == (x, z)]

    def supports(self, plan, x, z):
        return [t for t in plan['torch_supports'] if (t[0], t[2]) == (x, z)]

    def assert_corner(self, raw, line_id, x, z, shape):
        plan = self.by_id(raw)[line_id]
        row = self.rail(plan, x, z)
        self.assertEqual((row[3], row[4]), (shape, f'minecraft:rail[shape={shape}]'))
        self.assertEqual((self.torches(plan, x, z), self.supports(plan, x, z)), ([], []))
        self.assertEqual(R.junction_misses(raw['plans']), [])
        self.assert_resolved_round_trip(raw)

    def test_a_side_track_joining_the_start_of_the_main_line_from_the_west_gets_a_corner(self):
        main = self.L('main-line', [(50, 10), (50, 60)])
        side = self.L('side-line', [(10, 10), (50, 10)])
        raw = self.plan(side, main)
        self.assert_corner(raw, 'main-line', 50, 10, 'south_west')
        alone = self.plan(main)['plans'][0]
        mine = self.by_id(raw)['main-line']
        # Only that one cell changed: the rest of the run is still powered straight rail.
        self.assertEqual([r for r in mine['rails'] if r[:3] != [50, 31, 10]],
                         [r for r in alone['rails'] if r[:3] != [50, 31, 10]])
        self.assertEqual(len(mine['torches']), len(alone['torches']) - 1)

    def test_a_side_track_joining_from_the_east_gets_the_mirror_corner(self):
        raw = self.plan(self.L('side-line', [(90, 10), (50, 10)]), self.L('main-line', [(50, 10), (50, 60)]))
        self.assert_corner(raw, 'main-line', 50, 10, 'south_east')

    def test_a_side_track_joining_the_far_end_of_the_main_line_gets_a_corner_there(self):
        main = self.L('main-line', [(50, 10), (50, 60)])
        raw = self.plan(self.L('west', [(10, 60), (50, 60)]), main)
        self.assert_corner(raw, 'main-line', 50, 60, 'north_west')

    def test_a_side_track_arriving_in_line_with_the_run_end_keeps_the_powered_straight(self):
        main = self.L('main-line', [(50, 10), (50, 60)])
        raw = self.plan(self.L('side-line', [(50, -30), (50, 10)]), main)
        row = self.rail(self.by_id(raw)['main-line'], 50, 10)
        self.assertEqual((row[3], row[4]), ('north_south', 'minecraft:powered_rail[shape=north_south,powered=true]'))
        self.assertEqual(R.junction_misses(raw['plans']), [])

    def test_a_join_in_the_middle_of_the_main_line_leaves_its_straight(self):
        main = self.L('main-line', [(10, 10), (90, 10)])
        raw = self.plan(main, self.L('spur', [(50, 10), (50, 40)]))
        row = self.rail(self.by_id(raw)['main-line'], 50, 10)
        self.assertEqual(row[3], 'east_west')
        self.assertEqual(R.junction_misses(raw['plans']), [])

    def test_a_side_track_that_arrives_across_a_diagonal_step_uses_the_cell_it_really_ends_on(self):
        main = self.L('main-line', [(50, 10), (50, 60)])
        side = self.L('side-line', [(30, -10), (50, 10)])
        raw = self.plan(side, main)
        gap, = self.by_id(raw)['side-line']['gaps']
        end, = gap['ends']
        arrives = {'east': 'west', 'west': 'east', 'north': 'south', 'south': 'north'}[end['direction']]
        row = self.rail(self.by_id(raw)['main-line'], 50, 10)
        self.assertEqual(row[3], {'west': 'south_west', 'east': 'south_east', 'north': 'north_south'}[arrives])
        self.assertEqual(R.junction_misses(raw['plans']), [])
        self.assert_resolved_round_trip(raw)

    def test_a_join_one_cell_before_a_bend_corners_both_cells(self):
        main = self.L('main-line', [(50, 10), (50, 12), (110, 12)])
        raw = self.plan(self.L('side-line', [(10, 10), (50, 10)]), main)
        self.assert_corner(raw, 'main-line', 50, 10, 'south_west')
        self.assertEqual(self.rail(self.by_id(raw)['main-line'], 50, 12)[3], 'north_east')

    def test_two_joins_on_one_run_end_are_three_directions_and_leave_the_straight(self):
        main = self.L('main-line', [(50, 10), (50, 60)])
        raw = self.plan(self.L('west', [(10, 10), (50, 10)]), self.L('east', [(90, 10), (50, 10)]), main)
        self.assertEqual(self.rail(self.by_id(raw)['main-line'], 50, 10)[3], 'north_south')
        self.assert_resolved_round_trip(raw)

    def test_a_run_end_that_climbs_to_its_neighbour_is_left_ascending(self):
        main = self.L('main-line', [(50, 10), (50, 60)])
        raw = json.loads(json.dumps(self.plan(self.L('side-line', [(10, 10), (50, 10)]), main)))
        plan = self.by_id(raw)['main-line']
        track = plan['tracks'][0]
        track.pop('meets')
        track['levels'][1] += 1
        row = self.rail(plan, 50, 10)
        row[3:] = ['ascending_south', 'minecraft:powered_rail[shape=ascending_south,powered=true]']
        R.junction_corners(raw['plans'])
        self.assertEqual((row[3], track.get('meets')), ('ascending_south', None))

    def test_the_scan_finds_a_straight_where_a_corner_belongs_in_a_spec_without_the_fix(self):
        main = self.L('main-line', [(50, 10), (50, 60)])
        raw = json.loads(json.dumps(self.plan(self.L('side-line', [(10, 10), (50, 10)]), main)))
        plan = self.by_id(raw)['main-line']
        for track in plan['tracks']:
            track.pop('meets', None)
        row = self.rail(plan, 50, 10)
        row[3:] = ['north_south', 'minecraft:powered_rail[shape=north_south,powered=true]']
        plan['torches'].append([50, 29, 10])
        plan['torch_supports'].append([50, 28, 10])
        self.assertEqual(R.junction_misses(raw['plans']), [(50, 31, 10, 'north_south', 'south_west')])


class TestRailwayApply(LiveApplyCase):
    def test_apply_owns_footprint_and_normal_undo_restores_exactly(self):
        raw = spec()
        plan = F.build(raw)
        before = self.blocks.read_many(plan.cells)
        with redirect_stdout(io.StringIO()):
            self.run_apply(plan, cell=(0, 0), meta=F.metadata(raw), strict=True, readback_retries=2)
        self.assertEqual(self.entries(raw['name'])[-1].status, 'landed')
        self.assertEqual(set(self.reg().recorded(raw['name'])), set(plan.cells))
        self.assertEqual(F.reserved_columns((0, 0), self.reg()), {(x, z) for x, _y, z in plan.cells})
        with redirect_stdout(io.StringIO()):
            self.run_undo(raw['name'])
        self.assertEqual(self.blocks.read_many(plan.cells), before)
        self.assertFalse(F.covered((0, 0), self.reg()))
        self.assertEqual(F.reserved_columns((0, 0), self.reg()), set())

    def saved_spec(self, raw):
        path = self.t / (raw['name'] + '.json')
        path.write_text(json.dumps(raw))
        return path

    def test_saved_spec_run_dry_then_apply_then_undo_through_the_real_apply_path(self):
        import site_lock
        raw = spec()
        path = self.saved_spec(raw)
        cells = F.build(raw).cells
        before = self.blocks.read_many(cells)
        with mock.patch.object(site_lock, 'check', lambda owner=None: None), redirect_stdout(io.StringIO()):
            F.run(path)  # dry: planning only, no journal entry and no world write
        self.assertEqual(list(self.entries(raw['name'])), [])
        self.assertEqual(self.blocks.read_many(cells), before)
        with mock.patch.object(site_lock, 'check', lambda owner=None: None), redirect_stdout(io.StringIO()):
            plan = F.run(path, do_apply=True)
        self.assertEqual(plan.cells, cells)
        entry = self.entries(raw['name'])[-1]
        self.assertEqual((entry.plan, entry.kind, entry.pass_, entry.status), (raw['name'], 'build', 'feature', 'landed'))
        self.assertEqual(entry.meta['kind'], F.KIND)
        self.assertEqual(entry.meta['boxes'], [p['box'] for p in raw['plans']])
        self.assertEqual(entry.meta['line_ids'], ['line-one'])
        self.assertEqual(entry.meta['builder']['kind'], 'spec')
        self.assertEqual(entry.meta['builder_name'], F.BUILDER)
        self.assertEqual(entry.meta['builder']['path'], str(path.resolve()))
        self.assertEqual(set(self.reg().recorded(raw['name'])), set(cells))
        self.assertEqual([e.plan for e in F.active_railways(self.reg())], [raw['name']])
        self.assertEqual(F.reserved_columns((0, 0), self.reg()), {(x, z) for x, _y, z in cells})
        for tile in entry.meta['structure']['tiles']:
            self.assertTrue(all(b-a+1 <= 128 for a, b in zip(tile['from'], tile['to'])))
        with redirect_stdout(io.StringIO()):
            self.run_undo(raw['name'])
        self.assertEqual(self.blocks.read_many(cells), before)
        self.assertEqual(list(F.active_railways(self.reg())), [])
        self.assertEqual(F.reserved_columns((0, 0), self.reg()), set())

    def test_a_shrunken_replan_is_reported_in_the_dry_run_and_refused_on_apply(self):
        import site_lock
        big = spec()
        small = F.plan_feature([line(((10, 10), (20, 10)))], ground(), (0, 0))
        self.assertEqual(big['name'], small['name'])
        self.assertLess(len(F.build(small).cells), len(F.build(big).cells))
        with mock.patch.object(site_lock, 'check', lambda owner=None: None), redirect_stdout(io.StringIO()):
            F.run(self.saved_spec(big), do_apply=True)
        landed = self.entries(big['name'])[-1].n
        with redirect_stdout(io.StringIO()):
            self.run_undo(big['name'])
        path = self.saved_spec(small)
        out = io.StringIO()
        with mock.patch.object(site_lock, 'check', lambda owner=None: None), redirect_stdout(out):
            F.run(path)
        self.assertIn('SHRUNK RE-PLAN', out.getvalue())
        self.assertIn(f'{landed:,}', out.getvalue())
        out = io.StringIO()
        with mock.patch.object(site_lock, 'check', lambda owner=None: None), redirect_stdout(out), \
                self.assertRaises(SystemExit):
            F.run(path, do_apply=True)
        self.assertEqual([e.status for e in self.entries(big['name']) if e.kind == 'build'], ['landed'])
        with mock.patch.object(site_lock, 'check', lambda owner=None: None), redirect_stdout(io.StringIO()):
            F.run(path, do_apply=True, accept_shrink=True)
        self.assertEqual(len([e for e in self.entries(big['name']) if e.kind == 'build']), 2)

    def test_dry_run_reports_why_a_crossing_is_not_pinned(self):
        why = {'reason': 'unreachable', 'detail': 'no straight cell', 'banks': [31, 31], 'deck': [30, 30]}
        gap = {'kind': 'crossing', 'where': [20, 10], 'track_index': 0, 'join_pinned': False, 'join_unpinned': why}
        pinned = {**gap, 'join_pinned': True}
        raw = {'plans': [{'line_id': 'line-one', 'gaps': [gap, pinned, {'kind': 'overhead', 'where': [1, 1]}]}]}
        old = {'kind': 'crossing', 'where': [1, 1], 'track_index': 0, 'join_pinned': False}
        [legacy] = F.join_report({'plans': [{'line_id': 'l', 'gaps': [old]}]})
        self.assertIn('NOT pinned (reason not recorded; re-plan to see why)', legacy)
        flagged, flush = F.join_report(raw)
        self.assertIn('NOT pinned (unreachable): no straight cell', flagged)
        self.assertIn('banks [31, 31], deck [30, 30]', flagged)
        self.assertIn('pinned flush', flush)
        self.assertNotIn('flat run cut', flush)
        [short] = F.join_report({'plans': [{'line_id': 'l', 'gaps': [{**pinned, 'join_pin_run': 4}]}]})
        self.assertIn('flat run cut to 4 cells', short)
        stagger = {'at': [6917, -4291], 'cells': 5, 'shift': 1.41}
        [moved] = F.join_report({'plans': [{'line_id': 'l', 'gaps': [{**pinned, 'join_stagger': stagger}]}]})
        self.assertIn('pinned flush', moved)
        self.assertIn('5 staircase cells at 6917,-4291 regrouped (up to 1.41 blocks off the mapped line)', moved)

    def test_readback_retry_repairs_dropped_rail_inside_one_journal_entry(self):
        raw = spec()
        plan = F.build(raw)
        lost = tuple(raw['plans'][0]['rails'][5][:3])
        original = FakePaced.text
        dropped = []
        def text(client, name, args):
            result = original(client, name, args)
            if name == 'block_fill_batch' and not dropped:
                dropped.append(lost)
                self.blocks.write(lost, 'minecraft:air')
            return result
        with mock.patch.object(FakePaced, 'text', text), redirect_stdout(io.StringIO()):
            rep = self.run_apply(plan, meta=F.metadata(raw), strict=True, readback_retries=2)
        self.assertEqual(rep['mismatches'], 0)
        self.assertEqual(rep['readback_retries'], [{'attempt': 1, 'positions': 1}])
        self.assertEqual(len(self.entries(raw['name'])), 1)
        from block_store import same_state
        self.assertTrue(same_state(self.blocks.read(lost), plan.cells[lost]))

    def test_rail_lost_after_broad_readback_is_rechecked_and_repaired(self):
        raw = spec()
        plan = F.build(raw)
        lost = tuple(raw['plans'][0]['rails'][5][:3])
        original = self.blocks.read_many
        dropped = []

        def read_many(positions):
            actual = original(positions)
            # Begin sees air. The first post-write scan sees the rail, then a
            # later update removes it before the broad readback has completed.
            if plan.cells.keys() <= actual.keys() and same_state(plan.cells[lost], actual.get(lost)) and not dropped:
                dropped.append(lost)
                self.blocks.write(lost, 'minecraft:air')
            return actual

        with mock.patch.object(self.blocks, 'read_many', read_many), redirect_stdout(io.StringIO()):
            rep = self.run_apply(plan, meta=F.metadata(raw), strict=True, readback_retries=2)
        self.assertEqual(dropped, [lost])
        self.assertTrue(same_state(plan.cells[lost], self.blocks.read(lost)))
        self.assertEqual(rep['readback_retries'], [{'attempt': 1, 'positions': 1}])
        self.assertEqual(self.entries(raw['name'])[-1].status, 'landed')
        self.assertEqual([a['mismatches'] for a in rep['rail_audits']], [1, 0])
        key = ','.join(map(str, lost))
        self.assertEqual(rep['rail_audits'][0]['states'][key], 'minecraft:air')
        self.assertTrue(same_state(plan.cells[lost], rep['rail_audits'][1]['states'][key]))

    def test_rail_lost_during_each_readback_cannot_land(self):
        raw = spec()
        plan = F.build(raw)
        lost = tuple(raw['plans'][0]['rails'][5][:3])
        original = self.blocks.read_many

        def read_many(positions):
            actual = original(positions)
            if plan.cells.keys() <= actual.keys() and same_state(plan.cells[lost], actual.get(lost)):
                self.blocks.write(lost, 'minecraft:air')
            return actual

        with mock.patch.object(self.blocks, 'read_many', read_many), redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(SystemExit, 'readback has 1 mismatches'):
                self.run_apply(plan, meta=F.metadata(raw), strict=True, readback_retries=2)
        self.assertEqual(self.entries(raw['name'])[-1].status, 'begun')

    def test_wide_backup_is_tiled_and_undo_uses_every_tile(self):
        raw = F.plan_feature([line(((10, 10), (170, 10)))], ground(width=260), (0, 0))
        plan = F.build(raw)
        before = self.blocks.read_many(plan.cells)
        with redirect_stdout(io.StringIO()):
            self.run_apply(plan, meta=F.metadata(raw), strict=True, readback_retries=2)
        structure = self.entries(plan.name)[-1].meta['structure']
        self.assertGreater(len(structure['tiles']), 1)
        for tile in structure['tiles']:
            self.assertTrue(all(b-a+1 <= 128 for a, b in zip(tile['from'], tile['to'])))
        with redirect_stdout(io.StringIO()):
            self.run_undo(plan.name)
        self.assertEqual(self.blocks.read_many(plan.cells), before)

    def test_interrupted_wide_feature_recovers_every_backup_tile(self):
        import site_recover
        from journal_testkit import View
        raw = F.plan_feature([line(((10, 10), (170, 10)))], ground(width=260), (0, 0))
        plan = F.build(raw)
        before = self.blocks.read_many(plan.cells)
        FakePaced.abort_on_save = True
        with redirect_stdout(io.StringIO()), self.assertRaises(RuntimeError):
            self.run_apply(plan, meta=F.metadata(raw), strict=True, readback_retries=2)
        entry = self.entries(plan.name)[-1]
        names = [t['name'] for t in entry.meta['structure']['tiles']]
        self.blocks.write(next(iter(plan.cells)), 'minecraft:gold_block')
        # This position is inside a backup tile but outside every planned column.
        sentinel = (20, 32, 7)
        self.assertNotIn(sentinel, plan.cells)
        self.blocks.write(sentinel, 'minecraft:gold_block')
        FakePaced.abort_on_save = False
        with redirect_stdout(io.StringIO()):
            result = site_recover.recover((0, 0), apply=True, flush=lambda: None,
                                         world_factory=lambda: View(self.blocks))
        self.assertEqual(result['action'], 'rolled-back')
        self.assertTrue(names)
        self.assertEqual(self.blocks.read(sentinel), 'minecraft:gold_block')
        self.assertNotIn('structure_load_to_world', FakePaced.calls)
        self.assertEqual(self.blocks.read_many(plan.cells), before)

    def test_persistent_miss_fails_and_stays_begun(self):
        plan = F.build(spec())
        FakePaced.skip_fills = True
        with redirect_stdout(io.StringIO()), self.assertRaisesRegex(SystemExit, 'readback has'):
            self.run_apply(plan, meta=F.metadata(spec()), strict=True, readback_retries=2)
        self.assertEqual(self.entries(plan.name)[-1].status, 'begun')
        self.assertFalse(F.covered((0, 0), self.reg()))


class TestRailwayDecorReservation(unittest.TestCase):
    def test_woodland_decor_cannot_grow_on_a_railway_cut_above_its_owned_blocks(self):
        from types import SimpleNamespace
        import decor_layer as dl
        from block_store import MemoryBlocks
        from site_kit import World
        wood = {(x, z) for x in range(8, 24) for z in range(8, 24)}
        world = World(store=MemoryBlocks({(x, 64, z): 'minecraft:grass_block' for x, z in wood}, default='air'))
        vmap = SimpleNamespace(**{k: set() for k in
            ('road', 'feat', 'water', 'water_line', 'hedge', 'wall', 'fence', 'marks', 'open_paved')},
            furniture=[], road_lines=[], path_lines=[])
        ring = [[(8, 8), (24, 8), (24, 24), (8, 24), (8, 8)]]
        idx = mock.Mock(cells=lambda: {}, buildings={}, areas=[(ring, {'natural': 'wood'})])
        with JournalWorld() as jw:
            jw.build('railway_0_0', 'feature', {(x, 30, z): 'minecraft:stone' for x, z in wood},
                     meta={'kind': 'railway', 'boxes': [[0, 0, 127, 127]]})
            with mock.patch('ground_sources.OSMGround', return_value=vmap), \
                    mock.patch('osm_footprints.OSMIndex', return_value=idx), \
                    mock.patch.object(dl, 'neighbour_owned', return_value=set()), \
                    mock.patch.object(dl, 'load_masked_positions', return_value={}), \
                    mock.patch.object(dl.dplan, 'land_class_columns', return_value=dict.fromkeys(wood, 'natural')), \
                    mock.patch.object(dl.dplan, 'build_decor_plan', return_value={'items': []}), \
                    mock.patch.object(dl.ob, 'mapped_outbuilding_footprints', return_value=[]), \
                    mock.patch.object(dl.ob, 'lidar_rise', return_value=None), \
                    mock.patch.object(dl.sf, 'designer_items', return_value=[]), \
                    mock.patch.object(dl.sf, 'designer_observations', return_value=[]), \
                    mock.patch('lidar_heightmap.reference_world', return_value=mock.Mock(heightmap=lambda c: None)):
                with mock.patch('layer_common.railway_reserved_columns', return_value=set()):
                    baseline, _ = dl.plan_cell((0, 0), Plan('without-reservation'), world)
                protected, _ = dl.plan_cell((0, 0), Plan('reserved'), world)
            self.assertTrue(baseline)
            self.assertEqual(protected, {})
