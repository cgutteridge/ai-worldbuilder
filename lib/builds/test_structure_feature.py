"""Structure complex features: spec, readiness, apply, ownership, undo and split-out (#598).

Synthetic evidence and MemoryBlocks only; no live world and no AI.
"""
from __future__ import annotations

import copy
import io
import json
import math
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

import numpy as np

import cellmath
import layer_common as lc
import railway_feature as F
import structure_evidence as se
import structure_feature as S
from cell_journal import Refused, Undo
from crossing_feature import NotReady
from journal_testkit import FakePaced, JournalWorld, LiveApplyCase
from railway_evidence import Line, RailSpan, TrackSpan


def ground(x0=-120, z0=-60, width=420, depth=220, y=10.0, hill=None):
    terrain = np.full((width, depth), float(y))
    if hill is not None:
        for i in range(width):
            terrain[i, :] = hill(x0 + i)
    return {'x0': x0, 'z0': z0, 'terrain': terrain, 'h': terrain.copy()}


def way(osm_id, points, **tags):
    return {'osm_id': str(osm_id), 'tags': tags, 'points': [tuple(p) for p in points]}


def record(ways, osm_id):
    found = {s.osm_id: s for s in se.build_structures(ways)}
    return se.to_dict(found[str(osm_id)])


def spec_of(members, cell=(0, 0), n=1, **extra):
    spec = {'kind': 'structure', 'name': S.structure_name(cell, n), 'cell': list(cell), 'n': n,
            'members': members, 'evidence': {'osm': {}, 'frames': []}}
    spec.update(extra)
    return spec


FOOT_OVER_ROAD = [way(1, [(110, 50), (150, 50)], highway='footway', bridge='yes', layer='1'),
                  way(2, [(130, 10), (130, 90)], highway='residential')]


def footbridge_spec():
    # Generic apply/ownership fixture; railway dependencies have dedicated two-track tests.
    return spec_of([{'structure': record(FOOT_OVER_ROAD, 1)}])


def passage_fixture():
    """A flat-ground road passage under a roof, with open portals."""
    ways = [way(1, [(20, 50), (60, 50)], highway='residential', tunnel='yes', layer='-1')]
    spec = spec_of([{'structure': record(ways, 1), 'params': {'headroom': 3, 'portal_len': 6}}])
    hm = ground()
    hm['kind'] = np.zeros(hm['terrain'].shape, dtype=np.int16)
    for x in range(26, 55):
        hm['h'][x - hm['x0'], :] = 18
        hm['kind'][x - hm['x0'], :] = 1
    return spec, hm


END_A = {'track_index': 0, 'at': [20, 50], 'level': 19, 'direction': 'east'}
END_B = {'track_index': 0, 'at': [30, 50], 'level': 19, 'direction': 'west'}
RAIL_BRIDGE = [way(1, [(20, 50), (30, 50)], railway='rail', bridge='yes', layer='1'),
               way(2, [(25, 40), (25, 60)], highway='residential')]


def rail_spec():
    abutments = [{'feature': 'railway_a', 'line_id': 'line-one', 'source': 'span-1', 'ends': [copy.deepcopy(END_A)]},
                 {'feature': 'railway_b', 'line_id': 'line-one', 'source': 'span-1', 'ends': [copy.deepcopy(END_B)]}]
    return spec_of([{'structure': record(RAIL_BRIDGE, 1), 'abutments': abutments}])


def line_meta(end):
    return {'kind': 'railway', 'boxes': [[0, 0, 127, 127]], 'line_ids': ['line-one'], 'joins': [],
            'junctions': [],
            'gaps': [{'kind': 'bridge', 'source': 'span-1', 'line_id': 'line-one', 'track_index': 0,
                      'ends': [end], 'where': list(end['at']), 'columns': [[25, 50]]}]}


def land_lines(jw):
    jw.build('railway_a', 'feature', {(19, 18, 50): 'minecraft:stone'}, cell=(0, 0), meta=line_meta(END_A))
    jw.build('railway_b', 'feature', {(31, 18, 50): 'minecraft:stone'}, cell=(0, 0), meta=line_meta(END_B))


TWIN_TUNNEL = [way(1, [(20, 50), (60, 50)], railway='rail', tunnel='yes', layer='-1'),
               way(2, [(20, 53), (60, 53)], railway='rail', tunnel='yes', layer='-1')]


def twin_tunnel_spec():
    """A double-track tunnel mapped as one way per track: two members, two abutments each."""
    members = []
    for n, z in ((1, 50), (2, 53)):
        west = {'track_index': 0, 'at': [20, z], 'level': 10, 'direction': 'east'}
        east = {'track_index': 0, 'at': [60, z], 'level': 10, 'direction': 'west'}
        abutments = [{'feature': 'railway_t', 'line_id': f'line-{n}', 'source': f'gap-{n}',
                      'ends': [copy.deepcopy(end)]} for end in (west, east)]
        members.append({'structure': record(TWIN_TUNNEL, n), 'abutments': abutments,
                        'params': {'portal_len': 2, 'headroom': 4}})
    return spec_of(members)


def land_twin_tunnel(jw):
    gaps = []
    for n, z in ((1, 50), (2, 53)):
        gaps.append({'kind': 'tunnel', 'source': f'gap-{n}', 'line_id': f'line-{n}', 'track_index': 0,
                     'ends': [{'track_index': 0, 'at': [20, z], 'level': 10, 'direction': 'east'},
                              {'track_index': 0, 'at': [60, z], 'level': 10, 'direction': 'west'}],
                     'where': [20, z], 'columns': [[x, z] for x in range(21, 60)]})
    jw.build('railway_t', 'feature', {(19, 8, 50): 'minecraft:stone'}, cell=(0, 0),
             meta={'kind': 'railway', 'boxes': [[0, 0, 127, 127]], 'line_ids': ['line-1', 'line-2'],
                   'joins': [], 'junctions': [], 'gaps': gaps})


