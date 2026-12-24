"""Shared cell-keyed spec files stale only the cells that read the change (task 714)."""
from __future__ import annotations

import json
import subprocess
import unittest
from unittest import mock

import aerial_coverage
import cell_keyed_evidence
import readiness_evidence
from cell_journal import Note
from cell_readiness import ReadinessPolicy
from journal_testkit import JournalWorld
from readiness_evidence import LocalEvidence


CELL = (0, 0)
FURNITURE = 'reference/decor-furniture.json'
CROWNS = 'reference/trees-aerial-crowns.json'
FILES = {
    FURNITURE: lambda n: {'evidence': 'sheet', 'items': [{'x': n, 'z': 1, 'kind': 'bench'}]},
    'reference/trees-extra-crowns.json': lambda n: [{'x': n, 'z': 1, 'r': 3, 'evidence': 'photo'}],
    'reference/supplement-roads.json': lambda n: [{'points': [[n, 1], [n, 9]], 'tags': {'highway': 'residential'}}],
}


class CellKeyedEvidenceTest(unittest.TestCase):
    def setUp(self):
        self.world = JournalWorld()
        self.addCleanup(self.world.__exit__)
        self.world.__enter__()
        self.root = self.world.root
        frame = self.root / 'config' / 'world-frame.json'
        frame.parent.mkdir()
        frame.write_text(json.dumps({'offsets': {'easting': 0, 'northing': 0, 'sea_level': 0}}))
        clip = self.root / 'reference' / 'vector_map' / 'home' / 'buildings-cell-0-0.geojson'
        clip.parent.mkdir(parents=True)
        clip.write_text('{"type":"FeatureCollection","features":[]}')
        for patch in (mock.patch.object(LocalEvidence, 'lidar_status', return_value=([], [])),
                      mock.patch.object(aerial_coverage, 'coverage_counts', return_value=(16384, 0)),
                      mock.patch.object(aerial_coverage, 'mosaics', return_value=[])):
            patch.start()
            self.addCleanup(patch.stop)
        self.world.seed(CELL, ground=True)

    # -- helpers ---------------------------------------------------------------------------------
    def policy(self):
        return ReadinessPolicy(self.world.reg, LocalEvidence(self.root), require_plan_identity=True)

    def write(self, name, data):
        (self.root / name).write_text(json.dumps(data, indent=1) + '\n')

    def build_layers(self):
        """Validate the cell and land trees and decor stamped with that identity."""
        self.policy().validate(CELL)
        self.world.reg.build_policy = lambda *args, **kw: ReadinessPolicy(
            self.world.reg, LocalEvidence(self.root)).enforce(*args, **kw)
        self.world.seed(CELL, trees=True, decor=True, labels=False)
        self.world.reg.build_policy = None

    def assert_current(self):
        report = self.policy().check(CELL)
        self.assertTrue(report['validated'], report['blockers'])
        self.assertEqual({k: report['layer_states'][k]['status'] for k in ('trees', 'decor')},
                         {'trees': 'current', 'decor': 'current'}, report['layer_states'])

    def assert_stale(self, *files):
        report = self.policy().check(CELL)
        self.assertFalse(report['validated'])
        for layer in ('trees', 'decor'):
            state = report['layer_states'][layer]
            self.assertEqual(state['status'], 'invalid', state)
            causes = ' '.join(state['causes'])
            for name in files:
                self.assertIn(name, causes)
            for name in (FURNITURE, CROWNS):
                if name not in files:
                    self.assertNotIn(name, causes)

    def before_task_714(self):
        """The evidence identity as recorded before this change: keyed files hashed whole."""
        return mock.patch.object(cell_keyed_evidence, 'OWN_ENTRY_FILES', ())

    def before_task_709(self):
        """The older identity still: the crown reads hashed whole too."""
        class Old:
            def __init__(inner):
                inner.patches = [self.before_task_714(),
                                 mock.patch.object(readiness_evidence, '_CROWN_READS', 'no-such-file'),
                                 mock.patch.object(LocalEvidence, 'cell_crown_inputs', lambda *a: [])]

            def __enter__(inner):
                for patch in inner.patches:
                    patch.start()

            def __exit__(inner, *exc):
                for patch in reversed(inner.patches):
                    patch.stop()
        return Old()

    def without_input_identities(self):
        """Stamps from before per-file hashes were recorded: the combined id only."""
        facts = LocalEvidence.facts

        def bare(evidence, cell):
            return {k: v for k, v in facts(evidence, cell).items() if k != 'input_identities'}
        return mock.patch.object(LocalEvidence, 'facts', bare)

    # -- new stamps ------------------------------------------------------------------------------
    def test_another_cells_entry_leaves_this_cell_current_and_its_own_stales_it(self):
        for name, entry in FILES.items():
            with self.subTest(name=name):
                self.write(name, {'0,0': entry(1)})
        self.build_layers()
        for name, entry in FILES.items():
            with self.subTest(name=name):
                self.write(name, {'0,0': entry(1), '7,7': entry(900)})
                self.assert_current()
                self.write(name, {'0,0': entry(2), '7,7': entry(900)})
                self.assert_stale(*[name] if name == FURNITURE else [])
                self.write(name, {'7,7': entry(900)})
                self.assert_stale(*[name] if name == FURNITURE else [])
                self.write(name, {'0,0': entry(1)})
                self.assert_current()

    def test_a_first_entry_for_this_cell_stales_it(self):
        self.build_layers()
        self.write(FURNITURE, {'7,7': FILES[FURNITURE](900)})
        self.assert_current()
        self.write(FURNITURE, {'7,7': FILES[FURNITURE](900), '0,0': FILES[FURNITURE](1)})
        self.assert_stale(FURNITURE)

    # -- recorded stamps -------------------------------------------------------------------------
    def _recorded(self, *contexts):
        """Build under old identity rules with one own entry and one other, then let others append."""
        entry = FILES[FURNITURE]
        self.write(FURNITURE, {'0,0': entry(1), '5,5': entry(700)})
        self.write(CROWNS, {'5,5': {'zones': [[640, 640, 700, 700]], 'crowns': []}})
        for context in contexts:
            context.__enter__()
        try:
            self.build_layers()
        finally:
            for context in reversed(contexts):
                context.__exit__(None, None, None)
        self.write(FURNITURE, {'0,0': entry(1), '5,5': entry(700), '7,7': entry(900), '8,8': entry(1100)})
        self.write(CROWNS, {'5,5': {'zones': [[640, 640, 700, 700]], 'crowns': []},
                            '9,9': {'zones': [[1152, 1152, 1200, 1200]], 'crowns': []}})

    def _own_entry_changes(self):
        entry = FILES[FURNITURE]
        self.write(FURNITURE, {'0,0': entry(2), '5,5': entry(700), '7,7': entry(900)})

    def test_recorded_stamp_survives_other_cells_entries(self):
        self._recorded(self.before_task_714())
        self.assert_current()
        self._own_entry_changes()
        self.assert_stale(FURNITURE)

    def test_recorded_stamp_from_whole_crown_hashing_survives(self):
        self._recorded(self.before_task_709())
        self.assert_current()
        self._own_entry_changes()
        self.assert_stale(FURNITURE)

    def test_recorded_stamp_without_file_hashes_survives(self):
        for old in (self.before_task_714, self.before_task_709):
            with self.subTest(old=old.__name__):
                self.setUp()
                self._recorded(old(), self.without_input_identities())
                self.assert_current()
                self._own_entry_changes()
                self.assertEqual(self.policy().check(CELL)['layer_states']['trees']['status'], 'invalid')

    def test_recorded_stamp_still_sees_another_shared_file_change(self):
        self._recorded(self.before_task_714())
        self.write('reference/portals.json', {'portals': []})
        report = self.policy().check(CELL)
        causes = ' '.join(report['layer_states']['decor']['causes'])
        self.assertIn('added reference/portals.json', causes)
        self.assertNotIn(FURNITURE, causes)

    def test_an_edit_to_another_cell_is_recovered_from_world_history(self):
        entry = FILES[FURNITURE]
        git = ['git', '-C', str(self.root), '-c', 'user.name=t', '-c', 'user.email=t@t.test',
               '-c', 'commit.gpgsign=false', '-c', 'core.hooksPath=/dev/null']
        subprocess.run([*git, 'init', '-q'], check=True)
        self.write(FURNITURE, {'0,0': entry(1), '5,5': entry(700)})
        with self.before_task_714():
            self.build_layers()
        subprocess.run([*git, 'add', FURNITURE], check=True)
        subprocess.run([*git, 'commit', '-qm', 'spec'], check=True)
        self.write(FURNITURE, {'5,5': entry(701), '0,0': entry(1)})
        self.assert_current()

    def test_an_unprovable_old_version_stays_stale(self):
        entry = FILES[FURNITURE]
        self.write(FURNITURE, {'0,0': entry(1), '5,5': entry(700)})
        with self.before_task_714():
            self.build_layers()
        self.write(FURNITURE, {'0,0': entry(1), '5,5': entry(701)})
        self.assert_stale(FURNITURE)

    def test_recorded_neighbour_evidence_check_survives(self):
        self.write(FURNITURE, {'0,0': FILES[FURNITURE](1)})
        with self.before_task_714():
            old = self.policy().check(CELL)
        self.world.reg.change(Note(CELL, 'readiness_evidence',
                                   json.dumps({'revision_parts': old['revision_parts']}), 'evidence'))
        self.write(FURNITURE, {'0,0': FILES[FURNITURE](1), '7,7': FILES[FURNITURE](900)})
        report = self.policy().check(CELL, neighbour=True)
        self.assertTrue(report['evidence_validated'], report['blockers'])


if __name__ == '__main__':
    unittest.main()
