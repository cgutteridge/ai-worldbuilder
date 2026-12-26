"""Regroup of saved and built bridges, split and pin rules (ADR 009, bridge parts), synthetic only."""
from __future__ import annotations

import argparse
import contextlib
import copy
import io
import json
import os
import shlex
import shutil
import unittest
from pathlib import Path
from unittest import mock

import cell_registry as registry
import cellmath
import structure_feature as S
import structure_regroup as R
import world_frame
from cell_journal import Note, Undo
from journal_testkit import JournalWorld
from test_structure_pavements import FRAME, candidate, flat, members_of, river, save, spec_from, way

ROAD, NORTH = 'structure_0_0_1', 'structure_0_0_2'


def no_checks(_reg, _name, _removed):
    return []


class RegroupCase(unittest.TestCase):
    def setUp(self):
        cellmath.reload_grid({'cell': {'size': 128, 'home': [0, 0]}})
        self.addCleanup(cellmath.reload_grid)
        self.frame = world_frame.WorldFrame(FRAME)
        for patch in (mock.patch.object(S, '_cached_terrain', return_value=flat),
                      mock.patch.object(S, 'ground_for_spec', return_value=flat)):
            patch.start()
            self.addCleanup(patch.stop)

    def clip(self, jw, ways):
        features = [{'type': 'Feature', 'properties': {'osm_id': w['osm_id'], **w['tags']},
                     'geometry': {'type': 'LineString', 'coordinates': [
                         list(reversed(world_frame.mc_to_wgs84(x, z, self.frame))) for x, z in w['points']]}}
                    for w in ways]
        clip = jw.root / 'reference/vector_map/place/highways.geojson'
        clip.parent.mkdir(parents=True, exist_ok=True)
        clip.write_text(json.dumps({'type': 'FeatureCollection', 'features': features}))

    def alone(self, jw, osm_id, *, ways=None, build=False, name=None):
        """Save (and build) one way's spec as it was before bridges were grouped."""
        item = next(f for f in S.proposals_from_evidence(ways or river()) if f['refs'] == ['w' + osm_id])
        spec = {k: copy.deepcopy(item[k]) for k in ('kind', 'name', 'cell', 'n', 'members', 'evidence')}
        spec['members'][0].pop('pavement_test', None)
        if name:
            spec.update(n=int(name.rsplit('_', 1)[1]), name=name)
        save(jw.root, spec)
        if build:
            self.land(jw, spec)
        return spec['name']

    def land(self, jw, spec):
        doc = S.plan_complex(spec, flat, jw.reg)
        cells = {(x, y, z): b for c in doc['complexes'] for m in c['members'] for x, y, z, b in m['blocks']}
        jw.build(spec['name'], 'feature', cells, cell=(0, 0), meta=S.metadata(spec, doc))

    def built_pair(self, jw):
        """The river case: road and one footway built apart, the other footway only mapped."""
        self.clip(jw, river())
        self.assertEqual(self.alone(jw, '1', build=True), ROAD)
        self.assertEqual(self.alone(jw, '2', build=True), NORTH)

    def regroup(self, jw, *names):
        return R.regroup(jw.reg, names, ground=flat, frame=self.frame, undo_checks=no_checks)

    @staticmethod
    def dismiss(jw, name):
        for cell in R._plan_cells(jw.reg, name):
            jw.reg.change(Note(cell, 'plan_feature-dismiss', 'regrouped', ref=name))

    @staticmethod
    def files(jw):
        return {str(p.relative_to(jw.root)): p.read_bytes() for p in jw.root.rglob('*') if p.is_file()}


