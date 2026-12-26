"""Station complexes (#605): combined planning and build control. Fixtures only, no world.

The fixture (:mod:`station_fixtures`): two tracks, a platform each side, a station building, and a
footbridge deck over the tracks with a stair down onto each platform.
"""
from __future__ import annotations

import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import railway_plan
import station_feature as F
import station_plan as P
import structure_evidence as se
import structure_feature
from crossing_feature import NotReady
from journal_testkit import JournalWorld
from station_fixtures import GROUND_Y, candidate, ground, save_railway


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

    def test_stair_landings_are_full_blocks_and_audited_on_the_platform(self):
        members = {m['id']: m for c in self.doc['bridge']['complexes'] for m in c['members']}
        for row in (j for j in self.doc['joins'] if j['kind'] == 'landing'):
            m = members[row['member']]
            j = next(j for j in m['joins'] if not j.get('joined'))
            landing = j['landing']
            self.assertEqual((landing['target'], landing['surface'], landing['step'], landing['dip']),
                             (row['platform_level'], row['platform_level'], 0, 0))
            x, z = j['meets']
            self.assertIn([x, landing['surface'], z, m['params']['deck_block']], m['blocks'])
            self.assertEqual(row['landing'], landing)
        self.assertIn('landing at', F.report(self.doc))

    def test_station_deck_preplanning_preserves_its_internal_flight_joins(self):
        deck = next(m for c in self.doc['bridge']['complexes'] for m in c['members']
                    if m['id'] == 'structure-41')
        self.assertTrue(all(j.get('joined') and j['approach'] == 0 for j in deck['joins']))
        self.assertTrue(all('landing' not in j for j in deck['joins']))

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


# ---------------------------------------------------------------- feature: spec, readiness, build, split


def saved_spec(railway=('railway_0_0',), bridge=True):
    with tempfile.TemporaryDirectory() as tmp:
        save_railway(tmp, candidate(bridge))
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
            with self.assertRaisesRegex(NotReady, 'lack rails .*station track columns'):
                F.build(self.spec, jw.reg, ground())

    def test_built_surface_keeps_the_flat_fixture_blocks_and_records_owners(self):
        planned = F.plan(self.spec, ground())
        with JournalWorld() as jw:
            land_railway(jw, self.spec)
            _site, built = F.build(self.spec, jw.reg, ground())
        for stage in ('platforms',):
            self.assertEqual([r['blocks'] for r in built[stage]],
                             [r['blocks'] for r in planned[stage]])
        self.assertEqual([m['blocks'] for c in built['bridge']['complexes'] for m in c['members']],
                         [m['blocks'] for c in planned['bridge']['complexes'] for m in c['members']])
        self.assertTrue(built['built_surface'])
        self.assertEqual({r['feature'] for r in built['built_surface']}, {'railway_0_0'})
        self.assertEqual(F.metadata(self.spec, built)['built_surface'], built['built_surface'])

    def test_split_surface_records_only_levels_that_have_not_been_built(self):
        with JournalWorld() as jw:
            land_railway(jw, self.spec)
            _rest, apart = F.split_member(self.spec, 'bridge', ground(), reg=jw.reg)
            from built_surface import BuiltSurface
            built = BuiltSurface(ground(), jw.reg).columns
        self.assertTrue(apart['surface'])  # platform levels are still planned
        self.assertFalse({(x, z) for x, z, _y in apart['surface']} & set(built))

    def test_bridge_support_uses_landed_slope_beside_the_station_track(self):
        with JournalWorld() as jw:
            cells = land_railway(jw, self.spec)
            cells[(79, GROUND_Y + 2, 8)] = 'minecraft:stone'
            jw.build('railway_0_0', 'feature', cells, cell=(0, 0))
            _site, doc = F.build(self.spec, jw.reg, ground())
        member = next(m for c in doc['bridge']['complexes'] for m in c['members']
                      if m['id'] == 'structure-41')
        support = [y for x, y, z, b in member['blocks'] if (x, z) == (79, 8)
                   and b == member['params']['pier_block'] and y < member['level']['underside']]
        self.assertEqual(min(support), GROUND_Y + 3)
        self.assertIn({'at': [79, 8], 'level': GROUND_Y + 2, 'feature': 'railway_0_0'},
                      doc['built_surface'])

    def test_a_later_air_clear_removes_a_landed_rail_from_readiness(self):
        with JournalWorld() as jw:
            land_railway(jw, self.spec)
            jw.build('later_cut', 'feature', {(80, GROUND_Y + 1, 0): 'minecraft:air'},
                     cell=(0, 0), modifies=('railway_0_0',))
            with self.assertRaisesRegex(NotReady, 'lack rails'):
                F.build(self.spec, jw.reg, ground())

    def test_tracks_first_then_platforms_and_bridge_without_touching_a_rail(self):
        with JournalWorld() as jw:
            rail_cells = land_railway(jw, self.spec)
            site, doc = F.build(self.spec, jw.reg, ground())
        self.assertIn((80, 31, 0), rail_cells)
        self.assertFalse(set(site.cells) & {p for p, b in rail_cells.items() if b != 'minecraft:air'})
        self.assertEqual(site.cells[(100, 31, -5)], 'minecraft:smooth_stone')
        deck = {p for p, b in site.cells.items() if p[1] == 36 and p[0] == 80 and b != 'minecraft:air'}
        self.assertTrue({(80, 36, 0), (80, 36, 4)} <= deck)
        meta = F.metadata(self.spec, doc)
        self.assertEqual((meta['kind'], meta['railway_features']), ('station', ['railway_0_0']))
        self.assertTrue(meta['protected_air'])

    def test_recorded_decks_feed_the_railway_build(self):
        with tempfile.TemporaryDirectory() as tmp:
            save_railway(tmp)
            F.write_candidate_spec(candidate(), tmp, ground(), railway_features=['railway_0_0'])
            decks = F.recorded_decks(tmp)
        self.assertEqual(list(decks), ['41'])
        self.assertEqual((decks['41'].height.status, decks['41'].height.underside), (se.PLANNED, 36))

    def test_saving_is_idempotent_and_refuses_a_different_spec(self):
        with tempfile.TemporaryDirectory() as tmp:
            save_railway(tmp)
            a = F.write_candidate_spec(candidate(), tmp, ground(), railway_features=['railway_0_0'])
            b = F.write_candidate_spec(candidate(), tmp, ground(), railway_features=['railway_0_0'])
            self.assertEqual(a, b)
            with self.assertRaisesRegex(ValueError, 'differs'):
                other = candidate()
                other['label'] = 'Changed label'
                F.write_candidate_spec(other, tmp, ground(), railway_features=['railway_0_0'])

    def test_splitting_the_bridge_out_records_its_levels_and_it_builds_to_them_alone(self):
        rest, apart = F.split_member(self.spec, 'bridge', ground())
        (row,) = rest['split']
        self.assertEqual((row['kind'], row['neighbour']), ('structure', apart['name']))
        self.assertEqual(row['levels'], {'structure-41': [36, 36, 36], 'structure-42': [36, 36, 31],
                                         'structure-43': [36, 36, 31]})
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


