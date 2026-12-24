"""Task #459: read step for roof volumes. Synthetic plots and staged damage, no world data."""
from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

import numpy as np

import designer_ask as A
import roof_read as R

# A 20 x 5 plot along x, street to the west: s = x + 0.5 - 10 (street end negative), t = z + 0.5 - 2.5.
CELLS = {(x, z) for x in range(20) for z in range(5)}
STREET = (-10.0, 2.5)
ROOF = (0.45, 0.45, 0.5)
LEAF = (0.25, 0.42, 0.18)
DEFAULTS = {'form': 'flat', 'roof': {'flat': 'flat_deck', 'pitched': 'grey_slate'}, 'storeys': 2}


def shop(s, t):
    """Flat front, a ridge across the plot, a rear wing falling across it, and a bin store beyond the way.

    The neighbours either side (|t| > 2.5) share the main range only.
    """
    s, t = np.asarray(s, dtype=float), np.asarray(t, dtype=float)
    h = np.zeros(np.broadcast(s, t).shape)
    own = np.abs(t) <= 2.5
    h = np.where(own & (s >= -9.5) & (s < -7.5), 3.3, h)
    main = (s >= -7.5) & (s < 2.0) & (np.abs(t) <= 9)
    h = np.where(main, 9.0 - 0.6 * np.abs(s + 2.75), h)
    h = np.where(own & (s >= 2.0) & (s < 9.75), 7.0 - 0.6 * (t + 2.0), h)
    h = np.where((np.abs(t) <= 1.0) & (s >= 9.75) & (s < 16.0), 2.6, h)
    return h


def evidence(height=shop, colour=None, cells=CELLS, street=STREET):
    """Evidence in the plot frame from closed-form height and colour functions of (s, t)."""
    frame = R.plot_frame(cells, street)
    s, t, band = R.profile_axes(frame)
    ss, tt = np.meshgrid(s, t, indexing='ij')
    h = height(ss, tt)
    columns = {}
    for x in range(-12, 40):
        for z in range(-12, 18):
            cs, ct = frame.plot(x + 0.5, z + 0.5)
            columns[(x, z)] = (float(cs), float(ct), float(height(cs, ct)))
    img_s = np.arange(s[0], s[-1] + 1e-9, R.CROP_M_PER_PX)[::-1]
    img_t = np.arange(t[0] - 0.5, t[-1] + 0.5 + 1e-9, R.CROP_M_PER_PX)
    gs, gt = np.meshgrid(img_s, img_t, indexing='ij')
    img = np.zeros(gs.shape + (3,)) + np.array(ROOF)
    if colour is not None:
        img = colour(gs, gt, img)
    return R.Evidence(frame, s, t, h, band, columns, img, img_s, img_t)


def stepped_flat_evidence(*, neighbours=True, blur=2.5):
    """Two flat plateaus with a sampled wall blend, plus optional low-eave pitched neighbours."""
    def height(s, t):
        s, t = np.broadcast_arrays(np.asarray(s, dtype=float), np.asarray(t, dtype=float))
        transition = ((s >= -1).astype(float) if not blur else np.clip((s + 1) / blur + 0.5, 0, 1))
        own = np.abs(t) <= 2.5
        roof = np.where(own, 4.0 + 6.0 * transition, 10.0 - 0.7 * np.abs(s))
        return np.where((s >= -9.5) & (s < 9.5) & (own | neighbours), roof, 0.0)
    return evidence(height)


def hidden_answer(ev):
    """An anonymized replay of a hidden/unsure/null response for each proposed volume."""
    return {'volumes': [{'id': v.id, 'form': 'unsure', 'roof': 'unsure', 'hidden': True, 'storeys': None}
                        for v in R.segment(ev)], 'front': 'unsure', 'note': ''}


def plan_roof_spec(spec, ev):
    """Validate and plan a synthetic roof spec with injected native lidar columns and terrain."""
    import feature_build as F
    import feature_roof_zones as FZ
    import feature_spec as FS
    import world_frame as WF
    from feature_build_fixtures import _StoneWorld
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / 'unit.json'
        path.write_text(json.dumps({**spec, 'floor_min': 50}))
        validated = FS.load_spec(path)
    x0, z0, width, depth = -4, -6, 28, 17
    dsm = np.array([[50.0 + ev.columns[(x, z)][2] for x in range(x0, x0 + width)]
                    for z in range(z0, z0 + depth)])
    grids = {'dsm': dsm, 'ground_y': np.full((depth, width), 50), 'x0': x0, 'z0': z0}
    builder = F.Build(validated, footprints={'a': CELLS}, world=_StoneWorld(),
                      zone_data={'a': grids}, aerial_rgb={})
    with mock.patch.object(FZ, 'metres_aod_to_y', side_effect=int), \
            mock.patch.object(WF, 'y_to_metres_aod', side_effect=float), redirect_stdout(io.StringIO()):
        plan = builder.build()
    return builder, plan


