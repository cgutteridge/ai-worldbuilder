"""Connected structure proposals and evidence-derived specs (#601), synthetic only."""
from __future__ import annotations

import contextlib
import copy
import io
import json
import tempfile
import unittest
from collections import Counter
from dataclasses import replace
from pathlib import Path
from unittest import mock

import numpy as np

import cellmath
import cell_registry as registry
import plan_refs
import structure_evidence as evidence
import structure_feature as feature
import world_frame
from journal_testkit import JournalWorld


def way(osm_id, start, end, **tags):
    return {'osm_id': str(osm_id), 'points': [start, end],
            'tags': {'highway': 'footway', 'bridge': 'yes', 'layer': '1', **tags}}


def station_ways():
    """Nine acceptance ids with a minimal branched footway/ramp/steps topology."""
    return [way(997542160, (90, 50), (110, 50)),
            way(47799811, (110, 50), (130, 50), ramp='yes'),
            way(997542161, (110, 30), (110, 50), highway='steps'),
            way(28019380, (130, 30), (130, 50), highway='steps'),
            way(28019377, (130, 50), (160, 50)),
            way(997542162, (160, 50), (180, 50), highway='steps'),
            way(308257455, (180, 50), (180, 30), highway='steps'),
            way(47799810, (180, 50), (200, 50)),
            way(219244318, (200, 50), (220, 50))]


