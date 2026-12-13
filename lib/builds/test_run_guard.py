"""A plan that covers only part of a touching run of shops is refused unless a reason is recorded (#567)."""
from __future__ import annotations

import io
import unittest
from contextlib import redirect_stdout
from unittest import mock

import cell_features as CF
import feature_build as F
import feature_spec as FS
import run_guard as RG
from feature_build_fixtures import (
    _StoneWorld, build_spec, start_lidar_fixture as setUpModule, stop_lidar_fixture as tearDownModule,
)


def rect(x0, z0, w=5, d=6):
    return [[(x0, z0), (x0 + w, z0), (x0 + w, z0 + d), (x0, z0 + d), (x0, z0)]]


def building(way, x0, *, tag='retail', z0=20, w=5):
    return rect(x0, z0, w=w), {'osm_way_id': str(way), 'building': tag}


def relation(rel, x0, *, tag='retail', z0=20, w=5):
    """A relation building: no ``osm_way_id``, so the spec keys it by the relation id."""
    return rect(x0, z0, w=w), {'osm_id': str(rel), 'building': tag}


class FakeIndex:
    """The slice of OSMIndex the guard and Build read."""

    def __init__(self, buildings):
        self.buildings = buildings
        self.streets, self.street_props, self.areas = [], [], []

    def cells(self):
        out = {}
        for i, (rings, _props) in enumerate(self.buildings):
            xs = [x for x, _ in rings[0]]
            zs = [z for _, z in rings[0]]
            for x in range(min(xs), max(xs)):
                for z in range(min(zs), max(zs)):
                    out[(x, z)] = i
        return out


def row(count, *, first=100, tag='retail', start=10):
    """``count`` retail buildings side by side, 5 columns apart (touching)."""
    return [building(first + i, start + i * 5, tag=tag) for i in range(count)]


class SplitRuns(unittest.TestCase):
    def test_plan_with_part_of_a_run_is_flagged(self):
        runs = RG.split_runs(FakeIndex(row(3)), {'100': 'A'})
        self.assertEqual(runs, [{'tag': 'retail', 'in_plan': ['w100'], 'outside': ['w101', 'w102']}])

    def test_plan_covering_the_whole_run_is_not_flagged(self):
        self.assertEqual(RG.split_runs(FakeIndex(row(3)), {'100': 'A', '101': 'B', '102': 'C'}), [])

    def test_run_over_the_cap_is_left_to_the_planner(self):
        count = CF.MAX_NONHOUSE_BUILDINGS + 1
        self.assertEqual(RG.split_runs(FakeIndex(row(count)), {'100': 'A'}), [])
        self.assertEqual(len(RG.split_runs(FakeIndex(row(CF.MAX_NONHOUSE_BUILDINGS)), {'100': 'A'})), 1)

    def test_houses_other_tags_and_distant_buildings_are_ignored(self):
        near = [building(100, 10), building(101, 15, tag='house'), building(102, 20, tag='commercial'),
                building(103, 25 + CF.TOUCH_GAP + 4)]
        self.assertEqual(RG.split_runs(FakeIndex(near), {'100': 'A'}), [])

    def test_mixed_tags_join_but_civic_and_landmark_neighbours_stay_out(self):
        for excluded in ('church', 'civic', 'school', 'university'):
            with self.subTest(excluded=excluded):
                idx = FakeIndex([building(100, 10), building(101, 15, tag='yes'),
                                 building(102, 20, tag=excluded)])
                runs = RG.split_runs(idx, {'100': 'A'})
                self.assertEqual(runs, [{'tag': 'retail+yes', 'in_plan': ['w100'], 'outside': ['w101']}])
                self.assertEqual(RG.split_runs(idx, {'100': 'A', '101': 'B'}), [])

    def test_relation_buildings_match_the_spec_by_their_id(self):
        index = FakeIndex([relation(366200, 10), building(101, 15), building(102, 20)])
        # The spec keys the relation by its id: it is in the plan, not outside it.
        runs = RG.split_runs(index, {'366200': 'A', '101': 'B'})
        self.assertEqual(runs, [{'tag': 'retail', 'in_plan': ['r366200', 'w101'], 'outside': ['w102']}])
        # A spec made only of relations still sees its run.
        self.assertEqual(len(RG.split_runs(index, {'366200': 'A'})), 1)
        self.assertEqual(RG.split_runs(index, {'366200': 'A', '101': 'B', '102': 'C'}), [])

    def test_a_sliver_in_the_plan_is_kept_and_a_gap_of_one_still_touches(self):
        sliver = building(100, 10, w=1)  # 1 x 6 columns, but the plan owns it
        neighbour = building(101, 11 + CF.TOUCH_GAP)
        runs = RG.split_runs(FakeIndex([sliver, neighbour]), {'100': 'A'})
        self.assertEqual([r['outside'] for r in runs], [['w101']])
        apart = building(101, 11 + CF.TOUCH_GAP + 1)
        self.assertEqual(RG.split_runs(FakeIndex([sliver, apart]), {'100': 'A'}), [])

    def test_slivers_outside_the_plan_do_not_make_a_run(self):
        sliver = building(101, 15, w=1)  # 1 x 6 columns: under the minimum
        self.assertEqual(RG.split_runs(FakeIndex([building(100, 10), sliver]), {'100': 'A'}), [])


