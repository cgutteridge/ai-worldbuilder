"""Task #474: a shop row is read building by building (loader and runner doubles, no world data)."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

import fascia_read as FR
import row_read as RW
import test_roof_read as TR
import typology_spec as T
from test_typology_spec import STREET, building, rect

ROLE = 'claude-opus-5-5-low'
RETAIL = {'building': 'retail', 'building:levels': '1'}
R_GROUND = 0.3     # lidar rise below this is bare ground in the synthetic scenes


def flat_shop(s, t):
    """A flat one-storey roof over the plot, nothing beyond."""
    s, t = np.asarray(s, dtype=float), np.asarray(t, dtype=float)
    return np.where((np.abs(t) <= 2.5) & (s >= -9.5) & (s < 9.5), 3.3, 0.0)


def setUpModule():
    # the fascia step is in STEPS: these tests never reach a street-level provider (test_fascia_read covers it)
    global _sources
    _sources = FR.default_sources
    FR.default_sources = lambda: []


def tearDownModule():
    FR.default_sources = _sources


class Runner:
    """Designer double: answers every ask with a fixed model text and counts the calls."""

    def __init__(self, text=None, fail=False):
        self.text, self.fail, self.calls = text, fail, 0

    def __call__(self, cmd, stdin):
        self.calls += 1
        if self.fail:
            return ''
        return json.dumps({'type': 'result', 'result': self.text, 'total_cost_usd': 0.02,
                           'usage': {'input_tokens': 5, 'cache_creation_input_tokens': 1000,
                                     'cache_read_input_tokens': 0, 'output_tokens': 50}}) + '\n'


def loaded(height, tags=None, no_image=False):
    ev = TR.evidence(height)
    if no_image:
        ev.img = np.full(ev.img.shape, np.nan)
    return {'evidence': ev, 'tags': tags or RETAIL, 'front': 'W', 'cells': TR.CELLS}


def pitched_text():
    return json.dumps(TR.answer())


def flat_text():
    rows = {1: 'flat', 2: 'flat', 3: 'flat', 4: 'flat'}
    return json.dumps({'volumes': [{'id': k, 'form': v, 'roof': 'flat_deck', 'hidden': False, 'storeys': None}
                                   for k, v in rows.items()], 'front': 'none', 'note': ''})


class ReadBuilding(unittest.TestCase):
    def read(self, load, runner, cache=None):
        return RW.read_building('1', 'bricks', loader=lambda _w: load, role_id=ROLE, cache_dir=cache, runner=runner)

    def test_the_read_gives_storeys_and_a_pitched_roof_with_evidence_and_cost(self):
        runner = Runner(pitched_text())
        record = self.read(loaded(TR.shop), runner)
        self.assertEqual(record['status'], 'read')
        self.assertEqual(record['patch']['roofs']['kind'], 'pitched')
        self.assertGreaterEqual(record['patch']['storeys'], 2)
        self.assertIn('rests on', record['fields']['storeys']['evidence'])
        cost = RW.cost(record)
        self.assertEqual((cost['asks'], cost['tokens'], cost['cost_usd']), (1, 1055, 0.02))
        self.assertEqual(record['asks'][0]['model'], 'claude-opus-5-5')
        self.assertIn('way 1: read', RW.summary_line(record))

    def test_the_read_passes_the_footprint_so_a_wide_unit_gets_no_front_rule(self):
        runner = Runner(json.dumps(TR.answer(front='unsure')))
        self.assertIn('front rests on rule alone', self.read(loaded(TR.shop), runner)['unsure'])
        wide = {**loaded(TR.shop), 'cells': {(x, z) for x in range(20) for z in range(20)}}
        self.assertIn('front unread: class default', self.read(wide, runner)['unsure'])

    def test_hidden_stepped_flats_keep_lidar_height_and_do_not_reuse_hidden_rgb(self):
        for neighbours in (False, True):
            with self.subTest(neighbours=neighbours):
                ev = TR.stepped_flat_evidence(neighbours=neighbours)
                load = {'evidence': ev, 'tags': RETAIL, 'front': 'W', 'cells': TR.CELLS}
                runner = Runner(json.dumps(TR.hidden_answer(ev)))
                record = self.read(load, runner)
                self.assertEqual(record['status'], 'read')
                self.assertEqual(runner.calls, 1)
                self.assertEqual(record['patch']['storeys'], 3)
                self.assertEqual(record['patch']['roofs']['kind'], 'flat')
                self.assertEqual(record['patch']['zones']['levels'], 'auto')
                for key in ('storeys', 'roof_kind'):
                    self.assertEqual(record['fields'][key]['rests_on'], 'lidar')
                    self.assertIn('image silent', record['fields'][key]['evidence'])
                material = record['fields']['roof_material']
                self.assertEqual(material['rests_on'], 'class default')
                self.assertEqual(material['value'], RW.RR._family(RW.RR._defaults(RETAIL)[0]['roof']['flat']))
                self.assertNotIn('measured_rgb', material)
                self.assertIn('model: hidden', record['unsure'])
                self.assertIn('top 4.0 m (lidar)', record['notes'])
                self.assertIn('top 10.0 m (lidar)', record['notes'])

    def test_a_rerun_with_the_same_plan_and_image_is_cached_and_free(self):
        with tempfile.TemporaryDirectory() as tmp:
            runner = Runner(pitched_text())
            self.read(loaded(TR.shop), runner, Path(tmp))
            again = self.read(loaded(TR.shop), runner, Path(tmp))
        self.assertEqual(runner.calls, 1)
        cost = RW.cost(again)
        self.assertEqual((cost['cached'], cost['tokens'], cost['tokens_when_asked']), (1, 0, 1055))
        self.assertIn('cached', RW.summary_line(again))
        self.assertEqual(again['patch']['roofs']['kind'], 'pitched')

    def test_an_answer_stored_under_a_versioned_id_serves_the_family_alias(self):
        def read(role, runner, cache):
            return RW.read_building('1', 'bricks', loader=lambda _w: loaded(TR.shop), role_id=role,
                                    cache_dir=cache, runner=runner)
        with tempfile.TemporaryDirectory() as tmp:
            runner = Runner(pitched_text())
            read(ROLE, runner, Path(tmp))
            (Path(tmp) / '1-roof-frames.json').write_text('[]\n')     # a listing beside the answers
            again = read('opus-low', runner, Path(tmp))
            self.assertEqual((runner.calls, again['asks'][0]['cached']), (1, True))
            for other in ('opus-high', 'sonnet-low'):
                self.assertFalse(read(other, runner, Path(tmp))['asks'][0]['cached'], other)

    def test_a_different_plan_is_not_served_from_the_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            runner = Runner(pitched_text())
            self.read(loaded(TR.shop), runner, Path(tmp))
            self.read(loaded(flat_shop), runner, Path(tmp))
        self.assertEqual(runner.calls, 2)

    def test_a_missing_image_makes_no_ask_and_says_so(self):
        runner = Runner(pitched_text())
        record = self.read(loaded(TR.shop, no_image=True), runner)
        self.assertEqual(runner.calls, 0)
        self.assertEqual(record['status'], 'lidar only')
        self.assertTrue(any('no aerial image' in u for u in record['unsure']))
        self.assertIn('lidar only', RW.summary_line(record))

    def test_a_failed_ask_falls_back_to_lidar_and_says_so(self):
        record = self.read(loaded(TR.shop), Runner(fail=True))
        self.assertEqual(record['status'], 'lidar only')
        self.assertTrue(any('designer ask failed' in u for u in record['unsure']))
        self.assertIn('storeys', record['patch'])

    def test_an_unreadable_building_keeps_the_class_default(self):
        def boom(_way):
            raise SystemExit('not in the vector map')
        record = RW.read_building('1', 'bricks', loader=boom, role_id=ROLE)
        self.assertEqual((record['status'], record['patch']),
                         ('unread', {'evidence_reads': {'street_photos': []}}))
        self.assertIn('class default', record['unsure'][0])

    def test_roof_zones_need_lidar_mass_over_the_builder_threshold(self):
        low = lambda s_, t_: np.where(np.abs(t_) <= 2.5, 2.0, 0.0)          # noqa: E731
        high = loaded(TR.shop)
        ctx = lambda load: RW.Ctx('1', load, 'bricks', ROLE, None, None, Path('.'))  # noqa: E731
        self.assertTrue(RW._zone_mass(ctx(high)))
        self.assertFalse(RW._zone_mass(ctx(loaded(low))))

    def test_a_read_colour_with_no_pitched_triad_falls_back_to_the_class_roof(self):
        from unittest import mock
        real = RW.RR._family
        with mock.patch.object(RW.RR, '_family', side_effect=lambda t: 'smooth_stone' if t != 'grey_slate' else real(t)):
            record = self.read(loaded(TR.shop), Runner(pitched_text()))
        self.assertNotEqual(record['patch']['roofs']['material'], 'smooth_stone')
        self.assertTrue(any('not a pitched roof triad' in u for u in record['unsure']))

    def _coloured(self, rgb255):
        rgb = np.array(rgb255) / 255.0
        ev = loaded(TR.shop)
        ev['evidence'] = TR.evidence(TR.shop, colour=lambda _s, _t, img: img * 0 + rgb)
        return ev

    def _scene(self, roof255):
        """Aerial of a shop whose roofs show ``roof255`` over neutral grey ground (so no cast to correct)."""
        roof = np.array(roof255) / 255.0
        ev = loaded(TR.shop)

        def colour(gs, gt, img):
            ground = TR.shop(gs, gt) < R_GROUND
            return np.where(ground[..., None], np.array([0.45, 0.45, 0.45]), roof + 0 * img)
        ev['evidence'] = TR.evidence(TR.shop, colour=colour)
        return ev

    def test_the_image_read_family_stands_when_the_measured_colour_disagrees(self):
        # the read says grey (stone_brick); the aerial shows red clay: the read stands, flagged
        record = self.read(self._scene((165, 100, 85)), Runner(pitched_text()))
        field = record['fields']['roof_material']
        self.assertEqual((field['value'], field['rests_on']), ('stone_brick', 'image'))
        self.assertEqual((field['read'], field['measured'], field['agreement']), ('stone_brick', 'brick', 'disagree'))
        self.assertEqual(record['patch']['roofs']['material'], 'stone_brick')
        self.assertEqual(record['patch']['roofs']['stairs'], 'fit')     # the rest of the roof is kept
        self.assertIn('rgb=(165, 100, 85)', field['evidence'])
        self.assertIn('the read stands', field['evidence'])
        self.assertTrue(any('differs from the measured aerial colour' in u for u in record['unsure']))
        self.assertEqual(len(record['asks']), 1)                          # no extra ask
        self.assertIn('measured brick rgb=(165, 100, 85), disagree', RW.summary_line(record))

    def test_the_image_read_family_is_confirmed_when_the_measured_colour_agrees(self):
        record = self.read(self._scene((135, 133, 130)), Runner(pitched_text()))
        field = record['fields']['roof_material']
        self.assertEqual((field['value'], field['agreement']), ('stone_brick', 'agree'))
        self.assertFalse(any('differs from the measured' in u for u in record['unsure']))

    def test_the_measured_colour_decides_only_where_nothing_was_read(self):
        record = self.read(self._scene((165, 100, 85)), Runner(fail=True))          # the ask fails: no read
        field = record['fields']['roof_material']
        self.assertEqual((record['status'], field['value']), ('lidar only', 'brick'))
        self.assertEqual(field['agreement'], 'no read: replaced')
        self.assertTrue(any('one aerial source' in f for f in field['flags']))

    def test_a_tinted_aerial_is_corrected_against_the_ground_before_the_family_is_picked(self):
        # clay roof (165, 100, 85) and grey ground, both seen through the same blue-purple cast
        cast = np.array([0.88, 0.95, 1.15])
        roof, ground = np.array([165, 100, 85]) / 255.0 * cast, np.array([0.45, 0.45, 0.45]) * cast
        ev = loaded(TR.shop)

        def colour(gs, gt, img):
            return np.where((TR.shop(gs, gt) < R_GROUND)[..., None], ground, roof + 0 * img)
        ev['evidence'] = TR.evidence(TR.shop, colour=colour)
        field = self.read(ev, Runner(fail=True))['fields']['roof_material']
        self.assertEqual(field['value'], 'brick')                         # uncorrected the same roof reads mud_brick
        self.assertIn('after cast correction', field['evidence'])

    def test_a_roof_in_leaf_cover_keeps_the_type_material_and_says_so(self):
        from test_roof_read import LEAF
        record = self.read(self._coloured([c * 255 for c in LEAF]), Runner(pitched_text()))
        self.assertNotEqual(record['fields']['roof_material']['value'], 'deepslate_tile')
        self.assertTrue(any('leaf cover' in u for u in record['unsure']))

    def test_a_rejected_answer_is_not_cached_but_a_good_one_is(self):
        with tempfile.TemporaryDirectory() as tmp:
            runner = Runner('not json at all')
            record = self.read(loaded(TR.shop), runner, Path(tmp))
            self.assertTrue(any('designer ask failed' in u for u in record['unsure']))
            self.assertEqual(list(Path(tmp).glob('*.json')), [])
            self.assertEqual(record['asks'][0]['cached'], False)       # the spend is still recorded
            runner.text = pitched_text()
            again = self.read(loaded(TR.shop), runner, Path(tmp))
            self.assertEqual(runner.calls, 2)                          # asked again, not served from cache
            self.assertEqual(again['status'], 'read')
            self.read(loaded(TR.shop), runner, Path(tmp))
            self.assertEqual(runner.calls, 2)                          # the good answer is cached

    def test_a_later_step_plugs_in_with_its_own_cached_ask_and_patch(self):
        def fascia(ctx, record):
            call = ctx.ask('fascia', ctx.work_dir / '1-roof.png', 'colour?')
            record['fields']['fascia'] = {'value': call['text'], 'rests_on': 'image', 'flags': [], 'evidence': 'x'}
            record['patch']['signs'] = {'text_colour': 'white'}
        runner = Runner('lime')
        record = RW.read_building('1', 'bricks', loader=lambda _w: loaded(TR.shop), role_id=ROLE, runner=runner,
                                  steps=[RW.roof_step, fascia])
        runner.text = 'lime'
        self.assertEqual(len(record['asks']), 2)
        self.assertEqual(record['patch']['signs'], {'text_colour': 'white'})


class Generator(unittest.TestCase):
    """Through ``typology_spec.generate``: each shop of a row keeps its own read."""

    def row(self):
        return [building(1, rect(0, 0, 8, 7), dict(RETAIL), lidar=4.0),
                building(2, rect(8, 0, 8, 7), dict(RETAIL), lidar=4.0)]

    def test_each_shop_takes_its_own_storeys_and_roof_never_a_neighbours(self):
        evidence = {'1': loaded(TR.shop), '2': loaded(flat_shop)}
        texts = {'1': pitched_text(), '2': flat_text()}
        asked = []

        def runner(cmd, stdin):
            way = '1' if len(asked) == 0 else '2'
            asked.append(way)
            return Runner(texts[way])(cmd, stdin)
        reader = RW.make_reader(loader=lambda way: evidence[way], role_id=ROLE, runner=runner)
        report = T.generate(self.row(), STREET, reader)
        spec = report['specs'][0]['spec']
        self.assertEqual(spec['roofs']['a']['kind'], 'pitched')
        self.assertEqual(spec['roofs']['b']['kind'], 'flat')
        self.assertGreater(spec['storeys']['a'], spec['storeys']['b'])
        self.assertIn('a', spec['zones'])
        import feature_spec as FS
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'row.json'
            path.write_text(json.dumps(spec))
            FS.load_spec(path)              # the read spec validates as a feature spec
        self.assertNotIn('b', spec['zones'])
        self.assertEqual(len(report['reads']), 2)
        self.assertEqual(len(report['read_summary']), 3)
        self.assertIn('read total: 2 building(s), 2 ask(s) (0 cached), 2110 tokens', report['read_summary'][-1])
        self.assertIn('own read', spec['notes'])

    def test_hidden_stepped_flat_read_generates_a_valid_plan_with_both_heights(self):
        for neighbours in (False, True):
            with self.subTest(neighbours=neighbours):
                ev = TR.stepped_flat_evidence(neighbours=neighbours)
                load = {'evidence': ev, 'tags': RETAIL, 'front': 'W', 'cells': TR.CELLS}
                reader = RW.make_reader(loader=lambda way: load, role_id=ROLE,
                                        runner=Runner(json.dumps(TR.hidden_answer(ev))))
                rows = [building(1, TR.CELLS, dict(RETAIL), lidar=4.0)]
                report = T.generate(rows, STREET, reader)
                spec = report['specs'][0]['spec']
                self.assertEqual(report['reads'][0]['fields']['storeys']['rests_on'], 'lidar')
                self.assertNotIn('surface', spec['zones']['a'])
                builder, plan = TR.plan_roof_spec(spec, ev)
                roof = builder.features[0].zone_roof
                self.assertEqual((roof[(3, 2)], roof[(15, 2)]), (54, 60))
                self.assertEqual(set(roof.values()), {54, 60})
                for x, z in ((3, 2), (15, 2)):
                    state = plan.cells[(x, roof[(x, z)], z)]
                    self.assertNotIn('air', state)
                    self.assertNotIn('glass', state)
                    self.assertIn('_carpet', plan.cells[(x, roof[(x, z)] + 1, z)])

    def test_each_shops_read_family_reaches_the_spec_and_the_measured_colour_only_flags(self):
        def coloured(rgb255):
            ev = loaded(TR.shop)
            roof = np.array(rgb255) / 255.0
            ev['evidence'] = TR.evidence(TR.shop, colour=lambda gs, gt, img: np.where(
                (TR.shop(gs, gt) < R_GROUND)[..., None], np.array([0.45, 0.45, 0.45]), roof + 0 * img))
            return ev
        # the designer read grey (stone_brick) for both; the aerial shows blue-grey over one and clay over the other
        evidence = {'1': coloured((105, 102, 128)), '2': coloured((165, 100, 85))}
        reader = RW.make_reader(loader=lambda way: evidence[way], role_id=ROLE, runner=Runner(pitched_text()))
        report = T.generate(self.row(), STREET, reader)
        spec = report['specs'][0]['spec']
        self.assertEqual((spec['roofs']['a']['material'], spec['roofs']['b']['material']),
                         ('stone_brick', 'stone_brick'))
        fields = [r['fields']['roof_material'] for r in report['reads']]
        self.assertEqual([f['measured'] for f in fields], ['deepslate_tile', 'brick'])
        self.assertEqual([f['agreement'] for f in fields], ['disagree', 'disagree'])
        self.assertIn('roof_material stone_brick (image; measured deepslate_tile rgb=(105, 102, 128), disagree)',
                      report['read_summary'][0])

    def test_absent_height_read_preserves_and_discloses_the_generated_class_default(self):
        from unittest import mock
        rows = [building(1, rect(0, 0, 8, 7), {'building': 'retail'}, lidar=None, profile=None)]
        defaults = {'palette': ['bricks'], 'roofs': ['flat'], 'storeys': {'min': 2, 'max': 2}}
        empty = loaded(lambda s, t: np.full(np.broadcast(s, t).shape, np.nan),
                       tags={'building': 'retail'}, no_image=True)
        runner = Runner(fail=True)
        reader = RW.make_reader(loader=lambda way: empty, role_id=ROLE, runner=runner)
        with mock.patch.object(T.land_use, 'typology_defaults', return_value=defaults):
            baseline = T.generate(rows, STREET)['specs'][0]['spec']
            report = T.generate(rows, STREET, reader)
        record = report['reads'][0]
        spec = report['specs'][0]['spec']
        self.assertEqual(runner.calls, 0)
        self.assertEqual(spec['storeys'], {'a': 2})
        self.assertEqual(spec['storeys'], baseline['storeys'])
        self.assertEqual(spec['roofs'], baseline['roofs'])
        self.assertNotIn('storeys', record['patch'])
        self.assertTrue(any('class default' in flag for flag in record['unsure']))
        self.assertIn('Storeys 2 from the land-use class default', spec['notes'])
        self.assertIn('Lidar height missing', spec['notes'])
        self.assertNotIn('zones', spec)

    def test_the_roof_note_names_ways_that_were_not_read(self):
        def loader(way):
            if way == '2':
                raise SystemExit('not in the vector map')
            return loaded(TR.shop)
        reader = RW.make_reader(loader=loader, role_id=ROLE, runner=Runner(pitched_text()))
        notes = T.generate(self.row(), STREET, reader)['specs'][0]['spec']['notes']
        self.assertIn('where read', notes)
        self.assertIn('Not read, class or district default: ways 2.', notes)

    def test_a_read_pitched_roof_fits_its_stairs_and_a_flat_one_has_no_stair_rule(self):
        evidence = {'1': loaded(TR.shop), '2': loaded(flat_shop)}
        texts = {'1': pitched_text(), '2': flat_text()}
        asked = []

        def runner(cmd, stdin):
            way = '1' if not asked else '2'
            asked.append(way)
            return Runner(texts[way])(cmd, stdin)
        reader = RW.make_reader(loader=lambda way: evidence[way], role_id=ROLE, runner=runner)
        spec = T.generate(self.row(), STREET, reader)['specs'][0]['spec']
        self.assertEqual(spec['roofs']['a']['stairs'], 'fit')
        self.assertNotIn('stairs', spec['roofs']['b'])

    def test_plans_split_the_read_row_into_one_spec_per_plan_each_with_its_own_read(self):
        import feature_spec as FS
        evidence = {'1': loaded(TR.shop), '2': loaded(flat_shop)}
        texts = {'1': pitched_text(), '2': flat_text()}
        asked = []

        def runner(cmd, stdin):
            way = '1' if not asked else '2'
            asked.append(way)
            return Runner(texts[way])(cmd, stdin)
        reader = RW.make_reader(loader=lambda way: evidence[way], role_id=ROLE, runner=runner)
        report = T.generate(self.row(), STREET, reader, {'1': 'w1', '2': 'w2'})
        self.assertEqual([item['plan'] for item in report['specs']], ['w1', 'w2'])
        first, second = (item['spec'] for item in report['specs'])
        self.assertEqual((first['name'], first['ways']), ('w1', {'1': 'a'}))
        self.assertEqual((second['name'], second['ways']), ('w2', {'2': 'a'}))
        self.assertEqual(first['roofs']['a']['kind'], 'pitched')
        self.assertEqual(first['roofs']['a']['stairs'], 'fit')
        self.assertEqual(second['roofs']['a']['kind'], 'flat')
        self.assertGreater(first['storeys']['a'], second['storeys']['a'])
        self.assertEqual(set(first['zones']), {'a'})
        self.assertNotIn('zones', second)
        self.assertEqual(first['groups'], [{'nos': ['a'], 'mode': 'each', 'front': first['groups'][0]['front']}])
        self.assertEqual(first['groups'][0]['front'], second['groups'][0]['front'])
        self.assertNotIn('Ways 1, 2', first['notes'])
        with tempfile.TemporaryDirectory() as tmp:
            for item in report['specs']:
                path = Path(tmp) / f"{item['plan']}.json"
                path.write_text(json.dumps(item['spec']))
                FS.load_spec(path)          # each split spec validates as a feature spec

    def test_unplanned_ways_either_side_of_a_plan_keep_separate_connected_specs(self):
        reader = RW.make_reader(loader=lambda _w: loaded(TR.shop), role_id=ROLE, runner=Runner(pitched_text()))
        row = self.row() + [building(3, rect(16, 0, 8, 7), dict(RETAIL), lidar=4.0)]
        report = T.generate(row, STREET, reader, {'2': 'w2'})
        self.assertEqual([item.get('plan') for item in report['specs']], [None, 'w2', None])
        self.assertEqual([record['way_id'] for record in report['reads']], ['2', '1', '3'])
        for item, way in zip(report['specs'], ('1', '2', '3')):
            spec = item['spec']
            self.assertEqual(spec['name'], 'w' + way)
            self.assertEqual(spec['ways'], {way: 'a'})
            self.assertEqual(set(spec['storeys']), {'a'})
            self.assertEqual(spec['groups'][0]['nos'], ['a'])
            self.assertEqual(spec['roofs']['a']['kind'], 'pitched')
            self.assertIn('a', spec['zones'])

    def test_no_plans_keeps_one_row_spec(self):
        reader = RW.make_reader(loader=lambda _w: loaded(TR.shop), role_id=ROLE, runner=Runner(pitched_text()))
        report = T.generate(self.row(), STREET, reader, {})
        self.assertEqual([item.get('plan') for item in report['specs']], [None])

    def test_no_reader_leaves_the_row_as_before(self):
        spec = T.generate(self.row(), STREET)['specs'][0]['spec']
        self.assertNotIn('zones', spec)
        self.assertNotIn('reads', T.generate(self.row(), STREET))

    def test_a_shop_with_no_image_is_lidar_only_and_the_summary_says_so(self):
        evidence = {'1': loaded(TR.shop, no_image=True), '2': loaded(TR.shop)}
        reader = RW.make_reader(loader=lambda way: evidence[way], role_id=ROLE, runner=Runner(pitched_text()))
        report = T.generate(self.row(), STREET, reader)
        self.assertIn('lidar only', report['read_summary'][0])
        self.assertIn('no aerial image', report['read_summary'][0])
        self.assertIn('way 2: read', report['read_summary'][1])

    def test_the_cli_reads_by_default_and_no_read_skips_it(self):
        import io
        from contextlib import redirect_stdout
        from unittest import mock
        evidence = {'1': loaded(TR.shop), '2': loaded(TR.shop)}
        reader = RW.make_reader(loader=lambda way: evidence[way], role_id=ROLE, runner=Runner(pitched_text()))
        index = mock.Mock()
        with mock.patch.dict('os.environ', {'UNATTENDED': ''}), \
                mock.patch('osm_footprints.OSMIndex', return_value=index), \
                mock.patch.object(T, 'load_buildings', return_value=(self.row(), STREET)), \
                mock.patch.object(RW, 'default_reader', return_value=reader) as default:
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(T.main(['--ways', '1', '2']), 0)
            self.assertEqual(len(json.loads(out.getvalue())['read_summary']), 3)
            self.assertTrue(default.call_args.kwargs['fascia'])
            with redirect_stdout(io.StringIO()):
                T.main(['--ways', '1', '2', '--no-street-read'])
            self.assertFalse(default.call_args.kwargs['fascia'])
            with redirect_stdout(io.StringIO()) as skipped:
                T.main(['--ways', '1', '2', '--no-read'])
            self.assertEqual(default.call_count, 2)
            self.assertNotIn('read_summary', skipped.getvalue())

    def test_unattended_reads_only_when_asked_and_names_the_model_first(self):
        import io
        from contextlib import redirect_stderr, redirect_stdout
        from unittest import mock
        from build_roles import resolve_roles
        order = []
        runner = Runner(pitched_text())

        def run(cmd, stdin):
            order.append(err.getvalue())
            return runner(cmd, stdin)

        reader = RW.make_reader(loader=lambda _w: loaded(TR.shop), role_id=ROLE, runner=run)
        with mock.patch.dict('os.environ', {'UNATTENDED': '1'}), \
                mock.patch('osm_footprints.OSMIndex'), \
                mock.patch.object(T, 'load_buildings', return_value=(self.row(), STREET)), \
                mock.patch.object(RW, 'default_reader', return_value=reader) as default:
            with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
                self.assertEqual(T.main(['--ways', '1', '2']), 0)
            default.assert_not_called()
            self.assertNotIn('read_summary', out.getvalue())
            self.assertIn(f'pass --read to ask {resolve_roles().designer}', err.getvalue())
            with self.assertRaises(SystemExit), redirect_stderr(io.StringIO()):
                T.main(['--ways', '1', '2', '--replan', '--write'])
            with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
                self.assertEqual(T.main(['--ways', '1', '2', '--read']), 0)
            self.assertIn('read_summary', out.getvalue())
        self.assertTrue(order)
        self.assertIn('model ask: claude-opus-5-5 (effort low)', order[0])

    def test_a_shop_row_on_the_terrace_body_path_is_read_per_building_instead(self):
        import test_terrace_body as TB
        cells = TB.FOOTPRINT
        shop = building(1, cells, {'building': 'retail', 'building:levels': '3'}, lidar=8.0)
        shop['rises'] = TB.height_field(cells, 'S', 6.5, 10.0, 3.5)
        street = [[(0.0, 36.0), (40.0, 36.0)]]
        self.assertEqual(T.generate([shop], street)['specs'][0]['builder'], 'house_build')
        reader = RW.make_reader(loader=lambda _w: loaded(TR.shop), role_id=ROLE, runner=Runner(pitched_text()))
        item = T.generate([shop], street, reader)['specs'][0]
        self.assertEqual(item['builder'], 'feature_build')
        self.assertEqual(item['spec']['roofs']['a']['kind'], 'pitched')
        self.assertIn('zones', item['spec'])

    def test_reader_backed_body_rows_cap_features_and_use_registry_names(self):
        import test_terrace_body as TB
        shops = []
        for i in range(21):
            cells = rect(i * 5, 20, 5, 14)
            shop = building(121 - i, cells, {'building': 'retail', 'building:levels': '3'}, lidar=8.0)
            shop['rises'] = TB.height_field(cells, 'S', 6.5, 10.0, 3.5)
            shops.append(shop)
        street = [[(0.0, 36.0), (120.0, 36.0)]]
        without_reader = T.generate(shops, street)
        self.assertEqual(without_reader['needs_designer'], [])
        self.assertEqual(len(without_reader['specs']), 1)
        body = without_reader['specs'][0]
        self.assertEqual(body['builder'], 'house_build')
        self.assertEqual(body['spec']['name'], 'typology_shop_121')
        self.assertEqual(len(body['spec']['ways']), 21)

        reader = RW.make_reader(loader=lambda _w: loaded(TR.shop), role_id=ROLE, runner=Runner(pitched_text()))
        report = T.generate(shops, street, reader)
        self.assertEqual(report['needs_designer'], [])
        self.assertEqual(sorted(len(item['spec']['ways']) for item in report['specs']), [10, 11])
        self.assertEqual(sorted(record['way_id'] for record in report['reads']),
                         sorted(str(shop['way_id']) for shop in shops))
        emitted = []
        for item in report['specs']:
            spec = item['spec']
            self.assertEqual(item['builder'], 'feature_build')
            self.assertEqual(spec['name'], min('w' + way for way in spec['ways']))
            self.assertEqual(set(spec['zones']), set(spec['ways'].values()))
            emitted.extend(spec['ways'])
        self.assertEqual(sorted(emitted), sorted(str(shop['way_id']) for shop in shops))

    def test_houses_are_read_when_a_reader_is_supplied(self):
        houses = [building(i + 1, rect(i * 5, 0, 5, 8), {'building': 'house', 'building:levels': '2'}, profile=None)
                  for i in range(2)]
        called = []
        def reader(row, streets):
            called.append(row['way_id'])
            return {'way_id': row['way_id'], 'status': 'unread', 'fields': {}, 'patch': {},
                    'unsure': [], 'asks': []}
        report = T.generate(houses, STREET, reader)
        self.assertEqual(called, ['1', '2'])
        self.assertEqual(len(report['reads']), 2)


def indexed(rows):
    """A vector-map index double over synthetic footprints, street to the south."""
    index = mock.Mock()
    index.buildings = [(None, {'osm_way_id': row['way_id'], **row['tags']}) for row in rows]
    index.cells.return_value = {cell: i for i, row in enumerate(rows) for cell in row['cells']}
    index.streets = [('High Street', 'residential', [(-20, 30), (80, 30)])]
    return index


class ReadScope(unittest.TestCase):
    """#722: touching buildings are kept for geometry; only requested ones are read."""

    TAGS = {'building': 'house', 'building:levels': '2'}

    def load(self, rows, **request):
        return T.load_buildings(indexed(rows), lidar=lambda _c: 8.0, profile_at=lambda _c: None,
                                rises=lambda _c: {}, **request)

    def houses(self, count=12):
        return [building(i + 1, rect(i * 5, 0, 5, 8), self.TAGS, profile=None) for i in range(count)]

    def reader(self, runner, tags):
        return RW.make_reader(loader=lambda _w: loaded(TR.shop, tags), role_id=ROLE, runner=runner)

    def test_a_one_way_request_on_a_long_row_asks_only_for_that_way(self):
        buildings, streets = self.load(self.houses(), way_ids=['6'])
        runner = Runner(pitched_text())
        report = T.generate(buildings, streets, self.reader(runner, self.TAGS))
        spec = report['specs'][0]['spec']
        self.assertEqual(len(spec['ways']), 12)          # the whole row still shapes the spec
        self.assertEqual([record['way_id'] for record in report['reads']], ['6'])
        self.assertEqual(runner.calls, 1)
        brief = T.brief_report(report)
        self.assertIn('1 building(s) read; 11 not requested', brief['read_scope'])
        self.assertIn('1, 2, 3, 4, 5, 7, 8, 9, 10, 11, 12', brief['read_scope'])
        for way, label in spec['ways'].items():
            source = spec['evidence_reads'][label]['roof_colour']['source']
            self.assertEqual(source, 'image' if way == '6' else 'class default')

    def test_a_box_request_reads_only_the_buildings_in_the_box(self):
        buildings, streets = self.load(self.houses(3), bbox=(0, 0, 4, 7))
        report = T.generate(buildings, streets, self.reader(Runner(pitched_text()), self.TAGS))
        self.assertEqual([record['way_id'] for record in report['reads']], ['1'])
        self.assertIn('2 not requested', report['read_scope'])

    def test_a_full_request_has_no_read_scope_line(self):
        buildings, streets = self.load(self.houses(3), way_ids=['1', '2', '3'])
        report = T.generate(buildings, streets, self.reader(Runner(pitched_text()), self.TAGS))
        self.assertEqual(len(report['reads']), 3)
        self.assertNotIn('read_scope', report)

    def test_a_partial_request_names_its_spec_partial_and_a_full_one_does_not(self):
        def spec_for(way_ids):
            buildings, streets = self.load(self.houses(3), way_ids=way_ids)
            report = T.generate(buildings, streets, self.reader(Runner(pitched_text()), self.TAGS))
            return report['specs'][0]['spec']

        full, one, two = spec_for(['1', '2', '3']), spec_for(['2']), spec_for(['1', '2'])
        self.assertNotIn('partial', full['name'])
        self.assertNotIn('Partial read', full['notes'])
        self.assertEqual(one['name'], full['name'] + '_partial_w2')
        self.assertEqual(two['name'], full['name'] + '_partial_w1_w2')
        self.assertIn('Partial read: ways 1, 3 not requested', one['notes'])

    def test_many_requested_ways_are_shortened_to_a_stable_distinct_name(self):
        def name_for(way_ids):
            buildings, streets = self.load(self.houses(6), way_ids=way_ids)
            return T.generate(buildings, streets, self.reader(Runner(pitched_text()), self.TAGS))['specs'][0]['spec']['name']

        first = name_for(['1', '2', '3', '4'])
        self.assertEqual(first, name_for(['4', '3', '2', '1']))
        self.assertNotEqual(first, name_for(['1', '2', '3', '5']))
        self.assertRegex(first, r'_partial_w1_[0-9a-f]{8}$')

    def test_a_partial_shop_row_does_not_take_the_combined_plan_name(self):
        shops = [building(i + 1, rect(i * 8, 0, 8, 7), dict(RETAIL), lidar=4.0) for i in range(3)]
        buildings, streets = self.load(shops, bbox=(0, 0, 7, 6))
        report = T.generate(buildings, streets, self.reader(Runner(pitched_text()), RETAIL))
        self.assertEqual(report['specs'][0]['spec']['name'], 'w1_partial_w1')

    def test_neighbours_take_an_earlier_read_from_the_cache_at_no_cost(self):
        with tempfile.TemporaryDirectory() as tmp:
            loads = []

            def reader(runner):
                def loader(way):
                    loads.append(way)
                    return loaded(TR.shop, self.TAGS)
                return RW.make_reader(loader=loader, role_id=ROLE, runner=runner, cache_dir=Path(tmp))

            buildings, streets = self.load(self.houses(3), way_ids=['1', '2', '3'])
            full = T.generate(buildings, streets, reader(Runner(pitched_text())))['specs'][0]['spec']
            buildings, streets = self.load(self.houses(3), way_ids=['2'])
            runner = Runner(fail=True)
            report = T.generate(buildings, streets, reader(runner))
            spec = report['specs'][0]['spec']
            self.assertEqual(runner.calls, 0)
            self.assertEqual([record['way_id'] for record in report['reads']], ['2'])
            self.assertEqual(spec['name'], full['name'])
            self.assertEqual(spec['roofs'], full['roofs'])
            self.assertEqual({row['roof_colour']['source'] for row in spec['evidence_reads'].values()}, {'image'})
            self.assertIn('2 not requested, reused from an earlier read: ways 1, 3', report['read_scope'])
            self.assertNotIn('defaults', report['read_scope'])

    def test_a_neighbour_with_no_stored_read_is_not_loaded_and_changed_evidence_is_not_reused(self):
        with tempfile.TemporaryDirectory() as tmp:
            loads = []

            def reader(height, runner):
                def loader(way):
                    loads.append(way)
                    return loaded(height, self.TAGS)
                return RW.make_reader(loader=loader, role_id=ROLE, runner=runner, cache_dir=Path(tmp))

            buildings, streets = self.load(self.houses(3), way_ids=['1'])
            T.generate(buildings, streets, reader(TR.shop, Runner(pitched_text())))
            self.assertEqual(loads, ['1'])      # ways 2 and 3 have nothing cached: not even loaded
            row = {'way_id': '1', 'wall': 'bricks'}
            runner = Runner(fail=True)
            self.assertIsNotNone(reader(TR.shop, runner).cached(row, streets))
            self.assertIsNone(reader(flat_shop, runner).cached(row, streets))
            self.assertEqual(runner.calls, 0)

    def test_a_built_plan_is_read_whole_because_its_spec_is_replaced(self):
        shops = [building(i + 1, rect(i * 8, 0, 8, 7), dict(RETAIL), lidar=4.0) for i in range(3)]
        buildings, streets = self.load(shops, bbox=(0, 0, 7, 6))
        report = T.generate(buildings, streets, self.reader(Runner(pitched_text()), RETAIL), {'2': 'w2'})
        self.assertEqual(sorted(record['way_id'] for record in report['reads']), ['1', '2'])
        self.assertIn('1 not requested', report['read_scope'])

    def test_a_failed_house_ask_and_its_class_default_show_in_the_brief_report(self):
        buildings, streets = self.load(self.houses(3), way_ids=['2'])
        report = T.generate(buildings, streets, self.reader(Runner(fail=True), self.TAGS))
        line = T.brief_report(report)['read_summary'][0]
        self.assertIn('way 2:', line)
        self.assertIn('designer ask failed', line)
        self.assertIn('class or district default retained', line)

    def test_a_failed_shop_ask_and_its_class_default_show_in_the_brief_report(self):
        buildings, streets = self.load(
            [building(1, rect(0, 0, 8, 7), dict(RETAIL), lidar=4.0)], way_ids=['1'])
        report = T.generate(buildings, streets, self.reader(Runner(fail=True), RETAIL))
        line = T.brief_report(report)['read_summary'][0]
        self.assertIn('designer ask failed', line)
        self.assertIn('class default', line)


