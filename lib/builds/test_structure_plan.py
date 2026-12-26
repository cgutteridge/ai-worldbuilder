"""Structure recipe planner (#597): synthetic fixtures and the recorded footbridge, no world."""
from __future__ import annotations

import json
import math
import unittest

import numpy as np

import cellmath
import structure_evidence as se
import structure_fixtures as fixtures
import structure_plan as sp


def way(osm_id, points, **tags):
    return {'osm_id': str(osm_id), 'tags': tags, 'points': [tuple(p) for p in points]}


def flat(y=10):
    return lambda x, z: y


def structures(ways, ground=None):
    return {s.osm_id: s for s in se.build_structures(ways, ground)}


def only_member(out, structure_id=None):
    members = [m for c in out['complexes'] for m in c['members']]
    if structure_id:
        return next(m for m in members if m['id'] == structure_id)
    assert len(members) == 1, [m['id'] for m in members]
    return members[0]


def blocks_at(member, **where):
    """Blocks of a member matching x, y or z."""
    return [b for b in member['blocks']
            if all(b['xyz'.index(k)] == v for k, v in where.items())]


def positions(member, key='blocks'):
    return {tuple(b[:3]) for b in member[key]}


def lidar(width=400, depth=400, terrain=10, origin=-100):
    t = np.full((width, depth), terrain, dtype=np.int16)
    return {'x0': origin, 'z0': origin, 'terrain': t, 'h': t.copy(),
            'kind': np.zeros(t.shape, dtype=np.int16), 'have': np.ones(t.shape, dtype=bool)}


ROAD_OVER_RAIL = [way(1, [(40, 50), (60, 50)], highway='primary', bridge='yes', layer='1'),
                  way(2, [(50, 10), (50, 90)], railway='rail')]


class RecipeTests(unittest.TestCase):
    def test_footbridge_retains_columns_over_a_lower_structure(self):
        st = structures([way(1, [(20, 50), (60, 50)], highway='footway', bridge='yes')])['1']
        baseline = sp.plan_structures([st], flat())
        occupied = {(x, 5, 50): 'lower_bridge' for x in range(20, 61)}
        self.assertEqual(sp.plan_structures([st], flat(), occupied=occupied), baseline)

    def test_footbridge_yields_protected_air_and_refuses_if_nothing_remains(self):
        st = structures([way(1, [(20, 50), (60, 50)], highway='footway', bridge='yes')])['1']
        baseline = only_member(sp.plan_structures([st], flat()))
        occupied = {tuple(row[:3]): 'neighbour_clearance' for row in baseline['blocks']}
        out = sp.plan_structures([st], flat(), occupied=occupied)
        self.assertTrue(out['failures'])
        self.assertEqual(only_member(out)['blocks'], [])

    def test_parallel_footbridge_yields_the_road_edge_columns(self):
        ways = [way(2, [(20, 50), (60, 50)], highway='primary', bridge='yes', layer='1'),
                way(1, [(20, 54), (60, 54)], highway='footway', bridge='yes', layer='1')]
        members = [{'structure': se.to_dict(s), 'params': {'half_width': 3 if s.carrier == 'road' else 1}}
                   for s in structures(ways).values()]
        for m in members:
            m['structure']['height'] = {'status': 'measured', 'top': 16, 'reason': 'fixture'}
        road_input = next(m for m in members if m['structure']['carrier'] == 'road')
        road = only_member(sp.plan_structures([road_input], flat()))
        together = sp.plan_structures(members, flat())
        foot = only_member(together, 'structure-1')
        self.assertFalse(together['failures'])
        self.assertEqual(only_member(together, 'structure-2')['blocks'], road['blocks'])
        road_columns = {(x, z) for x, y, z, _ in road['blocks'] if y in (16, 17)}
        self.assertTrue(positions(foot))
        self.assertTrue({(x, 16, 54) for x in range(20, 61)} <= positions(foot))
        self.assertFalse({(x, z) for x, y, z in positions(foot)} & road_columns)
        self.assertTrue(any('yield' in line for line in foot['inferences']))

    def test_footbridge_refuses_yield_that_severs_deck_or_approach(self):
        st = se.to_dict(structures([
            way(1, [(20, 50), (60, 50)], highway='footway', bridge='yes')])['1'])
        st['height'].update(status='measured', top=16, underside=16)
        baseline = only_member(sp.plan_structures([st], flat()))
        # x=44 is a pier below the otherwise usable deck; x=18 lies on its approach.
        for x, ys in ((44, range(11, 14)), (44, (16,)), (18, (14,))):
            occupied = {(x, y, z): 'neighbour_structure' for y in ys for z in range(49, 52)}
            with self.subTest(x=x, ys=list(ys)):
                self.assertTrue(positions(baseline).intersection(occupied))
                if max(ys) < 16 and x == 44:
                    self.assertTrue({(x, 16, z) for z in range(49, 52)} <= positions(baseline))
                out = sp.plan_structures([st], flat(), occupied=occupied)
                member = only_member(out)
                self.assertEqual(member['status'], 'failed')
                self.assertEqual(out['complexes'][0]['status'], 'failed')
                self.assertTrue(any('sever the footbridge route' in f['conflict'] for f in out['failures']))
                for key in ('blocks', 'clear', 'clear_under'):
                    self.assertEqual(member[key], [])

    def test_road_beam_bridge_clears_the_rail_and_ramps_down_to_the_ground(self):
        out = sp.plan_structures(structures(ROAD_OVER_RAIL).values(), flat())
        m = only_member(out, 'structure-1')
        self.assertEqual((m['recipe'], m['status']), ('beam_bridge', 'planned'))
        # rail clearance 5 over ground 10 plus a one-block deck
        self.assertEqual(m['level']['top'], 16)
        self.assertEqual(m['level']['underside'], 16)
        self.assertEqual(m['level']['source'], 'crossing clearance')
        deck = {(x, z) for x, y, z, b in m['blocks'] if y == 16 and 'concrete' in b}
        self.assertTrue({(x, z) for x in range(40, 61) for z in range(48, 53)} <= deck)
        # five air blocks stay free over the rail, none of them written
        under = positions(m, 'clear_under')
        self.assertIn((50, 11, 50), under)
        self.assertIn((50, 15, 50), under)
        self.assertEqual(under & positions(m), set())
        for join in m['joins']:
            self.assertEqual(join['level'], 16)
            self.assertGreater(join['approach'], 0)
        # the ramp ends where it meets the ground
        meets = m['joins'][0]['meets']
        near = [b for b in blocks_at(m, x=meets[0], z=meets[1])]
        self.assertEqual(min(b[1] for b in near), 10)

    def test_footbridge_has_stairs_and_piers_clear_of_the_rail(self):
        ways = [way(1, [(20, 50), (60, 50)], highway='footway', bridge='yes', layer='1'),
                way(2, [(40, 10), (40, 90)], railway='rail')]
        m = only_member(sp.plan_structures(structures(ways).values(), flat()))
        self.assertEqual(m['recipe'], 'footbridge')
        self.assertEqual(m['level']['top'], 16)
        stairs = [b for b in m['blocks'] if 'stairs' in b[3]]
        self.assertTrue(stairs)
        west = [b for b in stairs if b[0] < 20]
        self.assertTrue(all('facing=east' in b[3] for b in west))
        self.assertEqual(max(b[1] for b in west), 16)
        self.assertEqual(min(b[1] for b in west), 11)
        piers = {(x, z) for x, y, z, b in m['blocks']
                 if b == m['params']['pier_block'] and y < m['level']['underside']}
        self.assertTrue(piers)
        under_cols = {(x, z) for x, y, z in positions(m, 'clear_under')}
        self.assertEqual(piers & under_cols, set())
        self.assertTrue(all(a['approach'] > 0 for a in m['joins']))

    def test_viaduct_piers_avoid_the_crossed_water(self):
        ways = [way(1, [(20, 50), (80, 50)], highway='primary', bridge='viaduct', layer='1'),
                way(2, [(50, 10), (50, 90)], waterway='river')]
        m = only_member(sp.plan_structures(structures(ways).values(), flat()))
        self.assertEqual(m['recipe'], 'viaduct')
        self.assertEqual(m['level']['top'], 14)
        piers = {(x, y, z) for x, y, z, b in m['blocks'] if b == m['params']['pier_block']}
        self.assertTrue(piers)
        self.assertEqual(piers & positions(m, 'clear_under'), set())
        self.assertEqual({y for _, y, _ in piers}, {11, 12, 13})
        self.assertFalse(any(f['what'] == 'deck thickened' for f in m['fallbacks']))

    def test_culvert_carries_water_under_cover(self):
        terrain = lambda x, z: 10 if x in (20, 30) else 14  # noqa: E731
        ways = [way(1, [(20, 50), (30, 50)], waterway='stream', tunnel='culvert')]
        m = only_member(sp.plan_structures(structures(ways).values(), terrain))
        self.assertEqual((m['recipe'], m['status']), ('culvert', 'planned'))
        self.assertIn([25, 11, 50, 'minecraft:water'], m['blocks'])
        self.assertIn((25, 12, 50), positions(m, 'clear'))
        self.assertEqual(m['level']['cover'], 1)
        self.assertEqual((m['level']['form'], m['level']['cover_source']), ('culvert', 'terrain'))
        self.assertEqual(blocks_at(m, x=25, y=13, z=50)[0][3], m['params']['lining_block'])

    def test_unknown_parameter_and_block_are_refused(self):
        s = structures(ROAD_OVER_RAIL).values()
        with self.assertRaises(ValueError):
            sp.plan_structures(s, flat(), params={'deck_colour': 'red'})
        with self.assertRaises(ValueError):
            sp.plan_structures(s, flat(), params={'deck_block': 'minecraft:not_a_block'})
        with self.assertRaises(ValueError):
            sp.plan_member(structures(ROAD_OVER_RAIL)['1'], flat(), recipe='tunnel')


class HeightTests(unittest.TestCase):
    def deck_ground(self, top, ways):
        g = lidar()
        probe = se.build_structures(ways)[0]
        for x, z in probe.deck:
            g['h'][x - g['x0'], z - g['z0']] = top
            g['kind'][x - g['x0'], z - g['z0']] = 4
        return g

    def test_measured_deck_is_used_not_the_terrain(self):
        ways = [way(1, [(40, 50), (60, 50)], highway='primary', bridge='yes', layer='1'),
                way(2, [(50, 10), (50, 90)], railway='rail')]
        g = self.deck_ground(18, ways)
        s = structures(ways, g)
        self.assertEqual(s['1'].height.status, se.MEASURED)
        m = only_member(sp.plan_structures(s.values(), g), 'structure-1')
        self.assertEqual((m['level']['top'], m['level']['source']), (18, 'measured'))
        self.assertEqual(m['fallbacks'], [])
        self.assertTrue(blocks_at(m, x=50, y=18, z=50))
        self.assertFalse(blocks_at(m, x=50, y=10, z=50))

    def test_measured_deck_too_low_is_raised_and_reported(self):
        ways = [way(1, [(40, 50), (60, 50)], highway='primary', bridge='yes', layer='1'),
                way(2, [(50, 10), (50, 90)], railway='rail')]
        g = self.deck_ground(12, ways)
        m = only_member(sp.plan_structures(structures(ways, g).values(), g), 'structure-1')
        self.assertEqual(m['level']['top'], 16)
        self.assertEqual(m['fallbacks'][0]['what'], 'deck raised')
        self.assertIn('measured', m['fallbacks'][0]['reason'])

    def test_unknown_height_is_a_labelled_inference(self):
        m = only_member(sp.plan_structures(structures(ROAD_OVER_RAIL).values(), flat()),
                        'structure-1')
        self.assertEqual(m['level']['status'], se.UNKNOWN)
        self.assertTrue(any('unknown' in i for i in m['inferences']))

    def test_long_unsupported_span_thickens_the_deck(self):
        ways = [way(1, [(20, 50), (60, 50)], highway='primary', bridge='yes', layer='1'),
                way(2, [(40, 10), (40, 90)], railway='rail')]
        m = only_member(sp.plan_structures(structures(ways).values(), flat()), 'structure-1')
        self.assertEqual(m['fallbacks'][0]['what'], 'deck thickened')
        self.assertEqual(m['level']['top'] - m['level']['underside'], 1)
        self.assertEqual(m['level']['top'], 17)

    def test_span_beyond_twice_max_span_retries_as_a_viaduct(self):
        ways = [way(1, [(0, 50), (90, 50)], highway='primary', bridge='yes', layer='1'),
                way(2, [(45, 10), (45, 90)], railway='rail')]
        out = sp.plan_structures(structures(ways).values(), flat())
        m = only_member(out)
        self.assertEqual((m['recipe'], m['status'], out['failures']), ('viaduct', 'planned', []))
        self.assertEqual(m['fallbacks'][0]['what'], 'beam_bridge to viaduct')
        self.assertIn('unsupported span', m['fallbacks'][0]['reason'])
        self.assertTrue(any(b == m['params']['pier_block'] for x, y, z, b in m['blocks']))
        self.assertFalse(positions(m) & positions(m, 'clear_under'))

    def test_long_approach_retries_as_a_viaduct_without_overrides(self):
        st = se.to_dict(structures(ROAD_OVER_RAIL)['1'])
        st['height'] = {'status': se.MEASURED, 'top': 32}
        m = sp.plan_member(st, flat())
        self.assertEqual((m['recipe'], m['status']), ('viaduct', 'planned'))
        self.assertIn('approach', m['fallbacks'][0]['reason'])
        self.assertTrue(all(64 < j['approach'] <= m['params']['approach_max'] for j in m['joins']))
        self.assertEqual(sp.plan_member(st, flat()), m)

    def test_viaduct_retry_preserves_material_hints_and_parameter_precedence(self):
        span = structures([way(1, [(0, 50), (90, 50)], highway='primary', bridge='yes'),
                           way(2, [(45, 10), (45, 90)], railway='rail')])['1']
        approach = se.to_dict(structures(ROAD_OVER_RAIL)['1'])
        approach['height'] = {'status': se.MEASURED, 'top': 32}
        hint = {'deck_block': 'minecraft:green_concrete', 'parapet_block': 'minecraft:iron_bars'}
        for reason, st in (('unsupported span', span), ('approach', approach)):
            with self.subTest(reason=reason):
                m = only_member(sp.plan_structures(
                    [{'structure': st, 'material_hint': hint}], flat(),
                    params={'parapet_block': 'minecraft:stone_brick_wall'}))
                self.assertEqual((m['recipe'], m['status']), ('viaduct', 'planned'))
                self.assertIn(reason, m['fallbacks'][0]['reason'])
                self.assertEqual(m['params']['deck_block'], hint['deck_block'])
                self.assertEqual(m['params']['parapet_block'], 'minecraft:stone_brick_wall')
                self.assertEqual(m['material_hint'], hint)
                self.assertTrue(any(b[3] == hint['deck_block'] for b in m['blocks']))

    def test_thickened_beam_with_a_long_approach_also_retries(self):
        ways = [way(1, [(20, 50), (60, 50)], highway='primary', bridge='yes', layer='1'),
                way(2, [(40, 10), (40, 90)], railway='rail')]
        m = only_member(sp.plan_structures(structures(ways).values(),
                                           lambda x, z: 14 if x == 40 else 10))
        self.assertEqual((m['recipe'], m['status']), ('viaduct', 'planned'))
        self.assertIn('approach', m['fallbacks'][0]['reason'])

    def test_explicit_approach_limit_is_preserved_in_fallback(self):
        m = sp.plan_member(structures(ROAD_OVER_RAIL)['1'], flat(), params={'approach_max': 3})
        self.assertEqual((m['recipe'], m['status'], m['blocks']), ('viaduct', 'failed', []))
        self.assertEqual(m['params']['approach_max'], 3)
        self.assertIn('approach', m['failures'][0]['conflict'])

    def test_viaduct_approach_fallback_remains_bounded(self):
        st = se.to_dict(structures(ROAD_OVER_RAIL)['1'])
        st['height'] = {'status': se.MEASURED, 'top': 80}
        m = sp.plan_member(st, flat())
        self.assertEqual((m['recipe'], m['status'], m['blocks']), ('viaduct', 'failed', []))
        self.assertIn('256 columns', m['failures'][0]['conflict'])


