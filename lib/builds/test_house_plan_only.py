"""Plan inspection uses synthetic footprints, block reads and journal entries only."""
from contextlib import ExitStack, redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import house_build as H
from build_ownership import preserve_real_owners
from feature_build_fixtures import _StoneWorld
from journal_testkit import JournalWorld
from site_kit import Plan


class PlanOnlyTest(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.world = self.stack.enter_context(JournalWorld())
        self.temp = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.path = self.temp / 'house.json'
        self.path.write_text(json.dumps({
            'name': 'new_house', 'ways': {'99': 'A'}, 'roofs': {'A': 'brick'},
            'groups': [{'nos': ['A'], 'front': 'S'}], 'floor_min': 50}))
        cells = {(x, z) for x in range(10, 17) for z in range(20, 27)}
        index = mock.Mock()
        index.cells.return_value = dict.fromkeys(cells, 0)
        index.buildings = [(None, {'osm_way_id': 99})]
        self.stack.enter_context(mock.patch.object(H.osm_footprints, 'OSMIndex', return_value=index))
        self.stack.enter_context(mock.patch.object(H.osm_footprints, 'guard', return_value={'outside': {}}))
        self.stack.enter_context(mock.patch.object(H, 'fresh_planning_world', return_value=_StoneWorld()))
        self.stack.enter_context(mock.patch('floor_reference.floor_reference', return_value=50))
        self.stack.enter_context(mock.patch('floor_reference.outside_ground',
                                          side_effect=lambda ps, *args: dict.fromkeys(ps, 49)))
        self.stack.enter_context(mock.patch('site_kit.OUT', self.temp))
        self.apply = self.stack.enter_context(mock.patch.object(H, 'apply'))
        self.preview = self.stack.enter_context(mock.patch.object(H, 'preview'))
        self.out = self.stack.enter_context(redirect_stdout(io.StringIO()))

    def test_plan_only_builds_summary_without_apply_preview_or_journal_change(self):
        self.world.build('elsewhere', 'feature', {(200, 50, 200): 'minecraft:stone'})
        before = self.world.reg.journal_path.read_bytes()
        plan = H.run(self.path, plan_only=True)
        self.assertTrue(plan.cells)
        self.assertIn('new_house', self.out.getvalue())
        self.apply.assert_not_called()
        self.preview.assert_not_called()
        self.assertEqual(before, self.world.reg.journal_path.read_bytes())
        self.assertFalse(list(self.temp.glob('*.png')))

    def test_compact_windows_has_one_count_line_and_preserves_plan(self):
        normal = H.run(self.path, plan_only=True)
        self.assertIn('A face ', self.out.getvalue())
        self.out.seek(0)
        self.out.truncate()
        compact = H.run(self.path, plan_only=True, compact_windows=True)
        output = self.out.getvalue()
        self.assertEqual(normal.cells, compact.cells)
        self.assertNotIn('A face ', output)
        lines = [line for line in output.splitlines() if line.startswith('windows:')]
        self.assertEqual(len(lines), 1)
        self.assertIn('face candidates', lines[0])
        self.assertIn('panes=', lines[0])

    def break_frames(self):
        windows = H.Build.windows
        def unframed(builder, k, house):
            windows(builder, k, house)
            builder.p.set(100, 51, 100, 'oak_door[facing=south,half=lower]')
            builder.p.set(100, 52, 100, 'oak_door[facing=south,half=upper]')
        return mock.patch.object(H.Build, 'windows', unframed)

    def test_door_refusal_prints_every_piece_and_explicit_plan_only_flag_continues(self):
        with self.break_frames():
            with self.assertRaisesRegex(SystemExit, '5 door frame piece'):
                H.run(self.path, plan_only=True)
            output = self.out.getvalue()
            self.assertEqual(output.count('door frame missing:'), 5)
            self.assertIn('lintel at 100,53,100', output)
            self.out.seek(0)
            self.out.truncate()
            plan = H.run(self.path, plan_only=True, allow_missing_door_frames=True)
        self.assertIn((100, 51, 100), plan.cells)
        self.assertIn('continuing for plan-only inspection', self.out.getvalue())
        self.assertFalse(getattr(plan, 'allow_unframed_doors', False))
        self.apply.assert_not_called()
        self.preview.assert_not_called()

    def test_door_inspection_flag_does_not_bypass_ownership_refusal(self):
        plan = H.run(self.path, plan_only=True)
        positions = [q for q, st in plan.cells.items() if st != 'minecraft:air' and q not in plan.keep][:5]
        self.assertEqual(len(positions), 5)
        self.world.build('earlier_house', 'feature', dict.fromkeys(positions, 'minecraft:gold_block'))
        before = self.world.reg.journal_path.read_bytes()
        with self.assertRaisesRegex(SystemExit, 'earlier_house: 5 cells'):
            H.run(self.path, plan_only=True, allow_missing_door_frames=True)
        self.assertEqual(before, self.world.reg.journal_path.read_bytes())
        self.apply.assert_not_called()

    def test_column_owners_include_same_state_authorized_and_preserved_positions(self):
        plan = Plan('new_house')
        for y in (50, 51, 52, 53):
            plan.set(10, y, 20, 'bricks')
        self.world.build('old_roof', 'feature', {(10, 50, 20): 'minecraft:stone'})
        self.world.build('same_state', 'feature', {(10, 51, 20): 'minecraft:bricks'})
        self.world.build('intentional', 'feature', {(10, 52, 20): 'minecraft:gold_block'})
        preserve_real_owners(plan, modifies=['intentional'])
        with mock.patch.object(H, 'build', return_value=plan):
            H.main([str(self.path), '--plan-only', '--column', '10,20', '--column=-2,-3'])
        output = self.out.getvalue()
        self.assertIn('y=50 planned=(preserved; omitted from plan); earlier owner=old_roof (minecraft:stone)', output)
        self.assertIn('y=51 planned=minecraft:bricks; earlier owner=same_state', output)
        self.assertIn('y=52 planned=minecraft:bricks; earlier owner=intentional', output)
        self.assertIn('y=53 planned=minecraft:bricks; earlier owner=none', output)
        self.assertIn('column -2,-3:\n  no planned or preserved cells', output)
        self.assertLess(output.index('y=50'), output.index('y=53'))
        self.apply.assert_not_called()
        self.preview.assert_not_called()

    def test_invalid_mode_combinations_and_columns_fail_before_planning(self):
        for flags in (['--plan-only', '--apply'], ['--allow-missing-door-frames'],
                      ['--apply', '--allow-missing-door-frames'], ['--column', '1'],
                      ['--column', '1,2,3'], ['--column', 'one,2']):
            with self.subTest(flags=flags), mock.patch.object(H, 'build') as build, \
                    redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                H.main([str(self.path), *flags])
            build.assert_not_called()
        for options in ({'plan_only': True, 'do_apply': True}, {'allow_missing_door_frames': True}):
            with self.subTest(options=options), self.assertRaises(SystemExit):
                H.run(self.path, **options)
        self.apply.assert_not_called()
