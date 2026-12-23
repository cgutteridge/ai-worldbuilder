"""Synthetic aggregate download plans: printed, logged, never refused."""
import contextlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

from PIL import Image

import aerial_mosaic_guard
import commons_fetch
import fascia_read
import google_aerial
import google_window
import imagery_download as guard
import kartaview_fetch
import ref_fetch_agent
import streetview_sample


def plan(size):
    """An arbitrary provider, without any vendor-specific policy."""
    return guard.download_plan('fixture-lidar-image', ['https://imagery.example/tile'],
                               zoom=17, tile_count=9, estimated_bytes=size)


class ImageryPolicyTest(unittest.TestCase):
    def setUp(self):
        self.addCleanup(mock.patch.stopall)
        mock.patch.dict(os.environ, {'UNATTENDED': ''}).start()
        mock.patch('script_env.world_bound', return_value=False).start()

    def test_large_and_unknown_sizes_are_reported_not_refused(self):
        for size in (99_999_999, 100_000_000, 5_000_000_000, None):
            with self.subTest(size=size), contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertIsNone(guard.report_download(plan(size)))
            self.assertEqual(json.loads(out.getvalue())['estimated_bytes'], size)

    def test_removed_authorization_api_is_gone(self):
        for name in ('require_download_authorization', 'authorized_download', 'download_is_authorized',
                     'DOWNLOAD_LIMIT_BYTES'):
            self.assertFalse(hasattr(guard, name), name)
        with mock.patch.dict(os.environ, {'UNATTENDED': 'yes'}), contextlib.redirect_stdout(io.StringIO()) as out:
            guard.report_download(plan(None))
        self.assertIn('fixture-lidar-image', out.getvalue())

    def test_printed_and_logged_metadata_match_for_dry_and_real_runs(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            p = plan(100_000_000)
            for dry_run in (True, False):
                with self.subTest(dry_run=dry_run), contextlib.redirect_stdout(io.StringIO()) as out:
                    guard.report_download(p, root=root, dry_run=dry_run)
                printed = json.loads(out.getvalue())
                logged = json.loads((root / 'steplog/world.jsonl').read_text().splitlines()[-1])
                for key in ('source', 'host', 'zoom', 'tile_count', 'estimated_bytes'):
                    self.assertEqual(printed[key], logged[key])
                self.assertEqual(printed['source'], 'fixture-lidar-image')
                self.assertEqual(printed['host'], 'imagery.example')
                self.assertEqual(printed['estimated_mb'], 100)
                self.assertEqual(logged['dry_run'], dry_run)
                self.assertNotIn('download_authorized', logged)


class ImageToolBoundaryTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.addCleanup(mock.patch.stopall)
        mock.patch.dict(os.environ, {'UNATTENDED': ''}).start()
        mock.patch('script_env.world_bound', return_value=False).start()
        mock.patch('sys.stdout', new_callable=io.StringIO).start()

    def test_google_small_tile_without_flag_downloads(self):
        raw = io.BytesIO()
        Image.new('RGB', (256, 256), 'blue').save(raw, format='PNG')
        with mock.patch.object(google_aerial.urllib.request, 'urlopen', return_value=io.BytesIO(raw.getvalue())) as network:
            self.assertEqual(google_aerial.fetch_tile(1, 2, 19).size, (256, 256))
        network.assert_called_once()

    def test_google_small_sheet_and_window_without_flag(self):
        with mock.patch.object(google_aerial, 'mc_to_tile', side_effect=lambda pts, _z: [(x / 40, z / 40) for x, z in pts]), \
                mock.patch.object(google_aerial, 'fetch_tile', return_value=Image.new('RGB', (256, 256))) as fetch:
            self.assertEqual(google_aerial.sheet_image((1, 1, 79, 79), 20).size, (512, 512))
            self.assertEqual(google_window.window_image(40, 40, 10, 10, 1, lambda *_: None).size, (20, 20))
        self.assertEqual(fetch.call_count, 8)

    def test_google_cli_has_no_authorization_flag(self):
        with mock.patch.object(google_aerial, 'SHEETS', self.root), \
                mock.patch.object(google_aerial, 'mc_to_tile', side_effect=lambda pts, _z: [(x / 40, z / 40) for x, z in pts]), \
                mock.patch.object(google_aerial, 'fetch_tile', return_value=Image.new('RGB', (256, 256))) as fetch:
            self.assertEqual(google_aerial.main(['sheet', '--at', '40,40']), 0)
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                google_aerial.main(['sheet', '--at', '40,40', '--download-authorized'])
        self.assertTrue(fetch.called)

    def test_streetview_large_batch_prints_plan_then_fetches(self):
        frames = [{'id': str(i), 'url': 'https://street.example/?w=900&h=600'} for i in range(247)]
        with mock.patch.object(streetview_sample, 'SHEETS', self.root / 'sheet'), \
                mock.patch.object(streetview_sample, 'fetch_bytes', side_effect=OSError('stop')) as fetch:
            with self.assertRaises(OSError):
                streetview_sample.write_sheet(0, 0, frames, 'large')
        fetch.assert_called()
        plan_line = json.loads(sys.stdout.getvalue().splitlines()[0])
        self.assertEqual(plan_line['tile_count'], 247)
        self.assertGreaterEqual(plan_line['estimated_bytes'], 100_000_000)

    def test_fascia_kartaview_large_batch_prints_plan_then_downloads(self):
        target = {'x': 100.0, 'z': 100.0, 'fx': -1.0, 'fz': 0.0, 'half_width': 4.0, 'depth': 5.0}
        rows = [{'id': str(i), 'mc': (80 - 5 * i, 100), 'heading': 90,
                 'fileurlProc': f'https://photos.example/{i}.jpg', 'width': 4000, 'height': 3000}
                for i in range(3)]
        with mock.patch.object(kartaview_fetch, 'download_photo') as download:
            fascia_read.kartaview_frames(target, self.root, query=lambda *_: rows)
        download.assert_called()
        self.assertGreaterEqual(json.loads(sys.stdout.getvalue().splitlines()[0])['estimated_bytes'], 36_000_000)

    def test_nested_tile_reports_keep_one_aggregate_summary(self):
        aggregate = plan(50_000_000)
        with contextlib.redirect_stdout(io.StringIO()) as out:
            guard.report_download(aggregate)
            with guard.planned_download(aggregate):
                guard.report_download(plan(1000))
                guard.report_download(plan(2000))
        self.assertEqual(len(out.getvalue().splitlines()), 1)
        self.assertEqual(json.loads(out.getvalue())['estimated_bytes'], 50_000_000)

    def test_streetview_dry_run_and_real_cli(self):
        frames = [{'id': str(i), 'url': 'https://street.example/?w=900&h=600'} for i in range(247)]
        with mock.patch.object(streetview_sample, 'build_frames', return_value=frames), \
                mock.patch.object(streetview_sample, 'SHEETS', self.root), \
                mock.patch.object(streetview_sample, 'locate_aims', return_value=[]), \
                mock.patch.object(streetview_sample, 'write_sheet', return_value=self.root / 'out.png') as write:
            self.assertEqual(streetview_sample.main(['sample', '--cell', '0,0', '--dry-run']), 0)
            write.assert_not_called()
            self.assertEqual(streetview_sample.main(['sample', '--cell', '0,0']), 0)
            write.assert_called_once()

    def test_kartaview_aggregate_and_unknown_direct_photo_are_planned_then_fetched(self):
        rows = [{'id': str(i), 'fileurlProc': f'https://photos.example/{i}.jpg', 'lat': 50.9, 'lng': -1.4,
                 'width': 4000, 'height': 3000} for i in range(3)]
        args = SimpleNamespace(ids='1,2,3', dir='photos', image_size=None, dry_run=False,
                               place='fixture', useful='maybe', notes='')
        raw = mock.MagicMock()
        raw.__enter__.return_value.read.return_value = b'jpeg'
        with mock.patch.object(kartaview_fetch, 'known', return_value=set()), \
                mock.patch.object(kartaview_fetch, '_json', side_effect=[{'result': {'data': row}} for row in rows]), \
                mock.patch.object(kartaview_fetch, 'REF', self.root), \
                mock.patch.object(kartaview_fetch, 'ROOT', self.root), \
                mock.patch.object(kartaview_fetch, 'll_to_mc', return_value=[(1, 2)]), \
                mock.patch.object(kartaview_fetch.subprocess, 'run'), \
                mock.patch.object(kartaview_fetch.urllib.request, 'urlopen', return_value=raw) as network:
            kartaview_fetch.cmd_get(args)
            self.assertEqual(network.call_count, 3)
            kartaview_fetch.download_photo({'fileurlProc': 'https://photos.example/unknown.jpg'}, self.root / 'x.jpg')
        self.assertEqual(network.call_count, 4)
        plans = [json.loads(line) for line in sys.stdout.getvalue().splitlines() if line.startswith('{')]
        self.assertEqual(plans[0]['estimated_bytes'], 108_000_000)
        self.assertIsNone(plans[-1]['estimated_bytes'])

    def test_standalone_reference_transport_reports_unknown_then_fetches(self):
        with mock.patch.object(ref_fetch_agent, 'host_allowed', return_value=True), \
                mock.patch.object(ref_fetch_agent.urllib.request, 'build_opener') as network:
            network.return_value.open.return_value.__enter__.return_value.read.return_value = b'image'
            self.assertEqual(ref_fetch_agent.direct_fetch('https://imagery.example/x', None, 1), b'image')
            self.assertEqual(ref_fetch_agent.fetch_bytes('https://imagery.example/x', prefer_sidecar=False), b'image')
            self.assertEqual(ref_fetch_agent.sidecar_fetch('https://imagery.example/x', None, 1), b'image')
        plans = [json.loads(line) for line in sys.stdout.getvalue().splitlines() if line.startswith('{')]
        self.assertGreaterEqual(len(plans), 3)
        self.assertTrue(all(p['estimated_bytes'] is None for p in plans))

    def test_reference_transport_inherits_small_plan_and_forwards_sidecar_metadata(self):
        with mock.patch.object(ref_fetch_agent, 'host_allowed', return_value=True), \
                mock.patch.object(ref_fetch_agent.urllib.request, 'build_opener') as network:
            network.return_value.open.return_value.__enter__.return_value.read.return_value = b'image'
            with guard.planned_download(plan(1000)):
                self.assertEqual(ref_fetch_agent.direct_fetch('https://imagery.example/x', None, 1), b'image')
                self.assertEqual(ref_fetch_agent.sidecar_fetch('https://imagery.example/x', None, 1), b'image')
            message = json.loads(network.return_value.open.call_args.args[0].data)
        self.assertEqual(message['imagery_plan']['estimated_bytes'], 1000)
        self.assertEqual(message['imagery_plan']['source'], 'fixture-lidar-image')
        self.assertNotIn('download_authorized', message)
        self.assertIsNone(guard.current_download_plan())

    def test_reference_cli_dry_run_checks_plan_without_fetching(self):
        with mock.patch('script_env.activate_world_from_args'), \
                mock.patch.object(ref_fetch_agent, 'direct_fetch') as direct, \
                mock.patch.object(ref_fetch_agent, 'fetch_bytes') as fetch, \
                contextlib.redirect_stderr(io.StringIO()) as out:
            self.assertEqual(ref_fetch_agent.main(['--world', 'fixture', '--get', 'https://imagery.example/x',
                                                  '--image-size', '4000x3000', '--source', 'fixture', '--dry-run']), 0)
        self.assertEqual(json.loads(out.getvalue())['estimated_bytes'], 36_000_000)
        direct.assert_not_called()
        fetch.assert_not_called()

    def test_reference_dry_run_cannot_start_server_or_probe(self):
        with mock.patch.object(ref_fetch_agent, 'serve') as serve, \
                mock.patch.object(ref_fetch_agent, 'probe_host_network') as probe, \
                contextlib.redirect_stderr(io.StringIO()):
            for args in ([], ['--probe']):
                with self.assertRaises(SystemExit) as exc:
                    ref_fetch_agent.main(['--world', 'fixture', '--dry-run', *args])
                self.assertEqual(exc.exception.code, 2)
        serve.assert_not_called()
        probe.assert_not_called()

    def test_commons_aggregate_is_planned_and_dry_run_does_not_fetch(self):
        pages = {str(i): {'imageinfo': [{'thumburl': f'https://upload.example/{i}.jpg',
                                      'thumbwidth': 4000, 'thumbheight': 3000}]} for i in range(3)}
        args = SimpleNamespace(ids='1,2,3', dir='photos', dry_run=True)
        with mock.patch.object(commons_fetch, 'known', return_value=set()), \
                mock.patch.object(commons_fetch, '_get', return_value={'query': {'pages': pages}}), \
                mock.patch.object(commons_fetch, 'REF', self.root), \
                mock.patch.object(commons_fetch.urllib.request, 'urlopen') as network:
            commons_fetch.cmd_get(args)
        network.assert_not_called()
        self.assertFalse((self.root / 'photos').exists())
        self.assertEqual(json.loads(sys.stdout.getvalue().splitlines()[0])['estimated_bytes'], 108_000_000)
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            commons_fetch.main(['get', '1', '--place', 'x', '--dir', 'd', '--download-authorized'])


class MosaicProviderTest(unittest.TestCase):
    def setUp(self):
        self.addCleanup(mock.patch.stopall)
        mock.patch.dict(os.environ, {'UNATTENDED': ''}).start()
        mock.patch('script_env.world_bound', return_value=False).start()
        self.stdout = mock.patch('sys.stdout', new_callable=io.StringIO).start()

    def provider(self):
        """A third-party provider with large tiles, independent of any world."""
        p = SimpleNamespace(TILE_PX=2000, fetch_tile=mock.Mock(return_value=b'image'),
                            stitch_mosaic=mock.Mock(return_value='mosaic'), cmd_build=mock.Mock(return_value=0))
        p.source_for_zoom = lambda z: f'fixture-source-{z}'
        p.tile_url = lambda z, x, y: f'https://tiles.example/{z}/{x}/{y}'
        p.mosaic_offsets = lambda size: [(x, y) for x in range(size) for y in range(size)]
        p.resolve_centre = lambda args: (19, 10, 20)
        p.place_dir = lambda args: Path('output')
        p.mosaic_path = lambda *args: Path('output/mosaic.png')
        p.main = lambda argv: p.cmd_build(SimpleNamespace(size=3, no_fetch=False, dry_run='--dry-run' in argv))
        return p

    def test_mosaic_aggregate_prints_plan_then_runs_provider(self):
        p = self.provider()
        original = p.stitch_mosaic
        p = aerial_mosaic_guard.guard_provider(p)
        self.assertEqual(p.stitch_mosaic(Path('out'), 19, 10, 20, 3), 'mosaic')
        original.assert_called_once()
        self.assertEqual(json.loads(self.stdout.getvalue().splitlines()[0])['estimated_bytes'], 108_000_000)

    def test_cli_dry_run_and_real_run_use_declared_source(self):
        p = aerial_mosaic_guard.guard_provider(self.provider())
        self.assertEqual(p.main(['--dry-run']), 0)
        summary = json.loads(self.stdout.getvalue().splitlines()[0])
        self.assertEqual(summary['source'], 'fixture-source-19')
        self.assertEqual(summary['host'], 'tiles.example')
        self.assertEqual(summary['estimated_bytes'], 108_000_000)
        self.assertEqual(p.main([]), 0)

    def test_missing_provider_metadata_fails_clearly(self):
        with self.assertRaisesRegex(ValueError, 'TILE_PX'):
            aerial_mosaic_guard.guard_provider(SimpleNamespace())
