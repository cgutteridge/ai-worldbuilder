"""Combined coverage and mechanical patch retirement over synthetic journals."""
from __future__ import annotations

import json
import unittest
from contextlib import nullcontext
from unittest import mock

import cell_registry
import cellmath
import registry_next
from cell_journal import AIR, Build, CellRegistry, Note, Undo
from cell_readiness import ReadinessPolicy
from journal_testkit import JournalWorld, RegistryEvidence


class PlanLifecycleTest(unittest.TestCase):
    cell = (48, -44)

    def setUp(self):
        self.jw = JournalWorld()
        self.jw.__enter__()
        self.addCleanup(self.jw.__exit__)
        cellmath.reload_grid({'cell': {'size': 128, 'home': list(self.cell)}})
        self.addCleanup(cellmath.reload_grid)
        self.reg = self.jw.reg
        self.x, self.z, _x1, _z1 = cellmath.bounds(self.cell)
        self.jw.seed(self.cell, ghost_ground=True)
        self.builds = self.jw.root / 'site' / 'builds'
        self.builds.mkdir(parents=True)
        self.evidence = RegistryEvidence()
        self.evidence.facts = lambda c: {'revision': 'fixture', 'clip_coverage': 1.,
                                       'aerial_coverage': 1., 'lidar_missing': []}
        self.evidence.candidates = lambda reg, cell: []
        self.policy = ReadinessPolicy(self.reg, self.evidence)

    def spec(self, plan, refs):
        (self.builds / f'{plan}.json').write_text(json.dumps({'ways': dict.fromkeys(refs, {})}))

    def planned(self, plan, refs=None):
        body = plan + ('\nrefs: ' + ','.join(refs) if refs else '')
        self.reg.change(Note(self.cell, 'plan_feature', body, plan))

    def features(self, reg=None):
        return {f.id: f for f in (reg or self.reg).cell(self.cell).features}

    def combined(self):
        self.planned('w2')
        self.planned('w3')
        self.spec('w1', ['1', '2', '3'])
        return self.jw.build('w1', 'feature', {(self.x + 4, 65, self.z): 'minecraft:bricks'}, cell=self.cell)

    def patch(self, *, state=AIR, columns=2):
        self.planned('old_patch')
        positions = {(self.x + i, 61, self.z): state for i in range(columns)}
        build = self.jw.build('old_patch', 'feature', positions, cell=self.cell)
        undo = self.reg.change(Undo('old_patch'), self.jw.apply)
        return build, undo

    def regenerated(self, *, columns=2, legacy=True):
        # Simulate the historical journal before post-ground retirement existed.
        context = mock.patch('plan_lifecycle.retirement_candidates', return_value={}) if legacy else nullcontext()
        with context:
            receipt = self.jw.build('ground_redo', 'ground',
                                    {(self.x + i, 60, self.z): 'minecraft:grass_block' for i in range(columns)},
                                    cell=self.cell)
        if legacy:
            self.reg = self.jw.reg = CellRegistry(self.jw.root, self.jw.blocks)
            self.policy = ReadinessPolicy(self.reg, self.evidence)
        return receipt

    def test_combined_members_are_built_with_durable_cover_and_undo_restores_obligations(self):
        self.combined()
        for member in ('w2', 'w3'):
            self.assertEqual((self.features()[member].status, self.features()[member].covered_by), ('built', 'w1'))
        entry = self.reg.entries(plan='w1')[0]
        self.assertEqual(entry.meta['covered_features'], {'48,-44': ['w2', 'w3']})
        # The recorded build, rather than a later hand-off edit, owns the claim.
        self.spec('w1', ['1'])
        fresh = CellRegistry(self.jw.root, self.jw.blocks)
        self.assertEqual(self.features(fresh)['w2'].covered_by, 'w1')
        self.reg.change(Undo('w1'), self.jw.apply)
        self.assertEqual(self.features()['w2'].status, 'planned')
        self.assertIsNone(self.features()['w2'].covered_by)

    def test_partial_group_and_genuinely_unbuilt_plan_still_block_with_covered_diagnostic(self):
        self.planned('partial', ['w3', 'w4'])
        self.planned('unbuilt')
        self.combined()
        self.assertEqual(self.features()['partial'].status, 'planned')
        report = self.policy.check(self.cell, 'ground', require_validation=False)
        refusal = next(b for b in report['blockers'] if b.startswith('planned features must land'))
        self.assertIn('before ground: partial, unbuilt', refusal)
        self.assertIn('covered by built plan: w2 -> w1, w3 -> w1', refusal)
        self.assertNotIn('feature w2=', self.reg.cell(self.cell).left)

    def test_unbuilt_refusal_keeps_existing_behavior(self):
        self.planned('hall')
        self.assertIn('planned features must land before ground: hall',
                      self.policy.check(self.cell, 'ground', require_validation=False)['blockers'])

    def test_overlap_diagnostics_name_only_the_actual_covering_build(self):
        self.combined()
        self.planned('partial', ['w2', 'w4'])
        self.spec('partial', ['2', '4'])
        rows = cell_registry.landed_overlaps(self.reg)['partial']
        self.assertEqual([row['landed'] for row in rows], ['w1'])

    def test_mismatched_combined_build_does_not_cover_members(self):
        self.planned('w2')
        self.spec('w1', ['1', '2'])
        self.reg.change(Build('w1', 'feature', {(self.x, 65, self.z): 'minecraft:bricks'}, cell=self.cell),
                        lambda writes: None)
        self.assertEqual(self.features()['w2'].status, 'planned')

    def test_later_preparation_reopens_a_covered_member(self):
        self.combined()
        self.planned('w2')
        self.assertEqual(self.features()['w2'].status, 'planned')

    def test_later_spec_edit_cannot_add_coverage_without_a_build(self):
        self.planned('w2')
        self.spec('w1', ['1'])
        self.jw.build('w1', 'feature', {(self.x + 4, 65, self.z): 'minecraft:bricks'}, cell=self.cell)
        self.assertEqual(self.reg.entries(plan='w1')[0].meta['covered_features'], {})
        self.spec('w1', ['1', '2'])
        fresh = CellRegistry(self.jw.root, self.jw.blocks)
        member = self.features(fresh)['w2']
        self.assertEqual(member.status, 'planned')
        self.assertIsNone(member.covered_by)

    def test_legacy_combined_build_recovers_full_coverage(self):
        self.combined()
        path = self.jw.root / 'registry' / 'journal.jsonl'
        rows = [json.loads(line) for line in path.read_text().splitlines()]
        for row in rows:
            row.get('meta', {}).pop('covered_features', None)
        path.write_text(''.join(json.dumps(row) + '\n' for row in rows))
        fresh = CellRegistry(self.jw.root, self.jw.blocks)
        self.assertEqual(self.features(fresh)['w2'].covered_by, 'w1')

    def test_retired_candidate_reports_evidence_read_only_and_dismisses_as_superseded(self):
        build, undo = self.patch()
        ground = self.regenerated()
        feature = self.features()['old_patch']
        self.assertEqual(feature.status, 'retired-candidate')
        self.assertEqual(feature.retirement['undo_seq'], undo.seq)
        self.assertEqual(feature.retirement['ground_seq'], ground.seq)
        before = (self.jw.root / 'registry' / 'journal.jsonl').read_bytes()
        status = cell_registry._format_status(self.reg, '48,-44', policy=self.policy)
        task = registry_next.next_task(self.reg, policy=self.policy, cell=self.cell)
        self.assertEqual(task['kind'], 'retired-candidate')
        for text in (status, registry_next.format_next(task)):
            self.assertIn('retired-candidate', text)
            self.assertIn(f'undone by seq {undo.seq}', text)
            self.assertIn(f'ground redo ground_redo seq {ground.seq}', text)
        self.assertEqual((self.jw.root / 'registry' / 'journal.jsonl').read_bytes(), before)
        self.assertFalse(any(b.startswith('planned features must land') for b in
                             self.policy.check(self.cell, 'ground', require_validation=False)['blockers']))
        self.reg.change(Note(self.cell, 'plan_feature-dismiss', 'superseded', 'old_patch'))
        note = self.reg.notes(self.cell, kinds=('plan_feature-dismiss',))[-1]
        self.assertIn(f'patch build seq {build.seq}', note['body'])
        self.assertIn(f'undone by seq {undo.seq}', note['body'])
        self.assertNotIn('old_patch', self.features())

    def test_successful_ground_apply_records_supersession_without_owner_step(self):
        self.patch()
        self.regenerated(legacy=False)
        self.assertNotIn('old_patch', self.features())
        self.assertIn('superseded:', self.reg.notes(self.cell, kinds=('plan_feature-dismiss',))[-1]['body'])

    def test_partial_ground_ordinary_undone_feature_and_new_plan_do_not_retire(self):
        self.patch()
        self.regenerated(columns=1)
        self.assertEqual(self.features()['old_patch'].status, 'planned')
        self.regenerated()
        self.planned('old_patch')
        self.assertEqual(self.features()['old_patch'].status, 'planned')
        self.jw.build('building', 'feature', {(self.x + 5, 65, self.z): 'minecraft:bricks'}, cell=self.cell)
        self.reg.change(Undo('building'), self.jw.apply)
        self.jw.build('ground_after_building', 'ground', {(self.x + 5, 60, self.z): 'minecraft:grass_block'}, cell=self.cell)
        self.assertEqual(self.features()['building'].status, 'planned')

    def test_revived_undo_cannot_retire_patch(self):
        build, undo = self.patch()
        self.regenerated()
        self.reg.revive([build.seq], undo_seq=undo.seq)
        self.assertEqual(self.features()['old_patch'].status, 'built')
        self.assertIsNone(self.features()['old_patch'].retirement)

    def test_removal_above_the_ground_surface_is_not_a_retirable_ground_patch(self):
        self.planned('demolition')
        self.jw.build('demolition', 'feature', {(self.x, 70, self.z): AIR}, cell=self.cell)
        self.reg.change(Undo('demolition'), self.jw.apply)
        self.regenerated(legacy=False)
        self.assertEqual(self.features()['demolition'].status, 'planned')

    def test_ground_clear_without_regenerated_surface_does_not_retire_patch(self):
        self.patch()
        self.jw.build('ground_clear', 'ground', {(self.x + i, 60, self.z): AIR for i in range(2)}, cell=self.cell)
        self.assertEqual(self.features()['old_patch'].status, 'planned')


if __name__ == '__main__':
    unittest.main()
