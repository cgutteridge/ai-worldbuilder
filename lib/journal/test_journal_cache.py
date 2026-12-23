"""The folded journal and what is cached from it are dropped on any change to the file (#690)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import unittest
from unittest import mock

import plan_refs as PR
from cell_journal import Build, Clash, JournalError, Note
from test_cell_journal import DIRT, STONE, Base, P, plan

OTHER_PROCESS = """
import sys
from block_store import MemoryBlocks
from cell_journal import AIR, Build, CellRegistry
blocks = MemoryBlocks(default=AIR)
reg = CellRegistry(sys.argv[1], blocks, None, cell_size=16)
cells = {(i, 64, 0): 'minecraft:dirt' for i in range(8, 11)}
reg.change(Build('theirs', 'feature', cells), lambda w: blocks.write_many(w.cells))
"""


class JournalCacheTest(Base):
    def setUp(self):
        super().setUp()
        self.build('house', 'feature', plan(0, 0, STONE))
        self.path = self.reg.journal_path

    def state(self):
        """Every cached reading of the journal that this file checks."""
        return ([(e.plan, e.status) for e in self.reg.entries()],
                [e.seq for e in self.reg.entries(cells=[(0, 0)])],
                [f.id for f in self.reg.cell((0, 0)).features],
                self.reg.owned([P(0, 0)]))

    def edit(self, old: bytes, new: bytes, *, keep_mtime: bool = False):
        """Rewrite the journal in place (same inode), as an editor or a repair script would."""
        before = self.path.stat()
        data = self.path.read_bytes()
        self.assertIn(old, data)
        time.sleep(0.02)                                    # past any coarse filesystem clock tick
        with self.path.open('r+b') as fh:
            fh.write(data.replace(old, new))
            fh.truncate()
        if keep_mtime:
            os.utime(self.path, ns=(before.st_atime_ns, before.st_mtime_ns))
        return before

    def test_unchanged_journal_is_not_read_again(self):
        first = self.reg.entries()
        view = self.reg.cell((0, 0))
        with mock.patch.object(type(self.path), 'open', side_effect=AssertionError('journal re-read')):
            self.assertIs(self.reg.entries(), first)
            self.assertIs(self.reg.cell((0, 0)), view)
            self.assertIs(self.reg.entries(plan='house')[0], first[0])

    def test_filtered_entries_match_the_full_list(self):
        self.build('far', 'feature', plan(2, 0, STONE), cell=(2, 0))
        self.build('wide', 'feature', {**plan(1, 0, DIRT), **plan(2, 0, DIRT, y=65)}, cell=(1, 0))
        every = self.reg.entries()
        self.assertEqual(self.reg.entries(plan='wide'), tuple(e for e in every if e.plan == 'wide'))
        self.assertEqual(self.reg.entries(cells=[(2, 0), (1, 0)]), every[1:])
        self.assertEqual(self.reg.entries(cells=[(0, 0)], plan='far'), ())
        self.assertEqual(self.reg.entries(cells=[(2, 0)], plan='wide'), every[2:])

    def test_write_by_another_process_drops_the_cache(self):
        self.assertEqual([p for p, _ in self.state()[0]], ['house'])
        env = dict(os.environ, PYTHONPATH=os.pathsep.join(p for p in sys.path if p))
        subprocess.run([sys.executable, '-c', OTHER_PROCESS, str(self.root)], env=env, check=True,
                       timeout=60)
        entries, seqs, features, _owned = self.state()
        self.assertEqual(entries, [('house', 'landed'), ('theirs', 'landed')])
        self.assertEqual(features, ['house', 'theirs'])
        self.assertEqual(len(seqs), 2)
        self.assertEqual(self.reg.owned([(8, 64, 0)]), {(8, 64, 0): ('theirs', DIRT)})

    def test_same_size_in_place_edit_drops_the_cache(self):
        self.assertEqual(self.state()[2], ['house'])
        size = self.path.stat().st_size
        self.edit(b'"plan":"house"', b'"plan":"HOUSE"')
        self.assertEqual(self.path.stat().st_size, size)
        entries, _seqs, features, owned = self.state()
        self.assertEqual(entries, [('HOUSE', 'landed')])
        self.assertEqual(features, ['HOUSE'])
        self.assertEqual(owned, {P(0, 0): ('HOUSE', STONE)})

    def test_in_place_edit_with_mtime_restored_drops_the_cache(self):
        self.state()
        before = self.edit(b'"plan":"house"', b'"plan":"HOUSE"', keep_mtime=True)
        self.assertEqual(self.path.stat().st_mtime_ns, before.st_mtime_ns)
        self.assertEqual(self.state()[2], ['HOUSE'])

    def test_edit_of_folded_lines_plus_an_append_refolds_everything(self):
        self.state()
        other = self.registry()
        other.change(Note((0, 0), 'marker', 'up'))
        self.edit(b'"plan":"house"', b'"plan":"HOUSE"')
        self.assertEqual(self.state()[2], ['HOUSE'])
        self.assertEqual(self.reg.marker_cell(), (0, 0))

    def test_replaced_file_of_the_same_size_drops_the_cache(self):
        self.state()
        twin = self.path.with_name('twin')
        twin.write_bytes(self.path.read_bytes().replace(b'"plan":"house"', b'"plan":"HOUSE"'))
        os.replace(twin, self.path)
        self.assertEqual(self.state()[2], ['HOUSE'])

    def test_truncated_or_removed_journal_drops_the_cache(self):
        self.build('far', 'feature', plan(1, 0, STONE), cell=(1, 0))
        self.assertEqual(len(self.reg.entries()), 2)
        first_build = b''.join(self.path.read_bytes().splitlines(keepends=True)[:2])
        self.path.write_bytes(first_build)
        self.assertEqual([e.plan for e in self.reg.entries()], ['house'])
        self.path.unlink()
        self.assertEqual(self.reg.entries(), ())
        self.assertEqual(self.reg.owned([P(0, 0)]), {})

    def test_broken_edit_stays_loud(self):
        self.state()
        self.edit(b'"op":"finish"', b'"op":"fin!sh"')
        for _ in range(2):
            with self.assertRaises(JournalError):
                self.reg.entries()

    def test_build_checks_content_even_when_timestamps_hide_the_write(self):
        with mock.patch('cell_journal._signature', return_value=(0,)):
            self.reg.entries()
            other = self.registry()
            self.build('theirs', 'feature', plan(0, 0, DIRT, y=70), reg=other)
            with self.assertRaises(Clash):
                self.build('mine', 'feature', plan(0, 0, STONE, y=70))

    def test_shared_entry_meta_cannot_be_changed(self):
        self.build('noted', 'feature', plan(1, 0, STONE), cell=(1, 0), meta={'note': 'n'})
        meta = self.reg.entries(plan='noted')[0].meta
        for write in (lambda: meta.__setitem__('note', 'x'), lambda: meta.update(a=1), lambda: meta.clear()):
            with self.assertRaises(TypeError):
                write()
        self.assertEqual(json.loads(json.dumps(meta)), {**meta})
        self.assertEqual(meta['note'], 'n')


class SpecRefsCacheTest(Base):
    """Specs change without a journal write, so their parsed refs follow the file itself."""

    def test_edited_or_removed_spec_is_read_again(self):
        path = self.root / 'site' / 'builds' / 'hall.json'
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({'ways': {'111': 'A'}}))
        refs = PR.spec_refs(self.root, 'hall')
        self.assertEqual(refs, {'w111'})
        refs.add('w999')                                    # a caller's set is its own
        self.assertEqual(PR.spec_refs(self.root, 'hall'), {'w111'})
        time.sleep(0.02)
        path.write_text(json.dumps({'ways': {'222': 'A'}}))     # same size, same inode
        self.assertEqual(PR.spec_refs(self.root, 'hall'), {'w222'})
        path.unlink()
        self.assertIsNone(PR.spec_refs(self.root, 'hall'))


if __name__ == '__main__':
    unittest.main()
