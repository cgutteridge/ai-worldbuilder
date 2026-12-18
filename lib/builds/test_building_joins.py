"""Synthetic building floor/door pins and their journal lifecycle (#614)."""
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import numpy as np

import building_joins as J
import feature_build as F
import feature_designer
import feature_spec
import station_feature
import station_plan
import structure_evidence
import structure_feature
from cell_journal import Undo
from crossing_feature import NotReady
from feature_build_fixtures import (
    _StoneWorld, _entrance_row, build_spec, valid_spec,
    start_lidar_fixture as setUpModule, stop_lidar_fixture as tearDownModule,
)
from journal_testkit import JournalWorld
from station_fixtures import GROUND_Y, candidate, ground


def pin(level=50, *, neighbour='station_0_0_1', kind='floor', building='99', columns=None):
    return {'neighbour': neighbour, 'building': building, 'kind': kind, 'level': level,
            'columns': columns if columns is not None else [[12, 22]]}


def save(root, spec):
    path = Path(root) / 'site' / 'builds' / (spec['name'] + '.json')
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(spec))
    return path


class PinContractTests(unittest.TestCase):
    def test_contract_checks_identity_kind_level_columns_and_conflicting_neighbours(self):
        for patch in ({'neighbour': ''}, {'building': ''}, {'kind': 'roof'}, {'level': True},
                      {'columns': []}, {'columns': [[1, True]]}, {'columns': [[1, 2, 3]]}):
            with self.subTest(patch=patch), self.assertRaises(ValueError):
                J.validate([{**pin(), **patch}])
        with self.assertRaisesRegex(ValueError, 'station_0_0_1 requires 50.*shops requires 51'):
            J.validate([pin(), pin(51, neighbour='shops')])
        with self.assertRaisesRegex(ValueError, 'recording feature'):
            J.validate([pin()], neighbour='wrong')

    def test_feature_spec_accepts_pins_and_build_alone_but_rejects_unknown_building(self):
        with tempfile.TemporaryDirectory() as root:
            spec = {**valid_spec(), 'join_pins': [pin(building='1')], 'build_alone': 'neighbour follows'}
            loaded = feature_spec.load_spec(save(root, spec))
            self.assertEqual(loaded['join_pins'], spec['join_pins'])
            for patch in ({'build_alone': ''}, {'join_pins': [pin(building='unknown')]}):
                with self.subTest(patch=patch), self.assertRaises(SystemExit):
                    feature_spec.load_spec(save(root, {**spec, **patch}))

    def test_unlanded_neighbour_waits_and_build_alone_preserves_the_level_constraint(self):
        with JournalWorld() as world:
            save(world.root, {'name': 'station_0_0_1', 'building_join_pins': [pin()]})
            spec = build_spec()
            spec['join_pins'] = J.recorded(spec, world.root, world.reg)
            with self.assertRaisesRegex(NotReady, 'station_0_0_1'):
                J.require_ready(spec, world.reg)
            spec['build_alone'] = 'platform follows'
            J.require_ready(spec, world.reg)
            spec['join_pins'][0]['level'] += 1
            with self.assertRaisesRegex(ValueError, 'difference -1'), redirect_stdout(io.StringIO()):
                F.build(spec, footprints={'A': {(x, z) for x in range(10, 16) for z in range(20, 25)}},
                        world=_StoneWorld())

    def test_undone_neighbour_suppresses_saved_journal_and_copied_pins(self):
        with JournalWorld() as world:
            spec = {**build_spec(), 'join_pins': [pin()]}
            save(world.root, {'name': 'station_0_0_1', 'building_join_pins': [pin()]})
            world.build('station_0_0_1', 'feature', {(1, 50, 1): 'minecraft:stone'},
                        meta={'building_join_pins': [pin()]})
            self.assertEqual(J.recorded(spec, world.root, world.reg), [pin()])
            J.require_ready(spec, world.reg)
            world.reg.change(Undo('station_0_0_1'), world.apply)
            self.assertEqual(J.recorded(spec, world.root, world.reg), [])
            J.require_ready(spec, world.reg)

    def test_designer_receives_pins_and_handback_cannot_silently_drop_them(self):
        spec = build_spec()
        brief = {**spec, 'join_pins': [pin()]}

        def designer(enriched):
            self.assertEqual(enriched['join_pins'], [pin()])
            self.assertIn('floor/sill block', enriched['join_instructions'])
            return spec

        result = feature_designer.design(brief, designer=designer)
        self.assertEqual(result['join_pins'], [pin()])
        self.assertNotIn('join_pins', spec)

    def test_landed_metadata_replaces_saved_levels_and_removed_pins(self):
        with JournalWorld() as world:
            spec = {**build_spec(), 'join_pins': [pin()]}
            save(world.root, {'name': 'station_0_0_1', 'building_join_pins': [pin()]})
            world.build('station_0_0_1', 'feature', {(1, 50, 1): 'minecraft:stone'},
                        meta={'building_join_pins': [pin(51)]})
            self.assertEqual(J.recorded(spec, world.root, world.reg), [pin(51)])
            world.reg.change(Undo('station_0_0_1'), world.apply)
            world.build('station_0_0_1', 'feature', {(1, 50, 1): 'minecraft:stone'},
                        meta={'building_join_pins': []})
            self.assertEqual(J.recorded(spec, world.root, world.reg), [])

    def test_undone_pin_does_not_conflict_with_another_neighbours_current_pin(self):
        with JournalWorld() as world:
            raw = {**build_spec(), 'join_pins': [pin(), pin(51, neighbour='shops')]}
            spec = feature_spec.load_spec(save(world.root, raw))
            world.build('station_0_0_1', 'feature', {(1, 50, 1): 'minecraft:stone'},
                        meta={'building_join_pins': [pin()]})
            world.reg.change(Undo('station_0_0_1'), world.apply)
            self.assertEqual(J.recorded(spec, world.root, world.reg), [pin(51, neighbour='shops')])


