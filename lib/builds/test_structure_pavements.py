"""A road bridge and its pavements as one spec (ADR 009, bridge parts), synthetic only."""
from __future__ import annotations

import copy
import json
import math
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import cell_registry as registry
import cellmath
import pavement_members
import structure_feature as S
import structure_evidence as se
import world_frame
from cell_journal import Undo
from journal_testkit import JournalWorld


def way(osm_id, start, end, highway='footway', **tags):
    return {'osm_id': str(osm_id), 'points': [start, end],
            'tags': {'highway': highway, 'bridge': 'yes', 'layer': '1', **tags}}


def river(north=43, south=58.5):
    return [way(1, (20, 50), (80, 50), 'primary', lanes='4', sidewalk='separate'),
            way(2, (20, north), (80, north)), way(3, (20, south), (80, south))]


def flat(x, z):
    return 10


def candidate(ways=None, **kwargs):
    found = S.proposals_from_evidence(ways or river(), settled=flat, **kwargs)
    assert len(found) == 1, [f['member_ids'] for f in found]
    return found[0]


def spec_from(item, rows=None, n=1):
    spec = {k: copy.deepcopy(item[k]) for k in ('kind', 'cell', 'members', 'evidence')}
    if rows is not None:
        spec['members'] = [spec['members'][i] for i in rows]
    spec.update(n=n, name=S.structure_name(spec['cell'], n))
    return spec


def members_of(doc):
    return {m['osm_id']: m for c in doc['complexes'] for m in c['members']}


def save(root, spec):
    path = Path(root) / 'site' / 'builds' / (spec['name'] + '.json')
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(spec))
    return path


class GroupingTests(unittest.TestCase):
    def test_host_and_both_pavements_are_one_spec_with_their_test_lines(self):
        item = candidate()
        self.assertEqual(item['member_ids'], ['structure-1', 'structure-2', 'structure-3'])
        self.assertEqual(item['refs'], ['w1', 'w2', 'w3'])
        self.assertEqual(item['label'], 'road bridge (3 members)')
        self.assertEqual(item['members'][0]['structure']['tags']['sidewalk'], 'separate')
        self.assertNotIn('pavement_test', item['members'][0])
        self.assertEqual([m['pavement_test']['host'] for m in item['members'][1:]], [['1'], ['1']])
        with tempfile.TemporaryDirectory() as tmp:
            path = S.write_candidate_spec(item, tmp, flat)
            self.assertEqual(S.pavement_hosts(S.load_spec(path)),
                             {'structure-2': ['1'], 'structure-3': ['1']})

    def test_without_ground_the_level_is_not_shown_and_nothing_is_grouped(self):
        found = S.proposals_from_evidence(river())
        self.assertEqual(len(found), 3)
        texts = [m['pavement_test']['text'] for f in found for m in f['members'] if 'pavement_test' in m]
        self.assertEqual(len(texts), 2)
        self.assertTrue(all('settled ground (unknown)' in t for t in texts))

    def test_overrides_and_split_out_change_the_grouping(self):
        found = S.proposals_from_evidence(river(), settled=flat, overrides={'2': False}, split_out={'3'})
        self.assertEqual([f['member_ids'] for f in found],
                         [['structure-1'], ['structure-2'], ['structure-3']])
        self.assertEqual(found[1]['members'][0]['params'], {'pavement_of': False})
        apart = river(north=30)
        forced = candidate(apart, overrides={'2': '1'})
        self.assertEqual(S.pavement_hosts(spec_from(forced)), {'structure-2': ['1'], 'structure-3': ['1']})

    def test_a_footway_route_carrying_on_from_a_pavement_comes_along(self):
        ways = river()[:2] + [way(4, (80, 43), (100, 30), 'steps')]
        item = candidate(ways)
        self.assertEqual(item['member_ids'], ['structure-1', 'structure-2', 'structure-4'])
        self.assertEqual(list(S.pavement_hosts(spec_from(item))), ['structure-2'])

    def test_proposal_reads_the_overrides_saved_on_specs(self):
        frame = world_frame.WorldFrame({'crs': 'EPSG:3857', 'offsets': {'easting': 0, 'northing': 0},
                                        'y_offset': 0})
        features = [{'type': 'Feature', 'properties': {'osm_id': w['osm_id'], **w['tags']},
                     'geometry': {'type': 'LineString', 'coordinates': [
                         list(reversed(world_frame.mc_to_wgs84(x, z, frame))) for x, z in w['points']]}}
                    for w in river()]
        with JournalWorld() as jw:
            clip = jw.root / 'reference/vector_map/place/highways.geojson'
            clip.parent.mkdir(parents=True)
            clip.write_text(json.dumps({'type': 'FeatureCollection', 'features': features}))
            with mock.patch.object(S, '_cached_terrain', return_value=flat):
                found = S.proposal((0, 0), jw.reg, frame=frame)
                self.assertEqual([len(f['members']) for f in found], [3])
                alone = S.proposals_from_evidence(river()[2:])[0]
                saved = spec_from(alone, n=2)
                saved['members'][0]['params'] = {'pavement_of': False}
                save(jw.root, saved)
                again = S.proposal((0, 0), jw.reg, frame=frame)
            self.assertEqual(sorted(len(f['members']) for f in again), [1, 2])

    def test_missing_lidar_leaves_the_level_unknown(self):
        with mock.patch('railway_feature.ground_for_box', side_effect=FileNotFoundError('no lidar')):
            self.assertIsNone(S._cached_terrain()(10, 10))

    def test_pavement_of_is_a_path_member_parameter(self):
        spec = spec_from(candidate())
        spec['members'][1]['params'] = {'pavement_of': 1}
        self.assertEqual(S.load_spec_dict(spec)['members'][1]['params'], {'pavement_of': '1'})
        for change in (lambda s: s['members'][0].update(params={'pavement_of': '1'}),
                       lambda s: s['members'][1].update(params={'pavement_of': True}),
                       lambda s: s.update(params={'pavement_of': False}),
                       lambda s: s['members'][1].update(pavement_test={'pavement': True, 'host': None, 'text': ''})):
            bad = copy.deepcopy(spec)
            change(bad)
            with self.assertRaisesRegex(ValueError, 'pavement'):
                S.load_spec_dict(bad)


