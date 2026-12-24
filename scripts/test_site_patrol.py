"""Per-cell patrol uses disposable journals and memory blocks, never a live world."""
from contextlib import redirect_stderr, redirect_stdout
import io
import json
import sys
import unittest
from unittest import mock

import cell_registry
from journal_testkit import JournalWorld
import site_patrol as patrol
import site_kit
import step_log


DOOR = 'minecraft:oak_door[facing=east,half=lower]'


class MemoryWorld:
    """Track the patrol's requested block reads over a temporary world's store."""

    def __init__(self, blocks):
        self.blocks = blocks
        self.requested = set()
        self.batches = []
        self.forgotten = []

    def block(self, x, y, z):
        self.requested.add((x, y, z))
        return self.blocks.read((x, y, z))

    def prefetch(self, positions):
        self.batches.append(set(positions))
        self.requested.update(positions)
        self.blocks.read_many(positions)

    def forget(self, positions):
        self.forgotten.append(set(positions))


class CellPatrolTests(unittest.TestCase):
    def setUp(self):
        self.jw = JournalWorld()
        self.jw.__enter__()
        self.addCleanup(self.jw.__exit__)
        # One owner spans the boundary. Only its target-cell door should be checked.
        self.jw.build('boundary', 'feature', {(127, 60, 10): DOOR, (130, 60, 10): DOOR})
        # An unowned live wall across the boundary must still inform the door check.
        self.jw.blocks.write_many({(128, 60, 10): 'minecraft:stone'})
        before = set(self.jw.reg.blob_dir.iterdir())
        self.jw.build('distant', 'feature', {(512, 60, 10): DOOR})
        # A per-cell run must not even open this unrelated owner's plan blob.
        for path in set(self.jw.reg.blob_dir.iterdir()) - before:
            path.unlink()
        self.reg = cell_registry.view_registry(self.jw.root)
        self.world = MemoryWorld(self.jw.blocks)

    def test_target_only_findings_with_boundary_context_and_no_world_enumeration(self):
        output = []
        with mock.patch.object(patrol, 'latest_cells', side_effect=AssertionError('world enumeration')), \
             mock.patch.object(self.reg, 'entries', side_effect=AssertionError('entry enumeration')), \
             mock.patch.object(self.reg, 'view', side_effect=AssertionError('cell enumeration')), \
             mock.patch.object(self.reg, 'owners', wraps=self.reg.owners) as owners:
            report = patrol.patrol_cell((0, 0), reg=self.reg, world=self.world, progress=output.append)
        owners.assert_called_once_with([(0, 0)], real_only=True)
        self.assertEqual(report['checked_positions'], 1)
        self.assertEqual(report['cell'], [0, 0])
        for kind in ('broken_bed_or_door', 'door_to_wall'):
            self.assertEqual([row['pos'] for row in report['found'][kind]], [[127, 60, 10]])
            self.assertEqual(report['found'][kind][0]['owner'], 'boundary')
        self.assertIn((128, 60, 10), self.world.requested)
        self.assertTrue(all(126 <= x <= 128 and 59 <= y <= 61 and 9 <= z <= 11
                            for x, y, z in self.world.requested))
        self.assertEqual(self.world.batches, self.world.forgotten)
        self.assertIn('loading cell owners', output[0])
        self.assertIn('findings are nonblocking', output[-1])

    def test_quick_batches_emit_no_progress_lines(self):
        self.jw.build('second', 'feature', {(10, 60, 10): DOOR})
        output = []
        with mock.patch.object(patrol, '_BATCH_SIZE', 1):
            patrol.patrol_cell((0, 0), reg=self.reg, world=self.world, progress=output.append)
        self.assertEqual(len(self.world.batches), 2)
        self.assertEqual(len(output), 3)
        self.assertIn('complete: 2 positions checked', output[-1])

    def test_slow_batches_emit_progress_and_empty_cell_reads_no_blocks(self):
        self.jw.build('second', 'feature', {(10, 60, 10): DOOR})
        output = []
        with mock.patch.object(patrol, '_BATCH_SIZE', 1), \
             mock.patch.object(patrol, '_PROGRESS_SECONDS', 0):
            report = patrol.patrol_cell((0, 0), reg=self.reg, world=self.world, progress=output.append)
        self.assertEqual(report['checked_positions'], 2)
        self.assertEqual(len(self.world.batches), 2)
        self.assertTrue(any('checked 1/2' in line for line in output))
        self.assertFalse(any('checked 2/2;' in line for line in output))
        empty = MemoryWorld(self.jw.blocks)
        report = patrol.patrol_cell((2, 2), reg=self.reg, world=empty, progress=output.append)
        self.assertEqual(report['checked_positions'], 0)
        self.assertFalse(empty.requested)

    def test_default_reader_uses_fresh_live_store_after_each_apply(self):
        with mock.patch.object(site_kit, 'resolve_region', return_value=self.jw.root / 'region'), \
             mock.patch('block_store.LiveBlocks.from_world_config', return_value=self.jw.blocks) as live:
            first = patrol.patrol_cell((0, 0), reg=self.reg, progress=lambda line: None)
            self.jw.blocks.write_many({(127, 61, 10): 'minecraft:oak_door[facing=east,half=upper]'})
            second = patrol.patrol_cell((0, 0), reg=self.reg, progress=lambda line: None)
        self.assertEqual(live.call_count, 2)
        self.assertTrue(first['found']['broken_bed_or_door'])
        self.assertFalse(second['found']['broken_bed_or_door'])

    def run_cli(self, *args):
        out, err = io.StringIO(), io.StringIO()

        def activate():
            # Exercise the real required-world parser, without selecting any real world.
            _, rest = patrol.script_env.take_world_arg()
            sys.argv = [sys.argv[0], *rest]
            return self.jw.root

        with mock.patch.object(sys, 'argv', ['site_patrol.py', '--world', 'fixture', *args]), \
             mock.patch.object(patrol.script_env, 'prepend_world_activation', side_effect=activate), \
             mock.patch.object(patrol, '_patrol_dir', return_value=self.jw.root / 'verification/site/patrol'), \
             mock.patch.object(patrol, 'World', return_value=self.world), \
             mock.patch.object(patrol, 'sweep', side_effect=AssertionError('world sweep')), \
             redirect_stdout(out), redirect_stderr(err):
            status = 0
            try:
                patrol.main()
            except SystemExit as exc:
                status = exc.code
        return status, out.getvalue(), err.getvalue()

    def test_cli_writes_report_prints_progress_and_logs_success_despite_findings(self):
        status, out, err = self.run_cli('--cell', '0,0')
        self.assertEqual((status, err), (0, ''))
        report_path, = (self.jw.root / 'verification/site/patrol').glob('*/report.json')
        report = json.loads(report_path.read_text())
        self.assertEqual(report['cell'], [0, 0])
        self.assertTrue(report['found']['broken_bed_or_door'])
        self.assertEqual(out.splitlines()[-1], f'patrol cell 0,0: 2 findings; report: {report_path}')
        path = step_log.log_path(self.jw.root, cell=(0, 0))
        rows = [json.loads(line) for line in path.read_text().splitlines()]
        self.assertEqual(rows[-1]['exit_status'], 0)
        self.assertEqual(rows[-1]['argv'], ['--world', 'fixture', '--cell', '0,0'])

    def test_cli_rejects_implicit_world_sweep_and_bad_input_with_logged_exit(self):
        for args in ((), ('--cell', 'bad'), ('views', '--cell', '0,0'), ('sweep', '--typo')):
            with self.subTest(args=args):
                status, out, err = self.run_cli(*args)
                self.assertEqual((status, out), (2, ''))
                self.assertIn('error:', err)
        rows = [json.loads(line) for path in (self.jw.root / 'steplog').rglob('*.jsonl')
                for line in path.read_text().splitlines()]
        self.assertEqual(len(rows), 4)
        self.assertTrue(all(row['exit_status'] == 2 for row in rows))

    def test_explicit_sweep_with_cell_and_negative_cell_remain_scoped(self):
        status, out, err = self.run_cli('sweep', '--cell', '0,0')
        self.assertEqual((status, err), (0, ''))
        self.assertIn('patrol cell 0,0: complete', out)
        status, out, err = self.run_cli('--cell=-1,-2')
        self.assertEqual((status, err), (0, ''))
        self.assertIn('patrol cell -1,-2: complete: 0 positions checked', out)
        self.assertIn('patrol cell -1,-2: 0 findings; report: ', out.splitlines()[-1])

    def test_world_is_required_before_any_patrol(self):
        with mock.patch.object(sys, 'argv', ['site_patrol.py', '--cell', '0,0']), \
             redirect_stderr(io.StringIO()), mock.patch.object(patrol, 'patrol_cell') as scan:
            with self.assertRaises(SystemExit) as caught:
                patrol.main()
        self.assertEqual(caught.exception.code, 2)
        scan.assert_not_called()

    def test_explicit_owner_sweep_and_views_interfaces_are_preserved(self):
        with mock.patch.object(sys, 'argv', ['site_patrol.py', 'sweep']), \
             mock.patch.object(patrol, 'sweep', return_value=({'floating': []}, {})) as sweep, \
             mock.patch.object(patrol, '_patrol_dir', return_value=self.jw.root / 'patrol'), \
             redirect_stdout(io.StringIO()):
            patrol._dispatch()
        sweep.assert_called_once_with()
        with mock.patch.object(sys, 'argv', ['site_patrol.py', 'views', '2', '7', '--midres']), \
             mock.patch.object(patrol, 'views', return_value=(self.jw.root, [])) as views, \
             redirect_stdout(io.StringIO()):
            patrol._dispatch()
        views.assert_called_once_with(2, 7, 2)


if __name__ == '__main__':
    unittest.main()
