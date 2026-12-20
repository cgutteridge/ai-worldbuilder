"""Crossing spec, not-ready gate and builder, on synthetic plans and MemoryBlocks."""
from __future__ import annotations

import io
import json
import unittest
from contextlib import redirect_stdout
from unittest import mock

import numpy as np

import crossing_feature as C
import railway_feature as F
from journal_testkit import JournalWorld, LiveApplyCase
from railway_evidence import LevelCrossing, Line


def ground(x0=-50, z0=-50, width=180, depth=120):
    terrain = np.full((width, depth), 30.)
    return {'x0': x0, 'z0': z0, 'terrain': terrain, 'h': terrain.copy()}


def line(points=((10, 10), (30, 10)), *, crossings=()):
    return Line('line-one', (tuple(points),), (('w1',),), crossings, (), ())


def railway():
    crossing = LevelCrossing('n2', 'line-one', 0, (20, 10), 10, None, None, None, None, None)
    return F.plan_feature([line(crossings=(crossing,))], ground(), (0, 0),
                          crossing_roads={'n2': {'highway': 'residential', 'width': '4'}})


def spec_from(raw, **extra):
    """A crossing spec whose joins are the planned gap's two ends."""
    plan = raw['plans'][0]
    gap = plan['gaps'][0]
    columns = [list(column) for column in gap['columns']]
    road = []
    for x, z in columns:
        road.extend(([x, z], [x, z - 1], [x, z + 1]))
    spec = {
        'kind': 'crossing', 'name': 'crossing_0_0_1', 'cell': [0, 0], 'n': 1,
        'abutments': [
            {'feature': raw['name'], 'line_id': plan['line_id'], 'source': gap['source'],
             'ends': [gap['ends'][0]]},
            {'feature': raw['name'], 'line_id': plan['line_id'], 'source': gap['source'],
             'ends': [gap['ends'][1]]},
        ],
        'tracks': [{'track_index': gap['track_index'], 'columns': columns}],
        'road': {'way_ids': ['road-1'], 'surface': 'tarmac', 'columns': road},
        'evidence': {'osm': {}, 'frames': ['frame-1']},
    }
    spec.update(extra)
    return spec


def pair_meta(feature, end, source='n2'):
    """One landed line feature holding a single crossing end."""
    return {
        'kind': 'railway', 'boxes': [[0, 0, 127, 127]], 'line_ids': ['line-one'],
        'joins': [], 'junctions': [],
        'gaps': [{'kind': 'crossing', 'source': source, 'line_id': 'line-one', 'track_index': 0,
                  'ends': [end], 'where': list(end['at']), 'columns': [[6, 0]]}],
    }