def canopy(base, s0, s1, rise=5.0, noisy=True, t_reach=3.0):
    """Staged tree crown over ``s0..s1``: a dome, with texture and gaps when ``noisy``."""
    rng = np.random.default_rng(7)

    def height(s, t):
        h = np.asarray(base(s, t), dtype=float)
        s_, t_ = np.broadcast_arrays(np.asarray(s, dtype=float), np.asarray(t, dtype=float))
        inside = (s_ >= s0) & (s_ < s1) & (np.abs(t_) <= t_reach)
        bump = rise * np.ones(h.shape)
        if noisy:
            bump = bump + rng.normal(0, 0.9, h.shape)
            bump = np.where(rng.random(h.shape) < 0.25, 0.1 * bump, bump)
        return np.where(inside, h + bump, h)
    return height


def leaves(s0, s1, t_reach=3.0):
    def colour(gs, gt, img):
        inside = (gs >= s0) & (gs < s1) & (np.abs(gt) <= t_reach)
        img[inside] = LEAF
        return img
    return colour


def shadow(s0, s1):
    def colour(gs, gt, img):
        img[(gs >= s0) & (gs < s1)] *= 0.35
        return img
    return colour


def answer(**over):
    rows = {1: 'flat', 2: 'gable_across', 3: 'mono_across', 4: 'flat'}
    data = {'volumes': [{'id': k, 'form': v, 'roof': 'flat_deck' if v == 'flat' else 'grey_tile',
                         'hidden': False, 'storeys': None} for k, v in rows.items()],
            'front': 'bay', 'note': ''}
    data.update(over)
    return data


def run(ev, ans=None, **kw):
    vols = R.measure(ev, R.segment(ev))
    parsed = R.parse_answer(json.dumps(ans), vols, R.roof_types()) if ans else None
    return R.read(ev, parsed, defaults=DEFAULTS, **kw)


def simple_pitched_building(length, width, *, turned=False, deck=False, yard=False):
    """Representative school/hall rectangles, a longitudinal ridge and small lidar strip noise.

    The roof's absolute height is independent of a gently sloping ground surface. Local rises
    include that ground slope, as the reader's evidence does. The 0.4 m strip variation is enough
    to win the row-gradient classifier despite remaining within the surface fit's noise limit.
    """
    cells = {(z, x) if turned else (x, z) for x in range(length) for z in range(width)}
    street = (width / 2, -10) if turned else (-10, width / 2)
    frame = R.plot_frame(cells, street)
    s, t, band = R.profile_axes(frame)
    ss, tt = np.meshgrid(s, t, indexing='ij')

    def roof(s, t):
        return 49.0 - 0.45 * np.abs(t) + 0.4 * np.sin(np.pi * s / 2)

    h = roof(ss, tt) - (40.0 + 0.01 * ss)
    if deck:
        h = np.where(ss >= length / 2 - 5, 3.0, h)
    inside = (np.abs(ss) <= length / 2) & (np.abs(tt) <= width / 2)
    if yard:
        inside &= np.abs(ss) > 2
    ev = R.Evidence(frame, s, t, np.where(inside, h, 0.0), band)
    zz, xx = np.mgrid[0:max(z for x, z in cells) + 1, 0:max(x for x, z in cells) + 1]
    cs, ct = frame.plot(xx + 0.5, zz + 0.5)
    return ev, cells, xx, zz, roof(cs, ct)