class HouseRoofs(unittest.TestCase):
    """#566: synthetic roof images and designer doubles, without world or model calls."""

    TAGS = {'building': 'house', 'building:levels': '2'}

    def row(self, count=3):
        return [building(i + 1, rect(i * 5, 0, 5, 8), self.TAGS, profile=None)
                for i in range(count)]

    def reader(self, runner, cache=None, no_image=False):
        return RW.make_reader(loader=lambda _way: loaded(TR.shop, self.TAGS, no_image),
                              role_id=ROLE, cache_dir=cache, runner=runner)

    def test_house_roofs_use_cached_designer_and_keep_house_specs_and_sources(self):
        import house_build as H
        with tempfile.TemporaryDirectory() as tmp:
            runner = Runner(pitched_text())
            reader = self.reader(runner, Path(tmp))
            first = T.generate(self.row(), STREET, reader)
            second = T.generate(self.row(), STREET, reader)
            self.assertEqual(runner.calls, 3)
            self.assertEqual(sum(RW.cost(r)['tokens'] for r in second['reads']), 0)
            item = first['specs'][0]
            self.assertEqual(item['builder'], 'house_build')
            self.assertEqual(set(item['spec']['ways']), {'1', '2', '3'})
            self.assertEqual(len(item['spec']['groups']), 1)
            for label, family in item['spec']['roofs'].items():
                evidence = item['spec']['evidence_reads'][label]['roof_colour']
                self.assertEqual(evidence['source'], 'image')
                self.assertEqual(evidence['family'], family)
            path = Path(tmp) / 'spec.json'
            path.write_text(json.dumps(item['spec']))
            H.load_spec(path)

    def test_missing_family_reasks_once_and_successful_retry_is_cached(self):
        class Retry(Runner):
            def __call__(self, cmd, stdin):
                self.text = (json.dumps(TR.answer(volumes=[{'id': 2, 'roof': 'unsure'}]))
                             if self.calls == 0 else pitched_text())
                return super().__call__(cmd, stdin)
        runner = Retry()
        with tempfile.TemporaryDirectory() as tmp:
            reader = self.reader(runner, Path(tmp))
            first = T.generate(self.row(1), STREET, reader)
            again = T.generate(self.row(1), STREET, reader)
        self.assertEqual(runner.calls, 2)
        self.assertEqual(len(first['reads'][0]['asks']), 2)
        self.assertEqual(again['reads'][0]['fields']['roof_material']['rests_on'], 'image')
        self.assertEqual(RW.cost(again['reads'][0])['tokens'], 0)

    def test_missing_family_is_bounded_and_never_uses_measured_aerial_colour(self):
        text = json.dumps(TR.answer(volumes=[{'id': 2, 'roof': 'unsure'}]))
        runner = Runner(text)
        report = T.generate(self.row(1), STREET, self.reader(runner))
        record = report['reads'][0]
        self.assertEqual(runner.calls, 2)
        self.assertEqual(record['status'], 'roof family unresolved')
        self.assertEqual(record['fields']['roof_material']['rests_on'], 'class default')
        self.assertNotIn('measured', record['fields']['roof_material'])
        colour = report['specs'][0]['spec']['evidence_reads']['a']['roof_colour']
        self.assertEqual(colour['source'], 'class default')
        self.assertIn('unresolved', ' '.join(record['unsure']))

    def test_missing_image_and_failed_designer_keep_explicit_default(self):
        for no_image, fail, calls in ((True, False, 0), (False, True, 2)):
            with self.subTest(no_image=no_image):
                runner = Runner(pitched_text(), fail=fail)
                report = T.generate(self.row(1), STREET, self.reader(runner, no_image=no_image))
                self.assertEqual(runner.calls, calls)
                self.assertEqual(report['specs'][0]['spec']['evidence_reads']['a']['roof_colour']['source'],
                                 'class default')

    def test_unusable_pitched_family_retries_and_reports_unresolved(self):
        answer = TR.answer()
        answer['volumes'][1]['roof'] = 'flat_deck'
        runner = Runner(json.dumps(answer))
        report = T.generate(self.row(1), STREET, self.reader(runner))
        self.assertEqual(runner.calls, 2)
        self.assertEqual(report['reads'][0]['status'], 'roof family unresolved')
        self.assertEqual(report['specs'][0]['spec']['evidence_reads']['a']['roof_colour']['source'],
                         'class default')

    def test_house_never_runs_the_opt_in_shop_fascia_step(self):
        from unittest import mock
        with mock.patch.object(FR, 'fascia_step') as fascia:
            reader = RW.make_reader(loader=lambda _way: loaded(TR.shop, self.TAGS), role_id=ROLE,
                                    runner=Runner(pitched_text()), steps=[*RW.STEPS, fascia])
            T.generate(self.row(1), STREET, reader)
            fascia.assert_not_called()

    def test_one_look_consolidates_family_names_across_disconnected_specs(self):
        rows = self.row(1) + [building('2', rect(40, 0, 5, 8), self.TAGS, profile=None)]
        families = {'1': 'stone_brick', '2': 'cobbled_deepslate'}
        def reader(row, streets):
            return {'way_id': row['way_id'], 'status': 'read', 'asks': [], 'unsure': [],
                    'fields': {'roof_material': {'value': families[row['way_id']], 'rests_on': 'image', 'look': 'grey_slate'}},
                    'patch': {'roofs': {'kind': 'pitched', 'material': families[row['way_id']]}}}
        report = T.generate(rows, STREET, reader)
        self.assertEqual(len(report['specs']), 2)
        for item in report['specs']:
            self.assertEqual(item['spec']['roofs']['a'], 'deepslate_brick')
            colour = item['spec']['evidence_reads']['a']['roof_colour']
            self.assertEqual(colour['read_family'], families[next(iter(item['spec']['ways']))])

    def test_a_different_image_look_keeps_a_different_tile(self):
        rows = self.row(2)
        def reader(row, streets):
            look = 'grey_slate' if row['way_id'] == '1' else 'red_clay_tile'
            return {'way_id': row['way_id'], 'status': 'read', 'asks': [], 'unsure': [],
                    'fields': {'roof_material': {'value': RW.RR._family(look), 'rests_on': 'image', 'look': look}},
                    'patch': {'roofs': {'kind': 'pitched', 'material': RW.RR._family(look)}}}
        report = T.generate(rows, STREET, reader)
        self.assertEqual(set(report['specs'][0]['spec']['roofs'].values()),
                         {'deepslate_brick', 'cinnabar_brick'})

    def test_measured_only_material_from_a_reader_is_not_used_for_a_house(self):
        def reader(row, streets):
            return {'way_id': row['way_id'], 'status': 'read', 'asks': [], 'unsure': [],
                    'fields': {'roof_material': {'value': 'cinnabar_brick', 'rests_on': 'image (measured colour)'}},
                    'patch': {'roofs': {'kind': 'pitched', 'material': 'cinnabar_brick'}}}
        report = T.generate(self.row(1), STREET, reader)
        self.assertNotEqual(report['specs'][0]['spec']['roofs']['a'], 'cinnabar_brick')
        self.assertEqual(report['specs'][0]['spec']['evidence_reads']['a']['roof_colour']['source'],
                         'class default')


