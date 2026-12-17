"""site_map: status colouring, north-up layout, links and marker outline (pure rendering, no world needed)."""
import unittest

import site_map as sm


class TestSiteMap(unittest.TestCase):
    def test_classify_cells_uses_cache_and_marker(self):
        done = {n: {'status': 'applied'} for n in ('ground-layer', 'trees', 'decor')}
        none = {'in_flight': [], 'unbuilt_footprint': [], 'footprint': {'built_area': 0}}
        stages = {(1, 1): done, (2, 1): done, (3, 1): {}}
        got = sm.classify_cells(stages, {'1,1': none}, (3, 1), '')
        self.assertEqual(got[(1, 1)], 'Completed')
        self.assertEqual(got[(3, 1)], 'In progress')

    def test_map_html_layout_links_and_marker(self):
        statuses = {(1, 1): 'Completed', (2, 2): 'Layers incomplete'}
        out = sm.map_html(statuses, [(3, 1), (1, 1)], (2, 2))
        self.assertIn('href="cell-1_1.html"', out)
        self.assertIn('href="cell-2_2.html"', out)
        self.assertNotIn('cell-3_1.html', out)          # not started: no page, no link
        self.assertIn('(marker here)', out)
        self.assertIn(sm.COLOURS['Not started'], out)
        # north up: the smaller z cell is drawn above the larger z cell
        y_top = out.index('1,1: Completed'); y_bot = out.index('2,2: Layers incomplete')
        self.assertLess(y_top, y_bot)

    def test_osm_html_polygons_and_links(self):
        def corners(c):
            return [[50.0 + c[1] * 0.001, -1.0 + c[0] * 0.001]] * 4
        out = sm.osm_html({(1, 1): 'Completed'}, [(3, 1)], (1, 1), corners)
        self.assertIn('"href": "cell-1_1.html"', out)
        self.assertIn('"href": null', out)               # not started: no page to link
        self.assertIn('"here": true', out)
        self.assertIn('tile.openstreetmap.org', out)
        self.assertNotIn('</script></script>', out)

    def test_empty_registry(self):
        self.assertIn('No cells', sm.map_html({}, [], None))


if __name__ == '__main__':
    unittest.main()