class RailTests(unittest.TestCase):
    ways = [way(1, [(20, 50), (30, 50)], railway='rail', bridge='yes', layer='1'),
            way(2, [(25, 40), (25, 60)], highway='residential')]

    def ends(self, level=19, other=None):
        return {'structure-1': [
            {'track_index': 0, 'at': (20, 50), 'level': level, 'direction': 'east'},
            {'track_index': 0, 'at': (30, 50), 'level': other if other is not None else level,
             'direction': 'west'}]}

    def plan(self, ends, ground=None):
        return sp.plan_structures(structures(self.ways).values(), ground or flat(), rail_ends=ends)

    def test_rails_are_laid_at_the_recorded_level(self):
        m = only_member(self.plan(self.ends()), 'structure-1')
        # the recorded level is the rail Y; the block under the rail (the deck) is one lower
        self.assertEqual((m['status'], m['level']['top'], m['level']['rail'], m['level']['source']),
                         ('planned', 18, 19, 'rail join'))
        self.assertEqual(blocks_at(m, x=22, y=18, z=50)[0][3], m['params']['deck_block'])
        rails = {(x, z): b for x, y, z, b in m['blocks'] if y == 19 and 'rail' in b}
        self.assertEqual(sorted(x for x, _ in rails), list(range(21, 30)))
        self.assertTrue(all(z == 50 for _, z in rails))
        self.assertEqual(rails[(25, 50)], 'minecraft:rail[shape=east_west]')
        self.assertEqual({x for (x, z), b in rails.items() if 'powered_rail' in b}, {21, 29})
        for x in (21, 29):
            self.assertEqual(blocks_at(m, x=x, y=18, z=50)[0][3], 'minecraft:redstone_block')
        self.assertFalse(any(b == 'minecraft:redstone_torch' for x, y, z, b in m['blocks']))
        self.assertEqual([(j['at'], j['level'], j['direction']) for j in m['joins']],
                         [([20, 50], 19, 'east'), ([30, 50], 19, 'west')])
        self.assertTrue(all('approach' not in j for j in m['joins']))

    def test_a_recorded_rail_span_with_one_interior_column_still_plans(self):
        bridge = way(1, [(20, 50), (22, 50)], railway='rail', bridge='yes', layer='1')
        ends = [{'track_index': 0, 'at': (x, 50), 'level': 19, 'direction': direction}
                for x, direction in ((20, 'east'), (22, 'west'))]
        doc = sp.plan_structures(structures([bridge]).values(), flat(), rail_ends={'structure-1': ends})
        m = only_member(doc)
        self.assertEqual(m['status'], 'planned', doc['failures'])
        self.assertEqual([(x, y, z) for x, y, z, b in m['blocks'] if 'rail' in b], [(21, 19, 50)])
        self.assertEqual([(j['at'], j['level']) for j in m['joins']], [([20, 50], 19), ([22, 50], 19)])
        self.assertEqual(m['level']['top'], 18)

    def test_parallel_tracks_keep_recorded_ends_and_independent_power_spacing(self):
        ways = [way(1, [(20, 50), (54, 50)], railway='rail', bridge='yes', layer='1')]
        ends = [{'track_index': track, 'at': (x, z), 'level': 19, 'direction': direction}
                for track, z in enumerate((50, 53))
                for x, direction in ((20, 'east'), (54, 'west'))]
        m = only_member(sp.plan_structures(structures(ways).values(), flat(), rail_ends={'structure-1': ends},
                                           params={'max_span': 128, 'deck_thickness': 1, 'parapet': True}))
        self.assertEqual(m['status'], 'planned', m['failures'])
        cells = {(x, y, z): b for x, y, z, b in m['blocks']}
        self.assertEqual((m['level']['top'], m['level']['underside']), (18, 18))
        self.assertTrue(all(y >= 18 for x, y, z in cells))
        self.assertIn(m['params']['parapet_block'], cells.values())
        self.assertNotIn('minecraft:redstone_torch', cells.values())
        for z in (50, 53):
            self.assertEqual({x for (x, y, zz), b in cells.items() if zz == z and 'powered_rail' in b},
                             {21, 29, 37, 45, 53})
            for x in range(21, 54):
                rail = cells[(x, 19, z)]
                expected = ('minecraft:powered_rail[shape=east_west,powered=true]' if (x - 21) % 8 == 0
                            else 'minecraft:rail[shape=east_west]')
                self.assertEqual(rail, expected)
                if 'powered_rail' in rail:
                    self.assertEqual(cells[(x, 18, z)], 'minecraft:redstone_block')
            self.assertNotIn((20, 19, z), cells)
            self.assertNotIn((54, 19, z), cells)
        self.assertEqual([(j['at'], j['level'], j['direction'], j['track_index']) for j in m['joins']],
                         [(list(e['at']), e['level'], e['direction'], e['track_index']) for e in ends])

    def test_refuses_without_recorded_ends(self):
        out = self.plan(None)
        m = only_member(out, 'structure-1')
        self.assertEqual((m['status'], m['blocks']), ('failed', []))
        self.assertIn('not ready', out['failures'][0]['conflict'])

    def test_refuses_when_the_two_ends_disagree(self):
        out = self.plan(self.ends(18, 17))
        self.assertIn('disagree', out['failures'][0]['conflict'])

    def test_end_to_end_rail_bridges_pinned_to_different_levels_both_fail(self):
        ways = [way(1, [(20, 50), (30, 50)], railway='rail', bridge='yes', layer='1'),
                way(2, [(30, 50), (40, 50)], railway='rail', bridge='yes', layer='1')]

        def pair(a, b, level):
            return [{'track_index': 0, 'at': a, 'level': level, 'direction': 'east'},
                    {'track_index': 0, 'at': b, 'level': level, 'direction': 'west'}]
        ends = {'structure-1': pair((20, 50), (30, 50), 19), 'structure-2': pair((30, 50), (40, 50), 22)}
        out = sp.plan_structures(structures(ways).values(), flat(), rail_ends=ends)
        members = out['complexes'][0]['members']
        self.assertEqual([(m['status'], m['blocks']) for m in members], [('failed', [])] * 2)
        self.assertIn('pinned by its rail join', out['failures'][0]['conflict'])
        self.assertIsNotNone(out['failures'][0]['location'])

    def test_pinned_level_with_too_little_clearance_fails_at_the_road(self):
        out = self.plan(self.ends(17))
        f = out['failures'][0]
        self.assertEqual(f['location'], [25.0, 50.0])
        self.assertIn('road way 2', f['conflict'])
        self.assertEqual(only_member(out)['blocks'], [])

    def test_rail_landing_audits_recorded_formation_instead_of_cutting_ground(self):
        ends = self.ends()
        for e in ends['structure-1']:
            sign = -1 if e['direction'] == 'east' else 1
            e['continuation'] = [[e['at'][0] + sign * i, 50, 19] for i in range(9)]
        m = only_member(self.plan(ends, flat(5)))
        self.assertEqual(m['status'], 'planned', m['failures'])
        for join in m['joins']:
            audit = join['landing']
            self.assertEqual((audit['target'], audit['surface'], audit['ground'], audit['step'], audit['dip']),
                             (18, 18, 18, 0, 0))
            self.assertEqual(audit['ground_at'], join['at'])
            self.assertEqual(audit['sampled_columns'], 8)
        self.assertFalse(any('JOIN AUDIT' in s for s in m['inferences']))

    def test_missing_continuation_reports_an_unknown_dip_in_old_records(self):
        m = only_member(self.plan(self.ends()))
        self.assertTrue(all(j['landing']['step'] == 0 and j['landing']['dip'] is None for j in m['joins']))
        self.assertTrue(any('dip audit unavailable' in s for s in m['inferences']))

    def test_dip_audit_follows_a_bending_recorded_line(self):
        ends = self.ends()
        ends['structure-1'][0]['continuation'] = [[20, 50, 19], [20, 49, 19], [20, 48, 17]]
        m = only_member(self.plan(ends))
        self.assertEqual(m['joins'][0]['landing']['dip'], 2)
        self.assertEqual(m['joins'][0]['landing']['dip_at'], [20, 48])
        self.assertTrue(any('JOIN AUDIT' in s and '[20, 48]' in s for s in m['inferences']))

    def test_a_one_block_rail_step_fails_the_shared_join_audit(self):
        st = se.to_dict(structures(self.ways)['1'])
        draft = sp._Draft(st, sp.BEAM_BRIDGE, sp.resolve_params(sp.BEAM_BRIDGE, 'rail'))
        end = self.ends(level=20)['structure-1'][0]
        join = sp._rail_landing(draft, [(20, 50), (21, 50), (22, 50)], [19, 18, 19], end, 0)
        self.assertEqual(join['landing']['step'], -1)
        self.assertTrue(any('JOIN AUDIT: a 1 block step' in s for s in draft.inferences))

    def ramp(self, *, levels=(19, 21), minimum=12, length=80, reverse=False, crosses=()):
        points = [(20, 50), (20 + length, 50)]
        ends = [{'track_index': 0, 'at': p, 'level': level, 'direction': direction,
                 'min_step_run': minimum, 'run': 0}
                for p, level, direction in zip(points, levels, ('east', 'west'))]
        if reverse:
            ends.reverse()
        ways = [way(1, points, railway='rail', bridge='yes', layer='1'), *crosses]
        return only_member(sp.plan_structures(structures(ways).values(), flat(),
                           rail_ends={'structure-1': ends}, params={'pier_spacing': 8}), 'structure-1')

    def test_rail_ramps_land_flush_and_keep_line_step_spacing_in_both_directions(self):
        for levels in ((19, 21), (21, 19)):
            for reverse in (False, True):
                with self.subTest(levels=levels, reverse=reverse):
                    m = self.ramp(levels=levels, reverse=reverse)
                    self.assertEqual(m['status'], 'planned', m['failures'])
                    rails = sorted((x, y, b) for x, y, z, b in m['blocks'] if 'rail[' in b)
                    self.assertEqual((rails[0][1], rails[-1][1]), levels)
                    steps = [i for i in range(1, len(rails)) if rails[i][1] != rails[i - 1][1]]
                    self.assertEqual(len(steps), 2)
                    self.assertTrue(all(b - a >= 12 for a, b in zip(steps, steps[1:])))
                    self.assertGreaterEqual(steps[0], 12)
                    self.assertGreaterEqual(len(rails) - 1 - steps[-1], 12)
                    self.assertTrue(all(j['landing']['step'] == 0 for j in m['joins']))
                    cells = {(x, y, z): b for x, y, z, b in m['blocks']}
                    for x, y, block in rails:
                        self.assertIn((x, y - 1, 50), cells)
                        if 'powered' in block:
                            self.assertEqual(cells[x, y - 1, 50], 'minecraft:redstone_block')
                    self.assertEqual(sp._end_level(m, 0), rails[0][1] - 1)
                    self.assertEqual(sp._end_level(m, 1), rails[-1][1] - 1)

    def test_a_rail_ramp_refuses_a_grade_that_cannot_fit(self):
        m = self.ramp(minimum=100)
        self.assertEqual((m['status'], m['blocks']), ('failed', []))
        self.assertIn('gradient 1 in 100', m['failures'][0]['conflict'])

    def test_rail_ramp_clearance_is_checked_at_the_local_deck_height(self):
        m = self.ramp(levels=(17, 22), minimum=6, crosses=(
            way(2, [(23, 40), (23, 60)], highway='residential'),))
        self.assertEqual((m['status'], m['blocks']), ('failed', []))
        self.assertIn('road way 2', m['failures'][0]['conflict'])

    def test_rail_join_direction_must_meet_the_built_path(self):
        ends = self.ends()
        ends['structure-1'][0]['direction'] = 'north'
        m = only_member(self.plan(ends))
        self.assertEqual((m['status'], m['blocks']), ('failed', []))
        self.assertIn('direction', m['failures'][0]['conflict'])


class StructureRailPowerTests(unittest.TestCase):
    def lay(self, path):
        draft = sp._Draft({}, sp.BEAM_BRIDGE, {})
        for x, z in path[1:-1]:
            draft.put(x, 18, z, 'minecraft:stone')
            draft.clear.update((x, y, z) for y in range(19, 23))
        sp._structure_rails(draft, path, 18)
        self.assertFalse(any(y < 18 for x, y, z in draft.blocks))
        self.assertFalse(any(b == 'minecraft:redstone_torch' for b in draft.blocks.values()))
        for (x, y, z), block in draft.blocks.items():
            if 'powered_rail' in block:
                self.assertEqual(draft.blocks[(x, y - 1, z)], 'minecraft:redstone_block')
            if 'rail[' in block:
                self.assertNotIn((x, y, z), draft.clear)
        for x, z in (path[0], path[-1]):
            self.assertNotIn((x, 19, z), draft.blocks)
        return draft.blocks

    def test_long_straight_runs_in_both_axes_and_directions(self):
        for dx, dz, shape in ((1, 0, 'east_west'), (-1, 0, 'east_west'),
                              (0, 1, 'north_south'), (0, -1, 'north_south')):
            with self.subTest(direction=(dx, dz)):
                path = [(dx * i, dz * i) for i in range(-1, 34)]
                cells = self.lay(path)
                self.assertEqual(cells, self.lay(path))
                for i, (x, z) in enumerate(path[1:-1]):
                    block = (f'minecraft:powered_rail[shape={shape},powered=true]' if i % 8 == 0
                             else f'minecraft:rail[shape={shape}]')
                    self.assertEqual(cells[(x, 19, z)], block)
                    self.assertEqual(cells[(x, 18, z)],
                                     'minecraft:redstone_block' if i % 8 == 0 else 'minecraft:stone')

    def test_short_runs_include_a_single_interior_rail(self):
        for count in (1, 2, 7, 8):
            with self.subTest(count=count):
                cells = self.lay([(i, 0) for i in range(-1, count + 1)])
                self.assertEqual({x for (x, y, z), b in cells.items() if 'powered_rail' in b}, {0})
                self.assertEqual(sum('rail[' in b for b in cells.values()), count)

    def test_scheduled_corner_moves_forward_on_a_tie_without_changing_shapes(self):
        path = [(-1, 0)] + [(x, 0) for x in range(9)] + [(8, z) for z in range(1, 18)]
        cells = self.lay(path)
        self.assertEqual(cells[(8, 19, 0)], 'minecraft:rail[shape=south_west]')
        self.assertEqual({(x, z) for (x, y, z), b in cells.items() if 'powered_rail' in b},
                         {(0, 0), (8, 1), (8, 8), (8, 16)})
        for x in range(1, 8):
            self.assertEqual(cells[(x, 19, 0)], 'minecraft:rail[shape=east_west]')
        for z in range(1, 17):
            self.assertIn('shape=north_south', cells[(8, 19, z)])

    def test_recorded_neighbours_keep_end_corners_plain(self):
        cells = self.lay([(0, -1), (0, 0), (1, 0), (1, 1)])
        self.assertEqual(cells[(0, 19, 0)], 'minecraft:rail[shape=north_east]')
        self.assertEqual(cells[(1, 19, 0)], 'minecraft:rail[shape=south_west]')
        self.assertNotIn('minecraft:redstone_block', cells.values())


class FailureTests(unittest.TestCase):
    foot = [way(1, [(20, 50), (60, 50)], highway='footway', bridge='yes', layer='1'),
            way(2, [(40, 10), (40, 90)], railway='rail')]

    def failure(self, terrain, **params):
        out = sp.plan_structures(structures(self.foot).values(), terrain, params=params)
        m = only_member(out, 'structure-1')
        self.assertEqual((m['status'], m['blocks'], m['clear'], m['clear_under']), ('failed', [], [], []))
        self.assertTrue(out['failures'])  # one per failing end at most
        return out['failures'][0]

    def test_approach_longer_than_the_limit(self):
        f = self.failure(flat(), approach_max=3)
        self.assertIn('approach', f['conflict'])
        self.assertIsNotNone(f['location'])

    def test_deck_buried_under_ground(self):
        f = self.failure(lambda x, z: 40 if (x, z) == (30, 50) else 10)
        self.assertEqual(f['location'], [30, 50])
        self.assertIn('buried', f['conflict'])

    def test_no_terrain_at_a_bridge_end(self):
        f = self.failure(lambda x, z: None if x == 20 else 10)
        self.assertEqual(f['location'], [20, 50])

    def test_footprint_stays_inside_the_structure_volume(self):
        out = sp.plan_structures(structures(self.foot).values(), flat())
        m = only_member(out)
        top, head = m['level']['top'], m['params']['headroom']
        footprint = [tuple(c) for c in out['complexes'][0]['footprint']]
        # a tree crown beside the deck or above its headroom is outside the plan
        self.assertTrue(all(49 <= z <= 51 for _x, _y, z in footprint))
        self.assertTrue(all(10 <= y <= top + head for _x, y, _z in footprint))
        self.assertEqual(min(y for _x, y, _z in footprint), 10)  # full landing block at ground level


class TunnelTests(unittest.TestCase):
    way = [way(1, [(20, 50), (60, 50)], highway='residential', tunnel='yes', layer='-1')]
    P = {'headroom': 3, 'portal_len': 6}

    @staticmethod
    def hill(x, z):
        return min(18, 10 + 3 * max(0, min(x - 24, 56 - x)))

    def test_bore_with_partly_exposed_portals_and_covered_middle(self):
        out = sp.plan_structures(structures(self.way).values(), self.hill, params=self.P)
        m = only_member(out)
        self.assertEqual((m['recipe'], m['status']), ('tunnel', 'planned'))
        self.assertEqual((m['level']['floor_start'], m['level']['floor_end'], m['level']['cover']),
                         (10, 10, 2))
        self.assertEqual((m['level']['form'], m['level']['cover_source']), ('cut-and-cover', 'terrain'))
        roofs = {x for x, y, z, b in m['blocks'] if y == 14 and z == 50}
        self.assertEqual(roofs, set(range(26, 55)))  # open cut at both portals
        self.assertEqual(blocks_at(m, x=40, y=10, z=50)[0][3], m['params']['deck_block'])
        self.assertEqual({y for x, y, z in positions(m, 'clear') if (x, z) == (40, 50)}, {11, 12, 13})
        # the ground over the roof and beside the walls is not in the footprint
        footprint = {tuple(c) for c in out['complexes'][0]['footprint']}
        self.assertTrue(all(y <= 14 for x, y, z in footprint))
        self.assertTrue(all(47 <= z <= 53 for x, y, z in footprint))  # bore plus one wall each side
        self.assertEqual(m['joins'][0]['direction'], 'east')

    def test_classified_surface_cover_plans_a_ground_level_lined_passage(self):
        for kind in (1, 2, 3, 4):  # roof, tree, tree over roof, structure
            with self.subTest(kind=kind):
                hm = lidar()
                hm['h'][126:155, :] = 18
                hm['kind'][126:155, :] = kind
                m = only_member(sp.plan_structures(structures(self.way).values(), hm, params=self.P))
                self.assertEqual(m['status'], 'planned', m['failures'])
                self.assertEqual((m['level']['floor_start'], m['level']['floor_end']), (10, 10))
                self.assertEqual((m['level']['form'], m['level']['cover_source']),
                                 ('ground-level passage', 'lidar surface'))
                self.assertTrue(any('inferred from classified lidar surface cover' in s for s in m['inferences']))
                self.assertEqual(blocks_at(m, x=40, y=14, z=50)[0][3], m['params']['lining_block'])
                self.assertEqual(blocks_at(m, x=26, y=11, z=47)[0][3], m['params']['lining_block'])
                self.assertEqual({y for x, y, z in positions(m, 'clear') if (x, z) == (40, 50)},
                                 {11, 12, 13})
                self.assertTrue(all(y <= 14 for _x, y, _z in positions(m) | positions(m, 'clear')))

    def test_open_sky_or_unclassified_surface_is_not_cover(self):
        for surface in (10, 18):
            with self.subTest(surface=surface):
                hm = lidar()
                hm['h'][:] = surface
                m = only_member(sp.plan_structures(structures(self.way).values(), hm, params=self.P))
                self.assertEqual((m['status'], m['blocks'], m['clear']), ('failed', [], []))
                self.assertIn('terrain or classified lidar surface cover', m['failures'][0]['conflict'])

    def test_surface_cannot_fill_a_missing_terrain_sample(self):
        hm = lidar()
        hm['h'][:] = 18
        hm['kind'][:] = 1
        hm['have'][140, 150] = False
        m = only_member(sp.plan_structures(structures(self.way).values(), hm, params=self.P))
        self.assertEqual(m['status'], 'failed')
        self.assertIn('no terrain', m['failures'][0]['conflict'])

    def test_zero_cover_never_uses_the_classified_covering_block_as_lining(self):
        hm = lidar()
        hm['h'][126:155, :] = 14
        hm['kind'][126:155, :] = 1
        m = only_member(sp.plan_structures(structures(self.way).values(), hm,
                                           params={**self.P, 'cover_min': 0}))
        self.assertEqual(m['status'], 'planned', m['failures'])
        self.assertEqual(m['level']['form'], 'ground-level passage')
        self.assertTrue(all(y < 14 for x, y, z in positions(m) | positions(m, 'clear')
                            if 26 <= x <= 54))

    def test_cover_is_reduced_when_the_slope_cannot_reach_it(self):
        terrain = lambda x, z: 10 if x < 26 or x > 54 else 14  # noqa: E731
        m = only_member(sp.plan_structures(structures(self.way).values(), terrain, params=self.P))
        self.assertEqual(m['status'], 'planned')
        self.assertEqual(m['level']['cover'], 1)
        self.assertEqual(m['fallbacks'][0]['what'], 'cover reduced')
        roof = [b[1] for b in blocks_at(m, x=40, z=50) if b[3] == m['params']['lining_block']]
        self.assertEqual(len(roof), 1)
        self.assertEqual(14 - roof[0], 1)  # one block of ground over the roof

    def test_unusable_bore_fails_before_writing_and_does_not_stop_others(self):
        ways = [way(1, [(20, 50), (30, 50)], highway='residential', tunnel='yes', layer='-1'),
                way(3, [(20, 80), (60, 80)], highway='footway', bridge='yes', layer='1')]
        terrain = lambda x, z: 10 if x in (20, 30) else 12  # noqa: E731
        out = sp.plan_structures(structures(ways).values(), terrain,
                                 params={'headroom': 3, 'portal_len': 1})
        bad, good = only_member(out, 'structure-1'), only_member(out, 'structure-3')
        self.assertEqual((bad['status'], bad['blocks'], bad['clear']), ('failed', [], []))
        self.assertEqual(good['status'], 'planned')
        f = out['failures'][0]
        self.assertEqual(f['member'], 'structure-1')
        self.assertIn('cover', f['conflict'])
        self.assertIsNotNone(f['location'])

    def test_rail_tunnel_takes_its_level_from_the_joins(self):
        ways = [way(1, [(20, 50), (40, 50)], railway='rail', tunnel='yes', layer='-1')]
        ends = {'structure-1': [{'track_index': 0, 'at': (20, 50), 'level': 10, 'direction': 'east'},
                                {'track_index': 0, 'at': (40, 50), 'level': 10, 'direction': 'west'}]}
        m = only_member(sp.plan_structures(structures(ways).values(), lambda x, z: 10 if x < 24 or x > 36 else 20,
                                           rail_ends=ends, params={'portal_len': 4, 'headroom': 4}))
        self.assertEqual((m['status'], m['level']['floor_start'], m['level']['rail']), ('planned', 9, 10))
        cells = {(x, y, z): b for x, y, z, b in m['blocks']}
        self.assertEqual({x for (x, y, z), b in cells.items() if 'powered_rail' in b}, {21, 29, 37})
        for x in range(21, 40):
            expected = ('minecraft:powered_rail[shape=east_west,powered=true]' if (x - 21) % 8 == 0
                        else 'minecraft:rail[shape=east_west]')
            self.assertEqual(cells[(x, 10, 50)], expected)
            self.assertEqual(cells[(x, 9, 50)],
                             'minecraft:redstone_block' if (x - 21) % 8 == 0 else m['params']['deck_block'])
        self.assertFalse(any(y < 9 for x, y, z in cells))
        self.assertFalse(any(b == 'minecraft:redstone_torch' for b in cells.values()))
        self.assertEqual([(j['at'], j['level'], j['direction']) for j in m['joins']],
                         [([20, 50], 10, 'east'), ([40, 50], 10, 'west')])

    def test_rail_tunnel_without_cover_at_the_recorded_level_fails(self):
        ways = [way(1, [(20, 50), (40, 50)], railway='rail', tunnel='yes', layer='-1')]
        ends = {'structure-1': [{'track_index': 0, 'at': (20, 50), 'level': 10, 'direction': 'east'},
                                {'track_index': 0, 'at': (40, 50), 'level': 10, 'direction': 'west'}]}
        out = sp.plan_structures(structures(ways).values(), lambda x, z: 10 if x < 24 or x > 36 else 12,
                                 rail_ends=ends, params={'portal_len': 4, 'headroom': 4})
        self.assertEqual(only_member(out)['blocks'], [])
        self.assertIn('cover', out['failures'][0]['conflict'])


