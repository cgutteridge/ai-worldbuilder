"""Brief dry-run output (task 691): detail folds or hides, warnings and gaps stay."""
from __future__ import annotations

import io
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from dryrun_brief import brief_report, condense  # noqa: E402

LOCK = 'site lock held by other for: prepare'
STALE = 'validation stale (evidence facts changed)'
ROOF = 'WARNING: roof colour unsampled: A main material brick'
REPORT = f'''A face E: windows intended=10 selected=4 (40.0%) panes=0 solid-glass=4 omitted=6 (corner=5, sill=1)
A face N: windows intended=4 selected=0 (0.0%) panes=0 solid-glass=0 omitted=4 (corner=4)
A face E storey 1: glazed 10/40 (25%)
A face E storey 2: glazed 2/42 (4%) — no evidence read
A face E storey 3: glazed 0/42 (0%) — no evidence read
roof colour evidence A main (live aerial sample): median rgb=(1, 2, 3)
  candidates by colour distance: andesite 11 (block)
  chosen brick: rank 7
  hue check disagrees: reads neutral
  caveat: wide spread (47)
  record: python3 scripts/roof_colour.py record <spec> --label A --block '{{}}'
{ROOF}
an unknown new line
feature dry-run readiness: demo (not ready)
  site lock: {LOCK}
    clear: status
  cell 50,-45: ghost=present ground=ghost scope=full needs-prep
    evidence: map=present, lidar=present, aerial=present; validation=unvalidated
    evidence: map=present, lidar=missing, aerial=present; validation=unvalidated
    journal: plan=built apply=landed
    journal: plan=built apply=mismatched
    gap: {STALE} [clear: prepare]
    gap: a gap missing from the summary
  gaps (2):
    - {LOCK} [clear: status]
    - 50,-45: {STALE} [clear: prepare]
  warnings (1, not blocking):
    - {ROOF}
  verdict: not ready
'''


class CondenseTest(unittest.TestCase):
    def setUp(self):
        self.brief = condense(REPORT).splitlines()

    def test_window_and_glazing_lines_fold_per_building(self):
        self.assertIn('A windows selected/intended: E 4/10, N 0/4; panes=0 solid-glass=4 '
                      'omitted=10 (corner=9, sill=1)', self.brief)
        self.assertIn('A glazed % by storey, ground first: E 25; E 4,0 (no evidence read)', self.brief)

    def test_a_reason_naming_two_bounds_is_counted_whole(self):
        line = ('A face E: windows intended=9 selected=2 (22.2%) panes=0 solid-glass=2 omitted=7 '
                '(sill=3, unbounded opening: jamb, sill=4)')
        self.assertIn('(sill=3, unbounded opening: jamb, sill=4)', condense(line))

    def test_supporting_detail_is_hidden(self):
        text = '\n'.join(self.brief)
        for gone in ('candidates by colour', 'roof_colour.py record', 'lidar=present, aerial=present; v',
                     'apply=landed', 'site lock:', 'clear: status\n  cell'):
            self.assertNotIn(gone, text)
        self.assertIn('  record command: in the full output', self.brief)

    def test_warnings_gaps_and_unknown_lines_stay(self):
        for kept in (ROOF, 'an unknown new line', '  hue check disagrees: reads neutral',
                     '  caveat: wide spread (47)',
                     '    evidence: map=present, lidar=missing, aerial=present; validation=unvalidated',
                     '    journal: plan=built apply=mismatched', '    gap: a gap missing from the summary',
                     f'    - {LOCK} [clear: status]', f'    - 50,-45: {STALE} [clear: prepare]',
                     '  warnings (1, not blocking): (shown above)', '  verdict: not ready'):
            self.assertIn(kept, self.brief)
        self.assertEqual(sum(ROOF in line for line in self.brief), 1)

    def test_warning_lines_are_never_folded(self):
        line = 'A face E storey 1: glazed 0/4 (0%) — WARNING: blank'
        self.assertEqual(condense(line), line + '\n')
        listed_only = '  warnings (1, not blocking):\n    - WARNING: new\n'
        self.assertEqual(condense(listed_only), listed_only)


class BriefReportTest(unittest.TestCase):
    def run_report(self, path, text, error=None):
        out = io.StringIO()
        with redirect_stdout(out):
            try:
                with brief_report(path):
                    print(text)
                    if error:
                        raise error
            except SystemExit:
                pass
        return out.getvalue()

    def test_full_report_is_saved_and_the_previous_one_kept(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'sub' / 'demo.txt'
            first = self.run_report(path, '  candidates by colour distance: a')
            self.assertEqual(path.read_text(), '  candidates by colour distance: a\n')
            self.assertEqual(first, f'full output: {path}; --full prints it\n')
            self.assertIn('unchanged', self.run_report(path, '  candidates by colour distance: a'))
            self.assertIn('demo.prev.txt', self.run_report(path, 'new'))
            self.assertEqual(path.with_suffix('.prev.txt').read_text(),
                             '  candidates by colour distance: a\n')

    def test_a_refusal_still_prints_what_came_before(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = self.run_report(Path(tmp) / 'demo.txt', 'run split: yes', SystemExit('refused'))
            self.assertIn('run split: yes\n', out)

    def test_a_failed_brief_form_prints_everything(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch('dryrun_brief.condense', side_effect=ValueError('bad line')):
            out = self.run_report(Path(tmp) / 'demo.txt', ROOF)
            self.assertIn(ROOF + '\n', out)
            self.assertIn('brief form failed', out)

    def test_unwritable_file_prints_everything(self):
        with tempfile.TemporaryDirectory() as tmp:
            blocker = Path(tmp) / 'file'
            blocker.write_text('')
            out = self.run_report(blocker / 'demo.txt', '  candidates by colour distance: a')
            self.assertIn('  candidates by colour distance: a\n', out)
            self.assertIn('full output not saved', out)


if __name__ == '__main__':
    unittest.main()
