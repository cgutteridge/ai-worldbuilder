"""Addition-only railway deck updates through ordinary planners and the journal."""
from __future__ import annotations

import copy
import io
import json
import unittest
from contextlib import redirect_stdout
from dataclasses import replace
from types import SimpleNamespace
from unittest import mock

import crossing_feature as C
import railway_feature as F
import station_feature as S
import station_plan
import structure_evidence as se
import structure_feature
from cell_journal import Build, Note, Refused, Undo
from journal_testkit import JournalWorld, LiveApplyCase
from planned_decks import deck_record, report_railway_updates
from railway_evidence import LevelCrossing, Way, build_lines, THROUGH
from station_fixtures import candidate, ground, way


def evidence():
    """Station first, two unknown decks further along, then a level crossing."""
    hm = ground()
    ways = [Way(str(i), THROUGH, ((0, z), (300, z)), (('railway', 'rail'),))
            for i, z in ((1, 0), (2, 4))]
    roads = [way(i, [(i, -20), (i, 20)], highway='footway', bridge='yes', layer='1')
             for i in (220, 250)]
    lines = build_lines(ways, overhead=roads)
    lines = [replace(line, crossings=tuple(LevelCrossing('n-cross', line.id, ti, (280, z), 280,
                                                        None, None, None, None, None)
                                            for ti, z in enumerate((0, 4)))) for line in lines]
    unknown = {str(i): SimpleNamespace(height=se.DeckHeight(se.UNKNOWN, None, None, 0, 0, 'fixture'))
               for i in (220, 250)}
    return hm, lines, roads, unknown


def railway(lines, hm, decks, **kw):
    return F.plan_feature(lines, hm, (0, 0), structures=decks,
                          crossing_roads={'n-cross': {'highway': 'residential', 'width': '4'}}, **kw)


def crossing(raw):
    gaps = [g for p in raw['plans'] for g in p['gaps'] if g['kind'] == 'crossing']
    return {'kind': 'crossing', 'name': 'crossing_2_0_1', 'cell': [2, 0], 'n': 1,
            'abutments': [{'feature': raw['name'], 'line_id': raw['plans'][0]['line_id'],
                           'source': 'n-cross', 'ends': [g['ends'][i] for g in gaps]} for i in range(2)],
            'tracks': [{'track_index': g['track_index'], 'columns': g['columns']} for g in gaps],
            'road': {'way_ids': ['road-cross'], 'surface': 'tarmac',
                     'columns': [list(q) for q in sorted({(x, z) for g in gaps for x, _z in g['columns'] for z in range(-2, 7)})]},
            'evidence': {'osm': {}, 'frames': ['synthetic']}}