class DeckHandoffTests(unittest.TestCase):
    """The ordinary railway planner leaves explicit gaps until the station saves its decks."""

    @classmethod
    def setUpClass(cls):
        import railway_feature
        cls.cand = candidate()
        cls.lines = P.lines_for(cls.cand['tracks'], cls.cand['structures'])
        cls.initial = railway_feature.plan_feature(cls.lines, ground(), (0, 0), structures={})

    def save_initial(self, jw, initial):
        path = jw.root / 'site/builds/railway_0_0.json'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(initial))

    def test_ordinary_planned_and_landed_railways_can_receive_the_initial_station_deck(self):
        import railway_feature
        for landed in (False, True):
            with self.subTest(landed=landed), JournalWorld() as jw:
                self.save_initial(jw, self.initial)
                if landed:
                    jw.build('railway_0_0', 'feature', railway_feature.build(self.initial).cells,
                             cell=(0, 0), meta=railway_feature.metadata(self.initial))
                gaps = {tuple(c) for p in self.initial['plans'] for g in p['gaps'] for c in g['columns']}
                self.assertEqual(len(gaps), 8)
                path = F.write_candidate_spec(self.cand, jw.root, ground(), railway_features=['railway_0_0'])
                spec = F.load_spec(path)
                self.assertIn('41', spec['planned_decks'])
                with self.assertRaises(NotReady):
                    F.require_ready(spec, jw.reg)
                replanned = railway_feature.plan_feature(self.lines, ground(), (0, 0),
                                                        structures=F.recorded_decks(jw.root))
                jw.build('railway_0_0', 'feature', railway_feature.build(replanned).cells,
                         cell=(0, 0), meta=railway_feature.metadata(replanned))
                rails, _columns = F.require_ready(spec, jw.reg)
                self.assertTrue(gaps <= rails.keys())

    def test_unrelated_gap_kinds_and_sources_cannot_authorize_a_deck_handoff(self):
        import railway_feature
        for landed in (False, True):
            for key, value in (('kind', 'crossing'), ('source', 'other-bridge')):
                with self.subTest(landed=landed, field=key), JournalWorld() as jw:
                    initial = copy.deepcopy(self.initial)
                    if landed:
                        # The saved spec stays valid: landed proof must come from the journal.
                        self.save_initial(jw, initial)
                        meta = railway_feature.metadata(initial)
                        for gap in meta['gaps']:
                            gap[key] = value
                        jw.build('railway_0_0', 'feature', railway_feature.build(initial).cells,
                                 cell=(0, 0), meta=meta)
                    else:
                        for plan in initial['plans']:
                            for gap in plan['gaps']:
                                gap[key] = value
                        self.save_initial(jw, initial)
                    with self.assertRaisesRegex(F.StationRefused, 'lack rails.*station track columns'):
                        F.write_candidate_spec(self.cand, jw.root, ground(), railway_features=['railway_0_0'])
                    self.assertFalse((jw.root / 'site/builds/station_0_0_1.json').exists())

    def test_missing_boundary_rails_and_unrelated_missing_rails_still_refuse_saving(self):
        import railway_feature
        for landed in (False, True):
            for x in (20, 77):
                with self.subTest(landed=landed, missing=x), JournalWorld() as jw:
                    initial = copy.deepcopy(self.initial)
                    if landed:
                        self.save_initial(jw, initial)
                        jw.build('railway_0_0', 'feature', railway_feature.build(initial).cells,
                                 cell=(0, 0), meta=railway_feature.metadata(initial))
                        jw.build('later_cut', 'feature', {(x, GROUND_Y + 1, 0): 'minecraft:air'},
                                 cell=(0, 0), modifies=('railway_0_0',))
                    else:
                        initial['exclude_boxes'] = [[x, 0, x, 0]]
                        self.save_initial(jw, initial)
                    with self.assertRaisesRegex(F.StationRefused, 'lack rails.*station track columns'):
                        F.write_candidate_spec(self.cand, jw.root, ground(), railway_features=['railway_0_0'])

    def test_excluding_the_overhead_span_does_not_authorize_its_gap_columns(self):
        with JournalWorld() as jw:
            initial = copy.deepcopy(self.initial)
            initial['exclude_boxes'] = [[78, 0, 81, 4]]
            self.save_initial(jw, initial)
            with self.assertRaisesRegex(F.StationRefused, 'lack rails.*station track columns'):
                F.write_candidate_spec(self.cand, jw.root, ground(), railway_features=['railway_0_0'])

    def test_ordinary_plans_with_duplicate_gap_claims_are_ambiguous(self):
        with JournalWorld() as jw:
            self.save_initial(jw, self.initial)
            other = {**self.initial, 'name': 'railway_0_1', 'cell': [0, 1]}
            (jw.root / 'site/builds/railway_0_1.json').write_text(json.dumps(other))
            with self.assertRaisesRegex(F.StationRefused, 'ambiguous.*railway_0_0, railway_0_1'):
                F.write_candidate_spec(self.cand, jw.root, ground(), railway_features=['railway_0_0'])