class PitchedSegmentationTest(unittest.TestCase):
    def test_two_gables_separated_by_a_real_height_step_keep_their_regions(self):
        for blur in (0, 0.5, 1.5):
            for offset in (0, 0.25):
                with self.subTest(blur_m=blur, offset_m=offset):
                    ev, cells, *_ = simple_pitched_building(40, 20)
                    transition = ((ev.s >= offset).astype(float) if not blur else
                                  np.clip((ev.s - offset + blur / 2) / blur, 0, 1))
                    ev.h += np.where(ev.h >= R.MASS_M, 3 * transition[:, None], 0)
                    result = run(ev)
                    spec = R.proposal(result, name='unit', way_id='99', front=None,
                                      wall='bricks', mass_cells=cells)
                    regions = spec['zones']['a']['regions']
                    self.assertEqual(len(regions), 2)
                    boundary = R.PlotFrame(**result['frame']).plot(*regions[0][1])[0]
                    self.assertAlmostEqual(boundary, offset, delta=R.STEP_S)

    def test_a_flat_front_meeting_a_gable_without_a_wall_step_stays_separate(self):
        def roof(s, t):
            own = (s >= -9.5) & (s <= 9.5) & (np.abs(t) <= 2.5)
            pitched = 6.625 - 0.5 * np.abs(s - 2.25)
            return np.where(own, np.where(s < -5, 3.0, pitched), 0.0)

        result = run(evidence(roof))
        spec = R.proposal(result, name='unit', way_id='99', front=None,
                          wall='bricks', mass_cells=CELLS)
        self.assertEqual(len(spec['zones']['a']['regions']), 2)
        self.assertEqual(result['volumes'][0]['form'], 'flat')
        self.assertEqual(result['volumes'][0]['form_basis'], 'fit')

    def test_connected_cross_gables_do_not_become_separate_flat_decks(self):
        import feature_roof_zones as FZ
        for peaks in ((-14, 0, 14), (-13, -4, 5, 14)):
            with self.subTest(peaks=peaks):
                cells = {(x, z) for x in range(40) for z in range(20)
                         if z < 7 or min(abs(x + 0.5 - 20 - p) for p in peaks) < 4}
                frame = R.plot_frame(cells, (-10, 5))
                s, t, band = R.profile_axes(frame)

                def heights(x, z):
                    stem = 12 - 0.55 * np.abs(z - 3.5)
                    wings = np.maximum.reduce([13 - 0.7 * np.abs(x - 20 - p) for p in peaks])
                    return np.maximum(stem, wings)

                ss, tt = np.meshgrid(s, t, indexing='ij')
                wx, wz = frame.world(ss, tt)
                own = np.array([(int(np.floor(x)), int(np.floor(z))) in cells
                                for x, z in zip(wx.flat, wz.flat)]).reshape(ss.shape)
                ev = R.Evidence(frame, s, t, np.where(own, heights(wx, wz), 0), band)
                result = run(ev)
                # These intersecting ridges cannot be represented by one fitted gable.
                # Keep the measurements, but do not invent an eave at every row-class change.
                self.assertGreater(len(result['volumes']), 1)
                spec = R.proposal(result, name='unit', way_id='99', front=None,
                                  wall='bricks', mass_cells=cells)
                regions = spec['zones']['a']['regions']
                self.assertEqual(len(regions), 1)
                zz, xx = np.mgrid[0:20, 0:40]
                outline = np.array([[(x, z) in cells for x in range(40)] for z in range(20)])
                fine = heights(xx + 0.5, zz + 0.5)
                fine = np.where(outline, fine, 0)
                readable, zone, levels, axis, _ = FZ.assign_roof_zones(
                    fine, outline, 'auto', xx, zz, regions=regions)
                cleaned, _lines = FZ.fit_clean_heights(fine, zone, readable, xx, zz,
                                                      axis, regions, 'a')
                flat = np.zeros(outline.shape, dtype=bool)
                half = FZ.zone_ridge_half_steps(
                    FZ._win_nanmedian(cleaned, 3), zone, readable,
                    levels=FZ.ridge_clip_levels('auto', regions, zone, readable, levels), flat_out=flat)
                # In each wing, the ridge remains above both slopes through the real zoning path.
                for p in peaks:
                    ridge_x = int(20 + p)
                    self.assertGreater(half[10, ridge_x], half[10, ridge_x - 3])
                    self.assertGreater(half[10, ridge_x], half[10, ridge_x + 3])

    def test_school_and_hall_keep_one_longitudinal_ridge_through_zoning(self):
        import feature_roof_zones as FZ
        for name, length, width, turned in (('kindergarten', 40, 20, True), ('brick hall', 35, 22, False)):
            with self.subTest(building=name):
                ev, cells, xx, zz, dsm = simple_pitched_building(length, width, turned=turned)
                result = run(ev)
                self.assertEqual(len(result['volumes']), 1)
                self.assertEqual(result['volumes'][0]['trust']['form']['value'], 'gable_along')
                spec = R.proposal(result, name='unit', way_id='99', front=None, wall='bricks', mass_cells=cells)
                regions = spec['zones']['a']['regions']
                self.assertEqual(len(regions), 1)
                readable, zone, _levels, axis, _dropped = FZ.assign_roof_zones(
                    dsm, np.ones(xx.shape, dtype=bool), 'auto', xx, zz, regions=regions)
                self.assertEqual(len(set(zone[readable].tolist())), 1)
                surfaces = {}
                clean, lines = FZ.fit_clean_heights(dsm, zone, readable, xx, zz, axis, regions, 'a', surfaces)
                self.assertEqual(len(lines), 1)
                self.assertIn('surface gable ridge along the axis', lines[0])
                surface = next(iter(surfaces.values()))[1]
                self.assertGreater(surface.params[2], 0)       # two slopes meeting at one ridge
                self.assertLess(surface.params[3], 0)
                self.assertLess(float(np.ptp(clean, axis=0 if turned else 1).max()), 1e-8)

    def test_a_short_real_flat_deck_is_not_trimmed_out_of_the_combined_fit(self):
        ev, cells, *_grids = simple_pitched_building(40, 20, deck=True)
        ss, tt = np.meshgrid(ev.s, ev.t[ev.band], indexing='ij')
        h = ev.h[:, ev.band]
        mass = h >= R.MASS_M
        whole = R.roof_surface.fit_surface(ss[mass], tt[mass], h[mass])
        self.assertEqual(whole.kind, 'gable')   # a global fit alone would discard the small deck
        result = run(ev)
        self.assertEqual([v['trust']['form']['value'] for v in result['volumes']], ['gable_along', 'flat'])
        spec = R.proposal(result, name='unit', way_id='99', front=None, wall='bricks', mass_cells=cells)
        self.assertEqual(len(spec['zones']['a']['regions']), 2)

    def test_roofs_across_an_empty_yard_stay_separate(self):
        ev, *_rest = simple_pitched_building(40, 20, yard=True)
        result = run(ev)
        self.assertEqual(len(result['volumes']), 2)
        self.assertTrue(all(v['trust']['form']['value'] == 'gable_along' for v in result['volumes']))


