"""Station complexes (#605): grouping, combined planning and build control. Fixtures only, no world.

The station fixture: two through tracks along z=0 and z=4 on flat ground at Y 30, a platform each
side, a station building behind the north platform, the station node inside it, and a footbridge
network over the tracks: a level deck at x=80 from the north platform to the south one, and a stair
down from each deck end along its platform.
"""
from __future__ import annotations

import copy
import json
import unittest

import numpy as np

import railway_plan
import station_evidence as ev
import station_plan as P
import structure_evidence as se

GROUND_Y = 30


def way(osm_id, points, **tags):
    return {'osm_id': str(osm_id), 'tags': tags, 'points': [tuple(p) for p in points]}


def ring(x0, z0, x1, z1):
    return [(x0, z0), (x1, z0), (x1, z1), (x0, z1), (x0, z0)]


def ground(x0=-150, z0=-120, width=600, depth=240, y=GROUND_Y):
    terrain = np.full((width, depth), y, dtype=np.int16)
    return {'x0': x0, 'z0': z0, 'terrain': terrain, 'h': terrain.copy(),
            'kind': np.zeros((width, depth), dtype=np.int16), 'have': np.ones((width, depth), dtype=bool)}


TRACKS = [way(1, [(0, 0), (200, 0)], railway='rail'), way(2, [(0, 4), (200, 4)], railway='rail')]
PLATFORMS = [way(11, ring(60, -6, 140, -3), railway='platform', public_transport='platform'),
             way(12, ring(60, 7, 140, 11), railway='platform', public_transport='platform')]
BUILDING = way(21, ring(100, -16, 115, -6), building='train_station', name='Fixture Halt')
STATION_NODE = {'osm_id': '31', 'tags': {'railway': 'station', 'name': 'Fixture Halt'}, 'at': (107, -12)}
BRIDGE = [way(41, [(80, -5), (80, 9)], highway='footway', bridge='yes', layer='1'),
          way(42, [(80, -5), (68, -5)], highway='steps', bridge='yes', layer='1'),
          way(43, [(80, 9), (92, 9)], highway='steps', bridge='yes', layer='1')]
ROAD_AWAY = way(51, [(300, -40), (300, 40)], highway='primary')


def station_ways(bridge=True):
    return TRACKS + PLATFORMS + [BUILDING, ROAD_AWAY] + (BRIDGE if bridge else [])


def candidate(bridge=True):
    (cand,) = ev.group_stations(station_ways(bridge), [STATION_NODE], cell_size=128)
    return cand


class GroupingTests(unittest.TestCase):
    def test_station_fixture_groups_into_one_candidate(self):
        cand = candidate()
        self.assertEqual(cand['name'], 'station_0_0_1')
        self.assertEqual([p['osm_id'] for p in cand['platforms']], ['11', '12'])
        self.assertEqual([p['track'] for p in cand['platforms']], ['1', '2'])
        self.assertEqual([t['osm_id'] for t in cand['tracks']], ['1', '2'])
        self.assertEqual([b['osm_id'] for b in cand['buildings']], ['21'])
        self.assertEqual([s['osm_id'] for s in cand['stations']], ['31'])
        self.assertEqual(sorted(m['structure']['osm_id'] for m in cand['structures']), ['41', '42', '43'])
        self.assertTrue(cand['label'].startswith('Fixture Halt'))
        self.assertNotIn('osm:way/51', cand['refs'])

    def test_grouping_ignores_input_order(self):
        a = ev.group_stations(station_ways(), [STATION_NODE], cell_size=128)
        b = ev.group_stations(list(reversed(station_ways())), [STATION_NODE], cell_size=128)
        self.assertEqual(json.dumps(a, sort_keys=True), json.dumps(b, sort_keys=True))

    def test_a_platform_without_a_track_is_skipped_with_its_reason(self):
        bus = way(13, ring(60, -40, 80, -37), public_transport='platform')
        (cand,) = ev.group_stations(station_ways() + [bus], [STATION_NODE], cell_size=128)
        self.assertEqual([p['osm_id'] for p in cand['platforms']], ['11', '12'])
        self.assertEqual([(s['osm_id'], 'not a rail platform' in s['why']) for s in cand['skipped']],
                         [('13', True)])

    def test_bus_platforms_are_not_platforms(self):
        self.assertFalse(ev.is_platform({'public_transport': 'platform', 'bus': 'yes'}))
        self.assertFalse(ev.is_platform({'public_transport': 'platform', 'highway': 'bus_stop'}))
        self.assertTrue(ev.is_platform({'railway': 'platform'}))

    def test_a_station_with_no_bridge_still_groups(self):
        cand = candidate(bridge=False)
        self.assertEqual(cand['structures'], [])
        self.assertEqual(len(cand['platforms']), 2)

    def test_a_bridge_far_from_the_platforms_is_not_a_member(self):
        far = way(61, [(180, -8), (180, 12)], highway='footway', bridge='yes', layer='1')
        (cand,) = ev.group_stations(station_ways() + [far], [STATION_NODE], cell_size=128)
        self.assertNotIn('61', [m['structure']['osm_id'] for m in cand['structures']])

    def test_platforms_with_no_station_node_still_make_a_station(self):
        (cand,) = ev.group_stations(TRACKS + PLATFORMS, cell_size=128)
        self.assertEqual((cand['stations'], cand['buildings'], len(cand['platforms'])), ([], [], 2))


class PlanTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cand = candidate()
        cls.doc = P.plan_station(cls.cand, ground())

    def test_plans_without_failures_in_order(self):
        self.assertEqual(self.doc['failures'], [])
        self.assertEqual(self.doc['order'], ['tracks', 'platforms', 'buildings', 'bridge'])
        self.assertEqual(self.doc['owners']['buildings'], 'feature_build')

    def test_rails_under_the_span_are_in_the_combined_plan(self):
        rows = self.doc['tracks']['rails_under_span']
        self.assertEqual({r['osm_id'] for r in rows}, {'41'})
        (row,) = rows
        self.assertGreater(row['columns'], 0)
        self.assertEqual(len(row['rails']), row['columns'])
        rails = {(r[0], r[2]) for p in self.doc['tracks']['plans'] for r in p['rails']}
        self.assertTrue({(80, 0), (80, 4)} <= rails)
        self.assertEqual([g for p in self.doc['tracks']['plans'] for g in p['gaps']], [])
        self.assertEqual(self.doc['planned_decks']['41']['underside'], GROUND_Y + railway_plan.RAIL_CLEARANCE + 1)

    def test_the_same_footbridge_alone_leaves_no_rails_under_it(self):
        """What trial 599 saw: unknown deck height, an overhead gap, no rails under the span."""
        import railway_feature
        lines = P.lines_for(self.cand['tracks'], self.cand['structures'])
        spec = railway_feature.plan_feature(lines, ground(), (0, 0), structures={})
        rails = {(r[0], r[2]) for p in spec['plans'] for r in p['rails']}
        self.assertNotIn((80, 0), rails)
        self.assertEqual({g['kind'] for p in spec['plans'] for g in p['gaps']}, {'overhead'})

    def test_platforms_stand_level_with_the_rail_beside_the_track(self):
        rails = {(r[0], r[2]): r[1] for p in self.doc['tracks']['plans'] for r in p['rails']}
        rail_y = set(rails.values())
        for plat in self.doc['platforms']:
            self.assertEqual((plat['level']['min'], plat['level']['max']), (min(rail_y), max(rail_y)))
            cols = {(x, z) for x, z, _y in plat['columns']}
            self.assertFalse({(x, z) for x, z in cols} & set(rails))
            self.assertTrue(all(abs(z - 0) > P.TRACK_CLEAR and abs(z - 4) > P.TRACK_CLEAR for _x, z in cols))

    def test_stairs_land_on_platform_height(self):
        landings = [j for j in self.doc['joins'] if j['kind'] == 'landing']
        self.assertEqual({(j['member'], j['meets']) for j in landings},
                         {('structure-42', 'platform-11'), ('structure-43', 'platform-12')})
        for j in landings:
            self.assertEqual(j['level'], j['platform_level'])
        members = {m['id']: m for c in self.doc['bridge']['complexes'] for m in c['members']}
        deck = members['structure-41']['level']['top']
        self.assertEqual(deck, GROUND_Y + railway_plan.RAIL_CLEARANCE + 1)
        for sid in ('structure-42', 'structure-43'):
            self.assertEqual(members[sid]['level']['top'], deck)
            self.assertEqual(members[sid]['level']['base'], GROUND_Y + 1)

    def test_the_building_floor_meets_its_platform(self):
        (b,) = self.doc['buildings']
        self.assertEqual(b['join'], {'member': 'building-21', 'kind': 'floor', 'level': GROUND_Y + 1,
                                     'meets': 'platform-11', 'at': b['join']['at']})

    def test_no_bridge_block_lands_on_a_rail_or_its_formation(self):
        taken = set()
        for p in self.doc['tracks']['plans']:
            for x, y, z, _s, _b in p['rails']:
                taken |= {(x, y, z), (x, y - 1, z)}
        blocks = {(x, y, z) for c in self.doc['bridge']['complexes'] for m in c['members']
                  for x, y, z, _b in m['blocks']}
        self.assertFalse(blocks & taken)

    def test_the_plan_is_deterministic_and_json(self):
        again = P.plan_station(json.loads(json.dumps(self.cand)), ground())
        self.assertEqual(json.dumps(again, sort_keys=True), json.dumps(self.doc, sort_keys=True))

    def test_a_station_with_no_bridge_still_plans_platforms_and_building(self):
        doc = P.plan_station(candidate(bridge=False), ground())
        self.assertEqual(doc['failures'], [])
        self.assertIsNone(doc['bridge'])
        self.assertEqual(len(doc['platforms']), 2)
        self.assertEqual(doc['buildings'][0]['join']['meets'], 'platform-11')

    def test_a_stair_too_short_for_the_rise_fails_and_says_so(self):
        cand = copy.deepcopy(self.cand)
        for m in cand['structures']:
            if m['structure']['osm_id'] == '42':
                m['structure']['points'] = [[80, -5], [77, -5]]
                m['structure']['end'] = [77, -5]
        doc = P.plan_station(cand, ground())
        self.assertTrue(any(f['stage'] == 'bridge' and f['member'] == 'structure-42' for f in doc['failures']))

    def test_unknown_station_params_are_refused(self):
        with self.assertRaisesRegex(ValueError, 'unknown station param'):
            P.resolve_params({'platform_colour': 'red'})
        with self.assertRaisesRegex(ValueError, 'at least 2'):
            P.resolve_params({'platform_headroom': 1})


