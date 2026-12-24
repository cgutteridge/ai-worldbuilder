"""Synthetic typology specs: a terrace, a semi, a shop parade, and a refusal.

Each decided spec is loaded and planned by the builder it names. No world data.
"""
from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

import numpy as np

import feature_build as F
import feature_spec as FS
import house_build as H
import land_use
import typology_spec as T
from roof_material import family_variants


STREET = [[(-20.0, 30.0), (80.0, 30.0)]]
PROFILE = {
    'name': 'Fixture',
    'classes': {
        'residential': {'palette': ['bricks'], 'roofs': ['gable'], 'storeys': {'min': 1, 'max': 3}},
        'commercial': {'palette': ['bricks'], 'roofs': ['flat'], 'storeys': {'min': 1, 'max': 4}},
    },
}
PINNED = {
    'name': 'Pinned',
    'classes': {
        'residential': {'palette': ['bricks'], 'roofs': ['gable'], 'storeys': {'min': 2, 'max': 2}},
        'commercial': {'palette': ['bricks'], 'roofs': ['flat'], 'storeys': {'min': 2, 'max': 2}},
    },
}


def rect(x0, z0, width, depth):
    """Filled rectangle of block columns."""
    return {(x, z) for x in range(x0, x0 + width) for z in range(z0, z0 + depth)}


def building(way, cells, tags, lidar=8.0, profile=PROFILE):
    """One synthetic footprint with the tags and lidar the rules read.

    Pass ``profile=None`` for a cell with no district profile.
    """
    return {
        'way_id': str(way),
        'cells': cells,
        'tags': tags,
        'lidar_m': lidar,
        'profile': profile,
    }


def outlined(way, x0, width, tag='house', z0=0.0, depth=8.0, profile=PROFILE):
    """A house with the mapped outline it was rasterised from (block-centre columns)."""
    x1, z1 = x0 + width, z0 + depth
    ring = [(x0, z0), (x1, z0), (x1, z1), (x0, z1), (x0, z0)]
    cells = {(x, z) for x in range(int(x0) - 1, int(x1) + 2) for z in range(int(z0) - 1, int(z1) + 2)
             if x0 <= x + 0.5 < x1 and z0 <= z + 0.5 < z1}
    row = building(way, cells, {'building': tag, 'building:levels': '2'}, profile=profile)
    row['outline'] = [ring]
    return row


def house_row(tag, count, levels='2', lidar=8.0, profile=PROFILE):
    """Houses side by side, sharing the short wall, street to the south."""
    return [building(
        i + 1, rect(i * 5, 0, 5, 8),
        {'building': tag, 'building:levels': levels}, lidar=lidar, profile=profile,
    ) for i in range(count)]


class MixedTagRunTest(unittest.TestCase):
    def test_mixed_run_still_splits_at_the_twenty_building_cap(self):
        rows = [building(i + 1, rect(i * 5, 0, 5, 8),
                         {'building': 'retail' if i % 2 else 'commercial', 'building:levels': '2'})
                for i in range(21)]
        report = T.generate(rows, STREET)
        self.assertEqual(report['needs_designer'], [])
        sizes = [len(item['spec']['ways']) for item in report['specs']]
        self.assertEqual(sum(sizes), 21)
        self.assertGreater(len(sizes), 1)
        self.assertLessEqual(max(sizes), 20)

    def test_attached_generic_buildings_join_the_shop_but_civic_neighbours_stay_out(self):
        rows = [building(1, rect(0, 0, 5, 8), {'building': 'retail', 'building:levels': '2'}),
                building(2, rect(5, 0, 5, 8), {'building': 'yes', 'building:levels': '3'}),
                building(3, rect(10, 0, 5, 8), {'building': 'yes', 'amenity': 'bank', 'building:levels': '2'}),
                building(4, rect(15, 0, 5, 8), {'building': 'school', 'building:levels': '2'})]
        report = T.generate(rows, STREET)
        run = next(item['spec'] for item in report['specs'] if '1' in item['spec']['ways'])
        self.assertEqual(set(run['ways']), {'1', '2', '3'})
        self.assertEqual(run['storeys'][run['ways']['2']], 3)
        self.assertEqual(T.generate([rows[1]], STREET)['specs'], [])


class PhotoFrontTest(unittest.TestCase):
    def test_own_photo_fronts_override_the_run_vote_and_survive_replanning(self):
        rows = [building(i, rect(i * 5, 0, 5, 8), {'building': 'retail', 'building:levels': '2'})
                for i in (1, 2)]
        def reader(row, _streets):
            face = 'N' if row['way_id'] == '1' else 'W'
            return {'way_id': row['way_id'], 'status': 'read', 'fields': {}, 'unsure': [], 'asks': [],
                    'patch': {'evidence_reads': {'street_photos': ['photo-' + face],
                              'front_street': {'face': face, 'evidence_ids': ['photo-' + face]}}}}
        for plans in (None, {'1': 'existing', '2': 'existing'}):
            spec = T.generate(rows, STREET, reader=reader, plans=plans)['specs'][0]['spec']
            fronts = {label: group['front'] for group in spec['groups'] for label in group['nos']}
            self.assertEqual(fronts[spec['ways']['1']], 'N')
            self.assertEqual(fronts[spec['ways']['2']], 'W')


class _Lidar:
    """Flat DTM so a feature plan can read a floor without a lidar cache."""

    def missing(self, *_args):
        return []

    def sample(self, _product, east, _north, geocraft=True):
        return np.full(np.asarray(east).shape, 38.0)


class _StoneWorld:
    """Solid stone through y=49, air above."""

    def block(self, x, y, z):
        return 'minecraft:stone' if y <= 49 else 'minecraft:air'


_lidar = mock.patch('lidar_provider.tile_client', return_value=_Lidar())


def setUpModule():
    _lidar.start()


def tearDownModule():
    _lidar.stop()


def terrace_ordered(count, family='brick', form='gable'):
    """Synthetic left-to-right terrace rows for ``_terrace_spec`` (labels a, b, …)."""
    families = [family] * count if isinstance(family, str) else list(family)
    forms = [form] * count if isinstance(form, str) else list(form)
    rows = []
    for i in range(count):
        rows.append({
            'label': chr(ord('a') + i),
            'way_id': str(i + 1),
            'cells': rect(i * 5, 0, 5, 8),
            'family': families[i],
            'form': forms[i],
            'cls': 'residential',
        })
    return rows


class DetachedHouseTest(unittest.TestCase):
    """Houses make a row only where their outlines share a wall, not where their columns meet (#706)."""

    def sizes(self, rows):
        report = T.generate(rows, STREET)
        self.assertEqual(report['needs_designer'], [])
        return sorted(len(item['spec']['ways']) for item in report['specs'])

    def test_houses_with_narrow_gaps_stay_detached(self):
        rows = [outlined(i + 1, i * 7.0, 6.6) for i in range(4)]
        self.assertEqual(self.sizes(rows), [1, 1, 1, 1])
        self.assertTrue(all(item['spec']['name'].startswith('typology_detached_')
                            for item in T.generate(rows, STREET)['specs']))

    def test_houses_sharing_a_wall_are_still_one_terrace(self):
        self.assertEqual(self.sizes([outlined(i + 1, i * 7.0, 7.0) for i in range(4)]), [4])

    def test_a_shared_wall_of_unequal_depths_needs_no_shared_corner(self):
        rows = [outlined(1, 0.0, 6.0, depth=10.0), outlined(2, 6.0, 6.0, z0=2.0, depth=6.0)]
        self.assertEqual(self.sizes(rows), [2])

    def test_semi_detached_pairs_with_side_passages_stay_pairs(self):
        rows = [outlined(i + 1, x, 6.0, tag='semidetached_house')
                for i, x in enumerate((0.0, 6.0, 12.6, 18.6))]
        self.assertEqual(self.sizes(rows), [2, 2])

    def test_corner_touching_and_nearly_touching_walls_are_not_shared(self):
        corner = [outlined(1, 0.0, 6.0), outlined(2, 6.0, 6.0, z0=8.0)]
        self.assertEqual(self.sizes(corner), [1, 1])
        for gap in (0.25, 0.3):  # past the slack allowed for mapping
            self.assertEqual(self.sizes([outlined(1, 0.0, 6.0), outlined(2, 6.0 + gap, 6.0)]), [1, 1], gap)

    def test_walls_touching_at_one_corner_and_opening_past_the_slack_are_not_shared(self):
        skewed = outlined(2, 6.0, 6.0)
        skewed['outline'] = [[(6.0, 0.0), (12.0, 0.0), (12.0, 8.0), (6.21, 8.0), (6.0, 0.0)]]
        self.assertEqual(self.sizes([outlined(1, 0.0, 6.0), skewed]), [1, 1])

    def test_mapping_slack_up_to_a_quarter_block_still_shares_the_wall(self):
        for slack in (0.15, 0.2, -0.2, -0.3):
            pair = [outlined(1, 0.0, 6.0), outlined(2, 6.0 + slack, 6.0)]
            self.assertEqual(self.sizes(pair), [2], slack)
        for slack in (0.15, -0.25):
            stepped = [outlined(1, 0.0, 6.0, depth=10.0),
                       outlined(2, 6.0 + slack, 6.0, z0=2.0, depth=6.0)]
            self.assertEqual(self.sizes(stepped), [2], slack)

    def test_a_tagged_terrace_with_mapping_slack_is_not_sent_to_a_designer(self):
        rows = [outlined(i + 1, i * 6.15, 6.0, tag='terrace') for i in range(3)]
        self.assertEqual(self.sizes(rows), [3])

    def test_an_undecided_house_across_a_gap_holds_nothing_back(self):
        other = outlined(2, 7.0, 6.6)
        other['tags']['building:levels'] = '3'
        report = T.generate([outlined(1, 0.0, 6.6), other], STREET)
        self.assertEqual([row['way_id'] for row in report['needs_designer']], ['2'])
        self.assertEqual(len(report['specs']), 1)

    def test_loading_a_box_does_not_pull_in_a_detached_neighbour(self):
        rows = [outlined(1, 0.0, 6.6), outlined(2, 7.0, 6.6), outlined(3, 13.6, 6.0)]
        index = mock.Mock()
        index.buildings = [(row['outline'], {'osm_way_id': row['way_id'], **row['tags']}) for row in rows]
        index.cells.return_value = {cell: i for i, row in enumerate(rows) for cell in row['cells']}
        index.streets = [('High Street', 'residential', [(-20, 30), (80, 30)])]
        buildings, streets = T.load_buildings(
            index, bbox=(0, 0, 5, 7), lidar=lambda _cells: 8.0, profile_at=lambda _cell: PROFILE)
        self.assertEqual([row['way_id'] for row in buildings], ['1'])
        buildings, streets = T.load_buildings(
            index, way_ids=['2', '3'], lidar=lambda _cells: 8.0, profile_at=lambda _cell: PROFILE)
        self.assertEqual({row['way_id'] for row in buildings}, {'2', '3'})
        self.assertEqual([len(item['spec']['ways']) for item in T.generate(buildings, streets)['specs']], [2])

    def test_explicit_footprint_rings_follow_the_same_rule(self):
        table = {f'r{i}': {'label': 'a', 'rings': outlined(i, i * 7.0, 6.6)['outline']} for i in range(2)}
        buildings, _streets = T.load_buildings(
            None, footprints=table, lidar=lambda _cells: 8.0, profile_at=lambda _cell: PINNED)
        report = T.generate(buildings, STREET)
        self.assertEqual(len(report['specs']), 2)


