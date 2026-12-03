"""Registry storage accounting against disposable, synthetic history and images."""
from __future__ import annotations

import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from PIL import Image

import audit_registry_storage as CLI
from registry_storage import StorageBudgets, audit_storage


class StorageAuditTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.registry = self.root / 'registry'

    def put(self, name, content):
        path = self.registry / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        return path

    def journal(self, rows):
        raw = b''.join((json.dumps(row, sort_keys=True, separators=(',', ':')) + '\n')
                       .encode('utf-8') for row in rows)
        self.put('journal.jsonl', raw)
        return raw

    def begin(self, seq=1, **values):
        return {'op': 'begin', 'seq': seq, 'kind': 'build', 'pass': 'decor',
                'cells': [[1, 2]], 'cell': [1, 2], 'blob': 'plan', 'prior': 'prior',
                'meta': {'barriers': [[1, 2, 3], [4, 5, 6]],
                         'unplaced': [{'reason': 'blocked'}]}, **values}

    def picture(self, name):
        path = self.registry / name
        path.parent.mkdir(parents=True, exist_ok=True)
        Image.new('RGB', (12, 8), 'green').save(path)
        return path

    def test_exact_component_totals_exclusions_and_no_writes(self):
        self.journal([self.begin(), {'op': 'finish', 'ref': 1, 'status': 'landed'}])
        for name, content in [('blobs/plan.json', b'123'), ('blobs/prior.json.gz', b'1234'),
                              ('evidence/record.json', b'{}'), ('decisions/a.json', b'{}'),
                              ('other/note.txt', b'hello')]:
            self.put(name, content)
        self.picture('issues/img/open.png')
        self.picture('issues/img-closed/closed.png')
        self.put('issues.json', b'{"issues":[{"snags":[{"image":"issues/img/open.png"}]}]}')
        self.put('issues-closed.json', b'{"issues":[]}')
        outside = self.root / 'downloads'
        outside.mkdir()
        (outside / 'large').write_bytes(b'ignored' * 100)
        before = {p.relative_to(self.root): (p.read_bytes(), p.stat().st_mtime_ns)
                  for p in self.root.rglob('*') if p.is_file()}
        report = audit_storage(self.root)
        expected = {str(name): len(value[0]) for name, value in before.items()
                    if name.parts[0] == 'registry'}
        self.assertEqual(report['total'], {'files': len(expected), 'bytes': sum(expected.values())})
        self.assertEqual(report['components']['blobs'], {'files': 2, 'bytes': 7})
        self.assertEqual(report['components']['other'], {'files': 1, 'bytes': 5})
        self.assertEqual(sum(row['bytes'] for row in report['components'].values()),
                         report['total']['bytes'])
        self.assertEqual(report['image_links'], {'references': 1, 'missing_paths': []})
        after = {p.relative_to(self.root): (p.read_bytes(), p.stat().st_mtime_ns)
                 for p in self.root.rglob('*') if p.is_file()}
        self.assertEqual(before, after)

    def test_historical_references_and_rates_include_undo_and_unfinished(self):
        rows = [self.begin(), {'op': 'finish', 'ref': 1, 'status': 'landed'},
                self.begin(2, kind='undo', blob='plan', prior=None),
                {'op': 'finish', 'ref': 2, 'status': 'landed'},
                self.begin(3, blob='missing', cells=[[1, 2], [3, 4]]),
                {'op': 'note', 'cell': [5, 6]},
                {'op': 'repair', 'cell': [99, 99]}]
        raw = self.journal(rows)
        self.put('blobs/plan.json', b'12')
        self.put('blobs/plan.json.zst', b'123')
        self.put('blobs/prior.json.gz', b'1234')
        self.put('blobs/orphan.json', b'12345')
        report = audit_storage(self.root)
        journal, blobs = report['journal'], report['blobs']
        self.assertEqual(journal['registered_cells'], 3)
        self.assertEqual(journal['build_attempts'], 2)
        self.assertEqual(journal['landed_build_attempts'], 1)
        self.assertEqual(journal['unfinished_entries'], 1)
        self.assertEqual(blobs['plan_references'], 3)
        self.assertEqual(blobs['prior_references'], 2)
        self.assertEqual(blobs['unique_referenced_ids'], 3)
        self.assertEqual(blobs['missing_ids'], ['missing'])
        self.assertEqual(blobs['directly_unreferenced_bytes'], 5)
        self.assertEqual(len(blobs['multiple_encodings']['plan']), 2)
        self.assertEqual(report['rates']['journal_blob_bytes_per_registered_cell'],
                         (len(raw) + 14) / 3)
        self.assertEqual(report['rates']['journal_blob_bytes_per_build_attempt'],
                         (len(raw) + 14) / 2)

    def test_metadata_by_pass_uses_exact_line_bytes_and_labelled_estimates(self):
        row = self.begin()
        raw = self.journal([
            row, self.begin(2, **{'pass': 'trees', 'meta': {'species': ['oak']}})])
        report = audit_storage(self.root)
        decor = report['journal']['by_pass']['decor']
        first = raw.splitlines(keepends=True)[0]
        self.assertEqual(decor['line_bytes'], len(first))
        expected = len(json.dumps(row['meta'], sort_keys=True, separators=(',', ':')).encode())
        self.assertEqual(decor['metadata_bytes_estimate'], expected)
        self.assertEqual(decor['fields']['barriers']['items'], 2)
        self.assertEqual(decor['fields']['unplaced']['items'], 1)
        self.assertEqual(decor['fields']['barriers']['value_bytes_estimate'], 17)
        self.assertEqual(report['journal']['by_pass']['trees']['entries'], 1)

    def test_image_headers_closed_separation_and_nonblocking_budget_overrides(self):
        opened = self.picture('issues/img/a.png')
        self.picture('issues/img-closed/b.png')
        self.put('issues/img/bad.png', b'not a picture')
        self.journal([self.begin()])
        low = StorageBudgets(1, 1, 1, 10, 7)
        report = audit_storage(self.root, low)
        self.assertEqual(report['images']['open']['files'], 2)
        self.assertEqual(report['images']['closed']['files'], 1)
        picture = report['images']['open']['captures'][0]
        self.assertEqual((picture['width'], picture['height']), (12, 8))
        self.assertEqual(picture['bytes'], opened.stat().st_size)
        self.assertIn('registry_bytes', report['warnings'])
        self.assertIn('journal_blob_bytes_per_registered_cell', report['warnings'])
        self.assertIn('image_header:issues/img/bad.png', report['warnings'])
        high = StorageBudgets(10**9, 10**9, 10**9, 100, 100)
        self.assertEqual(audit_storage(self.root, high)['warnings'],
                         ['image_header:issues/img/bad.png'])

    def test_empty_registry_does_not_get_created_and_rates_are_null(self):
        report = audit_storage(self.root)
        self.assertFalse(self.registry.exists())
        self.assertEqual(report['total'], {'files': 0, 'bytes': 0})
        self.assertTrue(all(value is None for value in report['rates'].values()))
        self.assertEqual(report['warnings'], [])

    def test_symlinks_and_nested_git_are_reported_without_following(self):
        external = self.root / 'outside'
        external.mkdir()
        (external / 'data').write_bytes(b'outside')
        self.put('kept', b'yes')
        (self.registry / 'link').symlink_to(external, target_is_directory=True)
        (self.registry / 'journal.jsonl').symlink_to(external / 'data')
        self.put('.git/objects/private', b'git history')
        report = audit_storage(self.root)
        self.assertEqual(report['total'], {'files': 1, 'bytes': 3})
        self.assertEqual(report['excluded_entries'], ['.git', 'journal.jsonl', 'link'])
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / 'registry').symlink_to(self.registry, target_is_directory=True)
            with self.assertRaisesRegex(ValueError, 'symlink'):
                audit_storage(d)

    def test_invalid_journal_fails_with_line_context(self):
        self.put('journal.jsonl', b'{}\n')
        with self.assertRaisesRegex(ValueError, 'journal.jsonl:1'):
            audit_storage(self.root)

    def test_changed_journal_is_refused(self):
        self.journal([self.begin()])
        import registry_storage
        real = registry_storage.os.fstat
        calls = 0

        def changed(fd):
            nonlocal calls
            calls += 1
            result = real(fd)
            if calls == 2:
                return mock.Mock(st_size=result.st_size + 1, st_mtime_ns=result.st_mtime_ns)
            return result

        with mock.patch.object(registry_storage.os, 'fstat', side_effect=changed):
            with self.assertRaisesRegex(ValueError, 'journal changed'):
                audit_storage(self.root)

    def test_missing_issue_image_link_does_not_read_outside_registry(self):
        self.put('issues.json', b'{"issues":[{"snags":[{"image":"../../outside.png"}]}]}')
        report = audit_storage(self.root)
        self.assertEqual(report['image_links']['missing_paths'], ['../../outside.png'])

    def test_cli_json_and_warnings_succeed_invalid_budget_fails(self):
        self.journal([self.begin()])
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(CLI, 'activate_world_from_args', return_value=self.root), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = CLI.main(['--world', 'synthetic', '--json', '--registry-mib', '0.000001'])
        self.assertEqual(code, 0)
        self.assertIn('registry_bytes', json.loads(out.getvalue())['warnings'])
        for value in ['0', '-1', 'nan', 'inf']:
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(CLI.main(['--world', 'synthetic', '--registry-mib', value]), 2)


if __name__ == '__main__':
    unittest.main()