class RegroupTests(RegroupCase):
    def test_dry_run_plans_one_deck_and_writes_nothing(self):
        with JournalWorld() as jw:
            self.built_pair(jw)
            before = self.files(jw)
            result = self.regroup(jw, ROAD, NORTH)
            text = R.report(result, jw.reg, 'synthetic', [ROAD, NORTH])
            self.assertEqual(self.files(jw), before)
        self.assertEqual(result['blockers'], [])
        self.assertEqual(result['undo'], [NORTH, ROAD])  # newest first
        self.assertEqual(result['added'], ['structure-3'])
        self.assertEqual(result['spec']['name'], ROAD)
        self.assertEqual(S.pavement_hosts(result['spec']), {'structure-2': ['1'], 'structure-3': ['1']})
        self.assertEqual([r['feature'] for r in result['spec']['retires']], [ROAD, NORTH])
        self.assertLess(text.index(f'undo {NORTH}'), text.index(f'undo {ROAD}'))
        self.assertIn(f'dismiss-feature --feature {NORTH}', text)
        self.assertIn('go-ahead', text)

    def test_save_retires_and_the_combined_spec_waits_for_the_undos(self):
        with JournalWorld() as jw:
            self.built_pair(jw)
            result = self.regroup(jw, ROAD, NORTH)
            entries = len(list(jw.reg.entries()))
            moved = R.save(result, jw.root)
            self.assertEqual(len(list(jw.reg.entries())), entries)
            self.assertEqual(sorted(p.name for p in moved), [f'{ROAD}.json', f'{NORTH}.json'])
            builds = jw.root / 'site' / 'builds'
            self.assertEqual(sorted(p.name for p in builds.glob('*.json')), [f'{ROAD}.json'])
            spec = S.load_spec(builds / f'{ROAD}.json')
            with self.assertRaisesRegex(S.StructureRefused, 'still built'):
                S.build(spec, jw.reg, flat)

            left = self.regroup(jw, ROAD)
            self.assertTrue(left['saved'])
            self.assertEqual(left['undo'], [NORTH, ROAD])
            jw.reg.change(Undo(NORTH), jw.apply)
            with self.assertRaisesRegex(S.StructureRefused, ROAD + ', still built'):
                S.build(spec, jw.reg, flat)
            self.assertEqual(self.regroup(jw, ROAD)['undo'], [ROAD])
            jw.reg.change(Undo(ROAD), jw.apply)

            plan, doc = S.build(spec, jw.reg, flat)
            self.assertEqual(len(doc['complexes']), 1)
            jw.build(spec['name'], 'feature', plan.cells, cell=(0, 0), meta=S.metadata(spec, doc))
            self.dismiss(jw, NORTH)
            done = self.regroup(jw, ROAD)
            self.assertTrue(done['done'])
            self.assertIn('nothing left', R.report(done, jw.reg, 'synthetic', [ROAD]))
            S.build(spec, jw.reg, flat)  # a later rebuild of the same feature is not held back

    def test_a_railway_spec_with_column_neighbours_is_not_a_join(self):
        with JournalWorld() as jw:
            self.built_pair(jw)
            rail = jw.root / 'site' / 'builds' / 'railway_0_0.json'
            rail.write_text(json.dumps({'name': 'railway_0_0', 'tracks': [
                {'meets': [{'index': 3, 'neighbour': [10, 43]}, {'index': 4, 'neighbour': None}]}]}))
            result = self.regroup(jw, ROAD, NORTH)
        self.assertEqual(result['blockers'], [])
        self.assertEqual(result['undo'], [NORTH, ROAD])

    def test_a_save_stopped_at_any_step_is_finished_by_a_rerun(self):
        real_replace, real_copy = os.replace, shutil.copyfile

        def stop_at(number):
            calls = []

            def replace(src, dst):
                calls.append(dst)
                if len(calls) == number:
                    raise KeyboardInterrupt
                real_replace(src, dst)
            return replace

        def half_copy(src, dst):
            Path(dst).write_bytes(Path(src).read_bytes()[:10])
            raise KeyboardInterrupt

        stops = {'copy of the host': mock.patch.object(shutil, 'copyfile', half_copy),
                 'retired copy into place': mock.patch.object(os, 'replace', stop_at(1)),
                 'combined spec into place': mock.patch.object(os, 'replace', stop_at(2)),
                 'move of the footway spec': mock.patch.object(os, 'replace', stop_at(3))}
        for label, stop in stops.items():
            with self.subTest(label), JournalWorld() as jw:
                self.built_pair(jw)
                builds = jw.root / 'site' / 'builds'
                originals = {n: (builds / f'{n}.json').read_bytes() for n in (ROAD, NORTH)}
                with stop, self.assertRaises(KeyboardInterrupt):
                    R.save(self.regroup(jw, ROAD, NORTH), jw.root)
                self.assertEqual(sorted(p.stem for p in builds.glob('*.json')), [ROAD, NORTH])

                names = [ROAD] if label == 'move of the footway spec' else [ROAD, NORTH]
                before = self.files(jw)
                left = self.regroup(jw, *names)
                self.assertEqual(self.files(jw), before)
                self.assertEqual(left['undo'], [NORTH, ROAD])
                self.assertEqual(left['blockers'], [])
                text = R.report(left, jw.reg, 'synthetic', names)
                self.assertIn('--apply', text.split('LIVE')[0])
                R.save(left, jw.root)

                self.assertEqual([p.stem for p in builds.glob('*.json')], [ROAD])
                self.assertEqual([r['feature'] for r in S.load_spec(builds / f'{ROAD}.json')['retires']],
                                 [ROAD, NORTH])
                retired = [p.read_bytes() for p in (builds / 'retired').glob('*.json')]
                self.assertTrue(all(v in retired for v in originals.values()))
                self.assertTrue(all(v in originals.values() for v in retired))  # no truncated copy
                for again in ([ROAD], [ROAD, NORTH]):
                    finished = self.regroup(jw, *again)
                    self.assertTrue(finished['saved'])
                    self.assertEqual(finished['retire'], [])

    def test_a_skipped_dismiss_is_still_listed_once_built(self):
        with JournalWorld() as jw:
            self.built_pair(jw)
            R.save(self.regroup(jw, ROAD, NORTH), jw.root)
            for name in (NORTH, ROAD):
                jw.reg.change(Undo(name), jw.apply)
            spec = S.load_spec(jw.root / 'site' / 'builds' / f'{ROAD}.json')
            plan, doc = S.build(spec, jw.reg, flat)
            jw.build(spec['name'], 'feature', plan.cells, cell=(0, 0), meta=S.metadata(spec, doc))
            self.assertTrue(R._plan_cells(jw.reg, NORTH))
            done = self.regroup(jw, ROAD)
            text = R.report(done, jw.reg, 'synthetic', [ROAD])
            self.assertNotIn('nothing left', text)
            self.assertIn(f'dismiss-feature --feature {NORTH}', text)
            self.dismiss(jw, NORTH)
            self.assertIn('nothing left', R.report(self.regroup(jw, ROAD), jw.reg, 'synthetic', [ROAD]))

    def test_a_waiting_railway_gets_plan_and_apply_commands_that_parse(self):
        import planned_decks
        import railway_feature

        class Parsed(Exception):
            pass

        real = argparse.ArgumentParser.parse_args

        def spy(parser, args=None, namespace=None):
            raise Parsed(real(parser, args, namespace))

        behind = [{'railway': 'railway_-3_4', 'deck': '1'}]
        landed = [argparse.Namespace(plan='railway_-3_4', cell=(-3, 4))]
        with JournalWorld() as jw:
            self.built_pair(jw)
            with mock.patch.object(S, 'require_rails_under', side_effect=S.StructureRefused('rails wait')), \
                    mock.patch.object(planned_decks, 'report_railway_updates', return_value=behind), \
                    mock.patch.object(railway_feature, 'active_railways', return_value=landed):
                result = self.regroup(jw, ROAD, NORTH)
                text = R.report(result, jw.reg, 'synthetic', [ROAD, NORTH])
        commands = [line.strip() for line in text.splitlines() if 'scripts/railway_build.py' in line]
        self.assertEqual(len(commands), 3)
        self.assertIn('--cell=-3,4 --amend', commands[0])
        import script_env
        import site_lock

        argvs = [shlex.split(command) for command in commands]
        self.assertEqual([argv[1] for argv in argvs],
                         ['scripts/railway_build.py', 'scripts/railway_build.py', 'scripts/site_lock.py'])
        self.assertNotIn('--apply', argvs[0] + argvs[1])
        _world, rest = script_env.take_world_arg(argvs[2][2:])
        wrapped = site_lock.parse_run_argv(['site_lock.py', *rest])[2]  # the live apply claims the lock
        self.assertEqual(wrapped[1:], [*argvs[1][1:], '--apply'])
        for argv in (argvs[0], argvs[1], wrapped):
            with mock.patch.object(argparse.ArgumentParser, 'parse_args', spy), self.assertRaises(Parsed):
                railway_feature.main(argv[2:])

    def test_cell_options_parse_when_negative(self):
        from cell_readiness import cell_option
        parser = argparse.ArgumentParser()
        parser.add_argument('--cell')
        for cell in ((-3, 4), (3, -4)):
            self.assertEqual(parser.parse_args(shlex.split(cell_option(cell))).cell, f'{cell[0]},{cell[1]}')

    def test_printed_commands_are_accepted_by_their_parsers(self):
        import element_undo
        import script_env
        import site_lock

        class Parsed(Exception):
            pass

        real = argparse.ArgumentParser.parse_args

        def spy(parser, args=None, namespace=None):
            raise Parsed(real(parser, args, namespace))

        with JournalWorld() as jw:
            self.built_pair(jw)
            lines = R.steps(self.regroup(jw, ROAD, NORTH), jw.reg, 'synthetic', [ROAD, NORTH])
        commands = [shlex.split(line) for line in lines if line.startswith('     python3 ')]
        mains = {'scripts/element_undo.py': element_undo.main, 'scripts/cell_registry.py': registry.main,
                 'scripts/structure_build.py': S.main, 'scripts/structure_regroup.py': R.main}
        seen = set()

        def check(argv):
            script, rest = argv[1], argv[2:]
            self.assertTrue((Path(__file__).parents[2] / script).is_file(), script)
            if script == 'scripts/site_lock.py':
                _name, rest = script_env.take_world_arg(rest)
                command = site_lock.parse_run_argv(['site_lock.py', *rest])[2]
                self.assertIn('--apply', command)
                check(command)
                return
            if script == 'scripts/element_undo.py':  # its wrapper takes --world first
                _name, rest = script_env.take_world_arg(rest)
            with mock.patch.object(argparse.ArgumentParser, 'parse_args', spy), self.assertRaises(Parsed):
                mains[script](rest)
            seen.add(script)

        for argv in commands:
            check(argv)
        self.assertEqual(seen, set(mains))

    def test_an_unnamed_built_footway_is_not_taken_along(self):
        with JournalWorld() as jw:
            self.built_pair(jw)
            with self.assertRaisesRegex(S.StructureRefused, f'recorded by {NORTH}; name it too'):
                self.regroup(jw, ROAD)

    def test_a_route_pin_between_the_named_specs_has_to_agree_with_the_deck(self):
        with JournalWorld() as jw:
            self.built_pair(jw)
            path = jw.root / 'site' / 'builds' / f'{NORTH}.json'
            spec = S.load_spec(path)
            spec['join_pins'] = [{**pin('structure-2', 40), 'with': 'structure-1', 'neighbour': ROAD}]
            save(jw.root, spec)
            with self.assertRaisesRegex(S.StructureRefused, 'at level 40'):
                self.regroup(jw, ROAD, NORTH)

    def test_a_planned_footway_without_a_spec_is_dropped_from_the_plan(self):
        with JournalWorld() as jw:
            self.clip(jw, river())
            self.alone(jw, '1', build=True)
            registry.note(jw.reg, (0, 0), 'plan_feature', 'footbridge\nrefs: w2', NORTH)
            result = self.regroup(jw, ROAD)
            text = R.report(result, jw.reg, 'synthetic', [ROAD])
        self.assertEqual(result['added'], ['structure-2', 'structure-3'])
        self.assertIn({'feature': NORTH, 'entry': None}, result['spec']['retires'])
        self.assertIn(f'dismiss-feature --feature {NORTH}', text)

    def test_a_footway_that_is_no_pavement_refuses(self):
        ways = [river()[0], way(2, (20, 38), (80, 38)), river()[2]]
        with JournalWorld() as jw:
            self.clip(jw, ways)
            self.alone(jw, '1', ways=ways)
            name = self.alone(jw, '2', ways=ways)
            with self.assertRaisesRegex(S.StructureRefused, 'no pavement of one.*separate footbridge'):
                self.regroup(jw, ROAD, name)

    def test_a_dependent_feature_blocks_the_undo_and_nothing_is_saved(self):
        with JournalWorld() as jw:
            self.built_pair(jw)
            jw.build('ramp_w50', 'feature', {(0, 40, 0): 'minecraft:stone'}, cell=(0, 0),
                     meta={'requires_features': [ROAD]})
            before = self.files(jw)
            result = self.regroup(jw, ROAD, NORTH)
            with self.assertRaisesRegex(S.StructureRefused, 'ramp_w50'):
                R.save(result, jw.root)
            self.assertEqual(self.files(jw), before)
        self.assertIn('BLOCKED: undo ' + ROAD, R.report(result, jw.reg, 'synthetic', [ROAD, NORTH]))

    def test_a_later_build_in_the_way_of_the_combined_plan_is_reported(self):
        with JournalWorld() as jw:
            self.built_pair(jw)
            clean = self.regroup(jw, ROAD, NORTH)
            plan, _doc = S.build(clean['spec'], jw.reg, flat, retiring=(ROAD, NORTH))
            taken = set(jw.reg.recorded(ROAD)) | set(jw.reg.recorded(NORTH))
            free = min(p for p, block in plan.cells.items() if block != 'minecraft:air' and p not in taken)
            over = min(p for p in jw.reg.recorded(ROAD) if p in plan.cells)
            jw.build('shed_w77', 'feature', {free: 'minecraft:bricks', over: 'minecraft:bricks'}, cell=(0, 0),
                     modifies=(ROAD, NORTH))
            result = self.regroup(jw, ROAD, NORTH)
        self.assertTrue(any('owned by shed_w77' in t for t in result['blockers']), result['blockers'])
        self.assertTrue(any(t.startswith('shed_w77 has since written') for t in result['later']), result['later'])

    def shed_in_the_way(self, jw):
        """A later build holding one position the combined plan writes and the old features did not."""
        clean = self.regroup(jw, ROAD, NORTH)
        plan, _doc = S.build(clean['spec'], jw.reg, flat, retiring=(ROAD, NORTH))
        taken = set(jw.reg.recorded(ROAD)) | set(jw.reg.recorded(NORTH))
        free = min(p for p, block in plan.cells.items() if block != 'minecraft:air' and p not in taken)
        jw.build('shed_w77', 'feature', {free: 'minecraft:bricks'}, cell=(0, 0))

    def test_declared_modifies_clears_a_clash_and_is_saved(self):
        with JournalWorld() as jw:
            self.built_pair(jw)
            self.shed_in_the_way(jw)
            blocked = self.regroup(jw, ROAD, NORTH)
            result = R.regroup(jw.reg, [ROAD, NORTH], ground=flat, frame=self.frame, undo_checks=no_checks,
                               modifies=['shed_w77'])
            text = R.report(result, jw.reg, 'synthetic', [ROAD, NORTH])
            R.save(result, jw.root)
            saved = S.load_spec(jw.root / 'site' / 'builds' / f'{ROAD}.json')
        self.assertTrue(any('--modifies shed_w77' in t for t in blocked['blockers']), blocked['blockers'])
        self.assertEqual(result['blockers'], [])
        self.assertEqual(saved['modifies'], ['shed_w77'])
        self.assertIn(f'{ROAD} {NORTH} --modifies shed_w77 --apply', text)
        self.assertIn('may overwrite (modifies): shed_w77', text)

    def test_modifies_is_added_to_an_already_saved_spec_only_with_apply(self):
        import script_env
        with JournalWorld() as jw:
            self.built_pair(jw)
            R.save(self.regroup(jw, ROAD, NORTH), jw.root)
            self.shed_in_the_way(jw)
            path = jw.root / 'site' / 'builds' / f'{ROAD}.json'
            with mock.patch.object(script_env, 'activate_world_from_args'), \
                    mock.patch.object(registry, 'view_registry', return_value=jw.reg), \
                    mock.patch.object(R, '_map_evidence', wraps=lambda root, _f: real(root, self.frame)), \
                    contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(R.main(['--world', 'synthetic', ROAD]), 1)
                self.assertEqual(R.main(['--world', 'synthetic', ROAD, '--modifies', 'shed_w77']), 0)
                self.assertNotIn('modifies', S.load_spec(path))
                self.assertEqual(R.main(['--world', 'synthetic', ROAD, '--modifies', 'shed_w77', '--apply']), 0)
            self.assertEqual(S.load_spec(path)['modifies'], ['shed_w77'])
            self.assertEqual(self.regroup(jw, ROAD)['blockers'], [])
        self.assertIn(f'{ROAD} --modifies shed_w77 --apply', out.getvalue())

    def test_modifies_refuses_an_unbuilt_or_regrouped_name(self):
        with JournalWorld() as jw:
            self.built_pair(jw)
            for name, why in (('typo_w1', 'holds no build'), (NORTH, 'part of this regroup')):
                with self.assertRaisesRegex(S.StructureRefused, why):
                    R.regroup(jw.reg, [ROAD, NORTH], ground=flat, frame=self.frame, undo_checks=no_checks,
                              modifies=[name])

    def test_main_saves_only_with_apply(self):
        import script_env
        with JournalWorld() as jw:
            self.built_pair(jw)
            before = self.files(jw)
            with mock.patch.object(script_env, 'activate_world_from_args'), \
                    mock.patch.object(registry, 'view_registry', return_value=jw.reg), \
                    mock.patch.object(R, '_map_evidence', wraps=lambda root, _f: real(root, self.frame)), \
                    contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(R.main(['--world', 'synthetic', ROAD, NORTH]), 0)
                self.assertEqual(self.files(jw), before)
                self.assertEqual(R.main(['--world', 'synthetic', ROAD, NORTH, '--apply']), 0)
            saved = S.load_spec(jw.root / 'site' / 'builds' / f'{ROAD}.json')
        self.assertIn('dry run: nothing written', out.getvalue())
        self.assertEqual(len(saved['members']), 3)