class LargeCommercialTest(unittest.TestCase):
    """The terrace-house body is for house-sized buildings; a larger commercial unit stays a shell (#706)."""

    def unit(self, width, depth, tags):
        cells = rect(0, 0, width, depth)
        row = building('1', cells, tags, profile=None)
        row['rises'] = {(x, z): 4.0 + 0.5 * min(z, depth - 1 - z) for x, z in cells}
        return row

    def test_a_large_shop_is_not_drafted_as_a_house(self):
        for tags in ({'building': 'yes', 'shop': 'wholesale'}, {'building': 'retail'},
                     {'building': 'commercial'}):
            report = T.generate([self.unit(40, 32, tags)], [[(-20.0, 45.0), (80.0, 45.0)]])
            self.assertEqual(report['needs_designer'], [], tags)
            item = report['specs'][0]
            self.assertEqual(item['builder'], 'feature_build', tags)
            self.assertEqual(item['spec']['roofs']['a']['kind'], 'flat', tags)
            self.assertNotIn('body', item['spec'])
            self.assertNotIn('Terrace-house body', item['spec']['notes'])

    def test_a_house_sized_shop_keeps_the_terrace_body(self):
        report = T.generate([self.unit(7, 18, {'building': 'retail'})], STREET)
        self.assertEqual([item['builder'] for item in report['specs']], ['house_build'])


