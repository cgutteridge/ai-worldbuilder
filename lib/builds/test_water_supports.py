"""Water bodies never leave a structure support standing on water (#661)."""
from __future__ import annotations

import json
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import structure_plan as sp
import station_feature
import structure_feature
import water_body as W
import water_supports as S
from block_store import MemoryBlocks
from cell_journal import AIR, Build, CellRegistry, Clash, Refused, Undo
from journal_testkit import LiveApplyCase
from test_station_plan import ground as station_ground, land_railway, saved_spec
from test_structure_feature import footbridge_spec, ground as structure_ground
from test_structure_plan import only_member, structures, way

PIER = 'minecraft:stone_bricks'
STRUCTURE = 'structure_demo'


class FakeReg:
    """The two journal reads the support code makes: entries and top owners."""

    def __init__(self, entries=(), owners=None):
        self._entries, self.owners = list(entries), dict(owners or {})

    def entries(self, *, plan=None):
        return self._entries if plan is None else [e for e in self._entries if e.plan == plan]

    def owned(self, positions, *, exclude=(), real_only=False):
        return {p: self.owners[p] for p in positions if p in self.owners and self.owners[p][0] not in exclude}


def structure(supports=None, plan=STRUCTURE):
    meta = {'kind': 'structure'}
    if supports is not None:
        meta['supports'] = supports
    return SimpleNamespace(plan=plan, kind='build', pass_='feature', status='landed', undone=False, meta=meta)


def spec(outline, level=11, depth=3, **extra):
    return {'name': 'river', 'outline': outline, 'water_level': level, 'depth': depth, 'floor': 'mud',
            'bank': {'material': 'grass_block', 'width': 1, 'rise': 0}, 'edge': None, **extra}


def column(plan, x, z):
    return {y: b for (px, y, pz), b in plan.cells.items() if (px, pz) == (x, z)}


OUTLINE = [[x, z] for x in range(10, 15) for z in range(10, 13)]


class WaterUnderSupportsTest(unittest.TestCase):
    def assert_reaches_bed(self, base):
        plan = W.build(spec(OUTLINE), supports={(12, 11): (base, PIER)})
        col = column(plan, 12, 11)
        self.assertTrue(col[8].endswith('mud'))
        self.assertEqual(sorted(y for y, b in col.items() if y > 8), list(range(9, base)))
        self.assertTrue(all(col[y].endswith('stone_bricks') for y in range(9, base)))

    def test_pier_ending_at_the_surface_reaches_the_bed(self):
        self.assert_reaches_bed(12)

    def test_pier_ending_above_the_surface_reaches_the_bed(self):
        self.assert_reaches_bed(15)

    def test_column_without_a_support_is_filled(self):
        plan = W.build(spec(OUTLINE), supports={(12, 11): (12, PIER)})
        col = column(plan, 11, 11)
        self.assertTrue(all(col[y].endswith('water') for y in (9, 10, 11)))

    def test_nothing_is_written_at_or_above_the_support_base(self):
        plan = W.build(spec(OUTLINE, clear_above=4), supports={(12, 11): (10, PIER)})
        self.assertEqual(sorted(column(plan, 12, 11)), [8, 9])

    def test_bank_column_under_a_support_is_not_cleared(self):
        plan = W.build(spec(OUTLINE, clear_to=[[9, 11, 16]]), supports={(9, 11): (14, PIER)})
        col = column(plan, 9, 11)
        self.assertEqual(sorted(col), [11, 12, 13])
        self.assertTrue(col[12].endswith('stone_bricks') and col[13].endswith('stone_bricks'))

    def test_clips_across_a_cell_edge_match_the_whole_body(self):
        outline = [[x, z] for x in range(125, 132) for z in range(3, 6)]
        supports = {(127, 4): (12, PIER), (128, 4): (12, PIER)}
        whole = W.build(spec(outline), supports=supports)
        clips = {}
        for cell in ((0, 0), (1, 0)):
            clips.update(W.build(spec(outline, clip={'cell': list(cell)}), supports=supports).cells)
        self.assertEqual(clips, whole.cells)