class Guard(unittest.TestCase):
    runs = [{'tag': 'retail', 'in_plan': ['w100'], 'outside': ['w101']}]

    def test_refuses_without_a_reason_and_names_both_sides(self):
        with self.assertRaises(SystemExit) as cm:
            RG.guard_run_split(self.runs, {})
        self.assertIn('w100', str(cm.exception))
        self.assertIn('w101', str(cm.exception))
        self.assertIn('allow_run_split', str(cm.exception))

    def test_a_recorded_reason_allows_it_and_is_printed(self):
        out = io.StringIO()
        with redirect_stdout(out):
            RG.guard_run_split(self.runs, {'allow_run_split': 'owner wants this unit apart'})
        self.assertIn('owner wants this unit apart', out.getvalue())

    def test_no_runs_never_refuses(self):
        RG.guard_run_split([], {})

    def test_command_line_reason_allows_it_without_a_spec_key(self):
        out = io.StringIO()
        with redirect_stdout(out):
            RG.guard_run_split(self.runs, {}, 'owner wants this unit apart')
        self.assertIn('allowed: owner wants this unit apart', out.getvalue())

    def test_command_line_reason_wins_over_the_spec_key(self):
        out = io.StringIO()
        with redirect_stdout(out):
            RG.guard_run_split(self.runs, {'allow_run_split': 'spec reason'}, 'flag reason')
        self.assertIn('flag reason', out.getvalue())
        self.assertNotIn('spec reason', out.getvalue())

    def test_blank_command_line_reason_still_refuses(self):
        with self.assertRaises(SystemExit):
            RG.guard_run_split(self.runs, {}, '   ')

    def test_refusal_names_the_flag(self):
        with self.assertRaises(SystemExit) as cm:
            RG.guard_run_split(self.runs, {})
        self.assertIn('--allow-run-split', str(cm.exception))

    def test_spec_key_must_be_a_string(self):
        import json
        import tempfile
        from pathlib import Path
        from feature_build_fixtures import valid_spec
        spec = valid_spec()
        spec['allow_run_split'] = True
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'spec.json'
            path.write_text(json.dumps(spec))
            with self.assertRaises(SystemExit):
                FS.load_spec(path)


class ThroughRun(unittest.TestCase):
    """``run()`` itself refuses, on a dry run, before the roof guard, the preview or any apply."""

    def write_spec(self, extra=None):
        import json
        import tempfile
        from pathlib import Path
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        spec = build_spec()
        spec.update(extra or {})
        path = Path(tmp.name) / 'unit_feature.json'
        path.write_text(json.dumps(spec))
        return path

    def run_dry(self, path, runs):
        plan = mock.Mock(summary=lambda: {}, roof_gaps=[], run_split=runs)
        with mock.patch.object(F, 'build', return_value=plan), \
                mock.patch.object(F, 'guard_closed_roof') as roof, \
                mock.patch.object(F, 'preview') as preview, \
                mock.patch.object(F, 'apply') as apply, \
                redirect_stdout(io.StringIO()):
            try:
                F.run(path, do_apply=False, footprints={'A': {(1, 1)}}, world=object())
                refused = False
            except SystemExit:
                refused = True
        return refused, roof, preview, apply

    runs = [{'tag': 'retail', 'in_plan': ['w99'], 'outside': ['w98']}]

    def test_split_plan_is_refused_before_anything_else(self):
        refused, roof, preview, apply = self.run_dry(self.write_spec(), self.runs)
        self.assertTrue(refused)
        roof.assert_not_called()
        preview.assert_not_called()
        apply.assert_not_called()

    def test_recorded_reason_lets_the_run_continue(self):
        refused, roof, _preview, apply = self.run_dry(
            self.write_spec({'allow_run_split': 'owner keeps this unit apart'}), self.runs)
        self.assertFalse(refused)
        roof.assert_called_once()
        apply.assert_called_once()

    def test_flag_reason_lets_the_run_continue_without_editing_the_spec(self):
        plan = mock.Mock(summary=lambda: {}, roof_gaps=[], run_split=self.runs)
        with mock.patch.object(F, 'build', return_value=plan), \
                mock.patch.object(F, 'guard_closed_roof'), mock.patch.object(F, 'preview'), \
                mock.patch.object(F, 'apply') as apply, redirect_stdout(io.StringIO()):
            F.run(self.write_spec(), do_apply=False, footprints={'A': {(1, 1)}}, world=object(),
                  allow_run_split='owner keeps this unit apart')
        apply.assert_called_once()

    def test_no_split_continues(self):
        refused, _roof, _preview, apply = self.run_dry(self.write_spec(), [])
        self.assertFalse(refused)
        apply.assert_called_once()


class ThroughBuild(unittest.TestCase):
    """Build records the split from the index it already loads, so run() can refuse on a dry run."""

    def plan(self, buildings, ways):
        spec = build_spec()
        spec['ways'] = ways
        spec['storeys'] = {label: 2 for label in ways.values()}
        spec['roofs'] = {label: {'kind': 'flat', 'material': 'smooth_stone'} for label in ways.values()}
        spec['groups'] = [{'nos': sorted(ways.values()), 'front': 'S', 'mode': 'each'}]
        with mock.patch.object(F.osm_footprints, 'OSMIndex', return_value=FakeIndex(buildings)), \
                mock.patch.object(F.osm_footprints, 'guard', return_value={'outside': {}}), \
                redirect_stdout(io.StringIO()):
            return spec, F.Build(spec, world=_StoneWorld()).build()

    def test_single_shop_beside_a_neighbour_records_the_split(self):
        spec, plan = self.plan(row(2), {'100': 'A'})
        self.assertEqual([r['outside'] for r in plan.run_split], [['w101']])
        with self.assertRaises(SystemExit):
            RG.guard_run_split(plan.run_split, spec)

    def test_the_whole_run_as_one_plan_passes(self):
        spec, plan = self.plan(row(2), {'100': 'A', '101': 'B'})
        self.assertEqual(plan.run_split, [])
        RG.guard_run_split(plan.run_split, spec)


if __name__ == '__main__':
    unittest.main()