def two_road_bridges():
    """Two road bridges meeting end to end at x=60, on ground that is higher east of 60."""
    ways = [way(1, [(20, 50), (60, 50)], highway='primary', bridge='yes', layer='1'),
            way(2, [(60, 50), (100, 50)], highway='primary', bridge='yes', layer='1')]
    return spec_of([{'structure': record(ways, 1)}, {'structure': record(ways, 2)}],
                   params={'max_span': 80})


def parallel_bridges():
    """A three-column footbridge with its inner column inside the road deck edge."""
    ways = [way(2, [(20, 50), (60, 50)], highway='primary', bridge='yes', layer='1'),
            way(1, [(20, 54), (60, 54)], highway='footway', bridge='yes', layer='1')]
    specs = []
    for osm_id, half_width in ((2, 3), (1, 1)):
        st = record(ways, osm_id)
        st['height'].update(status='measured', top=16, underside=16)
        specs.append(spec_of([{'structure': st, 'params': {'half_width': half_width}}], n=osm_id))
    return specs


def stepped():
    return ground(hill=lambda x: 10.0 if x <= 60 else 14.0)


def diagonal_line(deg):
    """A straight railway at ``deg`` through a hill, with the unlanded tunnel member over its gap."""
    ux, uz = math.cos(math.radians(deg)), math.sin(math.radians(deg))

    def at(s):
        return int(round(5 + ux * s)), int(round(5 + uz * s))

    x, z = np.meshgrid(np.arange(-200, 200), np.arange(-200, 200), indexing='ij')
    along = (x - 5) * ux + (z - 5) * uz
    terrain = np.where((along >= 61) & (along <= 104), 42.0, 30.0)
    hm = {'x0': -200, 'z0': -200, 'terrain': terrain, 'h': terrain.copy(), 'have': np.ones(x.shape, bool)}
    span = RailSpan('tunnel', 'fixture-line', None, 'yes', None, None,
                    (TrackSpan(0, 61, 104, at(61), at(104)),))
    line = Line('fixture-line', ((at(0), at(150)),), (('w1',),), (), (span,), ())
    member = {'structure': record([way(1, [at(61), at(104)], railway='rail', tunnel='yes', layer='-1')], 1)}
    return F.plan_feature([line], hm, (0, 0)), member, hm