class TestCrossingSpec(unittest.TestCase):
    def test_recorded_landing_metadata_survives_spec_loading(self):
        spec = spec_from(railway())
        parsed = C.load_spec_dict(spec)
        for a, b in zip(spec['abutments'], parsed['abutments']):
            self.assertEqual(a['ends'], b['ends'])

    def test_landing_metadata_is_validated_and_must_match_the_landed_line(self):
        spec = spec_from(railway())
        for key, value in (('min_step_run', 0), ('run', -1), ('run', True),
                           ('continuation', [[1, 2, 3]])):
            bad = json.loads(json.dumps(spec))
            bad['abutments'][0]['ends'][0][key] = value
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                C.load_spec_dict(bad)
        abutment = spec['abutments'][0]
        end = abutment['ends'][0]
        gap = {'kind': 'crossing', 'line_id': abutment['line_id'], 'source': abutment['source'], 'ends': [end]}
        self.assertTrue(C._end_matches(gap, end, abutment, 'crossing'))
        changed = {**end, 'min_step_run': 1}
        self.assertFalse(C._end_matches(gap, changed, abutment, 'crossing'))

    def test_unknown_block_and_disagreeing_flags_are_rejected(self):
        raw = railway()
        spec = spec_from(raw)
        spec['evidence']['osm'] = {'crossing:light': 'yes'}
        spec['light'] = {'flag': 'yes', 'block': 'not_a_real_block', 'positions': [[1, 2, 3]]}
        with self.assertRaisesRegex(ValueError, 'not a valid block'):
            C.load_spec_dict(spec)
        spec['light']['block'] = 'redstone_lamp'
        spec['light']['flag'] = 'no'
        with self.assertRaisesRegex(ValueError, 'disagrees'):
            C.load_spec_dict(spec)

    def test_barrier_kind_resolves_through_the_shared_vocabulary(self):
        self.assertEqual(C.resolve_block('plank_fence'), 'oak_planks')
        self.assertEqual(C.resolve_block('iron_bars'), 'iron_bars')

    def test_bridge_header_rejects_geometry_and_reads_joins(self):
        end_a = {'track_index': 0, 'at': [5, 0], 'level': 31, 'direction': 'east'}
        end_b = {'track_index': 0, 'at': [7, 0], 'level': 31, 'direction': 'west'}
        spec = {
            'kind': 'bridge', 'name': 'bridge_0_0_1', 'cell': [0, 0], 'n': 1,
            'abutments': [
                {'feature': 'railway_a', 'line_id': 'line-one', 'source': 'span-1', 'ends': [end_a]},
                {'feature': 'railway_b', 'line_id': 'line-one', 'source': 'span-1', 'ends': [end_b]},
            ],
            'evidence': {'osm': {}, 'frames': []},
            'road': {'way_ids': ['w'], 'surface': 'tarmac', 'columns': [[6, 0]]},
        }
        with self.assertRaisesRegex(ValueError, 'geometry is not part of this spec'):
            C.load_spec_dict(spec)
        del spec['road']
        saved = C.load_spec_dict(spec)
        with JournalWorld() as jw:
            jw.build('railway_a', 'feature', {(5, 31, 0): 'minecraft:stone'}, cell=(0, 0),
                     meta=pair_meta('railway_a', end_a, 'span-1') | {'gaps': [{
                         **pair_meta('railway_a', end_a, 'span-1')['gaps'][0], 'kind': 'bridge'}]})
            jw.build('railway_b', 'feature', {(7, 31, 0): 'minecraft:stone'}, cell=(0, 0),
                     meta=pair_meta('railway_b', end_b, 'span-1') | {'gaps': [{
                         **pair_meta('railway_b', end_b, 'span-1')['gaps'][0], 'kind': 'bridge'}]})
            C.require_ready(saved, jw.reg)
            with self.assertRaisesRegex(ValueError, 'geometry is not implemented'):
                C.build(saved, jw.reg)
            self.assertEqual(list(jw.reg.entries(plan='bridge_0_0_1')), [])