FRAME = {'crs': 'EPSG:3857', 'offsets': {'easting': 0, 'northing': 0}, 'y_offset': 0}


class RegistryTests(unittest.TestCase):
    """Grouped proposals run through ``candidate_groups`` against existing specs."""

    def setUp(self):
        cellmath.reload_grid({'cell': {'size': 128, 'home': [0, 0]}})
        self.addCleanup(cellmath.reload_grid)
        self.frame = world_frame.WorldFrame(FRAME)

    def clip(self, jw, ways):
        features = [{'type': 'Feature', 'properties': {'osm_id': w['osm_id'], **w['tags']},
                     'geometry': {'type': 'LineString', 'coordinates': [
                         list(reversed(world_frame.mc_to_wgs84(x, z, self.frame))) for x, z in w['points']]}}
                    for w in ways]
        clip = jw.root / 'reference/vector_map/place/highways.geojson'
        clip.parent.mkdir(parents=True, exist_ok=True)
        clip.write_text(json.dumps({'type': 'FeatureCollection', 'features': features}))

    def groups(self, jw, *, lidar=flat):
        with mock.patch.object(S, '_cached_terrain', return_value=lidar):
            items = S.proposal((0, 0), jw.reg, frame=self.frame)
            out = registry.candidate_groups(jw.reg, (0, 0), items)
        self.proposed = {item['name']: item['refs'] for item in items}
        return {state: {row['id']: row for row in rows} for state, rows in out.items()}

    def save_alone(self, jw, ways, osm_id, *, build=False):
        """Save (and build) one way's spec under the name it has ungrouped."""
        found = S.proposals_from_evidence(ways)
        item = next(f for f in found if f['refs'] == ['w' + osm_id])
        spec = {k: copy.deepcopy(item[k]) for k in ('kind', 'name', 'cell', 'n', 'members', 'evidence')}
        spec['members'][0].pop('pavement_test', None)
        save(jw.root, spec)
        if build:
            doc = S.plan_complex(spec, flat, jw.reg)
            cells = {(x, y, z): b for c in doc['complexes'] for m in c['members'] for x, y, z, b in m['blocks']}
            jw.build(spec['name'], 'feature', cells, cell=(0, 0), meta=S.metadata(spec, doc))
        return spec['name']

    def test_footways_of_a_built_road_only_host_are_deferred_with_the_regroup_reason(self):
        with JournalWorld() as jw:
            self.clip(jw, river())
            host = self.save_alone(jw, river(), '1', build=True)
            out = self.groups(jw)
        self.assertEqual(sorted(out['deferred']), ['structure_0_0_2', 'structure_0_0_3'])
        for name, ref in (('structure_0_0_2', 'w2'), ('structure_0_0_3', 'w3')):
            row = out['deferred'][name]
            self.assertEqual(row['refs'], [ref])
            self.assertIn('already built as ' + host, row['reason'])
            self.assertIn('Regroup', row['reason'])
        self.assertNotIn(host, out['eligible'])

    def test_footways_beside_a_saved_or_planned_road_only_host_stay_eligible(self):
        for how in ('spec', 'note'):
            with self.subTest(how=how), JournalWorld() as jw:
                self.clip(jw, river())
                if how == 'spec':
                    self.save_alone(jw, river(), '1')
                else:
                    registry.note(jw.reg, (0, 0), 'plan_feature', 'road bridge\nrefs: w1', 'structure_0_0_1')
                out = self.groups(jw)
                eligible = {ref for row in out['eligible'].values() for ref in row['refs']}
                self.assertEqual(eligible - {'w1'}, {'w2', 'w3'}, out)

    def test_grouping_never_renames_another_bridge(self):
        ways = river()[:2] + [way(9, (20, 100), (80, 100), 'primary')]
        for lidar in (flat, lambda x, z: None):
            with self.subTest(lidar=lidar), JournalWorld() as jw:
                self.clip(jw, ways)
                footway = self.save_alone(jw, ways, '2', build=True)
                other = self.save_alone(jw, ways, '9')
                out = self.groups(jw, lidar=lidar)
                self.assertEqual((footway, other), ('structure_0_0_2', 'structure_0_0_3'))
                self.assertEqual(self.proposed, {'structure_0_0_1': ['w1'], footway: ['w2'], other: ['w9']})
                self.assertEqual(sorted(out['eligible']), ['structure_0_0_1', other])
                self.assertNotIn('claimed', out)

    def test_an_unrecorded_group_takes_the_host_name_and_leaves_other_numbers(self):
        ways = river() + [way(9, (20, 100), (80, 100), 'primary')]
        with JournalWorld() as jw:
            self.clip(jw, ways)
            other = self.save_alone(jw, ways, '9')
            out = self.groups(jw)
            self.assertEqual(other, 'structure_0_0_4')
            self.assertEqual(out['eligible']['structure_0_0_1']['refs'], ['w1', 'w2', 'w3'])
            self.assertEqual(sorted(out['eligible']), ['structure_0_0_1', other])
            with mock.patch.object(S, '_cached_terrain', return_value=flat):
                items = S.proposal((0, 0), jw.reg, frame=self.frame)
                registry.record_feature_candidates(jw.reg, '0,0', items)
            # once recorded as one, it stays one: by its note, and by its saved spec
            self.assertEqual(self.groups(jw)['eligible'], {})
            self.assertEqual(self.proposed['structure_0_0_1'], ['w1', 'w2', 'w3'])
            S.write_candidate_spec(next(i for i in items if i['name'] == 'structure_0_0_1'), jw.root, flat)
            self.groups(jw)
            self.assertEqual(self.proposed['structure_0_0_1'], ['w1', 'w2', 'w3'])

    def test_a_group_losing_a_member_to_another_proposal_offers_the_rest_apart(self):
        item = candidate()
        station = {'kind': 'station', 'id': 'station_0_0_1', 'cell': [0, 0], 'n': 1, 'refs': ['w1', 'w7', 'w8', 'w9'],
                   'structures': [{'structure': {'osm_id': r}} for r in ('1', '7', '8', '9')]}
        with JournalWorld() as jw:
            out = registry.candidate_groups(jw.reg, (0, 0), [item, station])
        self.assertEqual({r['id']: r['refs'] for r in out['eligible'] if r['kind'] == 'structure'},
                         {'structure_0_0_2': ['w2'], 'structure_0_0_3': ['w3']})
        self.assertEqual([row['id'] for row in out['claimed']], ['structure_0_0_1'])
        self.assertEqual(S.ungroup(item)[0]['refs'], ['w1'])

    def test_an_undone_footway_elsewhere_does_not_count_as_built(self):
        with JournalWorld() as jw:
            self.save_alone(jw, river(), '1', build=True)
            foot = S.load_spec_dict(spec_from(candidate(), rows=[1], n=7))
            jw.build('structure_0_0_8', 'feature', {(0, 20, 0): 'minecraft:stone'}, cell=(0, 0),
                     meta={'kind': 'structure', 'members': [{'osm_id': '2'}]})
            self.assertEqual(S.built_host_refusal(foot, jw.reg, flat), '')
            jw.reg.change(Undo('structure_0_0_8'), jw.apply)
            self.assertIn('Regroup', S.built_host_refusal(foot, jw.reg, flat))
            own = {**foot, 'name': 'structure_0_0_8'}
            self.assertEqual(S.built_host_refusal(own, jw.reg, flat), '')

    def test_a_spec_saved_without_sidewalk_tags_is_still_the_same_spec(self):
        item = candidate()
        spec = spec_from(item)
        del spec['members'][0]['structure']['tags']['sidewalk']
        for member in spec['members']:
            member.pop('pavement_test', None)
        with tempfile.TemporaryDirectory() as tmp:
            path = save(tmp, spec)
            self.assertEqual(S.write_candidate_spec(item, tmp, flat), path)
            spec['members'][0]['structure']['tags']['sidewalk'] = 'no'
            save(tmp, spec)
            with self.assertRaisesRegex(ValueError, 'spec differs'):
                S.write_candidate_spec(item, tmp, flat)


