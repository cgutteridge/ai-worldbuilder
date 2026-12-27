"""Tests for build_roles: load, resolve defaults/overrides, same-model rule."""

from __future__ import annotations

import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import build_roles as BR
from unit_test_world import unit_test_cli_checkout


def _write_cfg(path: Path, **fields: str) -> Path:
    data = {
        'tool': fields.get('tool', 'claude-code'),
        'designer': fields.get('designer', 'opus-low'),
        'builder': fields.get('builder', 'sonnet-medium'),
    }
    path.write_text(json.dumps(data), encoding='utf-8')
    return path


class TestLoadBuildRoles(unittest.TestCase):
    def test_live_config_loads(self):
        cfg = BR.load_build_roles()
        self.assertEqual(cfg['tool'], 'claude-code')
        self.assertTrue(cfg['designer'])
        self.assertTrue(cfg['builder'])

    def test_live_config_pins_no_model_version(self):
        cfg = BR.load_build_roles()
        for key in ('designer', 'builder'):
            self.assertNotRegex(cfg[key], r'\d', f'{key} must name a family, not a version')

    def test_missing_key_raises(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'bad.json'
            path.write_text(json.dumps({'tool': 'x', 'designer': 'a'}), encoding='utf-8')
            with self.assertRaises(ValueError) as ctx:
                BR.load_build_roles(path)
            self.assertIn('builder', str(ctx.exception))


class TestResolveRoles(unittest.TestCase):
    def test_defaults_from_config(self):
        with tempfile.TemporaryDirectory() as d:
            path = _write_cfg(Path(d) / 'roles.json')
            roles = BR.resolve_roles(config_path=path)
            self.assertEqual(roles.tool, 'claude-code')
            self.assertEqual(roles.designer, 'opus-low')
            self.assertEqual(roles.builder, 'sonnet-medium')
            self.assertFalse(roles.same_model)
            self.assertTrue(roles.split_sessions)

    def test_overrides_win(self):
        with tempfile.TemporaryDirectory() as d:
            path = _write_cfg(Path(d) / 'roles.json')
            roles = BR.resolve_roles(
                designer='haiku',
                builder='haiku',
                tool='cursor',
                config_path=path,
            )
            self.assertEqual(roles.designer, 'haiku')
            self.assertEqual(roles.builder, 'haiku')
            self.assertEqual(roles.tool, 'cursor')
            self.assertTrue(roles.same_model)
            self.assertFalse(roles.split_sessions)

    def test_other_tool_without_designer_defaults_to_builder(self):
        with tempfile.TemporaryDirectory() as d:
            path = _write_cfg(Path(d) / 'roles.json')
            roles = BR.resolve_roles(
                builder='composer',
                tool='cursor',
                config_path=path,
            )
            self.assertEqual(roles.designer, 'composer')
            self.assertEqual(roles.builder, 'composer')
            self.assertTrue(roles.same_model)

    def test_matching_tool_fills_designer_from_config(self):
        with tempfile.TemporaryDirectory() as d:
            path = _write_cfg(Path(d) / 'roles.json')
            roles = BR.resolve_roles(
                builder='sonnet-high',
                tool='claude-code',
                config_path=path,
            )
            self.assertEqual(roles.designer, 'opus-low')
            self.assertEqual(roles.builder, 'sonnet-high')
            self.assertTrue(roles.split_sessions)

    def test_one_session_elements_default_designer_to_builder(self):
        cfg = {
            'tool': 'claude-code', 'designer': 'opus-low', 'builder': 'sonnet-medium',
            'one_session_elements': ['trees', 'decor'],
        }
        for element in ('trees', 'decor'):
            roles = BR.resolve_roles(element=element, config=cfg)
            self.assertEqual(roles.designer, 'sonnet-medium', msg=element)
            self.assertFalse(roles.split_sessions, msg=element)
        for element in (None, 'house', 'feature', 'ground'):
            self.assertEqual(
                BR.resolve_roles(element=element, config=cfg).designer, 'opus-low', msg=element,
            )
        self.assertEqual(
            BR.resolve_roles(element='trees', designer='opus-low', config=cfg).designer,
            'opus-low',
        )
        self.assertEqual(
            BR.resolve_roles(element='trees', builder='other', config=cfg).designer, 'other',
        )

    def test_live_config_is_one_session_for_trees_and_decor_only(self):
        cfg = BR.load_build_roles()
        for element in BR.ELEMENTS:
            roles = BR.resolve_roles(element=element, config=cfg)
            self.assertEqual(roles.same_model, element in ('trees', 'decor'), msg=element)

    def test_unknown_one_session_element_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'roles.json'
            path.write_text(json.dumps({
                'tool': 't', 'designer': 'd', 'builder': 'b', 'one_session_elements': ['tree'],
            }), encoding='utf-8')
            with self.assertRaises(ValueError):
                BR.load_build_roles(path)

    def test_format_line_and_block(self):
        roles = BR.BuildRoles(
            tool='claude-code',
            designer='opus-low',
            builder='sonnet-medium',
        )
        line = BR.format_roles_line(roles)
        self.assertIn('designer=opus-low', line)
        self.assertIn('builder=sonnet-medium', line)
        self.assertIn('designer then builder', line)
        block = BR.format_roles_block(roles)
        self.assertIn('do not apply', block)
        self.assertIn('feature_build', block)
        same = BR.BuildRoles(tool='cursor', designer='composer', builder='composer')
        self.assertIn('one session', BR.format_roles_line(same))
        self.assertIn('Same model', BR.format_roles_block(same))

    def test_block_requires_a_private_scratch_folder(self):
        for designer in ('a', 'b'):
            roles = BR.BuildRoles(tool='cursor', designer=designer, builder='b')
            for element in (None, *BR.ELEMENTS):
                block = BR.format_roles_block(roles, element)
                self.assertIn('mktemp -d', block, msg=(designer, element))


class TestReadingLists(unittest.TestCase):
    def test_every_role_and_element_has_a_list(self):
        for role in BR.ROLES:
            for element in BR.ELEMENTS:
                self.assertTrue(BR.reading_list(role, element), msg=(role, element))

    def test_listed_paths_and_anchors_exist(self):
        for role in BR.ROLES:
            for element in BR.ELEMENTS:
                for entry in BR.reading_list(role, element):
                    target = entry.split(' ')[0]
                    if '/' not in target:
                        continue
                    name, _, anchor = target.partition('#')
                    path = BR.TOOL_ROOT / name
                    self.assertTrue(path.is_file(), msg=entry)
                    if anchor:
                        slugs = {
                            re.sub(r'[^a-z0-9 -]', '', line.lstrip('#').strip().lower())
                            .replace(' ', '-')
                            for line in path.read_text(encoding='utf-8').splitlines()
                            if line.startswith('#')
                        }
                        self.assertIn(anchor, slugs, msg=entry)

    def test_element_rules_are_listed(self):
        for element, rule in (
            ('house', 'rules/house-builds.md'),
            ('feature', 'rules/feature-builds.md'),
            ('ground', 'rules/handoff-layered-passes.md'),
            ('trees', 'rules/foliage.md'),
            ('decor', 'rules/process.md'),
        ):
            entries = BR.reading_list('designer', element)
            self.assertTrue(any(e.startswith(rule) for e in entries), msg=element)

    def test_required_sections_are_listed(self):
        for element in BR.ELEMENTS:
            self.assertIn(
                'rules/radial-good-enough.md', BR.reading_list('designer', element),
                msg=element,
            )
        for element in ('ground', 'trees', 'decor'):
            entries = BR.reading_list('builder', element)
            self.assertTrue(
                any(e.startswith('rules/process.md (section 2a') for e in entries),
                msg=element,
            )
        for element in ('house', 'feature'):
            self.assertIn(
                'rules/feature-builds.md#evidence-handback-lines',
                BR.reading_list('builder', element),
                msg=element,
            )

    def test_block_prints_lists(self):
        roles = BR.BuildRoles(tool='cursor', designer='a', builder='b')
        block = BR.format_roles_block(roles, 'trees')
        for heading in ('Orchestrator:', 'Designer:', 'Builder:'):
            self.assertIn(heading, block)
        self.assertIn('rules/foliage.md', block)
        self.assertIn('--element', BR.format_roles_block(roles))
        with self.assertRaises(ValueError):
            BR.reading_list('designer', 'labels')


class TestBuildRolesCli(unittest.TestCase):
    def test_show_and_resolve_json(self):
        world_name = '_build_roles_cli'
        with unit_test_cli_checkout('scripts/build_roles.py', world_name) as checkout:
            script = checkout / 'scripts' / 'build_roles.py'
            path = _write_cfg(checkout / 'roles.json')
            show = subprocess.run(
                [
                    sys.executable, '-B', str(script),
                    '--world', world_name,
                    '--config', str(path), 'show',
                ],
                cwd=checkout,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(show.returncode, 0, msg=show.stderr)
            self.assertIn('designer=opus-low', show.stdout)

            block = subprocess.run(
                [
                    sys.executable, '-B', str(script),
                    '--world', world_name,
                    '--config', str(path), 'show', '--block',
                ],
                cwd=checkout,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(block.returncode, 0, msg=block.stderr)
            self.assertIn('Designer model: opus-low', block.stdout)
            self.assertIn('do not apply', block.stdout)

            listed = subprocess.run(
                [
                    sys.executable, '-B', str(script),
                    '--world', world_name,
                    '--config', str(path), 'show', '--block', '--element', 'house',
                ],
                cwd=checkout,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(listed.returncode, 0, msg=listed.stderr)
            self.assertIn('rules/house-builds.md', listed.stdout)

            resolved = subprocess.run(
                [
                    sys.executable,
                    '-B',
                    str(script),
                    '--world', world_name,
                    '--config',
                    str(path),
                    'resolve',
                    '--tool',
                    'cursor',
                    '--builder',
                    'composer',
                    '--json',
                ],
                cwd=checkout,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(resolved.returncode, 0, msg=resolved.stderr)
            payload = json.loads(resolved.stdout)
            self.assertEqual(payload['designer'], 'composer')
            self.assertTrue(payload['same_model'])


if __name__ == '__main__':
    unittest.main()