class TestCrossingGate(unittest.TestCase):
    def ends(self):
        return (
            {'track_index': 0, 'at': [5, 0], 'level': 31, 'direction': 'east'},
            {'track_index': 0, 'at': [7, 0], 'level': 31, 'direction': 'west'},
        )

    def spec(self):
        left, right = self.ends()
        return {
            'kind': 'crossing', 'name': 'crossing_0_0_1', 'cell': [0, 0], 'n': 1,
            'abutments': [
                {'feature': 'railway_a', 'line_id': 'line-one', 'source': 'n2', 'ends': [left]},
                {'feature': 'railway_b', 'line_id': 'line-one', 'source': 'n2', 'ends': [right]},
            ],
            'tracks': [{'track_index': 0, 'columns': [[6, 0]]}],
            'road': {'way_ids': ['road-1'], 'surface': 'tarmac',
                     'columns': [[6, 0], [6, -1], [6, 1]]},
            'evidence': {'osm': {}, 'frames': []},
        }

    def land(self, jw, name, end):
        jw.build(name, 'feature',
                 {(end['at'][0], end['level'], end['at'][1]): 'minecraft:stone'},
                 cell=(0, 0), meta=pair_meta(name, end))

    def two_track_spec(self):
        """One road over two tracks; each track has its own map node."""
        a0 = {'track_index': 0, 'at': [5, 0], 'level': 31, 'direction': 'east', 'source': 'n-a'}
        b0 = {'track_index': 0, 'at': [7, 0], 'level': 31, 'direction': 'west', 'source': 'n-a'}
        a1 = {'track_index': 1, 'at': [5, 5], 'level': 31, 'direction': 'east', 'source': 'n-b'}
        b1 = {'track_index': 1, 'at': [7, 5], 'level': 31, 'direction': 'west', 'source': 'n-b'}
        spec = {
            'kind': 'crossing', 'name': 'crossing_0_0_1', 'cell': [0, 0], 'n': 1,
            'abutments': [
                {'feature': 'railway_a', 'line_id': 'line-one', 'ends': [a0, a1]},
                {'feature': 'railway_a', 'line_id': 'line-one', 'ends': [b0, b1]},
            ],
            'tracks': [{'track_index': 0, 'columns': [[6, 0]]}, {'track_index': 1, 'columns': [[6, 5]]}],
            'road': {'way_ids': ['road-1'], 'surface': 'tarmac',
                     'columns': [[6, z] for z in range(-1, 7)]},
            'evidence': {'osm': {}, 'frames': []},
        }
        return spec, (a0, b0, a1, b1)

    def test_one_spec_holds_two_tracks_with_different_sources(self):
        spec, (a0, b0, a1, b1) = self.two_track_spec()
        def recorded(*ends):
            return [{k: v for k, v in end.items() if k != 'source'} for end in ends]

        gaps = [
            {'kind': 'crossing', 'source': 'n-a', 'line_id': 'line-one', 'track_index': 0,
             'ends': recorded(a0, b0), 'where': [6, 0], 'columns': [[6, 0]]},
            {'kind': 'crossing', 'source': 'n-b', 'line_id': 'line-one', 'track_index': 1,
             'ends': recorded(a1, b1), 'where': [6, 5], 'columns': [[6, 5]]},
        ]
        meta = pair_meta('railway_a', a0) | {'gaps': gaps}
        with JournalWorld() as jw:
            jw.build('railway_a', 'feature', {(5, 31, 0): 'minecraft:stone'}, cell=(0, 0), meta=meta)
            plan = C.build(json.loads(json.dumps(spec)), jw.reg)
            self.assertTrue(plan.cells[(6, 31, 0)].startswith('minecraft:powered_rail'))
            self.assertTrue(plan.cells[(6, 31, 5)].startswith('minecraft:powered_rail'))
            # A wrong per-end source is refused, nothing written.
            bad = json.loads(json.dumps(spec))
            bad['abutments'][0]['ends'][1]['source'] = 'n-a'
            with self.assertRaisesRegex(ValueError, 'does not match a recorded gap end'):
                C.build(bad, jw.reg)
            self.assertEqual(list(jw.reg.entries(plan=spec['name'])), [])

    def test_every_end_needs_a_source(self):
        spec, _ends = self.two_track_spec()
        del spec['abutments'][1]['ends'][1]['source']
        with self.assertRaisesRegex(ValueError, 'needs a source id'):
            C.load_spec_dict(spec)

    def test_missing_neighbours_write_nothing(self):
        spec = self.spec()
        watched = {(6, y, 0) for y in range(28, 36)}
        with JournalWorld() as jw:
            before = jw.blocks.read_many(watched)
            with self.assertRaisesRegex(C.NotReady, 'not ready'):
                C.build(spec, jw.reg)
            self.assertEqual(jw.blocks.read_many(watched), before)
            self.assertEqual(list(jw.reg.entries(plan=spec['name'])), [])
            self.land(jw, 'railway_a', self.ends()[0])
            with self.assertRaisesRegex(C.NotReady, 'railway_b'):
                C.build(spec, jw.reg)
            self.assertEqual(jw.blocks.read_many(watched), before)
            self.assertEqual(list(jw.reg.entries(plan=spec['name'])), [])

    def test_both_neighbours_lay_a_continuous_powered_rail_and_no_gates(self):
        left, right = self.ends()
        with JournalWorld() as jw:
            self.land(jw, 'railway_a', left)
            self.land(jw, 'railway_b', right)
            plan = C.build(self.spec(), jw.reg)
        self.assertEqual(plan.cells[(6, 31, 0)], 'minecraft:powered_rail[shape=east_west,powered=true]')
        self.assertEqual(plan.cells[(6, 30, 0)], 'minecraft:gray_concrete')
        self.assertEqual(plan.cells[(6, 29, 0)], 'minecraft:redstone_torch')
        self.assertEqual(plan.cells[(6, 28, 0)], 'minecraft:stone')
        self.assertEqual(plan.cells[(6, 30, -1)], 'minecraft:gray_concrete')
        self.assertFalse(any('fence' in block or 'iron_bars' in block or block.endswith('bell')
                             for block in plan.cells.values()))

    def test_barrier_flag_places_the_named_block(self):
        left, right = self.ends()
        spec = self.spec()
        spec['evidence']['osm'] = {'crossing:barrier': 'double_half'}
        spec['barrier'] = {
            'flag': 'double_half',
            'blocks': {'post': 'oak_fence', 'bar': 'iron_bars'},
            'positions': [{'at': [6, 31, -1], 'part': 'post'}, {'at': [6, 32, -1], 'part': 'bar'}],
        }
        with JournalWorld() as jw:
            self.land(jw, 'railway_a', left)
            self.land(jw, 'railway_b', right)
            plan = C.build(spec, jw.reg)
        self.assertEqual(plan.cells[(6, 31, -1)], 'minecraft:oak_fence')
        self.assertEqual(plan.cells[(6, 32, -1)], 'minecraft:iron_bars')


