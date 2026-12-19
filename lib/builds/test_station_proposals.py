"""Combined member claims and station registry integration (#615); synthetic only."""
from __future__ import annotations

import contextlib
import copy
import io
import json
import unittest
from types import SimpleNamespace
from unittest import mock

import cellmath
import cell_registry as registry
import combined_features
import feature_kinds
import plan_refs
import registry_verify
import station_feature
import station_proposals
import structure_feature
import world_frame
from cell_journal import Build, Note
from cell_readiness import ReadinessPolicy, feature_evidence_kind, needs_aerial
from journal_testkit import JournalWorld
from station_fixtures import BUILDING, STATION_NODE, TRACKS, ground, save_railway, station_ways, way


class StationProposalTest(unittest.TestCase):
    def setUp(self):
        cellmath.reload_grid({'cell': {'size': 128, 'home': [0, 0]}})
        self.addCleanup(cellmath.reload_grid)
        self.world = JournalWorld()
        self.world.__enter__()
        self.addCleanup(self.world.__exit__)
        self.station = station_proposals.proposals_from_evidence(station_ways(), [STATION_NODE])[0]
        self.bridges = structure_feature.proposals_from_evidence(station_ways())
        self.cell = tuple(self.station['home'])

    def groups(self, items):
        return registry.candidate_groups(self.world.reg, self.cell, items)

    def test_station_without_platform_evidence_is_named_refusal_and_not_recorded(self):
        for ways, nodes in (([], [STATION_NODE]), ([BUILDING], []),
                            (TRACKS + [BUILDING], [STATION_NODE])):
            with self.subTest(ways=len(ways), nodes=len(nodes)):
                refused, = station_proposals.proposals_from_evidence(ways, nodes)
                self.assertIn('Fixture Halt', refused['refusal'])
                self.assertIn('no railway platform evidence', refused['refusal'])
                groups = self.groups([refused])
                self.assertEqual(groups['eligible'], [])
                self.assertEqual(groups['deferred'][0]['reason'], refused['refusal'])
                self.assertEqual(registry.record_feature_candidates(
                    self.world.reg, cellmath.cell_id(self.cell), [refused]), [])
                self.assertFalse(self.world.reg.notes(self.cell, kinds=('plan_feature',)))

    def test_refused_station_does_not_claim_its_standalone_building(self):
        refused, = station_proposals.proposals_from_evidence([BUILDING], [STATION_NODE])
        building = {'kind': 'building', 'id': 'w21', 'refs': ['w21']}
        groups = self.groups([refused, building])
        self.assertEqual(groups['eligible'], [building])
        self.assertEqual(groups['deferred'][0]['id'], refused['id'])
        self.assertEqual(groups.get('claimed', []), [])

    def test_cli_reports_missing_platforms_by_station_name_without_recording(self):
        refused = station_proposals.proposals_from_evidence([BUILDING], [STATION_NODE])
        output = io.StringIO()
        with mock.patch.object(registry, 'view_registry', return_value=self.world.reg), \
                mock.patch.object(registry, 'activate_world_from_args', return_value=self.world.root), \
                mock.patch.object(registry, 'propose_feature_candidates', return_value=refused), \
                mock.patch('cell_features.clip_coverage', return_value=1.), \
                contextlib.redirect_stdout(output):
            self.assertEqual(registry.main(['--world', 'unit-test', 'propose-features',
                                           '--cell', '0,0', '--record']), 0)
        self.assertIn('Fixture Halt', output.getvalue())
        self.assertIn('no railway platform evidence', output.getvalue())
        self.assertIn('deferred, not planned', output.getvalue())
        self.assertFalse(self.world.reg.notes(self.cell, kinds=('plan_feature',)))

    def test_station_claims_bridge_once_and_preserves_delegated_track_evidence(self):
        rail = {'kind': 'railway', 'id': 'railway_0_0', 'cell': [0, 0], 'refs': ['w1', 'w2']}
        groups = self.groups(self.bridges + [self.station, rail])
        self.assertEqual([i['kind'] for i in groups['eligible']], ['station', 'railway'])
        self.assertEqual(groups['eligible'][0]['claims'], ['w11', 'w12', 'w21', 'w41', 'w42', 'w43'])
        self.assertIn('osm:node/31', self.station['evidence_refs'])
        self.assertIn('osm:way/1', self.station['evidence_refs'])
        self.assertIn(self.station['id'], groups['claimed'][0]['reason'])
        self.assertEqual(groups['claimed'][0]['id'], self.bridges[0]['id'])
        reversed_groups = self.groups([rail, self.station] + list(reversed(self.bridges)))
        self.assertEqual(groups['claimed'], reversed_groups['claimed'])
        self.assertEqual(groups['deferred'], [])

    def test_bridge_away_from_station_and_unrelated_row_keep_existing_proposals(self):
        far = structure_feature.proposals_from_evidence([
            way(99, [(20, 60), (50, 60)], highway='footway', bridge='yes')])[0]
        row = {'kind': 'group', 'label': 'shops (2 buildings)', 'refs': ['w71', 'w72']}
        groups = self.groups(self.bridges + [far, row, self.station])
        self.assertEqual(groups['eligible'], [far, row, self.station])
        self.assertEqual(self.groups([far, row])['eligible'], [far, row])

    def test_same_rule_arbitrates_overlapping_rows_and_partial_overlaps(self):
        large = {'kind': 'group', 'id': 'row-large', 'refs': ['w1', 'w2', 'w3']}
        small = {'kind': 'group', 'id': 'row-small', 'refs': ['w3', 'w4']}
        building = {'kind': 'building', 'id': 'w1', 'refs': ['w1']}
        items, withheld = combined_features.proposal_claims([small, building, large])
        self.assertEqual(items, [large])
        self.assertEqual({r['id'] for r in withheld}, {'row-small', 'w1'})
        self.assertTrue(all(r['claimed_by'] == ['row-large'] for r in withheld))

    def test_landed_bridge_is_named_for_owner_and_never_reclaimed_or_undone(self):
        bridge = self.bridges[0]
        path = structure_feature.write_candidate_spec(bridge, self.world.root, ground())
        self.world.build(bridge['id'], 'feature', {(80, 65, 1): 'minecraft:stone'}, cell=(0, 0))
        journal = self.world.reg.journal_path.read_bytes()
        blocks = self.world.blocks.read_many([(80, 65, 1)])
        groups = self.groups(self.bridges + [self.station])
        self.assertEqual(groups['eligible'], [])
        deferred, = groups['deferred']
        self.assertEqual(deferred['id'], self.station['id'])
        self.assertEqual(deferred['landed_members'], [{'feature': bridge['id'], 'refs': bridge['refs']}])
        self.assertIn('owner regroup decision required', deferred['reason'])
        self.assertEqual(registry.record_feature_candidates(self.world.reg, '0,0', [self.station]), [])
        self.assertEqual(self.world.reg.journal_path.read_bytes(), journal)
        self.assertEqual(self.world.blocks.read_many([(80, 65, 1)]), blocks)
        self.assertTrue(path.exists())

    def test_station_plan_note_records_every_claim_and_covers_its_bridge(self):
        records = registry.record_feature_candidates(self.world.reg, '0,0', self.bridges + [self.station])
        self.assertEqual([r['id'] for r in records], [self.station['id']])
        note, = self.world.reg.notes(self.cell, kinds=('plan_feature',))
        self.assertIn('\nrefs: ' + ','.join(self.station['claims']), note['body'])
        self.assertEqual(self.groups(self.bridges + [self.station])['eligible'], [])
        self.assertEqual(registry.record_feature_candidates(self.world.reg, '0,0', [self.station]), [])
        self.assertFalse(plan_refs.candidate_covered(self.station, {'w41'}))

    def test_station_spec_refs_follow_shared_rule_and_leave_split_members_to_neighbours(self):
        path = self.world.root / 'site/builds' / (self.station['id'] + '.json')
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(self.station))
        self.assertEqual(plan_refs.spec_refs(self.world.root, self.station['id']), set(self.station['claims']))
        spec = copy.deepcopy(self.station)
        spec['split'] = [{'member': 'bridge'}, {'member': 'building-21'}]
        path.write_text(json.dumps(spec))
        self.assertEqual(plan_refs.spec_refs(self.world.root, spec['id']), {'w11', 'w12'})

    def test_recorded_station_saved_split_releases_bridge_despite_original_note(self):
        registry.record_feature_candidates(self.world.reg, '0,0', [self.station])
        hm = ground()
        save_railway(self.world.root, self.station, hm)
        path = station_feature.write_candidate_spec(self.station, self.world.root, hm,
                                                    railway_features=['railway_0_0'])
        remainder, _bridge = station_feature.split_member(station_feature.load_spec(path), 'bridge', hm, n=2)
        path.write_text(json.dumps(station_feature.load_spec_dict(remainder)))
        before = self.world.reg.journal_path.read_bytes()
        expected = {'w11', 'w12', 'w21'}
        sources = plan_refs.plan_ref_sources(self.world.root, [self.station['id']], registry=self.world.reg)
        self.assertEqual(sources[self.station['id']], (expected, plan_refs.SPEC_REFS))
        groups = self.groups(self.bridges + [self.station])
        self.assertEqual(groups['eligible'], self.bridges)
        self.assertEqual(groups.get('claimed', []), [])
        self.assertEqual(groups['deferred'], [])
        self.assertEqual(self.world.reg.journal_path.read_bytes(), before)

    def test_missing_or_malformed_station_spec_keeps_proposal_note_fallback(self):
        registry.record_feature_candidates(self.world.reg, '0,0', [self.station])
        path = self.world.root / 'site/builds' / (self.station['id'] + '.json')
        path.parent.mkdir(parents=True)
        for raw in (None, '{', json.dumps({'kind': 'station'})):
            with self.subTest(spec=raw):
                if raw is not None:
                    path.write_text(raw)
                sources = plan_refs.plan_ref_sources(self.world.root, [self.station['id']], registry=self.world.reg)
                self.assertEqual(sources[self.station['id']], (set(self.station['claims']), plan_refs.NOTE_REFS))

    def test_cli_names_claimant_and_records_only_station(self):
        output = io.StringIO()
        with mock.patch.object(registry, 'view_registry', return_value=self.world.reg), \
                mock.patch.object(registry, 'activate_world_from_args', return_value=self.world.root), \
                mock.patch('cell_features.missing_features', return_value=[]), \
                mock.patch('cell_features.clip_coverage', return_value=1.), \
                mock.patch('railway_feature.proposal', return_value=[]), \
                mock.patch('structure_feature.proposal', return_value=self.bridges), \
                mock.patch('station_proposals.proposal', return_value=[self.station]), \
                contextlib.redirect_stdout(output):
            self.assertEqual(registry.main(['--world', 'unit-test', 'propose-features',
                                           '--cell', '0,0', '--record']), 0)
        self.assertIn('withheld: members claimed by ' + self.station['id'], output.getvalue())
        self.assertEqual([f.id for f in self.world.reg.cell(self.cell).features], [self.station['id']])

    def test_check_reports_malformed_station_spec_and_name_mismatch(self):
        registry.record_feature_candidates(self.world.reg, '0,0', [self.station])
        path = self.world.root / 'site/builds' / (self.station['id'] + '.json')
        path.parent.mkdir(parents=True)
        for spec in ({'kind': 'station'}, {**self.station, 'name': 'station_1_0_1', 'cell': [1, 0]}):
            path.write_text(json.dumps(spec))
            issue, = registry_verify.check_feature_specs(self.world.reg, self.world.root)
            self.assertEqual(issue['id'], 'invalid-spec:' + self.station['id'])
            self.assertEqual(issue['severity'], registry_verify.SEVERITY_ERROR)

    def test_saved_spec_keeps_all_evidence_refs(self):
        save_railway(self.world.root, self.station)
        path = station_feature.write_candidate_spec(self.station, self.world.root, ground(),
                                                    railway_features=['railway_0_0'])
        self.assertEqual(json.loads(path.read_text())['evidence']['refs'], self.station['evidence_refs'])

    def test_cached_clips_include_station_building_polygons_and_nodes(self):
        frame = world_frame.WorldFrame({'crs': 'EPSG:3857', 'offsets': {'easting': 0, 'northing': 0},
                                        'y_offset': 0})
        features = []
        for row in station_ways():
            coords = [list(reversed(world_frame.mc_to_wgs84(x, z, frame))) for x, z in row['points']]
            polygon = coords[0] == coords[-1]
            features.append({'type': 'Feature', 'properties': {'osm_id': row['osm_id'], **row['tags']},
                             'geometry': {'type': 'Polygon' if polygon else 'LineString',
                                          'coordinates': [coords] if polygon else coords}})
        coords = list(reversed(world_frame.mc_to_wgs84(*STATION_NODE['at'], frame)))
        features.append({'type': 'Feature', 'properties': {'osm_id': '31', **STATION_NODE['tags']},
                         'geometry': {'type': 'Point', 'coordinates': coords}})
        clips = self.world.root / 'reference/vector_map/place'
        clips.mkdir(parents=True)
        for name, rows in [('a', features[:5]), ('b', features[4:])]:
            (clips / (name + '.geojson')).write_text(json.dumps({'type': 'FeatureCollection', 'features': rows}))
        proposal, = station_proposals.proposal(self.cell, self.world.reg, frame=frame)
        self.assertEqual(proposal['id'], self.station['id'])
        self.assertEqual(proposal['claims'], self.station['claims'])
        self.assertEqual(proposal['stations'][0]['osm_id'], '31')
        self.assertEqual(station_proposals.proposal((8, 8), self.world.reg, frame=frame), [])

    def test_station_identity_prepare_and_apply_use_shared_evidence_rule(self):
        evidence = SimpleNamespace(
            facts=lambda cell: {'revision': 'synthetic', 'clip_coverage': 1., 'aerial_coverage': 0.,
                                'lidar_missing': []}, candidates=lambda reg, cell: [])
        policy = ReadinessPolicy(self.world.reg, evidence)
        self.world.seed((0, 0), ghost_ground=True)
        self.world.seed((1, 0), ghost_ground=True)
        self.world.reg.change(Note((0, 0), 'plan_feature', 'Fixture Halt', self.station['id']))
        self.assertEqual(feature_evidence_kind(self.world.reg, self.station['id']), 'station')
        self.assertFalse(needs_aerial('station'))
        self.assertIsNone(feature_kinds.feature_identity('station_00_0_1'))
        policy.validate((0, 0), feature=self.station['id'])
        policy.validate_evidence((1, 0), feature=self.station['id'])
        self.world.reg.build_policy = policy.enforce
        build = Build(self.station['id'], 'feature', {(1, 65, 1): 'minecraft:stone',
                      (129, 65, 1): 'minecraft:stone'}, cell=(0, 0), meta={'kind': 'station'})
        self.assertEqual(self.world.reg.change(build, self.world.apply).status, 'landed')
        output = io.StringIO()
        with mock.patch.object(registry, 'view_registry', return_value=self.world.reg), \
                mock.patch.object(registry, 'activate_world_from_args', return_value=self.world.root), \
                mock.patch('readiness_evidence.policy_for', return_value=policy), \
                contextlib.redirect_stdout(output):
            self.assertEqual(registry.main(['--world', 'unit-test', 'prepare', '--cell', '1,0',
                                           '--evidence-only', '--feature', self.station['id']]), 0)
        self.assertNotIn('not a typed feature', output.getvalue())


if __name__ == '__main__':
    unittest.main()