class TypologySpecs(unittest.TestCase):
    """The three shapes the ticket names, plus a building the rules will not guess."""

    def test_terrace_row_uses_one_group_roof_and_party_wall_chimneys(self):
        for tag in ('house', 'terrace'):
            with self.subTest(tag=tag):
                houses = house_row(tag, 3, profile=None)
                report = T.generate(houses, STREET)
                self.assertEqual(report['needs_designer'], [])
                item = report['specs'][0]
                spec = item['spec']
                self.assertEqual(item['builder'], 'house_build')
                self.assertEqual(set(spec['ways']), {'1', '2', '3'})
                self.assertEqual(spec['groups'], [
                    {'nos': ['a', 'b', 'c'], 'mode': 'group', 'front': 'S'},
                ])
                self.assertEqual(set(spec['roofs'].values()), {spec['roofs']['a']})
                self.assertEqual(
                    spec['roof_pitch'],
                    {'a': T.PITCHED_RISE, 'b': T.PITCHED_RISE, 'c': T.PITCHED_RISE},
                )
                self.assertGreater(T.PITCHED_RISE, 0.5)
                self.assertEqual(spec['chimneys'], {
                    'a': 'party_walls', 'b': 'party_walls', 'c': 'party_walls',
                })
                walls = H.footprint_party_walls([row['cells'] for row in houses])
                self.assertEqual(len(walls), 2)
                plan = plan_house(spec, {row['way_id']: row['cells'] for row in houses})
                self.assertTrue(any('_stairs[' in state for state in plan.cells.values()))
                pots = {(x, z) for (x, _y, z), state in plan.cells.items() if 'flower_pot' in state}
                self.assertEqual(len(pots), 2)
                self.assertTrue(pots <= party_wall_columns(walls))
                self.assertTrue(report['terrace_summary'])

    def test_long_terrace_keeps_one_family_and_stacks_every_party_wall(self):
        houses = house_row('house', 20, profile=None)
        report = T.generate(houses, STREET)
        self.assertEqual(report['needs_designer'], [])
        self.assertEqual(len(report['specs']), 1)
        spec = report['specs'][0]['spec']
        self.assertEqual(spec['groups'], [{
            'nos': [chr(ord('a') + i) for i in range(20)],
            'mode': 'group',
            'front': 'S',
        }])
        self.assertEqual(set(spec['roofs'].values()), {spec['roofs']['a']})
        self.assertTrue(land_use.terrace_roof_families('residential'))
        walls = H.footprint_party_walls([row['cells'] for row in houses])
        self.assertEqual(len(walls), 19)
        plan = plan_house(spec, {row['way_id']: row['cells'] for row in houses})
        pots = {(x, z) for (x, _y, z), state in plan.cells.items() if 'flower_pot' in state}
        self.assertEqual(len(pots), 19)
        self.assertTrue(pots <= party_wall_columns(walls))

    def test_rotated_terrace_row_keeps_the_recipe(self):
        houses = [
            building(
                i + 1, rect(0, i * 5, 8, 5),
                {'building': 'house', 'building:levels': '2'},
                profile=None,
            )
            for i in range(20)
        ]
        street = [[(20.0, -10.0), (20.0, 120.0)]]
        report = T.generate(houses, street)
        self.assertEqual(report['needs_designer'], [])
        spec = report['specs'][0]['spec']
        self.assertEqual(spec['groups'][0]['mode'], 'group')
        self.assertEqual(len(spec['groups'][0]['nos']), 20)
        self.assertIn(spec['groups'][0]['front'], 'NSEW')
        walls = H.footprint_party_walls([row['cells'] for row in houses])
        self.assertEqual(len(walls), 19)
        plan = plan_house(spec, {row['way_id']: row['cells'] for row in houses})
        pots = {(x, z) for (x, _y, z), state in plan.cells.items() if 'flower_pot' in state}
        self.assertEqual(len(pots), 19)
        self.assertTrue(pots <= party_wall_columns(walls))

    def test_district_profile_keeps_one_roof_family_on_a_terrace(self):
        houses = house_row('house', 4)
        for row in houses:
            row['profile'] = {
                'name': 'Fixture',
                'classes': {
                    'residential': {
                        'palette': ['bricks'], 'roofs': ['gable'], 'storeys': {'min': 2, 'max': 2},
                    },
                },
            }
        report = T.generate(houses, STREET)
        spec = report['specs'][0]['spec']
        self.assertEqual(set(spec['roofs'].values()), {'brick'})
        self.assertEqual(spec['groups'][0]['mode'], 'group')

    def test_terrace_family_change_keeps_one_ridge_and_each_house_its_tile(self):
        """#562: tile material never breaks a ridge; the stack still stands on every party wall."""
        families = ['brick', 'brick', 'deepslate_brick', 'deepslate_brick']
        ordered = terrace_ordered(4, family=families)
        ways = {row['way_id']: row['label'] for row in ordered}
        labels = [row['label'] for row in ordered]
        spec, summary = T._terrace_spec(
            't', 'n', ordered, ways, labels, 'S', T.PITCHED_RISE, floor_y=lambda _row: 40)
        self.assertEqual(spec['groups'], [{'nos': ['a', 'b', 'c', 'd'], 'mode': 'group', 'front': 'S'}])
        self.assertEqual(spec['roofs'], dict(zip(labels, families)))
        self.assertEqual(set(spec['chimneys'].values()), {'party_walls'})
        self.assertEqual(len(summary), 1)

    def test_two_tiles_on_one_ridge_change_only_the_roof_blocks(self):
        """A mixed-family group has the same roof heights and shapes as a single-family one."""
        ordered = terrace_ordered(4)
        ways = {row['way_id']: row['label'] for row in ordered}
        labels = [row['label'] for row in ordered]
        footprints = {row['way_id']: row['cells'] for row in ordered}

        def plan_with(families):
            rows = terrace_ordered(4, family=families)
            spec, _ = T._terrace_spec('t', 'n', rows, ways, labels, 'S', T.PITCHED_RISE, floor_y=lambda _row: 40)
            return plan_house(spec, footprints), spec

        plain, plain_spec = plan_with('brick')
        mixed, mixed_spec = plan_with(['brick', 'brick', 'deepslate_brick', 'deepslate_brick'])
        self.assertEqual(len(mixed_spec['groups']), 1)

        def roof_cells(plan, family):
            blocks = set(family_variants(family).values())
            return {pos for pos, state in plan.cells.items()
                    if pos[1] > 46 and state.split('[')[0].removeprefix('minecraft:') in blocks}

        # the same cells carry roof blocks; only the family differs
        brick = roof_cells(plain, 'brick')
        self.assertTrue(brick)
        self.assertEqual(roof_cells(mixed, 'brick') | roof_cells(mixed, 'deepslate_brick'), brick)
        split_x = 10   # houses a, b span x 0-9, c, d span x 10-19
        def stairs(plan, family):
            # stairs belong to the roof alone (chimney stacks are full blocks and slabs)
            name = family_variants(family)['stairs']
            return {pos for pos, state in plan.cells.items()
                    if pos[1] > 46 and state.split('[')[0].removeprefix('minecraft:') == name}
        self.assertTrue(stairs(mixed, 'brick'))
        self.assertTrue(all(x < split_x for x, _y, _z in stairs(mixed, 'brick')))
        self.assertTrue(stairs(mixed, 'deepslate_brick'))
        self.assertTrue(all(x >= split_x for x, _y, _z in stairs(mixed, 'deepslate_brick')))
        deep = roof_cells(mixed, 'deepslate_brick')
        self.assertTrue(deep)
        self.assertTrue(all(x >= split_x for x, _y, _z in deep))
        # the front and back eave rows change tile at the same x as the wall behind them (no one-block shift)
        eave_z = min(z for _x, _y, z in roof_cells(mixed, 'deepslate_brick'))
        eave_deep = {x for x, _y, z in roof_cells(mixed, 'deepslate_brick') if z == eave_z}
        eave_brick = {x for x, _y, z in roof_cells(mixed, 'brick') if z == eave_z}
        self.assertEqual(min(eave_deep), split_x)
        self.assertEqual(max(eave_brick), split_x - 1)
        # one continuous ridge: the highest roof layer is the same height at both ends
        top = max(y for _x, y, _z in brick)
        self.assertTrue(any(y == top and x < split_x for x, y, _z in brick))
        self.assertTrue(any(y == top and x >= split_x for x, y, _z in brick))

    def test_terrace_pitch_change_splits_groups(self):
        ordered = terrace_ordered(3, form=['gable', 'gable', 'flat'])
        ways = {row['way_id']: row['label'] for row in ordered}
        labels = [row['label'] for row in ordered]
        spec, _summary = T._terrace_spec(
            't', 'n', ordered, ways, labels, 'S', T.PITCHED_RISE, floor_y=lambda _row: 40)
        self.assertEqual(spec['groups'], [
            {'nos': ['a', 'b'], 'mode': 'group', 'front': 'S'},
            {'nos': ['c'], 'mode': 'group', 'front': 'S'},
        ])
        self.assertEqual(spec['roof_pitch']['a'], T.PITCHED_RISE)
        self.assertEqual(spec['roof_pitch']['c'], T.FLAT_RISE)
        self.assertEqual(spec['chimneys']['c'], 'none')

    def test_terrace_burial_over_limit_splits_groups(self):
        ordered = terrace_ordered(3)
        ways = {row['way_id']: row['label'] for row in ordered}
        labels = [row['label'] for row in ordered]
        floors = {'a': 40, 'b': 41, 'c': 40 + T.TERRACE_FLOOR_SPREAD_MAX + 1}

        def floor_y(row):
            return floors[row['label']]

        spec, summary = T._terrace_spec(
            't', 'n', ordered, ways, labels, 'S', T.PITCHED_RISE, floor_y=floor_y)
        self.assertEqual(spec['groups'], [
            {'nos': ['a', 'b'], 'mode': 'group', 'front': 'S'},
            {'nos': ['c'], 'mode': 'group', 'front': 'S'},
        ])
        self.assertIn('spread 1', summary[0])
        self.assertEqual(spec['chimneys']['c'], 'none')

    def test_terrace_floor_unknown_does_not_split_on_floor(self):
        ordered = terrace_ordered(3)
        ways = {row['way_id']: row['label'] for row in ordered}
        labels = [row['label'] for row in ordered]

        def floor_y(_row):
            raise SystemExit('missing')

        spec, summary = T._terrace_spec(
            't', 'n', ordered, ways, labels, 'S', T.PITCHED_RISE, floor_y=floor_y)
        self.assertEqual(spec['groups'], [
            {'nos': ['a', 'b', 'c'], 'mode': 'group', 'front': 'S'},
        ])
        self.assertEqual(summary, ['terrace group 1: 3 houses, floor spread unknown'])

    def test_semi_detached_pair_keeps_separate_roofs(self):
        for tag in ('house', 'semidetached_house'):
            with self.subTest(tag=tag):
                report = T.generate(house_row(tag, 2), STREET)
                self.assertEqual(report['needs_designer'], [])
                spec = report['specs'][0]['spec']
                self.assertEqual(report['specs'][0]['builder'], 'house_build')
                self.assertEqual(spec['groups'][0]['mode'], 'each')
                self.assertEqual(spec['groups'][0]['front'], 'S')
                self.assertEqual(len(spec['ways']), 2)
                self.assertIn('semi-detached', spec['notes'])
                self.assertNotIn('chimneys', spec)
                plan = plan_house(spec, {row['way_id']: row['cells'] for row in house_row(tag, 2)})
                self.assertTrue(plan.cells)
                self.assertFalse(any('flower_pot' in state for state in plan.cells.values()))

    def test_detached_house_is_its_own_spec(self):
        report = T.generate(house_row('detached', 1), STREET)
        self.assertEqual(report['needs_designer'], [])
        spec = report['specs'][0]['spec']
        self.assertEqual(spec['groups'], [{'nos': ['a'], 'mode': 'each', 'front': 'S'}])
        self.assertEqual(set(spec['ways']), {'1'})
        self.assertNotIn('chimneys', spec)
        plan = plan_house(spec, {'1': rect(0, 0, 5, 8)})
        self.assertTrue(plan.cells)
        self.assertFalse(any('flower_pot' in state for state in plan.cells.values()))

    def test_shop_parade_is_a_feature_spec_with_flats(self):
        shops = [building(
            i + 1, rect(i * 6, 0, 6, 7),
            {'building': 'retail', 'building:levels': '3'}, lidar=9.0,
        ) for i in range(3)]
        report = T.generate(shops, STREET)
        self.assertEqual(report['needs_designer'], [])
        item = report['specs'][0]
        spec = item['spec']
        self.assertEqual(item['builder'], 'feature_build')
        self.assertEqual(spec['storeys'], {'a': 3, 'b': 3, 'c': 3})
        self.assertEqual(spec['roofs']['a'], {'kind': 'flat', 'material': 'brick'})
        self.assertEqual(spec['wall'], 'bricks')
        self.assertEqual(spec['groups'][0]['mode'], 'each')
        self.assertIn('shop with flats above', spec['notes'])
        # Multi-way row keeps the typology_* filename; a single way uses the registry map ref (#501).
        self.assertEqual(spec['name'], 'w1')
        loaded = FS.load_spec(write_spec(spec))
        footprints = {spec['ways'][row['way_id']]: row['cells'] for row in shops}
        with redirect_stdout(io.StringIO()):
            plan = F.build(loaded, footprints=footprints, world=_StoneWorld())
        self.assertTrue(any('slab' in state for state in plan.cells.values()))

    def test_single_commercial_spec_is_named_by_the_registry_map_ref(self):
        """#501: typology_spec --write names one commercial way ``w<id>``, not typology_commercial_<id>."""
        shop = building(176491783, rect(0, 0, 8, 10),
                        {'building': 'retail', 'building:levels': '2', 'name': 'The Drummond Arms'},
                        lidar=7.0)
        report = T.generate([shop], STREET)
        self.assertEqual(report['needs_designer'], [])
        item = report['specs'][0]
        self.assertEqual(item['builder'], 'feature_build')
        self.assertEqual(item['spec']['name'], 'w176491783')
        self.assertEqual(item['spec']['ways'], {'176491783': 'a'})
        with tempfile.TemporaryDirectory() as tmp:
            wrote = T.write_specs(report, Path(tmp))
            self.assertEqual(wrote, [str(Path(tmp) / 'w176491783.json')])
            self.assertTrue((Path(tmp) / 'w176491783.json').is_file())

    def parade(self, tags, count=3):
        """Shops side by side on STREET (front S), as ``generate`` gets them."""
        return [building(i + 1, rect(i * 6, 0, 6, 7), dict(tags), lidar=9.0)
                for i in range(count)]

    def plan_parade(self, shops, spec):
        loaded = FS.load_spec(write_spec(spec))
        footprints = {spec['ways'][row['way_id']]: row['cells'] for row in shops}
        out = io.StringIO()
        with redirect_stdout(out):
            plan = F.Build(
                loaded, footprints=footprints, world=_StoneWorld(),
                building_tags={spec['ways'][row['way_id']]: row['tags'] for row in shops},
                streets=[('residential', STREET[0], {})]).build()
        return plan, out.getvalue()

    def test_class_recipe_gives_an_undressed_commercial_building_its_glazing_and_entrance(self):
        shops = self.parade({'building': 'office', 'building:levels': '3'})
        report = T.generate(shops, STREET)
        self.assertEqual(report['needs_designer'], [])
        spec = report['specs'][0]['spec']
        self.assertNotIn('fascia_rows', spec['signs']['a'], 'office facade generation keeps its own path')
        front = spec['groups'][0]['front']
        self.assertEqual(front, 'S')
        plan = spec['facade_plan']['a']
        self.assertEqual(sorted(plan['faces']), ['E', 'N', 'S', 'W'])
        self.assertEqual(plan['faces']['S']['glazing'], [
            {'storey': 1, 'glazed_h': 3, 'pier': 1},
            {'storey': 2, 'glazed_h': 2, 'pier': 3},
            {'storey': 3, 'glazed_h': 2, 'pier': 3}])
        self.assertEqual(plan['faces']['N']['glazing'], [
            {'storey': n, 'glazed_h': 2, 'pier': 3} for n in (1, 2, 3)])
        [door] = plan['entrances']
        self.assertEqual((door['face'], door['leaves'], door['block']), ('S', 1, 'oak_door'))
        self.assertEqual(door['awning_like'], {'kind': 'awning', 'depth': 1})
        self.assertEqual(spec['signs']['a'], {'wood': 'dark_oak', 'text_colour': 'white'})
        built, text = self.plan_parade(shops, spec)       # validates in feature_build and dry-runs
        states = ' '.join(built.cells.values())
        self.assertIn('oak_door', states)
        self.assertIn('glass', states)
        self.assertIn('cover awning depth 1', text)

    def test_one_storey_building_takes_only_the_ground_row(self):
        report = T.generate(self.parade({'building': 'office', 'building:levels': '1'}, 1), STREET)
        rows = report['specs'][0]['spec']['facade_plan']['a']['faces']['S']['glazing']
        self.assertEqual(rows, [{'storey': 1, 'glazed_h': 3, 'pier': 1}])

    def test_a_building_the_street_face_recipe_dresses_keeps_its_shopfront_and_takes_the_sign_palette(self):
        # an evidenced face switches the builder's glass, door, fascia, sign and awning off, so none is emitted
        shops = self.parade({'building': 'retail', 'building:levels': '3', 'name': 'Corner Shop'})
        spec = T.generate(shops, STREET)['specs'][0]['spec']
        self.assertNotIn('facade_plan', spec)
        self.assertEqual(set(spec['signs']), {'a', 'b', 'c'})
        built, text = self.plan_parade(shops, spec)
        self.assertIn('street face shop', text)
        # #470: shop fronts carry no wall sign or trapdoor awning, so the palette is only carried in the spec.
        self.assertFalse(any('_wall_sign' in state or 'trapdoor' in state for state in built.cells.values()))

    def test_an_evidenced_face_switches_the_street_face_off_which_is_why_dressed_shops_get_none(self):
        shops = self.parade({'building': 'retail', 'building:levels': '3', 'name': 'Corner Shop'}, 1)
        spec = T.generate(shops, STREET)['specs'][0]['spec']
        spec['facade_plan'] = {'a': T._facade_plan(land_use.facade_recipe('commercial'), 3, 'S')}
        _built, text = self.plan_parade(shops, spec)
        self.assertNotIn('street face shop', text)

    def test_a_stair_stepped_front_takes_the_rows_and_the_builder_glazes_its_steps(self):
        band = {(x, z) for x in range(30) for z in range(30) if 10 <= x + z <= 15}
        office = {'building': 'office', 'building:levels': '2'}
        shops = [building(1, band, office, lidar=6.0)]
        spec = T.generate(shops, STREET)['specs'][0]['spec']
        front = spec['groups'][0]['front']
        self.assertIn(front, spec['facade_plan']['a']['faces'])
        built, _text = self.plan_parade(shops, spec)
        dx, dz = {'N': (0, -1), 'S': (0, 1), 'E': (1, 0), 'W': (-1, 0)}[front]
        stepped_glass = [(x, z) for (x, _y, z), state in built.cells.items()
                         if 'glass' in state and (x, z) in band and (x + dx, z + dz) not in band]
        self.assertTrue(stepped_glass)

    def test_only_the_undressed_label_in_a_mixed_row_gets_a_facade_plan(self):
        shops = [building(1, rect(0, 0, 6, 7), {'building': 'retail', 'building:levels': '2'}, lidar=6.0),
                 building(2, rect(6, 0, 6, 7), {'building': 'office', 'building:levels': '2'}, lidar=6.0)]
        spec = T.generate(shops, STREET)['specs'][0]['spec']
        self.assertEqual(list(spec['facade_plan']), ['b'])
        self.assertEqual(set(spec['signs']), {'a', 'b'})

    def test_a_class_with_no_recipe_gets_a_plain_entrance_and_no_glazing_rows(self):
        flats = [building(1, rect(0, 0, 6, 7), {'building': 'apartments', 'building:levels': '2'}, lidar=6.0)]
        spec = T.generate(flats, STREET)['specs'][0]['spec']
        plan = spec['facade_plan']['a']
        self.assertEqual(list(plan), ['entrances'])            # no faces: the builder keeps its window grid
        self.assertEqual([(e['face'], e['block'], e['leaves']) for e in plan['entrances']], [('S', 'oak_door', 1)])
        self.assertNotIn('awning_like', plan['entrances'][0])
        self.assertNotIn('signs', spec)
        planned, _out = self.plan_parade(flats, spec)
        self.assertTrue(any('oak_door[' in state for state in planned.cells.values()))

    def test_a_class_taken_from_the_attached_run_gets_no_shopfront(self):
        rows = [building(1, rect(0, 0, 6, 7), {'building': 'retail', 'building:levels': '2'}, lidar=6.0),
                building(2, rect(6, 0, 6, 7), {'building': 'yes', 'building:levels': '3'}, lidar=9.0)]
        spec = T.generate(rows, STREET)['specs'][0]['spec']
        plan = spec['facade_plan'][spec['ways']['2']]
        self.assertEqual(list(plan), ['entrances'])
        self.assertNotIn('awning_like', plan['entrances'][0])

    def test_the_drafted_entrance_faces_the_buildings_own_read_front(self):
        rows = [building(1, rect(0, 0, 6, 7), {'building': 'apartments', 'building:levels': '2'}, lidar=6.0)]

        def reader(row, _streets):
            return {'way_id': row['way_id'], 'status': 'read', 'fields': {}, 'unsure': [], 'asks': [], 'notes': '',
                    'patch': {'evidence_reads': {'street_photos': ['p'],
                                                 'front_street': {'face': 'W', 'evidence_ids': ['p']}}}}
        spec = T.generate(rows, STREET, reader=reader)['specs'][0]['spec']
        self.assertEqual(spec['groups'][0]['front'], 'W')
        self.assertEqual(spec['facade_plan']['a']['entrances'][0]['face'], 'W')

    def test_a_row_with_no_front_adds_no_facade_plan_and_a_hand_row_replaces_a_default(self):
        recipe = land_use.facade_recipe('commercial')
        self.assertEqual(T._facade_plan({'entrance': recipe['entrance']}, 2, 'N')['entrances'][0]['face'], 'N')
        self.assertNotIn('faces', T._facade_plan({'entrance': recipe['entrance']}, 2, 'N'))
        shops = self.parade({'building': 'office', 'building:levels': '2'}, 1)
        spec = T.generate(shops, STREET)['specs'][0]['spec']
        spec['facade_plan']['a'] = {'faces': {'S': {'glazing': [{'storey': 1, 'glazed_h': 1, 'pier': 2}]}}}
        spec['signs']['a'] = {'wood': 'spruce', 'text_colour': 'white'}
        FS.load_spec(write_spec(spec))                        # a hand override still validates

    def test_odd_missing_unknown_and_disagreement_are_not_guessed(self):
        odd = building('odd', rect(0, 0, 3, 3) | rect(10, 0, 3, 3), {'building': 'house', 'building:levels': '2'})
        missing = building('missing', rect(20, 0, 5, 8), {})
        unknown = building('unknown', rect(40, 0, 5, 8), {'building': 'banana', 'building:levels': '2'})
        disagreed = [building(
            f'd{i + 1}', rect(100 + i * 5, 0, 5, 8),
            {'building': 'detached', 'building:levels': '2'},
        ) for i in range(3)]
        report = T.generate([odd, missing, unknown, *disagreed], STREET)
        self.assertEqual(report['specs'], [])
        reasons = {row['way_id']: row['reason'] for row in report['needs_designer']}
        self.assertEqual(reasons['odd'], 'odd footprint')
        self.assertEqual(reasons['missing'], 'missing tags')
        self.assertEqual(reasons['unknown'], 'unknown class')
        self.assertEqual(reasons['d1'], 'tag disagrees with the footprint')
        three = building('three', rect(140, 0, 5, 8), {'building': 'house', 'building:levels': '3'}, lidar=9)
        alone = T.generate([three], STREET)
        self.assertEqual(alone['needs_designer'], [{'way_id': 'three', 'reason': 'house builder is two storeys'}])

    def test_non_dwelling_structures_are_refused_with_their_tag(self):
        tags = [
            ('amenity', 'bicycle_parking'), ('amenity', 'shelter'),
            ('amenity', 'waste_disposal'), ('amenity', 'recycling'), ('amenity', 'toilets'),
            ('man_made', 'street_cabinet'), ('man_made', 'pumping_station'), ('man_made', 'storage_tank'),
            ('power', 'substation'), ('power', 'transformer'), ('power', 'switchgear'), ('power', 'generator'),
        ]
        for key, value in tags:
            with self.subTest(tag=f'{key}={value}'):
                structure = building('utility', rect(0, 0, 8, 6),
                                     {'building': 'yes', key: value}, profile=None)
                reader = mock.Mock(side_effect=AssertionError('refused structures must not be read'))
                report = T.generate([structure], STREET, reader=reader)
                self.assertEqual(report['specs'], [])
                self.assertEqual(report['needs_designer'], [{
                    'way_id': 'utility',
                    'reason': f'non-dwelling structure ({key}={value}) needs designer',
                }])
                reader.assert_not_called()

    def test_non_dwelling_refusal_covers_other_building_values_even_with_a_shop_tag(self):
        for value, key, token in (
                ('roof', 'amenity', 'bicycle_parking'),
                ('shed', 'amenity', 'bicycle_parking'),
                ('service', 'power', 'substation')):
            for shop in ({}, {'shop': 'convenience'}):
                with self.subTest(building=value, shop=shop):
                    structure = building('utility', rect(0, 0, 8, 6),
                                         {'building': value, key: token, **shop}, profile=None)
                    report = T.generate([structure], STREET)
                    self.assertEqual(report['specs'], [])
                    self.assertEqual(report['needs_designer'], [{
                        'way_id': 'utility',
                        'reason': f'non-dwelling structure ({key}={token}) needs designer',
                    }])

    def test_non_dwelling_values_are_semicolon_tokens_with_case_and_space_ignored(self):
        for key, value, matched in (
                ('amenity', 'toilets;shelter', 'toilets'),
                ('amenity', 'cafe; BICYCLE_PARKING ;', 'bicycle_parking'),
                ('man_made', '; Other ; STORAGE_TANK ', 'storage_tank'),
                ('power', ' GENERATOR ', 'generator')):
            with self.subTest(tag=f'{key}={value}'):
                structure = building('utility', rect(0, 0, 8, 6),
                                     {'building': 'yes', key: value}, profile=None)
                report = T.generate([structure], STREET)
                self.assertEqual(report['specs'], [])
                self.assertEqual(report['needs_designer'], [{
                    'way_id': 'utility',
                    'reason': f'non-dwelling structure ({key}={matched}) needs designer',
                }])
        occupied = building('occupied', rect(0, 0, 8, 6),
                            {'building': 'yes', 'amenity': 'shelter_cafe'}, profile=PINNED)
        self.assertEqual(T.generate([occupied], STREET)['needs_designer'], [])

    def test_non_dwelling_tag_is_named_even_when_the_footprint_is_odd(self):
        for cells in (set(), rect(0, 0, 8, 1), rect(0, 0, 3, 3) | rect(10, 0, 3, 3)):
            with self.subTest(cells=len(cells)):
                structure = building('utility', cells,
                                     {'building': 'roof', 'amenity': 'Toilets;Shelter'}, profile=None)
                report = T.generate([structure], STREET)
                self.assertEqual(report['specs'], [])
                self.assertEqual(report['needs_designer'], [{
                    'way_id': 'utility',
                    'reason': 'non-dwelling structure (amenity=toilets) needs designer',
                }])

    def test_explicit_shop_evidence_keeps_shops_with_flats_buildable(self):
        for value in ('yes', 'retail'):
            for key, token in (('amenity', 'toilets'), ('man_made', 'street_cabinet'), ('power', 'substation')):
                with self.subTest(building=value, tag=f'{key}={token}'):
                    shop = building('shop', rect(0, 0, 8, 6),
                                    {'building': value, 'shop': 'convenience', 'building:levels': '2'},
                                    profile=PINNED)
                    before = T.generate([shop], STREET)
                    tagged = {**shop, 'tags': {**shop['tags'], key: token}}
                    after = T.generate([tagged], STREET)
                    self.assertEqual(after['needs_designer'], [])
                    self.assertEqual(after['specs'][0]['builder'], 'feature_build')
                    self.assertIn('shop with flats above', after['specs'][0]['spec']['notes'])
                    self.assertEqual(after['specs'], before['specs'])

    def test_school_and_church_amenity_tags_still_name_real_buildings(self):
        profile = {'name': 'Civic fixture', 'classes': {'civic': PINNED['classes']['commercial']}}
        for value, amenity in (('yes', 'school'), ('school', 'school'), ('church', 'place_of_worship')):
            with self.subTest(building=value, amenity=amenity):
                occupied = building('occupied', rect(0, 0, 8, 6),
                                    {'building': value, 'amenity': amenity}, profile=profile)
                report = T.generate([occupied], STREET)
                self.assertEqual(report['needs_designer'], [])
                self.assertEqual(len(report['specs']), 1)
                self.assertEqual(report['specs'][0]['builder'], 'feature_build')

    def test_bicycle_parking_is_refused_even_with_pitched_body_evidence(self):
        cells = rect(0, 0, 8, 6)
        structure = building('shelter', cells,
                             {'building': 'yes', 'amenity': 'bicycle_parking'}, profile=None)
        structure['rises'] = {(x, z): 4.0 + min(z, 5 - z) for x, z in cells}
        occupied = {**structure, 'tags': {'building': 'yes', 'amenity': 'cafe'}}
        control = T.generate([occupied], STREET)
        self.assertEqual(control['needs_designer'], [])
        self.assertIn('Terrace-house body from lidar', control['specs'][0]['spec']['notes'])
        report = T.generate([structure], STREET)
        self.assertEqual(report['specs'], [])
        self.assertIn('amenity=bicycle_parking', report['needs_designer'][0]['reason'])
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(T.write_specs(report, Path(tmp)), [])
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def shop(self, way, x0, *, body, tag='retail', z0=0, width=8, depth=6):
        """A shop with pitched body evidence (a terrace-body shop) or without (a plain feature shop)."""
        cells = rect(x0, z0, width, depth)
        row = building(way, cells, {'building': tag}, profile=None)
        if body:
            row['rises'] = {(x, z): 4.0 + min(z - z0, z0 + depth - 1 - z) for x, z in cells}
        return row

    def test_touching_body_and_feature_shops_are_one_run_and_one_spec(self):
        """Cell prep and the run guard call this one run, so the generator must not split it by recipe (#567)."""
        rows = [self.shop('1', 0, body=True), self.shop('2', 8, body=False), self.shop('3', 16, body=True)]
        report = T.generate(rows, STREET)
        self.assertEqual(report['needs_designer'], [])
        self.assertEqual([(item['builder'], len(item['spec']['ways'])) for item in report['specs']],
                         [('feature_build', 3)])
        spec = report['specs'][0]['spec']
        self.assertEqual(spec['name'], 'w1')
        self.assertEqual(len(spec['storeys']), 3)
        self.assertEqual(len(spec['groups']), 1)

    def test_each_shop_keeps_its_own_storeys_and_roof_in_the_one_spec(self):
        rows = [self.shop('1', 0, body=True), self.shop('2', 8, body=False)]
        spec = T.generate(rows, STREET)['specs'][0]['spec']
        by_way = {way: label for way, label in spec['ways'].items()}
        self.assertEqual(spec['roofs'][by_way['2']]['kind'], 'flat')
        self.assertEqual(spec['roofs'][by_way['1']]['kind'], 'pitched')

    def test_a_run_of_body_shops_alone_keeps_the_house_builder(self):
        rows = [self.shop('1', 0, body=True), self.shop('2', 8, body=True)]
        report = T.generate(rows, STREET)
        self.assertEqual([item['builder'] for item in report['specs']], ['house_build'])

    def test_a_house_row_is_never_joined_to_shops(self):
        houses = house_row('house', 2)
        shop = self.shop('9', 10, body=False, z0=0, width=8, depth=8)
        report = T.generate(houses + [shop], STREET)
        self.assertEqual(sorted(item['builder'] for item in report['specs']), ['feature_build', 'house_build'])

    def test_shops_with_a_gap_between_stay_separate_runs(self):
        rows = [self.shop('1', 0, body=True), self.shop('2', 40, body=False)]
        report = T.generate(rows, STREET)
        self.assertEqual(sorted(item['builder'] for item in report['specs']), ['feature_build', 'house_build'])

    def test_refused_amenity_leaves_a_separate_house_unchanged(self):
        house = house_row('house', 1, profile=None)[0]
        shelter = building('shelter', rect(20, 0, 8, 6),
                           {'building': 'yes', 'amenity': 'bicycle_parking'}, profile=None)
        before = T.generate([house], STREET)
        self.assertEqual(before['needs_designer'], [])
        self.assertEqual(before['specs'][0]['builder'], 'house_build')
        after = T.generate([house, shelter], STREET)
        self.assertEqual(after['specs'], before['specs'])
        self.assertEqual([row['way_id'] for row in after['needs_designer']], ['shelter'])

    def test_other_amenities_and_explicit_houses_keep_building(self):
        for amenity in ('social_facility', 'cafe'):
            with self.subTest(amenity=amenity):
                occupied = building('occupied', rect(0, 0, 8, 6),
                                    {'building': 'yes', 'amenity': amenity}, profile=PINNED)
                report = T.generate([occupied], STREET)
                self.assertEqual(report['needs_designer'], [])
                self.assertEqual(len(report['specs']), 1)
        house = house_row('house', 1, profile=None)[0]
        before = T.generate([house], STREET)
        for key, value in (('man_made', 'street_cabinet'), ('power', 'substation')):
            with self.subTest(tag=f'{key}={value}'):
                tagged = {**house, 'tags': {**house['tags'], key: value}}
                self.assertEqual(T.generate([tagged], STREET), before)
        unclassified = building('unclassified', rect(0, 0, 8, 6), {'building': 'yes'})
        self.assertEqual(T.generate([unclassified], STREET)['needs_designer'],
                         [{'way_id': 'unclassified', 'reason': 'missing tags'}])

    def test_slivers_and_multi_part_shapes_are_odd_but_rotated_ones_are_not(self):
        diagonal = {(x, z) for z in range(8) for x in range(z, z + 8)}   # a rotated (sheared) rectangle
        sliver = {(i, i) for i in range(12)}
        shop_sliver = {(i, j) for i in range(8) for j in range(3)}   # 24 cells, a small shop is fine
        house = {'building': 'house', 'building:levels': '2'}
        report = T.generate([
            building('turned', diagonal, house, profile=PINNED),
            building('sliver', {(x + 100, z) for x, z in sliver}, house, profile=PINNED),
            building('shop', {(x, z + 28) for x, z in shop_sliver},
                     {'building': 'retail', 'building:levels': '2'}, profile=PINNED),
        ], [[(-50.0, 20.0), (150.0, 20.0)]])
        reasons = {row['way_id']: row['reason'] for row in report['needs_designer']}
        self.assertEqual(reasons, {'sliver': 'odd footprint'})
        self.assertEqual(len(report['specs']), 2)

    def test_thin_strips_are_refused_in_either_direction(self):
        house = {'building': 'house', 'building:levels': '2'}
        report = T.generate([
            building('w1', rect(0, 0, 1, 12), house, profile=PINNED),
            building('w2', rect(10, 0, 2, 10), house, profile=PINNED),
            building('z2', rect(20, 0, 10, 2), house, profile=PINNED),
            building('ok', rect(40, 0, 3, 8), house, profile=PINNED),
        ], [[(-20.0, 20.0), (80.0, 20.0)]])
        reasons = {row['way_id']: row['reason'] for row in report['needs_designer']}
        self.assertEqual(reasons, {'w1': 'odd footprint', 'w2': 'odd footprint', 'z2': 'odd footprint'})
        self.assertEqual(len(report['specs']), 1)

    def test_a_street_off_the_end_of_a_row_gives_no_front(self):
        house = {'building': 'house', 'building:levels': '2'}
        row = [building(f'r{i}', rect(0, 4 * i, 6, 3), house, profile=PINNED) for i in range(3)]
        for offset in (0.0, 0.3, -0.3):   # a street beside the end of the row, off by less than a block
            report = T.generate(row, [[(3.0 + offset, 30.0), (3.0 + offset, 60.0)]])
            self.assertEqual(report['specs'], [])
            self.assertEqual({r['reason'] for r in report['needs_designer']}, {'no clear front'})

    def test_footprints_one_block_apart_form_a_row_and_wider_gaps_do_not(self):
        house = {'building': 'house', 'building:levels': '2'}
        row = [building(f'r{i}', {(x, z + 4 * i) for x in range(0, 6) for z in range(0, 3)}, house,
                        profile=PINNED) for i in range(3)]   # one empty column between neighbours
        apart = [building(f'a{i}', rect(40 + 12 * i, 0, 6, 6), house, profile=PINNED) for i in range(2)]
        report = T.generate(row + apart, [[(30.0, -20.0), (30.0, 100.0)]])
        names = sorted(tuple(sorted(item['spec']['ways'])) for item in report['specs'])
        self.assertEqual(names, [('a0',), ('a1',), ('r0', 'r1', 'r2')])

    def rotated_row(self, streets, count=6):
        shop = {'building': 'retail', 'building:levels': '2'}
        # footprints stepping 6 columns east for every 5 south: a row at about 40 degrees to the grid
        row = [building(f'r{i}', rect(6 * i, 5 * i, 6, 6), shop, profile=PINNED) for i in range(count)]
        report = T.generate(row, streets)
        return [item['spec']['groups'][0]['front'] for item in report['specs']], report['needs_designer']

    def test_a_rotated_row_takes_the_side_its_street_is_on(self):
        # the row's centroid sits abreast of the street, so the whole-row rule finds no front at all
        fronts, needs = self.rotated_row([[(-20.0, -20.0), (-20.0, 60.0)]])
        self.assertEqual((fronts, needs), (['W'], []))
        fronts, needs = self.rotated_row([[(70.0, -20.0), (70.0, 60.0)]])
        self.assertEqual((fronts, needs), (['E'], []))

    def test_a_rotated_row_follows_most_of_its_footprints(self):
        # four footprints face the west street, two a short east one; the row centroid has no front
        streets = [[(-12.0, -20.0), (-12.0, 60.0)], [(52.0, 30.0), (52.0, 40.0)]]
        self.assertEqual(self.rotated_row(streets), (['W'], []))

    def test_a_tie_between_footprints_is_settled_the_same_way_every_time(self):
        streets = [[(-12.0, -20.0), (-12.0, 60.0)], [(40.0, 30.0), (40.0, 40.0)]]
        self.assertEqual(self.rotated_row(streets), (['E'], []))
        self.assertEqual(self.rotated_row(list(reversed(streets))), (['E'], []))

    def test_a_straight_row_keeps_the_perpendicular_front_for_every_footprint(self):
        shop = {'building': 'retail', 'building:levels': '2'}
        row = [building(f'r{i}', rect(7 * i, 0, 7, 6), shop, profile=PINNED) for i in range(4)]
        # a side street off the east end would pull the end shop east if the axis were not kept
        streets = [[(-20.0, 20.0), (60.0, 20.0)], [(33.0, -10.0), (33.0, 10.0)]]
        report = T.generate(row, streets)
        self.assertEqual([item['spec']['groups'][0]['front'] for item in report['specs']], ['S'])

    def test_a_back_lane_gives_way_to_an_ordinary_street_in_reach(self):
        lane = T.RearLine([(0.0, 0.0), (0.0, 10.0)])
        main = [(20.0, 0.0), (20.0, 10.0)]
        streets = [('Lane', 'service', [(0, 0), (0, 10)]), ('Main Road', 'tertiary', [(20, 0), (20, 10)])]
        near = T._nearby_streets(streets, [{'cells': {(5, 5)}}])
        self.assertEqual(near, [lane, main])
        self.assertIsInstance(near[0], T.RearLine)
        self.assertNotIsInstance(near[1], T.RearLine)
        self.assertEqual(T._front({(5, 5)}, near, None), ('W', None))   # lane 5.5 away, main 14.5: lane much nearer
        self.assertEqual(T._front({(9, 5)}, near, None), ('E', None))   # lane 9.5 away, main 10.5: main wins
        self.assertEqual(T._front({(12, 5)}, near, None), ('E', None))

    def test_houses_face_the_road_rather_than_a_closer_footpath(self):
        pair = [outlined(1, 0.0, 8.0, depth=6.0), outlined(2, 0.0, 8.0, z0=6.0, depth=6.0)]
        road = ('Road', 'residential', [(16, -30), (16, 50)])
        for highway in ('footway', 'path', 'cycleway', 'bridleway', 'steps'):
            path = (None, highway, [(-2, -30), (-2, 50)])       # 6 blocks off; the road is 12
            report = T.generate(pair, T._nearby_streets([road, path], pair))
            self.assertEqual([g['front'] for g in report['specs'][0]['spec']['groups']], ['E'], highway)
            alone = T.generate(pair, T._nearby_streets([path], pair))
            self.assertEqual([g['front'] for g in alone['specs'][0]['spec']['groups']], ['W'], highway)
        street = (None, 'pedestrian', [(-2, -30), (-2, 50)])    # a pedestrian street is a street
        report = T.generate(pair, T._nearby_streets([road, street], pair))
        self.assertEqual([g['front'] for g in report['specs'][0]['spec']['groups']], ['W'])

    def test_a_row_on_a_service_road_keeps_it_when_the_main_road_is_far(self):
        shop = {'building': 'retail', 'building:levels': '2'}
        row = [building(f'm{i}', rect(0, 7 * i, 6, 6), shop, profile=PINNED) for i in range(3)]
        streets = [T.RearLine([(-4.0, -10.0), (-4.0, 40.0)]), [(35.0, -10.0), (35.0, 40.0)]]
        report = T.generate(row, streets)
        self.assertEqual(report['needs_designer'], [])
        self.assertEqual([item['spec']['groups'][0]['front'] for item in report['specs']], ['W'])
        only_lane = T.generate(row, streets[:1])
        self.assertEqual([item['spec']['groups'][0]['front'] for item in only_lane['specs']], ['W'])

    def test_front_follows_a_diagonal_street_and_only_a_missing_street_has_none(self):
        shop = {'building': 'retail', 'building:levels': '2'}
        diagonal = [[(0.0, 0.0), (60.0, 60.0)]]
        # the street's normal is exactly diagonal, so the axes tie and the north-south one wins
        for cells, side in ((rect(40, 10, 8, 6), 'S'), (rect(10, 40, 8, 6), 'N')):
            report = T.generate([building('s', cells, shop, profile=PINNED)], diagonal)
            self.assertEqual(report['specs'][0]['spec']['groups'][0]['front'], side)
        far = T.generate([building('s', rect(200, 200, 8, 6), shop, profile=PINNED)], diagonal)
        self.assertEqual(far['needs_designer'], [{'way_id': 's', 'reason': 'no street to face'}])

    def test_refused_neighbour_blocks_a_house_row_but_not_shops(self):
        house = {'building': 'house', 'building:levels': '2'}
        shop = {'building': 'retail', 'building:levels': '2'}
        for tags, expect in ((house, 'attached building cannot be decided'), (shop, None)):
            report = T.generate([
                building('x1', rect(0, 0, 6, 6), tags, profile=PINNED),
                building('x2', rect(6, 0, 6, 6), {}, profile=PINNED),
            ], [[(-20.0, 20.0), (60.0, 20.0)]])
            reasons = {row['way_id']: row['reason'] for row in report['needs_designer']}
            self.assertEqual(reasons.get('x1'), expect)

    def test_refused_amenity_does_not_hold_back_a_neighbouring_house(self):
        for gap, value in ((0, 'yes'), (1, 'yes'), (0, 'roof'), (1, 'shed'), (0, 'service')):
            with self.subTest(gap=gap, building=value):
                house = house_row('house', 1, profile=None)[0]
                shelter = building('shelter', rect(5 + gap, 0, 6, 6),
                                   {'building': value, 'amenity': 'cafe; BICYCLE_PARKING'}, profile=None)
                alone = T.generate([house], STREET)
                report = T.generate([house, shelter], STREET)
                self.assertEqual(alone['needs_designer'], [])
                self.assertEqual(report['specs'], alone['specs'])
                self.assertEqual(report['needs_designer'], [{
                    'way_id': 'shelter',
                    'reason': 'non-dwelling structure (amenity=bicycle_parking) needs designer',
                }])

    def test_undecidable_neighbour_still_refuses_a_house_beside_a_shelter(self):
        house = {'building': 'house', 'building:levels': '2'}
        report = T.generate([
            building('x1', rect(0, 0, 6, 6), house, profile=PINNED),
            building('x2', rect(6, 0, 6, 6), {}, profile=PINNED),
            building('shelter', rect(12, 0, 6, 6), {'building': 'yes', 'amenity': 'shelter'}, profile=None),
        ], [[(-20.0, 20.0), (60.0, 20.0)]])
        reasons = {row['way_id']: row['reason'] for row in report['needs_designer']}
        self.assertEqual(reasons['x1'], 'attached building cannot be decided')

    def test_missing_levels_use_a_pinned_profile_storey_count(self):
        house = building('h', rect(0, 0, 5, 8), {'building': 'house'}, profile=PINNED)
        shop = building('s', rect(20, 0, 6, 7), {'building': 'retail'}, profile=PINNED)
        report = T.generate([house, shop], STREET)
        self.assertEqual(report['needs_designer'], [])
        by_builder = {item['builder']: item['spec'] for item in report['specs']}
        self.assertIn('Storeys 2 from the district profile.', by_builder['house_build']['notes'])
        self.assertIn('district palette (Pinned)', by_builder['house_build']['notes'])
        self.assertNotIn('class default', by_builder['house_build']['notes'])
        self.assertEqual(by_builder['feature_build']['storeys'], {'a': 2})
        self.assertIn('Storeys 2 from the district profile.', by_builder['feature_build']['notes'])
        loaded = FS.load_spec(write_spec(by_builder['feature_build']))
        footprints = {'a': rect(20, 0, 6, 7)}
        with redirect_stdout(io.StringIO()):
            plan = F.build(loaded, footprints=footprints, world=_StoneWorld())
        self.assertTrue(plan.cells)

    def test_a_storey_range_does_not_guess_a_missing_count(self):
        house = building('h', rect(0, 0, 5, 8), {'building': 'house'})
        report = T.generate([house], STREET)
        self.assertEqual(report['specs'], [])
        self.assertEqual(
            report['needs_designer'],
            [{'way_id': 'h', 'reason': 'district profile storeys min and max differ'}],
        )
        outside = building('s', rect(20, 0, 6, 7), {'building': 'retail', 'building:levels': '5'})
        refused = T.generate([outside], STREET)
        self.assertEqual(
            refused['needs_designer'],
            [{'way_id': 's', 'reason': 'storeys outside the district range'}],
        )

    def test_lidar_height_is_a_note_and_a_missing_height_is_not_a_refusal(self):
        tall = building('tall', rect(0, 0, 5, 8), {'building': 'house', 'building:levels': '2'}, lidar=20)
        report = T.generate([tall], STREET)
        self.assertEqual(report['needs_designer'], [])
        self.assertIn('Lidar height disagrees with building:levels.', report['specs'][0]['spec']['notes'])
        plan = plan_house(report['specs'][0]['spec'], {'tall': rect(0, 0, 5, 8)})
        self.assertTrue(plan.cells)
        missing = building('h', rect(20, 0, 5, 8), {'building': 'house', 'building:levels': '2'}, lidar=None)
        quiet = T.generate([missing], STREET)
        self.assertEqual(quiet['needs_designer'], [])
        self.assertIn('Lidar height missing.', quiet['specs'][0]['spec']['notes'])

    def test_missing_profile_uses_the_class_default_and_names_it(self):
        house = building('h', rect(0, 0, 5, 8), {'building': 'detached'}, profile=None, lidar=None)
        report = T.generate([house], STREET)
        self.assertEqual(report['needs_designer'], [])
        spec = report['specs'][0]['spec']
        self.assertEqual(report['specs'][0]['builder'], 'house_build')
        notes = spec['notes']
        self.assertIn('Roof gable from the land-use class default.', notes)
        self.assertIn('Material brick from the land-use class default (residential).', notes)
        self.assertIn('Storeys 2 from the land-use class default.', notes)
        self.assertIn('Lidar height missing.', notes)
        plan = plan_house(spec, {'h': rect(0, 0, 5, 8)})
        self.assertTrue(plan.cells)
        shop = building(
            's', rect(20, 0, 6, 7),
            {'building': 'retail', 'building:levels': '4', 'roof:shape': 'gabled'},
            profile=None, lidar=12.0,
        )
        observed = T.generate([shop], STREET)
        self.assertEqual(observed['needs_designer'], [])
        shop_spec = observed['specs'][0]['spec']
        self.assertEqual(shop_spec['storeys'], {'a': 4})
        self.assertEqual(shop_spec['roofs']['a']['kind'], 'pitched')
        self.assertIn('roof:shape', shop_spec['notes'])
        self.assertIn('land-use class default (commercial)', shop_spec['notes'])
        self.assertNotIn('Storeys', shop_spec['notes'])

    def test_a_profile_that_omits_the_class_falls_back_and_names_it(self):
        profile = {'name': 'Only shops', 'classes': {
            'commercial': {'palette': ['bricks'], 'roofs': ['flat'], 'storeys': {'min': 2, 'max': 2}},
        }}
        house = building('h', rect(0, 0, 5, 8), {'building': 'house'}, profile=profile)
        report = T.generate([house], STREET)
        self.assertEqual(report['needs_designer'], [])
        notes = report['specs'][0]['spec']['notes']
        self.assertIn('land-use class default (residential)', notes)
        self.assertNotIn('Only shops', notes)

    def test_a_class_with_no_default_is_not_guessed(self):
        church = building('c', rect(0, 0, 8, 6), {'building': 'church', 'building:levels': '2'}, profile=None)
        report = T.generate([church], STREET)
        self.assertEqual(report['specs'], [])
        self.assertEqual(report['needs_designer'], [{'way_id': 'c', 'reason': 'no class default'}])

    def test_district_roof_wins_over_the_class_default(self):
        profile = {
            'name': 'Hip district',
            'classes': {
                'residential': {'palette': ['bricks'], 'roofs': ['hip'], 'storeys': {'min': 2, 'max': 2}},
            },
        }
        house = building('h', rect(0, 0, 5, 8), {'building': 'house'}, profile=profile)
        report = T.generate([house], STREET)
        self.assertEqual(report['needs_designer'], [])
        notes = report['specs'][0]['spec']['notes']
        self.assertIn('Roof hip from the district profile.', notes)
        self.assertNotIn('class default', notes)