class TestDeckLevel(TestCrossingGate):
    """The deck is the block under the rail and must meet the approach ground (#571)."""

    def ready(self, jw):
        left, right = self.ends()
        self.land(jw, 'railway_a', left)
        self.land(jw, 'railway_b', right)

    def lifted(self, rise):
        low = ground()
        low['terrain'] = low['terrain'] + rise
        return low

    def test_flush_deck_reports_no_step_and_builds(self):
        spec = C.load_spec_dict(self.spec())
        report = C.level_report(spec, ground())
        self.assertEqual((report['deck'], report['rail'], report['steps'], report['max_step']),
                         (30, 31, {0: 8}, 0))
        self.assertIn('deck y30 (top 31.0), rail y31; approach step per edge: 8 at +0', C.describe_levels(report))
        with JournalWorld() as jw:
            self.ready(jw)
            plan = C.build(self.spec(), jw.reg, ground())
        self.assertEqual(plan.cells[(6, 30, 1)], 'minecraft:gray_concrete')

    def test_approach_above_the_deck_is_refused_with_the_measured_step(self):
        with JournalWorld() as jw:
            self.ready(jw)
            with self.assertRaisesRegex(C.DeckStep, r'not flush.*8 at \+1.*joins vs ground: \[1\]') as ctx:
                C.build(self.spec(), jw.reg, self.lifted(1))
            self.assertIn('accept_step to 1', str(ctx.exception))
            self.assertEqual(list(jw.reg.entries(plan='crossing_0_0_1')), [])

    def test_approach_below_the_deck_is_also_a_step(self):
        with JournalWorld() as jw:
            self.ready(jw)
            with self.assertRaisesRegex(C.DeckStep, r'8 at -2'):
                C.build(self.spec(), jw.reg, self.lifted(-2))

    def test_accept_step_lets_the_owner_build_a_known_step(self):
        spec = self.spec()
        spec['road']['accept_step'] = 1
        with JournalWorld() as jw:
            self.ready(jw)
            C.build(spec, jw.reg, self.lifted(1))
            with self.assertRaises(C.DeckStep):
                C.build(spec, jw.reg, self.lifted(2))

    def test_accept_step_must_be_a_nonnegative_integer(self):
        spec = self.spec()
        spec['road']['accept_step'] = -1
        with self.assertRaisesRegex(ValueError, 'accept_step'):
            C.load_spec_dict(spec)

    def test_no_lidar_beside_the_road_cannot_be_checked(self):
        blind = ground()
        blind['have'] = np.zeros(blind['terrain'].shape, dtype=bool)
        spec = C.load_spec_dict(self.spec())
        with self.assertRaisesRegex(C.DeckStep, 'cannot be checked'):
            C.require_flush(spec, blind)


