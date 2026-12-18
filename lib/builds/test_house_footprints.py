"""Synthetic register-only house geometry, evidence and planner handoff checks (#617)."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import cell_features as C
import cell_registry as R
import house_build as H
import house_footprints as F
import plan_refs
import roof_colour_evidence
import typology_spec as T
from journal_testkit import JournalWorld
from test_typology_spec import PINNED, STREET, plan_house, rect


def entry(label='A', x=0):
    """One synthetic 5 by 8 house outline, independent of map geometry."""
    return {'label': label, 'rings': [[[x, 0], [x + 5, 0], [x + 5, 8], [x, 8]]]}


class ExplicitFootprintTest(unittest.TestCase):
    def test_polygon_holes_and_bad_geometry(self):
        row = entry()
        row['rings'].append([[1, 1], [3, 1], [3, 3], [1, 3]])
        self.assertEqual(F.footprint_columns({'uos:1': row})['uos:1'], rect(0, 0, 5, 8) - rect(1, 1, 2, 2))
        for rings in ([], [[[1, 1], [2, 2]]], [[[0, 0], [1, 0], [2, 0]]],
                      [[[0, 0], [float('nan'), 0], [1, 2]]]):
            with self.subTest(rings=rings), self.assertRaises(ValueError):
                F.footprint_columns({'uos:1': {'label': 'A', 'rings': rings}})

    def test_register_roof_colour_keeps_the_shared_sample_and_record_route(self):
        cols = rect(0, 0, 5, 8)
        block = roof_colour_evidence.sample_block(
            cols, 'brick', 'pitched', rgb_map={c: (0.5, 0.3, 0.2) for c in cols})
        spec = {'name': 'register', 'footprints': {'uos:1': entry()},
                'roofs': {'A': 'brick'}, 'roof_pitch': {'A': 0.6},
                'groups': [{'nos': ['A'], 'front': 'S'}]}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'house.json'
            path.write_text(json.dumps(spec))
            roof_colour_evidence.patch_spec(path, 'A', 'main', block)
            loaded = H.load_spec(path)
            self.assertEqual(roof_colour_evidence.unsampled_sites(loaded), [])
            recorded = loaded['evidence_reads']['A']['roof_samples']['main']
            self.assertEqual(recorded['samples'], len(cols))
            self.assertEqual(recorded['aerial'], ['injected'])

    def test_register_lookup_deduplicates_and_flags_missing_outlines(self):
        provider = mock.Mock()
        provider.building.side_effect = lambda ident: [{'id': ident, 'rings': entry()['rings']}] if ident == '1' else []
        with mock.patch('world_provider.load_world_provider', return_value=provider):
            table, missing = F.register_footprints(['1', 'uos:1', '2'])
        self.assertEqual(set(table), {'uos:1'})
        self.assertEqual(missing, ['uos:2'])
        self.assertEqual(provider.building.call_count, 2)

    def test_load_spec_accepts_ring_only_and_rejects_duplicate_labels(self):
        spec = {'name': 'register', 'footprints': {'uos:1': entry()}, 'roofs': {'A': 'brick'},
                'groups': [{'nos': ['A'], 'front': 'S'}],
                'evidence_reads': {'A': {'street_photos': []}}}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'house.json'
            path.write_text(json.dumps(spec))
            loaded = H.load_spec(path)
            self.assertEqual(loaded['ways'], {})
            self.assertEqual(roof_colour_evidence.unsampled_sites(loaded)[0]['label'], 'A')
            spec['ways'] = {'1': 'A'}
            path.write_text(json.dumps(spec))
            with self.assertRaisesRegex(SystemExit, 'labels must be unique'):
                H.load_spec(path)

    def test_typology_uses_register_geometry_and_own_lidar_and_reader(self):
        index = mock.Mock()
        index.streets = [('Fixture Road', 'residential', STREET[0])]
        table = {'uos:1': entry('1'), 'uos:2': entry('2', 5)}
        samples = []
        def lidar(cells):
            samples.append(set(cells))
            return 8.0
        rows, streets = T.load_buildings(index, footprints=table, lidar=lidar,
                                        profile_at=lambda cell: PINNED)
        index.cells.assert_not_called()
        self.assertEqual(samples, [rect(0, 0, 5, 8), rect(5, 0, 5, 8)])
        def reader(row, streets):
            return {'way_id': row['way_id'], 'status': 'read', 'fields': {}, 'unsure': [], 'asks': [],
                    'patch': {'evidence_reads': {'street_photos': ['photo-' + row['way_id']]}}}
        report = T.generate(rows, STREET, reader=reader)
        self.assertEqual(report['needs_designer'], [])
        self.assertEqual(len(report['specs']), 1)
        spec = report['specs'][0]['spec']
        self.assertEqual(spec['ways'], {})
        self.assertEqual(set(spec['footprints']), set(table))
        self.assertEqual(len(report['evidence_summary']), 2)
        for ref, row in spec['footprints'].items():
            self.assertEqual(spec['evidence_reads'][row['label']]['street_photos'], ['photo-' + ref])
        plan = plan_house(spec, {})
        self.assertTrue(plan.cells)
        for x, z in rect(0, 0, 10, 8):
            self.assertTrue(any((x, y, z) in plan.cells for y in range(35, 51)))

    def test_mixed_ways_and_explicit_footprints_keep_membership(self):
        index = mock.Mock()
        index.buildings = [(None, {'osm_way_id': '42', 'building': 'house', 'building:levels': '2'})]
        index.cells.return_value = {column: 0 for column in rect(0, 0, 5, 8)}
        index.streets = []
        rows, _ = T.load_buildings(index, way_ids=['42'], footprints={'uos:2': entry('2', 5)},
                                  lidar=lambda cells: 8, profile_at=lambda cell: PINNED)
        spec = T.generate(rows, STREET)['specs'][0]['spec']
        self.assertEqual(set(spec['ways']), {'42'})
        self.assertEqual(set(spec['footprints']), {'uos:2'})
        self.assertEqual(plan_refs.refs_from_spec(spec), {'w42', 'wuos:2'})
        self.assertEqual(plan_refs.refs_from_spec({'footprints': {'uos:2': entry()}}), {'wuos:2'})
        self.assertTrue(plan_house(spec, {'42': rect(0, 0, 5, 8)}).cells)

    def test_cli_reports_register_gaps_without_reading_images(self):
        with mock.patch('house_footprints.register_footprints', return_value=({}, ['uos:1'])), \
                mock.patch('row_read.default_reader') as reader:
            with self.assertRaises(SystemExit):
                T.main(['--register', '1', '--no-read'])
            reader.assert_not_called()


class RegisterCandidateTest(unittest.TestCase):
    def test_orphan_candidate_attaches_outlines_and_reports_missing(self):
        portals = [{'id': '1-A', 'building': '1', 'x': 2, 'z': 2},
                   {'id': '1-B', 'building': '1', 'x': 3, 'z': 2},
                   {'id': '2-A', 'building': '2', 'x': 7, 'z': 2}]
        table = {'uos:1': entry('1')}
        with mock.patch('house_footprints.register_footprints', return_value=(table, ['uos:2'])):
            row = C._houses_from_uncovered_portals(portals, [])
        self.assertEqual(row['refs'], ['uos:1', 'uos:2'])
        self.assertEqual(row['footprints'], table)
        self.assertEqual(row['needs_footprint'], ['uos:2'])

    def test_missing_footprint_is_deferred_and_never_recorded_as_a_plan(self):
        row = {'kind': 'houses', 'label': 'Fixture (1 houses)', 'street': 'Fixture',
               'refs': ['uos:1'], 'bbox': (0, 0, 5, 8), 'needs_footprint': ['uos:1']}
        with JournalWorld() as world:
            reg = R.open_registry(world.root)
            groups = R.candidate_groups(reg, (0, 0), [row])
            self.assertEqual(groups['eligible'], [])
            self.assertIn('needs footprint: uos:1', groups['deferred'][0]['reason'])
            self.assertEqual(R.record_feature_candidates(reg, '0,0', [row]), [])
            self.assertEqual(R.feature_plan_ids(reg), set())

    def test_partial_coverage_removes_resolved_geometry_and_missing_flags(self):
        row = {'kind': 'houses', 'street': 'Fixture', 'refs': ['uos:1', 'uos:2'],
               'footprints': {'uos:2': entry('2')}, 'needs_footprint': ['uos:1']}
        remaining = plan_refs.uncovered_candidates(row, {'wuos:1'})[0]
        self.assertEqual(remaining['refs'], ['uos:2'])
        self.assertEqual(remaining['needs_footprint'], [])
        self.assertEqual(set(remaining['footprints']), {'uos:2'})

    def test_every_house_run_note_retains_all_refs(self):
        with JournalWorld() as world:
            reg = R.open_registry(world.root)
            for street, refs in [('Map Street', ['w1', 'w2']), ('Register Street', ['uos:1', 'uos:2'])]:
                row = {'kind': 'houses', 'label': street + ' (2 houses)', 'street': street,
                       'refs': refs, 'bbox': (0, 0, 10, 8)}
                recorded = R.record_feature_candidates(reg, '0,0', [row])
                self.assertEqual(len(recorded), 1)
                sources = plan_refs.plan_ref_sources(reg.root, [recorded[0]['id']], registry=reg, cells=[(0, 0)])
                self.assertEqual(sources[recorded[0]['id']], ({plan_refs.norm_ref(r) for r in refs}, 'note'))
