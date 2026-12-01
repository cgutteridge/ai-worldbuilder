"""Synthetic manual/non-shop/multi-building feature designer delivery (#524)."""
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import build_evidence as BE
import designer_ask as DA
import feature_designer as FD


class FeatureDesigner(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'primary.jpg'
        self.path.write_bytes(b'synthetic image placeholder; never interpreted')
        self.brief = {'ways': {'101': 'hall', '202': 'shed'}, 'task': 'manual non-shop design', 'ready': True}
        self.spec = {**deepcopy(self.brief), 'storeys': {'hall': 2, 'shed': 1},
                     'roofs': {'hall': {'kind': 'flat', 'material': 'stone'}},
                     'notes': 'Existing uncertainties', 'evidence_reads': {'hall': {'front_aerial': 'aerial'}}}
        self.plan = {'buildings': [self.building('101'), self.building('202')]}

    def building(self, way):
        target = {'x': int(way), 'z': 0, 'fx': 1, 'fz': 0}
        frame = {'id': 'frame-' + way, 'target_way': way, 'target': target,
                 'role': 'primary', 'source': 'synthetic-source', 'path': str(self.path),
                 'url': 'https://example.invalid/' + way, 'status': 'available',
                 'attribution': 'fixture', 'captured': None}
        return {'way_id': way, 'target': target, 'front': {'status': 'proposed', 'source': 'street'},
                'selected': [frame, {**frame, 'role': 'extra', 'id': 'extra-' + way}],
                'coverage': None, 'occlusion': None, 'unavailable_reason': None}

    def outcome(self, way, **kwargs):
        return {'id': 'frame-' + way, 'identity': 'matched', 'status': 'read', **kwargs}

    def test_fake_designer_receives_each_primary_before_writing_manual_spec(self):
        def designer(brief):
            self.assertEqual([r['way_id'] for r in brief['street_frames']], ['101', '202'])
            for row in brief['street_frames']:
                frame = row['primary']
                self.assertEqual(frame['id'], 'frame-' + row['way_id'])
                self.assertEqual(frame['source'], 'synthetic-source')
                self.assertEqual(frame['path'], str(self.path))
                self.assertIsNone(row['coverage'])
                self.assertIsNone(row['occlusion'])
                self.assertEqual(row['front']['status'], 'proposed')
            return {'spec': self.spec, 'street_frame_reads': {'hall': [self.outcome('101')]}}
        result = FD.design(self.brief, designer=designer, prepared_frames=self.plan)
        self.assertEqual(result['evidence_reads']['hall'], {'street_photos': ['frame-101'], 'front_aerial': 'aerial'})
        self.assertEqual(result['evidence_reads']['shed']['street_photos'], [])
        self.assertEqual(result['storeys'], self.spec['storeys'])
        self.assertEqual(result['roofs'], self.spec['roofs'])
        self.assertTrue(result['ready'])
        self.assertEqual(BE.read_parts(result, 'shed')[0], 'street photo absent (none read)')
        self.assertNotIn('street_frames', self.brief)
        self.assertNotIn('street_photos', self.spec['evidence_reads']['hall'])

    def test_available_downloaded_cached_and_attached_are_not_completed_reads(self):
        for state in ('available', 'downloaded', 'pending', 'unavailable'):
            with self.subTest(state=state):
                self.plan['buildings'][0]['selected'][0].update(status=state, cached=True)
                brief = FD.prepare_brief(self.brief, self.plan)
                result = FD.complete_spec(self.spec, brief)
                self.assertEqual(result['evidence_reads']['hall']['street_photos'], [])
                self.assertEqual(BE.read_parts(result, 'hall')[0], 'street photo absent (none read)')

    def test_mixed_targets_keep_identity_and_explain_failed_or_rejected_reads(self):
        for status in ({'identity': 'rejected', 'reason': 'photo shows neighbouring mass'},
                       {'status': 'failed', 'reason': 'image could not be decoded'},
                       {'id': 'frame-101', 'reason': 'wrong target ID'}):
            with self.subTest(status=status):
                brief = FD.prepare_brief(self.brief, self.plan)
                result = FD.complete_spec(self.spec, brief, {'hall': [self.outcome('101')],
                                                            'shed': [self.outcome('202', **status)]})
                self.assertEqual(result['evidence_reads']['hall']['street_photos'], ['frame-101'])
                self.assertEqual(result['evidence_reads']['shed']['street_photos'], [])
                reason = ('read outcome does not match attached target frame' if 'id' in status else status['reason'])
                self.assertIn(reason, result['notes'])
                self.assertTrue(result['ready'])

    def test_missing_front_source_identity_and_failed_file_preserve_readiness(self):
        variants = [({'selected': [], 'target': None, 'unavailable_reason': 'no front'}, 'no front'),
                    ({'selected': [], 'unavailable_reason': 'selected source unavailable'}, 'selected source unavailable')]
        for patch, reason in variants:
            with self.subTest(reason=reason):
                plan = deepcopy(self.plan)
                plan['buildings'][1].update(patch)
                result = FD.complete_spec(self.spec, FD.prepare_brief(self.brief, plan))
                self.assertIn(reason, result['notes'])
                self.assertEqual(result['evidence_reads']['shed']['street_photos'], [])
                self.assertTrue(result['ready'])
        for field, value, reason in [('target_way', '101', 'target identity mismatch'),
                                      ('target', {}, 'target identity mismatch'),
                                      ('path', '/does/not/exist.jpg', 'file unavailable'),
                                      ('status', 'pending', 'primary frame unavailable')]:
            with self.subTest(field=field):
                plan = deepcopy(self.plan)
                plan['buildings'][1]['selected'][0][field] = value
                result = FD.complete_spec(self.spec, FD.prepare_brief(self.brief, plan),
                                          {'shed': [self.outcome('202')]})
                self.assertIn(reason, result['notes'])
                self.assertEqual(result['evidence_reads']['shed']['street_photos'], [])
                self.assertTrue(result['ready'])

    def test_spec_target_changes_are_rejected(self):
        changed = deepcopy(self.spec)
        changed['ways'] = {'101': 'shed', '202': 'hall'}
        with self.assertRaisesRegex(ValueError, 'target changed'):
            FD.complete_spec(changed, FD.prepare_brief(self.brief, self.plan))

    def test_legacy_brief_call_and_unrecorded_reads_are_unchanged(self):
        designer = mock.Mock(return_value=self.spec)
        result = FD.design(self.brief, designer=designer)
        designer.assert_called_once_with(self.brief)
        self.assertIs(result, self.spec)
        self.assertEqual(FD.prepare_brief(self.brief), self.brief)
        self.assertEqual(FD.complete_spec(self.spec, self.brief), self.spec)
        self.assertEqual(BE.read_parts(result, 'hall')[0], 'street photo read unrecorded')

    def test_existing_aerial_designer_invocation_contract_unchanged(self):
        png = Path(self.temp.name) / 'aerial.png'
        png.write_bytes(b'fixture')
        runner = mock.Mock(return_value=json.dumps({'type': 'result', 'result': '{}', 'usage': {}}))
        DA.ask(png, 'legacy aerial question', role_id='sonnet-medium', runner=runner)
        cmd, message = runner.call_args.args
        self.assertEqual(cmd, DA.command('sonnet', 'medium'))
        self.assertEqual(message, DA.message(b'fixture', 'legacy aerial question'))

    def test_cli_prepare_then_complete_for_manual_designer(self):
        files = {}
        for name, value in [('brief', self.brief), ('frames', self.plan), ('spec', self.spec),
                            ('reads', {'hall': [self.outcome('101')]})]:
            files[name] = Path(self.temp.name) / (name + '.json')
            files[name].write_text(json.dumps(value))
        import io
        from contextlib import redirect_stdout
        with redirect_stdout(io.StringIO()) as output:
            FD.main(['prepare', '--brief', str(files['brief']), '--frames', str(files['frames'])])
        enriched = json.loads(output.getvalue())
        files['brief'].write_text(json.dumps(enriched))
        with redirect_stdout(io.StringIO()) as output:
            FD.main(['complete', '--brief', str(files['brief']), '--spec', str(files['spec']), '--reads', str(files['reads'])])
        result = json.loads(output.getvalue())
        self.assertEqual(result['evidence_reads']['hall']['street_photos'], ['frame-101'])
        self.assertEqual(result['evidence_reads']['shed']['street_photos'], [])
