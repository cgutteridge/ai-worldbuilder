"""Roof colour evidence blocks (#572): sampled data behind every roof material, synthetic fixtures only."""
from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import build_evidence as BE
import roof_colour_evidence as RC

RED_CLAY = (150 / 255, 85 / 255, 65 / 255)


def _house_spec(**extra):
    spec = {'name': 'run', 'ways': {'1': 'a'}, 'roofs': {'a': 'cinnabar_brick'}, 'roof_pitch': {'a': 0.6}}
    spec.update(extra)
    return spec


def _feature_spec(roof):
    return {'name': 'run', 'ways': {'1': 'a'}, 'roofs': {'a': roof}}


def _cells(n=9):
    return [(x, 0) for x in range(n)]


class RankTest(unittest.TestCase):
    def test_candidates_are_ranked_by_distance_with_their_basis(self):
        rows = RC.rank_candidates((150, 85, 65), 'pitched')
        self.assertEqual([r['rank'] for r in rows], [1, 2, 3, 4, 5])
        self.assertEqual(rows, sorted(rows, key=lambda r: r['distance']))
        by = {r['family']: r for r in RC.rank_candidates((150, 85, 65), 'pitched', limit=40)}
        self.assertEqual(by['brick']['basis'], 'aerial')
        self.assertEqual(by['cinnabar_brick']['basis'], 'block')

    def test_chosen_family_is_listed_with_its_true_rank_beyond_the_limit(self):
        rows = RC.rank_candidates((40, 40, 45), 'pitched', chosen='cinnabar_brick', limit=3)
        self.assertEqual(len(rows), 4)
        self.assertEqual(rows[-1]['family'], 'cinnabar_brick')
        self.assertGreater(rows[-1]['rank'], 3)

    def test_pitched_roof_excludes_families_with_no_triad(self):
        fams = {r['family'] for r in RC.rank_candidates((60, 64, 68), 'pitched', limit=99)}
        self.assertNotIn('gray_concrete', fams)
        flat = {r['family'] for r in RC.rank_candidates((60, 64, 68), 'flatish', limit=99)}
        self.assertIn('gray_concrete', flat)


class BlockTest(unittest.TestCase):
    def test_median_not_mean_count_and_window(self):
        samples = [RED_CLAY] * 7 + [(0.0, 0.0, 0.0)] * 2
        block = RC.build_block(samples, 9, 'cinnabar_brick', 'pitched', sources=['m.png'])
        self.assertEqual(block['rgb'], [150, 85, 65])
        self.assertEqual((block['samples'], block['columns']), (9, 9))
        self.assertIn('5x5', block['window'])
        self.assertEqual(block['aerial'], ['m.png'])
        self.assertEqual(block['chosen'], 'cinnabar_brick')
        self.assertEqual(block['chosen_basis'], 'block')
        self.assertIsNotNone(block['chosen_rank'])
        self.assertIn('pick', block)

    def test_no_samples_gives_no_block(self):
        self.assertIsNone(RC.build_block([], 4, 'brick', 'pitched'))

    def test_caveats_name_shadow_leaf_coverage_and_unknown_date(self):
        dark = RC.build_block([(0.1, 0.1, 0.12)] * 3, 6, 'deepslate_tile', 'pitched')
        self.assertIn('dark', dark['caveat'])
        self.assertIn('covers only 3 of 6', dark['caveat'])
        self.assertIn('aerial date unrecorded', dark['caveat'])
        green = RC.build_block([(0.3, 0.5, 0.3)] * 4, 4, 'brick', 'pitched', aerial_date='2023-06-01')
        self.assertIn('green-leaning', green['caveat'])
        self.assertIn('aerial date 2023-06-01', green['caveat'])
        self.assertNotIn('unrecorded', green['caveat'])
        mixed = RC.build_block([(0.2, 0.2, 0.2), (0.9, 0.9, 0.9)] * 4, 8, 'brick', 'pitched')
        self.assertIn('wide spread', mixed['caveat'])
        self.assertIn('not proof', mixed['caveat'])

    def test_sample_block_uses_the_injected_map_for_present_columns_only(self):
        rgb = {c: RED_CLAY for c in _cells(5)}
        block = RC.sample_block(_cells(9), 'brick', 'pitched', rgb_map=rgb)
        self.assertEqual((block['samples'], block['columns']), (5, 9))
        self.assertIsNone(RC.sample_block(_cells(3), 'brick', 'pitched', rgb_map={}))

    def test_sample_block_reuses_the_one_aerial_sampler(self):
        import feature_roof_zones as FZ
        with mock.patch.object(FZ, 'sample_columns_detail',
                               return_value={(1, 1): ('tile.png', RED_CLAY)}) as sampler:
            block = RC.sample_block([(1, 1)], 'brick', 'pitched')
        sampler.assert_called_once()
        self.assertEqual(block['aerial'], ['tile.png'])

    def test_sample_columns_detail_names_the_mosaic_and_rgb_view_agrees(self):
        import aerial_coverage as aerial
        import feature_roof_zones as FZ
        from PIL import Image
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'tile.png'
            Image.new('RGB', (64, 64), (200, 100, 50)).save(path)
            mosaic = aerial.Mosaic(path, 19, 0, 0)
            with mock.patch.object(aerial.Mosaic, 'pixels', lambda self, p: {q: (q[0], q[1]) for q in p}), \
                    mock.patch.object(aerial, 'mosaics', return_value=[mosaic]):
                detail = FZ.sample_columns_detail([(10, 10)])
                plain = FZ.sample_columns_rgb([(10, 10)])
        self.assertEqual(detail[(10, 10)][0], 'tile.png')
        self.assertEqual(detail[(10, 10)][1], plain[(10, 10)])