real = R._map_evidence


class HeldRefsTests(RegroupCase):
    def test_a_note_only_plan_named_for_a_way_keeps_that_way_out_of_a_group(self):
        with JournalWorld() as jw:
            self.clip(jw, river())
            registry.note(jw.reg, (0, 0), 'plan_feature', 'road bridge', 'road_bridge_w1')
            items = S.proposal((0, 0), jw.reg, frame=self.frame)
        self.assertEqual([i['refs'] for i in items], [['w1'], ['w2'], ['w3']])


class SplitTests(RegroupCase):
    def spec(self):
        return spec_from(candidate(river() + [way(4, (80, 43), (100, 30), 'steps')]))

    def test_a_host_takes_its_pavements_and_what_they_carry_stays(self):
        spec = self.spec()
        rest, alone = S.split_member(spec, 'structure-1', 9, flat)
        self.assertEqual([m['structure']['id'] for m in alone['members']],
                         ['structure-1', 'structure-2', 'structure-3'])
        self.assertEqual([m.get('split_out', False) for m in alone['members']], [True, False, False])
        self.assertEqual(S.pavement_hosts(alone), {'structure-2': ['1'], 'structure-3': ['1']})
        self.assertEqual([m['structure']['id'] for m in rest['members']], ['structure-4'])
        self.assertIn(('structure-4', 'structure-2'), [(r['member'], r['with']) for r in rest['join_pins']])
        self.assertEqual({r['member'] for r in rest['join_pins']}, {'structure-4'})
        self.assertIn(('structure-2', 'structure-4'), [(r['member'], r['with']) for r in alone['join_pins']])
        doc = S.plan_complex(alone, flat)
        self.assertEqual(doc['failures'], [])
        self.assertNotIn('off_level', doc)

    def test_a_pavement_alone_or_a_split_that_leaves_nothing_is_refused(self):
        with self.assertRaisesRegex(ValueError, 'no supports.*structure-1'):
            S.split_member(self.spec(), 'structure-2', 9, flat)
        with self.assertRaisesRegex(ValueError, 'nothing would remain'):
            S.split_member(spec_from(candidate()), 'structure-1', 9, flat)

    def test_a_split_host_keeps_its_recorded_pins(self):
        spec = self.spec()
        top = members_of(S.plan_complex(spec, flat))['1']['level']['top']
        spec['join_pins'] = [pin('structure-1', top)]
        _rest, alone = S.split_member(spec, 'structure-1', 9, flat)
        self.assertIn(pin('structure-1', top), alone['join_pins'])


