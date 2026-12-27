"""Task #475: shop fascia colour from street-level frames (source, runner and loader doubles; no network)."""
from __future__ import annotations

from contextlib import redirect_stdout
import io
import json
import ssl
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

import numpy as np

from PIL import Image

import fascia_read as FR
import row_read as RW
import typology_spec as T
from test_row_read import RETAIL, ROLE, Runner, indexed, loaded, pitched_text
from test_typology_spec import STREET, building, rect
import test_roof_read as TR


def setUpModule():
    # no test may reach a street-level provider: the default source list is empty unless a test passes doubles
    global _sources
    _sources = FR.default_sources
    FR.default_sources = lambda: []


def tearDownModule():
    FR.default_sources = _sources


def answer(colour='black', **extra):
    return json.dumps({'visible': True, 'fascia_colour': colour, 'rgb': [20, 20, 20], 'confident': True,
                       'frames': ['kartaview-1'], 'why': 'black board', **extra})


def frame_source(tmp, ids=('kartaview-1',)):
    def source(_tgt, out_dir):
        out = []
        for fid in ids:
            path = Path(tmp) / f'{fid}.jpg'
            Image.new('RGB', (400, 300), (30, 30, 30)).save(path)
            out.append({'id': fid, 'source': 'kartaview', 'path': path, 'crop': (0.25, 0.75)})
        return out
    return source


def read(step, text, tmp, cache=None):
    runner = Runner(text)
    record = RW.read_building('1', 'bricks', loader=lambda _w: loaded(TR.shop), role_id=ROLE, runner=runner,
                              cache_dir=cache, steps=[step])
    return record, runner