class JournalSupportsTest(unittest.TestCase):
    def test_reads_the_supports_a_structure_owns(self):
        reg = FakeReg([structure([[12, 11, 12, PIER]])], {(12, 12, 11): (STRUCTURE, PIER)})
        self.assertEqual(S.structure_supports(reg, {(12, 11), (13, 11)}), {(12, 11): (12, PIER)})

    def test_removed_structure_leaves_no_support(self):
        self.assertEqual(S.structure_supports(FakeReg(), {(12, 11)}), {})

    def test_structure_without_a_record_over_water_is_refused(self):
        reg = FakeReg([structure()], {(12, 17, 11): (STRUCTURE, PIER)})
        with self.assertRaisesRegex(S.SupportsUnknown, STRUCTURE):
            S.check_recorded(reg, {(12, 11): range(8, 40)})

    def test_structure_extends_a_pier_down_through_built_water(self):
        water = {(12, y, 11): ('river', 'minecraft:water') for y in (9, 10, 11)}
        blocks, owners = S.through_water(FakeReg(owners=water), STRUCTURE, {(12, 11): (12, PIER)})
        self.assertEqual(blocks, [(12, y, 11, PIER) for y in (9, 10, 11)])
        self.assertEqual(owners, {(12, 11): {'river'}})

    def test_structure_extends_across_an_air_gap_above_the_water(self):
        water = {(12, y, 11): ('river', 'minecraft:water') for y in (9, 10)}
        blocks, _ = S.through_water(FakeReg(owners=water), STRUCTURE, {(12, 11): (14, PIER)})
        self.assertEqual([y for _, y, _, _ in blocks], [9, 10, 11, 12, 13])

    def test_pier_starting_under_the_water_names_the_water_it_replaces(self):
        water = {(12, y, 11): ('river', 'minecraft:water') for y in (9, 10, 11, 12, 13)}
        blocks, owners = S.through_water(FakeReg(owners=water), STRUCTURE, {(12, 11): (12, PIER)})
        self.assertEqual([y for _, y, _, _ in blocks], [9, 10, 11])
        self.assertEqual(owners, {(12, 11): {'river'}})

    def test_pier_on_dry_ground_is_unchanged(self):
        self.assertEqual(S.through_water(FakeReg(), STRUCTURE, {(12, 11): (12, PIER)}), ([], {}))


class MemberSupportsTest(unittest.TestCase):
    def test_lowest_surviving_support_block_per_column(self):
        member = {'supports': [[1, 13, 2], [1, 12, 2], [3, 9, 3]],
                  'blocks': [[1, 12, 2, PIER], [1, 13, 2, PIER], [1, 17, 2, 'minecraft:gray_concrete']]}
        self.assertEqual(S.column_bases([member]), [[1, 2, 12, PIER]])