class StructureProposalTests(unittest.TestCase):
    def setUp(self):
        cellmath.reload_grid({'cell': {'size': 128, 'home': [0, 0]}})
        self.addCleanup(cellmath.reload_grid)

    def test_nine_station_members_group_transitively_with_tags_and_frames(self):
        ways = station_ways()
        items = feature.proposals_from_evidence(ways, frames=['frame-b', 'frame-a', 'frame-b'])
        self.assertEqual(len(items), 1)
        candidate = items[0]
        self.assertEqual(set(candidate['member_ids']), {'structure-' + w['osm_id'] for w in ways})
        self.assertEqual(len(candidate['members']), 9)
        self.assertEqual(candidate['evidence']['osm']['47799811']['ramp'], 'yes')
        self.assertEqual(candidate['evidence']['frames'], ['frame-a', 'frame-b'])
        self.assertEqual(candidate, feature.proposals_from_evidence(list(reversed(ways)),
                                                                  frames=['frame-a', 'frame-b'])[0])
        columns = set().union(*(s.deck for s in evidence.build_structures(ways)))
        counts = Counter(cellmath.cell_of(x, z) for x, z in columns)
        home = min(counts, key=lambda c: (-counts[c], c))
        self.assertEqual(candidate['home'], list(home))
        self.assertEqual(candidate['cells'], [[0, 0], [1, 0]])
        self.assertEqual(candidate['id'], feature.structure_name(home, 1))
        self.assertEqual(registry.candidate_plan_id(candidate), candidate['id'])

    def test_unconnected_parallel_footbridges_remain_separate_and_names_are_stable(self):
        ways = [way(20, (-100, -100), (-60, -100)), way(10, (-100, -80), (-60, -80))]
        items = feature.proposals_from_evidence(ways)
        self.assertEqual([i['id'] for i in items], ['structure_m1_m1_1', 'structure_m1_m1_2'])
        self.assertEqual([i['member_ids'] for i in items], [['structure-10'], ['structure-20']])
        self.assertEqual(items, feature.proposals_from_evidence(list(reversed(ways))))

    def test_layers_kinds_and_rail_crossings_do_not_join(self):
        ways = [way(1, (20, 50), (60, 50)),
                way(2, (60, 50), (90, 50), railway='rail', highway=None),
                way(3, (60, 50), (60, 90), layer='2'),
                way(4, (60, 50), (90, 80), bridge='no', tunnel='yes'),
                way(5, (40, 30), (40, 70), railway='rail', highway=None)]
        self.assertEqual(len(feature.proposals_from_evidence(ways)), 5)

    def test_endpoint_tolerance_matches_planner_columns_including_negative_coordinates(self):
        ways = [way(1, (-10.9, 20), (-5.1, 20)), way(2, (-4.9, 21.9), (10, 21.9)),
                way(3, (10, 24), (20, 24))]
        groups = evidence.connected_complexes(evidence.build_structures(ways))
        self.assertEqual([[s.osm_id for s in group] for group in groups], [['1', '2'], ['3']])

    def test_two_tunnel_steps_and_footway_members_join(self):
        ways = [way(1, (10, 10), (30, 10), bridge='no', tunnel='yes', layer='-1'),
                way(2, (30, 10), (50, 10), bridge='no', tunnel='yes', layer='-1', highway='steps')]
        self.assertEqual(len(feature.proposals_from_evidence(ways)), 1)

    def test_clearly_separated_measured_decks_do_not_join_at_mapped_endpoints(self):
        a, b = evidence.build_structures([way(1, (10, 10), (30, 10)),
                                          way(2, (30, 10), (50, 10))])
        a = replace(a, height=evidence.DeckHeight('measured', 10, 10, 0, 10, 'fixture'))
        b = replace(b, height=evidence.DeckHeight('measured', 14, 14, 0, 10, 'fixture'))
        self.assertEqual(len(evidence.connected_complexes([a, b])), 2)
        b = replace(b, height=replace(b.height, top=11))
        self.assertEqual(len(evidence.connected_complexes([a, b])), 1)
        b = replace(b, height=replace(b.height, status='unknown', top=None))
        self.assertEqual(len(evidence.connected_complexes([a, b])), 1)

    def test_parallel_measured_deck_volume_contact_forms_one_proposal(self):
        ways = [way(1, (20, 30), (60, 30)), way(2, (20, 32), (60, 32))]
        ground = {'x0': 0, 'z0': 0, 'terrain': np.full((100, 100), 8),
                  'h': np.full((100, 100), 12), 'kind': np.full((100, 100), 4)}
        structures = evidence.build_structures(ways, ground)
        self.assertTrue(structures[0].deck & structures[1].deck)
        self.assertTrue(all(s.height.status == 'measured' for s in structures))
        proposal = feature.proposals_from_evidence(ways, ground)
        self.assertEqual(len(proposal), 1)
        self.assertEqual(proposal[0]['member_ids'], ['structure-1', 'structure-2'])
        self.assertEqual(proposal, feature.proposals_from_evidence(list(reversed(ways)), ground))

    def test_volume_contact_requires_known_touching_heights_and_compatible_routes(self):
        a, b = evidence.build_structures([way(1, (20, 30), (60, 30)),
                                          way(2, (20, 32), (60, 32))])
        self.assertEqual(len(evidence.connected_complexes([a, b])), 2)
        a = replace(a, height=evidence.DeckHeight('measured', 12, 12, 0, 80, 'fixture'))
        for status, top, underside in [('unknown', None, None), ('inferred', 12, 12),
                                       ('measured', 14, 14)]:
            with self.subTest(status=status, top=top):
                other = replace(b, height=evidence.DeckHeight(status, top, underside, 0, 80, 'fixture'))
                self.assertEqual(len(evidence.connected_complexes([a, other])), 2)
        b = replace(b, height=evidence.DeckHeight('measured', 12, 12, 0, 80, 'fixture'))
        for other in [replace(b, layer=2), replace(b, carrier='rail'), replace(b, kind='tunnel'),
                      replace(b, deck=frozenset((x, z + 20) for x, z in b.deck))]:
            self.assertEqual(len(evidence.connected_complexes([a, other])), 2)

    def test_measured_deck_adjacency_uses_planner_tolerance_transitively(self):
        structures = evidence.build_structures([way(1, (20, 30), (60, 30)),
                                                 way(2, (20, 34), (60, 34)),
                                                 way(3, (20, 38), (60, 38))])
        structures = [replace(s, height=evidence.DeckHeight('measured', 12, 12, 0, 80, 'fixture'))
                      for s in structures]
        self.assertFalse(structures[0].deck & structures[1].deck)
        self.assertEqual(len(evidence.connected_complexes(structures)), 1)

    def test_spec_writer_retains_all_members_and_evidence_and_is_idempotent(self):
        ways = station_ways()
        ways[1]['tags'].update(covered='yes', material='steel')
        ways[2]['tags'].update(step_count='12', covered='yes', material='wood')
        candidate = feature.proposals_from_evidence(ways, frames=['frame-1'])[0]
        with tempfile.TemporaryDirectory() as tmp:
            path = feature.write_candidate_spec(candidate, tmp, lambda x, z: 10)
            before = path.stat().st_mtime_ns
            spec = feature.load_spec(path)
            self.assertEqual(spec['members'], candidate['members'])
            self.assertEqual(spec['evidence'], candidate['evidence'])
            members = {m['structure']['osm_id']: m['structure'] for m in spec['members']}
            for osm_id, expected in {
                    '47799811': {'highway': 'footway', 'ramp': 'yes',
                                 'covered': 'yes', 'material': 'steel'},
                    '997542161': {'highway': 'steps', 'step_count': '12',
                                  'covered': 'yes', 'material': 'wood'}}.items():
                self.assertEqual(members[osm_id]['tags'], expected)
                for key, value in expected.items():
                    self.assertEqual(spec['evidence']['osm'][osm_id][key], value)
            self.assertEqual(spec['evidence']['frames'], ['frame-1'])
            self.assertEqual(feature.write_candidate_spec(candidate, tmp, lambda x, z: 10), path)
            self.assertEqual(path.stat().st_mtime_ns, before)
            self.assertEqual(plan_refs.spec_refs(tmp, candidate['id']), set(candidate['refs']))
            changed = copy.deepcopy(candidate)
            changed['evidence']['frames'].append('new-frame')
            with self.assertRaisesRegex(ValueError, 'spec differs'):
                feature.write_candidate_spec(changed, tmp, lambda x, z: 10)
            self.assertEqual(feature.load_spec(path), spec)

    def test_rail_spec_writer_requires_abutments_before_creating_files(self):
        candidate = feature.proposals_from_evidence([
            way(1, (20, 50), (60, 50), highway=None, railway='rail')])[0]
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(ValueError, 'exactly two abutments'):
                feature.write_candidate_spec(candidate, tmp)
            self.assertEqual(list(Path(tmp).iterdir()), [])
            joins = [{'feature': 'railway_a', 'line_id': 'line', 'source': 'span-1',
                      'ends': [{'track_index': 0, 'at': [20, 50], 'level': 19, 'direction': 'east'}]},
                     {'feature': 'railway_b', 'line_id': 'line', 'source': 'span-1',
                      'ends': [{'track_index': 0, 'at': [60, 50], 'level': 19, 'direction': 'west'}]}]
            spec = feature.load_spec(feature.write_candidate_spec(candidate, tmp,
                                                                 abutments={'structure-1': joins}))
            self.assertEqual(spec['members'][0]['abutments'], joins)

    def test_map_clip_loader_joins_across_files_before_cell_filtering(self):
        frame = world_frame.WorldFrame({'crs': 'EPSG:3857',
                                        'offsets': {'easting': 0, 'northing': 0}, 'y_offset': 0})
        def write_clip(path, ways):
            features = []
            for w in ways:
                coordinates = [list(reversed(world_frame.mc_to_wgs84(x, z, frame)))
                               for x, z in w['points']]
                features.append({'type': 'Feature', 'properties': {'osm_id': w['osm_id'], **w['tags']},
                                 'geometry': {'type': 'LineString', 'coordinates': coordinates}})
            path.write_text(json.dumps({'type': 'FeatureCollection', 'features': features}))
        with JournalWorld() as jw:
            clips = jw.root / 'reference/vector_map/place'
            clips.mkdir(parents=True)
            write_clip(clips / 'highways-a.geojson', station_ways()[:5])
            write_clip(clips / 'highways-b.geojson', station_ways()[4:])
            west = feature.proposal((0, 0), jw.reg, frame=frame, frames=['street-1'])
            east = feature.proposal((1, 0), jw.reg, frame=frame, frames=['street-1'])
            self.assertEqual(west, east)
            self.assertEqual(len(west), 1)
            self.assertEqual(len(west[0]['members']), 9)
            self.assertEqual(feature.proposal((3, 0), jw.reg, frame=frame), [])

    def test_propose_features_records_once_in_home_cell_and_covers_every_member(self):
        candidate = feature.proposals_from_evidence(station_ways())[0]
        home = tuple(candidate['home'])
        with JournalWorld() as jw:
            with mock.patch('cell_features.missing_features', return_value=[]), \
                    mock.patch('railway_feature.proposal', return_value=[]), \
                    mock.patch('structure_feature.proposal', return_value=[candidate]), \
                    mock.patch.object(registry, 'view_registry', return_value=jw.reg), \
                    mock.patch.object(registry, 'activate_world_from_args', return_value=jw.root), \
                    mock.patch('cell_features.clip_coverage', return_value=1.0):
                output = io.StringIO()
                argv = ['--world', 'unit-test', 'propose-features', '--cell', cellmath.cell_id(home), '--record']
                with contextlib.redirect_stdout(output):
                    self.assertEqual(registry.main(argv), 0)
                rows = [json.loads(line) for line in output.getvalue().splitlines() if line.startswith('{')]
                self.assertIn(candidate, rows)
                self.assertIn('recorded plan_feature ' + candidate['id'], output.getvalue())
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(registry.main(argv), 0)
                self.assertEqual([f.id for f in jw.reg.cell(home).features], [candidate['id']])
                self.assertEqual(len(jw.reg.notes(home, kinds=('plan_feature',))), 1)
                self.assertEqual(registry.record_feature_candidates(jw.reg, '0,0', [candidate]), [])
                self.assertEqual(registry.drop_covered_candidates(jw.reg, home, [candidate]), [])
                self.assertFalse(plan_refs.candidate_covered(candidate, {candidate['refs'][0]}))


if __name__ == '__main__':
    unittest.main()
