"""Reference registration preserves world-relative paths through provider links."""
from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import ref_manifest


class ReferenceRegistrationTests(unittest.TestCase):
    def setUp(self):
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.reference = self.root / 'world' / 'reference'
        self.reference.mkdir(parents=True)
        self.manifest = self.reference / 'manifest.jsonl'
        load = ref_manifest.load_manifest
        append = ref_manifest.append_manifest
        self.stack.enter_context(mock.patch.object(ref_manifest, 'REF', self.reference))
        self.stack.enter_context(mock.patch.object(
            ref_manifest, 'load_manifest', side_effect=lambda: load(self.manifest)))
        self.stack.enter_context(mock.patch.object(
            ref_manifest, 'append_manifest', side_effect=lambda row: append(row, self.manifest)))
        self.stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        self.stderr = self.stack.enter_context(contextlib.redirect_stderr(io.StringIO()))

    def add(self, path):
        return ref_manifest.main([
            'add', str(path), '--place', 'fixture', '--kind', 'map',
            '--source', 'fixture-map', '--useful', 'yes',
        ])

    def linked_extract(self):
        donor = self.root / 'donor' / 'osm'
        donor.mkdir(parents=True)
        extract = donor / 'clip.geojson'
        extract.write_text('{"type":"FeatureCollection","features":[]}')
        (self.reference / 'osm').symlink_to(donor, target_is_directory=True)
        (self.reference / 'vector_map').symlink_to('osm', target_is_directory=True)
        return self.reference / 'vector_map' / extract.name

    def test_absolute_file_in_symlink_chain_registers_world_relative_alias(self):
        extract = self.linked_extract()
        self.assertEqual(self.add(extract), 0)
        row = json.loads(self.manifest.read_text())
        self.assertEqual(row['path'], 'vector_map/clip.geojson')
        self.assertEqual(row['sha256'], ref_manifest.sha256_file(extract))
        self.assertEqual((self.reference / row['path']).read_bytes(), extract.read_bytes())

    def test_reference_relative_file_in_symlink_chain_registers(self):
        self.linked_extract()
        self.assertEqual(self.add('vector_map/clip.geojson'), 0)
        self.assertEqual(json.loads(self.manifest.read_text())['path'], 'vector_map/clip.geojson')

    def test_linked_aliases_still_detect_duplicate_contents(self):
        extract = self.linked_extract()
        self.assertEqual(self.add(extract), 0)
        self.assertEqual(self.add(self.reference / 'osm' / extract.name), 1)
        self.assertEqual(len(self.manifest.read_text().splitlines()), 1)
        self.assertIn('duplicate of', self.stderr.getvalue())

    def test_normal_reference_file_registers(self):
        extract = self.reference / 'clip.geojson'
        extract.write_text('{}')
        self.assertEqual(self.add(extract), 0)
        self.assertEqual(json.loads(self.manifest.read_text())['path'], 'clip.geojson')

    def test_direct_external_file_and_parent_escape_are_refused(self):
        outside = self.reference.parent / 'private.json'
        outside.write_text('{}')
        for path in (outside, self.reference / '..' / outside.name):
            with self.subTest(path=str(path)):
                self.assertEqual(self.add(path), 2)
        self.assertFalse(self.manifest.exists())
        self.assertIn('file must live under reference/', self.stderr.getvalue())

    def test_physical_file_under_symlinked_reference_root_still_registers(self):
        physical = self.reference
        alias = self.root / 'reference-alias'
        alias.symlink_to(physical, target_is_directory=True)
        extract = physical / 'clip.geojson'
        extract.write_text('{}')
        with mock.patch.object(ref_manifest, 'REF', alias):
            self.assertEqual(self.add(extract), 0)
        self.assertEqual(json.loads(self.manifest.read_text())['path'], 'clip.geojson')
