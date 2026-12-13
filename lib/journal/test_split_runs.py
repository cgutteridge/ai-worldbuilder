"""Runs of touching shops built one plan at a time are found and regrouped on paper (#567)."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

import cell_features as CF
import split_runs as SR


def shop(i, *, tag='retail', gap=0, y=0):
    """A synthetic non-house item, shaped like footprint discovery's output."""
    x = i * 4 + i * gap
    return {'ref': f'w{i + 100}', 'label': f'Shop {i}', 'p': {'building': tag},
            'bbox': (x, y, x + 4, y + 6), 'area': 24}


def single_plans(items, skip=()):
    """One one-way plan per item: ``(way_plan, plan_ways)``."""
    way_plan = {it['ref'][1:]: it['ref'] for it in items if it['ref'] not in skip}
    return way_plan, {plan: [way] for way, plan in way_plan.items()}


class FindRuns(unittest.TestCase):
    def test_touching_shops_each_in_their_own_plan_are_a_split_run(self):
        items = [shop(i) for i in range(4)]
        way_plan, plan_ways = single_plans(items)
        runs = SR.find_runs(items, way_plan, plan_ways)
        self.assertEqual(len(runs), 1)
        self.assertEqual(runs[0]['kind'], 'split')
        self.assertEqual(runs[0]['refs'], ['w100', 'w101', 'w102', 'w103'])
        self.assertEqual(runs[0]['plans'], ['w100', 'w101', 'w102', 'w103'])

    def test_a_run_built_as_one_plan_is_not_reported(self):
        items = [shop(i) for i in range(3)]
        way_plan = {'100': 'w100', '101': 'w100', '102': 'w100'}
        self.assertEqual(SR.find_runs(items, way_plan, {'w100': ['100', '101', '102']}), [])

    def test_unbuilt_run_is_not_reported(self):
        self.assertEqual(SR.find_runs([shop(i) for i in range(3)], {}, {}), [])

    def test_one_plan_beside_unbuilt_shops_is_partial_and_gets_no_proposal(self):
        items = [shop(i) for i in range(3)]
        way_plan, plan_ways = single_plans(items, skip={'w101', 'w102'})
        runs = SR.find_runs(items, way_plan, plan_ways)
        self.assertEqual([r['kind'] for r in runs], ['partial'])
        self.assertEqual(SR.regroup_proposals(runs, items), [])

    def test_gap_breaks_a_run_but_different_ordinary_tags_join(self):
        apart = [shop(0), shop(1, gap=CF.TOUCH_GAP + 3)]
        way_plan, plan_ways = single_plans(apart)
        self.assertEqual(SR.find_runs(apart, way_plan, plan_ways), [])
        mixed = [shop(0), shop(1, tag='commercial')]
        way_plan, plan_ways = single_plans(mixed)
        self.assertEqual(SR.find_runs(mixed, way_plan, plan_ways)[0]['tag'], 'commercial+retail')

    def test_member_states(self):
        way_plan = {'100': 'a', '101': 'b', '102': 'b'}
        plan_ways = {'a': ['100'], 'b': ['101', '102']}
        covered = {'w103'}
        self.assertEqual(SR.member_state('w100', way_plan, plan_ways, covered), (SR.SINGLE, 'a'))
        self.assertEqual(SR.member_state('w101', way_plan, plan_ways, covered), (SR.MULTI, 'b'))
        self.assertEqual(SR.member_state('w103', way_plan, plan_ways, covered), (SR.OTHER, None))
        self.assertEqual(SR.member_state('w104', way_plan, plan_ways, covered), (SR.UNBUILT, None))