class TwinTrackTests(unittest.TestCase):
    """Side-by-side rail tunnel ways share one interior instead of walling each other off (#647)."""

    def tunnels(self, offsets=(0, 3), **params):
        ways, ends = [], {}
        for n, dz in enumerate(offsets, 1):
            z = 50 + dz
            ways.append(way(n, [(20, z), (60, z)], railway='rail', tunnel='yes', layer='-1'))
            ends[f'structure-{n}'] = [
                {'track_index': 0, 'at': (20, z), 'level': 10, 'direction': 'east'},
                {'track_index': 0, 'at': (60, z), 'level': 10, 'direction': 'west'}]
        return sp.plan_structures(structures(ways).values(), lambda x, z: 22, rail_ends=ends,
                                  params={'portal_len': 2, 'headroom': 4, **params})

    @staticmethod
    def blocks(out):
        rows = {}
        for c in out['complexes']:
            for m in c['members']:
                for x, y, z, b in m['blocks']:
                    rows.setdefault((x, y, z), []).append((m['id'], b))
        return rows

    def test_tracks_three_apart_are_one_candidate_with_both_members(self):
        ways = [way(1, [(20, 50), (60, 50)], railway='rail', tunnel='yes', layer='-1'),
                way(2, [(20, 53), (60, 53)], railway='rail', tunnel='yes', layer='-1')]
        complexes = se.connected_complexes(structures(ways).values())
        self.assertEqual([[s.osm_id for s in c] for c in complexes], [['1', '2']])

    def test_tracks_far_apart_stay_separate(self):
        ways = [way(1, [(20, 50), (60, 50)], railway='rail', tunnel='yes', layer='-1'),
                way(2, [(20, 60), (60, 60)], railway='rail', tunnel='yes', layer='-1')]
        complexes = se.connected_complexes(structures(ways).values())
        self.assertEqual([[s.osm_id for s in c] for c in complexes], [['1'], ['2']])

    def test_road_tunnels_side_by_side_are_not_grouped(self):
        ways = [way(1, [(20, 50), (60, 50)], highway='residential', tunnel='yes', layer='-1'),
                way(2, [(20, 53), (60, 53)], highway='residential', tunnel='yes', layer='-1')]
        complexes = se.connected_complexes(structures(ways).values())
        self.assertEqual(len(complexes), 2)

    def test_tracks_four_apart_group_and_five_apart_do_not(self):
        def groups(gap):
            ways = [way(1, [(20, 50), (60, 50)], railway='rail', tunnel='yes', layer='-1'),
                    way(2, [(20, 50 + gap), (60, 50 + gap)], railway='rail', tunnel='yes', layer='-1')]
            return len(se.connected_complexes(structures(ways).values()))
        self.assertEqual((groups(4), groups(5)), (1, 2))

    def test_rail_bridges_side_by_side_are_not_grouped(self):
        ways = [way(1, [(20, 50), (60, 50)], railway='rail', bridge='yes', layer='1'),
                way(2, [(20, 53), (60, 53)], railway='rail', bridge='yes', layer='1')]
        self.assertEqual(len(se.connected_complexes(structures(ways).values())), 2)

    def test_two_tracks_plan_as_one_complex_with_both_members_planned(self):
        out = self.tunnels()
        self.assertEqual(len(out['complexes']), 1)
        self.assertEqual([m['status'] for m in out['complexes'][0]['members']], ['planned', 'planned'])
        self.assertEqual(out['failures'], [])

    def test_three_tracks_share_one_interior_and_only_the_outer_walls_stand(self):
        out = self.tunnels(offsets=(0, 3, 6))
        rows = self.blocks(out)
        lining = out['complexes'][0]['members'][0]['params']['lining_block']
        self.assertEqual(len(out['complexes'][0]['members']), 3)
        self.assertEqual([k for k, v in rows.items() if len(v) > 1], [])
        walls = {z for (x, y, z), v in rows.items() if x == 40 and y == 10 and v[0][1] == lining}
        self.assertEqual(walls, {48, 58})
        rails = {z for (x, y, z), v in rows.items() if x == 40 and y == 10 and 'rail' in v[0][1]}
        self.assertEqual(rails, {50, 53, 56})

    def test_tracks_at_different_levels_each_keep_their_floor_and_no_lining_stands_inside(self):
        ways, ends = [], {}
        for n, (dz, level) in enumerate(((0, 10), (3, 12)), 1):
            z = 50 + dz
            ways.append(way(n, [(20, z), (60, z)], railway='rail', tunnel='yes', layer='-1'))
            ends[f'structure-{n}'] = [{'track_index': 0, 'at': (20, z), 'level': level, 'direction': 'east'},
                                      {'track_index': 0, 'at': (60, z), 'level': level, 'direction': 'west'}]
        out = sp.plan_structures(structures(ways).values(), lambda x, z: 30, rail_ends=ends,
                                 params={'portal_len': 2, 'headroom': 4})
        self.assertEqual(out['failures'], [])
        rows = self.blocks(out)
        lining = out['complexes'][0]['members'][0]['params']['lining_block']
        self.assertEqual([k for k, v in rows.items() if len(v) > 1], [])
        for m in out['complexes'][0]['members']:
            for x, y, z in map(tuple, m['bore']):
                self.assertNotIn(lining, [b for _w, b in rows.get((x, y, z), ())], (x, y, z))
        self.assertTrue(any('rail' in b for _w, b in rows[(40, 10, 50)]))
        self.assertTrue(any('rail' in b for _w, b in rows[(40, 12, 53)]))

    def test_a_split_out_member_keeps_every_block_of_its_own(self):
        ways = [way(1, [(20, 50), (60, 50)], railway='rail', tunnel='yes', layer='-1'),
                way(2, [(20, 53), (60, 53)], railway='rail', tunnel='yes', layer='-1')]
        found = structures(ways)
        ends = {f'structure-{n}': [{'track_index': 0, 'at': (20, z), 'level': 10, 'direction': 'east'},
                                   {'track_index': 0, 'at': (60, z), 'level': 10, 'direction': 'west'}]
                for n, z in ((1, 50), (2, 53))}
        params = {'portal_len': 2, 'headroom': 4}
        members = [{'structure': found['1']}, {'structure': found['2'], 'split_out': True}]
        out = sp.plan_structures(members, lambda x, z: 22, rail_ends=ends, params=params)
        alone = sp.plan_structures([{'structure': found['2']}], lambda x, z: 22,
                                   rail_ends={'structure-2': ends['structure-2']}, params=params)
        mine = next(m for c in out['complexes'] for m in c['members'] if m['id'] == 'structure-2')
        self.assertTrue(mine['split_out'])
        self.assertEqual(mine['blocks'], only_member(alone)['blocks'])

    def test_no_lining_stands_in_either_interior(self):
        out = self.tunnels()
        rows = self.blocks(out)
        lining = out['complexes'][0]['members'][0]['params']['lining_block']
        for m in out['complexes'][0]['members']:
            for x, y, z in map(tuple, m['bore']):
                for _who, b in rows.get((x, y, z), ()):
                    self.assertNotEqual(b, lining, (x, y, z))

    def test_the_wall_between_the_tracks_is_gone_but_the_outer_walls_stand(self):
        out = self.tunnels(offsets=(0, 3))
        rows = self.blocks(out)
        lining = out['complexes'][0]['members'][0]['params']['lining_block']
        self.assertNotIn((40, 10, 52), rows)
        self.assertNotIn((40, 11, 52), rows)
        self.assertEqual([b for _w, b in rows[(40, 10, 48)]], [lining])
        self.assertEqual([b for _w, b in rows[(40, 10, 55)]], [lining])

    def test_both_tracks_keep_their_rails(self):
        out = self.tunnels()
        rails = {(x, z) for (x, y, z), v in self.blocks(out).items() if y == 10 and any('rail' in b for _w, b in v)}
        self.assertEqual({z for x, z in rails if 30 <= x <= 50}, {50, 53})
        self.assertEqual({x for x, z in rails if z == 50}, set(range(21, 60)))
        self.assertEqual({x for x, z in rails if z == 53}, set(range(21, 60)))

    def test_overlapping_interiors_two_apart_share_floor_and_air(self):
        out = self.tunnels(offsets=(0, 2))
        rows = self.blocks(out)
        self.assertEqual([k for k, v in rows.items() if len(v) > 1], [])
        self.assertEqual({z for (x, y, z), v in rows.items() if x == 40 and y == 9}, {48, 49, 50, 51, 52, 53, 54})
        self.assertEqual({z for (x, y, z), v in rows.items() if x == 40 and y == 11}, {48, 54})

    def test_a_lone_tunnel_keeps_its_walls_and_has_a_bore_record(self):
        ways = [way(1, [(20, 50), (60, 50)], railway='rail', tunnel='yes', layer='-1')]
        ends = {'structure-1': [{'track_index': 0, 'at': (20, 50), 'level': 10, 'direction': 'east'},
                                {'track_index': 0, 'at': (60, 50), 'level': 10, 'direction': 'west'}]}
        m = only_member(sp.plan_structures(structures(ways).values(), lambda x, z: 22, rail_ends=ends,
                                           params={'portal_len': 2, 'headroom': 4}))
        cells = {(x, y, z) for x, y, z, b in m['blocks']}
        self.assertIn((40, 10, 48), cells)
        self.assertIn((40, 10, 52), cells)
        self.assertEqual({z for x, y, z in map(tuple, m['bore']) if x == 40 and y == 10}, {49, 50, 51})


