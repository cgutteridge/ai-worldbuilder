"""site_map: status colouring, north-up layout, links and marker outline (pure rendering, no world needed)."""
import json
import sys
import tempfile
import threading
import types
import unittest
import urllib.request
from pathlib import Path
from unittest import mock

from cell_journal import Note
from journal_testkit import JournalWorld
import site_map as sm


class TestSiteMap(unittest.TestCase):
    def test_details_use_cell_plan_and_readiness_without_writing(self):
        with JournalWorld() as jw:
            jw.seed((1, 1), ground=True, trees=True, decor=True, features=('hall',))
            jw.reg.change(Note((1, 1), 'plan_feature', 'West gate', ref='gate'))
            before = jw.reg.journal_path.read_bytes()
            stages = sm.ss.load_stages()
            policy = mock.Mock()
            policy.check.return_value = {'trees_current': True, 'decor_current': False}
            with mock.patch('readiness_evidence.policy_for', return_value=policy):
                got = sm.load_details(stages)[(1, 1)]
            self.assertEqual(got['features'], [{'id': 'gate', 'status': 'planned'},
                                               {'id': 'hall', 'status': 'built'}])
            self.assertEqual(dict((r['name'], r['status']) for r in got['layers']),
                             {'decor': 'stale inputs', 'trees': 'current',
                              'labels': 'not recorded', 'ground': 'generated'})
            policy.check.assert_called_once_with((1, 1), inspect_candidates=False)
            self.assertEqual(jw.reg.journal_path.read_bytes(), before)

    def test_feature_rebuild_shows_dirty_layers_from_readiness(self):
        with JournalWorld() as jw:
            jw.seed((1, 1), ground=True, trees=True, decor=True)
            jw.build('new-hall', 'feature', {(132, 61, 132): 'minecraft:bricks'}, cell=(1, 1))
            stages = sm.ss.load_stages()
            self.assertEqual(stages[(1, 1)]['trees']['status'], 'applied')
            policy = mock.Mock()
            policy.check.return_value = {'ground_stale': ['feature new-hall built'],
                                         'dirty_layers': {'trees': {}, 'decor': {}}}
            with mock.patch('readiness_evidence.policy_for', return_value=policy):
                got = sm.load_details(stages)[(1, 1)]
            layers = {r['name']: r['status'] for r in got['layers']}
            self.assertEqual(layers['trees'], 'dirty')
            self.assertEqual(layers['decor'], 'dirty')
            self.assertEqual(layers['ground'], 'stale')

    def test_details_preserve_explicit_dirty_and_latest_label_status(self):
        with JournalWorld() as jw:
            jw.seed((1, 1), ghost_ground=True)
            stages = {(1, 1): {'decor': {'status': 'dirty'},
                               'trees': {'status': 'applying'},
                               'labels-old': {'status': 'applied', 'started': '2026-12-16 12:00'},
                               'labels-new': {'status': 'undone', 'started': '2026-12-17 12:00'}}}
            with mock.patch('readiness_evidence.policy_for') as factory:
                got = sm.load_details(stages)[(1, 1)]
                factory.return_value.check.assert_not_called()
            self.assertEqual({r['name']: r['status'] for r in got['layers']},
                             {'decor': 'dirty', 'trees': 'applying', 'labels': 'undone', 'ground': 'ghost'})

    def test_tooltips_show_all_features_four_layers_and_dirty_safely(self):
        evil = '</script><script>alert("x")</script>'
        details = {(1, 1): {'features': [{'id': evil, 'status': 'planned'},
                                        {'id': 'hall', 'status': 'built'}],
                             'layers': [{'name': 'decor', 'status': 'dirty'},
                                        {'name': 'trees', 'status': 'current'},
                                        {'name': 'ground', 'status': 'generated'}]}}
        text = sm.tooltip_text((1, 1), 'Completed', (1, 1), details[(1, 1)])
        for expected in (evil + ': planned', 'hall: built', 'decor: dirty', 'trees: current',
                         'labels: not recorded', 'ground: generated', '(marker here)'):
            self.assertIn(expected, text)
        grid = sm.map_html({(1, 1): 'Completed'}, [], (1, 1), details=details)
        self.assertNotIn(evil, grid)
        self.assertIn('&lt;/script&gt;', grid)
        self.assertIn('decor: dirty', grid)
        osm = sm.osm_html({(1, 1): 'Completed'}, [], (1, 1), lambda c: [[0, 0]] * 4, details=details)
        payload = osm.split('type="application/json">')[1].split('</script>')[0]
        self.assertNotIn('<', payload)
        self.assertEqual(json.loads(payload)['cells'][0]['tooltip'], text)
        self.assertIn('tip.textContent=c.tooltip', osm)

    def test_empty_plan_and_all_layers_are_reported_on_unstarted_cells(self):
        text = sm.tooltip_text((3, 1), 'Not started', None)
        self.assertIn('None recorded', text)
        for layer in ('decor', 'trees', 'labels', 'ground'):
            self.assertIn(layer + ': not recorded', text)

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

    def test_osm_html_payload_cannot_break_out_of_script(self):
        evil = '</script><script>x</script><!--'
        out = sm.osm_html({(1, 1): evil}, [], None, lambda c: [[0.0, 0.0]] * 4)
        payload = out.split('type="application/json">')[1].split('</script>')[0]
        self.assertNotIn('<', payload)                   # every < is a \\u003c escape
        self.assertEqual(json.loads(payload)['cells'][0]['status'], evil)   # and it still parses back exactly
        self.assertEqual(out.count('</script>'), 3)      # leaflet, payload, page script: no injected close

    def test_cell_corners_order_and_far_edge(self):
        seen = {}

        def fake_batch(pts):
            seen['pts'] = pts
            return [(float(i), float(i) + .5) for i in range(len(pts))]
        with mock.patch.object(sm.cellmath, 'bounds', return_value=(10, 20, 13, 23)), \
                mock.patch.object(sm.wf, 'mc_batch_to_wgs84', side_effect=fake_batch):
            got = sm.cell_corners((1, 2))
        # inclusive bbox 10..13 x 20..23 -> block edges 10..14 x 20..24, ring NW, NE, SE, SW
        self.assertEqual(seen['pts'], [(10, 20), (14, 20), (14, 24), (10, 24)])
        self.assertEqual(got, [[0.0, 0.5], [1.0, 1.5], [2.0, 2.5], [3.0, 3.5]])

    def _build(self, **kw):
        stages = {(1, 1): {n: {'status': 'applied'} for n in ('ground-layer', 'trees', 'decor')}}
        gaps_cache = {'1,1': {'in_flight': [], 'unbuilt_footprint': []}}
        fake_gaps = types.SimpleNamespace(cell_gaps=mock.Mock(return_value={'in_flight': [], 'unbuilt_footprint': ['x']}))
        with tempfile.TemporaryDirectory() as d:
            pages = Path(d) / 'pages'
            cache = pages / '.gaps-cache.json'
            if kw.pop('with_cache', False):
                pages.mkdir()
                cache.write_text('{}')
            with mock.patch.object(sm.ss, 'load_stages', return_value=stages), \
                    mock.patch.object(sm, 'load_details', return_value={
                        (1, 1): {'features': [{'id': 'fixture-hall', 'status': 'planned'}]}}), \
                    mock.patch.object(sm.ss, 'marker_cell', return_value=None), \
                    mock.patch.object(sm.ss, 'LOCK', Path(d) / 'no-lock.json'), \
                    mock.patch.object(sm.ss, 'read_json', side_effect=lambda p: gaps_cache if p == cache else None), \
                    mock.patch.object(sm.sp, 'PAGES', pages), mock.patch.object(sm.sp, 'GAPS_CACHE', cache), \
                    mock.patch.object(sm.sp, 'ring_cells', return_value=[]), \
                    mock.patch.object(sm, 'cell_corners', lambda c: [[0.0, 0.0]] * 4), \
                    mock.patch.dict(sys.modules, {'cell_gaps': fake_gaps}):
                path = sm.build(**kw)
                return path, path.read_text(), pages, fake_gaps

    def test_build_default_is_osm_page_in_pages(self):
        path, text, pages, _ = self._build()
        self.assertEqual(path, pages / 'map.html')
        self.assertIn('leaflet', text)
        self.assertIn('fixture-hall: planned', text)

    def test_build_grid_and_out_paths(self):
        path, text, pages, _ = self._build(grid=True)
        self.assertEqual(path, pages / 'map-grid.html')
        self.assertIn('<svg', text)
        self.assertIn('fixture-hall: planned', text)
        with tempfile.TemporaryDirectory() as d:
            _, text2, _, _ = self._build(grid=True, out=Path(d) / 'sub' / 'm.html')
            self.assertIn('<svg', text2)

    def test_build_uses_cache_unless_fresh(self):
        _, text, _, fake = self._build(with_cache=True, grid=True)
        self.assertIn('1,1: Completed', text)            # cached gaps are empty -> Completed
        fake.cell_gaps.assert_not_called()
        _, text, _, fake = self._build(with_cache=True, fresh=True, grid=True)
        fake.cell_gaps.assert_called_once()
        self.assertIn('1,1: Built, items remaining', text)    # fresh gaps list an unbuilt footprint

    def test_empty_registry(self):
        self.assertIn('No cells', sm.map_html({}, [], None))

    def test_make_server_serves_folder_on_loopback_only(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / 'map.html').write_text('hello')
            server = sm.make_server(Path(d), 0)
            self.assertEqual(server.server_address[0], '127.0.0.1')
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                url = f'http://127.0.0.1:{server.server_address[1]}/map.html'
                self.assertEqual(urllib.request.urlopen(url, timeout=5).read(), b'hello')
            finally:
                server.shutdown()
                server.server_close()
                thread.join(5)

    def test_serve_opens_url_then_stops_on_ctrl_c(self):
        opened = []
        fake = mock.Mock()
        fake.server_address = ('127.0.0.1', 8242)
        fake.serve_forever.side_effect = KeyboardInterrupt
        with mock.patch.object(sm, 'make_server', return_value=fake) as mk:
            code = sm.serve(Path('/x/pages/map.html'), 8242, opener=opened.append)
        mk.assert_called_once_with(Path('/x/pages'), 8242)
        self.assertEqual((code, opened), (0, ['http://localhost:8242/map.html']))
        fake.server_close.assert_called_once()

    def test_serve_no_open_and_port_in_use(self):
        opened = []
        fake = mock.Mock(server_address=('127.0.0.1', 9))
        fake.serve_forever.side_effect = KeyboardInterrupt
        with mock.patch.object(sm, 'make_server', return_value=fake):
            sm.serve(Path('/x/map.html'), 9, open_browser=False, opener=opened.append)
        self.assertEqual(opened, [])
        with mock.patch.object(sm, 'make_server', side_effect=OSError('in use')):
            self.assertEqual(sm.serve(Path('/x/map.html'), 9, opener=opened.append), 1)
        self.assertEqual(opened, [])

    def test_main_serve_flags(self):
        with mock.patch.object(sm, 'build', return_value=Path('/x/map.html')) as b, \
                mock.patch.object(sm, 'serve', return_value=0) as sv:
            self.assertEqual(sm.main(['--serve', '--port', '9000', '--no-open', '--grid']), 0)
            b.assert_called_once_with(fresh=False, out=None, grid=True)
            sv.assert_called_once_with(Path('/x/map.html'), 9000, open_browser=False)
            sv.reset_mock()
            sm.main([])
            sv.assert_not_called()


if __name__ == '__main__':
    unittest.main()