class BuildingPlanTests(unittest.TestCase):
    def setUp(self):
        self.cells = {(x, z) for x in range(10, 17) for z in range(20, 25)}

    def build(self, spec):
        with redirect_stdout(io.StringIO()):
            return F.build(spec, footprints={'A': self.cells}, world=_StoneWorld())

    def test_no_pins_and_empty_pins_have_identical_plans(self):
        expected = self.build(build_spec()).cells
        self.assertEqual(expected, self.build({**build_spec(), 'join_pins': []}).cells)
        self.assertEqual(expected, self.build({**build_spec(), 'join_pins': [pin()]}).cells)

    def test_station_platform_pin_refuses_floor_one_lower_before_apply(self):
        station = station_feature.load_spec_dict(candidate(bridge=False))
        doc = station_plan.plan_station(station, ground())
        (floor_pin,) = station_feature.building_pins(station, doc)
        self.assertEqual(floor_pin['level'], GROUND_Y + 1)
        cols = set(map(tuple, floor_pin['columns']))
        spec = {**build_spec(floor_y=GROUND_Y), 'ways': {'21': 'A'}, 'join_pins': [floor_pin]}
        grid = {'A': {'x0': 90, 'z0': -25, 'ground_y': np.full((30, 35), GROUND_Y)}}
        with mock.patch.object(F, 'apply') as apply, redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(ValueError, 'station_0_0_1 pins 31.*difference -1'):
                F.build(spec, footprints={'A': cols}, zone_data=grid, world=_StoneWorld())
            apply.assert_not_called()

    def test_floor_pin_checks_after_group_level_equalisation(self):
        spec = build_spec()
        spec.update(ways={'99': 'A', '100': 'B'}, storeys={'A': 2, 'B': 2},
                    roofs={'A': spec['roofs']['A'], 'B': spec['roofs']['A']},
                    groups=[{'nos': ['A', 'B'], 'front': 'S', 'mode': 'group'}],
                    join_pins=[pin(51, building='100', columns=[[22, 22]])])
        other = {(x + 10, z) for x, z in self.cells}
        with mock.patch.object(F.Build, 'floor_y', side_effect=lambda f: 50 if f.no == 'A' else 51), \
                redirect_stdout(io.StringIO()), self.assertRaisesRegex(ValueError, 'difference -1'):
            F.build(spec, footprints={'A': self.cells, 'B': other}, world=_StoneWorld())

    def test_door_pin_checks_the_placed_sill_and_requires_a_door_at_that_column(self):
        spec = build_spec()
        spec['facade_plan'] = {'A': {'faces': {}, 'entrances': [_entrance_row(at=[13, 24])]}}
        door_pin = pin(49, kind='door', neighbour='footbridge', columns=[[13, 24]])
        good = {**spec, 'join_pins': [door_pin]}
        plan = self.build(good)
        self.assertIn('half=lower', plan.cells[13, 50, 24])
        with self.assertRaisesRegex(ValueError, 'footbridge pins 50.*difference -1'):
            self.build({**spec, 'join_pins': [{**door_pin, 'level': 50}]})
        with self.assertRaisesRegex(ValueError, 'missing door'):
            self.build({**spec, 'join_pins': [{**door_pin, 'columns': [[15, 24]]}]})

    def test_run_waits_before_apply_and_build_alone_still_refuses_mismatched_floor(self):
        with JournalWorld() as world:
            save(world.root, {'name': 'station_0_0_1', 'building_join_pins': [pin(51)]})
            spec = build_spec()
            path = save(world.root, spec)
            with mock.patch.object(F, 'apply') as apply:
                with self.assertRaises(NotReady):
                    F.run(path, footprints={'A': self.cells}, world=_StoneWorld())
                save(world.root, {**spec, 'build_alone': 'test ordering'})
                with self.assertRaisesRegex(ValueError, 'difference -1'), redirect_stdout(io.StringIO()):
                    F.run(path, footprints={'A': self.cells}, world=_StoneWorld())
                apply.assert_not_called()


