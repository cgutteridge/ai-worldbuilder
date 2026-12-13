"""Informational storeys/eave comparisons use paired lidar evidence (#569)."""
from contextlib import redirect_stdout
from copy import deepcopy
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

import feature_designer as D
import lidar_notes as L


class DesignerHeightsTest(unittest.TestCase):
    def brief(self, height, storeys=2):
        measured = L.measure({0: height + 20}, {0: 20}, {0})
        source = {'ways': {'101': 'hall'}, 'storeys': {'hall': storeys},
                  'roofs': {'hall': {'kind': 'pitched', 'material': 'slate'}},
                  'groups': [{'front': 'W'}], 'wall': 'bricks'}
        before = deepcopy(source)
        result = D.prepare_brief(source, height_measurements={'hall': measured})
        self.assertEqual(source, before)
        for key in source:
            self.assertEqual(result[key], source[key])
        return result

    def test_matching_and_low_rise_buildings_have_no_flag(self):
        for height, count in ((6, 2), (3, 1), (9, 2)):
            with self.subTest(height=height, count=count):
                result = self.brief(height, count)
                text = '\n'.join(result['height_evidence_lines'])
                self.assertIn(f'{count} storeys x 3 m', text)
                self.assertIn(f'eave {height:.1f} m above ground (DSM minus DTM per column', text)
                self.assertNotIn('MISMATCH', text)

    def test_tall_storeys_and_short_eaves_flag_both_directions(self):
        for height in (9.7, 2.0):
            result = self.brief(height)
            line, = result['height_evidence_lines']
            self.assertIn('MISMATCH > 1 storey', line)
            self.assertIn('record which evidence is trusted and why', line)
            self.assertIn('Information only', line)
            self.assertLess(len(line.split()), 60)

    def test_hill_uses_local_dtm_rather_than_a_single_ground_value(self):
        terrain = {0: 10, 1: 20, 2: 30, 3: 40}
        measured = L.measure({c: g + 6 for c, g in terrain.items()}, terrain, set(terrain))
        result = D.prepare_brief({'ways': {'101': 'hall'}, 'storeys': {'hall': 2}},
                                 height_measurements={'hall': measured})
        self.assertIn('eave 6.0 m above ground', result['height_evidence_lines'][0])
        self.assertNotIn('MISMATCH', result['height_evidence_lines'][0])

    def test_missing_measurement_or_count_is_explicit_and_raw_dsm_is_refused(self):
        result = D.prepare_brief({'ways': {'101': 'hall'}, 'storeys': {'hall': 2}},
                                 height_measurements={'hall': None})
        self.assertIn('eave unavailable', result['height_evidence_lines'][0])
        self.assertNotIn('MISMATCH', result['height_evidence_lines'][0])
        self.assertIn('storeys unrecorded', self.brief(10, None)['height_evidence_lines'][0])
        raw = {'datum': 'raw_dsm', 'eave_m': 31, 'ridge_m': 34, 'dtm_m': 22, 'y_offset': 11}
        with self.assertRaisesRegex(ValueError, 'DSM minus DTM above ground'):
            D.prepare_brief({'ways': {'101': 'hall'}}, height_measurements={'hall': raw})

    def test_designer_receives_flag_before_spec_writing_without_changing_handback(self):
        measured = L.measure({0: 30}, {0: 20}, {0})
        expected = {'ways': {'101': 'hall'}, 'storeys': {'hall': 2}}
        designer = mock.Mock(return_value=deepcopy(expected))
        result = D.design(expected, designer=designer, height_measurements={'hall': measured})
        self.assertIn('MISMATCH', designer.call_args.args[0]['height_evidence_lines'][0])
        self.assertEqual(result, expected)

    def test_prepare_cli_uses_cache_measurement_boundary_even_without_frames(self):
        measured = L.measure({0: 30}, {0: 20}, {0})
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'brief.json'
            path.write_text(json.dumps({'ways': {'101': 'hall'}, 'storeys': {'hall': 2}}))
            index = SimpleNamespace()
            with mock.patch('osm_footprints.OSMIndex', return_value=index) as factory, \
                    mock.patch('feature_evidence.load_inputs', return_value=[]), \
                    mock.patch.object(L, 'measure_ways', return_value={'hall': measured}) as sample, \
                    redirect_stdout(io.StringIO()) as output:
                self.assertEqual(D.main(['prepare', '--brief', str(path)]), 0)
            factory.assert_called_once_with(read_only=True)
            sample.assert_called_once_with({'101': 'hall'}, index)
            result = json.loads(output.getvalue())
            self.assertIn('MISMATCH', result['height_evidence_lines'][0])
            self.assertEqual(result['lidar_heights']['hall'], measured)
