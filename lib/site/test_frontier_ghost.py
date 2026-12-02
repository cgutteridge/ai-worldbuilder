"""Explicit frontier generation is previewed, bounded and independently logged (#527)."""
from contextlib import redirect_stdout, redirect_stderr
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import numpy as np

from block_store import MemoryBlocks
from cell_journal import Build, CellRegistry
import frontier_ghost as G
from journal_testkit import LiveApplyCase
from site_kit import Plan


class FrontierTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.blocks = MemoryBlocks(default='minecraft:air')
        self.planner = mock.Mock(side_effect=lambda c, layer: {(c[0]*4, 1, c[1]*4): 'minecraft:stone'})
        self.reg = CellRegistry(self.root, self.blocks, self.planner, cell_size=4, ring=1)
        self.writer = lambda w: self.blocks.write_many(w.cells)
        self.reg.change(Build('pair', 'feature', {(1, 3, 1): 'minecraft:bricks',
                                                 (5, 3, 1): 'minecraft:bricks'}), self.writer)
        # Feature receipts plan follow-ups; preview must make no additional plans.
        self.planner.reset_mock()

    def preview(self, **kwargs):
        return G.preview_frontier(self.reg, heights_fn=lambda *args: {'ground_y': np.full((4, 4), 2)}, **kwargs)

    def test_preview_lists_two_cell_frontier_without_voxel_planning_or_journal_writes(self):
        before = self.reg.journal_path.read_bytes()
        preview = self.preview()
        self.assertEqual([tuple(r['cell']) for r in preview['cells']], list(self.reg.pending_ghost_cells()))
        self.assertEqual(preview['cell_count'], 12)
        self.assertEqual(preview['estimated_blocks'], 12*4*4*2)
        self.planner.assert_not_called()
        self.assertEqual(before, self.reg.journal_path.read_bytes())
        self.assertIn('--max-cells 12', preview['command'])

    def test_replay_command_preserves_selected_cells(self):
        preview = self.preview(cells=[(-1, -1)])
        self.assertEqual(preview['cell_count'], 1)
        self.assertIn('--cell=-1,-1', preview['command'])
        empty = self.preview(cells=[(50, 50)])
        self.assertIsNone(empty['command'])
        self.assertNotIn('Run under', G.format_preview(empty))

    def test_standalone_preview_matches_execution_ring_and_cell_scope_without_writes(self):
        cases = [
            (None, [], 2, 30),
            ('0', [], 0, 2),
            ('1', [], 1, 12),
            ('3', [], 3, 56),
            (None, ['--cell=-2,-2', '--cell=50,50'], 2, 1),
            ('1', ['--cell=-3,-3'], 1, 0),
            ('3', ['--cell=-3,-3', '--cell=3,3', '--cell=50,50'], 3, 2),
        ]
        before = {p.relative_to(self.root): p.read_bytes()
                  for p in self.root.rglob('*') if p.is_file()}

        def session(**kwargs):
            return CellRegistry(self.root, self.blocks, kwargs['ghosts'],
                                cell_size=4, ring=kwargs['ring']), self.writer

        for ring_env, scope, expected_ring, expected_count in cases:
            with self.subTest(ring=ring_env, scope=scope), \
                    mock.patch.dict(os.environ, {'AI_WORLDBUILDER_REGISTRY_ROOT': str(self.root),
                                                 'SITE_OWNER': 'synthetic-test'}), \
                    mock.patch('cellmath.cell_size', return_value=4), \
                    mock.patch('lidar_provider.default_heights',
                               return_value={'ground_y': np.full((4, 4), 2)}), \
                    mock.patch('lidar_ghost.ghost_planner', return_value=self.planner) as planner, \
                    mock.patch('site_kit.live_session', side_effect=session) as live_session, \
                    mock.patch.object(G, 'apply_frontier', return_value=[]) as apply:
                os.environ.pop('LIDAR_GHOST_RING', None)
                if ring_env is not None:
                    os.environ['LIDAR_GHOST_RING'] = ring_env
                output = io.StringIO()
                with redirect_stdout(output):
                    self.assertEqual(G.main(['preview', *scope]), 0)
                preview = json.loads(output.getvalue())
                self.assertEqual(preview['cell_count'], expected_count)
                planner.assert_not_called()
                live_session.assert_not_called()
                apply.assert_not_called()
                self.planner.assert_not_called()
                self.assertEqual(before, {p.relative_to(self.root): p.read_bytes()
                                          for p in self.root.rglob('*') if p.is_file()})
                with redirect_stdout(io.StringIO()):
                    self.assertEqual(G.main(['apply', '--max-cells=100', *scope]), 0)
                self.assertEqual(live_session.call_args.kwargs['ring'], expected_ring)
                self.assertEqual(preview, apply.call_args.args[2])
                if scope:
                    selected = {tuple(map(int, arg.split('=')[1].split(','))) for arg in scope}
                    self.assertLessEqual({tuple(row['cell']) for row in preview['cells']}, selected)

    def test_missing_local_lidar_keeps_unknown_estimate_and_still_names_cells(self):
        with mock.patch('lidar_provider.default_heights', side_effect=LookupError('not cached')):
            preview = G.preview_frontier(self.reg)
        self.assertIsNone(preview['estimated_blocks'])
        self.assertEqual(preview['unknown_cells'], 12)
        self.assertIn('12 cells unknown', G.format_preview(preview))
        self.planner.assert_not_called()

    def test_explicit_apply_has_bound_before_any_writes_and_only_fills_snapshot(self):
        preview = self.preview()
        before = self.reg.journal_path.read_bytes()
        with self.assertRaisesRegex(SystemExit, 'limit is 4'):
            G.apply_frontier(self.reg, self.writer, preview)
        self.planner.assert_not_called()
        self.assertEqual(before, self.reg.journal_path.read_bytes())
        scoped = self.preview(cells=[(-1, -1), (2, 1)])
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            result = G.apply_frontier(self.reg, self.writer, scoped)
        self.assertEqual(len(result), 2)
        self.assertTrue(all(r['statuses'] == ['landed'] for r in result))
        self.assertEqual(len(self.reg.pending_ghost_cells()), 10)
        from step_log_report import build_report, markdown_report
        report = build_report(self.root)
        rows = [r for r in report['ledger'] if r.get('extra_work') == 'frontier ghost ground']
        self.assertEqual(len(rows), 2)
        self.assertEqual(len({r['run_id'] for r in rows}), 2)
        self.assertTrue(all(r.get('action') == 'frontier-ghost' for r in rows))
        self.assertTrue((self.root / 'steplog' / 'cell' / '-1,-1.jsonl').is_file())
        self.assertTrue((self.root / 'steplog' / 'cell' / '2,1.jsonl').is_file())
        markdown = markdown_report(report)
        self.assertIn('## Extra work: frontier ghost ground', markdown)
        self.assertIn(rows[0]['run_id'], markdown)

    def test_missing_lidar_apply_stops_and_records_failed_step(self):
        self.planner.return_value = None
        self.planner.side_effect = None
        scoped = self.preview(cells=[(-1, -1)])
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            with self.assertRaisesRegex(SystemExit, 'stopped'):
                G.apply_frontier(self.reg, self.writer, scoped)
        from step_log_report import build_report
        row = build_report(self.root)['ledger'][0]
        self.assertEqual(row['exit_status'], 1)


class ApplyDefaultTest(LiveApplyCase):
    def test_normal_two_cell_apply_reports_extra_work_without_running_it(self):
        plan = Plan('two_cells')
        plan.set(1, 3, 1, 'bricks')
        plan.set(129, 3, 1, 'bricks')
        from cell_journal import CellRegistry
        with redirect_stdout(io.StringIO()), \
                mock.patch('lidar_provider.default_heights', side_effect=LookupError('not cached')), \
                mock.patch.object(CellRegistry, 'ensure', side_effect=AssertionError('implicit ghost write')):
            result = self.run_apply(plan)
        self.assertGreater(result['pending_frontier_ghosts']['cell_count'], 0)
        self.assertEqual(len(self.entries()), 1)
        self.assertFalse(any(e.pass_ == 'ghost-ground' for e in self.entries()))
