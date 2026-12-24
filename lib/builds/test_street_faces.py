"""Class street faces from synthetic mapped footprints, names and street lines (#330)."""
from contextlib import redirect_stdout
import io
import json
import unittest
from unittest import mock

import numpy as np

import facade_plan as FP
import feature_build as F
import feature_facade as FF
import feature_roof_zones as FZ
import ground_sources as G
import land_use as L
import feature_build_fixtures as fixtures
import test_facade_plan as facade_fixtures
import test_land_use as land_fixtures


def street(points=((-30, 10), (50, 10)), highway='service', **tags):
    return highway, list(points), tags


class FrontColumnsTest(unittest.TestCase):
    def setUp(self):
        self.cells = {(x, z) for x in range(10, 25) for z in range(20, 30)}

    def test_only_street_face_and_no_party_walls(self):
        front = FP.front_columns(self.cells, [street()])
        self.assertEqual(front, {(x, 20): 'N' for x in range(10, 25)})
        neighbour = {(x, 19) for x in range(10, 15)}
        self.assertEqual(set(FP.front_columns(self.cells, [street()], occupied=neighbour)),
                         {(x, 20) for x in range(15, 25)})

    def test_a_link_road_fronts_a_building_like_its_parent_road(self):
        for highway in ('primary_link', 'tertiary_link'):
            with self.subTest(highway=highway):
                self.assertEqual(FP.front_columns(self.cells, [street(highway=highway)]),
                                 FP.front_columns(self.cells, [street(highway='primary')]))
        self.assertEqual(FP.front_columns(self.cells, [street(highway='motorway_link')]), {})

    def test_alleys_and_missing_streets_do_not_invent_fronts(self):
        for streets in ([], [street(service='alley')], [street(service='parking_aisle')],
                        [street(service='driveway')], [street(highway='path')]):
            with self.subTest(streets=streets):
                self.assertEqual(FP.front_columns(self.cells, streets), {})

    def test_obstructed_face_and_beyond_line_end_are_excluded(self):
        occupied = {(x, 15) for x in range(5, 30)}
        self.assertEqual(FP.front_columns(self.cells, [street()], occupied=occupied), {})
        self.assertEqual(FP.front_columns(self.cells, [street(((-20, 10), (0, 10)))]), {})

    def test_address_street_wins_over_nearer_side_road(self):
        streets = [street(name='Trade Road'), street(((5, 0), (5, 50)), name='Side Road')]
        self.assertEqual(FP.front_columns(self.cells, streets, street_name='Trade Road'),
                         {(x, 20): 'N' for x in range(10, 25)})

    def test_a_plot_at_the_outside_of_a_street_bend_faces_the_bend(self):
        # no column has a perpendicular foot on either leg: the nearest street point is the bend (#517)
        cells = {(x, z) for x in range(8, 21) for z in range(12, 23)}
        bent = [street(((-30, 10), (5, 10), (5, -30)), highway='tertiary')]
        front = FP.front_columns(cells, bent)
        self.assertEqual(front, {(8, 12): 'W', (8, 13): 'W'})

    def test_two_ways_meeting_at_a_corner_are_two_free_ends_not_a_bend(self):
        # known limit: the same two legs mapped as two ways meet at free ends, never at a bend
        cells = {(x, z) for x in range(8, 21) for z in range(12, 23)}
        split = [street(((-30, 10), (5, 10)), highway='tertiary'),
                 street(((5, 10), (5, -30)), highway='tertiary')]
        self.assertEqual(FP.front_columns(cells, split), {})

    def test_a_plot_past_the_dead_end_of_a_street_with_interior_vertices_gets_no_front(self):
        # reviewer case (#517): an interior vertex far back along the street must not reach a plot at its end
        cells = {(x, z) for x in range(34, 41) for z in range(5, 16)}
        for pts in (((-30, 10), (5, 10), (30, 10)), ((-30, 10), (5, 10), (30, 12))):
            with self.subTest(pts=pts):
                self.assertEqual(FP.front_columns(cells, [street(pts, highway='tertiary', name='A')],
                                                  street_name='A'), {})

    def test_a_straight_street_with_a_bend_far_away_keeps_its_face(self):
        bent = [street(((-30, 10), (50, 10), (50, -30)), highway='tertiary')]
        straight = [street(((-30, 10), (50, 10)), highway='tertiary')]
        self.assertEqual(FP.front_columns(self.cells, bent), FP.front_columns(self.cells, straight))

    def test_diagonal_front_and_pedestrian_street(self):
        cells = {(x, z) for x in range(10, 30) for z in range(10, 30)
                 if 30 <= x + z <= 43}
        front = FP.front_columns(cells, [street(((0, 20), (20, 0)), highway='pedestrian')])
        self.assertGreater(len(front), 8)
        self.assertTrue(all(x + z == 30 for x, z in front))
        self.assertTrue(set(front.values()) <= {'N', 'W'})


