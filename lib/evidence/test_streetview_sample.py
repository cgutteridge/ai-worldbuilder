"""Unit tests for streetview_sample contact-sheet maths (no network)."""
from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from http.client import IncompleteRead
from pathlib import Path
from types import SimpleNamespace
from urllib.error import URLError
from unittest import mock

from PIL import Image

import streetview_sample as sv


class TestFrameUrl(unittest.TestCase):
    def test_url_embeds_ll_and_yaw(self):
        u = sv.frame_url(50.93, -1.39, 90, w=900, h=600)
        self.assertIn('yaw=90', u)
        self.assertIn('ll=50.930000,-1.390000', u)
        self.assertIn('w=900&h=600', u)

    def test_thumb_url_shrinks(self):
        u = sv.frame_url(50.93, -1.39, 0)
        t = sv.thumb_url(u)
        self.assertIn(f'w={sv.THUMB_W}&h={sv.THUMB_H}', t)
        self.assertNotIn('w=900&h=600', t)


class TestContactSheet(unittest.TestCase):
    def test_tiles_and_labels(self):
        frames = [
            {'id': 'g00-y0', 'x': 1, 'z': 2, 'yaw': 0},
            {'id': 'g00-y90', 'x': 1, 'z': 2, 'yaw': 90},
            {'id': 'g01-y0', 'x': 3, 'z': 4, 'yaw': 0},
        ]
        imgs = [Image.new('RGB', (sv.THUMB_W, sv.THUMB_H), (i * 40, 80, 120)) for i in range(3)]
        sheet = sv.contact_sheet(frames, imgs, cols=2)
        self.assertEqual(sheet.size, (2 * sv.THUMB_W, 2 * (sv.THUMB_H + 28)))
        self.assertEqual(sheet.getpixel((10, 10)), (0, 80, 120))

    def test_write_sheet_uses_cache_dir(self):
        import io
        import shutil
        import tempfile

        frames = [{'id': 'g00-y0', 'x': 1, 'z': 2, 'yaw': 0, 'url': 'http://example/?w=900&h=600'}]
        solid = Image.new('RGB', (sv.THUMB_W, sv.THUMB_H), (10, 20, 30))
        buf = io.BytesIO()
        solid.save(buf, format='JPEG')
        raw = buf.getvalue()
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))

        with mock.patch.object(sv, 'fetch_bytes', return_value=raw), \
             mock.patch.object(sv, 'SHEETS', tmp):
            path = sv.write_sheet(9, 9, frames, '9_9-sheet', cache=True)
            self.assertEqual(path.suffix, '.png')
            self.assertTrue(path.exists())
            self.assertTrue((tmp / '9_9' / 'g00-y0.jpg').exists())


def lookup_response(pano_id='pano-a', lat=50.5, lon=-1.5, captured=(2024, 7)):
    """Synthetic lookup body holding only the fields the reader uses."""
    details = [None] * 6 + [None, list(captured)] if captured else None
    message = [[1], [2, pano_id], None, None, None,
               [[[1], [[None, None, lat, lon], [20.0], [283.0, 96.0, 355.0]]]], details]
    return json.dumps([[0], message]).encode()


def blank():
    """Encoded uniform frame, as served where there is no imagery."""
    buf = io.BytesIO()
    Image.new('RGB', (60, 40)).save(buf, format='JPEG')
    return buf.getvalue()


BLANK = blank()


def picture(shade, quality=90):
    """Encoded synthetic frame with a vertical edge, at a grey level."""
    im = Image.new('RGB', (60, 40), (shade,) * 3)
    im.paste((255 - shade,) * 3, (30, 0, 60, 40))
    buf = io.BytesIO()
    im.save(buf, format='JPEG', quality=quality)
    return buf.getvalue()


