"""Recovery profiling exercises production logic with isolated journals and no live fallback."""
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import profile_recovery
import site_kit
import site_recover


class TestRecoveryProfile(unittest.TestCase):
    def test_all_paths_are_isolated_and_record_cpu_io_and_ownership(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(site_recover, '_flush', side_effect=AssertionError('live flush')), \
                mock.patch.object(site_kit, 'live_blocks', side_effect=AssertionError('live blocks')):
            output = Path(tmp) / 'profile'
            summary = profile_recovery.profile_recovery(output, history=4, cells=2, history_blocks=4,
                                                       plan_blocks=16, metadata_bytes=8, notes=2)
            self.assertEqual([row['action'] for row in summary['scenarios']],
                             ['none', 'would-applied', 'rolled-back'])
            for row in summary['scenarios']:
                root = output / row['scenario']
                self.assertTrue((root / 'recovery.prof').stat().st_size)
                events = [json.loads(line) for line in (root / 'stages.jsonl').read_text().splitlines()]
                stages = {event['stage'] for event in events}
                self.assertIn('entries', stages)
                self.assertIn('recover', stages)
                if row['scenario'] == 'no-inflight':
                    self.assertNotIn('flush', stages)
                    self.assertNotIn('readback', stages)
                else:
                    self.assertTrue({'flush', 'readback', 'ownership', 'ticket'} <= stages)
                if row['scenario'] == 'interrupted-redo':
                    self.assertTrue({'restore-apply', 'restore-before-undo'} <= stages)
                for event in events:
                    if event['event'] == 'finish':
                        self.assertGreaterEqual(event['wall_s'], 0)
                        self.assertGreaterEqual(event['cpu_s'], 0)
            # A mistaken output destination cannot overwrite an existing journal.
            before = (output / 'fixture/registry/journal.jsonl').read_bytes()
            with self.assertRaises(FileExistsError):
                profile_recovery.profile_recovery(output)
            self.assertEqual((output / 'fixture/registry/journal.jsonl').read_bytes(), before)

    def test_latency_threshold_can_signal_the_reported_slow_symptom(self):
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(profile_recovery.main(['--output', str(Path(tmp) / 'red'),
                                                   '--history', '1', '--cells', '1',
                                                   '--history-blocks', '1', '--plan-blocks', '1',
                                                   '--metadata-bytes', '0', '--notes', '0', '--slow-seconds', '0.000000001']), 1)


class TestTimingStages(unittest.TestCase):
    def test_cli_keeps_stdout_and_appends_timing_records(self):
        def recover(cell, **kwargs):
            self.assertEqual(cell, (0, 0))
            self.assertFalse(kwargs['apply'])
            with site_recover.timing_stage('ticket', kwargs['observe']):
                pass
            return {'cell': [0, 0], 'action': 'none', 'detail': ['fixture']}

        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / 'timings.jsonl'
            output.write_text('{}\n')
            stdout = io.StringIO()
            with mock.patch.object(site_recover, 'recover', side_effect=recover), \
                    contextlib.redirect_stdout(stdout):
                self.assertEqual(site_recover.main(['recover', '0,0', '--timings', str(output)]), 0)
            self.assertEqual(stdout.getvalue(), '0,0: none\n  fixture\n')
            events = [json.loads(line) for line in output.read_text().splitlines()]
            self.assertEqual(events[0], {})
            self.assertEqual([row['stage'] for row in events[1:]],
                             ['recover', 'ticket', 'ticket', 'recover'])

    def test_failed_stage_keeps_start_and_wall_cpu_finish(self):
        events = []
        with mock.patch.object(site_recover.time, 'perf_counter', side_effect=[2., 9.]), \
                mock.patch.object(site_recover.time, 'process_time', side_effect=[1., 1.5]):
            with self.assertRaisesRegex(OSError, 'fixture'):
                with site_recover.timing_stage('flush', events.append):
                    raise OSError('fixture')
        self.assertEqual([row['event'] for row in events], ['start', 'finish'])
        self.assertEqual(events[-1], {'stage': 'flush', 'event': 'finish', 'outcome': 'failed',
                                     'wall_s': 7., 'cpu_s': .5})

    def test_disabled_timing_does_not_read_clocks(self):
        with mock.patch.object(site_recover.time, 'perf_counter', side_effect=AssertionError('clock')):
            with site_recover.timing_stage('disabled'):
                pass