class PinProducerTests(unittest.TestCase):
    def test_station_saved_spec_metadata_and_building_split_emit_the_same_floor_pin(self):
        station = station_feature.load_spec_dict(candidate(bridge=False))
        doc = station_feature.plan(station, ground())
        expected = station_feature.building_pins(station, doc)
        self.assertEqual(station_feature.metadata(station, doc)['building_join_pins'], expected)
        rest, outgoing = station_feature.split_member(station, 'building-21', ground())
        self.assertEqual(rest['building_join_pins'], expected)
        self.assertEqual({k: outgoing[k] for k in expected[0]}, expected[0])
        with tempfile.TemporaryDirectory() as root:
            path = station_feature.write_candidate_spec(candidate(bridge=False), root, ground())
            self.assertEqual(json.loads(path.read_text())['building_join_pins'], expected)

    def test_old_station_floor_joins_and_split_rows_adapt_using_saved_building_columns(self):
        station = station_feature.load_spec_dict(candidate(bridge=False))
        doc = station_feature.plan(station, ground())
        expected = station_feature.building_pins(station, doc)
        building = {**build_spec(), 'ways': {'21': 'A'}}
        with JournalWorld() as world:
            old_split, _ = station_feature.split_member(station, 'building-21', ground())
            old_split.pop('building_join_pins')
            save(world.root, old_split)
            self.assertEqual(J.recorded(building, world.root, world.reg), expected)
            save(world.root, station)
            world.build(station['name'], 'feature', {(1, 30, 1): 'minecraft:stone'},
                        meta={'kind': 'station', 'joins': doc['joins']})
            self.assertEqual(J.recorded(building, world.root, world.reg), expected)

    def test_footbridge_landing_emits_door_pin_at_the_declared_building_column(self):
        ways = [{'osm_id': '1', 'tags': {'highway': 'footway', 'bridge': 'yes', 'layer': '1'},
                 'points': [(13, 34), (13, 25)]}]
        (member,) = structure_evidence.build_structures(ways)
        spec = structure_feature.load_spec_dict({
            'kind': 'structure', 'name': 'structure_0_0_1', 'cell': [0, 0], 'n': 1,
            'members': [{'structure': structure_evidence.to_dict(member),
                         'params': {'start_level': 49, 'end_level': 49}}],
            'building_landings': [{'member': member.id, 'end': 1, 'building': '99', 'columns': [[13, 24]]}],
            'evidence': {},
        })
        for end in (True, 0.0, 2, None):
            malformed = {**spec, 'building_landings': [{**spec['building_landings'][0], 'end': end}]}
            with self.subTest(end=end), self.assertRaisesRegex(ValueError, 'end must be 0 or 1'):
                structure_feature.load_spec_dict(malformed)
        doc = structure_feature.plan_complex(spec, ground(y=49))
        self.assertEqual(doc['failures'], [])
        expected = pin(49, neighbour=spec['name'], kind='door', columns=[[13, 24]])
        self.assertEqual(structure_feature.metadata(spec, doc)['building_join_pins'], [expected])
        with JournalWorld() as world:
            path = structure_feature.write_candidate_spec(spec, world.root, ground=ground(y=49))
            self.assertEqual(json.loads(path.read_text())['building_join_pins'], [expected])
            incoming = J.recorded(build_spec(), world.root, world.reg)
            self.assertEqual(incoming, [expected])
            building = {**build_spec(), 'join_pins': incoming,
                        'facade_plan': {'A': {'faces': {}, 'entrances': [_entrance_row(at=[13, 24])]}}}
            with redirect_stdout(io.StringIO()):
                plan = F.build(building, footprints={'A': {(x, z) for x in range(10, 17)
                                                         for z in range(20, 25)}}, world=_StoneWorld())
            self.assertIn('half=lower', plan.cells[13, 50, 24])


if __name__ == '__main__':
    unittest.main()