class RunWiringTest(unittest.TestCase):
    """``water_body.run`` reads the journal's supports and declares the dependency."""

    def test_run_places_the_support_and_requires_the_structure(self):
        reg = FakeReg([structure([[12, 11, 12, PIER]])], {(12, 12, 11): (STRUCTURE, PIER)})
        body = spec(OUTLINE, provenance={'source': 'vector_map', 'confidence': 'high',
                                         'evidence_ids': [], 'unresolved_reason': ''})
        with tempfile.TemporaryDirectory() as tmp, mock.patch('cell_registry.view_registry', return_value=reg), \
                mock.patch.object(W, 'apply') as apply, mock.patch.object(W, 'preview'):
            path = Path(tmp) / 'river.json'
            path.write_text(json.dumps(body))
            W.run(path)
        plan = apply.call_args.args[0]
        self.assertTrue(plan.cells[(12, 9, 11)].endswith('stone_bricks'))
        self.assertEqual(apply.call_args.kwargs['meta'], {'requires_features': [STRUCTURE]})

    def test_matching_floor_and_bank_do_not_require_supports_that_already_reach_them(self):
        rows = [[12, 11, 9, PIER], [9, 11, 12, PIER]]
        reg = FakeReg([structure(rows)], {(x, y, z): (STRUCTURE, block) for x, z, y, block in rows})
        body = spec(OUTLINE, floor=PIER, bank={'material': PIER, 'width': 1},
                    provenance={'source': 'vector_map', 'confidence': 'high',
                                'evidence_ids': [], 'unresolved_reason': ''})
        with tempfile.TemporaryDirectory() as tmp, mock.patch('cell_registry.view_registry', return_value=reg), \
                mock.patch.object(W, 'apply') as apply, mock.patch.object(W, 'preview'):
            path = Path(tmp) / 'river.json'
            path.write_text(json.dumps(body))
            plan = W.run(path)
        self.assertEqual(column(plan, 12, 11), {8: PIER})
        self.assertEqual(column(plan, 9, 11), {11: PIER})
        self.assertEqual(apply.call_args.kwargs['meta'], {})


class StructureRunWiringTest(LiveApplyCase):
    """Saved feature runs, real planning and ownership, and an in-memory block store."""

    def build(self, name, pass_, cells, **kw):
        from cell_registry import open_registry
        registry = open_registry(self.t, blocks=self.blocks, ghosts=None)
        return registry.change(Build(name, pass_, cells, **kw), lambda w: self.blocks.write_many(w.cells))

    def check_feature(self, feature, spec, ground, *, check_clash=False):
        dry_plan, doc = feature.build(spec, self.reg(), ground)
        bases = feature.metadata(spec, doc)['supports']
        below = {(x, y - 2, z) for x, z, y, _ in bases}
        owned = self.reg().owned(below)
        candidates = [(x, z, y, block) for x, z, y, block in bases
                      if (x, y - 2, z) not in owned and (x, y - 2, z) not in dry_plan.cells]
        self.assertTrue(candidates, 'fixture needs a bridge support with space for water below')
        x, z, y, block = candidates[0]
        extension = (x, y - 2, z)
        water = 'minecraft:water'
        folder = self.t / 'site' / 'builds'
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / (spec['name'] + '.json')
        path.write_text(json.dumps(spec))

        def run():
            with mock.patch('site_lock.check'), redirect_stdout(StringIO()):
                return feature.run(path, do_apply=True, reg=self.reg(), ground=ground)

        if check_clash:
            support_columns = {(px, pz) for px, pz, _, _ in bases}
            deck = next(p for p, state in sorted(dry_plan.cells.items())
                        if (p[0], p[2]) not in support_columns and state != AIR)
            self.build('river', 'feature', {extension: water, deck: water})
            with self.assertRaisesRegex(SystemExit, '1 cells belong to earlier builds'):
                run()
            self.assertEqual(self.entries(spec['name']), ())
            self.assertEqual(self.blocks.read_many([extension, deck]), {extension: water, deck: water})
            with redirect_stdout(StringIO()):
                self.run_undo('river')

        self.build('river', 'feature', {extension: water})
        plan = run()
        self.assertEqual(plan.water_modifies, {(x, z): {'river'}})
        self.assertEqual(plan.cells[extension], block)
        entry = self.entries(spec['name'])[-1]
        self.assertEqual(entry.status, 'landed')
        self.assertIn([x, z, y - 2, block], entry.meta['supports'])
        self.assertEqual(self.blocks.read(extension), block)
        with redirect_stdout(StringIO()):
            self.run_undo(spec['name'])
        self.assertEqual(self.blocks.read(extension), water)

    def test_structure_apply_scopes_water_consent_and_records_the_extended_base(self):
        self.check_feature(structure_feature, footbridge_spec(), structure_ground(), check_clash=True)

    def test_station_apply_extends_its_bridge_support_and_records_the_base(self):
        station = saved_spec()
        land_railway(self, station)
        self.check_feature(station_feature, station, station_ground())


