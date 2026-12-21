"""Unit tests for scripts/cell_marker.py (no Minecraft)."""
import unittest
from unittest import mock

import cellmath
import cell_marker as cm


class TestCellMarker(unittest.TestCase):
    """Perimeter and naming helpers."""

    def test_marker_name_negative_tz(self):
        """Negative tz encodes as m prefix."""
        self.assertEqual(cm.marker_name(48, -44), 'cell_marker_48_m44')

    def test_marker_name_positive_tz(self):
        """Non-negative tz stays numeric."""
        self.assertEqual(cm.marker_name(48, 3), 'cell_marker_48_3')

    def test_perimeter_count(self):
        """A 128 edge cell ring has 4*128 - 4 columns (corners once)."""
        cols = cm.perimeter_columns(48, -44)
        self.assertEqual(len(cols), 508)
        x0, z0, x1, z1 = 48 * 128, -44 * 128, 49 * 128 - 1, -43 * 128 - 1
        for x, z in cols:
            on_edge = x in (x0, x1) or z in (z0, z1)
            self.assertTrue(on_edge, (x, z))

    def test_perimeter_corners(self):
        """All four corners of the cell appear on the ring."""
        cols = set(cm.perimeter_columns(48, -44))
        x0, z0, x1, z1 = 48 * 128, -44 * 128, 49 * 128 - 1, -43 * 128 - 1
        for corner in ((x0, z0), (x1, z0), (x1, z1), (x0, z1)):
            self.assertIn(corner, cols)

    def test_wool_hazard_tape_alternate(self):
        """Colours alternate every block along the closed ring."""
        self.assertEqual(cm.wool_along_perimeter(0), 'black_wool')
        self.assertEqual(cm.wool_along_perimeter(1), 'yellow_wool')
        self.assertEqual(cm.wool_along_perimeter(2), 'black_wool')
        ring = cm.perimeter_columns(48, -44)
        self.assertEqual(len({cm.wool_along_perimeter(i) for i in range(len(ring))}), 2)

    def test_is_air(self):
        """Only air variants are replaceable."""
        self.assertTrue(cm.is_air('minecraft:air'))
        self.assertFalse(cm.is_air('minecraft:stone'))

    def test_marker_y_band_legacy_bumps(self):
        """Legacy teardown scans HEIGHT_ABOVE through +LEGACY_BUMP_MAX."""
        ys = list(cm.marker_y_band(60))
        self.assertEqual(ys[0], 60 + cm.HEIGHT_ABOVE)
        self.assertEqual(len(ys), cm.LEGACY_BUMP_MAX + 1)

    def test_clear_positions_sweeps_orphan_corner_wool(self):
        """Perimeter wool outside the registry (legacy Y) is still cleared."""
        tx, tz = 48, -44
        x0, z0, _, _ = cellmath.bounds((tx, tz))
        base = 60
        y_ring = base + cm.HEIGHT_ABOVE
        y_legacy = y_ring + 2
        corner = (x0, y_legacy, z0)
        registry = {f'{x0},{y_ring},{z0}': 'black_wool'}

        class StubWorld:
            def ground(self, x, z):
                return base

            def block(self, x, y, z):
                if (x, y, z) == corner:
                    return 'minecraft:yellow_wool'
                key = f'{x},{y},{z}'
                return 'minecraft:black_wool' if key in registry else 'minecraft:air'

        found = cm._clear_positions(tx, tz, StubWorld(), registry)
        self.assertIn(corner, found)
        self.assertIn((x0, y_ring, z0), found)


class TestFocusFile(unittest.TestCase):
    """Journal focus guards (temp world, no Minecraft) — ticket #31, ADR 004."""

    def setUp(self):
        from journal_testkit import JournalWorld
        self.jw = JournalWorld()
        self.jw.__enter__()
        self.addCleanup(self.jw.__exit__)
        self._old = cm.CURRENT_FILE
        cm.CURRENT_FILE = self.jw.root / 'CURRENT-CELL.json'
        self.addCleanup(setattr, cm, 'CURRENT_FILE', self._old)

    def ring(self, tx, tz, block='minecraft:black_wool'):
        x0, z0 = tx * 128, tz * 128
        self.jw.build(cm.marker_name(tx, tz), 'other', {(x0, 90, z0): block}, modifies=(cm.marker_name(tx, tz),))

    def test_no_marker_means_no_focus(self):
        self.assertIsNone(cm.read_current())

    def test_write_and_release(self):
        cm.write_current((48, -46))
        self.assertEqual(cm.read_current(), (48, -46))
        self.assertFalse(cm.CURRENT_FILE.exists())
        cm.write_current(None)
        self.assertIsNone(cm.read_current())

    def test_raise_refused_when_other_cell_holds_focus(self):
        cm.write_current((48, -45))
        self.assertIn('--clear 48,-45', cm.check_can_raise((48, -46)))
        self.assertIsNone(cm.check_can_raise((48, -45)))

    def test_raise_refused_with_stray_recorded_ring(self):
        self.ring(47, -44)
        self.assertEqual(cm.registered_cells(), [(47, -44)])
        self.assertIn('47,-44', cm.check_can_raise((49, -45)))
        self.assertIsNone(cm.check_can_raise((47, -44)))

    def test_registry_parse_positive_tz_and_cleared_ring_is_gone(self):
        self.ring(3, 5)
        self.assertEqual(cm.registered_cells(), [(3, 5)])
        self.ring(3, 5, block='minecraft:air')                          # the clear plan
        self.assertEqual(cm.registered_cells(), [])

    def test_clear_of_stray_refused_without_flag(self):
        cm.write_current((48, -46))
        self.assertEqual(cm.cmd_clear(47, -44, True), 2)


