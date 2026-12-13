"""Synthetic datum controls, mixed claims and sloping footprints (#568)."""
from copy import deepcopy
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

import lidar_notes as L
import feature_designer as D
import feature_spec
import house_build
from feature_build_fixtures import build_spec


class LidarNotesTest(unittest.TestCase):
    def measured(self, heights, terrain=22.6):
        dtm = dict(enumerate([terrain] * len(heights)))
        dsm = {c: dtm[c] + h for c, h in enumerate(heights)}
        return L.measure(dsm, dtm, set(dtm))

    def spec(self, row):
        return {'name': 'fixture', 'ways': {'101': 'A'}, 'lidar_heights': {'A': row}}

    def test_two_controls_reproduce_above_ground_claims(self):
        for heights, claim in (([6, 7, 8, 10.8, 10.8], 10.8),
                               ([5, 6, 6.5, 7.2, 7.2], 7.2)):
            with self.subTest(claim=claim):
                measured = self.measured(heights)
                self.assertAlmostEqual(measured['ridge_m'], claim)
                spec = self.spec(deepcopy(measured))
                self.assertEqual(L.audit(spec, {'A': measured}), [])
                text = L.note_line('A', measured)
                self.assertIn('above ground (DSM minus DTM per column)', text)

    def test_raw_dsm_retains_terrain_and_offset_never_world_ground(self):
        measured = self.measured([9, 10, 10, 12, 12], terrain=21.7)
        raw = {'datum': 'raw_dsm', 'eave_m': measured['raw_dsm_m'][0],
               'ridge_m': measured['raw_dsm_m'][1], 'dtm_m': 21.7, 'y_offset': 11}
        self.assertEqual(L.audit(self.spec(raw), {'A': measured}, y_offset=11), [])
        self.assertIn('raw DSM (DTM 21.7 m; y_offset 11)', L.note_line('A', raw))
        mixed = {**raw, 'ground_y': 28}
        self.assertIn('world-Y', ' '.join(L.audit(self.spec(mixed), {'A': measured})))
        del raw['dtm_m']
        with self.assertRaisesRegex(ValueError, 'raw dtm_m and y_offset'):
            D.complete_spec(self.spec(raw), {})

    def test_wrong_above_ground_claim_and_legacy_prose_reported_without_edits(self):
        measured = self.measured([9, 10, 10, 12, 12], terrain=21.7)
        spec = self.spec({'datum': 'above_ground', 'eave_m': 3.5, 'ridge_m': 5.5})
        before = deepcopy(spec)
        self.assertIn('does not reproduce', ' '.join(L.audit(spec, {'A': measured})))
        self.assertEqual(spec, before)
        legacy = {'ways': {'101': 'A'}, 'notes': 'Lidar eave 31-32 over ground 28.'}
        self.assertIn('legacy eave/ridge prose', ' '.join(L.audit(legacy, {'A': measured})))

    def test_hill_subtracts_paired_dtm_before_percentiles(self):
        dtm = {i: float(i * 4) for i in range(5)}
        dsm = {i: ground + 6 for i, ground in dtm.items()}
        measured = L.measure(dsm, dtm, set(dtm))
        self.assertEqual((measured['eave_m'], measured['ridge_m']), (6, 6))
        self.assertEqual(measured['dtm_range_m'], [0, 16])
        self.assertNotEqual(measured['raw_dsm_m'][0] - measured['dtm_m'], 6)
        self.assertEqual(L.audit(self.spec(measured), {'A': measured}), [])

    def test_invalid_datums_values_and_missing_pairs(self):
        for row in ({'datum': 'world_y', 'eave_m': 31, 'ridge_m': 34},
                    {'datum': 'above_ground', 'eave_m': float('nan'), 'ridge_m': 12},
                    {'datum': 'above_ground', 'eave_m': True, 'ridge_m': 12}):
            with self.subTest(row=row), self.assertRaises(ValueError):
                L.validate_notes(self.spec(row), 'fixture')
        self.assertIsNone(L.measure({0: 5}, {0: 1}, {0, 1, 2}))
        self.assertIsNone(L.measure({}, {}, set()))

    def test_both_spec_loaders_refuse_mixed_datums(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'spec.json'
            spec = build_spec()
            spec['lidar_heights'] = {'A': {'datum': 'raw_dsm', 'eave_m': 31, 'ridge_m': 34,
                                          'ground_y': 28}}
            path.write_text(json.dumps(spec))
            for loader in (feature_spec.load_spec, house_build.load_spec):
                if loader == house_build.load_spec:
                    spec.pop('storeys')
                    spec['roofs'] = {'A': 'stone'}
                    path.write_text(json.dumps(spec))
                with self.subTest(loader=loader), self.assertRaisesRegex(SystemExit, 'world-Y'):
                    loader(path)

    def test_cached_reader_is_x_major_and_never_downloads(self):
        import numpy as np
        client = mock.Mock()
        client.missing.return_value = False
        grids = {'dtm': np.array([[20, 21], [30, 31]]),
                 'dsm': np.array([[26, 27], [36, 37]])}
        with mock.patch('lidar_provider.tile_client', return_value=client) as factory, \
                mock.patch('lidar_provider.mc_box_en', return_value=(0, 0, 1, 1)), \
                mock.patch('lidar_provider.mc_heights_float', return_value=grids):
            row = L.cached_measure({(10, 20), (11, 21)})
        factory.assert_called_once_with(download=False)
        self.assertEqual(row['eave_m'], 6)
        self.assertEqual(row['dtm_range_m'], [20, 31])

    def test_checker_cli_matches_way_ids_and_reports_stale_files_without_writes(self):
        measured = self.measured([9, 10, 10, 12, 12])
        index = SimpleNamespace(buildings=[([], {'osm_way_id': '101'})],
                                cells=lambda: {(10, 20): 0, (11, 20): 0})
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'spec.json'
            for spec, status in ((self.spec(measured), 0),
                                 ({'ways': {'w101': 'A'}, 'notes': 'eave 31 over ground 28'}, 1)):
                before = json.dumps(spec)
                path.write_text(before)
                with mock.patch('osm_footprints.OSMIndex', return_value=index) as index_factory, \
                        mock.patch.object(L, 'cached_measure', return_value=measured) as sample, \
                        mock.patch('world_frame.load_frame', return_value=SimpleNamespace(y_offset=11)), \
                        redirect_stdout(io.StringIO()) as output:
                    self.assertEqual(L.main([str(path)]), status)
                index_factory.assert_called_once_with(read_only=True)
                sample.assert_called_once_with({(10, 20), (11, 20)})
                self.assertIn('above ground (DSM minus DTM per column)', output.getvalue())
                self.assertEqual(path.read_text(), before)