def pin(member, level):
    return {'member': member, 'with': 'structure-99', 'neighbour': 'structure_0_0_9', 'kind': 'route',
            'at': [20, 50], 'level': level, 'direction': 'west', 'cell': [0, 0]}


class PinTests(RegroupCase):
    def setUp(self):
        super().setUp()
        self.spec = spec_from(candidate())
        self.top = members_of(S.plan_complex(self.spec, flat))['1']['level']['top']

    def planned(self, *pins):
        spec = {**self.spec, 'join_pins': list(pins)}
        return spec, S.plan_complex(spec, flat)

    def test_a_pinned_host_level_applies_to_its_strips(self):
        spec, doc = self.planned(pin('structure-1', self.top + 2))
        self.assertEqual(doc['failures'], [])
        self.assertEqual({m['level']['top'] for m in members_of(doc).values()}, {self.top + 2})
        self.assertNotIn('off_level', doc)

    def test_a_footway_pinned_at_another_level_is_not_a_pavement(self):
        spec, doc = self.planned(pin('structure-2', self.top + 4))
        self.assertEqual(doc['off_level'], {'structure-2': self.top + 4})
        self.assertEqual(list(S.paved_members(spec, doc)), ['structure-3'])
        members = members_of(doc)
        self.assertNotIn('pavement_of', next(m for m in S.metadata(spec, doc)['members'] if m['osm_id'] == '2'))
        self.assertTrue(any(f'route pin is at level {self.top + 4}' in t for t in members['2']['inferences']))

    def test_a_footway_pinned_at_the_deck_level_stays_a_pavement(self):
        _spec, doc = self.planned(pin('structure-2', self.top))
        self.assertNotIn('off_level', doc)


class BuiltHostTests(RegroupCase):
    def built_road(self, jw):
        self.alone(jw, '1', build=True)
        return S.load_spec_dict(spec_from(candidate(), rows=[1], n=2))

    def test_an_omitted_row_from_an_older_entry_was_never_built(self):
        with JournalWorld() as jw:
            foot = self.built_road(jw)
            jw.build('structure_0_0_8', 'feature', {(0, 40, 0): 'minecraft:stone'}, cell=(0, 0),
                     meta={'kind': 'structure', 'members': [{'osm_id': '2', 'omitted': True}]})
            self.assertIn('Regroup', S.built_host_refusal(foot, jw.reg, flat))

    def test_a_footway_pinned_at_another_level_may_be_built_beside_the_host(self):
        with JournalWorld() as jw:
            foot = self.built_road(jw)
            self.assertIn(f'structure_regroup.py --world WORLD {ROAD}', S.built_host_refusal(foot, jw.reg, flat))
            foot['join_pins'] = [pin('structure-2', 40)]
            self.assertEqual(S.built_host_refusal(foot, jw.reg, flat), '')


if __name__ == '__main__':
    unittest.main()