class TestAmendmentWorkflow(LiveApplyCase):
    def setUp(self):
        super().setUp()
        self.hm, self.lines, self.roads, self.decks = evidence()
        self.raw = railway(self.lines, self.hm, self.decks)
        self.base = F.build(self.raw)
        self.blocks.write((220, 29, 0), 'minecraft:dirt')  # unowned substrate inside the unknown gap
        with redirect_stdout(io.StringIO()):
            self.run_apply(self.base, cell=(0, 0), meta=F.metadata(self.raw), strict=True)
        self.base_seq = next(F.active_railways(self.reg())).seq

    def saved(self, raw):
        path = self.t / 'site' / 'builds' / (raw['name'] + '.json')
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(raw))
        return path

    def run_spec(self, raw, *, apply=True):
        with mock.patch('site_lock.check', lambda owner=None: None), redirect_stdout(io.StringIO()):
            return F.run(self.saved(raw), do_apply=apply, reg=self.reg())

    def amendment(self, *ids):
        decks = {**self.decks, **{str(i): deck_record(40, 39, 'synthetic saved deck') for i in ids}}
        return railway(self.lines, self.hm, decks, reg=self.reg(), amend=True)

    def later_builds(self):
        path = S.write_candidate_spec(candidate(False), self.t, self.hm,
                                      railway_features=[self.raw['name']], reg=self.reg())
        station = S.load_spec(path)
        site, doc = S.build(station, self.reg(), self.hm)
        cross = crossing(self.raw)
        cross_plan = C.build(cross, self.reg(), self.hm)
        with redirect_stdout(io.StringIO()):
            self.run_apply(site, cell=station['cell'], meta=S.metadata(station, doc), strict=True)
            self.run_apply(cross_plan, cell=cross['cell'], meta=C.metadata(cross), strict=True)
        return station, site, cross, cross_plan

    def test_real_planners_preserve_later_station_crossing_and_lossless_child_undo(self):
        station, site, cross, cross_plan = self.later_builds()
        before = self.blocks.read_many(set(self.base.cells) | set(site.cells) | set(cross_plan.cells))
        owners_before = self.reg().owners(((0, 0), (1, 0), (2, 0), (0, -1), (1, -1), (2, -1)))
        raw = self.amendment(220)
        self.run_spec(raw, apply=False)
        self.assertFalse(self.entries(raw['name']))
        additions = F.amendment_plan(raw, F.build(raw), self.reg()).cells
        additions_before = self.blocks.read_many(additions)
        added = self.run_spec(raw)
        self.assertTrue(added.cells)
        self.assertFalse(set(added.cells) & set(before))
        self.assertEqual(before, self.blocks.read_many(before))
        self.assertEqual(owners_before, {q: o for q, o in self.reg().owners(
            ((0, 0), (1, 0), (2, 0), (0, -1), (1, -1), (2, -1))).items() if q in owners_before})
        self.assertEqual(next(F.active_railways(self.reg())).seq, self.base_seq)
        self.assertEqual(F.railway_owners(self.reg())[raw['name']], self.raw['name'])
        rail_columns = {(r[0], r[2]) for p in raw['plans'] for r in p['rails']}
        self.assertTrue((220, 0) in rail_columns)
        self.assertIn((220, 0), F.reserved_columns((1, 0), self.reg()))
        structure = self.structure_spec(220)
        structure_feature.require_rails_under(structure, self.reg())
        # Station readiness must see amendment-owned rails as its named railway.
        extended = copy.deepcopy(station)
        for track in extended['tracks']:
            track['points'][-1][0] = 240
        rails, _cols = S.require_ready(extended, self.reg())
        self.assertIn((220, 0), rails)
        with redirect_stdout(io.StringIO()):
            self.run_undo(raw['name'])
        self.assertEqual(before, self.blocks.read_many(before))
        self.assertEqual(self.blocks.read_many(added.cells), additions_before)
        self.assertNotIn(raw['name'], F.railway_owners(self.reg()))
        with self.assertRaises(C.NotReady):
            structure_feature.require_rails_under(structure, self.reg())
        reapplied = self.run_spec(raw)
        self.assertEqual(reapplied.cells, added.cells)
        structure_feature.require_rails_under(structure, self.reg())
        self.assertEqual(before, self.blocks.read_many(before))

    def structure_spec(self, osm_id):
        railways = [way(i, [(0, z), (300, z)], railway='rail') for i, z in ((1, 0), (2, 4))]
        member = next(st for st in se.build_structures(self.roads + railways) if st.osm_id == str(osm_id))
        return {'kind': 'structure', 'name': 'structure_1_0_1', 'cell': [1, 0], 'n': 1,
                'members': [{'structure': se.to_dict(member)}], 'evidence': {'osm': {}, 'frames': []},
                'planned_decks': {str(osm_id): {'top': 40, 'underside': 39}}}

    def test_two_amendments_require_reverse_undo_and_can_reapply_in_order(self):
        first = self.amendment(220)
        p1 = self.run_spec(first)
        second = self.amendment(220, 250)
        p2 = self.run_spec(second)
        self.assertFalse(set(p1.cells) & set(p2.cells))
        with self.assertRaisesRegex(Refused, 'dependent'):
            self.reg().change(Undo(self.raw['name']), lambda w: self.blocks.write_many(w.cells))
        with self.assertRaisesRegex(Refused, 'dependent'):
            self.reg().change(Undo(first['name']), lambda w: self.blocks.write_many(w.cells))
        with redirect_stdout(io.StringIO()):
            self.run_undo(second['name'])
        decks = {d['osm_id']: d['status'] for d in next(F.active_railways(self.reg())).meta['deck_evidence']}
        self.assertEqual(decks, {'220': 'planned', '250': 'unknown'})
        with redirect_stdout(io.StringIO()):
            self.run_undo(first['name'])
        self.assertNotIn(first['name'], F.railway_owners(self.reg()))
        self.assertEqual(self.run_spec(first).cells, p1.cells)
        self.assertEqual(self.run_spec(second).cells, p2.cells)
        self.assertEqual(self.reg().recorded(self.raw['name']), self.base.cells)

    def test_destructive_replans_and_new_solid_conflicts_fail_without_journal_changes(self):
        raw = self.amendment(220)
        plan = F.build(raw)
        old = next(iter(self.base.cells))
        with self.assertRaisesRegex(ValueError, 'not additive'):
            railway(self.lines, {**self.hm, 'terrain': self.hm['terrain'] + 1, 'h': self.hm['h'] + 1},
                    {**self.decks, '220': deck_record(40, 39, 'saved')}, reg=self.reg(), amend=True)
        for mutation in ('drop', 'change'):
            bad = copy.deepcopy(plan)
            if mutation == 'drop':
                bad.cells.pop(old)
            else:
                bad.cells[old] = 'minecraft:diamond_block'
            with self.assertRaisesRegex(ValueError, 'not additive'):
                F.amendment_plan(raw, bad, self.reg())
        additions = F.amendment_plan(raw, F.build(raw), self.reg())
        pos = next(q for q, state in additions.cells.items() if state != 'minecraft:air')
        later = type(self.base)('station_1_0_9')
        later.set(*pos, additions.cells[pos])  # even equal blocks cannot be claimed
        with redirect_stdout(io.StringIO()):
            self.run_apply(later, cell=(1, 0))
        entries = self.entries()
        with self.assertRaisesRegex(ValueError, 'conflicts with station_1_0_9'):
            self.run_spec(raw)
        self.assertEqual(self.entries(), entries)

    def test_new_clear_air_preserves_later_feature_but_not_older_owners(self):
        raw = self.amendment(220)
        plan = F.amendment_plan(raw, F.build(raw), self.reg())
        rail_columns = {(x, z) for corridor in raw['plans']
                        for x, _y, z, _shape, _state in corridor['rails']}
        pos = next(q for q, state in plan.cells.items()
                   if state == 'minecraft:air' and (q[0], q[2]) not in rail_columns)
        later = type(self.base)('crossing_1_0_9')
        later.set(*pos, 'minecraft:bricks')
        with redirect_stdout(io.StringIO()):
            self.run_apply(later, cell=(1, 0))
        amended = self.run_spec(raw)
        self.assertNotIn(pos, amended.cells)
        self.assertEqual(self.blocks.read(pos), 'minecraft:bricks')
        with JournalWorld() as jw:
            jw.build('older', 'feature', {pos: 'minecraft:bricks'}, cell=(1, 0))
            jw.build(self.raw['name'], 'feature', self.base.cells, cell=(0, 0), meta=F.metadata(self.raw))
            jw.build('older', 'feature', {(310, 40, 0): 'minecraft:stone'}, cell=(2, 0))
            with self.assertRaisesRegex(ValueError, 'conflicts with older'):
                railway(self.lines, self.hm, {**self.decks, '220': deck_record(40, 39, 'saved')},
                        reg=jw.reg, amend=True)

    def test_later_solid_in_new_rail_headroom_refuses_before_journal_write(self):
        raw = self.amendment(220)
        plan = F.amendment_plan(raw, F.build(raw), self.reg())
        rail = next((x, y, z) for corridor in raw['plans']
                    for x, y, z, _shape, _state in corridor['rails'] if (x, y, z) in plan.cells)
        for rise in (1, F.RAIL_CLEARANCE - 1):
            with self.subTest(rise=rise):
                pos = (rail[0], rail[1] + rise, rail[2])
                self.assertEqual(plan.cells[pos], 'minecraft:air')
                later = type(self.base)('crossing_1_0_9')
                later.set(*pos, 'minecraft:bricks')
                with redirect_stdout(io.StringIO()):
                    self.run_apply(later, cell=(1, 0))
                entries = self.entries()
                with self.assertRaisesRegex(ValueError, 'conflicts with crossing_1_0_9'):
                    self.run_spec(raw)
                self.assertEqual(self.entries(), entries)
                self.assertEqual(self.blocks.read(pos), 'minecraft:bricks')
                with redirect_stdout(io.StringIO()):
                    self.run_undo(later.name)

    def test_save_time_reports_station_and_structure_decks_and_clears_after_apply(self):
        for kind in ('station', 'structure'):
            spec = {'name': kind + '_1_0_1', 'planned_decks': {'220': {'top': 40, 'underside': 39}}}
            out = io.StringIO()
            with redirect_stdout(out):
                updates = report_railway_updates(spec, self.reg())
            self.assertEqual(updates, [{'railway': self.raw['name'], 'deck': '220'}])
            self.assertIn('--amend', out.getvalue())
        raw = self.amendment(220)
        self.run_spec(raw)
        self.assertEqual(report_railway_updates(spec, self.reg()), [])

    def test_native_station_save_and_structure_record_report_new_decks(self):
        spec = self.structure_spec(220)
        out = io.StringIO()
        with redirect_stdout(out):
            structure_feature.record_planned_decks(spec, self.hm, self.reg())
        self.assertIn(self.raw['name'] + ' needs deck 220', out.getvalue())
        with JournalWorld() as jw:
            cand = candidate(True)
            lines = station_plan.lines_for(cand['tracks'], cand['structures'])
            raw = F.plan_feature(lines, self.hm, (0, 0), structures={})
            jw.build(raw['name'], 'feature', F.build(raw).cells, cell=(0, 0), meta=F.metadata(raw))
            out = io.StringIO()
            with redirect_stdout(out):
                path = S.write_candidate_spec(cand, jw.root, self.hm,
                                              railway_features=[raw['name']], reg=jw.reg)
            self.assertTrue(path.exists())
            self.assertIn(raw['name'] + ' needs deck 41', out.getvalue())

    def test_element_undo_preflight_uses_parent_railway_evidence(self):
        import element_undo
        raw = self.amendment(220)
        additions = self.run_spec(raw)
        parent_before = self.blocks.read_many(self.base.cells)
        policy = mock.Mock()
        policy.check.return_value = {'ready': True}
        with mock.patch('readiness_evidence.policy_for', return_value=policy):
            element_undo.require_rebuild_ready(raw['name'], lock=False)
        self.assertTrue(policy.check.called)
        for call in policy.check.call_args_list:
            self.assertEqual(call.args[1], 'feature')
            self.assertEqual(call.kwargs['feature'], self.raw['name'])
            self.assertTrue(call.kwargs['neighbour'])
        with mock.patch('readiness_evidence.policy_for', return_value=policy), \
                mock.patch('site_lock.check', lambda owner=None: None), redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(SystemExit, 'dependent'):
                element_undo.main([self.raw['name'], '--apply'])
            self.assertEqual(element_undo.main([raw['name'], '--apply']), 0)
        self.assertNotIn(raw['name'], F.railway_owners(self.reg()))
        self.assertEqual(parent_before, self.blocks.read_many(self.base.cells))
        with mock.patch('script_env.activate_world_from_args'), \
                mock.patch('site_lock.check', lambda owner=None: None), redirect_stdout(io.StringIO()):
            self.assertEqual(F.main(['--world', 'unit-test', str(self.saved(raw)), '--apply']), 0)
        self.assertEqual(self.reg().recorded(raw['name']), additions.cells)
        self.assertEqual(parent_before, self.blocks.read_many(self.base.cells))

        import feature_reapply
        run_process = feature_reapply.subprocess.run

        def replay(command, **kwargs):
            if command[0] == 'git':
                return run_process(command, **kwargs)
            if command[1].endswith('element_undo.py'):
                self.assertEqual(element_undo.main([raw['name'], '--apply']), 0)
            else:
                self.assertTrue(command[1].endswith('railway_build.py'))
                F.run(command[2], do_apply='--apply' in command, reg=self.reg())

        with mock.patch.object(feature_reapply, 'activate_world_from_args'), \
                mock.patch.object(feature_reapply.subprocess, 'run', side_effect=replay), \
                mock.patch('world_discovery.require_running_world'), \
                mock.patch('readiness_evidence.policy_for', return_value=policy), \
                mock.patch('site_lock.check', lambda owner=None: None), \
                mock.patch('site_lock.hold', return_value='held'), redirect_stdout(io.StringIO()):
            self.assertEqual(feature_reapply.main([
                '--world', 'unit-test', raw['name'], '--apply', '--locked']), 0)
        self.assertEqual(self.reg().recorded(raw['name']), additions.cells)
        self.assertEqual(parent_before, self.blocks.read_many(self.base.cells))

    def test_cli_amend_bypasses_covered_cell_and_saves_only_after_validation(self):
        import script_env
        roads = self.roads + [way(900, [(280, -20), (280, 20)], highway='residential', width='4')]
        features = [{'type': 'Feature', 'properties': {**r['tags'], 'osm_id': r['osm_id']},
                     'geometry': {'type': 'LineString', 'coordinates': r['points']}} for r in roads]
        ways = [Way(str(i), THROUGH, ((0, z), (300, z)), (('railway', 'rail'),))
                for i, z in ((1, 0), (2, 4))]
        decks = {**self.decks, '220': deck_record(40, 39, 'saved fixture')}
        point = SimpleNamespace(at=(280, 0), osm_id='n-cross')
        with mock.patch('script_env.activate_world_from_args'), \
                mock.patch.object(script_env, 'ROOT', self.t), \
                mock.patch('cell_registry.view_registry', return_value=self.reg()), \
                mock.patch('railway_evidence.read_wgs84_features', return_value=features), \
                mock.patch('railway_evidence.read_map_points', return_value=[point]), \
                mock.patch('railway_evidence.extract_railway_box', return_value=ways), \
                mock.patch('railway_evidence.build_lines', return_value=self.lines), \
                mock.patch('world_frame.load_frame', return_value=None), \
                mock.patch('world_frame.wgs84_to_mc', side_effect=lambda lat, lon, frame: (lon, lat)), \
                mock.patch.object(F, 'ground_for_box', return_value=self.hm), \
                mock.patch('planned_decks.recorded_decks', return_value=decks), \
                redirect_stdout(io.StringIO()):
            self.assertEqual(F.main(['--world', 'unit-test', '--cell', '0,0', '--amend',
                                     '--railway-extract', 'rail.json', '--points-extract', 'points.json',
                                     '--roads-extract', 'roads.json']), 0)
        paths = list((self.t / 'site' / 'builds').glob('railway_*_deck_*.json'))
        self.assertEqual(len(paths), 1)
        saved = F.load_spec(paths[0])
        self.assertEqual(saved['amendment']['parent_seq'], self.base_seq)
        self.assertFalse(self.entries(saved['name']))

    def test_real_readiness_scopes_amendment_to_exact_parent_without_a_new_proposal(self):
        from cell_readiness import ReadinessPolicy

        class Evidence:
            def facts(self, cell):
                return {'revision': 'synthetic', 'clip_coverage': 1., 'aerial_coverage': 0.,
                        'lidar_missing': []}

            def candidates(self, reg, cell):
                return []

        with JournalWorld() as jw:
            for cell in ((0, 0), (1, 0)):
                jw.seed(cell, ghost_ground=True)
            jw.reg.change(Note((0, 0), 'plan_feature', 'Railway', self.raw['name']))
            base = jw.build(self.raw['name'], 'feature', {(1, 65, 1): 'minecraft:rail'},
                            cell=(0, 0), meta={'kind': 'railway'})
            name = self.raw['name'] + '_deck_' + str(base.seq) + '_1'
            meta = {'kind': 'railway-amendment', 'requires_features': [self.raw['name']],
                    'requires_feature_entries': {self.raw['name']: base.seq},
                    'railway_amendment': {'parent': self.raw['name'], 'parent_seq': base.seq,
                                          'predecessors': []}}
            policy = ReadinessPolicy(jw.reg, Evidence())
            policy.validate((0, 0), feature=self.raw['name'])
            policy.validate_evidence((1, 0), feature=self.raw['name'])
            build = Build(name, 'feature', {(129, 65, 1): 'minecraft:rail'}, cell=(0, 0), meta=meta)
            with mock.patch('cell_readiness.site_lock_status', return_value={'state': 'free'}):
                survey = policy.survey_feature(build, ((0, 0), (1, 0)))
            self.assertTrue(survey['ready'], survey['gaps'])
            self.assertEqual(survey['feature_evidence'], 'railway')
            jw.reg.build_policy = policy.enforce
            self.assertEqual(jw.reg.change(build, jw.apply).status, 'landed')
            from readiness_evidence import require_feature_ready
            with mock.patch('cell_registry.view_registry', return_value=jw.reg), \
                    mock.patch('readiness_evidence.policy_for', return_value=policy):
                self.assertEqual(require_feature_ready(name, lock=False), [])
                jw.reg.change(Undo(name), jw.apply)
                self.assertEqual(require_feature_ready(name, lock=False), [])
            self.assertNotIn(name, {n['ref'] for n in jw.reg.notes((0, 0), kinds=('plan_feature',))})
            # Stale parent metadata must not waive proposal or aerial requirements.
            stale = copy.deepcopy(meta)
            stale['railway_amendment']['parent_seq'] += 1000
            with self.assertRaisesRegex(Refused, 'aerial|absent'):
                policy.enforce(Build(name + '_stale', 'feature', {(130, 65, 1): 'minecraft:rail'},
                                     cell=(0, 0), meta=stale), ((0, 0), (1, 0)))


if __name__ == '__main__':
    unittest.main()