class PlanTests(unittest.TestCase):
    def separately(self, jw, grouped):
        """Road alone, then each footway alone beside the saved road spec, as before grouping."""
        road = spec_from(grouped, rows=[0])
        save(jw.root, road)
        out = dict(members_of(S.plan_complex(road, flat, jw.reg)))
        for row in (1, 2):
            foot = spec_from(grouped, rows=[row], n=row + 1)
            del foot['members'][0]['pavement_test']
            out.update(members_of(S.plan_complex(foot, flat, jw.reg)))
        return out

    def test_a_footway_route_carrying_on_from_a_pavement_joins_its_level(self):
        item = candidate(river()[:2] + [way(4, (80, 43), (100, 30), 'steps')])
        with JournalWorld() as jw:
            _plan, doc = S.build(spec_from(item), jw.reg, flat)
        self.assertEqual(doc['failures'], [])
        self.assertEqual(len(doc['complexes']), 1)
        members = members_of(doc)
        steps = next(j for j in members['4']['joins'] if j['at'] == [80, 43])
        self.assertEqual(steps['level'], members['2']['level']['top'])

    def test_a_footway_is_refused_beside_a_host_built_without_it(self):
        item = candidate()
        road, grouped = spec_from(item, rows=[0]), spec_from(item)
        foot = spec_from(item, rows=[1], n=2)
        with JournalWorld() as jw:
            save(jw.root, road)
            plan, doc = S.build(road, jw.reg, flat)
            jw.build(road['name'], 'feature', plan.cells, cell=(0, 0), meta=S.metadata(road, doc))
            for spec in (foot, grouped):
                with self.assertRaisesRegex(S.StructureRefused, 'already built as ' + road['name'] + '.*Regroup'):
                    S.build(spec, jw.reg, flat)
            with self.assertRaisesRegex(ValueError, 'Regroup'):
                S.write_candidate_spec(item, jw.root, flat, reg=jw.reg)
            allowed = copy.deepcopy(foot)
            allowed['members'][0]['params'] = {'pavement_of': False}
            self.assertEqual(S.built_host_refusal(S.load_spec_dict(allowed), jw.reg, flat), '')

    def test_a_footway_already_built_can_be_built_again(self):
        item = candidate()
        road, foot = spec_from(item, rows=[0]), spec_from(item, rows=[1], n=2)
        with JournalWorld() as jw:
            save(jw.root, road)
            for spec in (foot, road):
                doc = S.plan_complex(spec, flat, jw.reg)
                cells = {(x, y, z): b for c in doc['complexes'] for m in c['members']
                         for x, y, z, b in m['blocks']}
                jw.build(spec['name'], 'feature', cells, cell=(0, 0), meta=S.metadata(spec, doc))
            self.assertEqual(S.built_host_refusal(S.load_spec_dict(foot), jw.reg, flat), '')

    def test_a_grouped_feature_still_gives_the_ground_layer_its_deck(self):
        item = candidate()
        with JournalWorld() as jw:
            spec = spec_from(item)
            plan, doc = S.build(spec, jw.reg, flat)
            jw.build(spec['name'], 'feature', plan.cells, cell=(0, 0), meta=S.metadata(spec, doc))
            columns = S.landed_bridge_columns(jw.reg, (20, 40, 80, 60),
                                              lambda x, y, z: jw.blocks.read((x, y, z)))
        self.assertIn((50, 50), columns)


