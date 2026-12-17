"""Station candidates (#605): grouping the station, platforms, tracks, building and bridges."""
from __future__ import annotations

import json
import unittest

import station_evidence as ev
from station_fixtures import PLATFORMS, STATION_NODE, TRACKS, candidate, ring, station_ways, way


class GroupingTests(unittest.TestCase):
    def test_station_fixture_groups_into_one_candidate(self):
        cand = candidate()
        self.assertEqual(cand['name'], 'station_0_0_1')
        self.assertEqual([p['osm_id'] for p in cand['platforms']], ['11', '12'])
        self.assertEqual([p['track'] for p in cand['platforms']], ['1', '2'])
        self.assertEqual([t['osm_id'] for t in cand['tracks']], ['1', '2'])
        self.assertEqual([b['osm_id'] for b in cand['buildings']], ['21'])
        self.assertEqual([s['osm_id'] for s in cand['stations']], ['31'])
        self.assertEqual(sorted(m['structure']['osm_id'] for m in cand['structures']), ['41', '42', '43'])
        self.assertTrue(cand['label'].startswith('Fixture Halt'))
        self.assertNotIn('osm:way/51', cand['refs'])

    def test_grouping_ignores_input_order(self):
        a = ev.group_stations(station_ways(), [STATION_NODE], cell_size=128)
        b = ev.group_stations(list(reversed(station_ways())), [STATION_NODE], cell_size=128)
        self.assertEqual(json.dumps(a, sort_keys=True), json.dumps(b, sort_keys=True))

    def test_a_platform_without_a_track_is_skipped_with_its_reason(self):
        bus = way(13, ring(60, -40, 80, -37), public_transport='platform')
        (cand,) = ev.group_stations(station_ways() + [bus], [STATION_NODE], cell_size=128)
        self.assertEqual([p['osm_id'] for p in cand['platforms']], ['11', '12'])
        self.assertEqual([(s['osm_id'], 'not a rail platform' in s['why']) for s in cand['skipped']],
                         [('13', True)])

    def test_bus_platforms_are_not_platforms(self):
        self.assertFalse(ev.is_platform({'public_transport': 'platform', 'bus': 'yes'}))
        self.assertFalse(ev.is_platform({'public_transport': 'platform', 'highway': 'bus_stop'}))
        self.assertTrue(ev.is_platform({'railway': 'platform'}))

    def test_a_station_with_no_bridge_still_groups(self):
        cand = candidate(bridge=False)
        self.assertEqual(cand['structures'], [])
        self.assertEqual(len(cand['platforms']), 2)

    def test_a_bridge_far_from_the_platforms_is_not_a_member(self):
        far = way(61, [(180, -8), (180, 12)], highway='footway', bridge='yes', layer='1')
        (cand,) = ev.group_stations(station_ways() + [far], [STATION_NODE], cell_size=128)
        self.assertNotIn('61', [m['structure']['osm_id'] for m in cand['structures']])

    def test_platforms_with_no_station_node_still_make_a_station(self):
        (cand,) = ev.group_stations(TRACKS + PLATFORMS, cell_size=128)
        self.assertEqual((cand['stations'], cand['buildings'], len(cand['platforms'])), ([], [], 2))


if __name__ == '__main__':
    unittest.main()