class SpecTests(unittest.TestCase):
    def test_ground_rebuild_preview_exclusions_cannot_authorize_live_overwrites(self):
        with self.assertRaisesRegex(ValueError, 'only valid for a dry run'):
            S.run('unused.json', do_apply=True, preview_modifies=('ground_0_0',))

    def test_tunnel_rebuild_preview_can_plan_through_ground_scheduled_for_undo(self):
        spec, hm = passage_fixture()
        with JournalWorld() as jw:
            plan, _ = S.build(spec, jw.reg, hm)
            pos = min(plan.cells)
            jw.build('ground_0_0', 'ground', {pos: 'minecraft:grass_block'}, cell=(0, 0))
            with self.assertRaisesRegex(S.StructureRefused, 'owned position'):
                S.build(spec, jw.reg, hm)
            preview, _ = S.build(spec, jw.reg, hm, preview_modifies=('ground_0_0',))
            self.assertEqual(preview.cells, plan.cells)

    def test_support_only_collision_refuses_instead_of_removing_usable_deck(self):
        ways = [way(1, [(20, 50), (60, 50)], highway='footway', bridge='yes')]
        st = record(ways, 1)
        st['height'].update(status='measured', top=16, underside=16)
        spec = spec_of([{'structure': st}])
        with JournalWorld() as jw:
            baseline, _ = S.build(spec, jw.reg, ground())
            support = {(44, y, z) for y in range(11, 14) for z in range(49, 52)}
            self.assertTrue(support <= set(baseline.cells))
            self.assertTrue({(44, 16, z) for z in range(49, 52)} <= set(baseline.cells))
            # Protected air collides with the pier without supplying a higher ground surface.
            jw.build('structure_0_0_2', 'feature', {(0, 10, 0): 'minecraft:bricks'}, cell=(0, 0),
                     meta={'kind': 'structure', 'protected_air': [[44, z, 11, 13] for z in range(49, 52)]})
            before = list(jw.reg.entries())
            with self.assertRaisesRegex(S.StructureRefused, 'sever the footbridge route.*structure_0_0_2'):
                S.build(spec, jw.reg, ground())
            self.assertEqual(list(jw.reg.entries()), before)
            self.assertEqual(jw.blocks.read((0, 10, 0)), 'minecraft:bricks')
            self.assertTrue(all(jw.blocks.read(pos) == 'minecraft:air' for pos in support))

    def test_parallel_footbridge_yields_landed_and_saved_road_volume(self):
        road, foot = parallel_bridges()
        for landed in (False, True):
            with self.subTest(landed=landed), JournalWorld() as jw:
                road_plan, road_doc = S.build(road, jw.reg, ground())
                if landed:
                    jw.build(road['name'], 'feature', road_plan.cells, cell=(0, 0),
                             meta=S.metadata(road, road_doc))
                else:
                    folder = jw.root / 'site' / 'builds'
                    folder.mkdir(parents=True)
                    (folder / (road['name'] + '.json')).write_text(json.dumps(road))
                foot_plan, doc = S.build(foot, jw.reg, ground())
                self.assertEqual(len(set(foot_plan.cells) & set(road_plan.cells)), 0)
                self.assertTrue(foot_plan.cells)
                self.assertTrue(any('yield' in i['text'] for c in doc['complexes'] for i in c['inferences']))

    def test_a_valid_spec_round_trips_through_json(self):
        spec = footbridge_spec()
        loaded = S.load_spec_dict(json.loads(json.dumps(spec)))
        self.assertEqual(loaded['name'], 'structure_0_0_1')
        self.assertEqual(S.structure_name((-1, 2), 3), 'structure_m1_2_3')

    def test_saved_spec_loads_from_absolute_and_world_relative_paths(self):
        spec = footbridge_spec()
        with JournalWorld() as jw:
            path = jw.root / 'site' / 'builds' / (spec['name'] + '.json')
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps(spec))
            with mock.patch('active_world.world_root', return_value=jw.root):
                for argument in (path, path.relative_to(jw.root)):
                    with self.subTest(path=str(argument)):
                        self.assertEqual(S.load_spec(argument)['name'], spec['name'])

    def test_ground_box_includes_default_viaduct_fallback_approaches(self):
        ways = [way(1, [(20, 50), (30, 50)], highway='primary', bridge='yes')]
        spec = spec_of([{'structure': record(ways, 1)}])
        x0, z0, x1, z1 = S.ground_box(spec)
        self.assertLessEqual(x0, 20 - 256)
        self.assertGreaterEqual(x1, 30 + 256)

    def test_malformed_specs_are_refused(self):
        def bad(change, text):
            spec = footbridge_spec()
            change(spec)
            with self.assertRaisesRegex(ValueError, text):
                S.load_spec_dict(spec)
        bad(lambda s: s.update(name='structure_0_0_2'), 'name must match')
        bad(lambda s: s.update(members=[]), 'at least one member')
        bad(lambda s: s['members'].append(s['members'][0]), 'listed twice')
        bad(lambda s: s['members'][0].update(recipe='dam'), 'unknown recipe')
        bad(lambda s: s['members'][0].update(params={'deck_colour': 'red'}), 'unknown structure parameter')
        bad(lambda s: s['members'][0].update(params={'deck_block': 'minecraft:nope'}), 'unknown block')
        bad(lambda s: s['members'][0].update(split_out='yes'), 'split_out')
        bad(lambda s: s['members'][0].update(abutments=[{}]), 'takes no abutments')
        bad(lambda s: s['members'][0]['structure'].pop('height'), "needs 'height'")
        bad(lambda s: s.update(build_alone=' '), 'build_alone needs a reason')
        bad(lambda s: s.update(join_pins=[{'member': 'nope'}]), 'member this spec does not hold')

    def test_a_double_track_tunnel_builds_as_one_bore_with_no_overlap(self):
        spec = twin_tunnel_spec()
        self.assertEqual(sorted(S.rail_ends(S.load_spec_dict(copy.deepcopy(spec)))),
                         ['structure-1', 'structure-2'])
        with JournalWorld() as jw:
            land_twin_tunnel(jw)
            plan, doc = S.build(copy.deepcopy(spec), jw.reg, ground(y=30.0))
            members = doc['complexes'][0]['members']
            self.assertEqual(len(doc['complexes']), 1)
            self.assertEqual([m['status'] for m in members], ['planned', 'planned'])
            written = [tuple(row[:3]) for m in members for row in m['blocks']]
            self.assertEqual(len(written), len(set(written)))
            lining = members[0]['params']['lining_block']
            blocks = {tuple(row[:3]): row[3] for m in members for row in m['blocks']}
            for m in members:
                for pos in map(tuple, m['bore']):
                    self.assertNotEqual(blocks.get(pos), lining, pos)
            self.assertIn((40, 10, 50), plan.cells)
            self.assertIn((40, 10, 53), plan.cells)
            self.assertNotIn((40, 10, 51), {p for p, b in blocks.items() if b == lining})

    def test_rail_member_needs_two_abutments(self):
        spec = rail_spec()
        spec['members'][0]['abutments'].pop()
        with self.assertRaisesRegex(ValueError, 'exactly two abutments'):
            S.load_spec_dict(spec)

    def test_registry_check_reports_a_malformed_structure_spec(self):
        from cell_journal import Note
        from registry_verify import check_feature_specs
        spec = footbridge_spec()
        with JournalWorld() as jw:
            jw.reg.change(Note((0, 0), 'plan_feature', 'structure', spec['name']))
            folder = jw.root / 'site' / 'builds'
            folder.mkdir(parents=True)
            path = folder / (spec['name'] + '.json')
            path.write_text(json.dumps(spec))
            self.assertEqual(check_feature_specs(jw.reg, jw.root), [])
            path.write_text(json.dumps({'kind': 'structure', 'name': spec['name']}))
            self.assertTrue(any(row['id'] == 'invalid-spec:' + spec['name']
                                for row in check_feature_specs(jw.reg, jw.root)))


