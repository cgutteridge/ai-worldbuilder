"""Synthetic street-frame provenance and unchecked-frontage reporting (#607)."""
import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import decor_layer
import decor_plan
import garden_sources as gs
import street_frame_acquisition as acquisition


class FrontageCoverageTests(unittest.TestCase):
    def test_sources_reads_and_unmatched_are_independent(self):
        frontages, edges, segments = [], [], []
        for i, source in enumerate(['map', 'convention', 'aerial', 'none', 'convention']):
            frontages.append({'id': f'f{i}', 'scope': {'street': 'Test Road', 'property': str(i)}})
            edges.append({'id': f'plot-{i}', 'cells': [(i * 10, 0)], 'interior_mc': (i * 10, 5)})
            segments.append({'plot': i, 'role': 'front', 'boundary_source': source,
                             'read_frames': ['photo-read'] if i == 1 else []})
        frames = [{'id': 'known', 'camera_mc': (20, -10), 'yaw': 180}, {'id': 'unknown', 'yaw': 180}]
        report = gs.frontage_coverage(frontages, edges, segments, frames, map_columns=[(0, 0)])
        self.assertEqual([r['source'] for r in report['frontages']], ['map', 'convention', 'aerial', 'none', 'convention'])
        self.assertFalse(report['frontages'][1]['unchecked'])
        self.assertEqual(report['frontages'][2]['matched_frames'], ['known'])
        self.assertTrue(report['frontages'][2]['unchecked'])     # matched is still unread
        self.assertTrue(report['frontages'][4]['unchecked'])     # convention alone is not a read
        self.assertEqual(report['unmatched_frames'], [{'id': 'unknown', 'reason': 'panorama position unavailable'}])
        self.assertEqual(decor_plan.compact_frontage(frontages[2])['coverage'], frontages[2]['coverage'])
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            gs.print_frontage_coverage(report)
        self.assertEqual(output.getvalue().count('Test Road'), len(frontages))
        self.assertIn('source=aerial; matched=known; read=none; unchecked', output.getvalue())
        self.assertIn('unknown: panorama position unavailable', output.getvalue())

    def test_cache_inventory_preserves_panorama_metadata_and_reports_legacy_jpegs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cache = root / 'instance/streetview/1_2'
            cache.mkdir(parents=True)
            (cache / 'legacy.jpg').touch()
            (cache / 'known.jpg').touch()
            kept = root / 'site/cells/1_2-STREETVIEW.json'
            kept.parent.mkdir(parents=True)
            kept.write_text(json.dumps({'frames': [{'id': 'known', 'camera_mc': [1, 2], 'yaw': 90}]}))
            with mock.patch('urllib.request.urlopen', side_effect=AssertionError('no acquisition')):
                frames = acquisition.cached_frames((1, 2), root=root)
        self.assertEqual(frames, [{'id': 'known', 'camera_mc': [1, 2], 'yaw': 90},
                                  {'id': 'legacy', 'camera_mc': None}])

    def test_dry_run_prints_coverage_from_decor_plan(self):
        report = {'frontages': [{'id': 'test', 'scope': {'street': 'Test Road', 'property': '7'},
                                'source': 'none', 'matched_frames': [], 'read_frames': [], 'unchecked': True}],
                  'unmatched_frames': []}
        stats = {'decor_plan': {'frontage_coverage': report}}
        output = io.StringIO()
        with mock.patch('site_kit.fresh_planning_world'), \
                mock.patch('layer_planning.plan_after_undo', return_value=mock.Mock(conflicts=[])), \
                mock.patch.object(decor_layer, 'plan_cell', return_value=({}, stats)), \
                mock.patch('layer_reports.write_report'), contextlib.redirect_stdout(output):
            self.assertEqual(decor_layer.run((0, 0)), 0)
        self.assertIn('Test Road 7: source=none; matched=none; read=none; unchecked', output.getvalue())

    def test_redo_dry_run_reports_sources_even_when_readiness_refuses(self):
        import layer_redo
        backend = layer_redo.LayerCommands('synthetic', (0, 0))
        with mock.patch('world_discovery.require_running_world'), \
                mock.patch.object(gs, 'frontage_coverage_for_cell', return_value={}) as coverage, \
                mock.patch.object(gs, 'print_frontage_coverage') as printer, \
                mock.patch('cell_registry.view_registry'), \
                mock.patch('readiness_evidence.policy_for'), \
                mock.patch.object(layer_redo, 'readiness_checks', return_value=([], 'needs-prep: stale')):
            with self.assertRaisesRegex(ValueError, 'needs-prep: stale'):
                backend.preflight((0, 0), ['decor'], [], False)
        coverage.assert_called_once_with((0, 0))
        printer.assert_called_once_with({})

    def redo_preflight(self, layers, live):
        """Run the redo preflight with every check passing; returns the refusal preview mock."""
        import layer_redo
        backend = layer_redo.LayerCommands('synthetic', (0, 0))
        with mock.patch('world_discovery.require_running_world'), \
                mock.patch.object(gs, 'frontage_coverage_for_cell', return_value={}), \
                mock.patch.object(gs, 'print_frontage_coverage'), \
                mock.patch('cell_registry.view_registry'), \
                mock.patch('readiness_evidence.policy_for'), \
                mock.patch('run_mode.is_unattended', return_value=True), \
                mock.patch.object(layer_redo, 'readiness_checks', return_value=([{}], None)), \
                mock.patch.object(layer_redo, 'mask_check', return_value=(None, None)), \
                mock.patch('site_kit.fresh_planning_world', return_value='world'), \
                mock.patch('decor_layer.preview_boundary_refusals') as preview:
            backend.preflight((0, 0), layers, ['decor'], live)
        return preview

    def test_missing_evidence_leaves_the_dry_run_result_alone(self):
        import layer_redo
        output = io.StringIO()
        with mock.patch('decor_layer.preview_boundary_refusals', side_effect=LookupError('lidar not cached')), \
                contextlib.redirect_stdout(output):
            layer_redo.LayerCommands('synthetic', (0, 0)).refusal_preview((0, 0), ['decor'], 'world')
        self.assertIn('refused boundary columns not known: LookupError: lidar not cached', output.getvalue())

    def test_failed_save_or_code_bug_is_named_and_does_not_fail_the_dry_run(self):
        import layer_redo
        backend = layer_redo.LayerCommands('synthetic', (0, 0), skip_changed=True)
        output = io.StringIO()
        with mock.patch('site_kit.fresh_planning_world', side_effect=SystemExit('could not flush')), \
                mock.patch('decor_layer.preview_boundary_refusals') as preview, \
                contextlib.redirect_stdout(output):
            backend.refusal_preview((0, 0), ['decor'])
        preview.assert_not_called()
        self.assertIn('refused boundary columns not known: SystemExit: could not flush', output.getvalue())
        with mock.patch('decor_layer.preview_boundary_refusals', side_effect=KeyError('layer')) as preview, \
                contextlib.redirect_stdout(output):
            backend.refusal_preview((0, 0), ['decor'], 'world')
        preview.assert_called_once_with((0, 0), 'world', skip_changed=True)
        self.assertIn("not known: KeyError: 'layer'", output.getvalue())

    def test_redo_dry_run_previews_refused_boundary_columns(self):
        self.redo_preflight(['decor'], False).assert_called_once_with((0, 0), 'world', skip_changed=False)
        self.redo_preflight(['decor'], True).assert_not_called()          # the live redo previews after its undo
        self.redo_preflight(['trees'], False).assert_not_called()