class Step(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def step(self, *sources):
        return FR.make_step(list(sources), Path(self.tmp.name) / 'frames')

    def test_the_answer_becomes_a_signs_patch_with_the_frame_ids_as_evidence(self):
        record, runner = read(self.step(frame_source(self.tmp.name)), answer(), self.tmp.name)
        self.assertEqual(record['patch'], {'signs': {'fascia_rows': 2, 'fascia_colour': 'black'},
                                          'evidence_reads': {'street_photos': ['kartaview-1']}})
        field = record['fields']['fascia_colour']
        self.assertEqual((field['value'], field['rests_on']), ('black', 'street-level imagery'))
        self.assertIn('kartaview-1', field['evidence'])
        self.assertEqual(runner.calls, 1)
        self.assertEqual(record['asks'][0]['key'], 'fascia')

    def test_visible_customer_front_supplies_a_photo_checked_direction(self):
        data = answer(front={'visible': True, 'confident': True, 'customer_front': True,
                             'base': 0, 'glass': 0.75, 'fascia': 0.25})
        record, _runner = read(self.step(frame_source(self.tmp.name)), data, self.tmp.name)
        checked = record['patch']['evidence_reads']['front_street']
        self.assertEqual(checked['face'], 'W')
        self.assertEqual(checked['evidence_ids'], ['kartaview-1'])
        for front in ({'visible': False, 'customer_front': True, 'confident': True},
                      {'visible': True, 'customer_front': False, 'confident': True},
                      {'visible': True, 'customer_front': True, 'confident': False}):
            record, _runner = read(self.step(frame_source(self.tmp.name)), answer(front=front), self.tmp.name)
            self.assertNotIn('front_street', record['patch']['evidence_reads'])

    def test_a_second_run_costs_nothing(self):
        cache = Path(self.tmp.name) / 'cache'
        step = self.step(frame_source(self.tmp.name))
        read(step, answer(), self.tmp.name, cache)
        record, runner = read(step, answer(), self.tmp.name, cache)
        self.assertEqual(runner.calls, 0)
        self.assertEqual(RW.cost(record)['tokens'], 0)

    def test_a_cache_only_replay_reuses_the_saved_frames_without_asking_a_source(self):
        cache = Path(self.tmp.name) / 'cache'
        calls = []
        frames = frame_source(self.tmp.name)

        def source(tgt, out_dir):
            calls.append(tgt)
            return frames(tgt, out_dir)

        def run(cached_only):
            runner = Runner(pitched_text())
            fascia = Runner(answer())
            record = RW.read_building(
                '1', 'bricks', loader=lambda _w: loaded(TR.shop), role_id=ROLE, cache_dir=cache,
                runner=lambda cmd, stdin: (fascia if 'street-level' in f'{cmd}{stdin}' else runner)(cmd, stdin),
                steps=[RW.roof_step, self.step(source)], cached_only=cached_only)
            return record, runner.calls + fascia.calls

        bought, _calls = run(False)
        self.assertEqual(bought['patch']['signs']['fascia_colour'], 'black')
        replayed, asks = run(True)
        self.assertEqual((asks, len(calls)), (0, 1))
        self.assertEqual(replayed['patch'], bought['patch'])
        (Path(self.tmp.name) / 'kartaview-1.jpg').unlink()
        replayed, asks = run(True)
        self.assertEqual((asks, len(calls)), (0, 1))
        self.assertEqual(replayed['patch']['signs'], {'fascia_rows': 0})
        self.assertTrue(replayed['shop_front_lost'])    # #748

    def test_the_report_names_reused_neighbours_whose_shop_front_is_lost(self):
        """#748: a read cache written before the frames were listed replays no shop front."""
        cache = Path(self.tmp.name) / 'cache'
        shops = [building(i + 1, rect(i * 8, 0, 8, 7), dict(RETAIL), lidar=4.0) for i in range(3)]
        reader = RW.make_reader(loader=lambda _w: loaded(TR.shop, RETAIL), role_id=ROLE, cache_dir=cache,
                                runner=lambda cmd, stdin: Runner(
                                    answer() if 'street-level' in f'{cmd}{stdin}' else pitched_text())(cmd, stdin),
                                steps=[RW.roof_step, self.step(frame_source(self.tmp.name))])

        def generate(bbox):
            buildings, streets = T.load_buildings(indexed(shops), bbox=bbox, lidar=lambda _c: 8.0,
                                                  profile_at=lambda _c: None, rises=lambda _c: {})
            return T.generate(buildings, streets, reader).get('read_scope', '')

        middle = (8, 0, 15, 6)
        generate((0, 0, 23, 6))
        self.assertNotIn('shop front', generate(middle))
        (cache / '1-fascia-frames.json').unlink()
        scope = generate(middle)
        self.assertIn('reused from an earlier read: ways 1, 3', scope)
        self.assertIn('shop front NOT reused for ways 1 (', scope)

    def test_no_frame_means_no_ask_and_unknown_presence_omits_the_band(self):
        record, runner = read(self.step(lambda *_a: []), answer(), self.tmp.name)
        self.assertEqual((runner.calls, record['patch']), (0, {'evidence_reads': {'street_photos': []}, 'signs': {'fascia_rows': 0}}))
        self.assertIn('fascia presence unknown: band omitted', ' '.join(record['unsure']))

    def test_a_failing_source_falls_to_the_next(self):
        def broken(*_a):
            raise OSError('offline')
        record, _runner = read(self.step(broken, frame_source(self.tmp.name)), answer(), self.tmp.name)
        self.assertEqual(record['patch']['signs']['fascia_colour'], 'black')
        self.assertIn('failed', ' '.join(record['unsure']))

    def test_a_kartaview_certificate_failure_is_recorded_and_street_view_takes_over(self):
        def refuse(*_a):
            raise urllib.error.URLError(ssl.SSLCertVerificationError(
                "certificate verify failed: Hostname mismatch, certificate is not valid for 'api.example.org'"))

        def kartaview_frames(tgt, out_dir):
            return FR.kartaview_frames(tgt, out_dir, query=refuse)
        record, _runner = read(self.step(kartaview_frames, frame_source(self.tmp.name)), answer(), self.tmp.name)
        note = next(n for n in record['unsure'] if 'kartaview_frames failed' in n)
        self.assertTrue(note.startswith('fascia colour: kartaview_frames failed (<urlopen error'))
        self.assertIn('certificate verify failed', note)
        self.assertEqual(record['patch']['signs']['fascia_colour'], 'black')

    def test_unknown_presence_omits_the_band(self):
        for text in (answer(visible=False), 'no idea', '{}'):
            record, _runner = read(self.step(frame_source(self.tmp.name)), text, self.tmp.name)
            self.assertEqual(record['patch']['signs'], {'fascia_rows': 0}, text)
            self.assertEqual(record['patch']['evidence_reads']['street_photos'],
                             [] if text == 'no idea' else ['kartaview-1'])
            self.assertIn('band omitted', ' '.join(record['unsure']), text)

    def test_a_name_outside_the_catalogue_maps_to_the_nearest_colour_and_says_so(self):
        text = json.dumps({'visible': True, 'fascia_colour': 'charcoal', 'rgb': [28, 24, 26], 'confident': True,
                           'frames': ['kartaview-1']})
        record, _runner = read(self.step(frame_source(self.tmp.name)), text, self.tmp.name)
        self.assertEqual(record['patch']['signs']['fascia_colour'], 'black')
        self.assertTrue(record['fields']['fascia_colour']['flags'])

    def test_the_shop_name_tag_is_the_only_hint_and_no_shop_is_named_in_code(self):
        text = FR.prompt({'name': 'Corner Cafe'}, [{'id': 'a'}], ['black'])
        self.assertIn('Corner Cafe', text)
        self.assertNotIn('the shop named', FR.prompt({}, [{'id': 'a'}], ['black']))


def front_answer(door='iron_door', glazed=True, base=0.25, glass=0.5, fascia=0.25, **extra):
    """The same answer as :func:`answer` plus the door and the ground-floor proportion."""
    return json.dumps({
        'visible': True, 'fascia_colour': 'black', 'rgb': [20, 20, 20], 'confident': True,
        'frames': ['kartaview-1'], 'why': 'black board',
        'door': {'visible': True, 'block': door, 'glazed': glazed, 'confident': True, 'why': 'grey frame'},
        'front': {'visible': True, 'base': base, 'glass': glass, 'fascia': fascia, 'confident': True,
                  'why': 'brick then glass'}, **extra})


class DoorAndFront(unittest.TestCase):
    """#512: the same frames, the same single ask, also give the door and the ground-floor proportion."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def read(self, text):
        step = FR.make_step([frame_source(self.tmp.name)], Path(self.tmp.name) / 'frames')
        return read(step, text, self.tmp.name)

    def test_shares_become_whole_rows_of_the_four_row_shop_band(self):
        for shares, rows in (((0.0, 0.75, 0.25), (0, 3, 1)),      # glass to fascia 3 to 1
                             ((0.25, 0.5, 0.25), (1, 2, 1)),      # one brick, two glass, one fascia
                             ((0.0, 0.5, 0.5), (0, 2, 2)),        # the class look
                             ((0.0, 1.0, 0.0), (0, 3, 0)),        # zero fascia never forces a board
                             ((0.5, 0.5, 0.0), (2, 2, 0)),        # a base never eats the last glass row
                             ((0.9, 0.05, 0.05), (2, 1, 1)),
                             ((0.05, 0.5, 0.45), (0, 2, 2))):     # a sliver of base is no base row
            with self.subTest(shares=shares):
                self.assertEqual(FR.rows_from_shares(*shares), rows)

    def test_shares_that_are_not_numbers_give_no_rows(self):
        for shares in ((10 ** 400, 1, 1), (None, 1, 1), ('a', 1, 1), (-1, 1, 1), (0, 0, 0), (float('nan'), 1, 1)):
            with self.subTest(shares=shares):
                self.assertIsNone(FR.rows_from_shares(*shares))

    def test_the_read_door_base_and_proportion_go_to_the_signs_patch_with_evidence(self):
        record, runner = self.read(front_answer())
        self.assertEqual(record['patch']['signs'], {
            'fascia_colour': 'black', 'door': 'iron_door', 'base_rows': 1, 'glass_rows': 2, 'fascia_rows': 1})
        self.assertEqual(runner.calls, 1, 'one ask per shop')
        door, front = record['fields']['door'], record['fields']['shop_front']
        self.assertEqual((door['value'], door['rests_on']), ('iron_door', 'street-level imagery'))
        self.assertIn('glazed', door['evidence'])
        self.assertIn('kartaview-1', door['evidence'])
        self.assertEqual(front['value'], {'base_rows': 1, 'glass_rows': 2, 'fascia_rows': 1})
        self.assertIn('kartaview-1', front['evidence'])

    def test_a_chaiiwala_like_three_to_one_front_has_no_base(self):
        record, _runner = self.read(front_answer(base=0.0, glass=0.75, fascia=0.25))
        signs = record['patch']['signs']
        self.assertEqual((signs['base_rows'], signs['glass_rows'], signs['fascia_rows']), (0, 3, 1))

    def test_an_answer_with_no_door_or_front_keeps_both_class_defaults_and_says_so(self):
        record, _runner = self.read(answer())
        self.assertEqual(record['patch']['signs'], {'fascia_rows': 2, 'fascia_colour': 'black'})
        text = ' '.join(record['unsure'])
        self.assertIn('door: no answer', text)
        self.assertIn('shop front rows: no answer', text)

    def test_a_part_the_frames_show_is_used_when_unsure_and_carries_the_flag(self):
        unsure = json.loads(front_answer())
        unsure['door']['confident'] = False
        unsure['front']['confident'] = False
        record, _runner = self.read(json.dumps(unsure))
        self.assertEqual(record['patch']['signs']['door'], 'iron_door')
        self.assertEqual(record['patch']['signs']['base_rows'], 1)
        self.assertTrue(record['fields']['door']['flags'])
        self.assertTrue(record['fields']['shop_front']['flags'])
        text = ' '.join(record['unsure'])
        self.assertIn('door: unsure', text)
        self.assertIn('shop front rows: unsure', text)

    def test_a_part_no_frame_shows_keeps_its_class_default_and_the_others_still_count(self):
        door_unseen = json.loads(front_answer())
        door_unseen['door']['visible'] = False
        record, _runner = self.read(json.dumps(door_unseen))
        self.assertNotIn('door', record['patch']['signs'])
        self.assertEqual(record['patch']['signs']['base_rows'], 1)
        self.assertIn('class default door', ' '.join(record['unsure']))

        front_unseen = json.loads(front_answer())
        front_unseen['front']['visible'] = False
        record, _runner = self.read(json.dumps(front_unseen))
        self.assertEqual(record['patch']['signs'], {'fascia_rows': 2, 'fascia_colour': 'black', 'door': 'iron_door'})
        self.assertIn('class default rows', ' '.join(record['unsure']))

        fascia_unsure = json.loads(front_answer())
        fascia_unsure['confident'] = False
        record, _runner = self.read(json.dumps(fascia_unsure))
        self.assertNotIn('fascia_colour', record['patch']['signs'])
        self.assertEqual(record['patch']['signs']['door'], 'iron_door')

    def test_a_door_outside_the_catalogue_is_refused_not_guessed(self):
        for bad in ('glass_door', 'oak_trapdoor', 'teak_door', None, 7, ['iron_door'], {'a': 1}):
            with self.subTest(door=bad):
                record, _runner = self.read(front_answer(door=bad))
                self.assertNotIn('door', record['patch']['signs'])
                self.assertIn('class default door', ' '.join(record['unsure']))

    def test_bad_shares_keep_the_class_rows(self):
        record, _runner = self.read(front_answer(base='lots', glass=1, fascia=1))
        self.assertNotIn('glass_rows', record['patch']['signs'])
        self.assertIn('class default rows', ' '.join(record['unsure']))

    def test_the_prompt_lists_the_door_catalogue_in_words_and_asks_for_shares(self):
        text = FR.prompt({'name': 'Corner Cafe'}, [{'id': 'a'}], ['black'])
        for needle in ('oxidized_copper_door', 'iron_door', 'glazed', 'base', 'fascia'):
            self.assertIn(needle, text)
        self.assertNotIn('Hotpot', text)

    def test_the_whole_answer_loads_as_a_spec(self):
        rows = [building(1, rect(0, 0, 8, 7), dict(RETAIL), lidar=4.0)]
        evidence = {'1': loaded(TR.shop)}

        def runner(cmd, stdin):
            return Runner(front_answer() if 'fascia' in stdin.lower() else pitched_text())(cmd, stdin)
        steps = [RW.roof_step, FR.make_step([frame_source(self.tmp.name)], Path(self.tmp.name) / 'f')]
        reader = RW.make_reader(loader=lambda way: evidence[way], role_id=ROLE, runner=runner, steps=steps)
        spec = T.generate(rows, STREET, reader)['specs'][0]['spec']
        self.assertEqual(spec['signs']['a']['door'], 'iron_door')
        self.assertEqual(spec['signs']['a']['glass_rows'], 2)
        import feature_spec as FS
        path = Path(self.tmp.name) / 'row.json'
        path.write_text(json.dumps(spec))
        FS.load_spec(path)


class GenerationPresence(unittest.TestCase):
    """Generate, validate and plan synthetic shops through every skipped/failed read path (#561)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cells = rect(10, 20, 15, 10)
        self.tags = {'building': 'retail', 'shop': 'books', 'building:levels': '2'}
        self.rows = [building(1, self.cells, self.tags, lidar=8.0)]
        self.streets = [[(-30, 10), (50, 10)]]

    def reader(self, text=None, *, source=True, front=True, failed_loader=False, failed_ask=False):
        evidence = loaded(TR.shop)
        evidence['front'] = 'W' if front else None
        runner = Runner(text, fail=failed_ask)

        def loader(_way):
            if failed_loader:
                raise OSError('synthetic loader failure')
            return evidence
        step = FR.make_step([frame_source(self.tmp.name)] if source else [], Path(self.tmp.name))
        reader = RW.make_reader(loader=loader, role_id=ROLE, runner=runner, steps=[step])
        return reader, runner

    def plan(self, report):
        import feature_build as F
        import feature_spec as FS
        import feature_build_fixtures as fixtures
        self.assertEqual(report['needs_designer'], [])
        item, = report['specs']
        self.assertEqual(item['builder'], 'feature_build')
        spec = item['spec']
        path = Path(self.tmp.name) / 'generated.json'
        path.write_text(json.dumps(spec))
        validated = FS.load_spec(path)
        with redirect_stdout(io.StringIO()):
            builder = F.Build(validated, footprints={'a': self.cells}, world=fixtures._StoneWorld(),
                              building_tags={'a': self.tags}, streets=[('residential', self.streets[0], {})],
                              zone_data={'a': {'ground_y': np.full((60, 60), 50), 'dsm': np.full((60, 60), 59),
                                               'x0': -10, 'z0': -10}})
            plan = builder.build()
        return spec, plan

    def assert_omitted(self, report):
        spec, plan = self.plan(report)
        self.assertEqual(spec['signs']['a']['fascia_rows'], 0)
        self.assertIn('fascia presence unknown: band omitted', spec['notes'])
        self.assertFalse(any(state.endswith('_concrete') for state in plan.cells.values()))
        self.assertTrue(any('_door[' in state for state in plan.cells.values()))
        # Omission keeps the two class glass rows rather than filling the missing board with glass.
        self.assertEqual([plan.cells[(12, y, 20)] for y in (51, 52)], ['minecraft:glass'] * 2)
        self.assertNotEqual(plan.cells[(12, 53, 20)], 'minecraft:glass')

    def test_default_reader_omits_fascia_without_fetching_street_frames(self):
        make_reader = RW.make_reader
        runner = Runner(json.dumps({'volumes': [{'id': 1, 'form': 'flat', 'roof': 'flat_deck',
                                                'hidden': False, 'storeys': 2}], 'front': 'none'}))
        frame = RW.RR.plot_frame(self.cells, (17.5, 10))

        def height(s, t):
            return np.where((s >= frame.s_min - 0.5) & (s <= frame.s_max + 0.5)
                            & (t >= frame.t_min - 0.5) & (t <= frame.t_max + 0.5), 6.0, 0.0)
        ev = TR.evidence(height, cells=self.cells, street=(17.5, 10))
        ev.columns.update({cell: (*frame.plot(cell[0] + 0.5, cell[1] + 0.5), 6.0) for cell in self.cells})
        evidence = {'evidence': ev, 'cells': self.cells, 'tags': self.tags, 'front': 'N'}
        with mock.patch.object(RW.RR, 'load', return_value=evidence), \
                mock.patch.object(RW, 'make_reader', side_effect=lambda **kw: make_reader(runner=runner, **kw)), \
                mock.patch.object(FR, 'default_sources', side_effect=AssertionError('unexpected street frames')):
            reader = RW.default_reader((self.rows, self.streets), role_id=ROLE, cache_dir=Path(self.tmp.name))
            report = T.generate(self.rows, self.streets, reader)
        self.assert_omitted(report)

    def test_cli_no_read_omits_fascia_in_actual_output(self):
        output = io.StringIO()
        with mock.patch.object(T, 'load_buildings', return_value=(self.rows, self.streets)), \
                mock.patch('osm_footprints.OSMIndex'), \
                mock.patch.object(RW, 'default_reader', side_effect=AssertionError('unexpected reader')), \
                redirect_stdout(output):
            self.assertEqual(T.main(['--ways', '1', '--no-read', '--full']), 0)
        self.assert_omitted(json.loads(output.getvalue()))

    def test_skipped_fascia_reads_keep_the_omission_reason_when_split_into_an_existing_plan(self):
        reader = RW.make_reader(loader=lambda _way: loaded(TR.shop), role_id=ROLE,
                                steps=[lambda _ctx, _record: None])
        for skipped_reader in (None, reader):
            with self.subTest(reader_disabled=skipped_reader is None):
                report = T.generate(self.rows, self.streets, skipped_reader, plans={'1': 'existing-plan'})
                item, = report['specs']
                self.assertEqual(item['plan'], 'existing-plan')
                self.assertEqual(item['spec']['name'], 'existing-plan')
                self.assert_omitted(report)

    def test_split_plans_keep_only_their_own_buildings_omission_notes(self):
        rows = [*self.rows, building(2, rect(25, 20, 15, 10), self.tags, lidar=8.0)]
        report = T.generate(rows, self.streets, plans={'1': 'existing-plan'})
        self.assertEqual(len(report['specs']), 2)
        for item in report['specs']:
            spec = item['spec']
            way, = spec['ways']
            label = spec['ways'][way]
            self.assertEqual(spec['signs'][label]['fascia_rows'], 0)
            self.assertIn(f'way {way}: fascia presence unknown: band omitted', spec['notes'])
            other_way = '2' if way == '1' else '1'
            self.assertNotIn(f'way {other_way}: fascia presence unknown', spec['notes'])

    def test_failed_and_unknown_reads_omit_the_band(self):
        for options, text in (({'failed_loader': True}, answer()), ({'source': False}, answer()),
                              ({'front': False}, answer()), ({'failed_ask': True}, answer()), ({}, 'not JSON'), ({}, '{}'),
                              ({}, answer(visible=False))):
            with self.subTest(options=options, text=text):
                reader, runner = self.reader(text, **options)
                self.assert_omitted(T.generate(self.rows, self.streets, reader))
                if options and not options.get('failed_ask'):
                    self.assertEqual(runner.calls, 0)

    def test_known_black_and_teal_rgb_keep_their_bands(self):
        for text, expected in ((answer(), 'black'), (answer('teal', rgb=[76, 127, 153]), 'cyan')):
            with self.subTest(colour=expected):
                reader, _ = self.reader(text)
                spec, plan = self.plan(T.generate(self.rows, self.streets, reader))
                self.assertEqual(spec['signs']['a']['fascia_rows'], 2)
                self.assertEqual(plan.cells[(12, 53, 20)], f'minecraft:{expected}_concrete')
                self.assertEqual(plan.cells[(12, 54, 20)], f'minecraft:{expected}_concrete')

    def test_visible_fascia_with_uncertain_or_unresolved_colour_keeps_geometry(self):
        for text in (answer(confident=False), answer('unknown', rgb=None)):
            with self.subTest(text=text):
                reader, _ = self.reader(text)
                report = T.generate(self.rows, self.streets, reader)
                spec, plan = self.plan(report)
                self.assertEqual(spec['signs']['a']['fascia_rows'], 2)
                self.assertNotIn('fascia_colour', spec['signs']['a'])
                self.assertTrue(plan.cells[(12, 53, 20)].endswith('_concrete'))
                self.assertIn('hashed fascia colour fallback', ' '.join(report['reads'][0]['unsure']))

    def test_front_shares_preserve_presence_door_and_glass_independently_of_colour(self):
        text = front_answer(visible=False, confident=False)
        reader, _ = self.reader(text)
        report = T.generate(self.rows, self.streets, reader)
        spec, plan = self.plan(report)
        self.assertEqual({k: spec['signs']['a'][k] for k in ('base_rows', 'glass_rows', 'fascia_rows', 'door')},
                         {'base_rows': 1, 'glass_rows': 2, 'fascia_rows': 1, 'door': 'iron_door'})
        self.assertEqual([plan.cells[(12, y, 20)] for y in (51, 52, 53)],
                         ['minecraft:bricks', 'minecraft:glass', 'minecraft:glass'])
        self.assertTrue(plan.cells[(12, 54, 20)].endswith('_concrete'))
        self.assertTrue(any('iron_door[' in state for state in plan.cells.values()))

    def test_zero_front_share_preserves_independent_door_and_rows(self):
        text = front_answer(base=0.5, glass=0.5, fascia=0, visible=False)
        reader, _ = self.reader(text)
        spec, plan = self.plan(T.generate(self.rows, self.streets, reader))
        self.assertEqual(spec['signs']['a']['fascia_rows'], 0)
        self.assertEqual((spec['signs']['a']['base_rows'], spec['signs']['a']['glass_rows']), (2, 2))
        self.assertFalse(any(state.endswith('_concrete') for state in plan.cells.values()))
        self.assertTrue(any('iron_door[' in state for state in plan.cells.values()))

    def test_authored_lime_presence_overrides_generated_omission_and_legacy_still_works(self):
        import copy
        report = T.generate(self.rows, self.streets)
        self.assert_omitted(report)
        authored = copy.deepcopy(report)
        authored['specs'][0]['spec']['signs']['a'].update(fascia_rows=1, fascia_colour='lime')
        _, plan = self.plan(authored)
        self.assertEqual(plan.cells[(12, 53, 20)], 'minecraft:lime_concrete')
        self.assertNotEqual(plan.cells[(12, 54, 20)], 'minecraft:lime_concrete')
        legacy = copy.deepcopy(report)
        del legacy['specs'][0]['spec']['signs']['a']['fascia_rows']
        legacy['specs'][0]['spec']['signs']['a']['fascia_colour'] = 'lime'
        _, plan = self.plan(legacy)
        self.assertEqual([plan.cells[(12, y, 20)] for y in (53, 54)], ['minecraft:lime_concrete'] * 2)
        # Colour is independent of presence: setting a colour alone does not turn an omitted band on.
        report['specs'][0]['spec']['signs']['a']['fascia_colour'] = 'lime'
        self.assert_omitted(report)


class UnattendedCli(unittest.TestCase):
    def run_cli(self, unattended, *args):
        record = {'fields': {}, 'patch': {}, 'unsure': [], 'asks': []}
        with mock.patch.dict('os.environ', {'UNATTENDED': unattended}), \
                mock.patch('osm_footprints.OSMIndex'), \
                mock.patch.object(T, 'load_buildings', return_value=([], [])), \
                mock.patch.object(RW, 'read_building', return_value=record) as read, \
                redirect_stdout(io.StringIO()), mock.patch('sys.stderr', new_callable=io.StringIO) as err:
            try:
                code = FR.main(['--way', '1', *args])
            except SystemExit as exc:
                code = exc.code
        return code, read.call_count, err.getvalue()

    def test_attended_reads_by_default(self):
        self.assertEqual(self.run_cli('')[:2], (0, 1))

    def test_unattended_refuses_without_read_and_names_the_model(self):
        code, calls, err = self.run_cli('1')
        self.assertEqual((code, calls), (2, 0))
        self.assertIn('pass --read to ask opus-low', err)
        self.assertEqual(self.run_cli('1', '--read')[:2], (0, 1))


class Frames(unittest.TestCase):
    TGT = {'x': 100.0, 'z': 100.0, 'fx': -1.0, 'fz': 0.0, 'half_width': 4.0, 'depth': 5.0}

    def row(self, rid, x, z, heading):
        return {'id': rid, 'mc': (x, z), 'heading': heading, 'd': 0.0}

    def test_kartaview_takes_street_side_frames_that_face_the_shop_and_crops_to_it(self):
        rows = [self.row('1', 80, 100, 90),     # street side (west), looking east at the shop: kept
                self.row('2', 120, 100, 90),    # behind the shop: dropped
                self.row('3', 80, 100, 270),    # looking away: dropped
                self.row('4', 102, 100, 90)]    # too close: dropped
        saved = []
        with tempfile.TemporaryDirectory() as tmp:
            frames = FR.kartaview_frames(self.TGT, Path(tmp), query=lambda *_a: rows,
                                         fetch=lambda row, path: saved.append(row['id']))
        self.assertEqual([f['id'] for f in frames], ['kartaview-1'])
        self.assertEqual(saved, ['1'])
        left, right = frames[0]['crop']
        self.assertAlmostEqual((left + right) / 2, 0.5, places=2)
        self.assertLess(right - left, 1.0)

    def jpeg(self, shade):
        """A black frame (``shade`` 0, as with no imagery) or one with a ``shade`` half."""
        img = Image.new('RGB', (30, 20))
        img.paste((shade, shade, shade), (0, 0, 15, 20))
        buf = io.BytesIO()
        img.save(buf, 'JPEG')
        return buf.getvalue()

    def test_streetview_blank_picture_is_unavailable_and_retried(self):
        black, photo = self.jpeg(0), self.jpeg(200)
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(FR.SF.BlankFrame, 'blank'):
                self.views(tmp, lambda url: black)
            self.assertEqual(list(Path(tmp).glob('*.jpg')), [])
            answers = iter([black, photo])
            with mock.patch('sys.stderr', new_callable=io.StringIO) as err:
                frames = self.views(tmp, lambda url: next(answers))
            self.assertIn('unavailable, image is blank', err.getvalue())
            self.assertEqual(len(frames), 1)
            frames[0]['path'].write_bytes(black)           # saved by a run before the check
            retried = []
            self.assertEqual(len(self.views(tmp, lambda url: retried.append(url) or photo)), 2)
            self.assertEqual(len(retried), 2)             # the missing view and the blank one

    def test_streetview_aims_at_the_shop_from_its_street_side(self):
        urls = []
        with tempfile.TemporaryDirectory() as tmp:
            frames = FR.streetview_frames(self.TGT, Path(tmp), fetch=lambda url: urls.append(url) or self.jpeg(200),
                                          to_latlon=lambda x, z: (50.9, -1.3))
        self.assertEqual(len(frames), 2)
        self.assertIn('yaw=90', urls[0])         # west of the shop, looking east
        self.assertTrue(all(f['source'] == 'google-streetview' for f in frames))

    def views(self, tmp, fetch, **kwargs):
        return FR.streetview_frames(self.TGT, Path(tmp), fetch=fetch, to_latlon=lambda x, z: (50.9, z), **kwargs)

    def test_streetview_retries_only_the_missing_view(self):
        urls = []

        def one_fails(url):
            urls.append(url)
            if len(urls) > 1:
                raise OSError('offline')
            return b'first'

        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(OSError):
                self.views(tmp, one_fails)
            with mock.patch('sys.stderr', new_callable=io.StringIO) as err:
                self.assertEqual(len(self.views(tmp, one_fails)), 1)   # failed retry keeps the saved view
            self.assertIn('not fetched (offline)', err.getvalue())
            retried = []
            frames = self.views(tmp, lambda url: retried.append(url) or b'second')
            self.assertEqual(retried, [urls[1]])
            self.assertEqual([f['path'].read_bytes() for f in frames], [b'first', b'second'])
            self.assertEqual(len(self.views(tmp, self.fail)), 2)

    def test_streetview_one_panorama_is_noted_and_not_retried(self):
        urls, lookups = [], []

        def locate(aims):
            lookups.append(len(aims))
            return [{'image_url': 'https://images.example/one-pano'} for _ in aims]

        with tempfile.TemporaryDirectory() as tmp:
            fetch = lambda url: urls.append(url) or b'view'
            self.assertEqual(len(self.views(tmp, fetch, locate=locate)), 1)
            self.assertEqual(len(self.views(tmp, fetch, locate=locate)), 1)
            self.assertEqual((len(urls), lookups), (1, [2]))
            # Frames saved before the note existed: one lookup, no picture, then noted.
            next(Path(tmp).glob('*.same.json')).unlink()
            self.views(tmp, fetch, locate=locate)
            self.views(tmp, fetch, locate=locate)
            self.assertEqual((len(urls), lookups), (1, [2, 2]))

    def test_target_uses_the_street_point_when_known(self):
        class Ctx:
            cells = {(x, z) for x in range(10, 18) for z in range(10, 17)}
            front, loaded = 'W', {'street': (5.0, 13.0)}
        tgt = FR.target(Ctx())
        self.assertLess(tgt['fx'], -0.9)
        self.assertGreater(tgt['half_width'], 3.0)


class OptIn(unittest.TestCase):
    def test_the_default_steps_have_no_fascia_step_and_no_source_is_called(self):
        from unittest import mock
        self.assertNotIn(FR.fascia_step, RW.STEPS)
        calls = []
        with mock.patch.object(FR, 'default_sources', lambda: [lambda *a: calls.append(a) or []]):
            record = RW.read_building('1', 'bricks', loader=lambda _w: loaded(TR.shop), role_id=ROLE,
                                      runner=Runner(pitched_text()))
        self.assertEqual(calls, [])
        self.assertNotIn('fascia_colour', record['fields'])

    def test_default_reader_adds_the_fascia_step_only_when_asked(self):
        from unittest import mock
        for flag, expected in ((False, None), (True, [RW.roof_step, RW.roof_colour_step, FR.fascia_step])):
            with mock.patch.object(RW, 'make_reader') as made:
                RW.default_reader(([], []), role_id=ROLE, cache_dir='x', fascia=flag)
            self.assertEqual(made.call_args.kwargs['steps'], expected)

    def test_with_the_fascia_step_the_source_double_runs(self):
        with tempfile.TemporaryDirectory() as tmp:
            record, runner = read(FR.make_step([frame_source(tmp)], Path(tmp) / 'f'), answer(), tmp)
        self.assertEqual(record['patch'], {'signs': {'fascia_rows': 2, 'fascia_colour': 'black'},
                                          'evidence_reads': {'street_photos': ['kartaview-1']}})
        self.assertEqual(runner.calls, 1)


class Generator(unittest.TestCase):
    def test_the_patch_wins_over_the_class_palette_for_that_shop_only(self):
        rows = [building(1, rect(0, 0, 8, 7), dict(RETAIL), lidar=4.0),
                building(2, rect(8, 0, 8, 7), dict(RETAIL), lidar=4.0)]
        evidence = {'1': loaded(TR.shop), '2': loaded(TR.shop)}
        colours = iter([answer(), answer('red', rgb=[150, 50, 50])])

        def runner(cmd, stdin):
            text = next(colours) if 'fascia' in stdin.lower() else pitched_text()
            return Runner(text)(cmd, stdin)
        with tempfile.TemporaryDirectory() as tmp:
            steps = [RW.roof_step, FR.make_step([frame_source(tmp)], Path(tmp) / 'f')]
            reader = RW.make_reader(loader=lambda way: evidence[way], role_id=ROLE, runner=runner, steps=steps)
            report = T.generate(rows, STREET, reader)
        spec = report['specs'][0]['spec']
        self.assertEqual(spec['signs']['a']['fascia_colour'], 'black')
        self.assertEqual(spec['signs']['b']['fascia_colour'], 'red')
        import feature_spec as FS
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'row.json'
            path.write_text(json.dumps(spec))
            FS.load_spec(path)


if __name__ == '__main__':
    unittest.main()