class ReadinessTests(unittest.TestCase):
    def test_passage_refuses_owned_clears_and_writes_without_changing_the_journal(self):
        spec, hm = passage_fixture()
        for owner, pass_, pos in (('house_a', 'feature', (40, 11, 50)),  # bore clear
                                  ('house_a', 'feature', (40, 14, 50)),  # lining write
                                  ('ground_a', 'ground', (40, 10, 50))):  # floor write
            with self.subTest(owner=owner, pos=pos), JournalWorld() as jw:
                jw.build(owner, pass_, {pos: 'minecraft:bricks'}, cell=(0, 0))
                before = list(jw.reg.entries())
                with self.assertRaisesRegex(S.StructureRefused, 'owned position .*belonging to ' + owner):
                    S.build(spec, jw.reg, hm)
                self.assertEqual(list(jw.reg.entries()), before)
                self.assertEqual(jw.blocks.read(pos), 'minecraft:bricks')

    def test_passage_replan_excludes_its_own_positions_and_ghost_owners(self):
        from cell_journal import ghost_name
        spec, hm = passage_fixture()
        with JournalWorld() as jw:
            jw.build(ghost_name((0, 0), 'ground'), 'ghost-ground',
                     {(40, 11, 50): 'minecraft:black_concrete'}, cell=(0, 0))
            plan, doc = S.build(spec, jw.reg, hm)
            jw.build(spec['name'], 'feature', plan.cells, cell=(0, 0), meta=S.metadata(spec, doc))
            again, _ = S.build(spec, jw.reg, hm)
            self.assertEqual(again.cells, plan.cells)

    def test_diagonal_tunnels_build_against_their_own_landed_line_and_leave_its_bed(self):
        kept = 0
        for deg in (53, *range(3, 360, 17)):
            rail_spec, member, hm = diagonal_line(deg)
            line_cells = dict(F.build(rail_spec).cells)
            with self.subTest(deg=deg), JournalWorld() as jw:
                jw.build(rail_spec['name'], 'feature', line_cells, cell=(0, 0), meta=F.metadata(rail_spec))
                member['abutments'] = S.landed_abutments(member, jw.reg)
                spec = spec_of([member])
                before = jw.reg.owned(line_cells)
                plan, doc = S.build(spec, jw.reg, hm)
                self.assertEqual(jw.reg.owned(set(plan.cells), real_only=True), {})
                jw.build(spec['name'], 'feature', plan.cells, cell=(0, 0), meta=S.metadata(spec, doc))
                self.assertEqual(jw.reg.owned(before), before)
                tunnel = doc['complexes'][0]['members'][0]
                floor = tunnel['level']['floor_start']
                feet = {(x, y, z) for x, y, z in tunnel['bore'] if y == floor}
                self.assertEqual({p for p in feet if jw.blocks.read(p) == 'minecraft:air'}, set())
                kept += any('bed is kept' in i['text'] for i in doc['complexes'][0]['inferences'])
        self.assertGreater(kept, 10)

    def test_the_line_cannot_be_undone_or_rebuilt_until_the_tunnel_on_its_bed_is_undone(self):
        for deg in (3, 37, 139):
            rail_spec, member, hm = diagonal_line(deg)
            line, line_cells, meta = rail_spec['name'], dict(F.build(rail_spec).cells), F.metadata(rail_spec)
            with self.subTest(deg=deg), JournalWorld() as jw:
                jw.build(line, 'feature', line_cells, cell=(0, 0), meta=meta)
                member['abutments'] = S.landed_abutments(member, jw.reg)
                spec = spec_of([member])
                name = spec['name']
                for _apply in range(2):  # a second apply keeps the requirement
                    plan, doc = S.build(spec, jw.reg, hm)
                    jw.build(name, 'feature', plan.cells, cell=(0, 0), meta=S.metadata(spec, doc))
                    self.assertEqual(jw.reg.entries(plan=name)[-1].meta['requires_features'], [line])
                    self.assertIn(f'undo {name} before undoing or rebuilding {line}', S.report(doc))
                built = jw.blocks.read_many(plan.cells)
                with self.assertRaisesRegex(Refused, 'undo dependent features first: ' + name):
                    jw.reg.change(Undo(line), jw.apply)
                with self.assertRaisesRegex(Refused, 'undo dependent features first: ' + name):
                    jw.build(line, 'feature', line_cells, cell=(0, 0), meta=meta)
                self.assertEqual(jw.blocks.read_many(plan.cells), built)
                jw.reg.change(Undo(name), jw.apply)
                jw.reg.change(Undo(line), jw.apply)
                self.assertEqual(jw.reg.owned(set(line_cells) | set(plan.cells)), {})

    def test_the_amendment_owning_kept_bed_is_required_too(self):
        rail_spec, member, hm = diagonal_line(37)
        line, line_cells, meta = rail_spec['name'], dict(F.build(rail_spec).cells), F.metadata(rail_spec)
        with JournalWorld() as jw:
            jw.build(line, 'feature', line_cells, cell=(0, 0), meta=meta)
            seq = jw.reg.entries(plan=line)[-1].seq
            handoff = {'parent': line, 'parent_seq': seq, 'predecessors': []}
            amendment = F._amendment_name(handoff)
            jw.build(amendment, 'feature', {p: b for p, b in line_cells.items() if b == 'minecraft:gravel'},
                     cell=(0, 0), meta={**meta, 'kind': 'railway-amendment', 'railway_amendment': handoff,
                                        'requires_features': [line], 'requires_feature_entries': {line: seq}})
            member['abutments'] = S.landed_abutments(member, jw.reg)
            spec = spec_of([member])
            _plan, doc = S.build(spec, jw.reg, hm)
            self.assertEqual(S.metadata(spec, doc)['requires_features'], [amendment])

    def test_a_tunnel_still_refuses_to_damage_the_line_or_take_another_owners_bed(self):
        rail_spec, member, hm = diagonal_line(53)
        line_cells = dict(F.build(rail_spec).cells)
        meta = F.metadata(rail_spec)
        with JournalWorld() as jw:
            jw.build(rail_spec['name'], 'feature', line_cells, cell=(0, 0), meta=meta)
            member['abutments'] = S.landed_abutments(member, jw.reg)
            spec = spec_of([member])
            _plan, doc = S.build(spec, jw.reg, hm)
            tunnel = doc['complexes'][0]['members'][0]
        floor = tunnel['level']['floor_start']
        clear = min(tuple(p) for p in tunnel['clear'] if p[1] == floor + 1)
        foot = min((x, y, z) for x, y, z, _block in tunnel['blocks'] if y == floor and (x, y, z) not in line_cells)
        for name, pos, owner in (('line bed in the bore air', clear, rail_spec['name']),
                                 ("another feature's gravel", foot, 'path_a')):
            with self.subTest(name), JournalWorld() as jw:
                extra = {pos: 'minecraft:gravel'}
                own = owner == rail_spec['name']
                jw.build(rail_spec['name'], 'feature', {**line_cells, **(extra if own else {})}, cell=(0, 0),
                         meta=meta)
                if not own:
                    jw.build(owner, 'feature', extra, cell=(0, 0))
                with self.assertRaisesRegex(S.StructureRefused, 'owned position .*belonging to ' + owner):
                    S.build(spec, jw.reg, hm)

    def test_cover_owned_by_another_feature_is_retained_above_the_passage(self):
        spec, hm = passage_fixture()
        cover = {(x, 18, z): 'minecraft:bricks' for x in range(26, 55) for z in range(47, 54)}
        with JournalWorld() as jw:
            jw.build('house_a', 'feature', cover, cell=(0, 0))
            plan, doc = S.build(spec, jw.reg, hm)
            self.assertEqual(doc['complexes'][0]['members'][0]['level']['form'], 'ground-level passage')
            self.assertFalse(set(plan.cells) & set(cover))
            jw.build(spec['name'], 'feature', plan.cells, cell=(0, 0), meta=S.metadata(spec, doc))
            self.assertEqual({p: jw.blocks.read(p) for p in cover}, cover)
            self.assertEqual(jw.reg.owned(cover), {p: ('house_a', b) for p, b in cover.items()})

    def test_missing_line_features_write_nothing(self):
        with JournalWorld() as jw:
            with self.assertRaisesRegex(NotReady, 'railway_a'):
                S.build(rail_spec(), jw.reg, ground())
            self.assertEqual(list(jw.reg.entries(plan='structure_0_0_1')), [])

    def test_one_landed_neighbour_is_not_enough(self):
        with JournalWorld() as jw:
            jw.build('railway_a', 'feature', {(19, 18, 50): 'minecraft:stone'}, cell=(0, 0),
                     meta=line_meta(END_A))
            with self.assertRaisesRegex(NotReady, 'railway_b'):
                S.build(rail_spec(), jw.reg, ground())

    def test_both_neighbours_let_the_rails_lay_at_the_recorded_level(self):
        with JournalWorld() as jw:
            land_lines(jw)
            plan, doc = S.build(rail_spec(), jw.reg, ground())
        rails = {x for (x, y, z), b in plan.cells.items() if y == 19 and z == 50 and 'rail' in b}
        self.assertEqual(rails, set(range(21, 30)))
        self.assertEqual(doc['complexes'][0]['members'][0]['level']['rail'], 19)

    def test_a_recorded_end_that_matches_no_gap_is_an_error(self):
        spec = rail_spec()
        spec['members'][0]['abutments'][0]['ends'][0]['level'] = 20
        with JournalWorld() as jw:
            land_lines(jw)
            with self.assertRaisesRegex(ValueError, 'does not match a recorded gap end'):
                S.build(spec, jw.reg, ground())

    def test_a_failed_member_refuses_with_its_location(self):
        spec = footbridge_spec()
        spec['members'][0]['params'] = {'approach_max': 2}
        with JournalWorld() as jw:
            with self.assertRaisesRegex(S.StructureRefused, 'structure-1: approach'):
                S.build(spec, jw.reg, ground())

    def test_the_plan_is_deterministic(self):
        with JournalWorld() as jw:
            a, _ = S.build(footbridge_spec(), jw.reg, ground())
            b, _ = S.build(json.loads(json.dumps(footbridge_spec())), jw.reg, ground())
        self.assertEqual(a.cells, b.cells)