class SitesAndWarningsTest(unittest.TestCase):
    def test_house_and_feature_roof_sites(self):
        house = RC.roof_sites(_house_spec(), 'a')
        self.assertEqual(house, [{'scope': 'main', 'material': 'cinnabar_brick', 'slope': 'pitched'}])
        flat_house = RC.roof_sites(_house_spec(roof_pitch={'a': 0.2}), 'a')
        self.assertEqual(flat_house[0]['slope'], 'flatish')
        feat = RC.roof_sites(_feature_spec({
            'kind': 'pitched', 'material': 'brick', 'zone_materials': {'24': 'stone_brick'},
            'material_regions': [{'material': 'dark_oak'}, {}]}), 'a')
        self.assertEqual([(s['scope'], s['material']) for s in feat],
                         [('main', 'brick'), ('zone 24', 'stone_brick'), ('region 0', 'dark_oak')])

    def test_unrecorded_material_is_reported_as_colour_unsampled(self):
        lines = RC.warning_lines(_house_spec())
        self.assertEqual(len(lines), 1)
        self.assertIn('colour unsampled', lines[0])
        self.assertIn('cinnabar_brick', lines[0])
        self.assertIn('WARNING', lines[0])

    def test_recorded_scope_is_not_reported_but_other_scopes_are(self):
        block = RC.build_block([RED_CLAY] * 3, 3, 'brick', 'pitched')
        spec = _feature_spec({'kind': 'pitched', 'material': 'brick', 'zone_materials': {'24': 'stone_brick'}})
        spec['evidence_reads'] = {'a': {'roof_samples': {'main': block}}}
        sites = RC.unsampled_sites(spec)
        self.assertEqual([(s['label'], s['scope']) for s in sites], [('a', 'zone 24')])

    def test_roof_without_a_chosen_material_has_nothing_to_evidence(self):
        self.assertEqual(RC.unsampled_sites(_feature_spec({'kind': 'flat'})), [])