def valley(x, z):
    """Banks at 10 with a river under the middle of the deck; one low sample past a footway end."""
    if (x, z) == (81, 59):
        return 7
    return 4 if 30 < x < 70 else 10


def diagonal(x, z):
    return 4 if 30 < (x + z) / 2 < 60 else 10


def offset_line(off, start=20, end=70):
    d = off / math.sqrt(2)
    return (start - d, start + d), (end - d, end + d)


def combined(ways, ground, **params):
    """Plan the one proposal of ``ways`` as a saved spec."""
    found = S.proposals_from_evidence(ways, settled=ground)
    assert len(found) == 1, [f['member_ids'] for f in found]
    spec = spec_from(found[0])
    spec['params'] = params or {'pier_spacing': 8}
    with JournalWorld() as jw:
        plan, doc = S.build(spec, jw.reg, ground)
    return spec, plan, doc


def solid(cells, x, y, z):
    block = cells.get((x, y, z), 'minecraft:air')
    return block != 'minecraft:air' and not block.startswith(('minecraft:iron_bars', 'minecraft:stone_brick_wall'))


def walkable(cells, start) -> set:
    """Columns reached from ``start`` on built surfaces, a step of one block at most."""
    stand = {}
    for x, y, z in cells:
        if solid(cells, x, y, z) and all(cells.get((x, y + k, z), 'minecraft:air') == 'minecraft:air'
                                         for k in (1, 2)):
            stand.setdefault((x, z), []).append(y)
    todo = [(start, max(stand[start]))]
    seen = set(todo)
    while todo:
        (x, z), y = todo.pop()
        for col in ((x + 1, z), (x - 1, z), (x, z + 1), (x, z - 1)):
            for level in stand.get(col, ()):
                if abs(level - y) <= 1 and (col, level) not in seen:
                    seen.add((col, level))
                    todo.append((col, level))
    return {col for col, _y in seen}


