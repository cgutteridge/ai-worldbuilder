"""A sliver of ground between two shops of one plan is closed; open ground is left alone (#567, I-084)."""
from __future__ import annotations

import io
import unittest
from contextlib import redirect_stdout

import party_gaps as PG
from test_run_guard import FakeIndex
from feature_build_fixtures import start_lidar_fixture as setUpModule, stop_lidar_fixture as tearDownModule  # noqa: F401


def diagonal_pair(gap=0.8):
    """Two parallelograms whose party walls run at 45 degrees, ``gap`` metres apart."""
    a = [(0, 0), (6, 6), (6, 14), (0, 8), (0, 0)]
    off = gap * 2 ** 0.5
    b = [(x + off, z) for x, z in a]
    return [([a[:-1]], {'osm_way_id': '1', 'building': 'retail'}),
            ([[(x + 6 + off, z) for x, z in a[:-1]]], {'osm_way_id': '2', 'building': 'retail'})]


def raster(buildings):
    """The columns whose centre is inside each outline, as the index does."""
    cells = {}
    for i, (rings, _props) in enumerate(buildings):
        ring = rings[0]
        for x in range(-2, 20):
            for z in range(-2, 20):
                inside = False
                for (x1, z1), (x2, z2) in zip(ring, ring[1:] + ring[:1]):
                    if (z1 > z + .5) != (z2 > z + .5) and x + .5 < (x2 - x1) * (z + .5 - z1) / (z2 - z1) + x1:
                        inside = not inside
                if inside:
                    cells[(x, z)] = i
    return cells


