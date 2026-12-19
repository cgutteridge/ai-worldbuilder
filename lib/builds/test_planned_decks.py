"""Saved bridge deck handoffs to railway planning; synthetic fixtures only."""
from __future__ import annotations

import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import planned_decks as D
import railway_feature as R
import station_feature as F
import station_plan as P
import structure_feature as S
from crossing_feature import NotReady
from journal_testkit import JournalWorld
from station_fixtures import BRIDGE, TRACKS, candidate, ground, save_railway


def bridge_candidate(road=False):
    ways = copy.deepcopy(TRACKS + BRIDGE[:1])
    if road:
        ways[-1]['tags']['highway'] = 'primary'
    return S.proposals_from_evidence(ways)[0]


def landing_candidate():
    cand = bridge_candidate()
    member = cand['members'][0]['structure']
    cand['building_landings'] = [{'member': member['id'], 'end': 0,
                                  'building': '99', 'columns': [member['start']]}]
    return cand


def railway(spec, decks):
    members = spec['members']
    lines = P.lines_for(TRACKS, members)
    return R.plan_feature(lines, ground(), (0, 0), structures=decks)


def save(root, road=False):
    return S.load_spec(S.write_candidate_spec(bridge_candidate(road), root, ground()))


def land(jw, spec, decks, *, remove=False, old=False):
    rspec = railway(spec, decks)
    cells = R.build(rspec).cells
    if remove:
        cells = {p: s for p, s in cells.items() if not (77 <= p[0] <= 83 and s.split('[', 1)[0].endswith('rail'))}
    meta = R.metadata(rspec)
    if old:
        meta.pop('track_paths')
    jw.build(rspec['name'], 'feature', cells, cell=(0, 0), meta=meta)
    return rspec


