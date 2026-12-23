"""Fixture-only aggregate acquisition and unchanged sampler compatibility."""
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image

import street_frame_acquisition as acquisition
import streetview_sample as legacy
import cell_sources


class Acquisition(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.fetches = []
        self.provider = SimpleNamespace(
            frame_url=lambda lat, lon, yaw: f'https://images.example/frame?w=900&h=600&yaw={yaw}&ll={lat},{lon}',
            load_kept=lambda tx, tz: json.loads(self.kept(tx, tz).read_text())['frames'] if self.kept(tx, tz).exists() else [],
            kept_path=self.kept, save_frame=self.save)
        self.row = {'id': 'fixture-street', 'types': ['streetlevel'], 'home': 'world', 'licence': 'fixture attribution'}
        self.resolve = patch.object(acquisition, 'selected_provider', return_value=(self.row, self.provider, None))
        self.resolve.start()
        self.addCleanup(self.resolve.stop)

    def kept(self, tx, tz):
        return self.root / 'site' / 'cells' / f'{tx}_{tz}-STREETVIEW.json'

    def save(self, tx, tz, frame, note):
        self.fetches.append(frame['url'])
        rel = f"photos/streetview/{tx}_{tz}/{frame['id']}.jpg"
        path = self.root / 'reference' / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(frame['url'].encode())
        return rel

    def buildings(self, n=2, **extra):
        return [{'way_id': str(i), 'cells': {(i * 40 + x, z) for x in range(4) for z in range(3)}, 'front': 'N', **extra} for i in range(n)]

    def plan(self, n=2, **extra):
        return acquisition.prepare(self.buildings(n, **extra), source='fixture-street', root=self.root,
                                   to_latlon=lambda x, z: (z / 100, x / 100))

    def run_plan(self, plan, **args):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            result = acquisition.execute(plan, provider=self.provider, root=self.root, **args)
        return result, out.getvalue()

    def test_dry_run_prints_candidates_selections_hosts_paths_and_guard_counts(self):
        plan = self.plan()
        _, output = self.run_plan(plan, dry_run=True)
        printed, guard = map(json.loads, output.splitlines())
        self.assertEqual(printed['actual_hosts'], ['images.example'])
        self.assertEqual((printed['metadata_requests'], printed['image_requests']), (0, 2))
        self.assertEqual(guard['estimated_bytes'], 3_240_000)
        self.assertIsNone(guard['zoom'])
        self.assertEqual(len(printed['buildings'][0]['candidates']), 2)
        self.assertEqual(len(printed['buildings'][0]['selected']), 1)
        self.assertTrue(printed['buildings'][0]['selected'][0]['path'].startswith(str(self.root)))
        self.assertEqual(self.fetches, [])
        self.assertFalse((self.root / 'reference').exists())

    def test_primary_extra_cache_target_identity_and_attribution(self):
        plan = self.plan(disputed_detail='entrance occluded')
        self.assertEqual(plan['image_requests'], 4)
        self.assertEqual(plan['estimated_bytes'], 6_480_000)
        result, _ = self.run_plan(plan)
        self.assertEqual(len(self.fetches), 4)
        frame = result['buildings'][0]['selected'][0]
        self.assertEqual(frame['status'], 'available')
        self.assertEqual(frame['attribution'], 'fixture attribution')
        cached = self.plan(disputed_detail='entrance occluded')
        self.assertEqual((cached['cached_count'], cached['image_requests'], cached['estimated_bytes']), (4, 0, 0))
        # A nearby camera cannot silently prove that another target was covered.
        kept = json.loads(self.kept(0, 0).read_text())
        for f in kept['frames']:
            f['target_way'] = 'another-way'
        self.kept(0, 0).write_text(json.dumps(kept))
        self.assertGreater(self.plan(disputed_detail='entrance occluded')['image_requests'], 0)

    def test_rounded_aim_collision_keeps_distinct_requests_bytes_and_cache(self):
        buildings = [{'way_id': str(width), 'cells': {(x, z) for x in range(width) for z in range(3)},
                      'front': 'N'} for width in (3, 4)]

        def prepare():
            return acquisition.prepare(buildings, source='fixture-street', root=self.root,
                                       to_latlon=lambda x, z: (z / 100, x / 100))

        plan = prepare()
        frames = [b['selected'][0] for b in plan['buildings']]
        self.assertEqual(frames[0]['aim_id'], frames[1]['aim_id'])
        self.assertNotEqual(frames[0]['url'], frames[1]['url'])
        self.assertEqual(plan['image_requests'], 2)
        self.assertEqual(plan['estimated_bytes'], 3_240_000)
        self.assertNotEqual(frames[0]['id'], frames[1]['id'])
        self.assertNotEqual(frames[0]['path'], frames[1]['path'])
        self.run_plan(plan)
        self.assertEqual(self.fetches, [f['url'] for f in frames])
        kept = self.provider.load_kept(*frames[0]['cell'])
        self.assertEqual(len(kept), 2)
        for frame in frames:
            self.assertEqual(frame['status'], 'available')
            self.assertEqual(Path(frame['path']).read_bytes(), frame['url'].encode())
            record = next(f for f in kept if f['target_way'] == frame['target_way'])
            self.assertEqual(record['url'], frame['url'])
            self.assertEqual(record['path'], frame['reference_path'])
        cached = prepare()
        self.assertEqual((cached['cached_count'], cached['image_requests']), (2, 0))
        for before, after in zip(frames, [b['selected'][0] for b in cached['buildings']]):
            self.assertEqual(after['path'], before['path'])
            self.assertEqual(Path(after['path']).read_bytes(), after['url'].encode())

    def test_identical_source_url_shares_one_request_across_cells_with_target_metadata(self):
        self.provider.frame_url = lambda *_: 'https://images.example/shared?w=900&h=600'
        buildings = self.buildings(1)
        buildings.append({**buildings[0], 'way_id': 'another-target',
                          'cells': {(x + 128, z) for x, z in buildings[0]['cells']}})

        def prepare():
            return acquisition.prepare(buildings, source='fixture-street', root=self.root,
                                       to_latlon=lambda x, z: (z / 100, x / 100))

        plan = prepare()
        frames = [b['selected'][0] for b in plan['buildings']]
        self.assertEqual(plan['image_requests'], 1)
        self.assertEqual(plan['estimated_bytes'], 1_620_000)
        self.assertNotEqual(frames[0]['cell'], frames[1]['cell'])
        self.assertEqual(frames[0]['path'], frames[1]['path'])
        self.run_plan(plan)
        self.assertEqual(len(self.fetches), 1)
        for frame in frames:
            kept = self.provider.load_kept(*frame['cell'])
            self.assertEqual(kept[0]['target_way'], frame['target_way'])
            self.assertEqual(kept[0]['path'], frame['reference_path'])
            self.assertEqual(Path(frame['path']).read_bytes(), frame['url'].encode())
        cached = prepare()
        self.assertEqual((cached['cached_count'], cached['image_requests']), (2, 0))

    def test_large_aggregate_prints_plan_then_fetches(self):
        result, output = self.run_plan(self.plan(62))  # 100.44 MB
        printed, logged_plan = map(json.loads, output.splitlines()[:2])
        self.assertGreaterEqual(logged_plan['estimated_bytes'], 100_000_000)
        self.assertEqual(len(self.fetches), 62)

    def test_unknown_size_is_reported_then_fetched(self):
        self.provider.frame_url = lambda *_: 'https://images.example/unknown-size'
        plan = self.plan(1)
        self.assertIsNone(plan['estimated_bytes'])
        _, output = self.run_plan(plan)
        self.assertIsNone(json.loads(output.splitlines()[1])['estimated_bytes'])
        self.assertEqual(len(self.fetches), 1)

    def test_failure_never_expands_budget_and_preserves_reason(self):
        def fail(*args):
            self.fetches.append('failed-request')
            raise OSError('fixture source unavailable')
        self.provider.save_frame = fail
        result, _ = self.run_plan(self.plan(1))
        self.assertEqual(self.fetches, ['failed-request'])
        self.assertEqual(result['buildings'][0]['selected'][0]['unavailable_reason'], 'fixture source unavailable')

    def test_unsupported_source_no_listing_or_fallback(self):
        self.resolve.stop()
        with patch.object(cell_sources, 'provider_by_id', return_value=self.row), patch.object(cell_sources, 'provider_package_dir', return_value=None):
            plan = acquisition.prepare(self.buildings(1), source='fixture-street', root=self.root,
                                       to_latlon=lambda *_: (0, 0), catalogue={'providers': [self.row]})
        self.assertEqual(plan['metadata_requests'], 0)
        self.assertEqual(plan['metadata_discovery'], 'not performed')
        self.assertIn('no directed-frame API', plan['unavailable_reason'])
        self.assertEqual(plan['image_requests'], 0)

    def test_system_and_local_package_homes_resolve_existing_loader(self):
        self.resolve.stop()
        for home in ('system', 'world'):
            package = self.root / home / 'providers' / 'fixture-street'
            module = package / 'get' / 'streetview_sample.py'
            module.parent.mkdir(parents=True)
            module.write_text('def frame_url(*a): pass\ndef save_frame(*a): pass\ndef load_kept(*a): pass\ndef kept_path(*a): pass\n')
            data = {'providers': [{**self.row, 'package': 'providers/fixture-street', 'home': home}]}
            import script_env
            with patch.object(script_env, 'TOOL_ROOT', self.root / 'system'), patch.object(script_env, 'ROOT', self.root / 'world'):
                row, provider, reason = acquisition.selected_provider('fixture-street', data)
            self.assertEqual(row['home'], home)
            self.assertIsNone(reason)
            self.assertEqual(Path(provider.__file__), module.resolve())

    def test_existing_saver_manifest_and_kept_metadata_route(self):
        from functools import partial
        import ref_manifest
        manifest = self.root / 'reference' / 'manifest.jsonl'
        # Use the real provider persistence, with only its byte transport faked.
        with patch.object(legacy, 'REF', self.root / 'reference'), \
             patch.object(legacy, 'CELLS', self.root / 'site' / 'cells'), \
             patch.object(legacy, 'fetch_bytes', return_value=b'fixture bytes') as fetch, \
             patch.object(legacy.pano_position, 'locate', return_value={
                 'camera_mc': None, 'position_reason': 'fixture lookup down'}) as locate, \
             patch.object(legacy, 'load_manifest', partial(ref_manifest.load_manifest, manifest)), \
             patch.object(legacy, 'append_manifest', lambda row: ref_manifest.append_manifest(row, manifest)):
            self.resolve.return_value = (self.row, legacy, None)
            plan = self.plan(1)
            with contextlib.redirect_stdout(io.StringIO()):
                acquisition.execute(plan, provider=legacy, root=self.root)
            frame = plan['buildings'][0]['selected'][0]
            self.assertEqual(frame['status'], 'available', frame.get('unavailable_reason'))
            self.assertTrue(Path(frame['path']).is_file())
            rows = ref_manifest.load_manifest(manifest)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]['url'], frame['url'])
            self.assertEqual(locate.call_count, 1)
            self.assertEqual((frame['camera_mc'], frame['position_reason']), (None, 'fixture lookup down'))
            self.assertEqual(rows[0]['bbox_mc'], [frame['x'], frame['z'], frame['x'], frame['z']])
            self.assertEqual(self.plan(1)['image_requests'], 0)
            self.assertEqual(fetch.call_count, 1)
            legacy.save_frame(*frame['cell'], frame, 'duplicate fixture')
            self.assertEqual(len(ref_manifest.load_manifest(manifest)), 1)

    def test_provider_positions_are_saved_with_kept_frames(self):
        calls = []

        def locate_aims(frames, *, dry_run, root):
            calls.append((len(frames), dry_run))
            return [] if dry_run else [
                {'camera_mc': [7, -9], 'pano_id': 'pano-a', 'captured': '2024-07'},
                {'camera_mc': None, 'position_reason': 'no panorama near the requested point'}]

        self.provider.locate_aims = locate_aims
        plan = self.plan()
        self.assertEqual(plan['metadata_requests'], 2)
        self.run_plan(plan, dry_run=True)
        self.assertEqual((calls, self.fetches), ([(2, True)], []))
        result, _ = self.run_plan(plan)
        first, second = [b['selected'][0] for b in result['buildings']]
        self.assertEqual((first['camera_mc'], first['pano_id'], first['captured']), ([7, -9], 'pano-a', '2024-07'))
        self.assertIsNone(second['camera_mc'])
        self.assertEqual(second['status'], 'available')
        cells = {tuple(f['cell']) for f in (first, second)}
        saved = {f['id']: f for cell in cells for f in acquisition.cached_frames(cell, root=self.root)}
        self.assertEqual(saved[first['id']]['camera_mc'], [7, -9])
        self.assertEqual(saved[second['id']]['position_reason'], 'no panorama near the requested point')
        again = self.plan()
        self.assertEqual(again['metadata_requests'], 0)
        self.assertEqual(again['buildings'][0]['selected'][0]['camera_mc'], [7, -9])

    def test_saved_record_and_cache_hit_hold_the_yaw_of_the_fetched_image(self):
        self.provider.locate_aims = lambda frames, **_: [
            {'camera_mc': [7, -9], 'yaw': 171, 'requested_yaw': f['yaw']} for f in frames]
        plan = self.plan(1)
        requested = plan['buildings'][0]['selected'][0]['yaw']
        result, _ = self.run_plan(plan)
        frame = result['buildings'][0]['selected'][0]
        self.assertEqual((frame['yaw'], frame['requested_yaw']), (171, requested))
        hit = self.plan(1)['buildings'][0]['selected'][0]
        self.assertTrue(hit['cached'])
        self.assertEqual((hit['yaw'], hit['requested_yaw']), (171, requested))
        saved = acquisition.cached_frames(tuple(frame['cell']), root=self.root)
        self.assertEqual(saved[0]['yaw'], 171)

    def test_sample_index_supplies_positions_and_unrecorded_images_stay_unknown(self):
        folder = self.root / 'instance' / 'streetview' / '0_0'
        folder.mkdir(parents=True)
        for name in ('g00-y0', 'g00-y90', 'g01-y0'):
            (folder / f'{name}.jpg').write_bytes(b'')
        legacy.pano_position.write_index(folder, {
            'g00-y0': {'id': 'g00-y0', 'yaw': 0, 'x': 1, 'z': 2, 'camera_mc': [5, 6]},
            'g00-y90': {'id': 'g00-y90', 'yaw': 90, 'camera_mc': None, 'position_reason': 'differs'}})
        rows = {f['id']: f for f in acquisition.cached_frames((0, 0), root=self.root)}
        self.assertEqual(rows['g00-y0'], {'id': 'g00-y0', 'camera_mc': [5, 6], 'yaw': 0})
        self.assertEqual((rows['g00-y90']['camera_mc'], rows['g00-y90']['position_reason']), (None, 'differs'))
        self.assertEqual(rows['g01-y0'], {'id': 'g01-y0', 'camera_mc': None})

    def test_blank_picture_is_unavailable_without_a_camera_and_is_not_stored(self):
        buf = io.BytesIO()
        Image.new('RGB', (60, 40)).save(buf, format='JPEG')
        self.resolve.return_value = (self.row, legacy, None)
        with patch.object(legacy, 'REF', self.root / 'reference'), \
             patch.object(legacy, 'CELLS', self.root / 'site' / 'cells'), \
             patch.object(legacy, 'fetch_bytes', return_value=buf.getvalue()), \
             patch.object(legacy, 'locate_aims', lambda frames, **_: [{'camera_mc': [7, -9]} for _ in frames]), \
             patch.object(legacy, 'append_manifest') as logged:
            plan = self.plan(1)
            with contextlib.redirect_stdout(io.StringIO()):
                acquisition.execute(plan, provider=legacy, root=self.root)
        frame = plan['buildings'][0]['selected'][0]
        self.assertEqual((frame['status'], frame['unavailable_reason']), ('unavailable', legacy.BLANK))
        self.assertEqual((frame['camera_mc'], frame['position_reason']), (None, legacy.BLANK))
        self.assertFalse(Path(frame['path']).exists())
        self.assertFalse(self.kept(0, 0).exists())
        logged.assert_not_called()

    def test_same_url_for_another_target_in_a_later_run_keeps_its_own_file(self):
        self.provider.frame_url = lambda *_: 'https://images.example/shared?w=900&h=600'
        self.provider.locate_aims = lambda frames, **_: [
            {'camera_mc': [7, -9], 'yaw': round(f['target']['x'])} for f in frames]

        def save(tx, tz, frame, note):
            rel = self.save(tx, tz, frame, note)
            (self.root / 'reference' / rel).write_text(str(frame['yaw']))
            return rel
        self.provider.save_frame = save
        first_building, second_building = self.buildings()

        def fetch(building):
            plan = acquisition.prepare([building], source='fixture-street', root=self.root,
                                       to_latlon=lambda x, z: (z / 100, x / 100))
            return self.run_plan(plan)[0]['buildings'][0]['selected'][0]

        first, second = fetch(first_building), fetch(second_building)
        self.assertEqual(first['url'], second['url'])
        self.assertNotEqual(first['path'], second['path'])
        again = fetch(first_building)
        self.assertTrue(again['cached'])
        self.assertEqual(Path(again['path']).read_text(), str(again['yaw']))
        self.assertEqual(len(self.fetches), 2)

    def test_same_url_for_another_target_in_one_run_keeps_its_own_yaw_and_file(self):
        self.provider.frame_url = lambda *_: 'https://images.example/shared?w=900&h=600'
        self.provider.locate_aims = lambda frames, **_: [
            {'camera_mc': [7, -9], 'yaw': round(f['target']['x'])} for f in frames]

        def save(tx, tz, frame, note):
            rel = self.save(tx, tz, frame, note)
            (self.root / 'reference' / rel).write_text(str(frame['yaw']))
            return rel
        self.provider.save_frame = save
        plan = self.plan()
        self.assertEqual(plan['image_requests'], 2)
        self.run_plan(plan)
        first, second = [b['selected'][0] for b in plan['buildings']]
        self.assertEqual(first['url'], second['url'])
        self.assertNotEqual((first['yaw'], first['path']), (second['yaw'], second['path']))
        for frame in (first, second):
            self.assertEqual(frame['yaw'], round(frame['target']['x']))
            self.assertEqual(Path(frame['path']).read_text(), str(frame['yaw']))
        self.assertEqual(len(self.fetches), 2)

    def test_cache_hit_takes_a_camera_placed_later_by_positions(self):
        self.provider.locate_aims = lambda frames, **_: [
            {'camera_mc': None, 'position_reason': 'lookup failed'} for _ in frames]
        self.run_plan(self.plan(1))
        record = json.loads(self.kept(0, 0).read_text())['frames'][0]
        record['id'] = 'older-id'       # positions.json is keyed by the saved record's id
        self.kept(0, 0).write_text(json.dumps({'frames': [record]}))
        legacy.pano_position.write_index(self.root / 'instance' / 'streetview' / '0_0', {
            'older-id': {'id': 'older-id', 'yaw': record['yaw'], 'camera_mc': [5, 6], 'pano_id': 'pano-b'}})
        frame = self.plan(1)['buildings'][0]['selected'][0]
        self.assertTrue(frame['cached'])
        self.assertEqual((frame['camera_mc'], frame['pano_id']), ([5, 6], 'pano-b'))
        self.assertNotIn('position_reason', frame)

    def test_unaffected_legacy_keep_still_fetches_all_explicit_ids(self):
        frames = [{'id': 'one', 'url': 'https://images.example/frame?w=900&h=600'},
                  {'id': 'two', 'url': 'https://images.example/frame?w=900&h=600'}]
        args = SimpleNamespace(cell='0,0', yaws='0', grid=1, ids='one,two', note='legacy', dry_run=False)
        with patch.object(legacy, 'build_frames', return_value=frames), patch.object(legacy, 'load_kept', return_value=[]), \
             patch.object(legacy, 'save_frame', return_value='fixture.jpg') as save, \
             patch.object(legacy, 'kept_path', return_value=self.root / 'legacy.json'), \
             patch.object(legacy, 'SHEETS', self.root), \
             patch.object(legacy, 'locate_aims', return_value=[{'camera_mc': None}] * 2), \
             patch.object(legacy, 'ROOT', self.root), patch.object(legacy, 'report_download'), \
             contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(legacy.cmd_keep(args), 0)
        self.assertEqual(save.call_count, 2)


if __name__ == '__main__':
    unittest.main()
