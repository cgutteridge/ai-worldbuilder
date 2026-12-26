"""Which footway bridge is a road bridge's pavement (ADR 009, bridge parts), synthetic only."""
from __future__ import annotations

import math
import unittest

import pavement_members as pm
import structure_evidence as se


def way(osm_id, points, highway='footway', **tags):
    return {'osm_id': str(osm_id), 'points': [tuple(p) for p in points],
            'tags': {'highway': highway, 'bridge': 'yes', 'layer': '1', **tags}}


def road(osm_id=1, points=((20, 50), (80, 50)), **tags):
    return way(osm_id, points, 'primary', **{'lanes': '4', **tags})


def records(*ways):
    return [se.to_dict(s) for s in se.build_structures(ways)]


def flat(x, z):
    return 10


def judge(*ways, terrain=flat, **kwargs):
    return pm.judge_pavements(records(*ways), terrain, **kwargs)


# A 12-block carriageway and 3-block footways: centre distance 7 overlaps by 0.5, 8.5 leaves a gap of 1.
NORTH = ((20, 43), (80, 43))
SOUTH = ((20, 58.5), (80, 58.5))


class PavementTests(unittest.TestCase):
    def assertSeparate(self, result, words):
        self.assertFalse(result['pavement'], result['text'])
        self.assertIn(words, result['text'])

    def test_both_footways_qualify_with_unknown_heights_and_one_low_ground_sample(self):
        def ground(x, z):
            return 7 if (x, z) == (81, 43) else 10

        out = judge(road(), way(2, NORTH), way(3, SOUTH), terrain=ground)
        self.assertEqual({k: (v['pavement'], v['host'], v['gap']) for k, v in out.items()},
                         {'2': (True, ['1'], -0.5), '3': (True, ['1'], 1.0)})
        self.assertIn('gap -0.5 blocks, alongside 100%, level by settled ground', out['2']['text'])
        self.assertTrue(out['2']['text'].endswith(': pavement'))

    def test_diagonal_bridge_and_reversed_footway(self):
        def line(off, reverse=False):
            d = off / math.sqrt(2)
            points = [(20 - d, 20 + d), (80 - d, 80 + d)]
            return points[::-1] if reverse else points

        out = judge(road(points=line(0)), way(2, line(-7)), way(3, line(8.5, reverse=True)))
        self.assertEqual([out[k]['pavement'] for k in ('2', '3')], [True, True])

    def test_gap_heights_layer_crossing_and_walkway_each_stay_separate(self):
        self.assertSeparate(judge(road(), way(2, ((20, 38.5), (80, 38.5))))['2'], 'alongside for under 90%')
        self.assertSeparate(judge(road(), way(2, NORTH, layer='2'))['2'], 'other layer')
        self.assertSeparate(judge(road(), way(2, ((50, 30), (50, 70))))['2'], 'crosses the host centreline')
        for tags in ({'highway': 'steps'}, {'ramp': 'yes'}, {'incline': 'up'}, {'covered': 'yes'}):
            with self.subTest(tags=tags):
                self.assertSeparate(judge(road(), way(2, NORTH, **tags))['2'], 'not a plain walkway')
        rows = records(road(), way(2, NORTH))
        for row, top in zip(rows, (14, 17)):
            row['height'] = {'status': 'measured', 'top': top, 'underside': top, 'uncertainty': 0}
        self.assertSeparate(pm.judge_pavements(rows, flat)['2'], 'deck heights (footway 17, road 14)')
        rows[1]['height']['top'] = 15
        self.assertTrue(pm.judge_pavements(rows, flat)['2']['pavement'])

    def test_settled_ground_must_match_at_both_ends_and_must_be_known(self):
        ways = (road(), way(2, NORTH))
        for limit, expected in ((2, True), (3, False)):
            def ground(x, z):
                return 10 - limit if z < 47 and x > 80 else 10

            with self.subTest(limit=limit):
                self.assertEqual(judge(*ways, terrain=ground)['2']['pavement'], expected)
        self.assertSeparate(judge(*ways, terrain=None)['2'], 'settled ground (unknown)')
        self.assertSeparate(judge(*ways, terrain=lambda x, z: None)['2'], 'unknown')

    def test_span_allows_eight_blocks_of_overrun_and_a_longer_host(self):
        self.assertTrue(judge(road(), way(2, ((12, 43), (88, 43))))['2']['pavement'])
        self.assertTrue(judge(road(), way(2, ((35, 43), (65, 43))))['2']['pavement'])
        self.assertSeparate(judge(road(), way(2, ((20, 43), (110, 43))))['2'], 'alongside for under 90%')

    def test_a_road_without_a_sidewalk_on_that_side(self):
        # eastbound road: north is its left; the same road drawn westbound has north on its right
        for tags, north in (({'sidewalk': 'no'}, False), ({'sidewalk': 'right'}, False),
                            ({'sidewalk:left': 'no'}, False), ({'sidewalk:both': 'no'}, False),
                            ({'sidewalk': 'left'}, True), ({'sidewalk:right': 'no'}, True),
                            ({'sidewalk': 'separate'}, True), ({'sidewalk': 'both'}, True)):
            with self.subTest(tags=tags):
                out = judge(road(**tags), way(2, NORTH))['2']
                self.assertEqual(out['pavement'], north, out['text'])
        backwards = road(points=((80, 50), (20, 50)), sidewalk='left')
        self.assertSeparate(judge(backwards, way(2, NORTH))['2'], 'no sidewalk on that side')

    def test_chain_of_road_bridges_is_one_host(self):
        out = judge(road(1, ((20, 50), (50, 50))), road(4, ((80, 50), (50, 50))), way(2, NORTH))['2']
        self.assertEqual((out['pavement'], out['host']), (True, ['1', '4']))

    def test_the_smaller_median_gap_wins(self):
        out = judge(road(1), road(4, ((20, 35), (80, 35))), way(2, NORTH))['2']
        self.assertEqual(out['host'], ['1'])

    def test_split_out_and_the_override_both_ways(self):
        ways = (road(), way(2, NORTH), way(3, ((20, 62), (80, 62))))
        out = judge(*ways, split_out={'2'}, overrides={'3': '1'})
        self.assertSeparate(out['2'], 'split out')
        self.assertEqual((out['3']['pavement'], out['3']['host']), (True, ['1']))
        self.assertSeparate(judge(*ways, overrides={'2': False})['2'], 'pavement_of is false')
        self.assertSeparate(judge(*ways, overrides={'2': '99'})['2'], 'not a road bridge here')
        self.assertSeparate(judge(*ways, overrides={'3': '1'}, split_out={'3'})['3'], 'split out')

    def test_a_footway_far_from_every_road_bridge_has_no_line(self):
        self.assertEqual(judge(road(), way(2, ((20, 90), (80, 90)))), {})
        self.assertEqual(judge(way(2, NORTH)), {})


if __name__ == '__main__':
    unittest.main()