class DeckEvidenceTests(unittest.TestCase):
    def test_a_planned_deck_is_usable_evidence(self):
        from types import SimpleNamespace
        line = SimpleNamespace(overhead=[SimpleNamespace(osm_id='b', deck=frozenset({(1, 1)}))])
        under, report = railway_plan.deck_evidence(line, {'b': P.deck_record(40, 40, 'planned')})
        self.assertEqual(under, {(1, 1): 40})
        self.assertEqual((report[0]['status'], report[0]['usable']), (se.PLANNED, True))


if __name__ == '__main__':
    unittest.main()


# ---------------------------------------------------------------- feature: spec, readiness, build, split

import tempfile  # noqa: E402
from pathlib import Path  # noqa: E402

import station_feature as F  # noqa: E402
import structure_feature  # noqa: E402
from crossing_feature import NotReady  # noqa: E402
from journal_testkit import JournalWorld  # noqa: E402


def saved_spec(railway=('railway_0_0',), bridge=True):
    with tempfile.TemporaryDirectory() as tmp:
        path = F.write_candidate_spec(candidate(bridge), tmp, ground(), railway_features=railway)
        return json.loads(Path(path).read_text())


def land_railway(jw, spec, *, under=True):
    """Land the railway feature the way its build would, with or without the rails under the span."""
    import railway_feature
    decks = {k: P.deck_record(v['top'], v['underside'], 'test') for k, v in spec['planned_decks'].items()}
    if not under:
        decks = {}
    lines = P.lines_for(spec['tracks'], spec['structures'])
    rspec = railway_feature.plan_feature(lines, ground(), tuple(spec['cell']), structures=decks)
    cells = railway_feature.build(rspec).cells
    jw.build(spec['railway_features'][0], 'feature', cells, cell=tuple(spec['cell']),
             meta=railway_feature.metadata(rspec))
    return cells


class FeatureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.spec = saved_spec()

    def test_saved_spec_records_the_planned_deck_and_round_trips(self):
        self.assertEqual(self.spec['planned_decks'], {'41': {'top': 36, 'underside': 36}})
        self.assertEqual(F.load_spec_dict(json.loads(json.dumps(self.spec))), self.spec)
        self.assertEqual(F.feature_cell(self.spec['name']), (0, 0))

    def test_malformed_specs_are_refused(self):
        def bad(change, text):
            spec = copy.deepcopy(self.spec)
            change(spec)
            with self.assertRaisesRegex(ValueError, text):
                F.load_spec_dict(spec)
        bad(lambda s: s.update(name='station_0_0_2'), 'name must match')
        bad(lambda s: s.update(tracks=[]), 'needs its tracks')
        bad(lambda s: s['platforms'][0].pop('id'), 'needs an id')
        bad(lambda s: s.update(params={'platform_rise': -1}), 'at least 0')
        bad(lambda s: s.update(planned_decks={'41': {'top': 36}}), 'integer top and underside')
        bad(lambda s: s['structures'][0].update(recipe='castle'), 'unknown recipe')

    def test_no_railway_feature_named_is_not_ready(self):
        spec = saved_spec(railway=())
        with JournalWorld() as jw, self.assertRaisesRegex(NotReady, 'railway_features'):
            F.build(spec, jw.reg, ground())

    def test_missing_railway_feature_writes_nothing(self):
        with JournalWorld() as jw:
            with self.assertRaisesRegex(NotReady, 'railway_0_0'):
                F.build(self.spec, jw.reg, ground())
            self.assertEqual(list(jw.reg.entries(plan=self.spec['name'])), [])

    def test_a_railway_landed_without_rails_under_the_span_is_not_ready(self):
        with JournalWorld() as jw:
            land_railway(jw, self.spec, under=False)
            with self.assertRaisesRegex(NotReady, 'no rail under structure-41'):
                F.build(self.spec, jw.reg, ground())

    def test_tracks_first_then_platforms_and_bridge_without_touching_a_rail(self):
        with JournalWorld() as jw:
            rail_cells = land_railway(jw, self.spec)
            site, doc = F.build(self.spec, jw.reg, ground())
        self.assertIn((80, 31, 0), rail_cells)
        self.assertFalse(set(site.cells) & {p for p, b in rail_cells.items() if b != 'minecraft:air'})
        self.assertEqual(site.cells[(100, 31, -5)], 'minecraft:smooth_stone')
        deck = {p for p, b in site.cells.items() if p[1] == 36 and p[0] == 80 and 'air' not in b}
        self.assertTrue({(80, 36, 0), (80, 36, 4)} <= deck)
        meta = F.metadata(self.spec, doc)
        self.assertEqual((meta['kind'], meta['railway_features']), ('station', ['railway_0_0']))
        self.assertTrue(meta['protected_air'])

    def test_recorded_decks_feed_the_railway_build(self):
        with tempfile.TemporaryDirectory() as tmp:
            F.write_candidate_spec(candidate(), tmp, ground(), railway_features=['railway_0_0'])
            decks = F.recorded_decks(tmp)
        self.assertEqual(list(decks), ['41'])
        self.assertEqual((decks['41'].height.status, decks['41'].height.underside), (se.PLANNED, 36))

    def test_saving_is_idempotent_and_refuses_a_different_spec(self):
        with tempfile.TemporaryDirectory() as tmp:
            a = F.write_candidate_spec(candidate(), tmp, ground(), railway_features=['railway_0_0'])
            b = F.write_candidate_spec(candidate(), tmp, ground(), railway_features=['railway_0_0'])
            self.assertEqual(a, b)
            with self.assertRaisesRegex(ValueError, 'differs'):
                F.write_candidate_spec(candidate(), tmp, ground(), railway_features=['railway_9_9'])

    def test_splitting_the_bridge_out_records_its_levels_and_it_builds_to_them_alone(self):
        rest, apart = F.split_member(self.spec, 'bridge', ground())
        (row,) = rest['split']
        self.assertEqual((row['kind'], row['neighbour']), ('structure', apart['name']))
        self.assertEqual(row['levels'], {'structure-41': 36, 'structure-42': 36, 'structure-43': 36})
        self.assertEqual({(j['member'], j['level']) for j in row['landings']},
                         {('structure-42', 31), ('structure-43', 31)})
        alone = structure_feature.plan_complex(apart, ground())
        self.assertEqual(alone['failures'], [])
        levels = {m['id']: (m['level']['top'], m['level'].get('base')) for c in alone['complexes']
                  for m in c['members']}
        self.assertEqual(levels, {'structure-41': (36, None), 'structure-42': (36, 31),
                                  'structure-43': (36, 31)})
        # the station still plans the rails under the recorded deck, and builds only its platforms
        doc = F.plan(rest, ground())
        self.assertEqual(doc['failures'], [])
        self.assertIsNone(doc['bridge'])
        self.assertEqual(doc['order'], ['tracks', 'platforms', 'buildings'])
        (under,) = doc['tracks']['rails_under_span']
        self.assertEqual(len(under['rails']), under['columns'])

    def test_a_split_bridge_with_no_recorded_deck_is_refused(self):
        rest, _apart = F.split_member(self.spec, 'bridge', ground())
        rest['planned_decks'] = {}
        doc = F.plan(rest, ground())
        self.assertIn('no deck level is recorded', doc['failures'][0]['conflict'])

    def test_splitting_a_building_records_its_floor_level(self):
        rest, row = F.split_member(self.spec, 'building-21', ground())
        self.assertEqual((row['level'], row['meets']), (GROUND_Y + 1, 'platform-11'))
        self.assertEqual(rest['split'][-1]['builder'], 'feature_build')
        with self.assertRaisesRegex(ValueError, 'already split out'):
            F.split_member(rest, 'building-21', ground())

    def test_platforms_are_never_split_out(self):
        with self.assertRaisesRegex(ValueError, 'not split out'):
            F.split_member(self.spec, 'platform-11', ground())

    def test_station_entries_protect_their_air_from_later_layers(self):
        with JournalWorld() as jw:
            land_railway(jw, self.spec)
            site, doc = F.build(self.spec, jw.reg, ground())
            jw.build(self.spec['name'], 'feature', site.cells, cell=(0, 0), meta=F.metadata(self.spec, doc))
            protected = structure_feature.protected_states(jw.reg, [(0, 0)])
        self.assertIn((80, 37, 0), protected)