class SkewedRailTests(unittest.TestCase):
    """Rails run on a 4-connected path inside the bore, however the span is aligned (#645)."""

    def tunnel(self, points, ends, terrain=None, **params):
        ways = [way(1, points, railway='rail', tunnel='yes', layer='-1')]
        ends = {'structure-1': [{'track_index': 0, 'at': at, 'level': 10, 'direction': d}
                                for at, d in ends]}
        ground = terrain or (lambda x, z: 22)
        return sp.plan_structures(structures(ways).values(), ground, rail_ends=ends,
                                  params={'portal_len': 2, 'headroom': 4, **params})

    @staticmethod
    def rail_columns(m):
        return {(x, z) for x, y, z, b in m['blocks'] if y == 10 and 'rail' in b}

    @staticmethod
    def connected(columns):
        todo, seen = [min(columns)], set()
        while todo:
            c = todo.pop()
            if c in seen:
                continue
            seen.add(c)
            todo += [n for n in ((c[0] + 1, c[1]), (c[0] - 1, c[1]), (c[0], c[1] + 1), (c[0], c[1] - 1))
                     if n in columns]
        return seen == columns

    def test_a_tunnel_whose_ends_differ_in_both_axes_plans_with_adjacent_rails(self):
        out = self.tunnel([(20, 50), (80, 66)], [((19, 50), 'east'), ((81, 66), 'west')])
        m = only_member(out)
        self.assertEqual(m['status'], 'planned', out['failures'])
        rails = self.rail_columns(m)
        self.assertGreater(len(rails), 70)
        self.assertTrue(self.connected(rails))
        self.assertEqual([(j['at'], j['level']) for j in m['joins']], [([19, 50], 10), ([81, 66], 10)])

    def test_rails_follow_a_bend_in_the_bore_instead_of_the_chord(self):
        points = [(20, 50), (50, 50), (80, 70)]
        out = self.tunnel(points, [((19, 50), 'east'), ((81, 70), 'west')])
        m = only_member(out)
        self.assertEqual(m['status'], 'planned', out['failures'])
        centre = set(sp._centre(points))
        far = [c for c in self.rail_columns(m)
               if min(max(abs(c[0] - x), abs(c[1] - z)) for x, z in centre) > 1]
        self.assertEqual(far, [])
        # the straight line between the portals would have left the bore here
        chord_z = 50 + (50 - 20) * (70 - 50) / (80 - 20)
        self.assertGreater(chord_z - 50, 3)
        self.assertTrue(self.connected(self.rail_columns(m)))

    def test_the_order_of_the_recorded_ends_does_not_matter(self):
        a = self.tunnel([(20, 50), (60, 62)], [((19, 50), 'east'), ((61, 62), 'west')])
        b = self.tunnel([(20, 50), (60, 62)], [((61, 62), 'west'), ((19, 50), 'east')])
        self.assertEqual(self.rail_columns(only_member(a)), self.rail_columns(only_member(b)))

    def test_a_rail_bridge_on_a_skewed_line_plans_with_adjacent_rails(self):
        ways = [way(1, [(20, 50), (44, 62)], railway='rail', bridge='yes', layer='1')]
        ends = {'structure-1': [{'track_index': 0, 'at': at, 'level': 19, 'direction': d}
                                for at, d in (((20, 50), 'east'), ((44, 62), 'west'))]}
        out = sp.plan_structures(structures(ways).values(), flat(), rail_ends=ends)
        m = only_member(out)
        self.assertEqual(m['status'], 'planned', out['failures'])
        rails = {(x, z) for x, y, z, b in m['blocks'] if y == 19 and 'rail' in b}
        self.assertGreater(len(rails), 24)
        self.assertTrue(self.connected(rails))

    def test_stairs_split_each_diagonal_step_and_keep_the_ends(self):
        path = [(0, 0), (1, 1), (2, 1), (3, 2)]
        out = sp._stairs(path)
        self.assertEqual((out[0], out[-1]), ((0, 0), (3, 2)))
        self.assertEqual(len(out), 6)
        self.assertTrue(all(abs(a[0] - b[0]) + abs(a[1] - b[1]) == 1 for a, b in zip(out, out[1:])))
        self.assertEqual(sp._stairs(out), out)
        self.assertEqual(sp._stairs([(0, 0), (1, 0), (1, 0), (2, 0)]), [(0, 0), (1, 0), (2, 0)])
        line = sp._stairs(sp._line((0, 0), (40, 8)))
        self.assertEqual(len(line), 40 + 8 + 1)
        # the staircase stays within a block of the straight line
        self.assertLessEqual(max(abs(z - x * 8 / 40) for x, z in line), 1.0)

    def test_a_diagonal_first_or_last_step_takes_the_corner_the_recorded_end_points_along(self):
        self.assertEqual(sp._stairs([(0, 0), (1, 1)], first='south'), [(0, 0), (0, 1), (1, 1)])
        self.assertEqual(sp._stairs([(0, 0), (1, 1)], first='east'), [(0, 0), (1, 0), (1, 1)])
        self.assertEqual(sp._stairs([(0, 0), (1, 1)], last='north'), [(0, 0), (1, 0), (1, 1)])
        self.assertEqual(sp._stairs([(0, 0), (1, 1)], last='west'), [(0, 0), (0, 1), (1, 1)])
        # a hint that is not one of the two corners is ignored
        self.assertEqual(sp._stairs([(0, 0), (1, 1)], first='north'), sp._stairs([(0, 0), (1, 1)]))

    def test_a_rail_bridge_recorded_with_a_north_south_join_on_a_45_degree_line_plans(self):
        ways = [way(1, [(20, 50), (40, 70)], railway='rail', bridge='yes', layer='1')]
        ends = {'structure-1': [{'track_index': 0, 'at': at, 'level': 19, 'direction': d}
                                for at, d in (((20, 50), 'south'), ((40, 70), 'north'))]}
        out = sp.plan_structures(structures(ways).values(), flat(), rail_ends=ends)
        self.assertEqual(only_member(out)['status'], 'planned', out['failures'])

    def test_a_cardinal_first_or_last_step_is_moved_to_agree_with_the_recorded_direction(self):
        north = [(0, 0), (0, -1), (1, -1), (1, -2), (1, -3)]
        self.assertEqual(sp._stairs(north, first='east'), [(0, 0), (1, 0), (1, -1), (1, -2), (1, -3)])
        west = [(3, 0), (3, 1), (2, 1), (1, 1), (1, 2)]
        # the last step runs south; a join recorded as east needs it to run west
        self.assertEqual(sp._stairs(west, last='east'), [(3, 0), (3, 1), (2, 1), (2, 2), (1, 2)])
        # one step each way cannot serve both ends twice: the start keeps its own
        self.assertEqual(sp._stairs([(0, 0), (0, -1), (1, -1)], first='east', last='west'),
                         [(0, 0), (1, 0), (1, -1)])
        # a direction the path never steps in stays unmet, and a straight path stays straight
        self.assertEqual(sp._stairs(north, first='west'), north)
        self.assertEqual(sp._stairs([(0, 0), (0, -1), (0, -2)], first='east'), [(0, 0), (0, -1), (0, -2)])

    def test_a_steep_rail_bridge_whose_straight_end_step_disagrees_with_the_join_plans(self):
        ways = [way(1, [(20, 70), (32, 40)], railway='rail', bridge='yes', layer='1')]
        for start, end in (('east', 'south'), ('north', 'west')):
            with self.subTest(start=start, end=end):
                ends = {'structure-1': [{'track_index': 0, 'at': at, 'level': 19, 'direction': d}
                                        for at, d in (((20, 70), start), ((32, 40), end))]}
                out = sp.plan_structures(structures(ways).values(), flat(), rail_ends=ends)
                m = only_member(out)
                self.assertEqual(m['status'], 'planned', out['failures'])
                rails = {(x, z) for x, y, z, b in m['blocks'] if y == 19 and 'rail' in b}
                self.assertEqual(len(rails), 12 + 30 - 1)
                self.assertTrue(self.connected(rails))
                for at, d in (((20, 70), start), ((32, 40), end)):
                    self.assertIn((at[0] + cellmath.FACING[d][0], at[1] + cellmath.FACING[d][1]), rails)

    def test_a_rail_join_pointing_away_from_the_span_is_still_refused(self):
        ways = [way(1, [(20, 70), (32, 40)], railway='rail', bridge='yes', layer='1')]
        ends = {'structure-1': [{'track_index': 0, 'at': at, 'level': 19, 'direction': d}
                                for at, d in (((20, 70), 'west'), ((32, 40), 'south'))]}
        out = sp.plan_structures(structures(ways).values(), flat(), rail_ends=ends)
        self.assertEqual(only_member(out)['status'], 'failed')
        self.assertIn('direction disagrees', out['failures'][0]['conflict'])

    def test_a_tunnel_leaves_each_end_along_its_recorded_join_direction(self):
        for start, end in (('east', 'south'), ('north', 'west')):
            with self.subTest(start=start, end=end):
                out = self.tunnel([(20, 70), (32, 40)], [((20, 70), start), ((32, 40), end)])
                m = only_member(out)
                self.assertEqual(m['status'], 'planned', out['failures'])
                rails = self.rail_columns(m)
                self.assertTrue(self.connected(rails))
                for at, d in (((20, 70), start), ((32, 40), end)):
                    self.assertIn((at[0] + cellmath.FACING[d][0], at[1] + cellmath.FACING[d][1]), rails)

    def test_a_tunnel_join_direction_the_path_cannot_meet_is_refused(self):
        single = [((20, 70), 'west'), ((32, 40), 'south')]
        out = self.tunnel([(20, 70), (32, 40)], single)
        self.assertEqual((only_member(out)['status'], only_member(out)['blocks']), ('failed', []))
        self.assertIn('direction disagrees', out['failures'][0]['conflict'])

        ways = [way(1, [(20, 50), (60, 50)], railway='rail', tunnel='yes', layer='-1')]
        ends = {'structure-1': [{'track_index': t, 'at': (x, z), 'level': 10, 'direction': d}
                                for t, z in ((0, 50), (1, 53))
                                for x, d in ((20, 'east'), (60, 'north' if t else 'west'))]}
        out = sp.plan_structures(structures(ways).values(), lambda x, z: 22, rail_ends=ends,
                                 params={'portal_len': 2, 'headroom': 4})
        self.assertEqual(only_member(out)['blocks'], [])
        self.assertIn('direction disagrees', out['failures'][0]['conflict'])

    def test_join_directions_that_run_parallel_tracks_into_one_column_are_refused(self):
        tracks = (((20, 50), (28, 39)), ((19, 54), (27, 43)))
        ends = {'structure-1': [{'track_index': t, 'at': at, 'level': 19, 'direction': d}
                                for t, pair in enumerate(tracks) for at, d in zip(pair, ('east', 'west'))]}
        # apart before the steps move, together after
        plain = [set(sp._stairs(sp._line(*pair))) for pair in tracks]
        moved = [set(sp._stairs(sp._line(*pair), first='east', last='west')) for pair in tracks]
        self.assertFalse(plain[0] & plain[1])
        self.assertTrue(moved[0] & moved[1])
        for tag, layer in (('tunnel', '-1'), ('bridge', '1')):
            with self.subTest(tag=tag):
                ways = [way(1, list(tracks[0]), railway='rail', layer=layer, **{tag: 'yes'})]
                out = sp.plan_structures(structures(ways).values(), lambda x, z: 30 if tag == 'tunnel' else 10,
                                         rail_ends=ends, params={'portal_len': 2, 'headroom': 4})
                self.assertEqual(only_member(out)['blocks'], [])
                self.assertIn('same column', out['failures'][0]['conflict'])

    def test_recorded_ends_a_few_columns_outside_the_bore_are_joined_to_it(self):
        out = self.tunnel([(20, 50), (60, 62)], [((16, 49), 'east'), ((64, 63), 'west')])
        m = only_member(out)
        self.assertEqual(m['status'], 'planned', out['failures'])
        rails = self.rail_columns(m)
        self.assertTrue(self.connected(rails))
        self.assertTrue(any(x < 20 for x, z in rails) and any(x > 60 for x, z in rails))

    def test_power_rails_stay_spread_along_a_realistic_skew(self):
        out = self.tunnel([(20, 50), (140, 62)], [((19, 50), 'east'), ((141, 62), 'west')])
        m = only_member(out)
        self.assertEqual(m['status'], 'planned', out['failures'])
        powered = sorted(x for x, y, z, b in m['blocks'] if y == 10 and 'powered_rail' in b)
        self.assertGreaterEqual(len(powered), 12)
        self.assertLessEqual(max(b - a for a, b in zip(powered, powered[1:])), 16)

    def test_a_tunnel_member_with_two_tracks_lays_a_connected_staircase_for_each(self):
        ways = [way(1, [(20, 50), (80, 66)], railway='rail', tunnel='yes', layer='-1')]
        ends = {'structure-1': [{'track_index': t, 'at': at, 'level': 10, 'direction': d}
                                for t, z0, z1 in ((0, 50, 66), (1, 56, 72))
                                for at, d in (((19, z0), 'east'), ((81, z1), 'west'))]}
        out = sp.plan_structures(structures(ways).values(), lambda x, z: 22, rail_ends=ends,
                                 params={'portal_len': 2, 'headroom': 4})
        m = only_member(out)
        self.assertEqual(m['status'], 'planned', out['failures'])
        self.assertGreater(len(self.rail_columns(m)), 120)

    def assert_rails_in_bore(self, m, count):
        rails = self.rail_columns(m)
        self.assertGreaterEqual(len(rails), count)
        bore = {tuple(c) for c in m['bore']}
        self.assertEqual(sorted((x, z) for x, z in rails if (x, 10, z) not in bore), [])
        lining = m['params']['lining_block']
        walled = [(x, y, z) for x, y, z, b in m['blocks'] if (x, z) in rails and y > 10 and y < 14 and b == lining]
        self.assertEqual(walled, [])

    def test_every_rail_column_of_a_diagonal_tunnel_is_inside_the_bore(self):
        m = only_member(self.tunnel([(20, 50), (36, 40)], [((19, 50), 'east'), ((37, 40), 'west')]))
        self.assertEqual(m['status'], 'planned', m['failures'])
        self.assert_rails_in_bore(m, 27)

    def test_no_wall_of_a_sharp_bend_stands_on_a_rail_column(self):
        m = only_member(self.tunnel([(20, 50), (36, 42), (34, 72)],
                                    [((19, 50), 'east'), ((35, 72), 'west')]))
        self.assertEqual(m['status'], 'planned', m['failures'])
        self.assert_rails_in_bore(m, 40)

    def test_a_one_column_bore_still_excavates_its_staircase(self):
        m = only_member(self.tunnel([(20, 50), (36, 40)], [((19, 50), 'east'), ((37, 40), 'west')],
                                    inner_half_width=0))
        self.assertEqual(m['status'], 'planned', m['failures'])
        self.assert_rails_in_bore(m, 27)

    def test_a_diagonal_road_or_water_bore_has_no_unexcavated_holes(self):
        ground = lambda x, z: 10 if (x, z) in ((20, 50), (36, 40)) else 30  # noqa: E731
        for tags, params in (({'highway': 'residential', 'tunnel': 'yes'}, {'headroom': 4}),
                             ({'waterway': 'stream', 'tunnel': 'culvert'}, {'inner_half_width': 1})):
            with self.subTest(tags=tags):
                ways = [way(1, [(20, 50), (36, 40)], layer='-1', **tags)]
                m = only_member(sp.plan_structures(structures(ways).values(), ground,
                                                   params={'portal_len': 2, **params}))
                self.assertEqual(m['status'], 'planned', m['failures'])
                floor = {(x, z) for x, y, z in map(tuple, m['bore']) if y == 10}
                holes = {(x + i, z + j) for x, z in floor for i, j in ((1, 0), (0, 1))} - floor
                self.assertEqual(sorted(
                    (x, z) for x, z in holes
                    if {(x - 1, z), (x + 1, z)} <= floor or {(x, z - 1), (x, z + 1)} <= floor), [])
                if 'waterway' in tags:
                    water = {(x, z) for x, y, z, b in m['blocks'] if b == m['params']['water_block']}
                    self.assertEqual(water, floor)

    def test_a_recorded_end_inside_the_span_starts_the_rails_there(self):
        for ends, columns in (([((25, 50), 'east'), ((61, 50), 'west')], range(26, 61)),
                              ([((19, 50), 'east'), ((55, 50), 'west')], range(20, 55))):
            with self.subTest(ends=ends):
                m = only_member(self.tunnel([(20, 50), (60, 50)], ends))
                self.assertEqual(m['status'], 'planned', m['failures'])
                self.assertEqual(sorted(self.rail_columns(m)), [(x, 50) for x in columns])

    def test_an_end_on_a_diagonal_centre_line_starts_the_rails_there_inside_the_bore(self):
        points = [(20, 50), (40, 70)]
        for ends, gone in (([((25, 55), 'east'), ((41, 70), 'west')], (22, 52)),
                           ([((19, 50), 'east'), ((35, 65), 'west')], (38, 68))):
            with self.subTest(ends=ends):
                m = only_member(self.tunnel(points, ends))
                self.assertEqual(m['status'], 'planned', m['failures'])
                self.assert_rails_in_bore(m, 25)
                self.assertNotIn(gone, self.rail_columns(m))

    def test_an_end_beside_a_diagonal_centre_line_is_not_cut_into_the_span(self):
        points = [(20, 50), (40, 70)]
        for end in ((17, 55), (18, 53)):
            with self.subTest(end=end):
                m = only_member(self.tunnel(points, [(end, 'east'), ((41, 71), 'north')]))
                self.assertEqual(m['status'], 'planned', m['failures'])
                rails = self.rail_columns(m)
                # rails run the whole centre line rather than leaving it part way along
                self.assertLessEqual(set(sp._centre(points)) - {points[0]}, rails)

    def assert_walled(self, m, points, open_columns):
        """Beside a rail at rail height, short of the way's ends, is bore, lining or the line itself."""
        lining = m['params']['lining_block']
        solid = {(x, z) for x, y, z, b in m['blocks'] if y == 10 and b == lining}
        bore = {(x, z) for x, y, z in map(tuple, m['bore']) if y == 10}
        ends = sp._end_planes(sp._centre(points))
        near = {n for c in self.rail_columns(m) for n in sp._neighbours(c)
                if all((n[0] - a[0]) * ux + (n[1] - a[1]) * uz <= 0.3 for a, ux, uz, _near in ends)}
        self.assertEqual(sorted(near - bore - solid - set(open_columns)), [])

    def test_the_leg_to_an_end_beside_a_diagonal_way_is_a_walled_part_of_the_bore(self):
        for end, behind in (((17, 55), (16, 55)), ((18, 53), (17, 53))):
            with self.subTest(end=end):
                m = only_member(self.tunnel([(20, 50), (40, 70)], [(end, 'east'), ((41, 71), 'north')]))
                self.assertEqual(m['status'], 'planned', m['failures'])
                self.assert_rails_in_bore(m, 40)
                line = [end, behind, (41, 71), (41, 72)]
                self.assert_walled(m, [(20, 50), (40, 70)], line)
                # nothing walls up the line at its recorded ends
                lining = m['params']['lining_block']
                self.assertEqual([(x, z) for x, y, z, b in m['blocks'] if b == lining and y < 14
                                  and (x, z) in line], [])

    def test_tracks_outside_the_sections_of_a_way_run_in_walled_passages(self):
        cases = (('far from a straight way', [(20, 50), (60, 50)], ((19, 44), (61, 44)), ((19, 57), (61, 57))),
                 ('beside a bent way', [(20, 50), (50, 50), (80, 70)], ((19, 50), (81, 70)), ((19, 53), (81, 73))))
        for name, points, *tracks in cases:
            with self.subTest(name):
                ways = [way(1, points, railway='rail', tunnel='yes', layer='-1')]
                ends = {'structure-1': [{'track_index': t, 'at': at, 'level': 10, 'direction': d}
                                        for t, pair in enumerate(tracks)
                                        for at, d in zip(pair, ('east', 'west'))]}
                m = only_member(sp.plan_structures(structures(ways).values(), lambda x, z: 22, rail_ends=ends,
                                                   params={'portal_len': 2, 'headroom': 4}))
                self.assertEqual(m['status'], 'planned', m['failures'])
                self.assert_rails_in_bore(m, 80)
                self.assert_walled(m, points, [c for a, b in tracks
                                       for c in (a, b, (a[0] - 1, a[1]), (b[0] + 1, b[1]))])

    def test_no_wall_of_a_diagonal_tunnel_stands_inside_another_sections_interior(self):
        for points in ([(20, 50), (50, 75)], [(20, 50), (50, 50), (80, 70)], [(20, 50), (36, 40)]):
            with self.subTest(points=points):
                ground = lambda x, z: 10 if (x, z) in (points[0], points[-1]) else 30  # noqa: E731
                ways = [way(1, points, highway='residential', tunnel='yes', layer='-1')]
                m = only_member(sp.plan_structures(structures(ways).values(), ground,
                                                   params={'portal_len': 2, 'inner_half_width': 2}))
                self.assertEqual(m['status'], 'planned', m['failures'])
                bore = {tuple(c) for c in m['bore']}
                lining = m['params']['lining_block']
                floor = m['level']['floor_start']
                self.assertEqual([(x, y, z) for x, y, z, b in m['blocks']
                                  if b == lining and y == floor + 1 and (x, y, z) in bore], [])

    def test_a_sloped_diagonal_bore_keeps_the_walls_over_its_floor_steps(self):
        road = {'highway': 'residential', 'tunnel': 'yes'}
        culvert = {'waterway': 'stream', 'tunnel': 'culvert'}
        cases = ((road, [(20, 50), (31, 73), (40, 64)], (10, 16), {'portal_len': 1, 'inner_half_width': 3},
                  (33, 14, 67)),
                 (culvert, [(20, 50), (30, 46)], (11, 6), {'portal_len': 2, 'inner_half_width': 1},
                  (26, 11, 46)))
        for tags, points, portals, params, step in cases:
            with self.subTest(points=points):
                ground = dict(zip((points[0], points[-1]), portals))
                ways = [way(1, points, layer='-1', **tags)]
                m = only_member(sp.plan_structures(structures(ways).values(),
                                                   lambda x, z: ground.get((x, z), 40), params=params))
                self.assertEqual(m['status'], 'planned', m['failures'])
                self.assertNotEqual(m['level']['floor_start'], m['level']['floor_end'])
                self.assertIn([*step, m['params']['lining_block']], [list(row) for row in m['blocks']])

    def assert_line_rails_untouched(self, out, rails):
        """The line's own rails and the formation under them are neither cleared nor written."""
        kept = {(x, y - dy, z) for x, y, z in rails for dy in (0, 1)}
        for c in out['complexes']:
            self.assertEqual(sorted({(x, y, z) for x, y, z in c['clear']} & set(rails)), [])
            for m in c['members']:
                self.assertEqual(m['status'], 'planned', m['failures'])
                self.assertEqual(sorted({(x, y, z) for x, y, z, b in m['blocks']} & kept), [])

    def test_the_lines_rails_at_and_behind_a_recorded_end_are_left_standing(self):
        cases = (([(20, 50), (60, 50)], [((20, 50), 'east'), ((60, 50), 'west')], [(20, 50), (60, 50)]),
                 ([(20, 50), (60, 50)], [((25, 50), 'east'), ((55, 50), 'west')],
                  [(x, 50) for x in [*range(20, 26), *range(55, 61)]]),
                 ([(20, 50), (40, 70)], [((25, 55), 'east'), ((41, 70), 'west')],
                  [(20 + i, 50 + i) for i in range(6)]))
        for points, ends, rails in cases:
            with self.subTest(ends=ends):
                self.assert_line_rails_untouched(self.tunnel(points, ends), [(x, 10, z) for x, z in rails])

    def test_a_recorded_continuation_is_left_standing(self):
        samples = [[25 - i, 50 if i < 3 else 49, 10] for i in range(8)]
        ways = [way(1, [(20, 50), (60, 50)], railway='rail', tunnel='yes', layer='-1')]
        ends = {'structure-1': [
            {'track_index': 0, 'at': (25, 50), 'level': 10, 'direction': 'east', 'continuation': samples},
            {'track_index': 0, 'at': (61, 50), 'level': 10, 'direction': 'west'}]}
        out = sp.plan_structures(structures(ways).values(), lambda x, z: 22, rail_ends=ends,
                                 params={'portal_len': 2, 'headroom': 4})
        self.assert_line_rails_untouched(out, [(x, y, z) for x, z, y in samples])

    def test_one_twin_tracks_interior_leaves_the_other_tracks_line_rails(self):
        ways, ends, rails = [], {}, []
        for n, z in enumerate((50, 53), 1):
            ways.append(way(n, [(20, z), (60, z)], railway='rail', tunnel='yes', layer='-1'))
            ends[f'structure-{n}'] = [
                {'track_index': 0, 'at': (20 + 5 * n, z), 'level': 10, 'direction': 'east'},
                {'track_index': 0, 'at': (60, z), 'level': 10, 'direction': 'west'}]
            rails += [(x, 10, z) for x in [*range(20, 21 + 5 * n), 60]]
        out = sp.plan_structures(structures(ways).values(), lambda x, z: 22, rail_ends=ends,
                                 params={'portal_len': 2, 'headroom': 4, 'inner_half_width': 3})
        self.assertEqual(len(out['complexes']), 1)
        self.assert_line_rails_untouched(out, rails)

    def diagonal_road(self, points, far_portal, half_width):
        ground = {points[0]: 10, points[-1]: far_portal}
        ways = [way(1, points, highway='residential', tunnel='yes', layer='-1')]
        m = only_member(sp.plan_structures(structures(ways).values(), lambda x, z: ground.get((x, z), 40),
                                           params={'portal_len': 1, 'inner_half_width': half_width}))
        self.assertEqual(m['status'], 'planned', m['failures'])
        return m

    def test_every_face_of_a_diagonal_floor_is_floor_or_wall(self):
        points = [(20, 50), (60, 62)]
        for half_width in (1, 3):
            with self.subTest(half_width=half_width):
                m = self.diagonal_road(points, 10, half_width)
                floor = {(x, z) for x, y, z in map(tuple, m['bore']) if y == 10}
                walls = {(x, z) for x, y, z, b in m['blocks'] if y == 11 and b == m['params']['lining_block']}
                # near the portals the road mouths stay open and the walls stop at ground height
                inner = [c for c in floor if all(math.dist(c, end) > 7 for end in points)]
                self.assertEqual(sorted({n for c in inner for n in sp._neighbours(c)} - floor - walls), [])

    def test_no_lining_of_a_sloped_bore_stands_in_its_air(self):
        for points, half_width in (([(20, 50), (60, 62)], 2), ([(20, 50), (31, 73), (40, 64)], 3)):
            with self.subTest(points=points):
                m = self.diagonal_road(points, 16, half_width)
                self.assertNotEqual(m['level']['floor_start'], m['level']['floor_end'])
                # the bore holds each column's floor and air; lining belongs only outside them
                bore = {tuple(c) for c in m['bore']}
                floor: dict = {}
                for x, y, z in bore:
                    floor[(x, z)] = min(y, floor.get((x, z), y))
                self.assertEqual(sorted(
                    (x, y, z) for x, y, z, b in m['blocks']
                    if b == m['params']['lining_block'] and (x, y, z) in bore and y > floor[(x, z)]), [])

    def test_an_end_recorded_inside_the_span_and_pointing_back_out_is_refused(self):
        out = self.tunnel([(20, 50), (60, 50)], [((25, 50), 'west'), ((61, 50), 'west')])
        self.assertEqual(only_member(out)['blocks'], [])
        self.assertIn('direction disagrees', out['failures'][0]['conflict'])

    def test_parallel_tracks_plan_when_a_step_moves_without_meeting(self):
        tracks = (((20, 50), (28, 39)), ((20, 58), (28, 47)))
        self.assertNotEqual(sp._stairs(sp._line(*tracks[0])),
                            sp._stairs(sp._line(*tracks[0]), first='east', last='west'))
        ways = [way(1, list(tracks[0]), railway='rail', tunnel='yes', layer='-1')]
        ends = {'structure-1': [{'track_index': t, 'at': at, 'level': 10, 'direction': d}
                                for t, pair in enumerate(tracks) for at, d in zip(pair, ('east', 'west'))]}
        out = sp.plan_structures(structures(ways).values(), lambda x, z: 30, rail_ends=ends,
                                 params={'portal_len': 2, 'headroom': 4})
        m = only_member(out)
        self.assertEqual(m['status'], 'planned', out['failures'])
        rails = self.rail_columns(m)
        for pair in tracks:
            path = sp._stairs(sp._line(*pair), first='east', last='west')[1:-1]
            self.assertLessEqual(set(path), rails)

    def test_an_axis_aligned_span_keeps_its_straight_rails(self):
        out = self.tunnel([(20, 50), (40, 50)], [((20, 50), 'east'), ((40, 50), 'west')])
        m = only_member(out)
        self.assertEqual(m['status'], 'planned', out['failures'])
        self.assertEqual(sorted(self.rail_columns(m)), [(x, 50) for x in range(21, 40)])


class CellBoundaryTests(unittest.TestCase):
    def test_bridge_and_tunnel_report_every_touched_cell(self):
        ways = [way(1, [(120, 50), (136, 50)], highway='footway', bridge='yes', layer='1'),
                way(2, [(120, 90), (136, 90)], highway='residential', tunnel='yes', layer='-1')]
        hill = lambda x, z: 10 if z < 70 or x in (120, 136) else 20  # noqa: E731
        out = sp.plan_structures(structures(ways).values(), hill, cell_size=128,
                                 params={'portal_len': 1, 'headroom': 3})
        self.assertEqual(sorted(tuple(c['cells'][0]) + tuple(c['cells'][-1]) for c in out['complexes']),
                         [(0, 0, 1, 0), (0, 0, 1, 0)])
        for c in out['complexes']:
            self.assertEqual(c['status'], 'planned', c['failures'])


class DeterminismTests(unittest.TestCase):
    def test_repeat_input_gives_an_identical_json_plan(self):
        s = list(structures(ROAD_OVER_RAIL).values())
        a = json.dumps(sp.plan_structures(s, flat()), sort_keys=True)
        b = json.dumps(sp.plan_structures(list(reversed(s)), flat()), sort_keys=True)
        self.assertEqual(a, b)


