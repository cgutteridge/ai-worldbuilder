"""Synthetic coverage for opt-in local engineering-run measurements."""
from __future__ import annotations

import contextlib
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import run_metrics as metrics
import run_tests


class RunMetricsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.path = self.root / 'run.jsonl'
        self.env = mock.patch.dict(os.environ, {metrics.METRICS_ENV: str(self.path),
                                              run_tests.PARENT_HOLDS_LOCK_ENV: '0'})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.addCleanup(self.tmp.cleanup)

    def report(self):
        return metrics.summarize(metrics.read_rows(self.path))

    def test_disabled_measurement_creates_no_file(self):
        with mock.patch.dict(os.environ, {metrics.METRICS_ENV: ''}):
            with metrics.measure('suite', scope='full') as state:
                state['exit_code'] = 0
        self.assertFalse(self.path.exists())

    def test_runner_counts_actual_suites_and_suppresses_nested_measurements(self):
        def failure(_suite):
            self.assertNotIn(metrics.METRICS_ENV, os.environ)
            # Internal fixture invocations must not inflate the outer ledger.
            with metrics.measure('suite', scope='full'):
                pass
            return 1

        with mock.patch.object(run_tests, 'full_suite_lock_path', return_value=self.root / 'suite.lock'), \
                mock.patch.object(run_tests, 'load_suite', return_value=unittest.TestSuite()), \
                mock.patch.object(run_tests, '_run_suite', side_effect=failure):
            self.assertEqual(run_tests.main(['--wait']), 1)
            self.assertEqual(run_tests.main(['--only', 'test_run_metrics']), 1)
            self.assertEqual(run_tests.main(['--parent-holds-lock']), 1)
        result = self.report()
        self.assertEqual(result['full_suites']['started'], 2)
        self.assertEqual(result['full_suites']['failed'], 2)
        self.assertEqual(result['focused_suites']['started'], 1)
        self.assertEqual(result['lock_waits']['started'], 1)
        self.assertEqual(result['lock_waits']['outcomes'], {'acquired': 1})
        self.assertGreaterEqual(result['lock_waits']['elapsed_seconds'], 0)
        self.assertIsNone(result['tokens'])

    def test_lock_timeout_records_wait_without_starting_a_suite(self):
        with mock.patch.object(run_tests, 'full_suite_lock_path', return_value=self.root / 'suite.lock'):
            with mock.patch.dict(os.environ, {metrics.METRICS_ENV: ''}):
                with run_tests.full_suite_lock(self.root):
                    with mock.patch.dict(os.environ, {metrics.METRICS_ENV: str(self.path)}), \
                            contextlib.redirect_stderr(io.StringIO()), \
                            mock.patch.object(run_tests, '_run_suite') as run:
                        self.assertEqual(run_tests.main(['--wait', '--timeout', '0.02']), 2)
                        run.assert_not_called()
        result = self.report()
        self.assertEqual(result['full_suites']['started'], 0)
        self.assertEqual(result['lock_waits']['outcomes'], {'timeout': 1})
        self.assertEqual(result['lock_waits']['failed'], 1)
        self.assertGreater(result['lock_waits']['elapsed_seconds'], 0)

    def test_missing_tokens_stay_unknown_and_latest_actor_report_replaces_old(self):
        for role, actor, tokens in [('coordinator', 'root', '10'), ('worker', 'worker1', '20')]:
            self.assertEqual(metrics.main(['record', '--role', role, '--actor', actor,
                                           '--tokens', tokens, '--elapsed-seconds', '5']), 0)
        metrics.main(['record', '--role', 'reviewer', '--actor', 'review1'])
        partial = self.report()
        self.assertIsNone(partial['tokens'])
        self.assertEqual(partial['known_token_subtotal'], 30)
        self.assertEqual(partial['unknown_token_reports'], 1)
        self.assertIsNone(partial['roles']['reviewer']['elapsed_seconds'])
        metrics.main(['record', '--role', 'reviewer', '--actor', 'review1', '--tokens', '7'])
        complete = self.report()
        self.assertEqual(complete['tokens'], 37)
        self.assertEqual(complete['roles']['reviewer']['reports'], 1)
        self.assertEqual(complete['unknown_token_reports'], 0)
        self.assertIn('inclusive', complete['coverage'])

    def test_incomplete_span_does_not_report_zero_duration(self):
        metrics.emit({'event': 'start', 'kind': 'suite', 'scope': 'full', 'id': 'killed'})
        result = self.report()
        self.assertEqual(result['full_suites']['incomplete'], 1)
        self.assertIsNone(result['full_suites']['elapsed_seconds'])
        self.assertIsNone(result['tokens'])
        self.assertEqual(result['missing_roles'], list(metrics.ROLES))

    def test_optional_writer_failure_preserves_original_exception(self):
        blocked = self.root / 'blocked'
        blocked.write_text('not a directory')
        bad = blocked / 'run.jsonl'
        with mock.patch.dict(os.environ, {metrics.METRICS_ENV: str(bad)}), \
                contextlib.redirect_stderr(io.StringIO()) as err:
            with self.assertRaisesRegex(RuntimeError, 'original failure'):
                with metrics.measure('suite', scope='full'):
                    raise RuntimeError('original failure')
            self.assertIn('measurement unavailable', err.getvalue())
            self.assertEqual(metrics.main(['record', '--role', 'worker', '--actor', 'w']), 1)

    def test_unresolvable_optional_path_still_runs_tests_and_preserves_failure(self):
        bad = str(self.root / 'unresolvable-user-path')
        expand = Path.expanduser

        def resolve(path):
            if str(path) == bad:
                raise RuntimeError('Could not determine home directory')
            return expand(path)

        with mock.patch.dict(os.environ, {metrics.METRICS_ENV: bad}), \
                mock.patch.object(Path, 'expanduser', resolve), \
                mock.patch.object(run_tests, 'load_suite', return_value=unittest.TestSuite()), \
                mock.patch.object(run_tests, '_run_suite', return_value=1) as run, \
                contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(run_tests.main(['--only', 'test_run_metrics']), 1)
            run.assert_called_once()
            self.assertIn('measurement unavailable', err.getvalue())

    def test_malformed_ledger_is_rejected_with_line_number(self):
        self.path.write_text('{bad json}\n')
        with self.assertRaisesRegex(ValueError, ':1: invalid measurement row'):
            metrics.read_rows(self.path)

    def test_concurrent_appends_keep_every_complete_json_record(self):
        program = (
            'import sys; sys.path.insert(0, sys.argv[1]); import run_metrics as m\n'
            'for i in range(8):\n'
            ' m.emit({"event":"role","role":"worker","actor":sys.argv[3]+str(i),'
            '"tokens":None,"elapsed_seconds":None}, path=sys.argv[2])\n'
        )
        processes = [subprocess.Popen(
            [sys.executable, '-c', program, str(Path(metrics.__file__).parent), str(self.path), str(i)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for i in range(3)]
        try:
            for process in processes:
                stdout, stderr = process.communicate(timeout=15)
                self.assertEqual(process.returncode, 0, stdout + stderr)
        finally:
            for process in processes:
                if process.poll() is None:
                    process.kill()
                    process.communicate()
        self.assertEqual(len(metrics.read_rows(self.path)), 24)
        self.assertEqual(self.report()['roles']['worker']['reports'], 24)


if __name__ == '__main__':
    unittest.main()