class Gaps(unittest.TestCase):
    def setUp(self):
        self.buildings = diagonal_pair(0.8)
        self.cells = raster(self.buildings)
        self.by_no = {'a': {c for c, i in self.cells.items() if i == 0},
                      'b': {c for c, i in self.cells.items() if i == 1}}
        self.ways = {'1': 'a', '2': 'b'}

    def test_diagonal_sliver_is_closed_and_reported(self):
        before = len(self.by_no['a']) + len(self.by_no['b'])
        lines, columns = PG.fill_party_gaps(self.by_no, self.buildings, self.ways, self.cells)
        added = len(self.by_no['a']) + len(self.by_no['b']) - before
        self.assertGreater(added, 0)
        self.assertEqual(lines, [f'party-wall gaps closed: {added} columns between a and b'])
        self.assertEqual(len(columns), added)

    def test_filled_columns_were_in_no_footprint(self):
        PG.fill_party_gaps(self.by_no, self.buildings, self.ways, self.cells)
        new = (self.by_no['a'] | self.by_no['b']) - set(self.cells)
        self.assertTrue(new)
        self.assertFalse(new & set(self.cells))

    def test_a_wide_alley_stays_open(self):
        buildings = diagonal_pair(3.0)
        cells = raster(buildings)
        by_no = {'a': {c for c, i in cells.items() if i == 0}, 'b': {c for c, i in cells.items() if i == 1}}
        self.assertEqual(PG.fill_party_gaps(by_no, buildings, self.ways, cells), ([], set()))
        self.assertEqual(set(by_no['a']) | set(by_no['b']), set(cells))

    def test_a_single_building_never_grows(self):
        by_no = {'a': set(self.by_no['a'])}
        self.assertEqual(PG.fill_party_gaps(by_no, self.buildings[:1], {'1': 'a'}, self.cells), ([], set()))
        self.assertEqual(by_no['a'], self.by_no['a'])

    def test_a_gap_beside_a_building_outside_the_plan_stays_open(self):
        lines, columns = PG.fill_party_gaps(self.by_no, self.buildings, {'1': 'a'}, self.cells)
        self.assertEqual((lines, columns), ([], set()))

    def test_nearer_outline_takes_the_column(self):
        gaps = PG.party_gap_columns(
            {'a': self.by_no['a'], 'b': self.by_no['b']},
            {'a': [list(self.buildings[0][0][0])], 'b': [list(self.buildings[1][0][0])]}, self.cells)
        for (x, z), (label, _other) in gaps.items():
            da = PG._closest(x + .5, z + .5, list(self.buildings[0][0][0]))[0]
            db = PG._closest(x + .5, z + .5, list(self.buildings[1][0][0]))[0]
            self.assertEqual(label, 'a' if da <= db else 'b')

    def test_a_third_building_outside_the_plan_nearer_than_a_plan_building_blocks_the_fill(self):
        """Plan buildings a and b either side of a sliver; c (not in the plan) fills the same sliver's mouth."""
        third = ([[(6.2, 0), (9, 0), (9, 3), (6.2, 3)]], {'osm_way_id': '3', 'building': 'retail'})
        buildings = self.buildings + [third]
        cells = raster(buildings)
        by_no = {'a': {c for c, i in cells.items() if i == 0}, 'b': {c for c, i in cells.items() if i == 1}}
        lines, columns = PG.fill_party_gaps(by_no, buildings, self.ways, cells)
        self.assertFalse(columns & {c for c, i in cells.items() if i == 2})
        self.assertTrue(all(c not in cells for c in columns))

    def test_street_corner_between_two_shops_stays_open(self):
        """The column in front of the party wall is near both outlines on the same side."""
        row = [([[(10 + 5 * i, 20), (15 + 5 * i, 20), (15 + 5 * i, 26), (10 + 5 * i, 26)]],
                {'osm_way_id': str(100 + i), 'building': 'retail'}) for i in range(2)]
        cells = FakeIndex(row).cells()
        by_no = {l: {c for c, i in cells.items() if i == n} for n, l in enumerate('ab')}
        self.assertEqual(PG.party_gap_columns(by_no, {'a': [list(row[0][0][0])], 'b': [list(row[1][0][0])]}, cells), {})

    def test_a_label_with_no_columns_receives_none(self):
        by_no = {'a': set(self.by_no['a'])}
        lines, columns = PG.fill_party_gaps(by_no, self.buildings, self.ways, self.cells)
        self.assertEqual((lines, columns), ([], set()))
        self.assertEqual(set(by_no), {'a'})

    def test_axis_aligned_touching_row_changes_nothing(self):
        row = [([[(10 + 5 * i, 20), (15 + 5 * i, 20), (15 + 5 * i, 26), (10 + 5 * i, 26)]],
                {'osm_way_id': str(100 + i), 'building': 'retail'}) for i in range(3)]
        idx = FakeIndex(row)
        cells = idx.cells()
        by_no = {l: {c for c, i in cells.items() if i == n} for n, l in enumerate('abc')}
        before = {k: set(v) for k, v in by_no.items()}
        self.assertEqual(PG.fill_party_gaps(by_no, row, {'100': 'a', '101': 'b', '102': 'c'}, cells), ([], set()))
        self.assertEqual(by_no, before)


class ThroughBuild(unittest.TestCase):
    """Build closes the gap from the index it loads and prints the line in a dry run."""

    def test_build_adds_the_columns_and_reports(self):
        import feature_build as F
        from feature_build_fixtures import _StoneWorld, build_spec
        from unittest import mock
        buildings = diagonal_pair(0.8)
        spec = build_spec()
        spec['ways'] = {'1': 'A', '2': 'B'}
        spec['storeys'] = {'A': 2, 'B': 2}
        spec['roofs'] = {k: {'kind': 'flat', 'material': 'smooth_stone'} for k in 'AB'}
        spec['groups'] = [{'nos': ['A', 'B'], 'front': 'S', 'mode': 'each'}]
        index = FakeIndex(buildings)
        index.cells = lambda: raster(buildings)
        with mock.patch.object(F.osm_footprints, 'OSMIndex', return_value=index), \
                mock.patch.object(F.osm_footprints, 'guard', return_value={'outside': {}}), \
                redirect_stdout(io.StringIO()) as out:
            plan = F.Build(spec, world=_StoneWorld())
            plan.build()
        self.assertTrue(plan.gap_lines)
        self.assertIn('party-wall gaps closed', out.getvalue())
        owned = set().union(*(f.cells for f in plan.features))
        self.assertGreater(len(owned), len(raster(buildings)))


if __name__ == '__main__':
    unittest.main()
