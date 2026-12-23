"""Synthetic building-directed selection, compatibility and offline guarantees (#522)."""
from __future__ import annotations

import itertools
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import fascia_read as FR
import street_frames as SF


class PlotEdgeMatchingTests(unittest.TestCase):
    def setUp(self):
        self.edges = [
            {'id': 'left', 'cells': [(x, 0) for x in range(-4, 0)], 'interior_mc': (-2, 5)},
            {'id': 'right', 'cells': [(x, 0) for x in range(1, 5)], 'interior_mc': (3, 5)},
            {'id': 'behind', 'cells': [(x, 10) for x in range(-4, 5)], 'interior_mc': (0, 5)}]

    def test_one_frame_can_face_multiple_edges_but_not_the_back_of_a_plot(self):
        result = SF.match_plot_edges([{'id': 'south', 'camera_mc': (0, -10), 'yaw': 180}], self.edges)
        self.assertEqual(result['matched_frames'], {'left': ['south'], 'right': ['south'], 'behind': []})
        self.assertEqual(result['unmatched_frames'], [])
        self.assertIsNone(result['occlusion'])

    def test_requested_position_never_substitutes_for_actual_panorama(self):
        frames = [{'id': 'unknown', 'x': 0, 'z': -10, 'aim_mc': (0, -10), 'yaw': 180},
                  {'id': 'snapped', 'aim_mc': (0, -10), 'camera_mc': (100, -10), 'yaw': 180},
                  {'id': 'no-yaw', 'camera_mc': (0, -10)}]
        result = SF.match_plot_edges(frames, self.edges)
        self.assertFalse(any(result['matched_frames'].values()))
        self.assertEqual([r['id'] for r in result['unmatched_frames']], ['unknown', 'snapped', 'no-yaw'])
        self.assertEqual(result['unmatched_frames'][0]['reason'], 'panorama position unavailable')
        self.assertIn('no plot edge', result['unmatched_frames'][1]['reason'])
        self.assertEqual(result['unmatched_frames'][2]['reason'], 'frame yaw unavailable')

    def test_known_reason_for_missing_position_is_reported(self):
        frames = [{'id': 'moved', 'camera_mc': None, 'yaw': 0, 'position_reason': 'saved image differs'}]
        result = SF.match_plot_edges(frames, self.edges)
        self.assertEqual(result['unmatched_frames'], [
            {'id': 'moved', 'reason': 'panorama position unavailable: saved image differs'}])

    def test_yaw_wrap_partial_edge_and_range(self):
        edge = {'id': 'north', 'cells': [(x, -10) for x in range(-20, 21)], 'interior_mc': (0, -15)}
        frames = [{'id': 'wrap', 'camera_mc': (0, 0), 'yaw': 359, 'fov': 20},
                  {'id': 'away', 'camera_mc': (0, 0), 'yaw': 180},
                  {'id': 'far', 'camera_mc': (0, 100), 'yaw': 0}]
        result = SF.match_plot_edges(frames, [edge])
        self.assertEqual(result['matched_frames']['north'], ['wrap'])
        self.assertEqual([r['id'] for r in result['unmatched_frames']], ['away', 'far'])


def rect(x, z, width, depth):
    return {(a, b) for a in range(x, x + width) for b in range(z, z + depth)}


def photo(rid, x, z, heading=90, **extra):
    return {'id': rid, 'mc': (x, z), 'heading': heading, **extra}