class LoadAndWrite(unittest.TestCase):
    """The loader pulls a whole touching row; dry run prints and --write saves."""

    def index(self):
        houses = house_row('house', 3)
        far = building('9', rect(200, 0, 5, 8), {'building': 'house', 'building:levels': '2'})
        rows = houses + [far]
        index = mock.Mock()
        index.buildings = []
        cells = {}
        for i, row in enumerate(rows):
            index.buildings.append((None, {
                'osm_way_id': row['way_id'],
                **row['tags'],
            }))
            for cell in row['cells']:
                cells[cell] = i
        index.cells.return_value = cells
        index.streets = [('High Street', 'residential', [(-20, 30), (80, 30)])]
        return index

    def test_bbox_pulls_the_rest_of_a_touching_terrace(self):
        buildings, streets = T.load_buildings(
            self.index(), bbox=(0, 0, 4, 7), lidar=lambda _cells: 8.0, profile_at=lambda _cell: PROFILE)
        self.assertEqual({row['way_id'] for row in buildings}, {'1', '2', '3'})
        report = T.generate(buildings, streets)
        self.assertEqual(report['needs_designer'], [])
        self.assertEqual(set(report['specs'][0]['spec']['ways']), {'1', '2', '3'})
        self.assertEqual({r['way_id']: r['relation'] for r in report['outside_selection']},
                         {'2': 'outside', '3': 'outside'})
        self.assertTrue(all(r['outside_columns'] == r['total_columns']
                            for r in report['outside_selection']))

    def test_partial_house_at_bbox_edge_is_reported(self):
        buildings, streets = T.load_buildings(
            self.index(), bbox=(0, 0, 2, 7), lidar=lambda _cells: 8.0, profile_at=lambda _cell: PROFILE)
        report = T.generate(buildings, streets)
        house = next(r for r in report['outside_selection'] if r['way_id'] == '1')
        self.assertEqual(house['relation'], 'crosses edge')
        self.assertLess(house['outside_columns'], house['total_columns'])

    def test_a_missing_way_is_reported(self):
        buildings, streets = T.load_buildings(
            self.index(), way_ids=['99'], lidar=lambda _cells: 8.0, profile_at=lambda _cell: PROFILE)
        report = T.generate(buildings, streets)
        self.assertEqual(report['specs'], [])
        self.assertEqual(report['needs_designer'], [{'way_id': '99', 'reason': 'not in the vector map'}])

    def test_dry_run_prints_and_write_refuses_to_replace(self):
        index = self.index()
        original = T.load_buildings

        def fake(_index, *, way_ids=None, bbox=None, lidar=None, profile_at=None):
            return original(index, way_ids=way_ids, bbox=bbox,
                            lidar=lambda _cells: 8.0, profile_at=lambda _cell: PROFILE)

        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch('osm_footprints.OSMIndex', return_value=index), \
                mock.patch.object(T, 'load_buildings', side_effect=fake):
            printed = io.StringIO()
            with redirect_stdout(printed):
                self.assertEqual(T.main(['--ways', '1', '2', '3', '--no-read']), 0)
            brief = json.loads(printed.getvalue())
            printed = io.StringIO()
            with redirect_stdout(printed):
                self.assertEqual(T.main(['--ways', '1', '2', '3', '--no-read', '--full']), 0)
            report = json.loads(printed.getvalue())
            self.assertEqual(brief['specs'], [
                {'builder': item['builder'], 'name': item['spec']['name'], 'ways': item['spec']['ways']}
                for item in report['specs']])
            self.assertEqual(brief['needs_designer'], report['needs_designer'])
            self.assertNotIn('evidence_summary', brief)
            self.assertEqual(len(brief['warnings']), len(report['evidence_summary']))
            for line in brief['warnings']:
                self.assertIn('street photo absent (none read)', line)
                self.assertIn('WARNING: roof', line)
            self.assertIn('evidence_summary', report)
            self.assertEqual(report['specs'][0]['builder'], 'house_build')
            self.assertNotIn('wrote', report)
            with redirect_stdout(io.StringIO()):
                self.assertEqual(T.main(['--ways', '1', '--write', '--out', tmp, '--no-read']), 0)
            spec_path = Path(tmp) / 'typology_terrace_1.json'
            self.assertTrue(spec_path.is_file())
            H.load_spec(spec_path)
            with self.assertRaises(SystemExit):
                T.write_specs(report, Path(tmp))


