"""Task 584: ``prepare --apply`` on an unmentioned cell adds it to the registry universe.

``next`` walks ``CellRegistry.view()``, which holds only cells the journal mentions. Burn lane 3
grows that universe by preparing a cell nobody has touched. These tests pin what that does and
does not do, on a temp world with synthetic evidence and repairs (no real world, no live server).
"""
from __future__ import annotations

import unittest
from unittest import mock

import cell_registry
import cellmath
from cell_journal import Note
from cell_preparation import prepare_cell
from cell_readiness import ReadinessPolicy
from journal_testkit import JournalWorld
from registry_next import next_task

HOME = cellmath.home_cell()
NEW = (HOME[0] + 1, HOME[1])


class Evidence:
    """Synthetic provider answers: fully covered, no candidates, nothing missing."""
    revision = 'evidence-1'

    def __init__(self):
        self.fraction = 1.0
        self.missing = []

    def facts(self, cell):
        return {'revision': self.revision, 'clip_coverage': self.fraction,
                'aerial_coverage': 1.0, 'lidar_missing': list(self.missing)}

    def candidates(self, reg, cell):
        return []


class Repairs:
    """Stands in for LocalPreparation: the ghost repair lands a ghost ground like the lidar one."""

    def __init__(self, world, blockers=()):
        self.world, self.blockers, self.ghosts = world, list(blockers), 0

    def preflight(self, cell, needs_extract):
        return {'blockers': list(self.blockers), 'inputs': []}

    def extract(self, cell):
        raise AssertionError('full coverage: no extract expected')

    def ghost(self, cell):
        self.ghosts += 1
        self.world.seed(cell, ghost_ground=True)


class UniverseGrowthTest(unittest.TestCase):
    def setUp(self):
        self.world = JournalWorld()
        self.addCleanup(self.world.__exit__)
        self.world.__enter__()
        self.evidence = Evidence()
        self.reg = self.world.reg
        self.policy = ReadinessPolicy(self.reg, self.evidence)

    def prepare(self, repairs, cell=NEW, apply=True):
        return prepare_cell(self.reg, self.evidence, cell, apply=apply, repairs=repairs,
                            check_lock=lambda: None)

    def test_unmentioned_cell_is_outside_view_and_next(self):
        self.assertEqual(self.reg.view(), {})
        self.assertIsNone(next_task(self.reg, policy=self.policy))
        self.assertIn(NEW, cell_registry.grow_candidates(self.reg, ring=1))

    def test_check_and_dry_run_prepare_do_not_add_the_cell(self):
        self.policy.check(NEW)
        self.prepare(Repairs(self.world), apply=False)
        self.assertEqual(self.reg.view(), {})
        self.assertFalse(self.reg.journal_path.exists())
        self.assertIsNone(next_task(self.reg, policy=self.policy))

    def test_prepare_apply_adds_the_cell_and_next_selects_it(self):
        repairs = Repairs(self.world)
        report = self.prepare(repairs)
        self.assertTrue(report['ready'])
        self.assertEqual(repairs.ghosts, 1)
        self.assertIn(NEW, self.reg.view())
        task = next_task(self.reg, policy=self.policy)
        self.assertEqual((task['kind'], task['cell'], task['layer']),
                         ('layer', cellmath.cell_id(NEW), 'ground'))
        self.assertNotIn(NEW, cell_registry.grow_candidates(self.reg, ring=1))

    def test_ghost_only_cell_enters_universe_but_is_not_a_seed(self):
        self.prepare(Repairs(self.world))
        self.assertIn(NEW, self.reg.view())
        self.assertNotIn(NEW, self.reg.seeds())

    def test_grows_when_next_is_blocked(self):
        """Lane 3 trigger: the only mentioned cell is held, so next is blocked, then prepare unblocks it."""
        self.world.seed(HOME, ghost_ground=True)
        self.policy.validate(HOME)
        self.reg.change(Note(HOME, 'hold', 'owner pause'))
        self.assertEqual(next_task(self.reg, policy=self.policy)['kind'], 'blocked')
        self.prepare(Repairs(self.world))
        task = next_task(self.reg, policy=self.policy)
        self.assertEqual((task['kind'], task['cell']), ('layer', cellmath.cell_id(NEW)))

    def test_blocked_preparation_writes_nothing_and_cell_stays_unmentioned(self):
        for repairs, setup in (
            (Repairs(self.world, ['local PBF required: missing']), lambda: None),
            (Repairs(self.world), lambda: self.evidence.missing.append('tile')),
        ):
            setup()
            report = self.prepare(repairs)
            self.assertFalse(report['ready'])
            self.assertEqual(repairs.ghosts, 0)
            self.assertEqual(self.reg.view(), {})
            self.assertFalse(self.reg.journal_path.exists())
            self.assertIsNone(next_task(self.reg, policy=self.policy))
            self.evidence.missing.clear()

    def test_failed_ghost_leaves_cell_unmentioned(self):
        repairs = mock.Mock()
        repairs.preflight.return_value = {'blockers': [], 'inputs': []}
        report = self.prepare(repairs)
        self.assertFalse(report['ready'])
        self.assertEqual(self.reg.view(), {})
        self.assertIsNone(next_task(self.reg, policy=self.policy))


class GrowCandidatesTest(unittest.TestCase):
    def test_orders_home_ring_before_seed_ring_and_skips_mentioned_cells(self):
        with JournalWorld() as world:
            far = (HOME[0] + 10, HOME[1])
            world.seed(far, ground=True)
            mentioned = cellmath.ring_cells(1, HOME)[0]
            world.reg.change(Note(mentioned, 'review', 'x', 'noted'))
            got = cell_registry.grow_candidates(world.reg, ring=1)
            expected = ([HOME] + [c for c in cellmath.ring_cells(1, HOME) if c != mentioned]
                        + [c for c in cellmath.ring_cells(1, far)])
            self.assertEqual(got, expected)  # unmentioned home leads; the mentioned seed stays out
            self.assertNotIn(far, got)
            self.assertNotIn(mentioned, got)
            self.assertEqual(cell_registry.grow_candidates(world.reg, ring=1, limit=2), expected[:2])

    def test_empty_journal_lists_home_first(self):
        with JournalWorld() as world:
            got = cell_registry.grow_candidates(world.reg, ring=1)
            self.assertEqual(got, [HOME] + cellmath.ring_cells(1, HOME))
            self.assertEqual(cell_registry.grow_candidates(world.reg, ring=1, limit=1), [HOME])

    def test_cli_prints_candidates_read_only(self):
        import contextlib
        import io
        import json
        with JournalWorld() as world:
            out = io.StringIO()
            with mock.patch('cell_registry.activate_world_from_args', return_value=world.root), \
                    mock.patch('cell_registry.view_registry', return_value=world.reg), \
                    mock.patch('step_log.run_cli', side_effect=lambda f, fn, argv, root=None: fn()), \
                    contextlib.redirect_stdout(out):
                code = cell_registry.main(['--world', 'unit', 'grow-candidates', '--ring', '1',
                                           '--limit', '2', '--json'])
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(out.getvalue()),
                             [cellmath.cell_id(HOME), cellmath.cell_id(cellmath.ring_cells(1, HOME)[0])])
            self.assertFalse(world.reg.journal_path.exists())


if __name__ == '__main__':
    unittest.main()