class ComplexTests(unittest.TestCase):
    def test_a_crossed_route_is_not_a_member(self):
        out = sp.plan_structures(structures(ROAD_OVER_RAIL).values(), flat())
        self.assertEqual([m['id'] for c in out['complexes'] for m in c['members']], ['structure-1'])

    def test_touching_parallel_structures_form_one_complex(self):
        ways = [way(1, [(20, 50), (40, 50)], highway='primary', bridge='yes', layer='1'),
                way(2, [(20, 54), (40, 54)], highway='footway', bridge='yes', layer='1')]
        out = sp.plan_structures(structures(ways).values(), flat())
        self.assertEqual(len(out['complexes']), 1)
        c = out['complexes'][0]
        self.assertEqual((c['id'], [j['kind'] for j in c['joins']]), ('complex-1', ['volume']))
        self.assertEqual([m['id'] for m in c['members']], ['structure-1', 'structure-2'])

    def test_plan_view_overlap_on_different_layers_does_not_join(self):
        ways = [way(1, [(20, 50), (60, 50)], highway='primary', bridge='yes', layer='1', lanes='1', width='5'),
                way(2, [(40, 40), (40, 60)], highway='footway', bridge='yes', layer='2')]
        out = sp.plan_structures(structures(ways).values(), flat())
        self.assertEqual(len(out['complexes']), 2)
        foot = only_member(out, 'structure-2')
        road = only_member(out, 'structure-1')
        # the footbridge clears the road deck by the road clearance
        self.assertEqual(foot['level']['top'], road['level']['top'] + 6)
        self.assertEqual(positions(foot) & positions(road), set())
        self.assertIn((40, 11, 50), positions(foot, 'clear_under'))

    def test_end_to_end_bridges_share_a_deck_level_and_no_approach_between_them(self):
        terrain = lambda x, z: 10 if x <= 40 else 14  # noqa: E731
        ways = [way(1, [(20, 50), (40, 50)], highway='primary', bridge='yes', layer='1'),
                way(2, [(40, 50), (60, 50)], highway='primary', bridge='yes', layer='1')]
        out = sp.plan_structures(structures(ways).values(), terrain)
        self.assertEqual(len(out['complexes']), 1)
        a, b = only_member(out, 'structure-1'), only_member(out, 'structure-2')
        self.assertEqual((a['level']['top'], b['level']['top']), (14, 14))
        self.assertEqual(a['fallbacks'][0]['what'], 'deck raised')
        self.assertEqual(out['complexes'][0]['joins'][0]['levels'],
                         {'structure-1': 14, 'structure-2': 14})
        self.assertTrue(a['joins'][1]['joined'] and b['joins'][0]['joined'])
        self.assertEqual(a['joins'][1]['approach'], 0)
        self.assertGreater(a['joins'][0]['approach'], 0)

    def test_duplicate_supports_are_dropped_and_one_clearance_envelope_remains(self):
        ways = [way(1, [(20, 50), (40, 50)], highway='primary', bridge='yes', layer='1'),
                way(2, [(40, 50), (60, 50)], highway='primary', bridge='yes', layer='1')]
        out = sp.plan_structures(structures(ways).values(), flat())
        c = out['complexes'][0]
        a, b = c['members']
        self.assertEqual(positions(a) & positions(b), set())
        self.assertTrue(c['shared'])
        self.assertTrue(all(tuple(s[:3]) in positions(a) for s in c['shared']))
        occupied = positions(a) | positions(b)
        self.assertEqual({tuple(p) for p in c['clear']} & occupied, set())

    def test_split_out_member_keeps_every_block_and_records_its_joins(self):
        ways = [way(1, [(20, 50), (40, 50)], highway='primary', bridge='yes', layer='1'),
                way(2, [(40, 50), (60, 50)], highway='primary', bridge='yes', layer='1')]
        members = [{'structure': s, 'split_out': s.osm_id == '2'}
                   for s in structures(ways).values()]
        out = sp.plan_structures(members, flat(), cell_size=128)
        a, b = out['complexes'][0]['members']
        self.assertEqual(a['blocks'] and not blocks_at(a, x=40), True)
        self.assertTrue(blocks_at(b, x=40))
        self.assertEqual((b['split_out'], b['requires']), (True, ['structure-1']))
        self.assertEqual({j['direction'] for j in b['joins']}, {'east', 'west'})
        self.assertEqual({tuple(j['cell']) for j in b['joins']}, {(0, 0)})
        self.assertTrue(all(j['level'] == b['level']['top'] for j in b['joins']))


class PinTests(unittest.TestCase):
    ways = [way(1, [(20, 50), (60, 50)], highway='primary', bridge='yes', layer='1'),
            way(2, [(40, 10), (40, 90)], railway='rail')]

    def plan(self, level):
        return sp.plan_structures(structures(self.ways).values(), flat(), params={'max_span': 80},
                                  pins={'structure-1': level})

    def test_a_pinned_member_is_built_at_exactly_the_recorded_level(self):
        m = only_member(self.plan(20), 'structure-1')
        self.assertEqual((m['status'], m['level']['top']), ('planned', 20))
        self.assertEqual({j['level'] for j in m['joins']}, {20})

    def test_a_pin_below_what_clearance_needs_fails_instead_of_lowering_the_deck(self):
        out = self.plan(12)
        self.assertEqual(only_member(out)['blocks'], [])
        self.assertIn('cannot be lowered', out['failures'][0]['conflict'])

    def test_joined_ends_are_known_before_the_first_pass(self):
        ways = [way(1, [(20, 50), (60, 50)], highway='primary', bridge='yes', layer='1'),
                way(2, [(60, 50), (100, 50)], highway='primary', bridge='yes', layer='1')]
        s = {k: se.to_dict(v) for k, v in structures(ways).items()}
        self.assertEqual(sp._closed_ends({v['id']: v for v in s.values()}),
                         {'structure-1': (1,), 'structure-2': (0,)})


def footpath(osm_id, points, **tags):
    return way(osm_id, points, bridge='yes', layer='1', **tags)


# mechanics tests count one step_count tread per block; the tread scale has its own tests
ONE_STEP_PER_BLOCK = {'steps_per_metre': 1}


def plan_one(ways, terrain=None, **kw):
    kw['params'] = {**ONE_STEP_PER_BLOCK, **(kw.get('params') or {})}
    out = sp.plan_structures(structures(ways).values(), terrain or flat(), **kw)
    return out, only_member(out)


def deck_y(member, col):
    """Top Y of the deck or stair at a column (walls and roof excluded)."""
    ys = [b[1] for b in blocks_at(member, x=col[0], z=col[1])
          if b[3] in ('minecraft:stone_bricks',) or 'stone_brick_stairs' in b[3]]
    return max(ys) if ys else None