class ApplyTests(LiveApplyCase):
    def apply(self, spec, ground_=None, *, do_apply=True):
        folder = self.t / 'site' / 'builds'
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / (spec['name'] + '.json')
        path.write_text(json.dumps(spec))
        import site_lock
        with mock.patch.object(site_lock, 'check', lambda owner=None: None), redirect_stdout(io.StringIO()):
            return S.run(path, do_apply=do_apply, reg=self.reg(), ground=ground_ or ground())

    def test_footbridge_applied_before_road_can_be_undone_without_touching_road(self):
        road, foot = parallel_bridges()
        folder = self.t / 'site' / 'builds'
        folder.mkdir(parents=True)
        (folder / (road['name'] + '.json')).write_text(json.dumps(road))
        foot_plan = self.apply(foot)
        road_plan = self.apply(road)
        self.assertEqual(len(set(foot_plan.cells) & set(road_plan.cells)), 0)
        before = self.blocks.read_many(road_plan.cells)
        with redirect_stdout(io.StringIO()):
            self.run_undo(foot['name'])
        self.assertEqual(self.blocks.read_many(road_plan.cells), before)

    def test_footbridge_across_a_cell_boundary_applies_and_undoes_exactly(self):
        spec = footbridge_spec()
        plan, doc = S.build(spec, self.reg(), ground())
        cells = {cellmath.cell_of(x, z) for x, _y, z in plan.cells}
        self.assertEqual(cells, {(0, 0), (1, 0)})
        member = doc['complexes'][0]['members'][0]
        route = member['clear_under']
        self.assertTrue(route)
        crown = (112, 40, 60)               # a crown outside the footprint
        inside = (130, 18, 50)              # a tree block in the deck's headroom
        rail_block = (130, 11, 50)          # the crossed route's own block, under the deck
        self.blocks.write_many({crown: 'minecraft:oak_leaves', inside: 'minecraft:oak_leaves',
                                rail_block: 'minecraft:rail'})
        before = self.blocks.read_many(plan.cells)
        self.assertIn(inside, before)
        self.apply(spec)
        entry = self.entries(spec['name'])[-1]
        self.assertEqual((entry.status, entry.meta['kind'], entry.meta['builder_name']),
                         ('landed', 'structure', S.BUILDER))
        self.assertTrue(entry.meta['tiled_backup'])
        self.assertEqual(set(self.reg().recorded(spec['name'])), set(plan.cells))
        # structure placed, headroom cleared, nothing outside the footprint or over the route touched
        top = member['level']['top']
        self.assertNotEqual(self.blocks.read((130, top, 50)), 'minecraft:air')
        self.assertEqual(self.blocks.read(inside), 'minecraft:air')
        self.assertEqual(self.blocks.read(crown), 'minecraft:oak_leaves')
        self.assertEqual(self.blocks.read(rail_block), 'minecraft:rail')
        self.assertNotIn(rail_block, plan.cells)
        self.assertEqual({tuple(p) for p in route} & set(plan.cells), set())
        with redirect_stdout(io.StringIO()):
            self.run_undo(spec['name'])
        # every position the structure changed is back, the tree it cleared from its headroom
        # included (#704), and nothing outside the footprint was touched
        self.assertEqual({p: self.blocks.read(p) for p in before}, before)
        self.assertEqual(self.blocks.read(inside), 'minecraft:oak_leaves')
        self.assertEqual(self.blocks.read(crown), 'minecraft:oak_leaves')
        self.assertEqual(self.blocks.read(rail_block), 'minecraft:rail')
        self.assertTrue(self.entries(spec['name'])[-1].undone)
        self.assertIsNone(self.reg().recorded(spec['name']))

    def test_missing_line_features_leave_the_world_untouched(self):
        with self.assertRaises(NotReady):
            self.apply(rail_spec())
        self.assertEqual(list(self.entries('structure_0_0_1')), [])
        self.assertEqual(self.blocks.read((25, 18, 50)), 'minecraft:air')

    def test_cli_dry_run_loads_a_world_relative_spec(self):
        from active_world import world_root
        spec = footbridge_spec()
        root = world_root()
        with tempfile.TemporaryDirectory(dir=root) as folder:
            path = Path(folder) / 'site' / 'builds' / (spec['name'] + '.json')
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps(spec))
            with mock.patch('script_env.activate_world_from_args', return_value=root), \
                    mock.patch('cell_registry.view_registry', return_value=self.reg()), \
                    mock.patch.object(S, 'ground_for_spec', return_value=ground()), \
                    redirect_stdout(io.StringIO()):
                self.assertEqual(S.main(['--world', 'unit-test', str(path.relative_to(root))]), 0)
        self.assertEqual(list(self.entries(spec['name'])), [])

    def test_dry_run_writes_nothing(self):
        spec = footbridge_spec()
        self.apply(spec, do_apply=False)
        self.assertEqual([e for e in self.entries(spec['name']) if e.status == 'landed'], [])
        self.assertEqual(self.blocks.read((130, 16, 50)), 'minecraft:air')

    def test_readback_retries_a_dropped_block(self):
        spec = footbridge_spec()
        plan, _ = S.build(spec, self.reg(), ground())
        lost = next(p for p, b in sorted(plan.cells.items()) if b != 'minecraft:air')
        original = FakePaced.text
        dropped = []

        def text(client, name, args):
            result = original(client, name, args)
            if name == 'block_fill_batch' and not dropped:
                dropped.append(lost)
                self.blocks.write(lost, 'minecraft:air')
            return result

        with mock.patch.object(FakePaced, 'text', text):
            self.apply(spec)
        entry = self.entries(spec['name'])[-1]
        self.assertEqual(entry.status, 'landed')
        self.assertEqual(len(self.entries(spec['name'])), 1)

    def test_persistent_readback_failure_is_not_landed(self):
        spec = footbridge_spec()
        plan, _ = S.build(spec, self.reg(), ground())
        lost = next(p for p, b in sorted(plan.cells.items()) if b != 'minecraft:air')
        original = FakePaced.text

        def text(client, name, args):
            result = original(client, name, args)
            if name == 'block_fill_batch':
                self.blocks.write(lost, 'minecraft:air')
            return result

        with mock.patch.object(FakePaced, 'text', text), self.assertRaises(BaseException):
            self.apply(spec)
        self.assertNotEqual(self.entries(spec['name'])[-1].status, 'landed')

    def test_partly_buried_tunnel_keeps_the_ground_over_its_roof(self):
        ways = [way(1, [(20, 50), (60, 50)], highway='residential', tunnel='yes', layer='-1')]
        spec = spec_of([{'structure': record(ways, 1), 'params': {'headroom': 3, 'portal_len': 6}}])
        hill = ground(hill=lambda x: min(18.0, 10.0 + 3 * max(0, min(x - 24, 56 - x))))
        plan, doc = S.build(spec, self.reg(), hill)
        self.blocks.write_many({(x, y, z): 'minecraft:stone' for x in range(18, 63) for z in range(44, 57)
                                for y in range(0, int(hill['terrain'][x - hill['x0'], 0]) + 1)})
        self.apply(spec, hill)
        self.assertEqual(self.blocks.read((40, 11, 50)), 'minecraft:air')          # the bore is excavated
        self.assertEqual(self.blocks.read((40, 14, 50)), 'minecraft:stone_bricks')  # roof
        self.assertEqual(self.blocks.read((40, 15, 50)), 'minecraft:stone')         # ground over it stays
        self.assertEqual(self.blocks.read((40, 11, 53)), 'minecraft:stone_bricks')  # wall
        self.assertEqual(self.blocks.read((40, 11, 54)), 'minecraft:stone')         # beside it stays
        self.assertTrue(all(y <= 14 for _x, y, _z in plan.cells))
        # the entry owns the volume in three dimensions, so later passes see air and walls, not columns
        owned = lc.neighbour_owned_states((0, 0))
        self.assertEqual(owned[(40, 11, 50)], 'minecraft:air')
        self.assertNotIn((40, 15, 50), owned)
        solid, ceilings = lc.owned_air_ceilings(set(owned), {p for p, s in owned.items() if s == 'minecraft:air'})
        self.assertIn((40, 50), solid)
        floors = lc.owned_floors(owned, solid)
        self.assertEqual(floors[(40, 50)], 14)  # buried: everything owned lies under the surface at 18