def party_wall_columns(walls) -> set:
    """Union of columns on every party wall."""
    cols = set()
    for _i, _j, wall in walls:
        cols |= wall
    return cols


def write_spec(spec) -> Path:
    """Spec JSON in a temp file, as the builders' loaders require a path."""
    handle = tempfile.NamedTemporaryFile('w', suffix='.json', delete=False)
    json.dump(spec, handle)
    handle.close()
    return Path(handle.name)


def plan_house(spec, footprints):
    """Dry-run house_build against the same columns the generator was given."""
    order = list(spec['ways'])
    index = mock.Mock()
    index.buildings = [(None, {'osm_way_id': way}) for way in order]
    cells = {}
    for i, way in enumerate(order):
        for cell in footprints[way]:
            cells[cell] = i
    index.cells.return_value = cells
    live = mock.Mock()
    live.block.side_effect = lambda x, y, z: 'minecraft:stone' if y <= 40 else 'minecraft:air'
    path = write_spec(spec)
    try:
        with mock.patch.object(H.osm_footprints, 'OSMIndex', return_value=index), \
                mock.patch.object(H.osm_footprints, 'guard', return_value={'outside': {}}), \
                mock.patch.object(H, 'fresh_planning_world', return_value=live), \
                mock.patch('floor_reference.floor_reference', return_value=40), \
                redirect_stdout(io.StringIO()):
            return H.build(H.load_spec(path))
    finally:
        path.unlink(missing_ok=True)