class SlopingMemberTests(unittest.TestCase):
    """Stair flights, graded ramps, covered decks and materials (#602)."""

    def test_a_steps_way_builds_step_count_risers_between_landings(self):
        out, m = plan_one([footpath(1, [(20, 50), (27, 50)], highway='steps', step_count='5',
                                    incline='up')])
        self.assertEqual(m['status'], 'planned', out['failures'])
        row = {b[0]: b for b in blocks_at(m, z=50) if 'stairs' in b[3] or b[1] in (10, 15)
               and b[3] == 'minecraft:stone_bricks'}
        stairs = sorted((x, b[1]) for x, b in row.items() if 'stairs' in b[3])
        self.assertEqual(len(stairs), 5)
        # one block of rise per column, climbing east, from the ground at the low end
        self.assertEqual([y for _x, y in stairs], [11, 12, 13, 14, 15])
        self.assertTrue(all('facing=east' in row[x][3] for x, _y in stairs))
        self.assertEqual((m['level']['top'], m['level']['base'], m['level']['rise']), (15, 10, 5))
        self.assertEqual(m['level']['mode'], 'steps')
        self.assertEqual([j['level'] for j in m['joins']], [10, 15])
        self.assertTrue(any('step_count=5' in i for i in m['inferences']))

    def test_incline_down_puts_the_low_end_at_the_end_of_the_way(self):
        _out, m = plan_one([footpath(1, [(20, 50), (27, 50)], highway='steps', step_count='4',
                                     incline='down')])
        self.assertEqual([j['level'] for j in m['joins']], [14, 10])
        stairs = [b for b in blocks_at(m, z=50) if 'stairs' in b[3]]
        self.assertEqual(len(stairs), 4)
        self.assertTrue(all('facing=west' in b[3] for b in stairs))

    def test_without_step_count_the_rise_is_the_ground_difference_and_says_so(self):
        ground = lambda x, z: 10 + max(0, min(x - 23, 4))
        out, m = plan_one([footpath(1, [(20, 50), (28, 50)], highway='steps')], ground)
        self.assertEqual(m['level']['rise'], 4)
        self.assertTrue(any('no step_count tag' in i and 'ground difference' in i for i in m['inferences']))
        self.assertTrue(any('no incline tag' in i for i in m['inferences']))

    def test_a_flight_longer_than_the_way_is_shortened_and_reported(self):
        out, m = plan_one([footpath(1, [(20, 50), (24, 50)], highway='steps', step_count='12',
                                    incline='up')])
        self.assertEqual(m['status'], 'planned', out['failures'])
        self.assertEqual(m['level']['rise'], 4)
        self.assertTrue(any(f['what'] == 'flight shortened' for f in m['fallbacks']))

    def test_a_ramp_holds_its_grade_clearance_and_width_along_a_polyline_that_turns_back(self):
        pts = [(20, 50), (50, 50), (50, 58), (20, 58)]
        out, m = plan_one([footpath(1, pts, highway='footway', ramp='yes', incline='up')])
        self.assertEqual(m['status'], 'planned', out['failures'])
        spine = sp._centre(pts)
        levels = [deck_y(m, c) for c in spine]
        self.assertNotIn(None, levels)
        run = m['params'].get('ramp_run', 6)
        for a, b in zip(levels, levels[1:]):
            self.assertIn(b - a, (0, 1))
        for i in range(len(levels) - run):
            self.assertLessEqual(levels[i + run] - levels[i], 1, (i, levels[i:i + run + 1]))
        self.assertEqual(levels[0], 10)
        self.assertEqual(max(levels), m['level']['top'])
        self.assertGreater(m['level']['rise'], 5)
        # it doubles back: the far leg is higher than the near leg
        self.assertGreater(deck_y(m, (30, 58)), deck_y(m, (30, 50)))
        # the deck is three columns wide and its headroom is air all the way
        written = positions(m)
        clear = positions(m, 'clear')
        for c in spine[::5]:
            y = deck_y(m, c)
            for dz in (-1, 0, 1):
                col = (c[0], c[1] + dz) if c[1] in (50, 58) and 22 < c[0] < 48 else None
                if col:
                    self.assertIsNotNone(deck_y(m, col))
            for k in range(1, 4):
                self.assertNotIn((c[0], y + k, c[1]), written)
                self.assertIn((c[0], y + k, c[1]), clear)

    def test_a_numeric_incline_limits_the_ramp_grade(self):
        way_ = [footpath(1, [(20, 50), (80, 50)], highway='footway', ramp='yes', incline='5%')]
        out, m = plan_one(way_)
        self.assertEqual(m['status'], 'planned', out['failures'])
        levels = [deck_y(m, (x, 50)) for x in range(20, 81)]
        # 5% is one block per 20 columns: never steeper, whatever the default ramp_run
        for i in range(len(levels) - 20):
            self.assertLessEqual(levels[i + 20] - levels[i], 1)
        self.assertEqual(m['level']['rise'], 3)
        self.assertTrue(any('incline=5%' in i and 'per 20 columns' in i for i in m['inferences']))
        # a negative or degree incline gives the direction and magnitude too
        _o, down = plan_one([footpath(1, [(20, 50), (80, 50)], highway='footway', ramp='yes',
                                      incline='-5%')])
        self.assertEqual([j['level'] for j in down['joins']], [13, 10])
        _o, deg = plan_one([footpath(1, [(20, 50), (80, 50)], highway='footway', ramp='yes',
                                     incline='2.9\u00b0')])
        self.assertEqual(deg['level']['rise'], 3)
        # a steeper tag than the default grade does not steepen the ramp past ramp_run
        _o, steep = plan_one([footpath(1, [(20, 50), (80, 50)], highway='footway', ramp='yes',
                                       incline='50%')])
        self.assertEqual(steep['level']['rise'], sp._ramp_profile(61, 6, 4, 2)[1])

    def test_switchback_legs_closer_than_the_deck_width_narrow_the_deck(self):
        pts = [(20, 50), (50, 50), (50, 52), (20, 52)]
        out, m = plan_one([footpath(1, pts, highway='footway', ramp='yes', incline='up')])
        self.assertEqual(m['status'], 'planned', out['failures'])
        self.assertEqual(m['params']['half_width'], 0)
        narrowed = [f for f in m['fallbacks'] if f['what'] == 'deck narrowed']
        self.assertEqual(len(narrowed), 1, m['fallbacks'])
        self.assertIn('switchback legs are closer than the deck width', narrowed[0]['reason'])
        # a deck width the owner set is never narrowed: it is refused with the reason
        out, m = plan_one([footpath(1, pts, highway='footway', ramp='yes', incline='up')],
                          params={'half_width': 1})
        self.assertEqual(m['status'], 'failed')
        self.assertEqual(m['blocks'], [])
        self.assertTrue(any('switchback legs are closer than the deck width' in f['conflict']
                            for f in out['failures']))
        # the same ramp with legs eight apart plans
        _o, ok = plan_one([footpath(1, [(20, 50), (50, 50), (50, 58), (20, 58)], highway='footway',
                                    ramp='yes', incline='up')])
        self.assertEqual(ok['status'], 'planned')

    def test_turns_are_flat_landings_a_deck_width_each_side(self):
        pts = [(20, 50), (50, 50), (50, 58), (20, 58)]
        out, m = plan_one([footpath(1, pts, highway='footway', ramp='yes', incline='up')])
        self.assertEqual(m['status'], 'planned', out['failures'])
        spine = sp._centre(pts)
        levels = [deck_y(m, c) for c in spine]
        corners = sp._vertex_columns(pts)[1:-1]
        self.assertEqual(len(corners), 2)
        for k in corners:
            zone = levels[k - 2:k + 3]
            self.assertEqual(len(set(zone)), 1, (k, zone))
        self.assertTrue(any('sharp turns are flat landings' in i for i in m['inferences']))
        # a gentle bend is not a turn landing
        self.assertEqual(sp.turn_columns([(0, 0), (20, 0), (40, 8)], 1), set())
        # grade still holds through the landings
        for i in range(len(levels) - 6):
            self.assertLessEqual(levels[i + 6] - levels[i], 1)

    def test_a_stair_flight_does_not_climb_through_a_turn(self):
        pts = [(20, 50), (24, 50), (24, 64)]
        out, m = plan_one([footpath(1, pts, highway='steps', step_count='6', incline='up')])
        self.assertEqual(m['status'], 'planned', out['failures'])
        spine = sp._centre(pts)
        levels = [deck_y(m, c) for c in spine]
        corner = sp._vertex_columns(pts)[1]
        self.assertEqual(len(set(levels[corner - 2:corner + 3])), 1, levels)
        self.assertEqual(m['level']['rise'], 6)

    def test_start_and_end_level_params_anchor_the_stairs_exactly(self):
        s = se.to_dict(structures([footpath(1, [(20, 50), (27, 50)], highway='steps',
                                            step_count='5')])['1'])
        out = sp.plan_structures([{'structure': s, 'params': {'start_level': 12, 'end_level': 17}}], flat(), params=ONE_STEP_PER_BLOCK)
        m = only_member(out)
        self.assertEqual(m['status'], 'planned', out['failures'])
        self.assertEqual([j['level'] for j in m['joins']], [12, 17])
        self.assertEqual(m['level']['source'], 'level params')
        # descending the other way round: the lower anchor is the low end
        out = sp.plan_structures([{'structure': s, 'params': {'start_level': 17, 'end_level': 12}}], flat(), params=ONE_STEP_PER_BLOCK)
        self.assertEqual([j['level'] for j in only_member(out)['joins']], [17, 12])
        # a step count that disagrees with the anchors by more than a block is refused, not bent
        out = sp.plan_structures([{'structure': s, 'params': {'start_level': 12, 'end_level': 19}}], flat(), params=ONE_STEP_PER_BLOCK)
        self.assertEqual(only_member(out)['status'], 'failed')
        self.assertIn('step_count 5 (about 5 blocks at 1 steps per metre) disagrees', out['failures'][0]['conflict'])
        # one block off, the anchored levels win and the plan says so
        out = sp.plan_structures([{'structure': s, 'params': {'start_level': 12, 'end_level': 16}}], flat(), params=ONE_STEP_PER_BLOCK)
        m = only_member(out)
        self.assertEqual(m['status'], 'planned', out['failures'])
        self.assertEqual([j['level'] for j in m['joins']], [12, 16])
        self.assertTrue(any('the anchored levels win' in i for i in m['inferences']), m['inferences'])

    def test_steps_per_metre_must_be_a_positive_number(self):
        for bad in (0, -5, True, 'five'):
            with self.assertRaisesRegex(ValueError, 'steps_per_metre must be a positive number'):
                sp.resolve_params(sp.FOOTBRIDGE, 'path', {'steps_per_metre': bad})
        self.assertEqual(sp.resolve_params(sp.FOOTBRIDGE, 'path', {'steps_per_metre': 2.5})['steps_per_metre'], 2.5)

    def test_a_stair_foot_on_the_path_it_meets_is_a_landing_not_a_crossing(self):
        """St Denys: the foot of a footbridge stair shares a node with a ground path, one layer apart."""
        stairs = footpath(1, [(20, 50), (27, 50)], highway='steps', step_count='5', incline='up')
        path = way(2, [(20, 40), (20, 50), (20, 60)], highway='footway')
        out, m = plan_one([stairs, path])
        self.assertEqual(m['status'], 'planned', out['failures'])
        self.assertTrue(any(c.osm_id == '2' for c in structures([stairs, path])['1'].crosses))
        # the flight stands on the ground at its low end: it is not lifted to clear the path by its own rise
        self.assertEqual((m['level']['base'], m['level']['top']), (10, 15))
        self.assertFalse(any(f['what'] == 'deck raised' for f in m['fallbacks']), m['fallbacks'])
        self.assertTrue(any('lands on it' in i for i in m['inferences']), m['inferences'])

    def test_a_path_crossed_in_the_middle_of_a_stair_still_needs_clearance(self):
        stairs = footpath(1, [(20, 50), (34, 50)], highway='steps', step_count='5', incline='up')
        path = way(2, [(27, 40), (27, 50), (27, 60)], highway='footway')
        out, m = plan_one([stairs, path])
        self.assertEqual(m['status'], 'planned', out['failures'])
        self.assertFalse(any('lands on it' in i for i in m['inferences']), m['inferences'])

    def test_a_road_bridge_keeps_its_clearance_at_an_abutment_crossing(self):
        """The landing rule is for footbridge paths: a road or water bridge is still cleared at its ends."""
        bridge = way(1, [(20, 50), (30, 50)], highway='residential', bridge='yes', layer='1')
        crossed = way(2, [(20, 40), (20, 50), (20, 60)], highway='residential')
        out = sp.plan_structures(structures([bridge, crossed]).values(), flat())
        m = only_member(out)
        self.assertEqual(m['status'], 'planned', out['failures'])
        self.assertFalse(any('lands on it' in i for i in m['inferences']), m['inferences'])
        self.assertGreaterEqual(m['level']['top'], 10 + 5)

    def test_a_very_short_footbridge_keeps_its_clearance(self):
        bridge = footpath(1, [(20, 50), (22, 50)], highway='footway')
        crossed = way(2, [(20, 40), (20, 50), (20, 60)], highway='footway')
        _out, m = plan_one([bridge, crossed])
        self.assertFalse(any('lands on it' in i for i in m['inferences']), m['inferences'])

    def test_step_count_counts_treads_not_blocks(self):
        """OSM step_count is treads of about 0.2 m: 23 of them rise about 5 blocks, 12 about 2 (St Denys)."""
        for steps, rise in ((23, 5), (12, 2), (5, 1)):
            way_ = footpath(1, [(20, 50), (40, 50)], highway='steps', step_count=str(steps), incline='up')
            out = sp.plan_structures(structures([way_]).values(), flat())
            m = only_member(out)
            self.assertEqual(m['status'], 'planned', out['failures'])
            self.assertEqual(m['level']['rise'], rise, steps)
            self.assertTrue(any('at 5 steps per metre' in i for i in m['inferences']), m['inferences'])
        # the scale is a parameter
        out = sp.plan_structures(structures([footpath(1, [(20, 50), (40, 50)], highway='steps', step_count='10',
                                                      incline='up')]).values(), flat(),
                                 params={'steps_per_metre': 2})
        self.assertEqual(only_member(out)['level']['rise'], 5)

    def test_station_style_anchors_beat_a_step_count_that_is_a_block_off(self):
        way_ = footpath(1, [(20, 50), (40, 50)], highway='steps', step_count='12', incline='down')
        s = se.to_dict(structures([way_])['1'])
        out = sp.plan_structures([{'structure': s, 'params': {'start_level': 22, 'end_level': 21}}], flat())
        m = only_member(out)
        self.assertEqual(m['status'], 'planned', out['failures'])
        self.assertEqual([j['level'] for j in m['joins']], [22, 21])

    def test_one_anchor_fixes_that_end_and_the_rise_does_the_rest(self):
        way_ = [footpath(1, [(20, 50), (80, 50)], highway='footway', ramp='yes', incline='up')]
        s = se.to_dict(structures(way_)['1'])
        low = only_member(sp.plan_structures([{'structure': s, 'params': {'start_level': 20}}], flat()))
        self.assertEqual(low['joins'][0]['level'], 20)
        self.assertEqual(low['joins'][1]['level'], 20 + low['level']['rise'])
        high = only_member(sp.plan_structures([{'structure': s, 'params': {'end_level': 30}}], flat()))
        self.assertEqual(high['joins'][1]['level'], 30)
        self.assertEqual(high['joins'][0]['level'], 30 - high['level']['rise'])

    def test_both_anchors_fix_a_ramp_rise_or_refuse_when_the_way_is_too_short(self):
        way_ = [footpath(1, [(20, 50), (80, 50)], highway='footway', ramp='yes')]
        s = se.to_dict(structures(way_)['1'])
        m = only_member(sp.plan_structures(
            [{'structure': s, 'params': {'start_level': 10, 'end_level': 14}}], flat()))
        self.assertEqual((m['joins'][0]['level'], m['joins'][1]['level']), (10, 14))
        levels = [deck_y(m, (x, 50)) for x in range(20, 81)]
        for i in range(len(levels) - 6):
            self.assertLessEqual(levels[i + 6] - levels[i], 1)
        short = only_member(sp.plan_structures(
            [{'structure': s, 'params': {'start_level': 10, 'end_level': 40}}], flat()))
        self.assertEqual(short['status'], 'failed')
        self.assertEqual(short['blocks'], [])

    def test_level_params_on_a_level_deck_and_bad_values(self):
        s = se.to_dict(structures([footpath(1, [(20, 50), (40, 50)], highway='footway')])['1'])
        m = only_member(sp.plan_structures([{'structure': s, 'params': {'start_level': 14,
                                                                        'end_level': 14}}], flat()))
        self.assertEqual(m['level']['top'], 14)
        bad = only_member(sp.plan_structures([{'structure': s, 'params': {'start_level': 14,
                                                                          'end_level': 15}}], flat()))
        self.assertEqual(bad['status'], 'failed')
        for value in (1.5, True, '12'):
            with self.assertRaises(ValueError):
                sp.resolve_params(sp.FOOTBRIDGE, 'path', {'start_level': value})

    def test_a_ramp_between_a_stair_and_a_measured_deck_fits_the_levels_not_displaces_them(self):
        ways = [footpath(1, [(0, 0), (30, 0)], highway='steps', step_count='6'),
                footpath(2, [(30, 0), (90, 0)], highway='footway', ramp='yes'),
                footpath(3, [(90, 0), (110, 0)], highway='footway')]
        recs = [se.to_dict(structures(ways)[k]) for k in '123']
        recs[2]['height'] = {'status': 'measured', 'top': 20, 'underside': 20, 'uncertainty': 0,
                             'columns': 20, 'reason': 'test'}
        out = sp.plan_structures(recs, flat(), params=ONE_STEP_PER_BLOCK)
        self.assertFalse(out['failures'], out['failures'])
        plans = {m['id']: m for c in out['complexes'] for m in c['members']}
        self.assertEqual(plans['structure-1']['joins'][1]['level'], 16)
        self.assertEqual([j['level'] for j in plans['structure-2']['joins']], [16, 20])
        self.assertEqual(plans['structure-3']['level']['top'], 20)
        self.assertEqual(plans['structure-3']['level']['source'], 'measured')
        self.assertEqual(plans['structure-2']['level']['rise'], 4)
        for join in out['complexes'][0]['joins']:
            self.assertEqual(len(set(join['levels'].values())), 1, join)

    def test_untagged_internal_stair_does_not_lift_equal_level_decks(self):
        ways = [footpath(1, [(0, 0), (30, 0)], highway='footway'),
                footpath(2, [(30, 0), (33, 0)], highway='steps'),
                footpath(3, [(33, 0), (63, 0)], highway='footway')]
        recs = list(structures(ways).values())
        out = sp.plan_structures(recs, flat())
        self.assertFalse(out['failures'], out['failures'])
        for mid in ('structure-1', 'structure-2', 'structure-3'):
            self.assertEqual(only_member(out, mid)['level']['top'], 10)
        flight = only_member(out, 'structure-2')
        self.assertEqual(flight['level']['rise'], 0)
        self.assertTrue(any('joined neighbours set the rise to 0' in i for i in flight['inferences']))
        self.assertFalse(any('stairs' in b[3] for b in flight['blocks']))
        for join in out['complexes'][0]['joins']:
            self.assertEqual(set(join['levels'].values()), {10})
        self.assertEqual(out, sp.plan_structures(list(reversed(recs)), flat()))

    def test_internal_stair_fits_unequal_decks_without_moving_them(self):
        ways = [footpath(1, [(0, 0), (30, 0)], highway='footway'),
                footpath(2, [(30, 0), (40, 0)], highway='steps'),
                footpath(3, [(40, 0), (70, 0)], highway='footway'),
                way(4, [(55, -10), (55, 10)], railway='rail')]
        out = sp.plan_structures(structures(ways).values(), flat())
        self.assertFalse(out['failures'], out['failures'])
        self.assertEqual(only_member(out, 'structure-1')['level']['top'], 10)
        self.assertEqual(only_member(out, 'structure-3')['level']['top'], 16)
        flight = only_member(out, 'structure-2')
        self.assertEqual([j['level'] for j in flight['joins']], [10, 16])
        levels = [deck_y(flight, (x, 0)) for x in range(31, 40)]
        self.assertTrue(all(a <= b <= a + 1 for a, b in zip(levels, levels[1:])), levels)
        for join in out['complexes'][0]['joins']:
            self.assertEqual(len(set(join['levels'].values())), 1, join)

    def test_junction_landing_tracks_decks_raised_by_evidenced_approaches(self):
        ways = [footpath(1, [(0, 0), (30, 0)], highway='footway'),
                footpath(2, [(30, 0), (33, 0)], highway='steps'),
                footpath(3, [(33, 0), (63, 0)], highway='footway'),
                footpath(4, [(-10, 0), (0, 0)], highway='steps', step_count='30'),
                footpath(5, [(73, 0), (63, 0)], highway='steps', step_count='30'),
                footpath(6, [(33, 0), (33, 20)], highway='footway')]
        recs = list(structures(ways).values())
        out = sp.plan_structures(recs, flat())
        self.assertFalse(out['failures'], out['failures'])
        self.assertEqual(only_member(out, 'structure-2')['level']['rise'], 0)
        for mid in ('structure-1', 'structure-2', 'structure-3', 'structure-6'):
            self.assertEqual(only_member(out, mid)['level']['top'], 16)
        for join in out['complexes'][0]['joins']:
            self.assertEqual(len(set(join['levels'].values())), 1, join)
        self.assertEqual(out, sp.plan_structures(list(reversed(recs)), flat()))

    def test_junction_landing_retries_after_one_approach_raises_a_deck(self):
        for approach in ([(-10, 0), (0, 0)], [(73, 0), (63, 0)]):
            with self.subTest(approach=approach):
                ways = [footpath(1, [(0, 0), (30, 0)], highway='footway'),
                        footpath(2, [(30, 0), (33, 0)], highway='steps'),
                        footpath(3, [(33, 0), (63, 0)], highway='footway'),
                        footpath(4, approach, highway='steps', step_count='30')]
                recs = list(structures(ways).values())
                out = sp.plan_structures(recs, flat())
                self.assertFalse(out['failures'], out['failures'])
                for mid in ('structure-1', 'structure-2', 'structure-3'):
                    self.assertEqual(only_member(out, mid)['level']['top'], 16)
                flight = only_member(out, 'structure-2')
                self.assertEqual(flight['level']['rise'], 0)
                self.assertFalse(any(f['what'] == 'ramp not fitted' for f in flight['fallbacks']))
                for join in out['complexes'][0]['joins']:
                    self.assertEqual(len(set(join['levels'].values())), 1, join)
                self.assertEqual(out, sp.plan_structures(list(reversed(recs)), flat()))

    def test_internal_stair_preserves_explicit_evidence_and_open_stair_fallback(self):
        for tags, anchors in (({'step_count': '10'}, {}), ({'incline': 'up'}, {}),
                              ({'incline': 'down'}, {}), ({'incline': '20%'}, {}), ({'incline': '0%'}, {}),
                              ({}, {'start_level': 10}), ({}, {'end_level': 15}),
                              ({}, {'start_level': 10, 'end_level': 12})):
            with self.subTest(tags=tags, anchors=anchors):
                ways = [footpath(1, [(0, 0), (30, 0)], highway='footway'),
                        footpath(2, [(30, 0), (33, 0)], highway='steps', **tags),
                        footpath(3, [(33, 0), (63, 0)], highway='footway')]
                recs = structures(ways)
                members = [{'structure': recs[k], 'params': anchors if k == '2' else {}} for k in '123']
                out = sp.plan_structures(members, flat())
                flight = only_member(out, 'structure-2')
                self.assertFalse(out['failures'], out['failures'])
                self.assertGreater(flight['level']['rise'], 0)
                self.assertFalse(any('joined neighbours' in i for i in flight['inferences']))
        ways = [footpath(1, [(0, 0), (30, 0)], highway='footway'),
                footpath(2, [(30, 0), (33, 0)], highway='steps')]
        out = sp.plan_structures(structures(ways).values(), flat())
        self.assertEqual(only_member(out, 'structure-2')['level']['rise'], 2)
        # Equal explicit stair anchors remain an error; only inferred joins can make a landing.
        rec = structures([ways[1]])['2']
        out = sp.plan_structures([{'structure': rec, 'params': {'start_level': 12, 'end_level': 12}}], flat())
        self.assertEqual(only_member(out)['status'], 'failed')

    def test_a_ramp_too_short_for_the_joined_levels_says_so_instead_of_failing_silently(self):
        ways = [footpath(1, [(0, 0), (30, 0)], highway='steps', step_count='6'),
                footpath(2, [(30, 0), (50, 0)], highway='footway', ramp='yes'),
                footpath(3, [(50, 0), (70, 0)], highway='footway')]
        recs = [se.to_dict(structures(ways)[k]) for k in '123']
        recs[2]['height'] = {'status': 'measured', 'top': 40, 'underside': 40, 'uncertainty': 0,
                             'columns': 20, 'reason': 'test'}
        out = sp.plan_structures(recs, flat(), params=ONE_STEP_PER_BLOCK)
        ramp = next(m for c in out['complexes'] for m in c['members'] if m['id'] == 'structure-2')
        self.assertTrue(any(f['what'] == 'ramp not fitted' for f in ramp['fallbacks']), ramp['fallbacks'])

    def test_descending_stairs_follow_ground_that_does_the_climbing(self):
        ground = lambda x, z: 10 - x // 5
        out, m = plan_one([footpath(1, [(0, 0), (30, 0)], highway='steps', step_count='6',
                                    incline='-20%')], ground)
        self.assertEqual(m['status'], 'planned', out['failures'])
        self.assertEqual([j['level'] for j in m['joins']], [10, 4])
        stairs = sorted(b[0] for b in m['blocks'] if 'stairs' in b[3] and b[2] == 0)
        self.assertEqual(len(stairs), 6)
        # a riser where the ground steps up, every five columns, never buried
        self.assertEqual(stairs, [4, 9, 14, 19, 24, 29])
        self.assertTrue(all('facing=west' in b[3] for b in m['blocks'] if 'stairs' in b[3]))
        self.assertEqual({deck_y(m, (x, 0)) for x in (0, 4)}, {10})
        self.assertEqual(deck_y(m, (30, 0)), 4)
        self.assertTrue(any('follows the ground' in i for i in m['inferences']))

    def test_an_unreadable_incline_is_labelled_and_ignored(self):
        out, m = plan_one([footpath(1, [(0, 0), (30, 0)], highway='footway', ramp='yes',
                                    incline='unknown')])
        self.assertEqual(m['status'], 'planned', out['failures'])
        self.assertTrue(any("incline='unknown' is not up, down or a grade: ignored" in i
                            for i in m['inferences']))

    def test_a_ramp_over_a_road_clears_it_at_the_lowest_deck_in_the_corridor(self):
        ways = [footpath(1, [(0, 50), (60, 50)], highway='footway', ramp='yes', incline='up'),
                way(2, [(32, 10), (32, 90)], highway='primary')]
        out, m = plan_one(ways)
        self.assertEqual(m['status'], 'planned', out['failures'])
        # road surface at 10 (flat terrain 10); five blocks of air above it before any deck underside
        for x in range(29, 36):
            for z in (49, 50, 51):
                y = deck_y(m, (x, z))
                self.assertGreaterEqual(y - 1 + 1, 10 + 5 + 1, (x, z, y))
        self.assertIn((32, 15, 50), positions(m, 'clear_under'))

    def test_material_hint_sits_under_global_params_as_well_as_member_params(self):
        s = se.to_dict(structures([footpath(1, [(20, 50), (40, 50)], highway='footway')])['1'])
        hint = {'deck_block': 'minecraft:iron_block'}
        out = sp.plan_structures([{'structure': s, 'material_hint': hint}], flat(),
                                 params={'deck_block': 'minecraft:gold_block'})
        m = only_member(out)
        self.assertEqual(m['params']['deck_block'], 'minecraft:gold_block')
        self.assertEqual({b[3] for b in blocks_at(m, x=30, y=m['level']['top'])}, {'minecraft:gold_block'})
        # with no global override the hint still beats the default
        m = only_member(sp.plan_structures([{'structure': s, 'material_hint': hint}], flat()))
        self.assertEqual(m['params']['deck_block'], 'minecraft:iron_block')

    def test_ramp_landings_are_level_and_set_by_parameters(self):
        out = sp.plan_structures(
            [{'structure': se.to_dict(structures([footpath(1, [(20, 50), (50, 50)], highway='footway',
                                                           ramp='yes', incline='up')])['1']),
              'params': {'landing_every': 2, 'landing_len': 3, 'ramp_run': 4}}], flat())
        m = only_member(out)
        levels = [deck_y(m, (x, 50)) for x in range(20, 51)]
        # after every second block of rise the ramp runs level for three columns
        self.assertEqual(levels[:12], [10, 10, 10, 10, 11, 11, 11, 11, 12, 12, 12, 12])
        # then a full run of four columns again before the next rise
        self.assertEqual(levels[8:15], [12] * 7)
        self.assertEqual(levels[15], 13)
        self.assertTrue(all(b - a in (0, 1) for a, b in zip(levels, levels[1:])))

    def test_covered_adds_a_roof_and_walls_over_clear_headroom(self):
        ways = [footpath(1, [(20, 50), (40, 50)], highway='footway', covered='yes')]
        _out, m = plan_one(ways)
        top = m['level']['top']
        roof = [b for b in m['blocks'] if b[1] == top + 4]
        self.assertEqual({b[3] for b in roof}, {'minecraft:stone_bricks'})
        self.assertEqual({(b[0], b[2]) for b in roof},
                         {(x, z) for x in range(20, 41) for z in range(49, 52)})
        self.assertEqual(len(blocks_at(m, x=30, z=49)) + len(blocks_at(m, x=30, z=51)),
                         2 * (1 + 3 + 1))   # deck, three wall blocks, roof
        # the way through stays air and is still protected
        for y in range(top + 1, top + 4):
            self.assertIn((30, y, 50), positions(m, 'clear'))
            self.assertNotIn((30, y, 50), positions(m))
        self.assertTrue(any('covered=yes' in i for i in m['inferences']))
        self.assertFalse(any(b[3] == 'minecraft:stone_brick_wall' for b in m['blocks']))

    def test_roof_form_param_covers_a_deck_without_the_tag(self):
        ways = [footpath(1, [(20, 50), (40, 50)], highway='footway')]
        s = se.to_dict(structures(ways)['1'])
        m = only_member(sp.plan_structures(
            [{'structure': s, 'params': {'roof_form': 'flat', 'roof_block': 'minecraft:stone'}}], flat()))
        top = m['level']['top']
        self.assertIn((30, top + 4, 50), positions(m))
        self.assertEqual(blocks_at(m, x=30, y=top + 4, z=50)[0][3], 'minecraft:stone')
        with self.assertRaises(ValueError):
            sp.resolve_params(sp.FOOTBRIDGE, 'path', {'roof_form': 'gable'})

    def test_a_record_without_the_new_tags_plans_exactly_as_before(self):
        ways = [footpath(1, [(20, 50), (60, 50)], highway='footway'),
                way(2, [(40, 10), (40, 90)], railway='rail')]
        with_tags = structures(ways)['1']
        bare = {k: v for k, v in se.to_dict(with_tags).items() if k != 'tags'}
        a = sp.plan_structures([with_tags], flat())
        b = sp.plan_structures([bare], flat())
        self.assertEqual(a, b)
        m = only_member(a)
        self.assertNotIn('material_hint', m)
        self.assertEqual(m['level'].get('mode'), None)
        self.assertNotIn('roof_form', m['params'])

    def test_material_hint_sits_between_the_defaults_and_params(self):
        s = se.to_dict(structures([footpath(1, [(20, 50), (40, 50)], highway='footway')])['1'])
        hint = {'deck_block': 'minecraft:green_concrete', 'parapet_block': 'minecraft:iron_bars'}
        out = sp.plan_structures([{'structure': s, 'material_hint': hint,
                                   'params': {'parapet_block': 'minecraft:stone_brick_wall'}}], flat())
        m = only_member(out)
        self.assertEqual(m['params']['deck_block'], 'minecraft:green_concrete')
        self.assertEqual(m['params']['parapet_block'], 'minecraft:stone_brick_wall')
        self.assertEqual(m['material_hint'], hint)
        top = m['level']['top']
        self.assertEqual({b[3] for b in blocks_at(m, x=30, y=top)}, {'minecraft:green_concrete'})
        self.assertEqual({b[3] for b in blocks_at(m, x=30, y=top + 1)}, {'minecraft:stone_brick_wall'})
        for bad in ({'half_width': 2}, {'deck_block': 'minecraft:not_a_block'}):
            with self.assertRaises(ValueError):
                sp.plan_structures([{'structure': s, 'material_hint': bad}], flat())

    def test_a_stair_joined_to_a_higher_deck_is_raised_whole_and_meets_it(self):
        deck = se.to_dict(structures([footpath(1, [(20, 50), (40, 50)], highway='footway')])['1'])
        deck['height'] = {'status': 'measured', 'top': 13, 'underside': 13, 'uncertainty': 0,
                          'columns': 20, 'reason': 'test'}
        steps = se.to_dict(structures([footpath(2, [(40, 50), (47, 50)], highway='steps',
                                                step_count='5', incline='up')])['2'])
        out = sp.plan_structures([deck, steps], flat(), params=ONE_STEP_PER_BLOCK)
        self.assertEqual(len(out['complexes']), 1, out['failures'])
        plans = {m['id']: m for m in out['complexes'][0]['members']}
        flight = plans['structure-2']
        self.assertEqual(flight['status'], 'planned', out['failures'])
        # its low end met the deck at 13, so the whole flight rose by three
        self.assertEqual([j['level'] for j in flight['joins']], [13, 18])
        self.assertEqual(plans['structure-1']['level']['top'], 13)
        self.assertEqual(out['complexes'][0]['joins'][0]['levels'], {'structure-1': 13, 'structure-2': 13})
        self.assertFalse(any(j.get('approach') for j in flight['joins']))
        self.assertTrue(flight['joins'][0].get('joined'))

    def test_spec_validation_takes_tags_and_material_hint(self):
        import structure_feature as sf
        s = se.to_dict(structures([footpath(1, [(20, 50), (40, 50)], highway='footway',
                                             covered='yes')])['1'])
        spec = {'kind': 'structure', 'cell': [0, 0], 'n': 1, 'name': sf.structure_name([0, 0], 1),
                'members': [{'structure': s, 'material_hint': {'deck_block': 'minecraft:stone'}}]}
        self.assertEqual(sf.load_spec_dict(spec)['members'][0]['material_hint'],
                         {'deck_block': 'minecraft:stone'})
        spec['members'][0]['material_hint'] = {'ramp_run': 3}
        with self.assertRaises(ValueError):
            sf.load_spec_dict(spec)
        spec['members'][0]['material_hint'] = {}
        spec['members'][0]['structure']['tags'] = {'covered': 1}
        with self.assertRaises(ValueError):
            sf.load_spec_dict(spec)