class RoofColourStep(unittest.TestCase):
    """roof_colour_step on its own: a stub context and a record holding the type-derived roof."""

    def run_step(self, rgb255, before, *, kind='pitched', **main):
        from types import SimpleNamespace
        volume = {'rgb': [c / 255.0 for c in rgb255], 'green': 0.0, 'lum_ratio': 1.0, **main}
        ctx = SimpleNamespace(main_volume=volume, image_share=lambda: 1.0)
        roofs = {'kind': kind, 'material': before, 'stairs': 'fit'}
        record = {'fields': {'roof_material': {'value': before, 'flags': []}},
                  'patch': {'roofs': roofs}, 'unsure': []}
        RW.roof_colour_step(ctx, record)
        return record

    def test_a_type_material_that_is_the_pick_is_kept(self):
        record = self.run_step((98, 96, 130), 'deepslate_tile')
        self.assertEqual(record['patch']['roofs']['material'], 'deepslate_tile')
        self.assertIn('; kept deepslate_tile', record['fields']['roof_material']['evidence'])
        self.assertNotIn('replaces', record['fields']['roof_material']['evidence'])

    def test_the_runner_up_of_a_weak_pick_is_kept(self):
        record = self.run_step((95, 95, 115), 'tuff_brick')       # deepslate_tile by a hair over tuff_brick
        self.assertEqual(record['patch']['roofs']['material'], 'tuff_brick')
        self.assertIn('weak, tuff_brick is nearly as near', record['fields']['roof_material']['evidence'])
        self.assertIn('; kept tuff_brick', record['fields']['roof_material']['evidence'])

    def test_a_clear_pick_replaces_a_different_type_material_and_says_so(self):
        record = self.run_step((98, 96, 130), 'brick')
        self.assertEqual(record['patch']['roofs']['material'], 'deepslate_tile')
        self.assertIn('; replaces brick', record['fields']['roof_material']['evidence'])
        self.assertEqual(record['patch']['roofs']['stairs'], 'fit')

    def test_a_runner_up_is_not_kept_when_the_pick_is_clear(self):
        record = self.run_step((98, 96, 130), 'tuff_brick')       # runner-up, but the pick is not weak
        self.assertEqual(record['patch']['roofs']['material'], 'deepslate_tile')

    def test_a_roof_in_deep_shadow_keeps_the_type_material_and_says_so(self):
        record = self.run_step((98, 96, 130), 'brick', lum_ratio=0.3)
        self.assertEqual(record['patch']['roofs']['material'], 'brick')
        self.assertEqual(record['fields']['roof_material'], {'value': 'brick', 'flags': []})
        self.assertTrue(any('deep shadow' in u for u in record['unsure']))


if __name__ == '__main__':
    unittest.main()