class PlannedDeckTests(unittest.TestCase):
    def test_saved_lone_footbridge_and_road_bridge_supply_rails_under_two_tracks(self):
        for road in (False, True):
            with self.subTest(road=road), tempfile.TemporaryDirectory() as tmp:
                spec = save(tmp, road)
                before = railway(spec, {})
                before_rails = {(r[0], r[2]) for p in before['plans'] for r in p['rails']}
                self.assertFalse({(80, 0), (80, 4)} & before_rails)
                self.assertTrue(any(g['kind'] == 'overhead' for p in before['plans'] for g in p['gaps']))
                decks = D.recorded_decks(tmp)
                self.assertEqual(set(spec['planned_decks']), {'41'})
                self.assertEqual(decks['41'].height.status, 'planned')
                after = railway(spec, decks)
                after_rails = {(r[0], r[2]) for p in after['plans'] for r in p['rails']}
                self.assertTrue({(80, 0), (80, 4)} <= after_rails)
                self.assertFalse(any(g['kind'] == 'overhead' for p in after['plans'] for g in p['gaps']))

    def test_existing_writer_call_uses_cached_ground_for_the_deck(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(S, 'ground_for_spec', return_value=ground()):
            spec = S.load_spec(S.write_candidate_spec(bridge_candidate(), tmp))
            self.assertEqual(spec['planned_decks']['41'], {'top': 36, 'underside': 36})

    def test_saved_bridge_hands_its_level_to_both_railway_and_building(self):
        from building_joins import recorded
        cand = bridge_candidate()
        member = cand['members'][0]['structure']
        at = [int(v) for v in member['start']]
        cand['building_landings'] = [{'member': member['id'], 'end': 0,
                                      'building': '99', 'columns': [at]}]
        with tempfile.TemporaryDirectory() as tmp:
            spec = S.load_spec(S.write_candidate_spec(cand, tmp, ground()))
            incoming = recorded({'ways': {'99': 'A'}}, tmp, None)
            self.assertEqual(incoming, [{'neighbour': spec['name'], 'building': '99',
                                         'kind': 'door', 'level': 36, 'columns': [at]}])
            rail_plan = railway(spec, D.recorded_decks(tmp))
            rails = {(r[0], r[2]) for p in rail_plan['plans'] for r in p['rails']}
            self.assertTrue({(80, 0), (80, 4)} <= rails)

    def test_deck_resave_refreshes_saved_metadata_and_receiver_landing_pins(self):
        from building_joins import recorded
        with tempfile.TemporaryDirectory() as tmp:
            path = S.write_candidate_spec(landing_candidate(), tmp, ground())
            spec = S.load_spec(path)
            spec['params'] = {'deck_thickness': 2}
            path.write_text(json.dumps(spec))
            spec = S.resave_decks(path, ground())
            self.assertEqual(spec['planned_decks']['41']['top'], 37)
            self.assertEqual([p['level'] for p in spec['building_join_pins']], [37])
            doc = S.plan_complex(spec, ground())
            self.assertEqual(S.metadata(spec, doc)['building_join_pins'], spec['building_join_pins'])
            self.assertEqual(recorded({'ways': {'99': 'A'}}, tmp, None), spec['building_join_pins'])
            self.assertEqual(spec['generated_building_join_pins'], spec['building_join_pins'])

    def test_resave_preserves_explicit_pins_and_unclaimed_columns(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = S.write_candidate_spec(landing_candidate(), tmp, ground())
            spec = S.load_spec(path)
            claimed = spec['building_join_pins'][0]['columns'][0]
            unclaimed = [claimed[0] + 1, claimed[1]]
            spec['building_join_pins'][0]['columns'].append(unclaimed)
            explicit = {'neighbour': spec['name'], 'building': '100', 'kind': 'floor',
                        'level': 20, 'columns': [[81, -6]], 'member': spec['members'][0]['structure']['id']}
            spec['building_join_pins'].append(explicit)
            spec['params'] = {'deck_thickness': 2}
            path.write_text(json.dumps(spec))
            saved = S.resave_decks(path, ground())
            self.assertIn(explicit, saved['building_join_pins'])
            self.assertIn({'neighbour': spec['name'], 'building': '99', 'kind': 'door',
                           'level': 36, 'columns': [unclaimed]}, saved['building_join_pins'])
            self.assertEqual(saved['generated_building_join_pins'], [
                {'neighbour': spec['name'], 'building': '99', 'kind': 'door', 'level': 37, 'columns': [claimed]}])

    def test_resave_removes_only_generated_pins_when_a_landing_is_removed(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = S.write_candidate_spec(landing_candidate(), tmp, ground())
            spec = S.load_spec(path)
            explicit = {'neighbour': spec['name'], 'building': '100', 'kind': 'floor',
                        'level': 20, 'columns': [[81, -6]]}
            spec['building_join_pins'].append(explicit)
            spec['building_landings'] = []
            path.write_text(json.dumps(spec))
            saved = S.resave_decks(path, ground())
            self.assertEqual(saved['building_join_pins'], [explicit])
            self.assertEqual(saved['generated_building_join_pins'], [])

    def test_explicit_landing_conflicts_refuse_before_resave_writes(self):
        for tagged in (False, True):
            with self.subTest(member=tagged), tempfile.TemporaryDirectory() as tmp:
                cand = landing_candidate()
                member = cand['members'][0]['structure']
                explicit = {'neighbour': cand['name'], 'building': '99', 'kind': 'door',
                            'level': 36, 'columns': [member['start']]}
                if tagged:
                    explicit['member'] = member['id']
                cand['building_join_pins'] = [explicit]
                path = S.write_candidate_spec(cand, tmp, ground())
                spec = S.load_spec(path)
                self.assertEqual(spec['generated_building_join_pins'], [])
                spec['params'] = {'deck_thickness': 2}
                path.write_text(json.dumps(spec))
                before = path.read_bytes()
                with self.assertRaisesRegex(ValueError, 'building 99 door pin.*requires 36.*requires 37'):
                    S.resave_decks(path, ground())
                self.assertEqual(path.read_bytes(), before)

    def test_legacy_flat_landing_can_refresh_but_changed_endpoints_refuse(self):
        for endpoints in (False, True):
            with self.subTest(endpoints=endpoints), tempfile.TemporaryDirectory() as tmp:
                path = S.write_candidate_spec(landing_candidate(), tmp, ground())
                spec = S.load_spec(path)
                spec.pop('generated_building_join_pins')
                spec['params'] = {'deck_thickness': 2}
                if endpoints:
                    spec['members'][0]['params'] = {'start_level': 37, 'end_level': 37}
                path.write_text(json.dumps(spec))
                before = path.read_bytes()
                if endpoints:
                    with self.assertRaisesRegex(ValueError, 'cannot identify legacy generated building landing pins'):
                        S.resave_decks(path, ground())
                    self.assertEqual(path.read_bytes(), before)
                else:
                    saved = S.resave_decks(path, ground())
                    self.assertEqual([p['level'] for p in saved['building_join_pins']], [37])

    def test_recorded_provenance_allows_changed_endpoint_levels(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = S.write_candidate_spec(landing_candidate(), tmp, ground())
            spec = S.load_spec(path)
            spec['members'][0]['params'] = {'start_level': 37, 'end_level': 37}
            path.write_text(json.dumps(spec))
            saved = S.resave_decks(path, ground())
            self.assertEqual([p['level'] for p in saved['building_join_pins']], [37])

    def test_structure_conflict_names_both_specs(self):
        with tempfile.TemporaryDirectory() as tmp:
            spec = save(tmp)
            other = copy.deepcopy(spec)
            other.update(n=2, name=S.structure_name(spec['cell'], 2))
            other['planned_decks']['41']['top'] += 1
            Path(tmp, 'site/builds', other['name'] + '.json').write_text(json.dumps(other))
            with self.assertRaisesRegex(ValueError, spec['name'] + ' and ' + other['name']):
                D.recorded_decks(tmp)

    def test_station_and_structure_agree_and_conflict_through_shared_reader(self):
        with tempfile.TemporaryDirectory() as tmp:
            save_railway(tmp)
            station = F.write_candidate_spec(candidate(), tmp, ground(), railway_features=['railway_0_0'])
            spec = save(tmp)
            self.assertEqual(D.recorded_decks(tmp)['41'].height.top, spec['planned_decks']['41']['top'])
            self.assertEqual(F.recorded_decks(tmp)['41'].height.underside, spec['planned_decks']['41']['underside'])
            station_spec = json.loads(station.read_text())
            station_spec['planned_decks']['41']['top'] += 1
            station.write_text(json.dumps(station_spec))
            with self.assertRaisesRegex(ValueError, station_spec['name'] + ' and ' + spec['name']):
                D.recorded_decks(tmp)

    def test_readiness_checks_landed_rails_and_current_deck_level(self):
        with JournalWorld() as jw:
            spec = save(jw.root)
            decks = D.recorded_decks(jw.root)
            with self.assertRaisesRegex(NotReady, 'no landed railway track path'):
                S.build(spec, jw.reg, ground())
            land(jw, spec, {})
            with self.assertRaisesRegex(NotReady, 'recorded deck level'):
                S.build(spec, jw.reg, ground())
            land(jw, spec, decks, remove=True)
            with self.assertRaisesRegex(NotReady, 'lacks a rail'):
                S.build(spec, jw.reg, ground())
            land(jw, spec, decks)
            plan, _ = S.build(spec, jw.reg, ground())
            self.assertTrue(plan.cells)

    def test_a_rail_at_another_level_does_not_meet_the_recorded_track(self):
        with JournalWorld() as jw:
            spec = save(jw.root)
            rspec = railway(spec, D.recorded_decks(jw.root))
            cells = R.build(rspec).cells
            state = cells.pop((80, 31, 0))
            cells[(80, 29, 0)] = state
            jw.build(rspec['name'], 'feature', cells, cell=(0, 0), meta=R.metadata(rspec))
            with self.assertRaisesRegex(NotReady, 'lacks a rail'):
                S.build(spec, jw.reg, ground())

    def test_old_metadata_requires_actionable_railway_replan(self):
        with JournalWorld() as jw:
            spec = save(jw.root)
            land(jw, spec, D.recorded_decks(jw.root), old=True)
            with self.assertRaisesRegex(NotReady, 're-plan the railway'):
                S.build(spec, jw.reg, ground())

    def test_a_clear_by_another_feature_hides_a_historical_rail(self):
        with JournalWorld() as jw:
            spec = save(jw.root)
            land(jw, spec, D.recorded_decks(jw.root))
            jw.build('clearer', 'feature', {(80, 31, 0): 'minecraft:air'}, cell=(0, 0), modifies=('railway_0_0',))
            with self.assertRaisesRegex(NotReady, 'lacks a rail'):
                S.build(spec, jw.reg, ground())

    def test_mismatched_same_name_rebuild_cannot_supply_phantom_rails(self):
        from cell_journal import Build
        with JournalWorld() as jw:
            spec = save(jw.root)
            rspec = land(jw, spec, D.recorded_decks(jw.root))
            ticket = jw.reg.begin(Build(rspec['name'], 'feature',
                                        {(80, 31, 0): 'minecraft:rail'}, cell=(0, 0),
                                        meta=R.metadata(rspec)))
            receipt = ticket.finish({(80, 31, 0): 'minecraft:air'})
            self.assertEqual(receipt.status, 'mismatched')
            with self.assertRaisesRegex(NotReady, 're-plan the railway'):
                S.build(spec, jw.reg, ground())

    def test_deck_drift_requires_explicit_resave_and_railway_replan(self):
        with JournalWorld() as jw:
            spec = save(jw.root)
            path = jw.root / 'site/builds' / (spec['name'] + '.json')
            land(jw, spec, D.recorded_decks(jw.root))
            spec['params'] = {'deck_thickness': 2}
            path.write_text(json.dumps(spec))
            with self.assertRaisesRegex(S.StructureRefused, 're-save.*re-plan'):
                S.build(spec, jw.reg, ground())
            spec = S.resave_decks(path, ground(), jw.reg)
            with self.assertRaisesRegex(NotReady, 'recorded deck level'):
                S.build(spec, jw.reg, ground())
            land(jw, spec, D.recorded_decks(jw.root))
            self.assertTrue(S.build(spec, jw.reg, ground())[0].cells)

    def test_missing_recorded_deck_refuses_instead_of_silently_building(self):
        with JournalWorld() as jw:
            spec = save(jw.root)
            spec.pop('planned_decks')
            with self.assertRaisesRegex(S.StructureRefused, 're-save'):
                S.build(spec, jw.reg, ground())

    def test_structure_split_partitions_the_deck_handoff(self):
        with tempfile.TemporaryDirectory() as tmp:
            cand = S.proposals_from_evidence(copy.deepcopy(TRACKS + BRIDGE))[0]
            spec = S.load_spec(S.write_candidate_spec(cand, tmp, ground()))
            rest, apart = S.split_member(spec, 'structure-41', 2, ground())
            self.assertEqual(rest['planned_decks'], {})
            self.assertEqual(apart['planned_decks'], spec['planned_decks'])

    def test_structure_split_recomputes_generated_pin_provenance(self):
        with tempfile.TemporaryDirectory() as tmp:
            cand = S.proposals_from_evidence(copy.deepcopy(TRACKS + BRIDGE))[0]
            member = next(m['structure'] for m in cand['members'] if m['structure']['osm_id'] == '41')
            cand['building_landings'] = [{'member': member['id'], 'end': 0,
                                          'building': '99', 'columns': [member['start']]}]
            spec = S.load_spec(S.write_candidate_spec(cand, tmp, ground()))
            rest, apart = S.split_member(spec, 'structure-41', 2, ground())
            self.assertEqual(rest['generated_building_join_pins'], [])
            self.assertEqual(apart['generated_building_join_pins'], apart['building_join_pins'])
            self.assertTrue(all(p['neighbour'] == apart['name'] for p in apart['generated_building_join_pins']))

    def test_invalid_structure_spec_identifies_the_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, 'site/builds/structure_0_0_1.json')
            path.parent.mkdir(parents=True)
            path.write_text('{"kind": "structure"}')
            with self.assertRaisesRegex(ValueError, path.name + ': not a valid structure spec'):
                D.recorded_decks(tmp)


if __name__ == '__main__':
    unittest.main()