class PathLandingTests(unittest.TestCase):
    """Path targets and full-block landings, using synthetic terrain only (#638)."""

    @staticmethod
    def member(recipe=sp.FOOTBRIDGE, terrain=None, top=20, **params):
        bridge = footpath(1, [(20, 50), (40, 50)], highway='footway')
        st = se.to_dict(structures([bridge])['1'])
        st['height'] = {'status': se.MEASURED, 'top': top}
        return sp.plan_member(st, terrain or PathLandingTests.ground, recipe=recipe, params=params)

    @staticmethod
    def ground(x, z):
        beyond = max(20 - x, x - 40)
        return 14 if beyond > 5 else 10

    def test_footbridge_and_path_bridge_land_flush_without_following_a_dip(self):
        for recipe in (sp.FOOTBRIDGE, sp.BEAM_BRIDGE):
            with self.subTest(recipe=recipe):
                m = self.member(recipe)
                self.assertEqual(m['status'], 'planned', m['failures'])
                for j in m['joins']:
                    landing = j['landing']
                    self.assertEqual((j['target'], landing['surface'], landing['step'], landing['dip']),
                                     (14, 14, 0, 0))
                    x, z = j['meets']
                    self.assertIn([x, 14, z, m['params']['deck_block']], m['blocks'])
                    direction = -1 if x < 20 else 1
                    end = 20 if x < 20 else 40
                    ys = [deck_y(m, (xx, 50)) for xx in range(end, x + direction, direction)]
                    self.assertTrue(all(y >= 14 for y in ys), ys)
                    self.assertTrue(all(abs(a - b) <= 1 for a, b in zip(ys, ys[1:])), ys)
                self.assertFalse(any('JOIN AUDIT' in line for line in m['inferences']))

    def test_ground_one_block_up_past_the_landing_gets_a_last_stair_not_a_step(self):
        def rising(x, z):
            return 15 if max(20 - x, x - 40) in (8, 9) else self.ground(x, z)

        m = self.member(terrain=rising)
        self.assertEqual(m['status'], 'planned', m['failures'])
        for which, j in enumerate(m['joins']):
            end, out = (20, -1) if which == 0 else (40, 1)
            self.assertEqual((j['approach'], j['meets']), (8, [end + out * 8, 50]))
            self.assertEqual((j['landing']['surface'], j['landing']['step'], j['landing']['dip']), (15, 0, 0))
            facing = 'west' if which == 0 else 'east'
            self.assertIn([end + out * 8, 15, 50, f"{m['params']['step_block']}[facing={facing},half=bottom]"],
                          m['blocks'])
        self.assertFalse(any('JOIN AUDIT' in line for line in m['inferences']))

    def test_a_one_column_bump_past_the_landing_is_still_reported(self):
        def bumped(x, z):
            return 15 if max(20 - x, x - 40) == 8 else self.ground(x, z)

        m = self.member(terrain=bumped)
        self.assertEqual(m['status'], 'planned', m['failures'])
        for j in m['joins']:
            self.assertEqual((j['approach'], j['landing']['surface'], j['landing']['step']), (7, 14, -1))

    def test_stair_approaches_have_half_block_traversal_steps_and_a_full_landing(self):
        for top in (10, 20):
            with self.subTest(top=top):
                m = self.member(top=top)
                self.assertEqual(m['status'], 'planned', m['failures'])
                rising = top < 14
                expected = [11, 12, 13, 14] if rising else [20, 19, 18, 17, 16, 15]
                for which, j in enumerate(m['joins']):
                    end, direction = (20, -1) if which == 0 else (40, 1)
                    stairs = []
                    heights = [top + 1.0]
                    for i in range(1, j['approach'] + 1):
                        col = end + direction * i
                        (block,) = [b for b in m['blocks'] if b[0] == col and b[2] == 50 and (
                            b[3] == m['params']['deck_block'] or 'stairs' in b[3])]
                        if 'stairs' in block[3]:
                            stairs.append(block[1])
                            facing = ('west' if which == 0 else 'east') if rising else (
                                'east' if which == 0 else 'west')
                            self.assertIn(f'facing={facing}', block[3])
                            heights.extend([block[1] + .5, block[1] + 1] if rising else
                                           [block[1] + 1, block[1] + .5])
                        else:
                            heights.append(block[1] + 1.0)
                    self.assertEqual(stairs, expected)
                    self.assertEqual(heights[-1], 15.0)
                    deltas = [b - a for a, b in zip(heights, heights[1:])]
                    self.assertTrue(all(0 <= (delta if rising else -delta) <= .5 for delta in deltas), heights)
                    self.assertIn([end + direction * (len(expected) + 1), 14, 50,
                                   m['params']['deck_block']], m['blocks'])
                    self.assertEqual((j['landing']['step'], j['landing']['dip']), (0, 0))

    def test_a_free_stair_keeps_its_tread_rise_but_stands_on_the_continuing_path(self):
        stairs = footpath(1, [(20, 50), (27, 50)], highway='steps', step_count='4', incline='up')
        out, m = plan_one([stairs], terrain=lambda x, z: 14 if x < 15 else 10)
        self.assertEqual(m['status'], 'planned', out['failures'])
        self.assertEqual((m['level']['base'], m['level']['rise'], m['level']['top']), (14, 4, 18))
        j = m['joins'][0]
        self.assertEqual((j['landing']['surface'], j['landing']['step'], j['landing']['dip']), (14, 0, 0))
        self.assertIn([j['meets'][0], 14, 50, m['params']['deck_block']], m['blocks'])
        self.assertEqual(sum('stairs' in b for x, y, z, b in m['blocks'] if z == 50 and 20 <= x <= 27), 4)

    def test_a_missing_settled_path_sample_falls_back_to_endpoint_ground(self):
        terrain = lambda x, z: 10 if 17 <= x <= 43 else None
        m = self.member(terrain=terrain, top=12, approach_max=12)
        self.assertEqual([j['target'] for j in m['joins']], [10, 10])
        self.assertTrue(all(j['landing']['surface'] == 10 for j in m['joins']))

    def test_a_high_end_audits_a_known_path_but_keeps_a_free_end_open(self):
        stairs = footpath(1, [(20, 50), (27, 50)], highway='steps', step_count='5', incline='up')
        _out, free = plan_one([stairs])
        self.assertNotIn('landing', free['joins'][1])
        path = way(2, [(27, 40), (27, 50), (27, 60)], highway='footway')
        out, m = plan_one([stairs, path])
        self.assertEqual(m['status'], 'planned', out['failures'])
        self.assertEqual((m['level']['top'], m['level']['base'], m['level']['rise']), (15, 10, 5))
        self.assertEqual(m['joins'][1]['landing']['step'], 5)
        self.assertTrue(any('5 block step at [28, 50]' in line for line in m['inferences']))

    def test_a_one_block_path_step_requires_an_actual_stair_or_slab(self):
        for block in ('minecraft:stone_bricks', 'minecraft:stone_brick_stairs[facing=east]',
                      'minecraft:stone_brick_slab[type=bottom]'):
            with self.subTest(block=block):
                d = sp._Draft({'id': 'fixture', 'carrier': 'path'}, sp.FOOTBRIDGE, {})
                d.put(0, 14, 0, block)
                join = {}
                sp._audit_landing(d, flat(13), (0, 0), 'W', 0, 14, 13, join)
                self.assertEqual(join['landing']['step'], 1)
                self.assertEqual(any('JOIN AUDIT' in line for line in d.inferences), block == 'minecraft:stone_bricks')

    def test_a_path_audit_reports_the_actual_step_and_dip_columns(self):
        def changed_path(x, z):
            return 17 if x == 12 else 10 if x == 10 else self.ground(x, z)

        m = self.member(terrain=changed_path)
        self.assertEqual(m['status'], 'planned', m['failures'])
        j = m['joins'][0]
        self.assertEqual(j['landing']['surface'], 14)
        self.assertEqual((j['landing']['step'], j['landing']['dip']), (-3, 4))
        self.assertEqual(j['landing']['ground_at'], [12, 50])
        self.assertEqual(j['landing']['dip_at'], [10, 50])
        self.assertTrue(any('3 block step at [12, 50]' in line for line in m['inferences']))
        self.assertTrue(any('ground dips 4 blocks at [10, 50]' in line for line in m['inferences']))


class RecordedFootbridgeTests(unittest.TestCase):
    """OSM way 28019377: lidar shows no deck, so the plan is a labelled inference."""

    def setUp(self):
        self.data = fixtures.load_footbridge()
        ways = list(self.data['roads']) + list(self.data['rail_ways'])
        self.s = structures(ways, self.data['ground'])

    def test_unknown_deck_gets_a_clearance_deck_not_a_measured_height(self):
        s = self.s[fixtures.FOOTBRIDGE_ID]
        out = sp.plan_structures([s], self.data['ground'])
        m = only_member(out)
        self.assertEqual(m['level']['status'], se.UNKNOWN)
        self.assertNotEqual(m['level']['source'], se.MEASURED)
        self.assertEqual(m['level']['source'], 'crossing clearance')
        self.assertTrue(any('deck height unknown' in i for i in m['inferences']))
        self.assertEqual(m['status'], 'planned', out['failures'])
        # five blocks of air over every rail crossed, taken from the DTM, not the lidar surface
        self.assertTrue(positions(m, 'clear_under'))
        self.assertGreaterEqual(m['level']['top'], 15 + 5 + 1)
        self.assertEqual(out['complexes'][0]['cells'], [[53, -33]])


