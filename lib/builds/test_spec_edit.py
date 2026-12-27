"""Spec viewing, validated editing and the key reference, on synthetic specs."""
import io
import json
import re
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

import site_spec
import spec_edit
import spec_reference
from script_env import TOOL_ROOT

FEATURE = {'name': 'demo', 'ways': {'11': 'A', '22': 'B'}, 'storeys': {'A': 1, 'B': 2},
           'roofs': {k: {'kind': 'flat', 'material': 'smooth_stone'} for k in 'AB'},
           'groups': [{'nos': ['A', 'B'], 'front': 'N'}], 'notes': 'first'}
HOUSE = {'name': 'row', 'ways': {'33': 'a'}, 'roofs': {'a': 'brick'},
         'groups': [{'nos': ['a'], 'front': 'S'}]}


class SpecCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / spec_edit.BUILDS).mkdir(parents=True)

    def write(self, name, spec, **dump):
        path = self.root / spec_edit.BUILDS / f'{name}.json'
        path.write_text(json.dumps(spec, **(dump or {'indent': 1})) + '\n')
        return path

    def edit(self, path, *args, **kw):
        return spec_edit.edit(path, *args, root=self.root, **kw)


class TestShow(SpecCase):
    def test_kinds_and_brief_summary(self):
        self.assertEqual(spec_edit.kind_of(FEATURE), 'feature')
        self.assertEqual(spec_edit.kind_of(HOUSE), 'house')
        self.assertEqual(spec_edit.kind_of({'plans': []}), 'other')
        lines = spec_edit.summary(FEATURE)
        self.assertEqual(len(lines), 4)
        self.assertIn('ways 22; roof flat smooth_stone; storeys 2; front/mode N/each', lines[2])

    def test_paths_across_specs(self):
        paths = [self.write('row_1', HOUSE), self.write('row_2', HOUSE)]
        self.assertEqual(spec_edit.resolve('row_*', self.root), paths)
        self.assertEqual(spec_edit.resolve('row_1', self.root), paths[:1])
        lines = site_spec.show_lines(spec_edit, paths, ['groups.*.front', 'signs'])
        self.assertEqual(lines[:2], ['row_1 groups.0.front: "S"', 'row_1 signs: (absent)'])
        with self.assertRaises(SystemExit):
            spec_edit.resolve('missing', self.root)

    def test_covers_only_spec_can_be_shown_and_edited(self):
        path = self.write('canopy', {'name': 'canopy', 'ways': {'33': 'A'},
                                     'covers': {'A': {'material': 'smooth_stone'}}})
        lines = site_spec.show_lines(spec_edit, [path], [])
        self.assertEqual(lines[0], 'canopy.json: feature name=canopy')
        self.assertIn('A: ways 33; cover smooth_stone', lines[1])
        self.assertIn('saved: canopy.json (feature spec)', self.edit(path, ['covers.A.height=4']))
        saved = spec_edit.read(path)
        self.assertEqual(saved['covers']['A']['height'], 4)
        self.assertEqual(set(saved), {'name', 'ways', 'covers'})
        with self.assertRaisesRegex(SystemExit, 'height must be an integer'):
            self.edit(path, ['covers.A.height=2'])
        self.assertEqual(spec_edit.read(path), saved)

    def test_long_values_are_shortened(self):
        long = {f'k{i}': 'x' * 100 for i in range(20)}
        self.assertIn('20 keys', spec_edit.brief(long, 200))
        self.assertLess(len(spec_edit.brief(long, 200)), 300)
        self.assertEqual(json.loads(spec_edit.brief(long, 0)), long)

    def test_find_by_way_id(self):
        self.write('one', FEATURE)
        self.write('two', HOUSE)
        self.assertEqual(spec_edit.find('w22', self.root), ['one: feature 22->B'])