class RegroupProposals(unittest.TestCase):
    def propose(self, items, skip=(), covered=frozenset(), multi=None):
        way_plan, plan_ways = single_plans(items, skip=set(skip) | set(multi or ()))
        for way in multi or ():
            way_plan[way[1:]] = 'multi'
        if multi:
            plan_ways['multi'] = [w[1:] for w in multi]
        runs = SR.find_runs(items, way_plan, plan_ways, set(covered))
        return runs, SR.regroup_proposals(runs, items)

    def test_split_run_becomes_one_proposal_keyed_by_lowest_ref(self):
        items = [shop(i) for i in range(4)]
        _runs, proposals = self.propose(items)
        self.assertEqual(len(proposals), 1)
        p = proposals[0]
        self.assertEqual(p['id'], 'w100')
        self.assertEqual(p['refs'], ['w100', 'w101', 'w102', 'w103'])
        self.assertEqual(p['replaces'], ['w100', 'w101', 'w102', 'w103'])
        self.assertEqual((p['joins'], p['left_alone']), ([], []))
        self.assertEqual(p['cell_note'], 'retail (4 buildings)')

    def test_unbuilt_neighbours_join_without_being_replaced(self):
        items = [shop(i) for i in range(4)]
        _runs, proposals = self.propose(items, skip={'w103'})
        p = proposals[0]
        self.assertEqual(p['joins'], ['w103'])
        self.assertEqual(p['replaces'], ['w100', 'w101', 'w102'])
        self.assertIn('w103', p['refs'])

    def test_multi_way_and_other_builds_are_left_alone_and_split_the_run(self):
        items = [shop(i) for i in range(7)]
        # w102 and w103 sit in one two-way plan, w104 is covered by another builder.
        way_plan, plan_ways = single_plans(items, skip={'w102', 'w103', 'w104'})
        way_plan.update({'102': 'pair', '103': 'pair'})
        plan_ways['pair'] = ['102', '103']
        runs = SR.find_runs(items, way_plan, plan_ways, {'w104'})
        proposals = SR.regroup_proposals(runs, items)
        # Left of the barrier: w100, w101. Right: w105, w106. Neither side joins across it.
        self.assertEqual([p['refs'] for p in proposals], [['w100', 'w101'], ['w105', 'w106']])
        for p in proposals:
            self.assertEqual({a['ref']: a['state'] for a in p['left_alone']},
                             {'w102': SR.MULTI, 'w103': SR.MULTI, 'w104': SR.OTHER})

    def test_a_part_that_replaces_one_plan_is_not_proposed(self):
        items = [shop(i) for i in range(3)]
        _runs, proposals = self.propose(items, multi={'w101', 'w102'})
        self.assertEqual(proposals, [])

    def test_long_run_is_capped_and_every_part_replaces_two_plans(self):
        items = [shop(i) for i in range(45)]
        _runs, proposals = self.propose(items)
        self.assertGreaterEqual(len(proposals), 3)
        for p in proposals:
            self.assertLessEqual(len(p['refs']), CF.MAX_NONHOUSE_BUILDINGS)
            self.assertGreaterEqual(len(p['replaces']), 2)
        covered = [ref for p in proposals for ref in p['refs']]
        self.assertEqual(sorted(covered), sorted(it['ref'] for it in items))

    def test_output_is_deterministic(self):
        items = [shop(i) for i in range(45)]
        _a, first = self.propose(items)
        _b, second = self.propose(list(reversed(items)))
        self.assertEqual([p['refs'] for p in first], [p['refs'] for p in second])

    def test_report_lists_runs_and_proposals(self):
        items = [shop(i) for i in range(3)]
        runs, proposals = self.propose(items, skip={'w102'})
        text = SR.format_report({'runs': runs, 'proposals': proposals, 'skipped_plans': []})
        self.assertIn('split run, retail, 3 buildings', text)
        self.assertIn('proposal w100', text)
        self.assertIn('joins unbuilt w102', text)


class ApprovedBuilds(unittest.TestCase):
    def test_an_approved_plan_is_protected_and_splits_the_run(self):
        items = [shop(i) for i in range(5)]
        way_plan, plan_ways = single_plans(items)
        runs = SR.find_runs(items, way_plan, plan_ways, approved={'w102'})
        self.assertEqual({m['ref']: m['state'] for m in runs[0]['members']}['w102'], SR.PROTECTED)
        proposals = SR.regroup_proposals(runs, items)
        self.assertEqual([p['refs'] for p in proposals], [['w100', 'w101'], ['w103', 'w104']])
        for p in proposals:
            self.assertNotIn('w102', p['replaces'])
            self.assertEqual([a['state'] for a in p['left_alone']], [SR.PROTECTED])

    def test_an_approved_multi_way_plan_reads_as_protected(self):
        self.assertEqual(SR.member_state('w100', {'100': 'p'}, {'p': ['100', '101']}, set(), {'p'}),
                         (SR.PROTECTED, 'p'))

    def test_a_relation_ref_never_matches_a_way_plan(self):
        self.assertEqual(SR.member_state('r100', {'100': 'p'}, {'p': ['100']}, set()), (SR.UNBUILT, None))

    def test_nothing_protected_when_no_file(self):
        with tempfile.TemporaryDirectory() as root:
            self.assertEqual(SR.load_approved(root), {})

    def test_file_is_read_and_a_bad_file_is_an_error_not_silence(self):
        with tempfile.TemporaryDirectory() as root:
            reg = Path(root) / 'registry'
            reg.mkdir()
            (reg / SR.APPROVED_FILE).write_text(json.dumps(
                {'plans': {'w1': {'reason': 'owner: looks great', 'date': '2026-12-13'}}}))
            self.assertEqual(set(SR.load_approved(root)), {'w1'})
            (reg / SR.APPROVED_FILE).write_text('{not json')
            with self.assertRaises(ValueError):
                SR.load_approved(root)
            (reg / SR.APPROVED_FILE).write_text(json.dumps({'plans': ['w1']}))
            with self.assertRaises(ValueError):
                SR.load_approved(root)


if __name__ == '__main__':
    unittest.main()