class AttachedFrontageBuildTest(unittest.TestCase):
    """Shared normals repair a join without changing the constituent shop plans (#591)."""

    # Designed independently from detection: east edge of a nine-column strip
    # moving seven columns east per ten rows. A ends at z=12; B starts at z=13.
    JOIN = [(15, 10), (15, 11), (16, 12), (17, 13), (17, 14), (18, 15), (19, 16)]
    STREET = [street(((20, -10), (62, 50)), highway='tertiary', name='Diagonal')]

    def setUp(self):
        strip = {(x, z) for z in range(8, 35)
                 for x in range(7 * z // 10, 7 * z // 10 + 9)}
        self.units = {'A': {c for c in strip if c[1] < 13},
                      'B': {c for c in strip if c[1] >= 13}}

    def build(self, units=None, *, streets=None, tags=None, foreign=(), **options):
        units = self.units if units is None else units
        spec = fixtures.build_spec(storeys=2)
        spec.update(ways={str(i): lab for i, lab in enumerate(units, 1)},
                    storeys={lab: 2 if lab == 'A' else 3 for lab in units},
                    roofs={lab: {'kind': 'flat', 'material': 'smooth_stone'} for lab in units},
                    groups=[{'nos': [lab], 'front': 'E', 'mode': 'each'} for lab in units],
                    signs={lab: {'glass_rows': 2 if lab == 'A' else 3, 'fascia_rows': 1,
                                 'door': 'iron_door' if lab == 'A' else 'birch_door',
                                 'fascia_colour': 'black' if lab == 'A' else 'red'} for lab in units})
        spec.update(options)
        ground = {lab: {'ground_y': np.full((100, 100), 49), 'x0': -20, 'z0': -20}
                  for lab in units}
        builder = F.Build(spec, footprints=units, world=fixtures._StoneWorld(), zone_data=ground,
                          building_tags={lab: {'building': 'retail', 'shop': 'books',
                                               **(tags or {}).get(lab, {})} for lab in units},
                          streets=self.STREET if streets is None else streets)
        with mock.patch.object(builder, '_foreign_cells', return_value=set(foreign)), redirect_stdout(io.StringIO()):
            plan = builder.build()
        return builder, plan

    def test_join_receives_glass_and_each_shops_own_fascia_in_final_plan(self):
        occupied = set().union(*self.units.values())
        # Both old omissions belong to A. This guards the fixture's causal premise.
        alone = FP.front_columns(self.units['A'], self.STREET, occupied=occupied)
        self.assertNotIn((15, 11), alone)
        self.assertNotIn((16, 12), alone)
        builder, plan = self.build()
        fronts = {c: face for f in builder.features for c, face in builder._fronts_for(f).items()}
        for x, z in self.JOIN:
            with self.subTest(column=(x, z)):
                self.assertEqual(fronts[(x, z)], 'E')
                for y in (51, 52):
                    if (x, z) == (15, 10):
                        self.assertIn('minecraft:iron_door[', plan.cells[(x, y, z)])
                    else:
                        self.assertEqual(plan.cells[(x, y, z)], 'minecraft:glass')
                if z < 13:
                    self.assertEqual(plan.cells[(x, 53, z)], 'minecraft:black_concrete')
                else:
                    self.assertEqual(plan.cells[(x, 53, z)], 'minecraft:glass')
                    self.assertEqual(plan.cells[(x, 54, z)], 'minecraft:red_concrete')
        for a, b in zip(self.JOIN, self.JOIN[1:]):
            self.assertLessEqual(abs(a[0] - b[0]), 1)
            self.assertEqual(b[1] - a[1], 1)
        self.assertEqual([f.storeys for f in builder.features], [2, 3])
        for x, z, block in ((15, 10, 'iron_door'), (23, 22, 'birch_door')):
            self.assertIn(f'minecraft:{block}[', plan.cells[(x, 51, z)])
            self.assertIn('half=lower', plan.cells[(x, 51, z)])
        for f in builder.features:
            self.assertLessEqual(set(builder._fronts_for(f)), f.cells)
        self.assertIn('smooth_stone_slab', plan.cells[(10, 56, 10)])
        self.assertIn('smooth_stone_slab', plan.cells[(18, 59, 22)])

    def test_attached_recessed_entrance_keeps_its_door_and_clear_approach(self):
        units = {'A': {(x, z) for x in range(10, 21) for z in range(20, 30)} - {(15, 20)},
                 'B': {(x, z) for x in range(21, 30) for z in range(20, 30)}}
        entrances = {'A': {'entrances': [fixtures._entrance_row(
            face='N', at=[15, 21], block='dark_oak_door')]}}
        builder, plan = self.build(units, streets=[street()], facade_plan=entrances)
        self.assertEqual(builder.features[0].door_cells, {(15, 20)})
        self.assertIn('minecraft:dark_oak_door[', plan.cells[(15, 51, 20)])
        for z in (19, 21):
            for y in (51, 52):
                self.assertIn(plan.cells.get((15, y, z)), (None, 'minecraft:air'))
        self.assertEqual(plan.cells[(15, 53, 20)], 'minecraft:black_concrete')

    def test_single_unit_keeps_its_side_wall_and_existing_frontage(self):
        unit = self.units['A']
        builder, plan = self.build({'A': unit})
        self.assertEqual(builder._fronts_for(builder.features[0]), FP.front_columns(unit, self.STREET))
        for x, z in ((15, 11), (16, 12)):
            self.assertEqual(plan.cells[(x, 53, z)], 'minecraft:bricks')

    def test_straight_attached_row_keeps_both_fronts_and_party_wall(self):
        units = {'A': {(x, z) for x in range(10, 18) for z in range(20, 28)},
                 'B': {(x, z) for x in range(18, 27) for z in range(20, 28)}}
        builder, plan = self.build(units, streets=[street()])
        for f in builder.features:
            expected = {(x, 20): 'N' for x, z in f.cells if z == 20}
            self.assertEqual(builder._fronts_for(f), expected)
        self.assertEqual(plan.cells[(14, 53, 20)], 'minecraft:black_concrete')
        self.assertEqual(plan.cells[(23, 54, 20)], 'minecraft:red_concrete')
        self.assertNotEqual(plan.cells.get((17, 51, 24)), 'minecraft:glass')

    def test_true_l_corner_keeps_a_side_wall(self):
        units = {'A': {(x, z) for x in range(8, 17) for z in range(10, 20)},
                 'B': {(x, z) for x in range(8, 27) for z in range(20, 29)}}
        builder, plan = self.build(units, streets=[street(((0, -30), (0, 50)))])
        self.assertEqual(builder._fronts_for(builder.features[0]), {(8, z): 'W' for z in range(10, 20)})
        self.assertEqual(builder._fronts_for(builder.features[1]), {(8, z): 'W' for z in range(20, 29)})
        self.assertEqual(plan.cells[(22, 51, 20)], 'minecraft:bricks')

    def test_detached_and_foreign_neighbours_do_not_repair_the_join(self):
        # A one-row opening separates the units. Adjacent foreign B also must not
        # supply A's missing normal, even though it remains a route obstacle.
        detached = {c for c in self.units['B'] if c[1] > 13}
        for units, foreign in (({'A': self.units['A'], 'B': detached}, ()),
                               ({'A': self.units['A']}, self.units['B'])):
            with self.subTest(foreign=bool(foreign)):
                builder, plan = self.build(units, foreign=foreign)
                a = builder.features[0]
                self.assertEqual(builder._fronts_for(a), FP.front_columns(
                    a.cells, self.STREET, occupied=set(builder.owner) | set(foreign)))
                self.assertEqual(plan.cells[(16, 53, 12)], 'minecraft:bricks')
                self.assertFalse(any(z == 13 and ('glass' in state or '_door[' in state)
                                     for (x, y, z), state in plan.cells.items()))

    def test_disconnected_pieces_of_one_label_do_not_share_normals(self):
        # The detached piece sits inside the 3x3 normal neighbourhood but has no
        # cardinal contact. A label is an ownership key, not connectivity evidence.
        columns = {(0, 0), (1, 1)}
        context = FP.frontage_context(columns)
        self.assertEqual(context[(0, 0)], {(0, 0)})
        self.assertEqual(context[(1, 1)], {(1, 1)})
        detached = {c for c in self.units['B'] if c[1] > 13}
        builder, _plan = self.build({'A': self.units['A'] | detached})
        self.assertEqual(builder._frontage_context[(16, 12)], self.units['A'])

    def test_excluded_slit_and_real_passage_do_not_join_the_outline(self):
        for key, value in (
            ('exclude', {'B': [[-20, 13, 60, 13]]}),
            ('passages', {'B': [{'box': [-20, 13, 60, 13], 'height': 2,
                                'source': 'synthetic through-passage', 'floor': 'stone_bricks'}]}),
        ):
            with self.subTest(kind=key):
                builder, plan = self.build(**{key: value})
                self.assertFalse(any(z == 13 for x, z in builder._frontage_context))
                self.assertNotIn((18, 15), builder._frontage_context[(15, 11)])
                for x in range(9, 18):
                    for y in ((51, 52) if key == 'passages' else (51, 52, 53)):
                        self.assertIn(plan.cells.get((x, y, 13)), (None, 'minecraft:air'))
                # Surviving front away from the protected mouth still receives the recipe.
                self.assertEqual(plan.cells[(20, 54, 18)], 'minecraft:red_concrete')
                if key == 'passages':
                    self.assertEqual(plan.cells[(14, 50, 13)], 'minecraft:stone_bricks')
                    self.assertNotIn(plan.cells.get((14, 53, 13)), (None, 'minecraft:air'))

    def test_attached_units_keep_distinct_address_streets(self):
        streets = [*self.STREET, street(((-10, -30), (-10, 60)), name='West Road')]
        builder, _plan = self.build(streets=streets, tags={
            'A': {'addr:street': 'Diagonal'}, 'B': {'addr:street': 'West Road'}})
        a, b = builder.features
        self.assertEqual(builder._fronts_for(a)[(16, 12)], 'E')
        self.assertTrue(builder._fronts_for(b))
        self.assertEqual(set(builder._fronts_for(b).values()), {'W'})

    def test_foreign_barrier_still_blocks_street_routes(self):
        barrier = {(x, z) for x in range(19, 55) for z in range(-5, 40)}
        builder, _plan = self.build({'A': self.units['A']}, foreign=barrier)
        self.assertEqual(builder._fronts_for(builder.features[0]), {})


class StraightRunTest(unittest.TestCase):
    def test_straight_front_is_unchanged(self):
        fronts = {(x, 5): 'N' for x in range(4)}
        runs = FF.fit_straight_runs(fronts)
        self.assertEqual(runs, [{
            'face': 'N', 'line': [(0, 5), (1, 5), (2, 5), (3, 5)],
            'fill': set(), 'sources': set(fronts),
        }])

    def test_straight_and_vertical_rows_measure_zero(self):
        self.assertEqual(FF.front_row_angle({(x, 5) for x in range(4)}), 0)
        self.assertEqual(FF.front_row_angle({(5, z) for z in range(4)}), 0)

    def test_one_block_notch_on_a_straight_row_still_fills(self):
        fronts = {(x, 0): 'N' for x in range(8)}
        del fronts[(3, 0)]
        fronts[(3, 1)] = 'N'
        self.assertLessEqual(FF.front_row_angle(fronts), FF.SHOP_SQUARE_MAX_ANGLE)
        runs = FF.fit_straight_runs(fronts)
        self.assertEqual(len(runs), 1)
        self.assertEqual(runs[0]['face'], 'N')
        self.assertEqual(runs[0]['line'], [(x, 0) for x in range(8)])
        self.assertEqual(runs[0]['fill'], {(3, 0)})

    def test_a_one_in_five_drift_squares_and_a_one_in_three_stays_stepped(self):
        # About 11° still squares; about 18° is past the 15° threshold.
        shallow = {(i, i // 5): 'N' for i in range(20)}
        steep = {(i, i // 3): 'N' for i in range(15)}
        self.assertLessEqual(FF.front_row_angle(shallow), FF.SHOP_SQUARE_MAX_ANGLE)
        self.assertGreater(FF.front_row_angle(steep), FF.SHOP_SQUARE_MAX_ANGLE)
        shallow_runs = FF.fit_straight_runs(shallow)
        steep_runs = FF.fit_straight_runs(steep)
        self.assertGreater(sum(len(run['fill']) for run in shallow_runs), 0)
        self.assertEqual(sum(len(run['fill']) for run in steep_runs), 0)
        self.assertEqual({cell for run in steep_runs for cell in run['line']}, set(steep))
        self.assertEqual([run['face'] for run in steep_runs], ['N'] * len(steep))

    def test_a_short_front_with_a_step_keeps_its_steps_and_is_not_squared(self):
        # #514: the #511 short-front squaring is gone; Papa John's three columns follow the wall steps
        for fronts in ({(10, 20): 'N', (11, 21): 'N', (12, 21): 'N'}, {(0, 0): 'N', (1, 1): 'N', (2, 2): 'N'},
                       {(0, 0): 'N', (1, 1): 'E', (1, 2): 'E'}):
            runs = FF.fit_straight_runs(fronts)
            self.assertEqual(sum(len(run['fill']) for run in runs), 0, fronts)
            self.assertEqual({cell for run in runs for cell in run['line']}, set(fronts), fronts)

    def test_a_long_diagonal_keeps_each_wall_step(self):
        # 45° is the steep end of the Portswood parade band (36.7°–44.9°).
        fronts = {(i, i): 'W' if i % 2 else 'N' for i in range(9)}
        self.assertGreaterEqual(FF.front_row_angle(fronts), 36)
        self.assertGreater(FF.front_row_angle(fronts), FF.SHOP_SQUARE_MAX_ANGLE)
        runs = FF.fit_straight_runs(fronts)
        self.assertEqual(
            [(run['line'][0], run['face'], run['fill']) for run in runs],
            [((i, i), fronts[(i, i)], set()) for i in range(9)],
        )

    def test_a_west_run_and_a_corner_do_not_fill_the_block(self):
        west = {(5, z): 'W' for z in range(4)}
        runs = FF.fit_straight_runs(west)
        self.assertEqual(runs[0]['face'], 'W')
        self.assertEqual(runs[0]['line'], [(5, z) for z in range(4)])
        self.assertEqual(runs[0]['fill'], set())
        corner = {(x, 0): 'N' for x in range(6)}
        corner.update({(0, z): 'W' for z in range(1, 6)})
        runs = FF.fit_straight_runs(corner)
        self.assertLessEqual(sum(len(run['fill']) for run in runs), 2)
        self.assertTrue(any(run['face'] == 'N' for run in runs))
        self.assertTrue(any(run['face'] == 'W' for run in runs))

    def test_a_notched_l_corner_still_squares_and_fills(self):
        # An 8+8 L measures 45°. One notch drops the row to about 44°, past
        # the threshold, but each arm is still on axis and the notch is filled.
        fronts = {(x, 0): 'N' for x in range(8)}
        fronts.update({(0, z): 'W' for z in range(1, 8)})
        del fronts[(4, 0)]
        fronts[(4, 1)] = 'N'
        self.assertGreater(FF.front_row_angle(set(fronts)), FF.SHOP_SQUARE_MAX_ANGLE)
        runs = FF.fit_straight_runs(fronts)
        self.assertEqual({cell for run in runs for cell in run['fill']}, {(4, 0)})
        self.assertTrue(any(run['face'] == 'N' and len(run['line']) > 1 for run in runs))
        self.assertTrue(any(run['face'] == 'W' for run in runs))

    def test_a_two_cell_corner_arm_still_squares(self):
        fronts = {(0, 0): 'N', (1, 0): 'N', (0, 1): 'W'}
        self.assertEqual(FF.front_row_angle(set(fronts)), 45)
        runs = FF.fit_straight_runs(fronts)
        self.assertEqual(runs, [{
            'face': 'N', 'line': [(0, 0), (1, 0)],
            'fill': set(), 'sources': set(fronts),
        }])

    def test_an_orthogonal_stair_keeps_each_wall_step(self):
        # Pairs along a diagonal are steps, not two wall arms.
        fronts = {}
        for i in range(8):
            fronts[(i, i)] = 'N'
            fronts[(i + 1, i)] = 'W'
        self.assertGreater(FF.front_row_angle(set(fronts)), FF.SHOP_SQUARE_MAX_ANGLE)
        runs = FF.fit_straight_runs(fronts)
        self.assertEqual(sum(len(run['fill']) for run in runs), 0)
        self.assertEqual({cell for run in runs for cell in run['line']}, set(fronts))


class StreetFaceDefaultsTest(unittest.TestCase):
    def test_photo_shopfront_uses_commercial_recipe_for_commercial_or_civic_only(self):
        for cls, tags in (('commercial', {'office': 'estate_agent'}),
                          ('commercial', {'building': 'yes'}),
                          ('civic', {'amenity': 'library'})):
            with self.subTest(cls=cls, tags=tags):
                self.assertIsNone(L.street_face_defaults(cls, tags, columns=80, height=6))
                rule = L.street_face_defaults(cls, tags, columns=80, height=6, shopfront=True)
                self.assertEqual(rule['kind'], 'shop')
        for cls in ('residential', 'unknown'):
            self.assertIsNone(L.street_face_defaults(
                cls, {}, columns=80, height=6, shopfront=True))
        self.assertIsNone(L.street_face_defaults(
            'commercial', {'shop': 'books'}, columns=80, height=6, shopfront=False))

    def build_context(self, tags, areas):
        idx = land_fixtures.index(
            areas=areas, buildings=[(land_fixtures.sq(10, 20, 25, 30), tags)])
        idx.buildings[0][1]['osm_way_id'] = '99'
        with mock.patch.object(F.osm_footprints, 'OSMIndex', return_value=idx):
            return F.Build(fixtures.build_spec(), world=fixtures._StoneWorld())

    def test_build_context_inherits_smallest_use_polygon_in_either_order(self):
        areas = [(land_fixtures.sq(0, 0, 40, 40), {'landuse': 'industrial'}),
                 (land_fixtures.sq(10, 15, 30, 35), {'landuse': 'retail'})]
        for ordered in (areas, list(reversed(areas))):
            with self.subTest(areas=ordered):
                builder = self.build_context({'building': 'yes'}, ordered)
                self.assertEqual(builder.land_uses['A'], 'commercial')

    def test_build_context_inherits_before_house_number_fallback(self):
        tags = {'building': 'yes', 'addr:housenumber': '4'}
        areas = [(land_fixtures.sq(0, 0, 40, 40), {'landuse': 'industrial'})]
        self.assertEqual(self.build_context(tags, areas).land_uses['A'], 'industrial')
        self.assertEqual(self.build_context(tags, []).land_uses['A'], 'residential')

    def test_build_context_own_class_tags_win_over_polygon(self):
        for tags, cls, use in [({'building': 'house'}, 'residential', 'industrial'),
                               ({'building': 'retail'}, 'commercial', 'industrial'),
                               ({'building': 'warehouse'}, 'industrial', 'retail'),
                               ({'building': 'yes', 'shop': 'bakery'}, 'commercial', 'industrial')]:
            with self.subTest(tags=tags):
                areas = [(land_fixtures.sq(0, 0, 40, 40), {'landuse': use})]
                self.assertEqual(self.build_context(tags, areas).land_uses['A'], cls)

    def test_class_and_scale_selects_industrial_big_box_or_shop(self):
        def rule(cls, building, columns=80, height=6):
            return L.street_face_defaults(cls, {'building': building}, columns=columns, height=height)
        self.assertEqual(rule('industrial', 'industrial')['kind'], 'industrial')
        self.assertEqual(rule('commercial', 'retail', columns=2200)['kind'], 'big_box')
        self.assertEqual(rule('commercial', 'retail', height=18)['kind'], 'big_box')
        shop = rule('commercial', 'retail')
        self.assertEqual(shop['kind'], 'shop')
        self.assertNotIn('awning', shop)
        self.assertIsNone(rule('commercial', 'office', height=30))
        self.assertIsNone(rule('residential', 'house', columns=3000))
        self.assertIsNone(rule('unknown', 'yes', columns=3000))

    def test_shop_kinds_select_amenities_without_an_awning_flag(self):
        def rule(**tags):
            tags.setdefault('building', 'retail')
            return L.street_face_defaults('commercial', tags, columns=80, height=6)
        for kind in ('cafe', 'restaurant', 'fast_food', 'food'):
            with self.subTest(kind=kind):
                dressed = rule(shop=kind)
                self.assertEqual(dressed['shop_kind'], kind)
                self.assertNotIn('awning', dressed)
                amenity = rule(building='yes', amenity=kind)
                self.assertEqual(amenity['shop_kind'], kind)
                self.assertNotIn('awning', amenity)
        self.assertEqual(rule(shop='books')['shop_kind'], 'books')
        self.assertEqual(rule(shop='newsagent')['shop_kind'], 'newsagent')
        self.assertIsNone(rule(building='yes', amenity='library'))
        self.assertIsNone(L.street_face_defaults(
            'commercial', {'building': 'yes'}, columns=80, height=6))
        self.assertIsNone(L.street_face_defaults(
            'commercial', {'building': 'hotel'}, columns=80, height=6))
        tall_books = L.street_face_defaults(
            'commercial', {'building': 'retail', 'shop': 'books'}, columns=80, height=18)
        self.assertEqual(tall_books['kind'], 'shop')
        self.assertEqual(L.street_face_defaults(
            'commercial', {'building': 'supermarket'}, columns=80, height=18)['kind'], 'big_box')
        self.assertEqual(L.street_face_defaults(
            'commercial', {'building': 'retail', 'shop': 'supermarket'}, columns=80, height=18)['kind'],
            'big_box')

    def test_table_refuses_misplaced_or_invalid_recipes(self):
        for cls, recipe in [('unknown', {'kind': 'industrial'}),
                            ('industrial', {'kind': 'big_box'}),
                            ('industrial', {'kind': 'industrial', 'shutter_width': True})]:
            doc = json.loads(L.TABLE_PATH.read_text())
            row = next(r for r in doc['classes'] if r['id'] == cls)
            row['street_face'] = recipe
            with self.subTest(cls=cls, recipe=recipe), self.assertRaises(L.TableError):
                L.validate_table(doc)

    def test_table_refuses_invalid_shop_defaults(self):
        doc = json.loads(L.TABLE_PATH.read_text())
        commercial = next(r for r in doc['classes'] if r['id'] == 'commercial')
        industrial = next(r for r in doc['classes'] if r['id'] == 'industrial')
        bad_shop = {'glass_height': 2, 'door': 'oak_door', 'sign_wrap': 15,
                    'kinds': ['High Street']}
        cases = [
            ('place name', commercial, bad_shop),
            ('unknown door', commercial, {**commercial['street_face']['shop'], 'door': 'teak_door'}),
            ('glass height', commercial, {**commercial['street_face']['shop'], 'glass_height': True}),
            ('empty kinds', commercial, {**commercial['street_face']['shop'], 'kinds': []}),
            ('blank kind', commercial, {**commercial['street_face']['shop'], 'kinds': ['']}),
            ('non-string kind', commercial, {**commercial['street_face']['shop'], 'kinds': [None]}),
            ('legacy flags', commercial, {**commercial['street_face']['shop'],
                                          'kinds': {'cafe': {'awning': True}}}),
            ('industrial shop', industrial, commercial['street_face']['shop']),
        ]
        for label, row, shop in cases:
            trial = json.loads(json.dumps(doc))
            target = next(r for r in trial['classes'] if r['id'] == row['id'])
            if label == 'industrial shop':
                target['street_face'] = {**target['street_face'], 'shop': shop}
            else:
                target['street_face']['shop'] = shop
            with self.subTest(label=label), self.assertRaises(L.TableError):
                L.validate_table(trial)


class StreetFaceBuildTest(unittest.TestCase):
    def setUp(self):
        self.cells = {(x, z) for x in range(10, 25) for z in range(20, 30)}

    def build(self, building='industrial', storeys=2, cells=None, streets=None, spec=None, world=None,
              tags=None, footprints=None, name='National Trade Supplies', zone_data=None):
        spec = spec or fixtures.build_spec( storeys=storeys)
        ground = zone_data or {'A': {'ground_y': np.full((60, 60), 49), 'x0': -10, 'z0': -10}}
        body = {'building': building, 'name': name}
        if tags:
            body.update(tags)
        builder = F.Build(spec, footprints=footprints or {'A': cells or self.cells},
                          world=world or fixtures._StoneWorld(),
                          building_tags={'A': body},
                          zone_data=ground,
                          streets=[street()] if streets is None else streets)
        buf = io.StringIO()
        with redirect_stdout(buf):
            plan = builder.build()
        builder.output = buf.getvalue()
        return builder, plan

    def test_industrial_shutter_fascia_and_bay_without_window_grid(self):
        _, plan = self.build()
        self.assertFalse(any('glass' in state for state in plan.cells.values()))
        shutters = {p for p, s in plan.cells.items() if s == 'minecraft:gray_concrete'}
        self.assertEqual(len(shutters), 16)
        self.assertEqual({p[2] for p in shutters}, {20})
        self.assertEqual({p[1] for p in shutters}, {51, 52, 53, 54})
        fascia = [plan.cells[(x, 55, 20)] for x in range(10, 25)]
        self.assertEqual(len(set(fascia)), 1)
        self.assertTrue(fascia[0].endswith('_concrete'))
        marks = {p for p, s in plan.cells.items() if s == 'minecraft:yellow_concrete'}
        self.assertEqual(len(marks), 12)
        self.assertTrue(all(y == 49 and z < 20 for x, y, z in marks))
        self.assertTrue(marks <= plan.keep)

    def test_big_box_base_and_attached_name_sign_without_roof_changes(self):
        _, plan = self.build('retail', storeys=6)
        glass = {p for p, s in plan.cells.items() if 'glass' in s}
        self.assertEqual(glass, {(x, y, 20) for x in range(10, 25) for y in range(51, 56)})
        self.assertEqual(len(plan.signs), 1)
        pos, lines, colour, glow = plan.signs[0]
        self.assertIn('National Trade Supplies', ' '.join(lines))
        self.assertEqual((pos[1], pos[2]), (56, 19))
        self.assertIn('_concrete', plan.cells[(pos[0], pos[1], pos[2] + 1)])
        self.assertEqual((colour, glow), ('white', True))
        self.assertTrue(all(len(line) <= 15 for line in lines))
        _, baseline = self.build('office', storeys=6)
        self.assertEqual({p: s for p, s in plan.cells.items() if p[1] >= 68},
                         {p: s for p, s in baseline.cells.items() if p[1] >= 68})

    def test_no_street_means_no_dressing_and_industrial_still_has_no_grid(self):
        _, plan = self.build(streets=[])
        self.assertFalse(any('glass' in s or s == 'minecraft:yellow_concrete' for s in plan.cells.values()))
        self.assertEqual(plan.cells[(15, 52, 20)], 'minecraft:bricks')

    def test_explicit_facade_rows_take_precedence(self):
        spec = fixtures.build_spec( storeys=6)
        spec['facade_plan'] = {'A': {'faces': {'N': {'glazing': [
            {'storey': 1, 'glazed_h': 1, 'pier': 2}]}}}}
        _, plan = self.build('retail', storeys=6, spec=spec)
        self.assertEqual(plan.signs, [])
        self.assertEqual(plan.cells[(15, 56, 20)], 'minecraft:bricks')
        self.assertTrue(any('glass' in s for s in plan.cells.values()))

    def test_doors_and_jambs_survive_class_glazing(self):
        spec = fixtures.build_spec( storeys=6)
        spec['facade_plan'] = {'A': {'entrances': [facade_fixtures._entrance(
            face='N', at=[17, 20], floor_offset=1)]}}
        _, plan = self.build('retail', storeys=6, spec=spec)
        self.assertIn('iron_door', plan.cells[(17, 51, 20)])
        for x in (16, 18):
            for y in (51, 52):
                self.assertEqual(plan.cells[(x, y, 20)], 'minecraft:bricks')

    def test_loading_marks_survive_existing_ground_ownership(self):
        from journal_testkit import JournalWorld
        with JournalWorld() as world:
            paving = {(x, 49, z): 'minecraft:gray_concrete'
                      for x in range(10, 25) for z in range(15, 20)}
            world.build('old_yard', 'ground', paving)
            _, plan = self.build()
            marks = {p for p, s in plan.cells.items() if s == 'minecraft:yellow_concrete'}
            self.assertEqual(len(marks), 12)
            world.build(plan.name, 'feature', plan.cells, payload=plan)
            self.assertTrue(all(world.blocks.read(p) == 'minecraft:yellow_concrete' for p in marks))

    def test_low_big_box_keeps_fascia_and_sign_below_roof(self):
        cells = {(x, z) for x in range(10, 61) for z in range(20, 61)}
        ground = {'A': {'ground_y': np.full((80, 80), 49), 'x0': 0, 'z0': 0}}
        builder = F.Build(fixtures.build_spec( storeys=1), footprints={'A': cells},
                          world=fixtures._StoneWorld(), building_tags={'A': {
                              'building': 'retail', 'name': 'Big Store'}},
                          streets=[street(((0, 10), (80, 10)))], zone_data=ground)
        with redirect_stdout(io.StringIO()):
            plan = builder.build()
        self.assertEqual(len(plan.signs), 1)
        self.assertEqual(plan.signs[0][0][1], 52)
        self.assertTrue(all('slab' in s for (x, y, z), s in plan.cells.items()
                            if y == 53 and (x, z) in cells))

    def test_diagonal_big_box_glass_and_sign_land_on_wall(self):
        cells = {(x, z) for x in range(10, 30) for z in range(10, 30) if 30 <= x + z <= 43}
        builder, plan = self.build('retail', storeys=6, cells=cells,
                                   streets=[street(((0, 20), (20, 0)), highway='pedestrian')])
        front = FP.front_columns(cells, builder.streets)
        self.assertGreater(sum('glass' in s for s in plan.cells.values()), 40)
        self.assertEqual(len(plan.signs), 1)
        for (x, y, z), state in plan.cells.items():
            if '_wall_sign[' in state:
                self.assertTrue(any((x - dx, z - dz) in front and
                                    '_concrete' in plan.cells.get((x - dx, y, z - dz), '')
                                    for dx, dz in F.N4))

    def test_loading_marks_do_not_paint_lawn_or_foreign_buildings(self):
        class Lawn(fixtures._StoneWorld):
            def block(self, x, y, z):
                return 'minecraft:grass_block' if y == 49 else super().block(x, y, z)
        _, plan = self.build(world=Lawn())
        self.assertNotIn('minecraft:yellow_concrete', plan.cells.values())

    def _shop(self, shop='books', **kwargs):
        tags = {'shop': shop, 'building': 'retail'}
        tags.update(kwargs.pop('tags', {}))
        kwargs.setdefault('storeys', 2)
        return self.build('retail', tags=tags, **kwargs)

    def test_office_photo_shopfront_dresses_glass_door_and_fascia(self):
        for choice in (None, True, False):
            spec = fixtures.build_spec(storeys=2)
            spec['signs'] = {'A': {'fascia_colour': 'red'}}
            if choice is not None:
                spec['signs']['A']['shopfront'] = choice
            builder, plan = self.build('office', spec=spec, tags={'office': 'estate_agent'})
            with self.subTest(shopfront=choice):
                self.assertEqual('street face shop:' in builder.output, choice is True)
                doors = [state for state in plan.cells.values() if 'oxidized_copper_door' in state]
                self.assertEqual(len(doors), 2 if choice is True else 0)
                if choice is True:
                    self.assertTrue(any(state == 'minecraft:glass' for state in plan.cells.values()))
                    self.assertEqual(plan.cells[(14, 53, 20)], 'minecraft:red_concrete')

    def test_shop_front_is_glass_door_and_fascia_with_no_sign_or_awning(self):
        name = next(candidate for candidate in (
            'Cyan Cafe', 'Orange Cafe', 'Blue Cafe', 'A', 'B', 'C', 'D', 'E')
            if FF.fascia_colour(candidate) in FF.LIGHT_FASCIA)
        _, plan = self._shop(shop='books', name=name)
        glass = {(x, y, z) for (x, y, z), state in plan.cells.items() if state == 'minecraft:glass'}
        self.assertTrue(glass)
        self.assertTrue(all(z == 20 and y in (51, 52) for x, y, z in glass))
        doors = {(x, y, z) for (x, y, z), state in plan.cells.items()
                 if state.startswith('minecraft:oxidized_copper_door') and 'half=lower' in state}
        self.assertEqual(len(doors), 1)
        (dx, dy, dz), = doors
        self.assertEqual((dy, dz), (51, 20))
        self.assertNotIn((dx, 50, dz), {p for p, s in plan.cells.items() if 'door' in s})
        for jx in (dx - 1, dx + 1):
            for y in (51, 52):
                self.assertEqual(plan.cells[(jx, y, 20)], 'minecraft:glass')
        for y in (53, 54):
            self.assertIn('_concrete', plan.cells[(dx, y, 20)], 'the fascia runs unbroken over the door')
        self.assertIn('oxidized_copper_door', plan.cells[(dx, 51, 20)], 'class default shop door is copper')
        fascia = plan.cells[(10, 54, 20)].removeprefix('minecraft:').removesuffix('_concrete')
        self.assertIn(fascia, FF.LIGHT_FASCIA)
        # #470: the awning and sign rows stay fascia; no wall sign, no trapdoor, even with a name.
        self.assertEqual(plan.signs, [])
        self.assertFalse(any('_sign[' in state for state in plan.cells.values()))
        self.assertFalse(any('trapdoor' in state for state in plan.cells.values()))
        for x in range(10, 25):
            for y in (53, 54):
                self.assertIn('_concrete', plan.cells[(x, y, 20)], (x, y))
            self.assertIn(plan.cells[(x, 54, 19)], ('minecraft:air', None))
        self.assertEqual(plan.cells[(24, 51, 25)], 'minecraft:bricks')
        self.assertEqual(plan.cells[(15, 51, 29)], 'minecraft:bricks')
        # The band owns the ground storey of the street face only (#466).
        self.assertIn('glass_pane', plan.cells[(12, 55, 20)])

    def test_sign_options_still_set_the_shop_fascia_colour(self):
        spec = fixtures.build_spec(storeys=2)
        spec['signs'] = {'A': {
            'wood': 'dark_oak', 'fascia_colour': 'black', 'text_colour': 'white',
        }}
        _, plan = self._shop(shop='books', name='Tidal Vape', spec=spec)
        self.assertEqual(plan.signs, [])
        self.assertEqual(plan.cells[(12, 54, 20)], 'minecraft:black_concrete')
        self.assertEqual(plan.cells[(12, 53, 20)], 'minecraft:black_concrete')

    def test_big_box_sign_path_honours_the_same_keys(self):
        cells = {(x, z) for x in range(10, 61) for z in range(20, 61)}
        ground = {'A': {'ground_y': np.full((80, 80), 49), 'x0': 0, 'z0': 0}}
        spec = fixtures.build_spec(storeys=6)
        spec['signs'] = {'A': {
            'wood': 'spruce', 'fascia_colour': 'gray', 'text_colour': 'white',
        }}
        builder = F.Build(
            spec, footprints={'A': cells}, world=fixtures._StoneWorld(),
            building_tags={'A': {'building': 'retail', 'name': 'Big Store'}},
            streets=[street(((0, 10), (80, 10)))], zone_data=ground,
        )
        with redirect_stdout(io.StringIO()):
            plan = builder.build()
        self.assertEqual(len(plan.signs), 1)
        pos, _lines, colour, glow = plan.signs[0]
        self.assertEqual(colour, 'white')
        self.assertTrue(glow)
        self.assertTrue(plan.cells[pos].startswith('minecraft:spruce_wall_sign['))
        self.assertEqual(plan.cells[(pos[0], pos[1], pos[2] + 1)], 'minecraft:gray_concrete')

    def test_big_box_text_follows_a_pale_board_instead_of_forced_white(self):
        """The big-box path used to force white glowing text. A pale board picks black."""
        spec = fixtures.build_spec(storeys=6)
        spec['signs'] = {'A': {'wood': 'pale_oak'}}
        _, plan = self.build('retail', storeys=6, spec=spec)
        self.assertEqual(len(plan.signs), 1)
        pos, _lines, colour, glow = plan.signs[0]
        self.assertEqual(colour, 'black')
        self.assertTrue(glow)
        self.assertTrue(plan.cells[pos].startswith('minecraft:pale_oak_wall_sign['))

    def test_food_kinds_get_no_awning_on_the_street_face(self):
        for shop in ('cafe', 'restaurant', 'fast_food', 'food'):
            with self.subTest(shop=shop):
                _, plan = self._shop(shop=shop, tags={'name': 'Mapped Name'})
                self.assertFalse(any('trapdoor' in state for state in plan.cells.values()))
                self.assertEqual(plan.signs, [])
                for x in range(10, 25):
                    self.assertIn('_concrete', plan.cells[(x, 53, 20)])
                    self.assertIn(plan.cells[(x, 53, 19)], ('minecraft:air', None))

    def test_shop_front_stays_off_party_and_alley_walls(self):
        spec = fixtures.build_spec( storeys=2)
        spec['ways']['98'] = 'B'
        spec['storeys']['B'] = 2
        spec['roofs']['B'] = {'kind': 'flat', 'material': 'smooth_stone'}
        spec['groups'] = [{'nos': ['A', 'B'], 'front': 'S', 'mode': 'each'}]
        neighbour = {(x, 19) for x in range(10, 15)}
        streets = [street(), street(((30, 0), (30, 40)), service='alley')]
        grid = {'ground_y': np.full((60, 60), 49), 'x0': -10, 'z0': -10}
        _, plan = self._shop(
            shop='books', spec=spec, streets=streets,
            footprints={'A': self.cells, 'B': neighbour},
            zone_data={'A': grid, 'B': grid},
        )
        for x in range(10, 15):
            self.assertEqual(plan.cells[(x, 51, 20)], 'minecraft:bricks', x)
        self.assertEqual(plan.cells[(16, 51, 20)], 'minecraft:glass')
        self.assertEqual(plan.cells[(24, 51, 25)], 'minecraft:bricks')
        self.assertFalse(any('trapdoor' in state for state in plan.cells.values()))

    def test_angled_front_stays_stepped_with_fascia_and_door_on_the_wall(self):
        cells = {(x, z) for x in range(10, 30) for z in range(10, 30) if 30 <= x + z <= 43}
        streets = [street(((0, 20), (20, 0)), highway='pedestrian')]
        _, plan = self._shop(shop='cafe', cells=cells, streets=streets)
        front = FP.front_columns(cells, streets)
        self.assertGreater(FF.front_row_angle(front), FF.SHOP_SQUARE_MAX_ANGLE)
        fascia = {(x, z) for (x, y, z), state in plan.cells.items() if '_concrete' in state}
        self.assertTrue(fascia)
        near = set(front) | {(x + dx, z + dz) for x, z in front for dx, dz in ((1, 0), (-1, 0), (0, 1), (0, -1))}
        self.assertTrue(fascia <= near, 'fascia sits on the treads and the risers between them')
        self.assertGreater(len({z for _x, z in fascia}), 1)
        self.assertGreater(len({x for x, _z in fascia}), 1)
        self.assertFalse(any('trapdoor' in state for state in plan.cells.values()))
        doors = [(x, y, z, state) for (x, y, z), state in plan.cells.items()
                 if 'oxidized_copper_door' in state and 'half=lower' in state]
        self.assertEqual(len(doors), 1)
        dx, dy, dz, state = doors[0]
        self.assertIn((dx, dz), front)
        lateral = ((1, 0), (-1, 0)) if ('facing=north' in state or 'facing=south' in state) else ((0, 1), (0, -1))
        toward = {'north': (0, -1), 'south': (0, 1), 'west': (-1, 0), 'east': (1, 0)}
        fx, fz = next(v for k, v in toward.items() if f'facing={k}' in state)
        solid = lambda x, y, z: plan.cells.get((x, y, z), 'minecraft:air') not in ('minecraft:air', 'air')  # noqa: E731
        for sx, sz in lateral:        # a frame each side, beside the door or on the diagonal at the panel side (#514)
            for y in (dy, dy + 1):
                self.assertTrue(solid(dx + sx, y, dz + sz) or solid(dx + sx - fx, y, dz + sz - fz), (sx, sz, y))
        self.assertFalse(any('_wall_sign[' in state for state in plan.cells.values()))

    def test_a_door_on_a_recessed_column_moves_onto_the_run(self):
        cells = {(x, z) for x in range(10, 21) for z in range(20, 30)}
        cells.remove((15, 20))
        spec = fixtures.build_spec( storeys=2)
        spec['facade_plan'] = {'A': {'entrances': [facade_fixtures._entrance(
            face='N', at=[15, 21], floor_offset=0)]}}
        _, plan = self._shop(shop='books', cells=cells, spec=spec)
        lowers = [(x, y, z, state) for (x, y, z), state in plan.cells.items()
                  if '_door[' in state and 'half=lower' in state]
        self.assertEqual(len(lowers), 1)
        x, y, z, state = lowers[0]
        self.assertEqual((x, y, z), (15, 51, 20))
        self.assertIn('iron_door', state)
        self.assertFalse(any('_door[' in plan.cells.get((15, yy, 21), '') for yy in range(48, 60)))
        fascia_z = {z for (cx, cy, cz), state in plan.cells.items() if '_concrete' in state}
        self.assertEqual(fascia_z, {20})
        for jx in (14, 16):
            self.assertEqual(plan.cells[(jx, 51, 20)], 'minecraft:glass')
            self.assertEqual(plan.cells[(jx, 52, 20)], 'minecraft:glass')

    def _sloped_pair(self, pavement, *, recessed=True, leaves=2):
        """Plan door on a north front over ``pavement(x)``; return (plan, {x: (y, hinge)}).

        Two leaves unless ``leaves`` is 1. ``recessed`` notches the columns at x 14 and 15 one block
        back, so the squared run moves the door. The build log is left on ``self.log``.
        """
        notch = {(14, 20), (15, 20)} if recessed else set()
        cells = {(x, z) for x in range(10, 21) for z in range(20, 30)} - notch
        spec = fixtures.build_spec(storeys=2)
        spec['facade_plan'] = {'A': {'entrances': [facade_fixtures._entrance(
            face='N', at=[14, 21 if recessed else 20], leaves=leaves, floor_offset=0)]}}

        def height(x, z):
            return pavement(x) if z < 20 else 49

        class Slope:
            def block(self, x, y, z):
                return 'minecraft:stone' if y <= height(x, z) else 'minecraft:air'

        grid = np.array([[height(x, z) for x in range(-10, 50)] for z in range(-10, 50)])
        builder, plan = self._shop(cells=cells, spec=spec, world=Slope(),
                                   zone_data={'A': {'ground_y': grid, 'x0': -10, 'z0': -10}})
        self.log = builder.output
        return plan, {x: (y, state.split('hinge=')[1].split(',')[0]) for (x, y, z), state in plan.cells.items()
                      if '_door[' in state and 'half=lower' in state}

    def _assert_level_pair(self, plan, doors, y):
        # a north front: the panel is on the street edge, so both leaves face south
        self.assertEqual(doors, {14: (y, 'right'), 15: (y, 'left')})
        for x in (14, 15):
            self.assertIn('half=upper', plan.cells[(x, y + 1, 20)])
            self.assertIn('_concrete', plan.cells[(x, y + 2, 20)])
            self.assertNotIn(plan.cells.get((x, y - 1, 20), 'minecraft:air'), ('air', 'minecraft:air'))

    def test_a_moved_double_door_across_a_slope_stays_level_and_steps_out(self):
        for low, high in ((14, 15), (15, 14)):
            for drop in (1, 2):
                with self.subTest(low=low, drop=drop):
                    down = (lambda x: x <= 14) if low == 14 else (lambda x: x >= 15)
                    plan, doors = self._sloped_pair(lambda x: 51 - drop if down(x) else 51)
                    self._assert_level_pair(plan, doors, 52)
                    for x in (low, high):
                        self.assertEqual(plan.cells[(x, 51, 19)], 'minecraft:smooth_stone')
                        self.assertEqual(plan.cells[(x, 52, 19)], 'minecraft:air')
                    for y in range(52 - drop, 51):
                        self.assertEqual(plan.cells[(low, y, 19)], 'minecraft:stone')
                    self.assertIn('stone_stairs', plan.cells[(low, 51, 18)])
                    self.assertNotIn('stairs', plan.cells.get((high, 51, 18), ''))

    def test_a_moved_level_double_door_is_hinged_outside_and_needs_no_step(self):
        plan, doors = self._sloped_pair(lambda x: 50)
        self.assertEqual(doors, {14: (51, 'right'), 15: (51, 'left')})
        self.assertFalse([pos for pos, state in plan.cells.items() if 'stairs' in state and pos[2] < 20])

    def test_a_moved_double_door_drops_to_the_floor_where_both_bands_fit(self):
        fits = F.Build._shop_band_fits

        def low_eave(build, f, cell, glass_height, floor=None, fascia_rows=None):
            if cell == (14, 20) and floor is not None and floor > 50:
                return False
            return fits(build, f, cell, glass_height, floor, fascia_rows)

        with mock.patch.object(F.Build, '_shop_band_fits', low_eave):
            plan, doors = self._sloped_pair(lambda x: 50 if x <= 14 else 51)
        self._assert_level_pair(plan, doors, 51)

    def test_the_shop_band_never_cuts_a_level_double_door_on_a_sloped_straight_front(self):
        for low in (14, 15):
            with self.subTest(low=low):
                down = (lambda x: x <= 14) if low == 14 else (lambda x: x >= 15)
                plan, doors = self._sloped_pair(lambda x: 50 if down(x) else 51, recessed=False)
                self._assert_level_pair(plan, doors, 52)

    def _faced_pair(self, face, *, recessed):
        """Two-leaf plan door on a level shop front facing ``face``; return {along: (facing, hinge)}.

        ``along`` is the x of a north or south front and the z of an east or west one.
        """
        at = {'N': lambda u, d: (u, 20 + d), 'S': lambda u, d: (u, 39 - d),
              'W': lambda u, d: (20 + d, u), 'E': lambda u, d: (39 - d, u)}[face]
        notch = {at(14, 0), at(15, 0)} if recessed else set()
        cells = {at(u, d) for u in range(10, 21) for d in range(10)} - notch
        spec = fixtures.build_spec(storeys=2)
        spec['facade_plan'] = {'A': {'entrances': [facade_fixtures._entrance(
            face=face, at=list(at(14, 1 if recessed else 0)), leaves=2, floor_offset=0)]}}
        level = {'ground_y': np.full((60, 60), 50), 'x0': -10, 'z0': -10}    # pavement at the column floor
        _, plan = self._shop(cells=cells, spec=spec, streets=[street((at(-20, -8), at(50, -8)))],
                             zone_data={'A': level})
        along = 0 if face in 'NS' else 1
        leaves = {}
        for (x, y, z), state in plan.cells.items():
            if '_door[' in state:
                self.assertEqual((x, z), at((x, z)[along], 0), 'both leaves are on the shop line')
                leaves.setdefault((x, z)[along], set()).add(
                    (state.split('facing=')[1].split(',')[0], state.split('hinge=')[1].split(',')[0]))
        self.assertEqual({u: len(states) for u, states in leaves.items()}, {14: 1, 15: 1}, 'halves agree')
        return {u: states.pop() for u, states in leaves.items()}

    def test_a_shop_double_door_is_hinged_on_its_outer_edges_on_every_face(self):
        # Hinge sides are read looking along ``facing``; a street-edge panel faces into the shop.
        wanted = {'N': ('south', 'right', 'left'), 'S': ('north', 'left', 'right'),
                  'W': ('east', 'left', 'right'), 'E': ('west', 'right', 'left')}
        for face, (facing, low, high) in wanted.items():
            for recessed in (True, False):
                with self.subTest(face=face, recessed=recessed):
                    self.assertEqual(self._faced_pair(face, recessed=recessed),
                                     {14: (facing, low), 15: (facing, high)})

    def test_a_shop_double_door_on_the_inner_edge_is_hinged_on_its_outer_edges(self):
        def only_inner(build, cell, face, layers, inward):
            return [1] if inward else []

        wanted = {'N': ('north', 'left', 'right'), 'S': ('south', 'right', 'left'),
                  'W': ('west', 'right', 'left'), 'E': ('east', 'left', 'right')}
        for face, (facing, low, high) in wanted.items():
            for recessed in (True, False):
                with self.subTest(face=face, recessed=recessed), \
                        mock.patch.object(F.Build, '_door_framed', only_inner):
                    self.assertEqual(self._faced_pair(face, recessed=recessed),
                                     {14: (facing, low), 15: (facing, high)})

    def test_a_moved_double_door_steps_out_when_the_column_floor_hides_the_slope(self):
        # Both shop floors are the column floor (y=50); one lane of pavement is two blocks lower.
        for low, high in ((14, 15), (15, 14)):
            with self.subTest(low=low):
                plan, doors = self._sloped_pair(lambda x: 48 if (x <= 14) == (low == 14) else 50)
                self._assert_level_pair(plan, doors, 51)
                self.assertEqual(plan.cells[(low, 49, 19)], 'minecraft:stone')
                self.assertEqual(plan.cells[(low, 50, 19)], 'minecraft:smooth_stone')
                self.assertIn('stone_stairs', plan.cells[(low, 50, 18)])
                self.assertNotIn('stairs', plan.cells.get((high, 50, 18), ''))

    def _assert_whole_door(self, plan, x, lower):
        """Both halves of the leaf on (x, 20) stand from ``lower`` and face the same way."""
        leaf = {y: state for (cx, y, z), state in plan.cells.items() if (cx, z) == (x, 20) and '_door[' in state}
        self.assertEqual(sorted(leaf), [lower, lower + 1])
        for y, half in ((lower, 'lower'), (lower + 1, 'upper')):
            self.assertIn(f'facing=south,half={half}', leaf[y])

    def test_a_door_on_raised_pavement_is_never_overwritten_by_the_fascia(self):
        # column floor 50 under a roof at 56: the band fits no higher than floor 51 (#680)
        for leaves in (1, 2):
            columns = (14, 15)[:leaves]
            for pavement in (51, 52, 53, 54):
                with self.subTest(leaves=leaves, pavement=pavement):
                    plan = self._sloped_pair(lambda x: pavement, recessed=False, leaves=leaves)[0]
                    door = min(pavement, 53)    # plan_doors caps the leaf three under the roof
                    for x in columns:
                        self._assert_whole_door(plan, x, door + 1)
                        for y in range(door + 3, 56):    # the two fascia rows of the highest band
                            self.assertIn('_concrete', plan.cells[(x, y, 20)], (x, y))
                    self.assertEqual('door kept' in self.log, pavement > 51, self.log)
                    if pavement > 51:
                        for x in (13, columns[-1] + 1):    # no hole in the fascia beside the kept door
                            for y in (53, 54):
                                self.assertIn('_concrete', plan.cells[(x, y, 20)], (x, y))

    def test_a_door_over_pavement_below_the_column_floor_rises_to_it_and_steps_out(self):
        for leaves in (1, 2):
            for recessed in (False, True):
                for pavement in (49, 48):
                    with self.subTest(leaves=leaves, recessed=recessed, pavement=pavement):
                        plan, doors = self._sloped_pair(lambda x: pavement, recessed=recessed, leaves=leaves)
                        columns = (14, 15)[:leaves]
                        self.assertEqual(sorted(doors), list(columns))
                        for x in columns:
                            self._assert_whole_door(plan, x, 51)
                            self.assertNotIn(plan.cells.get((x, 50, 20), 'air'), ('air', 'minecraft:air'))
                            self.assertIn('_concrete', plan.cells[(x, 53, 20)])
                            self.assertEqual(plan.cells[(x, 50, 19)], 'minecraft:smooth_stone')
                        self.assertIn('stone_stairs', plan.cells[(14, 50, 18)])

    def test_a_low_door_with_no_room_for_the_band_is_kept_with_no_raised_step(self):
        fits = F.Build._shop_band_fits

        def low_eave(build, f, cell, glass_height, floor=None, fascia_rows=None):
            return cell != (14, 20) and fits(build, f, cell, glass_height, floor, fascia_rows)

        for leaves in (1, 2):
            for pavement in (48, 49):
                with self.subTest(leaves=leaves, pavement=pavement), \
                        mock.patch.object(F.Build, '_shop_band_fits', low_eave):
                    plan = self._sloped_pair(lambda x: pavement, recessed=False, leaves=leaves)[0]
                    facings = set()
                    for x in (14, 15)[:leaves]:
                        leaf = {y: state for (cx, y, z), state in plan.cells.items()
                                if (cx, z) == (x, 20) and '_door[' in state}
                        self.assertEqual(sorted(leaf), [pavement + 1, pavement + 2])
                        facings.update(state.split('facing=')[1].split(',')[0] for state in leaf.values())
                        self.assertEqual(plan.cells[(x, pavement, 19)], 'minecraft:smooth_stone')
                        for y in (pavement + 1, pavement + 2):
                            self.assertEqual(plan.cells[(x, y, 19)], 'minecraft:air')
                    self.assertEqual(len(facings), 1, 'both leaves and both halves face the same way')
                    self.assertIn('no fascia band fits over the door', self.log)

    def test_a_moved_door_held_under_high_pavement_is_reported(self):
        for leaves in (1, 2):
            with self.subTest(leaves=leaves):
                plan = self._sloped_pair(lambda x: 52, leaves=leaves)[0]
                for x in (14, 15)[:leaves]:
                    self._assert_whole_door(plan, x, 51)
                self.assertIn('door floor y=50 is below the pavement y=52', self.log)

    def _glass_rows_behind(self, plan, face_dir, cells, ys=(51, 52)):
        """Wall blocks (not air, glass or a door) directly behind the glass on ``cells``."""
        dx, dz = face_dir
        out = []
        for x, z in cells:
            for y in ys:
                if plan.cells.get((x, y, z)) != 'minecraft:glass':
                    continue
                back = plan.cells.get((x - dx, y, z - dz))
                if back not in (None, 'minecraft:air') and 'glass' not in back and '_door[' not in back:
                    out.append((x, y, z, back))
        return out

    def test_squared_front_has_glass_and_door_only_with_nothing_behind_the_glass(self):
        _, plan = self._shop(shop='books')
        # the two end columns are the building's corners: the side wall continues behind them
        self.assertEqual(self._glass_rows_behind(plan, (0, -1), [(x, 20) for x in range(11, 24)]), [])
        storey = {(x, y): plan.cells[(x, y, 20)] for x in range(10, 25) for y in (51, 52)}
        doors = [pos for pos, state in storey.items() if '_door[' in state]
        self.assertEqual(len(doors), 2)  # lower and upper leaf of the one door
        self.assertTrue(all(state == 'minecraft:glass' for pos, state in storey.items() if pos not in doors))

    def test_a_notch_in_the_front_wall_opens_behind_the_glass(self):
        cells = {(x, z) for x in range(10, 25) for z in range(20, 30)}
        cells.remove((13, 20))
        _, plan = self._shop(shop='books', cells=cells)
        for y in (51, 52):
            self.assertEqual(plan.cells[(13, y, 20)], 'minecraft:glass')
            self.assertIn(plan.cells.get((13, y, 21)), (None, 'minecraft:air'), 'the recessed wall is gone')
        self.assertEqual(plan.cells[(13, 51, 20)], 'minecraft:glass')
        self.assertIn('_concrete', plan.cells[(13, 53, 20)])
        self.assertEqual(self._glass_rows_behind(plan, (0, -1), [(x, 20) for x in range(11, 24)]), [])

    def _sealed_at(self, plan, cells, ys):
        """Flood from outside the footprint at each y: no interior cell may be reachable."""
        def open_(x, y, z):
            return plan.cells.get((x, y, z), 'minecraft:air') == 'minecraft:air'
        xs = [x for x, _ in cells]
        zs = [z for _, z in cells]
        lo_x, hi_x, lo_z, hi_z = min(xs) - 2, max(xs) + 2, min(zs) - 2, max(zs) + 2
        for y in ys:
            seen, todo = set(), [(lo_x, lo_z)]
            while todo:
                x, z = todo.pop()
                if (x, z) in seen or not (lo_x <= x <= hi_x and lo_z <= z <= hi_z) or not open_(x, y, z):
                    continue
                seen.add((x, z))
                todo += [(x + 1, z), (x - 1, z), (x, z + 1), (x, z - 1)]
            interior = {(x, z) for x, z in seen if all((x + ox, z + oz) in cells for ox, oz in ((1, 0), (-1, 0), (0, 1), (0, -1)))}
            self.assertEqual(interior, set(), f'room leaks at y={y}')

    def test_an_end_notch_in_the_front_keeps_the_side_wall_sealed(self):
        base = {(x, z) for x in range(10, 25) for z in range(20, 30)}
        for name, gone in {'left end': {(10, 20)}, 'right end': {(24, 20)},
                           'both ends': {(10, 20), (24, 20)},
                           'two-wide end': {(10, 20), (11, 20)}}.items():
            with self.subTest(name):
                cells = base - gone
                _, plan = self._shop(shop='books', cells=cells)
                self._sealed_at(plan, cells, (51, 52))

    def test_mid_and_corner_notches_stay_sealed(self):
        base = {(x, z) for x in range(10, 25) for z in range(20, 30)}
        for gone in ({(13, 20)}, {(13, 20), (14, 20)}, {(10, 20), (10, 21), (11, 20)}):
            cells = base - gone
            _, plan = self._shop(shop='books', cells=cells)
            self._sealed_at(plan, cells, (51, 52))

    def _stepped_shop(self, rows, door=None):
        """A west-street shop: the footprint starts at ``x0`` for each ``(z, x0)`` in ``rows``, runs to x=24.

        A ``door`` cell is registered when the shape needs the door held where the test expects it.
        """
        cells = {(x, z) for z, x0 in rows for x in range(x0, 25)}
        spec = fixtures.build_spec(storeys=2)
        if door:
            spec['facade_plan'] = {'A': {'entrances': [facade_fixtures._entrance(face='W', at=list(door), floor_offset=0)]}}
        _, plan = self._shop(shop='cafe', cells=cells, spec=spec, streets=[street(((0, -30), (0, 50)))])
        return plan

    def _door(self, plan):
        lowers = [(x, y, z, state) for (x, y, z), state in plan.cells.items()
                  if '_door[' in state and 'half=lower' in state]
        self.assertEqual(len(lowers), 1)
        return lowers[0]

    def _glass_at(self, plan, x, z):
        return all(plan.cells.get((x, y, z)) == 'minecraft:glass' for y in (51, 52))

    def _empty_at(self, plan, x, z):
        return all(plan.cells.get((x, y, z), 'minecraft:air') in ('minecraft:air', 'air') for y in (51, 52))

    def test_the_papa_johns_step_has_the_panel_on_the_street_edge_and_an_empty_corner(self):
        # north pane in line with the door, south pane a block forward (the owner's rule, #514)
        plan = self._stepped_shop([(20, 11), (21, 11), (22, 10)])
        x, y, z, state = self._door(plan)
        self.assertEqual((x, z), (11, 21))
        self.assertIn('facing=east', state)                     # facing in: the panel is on the street edge
        self.assertTrue(self._glass_at(plan, 11, 20))           # frame north, beside the door
        self.assertTrue(self._glass_at(plan, 10, 22))           # frame south, the forward pane on the diagonal
        self.assertFalse(self._glass_at(plan, 11, 22), 'no corner glass beside the door')

    def test_a_mixed_step_gets_glass_beside_the_door_on_the_side_that_has_no_frame(self):
        # north pane set back, south pane forward: the street-edge panel has no frame north, so glass goes in line
        plan = self._stepped_shop([(20, 12), (21, 11), (22, 10), (23, 11)])
        x, y, z, state = self._door(plan)
        self.assertEqual((x, z), (11, 21))
        self.assertIn('facing=east', state)
        self.assertTrue(self._glass_at(plan, 11, 20), 'glass added beside the door on the north')
        self.assertTrue(self._glass_at(plan, 12, 20))           # the set-back pane stays
        self.assertTrue(self._glass_at(plan, 10, 22))
        self.assertTrue(self._empty_at(plan, 11, 22))

    def test_a_double_door_keeps_both_leaves_on_a_straight_front(self):
        # review of #514: each leaf is the other's frame; neither is glazed over
        cells = {(x, z) for z in range(20, 27) for x in range(11, 25)}
        spec = fixtures.build_spec(storeys=2)
        spec['facade_plan'] = {'A': {'entrances': [facade_fixtures._entrance(face='W', at=[11, 22], leaves=2)]}}
        _, plan = self._shop(shop='cafe', cells=cells, spec=spec, streets=[street(((0, -30), (0, 50)))])
        leaves = sorted((z for (x, y, z), state in plan.cells.items() if '_door[' in state and 'half=lower' in state))
        self.assertEqual(len(leaves), 2, leaves)
        self.assertEqual(leaves[1] - leaves[0], 1)
        self.assertFalse(any(state == 'minecraft:glass' for (x, y, z), state in plan.cells.items()
                             if y in (51, 52) and z in leaves and x == 11))

    def test_every_inside_corner_of_a_stepped_front_is_empty(self):
        cells = {(x, z) for x in range(10, 30) for z in range(10, 30) if 30 <= x + z <= 43}
        streets = [street(((0, 20), (20, 0)), highway='pedestrian')]
        _, plan = self._shop(shop='cafe', cells=cells, streets=streets)
        front = FP.front_columns(cells, streets)
        for x, z in sorted(front):
            for dx, dz in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                corner = (x + dx, z + dz)
                joined = sum((corner[0] + ex, corner[1] + ez) in front for ex, ez in ((1, 0), (-1, 0), (0, 1), (0, -1)))
                if corner in front or joined < 2 or corner not in cells:
                    continue
                self.assertTrue(self._empty_at(plan, *corner), corner)

    def test_a_stepped_front_has_no_brick_riser_or_jamb_at_glass_height(self):
        cells = {(x, z) for x in range(10, 30) for z in range(10, 30) if 30 <= x + z <= 43}
        streets = [street(((0, 20), (20, 0)), highway='pedestrian')]
        _, plan = self._shop(shop='cafe', cells=cells, streets=streets)
        front = FP.front_columns(cells, streets)
        around = {(x + dx, z + dz) for x, z in front for dx, dz in ((1, 0), (-1, 0), (0, 1), (0, -1))}
        for x, z in sorted(set(front) | around):
            joined = sum((x + dx, z + dz) in front for dx, dz in ((1, 0), (-1, 0), (0, 1), (0, -1)))
            if (x, z) not in front and joined < 2:
                continue
            for y in (51, 52):
                state = plan.cells.get((x, y, z))
                self.assertFalse(state and 'bricks' in state, (x, y, z, state))
        glass = {(x, y, z) for (x, y, z), state in plan.cells.items() if state == 'minecraft:glass'}
        self.assertTrue(any((x, 51, z) in glass for x, z in front))

    def test_shop_door_panel_sits_on_the_street_edge_so_it_faces_into_the_building(self):
        # #513: a closed door panel hugs the block edge opposite its facing, so an outward-facing door sat
        # 13/16 of a block behind the glass. The shop door faces inward; the panel is flush with the glass.
        cases = (
            ('north street', street(((-30, 10), (50, 10))), 'facing=south'),
            ('west street', street(((0, -30), (0, 50))), 'facing=east'),
            ('south street', street(((-30, 40), (50, 40))), 'facing=north'),
            ('east street', street(((40, -30), (40, 50))), 'facing=west'),
        )
        for label, road, facing in cases:
            with self.subTest(label):
                _, plan = self._shop(shop='cafe', streets=[road])
                lowers = [state for state in plan.cells.values() if '_door[' in state and 'half=lower' in state]
                self.assertEqual(len(lowers), 1)
                self.assertIn(facing, lowers[0])

    def test_shop_door_follows_the_spec_then_the_class_default(self):
        spec = fixtures.build_spec(storeys=2)
        spec['signs'] = {'A': {'door': 'spruce_door'}}
        _, plan = self._shop(shop='books', spec=spec)
        doors = [state for state in plan.cells.values() if '_door[' in state and 'half=lower' in state]
        self.assertEqual(len(doors), 1)
        self.assertTrue(doors[0].startswith('minecraft:spruce_door['))
        _, plan = self._shop(shop='books')
        doors = [state for state in plan.cells.values() if '_door[' in state and 'half=lower' in state]
        self.assertTrue(doors[0].startswith('minecraft:oxidized_copper_door['))

    def _front(self, plan, x, z=20):
        """The street-face column at ``x``: ``{y: block name}`` from the shop floor up."""
        return {y: plan.cells.get((x, y, z), 'minecraft:air').removeprefix('minecraft:')
                for y in range(50, 58)}

    def test_a_brick_base_row_sits_under_the_glass_but_not_under_the_door(self):
        spec = fixtures.build_spec(storeys=2)
        spec['signs'] = {'A': {'fascia_colour': 'black', 'base_rows': 1, 'glass_rows': 2, 'fascia_rows': 1}}
        _, plan = self._shop(shop='books', spec=spec)
        doors = [(x, y) for (x, y, z), state in plan.cells.items()
                 if '_door[' in state and 'half=lower' in state and z == 20]
        (door_x, door_y), = doors
        self.assertEqual(door_y, 51, 'the door still stands on the pavement')
        for x in (10, 12, 24):
            if abs(x - door_x) <= 1:
                continue
            col = self._front(plan, x)
            self.assertEqual(col[51], 'bricks', x)
            self.assertEqual((col[52], col[53]), ('glass', 'glass'), x)
            self.assertEqual(col[54], 'black_concrete', x)
            self.assertNotEqual(col[55], 'black_concrete', 'one fascia row only')

    def test_a_per_building_glass_height_and_one_fascia_row_make_three_to_one(self):
        spec = fixtures.build_spec(storeys=2)
        spec['signs'] = {'A': {'fascia_colour': 'black', 'base_rows': 0, 'glass_rows': 3, 'fascia_rows': 1}}
        _, plan = self._shop(shop='books', spec=spec)
        col = self._front(plan, 12)
        self.assertEqual([col[y] for y in (51, 52, 53)], ['glass'] * 3)
        self.assertEqual(col[54], 'black_concrete')
        self.assertNotEqual(col[55], 'black_concrete')

    def _glass_columns(self, plan, y=52, z=20):
        return {x: plan.cells.get((x, y, z), 'minecraft:air').removeprefix('minecraft:') for x in range(10, 25)}

    def test_pier_every_breaks_the_glass_with_brick_piers_between_units(self):
        spec = fixtures.build_spec(storeys=2)
        spec['signs'] = {'A': {'fascia_colour': 'black', 'glass_rows': 2, 'fascia_rows': 1, 'pier_every': 3}}
        _, plan = self._shop(shop='books', spec=spec)
        door_x = next(x for (x, _y, z), state in plan.cells.items()
                      if '_door[' in state and 'half=lower' in state and z == 20)
        row = self._glass_columns(plan)
        piers = [x for x, name in row.items() if name == 'bricks']
        self.assertTrue(piers, 'at least one pier')
        for x in piers:
            col = self._front(plan, x)
            self.assertEqual((col[51], col[52]), ('bricks', 'bricks'), 'pier runs the full glass height')
            self.assertEqual(col[53], 'black_concrete', 'the fascia runs over the pier')
        self.assertNotIn(door_x, piers)
        self.assertNotIn(row[10], ('bricks',), 'the front starts with glass')
        self.assertNotIn(row[24], ('bricks',), 'the front ends with glass')
        # three glass columns between piers, never two piers side by side
        self.assertFalse({x + 1 for x in piers} & set(piers))

    def test_pier_spacing_counts_glass_columns_and_width_widens_the_pier(self):
        spec = fixtures.build_spec(storeys=2)
        spec['signs'] = {'A': {'fascia_colour': 'black', 'glass_rows': 2, 'fascia_rows': 1,
                               'pier_every': 4, 'pier_width': 2}}
        _, plan = self._shop(shop='books', spec=spec)
        row = self._glass_columns(plan)
        piers = {x for x, name in row.items() if name == 'bricks'}
        self.assertEqual(piers, {14, 15, 20, 21}, 'four glass columns, then two pier columns, repeated')
        for x in piers:
            self.assertEqual(self._front(plan, x)[51], 'bricks')

    def test_a_pier_never_lands_on_the_door_or_the_glass_beside_it(self):
        for every in (2, 3, 4, 5, 6):
            with self.subTest(every=every):
                spec = fixtures.build_spec(storeys=2)
                spec['signs'] = {'A': {'fascia_colour': 'black', 'glass_rows': 2, 'fascia_rows': 1,
                                       'pier_every': every}}
                _, plan = self._shop(shop='books', spec=spec)
                door_x = next(x for (x, _y, z), state in plan.cells.items()
                              if '_door[' in state and 'half=lower' in state and z == 20)
                row = self._glass_columns(plan)
                for x in (door_x - 1, door_x, door_x + 1):
                    self.assertNotEqual(row[x], 'bricks', x)

    def test_piers_follow_the_street_along_a_stepped_front(self):
        stepped = {(x, z) for z in range(20, 36) for x in range(10 + (z - 20) // 2, 25)}
        streets = [street(((0, -30), (0, 60)))]
        spec = fixtures.build_spec(storeys=2)
        spec['signs'] = {'A': {'fascia_colour': 'black', 'glass_rows': 2, 'fascia_rows': 1, 'pier_every': 3}}
        _, plan = self._shop(shop='books', cells=stepped, streets=streets, spec=spec)
        _, plain = self._shop(shop='books', cells=stepped, streets=streets,
                              spec=fixtures.build_spec(storeys=2))

        def glass(p):
            return sum(state == 'minecraft:glass' for state in p.cells.values())
        self.assertGreater(glass(plain), 0)
        self.assertLess(glass(plan), glass(plain), 'piers replace some of the glass')
        pier_rows = {z for (x, y, z), state in plan.cells.items()
                     if y == 52 and state == 'minecraft:bricks' and x < 14}
        self.assertTrue(pier_rows, 'a pier stands on the stepped front')

    def test_no_pier_key_leaves_one_continuous_glass_run(self):
        spec = fixtures.build_spec(storeys=2)
        spec['signs'] = {'A': {'fascia_colour': 'black', 'glass_rows': 2, 'fascia_rows': 1}}
        _, plan = self._shop(shop='books', spec=spec)
        row = self._glass_columns(plan)
        self.assertNotIn('bricks', row.values())
        self.assertEqual(sum(name == 'glass' for name in row.values()), 14, 'every column but the door is glass')

    def test_upper_windows_over_a_pier_front_keep_their_own_rhythm(self):
        spec = fixtures.build_spec(storeys=2)
        spec['signs'] = {'A': {'fascia_colour': 'black', 'glass_rows': 2, 'fascia_rows': 1, 'pier_every': 3}}
        spec['facade_plan'] = {'A': {'faces': {'N': {'glazing': [
            {'storey': 2, 'glazed_h': 1, 'pier': 1}]}}}}
        _, plan = self._shop(shop='books', spec=spec)
        upper = {x for (x, y, z), state in plan.cells.items() if z == 20 and y == 55 and 'glass' in state}
        self.assertTrue(upper, 'storey 2 row still glazes above the dressed, pierced shop front')
        self.assertTrue(any(name == 'bricks' for name in self._glass_columns(plan).values()))

    def test_a_building_without_the_keys_keeps_the_class_two_glass_two_fascia(self):
        spec = fixtures.build_spec(storeys=2)
        spec['signs'] = {'A': {'fascia_colour': 'black'}}
        _, plan = self._shop(shop='books', spec=spec)
        col = self._front(plan, 12)
        self.assertEqual([col[y] for y in (51, 52)], ['glass', 'glass'])
        self.assertEqual([col[y] for y in (53, 54)], ['black_concrete'] * 2)

    def test_zero_fascia_rows_keep_glass_doors_and_lintels_on_straight_and_stepped_fronts(self):
        stepped = {(x, z) for z, x0 in [(20, 12), (21, 11), (22, 10), (23, 11)]
                   for x in range(x0, 25)}
        for cells, streets in ((self.cells, [street()]),
                               (stepped, [street(((0, -30), (0, 50)))])):
            with self.subTest(stepped=cells == stepped):
                spec = fixtures.build_spec(storeys=2)
                spec['signs'] = {'A': {'fascia_rows': 0, 'fascia_colour': 'lime',
                                       'door': 'iron_door', 'base_rows': 0, 'glass_rows': 2}}
                builder, plan = self._shop(shop='books', cells=cells, streets=streets, spec=spec)
                self.assertFalse(any(state == 'minecraft:lime_concrete' for state in plan.cells.values()))
                self.assertTrue(any(state == 'minecraft:glass' for state in plan.cells.values()))
                self.assertIn('fascia omitted (zero rows)', builder.output)
                x, y, z, state = self._door(plan)
                self.assertTrue(state.startswith('minecraft:iron_door['))
                self.assertEqual(plan.cells[(x, y + 1, z)].split('half=')[1].split(',')[0], 'upper')
                self.assertEqual(plan.cells[(x, y + 2, z)], 'minecraft:bricks', 'lintel stays wall, not fascia')
                f = builder.features[0]
                face = builder._fronts_for(f)[(x, z)]
                self.assertFalse(builder._door_framed((x, z), face, (y, y + 1), True))
                self.assertNotIn('no solid block or bottom slab over the door', builder.output)

    def test_bent_front_without_fascia_has_a_solid_top_frame_over_every_pane(self):
        cells = {(x, z) for z, x0 in [(20, 12), (21, 11), (22, 10), (23, 11)]
                 for x in range(x0, 25)}
        spec = fixtures.build_spec(storeys=2)
        spec['signs'] = {'A': {'fascia_rows': 0, 'fascia_colour': 'lime', 'glass_rows': 2}}
        builder, plan = self._shop(cells=cells, streets=[street(((0, -30), (0, 50)))], spec=spec)
        panes = {(x, z) for (x, y, z), state in plan.cells.items()
                 if y == 52 and state == 'minecraft:glass'}
        self.assertTrue(panes)
        missing = {(x, z) for x, z in panes if plan.cells.get((x, 53, z), 'minecraft:air') in
                   ('minecraft:air', 'minecraft:glass', 'minecraft:glass_pane')}
        self.assertFalse(missing, f'glass without top frame: {sorted(missing)}')
        self.assertFalse(any(state == 'minecraft:lime_concrete' for state in plan.cells.values()))

    def test_zero_rows_do_not_gain_a_band_or_carpet_extension_under_low_eaves(self):
        for finish in (None, 'carpet'):
            with self.subTest(finish=finish):
                spec = fixtures.build_spec(storeys=1, material='light_gray_concrete')
                spec['signs'] = {'A': {'fascia_rows': 0, 'fascia_colour': 'lime'}}
                if finish:
                    spec['roofs']['A']['finish'] = finish
                with mock.patch.object(F.Build, '_finish_shop_fascia') as continuation:
                    builder, plan = self._shop(shop='cafe', storeys=1, spec=spec)
                continuation.assert_not_called()
                self.assertFalse(any(state == 'minecraft:lime_concrete' for state in plan.cells.values()))
                self.assertTrue(any('_door[' in state for state in plan.cells.values()))
                self.assertNotIn('shell too low for a fascia band', builder.output)
                f = builder.features[0]
                # Carpet's one-row fit shortcut must respect an explicit zero.
                self.assertTrue(builder._shop_band_fits(f, (12, 20), 3 if finish else 2, fascia_rows=0))
                if finish:
                    self.assertEqual(plan.cells[(12, 53, 20)], 'minecraft:bricks')
                    self.assertEqual(plan.cells[(12, 54, 20)], 'minecraft:light_gray_carpet')
                    self.assertEqual(set(f.carpet_cells), self.cells)

    def test_an_opening_lower_than_the_door_never_cuts_the_door_in_half(self):
        spec = fixtures.build_spec(storeys=2)
        spec['signs'] = {'A': {'fascia_colour': 'black', 'glass_rows': 1, 'fascia_rows': 2}}   # not loaded: no validation
        _, plan = self._shop(shop='books', spec=spec)
        (door_x,) = {x for (x, y, z), s in plan.cells.items() if '_door[' in s and z == 20}
        col = self._front(plan, door_x)
        self.assertIn('_door[', plan.cells[(door_x, 51, 20)])
        self.assertIn('_door[', plan.cells[(door_x, 52, 20)])
        self.assertEqual(col[53], 'black_concrete')

    def test_the_band_fit_uses_the_buildings_own_fascia_rows(self):
        builder, _plan = self._shop(shop='books')
        f, cell = builder.features[0], (12, 20)
        self.assertFalse(builder._shop_band_fits(f, cell, 4))
        self.assertTrue(builder._shop_band_fits(f, cell, 4, fascia_rows=1))
        spec = fixtures.build_spec(storeys=2)
        spec['signs'] = {'A': {'fascia_colour': 'black', 'base_rows': 1, 'glass_rows': 3, 'fascia_rows': 1}}
        builder, plan = self._shop(shop='books', spec=spec)
        self.assertIn('street face shop:', builder.output)
        self.assertEqual([self._front(plan, 12)[y] for y in (51, 52, 53, 54)],
                         ['bricks', 'glass', 'glass', 'glass'])
        self.assertEqual(self._front(plan, 12)[55], 'black_concrete')

    def _raised_pavement(self, **kwargs):
        """Shop whose footprint ground (49) sits one block under the pavement (50) (#436)."""
        ground = np.full((60, 60), 49)
        ground[:30, :] = 50  # z <= 19: the street side of the front wall at z = 20

        class PavedWorld:
            def block(self, x, y, z):
                top = 50 if z <= 19 else 49
                return 'minecraft:stone' if y <= top else 'minecraft:air'

        spec = kwargs.pop('spec', None) or fixtures.build_spec(storeys=2, floor_y=None)
        return self._shop(
            shop='books', spec=spec, world=PavedWorld(),
            zone_data={'A': {'ground_y': ground, 'x0': -10, 'z0': -10}}, **kwargs,
        )

    def test_shop_door_stands_on_the_pavement_not_the_footprint_floor(self):
        builder, plan = self._raised_pavement()
        self.assertEqual(builder.features[0].b, 49)
        doors = [(x, y, z) for (x, y, z), state in plan.cells.items()
                 if '_door[' in state and 'half=lower' in state]
        self.assertEqual(len(doors), 1)
        (dx, dy, dz), = doors
        self.assertEqual((dy, dz), (51, 20))
        self.assertEqual(plan.cells[(dx, 50, 19)], 'minecraft:smooth_stone')
        self.assertNotEqual(plan.cells.get((dx, 50, 19)), 'minecraft:air')
        glass_y = {y for (x, y, z), state in plan.cells.items() if state == 'minecraft:glass'}
        self.assertEqual(glass_y, {51, 52})
        self.assertIn('_concrete', plan.cells[(10, 53, 20)])

    def test_a_moved_door_takes_the_pavement_floor_too(self):
        cells = {(x, z) for x in range(10, 21) for z in range(20, 30)}
        cells.remove((15, 20))
        spec = fixtures.build_spec(storeys=2, floor_y=None)
        spec['facade_plan'] = {'A': {'entrances': [facade_fixtures._entrance(
            face='N', at=[15, 21], floor_offset=0)]}}
        _, plan = self._raised_pavement(cells=cells, spec=spec)
        lowers = [(x, y, z) for (x, y, z), state in plan.cells.items()
                  if '_door[' in state and 'half=lower' in state]
        self.assertEqual(lowers, [(15, 51, 20)])

    def test_explicit_facade_rows_skip_shop_dressing(self):
        spec = fixtures.build_spec( storeys=2)
        spec['facade_plan'] = {'A': {'faces': {'N': {'glazing': [
            {'storey': 1, 'glazed_h': 1, 'pier': 2}]}}}}
        builder, plan = self._shop(shop='cafe', spec=spec)
        self.assertFalse(any('trapdoor' in state or '_door[' in state for state in plan.cells.values()))
        self.assertEqual(plan.signs, [])

    def test_dressed_shop_keeps_upper_storey_and_side_windows(self):
        _, plan = self._shop(shop='cafe')
        self.assertFalse(any('trapdoor' in state for state in plan.cells.values()))
        panes = {pos for pos, state in plan.cells.items() if 'glass_pane' in state}
        self.assertTrue(any(z == 20 and y == 55 for _x, y, z in panes), 'street face upper storey')
        self.assertTrue(any(z == 29 for _x, _y, z in panes), 'rear face')
        self.assertTrue(any(x in (10, 24) and y == 52 for x, y, _z in panes), 'side faces, ground storey')
        self.assertFalse(any(z == 20 and y <= 54 for _x, y, z in panes), 'no grid inside the shop band')

    def test_upper_facade_rows_glaze_above_a_dressed_shop_front(self):
        spec = fixtures.build_spec(storeys=2)
        spec['facade_plan'] = {'A': {'faces': {
            'N': {'glazing': [{'storey': 2, 'glazed_h': 1, 'pier': 1}]},
            'E': {'glazing': [{'storey': 1, 'glazed_h': 2, 'pier': 1}]},
        }}}
        builder, plan = self._shop(shop='cafe', spec=spec)
        self.assertIn('street face shop:', builder.output)
        self.assertFalse(any('trapdoor' in state for state in plan.cells.values()))
        self.assertEqual(plan.signs, [])
        doors = [p for p, state in plan.cells.items() if 'oxidized_copper_door' in state and 'half=lower' in state]
        self.assertEqual(len(doors), 1)
        glass = {pos for pos, state in plan.cells.items() if 'glass' in state}
        self.assertTrue(any(z == 20 and y == 55 for _x, y, z in glass), 'storey 2 row on the street face')
        self.assertTrue(any(x == 24 and y < 53 for x, y, _z in glass), 'side row on the east face')
        self.assertFalse(any(z == 29 for _x, _y, z in glass), 'a face with no rows stays blank')
        self.assertEqual({y for _x, y, z in glass if z == 20 and y < 55}, {51, 52})

    def test_shop_without_a_street_keeps_the_window_grid(self):
        builder, plan = self._shop(shop='cafe', streets=[])
        self.assertIn('no mapped street front', builder.output)
        self.assertTrue(any('glass' in state for state in plan.cells.values()))
        self.assertFalse(any('trapdoor' in state or '_door[' in state
                             for state in plan.cells.values()))

    def test_low_eave_gives_one_fascia_row_only_to_a_shop_that_would_be_skipped(self):
        builder, _ = self._shop(shop='cafe')
        f = builder.features[0]
        look = {'fascia_rows': 2, 'glass_height': 2}

        def fits(max_rows):
            return lambda _self, _f, _cell, _glass, floor=None, fascia_rows=None: (fascia_rows or 2) <= max_rows

        for max_rows, rows, low in ((2, 2, False), (1, 1, True), (0, 2, False)):
            with self.subTest(max_rows=max_rows), mock.patch.object(
                    FF.FacadePlanning, '_shop_band_fits', fits(max_rows)):
                result = builder._low_eave_look(f, dict(look))
                self.assertEqual(result['fascia_rows'], rows)
                self.assertEqual(bool(result.get('low_eave')), low)
        one = {'fascia_rows': 1, 'glass_height': 2}
        with mock.patch.object(FF.FacadePlanning, '_shop_band_fits', fits(0)):
            self.assertEqual(builder._low_eave_look(f, dict(one)), one)

    def test_single_storey_shop_keeps_the_window_grid(self):
        builder, plan = self._shop(shop='cafe', storeys=1)
        self.assertIn('shell too low for a fascia band', builder.output)
        self.assertTrue(any('glass' in state for state in plan.cells.values()))
        self.assertFalse(any('trapdoor' in state or '_door[' in state or '_wall_sign[' in state
                             for state in plan.cells.values()))


    def _strip_support_late(self, replacement=None):
        """Build a big box (shops carry no sign, #470) whose sign support is changed by a pass that runs after the street face."""
        original = F.Build._preserve_real_owners

        def late(builder):
            original(builder)
            for (x, y, z), state in list(builder.p.cells.items()):
                if '_wall_sign[' in state:
                    back = (x + 1 if 'facing=west' in state else x, y, z + 1 if 'facing=north' in state else z)
                    if replacement is None:
                        del builder.p.cells[back]
                    else:
                        builder.p.cells[back] = replacement

        with mock.patch.object(F.Build, '_preserve_real_owners', late):
            return self.build('retail', storeys=6)

    def test_wall_sign_is_planned_on_a_solid_face_and_written_after_it(self):
        builder, plan = self.build('retail', storeys=6)
        (pos, _lines, _colour, _glow), = plan.signs
        self.assertIn('wall signs: 1 planned on solid support, 0 refused', builder.output)
        back = (pos[0], pos[1], pos[2] + 1)
        self.assertIn('_concrete', plan.cells[back])
        boxes = plan.boxes()
        sign_at = next(i for i, (lo, hi, st) in enumerate(boxes) if '_wall_sign[' in st)
        support_at = next(i for i, (lo, hi, st) in enumerate(boxes)
                          if lo[0] <= back[0] <= hi[0] and lo[1] <= back[1] <= hi[1]
                          and lo[2] <= back[2] <= hi[2])
        self.assertGreater(sign_at, support_at)

    def test_sign_loses_its_support_to_a_later_pass_and_is_refused_by_name(self):
        builder, plan = self._strip_support_late()
        self.assertEqual(plan.signs, [])
        self.assertFalse(any('_wall_sign[' in state for state in plan.cells.values()))
        self.assertIn('refused: back block', builder.output)
        self.assertIn('wall signs: 0 planned on solid support, 1 refused', builder.output)

    def test_sign_on_a_glass_or_trapdoor_face_is_refused(self):
        for support in ('minecraft:glass', 'minecraft:oak_trapdoor[facing=north,half=top,open=false]',
                        'minecraft:smooth_stone_slab[type=bottom]'):
            with self.subTest(support=support):
                builder, plan = self._strip_support_late(support)
                self.assertEqual(plan.signs, [])
                self.assertFalse(any('_wall_sign[' in state for state in plan.cells.values()))
                self.assertIn('refused: back block', builder.output)
                self.assertIn(support.split('[')[0].removeprefix('minecraft:'), builder.output)

    def test_carpet_finish_makes_the_deck_row_the_fascia_of_a_single_storey_shop(self):
        spec = fixtures.build_spec(storeys=1, material='light_gray_concrete')
        spec['roofs']['A']['finish'] = 'carpet'
        builder, plan = self._shop(shop='cafe', storeys=1, spec=spec)
        self.assertNotIn('shell too low for a fascia band', builder.output)
        self.assertIn('street face shop:', builder.output)
        deck = 50 + 3
        fascia = {state for (x, y, z), state in plan.cells.items()
                  if z == 20 and y == deck and state.endswith('_concrete')}
        self.assertEqual(len(fascia), 1)
        self.assertFalse(any(y > deck + 1 for (_x, y, _z), state in plan.cells.items()
                             if not state.endswith('air')))
        for x, z in self.cells:
            self.assertEqual(plan.cells[(x, deck + 1, z)], 'minecraft:light_gray_carpet', (x, z))
            self.assertNotIn(plan.cells[(x, deck, z)], ('minecraft:air', None))
        glass = {y for (_x, y, z), state in plan.cells.items() if z == 20 and state == 'minecraft:glass'}
        self.assertEqual(glass, {51, 52})
        doors = [(y, z) for (_x, y, z), state in plan.cells.items()
                 if state.startswith('minecraft:oxidized_copper_door') and 'half=lower' in state]
        self.assertEqual(doors, [(51, 20)])
        self.assertEqual(plan.signs, [])
        self.assertIn('carpet 150 cells on solid blocks; dropped 0', builder.output)

    def test_forward_fascia_keeps_its_rows_and_continues_the_roof_carpet(self):
        cells = {(x, z) for z, x0 in [(20, 12), (21, 11), (22, 10), (23, 11)]
                 for x in range(x0, 25)}
        spec = fixtures.build_spec(storeys=2, material='light_gray_concrete', floor_y=49)
        spec['roofs']['A']['finish'] = 'carpet'
        spec['zones'] = {'A': {'from': 'lidar', 'levels': [54], 'bucket': 2, 'axis_deg': 0}}
        data = {'A': {'ground_y': np.full((60, 60), 49), 'dsm': np.full((60, 60), 54.0),
                      'x0': -10, 'z0': -10}}
        with mock.patch.object(FZ, 'metres_aod_to_y', side_effect=lambda m: int(m)):
            builder, plan = self._shop(shop='cafe', cells=cells, spec=spec, zone_data=data,
                                       streets=[street(((0, -30), (0, 50)))])
        self.assertNotIn((11, 20), cells, 'door framing stands forward of the roof footprint')
        self.assertEqual([y for y in range(50, 57)
                          if plan.cells.get((11, y, 20), '').endswith('_concrete')], [52, 53])
        self.assertEqual(plan.cells[(11, 54, 20)], 'minecraft:light_gray_carpet')
        self.assertEqual(builder.features[0].carpet_cells[(11, 20)], 53)
        self.assertIn('dropped 0', builder.output)

    def test_fascia_finish_preserves_occupied_tops_and_needs_a_nearby_carpet(self):
        builder = F.Build(fixtures.build_spec(storeys=2), footprints={'A': self.cells},
                          world=fixtures._StoneWorld())
        f = builder.features[0]
        source, extension = (17, 21), (17, 19)
        f.carpet_cells[source] = 54
        builder.set(17, 55, 21, 'gray_carpet')
        builder.set(17, 54, 19, 'black_concrete')
        builder._finish_shop_fascia(f, {extension}, 'black_concrete')
        self.assertNotIn((17, 55, 19), builder.p.cells, 'a remote finish does not extend')
        f.carpet_cells[(17, 20)] = 54
        builder.set(17, 55, 20, 'gray_carpet')
        builder.set(17, 55, 19, 'smooth_stone_slab[type=bottom]')
        builder._finish_shop_fascia(f, {extension}, 'black_concrete')
        self.assertEqual(builder.p.cells[(17, 55, 19)], 'minecraft:smooth_stone_slab[type=bottom]')


class LoadingBayTest(unittest.TestCase):
    def marks(self, streets=(), occupied=(), world=None):
        cells = {(x, z) for x in range(10, 25) for z in range(20, 30)}
        builder = F.Build(fixtures.build_spec(), footprints={'A': cells},
                          world=world or fixtures._StoneWorld(), streets=streets)
        feature = builder.features[0]
        feature.b = 50
        builder.by_no_all_cells = cells | set(occupied)
        opening = [(x, 20) for x in range(15, 19)]
        builder._loading_bay(feature, opening, {c: 'N' for c in opening}, 5)
        return {p for p, state in builder.p.cells.items() if state == 'minecraft:yellow_concrete'}

    def test_shallow_forecourt_ends_before_carriageway_and_closes_far_edge(self):
        for highway, tags, centre in [('service', {'width': '1'}, 17),
                                       ('service', {}, 16),
                                       ('residential', {}, 15),
                                       ('living_street', {'width': '3 m'}, 16.5)]:
            with self.subTest(highway=highway, tags=tags):
                points = [(-30, centre), (50, centre)]
                road = G.line_cells(points, G.road_width(dict(tags, highway=highway)) / 2)
                marks = self.marks(streets=[street(points, highway, **tags)])
                self.assertEqual(marks, {(x, 49, z) for x in range(15, 19) for z in (18, 19)
                                         if x in (15, 18) or z == 18})
                self.assertFalse({(x, z) for x, y, z in marks} & road.keys())

    def test_marks_do_not_resume_behind_an_intervening_building(self):
        occupied = {(16, 18)}  # An obstruction in the unpainted interior also limits the bay.
        self.assertEqual(self.marks(occupied=occupied), {(x, 49, 19) for x in range(15, 19)})

    def test_marks_stop_at_lawn_walls_or_missing_paving(self):
        for obstacle in ('lawn', 'wall', 'gap'):
            class Obstructed(fixtures._StoneWorld):
                def block(self, x, y, z):
                    if z == 18:
                        if obstacle == 'lawn' and y == 49:
                            return 'minecraft:grass_block'
                        if obstacle == 'wall' and 49 <= y <= 53:
                            return 'minecraft:stone'
                        if obstacle == 'gap':
                            return 'minecraft:air'
                    return super().block(x, y, z)
            with self.subTest(obstacle=obstacle):
                self.assertEqual(self.marks(world=Obstructed()),
                                 {(x, 49, 19) for x in range(15, 19)})


class FrameShopDoorTest(unittest.TestCase):
    """The panel edge and the missing-frame glass on a hand-made plan (#514): no builder, just the rule."""

    class Stub(FF.FacadePlanning):
        def __init__(self, cells):
            self.p = type('P', (), {})()
            self.p.cells = cells
            self.keep = set()

        def set(self, x, y, z, state):
            self.p.cells[(x, y, z)] = state if ('[' in state or ':' in state) else f'minecraft:{state}'

        def _shop_column_ok(self, f, cell):
            return True

    def run_rule(self, door, glass, extra_leaf=None, extra_block=None, row=(50, 53, 54), base_rows=0):
        """A west-facing front: ``door`` and ``glass`` are columns; the door leaf is written facing in."""
        cells = {}
        for y, half in ((51, 'lower'), (52, 'upper')):
            cells[(door[0], y, door[1])] = f'minecraft:oxidized_copper_door[facing=east,half={half},hinge=left,open=false]'
            for x, z in glass:
                cells[(x, y, z)] = 'minecraft:glass'
        if extra_leaf:
            for y, half in ((51, 'lower'), (52, 'upper')):
                cells[(extra_leaf[0], y, extra_leaf[1])] = f'minecraft:iron_door[facing=east,half={half},hinge=right,open=false]'
        if extra_block:
            for y in (51, 52):
                cells[(extra_block[0][0], y, extra_block[0][1])] = f'minecraft:{extra_block[1]}'
        stub = self.Stub(cells)
        stub.wall = 'bricks'
        f = type('F', (), {'no': 'A', 'cells': set(glass) | {door}})()
        stub._frame_shop_door(f, door, 'W', row, 'purple_concrete', 'oxidized_copper_door', base_rows)
        return stub.p.cells

    def facing(self, cells, door):
        return cells[(door[0], 51, door[1])].split('facing=')[1].split(',')[0]

    def test_two_door_leaves_frame_each_other_and_are_never_glazed(self):
        cells = self.run_rule((10, 21), [(10, 20), (10, 23)], extra_leaf=(10, 22))
        for z in (21, 22):
            self.assertIn('_door[', cells[(10, 51, z)])
            self.assertEqual(self.facing(cells, (10, z)), 'east')
        self.assertEqual(cells[(10, 51, 20)], 'minecraft:glass')

    def test_a_stray_non_wall_block_beside_the_door_is_not_turned_to_glass(self):
        cells = self.run_rule((10, 21), [(10, 22)], extra_block=((10, 20), 'oak_fence'))
        self.assertEqual(cells[(10, 51, 20)], 'minecraft:oak_fence')

    def test_a_door_framed_in_line_keeps_the_street_edge_panel(self):
        cells = self.run_rule((10, 21), [(10, 20), (10, 22)])
        self.assertEqual(self.facing(cells, (10, 21)), 'east')

    def test_a_forward_pane_on_the_street_diagonal_frames_the_street_edge_panel(self):
        cells = self.run_rule((11, 21), [(11, 20), (10, 22)])           # north in line, south forward
        self.assertEqual(self.facing(cells, (11, 21)), 'east')
        self.assertNotIn((11, 51, 22), cells)                           # nothing added in the corner

    def test_a_proud_door_between_set_back_panes_takes_the_inner_edge_and_nothing_is_added(self):
        cells = self.run_rule((10, 21), [(11, 20), (11, 22)])           # both neighbours set back
        self.assertEqual(self.facing(cells, (10, 21)), 'west')
        self.assertNotIn((10, 51, 20), cells)
        self.assertNotIn((10, 51, 22), cells)

    def test_a_mixed_step_keeps_the_street_edge_and_glazes_beside_the_door(self):
        cells = self.run_rule((11, 21), [(12, 20), (10, 22)])           # north set back, south forward
        self.assertEqual(self.facing(cells, (11, 21)), 'east')
        self.assertEqual([cells[(11, y, 20)] for y in (51, 52)], ['minecraft:glass'] * 2)
        self.assertIn('concrete', cells[(11, 53, 20)])                  # the fascia runs over it too

    def test_glass_beside_a_door_fills_a_taller_opening_and_keeps_the_wall_base(self):
        """A building's own tall opening (#512): no gap over the door height, wall under the glass."""
        cells = self.run_rule((11, 21), [(12, 20), (10, 22)], row=(50, 54, 55))     # a three-row opening
        self.assertEqual([cells[(11, y, 20)] for y in (51, 52, 53)], ['minecraft:glass'] * 3)
        cells = self.run_rule((11, 21), [(12, 20), (10, 22)], row=(50, 54, 55), base_rows=1)
        self.assertEqual([cells[(11, y, 20)] for y in (51, 52, 53)],
                         ['minecraft:bricks', 'minecraft:glass', 'minecraft:glass'])
        self.assertIn('concrete', cells[(11, 54, 20)])


if __name__ == '__main__':
    unittest.main()