class FrameTest(unittest.TestCase):
    def test_axis_points_away_from_the_street(self):
        frame = R.plot_frame(CELLS, STREET)
        self.assertAlmostEqual(abs(frame.ux), 1.0)
        self.assertGreater(frame.ux, 0)          # street west, s grows to the east
        frame = R.plot_frame(CELLS, (40.0, 2.5))
        self.assertLess(frame.ux, 0)
        self.assertAlmostEqual(frame.s_min, -9.5)

    def test_rotated_plot_round_trips(self):
        cells = {(round(10 + k * 0.83 + j * -0.56), round(10 + k * 0.56 + j * 0.83))
                 for k in range(20) for j in range(5)}
        frame = R.plot_frame(cells, (0.0, 0.0))
        s, t = frame.plot(*frame.world(3.0, -1.5))
        self.assertAlmostEqual(float(s), 3.0)
        self.assertAlmostEqual(float(t), -1.5)
        self.assertEqual(len(frame.polygon(0, 1, 0, 1)), 4)


class SegmentTest(unittest.TestCase):
    def test_clean_shop_reads_four_volumes(self):
        vols = R.measure(evidence(), R.segment(evidence()))
        self.assertEqual([v.kind for v in vols], ['flat', 'ridge_across', 'cross', 'flat'])
        self.assertEqual([v.beyond for v in vols], [False, False, False, True])
        self.assertEqual(vols[1].form, 'gable_across')
        self.assertEqual(vols[2].form, 'mono_across')
        self.assertAlmostEqual(vols[1].top_m, 9.0, delta=0.3)
        self.assertAlmostEqual(vols[3].top_m, 2.6, delta=0.1)

    def test_a_building_across_an_empty_yard_is_not_a_volume(self):
        def yard(s, t):
            h = shop(s, t)
            h = np.where((np.asarray(s) >= 9.75) & (np.asarray(s) < 12.0), 0.0, h)
            return h
        vols = R.segment(evidence(yard))
        self.assertEqual(len(vols), 3)
        self.assertFalse(any(v.beyond for v in vols))

    def test_hip_is_one_volume(self):
        def hip(s, t):
            s, t = np.asarray(s, dtype=float), np.asarray(t, dtype=float)
            top = 8.0 - 0.6 * np.maximum(np.abs(s) - 3.0, 0) - 0.6 * np.abs(t)
            return np.where((np.abs(s) <= 8.0) & (np.abs(t) <= 2.5), top, 0.0)
        cells = {(x, z) for x in range(2, 18) for z in range(5)}
        vols = R.measure(evidence(hip, cells=cells), R.segment(evidence(hip, cells=cells)))
        self.assertEqual([v.kind for v in vols], ['hip'])

    def test_clean_roofs_are_smooth_and_a_textured_crown_is_rough(self):
        clean = R.measure(evidence(), R.segment(evidence()))
        self.assertLess(clean[1].rough_m, R.ROUGH_MAX_M)
        crowned = evidence(canopy(shop, -6, 1))
        vols = R.measure(crowned, R.segment(crowned))
        main = max((v for v in vols if not v.beyond), key=lambda v: v.s1 - v.s0)
        self.assertGreater(main.rough_m, R.ROUGH_MAX_M)


