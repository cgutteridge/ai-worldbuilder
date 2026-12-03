"""Differential water-candidate tests against the original whole-column path."""
import random
import unittest
from unittest import mock

import cellmath
from cell_features import missing_water_bodies
from coverage import scan_polygon, scan_polygon_spans
from water_body import CLIP_REACH
from water_candidates import polygon_water_candidates

WHOLE = (-10**9, -10**9, 10**9, 10**9)


def rectangle(x0, z0, x1, z1):
    """One synthetic outer ring."""
    return [[(x0, z0), (x1, z0), (x1, z1), (x0, z1)]]


def original_candidates(polygons, cell, covered=()):
    """The pre-542 column materialization and packaging, kept as a test oracle."""
    water, refs = set(), {}
    for rings, ref in polygons:
        columns = set(scan_polygon(rings, WHOLE))
        water.update(columns)
        refs.update({q: ref for q in columns})
    return missing_water_bodies(*cell, water_columns=water, water_refs=refs, covered=covered)


class WaterCandidatesTest(unittest.TestCase):
    def assert_equivalent(self, polygons, cell, covered=()):
        self.assertEqual(polygon_water_candidates(polygons, cell, covered),
                         original_candidates(polygons, cell, covered))

    def test_cross_cell_bank_only_coverage_and_provenance(self):
        polygons = [(rectangle(125, 128, 135, 140), 'w7')]
        for cell in ((0, 0), (1, 0), (0, 1), (1, 1)):
            self.assert_equivalent(polygons, cell)
            self.assert_equivalent(polygons, cell,
                                   {(x, z) for x in range(120, 140) for z in range(120, 145)})
        bank = polygon_water_candidates(polygons, (1, 0), ())[0]
        self.assertEqual((bank['id'], bank['area']), ('w7_1_0', 0))
        self.assertEqual(bank['provenance']['source'], 'vector_map')
        self.assert_equivalent([(rectangle(130, 132, 135, 140), 'w7')], (1, 0))

    def test_remote_connection_keeps_one_body_and_all_refs(self):
        # Two arms meet outside the cell/bank context. Local clipping alone splits them.
        polygons = [(rectangle(20, 20, 25, 180), 'w8'),
                    (rectangle(80, 20, 85, 180), 'w4'),
                    (rectangle(20, 175, 85, 180), 'w9')]
        self.assert_equivalent(polygons, (0, 0))
        body = polygon_water_candidates(polygons, (0, 0), ())[0]
        self.assertEqual(body['refs'], ['w4', 'w8', 'w9'])
        self.assertIn('clip', body)

    def test_holes_islands_diagonals_and_overwritten_refs(self):
        donut = rectangle(110, 110, 150, 150) + rectangle(115, 115, 145, 145)
        polygons = [(donut, 'w1'), (rectangle(120, 120, 125, 125), 'w2'),
                    (rectangle(150, 150, 153, 153), 'w3'),
                    (rectangle(110, 110, 150, 115), 'w4')]
        for cell in ((0, 0), (1, 1), (1, 0), (0, 1)):
            self.assert_equivalent(polygons, cell)
        island = polygon_water_candidates(polygons, (0, 0), ())[1]
        self.assertEqual(island['refs'], ['w2'])
        # A later identical polygon entirely replaces the earlier column refs.
        self.assert_equivalent([(rectangle(1, 1, 10, 10), 'w0'),
                                (rectangle(1, 1, 10, 10), 'w9')], (0, 0))

    def test_whole_size_threshold_order_and_synthetic_refs(self):
        self.assert_equivalent([(rectangle(-1, -1, 1, 1), '')], (0, 0))
        self.assert_equivalent([(rectangle(1, 1, 2, 3), 'w1')], (0, 0))
        self.assert_equivalent([(rectangle(1, 80, 4, 83), 'w2'),
                                (rectangle(10, 1, 15, 3), 'w3')], (0, 0))

    def test_fractional_slopes_negative_coordinates_and_seeded_overlaps(self):
        randomizer = random.Random(542)
        for _ in range(30):
            polygons = []
            for i in range(8):
                x, z = randomizer.randrange(-20, 145), randomizer.randrange(-20, 145)
                w, h = randomizer.randrange(1, 30), randomizer.randrange(1, 30)
                rings = [[(x + .25, z + .5), (x + w, z - .25),
                          (x + w + 2.75, z + h), (x - .5, z + h + .25)]]
                polygons.append((rings, f'w{i}'))
            covered = {(x, z) for x in range(-20, 180) for z in range(-20, 180) if (x + z) % 3}
            self.assert_equivalent(polygons, (0, 0), covered)

    def test_scanline_interiors_match_independent_point_test(self):
        from osm_footprints import _inside
        rings = [[(-5.25, -3.5), (8.5, -1.5), (9.75, 8.5), (-6.5, 4.5)],
                 [(-1, 0), (3, 0), (3, 3), (-1, 3)]]
        expected = {(x, z) for x in range(-10, 11) for z in range(-10, 11)
                    if _inside(x + .5, z + .5, rings)}
        self.assertEqual(set(scan_polygon(rings, (-10, -10, 10, 10))), expected)

    def test_large_water_expands_only_cell_and_bank_context(self):
        import water_candidates
        spans = 0

        def counted(*args):
            nonlocal spans
            for span in scan_polygon_spans(*args):
                spans += 1
                yield span

        # 64 million columns, 8,000 spans; no whole-column oracle on this case.
        with mock.patch.object(water_candidates, 'scan_polygon_spans', side_effect=counted), \
                mock.patch.object(water_candidates, 'water_body_plan_item',
                                  wraps=water_candidates.water_body_plan_item) as package:
            bodies = polygon_water_candidates([(rectangle(-4000, -4000, 4000, 4000), 'w1')],
                                              (0, 0), ())
        self.assertEqual(spans, 8000)
        self.assertEqual(len(bodies), 1)
        self.assertEqual(bodies[0]['area'], cellmath.cell_size() ** 2)
        expanded = len(package.call_args.kwargs['outline'])
        self.assertEqual(expanded, (cellmath.cell_size() + 2 * CLIP_REACH) ** 2)
        self.assertIn('64000000 columns', bodies[0]['label'])
