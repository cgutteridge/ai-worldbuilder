"""Roof-parts table, stale-spec and dropped-window warnings use synthetic specs only (#533)."""
from contextlib import redirect_stdout
import io
from types import SimpleNamespace
import unittest

import build_evidence as E
import roof_parts as R
from site_kit import Plan


def row(part, sources, **kw):
    return {'part': part, 'sources': sources, **kw}


class ValidateTest(unittest.TestCase):
    def test_absent_table_is_allowed(self):
        R.validate({'ways': {'1': 'a'}}, 'fixture')

    def test_rows_need_a_part_sources_and_exactly_one_of_builds_or_gap(self):
        bad = [
            [row('', ['street:1'], builds='x')],
            [row('hall', [], builds='x')],
            [row('hall', ['street:1'])],
            [row('hall', ['street:1'], builds='x', gap='y')],
            [row('hall', ['street:1'], gap='')],
            [row('hall', ['street:1'], builds='x', extra=1)],
            [],
            'hall',
        ]
        for rows in bad:
            with self.subTest(rows=rows), self.assertRaises(SystemExit):
                R.validate({'roof_parts': rows}, 'fixture')
        R.validate({'roof_parts': [row('hall', ['street:1', 'lidar'], builds='roofs.a'),
                                   row('lantern', ['aerial'], gap='no lantern kind')],
                    'roof_rules': R.ROOF_RULES_VERSION}, 'fixture')

    def test_roof_rules_must_be_a_version_string(self):
        with self.assertRaises(SystemExit):
            R.validate({'roof_rules': 3}, 'fixture')


class LinesTest(unittest.TestCase):
    def test_spec_without_table_or_version_warns_twice(self):
        out = R.lines({'name': 'old'})
        self.assertEqual(len(out), 2)
        self.assertIn('predates roof-rule fixes (no roof_rules recorded', out[0])
        self.assertIn('WARNING no roof_parts table', out[1])

    def test_older_version_is_stale_and_current_is_not(self):
        spec = {'name': 's', 'roof_rules': '2026-11-01',
                'roof_parts': [row('hall', ['street:1'], builds='roofs.a')]}
        self.assertIn('roof_rules 2026-11-01', R.lines(spec)[0])
        spec['roof_rules'] = R.ROOF_RULES_VERSION
        self.assertEqual(R.lines(spec), ['s roof parts: 1 named, 1 built, 0 not expressible'])

    def test_gaps_are_reported_not_built_and_lidar_only_parts_are_flagged(self):
        spec = {'name': 's', 'roof_rules': R.ROOF_RULES_VERSION, 'roof_parts': [
            row('main hall', ['street:40', 'lidar'], builds='roofs.w40'),
            row('terrace railings', ['street:40-A'], gap='no railing detail kind'),
            row('north deck', ['lidar'], builds='roofs.w40 region 7')]}
        out = R.lines(spec)
        self.assertEqual(out[0], 's roof parts: 3 named, 2 built, 1 not expressible')
        self.assertIn('roof gap: WARNING terrace railings not built', out[1])
        self.assertIn('no railing detail kind', out[1])
        self.assertIn('WARNING north deck cites lidar only', out[2])
        self.assertEqual(len(out), 3)


class WindowDropTest(unittest.TestCase):
    def summary(self, intended, dropped):
        spec = {'name': 'pair', 'ways': {'1': 'hall'}}
        hall = SimpleNamespace(no='hall', cells={(0, 0)})
        fit = {'outcomes': {'panes': 4, 'jamb outside wall': dropped},
               'intended_openings': intended, 'dropped_openings': dropped, 'partial_openings': 0}
        with redirect_stdout(io.StringIO()):
            return E.attach_summary(Plan('pair'), spec, [hall], {'hall': {'W': fit}})[0]

    def test_more_than_a_quarter_dropped_adds_the_stronger_warning(self):
        self.assertIn('more than a quarter of the openings dropped on the west face', self.summary(8, 3))

    def test_exactly_a_quarter_or_less_keeps_only_the_plain_count(self):
        line = self.summary(8, 2)
        self.assertIn('2 of 8 openings dropped', line)
        self.assertNotIn('more than a quarter', line)


if __name__ == '__main__':
    unittest.main()