class TestFurniture(TestCrossingGate):
    def furniture_spec(self):
        spec = self.spec()
        spec['evidence']['osm'] = {'crossing:barrier': 'yes', 'crossing:light': 'yes', 'crossing:bell': 'yes'}
        spec['barrier'] = {'flag': 'yes', 'blocks': {'post': 'oak_fence', 'arm': 'iron_bars'},
                           'positions': [{'at': [6, 32, -1], 'part': 'post'},
                                         {'at': [6, 33, -1], 'part': 'arm'},
                                         {'at': [8, 32, -2], 'part': 'post'}]}
        spec['light'] = {'flag': 'yes', 'block': 'redstone_lamp', 'positions': [[8, 33, -2]]}
        spec['bell'] = {'flag': 'yes', 'block': 'bell', 'positions': [[9, 32, -2]]}
        return spec

    def ready(self, jw, spec):
        for abutment in spec['abutments']:
            self.land(jw, abutment['feature'], abutment['ends'][0])

    def test_deck_rises_but_far_furniture_stays_on_unchanged_pavement(self):
        spec = self.furniture_spec()
        for abutment in spec['abutments']:
            abutment['ends'][0]['level'] += 1
        spec['road']['accept_step'] = 1
        g = ground()
        before = json.loads(json.dumps(spec))
        with JournalWorld() as jw:
            self.ready(jw, spec)
            plan = C.build(spec, jw.reg, g)
        self.assertEqual(plan.cells[(6, 32, -1)], 'minecraft:oak_fence')
        self.assertEqual(plan.cells[(6, 33, -1)], 'minecraft:iron_bars')
        self.assertEqual(plan.cells[(8, 31, -2)], 'minecraft:oak_fence')
        self.assertEqual(plan.cells[(8, 32, -2)], 'minecraft:redstone_lamp')
        self.assertEqual(plan.cells[(9, 31, -2)], 'minecraft:bell')
        self.assertEqual(C.furniture_report(spec, plan, g), {'floating': [], 'unknown_support': []})
        self.assertEqual(spec, before)

    def test_missing_ground_refuses_instead_of_trusting_saved_height(self):
        spec = self.furniture_spec()
        g = ground()
        g['terrain'][8 - g['x0'], -2 - g['z0']] = np.nan
        with JournalWorld() as jw:
            self.ready(jw, spec)
            with self.assertRaisesRegex(C.NotReady, 'no ground evidence'):
                C.build(spec, jw.reg, g)
            self.assertEqual(list(jw.reg.entries(plan=spec['name'])), [])

    def test_absolute_height_override_requires_a_reason_and_names_a_unique_column(self):
        for row in ({'column': [8, -2], 'base_y': 32},
                    {'column': [8, -2], 'base_y': 32, 'reason': ' '},
                    {'column': [8, -2], 'base_y': True, 'reason': 'measured'},
                    {'column': [99, -2], 'base_y': 32, 'reason': 'measured'}):
            spec = self.furniture_spec()
            spec['furniture_y_overrides'] = [row]
            with self.subTest(row=row), self.assertRaises(ValueError):
                C.load_spec_dict(spec)

    def test_dry_run_flags_a_gap_and_apply_requires_a_recorded_override(self):
        spec = self.furniture_spec()
        spec['furniture_y_overrides'] = [{'column': [8, -2], 'base_y': 32, 'reason': 'measured bracket'}]
        # A second floating piece within a column, above a missing intermediate block.
        spec['barrier']['positions'][1]['at'][1] = 34
        with JournalWorld() as jw:
            self.ready(jw, spec)
            out = io.StringIO()
            with mock.patch.object(C, 'load_spec', return_value=spec), \
                    mock.patch.object(C, 'ground_for_spec', return_value=ground()), \
                    mock.patch('site_kit.apply') as apply, redirect_stdout(out):
                plan = C.run('fixture.json', reg=jw.reg)
                self.assertIn('2 floating pieces', out.getvalue())
                self.assertEqual(C.furniture_report(spec, plan, ground())['floating'], [[6, 33, -1], [8, 32, -2]])
                apply.assert_called_once()
                self.assertTrue(apply.call_args.kwargs['dry'])
                apply.reset_mock()
                with self.assertRaisesRegex(C.FloatingFurniture, '--accept-floating'):
                    C.run('fixture.json', reg=jw.reg, do_apply=True)
                apply.assert_not_called()
                C.run('fixture.json', reg=jw.reg, do_apply=True, accept_floating='intentional suspended fixtures')
                meta = apply.call_args.kwargs['meta']
                self.assertEqual(meta['furniture_y_overrides'], spec['furniture_y_overrides'])
                self.assertEqual(meta['accept_floating'], 'intentional suspended fixtures')
                self.assertEqual(len(meta['furniture_support']['floating']), 2)
                with self.assertRaisesRegex(ValueError, 'needs a reason'):
                    C.run('fixture.json', reg=jw.reg, do_apply=True, accept_floating=' ')

    def test_planned_air_and_unknown_support_are_reported(self):
        spec = self.furniture_spec()
        with JournalWorld() as jw:
            self.ready(jw, spec)
            plan = C.build(spec, jw.reg, ground())
        plan.set(8, 30, -2, 'air')
        self.assertIn([8, 31, -2], C.furniture_report(spec, plan, ground())['floating'])
        blind = ground()
        blind['have'] = np.zeros(blind['terrain'].shape, dtype=bool)
        spec['furniture_y_overrides'] = [{'column': [8, -2], 'base_y': 31, 'reason': 'survey'},
                                         {'column': [9, -2], 'base_y': 31, 'reason': 'survey'}]
        report = C.furniture_report(spec, plan, blind)
        self.assertIn([9, 31, -2], report['unknown_support'])

    def test_derived_furniture_cannot_overwrite_rails(self):
        spec = self.spec()
        spec['evidence']['osm'] = {'crossing:light': 'yes'}
        spec['light'] = {'flag': 'yes', 'block': 'redstone_lamp', 'positions': [[6, 99, 0]]}
        with JournalWorld() as jw:
            self.ready(jw, spec)
            with self.assertRaisesRegex(ValueError, 'replace a rail after deriving'):
                C.build(spec, jw.reg, ground())

    def test_ground_request_covers_far_furniture(self):
        spec = self.furniture_spec()
        spec['bell']['positions'] = [[1000, 32, -2000]]
        with mock.patch('railway_feature.ground_for_box', return_value={}) as fetch:
            C.ground_for_spec(spec)
        self.assertEqual(fetch.call_args.args[0], (4, -2002, 1002, 3))


