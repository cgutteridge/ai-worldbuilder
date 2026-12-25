"""site_pages: media matching only links existing files; status classification; issue lookup (temp files only)."""
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

import site_pages as sp


class TestSitePages(unittest.TestCase):
    def test_find_media_links_only_existing_matching_images(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            for n in ['cell_47_m45_ground-preview.png', 'cell_47_m45_ground-kinds.png', 'cmp-47_m45-strip.png',
                      'other.png', 'cell_marker_47_m45-preview.png', 'cell_47_m45_notes.txt', 'extra.png',
                      'cell_48_m44_ground-preview.png']:
                (d / n).write_bytes(b'x')
            sts = {'ground-layer': {'plan': 'cell_47_m45_ground'}}
            got = {f.name: g for g, f in sp.find_media((47, -45), sts, d, {'extra.png': ['47,-45']})}
            self.assertEqual(set(got), {'cell_47_m45_ground-preview.png', 'cell_47_m45_ground-kinds.png',
                                        'cmp-47_m45-strip.png', 'extra.png'})
            self.assertEqual(got['cell_47_m45_ground-kinds.png'], 'cell_47_m45_ground')
            self.assertEqual(got['cmp-47_m45-strip.png'], 'Comparisons and extras')
            self.assertEqual(sp.find_media((47, -45), sts, d / 'missing'), [])

    def test_full_run_checks_every_cell_in_one_pass_and_caches_the_gaps(self):
        """#720: the gaps come from one shared pass, and a cached run reuses them without checking."""
        stages = {(2, 1): {}, (1, 1): {}}
        found = {(1, 1): {'layers': ['ground']}, (2, 1): {'layers': ['trees']}}
        check = mock.Mock(return_value=found)
        with tempfile.TemporaryDirectory() as d:
            pages = Path(d) / 'pages'
            with mock.patch.multiple(sp, PAGES=pages, GAPS_CACHE=pages / 'gaps.json', MEDIA=Path(d) / 'media',
                                     MEDIA_MAP=pages / 'map.json', ISSUES=Path(d) / 'ISSUES.txt', ROOT=Path(d)), \
                    mock.patch.multiple(sp.ss, load_stages=lambda: stages, marker_cell=lambda: None,
                                        lock_line=lambda: 'free', LOCK=Path(d) / 'lock.json',
                                        RUN_LOG=Path(d) / 'log.txt', CENTRE=(1, 1)), \
                    mock.patch.multiple(sp.dr, load_decisions=dict, load_evidence=dict), \
                    mock.patch.dict(sys.modules, {'cell_gaps': types.SimpleNamespace(gaps_by_cell=check)}):
                sp.regenerate()
                first = (pages / 'cell-1_1.html').read_text()
                sp.regenerate(cached_gaps=True)
                again = (pages / 'cell-1_1.html').read_text()
        check.assert_called_once_with([(1, 1), (2, 1)])
        for text in (first, again):
            self.assertIn('remaining per cell_gaps: layers 1', text)

    def test_full_run_lists_images_and_reads_text_files_once(self):
        """#745: the images, issues and run log are read once per run, and each cell still gets its own."""
        stages = {(2, 1): {}, (1, 1): {}}
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            pages, media = d / 'pages', d / 'media'
            media.mkdir()
            for name in ('1_1-preview.png', '2_1-preview.png'):
                (media / name).write_bytes(b'x')
            (d / 'ISSUES.txt').write_text('I-001  M  A  open  at 1,1\nI-002  M  B  open  at 2,1\n')
            (d / 'log.txt').write_text('## 2026-01-01 10:00 — cell 1,1\nfirst note\n\n## 2026-01-01 11:00 — cell 2,1\nsecond note\n')
            with mock.patch.multiple(sp, PAGES=pages, GAPS_CACHE=pages / 'gaps.json', MEDIA=media,
                                     MEDIA_MAP=pages / 'map.json', ISSUES=d / 'ISSUES.txt', ROOT=d), \
                    mock.patch.multiple(sp.ss, load_stages=lambda: stages, marker_cell=lambda: None,
                                        lock_line=lambda: 'free', LOCK=d / 'lock.json',
                                        RUN_LOG=d / 'log.txt', CENTRE=(1, 1)), \
                    mock.patch.multiple(sp.dr, load_decisions=dict, load_evidence=dict), \
                    mock.patch.object(sp, 'list_media', wraps=sp.list_media) as listed, \
                    mock.patch.object(sp, 'issue_blocks', wraps=sp.issue_blocks) as issues, \
                    mock.patch.object(sp.ss, 'run_log_blocks', wraps=sp.ss.run_log_blocks) as logged:
                sp.regenerate(no_gaps=True)
            one, two = ((pages / f'cell-{n}_1.html').read_text() for n in (1, 2))
        self.assertEqual((listed.call_count, issues.call_count, logged.call_count), (1, 1, 1))
        for text, own, other, issue, note in ((one, '1_1', '2_1', 'I-001', 'first note'),
                                              (two, '2_1', '1_1', 'I-002', 'second note')):
            self.assertIn(f'{own}-preview.png', text)
            self.assertNotIn(f'{other}-preview.png', text)
            self.assertIn(issue, text)
            self.assertIn(note, text)

    def test_classify(self):
        done = {n: {'status': 'applied'} for n in ('ground-layer', 'trees', 'decor', 'labels')}
        # cell_gaps always sets footprint to a dict (even all zeros) — must still classify Completed.
        none = {'in_flight': [], 'layers': [], 'trees_stale': False, 'features': [],
                'unbuilt_footprint': [],
                'footprint': {'built_area': 0, 'unbuilt_area': 0, 'unbuilt': [], 'unbuilt_names': []}}
        self.assertEqual(sp.classify((1, 1), done, none, (9, 9), ''), 'Completed')
        self.assertEqual(sp.classify((1, 1), done, none, (1, 1), ''), 'In progress')
        self.assertEqual(sp.classify((1, 1), done, {**none, 'features': [1]}, None, ''), 'Built, items remaining')
        self.assertEqual(sp.classify((1, 1), {}, {**none, 'layers': ['decor']}, None, ''), 'Layers incomplete')
        self.assertEqual(sp.classify((1, 1), done, {**none, 'in_flight': ['x']}, None, ''), 'In progress')
        self.assertEqual(sp.classify((1, 1), done, none, None, 'task on 1,1'), 'In progress')

    def test_classify_completed_with_built_only_footprint(self):
        """#142: footprint summary dict is always truthy; zero unbuilt must still be Completed."""
        done = {n: {'status': 'applied'} for n in ('ground-layer', 'trees', 'decor', 'labels')}
        gaps = {
            'in_flight': [], 'layers': [], 'trees_stale': False, 'features': [],
            'unbuilt_footprint': [],
            'footprint': {'built_area': 400, 'unbuilt_area': 0, 'unbuilt': [], 'unbuilt_names': []},
        }
        self.assertEqual(sp.classify((49, -45), done, gaps, None, ''), 'Completed')
        self.assertIn('400', sp.gap_text(gaps))
        self.assertIn('0 unbuilt', sp.gap_text(gaps))

    def test_done_flag_is_not_remaining_work(self):
        """#715: cell_gaps reports done=True on a finished cell; it is a status, not a gap."""
        done = {n: {'status': 'applied'} for n in ('ground-layer', 'trees', 'decor', 'labels')}
        gaps = {
            'in_flight': [], 'layers': [], 'trees_stale': False, 'features': [],
            'done': True, 'unbuilt_footprint': [],
            'footprint': {'built_area': 400, 'unbuilt_area': 0, 'unbuilt': [], 'unbuilt_names': []},
        }
        self.assertEqual(sp.classify((49, -45), done, gaps, None, ''), 'Completed')
        self.assertNotIn('done', sp.gap_text(gaps))
        with mock.patch.dict(sys.modules, {'cell_gaps': types.SimpleNamespace(cell_gaps=lambda _: gaps)}):
            self.assertNotIn('done', sp.ss.gap_summary((49, -45)))

    def test_coverage_warning_or_marker_keeps_a_built_cell_from_completed(self):
        """#716: either one makes cell_gaps report done=False, so it must show as remaining work."""
        done = {n: {'status': 'applied'} for n in ('ground-layer', 'trees', 'decor', 'labels')}
        for extra, shown in (({'coverage_warnings': ['aerial-edge']}, 'coverage warnings 1'),
                             ({'marker': True}, 'marker')):
            gaps = {'in_flight': [], 'layers': [], 'done': False, **extra}
            self.assertEqual(sp.classify((49, -45), done, gaps, None, ''), 'Built, items remaining')
            self.assertEqual(sp.gap_text(gaps).replace('_', ' '), shown)
            with mock.patch.dict(sys.modules, {'cell_gaps': types.SimpleNamespace(cell_gaps=lambda _: gaps)}):
                self.assertEqual(sp.ss.gap_summary((49, -45)).replace('_', ' '), shown)

    def test_classify_refuses_completed_when_unbuilt_footprint(self):
        """#142: empty layers/features still cannot read Completed while unbuilt footprint remains."""
        done = {n: {'status': 'applied'} for n in ('ground-layer', 'trees', 'decor', 'labels')}
        gaps = {
            'in_flight': [], 'layers': [], 'trees_stale': False, 'features': [],
            'unbuilt_footprint': ['Fixture Hall'],
            'footprint': {'built_area': 100, 'unbuilt_area': 80, 'unbuilt_names': ['Fixture Hall']},
        }
        self.assertEqual(sp.classify((49, -45), done, gaps, None, ''), 'Built, items remaining')
        self.assertIn('Fixture Hall', sp.gap_text(gaps))
        self.assertIn('100', sp.footprint_text(gaps['footprint']))
        self.assertIn('80', sp.footprint_text(gaps['footprint']))

    def test_issue_lookup_matches_whole_cell_ids(self):
        with tempfile.TemporaryDirectory() as d:
            old = sp.ISSUES
            sp.ISSUES = Path(d) / 'ISSUES.txt'
            sp.ISSUES.write_text('I-001  M  A  open  mentions 47,-45 here\n  more\nI-002  M  B  open  cell 147,-45 not it\nI-003  M  C  open  cell 47,-455\n')
            try:
                self.assertEqual([t.split()[0] for t, _ in sp.issues_for((47, -45))], ['I-001'])
            finally:
                sp.ISSUES = old


if __name__ == '__main__':
    unittest.main()
