"""A road bridge and its pavements as one spec (ADR 009, bridge parts), synthetic only."""
from __future__ import annotations

import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import cell_registry as registry
import cellmath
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

    def test_grouped_plan_places_what_separate_specs_place_and_says_what_is_not_combined(self):
        item = candidate()
        with JournalWorld() as jw:
            apart = self.separately(jw, item)
        with JournalWorld() as jw:
            plan, doc = S.build(spec_from(item), jw.reg, flat)
        together = members_of(doc)
        for osm_id, member in together.items():
            self.assertEqual(member['status'], 'planned')
            self.assertEqual(member['blocks'], apart[osm_id]['blocks'], osm_id)
            self.assertEqual(member['clear'], apart[osm_id]['clear'], osm_id)
        text = S.report(doc)
        self.assertEqual(text.count('pavement not combined yet'), 2)
        self.assertEqual(text.count('pavement test against road bridge way 1'), 2)
        meta = S.metadata(spec_from(item), doc)
        self.assertEqual([m.get('pavement_of') for m in meta['members']], [None, ['1'], ['1']])
        self.assertTrue(plan.cells)

    def test_a_pavement_that_cannot_be_planned_does_not_stop_the_road_bridge(self):
        item = candidate(river(north=45))
        with JournalWorld() as jw:
            road = spec_from(item, rows=[0])
            alone, _ = S.build(road, jw.reg, flat)
            plan, doc = S.build(spec_from(item), jw.reg, flat)
        north = members_of(doc)['2']
        self.assertEqual((north['status'], north['blocks']), ('omitted', []))
        self.assertIn('pavement not built', S.report(doc))
        self.assertIn('sever', S.report(doc))
        self.assertLessEqual(set(alone.cells.items()), set(plan.cells.items()))

    def test_a_left_out_pavement_still_needs_a_regroup_but_its_spec_can_be_rebuilt(self):
        item = candidate(river(north=45))
        grouped, foot = spec_from(item), spec_from(item, rows=[1], n=2)
        with JournalWorld() as jw:
            save(jw.root, grouped)
            plan, doc = S.build(grouped, jw.reg, flat)
            jw.build(grouped['name'], 'feature', plan.cells, cell=(0, 0), meta=S.metadata(grouped, doc))
            S.build(grouped, jw.reg, flat)
            self.assertIn('Regroup', S.built_host_refusal(S.load_spec_dict(foot), jw.reg, flat))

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


if __name__ == '__main__':
    unittest.main()