class TestPanoPosition(unittest.TestCase):
    pp = sv.pano_position

    def test_parses_id_position_and_month(self):
        self.assertEqual(self.pp.parse_lookup(lookup_response()),
                         {'pano_id': 'pano-a', 'lat': 50.5, 'lon': -1.5, 'captured': '2024-07'})
        self.assertIsNone(self.pp.parse_lookup(lookup_response(captured=None))['captured'])

    def test_request_carries_the_aim_and_radius(self):
        body = json.loads(self.pp.request_body(50.5, -1.5, 30))
        self.assertEqual(body[1], [[None, None, 50.5, -1.5], 30])

    def test_every_failure_is_an_unknown_position_with_a_reason(self):
        cases = {b'[[5, "generic", "none"]]': 'no panorama near', b'[[13]]': 'status 13',
                 b'<html>': 'unrecognised', b'[[0], [[1]]]': 'unrecognised',
                 b'[[0], null]': 'unrecognised'}
        for raw, reason in cases.items():
            with self.subTest(raw=raw), mock.patch.object(self.pp, 'fetch_lookup', return_value=raw):
                fields = self.pp.locate(50.5, -1.5)
                self.assertIsNone(fields['camera_mc'])
                self.assertIn(reason, fields['position_reason'])
        for error, reason in ((URLError('offline'), 'offline'), (IncompleteRead(b''), 'IncompleteRead')):
            with mock.patch.object(self.pp, 'fetch_lookup', side_effect=error):
                self.assertIn(reason, self.pp.locate(50.5, -1.5)['position_reason'])

    def test_same_image_allows_reencoding_only(self):
        self.assertTrue(self.pp.same_image(picture(40), picture(40, quality=60)))
        self.assertFalse(self.pp.same_image(picture(40), picture(200)))

    def test_blank_placeholders_never_match_even_each_other(self):
        self.assertFalse(self.pp.same_image(BLANK, BLANK))


