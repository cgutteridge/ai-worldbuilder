"""Synthetic audit ledgers cover history, attribution and inclusive resource costs."""
from contextlib import redirect_stderr, redirect_stdout
import importlib.util
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

from script_env import TOOL_ROOT
import step_log
from step_log_report import TOKENS, build_report, markdown_report


class ReportTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def script(self, run, start, end, **extra):
        return dict(type='script', run_id=run, time=f'2026-01-01T00:00:{start:02d}Z',
                    finished=f'2026-01-01T00:00:{end:02d}Z', wall_seconds=end-start,
                    actor='human-or-unknown', script='fixture.py', command=['fixture.py'],
                    user_seconds=1, system_seconds=1, peak_memory_bytes=10,
                    disk_bytes={'registry': 4}, download_bytes=0, backup_bytes=0,
                    exit_status=0, **extra)

    def llm(self, **extra):
        return dict(type='llm', transcript_id='transcript', message_ids=['m1'], model='fixture',
                    actor='builder', time='2026-01-01T00:00:00Z', finished='2026-01-01T00:00:50Z',
                    wall_seconds=50, api_calls=1, input_tokens=2, cache_creation_input_tokens=3,
                    cache_read_input_tokens=5, output_tokens=7, **extra)

    def append(self, row, **route):
        return step_log.append_row(self.root, row, **route)

    def test_history_actor_join_nested_overlap_tokens_and_stalls(self):
        self.append(self.script('old', 0, 5, outcome='redone'), feature='house')
        step_log.roll_log(self.root, 'redo', 9, feature='house')
        self.append(self.script('outer', 10, 30), feature='house')
        self.append(self.script('inner', 12, 18, parent_run_id='outer'), cell='1,2')
        self.append(self.script('parallel', 20, 40, outcome='no-op'), cell='1,2')
        self.append(self.llm(), feature='house')
        for run in ('outer', 'inner'):
            self.append(dict(type='actor', run_id=run, actor='builder', time='2099-01-01T00:00:00Z'), cell='1,2')
        self.append(dict(type='stall', time='2026-01-01T00:00:40Z', finished='2026-01-01T00:00:50Z', cause='owner reply'), cell='1,2')
        report = build_report(self.root)
        self.assertEqual(report['clock']['machine_seconds'], 50)
        self.assertEqual(report['clock']['active_seconds'], 35)
        self.assertEqual(report['clock']['stall_seconds'], 15)
        self.assertEqual(report['clock']['unknown_stall_seconds'], 5)
        current = report['history']['current']['totals']
        self.assertEqual(current['active_wall_seconds'], 30)
        self.assertEqual(current['cpu_seconds'], 4)
        self.assertIsNone(current['disk_growth_bytes'])
        self.assertTrue(current['disk_overlap_uncertain'])
        self.assertEqual(current['input_tokens'], 2)
        self.assertEqual(report['history']['before-reset']['totals']['cpu_seconds'], 2)
        inner = next(r for r in report['ledger'] if r.get('run_id') == 'inner')
        self.assertEqual(inner['actor'], 'builder')
        self.assertFalse(inner['resource_counted'])
        self.assertIsNone(inner['token_total'])
        self.assertEqual(len(report['top_ten']['tokens']), 1)
        self.assertEqual(len(report['rework']), 2)
        markdown = markdown_report(report)
        for text in ('Before', 'registry'):
            self.assertTrue(text in markdown or text.lower() in markdown)
        self.assertIn('## Ledger', markdown)

    def test_old_rows_with_download_authorization_fields_still_read(self):
        self.append(self.script('old', 0, 5, download_authorized_by='owner', download_authorized=True))
        self.append(dict(type='imagery', time='2026-01-01T00:00:06Z', dry_run=False, download_authorized=True,
                         source='fixture', host='imagery.example', zoom=19, tile_count=1,
                         estimated_bytes=196608, estimated_mb=0.2, size_note='n'))
        self.append(self.script('new', 6, 8))
        report = build_report(self.root)
        self.assertEqual([r['run_id'] for r in report['ledger']], ['old', 'new'])
        markdown = markdown_report(report)
        self.assertIn('Download provenance', markdown)
        self.assertNotIn('Authorized by', markdown)

    def test_no_value_and_quality_require_evidence_and_owner(self):
        for run in ('unknown', 'same', 'unread', 'quality'):
            self.append(self.script(run, 0, 1))
            self.append(dict(type='actor', run_id=run, actor='builder'))
        self.append(dict(type='audit', run_id='unknown', mechanical=True, quality='worse',
                         downstream_consumers=[]))
        self.append(dict(type='audit', run_id='same', script_equivalence='Fixture replay byte-for-byte',
                         mechanical=True, mechanical_evidence='Command sequence replayed', quality='same', quality_by='owner'))
        self.append(dict(type='audit', run_id='unread', downstream_consumers=[], consumer_audit_complete=True,
                         consumer_audit_evidence='Complete downstream trace found no reads'))
        self.append(dict(type='audit', run_id='quality', candidate='cheaper', quality='same', quality_by='model'))
        report = build_report(self.root)
        rows = {r['run_id']: r for r in report['ledger']}
        self.assertEqual(rows['unknown']['value_flag'], 'unknown')
        self.assertEqual(rows['unknown']['quality_flag'], 'not-requested')
        self.assertEqual(rows['same']['value_flag'], 'no-value')
        self.assertEqual(rows['same']['quality_flag'], 'same')
        self.assertEqual(rows['unread']['value_flag'], 'no-value')
        self.assertEqual(rows['quality']['quality_flag'], 'unknown')
        self.assertEqual(len(report['mechanical_llm_steps']), 4)

    def test_dedup_summary_and_partial_overlap_are_explicit(self):
        self.append(self.llm())
        self.append(self.llm())
        report = build_report(self.root)
        self.assertEqual(report['history']['current']['totals']['output_tokens'], 7)
        self.assertEqual(len(report['top_ten']['tokens']), 1)
        row = self.llm()
        row['message_ids'] = ['m1', 'm2']
        self.append(row)
        report = build_report(self.root)
        self.assertIsNone(report['history']['current']['totals']['output_tokens'])
        self.assertTrue(report['warnings'])

    def test_copied_summary_deduplicates_across_transcript_and_session(self):
        original = self.llm(session_id='original-session')
        self.append(original)
        copied = dict(original, transcript_id='copied-transcript', session_id='resumed-session')
        self.append(copied)
        report = build_report(self.root)
        totals = report['history']['current']['totals']
        self.assertEqual(totals['api_calls'], 1)
        for key in ('input_tokens', 'cache_creation_input_tokens', 'cache_read_input_tokens', 'output_tokens'):
            self.assertEqual(totals[key], original[key])
        self.assertEqual([r['tokens_counted'] for r in report['ledger']], [True, False])
        self.assertEqual(report['ledger'][1]['transcript_id'], 'copied-transcript')
        self.assertTrue(any('duplicate/overlapping' in warning for warning in report['warnings']))

        self.append(dict(copied, transcript_id='another-transcript', message_ids=['m1', 'm2']))
        report = build_report(self.root)
        totals = report['history']['current']['totals']
        self.assertIsNone(totals['api_calls'])
        self.assertIsNone(totals['output_tokens'])
        self.assertFalse(report['ledger'][-1]['tokens_counted'])
        self.assertTrue(report['ledger'][-1]['tokens_partial_overlap'])

    def test_absent_logs_and_coverage_and_detail_exclusion(self):
        (self.root / 'scripts').mkdir()
        for name in ('cell_registry.py', 'unconverted.py', 'test_ignored.py'):
            (self.root / 'scripts' / name).touch()
        report = build_report(self.root, tool_root=self.root)
        self.assertIsNone(report['clock']['machine_seconds'])
        self.assertEqual(report['coverage']['not_covered'], ['scripts/unconverted.py'])
        self.assertEqual(report['coverage']['converted'], ['scripts/cell_registry.py'])
        self.append(self.script('normal', 0, 2))
        detail = self.root / 'steplog/feature/house.llm.jsonl'
        detail.parent.mkdir()
        detail.write_text(json.dumps(self.llm()))
        with (self.root / 'steplog/world.jsonl').open('a') as stream:
            stream.write('broken\n')
        report = build_report(self.root)
        self.assertEqual(len(report['ledger']), 1)
        self.assertEqual(len(report['warnings']), 1)

    def test_serial_disk_nested_cpu_and_unknown_success_outcome(self):
        self.append(self.script('parent', 0, 10))
        self.append(self.script('child', 2, 5, parent_run_id='parent'))
        self.append(self.script('serial', 11, 15))
        report = build_report(self.root)
        total = report['history']['current']['totals']
        self.assertEqual(total['cpu_seconds'], 4)
        self.assertEqual(total['disk_growth_bytes'], 8)
        self.assertEqual(total['active_wall_seconds'], 14)
        self.assertTrue(all(r['outcome'] == 'observed' for r in report['ledger']))

    def test_missing_measurement_kinds_are_unknown_in_totals_and_groups(self):
        self.assertIsNone(build_report(self.root)['history']['current']['totals']['api_calls'])
        self.append(self.script('script-only', 0, 1))
        report = build_report(self.root)
        group = report['history']['current']
        for totals in (group['totals'], group['by_actor']['human-or-unknown'],
                       group['by_outcome']['observed']):
            for key in ('api_calls', *TOKENS):
                self.assertIsNone(totals[key], key)
        self.append(self.llm())
        group = build_report(self.root)['history']['current']
        for totals in (group['by_actor']['builder'], group['by_outcome']['unknown']):
            for key in ('cpu_seconds', 'disk_growth_bytes', 'observed_disk_delta_sum',
                        'download_bytes', 'backup_bytes', 'active_wall_seconds'):
                self.assertIsNone(totals[key], key)
        self.assertEqual(group['totals']['download_bytes'], 0)
        self.assertEqual(group['totals']['api_calls'], 1)

    def test_llm_only_totals_and_unmeasured_disk_are_unknown(self):
        self.append(self.llm())
        total = build_report(self.root)['history']['current']['totals']
        self.assertIsNone(total['cpu_seconds'])
        self.assertIsNone(total['disk_growth_bytes'])
        row = self.script('unknown-disk', 0, 1)
        row['disk_bytes'] = {'registry': None}
        self.append(row)
        total = build_report(self.root)['history']['current']['totals']
        self.assertEqual(total['cpu_seconds'], 2)
        self.assertIsNone(total['disk_growth_bytes'])
        self.assertIsNone(total['observed_disk_delta_sum'])

    def test_invalid_utf8_is_warned_and_valid_rows_survive(self):
        path = self.root / 'steplog/world.jsonl'
        path.parent.mkdir()
        path.write_bytes(b'\xff\n' + json.dumps(self.script('valid', 0, 1)).encode() + b'\n')
        report = build_report(self.root)
        self.assertEqual([r['run_id'] for r in report['ledger']], ['valid'])
        self.assertEqual(len(report['warnings']), 1)
        self.assertLess(len(report['warnings'][0]), 300)

    def test_non_string_timestamps_warn_without_breaking_annotation_order(self):
        self.append(self.script('normal', 0, 1))
        for i, value in enumerate((None, 12, [], {})):
            row = self.script(f'invalid-{i}', 0, 1)
            row.update(time=value, finished=value)
            self.append(row)
        report = build_report(self.root)
        self.assertEqual(len(report['ledger']), 5)
        self.assertEqual(len(report['warnings']), 4)
        self.assertTrue(all(len(warning) < 300 for warning in report['warnings']))
        self.assertEqual(report['history']['current']['totals']['active_intervals_missing'], 4)

    def test_current_and_rolled_audit_detail_files_are_excluded(self):
        self.append(self.script('brief', 0, 1))
        for suffix in ('.llm.jsonl', '.llm.reset-1.jsonl', '.llm.reset-27.jsonl', '.reset-9.llm.jsonl'):
            detail = self.root / 'steplog' / ('world' + suffix)
            detail.write_text(json.dumps(self.llm()) + '\n')
        report = build_report(self.root)
        self.assertEqual([r['run_id'] for r in report['ledger']], ['brief'])
        self.assertEqual(report['warnings'], [])

    def test_returning_cli_logs_nonzero_and_preserves_output(self):
        out, err = io.StringIO(), io.StringIO()
        def fail():
            print('ordinary output')
            print('ordinary diagnostic', file=sys.stderr)
            return 3
        with redirect_stdout(out), redirect_stderr(err):
            result = step_log.run_cli('fixture.py', fail, [], root=self.root)
        self.assertEqual(result, 3)
        row = json.loads((self.root / 'steplog/world.jsonl').read_text())
        self.assertEqual(row['exit_status'], 3)
        self.assertEqual(out.getvalue(), 'ordinary output\n')
        self.assertEqual(err.getvalue(), 'ordinary diagnostic\n')
        self.assertEqual(build_report(self.root)['ledger'][0]['outcome'], 'failed')

    def test_converted_wrappers_preserve_exit_argv_and_import_is_quiet(self):
        for name in ('roof_lint', 'site_status', 'site_recover', 'feature_build', 'road_labels'):
            path = TOOL_ROOT / 'scripts' / f'{name}.py'
            spec = importlib.util.spec_from_file_location('cli_fixture_' + name, path)
            mod = importlib.util.module_from_spec(spec)
            with mock.patch.object(step_log, 'script_run') as run:
                spec.loader.exec_module(mod)
                run.assert_not_called()
            def activated():
                sys.argv = [str(path), '--fixture']
                return self.root
            with mock.patch('script_env.prepend_world_activation', side_effect=activated), \
                 mock.patch.object(mod.runpy, 'run_path', side_effect=SystemExit(4)), \
                 mock.patch.object(sys, 'argv', [str(path), '--world', 'synthetic', '--fixture']):
                with self.assertRaises(SystemExit) as raised:
                    mod.main()
            self.assertEqual(raised.exception.code, 4)
        rows = [json.loads(s) for s in (self.root / 'steplog/world.jsonl').read_text().splitlines()]
        self.assertEqual(len(rows), 5)
        self.assertTrue(all(r['exit_status'] == 4 for r in rows))
        self.assertTrue(all(r['argv'] == ['--world', 'synthetic', '--fixture'] for r in rows))

    def test_registry_and_marker_main_return_failures_inside_boundary(self):
        for name, argv in [('cell_registry', ['--world', 'synthetic', 'status']),
                           ('cell_marker', ['--world', 'synthetic', '--status'])]:
            spec = importlib.util.spec_from_file_location('cli_fixture_' + name, TOOL_ROOT / 'scripts' / f'{name}.py')
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            with mock.patch.object(mod, 'activate_world_from_args', return_value=self.root), \
                 mock.patch.object(mod, '_dispatch', return_value=2), \
                 mock.patch.object(sys, 'argv', [str(mod.__file__), *argv]):
                self.assertEqual(mod.main(), 2)
        rows = [json.loads(s) for s in (self.root / 'steplog/world.jsonl').read_text().splitlines()]
        self.assertEqual([r['exit_status'] for r in rows], [2, 2])

    def test_patrol_and_provider_shim_preserve_failures_without_live_calls(self):
        import runpy
        import script_env
        import world_provider
        path = TOOL_ROOT / 'scripts/site_patrol.py'
        spec = importlib.util.spec_from_file_location('cli_patrol_fixture', path)
        mod = importlib.util.module_from_spec(spec)
        with mock.patch.object(step_log, 'script_run') as run:
            spec.loader.exec_module(mod)
            run.assert_not_called()
        with mock.patch.object(script_env, 'prepend_world_activation', return_value=self.root), \
             mock.patch.object(mod, '_dispatch', side_effect=SystemExit(5)), \
             mock.patch.object(sys, 'argv', [str(path), '--world', 'synthetic', 'sweep']):
            with self.assertRaises(SystemExit):
                mod.main()
        path = TOOL_ROOT / 'shims/aerial_mosaic.py'
        provider = mock.Mock()
        provider.main.side_effect = SystemExit(6)
        with mock.patch.object(script_env, 'prepend_world_activation', return_value=self.root), \
             mock.patch.object(world_provider, 'load_world_provider', return_value=provider), \
             mock.patch('aerial_mosaic_guard.guard_provider', side_effect=lambda module: module), \
             mock.patch.object(sys, 'argv', [str(path), '--world', 'synthetic', '--fixture']):
            with self.assertRaises(SystemExit):
                runpy.run_path(str(path), run_name='__main__')
        rows = [json.loads(s) for s in (self.root / 'steplog/world.jsonl').read_text().splitlines()]
        self.assertEqual([r['exit_status'] for r in rows], [5, 6])
        self.assertEqual(rows[0]['subcommand'], 'sweep')

    def test_route_and_subcommand_skip_option_values(self):
        self.assertEqual(step_log.route_args('roof_lint.py', ['--world', 'fixture', 'house', '--live'])['feature'], 'house')
        self.assertIsNone(step_log.route_args('roof_lint.py', ['--world', 'fixture', 'house', 'barn'])['feature'])
        self.assertEqual(step_log._subcommand('cell_registry.py', ['--world', 'check', '--feature', 'status', 'prepare']), 'prepare')
        self.assertIsNone(step_log._subcommand('roof_lint.py', ['--world', 'fixture', 'status']))
        self.assertEqual(step_log.route_args('cell_marker.py', ['--world', 'fixture', '--raise', '1,-2'])['cell'], '1,-2')
        argv = ['--world', 'fixture', '--cell', '1,2', '--cell=3,4']
        route = step_log.route_args('road_labels.py', argv)
        self.assertEqual(route, dict(feature=None, layer='label', cell=None))
        self.assertEqual(step_log.log_path(self.root, **route), self.root / 'steplog/world.jsonl')
        self.assertEqual(step_log.route_args('road_labels.py', [*argv, '--feature', 'house'])['feature'], 'house')
        same = step_log.route_args('road_labels.py', ['--cell', '1,2', '--cell=1,2'])
        self.assertEqual(same['cell'], '1,2')

    def test_route_distinguishes_targets_from_exclusions_and_multiple_cells(self):
        cases = [
            ('cell_registry.py', ['next', '--exclude-cell', '5,5'], None),
            ('cell_registry.py', ['reconcile', '1,2', '3,4'], None),
            ('cell_registry.py', ['reconcile', '1,2', '1,2'], '1,2'),
            ('cell_registry.py', ['reconcile', '--world', 'fixture', '1,-2'], '1,-2'),
            ('cell_registry.py', ['next', '--exclude-cell=5,5'], None),
            ('cell_registry.py', ['next', '--cell', '1,2', '--exclude-cell', '5,5'], '1,2'),
            ('cell_registry.py', ['reconcile'], None),
            ('cell_registry.py', ['reconcile', '--fix', '-1,-2'], '-1,-2'),
            ('cell_registry.py', ['--world', 'fixture', 'reconcile', '--', '1,2'], '1,2'),
            ('cell_registry.py', ['--world', 'fixture', 'reconcile', '--', '1,2', '3,4'], None),
            ('cell_registry.py', ['--world', 'fixture', 'reconcile', '--', '1,2', '1,2'], '1,2'),
            ('cell_registry.py', ['note', '1,2', '--body', '5,5'], '1,2'),
            ('cell_registry.py', ['hold', 'set', '1,2', '--reason', '5,5'], '1,2'),
            ('cell_registry.py', ['status', '--cell', '1,2', '--cell=3,4'], None),
            ('road_labels.py', ['--cell', '01,-02', '--cell=1,-2'], '1,-2'),
            ('cell_marker.py', ['--clear', '-1,-2'], '-1,-2'),
            ('fixture.py', ['--bounds', '5,5'], None),
        ]
        for script, argv, cell in cases:
            with self.subTest(script=script, argv=argv):
                self.assertEqual(step_log.route_args(script, argv)['cell'], cell)

    def test_report_cli_requires_world_and_writes_nothing(self):
        spec = importlib.util.spec_from_file_location('report_cli_fixture', TOOL_ROOT / 'scripts/step_log_report.py')
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as raised:
            mod.main([])
        self.assertEqual(raised.exception.code, 2)
        for format_name in ('json', 'markdown'):
            out = io.StringIO()
            with mock.patch.object(mod, 'activate_world_from_args', return_value=self.root), redirect_stdout(out):
                self.assertEqual(mod.main(['--world', 'synthetic', '--format', format_name]), 0)
            self.assertTrue(out.getvalue())
        self.assertFalse((self.root / 'steplog').exists())


if __name__ == '__main__':
    unittest.main()