class TestSet(SpecCase):
    def test_edit_keeps_layout_and_adds_no_defaults(self):
        path = self.write('demo', FEATURE, indent=2)
        lines = self.edit(path, ['roofs.*.material=brick', 'notes+=second', 'modifies+=other',
                                      'zones.A={"from":"lidar","levels":"auto"}'])
        self.assertIn('saved: demo.json (feature spec)', lines)
        spec = json.loads(path.read_text())
        self.assertEqual([r['material'] for r in spec['roofs'].values()], ['brick', 'brick'])
        self.assertEqual((spec['notes'], spec['modifies']), ('first second', ['other']))
        self.assertEqual(spec['zones']['A'], {'from': 'lidar', 'levels': 'auto'})
        self.assertNotIn('wall', spec)
        self.assertTrue(path.read_text().startswith('{\n  "name"'))
        self.assertTrue(path.read_text().endswith('}\n'))
        self.edit(path, [], ['zones.A', 'modifies.0'])
        spec = json.loads(path.read_text())
        self.assertEqual((spec['zones'], spec['modifies']), ({}, []))

    def test_refused_edit_leaves_the_file(self):
        for name, spec, bad in (('demo', FEATURE, 'groups.0.front=up'),
                                ('demo', FEATURE, 'roofs.A.kind=dome'),
                                ('demo', FEATURE, 'storeys.C=1'),
                                ('row', HOUSE, 'roof_pitch.a=4'),
                                ('row', HOUSE, 'groups=[{}]')):
            with self.subTest(bad=bad):
                path = self.write(name, spec)
                before = path.read_bytes()
                with self.assertRaisesRegex(SystemExit, f'{name}.json unchanged'):
                    self.edit(path, [bad])
                self.assertEqual(path.read_bytes(), before)

    def test_dry_run_typo_warning_and_bad_input(self):
        path = self.write('demo', FEATURE)
        before = path.read_bytes()
        lines = self.edit(path, ['roofs.A.materail=brick', 'glazing=1'], dry_run=True)
        self.assertEqual(sum(line.startswith('WARNING new key') for line in lines), 2)
        self.assertEqual(path.read_bytes(), before)
        for args in (['zones={bad'], ['noequals'], ['groups.5.front=N'], []):
            with self.subTest(args=args), self.assertRaises(SystemExit):
                self.edit(path, args)

    def test_other_specs_are_not_edited(self):
        path = self.write('rail', {'name': 'rail', 'plans': []})
        with self.assertRaisesRegex(SystemExit, 'not edited'):
            self.edit(path, ['name=x'])

    def test_writes_stay_in_site_builds(self):
        outside = self.root / 'out.json'
        outside.write_text(json.dumps(FEATURE))
        builds = self.root / spec_edit.BUILDS
        (builds / 'link.json').symlink_to(outside)
        inside = self.write('demo', FEATURE)
        (builds / 'alias.json').symlink_to(inside)
        before = (outside.read_bytes(), inside.read_bytes())
        for arg in (str(outside), '../../out.json', 'link', 'alias'):
            with self.subTest(arg=arg), self.assertRaisesRegex(SystemExit, 'symlink|only files under'):
                self.edit(spec_edit.resolve(arg, self.root)[0], ['notes=x'])
        self.assertEqual((outside.read_bytes(), inside.read_bytes()), before)
        self.assertTrue((builds / 'link.json').is_symlink())

    def test_appending_text_uses_the_parsed_string(self):
        path = self.write('demo', FEATURE)
        source = self.root / 'why.json'
        source.write_text('"from a file"')
        self.edit(path, [f'notes+=@{source}', 'notes+="quoted"', 'notes+=12'])
        self.assertEqual(json.loads(path.read_text())['notes'], 'first from a file quoted 12')
        source.write_text('{"a": 1}')
        with self.assertRaisesRegex(SystemExit, 'JSON string'):
            self.edit(path, [f'notes+=@{source}'])

    def test_nan_and_non_numeric_floor_min_are_refused(self):
        path = self.write('demo', FEATURE)
        before = path.read_bytes()
        for bad in ('floor_min=NaN', 'floor_min=1e999', 'floor_min=high', 'floor_min=true'):
            with self.subTest(bad=bad), self.assertRaises(SystemExit):
                self.edit(path, [bad])
        self.assertEqual(path.read_bytes(), before)


class TestReference(unittest.TestCase):
    def test_keys_the_loaders_default_or_require_are_listed(self):
        for kind, module in (('feature', 'feature_spec'), ('house', 'house_build')):
            text = (TOOL_ROOT / 'lib' / 'builds' / f'{module}.py').read_text()
            loader = text[text.index('def load_spec'):]
            loader = loader[:loader.index('return spec')]
            keys = set(re.findall(r"spec\.(?:setdefault|get)\('(\w+)'", loader))
            keys |= set(re.findall(r"spec\['(\w+)'\]", loader))
            keys -= {'doors', 'facades'}
            self.assertEqual(keys - set(spec_reference.KINDS[kind]), set(), kind)

    def test_schema_needs_no_world(self):
        out = io.StringIO()
        with redirect_stdout(out):
            site_spec.main(['schema', 'feature', 'roofs'])
        self.assertIn('roofs.<label>.stairs', out.getvalue())
        self.assertIn('porch_roof', '\n'.join(spec_reference.render('facade')))
        with self.assertRaises(SystemExit):
            spec_reference.render('feature', 'nothing')


if __name__ == '__main__':
    unittest.main()