class DiagonalRailwayCoverageTests(unittest.TestCase):
    """Alternate staircase corners need a continuous route belonging to the same railway."""

    def setUp(self):
        self.spec = {'cell': [0, 0], 'railway_features': ['railway_0_0'],
                     'tracks': [{'osm_id': '1', 'tags': {'railway': 'rail'},
                                 'points': [[0, 0], [3, 6]]}],
                     'structures': [], 'platforms': [], 'buildings': []}
        self.rails = [(0, 0), (1, 0), (1, 1), (1, 2), (2, 2), (2, 3),
                      (2, 4), (3, 4), (3, 5), (3, 6)]

    def land(self, jw, rails, name='railway_0_0'):
        jw.build(name, 'feature', {(x, GROUND_Y + 1, z): 'minecraft:rail' for x, z in rails},
                 cell=(0, 0))

    def test_readiness_accepts_alternate_diagonal_steps_in_both_directions(self):
        for reverse in (False, True):
            with self.subTest(reverse=reverse), JournalWorld() as jw:
                if reverse:
                    self.spec['tracks'][0]['points'].reverse()
                self.land(jw, self.rails)
                rails, _cols = F.require_ready(self.spec, jw.reg)
                self.assertEqual(set(rails), set(self.rails))

    def test_writer_coverage_accepts_unbuilt_alternate_steps(self):
        import railway_feature
        with JournalWorld() as jw:
            save_railway(jw.root)
            planned = {'name': 'railway_0_0', 'plans': [
                {'rails': [[x, GROUND_Y + 1, z, 'north_south', 'minecraft:rail']
                           for x, z in self.rails], 'gaps': []}]}
            with mock.patch.object(railway_feature, 'load_spec', return_value=planned):
                F._require_railway_coverage(self.spec, jw.reg, root=jw.root, error=F.StationRefused)

    def test_diagonal_gap_refuses_even_with_edge_adjacent_rails(self):
        # Removing a rail at either corner of a step must not be hidden by proximity.
        for missing in ((1, 0), (1, 1), (1, 2)):
            with self.subTest(missing=missing), JournalWorld() as jw:
                self.land(jw, [p for p in self.rails if p != missing])
                with self.assertRaisesRegex(NotReady, 'lack rails'):
                    F.require_ready(self.spec, jw.reg)

    def test_straight_gap_and_run_refuse_with_nearby_end_rails(self):
        self.spec['tracks'][0]['points'] = [[0, 0], [0, 6]]
        for missing in ({3}, {2, 3, 4}):
            with self.subTest(missing=missing), JournalWorld() as jw:
                self.land(jw, [(0, z) for z in range(7) if z not in missing])
                with self.assertRaisesRegex(NotReady, 'lack rails'):
                    F.require_ready(self.spec, jw.reg)

    def test_two_column_displacement_refuses(self):
        with JournalWorld() as jw:
            self.land(jw, [(x + 2, z) for x, z in self.rails])
            with self.assertRaises(NotReady):
                F.require_ready(self.spec, jw.reg)

    def test_other_railway_cannot_supply_the_alternate_corner(self):
        with JournalWorld() as jw:
            self.land(jw, [p for p in self.rails if p != (1, 1)])
            self.land(jw, [(1, 1)], name='railway_0_1')
            with self.assertRaisesRegex(NotReady, 'lack rails'):
                F.require_ready(self.spec, jw.reg)