class SpecRecordTest(unittest.TestCase):
    def _block(self, chosen='brick'):
        return RC.build_block([RED_CLAY] * 4, 4, chosen, 'pitched')

    def test_validate_reads_accepts_a_block_and_rejects_a_hollow_one(self):
        spec = _house_spec(evidence_reads={'a': {'roof_samples': {'main': self._block('cinnabar_brick')}}})
        BE.validate_reads(spec, 'fixture')
        for bad in ({}, {**self._block(), 'rgb': [1, 2]}, {**self._block(), 'samples': 0},
                    {**self._block(), 'candidates': []}, {**self._block(), 'caveat': ''}):
            with self.subTest(bad=bad), self.assertRaises(SystemExit):
                BE.validate_reads(_house_spec(evidence_reads={'a': {'roof_samples': {'main': bad}}}), 'fixture')

    def test_read_parts_show_the_sample_or_the_warning(self):
        text = ' | '.join(BE.read_parts(_house_spec(), 'a'))
        self.assertIn('colour unsampled', text)
        spec = _house_spec(evidence_reads={'a': {'roof_samples': {'main': self._block('cinnabar_brick')}}})
        text = ' | '.join(BE.read_parts(spec, 'a'))
        self.assertIn('sampled median rgb=(150, 85, 65) n=4', text)
        self.assertIn('chose cinnabar_brick', text)
        self.assertNotIn('unsampled', text)

    def test_attach_summary_prints_and_stores_the_warning(self):
        plan = SimpleNamespace(cells={})
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            BE.attach_summary(plan, dict(_house_spec(), name='run'), [], {})
        self.assertEqual(len(plan.evidence_warnings), 1)
        self.assertIn('colour unsampled', out.getvalue())

    def test_patch_spec_records_block_and_notes_and_replaces_on_repeat(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'spec.json'
            path.write_text(json.dumps(_house_spec(notes='designer notes')))
            RC.patch_spec(path, 'a', 'main', self._block('cinnabar_brick'))
            RC.patch_spec(path, 'a', 'main', self._block('cinnabar_brick'))
            spec = json.loads(path.read_text())
            self.assertEqual(RC.unsampled_sites(spec), [])
            self.assertEqual(spec['notes'].count('Roof colour a main:'), 1)
            self.assertTrue(spec['notes'].startswith('designer notes'))
            self.assertEqual(spec['roofs'], {'a': 'cinnabar_brick'})
            BE.validate_reads(spec, 'fixture')
            with self.assertRaises(SystemExit):
                RC.patch_spec(path, 'a', 'zone 9', self._block())
            with self.assertRaises(SystemExit):
                RC.patch_spec(path, 'zz', 'main', self._block())

    def test_cli_record_takes_a_dry_run_block_and_an_aerial_date(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'spec.json'
            path.write_text(json.dumps(_house_spec()))
            block = json.dumps(self._block('cinnabar_brick'))
            with contextlib.redirect_stdout(io.StringIO()):
                RC.main(['record', str(path), '--label', 'a', '--block', block, '--aerial-date', '2023-06-01'])
            spec = json.loads(path.read_text())
            stored = spec['evidence_reads']['a']['roof_samples']['main']
            self.assertEqual(stored['aerial_date'], '2023-06-01')
            self.assertIn('aerial date 2023-06-01', stored['caveat'])


class DryRunLinesTest(unittest.TestCase):
    def test_live_lines_carry_median_count_candidates_chosen_and_caveat(self):
        b = SimpleNamespace(no='a', cells=set(_cells(6)))
        rgb = {c: RED_CLAY for c in _cells(6)}
        lines = RC.building_lines(_house_spec(), [b], rgb_map=rgb)
        text = '\n'.join(lines)
        self.assertIn('median rgb=(150, 85, 65) over 6 of 6 columns', text)
        self.assertIn('candidates by colour distance', text)
        self.assertIn('chosen cinnabar_brick: rank', text)
        self.assertIn('caveat:', text)
        self.assertIn('roof_colour.py record', lines[-1])

    def test_no_record_hint_once_recorded(self):
        b = SimpleNamespace(no='a', cells=set(_cells(6)))
        rgb = {c: RED_CLAY for c in _cells(6)}
        spec = _house_spec(evidence_reads={'a': {'roof_samples': {'main': RC.build_block(
            [RED_CLAY] * 6, 6, 'cinnabar_brick', 'pitched')}}})
        self.assertNotIn('record:', '\n'.join(RC.building_lines(spec, [b], rgb_map=rgb)))

    def test_empty_sample_and_missing_aerial_are_said_not_skipped(self):
        import feature_roof_zones as FZ
        b = SimpleNamespace(no='a', cells=set(_cells(3)))
        self.assertIn('no aerial colour', '\n'.join(RC.building_lines(_house_spec(), [b], rgb_map={})))
        with mock.patch.object(FZ, 'sample_columns_detail', side_effect=FZ.AerialSourceMissing('none')):
            self.assertIn('no live sample', '\n'.join(RC.building_lines(_house_spec(), [b])))


if __name__ == '__main__':
    unittest.main()