class RoadBridgeTests(unittest.TestCase):
    """A road bridge takes its surface, width and clearance from the road and what it crosses (#629)."""

    def plan(self, bridge_tags, *others, params=None):
        bridge = way(1, [(20, 50), (60, 50)], highway='primary', bridge='yes', layer='1', **bridge_tags)
        found = structures([bridge, *others])
        members = [{'structure': se.to_dict(found['1']), 'params': params or {}}]
        out = sp.plan_structures(members, flat())
        return only_member(out, 'structure-1')

    def deck_blocks(self, m):
        return {b for x, y, z, b in m['blocks'] if y == m['level']['top']}

    def holes(self, m):
        top = m['level']['top']
        deck = {(x, z) for x, y, z, b in m['blocks'] if y == top and 'concrete' in b}
        xs, zs = [c[0] for c in deck], [c[1] for c in deck]
        return [(x, z) for x in range(min(xs), max(xs) + 1) for z in range(min(zs), max(zs) + 1)
                if (x, z) not in deck and ((x - 1, z) in deck and (x + 1, z) in deck
                                           or (x, z - 1) in deck and (x, z + 1) in deck)]

    def plan_line(self, points, *others, params=None, terrain=None, **tags):
        bridge = way(1, points, highway='primary', bridge='yes', layer='1', lanes='2', surface='asphalt', **tags)
        members = [{'structure': se.to_dict(structures([bridge, *others])['1']), 'params': dict(params or {})}]
        return only_member(sp.plan_structures(members, terrain or flat()), 'structure-1')

    def test_a_diagonal_deck_has_no_interior_holes(self):
        for points in ([(20, 20), (60, 60)], [(20, 20), (60, 52)], [(20, 20), (60, 38)],
                       [(20, 60), (50, 22)], [(60, 20), (30, 62)]):
            with self.subTest(points=points):
                m = self.plan_line(points)
                self.assertEqual(self.holes(m), [])

    def test_an_axis_aligned_deck_is_unchanged_by_the_hole_closing(self):
        m = self.plan_line([(20, 50), (60, 50)])
        self.assertEqual(self.holes(m), [])
        zs = {z for x, y, z, b in m['blocks'] if y == m['level']['top'] and 'concrete' in b and x == 40}
        self.assertEqual(len(zs), 7)

    def rail_cells(self, m):
        top = m['level']['top']
        return {(x, z) for x, y, z, b in m['blocks'] if y == top + 1 and ('iron_bars' in b or 'wall' in b)}

    def components(self, cells):
        """Groups joined face to face: bars, fences and walls connect only to face neighbours (#635)."""
        left, groups = set(cells), 0
        while left:
            groups += 1
            todo = [left.pop()]
            while todo:
                x, z = todo.pop()
                for n in ((x + 1, z), (x - 1, z), (x, z + 1), (x, z - 1)):
                    if n in left:
                        left.discard(n)
                        todo.append(n)
        return groups

    def test_a_road_bridge_rail_is_one_joined_line_down_each_side_at_any_angle(self):
        for points in ([(20, 50), (60, 50)], [(50, 20), (50, 60)], [(20, 20), (60, 60)], [(20, 20), (60, 38)],
                       [(20, 60), (50, 22)], [(60, 20), (30, 62)]):
            with self.subTest(points=points):
                m = self.plan_line(points)
                top = m['level']['top']
                bare = self.plan_line(points, params={'parapet': False})
                deck = {(x, z) for x, y, z, b in bare['blocks'] if y == top and 'concrete' in b}
                rail = self.rail_cells(m)
                self.assertTrue(rail)
                ties = rail - deck
                if points[0][0] != points[-1][0] and points[0][1] != points[-1][1]:
                    self.assertTrue(ties, 'a diagonal deck needs ties')
                self.assertEqual(self.components(rail), 2, 'one face-joined rail per side')
                for x, z in ties:     # a tie sits outside the deck, beside rail on both sides of the step
                    self.assertGreaterEqual(sum(n in rail - ties for n in ((x + 1, z), (x - 1, z), (x, z + 1), (x, z - 1))), 2)
                inside = [c for c in rail if all(n in deck and n not in rail for n in
                                                 ((c[0] + 1, c[1]), (c[0] - 1, c[1]), (c[0], c[1] + 1), (c[0], c[1] - 1)))]
                self.assertEqual(inside, [], 'no rail across the carriageway')

    def test_no_rail_tie_stands_out_past_a_road_mouth_or_adds_deck(self):
        for points in ([(20, 20), (60, 60)], [(60, 20), (30, 62)], [(20, 60), (50, 22)]):
            with self.subTest(points=points):
                m = self.plan_line(points)
                bare = self.plan_line(points, params={'parapet': False})
                self.assertEqual(m['level'], bare['level'])
                top = m['level']['top']
                ties = {(x, z) for x, y, z, b in m['blocks'] if 'iron_bars' in b} - \
                       {(x, z) for x, y, z, b in bare['blocks'] if y == top and 'concrete' in b}
                self.assertTrue(ties)
                (x0, z0), (x1, z1) = points
                spine = [(x0 + (x1 - x0) * i / 20, z0 + (z1 - z0) * i / 20) for i in range(21)]
                for c in ties:
                    for a, ux, uz, _near in sp._end_planes(spine):
                        self.assertLessEqual((c[0] - a[0]) * ux + (c[1] - a[1]) * uz, 0.3, c)
                old = {(x, y, z) for x, y, z, b in bare['blocks']}
                for x, y, z, b in m['blocks']:
                    if (x, y, z) not in old:
                        self.assertTrue('iron_bars' in b or (x, z) in ties, (x, y, z, b))
                    self.assertTrue(y <= top + 1 or (x, y, z) in old)

    def test_rail_ties_do_not_grow_extra_deck_through_the_seam_closer(self):
        for points in ([(20, 20), (40, 40), (60, 30)], [(20, 20), (30, 22), (40, 20), (50, 24)]):
            with self.subTest(points=points):
                m = self.plan_line(points)
                bare = self.plan_line(points, params={'parapet': False})
                ties = {(x, z) for x, y, z, b in m['blocks'] if 'iron_bars' in b} - \
                       {(x, z) for x, y, z, b in bare['blocks'] if 'concrete' in b}
                old = {(x, y, z) for x, y, z, b in bare['blocks']}
                for x, y, z, b in m['blocks']:
                    if (x, y, z) not in old:
                        self.assertTrue('iron_bars' in b or (x, z) in ties, (x, y, z, b))

    def test_rail_ties_stay_off_the_approach_strips_and_their_clearance(self):
        # a crossed road lifts the deck, so approach strips run out from each end
        for points, under in (([(20, 20), (60, 60)], [(60, 20), (20, 60)]),
                              ([(20, 60), (60, 20)], [(20, 20), (60, 60)])):
            with self.subTest(points=points):
                m = self.plan_line(points, way(2, under, highway='primary'))
                bare = self.plan_line(points, way(2, under, highway='primary'), params={'parapet': False})
                self.assertTrue(any(j['approach'] > 0 for j in m['joins']))
                top = m['level']['top']
                bars = {(x, y, z) for x, y, z, b in m['blocks'] if 'iron_bars' in b}
                bare_xz = {(x, z) for x, y, z, b in bare['blocks'] if y <= top}
                deck = {(x, z) for x, y, z, b in bare['blocks'] if y == top and 'concrete' in b}
                for x, y, z in bars:
                    if (x, z) in deck:
                        continue            # rail on the deck itself
                    self.assertNotIn((x, z), bare_xz, (x, y, z))        # a tie: never on an approach column
                    self.assertTrue(any(c in deck for c in ((x + 1, z), (x - 1, z), (x, z + 1), (x, z - 1))))
                self.assertEqual(self.holes(m), [])
                clear_bare = {tuple(c) for c in bare.get('clear', [])}
                self.assertFalse(any((x, y, z) in clear_bare for x, y, z in bars if (x, z) not in deck))

    def landing_profile(self, settle, cutting=3):
        """Plan a north-south road bridge over a crossed road with a cutting then road at ``settle`` beyond each end."""
        under = [(30, 40), (70, 40)]
        base = self.plan_line([(50, 20), (50, 60)], way(2, under, highway='primary'))
        top = base['level']['top']

        def ground(x, z):
            k = 20 - z if z < 20 else z - 60 if z > 60 else 0
            if k <= 0:
                return 10
            return top - cutting if k <= 5 else top + settle
        m = self.plan_line([(50, 20), (50, 60)], way(2, under, highway='primary'), terrain=ground)
        return m, top, ground

    def surface_along(self, m, zs):
        return [max([y for x, y, z, b in m['blocks'] if x == 50 and z == zz and 'concrete' in b] or [None]) for zz in zs]

    def test_a_road_bridge_lands_flush_on_the_road_it_joins_not_the_cutting_floor(self):
        for settle in (-1, 0, 1):
            with self.subTest(settle=settle):
                m, top, ground = self.landing_profile(settle)
                self.assertEqual(m['level']['top'], top)
                for j, zs in ((m['joins'][0], range(19, -20, -1)), (m['joins'][1], range(61, 100))):
                    target = top + settle
                    self.assertEqual(j['target'], target)
                    land = j['landing']
                    # a road one block above the ramp is met with a one block rise, so the join is flush
                    self.assertEqual(land['step'], 0, land)
                    self.assertEqual(land['dip'], 0, land)
                    ys = [y for y in self.surface_along(m, zs) if y is not None]
                    self.assertTrue(ys)
                    self.assertEqual(ys[-1], target)
                    self.assertTrue(all(y >= min(top, target) for y in ys), ys)
                    for a, b in zip([top] + ys, ys):
                        self.assertLessEqual(abs(a - b), 1, ys)

    def test_a_ramp_never_cuts_a_trench_through_a_road_already_above_it(self):
        # the road beyond is two blocks above the deck: the ramp meets it where it stands and says so
        m, top, ground = self.landing_profile(2)
        for j in m['joins']:
            self.assertEqual(j['target'], top + 2)
            self.assertEqual(j['approach'], 6, j)                  # stops at the first ground column above it
            self.assertEqual(j['landing']['step'], -2)
        audit = [i for i in m['inferences'] if 'JOIN AUDIT' in i]
        self.assertEqual(len(audit), 2, audit)
        self.assertTrue(all('2 block step' in i for i in audit))
        for x, y, z, b in m['blocks']:
            if 'concrete' in b and (z < 20 or z > 60):
                self.assertLessEqual(y, max(top, ground(x, z)), (x, y, z))

    def test_a_road_settling_far_above_the_deck_keeps_the_old_approach_and_says_why(self):
        m, top, ground = self.landing_profile(8)
        self.assertEqual(m['status'], 'planned')
        self.assertEqual([j.get('target') for j in m['joins']], [None, None])
        self.assertEqual(len([i for i in m['inferences'] if 'deck level looks wrong' in i]), 2)

    def test_a_landing_audit_is_clean_when_flush(self):
        m, top, ground = self.landing_profile(0)
        self.assertFalse([i for i in m['inferences'] if 'JOIN AUDIT' in i])
        self.assertTrue([i for i in m['inferences'] if i.startswith('landing at')])

    def test_the_landing_target_is_the_median_ground_past_the_abutment_and_needs_enough_ground(self):
        north = sp._axis(0, -1)
        col = (50, 20)
        known = lambda x, z: {26: 1, 27: 5, 28: 9, 29: 9, 30: 9, 31: 20}.get(20 - z, None) if z < 20 else 10  # noqa: E731
        self.assertIsNone(sp._landing_target(lambda x, z: None, col, north))
        self.assertIsNone(sp._landing_target(known, col, north))
        self.assertEqual(sp._landing_target(lambda x, z: 12 if z < 14 else 30, col, north), 12)
        ragged = lambda x, z: [5, 16, 17, 17, 17, 40, 17, 17, 17][(20 - z) - 6] if 6 <= 20 - z <= 14 else None  # noqa: E731
        self.assertEqual(sp._landing_target(ragged, col, north), 17)

    def aligned_plan(self, continuing=True):
        """A bridge from (50, 20) to (50, 60) over a crossed road; the same road carries on diagonally at each end."""
        tags = {'ref': 'A1', 'name': 'Long Way'}
        under = way(2, [(30, 40), (70, 40)], highway='primary')
        ways = [under]
        if continuing:
            ways += [way(3, [(50, 20), (20, -10)], highway='primary', **tags),
                     way(4, [(50, 60), (80, 90)], highway='primary', **tags)]
        return self.plan_line([(50, 20), (50, 60)], *ways, **tags)

    def test_a_landing_is_laid_along_the_road_it_continues_into(self):
        m = self.aligned_plan()
        self.assertEqual([j.get('aligned') for j in m['joins']], [True, True])
        hw = m['params']['half_width']
        north, south = [(50, 20), (20, -10)], [(50, 60), (80, 90)]
        top = m['level']['top']
        for j, polyline in zip(m['joins'], (north, south)):
            self.assertGreater(j['approach'], 3, j)
            cols = {(x, z) for x, y, z, b in m['blocks'] if 'concrete' in b and y <= top
                    and (z < 20 if polyline is north else z > 60)}
            self.assertTrue(cols)
            worst = max(min(cellmath.segment_distance((x + .5, z + .5), a, b)[0]
                            for a, b in zip(polyline, polyline[1:])) for x, z in cols)
            self.assertLessEqual(worst, hw + 1.5, worst)

    def test_an_aligned_landing_places_the_surface_the_audit_reports_at_the_meeting_cell(self):
        # each strip cell takes the level of its own row, not of an earlier row whose round cap reached it
        m = self.aligned_plan()
        placed = {(x, z): y for x, y, z, b in m['blocks'] if 'concrete' in b}
        for j in m['joins']:
            land = j['landing']
            self.assertEqual(placed[tuple(land['at'])], land['surface'], (land, j))
            self.assertEqual(land['step'], land['surface'] - land['ground'])
            self.assertLessEqual(abs(land['step']), 1, land)

    def test_without_a_continuing_road_the_landing_stays_a_squared_strip_along_the_axis(self):
        m = self.aligned_plan(continuing=False)
        self.assertEqual([j.get('aligned') for j in m['joins']], [None, None])
        hw = m['params']['half_width']
        cols = {(x, z) for x, y, z, b in m['blocks'] if 'concrete' in b and (z < 20 or z > 60)}
        self.assertTrue(cols)
        self.assertTrue(all(abs(x - 50) <= hw for x, z in cols), sorted(cols)[:6])

    def test_a_continuing_road_that_turns_back_toward_the_deck_is_not_followed(self):
        st = {'crosses': [{'carrier': 'road', 'osm_id': '3', 'layer': 0, 'at': [50.0, 20.0], 'ref': 'A1',
                           'points': [[50.0, 20.0], [50.0, 40.0]]}],
              'carrier': 'road', 'layer': 1, 'start': [50, 20], 'end': [50, 60], 'tags': {'ref': 'A1'}}
        self.assertIsNone(sp._continuing_path(st, (50, 20), (50, 21), 20))
        away = {**st, 'crosses': [{**st['crosses'][0], 'points': [[50.0, 20.0], [50.0, 0.0]]}]}
        path = sp._continuing_path(away, (50, 20), (50, 21), 20)
        self.assertEqual(path[0], (50.0, 20.0))
        self.assertAlmostEqual(path[5][1], 15.0)

    def test_a_rail_tie_uses_the_other_cell_when_one_is_refused_and_none_when_both_are(self):
        edge = {(0, 0), (1, 1)}               # a diagonal step; the deck lies to the +x, -z side
        deck = {(0, 0), (1, 1), (1, 0)}
        level = lambda c: 5                   # noqa: E731
        self.assertEqual(sp._rail_links(edge, deck, level, lambda a, c: False), {(0, 1): 5})
        self.assertEqual(sp._rail_links(edge, deck, level, lambda a, c: c == (0, 1)), {})
        self.assertEqual(sp._rail_links(edge | {(0, 1)}, deck, level, lambda a, c: False), {})  # already face-joined
        self.assertEqual(sp._rail_links(edge, deck, lambda c: c[0], lambda a, c: False), {})    # different levels

    def test_a_rail_tie_never_goes_on_a_column_that_already_holds_a_block(self):
        class Draft:
            p = {'deck_block': 'minecraft:gray_concrete', 'parapet_block': 'minecraft:iron_bars'}

            def __init__(self, blocks):
                self.blocks, self.clear = dict(blocks), set()

            def put(self, x, y, z, block, *, override=True):
                if override or (x, y, z) not in self.blocks:
                    self.blocks[(x, y, z)] = block
        edge, deck = {(10, 10), (11, 11)}, {(10, 10), (11, 11), (11, 10)}
        at = {(10, 10): 10, (11, 11): 11}
        spine = [(10 + i, 10 + i) for i in range(21)]
        free = Draft({})
        sp._tie_rail(free, edge, deck, lambda c: 5, at, spine)
        self.assertEqual({(x, z) for x, y, z in free.blocks}, {(10, 11)})
        busy = Draft({(10, 4, 11): 'minecraft:gray_concrete'})      # an approach strip column
        sp._tie_rail(busy, edge, deck, lambda c: 5, at, spine)
        self.assertEqual({(x, z) for x, y, z in busy.blocks}, {(10, 11)})
        self.assertNotIn('minecraft:iron_bars', busy.blocks.values())

    def test_a_bridge_that_doubles_back_past_its_start_keeps_its_rail_on_both_legs(self):
        # the return leg runs on past x=20, behind the start's end plane
        m = self.plan_line([(20, 20), (50, 20), (50, 32), (10, 32)])
        top = m['level']['top']
        deck = {(x, z) for x, y, z, b in m['blocks'] if y == top and 'concrete' in b}
        rail = self.rail_cells(m)
        for x in range(12, 20):
            sides = {z for z in range(25, 40) if (x, z) in deck and ((x, z - 1) not in deck or (x, z + 1) not in deck)}
            self.assertTrue(sides, x)
            self.assertTrue(sides <= {z for (xx, z) in rail if xx == x}, (x, sorted(sides)))

    def test_a_ramp_that_doubles_back_keeps_its_parapet_on_the_return_leg(self):
        out, m = plan_one([footpath(1, [(20, 50), (50, 50), (50, 60), (14, 60)], highway='footway',
                                    ramp='yes', incline='up')])
        self.assertEqual(m['status'], 'planned', out['failures'])
        walls = {(x, z) for x, y, z, b in m['blocks'] if 'stone_brick_wall' in b}
        for x in range(14, 20):
            self.assertIn((x, 59), walls)
            self.assertIn((x, 61), walls)

    def test_the_rail_leaves_both_road_mouths_open(self):
        m = self.plan_line([(20, 50), (60, 50)])
        rail = self.rail_cells(m)
        for x in (20, 60):
            self.assertEqual({z for (xx, z) in rail if xx == x} & {49, 50, 51}, set())

    def test_a_road_bridge_rail_is_iron_bars_and_a_footbridge_keeps_its_wall(self):
        road = self.plan_line([(20, 50), (60, 50)])
        self.assertTrue(any('iron_bars' in b for x, y, z, b in road['blocks']))
        self.assertFalse(any('stone_brick_wall' in b for x, y, z, b in road['blocks']))
        out, foot = plan_one([footpath(1, [(20, 50), (60, 50)], highway='footway')])
        self.assertTrue(any('stone_brick_wall' in b for x, y, z, b in foot['blocks']))

    def test_an_explicit_parapet_block_wins_on_a_road_bridge(self):
        bridge = way(1, [(20, 50), (60, 50)], highway='primary', bridge='yes', layer='1')
        members = [{'structure': se.to_dict(structures([bridge])['1']),
                    'params': {'parapet_block': 'minecraft:oak_fence'}}]
        m = only_member(sp.plan_structures(members, flat()), 'structure-1')
        self.assertTrue(any('oak_fence' in b for x, y, z, b in m['blocks']))
        self.assertFalse(any('iron_bars' in b for x, y, z, b in m['blocks']))

    def test_a_diagonal_road_bridge_with_approaches_has_no_seam_holes(self):
        # a crossed road lifts the deck well above the ground, so approach strips run out from each end
        for points, under in (([(20, 20), (60, 60)], [(60, 20), (20, 60)]),
                              ([(20, 60), (60, 20)], [(20, 20), (60, 60)])):
            with self.subTest(points=points):
                m = self.plan_line(points, way(2, under, highway='primary'))
                self.assertTrue(any(j['approach'] > 0 for j in m['joins']), m['joins'])
                self.assertEqual(self.holes(m), [])

    def test_the_deck_is_the_road_surface_not_stone(self):
        m = self.plan({'surface': 'asphalt'})
        self.assertIn('minecraft:gray_concrete', self.deck_blocks(m))
        self.assertNotIn('minecraft:stone', self.deck_blocks(m))
        self.assertTrue(any('matches the road' in i for i in m['inferences']), m['inferences'])

    def test_an_untagged_road_is_painted_tarmac_and_a_paved_one_as_paving(self):
        self.assertIn('minecraft:gray_concrete', self.deck_blocks(self.plan({})))
        self.assertIn('minecraft:light_gray_concrete', self.deck_blocks(self.plan({'surface': 'paving_stones'})))

    def test_a_surface_with_no_road_paint_keeps_the_recipe_block(self):
        self.assertIn('minecraft:stone', self.deck_blocks(self.plan({'surface': 'gravel'})))

    def test_an_explicit_deck_block_wins(self):
        m = self.plan({'surface': 'asphalt'}, params={'deck_block': 'minecraft:stone_bricks'})
        self.assertIn('minecraft:stone_bricks', self.deck_blocks(m))
        self.assertFalse(any('matches the road' in i for i in m['inferences']), m['inferences'])

    def test_a_footbridge_keeps_its_own_block(self):
        foot = footpath(1, [(20, 50), (40, 50)], highway='footway', surface='asphalt')
        out, m = plan_one([foot])
        self.assertEqual(m['params']['deck_block'], 'minecraft:stone_bricks')

    def test_the_deck_is_as_wide_as_the_road_lanes(self):
        self.assertEqual(self.plan({'lanes': '2', 'width': '4'})['params']['half_width'], 3)
        self.assertEqual(self.plan({'lanes': '4'})['params']['half_width'], 6)

    def test_a_road_it_continues_into_widens_the_deck(self):
        wide = way(2, [(60, 50), (80, 70)], highway='primary', lanes='3', ref='A1', name='Long Way')
        m = self.plan({'lanes': '2', 'ref': 'A1', 'name': 'Long Way'}, wide)
        self.assertEqual(m['params']['half_width'], 4)
        self.assertTrue(any('continues into' in i for i in m['inferences']), m['inferences'])

    def test_a_different_road_at_the_end_does_not_widen_it(self):
        other = way(2, [(60, 50), (80, 70)], highway='primary', lanes='3', ref='B2', name='Other Way')
        m = self.plan({'lanes': '2', 'ref': 'A1', 'name': 'Long Way'}, other)
        self.assertEqual(m['params']['half_width'], 3)

    def test_an_untagged_road_deck_is_seven_columns_wide(self):
        # two default lanes of three blocks need seven columns; the old five-column deck was narrower
        m = self.plan({})
        self.assertEqual(m['params']['half_width'], 3)
        self.assertEqual(len({z for x, y, z, b in m['blocks'] if y == m['level']['top'] and x == 40
                              and 'concrete' in b}), 7)

    def test_a_blank_or_numeric_crossed_width_does_not_crash_the_evidence(self):
        for width in (' ', 9):
            found = structures([way(1, [(20, 50), (60, 50)], highway='primary', bridge='yes', layer='1'),
                                way(2, [(40, 30), (40, 70)], highway='service', width=width)])
            self.assertEqual(len(se.to_dict(found['1'])['crosses']), 1, width)

    def test_a_junk_width_is_ignored(self):
        for width in ('-3', 'wide'):
            m = self.plan({'width': width})
            self.assertEqual(m['status'], 'planned', width)
            self.assertEqual(m['params']['half_width'], 3, width)

    def test_lanes_with_a_second_value_use_the_first(self):
        self.assertEqual(self.plan({'lanes': '4;3'})['params']['half_width'], 6)

    def test_a_viaduct_keeps_the_road_surface_and_width(self):
        bridge = way(1, [(20, 50), (60, 50)], highway='primary', bridge='yes', layer='1', lanes='2',
                     surface='asphalt')
        members = [{'structure': se.to_dict(structures([bridge])['1']), 'recipe': sp.VIADUCT}]
        m = only_member(sp.plan_structures(members, flat()), 'structure-1')
        self.assertEqual((m['recipe'], m['params']['half_width'], m['params']['deck_block']),
                         ('viaduct', 3, 'minecraft:gray_concrete'))

    def test_an_explicit_under_clearance_beats_a_height_limit(self):
        low = way(2, [(40, 30), (40, 70)], highway='service', maxheight='3')
        base = self.plan({}, low)['level']['top']
        wide = self.plan({}, low, params={'under_clearance': 7})['level']['top']
        self.assertEqual(wide - base, 4)

    def test_a_posted_limit_on_a_crossed_path_sets_its_clearance(self):
        low = way(2, [(40, 30), (40, 70)], highway='footway', maxheight='2')
        plain = way(2, [(40, 30), (40, 70)], highway='footway')
        self.assertLess(self.plan({}, low)['level']['top'], self.plan({}, plain)['level']['top'])

    def test_the_road_it_continues_into_holds_no_clearance(self):
        # the same road carries on past both ends: it is not a route passing under the deck
        before = way(2, [(20, 50), (10, 70)], highway='primary', ref='A1', name='Long Way')
        after = way(3, [(60, 50), (80, 70)], highway='primary', ref='A1', name='Long Way')
        m = self.plan({'ref': 'A1', 'name': 'Long Way'}, before, after)
        self.assertEqual(m['level']['top'], 10)
        self.assertEqual(m['level']['source'], 'ground at the ends')
        self.assertEqual(sum('carrying on' in i for i in m['inferences']), 2, m['inferences'])
        self.assertEqual([j['approach'] for j in m['joins']], [0, 0])

    def test_a_different_road_at_an_end_still_holds_its_clearance(self):
        other = way(2, [(20, 50), (10, 70)], highway='primary', ref='B2', name='Other Way')
        m = self.plan({'ref': 'A1', 'name': 'Long Way'}, other)
        self.assertGreater(m['level']['top'], 10)

    def test_a_road_passing_under_the_middle_still_decides_the_level_beside_a_continuation(self):
        after = way(3, [(60, 50), (80, 70)], highway='primary', ref='A1', name='Long Way')
        under = way(2, [(40, 30), (40, 70)], highway='service', maxheight='3')
        m = self.plan({'ref': 'A1', 'name': 'Long Way'}, after, under)
        self.assertGreater(m['level']['top'], 10)
        self.assertEqual(sum('carrying on' in i for i in m['inferences']), 1, m['inferences'])

    def test_a_rail_or_path_member_never_counts_a_same_named_road_as_its_continuation(self):
        rail = way(1, [(20, 50), (60, 50)], railway='rail', bridge='yes', layer='1', name='Station Road')
        road = way(2, [(20, 50), (10, 70)], highway='primary', name='Station Road')
        out = sp.plan_structures(structures([rail, road]).values(), flat())
        m = only_member(out, 'structure-1')
        self.assertFalse(any('carrying on' in i for i in m['inferences']), m['inferences'])
        foot = footpath(1, [(20, 50), (40, 50)], highway='footway', name='Station Road')
        out, m = plan_one([foot, road])
        self.assertFalse(any('carrying on' in i for i in m['inferences']), m['inferences'])

    def test_an_explicit_half_width_wins(self):
        m = self.plan({'lanes': '4'}, params={'half_width': 1})
        self.assertEqual(m['params']['half_width'], 1)

    def test_a_posted_height_limit_sets_the_clearance_over_the_crossed_road(self):
        low = way(2, [(40, 30), (40, 70)], highway='service', maxheight="8'9\"")
        plain = way(2, [(40, 30), (40, 70)], highway='service')
        # 5 air blocks over a road by default, 3 for an 8'9" limit
        self.assertEqual(self.plan({}, plain)['level']['top'] - self.plan({}, low)['level']['top'], 2)

    def test_the_height_limit_never_drops_below_two_blocks(self):
        low = way(2, [(40, 30), (40, 70)], highway='service', maxheight='0.5')
        plain = way(2, [(40, 30), (40, 70)], highway='service')
        top = self.plan({}, low)['level']['top']
        # two air blocks over a one-block deck on ground 10, however low the posted limit
        self.assertGreaterEqual(top, 10 + 2 + 1)
        self.assertLess(top, self.plan({}, plain)['level']['top'])


class RoadEvidenceTests(unittest.TestCase):
    def test_a_posted_height_limit_never_raises_the_clearance(self):
        for carrier_tags in ({'highway': 'service'}, {'highway': 'footway'}):
            junk = way(2, [(40, 30), (40, 70)], maxheight='99', **carrier_tags)
            plain = way(2, [(40, 30), (40, 70)], **carrier_tags)
            T = RoadBridgeTests()
            self.assertEqual(T.plan({}, junk)['level']['top'], T.plan({}, plain)['level']['top'])

    def test_a_non_finite_width_falls_back_to_the_lanes(self):
        for width in ('nan', 'inf', '-3', 'wide'):
            self.assertEqual(se.road_carriageway({'highway': 'primary', 'width': width, 'lanes': '2'}), 6.0, width)

    def test_maxheight_parses_metres_and_feet(self):
        self.assertAlmostEqual(se.parse_maxheight("8'9\""), 2.667, places=3)
        self.assertEqual(se.parse_maxheight('3.5 m'), 3.5)
        self.assertEqual(se.parse_maxheight('4.2'), 4.2)
        self.assertIsNone(se.parse_maxheight('default'))
        self.assertIsNone(se.parse_maxheight(None))

    def test_a_mapped_width_never_narrows_the_road_below_its_lanes(self):
        self.assertEqual(se.road_carriageway({'highway': 'primary', 'lanes': '2', 'width': '4'}), 6.0)
        self.assertEqual(se.road_carriageway({'highway': 'primary', 'lanes': '2', 'width': '9'}), 9.0)

    def test_crossed_roads_carry_name_width_and_limit_only_when_known(self):
        found = structures([way(1, [(20, 50), (60, 50)], highway='primary', bridge='yes', layer='1'),
                            way(2, [(40, 30), (40, 70)], highway='service', name='Low Road', maxheight='3'),
                            way(3, [(30, 30), (30, 70)], railway='rail')])
        crossed = {c['osm_id']: c for c in se.to_dict(found['1'])['crosses']}
        self.assertEqual(crossed['2']['name'], 'Low Road')
        self.assertEqual(crossed['2']['maxheight'], 3.0)
        self.assertIn('width', crossed['2'])
        self.assertEqual(set(crossed['3']), {'carrier', 'osm_id', 'layer', 'at', 'structure_id'})


if __name__ == '__main__':
    unittest.main()
