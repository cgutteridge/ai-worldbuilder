"""Combined non-house plans remain bounded, stable and safe to prepare repeatedly (#555)."""
from __future__ import annotations

import unittest
import json
from unittest import mock

import cell_features as CF
import cell_registry as CR
from cell_journal import Note, Undo
from cell_readiness import planned_here
from journal_testkit import JournalWorld


def shop(i, *, gap=0, street='High Street'):
    """A synthetic non-house item, shaped like footprint discovery's output."""
    x = i * 4 + gap
    return {'ref': f'w{i + 100}', 'label': f'Shop {i}',
            'p': {'building': 'retail', 'addr:street': street},
            'bbox': (x, 0, x + 4, 6), 'area': 24, 'portals': [], 'pictures': [], '_home': (0, 0)}


def packages(items):
    return CF._package_unbuilt(items, [], [], cell=(0, 0))


class CombinedNonhouses(unittest.TestCase):
    def test_legacy_note_defers_old_run_without_rewriting_or_claiming_coverage(self):
        items = packages([shop(i) for i in range(4)])
        with JournalWorld() as world:
            world.reg.change(Note((0, 0), 'plan_feature', 'retail (4 buildings)', 'w100'))
            before = world.reg.journal_path.read_bytes()
            for _ in range(2):
                groups = CR.candidate_groups(world.reg, (0, 0), items)
                self.assertEqual(groups['eligible'], [])
                self.assertEqual([g['refs'] for g in groups['deferred']], [['w101', 'w102', 'w103']])
                self.assertIn('w100', groups['deferred'][0]['reason'])
                self.assertEqual(CR.record_feature_candidates(world.reg, '0,0', items), [])
            self.assertEqual(planned_here(world.reg, (0, 0)), {'w100'})
            self.assertEqual(world.reg.journal_path.read_bytes(), before)

    def test_legacy_run_crosses_cap_chunks_and_leaves_unrelated_new_candidates(self):
        # The new touching shop cannot be distinguished from old members; defer
        # it visibly, while a nearby disconnected run remains eligible.
        old_and_new = [shop(i) for i in range(42)]
        unrelated = [shop(80), shop(81)]
        items = packages(old_and_new + unrelated)
        with JournalWorld() as world:
            world.reg.change(Note((0, 0), 'plan_feature', 'retail (41 buildings)', 'w100'))
            groups = CR.candidate_groups(world.reg, (0, 0), items)
            self.assertEqual([g['refs'] for g in groups['eligible']], [['w180', 'w181']])
            self.assertEqual({ref for g in groups['deferred'] for ref in g['refs']},
                             {s['ref'] for s in old_and_new} - {'w100'})
            self.assertTrue(all(len(g['refs']) <= 20 for g in groups['deferred']))
            self.assertNotIn('w141', planned_here(world.reg, (0, 0)))
            self.assertEqual([r['id'] for r in CR.record_feature_candidates(world.reg, '0,0', items)], ['w180'])
            self.assertEqual(CR.record_feature_candidates(world.reg, '0,0', items), [])
            self.assertEqual([n['body'] for n in world.reg.notes((0, 0), kinds=('plan_feature',))][0],
                             'retail (41 buildings)')

    def test_legacy_missing_anchor_keeps_uncertainty_visible_for_single_candidates(self):
        church = shop(90)
        church['p']['building'] = 'church'
        items = packages([shop(1), shop(80), church])
        with JournalWorld() as world:
            world.reg.change(Note((0, 0), 'plan_feature', 'retail (4 buildings)', 'w100'))
            groups = CR.candidate_groups(world.reg, (0, 0), items)
            self.assertEqual([g['refs'] for g in groups['eligible']], [['w190']])
            self.assertEqual({ref for g in groups['deferred'] for ref in g['refs']}, {'w101', 'w180'})
            self.assertEqual(planned_here(world.reg, (0, 0)), {'w100'})

    def test_legacy_missing_middle_does_not_release_disconnected_old_members(self):
        items = packages([shop(0), shop(2), shop(3)])
        with JournalWorld() as world:
            world.reg.change(Note((0, 0), 'plan_feature', 'retail (4 buildings)', 'w100'))
            groups = CR.candidate_groups(world.reg, (0, 0), items)
            self.assertEqual(groups['eligible'], [])
            self.assertEqual({ref for g in groups['deferred'] for ref in g['refs']}, {'w102', 'w103'})
            self.assertEqual(CR.record_feature_candidates(world.reg, '0,0', items), [])

    def test_legacy_reservation_releases_after_undo_or_dismissal(self):
        items = packages([shop(i) for i in range(25)])
        for undone in (False, True):
            with self.subTest(undone=undone), JournalWorld() as world:
                world.reg.change(Note((0, 0), 'plan_feature', 'retail (25 buildings)', 'w100'))
                if undone:
                    world.build('w100', 'feature', {(1, 60, 1): 'minecraft:stone'})
                    world.reg.change(Undo('w100'), world.apply)
                else:
                    world.reg.change(Note((0, 0), 'plan_feature-dismiss', 'retired plan', 'w100'))
                self.assertEqual(CR.candidate_groups(world.reg, (0, 0), items),
                                 {'eligible': items, 'deferred': []})
                self.assertEqual([r['id'] for r in CR.record_feature_candidates(world.reg, '0,0', items)],
                                 ['w100', 'w112'])
                self.assertEqual(CR.record_feature_candidates(world.reg, '0,0', items), [])

    def test_legacy_live_dismissed_build_stays_reserved(self):
        items = packages([shop(i) for i in range(4)])
        with JournalWorld() as world:
            world.reg.change(Note((0, 0), 'plan_feature', 'retail (4 buildings)', 'w100'))
            world.build('w100', 'feature', {(1, 60, 1): 'minecraft:stone'})
            world.reg.change(Note((0, 0), 'plan_feature-dismiss', 'retain live build', 'w100'))
            groups = CR.candidate_groups(world.reg, (0, 0), items)
            self.assertEqual(groups['eligible'], [])
            self.assertEqual([g['refs'] for g in groups['deferred']], [['w101', 'w102', 'w103']])

    def test_legacy_label_with_exact_spec_keeps_new_neighbour_eligible(self):
        items = packages([shop(i) for i in range(5)])
        for custom in (False, True):
            with self.subTest(custom=custom), JournalWorld() as world:
                world.reg.change(Note((0, 0), 'plan_feature', 'retail (4 buildings)', 'w100'))
                path = world.root / 'custom.json' if custom else world.root / 'site' / 'builds' / 'w100.json'
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(json.dumps({'name': 'w100', 'ways': {str(i): str(i) for i in range(100, 104)}}))
                if custom:
                    world.build('w100', 'feature', {(1, 60, 1): 'minecraft:stone'},
                                meta={'builder_name': 'feature_build', 'spec_path': str(path)})
                groups = CR.candidate_groups(world.reg, (0, 0), items)
                self.assertEqual([g['refs'] for g in groups['eligible']], [['w104']])
                self.assertEqual(groups['deferred'], [])

    def test_new_refs_note_keeps_new_neighbour_eligible(self):
        items = packages([shop(i) for i in range(5)])
        with JournalWorld() as world:
            CR.record_feature_candidates(world.reg, '0,0', packages([shop(i) for i in range(4)]))
            groups = CR.candidate_groups(world.reg, (0, 0), items)
            self.assertEqual([g['refs'] for g in groups['eligible']], [['w104']])
            self.assertEqual(groups['deferred'], [])

    def test_local_readiness_retains_anchor_before_deferring_legacy_run(self):
        from types import SimpleNamespace
        from readiness_evidence import LocalEvidence
        items = packages([shop(i) for i in range(4)] + [shop(80)])
        with JournalWorld() as world:
            world.reg.change(Note((0, 0), 'plan_feature', 'retail (4 buildings)', 'w100'))
            evidence = LocalEvidence(world.root)
            evidence._index = SimpleNamespace(areas=[], buildings=[], streets=[])
            with mock.patch.object(CF, 'footprint_progress', return_value={'unbuilt': items}):
                candidates = evidence.candidates(world.reg, (0, 0))
            self.assertEqual([g['refs'] for g in candidates], [['w180']])
            self.assertEqual([g['refs'] for g in evidence.deferred((0, 0))], [['w101', 'w102', 'w103']])

    def test_cap_even_split_and_stable_ids(self):
        items = [shop(i) for i in range(41)]
        first = packages(items)
        self.assertTrue(all(len(row['refs']) <= 20 for row in first))
        self.assertEqual(sorted(ref for row in first for ref in row['refs']), sorted(i['ref'] for i in items))
        self.assertEqual([(CR.candidate_plan_id(row), row['refs']) for row in first],
                         [(CR.candidate_plan_id(row), row['refs']) for row in packages(items[::-1])])
        self.assertEqual(sorted(len(row['refs']) for row in packages(items[:21])), [10, 11])

    def test_natural_gap_and_street_change_beat_even_split(self):
        for street_change in (False, True):
            items = [shop(i, gap=int(i >= 8 and not street_change),
                          street='Side Street' if i >= 8 and street_change else 'High Street')
                     for i in range(25)]
            self.assertEqual([len(row['refs']) for row in packages(items)], [8, 17])

    def test_corner_and_break_near_the_end_are_kept(self):
        items = [shop(i) for i in range(25)]
        for i in range(10, 25):
            items[i]['bbox'] = (36, (i - 9) * 6, 40, (i - 8) * 6)
        self.assertEqual(sorted(len(row['refs']) for row in packages(items)), [10, 15])
        items = [shop(i, gap=int(i >= 5)) for i in range(25)]
        self.assertEqual([len(row['refs']) for row in packages(items)], [5, 20])

    def test_prepared_group_records_all_refs_and_repeat_is_idempotent(self):
        items = packages([shop(i) for i in range(11)])
        with JournalWorld() as world:
            self.assertEqual([row['id'] for row in CR.record_feature_candidates(world.reg, '0,0', items)], ['w100'])
            self.assertTrue(set(items[0]['refs']) <= planned_here(world.reg, (0, 0)))
            self.assertEqual(CR.record_feature_candidates(world.reg, '0,0', items), [])
            self.assertEqual(len(world.reg.notes((0, 0), kinds=('plan_feature',))), 1)

    def test_existing_plan_splits_remaining_connected_runs_without_replanning_it(self):
        items = packages([shop(i) for i in range(11)])
        with JournalWorld() as world:
            world.reg.change(Note((0, 0), 'plan_feature', 'Grandfathered shop', 'w105'))
            left = CR.drop_covered_candidates(world.reg, (0, 0), items)
            self.assertEqual([row['refs'] for row in left],
                             [[f'w{i}' for i in range(100, 105)], [f'w{i}' for i in range(106, 111)]])
            self.assertEqual([row['id'] for row in CR.record_feature_candidates(world.reg, '0,0', items)],
                             ['w100', 'w106'])
            self.assertEqual(CR.record_feature_candidates(world.reg, '0,0', items), [])

    def test_built_middle_is_excluded_by_footprint_coverage(self):
        from types import SimpleNamespace
        buildings = []
        for i in range(5):
            buildings.append(([[(i * 6, 0), (i * 6 + 6, 0), (i * 6 + 6, 6), (i * 6, 6)]],
                              {'building': 'retail', 'osm_way_id': str(i + 100)}))
        covered = {(x, z) for x in range(12, 18) for z in range(6)}
        with mock.patch.object(CF, 'for_footprint', return_value=[]), \
                mock.patch.object(CF, 'pictures_for', return_value=[]):
            result = CF.footprint_progress(0, 0, idx=SimpleNamespace(buildings=buildings, streets=[]), covered=covered)
        self.assertEqual([row['refs'] for row in result['unbuilt']], [['w100', 'w101'], ['w103', 'w104']])

    def test_prepare_registers_combined_plan_and_passes_readiness_without_spec(self):
        from cell_preparation import prepare_cell
        from journal_testkit import RegistryEvidence
        items = packages([shop(i) for i in range(4)])
        with JournalWorld() as world, \
                mock.patch.object(CF, 'clip_coverage', return_value=1.), \
                mock.patch.object(CR, 'propose_feature_candidates', return_value=items):
            world.seed((0, 0), ground=True)
            result = prepare_cell(world.reg, RegistryEvidence(), (0, 0), apply=True, check_lock=lambda: None)
            self.assertTrue(result['ready'], result['blockers'])
            self.assertEqual([f.id for f in world.reg.cell((0, 0)).features], ['w100'])
            result = prepare_cell(world.reg, RegistryEvidence(), (0, 0), apply=True, check_lock=lambda: None)
            self.assertTrue(result['ready'], result['blockers'])
            self.assertEqual(len(world.reg.notes((0, 0), kinds=('plan_feature',))), 1)

    def test_undone_and_dismissed_plans_can_join_a_combined_run(self):
        items = packages([shop(i) for i in range(4)])
        for undone in (False, True):
            with self.subTest(undone=undone), JournalWorld() as world:
                world.reg.change(Note((0, 0), 'plan_feature', 'Old shop', 'w101'))
                if undone:
                    world.build('w101', 'feature', {(5, 60, 1): 'minecraft:stone'})
                    world.reg.change(Undo('w101'), world.apply)
                else:
                    world.reg.change(Note((0, 0), 'plan_feature-dismiss', 'retired plan', 'w101'))
                self.assertEqual([r['refs'] for r in CR.drop_covered_candidates(world.reg, (0, 0), items)],
                                 [items[0]['refs']])
                self.assertEqual([r['id'] for r in CR.record_feature_candidates(world.reg, '0,0', items)], ['w100'])
                self.assertEqual([f.id for f in world.reg.cell((0, 0)).features], ['w100'])
                self.assertEqual(CR.record_feature_candidates(world.reg, '0,0', items), [])

    def test_existing_spec_and_live_dismissed_build_remain_grandfathered(self):
        items = packages([shop(i) for i in range(4)])
        with JournalWorld() as world:
            directory = world.root / 'site' / 'builds'
            directory.mkdir(parents=True)
            (directory / 'old.json').write_text(json.dumps({'name': 'old', 'ways': {'100': 'a', '101': 'b'}}))
            world.reg.change(Note((0, 0), 'plan_feature', 'Old combined plan', 'old'))
            world.build('old', 'feature', {(1, 60, 1): 'minecraft:stone'})
            world.reg.change(Note((0, 0), 'plan_feature-dismiss', 'keep until undone', 'old'))
            left = CR.drop_covered_candidates(world.reg, (0, 0), items)
            self.assertEqual([r['refs'] for r in left], [['w102', 'w103']])

    def test_undone_large_plan_is_fully_replaced_by_capped_groups(self):
        from plan_refs import covered_by_plans
        for old in ('old', 'w100'):
            with self.subTest(old=old), JournalWorld() as world:
                directory = world.root / 'site' / 'builds'
                directory.mkdir(parents=True)
                path = directory / f'{old}.json'
                path.write_text(json.dumps({'name': old, 'ways': {str(i): str(i) for i in range(100, 125)}}))
                world.reg.change(Note((0, 0), 'plan_feature', 'Old large plan', old))
                world.build(old, 'feature', {(1, 60, 1): 'minecraft:stone'},
                            meta={'builder_name': 'feature_build', 'spec_path': str(path)})
                world.reg.change(Undo(old), world.apply)
                items = packages([shop(i) for i in range(25)])
                recorded = CR.record_feature_candidates(world.reg, '0,0', items)
                self.assertEqual([r['id'] for r in recorded], ['w100', 'w112'])
                self.assertEqual([f.id for f in world.reg.cell((0, 0)).features], ['w100', 'w112'])
                self.assertEqual(CR.record_feature_candidates(world.reg, '0,0', items), [])
                self.assertEqual(covered_by_plans(world.root, ['w100'], registry=world.reg, cells=[(0, 0)]),
                                 set(items[0]['refs']))

    def test_landed_plan_uses_its_recorded_spec_path_for_grandfathering(self):
        items = packages([shop(i) for i in range(4)])
        with JournalWorld() as world:
            path = world.root / 'custom-spec.json'
            path.write_text(json.dumps({'name': 'custom', 'ways': {'100': 'a', '101': 'b'}}))
            world.build('custom', 'feature', {(1, 60, 1): 'minecraft:stone'},
                        meta={'builder_name': 'feature_build', 'spec_path': str(path)})
            self.assertEqual([r['refs'] for r in CR.drop_covered_candidates(world.reg, (0, 0), items)],
                             [['w102', 'w103']])