class SteppedFlatTest(unittest.TestCase):
    def test_hidden_plateaus_keep_their_own_heights_with_or_without_row_evidence(self):
        for neighbours in (False, True):
            for blur in (0, 1.0, 2.5):
                with self.subTest(neighbours=neighbours, blur=blur):
                    ev = stepped_flat_evidence(neighbours=neighbours, blur=blur)
                    result = run(ev, hidden_answer(ev))
                    vols = result['volumes']
                    self.assertEqual(len(vols), 2)
                    self.assertEqual([v['form'] for v in vols], ['flat', 'flat'])
                    self.assertEqual([v['top_m'] for v in vols], [4.0, 10.0])
                    self.assertEqual([v['eave_m'] for v in vols], [4.0, 10.0])
                    self.assertEqual([v['trust']['storeys']['value'] for v in vols], [1, 3])
                    for vol in vols:
                        tr = vol['trust']
                        self.assertEqual(tr['height']['rests_on'], 'lidar')
                        self.assertEqual(tr['storeys']['rests_on'], 'lidar')
                        for attr in ('height', 'storeys', 'form', 'colour'):
                            self.assertEqual(tr[attr]['image'], 'silent')
                        self.assertEqual(tr['colour']['measured'], 'silent')
                        self.assertFalse(any('uneven' in f for f in tr['flags']))
                    self.assertEqual('silent' not in vols[0]['row'], neighbours)
                    spec = R.proposal(result, name='unit', way_id='99', front='W', wall='bricks',
                                      mass_cells=CELLS)
                    self.assertEqual(spec['storeys']['a'], 3)
                    self.assertEqual(spec['roofs']['a']['kind'], 'flat')
                    self.assertNotIn('stairs', spec['roofs']['a'])
                    self.assertEqual(spec['zones']['a']['levels'], 'auto')
                    self.assertNotIn('regions', spec['zones']['a'])
                    self.assertAlmostEqual(vols[0]['s1'], vols[1]['s0'])
                    self.assertLess(vols[0]['s0'], -4)
                    self.assertGreater(vols[1]['s1'], 4)

    def test_flat_proposal_validates_and_plans_both_plateau_heights(self):
        for neighbours in (False, True):
            with self.subTest(neighbours=neighbours):
                ev = stepped_flat_evidence(neighbours=neighbours)
                spec = R.proposal(run(ev, hidden_answer(ev)), name='unit', way_id='99',
                                  front='W', wall='bricks', mass_cells=CELLS)
                self.assertNotIn('surface', spec['zones']['a'])
                builder, plan = plan_roof_spec(spec, ev)
                roof = builder.features[0].zone_roof
                self.assertEqual((roof[(3, 2)], roof[(15, 2)]), (54, 60))
                self.assertEqual(set(roof.values()), {54, 60})
                for x, z in ((3, 2), (15, 2)):
                    self.assertEqual(plan.cells[(x, roof[(x, z)], z)], 'minecraft:bricks')
                    self.assertIn('_carpet', plan.cells[(x, roof[(x, z)] + 1, z)])

    def test_a_single_flat_roof_remains_one_plain_roof(self):
        ev = evidence(lambda s, t: np.where((np.abs(t) <= 2.5) & (np.abs(s) <= 9), 6.5, 0))
        result = run(ev, hidden_answer(ev))
        self.assertEqual(len(result['volumes']), 1)
        self.assertEqual(result['volumes'][0]['trust']['height']['rests_on'], 'lidar')
        spec = R.proposal(result, name='unit', way_id='99', front='W', wall='bricks')
        self.assertNotIn('zones', spec)

    def test_an_unresolved_uneven_flat_still_falls_back(self):
        vol = R.Volume(1, 'flat', 0, 10, 0, 5, form='flat', eave_m=3, top_m=9, rough_m=0)
        hidden = {'form': 'unsure', 'roof': 'unsure', 'hidden': True, 'storeys': None}
        for row in (None, {'eave_m': 3.5, 'top_m': 9.5, 'form': None, 'colour_class': None}):
            with self.subTest(row=row):
                vol.row = row
                tr = R.trust(vol, hidden, defaults=DEFAULTS)
                self.assertEqual(tr['height']['rests_on'], 'row' if row else 'class default')
                self.assertEqual(tr['storeys']['value'], 1 if row else DEFAULTS['storeys'])
                self.assertEqual(tr['height']['lidar'], 'silent')
                self.assertTrue(any('uneven' in f for f in tr['flags']))

    def test_absent_height_remains_a_disclosed_class_default(self):
        vol = R.Volume(1, 'flat', 0, 10, 0, 5, form='flat')
        tr = R.trust(vol, None, defaults=DEFAULTS)
        self.assertEqual(tr['height']['value'], {'eave_m': None, 'top_m': None})
        self.assertEqual(tr['storeys']['value'], DEFAULTS['storeys'])
        self.assertEqual(tr['storeys']['rests_on'], 'class default')
        self.assertIn('storeys unread: class default', tr['flags'])


