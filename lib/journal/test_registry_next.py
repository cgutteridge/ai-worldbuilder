#!/usr/bin/env python3
"""Tests for registry next (ticket #31 / #121 / #140 seams)."""
from __future__ import annotations

import json
import unittest
from unittest import mock

import cellmath
import registry_next as N
from cell_journal import Build, Note
from cell_readiness import ReadinessPolicy
from journal_testkit import RegistryEvidence


class QueueCase(unittest.TestCase):
    """A throwaway journal world with a synthetic readiness policy."""

    def setUp(self):
        from journal_testkit import JournalWorld
        self.jw = JournalWorld()
        self.jw.__enter__()
        self.addCleanup(self.jw.__exit__)
        self.root = self.jw.root
        (self.root / 'site' / 'archive').mkdir(parents=True)
        cellmath.reload_grid({'cell': {'size': 128, 'home': [48, -44]}})
        self.addCleanup(cellmath.reload_grid)
        clip = mock.patch('cell_features.clip_coverage', return_value=1.0)
        clip.start()
        self.addCleanup(clip.stop)
        self.policy = ReadinessPolicy(self.jw.reg, RegistryEvidence())
        patch = mock.patch('readiness_evidence.policy_for', lambda reg: ReadinessPolicy(reg, self.policy.evidence))
        patch.start()
        self.addCleanup(patch.stop)
        candidates = mock.patch('cell_registry.propose_feature_candidates', return_value=[])
        candidates.start()
        self.addCleanup(candidates.stop)

    def ready(self, cell=(48, -44)):
        self.policy.validate(cell)
        self.jw.reg.build_policy = self.policy.enforce