class TestFocusGhosts(unittest.TestCase):
    """Raise/adopt calls lidar_ghost.on_cell_focus for neighbour placeholders."""

    def test_ensure_neighbour_ghosts_skips_when_no_ghosts(self):
        self.assertIsNone(cm.ensure_neighbour_ghosts((48, -44), dry=True, skip=True))

    def test_raise_defers_large_ghost_plans_to_explicit_frontier_command(self):
        preview = {'cells': [], 'cell_count': 0, 'estimated_blocks': 0,
                   'known_estimated_blocks': 0, 'unknown_cells': 0, 'command': None}
        with mock.patch('cell_registry.open_registry') as registry, \
                mock.patch('lidar_ghost.on_cell_focus') as apply_ghosts, \
                mock.patch('lidar_ghost.targets_for', return_value=[(48, -43)]), \
                mock.patch('frontier_ghost.preview_frontier', return_value=preview) as pending:
            cm.ensure_neighbour_ghosts((48, -44), dry=False, ring=1)
        apply_ghosts.assert_not_called()
        pending.assert_called_once_with(registry.return_value, cells=[(48, -43)])

    def test_live_dispatch_checks_lock_before_planning_or_any_mutation(self):
        for operation in ('raise_cell', 'clear_cell', 'stray_cell', 'adopt_cell'):
            args = mock.Mock(status=False, dry_run=False, adopt_cell=None, stray_cell=None,
                             raise_cell=None, clear_cell=None)
            setattr(args, operation, '0,0')
            with self.subTest(operation=operation), \
                    mock.patch('site_lock.check', side_effect=SystemExit('World lock not held')), \
                    mock.patch.object(cm, 'cmd_raise') as raise_marker, \
                    mock.patch.object(cm, 'cmd_clear') as clear_marker, \
                    mock.patch.object(cm, 'cmd_adopt') as adopt_marker:
                with self.assertRaisesRegex(SystemExit, 'World lock not held'):
                    cm._dispatch(args)
            raise_marker.assert_not_called()
            clear_marker.assert_not_called()
            adopt_marker.assert_not_called()

    def test_dry_preview_does_not_apply_ghosts(self):
        with mock.patch('cell_registry.open_registry'), \
                mock.patch('lidar_ghost.on_cell_focus') as apply_ghosts, \
                mock.patch('frontier_ghost.preview_frontier', return_value={'cells': []}), \
                mock.patch('frontier_ghost.format_preview', return_value='pending'):
            self.assertEqual(cm.ensure_neighbour_ghosts((48, -44), dry=True, ring=1), [])
        apply_ghosts.assert_not_called()

    def test_cmd_raise_dry_run_requests_ghosts(self):
        plan = cm.Plan('cell_marker_0_0')
        plan.set(0, 64, 0, 'black_wool')
        with mock.patch.object(cm, 'check_can_raise', return_value=None), \
             mock.patch.object(cm, 'plan_raise', return_value=(plan, {'n': 1})), \
             mock.patch.object(cm, 'ensure_neighbour_ghosts') as ghosts:
            code = cm.cmd_raise(0, 0, dry=True, ghost_ring=2)
        self.assertEqual(code, 0)
        ghosts.assert_called_once_with((0, 0), dry=True, ring=2, skip=False)

    def test_cmd_raise_dry_run_honours_no_ghosts(self):
        plan = cm.Plan('cell_marker_0_0')
        plan.set(0, 64, 0, 'black_wool')
        with mock.patch.object(cm, 'check_can_raise', return_value=None), \
             mock.patch.object(cm, 'plan_raise', return_value=(plan, {'n': 1})), \
             mock.patch.object(cm, 'ensure_neighbour_ghosts') as ghosts:
            code = cm.cmd_raise(0, 0, dry=True, no_ghosts=True)
        self.assertEqual(code, 0)
        ghosts.assert_called_once_with((0, 0), dry=True, ring=None, skip=True)

    def test_cmd_adopt_requests_live_ghosts(self):
        from journal_testkit import JournalWorld
        with JournalWorld() as jw:
            old = cm.CURRENT_FILE
            cm.CURRENT_FILE = jw.root / 'CURRENT-CELL.json'
            try:
                with mock.patch.object(cm, 'ensure_neighbour_ghosts') as ghosts:
                    code = cm.cmd_adopt((48, -44), ghost_ring=1)
                    self.assertEqual(code, 0)
                    ghosts.assert_called_once_with((48, -44), dry=False, ring=1, skip=False)
                    self.assertEqual(cm.read_current(), (48, -44))
                    self.assertEqual(jw.reg.marker_cell(), (48, -44))
            finally:
                cm.CURRENT_FILE = old


if __name__ == '__main__':
    unittest.main()