class TrustTest(unittest.TestCase):
    def _vol(self, result, n):
        return next(v for v in result['volumes'] if v['id'] == n)

    def test_clean_evidence_raises_no_degraded_flag(self):
        result = run(evidence(), answer())
        main = self._vol(result, 2)['trust']
        self.assertEqual(main['height']['rests_on'], 'lidar')
        self.assertEqual((main['height']['lidar'], main['height']['row']), ('agree', 'agree'))
        self.assertEqual((main['form']['lidar'], main['form']['image'], main['form']['row']),
                         ('agree', 'agree', 'agree'))
        self.assertEqual(main['storeys']['value'], 2)
        self.assertEqual(main['colour']['value'], 'grey_tile')
        self.assertEqual(main['colour']['measured'], 'agree')
        self.assertFalse([f for f in main['flags'] if 'rough' in f or 'green' in f or 'shadow' in f])
        self.assertEqual(result['front_volume'], 2)
        self.assertEqual(main['front']['value'], 'bay')

    def test_rough_canopy_on_both_sources_falls_back_to_the_row(self):
        ev = evidence(canopy(shop, -6, 1), leaves(-6, 1))
        result = run(ev, answer())
        main = self._vol(result, result['main'])['trust']
        self.assertEqual(main['height']['rests_on'], 'row')
        self.assertEqual(main['height']['lidar'], 'silent')
        self.assertEqual(main['form']['image'], 'silent')
        self.assertAlmostEqual(main['height']['value']['top_m'], 9.0, delta=0.5)
        self.assertTrue(any('lidar rough' in f for f in main['flags']))
        self.assertTrue(any('image green' in f for f in main['flags']))

    def test_smooth_crown_passes_roughness_but_green_and_the_row_make_lidar_suspect(self):
        ev = evidence(canopy(shop, -6, 1, rise=4.0, noisy=False), leaves(-6, 1))
        result = run(ev, answer())
        main = self._vol(result, result['main'])['trust']
        self.assertTrue(any('lidar suspect' in f for f in main['flags']))
        self.assertEqual(main['height']['rests_on'], 'row')

    def test_smooth_crown_without_green_keeps_lidar_and_records_the_row_disagreeing(self):
        ev = evidence(canopy(shop, -6, 1, rise=4.0, noisy=False))
        main = self._vol(run(ev, answer()), 2)['trust']
        self.assertEqual(main['height']['rests_on'], 'lidar')
        self.assertEqual(main['height']['row'], 'disagree')

    def test_both_degraded_and_no_row_is_the_class_default(self):
        ev = evidence(canopy(shop, 3, 9), leaves(3, 9))
        rear = self._vol(run(ev, answer()), 3)['trust']
        self.assertEqual(rear['height']['rests_on'], 'class default')
        self.assertEqual(rear['form']['rests_on'], 'class default')
        self.assertEqual(rear['form']['value'], 'flat')
        self.assertTrue(any('unread' in f for f in rear['flags']))

    def test_shadow_silences_the_image_only(self):
        ev = evidence(colour=shadow(-11, -7))
        front = self._vol(run(ev, answer()), 1)['trust']
        self.assertEqual(front['colour']['rests_on'], 'class default')
        self.assertEqual(front['colour']['image'], 'silent')
        self.assertEqual(front['height']['rests_on'], 'lidar')
        self.assertTrue(any('shadow' in f for f in front['flags']))

    def test_model_disagreeing_with_clean_lidar_is_recorded_not_followed(self):
        result = run(evidence(), answer(volumes=[{'id': 2, 'form': 'gable_along', 'roof': 'grey_tile'}]))
        main = self._vol(result, 2)['trust']
        self.assertEqual(main['form']['value'], 'gable_across')
        self.assertEqual(main['form']['image'], 'disagree')

    def test_a_tag_checks_the_main_volume_storeys(self):
        result = run(evidence(), answer(), tags={'building:levels': '3'})
        self.assertEqual(self._vol(result, 2)['trust']['storeys']['tag'], 'disagree')
        self.assertEqual(self._vol(result, 1)['trust']['storeys']['tag'], 'silent')

    def test_a_roof_shape_tag_checks_the_main_volume_form_family(self):
        result = run(evidence(), answer(), tags={'roof:shape': 'hipped'})
        self.assertEqual(self._vol(result, 2)['trust']['form']['tag'], 'disagree')
        result = run(evidence(), answer(), tags={'roof:shape': 'gabled'})
        self.assertEqual(self._vol(result, 2)['trust']['form']['tag'], 'agree')
        self.assertEqual(self._vol(result, 1)['trust']['form']['tag'], 'silent')

    def test_a_unit_wider_than_the_body_span_gets_no_dormer_or_bay_rule(self):
        body = {'attic_rise_m': 3.0, 'max_span_m': 16}
        wide = {(x, z) for x in range(20) for z in range(20)}
        no_front = answer(front='unsure')
        for recipe, cells in ((body, CELLS), (body, None), (None, wide), ({**body, 'max_span_m': 24}, wide)):
            front = self._vol(run(evidence(), no_front, body=recipe, cells=cells), 2)['trust']['front']
            self.assertEqual((front['value'], front['rests_on']), ('bay', 'rule'))
        for recipe in (body, {'attic_rise_m': 3.0}):          # an absent span means the default 16
            trust = self._vol(run(evidence(), no_front, body=recipe, cells=wide), 2)['trust']
            self.assertEqual((trust['front']['value'], trust['front']['rests_on'], trust['front']['rule']),
                             ('none', 'class default', 'silent'))
        seen = self._vol(run(evidence(), answer(front='dormer'), body=body, cells=wide), 2)['trust']['front']
        self.assertEqual((seen['value'], seen['rests_on']), ('dormer', 'image'))

    def test_single_source_is_named(self):
        rear = self._vol(run(evidence(), None), 3)['trust']
        self.assertIn('height rests on lidar alone', rear['flags'])


class AnswerTest(unittest.TestCase):
    def test_unknown_values_become_unsure_and_unknown_ids_drop(self):
        vols = R.segment(evidence())
        text = 'Sure: {"volumes": [{"id": 2, "form": "dome", "roof": "thatch", "storeys": true},' \
               ' {"id": 9, "form": "flat"}], "front": "porch"}'
        parsed = R.parse_answer(text, vols, R.roof_types())
        self.assertEqual(parsed['volumes'], {2: {'form': 'unsure', 'roof': 'unsure', 'hidden': False,
                                                 'storeys': None}})
        self.assertEqual(parsed['front'], 'unsure')
        with self.assertRaises(ValueError):
            R.parse_answer('no idea', vols, R.roof_types())

    def test_prompt_carries_the_lidar_table_and_the_types(self):
        vols = R.measure(evidence(), R.segment(evidence()))
        text = R.prompt(vols, R.roof_types())
        self.assertIn('2 | ', text)
        self.assertIn('beyond the mapped outline', text)
        self.assertIn('grey_slate', text)