class TestCrossingApply(LiveApplyCase):
    def test_apply_then_undo_restores_the_crossing_cells(self):
        raw = railway()
        gap = raw['plans'][0]['gaps'][0]
        level = gap['ends'][0]['level']
        spec = spec_from(raw)
        folder = self.t / 'site' / 'builds'
        folder.mkdir(parents=True)
        rail_path = folder / (raw['name'] + '.json')
        rail_path.write_text(json.dumps(raw))
        path = folder / (spec['name'] + '.json')
        path.write_text(json.dumps(spec))
        import site_lock
        flat = ground()
        with mock.patch.object(site_lock, 'check', lambda owner=None: None), \
                mock.patch.object(C, 'ground_for_spec', lambda spec: flat), redirect_stdout(io.StringIO()):
            F.run(rail_path, do_apply=True)
            crossing = C.build(spec, self.reg())
            before = self.blocks.read_many(crossing.cells)
            plan = C.run(path, do_apply=True)
        self.assertTrue(all(plan.cells[(x, level, z)].startswith('minecraft:powered_rail')
                            for x, z in gap['columns']))
        self.assertTrue(all(plan.cells[(x, level - 1, z)] == 'minecraft:gray_concrete'
                            for x, z in gap['columns']))
        entry = self.entries(spec['name'])[-1]
        self.assertEqual((entry.status, entry.meta['kind'], entry.meta['builder_name']),
                         ('landed', 'crossing', C.BUILDER))
        self.assertTrue(entry.meta['tiled_backup'])
        self.assertEqual(set(self.reg().recorded(spec['name'])), set(plan.cells))
        outside = next(p for p in F.build(raw).cells if p not in plan.cells)
        kept = self.blocks.read(outside)
        with redirect_stdout(io.StringIO()):
            self.run_undo(spec['name'])
        self.assertEqual(self.blocks.read_many(plan.cells), before)
        self.assertEqual(self.blocks.read(outside), kept)
        self.assertTrue(self.entries(spec['name'])[-1].undone)

    def test_readback_retries_a_dropped_rail(self):
        raw = railway()
        spec = spec_from(raw)
        with mock.patch('site_lock.check', lambda owner=None: None), redirect_stdout(io.StringIO()):
            self.run_apply(F.build(raw), cell=(0, 0), meta=F.metadata(raw), strict=True, readback_retries=2)
        plan = C.build(spec, self.reg())
        lost = next(iter(plan.cells))
        original = __import__('journal_testkit').FakePaced.text
        dropped = []

        def text(client, name, args):
            result = original(client, name, args)
            if name == 'block_fill_batch' and not dropped:
                dropped.append(lost)
                self.blocks.write(lost, 'minecraft:air')
            return result

        from journal_testkit import FakePaced
        with mock.patch.object(FakePaced, 'text', text), redirect_stdout(io.StringIO()):
            report = self.run_apply(plan, cell=(0, 0), meta=C.metadata(spec), strict=True, readback_retries=2)
        self.assertEqual(report['mismatches'], 0)
        self.assertEqual(report['readback_retries'], [{'attempt': 1, 'positions': 1}])
        self.assertEqual(len(self.entries(spec['name'])), 1)

    def test_registry_check_reports_a_malformed_spec(self):
        from cell_journal import Note
        from registry_verify import check_feature_specs
        spec = spec_from(railway())
        with JournalWorld() as jw:
            jw.reg.change(Note((0, 0), 'plan_feature', 'crossing', spec['name']))
            folder = jw.root / 'site' / 'builds'
            folder.mkdir(parents=True)
            path = folder / (spec['name'] + '.json')
            path.write_text(json.dumps(spec))
            # The gate is not a registry concern: a saved spec can be waiting on its lines.
            self.assertEqual(check_feature_specs(jw.reg, jw.root), [])
            path.write_text(json.dumps({'kind': 'crossing', 'name': spec['name']}))
            self.assertTrue(any(row['id'] == 'invalid-spec:' + spec['name']
                                for row in check_feature_specs(jw.reg, jw.root)))
