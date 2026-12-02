"""Synthetic register/manifest evidence reaches designer and feature dry run (#529)."""
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest import mock

import feature_evidence as E
import feature_designer as D
import feature_build as F
from feature_build_fixtures import (
    build_spec, _StoneWorld, start_lidar_fixture as setUpModule,
    stop_lidar_fixture as tearDownModule,
)


class FeatureEvidenceTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        rings = [[(10, 20), (17, 20), (17, 27), (10, 27), (10, 20)]]
        self.index = SimpleNamespace(buildings=[(rings, {'osm_way_id': '101'})])
        self.portals = [{'id': '60-A', 'label': 'Main', 'x': 12, 'z': 20},
                        {'id': '60-B', 'label': 'Residents', 'x': 15, 'z': 20}]
        self.provider = mock.Mock(return_value=self.portals)
        self.manifest = [{'id': 'street', 'path': 'photos/street.jpg', 'bbox_mc': [10, 20, 17, 27]},
                         {'id': 'elsewhere', 'path': 'elsewhere.jpg', 'bbox_mc': [50, 50, 60, 60]}]

    def inputs(self, ways=None):
        return E.building_inputs(ways or {'w101': 'arbitrary-label'}, index=self.index,
                                portals_for=self.provider, manifest=self.manifest, root=self.root)

    def test_footprint_match_does_not_equate_spec_label_or_way_to_register_building_id(self):
        rows = self.inputs()
        self.assertEqual([p['id'] for p in rows[0]['portals']], ['60-A', '60-B'])
        self.provider.assert_called_once_with(self.index.buildings[0][0])
        self.assertEqual(rows[0]['missing_evidence'],
                         [{'id': 'street', 'path': str(self.root / 'reference/photos/street.jpg')}])
        lines = '\n'.join(E.input_lines(rows))
        for text in ('60-A', 'Main', '60-B', 'Residents', 'reference/photos/portals/60-A.jpg',
                     'missing local evidence: street'):
            self.assertIn(text, lines)
        self.assertNotIn('elsewhere.jpg', lines)

    def test_manifest_paths_resolve_under_reference_and_cached_files_are_not_missing(self):
        photo = self.root / 'reference/photos/street.jpg'
        photo.parent.mkdir(parents=True)
        photo.write_bytes(b'fixture')
        self.assertEqual(self.inputs()[0]['missing_evidence'], [])

    def test_brief_includes_both_portals_even_without_street_frame_preparation(self):
        rows = self.inputs()
        brief = D.prepare_brief({'ways': {'101': 'hall'}}, source_inputs=rows)
        self.assertEqual(brief['source_inputs'], rows)
        self.assertIn('60-B', '\n'.join(brief['source_input_lines']))
        self.assertNotIn('evidence_reads', brief)
        designer = mock.Mock(return_value={'spec': 'unchanged return contract'})
        D.design({'ways': {'101': 'hall'}}, designer=designer, source_inputs=rows)
        self.assertEqual(designer.call_args.args[0]['source_inputs'], rows)

    def test_empty_register_is_distinct_from_unmatched_footprint(self):
        self.provider.return_value = []
        self.assertIn('no portal-register entries', '\n'.join(E.input_lines(self.inputs())))
        text = '\n'.join(E.input_lines(self.inputs({'999': 'absent'})))
        self.assertIn('register match not evaluated', text)
        self.assertNotIn('no portal-register entries', text)

    def test_feature_dry_run_prints_same_inventory_and_final_door_count(self):
        spec = build_spec(storeys=2)
        spec['facade_plan'] = {'A': {'entrances': [{
            'id': 'photo-door', 'face': 'N', 'at': [13, 20], 'leaves': 1, 'block': 'oak_door',
            'provenance': {'source': 'photo_read', 'confidence': 'high',
                           'evidence_ids': ['photo'], 'unresolved_reason': ''}}]}}
        path = self.root / 'hall.json'
        path.write_text(json.dumps(spec))
        cells = {(x, z) for x in range(10, 18) for z in range(20, 28)}
        rows = self.inputs()
        with redirect_stdout(io.StringIO()) as output, \
                mock.patch.object(F, 'apply'), mock.patch.object(F, 'preview'), \
                mock.patch('feature_evidence.load_inputs', return_value=rows), \
                mock.patch.object(F.Build, 'floor_y', return_value=29):
            plan = F.run(path, footprints={'A': cells}, world=_StoneWorld())
        text = output.getvalue()
        for line in E.input_lines(rows):
            self.assertIn(line, text)
        self.assertIn('doors=1 planned leaves', text)
        self.assertIn('1 placed leaves', '\n'.join(plan.evidence_summary))
        self.assertNotIn('door None', text)