class ProposalTest(unittest.TestCase):
    def test_proposal_keys_follow_the_volumes(self):
        result = run(evidence(), answer())
        spec = R.proposal(result, name='unit', way_id='99', front='W', wall='bricks')
        self.assertEqual(len(spec['zones']['a']['regions']), 3)
        self.assertEqual(spec['zones']['a']['surface'], 'fit')
        self.assertEqual(spec['roofs']['a'], {'kind': 'pitched', 'material': 'stone_brick',
                                              'stairs': 'fit', 'finish': 'carpet'})
        self.assertEqual(spec['storeys'], {'a': 2})
        store = spec['volumes']['a'][0]
        self.assertEqual((store['kind'], store['storeys']), ('flat', 1))
        self.assertIn('Read step proposal', spec['notes'])

    def test_a_region_without_mass_columns_joins_its_neighbour(self):
        result = run(evidence(), answer())
        frame = R.PlotFrame(**result['frame'])
        mass = {c for c in CELLS if frame.plot(c[0] + 0.5, c[1] + 0.5)[0] >= -8.0}   # front flat unreadable
        spec = R.proposal(result, name='unit', way_id='99', front='W', wall='bricks', mass_cells=mass)
        self.assertEqual(len(spec['zones']['a']['regions']), 2)
        # the flat front lost its own region but the read still saw a flat volume (#516): the builder
        # carpets only the columns the fit finds flat, so the finish stays on
        self.assertEqual(spec['roofs']['a'].get('finish'), 'carpet')
        full = R.proposal(result, name='unit', way_id='99', front='W', wall='bricks', mass_cells=set(CELLS))
        self.assertEqual(len(full['zones']['a']['regions']), 3)

    def test_no_flat_volume_in_the_read_means_no_carpet_finish(self):
        result = run(evidence(), answer())
        for vol, form in zip(result['volumes'], ('mono_across', 'gable_across', 'mono_across', 'gable_along')):
            vol['trust']['form']['value'] = form
        spec = R.proposal(result, name='unit', way_id='99', front='W', wall='bricks', mass_cells=set(CELLS))
        self.assertEqual(spec['roofs']['a']['kind'], 'pitched')
        self.assertNotIn('finish', spec['roofs']['a'])

    def test_an_unread_volume_beyond_the_way_is_not_proposed(self):
        ev = evidence(canopy(shop, 9.75, 16, t_reach=1.0), leaves(9.75, 16, t_reach=1.0))
        result = run(ev, answer())
        beyond = [v for v in result['volumes'] if v['beyond']]
        self.assertTrue(beyond)
        self.assertNotEqual(beyond[0]['trust']['height']['rests_on'], 'lidar')
        spec = R.proposal(result, name='unit', way_id='99', front='W', wall='bricks')
        self.assertNotIn('volumes', spec)

    def test_a_low_part_of_an_unfitted_volume_does_not_set_the_storeys(self):
        def half(s, t):                                  # three storeys beside a single-storey range
            s, t = np.broadcast_arrays(np.asarray(s, dtype=float), np.asarray(t, dtype=float))
            own = (np.abs(t) <= 2.5) & (np.abs(s) < 10)
            return np.where(own, np.where(t < 0, 9.0, 3.0), 0.0)
        ev = evidence(half)
        vols = R.measure(ev, R.segment(ev))
        self.assertEqual([(v.form_basis, v.eave_m, v.top_m) for v in vols], [('profile', 3.0, 9.0)])
        seen = {'volumes': [{'id': 1, 'form': 'unsure', 'roof': 'unsure', 'hidden': False, 'storeys': 3}],
                'front': 'unsure', 'note': ''}
        for ans, tags, rests in ((seen, {}, 'image'), (None, {'building:levels': '3'}, 'tag'),
                                 (seen, {'building:levels': '2'}, 'tag')):
            trust = run(ev, ans, tags=tags)['volumes'][0]['trust']
            self.assertEqual(trust['storeys']['rests_on'], rests)
            self.assertEqual(trust['storeys']['value'], 2 if tags.get('building:levels') == '2' else 3)
            self.assertIn('low part', ' '.join(trust['flags']))
        alone = run(ev)['volumes'][0]['trust']['storeys']       # nothing else says more: the eave stands
        self.assertEqual((alone['value'], alone['rests_on']), (1, 'lidar'))
        too_high = {**seen, 'volumes': [{**seen['volumes'][0], 'storeys': 4}]}
        self.assertEqual(run(ev, too_high)['volumes'][0]['trust']['storeys']['value'], 1)   # no roof that high

    def test_a_fitted_roof_keeps_its_eave_storeys(self):
        ev = evidence()
        seen = answer()
        for row in seen['volumes']:
            row['storeys'] = 3
        main = run(ev, seen)['volumes'][1]
        self.assertEqual(main['form_basis'], 'fit')
        self.assertEqual(main['trust']['storeys']['rests_on'], 'lidar')

    def test_a_leafy_volume_beyond_the_way_is_not_proposed(self):
        def garden(s, t):                                # a smooth crown joined to the back wall
            s, t = np.broadcast_arrays(np.asarray(s, dtype=float), np.asarray(t, dtype=float))
            own = np.abs(t) <= 2.5
            return np.where(own & (np.abs(s) < 10), 9.0, np.where(own & (s >= 10) & (s < 16), 5.0, 0.0))
        for colour, proposed in ((None, True), (leaves(10, 16), False)):
            result = run(evidence(garden, colour=colour))
            beyond = [v for v in result['volumes'] if v['beyond']]
            self.assertEqual([v['trust']['height']['rests_on'] for v in beyond], ['lidar'])
            spec = R.proposal(result, name='unit', way_id='99', front='W', wall='bricks')
            self.assertEqual('volumes' in spec, proposed)

    def test_proposal_plans_through_feature_build(self):
        import feature_build as F
        from feature_build_fixtures import _StoneWorld
        import feature_volumes as FV
        result = run(evidence(), answer())
        import feature_spec as FS
        spec = R.proposal(result, name='unit', way_id='99', front='W', wall='bricks')
        spec['floor_min'] = 50
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'unit.json'
            path.write_text(json.dumps(spec))
            spec = FS.load_spec(path)           # the proposal validates as a feature spec
        x0, z0, width, depth = -4, -6, 30, 17
        frame = R.PlotFrame(**result['frame'])
        dsm = np.full((depth, width), 50.0)
        for j in range(depth):
            for i in range(width):
                s, t = frame.plot(x0 + i + 0.5, z0 + j + 0.5)
                dsm[j, i] = 50.0 + float(shop(s, t))
        grids = {'dsm': dsm, 'ground_y': np.full((depth, width), 50), 'x0': x0, 'z0': z0}
        builder = F.Build(spec, footprints={'a': CELLS}, world=_StoneWorld(),
                          zone_data={'a': grids, 'a.v1': grids})
        buf = io.StringIO()
        with mock.patch.object(FV, 'y_to_metres_aod', side_effect=float), redirect_stdout(buf):
            plan = builder.build()
        out = buf.getvalue()
        self.assertIn('a.v1 volume of a:', out)
        self.assertIn('a region 1: surface gable', out)
        self.assertTrue(plan.cells)