class LaterPassTests(LiveApplyCase):
    def test_bridge_owns_its_headroom_and_ground_stays_under_it(self):
        spec = footbridge_spec()
        folder = self.t / 'site' / 'builds'
        folder.mkdir(parents=True)
        path = folder / (spec['name'] + '.json')
        path.write_text(json.dumps(spec))
        import site_lock
        with mock.patch.object(site_lock, 'check', lambda owner=None: None), redirect_stdout(io.StringIO()):
            S.run(path, do_apply=True, reg=self.reg(), ground=ground())
        owned = lc.neighbour_owned_states((0, 0))
        top = 16
        self.assertEqual(owned[(130, top + 1, 50)], 'minecraft:air')       # trees and decor may not enter
        self.assertIn((130, top, 50), owned)
        # the air over the crossed route is protected, though nothing is written there
        self.assertTrue(all(owned.get((130, y, 50)) == 'minecraft:air' for y in range(11, top)))
        # a volume, not a column: under the deck far from the rail, and beside it, stay free
        self.assertNotIn((112, 12, 50), owned)
        self.assertNotIn((130, top + 6, 50), owned)
        self.assertNotIn((130, top + 1, 56), owned)
        self.assertNotIn((130, 11, 56), owned)

    def test_protected_air_goes_with_an_undo_and_a_plan_can_exclude_itself(self):
        spec = footbridge_spec()
        folder = self.t / 'site' / 'builds'
        folder.mkdir(parents=True)
        path = folder / (spec['name'] + '.json')
        path.write_text(json.dumps(spec))
        import site_lock
        self.assertEqual(lc.neighbour_owned_states((0, 0)), {})
        with mock.patch.object(site_lock, 'check', lambda owner=None: None), redirect_stdout(io.StringIO()):
            S.run(path, do_apply=True, reg=self.reg(), ground=ground())
            self.assertTrue(lc.neighbour_owned_states((0, 0)))
            self.assertEqual(lc.neighbour_owned_states((0, 0), exclude=(spec['name'],)), {})
            self.run_undo(spec['name'])
        self.assertEqual(lc.neighbour_owned_states((0, 0)), {})