class RealFootprints(unittest.TestCase):
    """Footprints and street lines cut from the Southampton map (Begonia, Northcote, Portswood Road)."""

    DATA = json.loads((Path(__file__).parent / 'fixtures' / 'typology_real_footprints.json').read_text())

    def run_street(self, key):
        street = self.DATA[key]
        buildings = [building(row['way_id'], {tuple(c) for c in row['cells']},
                              {k: v for k, v in row['tags'].items() if k != 'osm_way_id'}, profile=PINNED)
                     for row in street['buildings']]
        return T.generate(buildings, [[tuple(p) for p in line] for line in street['streets']])

    def test_rotated_streets_produce_specs_with_a_front(self):
        for key in ('begonia', 'northcote', 'portswood'):
            report = self.run_street(key)
            self.assertNotIn('odd footprint', [row['reason'] for row in report['needs_designer']], key)
            self.assertTrue(report['specs'], key)
            for item in report['specs']:
                self.assertIn(item['spec']['groups'][0]['front'], 'NSEW', key)

    def test_northcote_houses_make_terrace_rows(self):
        report = self.run_street('northcote')
        self.assertEqual(report['needs_designer'], [])
        self.assertEqual(sorted(len(item['spec']['ways']) for item in report['specs']), [1, 3, 4])

    def test_portswood_shops_include_the_attached_generic_building(self):
        report = self.run_street('portswood')
        self.assertEqual({item['builder'] for item in report['specs']}, {'feature_build'})
        self.assertEqual(report['needs_designer'], [])
        run = next(item['spec'] for item in report['specs'] if '149814015' in item['spec']['ways'])
        self.assertGreater(len(run['ways']), 1)
        self.assertIn('class from attached run', run['notes'])