class NextTaskTest(QueueCase):
    def in_progress(self, fid, cell=(48, -44)):
        """A feature whose apply read back with mismatches (in-progress, not in flight)."""
        x0, z0 = cell[0] * 128, cell[1] * 128
        self.jw.reg.change(
            Build(fid, 'feature', {(x0 + 9, 70, z0 + 9): 'minecraft:bricks'}),
            lambda w: None,
        )

    def test_issues_txt_does_not_steer_next(self):
        """#121: open I-nnn lines in site/ISSUES.txt must not beat registry work."""
        self.jw.seed((48, -44), ground=True)
        (self.root / 'site' / 'ISSUES.txt').write_text(
            'I-001  cell 48,-45 ground  leftover text file\n', encoding='utf-8',
        )
        self.ready()
        task = N.next_task(self.jw.reg, root=self.root)
        self.assertIsNotNone(task)
        self.assertNotEqual(task.get('kind'), 'issue')
        self.assertEqual(task['cell'], '48,-44')
        self.assertEqual(task['layer'], 'trees')

    def test_marker_cell_preferred_when_not_done(self):
        self.jw.seed((49, -44), marker=True)
        self.jw.seed((48, -44), ghost_ground=True)
        task = N.next_task(self.jw.reg, root=self.root)
        self.assertEqual(task['cell'], '49,-44')
        self.assertEqual(task['kind'], 'needs-prep')
        self.assertIn('terrain: focus ghost baseline required', task['reasons'])

    def test_fresh_cell_builds_features_before_ground_once(self):
        """Task 286: features first on the ghost ground, then ground once (not stale), trees, decor."""
        self.jw.seed((48, -44), ghost_ground=True)
        self.jw.reg.change(Note((48, -44), 'plan_feature', 'b', 'b'))
        self.jw.reg.change(Note((48, -44), 'plan_feature', 'a', 'a'))
        self.ready()
        task = N.next_task(self.jw.reg, root=self.root)
        self.assertEqual((task['kind'], task['feature']), ('feature', 'a'))      # by id
        self.jw.seed((48, -44), features=('a',))
        task = N.next_task(self.jw.reg, root=self.root)
        self.assertEqual((task['kind'], task['feature']), ('feature', 'b'))
        self.jw.seed((48, -44), features=('b',))
        task = N.next_task(self.jw.reg, root=self.root)
        self.assertEqual((task['kind'], task['layer']), ('layer', 'ground'))
        self.jw.seed((48, -44), ground=True)
        self.assertEqual(self.policy.check((48, -44))['ground_stale'], [])
        task = N.next_task(self.jw.reg, root=self.root)
        self.assertEqual((task['kind'], task['layer']), ('layer', 'trees'))

    def test_cell_without_features_gets_ground_first(self):
        self.jw.seed((48, -44), ghost_ground=True)
        self.ready()
        task = N.next_task(self.jw.reg, root=self.root)
        self.assertEqual((task['kind'], task['layer']), ('layer', 'ground'))

    def test_order_inside_cell_ground_features_trees_decor(self):
        self.jw.seed((48, -44), ground=True)
        self.jw.reg.change(Note((48, -44), 'plan_feature', 'a', 'a'))
        self.jw.reg.change(Note((48, -44), 'plan_feature', 'b', 'b'))
        self.ready()
        task = N.next_task(self.jw.reg, root=self.root)
        self.assertEqual((task['kind'], task['feature'], task['status']), ('feature', 'a', 'planned'))
        self.jw.seed((48, -44), features=('a', 'b'))
        task = N.next_task(self.jw.reg, root=self.root)
        self.assertEqual(task['kind'], 'ground-redo')          # features landed after the ground (task 285)
        self.jw.seed((48, -44), ground=True)
        task = N.next_task(self.jw.reg, root=self.root)
        self.assertEqual(task['layer'], 'trees')
        self.jw.seed((48, -44), trees=True)
        task = N.next_task(self.jw.reg, root=self.root)
        self.assertEqual(task['layer'], 'decor')

    def test_stale_ground_redo_comes_after_unbuilt_features_before_trees(self):
        """Task 285: one ground redo after the cell's features, offered with its cause and command."""
        self.jw.seed((48, -44), ground=True)
        self.jw.reg.change(Note((48, -44), 'plan_feature', 'a', 'a'))
        self.jw.reg.change(Note((48, -44), 'plan_feature', 'b', 'b'))
        self.ready()
        self.jw.seed((48, -44), features=('a',))
        task = N.next_task(self.jw.reg, root=self.root)
        self.assertEqual((task['kind'], task['feature']), ('feature', 'b'))   # finish features first
        self.jw.seed((48, -44), features=('b',))
        task = N.next_task(self.jw.reg, root=self.root)
        self.assertEqual((task['kind'], task['cell'], task['layer']), ('ground-redo', '48,-44', 'ground'))
        self.assertEqual(len(task['stale']), 2)
        self.assertRegex(task['stale'][0], r'^ground \S+ is older than feature a landed \S+$')
        self.assertIn('redo_layer.py --world <world> --cell 48,-44 --layers ground --apply', task['command'])
        text = N.format_next(task)
        self.assertIn('next: ground-redo in cell 48,-44 (offered, not started)', text)
        self.assertIn('  ground stale: ground ', text)
        self.assertIn('  clear: ground stale -> python3 scripts/redo_layer.py', text)

    def test_needs_prep_cell_still_says_its_ground_is_stale(self):
        self.jw.seed((48, -44), ground=True)
        self.jw.seed((48, -44), features=('a',))
        task = N.next_task(self.jw.reg, root=self.root)          # not validated: needs-prep
        self.assertEqual(task['kind'], 'needs-prep')
        self.assertIn('feature a landed', task['stale'][0])
        self.assertIn('clear: ground stale -> ', N.format_next(task))

    def test_next_for_one_cell(self):
        self.jw.seed((48, -44), ground=True)
        self.jw.seed((49, -44), ground=True, marker=True)
        self.ready()
        self.ready((49, -44))
        self.assertEqual(N.next_task(self.jw.reg, root=self.root)['cell'], '49,-44')
        task = N.next_task(self.jw.reg, root=self.root, cell=(48, -44))
        self.assertEqual((task['cell'], task['layer']), ('48,-44', 'trees'))
        self.jw.seed((48, -44), trees=True, decor=True)
        task = N.next_task(self.jw.reg, root=self.root, cell=(48, -44))
        self.assertEqual(task, {'kind': 'complete', 'cell': '48,-44'})
        self.assertIn('complete', N.format_next(task))

    def test_held_cell_skipped(self):
        self.jw.seed((48, -44), ghost_ground=True)
        self.jw.reg.change(Note((48, -44), 'hold', 'flood'))
        self.jw.seed((48, -45), ghost_ground=True)
        self.ready((48, -45))
        task = N.next_task(self.jw.reg, root=self.root)
        self.assertEqual(task['cell'], '48,-45')

    def test_idle_when_empty(self):
        self.assertIsNone(N.next_task(self.jw.reg, root=self.root))

    def test_partial_clip_blocks_trees_and_can_be_dismissed(self):
        self.jw.seed((48, -44), ground=True)
        with mock.patch('cell_features.clip_coverage', return_value=0.125), \
                mock.patch('cell_registry.propose_feature_candidates', return_value=[]):
            task = N.next_task(self.jw.reg, root=self.root)
            self.assertEqual(task['kind'], 'needs-prep')
            self.assertEqual(task['clip_coverage'], 0.125)
            self.assertIn('12.5%', N.format_next(task))
            self.jw.reg.change(Note((48, -44), 'clip_coverage-dismiss', 'checked against aerial'))
            self.ready()
            self.assertEqual(N.next_task(self.jw.reg, root=self.root)['layer'], 'trees')

    def test_partial_clip_surfaces_on_otherwise_complete_cell(self):
        self.jw.seed((48, -44), ground=True, trees=True, decor=True)
        with mock.patch('cell_features.clip_coverage', return_value=0), \
                mock.patch('cell_registry.propose_feature_candidates', return_value=[]):
            self.assertEqual(N.next_task(self.jw.reg, root=self.root)['kind'], 'needs-prep')

    def test_unplanned_footprint_blocks_trees_after_ground(self):
        """#140: ground done + one footprint and no plan_feature → needs-feature-plan, not trees."""
        self.jw.seed((48, -44), ground=True)
        footprint = [{
            'kind': 'building', 'label': 'fixture hall', 'street': None,
            'refs': ['w140fixture'], 'bbox': (6160, -5600, 6180, -5580),
            'portals': [], 'pictures': [],
        }]
        with mock.patch('cell_registry.propose_feature_candidates', return_value=footprint):
            task = N.next_task(self.jw.reg, root=self.root)
        self.assertEqual(task['kind'], 'needs-prep')
        self.assertEqual(task['cell'], '48,-44')
        self.assertIn('validation required', task['reasons'])
        with mock.patch('cell_registry.propose_feature_candidates', return_value=footprint):
            self.assertEqual(self.policy.check((48, -44))['candidates'][0]['id'], 'w140fixture')
        self.assertNotEqual(task.get('layer'), 'trees')
        self.assertIn('needs-prep', N.format_next(task))

    def test_planned_or_dismissed_footprint_allows_trees(self):
        """#140: a plan_feature or dismiss covering the candidate must not block trees."""
        self.jw.seed((48, -44), ground=True)
        footprint = [{
            'kind': 'building', 'label': 'fixture hall', 'street': None,
            'refs': ['w140fixture'], 'bbox': (6160, -5600, 6180, -5580),
            'portals': [], 'pictures': [],
        }]
        self.jw.reg.change(Note((48, -44), 'plan_feature', 'fixture hall', ref='w140fixture'))
        # Still proposed by the map, but already on the plan → next offers the feature, not trees.
        with mock.patch('cell_registry.propose_feature_candidates', return_value=footprint):
            self.ready()
            task = N.next_task(self.jw.reg, root=self.root)
        self.assertEqual((task['kind'], task['feature']), ('feature', 'w140fixture'))

        self.jw.reg.change(Note((48, -44), 'plan_feature-dismiss', 'car park', ref='w140fixture'))
        with mock.patch('cell_registry.propose_feature_candidates', return_value=footprint):
            self.ready()
            task = N.next_task(self.jw.reg, root=self.root)
        self.assertEqual(task['layer'], 'trees')