class RailwayCoverageTests(unittest.TestCase):
    """Rail ownership follows columns, including when neighbouring specs share way ids."""

    def other_railway(self, root):
        other = candidate(bridge=False)
        other['cell'] = [0, 1]
        for key in ('tracks', 'platforms', 'buildings'):
            for row in other[key]:
                row['points'] = [[x, z + 40] for x, z in row['points']]
        return save_railway(root, other)

    def test_writer_refuses_wrong_planned_feature_with_shared_way_ids_before_saving(self):
        with JournalWorld() as jw:
            right = save_railway(jw.root)
            wrong = self.other_railway(jw.root)
            self.assertEqual([p['track_way_ids'] for p in right['plans']],
                             [p['track_way_ids'] for p in wrong['plans']])
            with self.assertRaisesRegex(F.StationRefused, 'do not cover.*railway_0_1'):
                F.write_candidate_spec(candidate(), jw.root, ground(), railway_features=[wrong['name']])
            self.assertFalse((jw.root / 'site/builds/station_0_0_1.json').exists())
            path = F.write_candidate_spec(candidate(), jw.root, ground(), railway_features=[right['name']])
            self.assertEqual(F.load_spec(path)['railway_features'], [right['name']])
            self.assertEqual(list(jw.reg.entries()), [])

    def test_writer_uses_journal_ownership_when_saved_specs_claim_the_same_tracks(self):
        import railway_feature
        with JournalWorld() as jw:
            right = save_railway(jw.root)
            wrong = self.other_railway(jw.root)
            jw.build(right['name'], 'feature', railway_feature.build(right).cells, cell=(0, 0))
            jw.build(wrong['name'], 'feature', railway_feature.build(wrong).cells, cell=(0, 1))
            # Stale spec text claims the right rails for the wrong feature.
            stale = {**right, 'name': wrong['name'], 'cell': wrong['cell']}
            (jw.root / 'site/builds' / (wrong['name'] + '.json')).write_text(json.dumps(stale))
            with self.assertRaisesRegex(F.StationRefused, 'do not cover.*railway_0_1'):
                F.write_candidate_spec(candidate(), jw.root, ground(), railway_features=[wrong['name']])
            path = F.write_candidate_spec(candidate(), jw.root, ground(), railway_features=[right['name']])
            rails, _cols = F.require_ready(F.load_spec(path), jw.reg)
            self.assertIn((80, 0), rails)

    def test_readiness_refuses_landed_feature_elsewhere_despite_shared_spec_way_ids(self):
        import railway_feature
        spec = saved_spec()
        with JournalWorld() as jw:
            right = save_railway(jw.root)
            wrong = self.other_railway(jw.root)
            jw.build(right['name'], 'feature', railway_feature.build(right).cells, cell=(0, 0))
            jw.build(wrong['name'], 'feature', railway_feature.build(wrong).cells, cell=(0, 1))
            spec['railway_features'] = [wrong['name']]
            with self.assertRaisesRegex(NotReady, 'do not cover.*railway_0_1'):
                F.require_ready(spec, jw.reg)
            self.assertEqual(list(jw.reg.entries(plan=spec['name'])), [])

    def test_readiness_checks_tracks_away_from_the_bridge_and_requires_each_named_feature(self):
        spec = saved_spec()
        with JournalWorld() as jw:
            land_railway(jw, spec)
            jw.build('later_cut', 'feature', {(20, GROUND_Y + 1, 0): 'minecraft:air'},
                     cell=(0, 0), modifies=('railway_0_0',))
            with self.assertRaisesRegex(NotReady, 'lack rails at 1 station track columns'):
                F.require_ready(spec, jw.reg)
        with JournalWorld() as jw:
            land_railway(jw, spec)
            jw.build('railway_0_1', 'feature', {(10, 31, 40): 'minecraft:rail'}, cell=(0, 0))
            spec['railway_features'].append('railway_0_1')
            with self.assertRaisesRegex(NotReady, 'do not cover.*railway_0_1'):
                F.require_ready(spec, jw.reg)

    def test_writer_does_not_count_rails_the_planned_feature_excludes(self):
        with JournalWorld() as jw:
            planned = save_railway(jw.root)
            planned['exclude_boxes'] = [[0, -1, 200, 1]]
            (jw.root / 'site/builds/railway_0_0.json').write_text(json.dumps(planned))
            with self.assertRaisesRegex(F.StationRefused, 'lack rails.*station track columns'):
                F.write_candidate_spec(candidate(), jw.root, ground(), railway_features=['railway_0_0'])
            self.assertFalse((jw.root / 'site/builds/station_0_0_1.json').exists())

    def test_writer_rejects_ambiguous_unbuilt_rail_columns(self):
        with JournalWorld() as jw:
            right = save_railway(jw.root)
            other = {**right, 'name': 'railway_0_1', 'cell': [0, 1]}
            (jw.root / 'site/builds/railway_0_1.json').write_text(json.dumps(other))
            with self.assertRaisesRegex(F.StationRefused, 'ambiguous.*railway_0_0, railway_0_1'):
                F.write_candidate_spec(candidate(), jw.root, ground(), railway_features=[right['name']])
            self.assertFalse((jw.root / 'site/builds/station_0_0_1.json').exists())

    def test_readiness_rejects_two_landed_owners_at_different_rail_levels(self):
        spec = saved_spec()
        with JournalWorld() as jw:
            land_railway(jw, spec)
            jw.build('railway_0_1', 'feature', {(80, GROUND_Y + 10, 0): 'minecraft:rail'}, cell=(0, 0))
            with self.assertRaisesRegex(NotReady, 'ambiguous.*railway_0_0, railway_0_1'):
                F.require_ready(spec, jw.reg)

    def test_multiple_named_features_can_cover_disjoint_station_tracks(self):
        spec = saved_spec()
        with JournalWorld() as jw:
            cells = land_railway(jw, spec)
        with JournalWorld() as jw:
            jw.build('railway_0_0', 'feature', {p: b for p, b in cells.items() if p[2] < 2}, cell=(0, 0))
            jw.build('railway_0_1', 'feature', {p: b for p, b in cells.items() if p[2] >= 2}, cell=(0, 0))
            spec['railway_features'] = ['railway_0_0', 'railway_0_1']
            rails, _cols = F.require_ready(spec, jw.reg)
            self.assertTrue({(80, 0), (80, 4)} <= rails.keys())


def shifted(cells, dy):
    """Railway cells with every rail and the column under it moved ``dy`` blocks (a railway landed off the re-plan)."""
    out = {}
    for (x, y, z), b in cells.items():
        out[(x, y + dy, z)] = b
    return out