class SplitOutTests(unittest.TestCase):
    def test_building_landings_and_saved_derived_pins_follow_their_split_member(self):
        for split_id in ('structure-1', 'structure-2'):
            for recorded in (False, True):
                with self.subTest(split=split_id, recorded=recorded):
                    spec = two_road_bridges()
                    spec['building_landings'] = [
                        {'member': 'structure-1', 'end': 0, 'building': '11', 'columns': [[20, 50]]},
                        {'member': 'structure-2', 'end': 1, 'building': '22', 'columns': [[100, 50]]},
                    ]
                    if recorded:
                        spec['building_join_pins'] = S.building_pins(spec, S.plan_complex(spec, stepped()))
                    original = copy.deepcopy(spec)
                    rest, alone = S.split_member(spec, split_id, 2, stepped())
                    self.assertEqual(spec, original)
                    for child in (rest, alone):
                        held = child['members'][0]['structure']['id']
                        self.assertEqual([r['member'] for r in child['building_landings']], [held])
                        (pin,) = child['building_join_pins']
                        self.assertEqual((pin['neighbour'], pin['level']), (child['name'], 14))
                        expected_building = '11' if held == 'structure-1' else '22'
                        self.assertEqual(pin['building'], expected_building)
                        child['build_alone'] = 'split fixture'
                        with JournalWorld() as jw:
                            _, doc = S.build(child, jw.reg, stepped())
                        self.assertEqual(S.metadata(child, doc)['building_join_pins'], [pin])

    def test_explicit_building_pin_columns_partition_by_member_geometry_in_both_split_directions(self):
        for split_id in ('structure-1', 'structure-2'):
            for columns in ([[20, 50], [100, 50]], [[20, 60], [100, 60]]):
                with self.subTest(split=split_id, columns=columns):
                    spec = two_road_bridges()
                    spec['building_join_pins'] = [{'neighbour': spec['name'], 'building': '11',
                                                  'kind': 'door', 'level': 14, 'columns': columns}]
                    rest, alone = S.split_member(spec, split_id, 2, stepped())
                    for child in (rest, alone):
                        (pin,) = child['building_join_pins']
                        held = child['members'][0]['structure']['id']
                        expected = columns[:1] if held == 'structure-1' else columns[1:]
                        self.assertEqual((pin['neighbour'], pin['columns']), (child['name'], expected))
                        child['build_alone'] = 'split fixture'
                        with JournalWorld() as jw:
                            _, doc = S.build(child, jw.reg, stepped())
                        self.assertEqual(S.metadata(child, doc)['building_join_pins'], [pin])

    def test_ambiguous_building_pin_split_needs_a_valid_member_hint(self):
        spec = two_road_bridges()
        spec['building_join_pins'] = [{'neighbour': spec['name'], 'building': '11', 'kind': 'door',
                                      'level': 14, 'columns': [[60, 50]]}]
        with self.assertRaisesRegex(ValueError, 'ambiguous split ownership.*member'):
            S.split_member(spec, 'structure-2', 2, stepped())
        for split_id in ('structure-1', 'structure-2'):
            for member in ('structure-1', 'structure-2'):
                with self.subTest(split=split_id, member=member):
                    spec['building_join_pins'][0]['member'] = member
                    children = S.split_member(spec, split_id, 2, stepped())
                    for child in children:
                        held = child['members'][0]['structure']['id']
                        pins = child['building_join_pins']
                        self.assertEqual(len(pins), int(held == member))
                        if pins:
                            self.assertEqual((pins[0]['member'], pins[0]['neighbour']), (member, child['name']))
        for member in ('missing', [], None):
            spec['building_join_pins'][0]['member'] = member
            with self.subTest(member=member), self.assertRaisesRegex(ValueError, 'member this spec does not hold'):
                S.load_spec_dict(spec)

    def test_end_to_end_bridges_share_a_level_and_split_into_two_pinned_specs(self):
        spec = two_road_bridges()
        with JournalWorld() as jw:
            _, doc = S.build(spec, jw.reg, stepped())
            tops = {m['id']: m['level']['top'] for m in doc['complexes'][0]['members']}
            self.assertEqual(set(tops.values()), {14})
            rest, alone = S.split_member(spec, 'structure-2', 2, stepped())
        self.assertEqual((rest['name'], alone['name']), ('structure_0_0_1', 'structure_0_0_2'))
        self.assertEqual([m['structure']['id'] for m in rest['members']], ['structure-1'])
        self.assertTrue(alone['members'][0]['split_out'])
        (a_pin,), (r_pin,) = alone['join_pins'], rest['join_pins']
        self.assertEqual((a_pin['neighbour'], a_pin['kind'], a_pin['level']), ('structure_0_0_1', 'route', 14))
        self.assertEqual((r_pin['neighbour'], r_pin['level']), ('structure_0_0_2', 14))
        self.assertEqual((a_pin['cell'], a_pin['direction']), ([0, 0], 'east'))   # into the bridge from the west
        self.assertEqual(r_pin['direction'], 'west')

    def test_a_split_out_member_refuses_until_its_neighbour_exists(self):
        _rest, alone = S.split_member(two_road_bridges(), 'structure-2', 2, stepped())
        with JournalWorld() as jw:
            with self.assertRaisesRegex(NotReady, 'structure_0_0_1'):
                S.build(alone, jw.reg, stepped())
            self.assertEqual(list(jw.reg.entries(plan=alone['name'])), [])
            jw.build('structure_0_0_1', 'feature', {(20, 14, 50): 'minecraft:stone'}, cell=(0, 0),
                     meta={'kind': 'structure'})
            plan, doc = S.build(alone, jw.reg, stepped())
        self.assertEqual(doc['complexes'][0]['members'][0]['level']['top'], 14)
        self.assertTrue(plan.cells)

    def test_build_alone_builds_to_the_recorded_level_not_its_own(self):
        _rest, alone = S.split_member(two_road_bridges(), 'structure-2', 2, stepped())
        alone['build_alone'] = 'neighbour will follow'
        # the ground at the west end is lower, so the member would choose a lower deck on its own
        flat_ground = ground(hill=lambda x: 10.0)
        with JournalWorld() as jw:
            _, doc = S.build(alone, jw.reg, flat_ground)
        level = doc['complexes'][0]['members'][0]['level']
        self.assertEqual(level['top'], 14)
        self.assertTrue(any('raised' in f['what'] for f in doc['complexes'][0]['fallbacks']))

    def test_a_recorded_level_that_clearance_would_exceed_is_refused(self):
        ways = [way(1, [(20, 50), (60, 50)], highway='primary', bridge='yes', layer='1'),
                way(2, [(40, 10), (40, 90)], railway='rail')]
        spec = spec_of([{'structure': record(ways, 1)}], params={'max_span': 80},
                       join_pins=[{'member': 'structure-1', 'with': 'structure-9', 'neighbour': 'structure_0_0_9',
                                   'kind': 'route', 'at': [20, 50], 'level': 12, 'direction': 'east',
                                   'cell': [0, 0]}], build_alone='test')
        with JournalWorld() as jw:
            with self.assertRaisesRegex(S.StructureRefused, 'cannot be lowered'):
                S.build(spec, jw.reg, ground())

    def test_splitting_needs_a_complex_with_more_than_one_member(self):
        with self.assertRaisesRegex(ValueError, 'nothing to split out'):
            S.split_member(footbridge_spec(), 'structure-1', 2, ground())
        with self.assertRaisesRegex(ValueError, 'no member'):
            S.split_member(two_road_bridges(), 'structure-9', 2, stepped())


if __name__ == '__main__':
    unittest.main()
