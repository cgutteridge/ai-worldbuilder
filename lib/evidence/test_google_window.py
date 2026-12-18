"""Offline authorization checks for both Google aerial window modes."""
from __future__ import annotations

import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

import google_aerial as ga
import google_window as gw


def _projection(points, zoom):
    """Return fictional tile fractions for synthetic MC points.

    @param points: MC points
    @param zoom: unused zoom level
    @returns: one fractional tile pair per point
    """
    del zoom
    return [(x / 40, z / 40) for x, z in points]


class WindowAuthorizationTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.sheets = Path(temp.name) / 'sheets'
        for patch in (
            mock.patch.object(ga, 'SHEETS', self.sheets),
            mock.patch.object(ga, 'mc_to_tile', side_effect=_projection),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def test_large_window_prints_plan_then_fetches(self):
        with mock.patch.object(ga, 'fetch_tile', return_value=Image.new('RGB', (256, 256))) as fetch, mock.patch(
            'sys.stdout', new_callable=io.StringIO,
        ) as out:
            gw.window_image(40, 40, 10, 10, 1, lambda *_: None)
        plan = json.loads(out.getvalue().splitlines()[0])
        self.assertEqual(plan['tile_count'], 4)
        self.assertEqual(fetch.call_count, 4)

    def test_no_authorization_flag_remains(self):
        with mock.patch('sys.stderr', new_callable=io.StringIO), self.assertRaises(SystemExit):
            gw.main(['crop', '--at', '40,40', '--download-authorized'])

    def test_dry_runs_describe_both_modes_without_fetching(self):
        for mode, prefix in (('crop', 'w'), ('plan', 'p')):
            with self.subTest(mode=mode), mock.patch.object(ga.urllib.request, 'urlopen') as network, mock.patch(
                'sys.stdout', new_callable=io.StringIO,
            ) as out:
                code = gw.main([mode, '--at', '40,40', '--half', '10x10', '--dry-run'])
            self.assertEqual(code, 0)
            plan = json.loads(out.getvalue())
            self.assertEqual(plan['output'], str(self.sheets / f'{prefix}_40_40.png'))
            self.assertEqual(plan['source'], 'google-satellite')
            self.assertEqual(plan['tile_count'], 4)
            self.assertGreater(plan['estimated_bytes'], 0)
            network.assert_not_called()
            self.assertFalse(self.sheets.exists())

    def test_both_modes_fetch_every_tile_after_printing_plan(self):
        for mode, prefix in (('crop', 'w'), ('plan', 'p')):
            plan_file = self.sheets.parent / 'plan.json'
            plan_file.write_text(json.dumps({'trees': [], 'skipped': []}))
            with self.subTest(mode=mode), mock.patch.object(
                ga, 'fetch_tile', return_value=Image.new('RGB', (256, 256), 'blue'),
            ) as fetch, mock.patch('sys.stdout', new_callable=io.StringIO):
                code = gw.main([mode, '--at', '40,40', '--half', '10x10', '--ppb', '1',
                                '--plan', str(plan_file)])
            self.assertEqual(code, 0)
            self.assertEqual(fetch.call_count, 4)
            self.assertTrue((self.sheets / f'{prefix}_40_40.png').is_file())


if __name__ == '__main__':
    unittest.main()