class ReviewFixTests(unittest.TestCase):
    """Split-out coexistence, landed rails over the re-plan, settling and sloping ground."""

    @classmethod
    def setUpClass(cls):
        cls.spec = saved_spec()

    def test_a_split_out_bridge_and_the_station_platforms_write_disjoint_positions(self):
        rest, apart = F.split_member(self.spec, 'bridge', ground())
        whole = F.plan(self.spec, ground())
        with JournalWorld() as jw:
            land_railway(jw, rest)
            site, doc = F.build(rest, jw.reg, ground())
            jw.build(rest['name'], 'feature', site.cells, cell=(0, 0), meta=F.metadata(rest, doc))
            bridge_site, bridge_doc = structure_feature.build(apart, jw.reg, ground())
        self.assertEqual(bridge_doc['failures'], [])
        self.assertFalse(set(site.cells) & set(bridge_site.cells))
        # the split bridge builds exactly the blocks the station planned for it, stair feet on the platforms
        planned = {(x, y, z): b for c in whole['bridge']['complexes'] for m in c['members']
                   for x, y, z, b in m['blocks']}
        alone = {p: b for p, b in bridge_site.cells.items() if b != 'minecraft:air'}
        self.assertEqual(alone, planned)
        self.assertEqual(alone[(68, GROUND_Y + 1, -5)], 'minecraft:stone_bricks')  # the stair foot, on the platform
        self.assertTrue(any('stairs' in b for (x, _y, z), b in alone.items() if z == -5 and x < 80))
        self.assertEqual(site.cells[(100, GROUND_Y + 1, -5)], 'minecraft:smooth_stone')

    def test_platforms_follow_the_landed_rails_not_the_re_plan(self):
        import railway_feature
        lines = P.lines_for(self.spec['tracks'], self.spec['structures'])
        decks = {k: P.deck_record(v['top'], v['underside'], 'test') for k, v in self.spec['planned_decks'].items()}
        rspec = railway_feature.plan_feature(lines, ground(), (0, 0), structures=decks)
        landed = {(r[0], r[2]): r[1] + 1 for p in rspec['plans'] for r in p['rails']}
        doc = F.plan(self.spec, ground(), landed)
        self.assertEqual({(p['level']['min'], p['level']['max']) for p in doc['platforms']},
                         {(GROUND_Y + 2, GROUND_Y + 2)})
        self.assertEqual(doc['tracks']['source'], 'landed')

    def test_a_railway_landed_off_the_planned_level_is_refused_before_any_write(self):
        with JournalWorld() as jw:
            import railway_feature
            lines = P.lines_for(self.spec['tracks'], self.spec['structures'])
            decks = {k: P.deck_record(v['top'], v['underside'], 'test')
                     for k, v in self.spec['planned_decks'].items()}
            rspec = railway_feature.plan_feature(lines, ground(), (0, 0), structures=decks)
            jw.build('railway_0_0', 'feature', shifted(railway_feature.build(rspec).cells, 1), cell=(0, 0),
                     meta=railway_feature.metadata(rspec))
            with self.assertRaisesRegex(F.StationRefused, 'railway was planned under'):
                F.build(self.spec, jw.reg, ground())
            self.assertEqual(list(jw.reg.entries(plan=self.spec['name'])), [])

    def test_levels_that_do_not_settle_are_a_failure(self):
        with mock.patch.object(P, 'ROUNDS', 1):
            doc = P.plan_station(candidate(), ground())
        self.assertTrue(any('did not settle' in f['conflict'] for f in doc['failures']))

    def test_sloping_ground_keeps_stairs_on_platform_height_and_platforms_by_their_rail(self):
        hill = ground(hill=lambda x: GROUND_Y + max(0, min(3, (x - 40) // 30)))
        doc = P.plan_station(candidate(), hill)
        self.assertEqual(doc['failures'], [])
        landings = [j for j in doc['joins'] if j['kind'] == 'landing']
        self.assertEqual(len(landings), 2)
        for j in landings:
            self.assertEqual(j['level'], j['platform_level'])
        rails = {(r[0], r[2]): r[1] for p in doc['tracks']['plans'] for r in p['rails']}
        for plat in doc['platforms']:
            for x, z, y in plat['columns']:
                (_q, rail_y) = P._nearest((x, z), rails)
                self.assertEqual(y, rail_y)
        (row,) = doc['tracks']['rails_under_span']
        self.assertEqual(len(row['rails']), row['columns'])

    def private_rails(self):
        import railway_feature
        lines = P.lines_for(self.spec['tracks'], self.spec['structures'])
        decks = {k: P.deck_record(v['top'], v['underside'], 'test') for k, v in self.spec['planned_decks'].items()}
        rspec = railway_feature.plan_feature(lines, ground(), (0, 0), structures=decks)
        return {(r[0], r[2]): r[1] for p in rspec['plans'] for r in p['rails']}

    def test_rails_landed_higher_beside_the_platforms_refuse_a_split_bridge(self):
        """Same deck top over the span, but the stair feet would miss the raised platforms."""
        rest, _apart = F.split_member(self.spec, 'bridge', ground())
        landed = {q: y + (0 if 77 <= q[0] <= 83 else 1) for q, y in self.private_rails().items()}
        doc = F.plan(rest, ground(), landed)
        self.assertTrue(any('split it out again' in f['conflict'] for f in doc['failures']), doc['failures'])
        self.assertEqual(F.plan(rest, ground(), self.private_rails())['failures'], [])

    def test_platforms_leave_the_landed_railway_columns_beside_the_track(self):
        rails = self.private_rails()
        before = {(x, z) for plat in F.plan(self.spec, ground(), rails)['platforms'] for x, z, _y in plat['columns']}
        wide = {(x, -4) for x in range(60, 141)}
        self.assertTrue(before & wide)
        doc = F.plan(self.spec, ground(), rails, wide)
        cols = {(x, z) for plat in doc['platforms'] for x, z, _y in plat['columns']}
        self.assertFalse(cols & wide)
        self.assertTrue(any(z == -5 for _x, z in cols))

    def test_a_split_bridge_cannot_be_split_again(self):
        rest, _apart = F.split_member(self.spec, 'bridge', ground())
        with self.assertRaisesRegex(ValueError, 'already split out'):
            F.split_member(rest, 'bridge', ground())

    def test_a_malformed_station_spec_names_itself_to_the_railway_build(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / 'site' / 'builds'
            folder.mkdir(parents=True)
            (folder / 'station_0_0_1.json').write_text('{"kind": "station"}')
            with self.assertRaisesRegex(ValueError, 'station_0_0_1.json: not a valid station spec'):
                F.recorded_decks(tmp)


class AnchorTests(unittest.TestCase):
    """How stair and ramp ends take their levels (#623): decks first, junctions free, platforms last."""

    DECK = {'structure': {'id': 'deck', 'carrier': 'path', 'form': 'footbridge', 'kind': 'bridge', 'style': 'yes', 'tags': {'highway': 'footway'},
                          'points': [(0, 0), (20, 0), (40, 0)], 'start': (0, 0), 'end': (40, 0)}}

    @staticmethod
    def stair(ident, start, end, **tags):
        return {'structure': {'id': ident, 'carrier': 'path', 'form': 'footbridge', 'kind': 'bridge', 'style': 'yes',
                              'tags': {'highway': 'steps', **tags}, 'points': [start, end],
                              'start': start, 'end': end}}

    @staticmethod
    def surface(platform_cols, level=16):
        surf = P._Surface(lambda x, z: 10, {}, {})
        surf.platforms = {col: level for col in platform_cols}
        return surf

    def anchor(self, members, platform_cols):
        rows, notes = P.anchor_members(members, self.surface(platform_cols), {'deck': 21})
        return {m['structure']['id']: m.get('params', {}) for m in rows}, notes

    def test_a_stair_joining_the_middle_of_a_level_deck_takes_the_deck_level(self):
        """St Denys 219244318: it leaves the span partway along and lands on a platform."""
        cols = {(x, z) for x in range(15, 30) for z in range(-12, 8)}
        got, notes = self.anchor([self.DECK, self.stair('s', (20, -1), (22, -8))], cols)
        self.assertEqual(got['s'], {'start_level': 21, 'end_level': 16})
        self.assertTrue(any('meets deck at deck level 21' in n for n in notes), notes)

    def test_a_stair_end_away_from_the_deck_is_not_taken_for_a_join(self):
        got, _notes = self.anchor([self.DECK, self.stair('s', (20, -6), (22, -12))], {(22, -12), (20, -6)})
        self.assertEqual(got['s'], {'start_level': 16, 'end_level': 16})

    def test_a_junction_of_two_stairs_inside_a_platform_polygon_is_left_free(self):
        """St Denys east block: three members meet over platform 4; the platform must not pin the landing."""
        cols = {(x, z) for x in range(36, 60) for z in range(-14, 14)}
        members = [self.DECK, self.stair('a', (40, 0), (43, 1)),
                   self.stair('b', (43, 1), (46, 8)), self.stair('c', (43, 1), (45, -6))]
        got, notes = self.anchor(members, cols)
        self.assertEqual(got['a'], {'start_level': 21})
        self.assertEqual(got['b'], {'end_level': 16})
        self.assertEqual(got['c'], {'end_level': 16})
        self.assertTrue(any('junction with' in n and 'fitted' in n for n in notes), notes)

    def test_a_lone_stair_end_on_a_platform_is_still_pinned_to_it(self):
        got, notes = self.anchor([self.stair('s', (60, 0), (64, 4))], {(60, 0)})
        self.assertEqual(got['s'], {'start_level': 16})
        self.assertTrue(any('lands on a platform at level 16' in n for n in notes), notes)

    def test_flat_footbridge_targets_a_finite_platform_and_refuses_if_it_cannot_land(self):
        for length in (3, 7):
            with self.subTest(platform_length=length):
                st = copy.deepcopy(candidate()['structures'][0]['structure'])
                st['points'], st['start'], st['end'] = [[20, 50], [40, 50]], [20, 50], [40, 50]
                st['crosses'] = []
                st['height'] = {'status': se.MEASURED, 'top': 20}
                cols = {(x, z) for x in [*range(20 - length, 21), *range(40, 41 + length)]
                        for z in range(49, 52)}
                surface = self.surface(cols)
                m = P.sp.plan_member(st, surface, params={'approach_max': 12})
                if length == 3:
                    self.assertEqual(m['status'], 'failed')
                    self.assertTrue(any('platform target 16' in f['conflict'] for f in m['failures']))
                    self.assertEqual(m['blocks'], [])
                else:
                    self.assertEqual(m['status'], 'planned', m['failures'])
                    for j in m['joins']:
                        self.assertEqual((j['target'], j['approach'], j['landing']['step'], j['landing']['dip']),
                                         (16, 5, 0, 0))
                        x, z = j['meets']
                        self.assertIn([x, 16, z, m['params']['deck_block']], m['blocks'])

    def test_a_narrow_platform_over_lower_terrain_keeps_the_explicit_landing_target(self):
        stairs = candidate()['structures'][1]
        stairs = copy.deepcopy(stairs)
        st = stairs['structure']
        st['points'], st['start'], st['end'] = [[0, 0], [8, 0]], [0, 0], [8, 0]
        st['tags'] = {'highway': 'steps', 'step_count': '20', 'incline': 'down'}
        stairs['params'] = {'start_level': 20}
        surface = self.surface({(x, z) for x in range(7, 10) for z in range(-1, 2)})
        doc, anchored, _notes = P.plan_bridge([stairs], surface)
        self.assertEqual(doc['failures'], [])
        (m,) = [m for c in doc['complexes'] for m in c['members']]
        self.assertEqual((m['level']['top'], m['level']['base'], m['level']['rise']), (20, 16, 4))
        j = m['joins'][1]
        self.assertEqual((j['target'], j['approach'], j['landing']['surface'], j['landing']['dip']),
                         (16, 0, 16, 0))
        self.assertIn([8, 16, 0, m['params']['deck_block']], m['blocks'])
        self.assertEqual(anchored[0]['params'], {'start_level': 20, 'end_level': 16})

    def test_a_raised_stair_at_a_platform_edge_can_land_on_ground_at_the_target_level(self):
        stairs = copy.deepcopy(candidate()['structures'][1]['structure'])
        stairs.update(points=[[0, 0], [8, 0]], start=[0, 0], end=[8, 0], crosses=[],
                      tags={'highway': 'steps', 'incline': 'down'})
        for ground_level, beyond in ((10, 10), (16, 16), (17, 17), (16, 14), (16, 17)):
            with self.subTest(ground_level=ground_level, beyond=beyond):
                surface = P._Surface(lambda x, z: ground_level if x <= 10 else beyond, {},
                                     {(8, z): 16 for z in range(-1, 2)})
                m = P.sp.plan_member(stairs, surface, params={'start_level': 20, 'end_level': 16},
                                     floor=21, closed=(0,))
                if ground_level != 16:
                    self.assertEqual(m['status'], 'failed')
                    self.assertTrue(any('platform target 16' in f['conflict'] for f in m['failures']))
                    self.assertEqual(m['blocks'], [])
                    continue
                self.assertEqual(m['status'], 'planned', m['failures'])
                j = m['joins'][1]
                self.assertEqual((j['level'], j['approach'], j['meets']), (17, 2, [10, 0]))
                self.assertEqual((j['landing']['target'], j['landing']['surface'],
                                  j['landing']['ground'], j['landing']['step'], j['landing']['dip']),
                                 (16, 16, beyond, 16 - beyond, max(0, 16 - beyond)))
                self.assertEqual(j['landing']['ground_at'], [11, 0])
                self.assertIn([10, 16, 0, m['params']['deck_block']], m['blocks'])
                self.assertTrue(any('platform' in f['what'] and 'ground' in f['what']
                                    for f in m['fallbacks']), m['fallbacks'])
                self.assertTrue(any(s.startswith('landing at [10, 0]') and 'platform ends' in s
                                    for s in m['inferences']), m['inferences'])
                self.assertEqual(any('JOIN AUDIT' in s for s in m['inferences']), beyond != 16)

    def test_an_explicit_high_end_reports_a_known_platform_mismatch_without_moving_anchors(self):
        for step in (1, 4):
            with self.subTest(step=step):
                stairs = copy.deepcopy(candidate()['structures'][1])
                st = stairs['structure']
                st['points'], st['start'], st['end'] = [[0, 0], [8, 0]], [0, 0], [8, 0]
                st['tags'] = {'highway': 'steps', 'step_count': '20', 'incline': 'down'}
                stairs['params'] = {'start_level': 20, 'end_level': 16}
                surface = self.surface({(0, 0), (8, 0)})
                surface.platforms[(0, 0)] = 20 - step
                doc, anchored, _notes = P.plan_bridge([stairs], surface)
                self.assertEqual(doc['failures'], [])
                (m,) = [m for c in doc['complexes'] for m in c['members']]
                j = m['joins'][0]
                self.assertEqual((j['level'], j['landing']['target'], j['landing']['step']),
                                 (20, 20 - step, step))
                self.assertEqual(j['landing']['ground_at'], [0, 0])
                self.assertIn([0, 20, 0, m['params']['deck_block']], m['blocks'])
                self.assertTrue(any(f'{step} block step at [0, 0]' in line for line in m['inferences']))
                self.assertEqual((m['level']['base'], m['level']['rise']), (16, 4))
                self.assertEqual(anchored[0]['params'], {'start_level': 20, 'end_level': 16})

    def test_station_join_reports_the_planned_approach_surface_instead_of_platform_height(self):
        surface = self.surface({(8, 0)})
        bridge = {'complexes': [{'members': [{'id': 's', 'status': 'planned', 'joins': [
            {'at': [0, 0], 'level': 20, 'approach': 8, 'meets': [8, 0],
             'landing': {'surface': 18, 'target': 16, 'step': 2, 'dip': 0}}]}]}]}
        anchored = [self.stair('s', (0, 0), (8, 0))]
        (j,) = P._bridge_joins(bridge, anchored, surface, {'platform': {(8, 0)}})
        self.assertEqual((j['level'], j['platform_level'], j['landing']['step']), (18, 16, 2))

    def test_a_shifted_member_never_reports_a_landing_at_its_mapped_end(self):
        anchored = [self.stair('s', (0, 0), (8, 0))]
        member = {'id': 's', 'status': 'planned', 'shift': [0, 2], 'joins': [
            {'at': [0, 2], 'level': 20, 'approach': 0, 'meets': [0, 2]}]}
        bridge = {'complexes': [{'members': [member]}]}
        for platform, found in (((0, 0), []), ((0, 2), [[0, 2]])):
            with self.subTest(platform=platform):
                joins = P._bridge_joins(bridge, anchored, self.surface({platform}), {'platform': {platform}})
                self.assertEqual([j['at'] for j in joins], found)

    def test_a_counted_stair_between_two_estimated_decks_keeps_its_rise(self):
        """St Denys 997542161: 12 treads between decks both estimated at 21 would be a 0-block stair."""
        decks = {'a': 21, 'b': 21}
        a = {**self.DECK['structure'], 'id': 'a', 'points': [(0, 0), (6, 0)], 'start': (0, 0), 'end': (6, 0)}
        b = {**self.DECK['structure'], 'id': 'b', 'points': [(20, 0), (40, 0)], 'start': (20, 0), 'end': (40, 0)}
        stair = self.stair('s', (6, 0), (20, 0), step_count='12', incline='down')
        rows, notes = P.anchor_members([{'structure': a}, {'structure': b}, stair], self.surface(()), decks)
        got = {m['structure']['id']: m.get('params', {}) for m in rows}
        self.assertEqual(got['s'], {'end_level': 21}, got)
        self.assertTrue(any('left free to meet the rise' in n for n in notes), notes)

    def test_a_counted_stair_that_agrees_with_its_anchors_keeps_both(self):
        a = {**self.DECK['structure'], 'id': 'a', 'points': [(0, 0), (6, 0)], 'start': (0, 0), 'end': (6, 0)}
        stair = self.stair('s', (6, 0), (12, 0), step_count='23', incline='down')
        rows, _notes = P.anchor_members([{'structure': a}, stair], self.surface({(12, 0)}), {'a': 21})
        got = {m['structure']['id']: m.get('params', {}) for m in rows}
        self.assertEqual(got['s'], {'start_level': 21, 'end_level': 16})

    def test_a_counted_stair_against_a_platform_and_a_deck_that_disagree_drops_the_deck_end(self):
        a = {**self.DECK['structure'], 'id': 'a', 'points': [(0, 0), (6, 0)], 'start': (0, 0), 'end': (6, 0)}
        stair = self.stair('s', (6, 0), (12, 0), step_count='23', incline='down')
        rows, notes = P.anchor_members([{'structure': a}, stair], self.surface({(12, 0)}), {'a': 27})
        got = {m['structure']['id']: m.get('params', {}) for m in rows}
        self.assertEqual(got['s'], {'end_level': 16})
        self.assertTrue(any('left free to meet the rise' in n for n in notes), notes)

    def test_the_complex_is_replanned_on_the_deck_levels_a_joined_flight_raised(self):
        """Anchors taken from the level-only pass go stale when a flight raises a deck; they are re-taken."""
        calls = []
        real_anchor, real_plan = P.anchor_members, P.sp.plan_structures
        state = {'n': 0}

        def spy(members, surface, tops, overrides=None):
            calls.append(dict(tops))
            return real_anchor(members, surface, tops, overrides)

        def raised(members, surface, params=None):
            doc = real_plan(members, surface, params=params)
            state['n'] += 1
            if state['n'] == 2:  # the first complex plan: the deck comes out two higher than assumed
                for c in doc['complexes']:
                    for m in c['members']:
                        if m['status'] == 'planned' and m['id'] in calls[0]:
                            m['level'] = {**m['level'], 'top': m['level']['top'] + 2}
            return doc

        with mock.patch.object(P, 'anchor_members', spy), mock.patch.object(P.sp, 'plan_structures', raised):
            P.plan_station(candidate(), ground())
        self.assertGreaterEqual(len(calls), 2, calls)
        deck = next(iter(calls[0]))
        self.assertEqual(calls[1][deck], calls[0][deck] + 2)
        self.assertLessEqual(len(calls), P.ANCHOR_ROUNDS)

    def test_a_bad_steps_per_metre_override_does_not_break_anchoring(self):
        a = {**self.DECK['structure'], 'id': 'a', 'points': [(0, 0), (6, 0)], 'start': (0, 0), 'end': (6, 0)}
        stair = self.stair('s', (6, 0), (12, 0), step_count='23', incline='down')
        for bad in (0, 'many'):
            rows, _n = P.anchor_members([{'structure': a}, stair], self.surface({(12, 0)}), {'a': 27},
                                        {'steps_per_metre': bad})
            self.assertEqual({m['structure']['id']: m.get('params', {}) for m in rows}['s'],
                             {'start_level': 27, 'end_level': 16})


class OverheadTagTests(unittest.TestCase):
    def test_a_road_bridge_span_carries_its_mapped_width_and_lanes(self):
        """Structure evidence keeps lanes and width (#629), so a station's road span is as wide as the map says."""
        import structure_evidence as se
        way = {'osm_id': '9', 'tags': {'highway': 'primary', 'bridge': 'yes', 'layer': '1', 'lanes': '4',
                                       'width': '11'}, 'points': [(0, 0), (20, 0)]}
        st = se.to_dict(se.build_structures([way])[0])
        (span,) = P.overhead_ways([{'structure': st}])
        self.assertEqual((span['tags']['lanes'], span['tags']['width']), ('4', '11'))


if __name__ == '__main__':
    unittest.main()