class TestPositionCommands(unittest.TestCase):
    """Sampling and placing saved frames, with the network and world frame faked."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.views = {}            # pano id -> shade its frames show
        self.nearest = {}          # (lat, lon) -> pano id
        self.fetched, self.lookups, self.plans = [], [], []
        for target, name, value in (
                (sv, 'SHEETS', self.root / 'sheets'), (sv, 'CELLS', self.root / 'cells'),
                (sv, 'REF', self.root / 'reference'), (sv, 'sample_points', self.points),
                (sv, 'fetch_bytes', self.fetch), (sv.pano_position, 'fetch_lookup', self.lookup),
                (sv.pano_position, 'wgs84_to_mc', lambda lat, lon: (int(lat), int(lon))),
                (sv, 'report_download', lambda plan, **kw: self.plans.append(plan))):
            patcher = mock.patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.folder = self.root / 'sheets' / '0_0'

    @staticmethod
    def points(tx, tz, grid):
        return [{'pid': f'g0{c}', 'x': c, 'z': grid, 'lat': float(grid), 'lon': float(c)} for c in range(grid)]

    def lookup(self, lat, lon):
        self.lookups.append((lat, lon))
        pano = self.nearest.get((lat, lon))
        return lookup_response(pano, lat * 10, lon * 10) if pano else b'[[5]]'

    def fetch(self, url):
        self.fetched.append(url)
        if url.endswith('panoid=blank'):
            return BLANK
        return picture(next((shade for pano, shade in self.views.items() if url.endswith(f'panoid={pano}')), 100))

    def run_cmd(self, *argv):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(sv.main([*argv]), 0)
        return out.getvalue()

    def index(self):
        return sv.pano_position.read_index(self.folder)

    def test_sample_records_camera_and_fetches_that_panorama(self):
        self.views, self.nearest = {'near': 20}, {(2.0, 0.0): 'near'}
        self.run_cmd('sample', '--cell', '0,0', '--grid', '2', '--yaws', '0,90')
        self.assertEqual(self.lookups, [(2.0, 0.0), (2.0, 1.0)])      # once per point, not per yaw
        rows = self.index()
        self.assertEqual((rows['n2-g00-y90']['camera_mc'], rows['n2-g00-y90']['yaw']), ([20, 0], 90))
        self.assertIsNone(rows['n2-g01-y0']['camera_mc'])
        self.assertIn('no panorama', rows['n2-g01-y0']['position_reason'])
        self.assertEqual(sum('panoid=near' in u for u in self.fetched), 2)
        self.assertEqual(sum('&ll=' in u for u in self.fetched), 2)   # sampling survives a failed lookup

    def test_a_different_grid_never_reuses_images_of_the_first(self):
        self.run_cmd('sample', '--cell', '0,0', '--grid', '1', '--yaws', '0')
        self.run_cmd('sample', '--cell', '0,0', '--grid', '2', '--yaws', '0')
        self.assertEqual(sorted(p.stem for p in self.folder.glob('*.jpg')),
                         ['n1-g00-y0', 'n2-g00-y0', 'n2-g01-y0'])
        before = len(self.fetched), len(self.lookups)
        self.run_cmd('sample', '--cell', '0,0', '--grid', '2', '--yaws', '0')
        self.assertEqual((len(self.fetched), len(self.lookups)), before)

    def test_dry_runs_send_nothing(self):
        self.folder.mkdir(parents=True)
        (self.folder / 'g00-y0.jpg').write_bytes(picture(20))
        self.run_cmd('sample', '--cell', '0,0', '--grid', '2', '--dry-run')
        self.run_cmd('positions', '--cell', '0,0', '--dry-run')
        self.assertEqual((self.fetched, self.lookups), ([], []))
        self.assertEqual([p.get('metadata_requests') for p in self.plans], [2, None, 3, None])
        self.assertFalse((self.folder / 'positions.json').exists())

    def test_positions_accepts_only_a_matching_panorama_from_any_grid(self):
        self.folder.mkdir(parents=True)
        (self.folder / 'g00-y0.jpg').write_bytes(picture(20))         # really from the 5 grid
        (self.folder / 'g01-y0.jpg').write_bytes(picture(20))         # replaced since: no match
        (self.folder / 'g02-y0.jpg').write_bytes(picture(20))         # no panorama at all
        self.views = {'three': 90, 'five': 20, 'newer': 200}
        self.nearest = {(3.0, 0.0): 'three', (5.0, 0.0): 'five', (3.0, 1.0): 'newer', (5.0, 1.0): 'newer'}
        out = self.run_cmd('positions', '--cell', '0,0', '--grids', '3,5')
        rows = self.index()
        self.assertEqual((rows['g00-y0']['pano_id'], rows['g00-y0']['camera_mc']), ('five', [50, 0]))
        self.assertIsNone(rows['g01-y0']['camera_mc'])
        self.assertIn('differs', rows['g01-y0']['position_reason'])
        self.assertIn('no panorama', rows['g02-y0']['position_reason'])
        self.assertIn('1 of 3 saved frames placed', out)
        self.assertEqual(len(self.fetched), 3)                        # 'newer' fetched once
        self.run_cmd('positions', '--cell', '0,0', '--grids', '3,5')
        self.assertEqual(self.index()['g00-y0']['camera_mc'], [50, 0])

    def test_only_frames_with_a_target_are_turned_to_face_it(self):
        self.nearest = {(1.0, 0.0): 'near'}                           # camera at (10, 0)
        aim = {'lat': 1.0, 'lon': 0.0, 'yaw': 45}
        lost = {**aim, 'lat': 2.0, 'target': {'x': 30, 'z': 0}}
        turned, plain, unknown = sv.locate_aims([{**aim, 'target': {'x': 30, 'z': 0}}, aim, lost])
        self.assertEqual((turned['yaw'], turned['requested_yaw']), (90, 45))
        self.assertIn('yaw=90&panoid=near', turned['image_url'])
        self.assertIn('yaw=45&panoid=near', plain['image_url'])
        self.assertNotIn('yaw', plain)
        self.assertNotIn('yaw', unknown)
        self.assertNotIn('image_url', unknown)

    def test_blank_frames_are_never_placed(self):
        self.folder.mkdir(parents=True)
        (self.folder / 'g00-y0.jpg').write_bytes(BLANK)
        (self.folder / 'g01-y0.jpg').write_bytes(b'not an image')
        self.nearest = {(3.0, 0.0): 'blank', (3.0, 1.0): 'blank'}
        self.run_cmd('positions', '--cell', '0,0', '--grids', '3')
        rows = self.index()
        self.assertEqual((rows['g00-y0']['camera_mc'], rows['g00-y0']['position_reason']), (None, sv.BLANK))
        self.assertIn('unreadable', rows['g01-y0']['position_reason'])
        self.assertEqual((self.lookups, self.fetched), ([], []))
        self.nearest = {(1.0, 0.0): 'blank'}
        self.run_cmd('sample', '--cell', '0,0', '--grid', '1', '--yaws', '0')
        row = self.index()['n1-g00-y0']
        self.assertEqual((row['camera_mc'], row['position_reason']), (None, sv.BLANK))

    def test_id_both_sampled_and_kept_is_placed_once_from_the_kept_image(self):
        self.folder.mkdir(parents=True)
        (self.folder / 'g00-y0.jpg').write_bytes(picture(200))
        kept = self.root / 'reference' / 'k.jpg'
        kept.parent.mkdir()
        kept.write_bytes(picture(20))
        (self.root / 'cells').mkdir()
        sv.kept_path(0, 0).write_text(json.dumps({'frames': [
            {'id': 'g00-y0', 'x': 0, 'z': 3, 'lat': 3.0, 'lon': 0.0, 'yaw': 0, 'path': 'k.jpg'}]}))
        self.views, self.nearest = {'near': 20}, {(3.0, 0.0): 'near'}
        out = self.run_cmd('positions', '--cell', '0,0', '--grids', '3,5')
        self.assertIn('1 of 1 saved frames placed', out)
        self.assertEqual(self.lookups, [(3.0, 0.0)])

    def test_interrupted_placement_keeps_settled_frames(self):
        self.folder.mkdir(parents=True)
        for name in ('g00-y0', 'g01-y0'):
            (self.folder / f'{name}.jpg').write_bytes(picture(20))
        self.views, self.nearest = {'a': 20, 'b': 20}, {(3.0, 0.0): 'a', (3.0, 1.0): 'b'}
        with mock.patch.object(sv, 'fetch_bytes', side_effect=[picture(20), KeyboardInterrupt]), \
             self.assertRaises(KeyboardInterrupt), contextlib.redirect_stdout(io.StringIO()):
            sv.main(['positions', '--cell', '0,0', '--grids', '3'])
        self.assertEqual(list(self.index()), ['g00-y0'])

    def test_keep_carries_the_sampled_camera_into_the_kept_file(self):
        self.views, self.nearest = {'near': 20}, {(1.0, 0.0): 'near'}
        self.run_cmd('sample', '--cell', '0,0', '--grid', '1', '--yaws', '0')
        (self.root / 'cells').mkdir()
        with mock.patch.object(sv, 'save_frame', return_value='photos/a.jpg') as save, \
             mock.patch.object(sv, 'ROOT', self.root):
            self.run_cmd('keep', '--cell', '0,0', '--grid', '1', '--yaws', '0', '--ids', 'n1-g00-y0')
        self.assertIn('panoid=near', save.call_args.args[2]['image_url'])
        self.assertEqual(sv.load_kept(0, 0)[0]['camera_mc'], [10, 0])
        self.assertEqual(len(self.lookups), 1)

    def test_keep_does_not_save_a_blank_picture(self):
        self.nearest = {(2.0, 0.0): 'blank', (2.0, 1.0): 'good'}
        manifest = []
        (self.root / 'cells').mkdir()
        with mock.patch.object(sv, 'load_manifest', lambda: manifest), \
             mock.patch.object(sv, 'append_manifest', manifest.append), \
             mock.patch.object(sv, 'ROOT', self.root):
            out = self.run_cmd('keep', '--cell', '0,0', '--grid', '2', '--yaws', '0',
                               '--ids', 'n2-g00-y0,n2-g01-y0')
        self.assertIn('not kept: n2-g00-y0', out)
        self.assertEqual([f['id'] for f in sv.load_kept(0, 0)], ['n2-g01-y0'])
        self.assertEqual(len(manifest), 1)
        self.assertEqual([p.stem for p in (self.root / 'reference').rglob('*.jpg')], ['n2-g01-y0'])
        row = self.index()['n2-g00-y0']
        self.assertEqual((row['camera_mc'], row['position_reason']), (None, sv.BLANK))

    def test_keep_withdraws_the_camera_of_an_earlier_blank_record(self):
        self.nearest = {(2.0, 0.0): 'blank', (2.0, 1.0): 'blank'}
        (self.root / 'cells').mkdir()
        reference = self.root / 'reference'
        reference.mkdir()
        (reference / 'old-blank.jpg').write_bytes(BLANK)
        (reference / 'old-real.jpg').write_bytes(picture(20))
        old = {'x': 0, 'z': 2, 'yaw': 0, 'note': 'n', 'camera_mc': [1, 2], 'camera_ll': [1.0, 2.0],
               'pano_id': 'old'}
        sv.kept_path(0, 0).write_text(json.dumps({'frames': [
            {**old, 'id': 'n2-g00-y0', 'path': 'old-blank.jpg'},
            {**old, 'id': 'n2-g01-y0', 'path': 'old-real.jpg'}]}))
        with mock.patch.object(sv, 'ROOT', self.root):
            out = self.run_cmd('keep', '--cell', '0,0', '--grid', '2', '--yaws', '0',
                               '--ids', 'n2-g00-y0,n2-g01-y0')
        self.assertIn('marked unavailable: n2-g00-y0\n', out)
        blank, real = sv.load_kept(0, 0)
        self.assertEqual((blank['camera_mc'], blank['status'], blank['unavailable_reason']),
                         (None, 'unavailable', sv.BLANK))
        self.assertNotIn('pano_id', blank)
        self.assertNotIn('camera_ll', blank)
        self.assertEqual(real, {**old, 'id': 'n2-g01-y0', 'path': 'old-real.jpg'})

    def test_keep_leaves_a_record_whose_saved_picture_is_missing(self):
        self.nearest = {(1.0, 0.0): 'blank'}
        (self.root / 'cells').mkdir()
        old = {'id': 'n1-g00-y0', 'x': 0, 'z': 3, 'yaw': 0, 'note': 'n', 'camera_mc': [1, 2],
               'pano_id': 'old', 'path': 'not-on-this-machine.jpg'}
        sv.kept_path(0, 0).write_text(json.dumps({'frames': [old]}))
        with mock.patch.object(sv, 'ROOT', self.root):
            out = self.run_cmd('keep', '--cell', '0,0', '--grid', '1', '--yaws', '0', '--ids', old['id'])
        self.assertIn('not kept: n1-g00-y0', out)
        self.assertNotIn('marked unavailable', out)
        self.assertEqual(sv.load_kept(0, 0), [old])

    def test_rerun_after_interrupted_sample_rechecks_saved_images(self):
        self.nearest = {(1.0, 0.0): 'blank'}
        argv = ['sample', '--cell', '0,0', '--grid', '1', '--yaws', '0,90']
        with mock.patch.object(sv, 'fetch_bytes', side_effect=[BLANK, KeyboardInterrupt]), \
             self.assertRaises(KeyboardInterrupt), contextlib.redirect_stdout(io.StringIO()):
            sv.main(argv)
        self.assertIsNotNone(self.index()['n1-g00-y0']['camera_mc'])   # left unchecked
        self.run_cmd(*argv)
        row = self.index()['n1-g00-y0']
        self.assertEqual((row['camera_mc'], row['position_reason']), (None, sv.BLANK))

    def test_positions_reports_a_sampled_id_whose_kept_image_is_missing(self):
        self.folder.mkdir(parents=True)
        (self.folder / 'g00-y0.jpg').write_bytes(picture(20))
        (self.root / 'cells').mkdir()
        sv.kept_path(0, 0).write_text(json.dumps({'frames': [
            {'id': 'g00-y0', 'x': 0, 'z': 3, 'lat': 3.0, 'lon': 0.0, 'yaw': 0, 'path': 'gone.jpg'}]}))
        for extra in ((), ('--dry-run',)):
            out = self.run_cmd('positions', '--cell', '0,0', *extra)
            self.assertIn('g00-y0: kept image is not on this machine', out)
            self.assertNotIn('no saved frames without a position', out)
        self.assertEqual((self.fetched, self.lookups), ([], []))

    def test_dry_run_states_why_nothing_would_be_requested(self):
        self.folder.mkdir(parents=True)
        (self.folder / 'g00-y0.jpg').write_bytes(BLANK)
        (self.folder / 'g01-y0.jpg').write_bytes(b'not an image')
        out = self.run_cmd('positions', '--cell', '0,0', '--dry-run')
        self.assertIn(f'g00-y0: {sv.BLANK}', out)
        self.assertIn('g01-y0: saved image unreadable', out)
        self.assertIn('nothing to request', out)
        self.assertEqual(self.plans, [])


if __name__ == '__main__':
    unittest.main()