class LandedOverlapNextTest(unittest.TestCase):
    """Planned features overlapping a landed plan (#587); the eager reference selector in
    test_registry_next_lazy predates the check, so these stay out of its equivalence run."""
    setUp = NextTaskTest.setUp
    ready = NextTaskTest.ready

    # --- planned features that overlap a landed plan (#587) ---------------------------------
    def spec(self, plan, ways, modifies=()):
        builds = self.root / 'site' / 'builds'
        builds.mkdir(parents=True, exist_ok=True)
        (builds / f'{plan}.json').write_text(json.dumps(
            {'name': plan, 'ways': {w: 'x' for w in ways}, 'modifies': list(modifies)}))

    def row_plan(self, cell=(48, -44)):
        """A landed row plan ``w100`` covering ways 100 and 101, ground already generated."""
        self.jw.seed(cell, ground=True, features=('w100',))
        self.spec('w100', ['100', '101'])

    def test_overlapping_planned_feature_blocks_the_cell_with_owner_commands(self):
        self.row_plan()
        self.jw.reg.change(Note((48, -44), 'plan_feature', 'w101', 'w101'))
        self.ready()
        task = N.next_task(self.jw.reg, root=self.root)
        self.assertEqual(task['kind'], 'blocked')
        self.assertEqual(task['cells'], ['48,-44'])
        [row] = task['overlaps']
        self.assertEqual((row['cell'], row['feature'], row['landed'], row['refs']),
                         ('48,-44', 'w101', 'w100', ['w101']))
        self.assertIn('dismiss-feature 48,-44 --feature w101', row['dismiss'])
        self.assertIn(f'element_undo.py --world {self.root.name} w100 --apply', row['undo'])
        self.assertIn('w101', task['reasons']['48,-44'][0])
        text = N.format_next(task)
        self.assertTrue(text.startswith('next: blocked'))
        self.assertIn(row['dismiss'], text)
        self.assertIn(row['undo'], text)
        # Same answer when the cell is asked for directly.
        self.assertEqual(N.next_task(self.jw.reg, root=self.root, cell=(48, -44))['kind'], 'blocked')

    def test_non_overlapping_planned_feature_is_still_offered(self):
        self.row_plan()
        self.jw.reg.change(Note((48, -44), 'plan_feature', 'w101', 'w101'))
        self.jw.reg.change(Note((48, -44), 'plan_feature', 'w200', 'w200'))
        self.ready()
        task = N.next_task(self.jw.reg, root=self.root)
        self.assertEqual((task['kind'], task['feature']), ('feature', 'w200'))
        self.assertEqual([r['feature'] for r in task['overlap_skipped']], ['w101'])
        self.assertIn('skipped', N.format_next(task))
        self.jw.seed((48, -44), features=('w200',))
        self.assertEqual(N.next_task(self.jw.reg, root=self.root)['kind'], 'blocked')   # w101 still stuck

    def test_no_overlap_leaves_next_unchanged(self):
        self.row_plan()
        self.jw.reg.change(Note((48, -44), 'plan_feature', 'w200', 'w200'))
        self.ready()
        task = N.next_task(self.jw.reg, root=self.root)
        self.assertEqual((task['kind'], task['feature']), ('feature', 'w200'))
        self.assertNotIn('overlap_skipped', task)

    def test_overlap_blocked_cell_is_skipped_for_other_cells_work(self):
        self.row_plan()
        self.jw.reg.change(Note((48, -44), 'plan_feature', 'w101', 'w101'))
        self.jw.seed((48, -45), ground=True)
        self.ready()
        self.ready((48, -45))
        task = N.next_task(self.jw.reg, root=self.root)
        self.assertEqual((task['cell'], task['layer']), ('48,-45', 'trees'))
        self.assertEqual([r['feature'] for r in task['overlap_skipped']], ['w101'])

    def test_blocked_reports_held_and_overlap_cells_together(self):
        self.row_plan()
        self.jw.reg.change(Note((48, -44), 'plan_feature', 'w101', 'w101'))
        self.jw.seed((48, -45), ghost_ground=True)
        self.ready()
        self.ready((48, -45))
        self.jw.reg.change(Note((48, -45), 'hold', 'flood'))
        task = N.next_task(self.jw.reg, root=self.root)
        self.assertEqual(task['kind'], 'blocked')
        self.assertEqual(task['cells'], ['48,-45', '48,-44'])

    def test_dismissed_overlap_or_intentional_modifies_is_offered(self):
        self.row_plan()
        self.jw.reg.change(Note((48, -44), 'plan_feature', 'w101', 'w101'))
        self.jw.reg.change(Note((48, -44), 'plan_feature', 'w102', 'w102'))
        self.spec('w102', ['100'], modifies=['w100'])               # overlaps on purpose
        self.ready()
        task = N.next_task(self.jw.reg, root=self.root)
        self.assertEqual((task['kind'], task['feature']), ('feature', 'w102'))
        self.jw.reg.change(Note((48, -44), 'plan_feature-dismiss', 'duplicate', ref='w101'))
        self.ready()
        task = N.next_task(self.jw.reg, root=self.root)
        self.assertEqual((task['kind'], task['feature']), ('feature', 'w102'))
        self.assertNotIn('overlap_skipped', task)

    def test_check_lists_the_overlap_without_changing_readiness(self):
        import cell_registry as CR
        self.row_plan()
        self.jw.reg.change(Note((48, -44), 'plan_feature', 'w101', 'w101'))
        self.ready()
        rows = CR.overlap_rows(self.jw.reg, '48,-44', CR.landed_overlaps(self.jw.reg), ['w101', 'w100'])
        self.assertEqual([r['feature'] for r in rows], ['w101'])
        report = {**self.policy.check((48, -44)), 'overlaps': rows}
        self.assertTrue(report['ready'])
        from cell_readiness import format_readiness
        self.assertIn(rows[0]['dismiss'], format_readiness(report))


    def follow_up(self, plan='w100-lower', *, undone=False, parent_feature=True, modifies=('w100',)):
        """A follow-up of landed ``w100`` (reset_to_base style: no spec, links only on the journal entry)."""
        x0, z0, _x1, _z1 = cellmath.bounds((48, -44))
        meta = {'parent_feature': 'w100'} if parent_feature else None
        self.jw.reg.change(Note((48, -44), 'plan_feature', plan, plan))
        self.jw.build(plan, 'feature', {(x0 + 9, 61, z0 + 9): 'minecraft:bricks'}, cell=(48, -44),
                      modifies=modifies, meta=meta)
        if undone:
            from cell_journal import Undo
            self.jw.reg.change(Undo(plan), self.jw.apply)

    def test_follow_up_of_a_landed_parent_is_still_offered(self):
        """Extending a landed plan on purpose (parent_feature / modifies on the entry) is not an overlap."""
        for undone in (True,):          # a landed follow-up is built, not offered at all
            for parent_feature, modifies in ((True, ()), (False, ('w100',)), (True, ('w100',))):
                with self.subTest(undone=undone, parent_feature=parent_feature, modifies=modifies):
                    self.setUp()
                    self.row_plan()
                    self.follow_up(undone=undone, parent_feature=parent_feature, modifies=modifies)
                    self.ready()
                    task = N.next_task(self.jw.reg, root=self.root)
                    self.assertEqual((task['kind'], task['feature']), ('feature', 'w100-lower'))
                    self.assertNotIn('overlap_skipped', task)

    def test_follow_up_is_still_flagged_against_a_different_landed_plan(self):
        """A dressing plan inherits its parent's refs; a different landed plan covering them still flags it."""
        self.jw.seed((48, -44), ground=True, features=('w300',))
        self.spec('w300', ['100'])
        self.jw.reg.change(Note((48, -44), 'plan_feature', 'w100', 'w100'))            # unlanded parent
        self.follow_up('w100_dressing', undone=True, modifies=())
        self.ready()
        task = N.next_task(self.jw.reg, root=self.root)
        self.assertEqual(task['kind'], 'blocked')
        self.assertEqual({(r['feature'], r['landed']) for r in task['overlaps']},
                         {('w100', 'w300'), ('w100_dressing', 'w300')})