class Geometry(unittest.TestCase):
    def test_rotated_footprint_projects_on_actual_street_vector_before_cardinal(self):
        # A stepped diagonal footprint, unrelated to any place or way.
        cells = {(u - v, u + v) for u in range(8) for v in range(3)}
        tgt = SF.target(cells, front='W', street=(25.5, 31.5))
        self.assertEqual((tgt['x'], tgt['z']), (3.0, 5.0))
        self.assertAlmostEqual(tgt['fx'], 22.5 / (22.5**2 + 26.5**2)**0.5)
        self.assertAlmostEqual(tgt['fz'], 26.5 / (22.5**2 + 26.5**2)**0.5)
        # Rotation of the entire supplied scene rotates the selected direction.
        turned = SF.target({(-z - 1, x) for x, z in cells}, front='S', street=(-31.5, 25.5))
        self.assertAlmostEqual(turned['fx'], -tgt['fz'])
        self.assertAlmostEqual(turned['fz'], tgt['fx'])
        self.assertAlmostEqual(turned['half_width'], tgt['half_width'])
        self.assertAlmostEqual(turned['depth'], tgt['depth'])

    def test_cardinal_control_matches_original_fascia_target(self):
        cells = rect(-12, 40, 18, 6)
        expected = {'x': -3.0, 'z': 43.0, 'fx': 0.0, 'fz': -1.0,
                    'half_width': 9.0, 'depth': 3.0}
        self.assertEqual(SF.target(cells, 'N'), expected)
        self.assertEqual(FR.target(SimpleNamespace(cells=cells, front='N', loaded={})), expected)

    def test_absent_empty_and_coincident_front_do_not_guess(self):
        for cells, kwargs in ((set(), {'front': 'N'}), (rect(0, 0, 2, 2), {}),
                              (rect(0, 0, 2, 2), {'front': 'NE'}),
                              (rect(0, 0, 2, 2), {'front': 'S', 'street': (1, 1)})):
            with self.subTest(kwargs=kwargs):
                result = SF.plan(cells, source='kartaview', **kwargs)
                self.assertIsNone(result['target'])
                self.assertEqual(result['front']['status'], 'absent')
                self.assertEqual(result['selected'], [])

    def test_corner_and_courtyard_ambiguity_withhold_geometric_proposal(self):
        for reason in ('corner has two public approaches', 'courtyard entrance unresolved'):
            result = SF.plan(rect(0, 0, 30, 12), source='google-streetview',
                             street=(50, 20), front='E', ambiguous_front=reason)
            self.assertEqual(result['front']['status'], 'ambiguous')
            self.assertEqual(result['front']['source'], 'street')
            self.assertEqual(result['front']['reason'], reason)
            self.assertIsNone(result['target'])
            self.assertEqual(result['candidates'], [])


class Positioned(unittest.TestCase):
    TGT = {'x': 100.0, 'z': 100.0, 'fx': -1.0, 'fz': 0.0, 'half_width': 4.0, 'depth': 5.0}

    def test_original_fascia_fixture_retains_its_selected_id_and_crop(self):
        rows = [photo('1', 80, 100), photo('2', 120, 100),
                photo('3', 80, 100, 270), photo('4', 102, 100)]
        frames = SF.positioned_candidates(self.TGT, rows)
        self.assertEqual([f['id'] for f in frames], ['kartaview-1'])
        self.assertEqual(frames[0]['crop'], (0.2451, 0.7549))

    def test_rejects_wrong_side_off_heading_too_close_far_and_outside_fov(self):
        rows = [photo('good', 80, 100, fileurlProc='https://example.invalid/good.jpg'),
                photo('wrong-side', 120, 100, 270), photo('off-heading', 80, 100, 270),
                photo('too-close', 95, 100), photo('far', 61, 100), photo('fov-edge', 80, 100, 120)]
        result = SF.positioned_candidates(self.TGT, rows)
        self.assertEqual([f['id'] for f in result], ['kartaview-good'])
        self.assertEqual(result[0]['url'], rows[0]['fileurlProc'])

    def test_ranking_ties_separation_and_fascia_budget_are_stable(self):
        rows = [photo('b', 80, 100), photo('a', 80, 100), photo('near', 78, 100),
                photo('c', 76, 100), photo('d', 72, 100), photo('e', 68, 100)]
        expected = ['kartaview-a', 'kartaview-c', 'kartaview-d']
        for supplied in (rows, list(reversed(rows)), rows[3:] + rows[:3]):
            self.assertEqual([f['id'] for f in SF.positioned_candidates(self.TGT, supplied)], expected)
        with tempfile.TemporaryDirectory() as tmp:
            saved = []
            frames = FR.kartaview_frames(self.TGT, Path(tmp), query=lambda *_: rows,
                                         fetch=lambda row, path: saved.append(row['id']))
        self.assertEqual([f['id'] for f in frames], expected)
        self.assertEqual(saved, ['a', 'c', 'd'])
        self.assertEqual(FR.MAX_FRAMES, 3)

    def test_heading_penalty_and_wrapping_preserve_rank(self):
        tgt = {**self.TGT, 'fx': 0.0, 'fz': -1.0}
        rows = [photo('near-off-axis', 100, 80, 166), photo('far-aligned', 100, 76, 180)]
        self.assertEqual([f['id'] for f in SF.positioned_candidates(tgt, rows)],
                         ['kartaview-far-aligned', 'kartaview-near-off-axis'])
        north = {**self.TGT, 'fx': 0.0, 'fz': 1.0}
        self.assertEqual(len(SF.positioned_candidates(north, [photo('wrap', 100, 120, 359)])), 1)