class PlannedSupportsTest(unittest.TestCase):
    def test_a_bridge_over_a_river_records_piers_from_one_above_the_surface(self):
        ways = [way(1, [(0, 50), (100, 50)], highway='primary', bridge='yes', layer='1'),
                way(2, [(50, 10), (50, 90)], waterway='river')]
        member = sp.plan_member(structures(ways)['1'], lambda x, z: 4 if 20 < x < 80 else 10)
        rows = S.column_bases([member])
        self.assertIn(5, {y for x, z, y, _ in rows if 20 < x < 80})
        deck_only = {(x, z) for x, _, z, _ in member['blocks']} - {(x, z) for x, z, _, _ in rows}
        self.assertTrue(any(20 < x < 80 for x, _ in deck_only))


class JournalRoundTripTest(unittest.TestCase):
    """Apply and undo in both build orders against a real journal and in-memory blocks."""

    PIER_COLUMN = {(3, y, 3): PIER for y in (12, 13)}
    OUT = [[x, z] for x in range(2, 6) for z in range(2, 6)]

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.blocks = MemoryBlocks(default=AIR, strict_flush=True)
        self.reg = CellRegistry(Path(tmp.name), self.blocks, None, cell_size=16)

    def land(self, name, cells, **kw):
        self.reg.change(Build(name, 'feature', cells, **kw), lambda w: self.blocks.write_many(w.cells))

    def undo(self, name):
        self.reg.change(Undo(name), lambda w: self.blocks.write_many(w.cells))

    def water(self):
        supports = S.structure_supports(self.reg, {tuple(q) for q in self.OUT})
        plan = W.build(spec(self.OUT), supports=supports)
        names = S.required_structures(self.reg, plan.extended_support_bases)
        self.land('river', plan.cells, meta={'requires_features': names} if names else {})

    def bridge(self):
        rows, owners = S.through_water(self.reg, STRUCTURE, {(3, 3): (12, PIER)})
        cells = {**self.PIER_COLUMN, **{(x, y, z): b for x, y, z, b in rows}}
        base = min(y for _, y, _ in cells)
        self.land(STRUCTURE, cells, modifies_by_column=owners,
                  meta={'kind': 'structure', 'supports': [[3, 3, base, PIER]]})

    def read(self, x=3):
        self.blocks.flush()
        return [self.blocks.read((x, y, 3)).split(':')[-1] for y in range(8, 14)]

    PIERED = ['mud', 'stone_bricks', 'stone_bricks', 'stone_bricks', 'stone_bricks', 'stone_bricks']

    def test_structure_then_water(self):
        self.bridge()
        self.water()
        self.assertEqual(self.read(), self.PIERED)
        self.assertEqual(self.read(4)[1:4], ['water'] * 3)
        self.water()
        self.assertEqual(self.read(), self.PIERED)
        with self.assertRaisesRegex(Refused, 'river'):
            self.undo(STRUCTURE)
        self.undo('river')
        self.undo(STRUCTURE)
        self.assertEqual(self.read(), ['air'] * 6)

    def test_water_then_structure_and_undo_restores_the_water(self):
        self.water()
        self.bridge()
        self.assertEqual(self.read()[1:], self.PIERED[1:])
        self.water()
        self.assertEqual(self.read()[1:], self.PIERED[1:])
        self.undo(STRUCTURE)  # a support that already reaches the bed leaves no dependency
        self.water()
        self.assertEqual(self.read(), ['mud', 'water', 'water', 'water', 'air', 'air'])

    def test_journal_refuses_the_same_water_owner_outside_the_support_column(self):
        self.water()
        support, deck = (3, 11, 3), (4, 11, 3)
        with self.assertRaises(Clash) as caught:
            self.land(STRUCTURE, {support: PIER, deck: PIER}, modifies_by_column={(3, 3): frozenset({'river'})})
        self.assertEqual(set(caught.exception.clashes), {deck})


if __name__ == '__main__':
    unittest.main()