class RefusedRedoNextTest(unittest.TestCase):
    """Task 592: ``next`` and ``check`` do not offer a layer redo that redo_layer's preflight refuses."""
    setUp = NextTaskTest.setUp
    ready = NextTaskTest.ready

    def stale_trees(self, cell=(48, -44)):
        """Landed trees with no mask and no readiness revision: offered as a trees redo, refused as one."""
        self.jw.seed(cell, ground=True, trees=True)
        self.ready(cell)

    def test_stale_trees_without_a_mask_is_blocked_not_offered(self):
        self.stale_trees()
        task = N.next_task(self.jw.reg, root=self.root)
        self.assertEqual(task['kind'], 'blocked')
        self.assertEqual(task['cells'], ['48,-44'])
        row, = task['redo_refused']
        self.assertEqual((row['cell'], row['layers']), ('48,-44', ['trees']))
        self.assertIn('trees: landed layer has no mask', row['reason'])
        text = N.format_next(task)
        self.assertIn('redo trees in cell 48,-44 would be refused: trees: landed layer has no mask', text)
        self.assertIn('redo trees in cell 48,-44 would be refused', task['reasons']['48,-44'][0])

    def test_cell_scoped_next_says_why_instead_of_repeating_the_redo(self):
        self.stale_trees()
        task = N.next_task(self.jw.reg, root=self.root, cell=(48, -44))
        self.assertEqual(task['kind'], 'blocked')
        self.assertIn('landed layer has no mask', ' '.join(task['reasons']['48,-44']))

    def test_refused_redo_cell_is_passed_over_for_other_cells_work(self):
        self.jw.seed((48, -45), ground=True)
        self.stale_trees()
        self.ready((48, -45))
        task = N.next_task(self.jw.reg, root=self.root)
        self.assertEqual((task['cell'], task['layer']), ('48,-45', 'trees'))
        self.assertEqual([r['cell'] for r in task['redo_skipped']], ['48,-44'])
        text = N.format_next(task)
        self.assertIn('skipped (redo_layer would refuse; not offered):', text)
        self.assertIn('redo trees in cell 48,-44 would be refused', text)

    def test_a_redo_that_would_go_ahead_is_still_offered(self):
        self.stale_trees()
        with mock.patch('layer_redo.redo_refusal', return_value=None) as refusal:
            task = N.next_task(self.jw.reg, root=self.root)
        self.assertEqual((task['kind'], task['cell'], task['layer']), ('layer', '48,-44', 'trees'))
        self.assertNotIn('redo_skipped', task)
        self.assertEqual(refusal.call_args.args[3], ['trees'])

    def test_first_build_is_never_checked_as_a_redo(self):
        self.jw.seed((48, -44), ground=True)
        self.ready()
        with mock.patch('layer_redo.redo_refusal') as refusal:
            task = N.next_task(self.jw.reg, root=self.root)
        self.assertEqual((task['kind'], task['layer']), ('layer', 'trees'))
        refusal.assert_not_called()

    def test_drifted_undo_mask_names_skip_changed_as_the_way_forward(self):
        self.stale_trees()
        reason = 'decor: 14 undo mask conflicts; nothing undone [clear: add --skip-changed to undo the rest]'
        with mock.patch('layer_redo.redo_refusal', return_value=reason):
            task = N.next_task(self.jw.reg, root=self.root)
        self.assertEqual(task['kind'], 'blocked')
        self.assertIn('--skip-changed', N.format_next(task))

    def test_check_lists_the_refused_redo_and_leaves_readiness_alone(self):
        self.stale_trees()
        report = self.policy.check((48, -44))
        rows = N.check_redo_refusals(self.jw.reg, self.policy, (48, -44), report)
        self.assertEqual([r['layers'] for r in rows], [['trees']])
        from cell_readiness import format_readiness
        self.assertTrue(report['ready'])
        self.assertIn('redo trees in cell 48,-44 would be refused: trees: landed layer has no mask',
                      format_readiness({**report, 'redo_refused': rows}))
        self.assertEqual(N.check_redo_refusals(self.jw.reg, self.policy, (48, -44), {'ready': False}), [])

    def test_ground_redo_offer_is_checked_with_its_trees_and_decor(self):
        self.jw.seed((48, -44), ground=True, trees=True)
        self.jw.seed((48, -44), features=('a',))
        self.ready()
        with mock.patch('layer_redo.redo_refusal', return_value='trees: landed layer has no mask') as refusal:
            task = N.next_task(self.jw.reg, root=self.root)
        self.assertEqual(task['kind'], 'blocked')
        self.assertEqual(refusal.call_args.args[3], ['ground', 'trees'])