def columns_of(cells, *blocks) -> set:
    return {(x, z) for (x, _y, z), b in cells.items() if b in blocks}


def connected(columns) -> bool:
    """Face-connected in plan."""
    todo = [next(iter(columns))]
    seen = set(todo)
    while todo:
        x, z = todo.pop()
        for col in ((x + 1, z), (x - 1, z), (x, z + 1), (x, z - 1)):
            if col in columns and col not in seen:
                seen.add(col)
                todo.append(col)
    return seen == set(columns)


BARS, ROAD, KERB, PAVING = ('minecraft:iron_bars', 'minecraft:gray_concrete', 'minecraft:smooth_stone',
                            'minecraft:light_gray_concrete')


class CombinedTests(unittest.TestCase):
    """ADR 009 bridge parts, acceptance 1 and 2."""

    @classmethod
    def setUpClass(cls):
        cls.spec, cls.plan, cls.doc = combined(river(), valley)
        cls.cells = cls.plan.cells

    def test_one_feature_with_carriageway_kerb_and_pavement_strips_flush(self):
        self.assertEqual(len(self.doc['complexes']), 1)
        self.assertEqual({m['status'] for m in members_of(self.doc).values()}, {'planned'})
        self.assertEqual({m['level']['top'] for m in members_of(self.doc).values()}, {10})
        across = {z: self.cells[(50, 10, z)] for z in range(41, 61)}
        self.assertEqual(across, {**dict.fromkeys((41, 42, 58, 59, 60), PAVING),
                                  **dict.fromkeys((43, 57), KERB), **dict.fromkeys(range(44, 57), ROAD)})
        self.assertNotIn((50, 10, 40), self.cells)
        self.assertNotIn((50, 10, 61), self.cells)

    def test_the_only_edges_are_one_unbroken_rail_on_each_outer_side(self):
        bars = columns_of(self.cells, BARS)
        self.assertEqual(bars, {(x, z) for x in range(20, 81) for z in (41, 60)})
        self.assertEqual(columns_of(self.cells, 'minecraft:stone_brick_wall'), set())

    def test_pier_rows_stand_once_across_the_whole_width(self):
        members = members_of(self.doc)
        self.assertEqual((members['2']['supports'], members['3']['supports']), ([], []))
        under = {}
        for x, y, z in members['1']['supports']:
            if y == 8:
                under.setdefault(x, set()).add(z)
        rows = {x: zs for x, zs in under.items() if 30 < x < 70}
        self.assertTrue(rows)
        self.assertTrue(all(zs == set(range(41, 61)) for zs in rows.values()), rows)
        self.assertTrue(all(b - a > 1 for a, b in zip(sorted(rows), sorted(rows)[1:])))

    def test_every_footway_end_is_reached_on_paving(self):
        reached = walkable(self.cells, (20, 43))
        self.assertLessEqual({(80, 43), (20, 59), (80, 59)}, reached)

    def test_the_plan_lists_parts_and_gaps(self):
        rows = self.doc['bridge_parts']
        built = {r['part'] for r in rows if 'builds' in r}
        self.assertEqual(built, {'carriageway', 'kerb', 'pavement', 'pier', 'abutment', 'railing'})
        self.assertEqual({r['part'] for r in rows if 'gap' in r},
                         {'continuous top rail', 'kerb bollards', 'lamp posts'})
        text = S.report(self.doc)
        self.assertIn('gap lamp posts: left out of the first version', text)
        self.assertNotIn('not combined', text)
        self.assertEqual(S.metadata(self.spec, self.doc)['bridge_parts'], rows)

    def test_a_diagonal_bridge_has_no_holes_and_no_inner_edges(self):
        ways = [way(1, *offset_line(0), 'primary', lanes='4'), way(2, *offset_line(7)),
                way(3, *offset_line(-8.5))]
        _spec, plan, doc = combined(ways, diagonal)
        self.assertEqual(doc['failures'], [])
        cells = plan.cells

        def offset(x, z):
            return (z - x) / math.sqrt(2)

        for x in range(10, 81):
            for z in range(10, 81):
                along, off = (x + z) / math.sqrt(2), offset(x, z)
                if 20 * math.sqrt(2) <= along <= 70 * math.sqrt(2) and -9 <= off <= 8:
                    self.assertIn((x, 10, z), cells, (x, z))
        bars = columns_of(cells, BARS)
        for side in (1, -1):
            rail = {c for c in bars if offset(*c) * side > 0}
            self.assertTrue(rail)
            self.assertGreater(min(abs(offset(*c)) for c in rail), 8)
            self.assertTrue(connected(rail), sorted(rail))
        ends = [(int(math.floor(x + .5)), int(math.floor(z + .5)))
                for w in ways[1:] for x, z in w['points']]
        self.assertLessEqual(set(ends), walkable(cells, ends[0]))
        # each pier row is one unbroken diagonal line under the whole width
        rows = {}
        for x, y, z in members_of(doc)['1']['supports']:
            if y < 9 and 31 < (x + z) / 2 < 59:
                rows.setdefault(x + z, set()).add(x)
        self.assertTrue(rows)
        for line, xs in rows.items():
            self.assertEqual(sorted(xs), list(range(min(xs), max(xs) + 1)), line)
            self.assertLess(offset(max(xs), line - max(xs)), -9, line)
            self.assertGreater(offset(min(xs), line - min(xs)), 8, line)

    def test_a_road_bending_away_at_the_abutment_leaves_no_hole_in_the_deck(self):
        for bend in (30, 40):
            ways = river()
            for w in ways:
                w['tags']['maxheight'] = '5'
            ways[0]['tags']['name'] = 'High Street'
            turn = math.radians(bend)
            ways.append({'osm_id': '8', 'points': [(80, 50), (80 + 60 * math.cos(turn), 50 - 60 * math.sin(turn))],
                         'tags': {'highway': 'primary', 'name': 'High Street', 'lanes': '4'}})
            ways.append({'osm_id': '9', 'points': [(50, 20), (50, 80)], 'tags': {'highway': 'residential'}})
            _spec, plan, doc = combined(ways, flat)
            self.assertEqual(doc['failures'], [], bend)
            holes = [(x, z) for x in (81, 82, 83) for z in range(46, 58)
                     if not any(solid(plan.cells, x, y, z) for y in range(11, 20))]
            self.assertEqual(holes, [], bend)

    def test_a_footway_end_past_a_crossed_route_is_paved_over_it_with_rails(self):
        ways = [river()[0], way(2, (20, 43), (86, 43)), way(3, (20, 58.5), (86, 58.5)),
                {'osm_id': '9', 'points': [(83, 30), (83, 70)], 'tags': {'highway': 'footway'}}]
        _spec, plan, doc = combined(ways, lambda x, z: 4 if 81 < x < 86 else 10)
        self.assertEqual(doc['failures'], [])
        cells = plan.cells
        self.assertEqual([(y, z) for z in range(30, 71) for y in (5, 6, 7)
                          if cells.get((83, y, z), 'minecraft:air') != 'minecraft:air'], [])
        self.assertLessEqual({(86, 43), (86, 59)}, walkable(cells, (20, 43)))
        for x in (82, 83, 84, 85):
            for z in (41, 44, 57, 60):
                self.assertIn((x, 11, z), cells, (x, z))
                self.assertEqual(cells[(x, 11, z)], BARS, (x, z))

    def test_a_bending_approach_does_not_wall_a_crossed_footway_past_its_crossing_points(self):
        ways = [river()[0], way(2, (20, 43), (86, 43)), way(3, (20, 58.5), (86, 58.5)),
                {'osm_id': '7', 'points': [(50, 20), (50, 80)], 'tags': {'highway': 'residential'}},
                {'osm_id': '9', 'points': [(83, 20), (83, 80)], 'tags': {'highway': 'footway'}}]
        ways[0]['tags'].update(maxheight='5', name='High Street')
        turn = math.radians(45)
        ways.append({'osm_id': '8', 'points': [(80, 50), (80 + 60 * math.cos(turn), 50 - 60 * math.sin(turn))],
                     'tags': {'highway': 'primary', 'name': 'High Street', 'lanes': '4'}})
        _spec, plan, doc = combined(ways, flat)
        self.assertEqual(doc['failures'], [])
        # the approach runs over the footway well north of the north pavement's crossing at z 43
        self.assertTrue([p for p in plan.cells if p[0] == 83 and p[2] < 38 and p[1] > 12])
        self.assertEqual(sorted(p for p, block in plan.cells.items()
                                if p[0] == 83 and p[1] in (11, 12) and block != 'minecraft:air'), [])

    def test_a_footway_along_part_of_a_long_road_gets_no_strip_far_past_its_ends(self):
        ways = [way(1, (0, 50), (100, 50), 'primary', lanes='4'), way(2, (60, 43), (80, 43))]
        spec = spec_from(candidate(ways, overrides={'2': '1'}))
        with JournalWorld() as jw:
            plan, doc = S.build(spec, jw.reg, flat)
        self.assertEqual(doc['failures'], [])
        strip = sorted(x for x, z in columns_of(plan.cells, PAVING) if z == 41)
        self.assertLessEqual(set(range(60, 81)), set(strip))
        self.assertTrue(52 <= strip[0] and strip[-1] <= 88, (strip[0], strip[-1]))

    def test_the_rail_stays_beside_a_footway_end_the_deck_runs_past(self):
        def valley_ground(x, z):
            return 4 if 30 < x < 70 else 10

        split = [way(2, (20, 42), (50, 42)), way(3, (50, 42), (80, 42))]
        for feet in (split, [way(2, (25, 42), (75, 42))]):
            spec = spec_from(candidate([river()[0], *feet]))
            spec['params'] = {'pier_spacing': 8}
            with JournalWorld() as jw:
                plan, doc = S.build(spec, jw.reg, valley_ground)
            self.assertEqual(doc['failures'], [])
            bars = columns_of(plan.cells, BARS)
            self.assertEqual([x for x in range(20, 81) if (x, 41) not in bars], [], len(feet))

    def test_a_drop_just_past_a_road_end_puts_no_rail_across_it(self):
        for ground in (lambda x, z: 8 if x > 80 else 10, lambda x, z: 8 if x < 20 else 10):
            spec = spec_from(candidate())
            spec['params'] = {'pier_spacing': 8}
            with JournalWorld() as jw:
                plan, doc = S.build(spec, jw.reg, ground)
            self.assertEqual(doc['failures'], [])
            bars = columns_of(plan.cells, BARS)
            self.assertEqual([c for c in sorted(bars) if c[0] in (20, 80) and 45 <= c[1] <= 55], [])
            self.assertLessEqual({(20, 50), (80, 50), (20, 43), (80, 43), (20, 59), (80, 59)},
                                 walkable(plan.cells, (50, 50)))

    def test_footways_running_past_the_deck_ends_are_paved_to(self):
        ways = [river()[0], way(2, (14, 43), (86, 43))]
        _spec, plan, doc = combined(ways, flat)
        self.assertIn('paved on from the strip', S.report(doc))
        self.assertLessEqual({(86, 43)}, walkable(plan.cells, (14, 43)))

    def test_a_raised_deck_carries_its_strips_down_the_approaches(self):
        ways = river()
        ways[0]['tags']['maxheight'] = '5'
        ways.append({'osm_id': '9', 'points': [(50, 20), (50, 80)], 'tags': {'highway': 'residential'}})
        _spec, plan, doc = combined(ways, flat)
        self.assertEqual(doc['failures'], [])
        top = members_of(doc)['1']['level']['top']
        self.assertGreater(top, 10)
        self.assertEqual({m['level']['top'] for m in members_of(doc).values() if m['osm_id'] != '9'}, {top})
        cells = plan.cells
        # no support stands in the crossed road, anywhere across the combined width
        self.assertEqual([p for p in members_of(doc)['1']['supports'] if 47 <= p[0] <= 53], [])
        beyond = {z: b for (x, y, z), b in cells.items() if x == 90 and b in (PAVING, KERB, ROAD)}
        self.assertEqual((beyond[41], beyond[43], beyond[50], beyond[60]), (PAVING, KERB, ROAD, PAVING))
        self.assertLessEqual({(80, 43), (20, 59), (80, 59)}, walkable(cells, (20, 43)))

    def test_a_measured_pavement_height_sets_the_level_of_an_unmeasured_road(self):
        item = candidate()
        spec = spec_from(item)
        spec['members'][1]['structure']['height'] = {'status': 'measured', 'top': 14, 'underside': 14,
                                                     'uncertainty': 0, 'columns': 20, 'reason': 'synthetic'}
        with JournalWorld() as jw:
            _plan, doc = S.build(spec, jw.reg, flat)
        self.assertEqual({m['level']['top'] for m in members_of(doc).values()}, {14})
        self.assertIn('taken from pavement way 2', S.report(doc))

    def test_the_strip_follows_the_surface_tag_and_a_closed_cycleway_is_a_cycle_lane(self):
        ways = [river()[0], way(2, (20, 43), (80, 43), 'cycleway', foot='no', surface='asphalt'),
                way(3, (20, 58.5), (80, 58.5), surface='sett')]
        _spec, plan, doc = combined(ways, flat)
        self.assertEqual(plan.cells[(50, 10, 41)], ROAD)
        self.assertEqual(plan.cells[(50, 10, 59)], 'minecraft:polished_granite')
        self.assertIn('cycle_lane', {r['part'] for r in doc['bridge_parts']})

    def test_outer_edges_take_the_strip_read_and_tagged_sidewalks_without_a_footway_are_a_gap(self):
        ways = [way(1, (20, 50), (80, 50), 'primary', lanes='4', sidewalk='both'), river()[1]]
        spec = spec_from(candidate(ways))
        spec['members'][1]['material_hint'] = {'parapet_block': 'minecraft:stone_brick_wall'}
        spec['bridge_parts'] = [{'part': 'arch', 'sources': ['street:1'], 'gap': 'no arches'}]
        with JournalWorld() as jw:
            plan, doc = S.build(spec, jw.reg, flat)
        self.assertEqual({z for _x, z in columns_of(plan.cells, 'minecraft:stone_brick_wall')}, {41})
        self.assertEqual({z for _x, z in columns_of(plan.cells, BARS)}, {56})
        gaps = {r['part'] for r in doc['bridge_parts'] if 'gap' in r}
        self.assertLessEqual({'arch', 'pavement known only from sidewalk tags'}, gaps)
        for bad in ({'part': 'arch', 'sources': ['x'], 'builds': 'no'}, {'part': 'pier', 'sources': []}):
            with self.assertRaisesRegex(ValueError, 'bridge_parts'):
                S.load_spec_dict({**spec, 'bridge_parts': [bad]})

    def test_the_override_works_both_ways(self):
        apart = [river()[0], way(2, (20, 38), (80, 38))]
        self.assertEqual(len(S.proposals_from_evidence(apart, settled=flat)), 2)
        forced = spec_from(candidate(apart, overrides={'2': '1'}))
        with JournalWorld() as jw:
            plan, _doc = S.build(forced, jw.reg, flat)
        self.assertEqual({z for _x, z in columns_of(plan.cells, BARS)}, {37, 56})
        self.assertEqual(plan.cells[(50, 10, 40)], PAVING)
        refused = spec_from(candidate())
        for member in refused['members'][1:]:
            member['params'] = {'pavement_of': False}
        self.assertEqual(S.pavement_hosts(refused), {})
        with JournalWorld() as jw:
            _plan, doc = S.build(refused, jw.reg, flat)
        self.assertNotIn('bridge_parts', doc)

    def test_each_disqualified_footway_stays_its_own_footbridge(self):
        road = way(1, (20, 50), (80, 50), 'primary', lanes='4')
        cases = {'4 block gap': [road, way(2, (20, 38), (80, 38))],
                 'other layer': [road, way(2, (20, 43), (80, 43), layer='2')],
                 'crossing': [road, way(2, (50, 30), (50, 70))],
                 'steps': [road, way(2, (20, 43), (80, 43), 'steps')],
                 'no sidewalk': [{**road, 'tags': {**road['tags'], 'sidewalk': 'no'}}, way(2, (20, 43), (80, 43))]}
        for name, ways in cases.items():
            with self.subTest(name):
                found = S.proposals_from_evidence(ways, settled=flat)
                self.assertEqual(sorted(len(f['members']) for f in found), [1, 1])
        ways = [road, way(2, (20, 43), (80, 43))]
        records = [se.to_dict(x) for x in se.build_structures(ways)]
        for row, top in zip(records, (14, 17)):
            row['height'] = {'status': 'measured', 'top': top, 'underside': top, 'uncertainty': 0}
        self.assertFalse(pavement_members.judge_pavements(records, flat)['2']['pavement'])
        found = S.proposals_from_evidence(ways, settled=flat, split_out={'2'})
        self.assertEqual(len(found), 2)
        split = spec_from(candidate(ways))
        split['members'][1]['split_out'] = True
        self.assertEqual(S.pavement_hosts(split), {})


if __name__ == '__main__':
    unittest.main()