class CastTest(unittest.TestCase):
    """The aerial's colour cast is corrected against neutral ground in the same crop (#483)."""

    def tinted(self, ground, roof):
        return evidence(colour=lambda gs, gt, img: np.where((shop(gs, gt) < R.GROUND_RISE_M)[..., None],
                                                            np.array(ground), np.array(roof) + 0 * img))

    def main_volume(self, ev):
        vols = R.measure(ev, R.segment(ev))
        return max(vols, key=lambda v: v.top_m or 0)

    def test_a_blue_purple_cast_is_removed_from_the_roof_colour(self):
        cast = np.array([0.88, 0.95, 1.15])
        clay = np.array([0.647, 0.392, 0.333])               # brick (165, 100, 85) as it is
        vol = self.main_volume(self.tinted(np.array([0.45, 0.45, 0.45]) * cast, clay * cast))
        self.assertTrue(all(abs(a - b) < 0.03 for a, b in zip(vol.rgb, clay)), vol.rgb)
        self.assertNotEqual(vol.rgb, vol.rgb_raw)
        self.assertEqual(R.colour_class(vol.rgb), R.colour_class(tuple(clay)))

    def test_ground_that_is_not_neutral_corrects_nothing(self):
        vol = self.main_volume(self.tinted([0.7, 0.25, 0.2], [0.5, 0.4, 0.4]))    # red tarmac only
        self.assertIsNone(vol.cast_gain)
        self.assertEqual(vol.rgb, vol.rgb_raw)

    def test_leaf_and_shadow_ground_are_not_the_reference(self):
        self.assertIsNone(R.cast_gain(self.tinted(LEAF, ROOF)))
        self.assertIsNone(R.cast_gain(self.tinted([0.1, 0.1, 0.12], ROOF)))

    def test_a_crop_with_no_image_corrects_nothing(self):
        ev = evidence()
        ev.img = None
        self.assertIsNone(R.cast_gain(ev))


class DesignerAskTest(unittest.TestCase):
    def test_role_id_splits_into_model_and_effort(self):
        self.assertEqual(A.role_model('claude-opus-5-5-low'), ('claude-opus-5-5', 'low'))
        self.assertEqual(A.role_model('composer'), ('composer', None))

    def test_ask_returns_the_text_and_the_measured_usage(self):
        seen = {}

        def runner(cmd, stdin):
            seen['cmd'], seen['msg'] = cmd, json.loads(stdin)
            return '\n'.join([
                json.dumps({'type': 'system'}),
                json.dumps({'type': 'result', 'result': '{"volumes": []}', 'total_cost_usd': 0.01,
                            'usage': {'input_tokens': 2, 'cache_creation_input_tokens': 900,
                                      'cache_read_input_tokens': 0, 'output_tokens': 40}}),
            ])
        with tempfile.TemporaryDirectory() as tmp:
            png = Path(tmp) / 'a.png'
            png.write_bytes(b'\x89PNG')
            got = A.ask(png, 'q', role_id='claude-opus-5-5-low', runner=runner)
        self.assertEqual(got['total_tokens'], 942)
        self.assertEqual((got['model'], got['effort']), ('claude-opus-5-5', 'low'))
        self.assertIn('--tools', seen['cmd'])
        self.assertEqual(seen['msg']['message']['content'][0]['type'], 'image')

    def test_no_result_is_an_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            png = Path(tmp) / 'a.png'
            png.write_bytes(b'x')
            with self.assertRaises(RuntimeError):
                A.ask(png, 'q', role_id='m', runner=lambda cmd, stdin: '')


if __name__ == '__main__':
    unittest.main()