class StreamStepTest(QueueCase):
    """#726: the stream water step of open mapped waterways."""

    CELL, OTHER = (48, -44), (49, -44)

    def setUp(self):
        super().setUp()
        self.ways = {self.CELL: ('w1',)}
        self.policy.evidence.waterways = lambda cell: self.ways.get(cell, ())

    def land(self, cell=CELL, way='w1', waiting=(), name=None):
        x0, z0, *_ = cellmath.bounds(cell)
        name = name or f'stream_{way}_{cell[0]}_{cell[1]}'
        self.jw.build(name, 'feature', {(x0 + 40, 60, z0 + 40 + len(name)): 'minecraft:water'}, cell=cell,
                      meta={'kind': 'stream_water', 'way': way, 'waiting': list(waiting)})
        return name

    def nothing(self, cell=CELL, way='w1', waiting=()):
        self.jw.reg.change(Note(cell, 'stream_pass', json.dumps({'waiting': list(waiting)}), way))

    def task(self, cell=CELL):
        return N.next_task(self.jw.reg, root=self.root, cell=cell)

    def finished(self, cell=CELL):
        self.jw.seed(cell, ghost_ground=True)
        self.ready(cell)
        self.jw.seed(cell, ground=True, trees=True, decor=True)

    def test_offered_after_ground_before_trees(self):
        self.jw.seed(self.CELL, ghost_ground=True)
        self.ready()
        self.assertEqual(self.task()['layer'], 'ground')
        self.jw.seed(self.CELL, ground=True)
        task = self.task()
        self.assertEqual((task['kind'], task['ways']), ('stream', ['w1']))
        self.assertIn('scripts/stream_water.py --world <world> --cell 48,-44 --apply', task['command'])
        self.assertIn('next: stream water in cell 48,-44 (w1)', N.format_next(task))
        self.land()
        self.assertEqual(self.task()['layer'], 'trees')

    def test_finished_cell_is_reopened_and_landing_disturbs_nothing(self):
        self.finished()
        before = self.policy.check(self.CELL)
        self.assertFalse(before['complete'])
        self.assertEqual(self.task()['kind'], 'stream')
        self.land()
        after = self.policy.check(self.CELL)
        self.assertTrue(after['complete'], after)
        self.assertEqual((after['revision'], after['ground_stale'], after['dirty_layers']), (before['revision'], [], {}))
        view = self.jw.reg.cell(self.CELL)
        self.assertEqual((view.features, len(view.streams)), ((), 1))
        self.assertEqual(self.task()['kind'], 'complete')

    def test_recorded_empty_run_finishes_only_its_way(self):
        self.ways[self.CELL] = ('w1', 'w2')
        self.finished()
        self.nothing()
        self.assertEqual(self.task()['ways'], ['w2'])
        self.nothing(way='w2')
        self.assertEqual(self.task()['kind'], 'complete')

    def test_undone_stream_is_offered_again_as_a_stream_not_a_feature(self):
        from cell_journal import Undo
        self.finished()
        self.nothing()
        name = self.land()
        self.jw.reg.change(Undo(name), self.jw.apply)
        self.assertEqual(self.task()['kind'], 'stream')
        self.assertEqual(self.jw.reg.cell(self.CELL).features, ())
        self.nothing()
        self.assertEqual(self.task()['kind'], 'complete')

    def test_waiting_pool_is_not_done_and_returns_when_the_other_cell_lands(self):
        self.ways[self.OTHER] = ('w1',)
        self.finished()
        self.finished(self.OTHER)
        self.land(waiting=['49,-44'])
        self.assertFalse(self.policy.check(self.CELL)['complete'])
        self.assertEqual(self.task()['kind'], 'blocked')
        task = N.next_task(self.jw.reg, root=self.root)          # the queue moves on to the weir's cell
        self.assertEqual((task['kind'], task['cell']), ('stream', '49,-44'))
        self.land(self.OTHER)
        task = N.next_task(self.jw.reg, root=self.root)
        self.assertEqual((task['kind'], task['cell']), ('stream', '48,-44'))
        self.nothing()
        self.assertIsNone(N.next_task(self.jw.reg, root=self.root))

    def test_missing_neighbour_terrain_reopens_the_step_once_when_ground_lands(self):
        self.finished()
        note = json.dumps({'waiting': [], 'terrain': ['49,-44']})
        for _ in range(2):          # a second run that still finds it missing is not offered again
            self.jw.reg.change(Note(self.CELL, 'stream_pass', note, 'w1'))
            self.assertFalse(self.policy.check(self.CELL)['complete'])
            task = self.task()
            self.assertEqual(task['kind'], 'blocked')
            self.assertIn('pools wait on the missing terrain of cell 49,-44', N.format_next(task))
        self.jw.seed(self.OTHER, ghost_ground=True)
        self.assertEqual(self.task()['kind'], 'stream')
        self.nothing()
        self.assertEqual(self.task()['kind'], 'complete')

    def test_a_mismatched_stream_is_undone_and_rerun_not_redone_as_a_feature(self):
        from cell_readiness import reapply_command
        name = self.land()
        text = reapply_command(name, 'feature', self.CELL, registry=self.jw.reg)
        self.assertIn(f'element_undo.py --world <world> {name} --apply, then ', text)
        self.assertIn('stream_water.py --world <world> --cell 48,-44 --apply', text)

    def test_waiting_stream_does_not_hold_up_layers_and_blocked_says_why(self):
        self.jw.seed(self.CELL, ground=True)
        self.ready()
        self.nothing(waiting=['49,-44'])
        self.assertEqual(self.task()['layer'], 'trees')
        self.jw.seed(self.CELL, trees=True, decor=True)
        task = self.task()
        self.assertEqual(task['kind'], 'blocked')
        self.assertIn('stream w1: pools wait on the stream step of cell 49,-44', N.format_next(task))

    def test_a_declined_stream_has_no_step_until_it_is_restored(self):
        """#739"""
        from cell_journal import Refused
        from cell_registry import _format_status
        self.ways[self.CELL] = ('w1', 'w2')
        self.finished()
        with self.assertRaises(Refused):
            self.jw.reg.change(Note(self.CELL, 'stream_restore', 'never declined', 'w1'))
        with self.assertRaises(Refused):
            self.jw.reg.change(Note(self.CELL, 'stream_dismiss', ' ', 'w1'))
        self.jw.reg.change(Note(self.CELL, 'stream_dismiss', 'dry on the ground', 'w1'))
        self.assertEqual(self.task()['ways'], ['w2'])
        self.nothing(way='w2')
        self.assertEqual(self.task()['kind'], 'complete')
        self.assertIn('stream w1: declined (dry on the ground)',
                      _format_status(self.jw.reg, '48,-44', policy=self.policy))
        self.jw.reg.change(Note(self.CELL, 'stream_restore', 'water seen after all', 'w1'))
        self.assertEqual(self.task()['ways'], ['w1'])

    def test_no_cell_waits_on_the_weir_of_a_declined_stream(self):
        """#739"""
        self.ways[self.OTHER] = ('w1',)
        self.finished()
        self.finished(self.OTHER)
        self.land(waiting=['49,-44'])
        self.jw.reg.change(Note(self.OTHER, 'stream_dismiss', 'culverted', 'w1'))
        self.assertTrue(self.policy.check(self.CELL)['complete'])
        self.assertIsNone(N.next_task(self.jw.reg, root=self.root))
        self.jw.reg.change(Note(self.OTHER, 'stream_restore', 'open after all', 'w1'))
        self.assertEqual(self.task()['kind'], 'stream')       # pools the decline held back are planned again
        self.land(waiting=['49,-44'], name='stream_w1_48_-44_again')
        self.assertIn('pools wait on the stream step of cell 49,-44', N.format_next(self.task()))
        self.land(self.OTHER)
        self.assertEqual(self.task()['kind'], 'stream')

    def test_declining_a_stream_opens_no_cell_for_the_queue(self):
        """#739"""
        self.jw.reg.change(Note(self.CELL, 'stream_dismiss', 'culverted', 'w1'))
        self.assertNotIn(self.CELL, self.jw.reg.view())
        self.jw.reg.change(Note(self.CELL, 'stream_restore', 'open after all', 'w1'))
        self.assertNotIn(self.CELL, self.jw.reg.view())
        self.assertIsNone(N.next_task(self.jw.reg, root=self.root))

    def test_dismiss_and_restore_stream_commands(self):
        """#739"""
        import contextlib
        import io

        import cell_registry
        from cell_readiness import declined_streams
        said = io.StringIO()

        def run(*argv, ways={'1': ({}, [])}):
            with mock.patch('cell_registry.activate_world_from_args', return_value=self.root), \
                    mock.patch('cell_registry.open_registry', return_value=self.jw.reg), \
                    mock.patch('cell_registry.view_registry', return_value=self.jw.reg), \
                    mock.patch('step_log.run_cli', side_effect=lambda f, fn, argv, root=None: fn()), \
                    mock.patch('site_lock.check'), \
                    mock.patch.dict('os.environ', {'SITE_OWNER': 'synthetic'}), \
                    mock.patch('stream_water.open_waterways', side_effect=[ways]), \
                    contextlib.redirect_stdout(said), contextlib.redirect_stderr(io.StringIO()):
                return cell_registry.main(['--world', 'unit', *argv])

        self.jw.seed(self.CELL, ground=True)
        self.assertNotEqual(run('dismiss-stream', '48,-44', '--way', '9', '--reason', 'typo'), 0)
        self.assertNotEqual(run('dismiss-stream', '48,-44', '--way', '1', '--reason', 'unread',
                                ways=ValueError('bad clip')), 0)
        self.assertEqual(declined_streams(self.jw.reg, self.CELL), {})
        self.assertEqual(run('dismiss-stream', '48,-44', '--way', '1', '--reason', 'culverted'), 0)
        self.assertNotIn('element_undo', said.getvalue())
        self.land()
        self.assertEqual(run('dismiss-stream', '48,-44', '--way', '1', '--reason', 'culverted'), 0)
        self.assertIn('element_undo.py --world unit stream_w1_48_-44 --apply', said.getvalue())
        self.assertEqual(declined_streams(self.jw.reg, self.CELL), {'w1': 'culverted'})
        self.assertEqual(run('restore-stream', '48,-44', '--way', 'w1', '--reason', 'open'), 0)
        self.assertEqual(declined_streams(self.jw.reg, self.CELL), {})

    def test_missing_lidar_reopens_the_step_once_when_the_heights_are_there(self):
        """#739"""
        self.finished()
        note = json.dumps({'waiting': [], 'terrain': [], 'lidar': ['49,-44']})
        with mock.patch('stream_water.has_lidar', return_value=False) as has_lidar:
            self.jw.reg.change(Note(self.CELL, 'stream_pass', note, 'w1'))
            self.assertFalse(self.policy.check(self.CELL)['complete'])
            self.assertIn('pools wait on the lidar heights of cell 49,-44', N.format_next(self.task()))
            self.jw.seed(self.OTHER, ghost_ground=True)          # ground alone brings no heights
            self.assertEqual(self.task()['kind'], 'blocked')
            has_lidar.return_value = True
            self.assertEqual(self.task()['kind'], 'stream')
            has_lidar.assert_called_with(self.OTHER)
        self.nothing()
        self.assertEqual(self.task()['kind'], 'complete')

    def test_a_map_read_error_is_a_blocker_and_never_finishes_the_step(self):
        """#739"""
        self.finished()
        self.nothing()

        def broken(cell):
            raise ValueError('clip 3/4.geojson: unreadable')
        self.policy.evidence.waterways = broken
        report = self.policy.check(self.CELL)
        self.assertFalse(report['complete'])
        self.assertIn('map read error (stream water step unchecked): clip 3/4.geojson: unreadable',
                      report['blockers'])
        task = self.task()
        self.assertEqual(task['kind'], 'needs-prep')
        self.assertIn('map read error', N.format_next(task))

    def test_status_shows_the_pending_step(self):
        from cell_registry import _format_status
        self.finished()
        text = _format_status(self.jw.reg, '48,-44', policy=self.policy)
        self.assertIn('done=False', text)
        self.assertIn('not complete: stream w1: water step pending', text)


if __name__ == '__main__':
    unittest.main()