class BuildingPlan(unittest.TestCase):
    def test_contrasting_sizes_orientations_urls_and_one_primary_budget(self):
        for width, depth, front in itertools.product((4, 24), (3, 14), ('N', 'S', 'E', 'W')):
            with self.subTest(width=width, depth=depth, front=front):
                result = SF.plan(rect(-20, 30, width, depth), front=front,
                                 source='google-streetview', to_latlon=lambda x, z: (z / 100, x / 100))
                self.assertEqual(result['front']['source'], 'cardinal')
                self.assertEqual(len(result['candidates']), 2)
                self.assertEqual(len(result['selected']), 1)
                frame = result['selected'][0]
                self.assertEqual(frame['role'], 'primary')
                self.assertIsNone(frame['crop'])
                self.assertIsNone(frame['camera_mc'])
                self.assertIsNone(frame['coverage'])
                self.assertIsNone(frame['occlusion'])
                query = parse_qs(urlsplit(frame['url']).query)
                self.assertEqual((query['w'], query['h']), (['900'], ['600']))
                self.assertEqual(query['yaw'], [str(frame['yaw'])])
                x, z = frame['aim_mc']
                self.assertEqual(query['ll'], [f'{z / 100:.6f},{x / 100:.6f}'])

    def test_named_dispute_selects_one_extra_for_both_explicit_sources(self):
        cells = rect(95, 96, 10, 8)
        for source in ('kartaview', 'google-streetview'):
            kwargs = dict(source=source, front='W', to_latlon=lambda *_: (1, 2),
                          positioned_rows=[photo('one', 80, 100), photo('two', 75, 100),
                                           photo('three', 70, 100)])
            primary = SF.plan(cells, **kwargs)
            extra = SF.plan(cells, disputed_detail='upper window row hidden by tree', **kwargs)
            self.assertEqual(len(primary['selected']), 1)
            self.assertEqual([f['role'] for f in extra['selected']], ['primary', 'extra'])
            self.assertEqual(extra['selected'][1]['reason'], 'upper window row hidden by tree')
            self.assertTrue(all(f['crop'] is None for f in extra['selected']))
            if source == 'kartaview':
                self.assertIsNone(primary['selected'][0]['url'])
                self.assertIsNotNone(primary['selected'][0]['target_crop'])

    def test_empty_source_rows_do_not_fallback_or_claim_coverage(self):
        result = SF.plan(rect(0, 0, 8, 8), front='N', source='kartaview')
        self.assertEqual(result['selected'], [])
        self.assertIsNone(result['coverage'])
        self.assertIsNone(result['occlusion'])

    def test_explicit_source_converter_and_nonblank_reasons_required(self):
        for kwargs in ({'source': 'auto'}, {'source': 'google-streetview'},
                       {'source': 'kartaview', 'disputed_detail': '  '},
                       {'source': 'kartaview', 'ambiguous_front': ''}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                SF.plan(rect(0, 0, 4, 4), front='N', **kwargs)

    def test_fascia_streetview_ids_crops_and_cached_conversion_remain_unchanged(self):
        with tempfile.TemporaryDirectory() as tmp:
            kwargs = dict(fetch=lambda _: b'not read', to_latlon=lambda *_: (1, 2))
            frames = FR.streetview_frames(Positioned.TGT, Path(tmp), **kwargs)
            self.assertEqual([f['id'] for f in frames],
                             ['streetview-83_100-y90', 'streetview-83_91-y118'])
            self.assertEqual([f['crop'] for f in frames], [(0.25, 0.75)] * 2)
            kwargs = dict(fetch=lambda _: self.fail('cache should avoid fetching'),
                          to_latlon=lambda *_: self.fail('cache should avoid conversion'))
            self.assertEqual(FR.streetview_frames(Positioned.TGT, Path(tmp), **kwargs), frames)

    def test_aim_yaw_faces_the_target_from_the_real_camera(self):
        tgt = {'x': 10.0, 'z': 0.0}
        for camera, yaw in (((0, 0), 90), ((10, 10), 0), ((20, 0), 270), ((0, -10), 135)):
            self.assertEqual(SF.aim_yaw(camera, tgt), yaw)
        self.assertEqual(SF.aim_yaw((10.1, 30), tgt), 0)              # 359.8 degrees is north, not 360
        self.assertIsNone(SF.aim_yaw((10, 0), tgt))

    def test_fascia_streetview_fetches_located_views_once_and_then_uses_the_cache(self):
        urls = []

        def locate(aims):
            self.assertTrue(all(a['target'] is Positioned.TGT and 'lat' in a for a in aims))
            return [{'camera_mc': [80, 90], 'image_url': 'https://images.example/one'}] * 2

        with tempfile.TemporaryDirectory() as tmp:
            kwargs = dict(fetch=lambda url: urls.append(url) or b'image', to_latlon=lambda *_: (1, 2))
            frames = FR.streetview_frames(Positioned.TGT, Path(tmp), locate=locate, **kwargs)
            self.assertEqual((urls, len(frames)), (['https://images.example/one'], 1))
            again = FR.streetview_frames(Positioned.TGT, Path(tmp), locate=lambda _: self.fail('cached'), **kwargs)
            self.assertEqual(again, frames)

    def test_fascia_streetview_keeps_requested_aims_when_positions_are_unknown(self):
        urls = []
        with tempfile.TemporaryDirectory() as tmp:
            frames = FR.streetview_frames(
                Positioned.TGT, Path(tmp), fetch=lambda url: urls.append(url) or b'image',
                to_latlon=lambda *_: (1, 2), locate=lambda aims: [{'camera_mc': None}] * len(aims))
        self.assertEqual(len(frames), 2)
        self.assertIn('yaw=90&', urls[0])
        self.assertIn('yaw=118&', urls[1])

    def test_planning_has_no_socket_or_filesystem_mutations(self):
        # The child audit hook rejects writes anywhere and all socket activity.
        # Explicit synthetic WorldFrame avoids reading active-world configuration.
        code = '''
import os, sys
sys.path[:] = PATHS
import street_frames as SF
import streetview_sample
import active_world
assert active_world.WORLD_ROOT is None
from world_frame import WorldFrame, mc_to_wgs84
frame = WorldFrame({'crs': 'EPSG:27700', 'offsets': {'easting': 100000, 'northing': 200000}})
def audit(event, args):
    if event.startswith('socket.') or event in ('os.mkdir', 'os.remove', 'os.rename', 'os.rmdir'):
        raise AssertionError(event)
    if event == 'open':
        if isinstance(args[0], str) and '/worlds/' in args[0]:
            raise AssertionError('place read')
        mode, flags = args[1:3]
        if (mode and any(c in mode for c in 'wax+')) or flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT):
            raise AssertionError('filesystem write')
sys.addaudithook(audit)
cells = {(x, z) for x in range(8) for z in range(4)}
plan = SF.plan(cells, front='S', source='google-streetview',
               to_latlon=lambda x, z: mc_to_wgs84(x, z, frame))
assert len(plan['selected']) == 1
plan = SF.plan(cells, front='S', source='kartaview',
               positioned_rows=[{'id': 'synthetic', 'mc': (4, 22), 'heading': 0}])
assert len(plan['selected']) == 1
assert active_world.WORLD_ROOT is None
print('offline planning passed')
'''.replace('PATHS', repr(sys.path))
        result = subprocess.run([sys.executable, '-B', '-c', code], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), 'offline planning passed')
