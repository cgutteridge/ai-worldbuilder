"""Unit tests for scripts/ground_layer.py helpers (no Minecraft, no world writes)."""
import unittest
from unittest import mock
from collections import Counter

from block_store import block_id
import ground_layer as gl
import layer_common as lc
import ground_dressing as gd
import place_config


class TestGroundLayer(unittest.TestCase):
    """Naming, air rules and cell containment."""

    def test_plan_name_negative_tz(self):
        """Negative tz encodes as m prefix, matching cell_marker naming."""
        self.assertEqual(place_config.plan_name((48, -44), 'ground'), 'cell_48_m44_ground')

    def test_plan_name_positive_tz(self):
        """Non-negative tz stays numeric."""
        self.assertEqual(place_config.plan_name((48, 3), 'ground'), 'cell_48_3_ground')

    def test_flowers_and_stems_are_air(self):
        """ADR 010: flowers and grass stems count as air for the ground step."""
        self.assertTrue(lc.is_air('minecraft:short_grass'))
        self.assertTrue(lc.is_air('minecraft:poppy[half=lower]'))
        self.assertFalse(lc.is_air('minecraft:grass_block'))

    def test_block_id_strips_state(self):
        """World block states compare against plan ids without properties."""
        self.assertEqual(block_id('minecraft:oak_log[axis=y]', policy='read'), 'minecraft:oak_log')

    def test_cell_contains_edges(self):
        """Cell 48,-44 includes its first and last column and excludes the next."""
        self.assertTrue(lc.cell_contains((48, -44), 6144, -5632))
        self.assertTrue(lc.cell_contains((48, -44), 6271, -5505))
        self.assertFalse(lc.cell_contains((48, -44), 6272, -5505))


class TestShadesGrass(unittest.TestCase):
    """#242: grass planned under an opaque trunk decays to dirt and fails readback."""

    def test_opaque_blocks_shade_grass(self):
        for b in ('minecraft:oak_log[axis=y]', 'minecraft:stone', 'minecraft:oak_planks'):
            self.assertTrue(lc.shades_grass(b), b)

    def test_clear_blocks_do_not(self):
        for b in (None, 'minecraft:air', 'minecraft:oak_leaves[distance=1]', 'minecraft:short_grass',
                  'minecraft:poppy', 'minecraft:glass', 'minecraft:oak_fence'):
            self.assertFalse(lc.shades_grass(b), b)


class TestGroundSources(unittest.TestCase):
    """Evidence rules: widths from tags, colour classes, speckle filter."""

    def test_road_width_from_lanes_and_cycle_lanes(self):
        import ground_sources as gs
        self.assertEqual(gs.road_width({'highway': 'unclassified', 'lanes': '2'}), 6.0)
        self.assertEqual(gs.road_width({'highway': 'unclassified', 'lanes': '2', 'cycleway:both': 'lane',
                                        'cycleway:width': '1.25'}), 8.5)
        self.assertEqual(gs.road_width({'highway': 'service', 'service': 'driveway'}), 3.0)
        self.assertEqual(gs.road_width({'highway': 'service', 'width': '4.5 m'}), 4.5)

    def test_aerial_classes(self):
        import ground_sources as gs
        self.assertEqual(gs.aerial_class((0.64, 0.60, 0.54)), 'lawn')      # khaki, sun-bleached grass
        self.assertEqual(gs.aerial_class((0.84, 0.76, 0.69)), 'brick')     # pink-orange block paving
        self.assertEqual(gs.aerial_class((0.85, 0.85, 0.85)), 'light')     # neutral paving
        self.assertEqual(gs.aerial_class((0.44, 0.39, 0.27)), 'shade')     # dark, saturated: canopy

    def test_majority_removes_a_speck(self):
        import ground_sources as gs
        grid = {(x, z): 'lawn' for x in range(5) for z in range(5)}
        grid[(2, 2)] = 'brick'
        self.assertEqual(gs.majority(grid, {(2, 2)})[(2, 2)], 'lawn')

    def test_poly_and_line_cells(self):
        import ground_sources as gs
        square = [[(0, 0), (4, 0), (4, 4), (0, 4)]]
        self.assertEqual(len(gs.poly_cells([square])), 16)
        self.assertIn((2, 0), gs.line_cells([(0.5, 0.5), (4.5, 0.5)], 0.6))


class TestAerialNoData(unittest.TestCase):
    """I-042/I-057: blank (black) mosaic pixels must not be read as dark paving."""

    def test_black_pixels_are_dropped_not_classed_dark(self):
        import tempfile
        from pathlib import Path
        import numpy as np
        from PIL import Image
        import ground_sources as gs
        im = np.full((40, 40, 3), 120, dtype=np.uint8)
        im[:, :20] = 0                                    # left half: no data
        with tempfile.TemporaryDirectory() as d:
            png = Path(d) / 'm.png'
            Image.fromarray(im).save(png)
            from unittest import mock
            import aerial_coverage as aerial
            source = aerial.Mosaic(png, 19, 0, 0)
            with mock.patch.object(aerial.Mosaic, 'pixels', lambda self, pts: {p: (p[0], 20) for p in pts}):
                out = aerial.samples([(10, 0), (30, 0)], [source], radius=2)
                with mock.patch.object(aerial, 'mosaics', return_value=[source]):
                    with self.assertRaisesRegex(aerial.CoverageError, 'aerial coverage'):
                        gs.aerial_rgb((0, 0), margin=0)
        self.assertNotIn((10, 0), out)
        self.assertIn((30, 0), out)


class TestNoSidewalkKerbs(unittest.TestCase):
    """#793: a road tagged as having no sidewalk gains no inferred kerb on that side or way."""

    CELL = (48, -44)
    X0, Z0 = 6144, -5632
    NORTH, SOUTH = Z0 + 17, Z0 + 22        # edge columns of a 6-wide road along x

    def _way(self, tags, x_from=-10, x_to=70, z=20):
        return ({'highway': 'primary', 'lanes': '2', **tags}, 'line',
                [(self.X0 + x_from, self.Z0 + z), (self.X0 + x_to, self.Z0 + z)])

    def _classify(self, *feats):
        """Ground kinds for synthetic ways on unseen ground painted as lawn."""
        import ground_sources as gs
        vmap = gs.OSMGround(self.CELL, feats=list(feats))
        live = {(self.X0 + i, self.Z0 + j): (50, 'stone') for i in range(60) for j in range(40)}
        rgb = {(self.X0 + i, self.Z0 + j): (0.64, 0.60, 0.54) for i in range(-4, 64) for j in range(-4, 44)}
        return gl.classify(self.CELL, live, vmap, rgb)[0]

    def _kerbed(self, kind, z, x_from=5, x_to=55):
        """The one answer to "is this edge row a kerb" over a stretch of columns."""
        got = {kind[(self.X0 + i, z)] == 'kerb' for i in range(x_from, x_to)}
        self.assertEqual(len(got), 1, f'mixed row at z offset {z - self.Z0}')
        return got.pop()

    def test_ordinary_road_keeps_both_kerbs(self):
        for tags in ({}, {'sidewalk': 'both'}, {'sidewalk': 'separate'}, {'sidewalk': 'yes'}):
            kind = self._classify(self._way(tags))
            self.assertEqual((self._kerbed(kind, self.NORTH), self._kerbed(kind, self.SOUTH)), (True, True), tags)

    def test_no_sidewalk_on_either_side_gains_no_kerb(self):
        for tags in ({'sidewalk': 'no'}, {'sidewalk': 'none'}, {'sidewalk:both': 'no'},
                     {'sidewalk:left': 'no', 'sidewalk:right': 'no'}):
            self.assertNotIn('kerb', self._classify(self._way(tags)).values(), tags)

    def test_one_sided_tags_follow_the_way_direction(self):
        """Left of an eastbound way is north (smaller z); reversing the way swaps the sides."""
        for tags in ({'sidewalk:left': 'no'}, {'sidewalk': 'right'}):
            east = self._classify(self._way(tags))
            self.assertEqual((self._kerbed(east, self.NORTH), self._kerbed(east, self.SOUTH)), (False, True), tags)
            west = self._classify(self._way(tags, x_from=70, x_to=-10))
            self.assertEqual((self._kerbed(west, self.NORTH), self._kerbed(west, self.SOUTH)), (True, False), tags)
        kind = self._classify(self._way({'sidewalk': 'no', 'sidewalk:right': 'yes'}))
        self.assertEqual((self._kerbed(kind, self.NORTH), self._kerbed(kind, self.SOUTH)), (False, True))

    def test_the_joint_with_an_ordinary_stretch_is_split_at_the_shared_node(self):
        """Neither way's rounded end changes the kerbs beside the other."""
        kind = self._classify(self._way({}, x_to=30), self._way({'sidewalk': 'no'}, x_from=30))
        for z in (self.NORTH, self.SOUTH):
            self.assertTrue(self._kerbed(kind, z, 5, 30))
            self.assertFalse(self._kerbed(kind, z, 30, 55))

    def test_an_ordinary_side_road_keeps_its_own_kerbs(self):
        side = ({'highway': 'residential', 'lanes': '2'}, 'line',
                [(self.X0 + 30, self.Z0 + 20), (self.X0 + 30, self.Z0 + 50)])
        kind = self._classify(self._way({'sidewalk': 'no'}), side)
        self.assertEqual({kind[(self.X0 + i, self.Z0 + 30)] for i in (27, 32)}, {'kerb'})
        self.assertFalse(self._kerbed(kind, self.NORTH))       # its overrun does not kerb the far side
        self.assertFalse(self._kerbed(kind, self.SOUTH, 5, 25))

    def test_mapped_footway_beside_the_road_remains(self):
        footway = ({'highway': 'footway', 'surface': 'paving_stones'}, 'line',
                   [(self.X0 - 10, self.Z0 + 25), (self.X0 + 70, self.Z0 + 25)])
        kind = self._classify(self._way({'sidewalk': 'no'}), footway)
        self.assertNotIn('kerb', kind.values())
        self.assertEqual({kind[(self.X0 + i, self.Z0 + 24)] for i in range(5, 55)}, {'paving'})


class TestGroundDecisions(unittest.TestCase):
    """Classification and levelling on small synthetic evidence."""

    class Osm:
        def __init__(self, kind=None, pri=None, road=(), marks=()):
            self.kind, self.pri, self.road, self.marks = kind or {}, pri or {}, set(road), set(marks)
            self.feat = {}
            self.hedge = self.wall = self.fence = set()

    def test_osm_surface_beats_aerial_and_shade_takes_neighbours(self):
        cell = (48, -44)
        x0, z0 = 6144, -5632
        live = {(x0 + i, z0 + j): (50, 'stone') for i in range(6) for j in range(6)}
        osm = self.Osm({(x0, z0): 'tarmac'}, {(x0, z0): 90})
        lawn, shade = (0.64, 0.60, 0.54), (0.44, 0.39, 0.27)
        rgb = {(x0 + i, z0 + j): lawn for i in range(-4, 9) for j in range(-4, 4)}
        rgb[(x0 + 2, z0 + 2)] = shade
        kind, _ = gl.classify(cell, live, osm, rgb)
        self.assertEqual(kind[(x0, z0)], 'tarmac')
        self.assertEqual(kind[(x0 + 1, z0)], 'grass')
        self.assertEqual(kind[(x0 + 2, z0 + 2)], 'grass')                      # shade takes the lawn around it

    def test_bluish_green_mosaic_colour_is_shade_not_paving(self):
        """#728: shaded greenery takes the ground seen around it, however weakly it is coloured."""
        import ground_sources as gs
        cell, x0, z0 = (48, -44), 6144, -5632
        live = {(x0 + i, z0 + j): (50, 'stone') for i in range(12) for j in range(12)}
        greenery = {(x0 + i, z0 + j) for i in range(3, 9) for j in range(3, 9)}
        lawn = (0.64, 0.60, 0.54)

        def classify(colour):
            rgb = {(x0 + i, z0 + j): lawn for i in range(-4, 16) for j in range(-4, 16)}
            rgb.update({q: colour for q in greenery})
            kind, _ = gl.classify(cell, live, self.Osm(), rgb)
            return kind[(x0 + 5, z0 + 5)]
        for colour in ((0.44, 0.50, 0.48), (0.52, 0.58, 0.57), (0.50, 0.51, 0.51)):     # dark, light, near neutral
            self.assertIn(gs.aerial_class(colour), ('light', 'dark'))                  # other layers: unchanged
            self.assertEqual(classify(colour), 'grass', colour)
            self.assertEqual(classify(gs.RegRGB(colour)), 'paving', colour)            # registered aerial: as before
        self.assertEqual(classify((0.44, 0.46, 0.50)), 'paving')                       # blue-grey, hue 220

    def test_only_a_mapped_way_is_carried_across_shade(self):
        """#728: facing ends of aerial-only paving are not bridged; the same ends on a mapped way are."""
        cell, x0, z0 = (48, -44), 6144, -5632
        live = {(x0 + i, z0 + j): (50, 'stone') for i in range(25) for j in range(15)}
        ends = {(x0 + i, z0 + j) for i in list(range(-4, 8)) + list(range(17, 29)) for j in (6, 7, 8)}
        rgb = {(x0 + i, z0 + j): (0.64, 0.60, 0.54) for i in range(-4, 29) for j in range(-4, 19)}
        rgb.update({(x0 + i, z0 + j): (0.44, 0.39, 0.27) for i in range(8, 17) for j in range(-4, 19)})
        rgb.update({q: (0.85, 0.85, 0.85) for q in ends})
        kind, how = gl.classify(cell, live, self.Osm(), rgb)
        self.assertEqual(kind[(x0 + 4, z0 + 7)], 'paving')                             # the seen paving stays
        self.assertEqual(kind[(x0 + 12, z0 + 7)], 'grass')
        self.assertEqual(how['path carried across shade'], 0)
        way = self.Osm({q: 'paving' for q in ends}, {q: 60 for q in ends})
        kind, how = gl.classify(cell, live, way, rgb)
        self.assertEqual(kind[(x0 + 12, z0 + 7)], 'paving')
        self.assertGreater(how['path carried across shade'], 0)

    def test_shade_beside_a_road_does_not_widen_the_carriageway(self):
        """#679: guessed columns off the mapped width take pavement, then lawn, never the road's tarmac."""
        cell = (48, -44)
        x0, z0 = 6144, -5632
        road = {(x0 + i, z0 + j) for i in range(20) for j in range(6)}
        osm = self.Osm({q: 'tarmac' for q in road}, {q: 90 for q in road}, road=road)
        live = {(x0 + i, z0 + j): (50, 'stone') for i in range(20) for j in range(12)}
        rgb = {q: (0.44, 0.39, 0.27) for q in live}                # shade everywhere
        kind, _ = gl.classify(cell, live, osm, rgb)
        self.assertEqual({q for q, k in kind.items() if k in ('tarmac', 'mark', 'kerb')}, road)
        self.assertEqual({kind[(x0 + i, z0 + j)] for i in range(20) for j in (6, 7, 8)}, {'paving'})
        self.assertEqual({kind[(x0 + i, z0 + j)] for i in range(20) for j in (9, 10, 11)}, {'grass'})

    def test_shade_beside_a_drive_still_takes_tarmac(self):
        """Tarmac from a mapped surface that is not a public road spreads under shade as before."""
        cell = (48, -44)
        x0, z0 = 6144, -5632
        drive = {(x0 + i, z0) for i in range(20)}
        osm = self.Osm({q: 'tarmac' for q in drive}, {q: 70 for q in drive})
        live = {(x0 + i, z0 + j): (50, 'stone') for i in range(20) for j in range(3)}
        kind, _ = gl.classify(cell, live, osm, {q: (0.44, 0.39, 0.27) for q in live})
        self.assertEqual(set(kind.values()), {'tarmac'})

    def _footway(self, surface='tarmac', pri=60):
        """A 2-wide mapped path along x at z0+5..6 in a 20x20 patch that is otherwise unseen (shade)."""
        x0, z0 = 6144, -5632
        way = {(x0 + i, z0 + j) for i in range(20) for j in (5, 6)}
        osm = self.Osm({q: surface for q in way}, {q: pri for q in way})
        live = {(x0 + i, z0 + j): (50, 'stone') for i in range(20) for j in range(18)}     # all within FILL_REACH
        return (48, -44), osm, live, {q: (0.44, 0.39, 0.27) for q in live}, way

    def test_shade_beside_a_mapped_path_does_not_take_its_surface(self):
        """#729: a path's tarmac, gravel or dirt stays in its mapped width; unseen ground beside it is not paved."""
        for surface in ('tarmac', 'gravel', 'dirt'):
            cell, osm, live, rgb, way = self._footway(surface)
            kind, _ = gl.classify(cell, live, osm, rgb)
            self.assertEqual({q for q, k in kind.items() if k == surface}, way, surface)
            self.assertEqual({kind[q] for q in live if q not in way}, {'grass'}, surface)

    def test_shade_beside_a_drive_of_the_same_surfaces_is_unchanged(self):
        cell, osm, live, rgb, _way = self._footway('tarmac', pri=70)
        self.assertEqual(set(gl.classify(cell, live, osm, rgb)[0].values()), {'tarmac'})

    def test_shade_beside_a_path_meeting_a_road_takes_the_road_pavement(self):
        cell, osm, live, rgb, way = self._footway()
        road = {(6144 + i, -5632 + j) for i in range(20) for j in (7, 8)}
        osm.kind.update({q: 'tarmac' for q in road})
        osm.pri.update({q: 90 for q in road})
        osm.road = road
        kind, _ = gl.classify(cell, live, osm, rgb)
        self.assertEqual({q for q, k in kind.items() if k in ('tarmac', 'mark', 'kerb')}, way | road)

    def test_shade_beside_an_observed_path_widening_does_not_spread_it(self):
        """#325 widening stays; the unseen ground beyond it takes no path surface (#729)."""
        cell, osm, live, rgb, way = self._footway()
        osm.feat = {q: 1 for q in way}
        x0, z0 = 6144, -5632
        band = {(x0 + i, z0 + j) for i in range(20) for j in range(3, 9)}
        rgb.update({q: (0.85, 0.85, 0.85) for q in band - way})
        with mock.patch.object(gl, 'majority', lambda aer, _cols: dict(aer)):
            kind, _ = gl.classify(cell, live, osm, rgb, path_widen={q: 3 for q in live})
        self.assertEqual({q for q, k in kind.items() if k == 'tarmac'}, band)
        self.assertEqual({kind[q] for q in live if q not in band}, {'grass'})

    def test_shade_beside_a_path_on_hardstanding_is_paved(self):
        """#727 kept: where the path's surface is all that is seen, a yard column gets the yard's paving."""
        cell, osm, live, rgb, way = self._footway()
        kind, _ = gl.classify(cell, live, osm, rgb, hardstanding={q: 'paving' for q in live})
        self.assertEqual({q for q, k in kind.items() if k == 'tarmac'}, way)
        self.assertEqual({kind[q] for q in live if q not in way}, {'paving'})

    def test_private_frontage_keeps_guessed_lawn_unpaved(self):
        """Guessed lawn between a road and a house is paving, unless it is a house's private frontage (#240)."""
        cell = (48, -44)
        x0, z0 = 6144, -5632
        road = {(x0 + i, z0): 'tarmac' for i in range(6)}
        osm = self.Osm(dict(road), {q: 90 for q in road}, road=road)
        fp = {(x0 + i, z0 + 5) for i in range(6)}
        garden = [(x0 + i, z0 + j) for i in range(6) for j in (2, 3)]
        live = {q: (50, 'stone') for q in garden}
        shade = (0.44, 0.39, 0.27)
        rgb = {q: shade for q in garden}
        plain, _ = gl.classify(cell, live, osm, rgb, fp)
        self.assertTrue(all(plain[q] == 'paving' for q in garden))
        kept, how = gl.classify(cell, live, osm, rgb, fp, set(garden))
        self.assertTrue(all(kept[q] == 'grass' for q in garden))
        self.assertEqual(how['guessed lawn kept: private residential frontage'], len(garden))

    def test_guessed_out_contains_only_final_guessed_grass(self):
        cell, osm, fp, garden, live, rgb = self._strip()
        observed = {(6155 + x, -5620 + z) for x in range(6) for z in range(4)}
        mapped = {(6165 + x, -5620 + z) for x in range(6) for z in range(4)}
        live.update({q: (50, 'stone') for q in observed | mapped})
        rgb.update({q: (0.64, 0.60, 0.54) for q in observed})
        osm.kind.update({q: 'grass' for q in mapped})
        osm.pri.update({q: 10 for q in mapped})
        route = set()
        guessed = set()
        kinds, how = gl.classify(cell, live, osm, rgb, fp, set(garden), route, guessed_out=guessed)
        self.assertEqual(guessed, {q for q in garden if kinds[q] == 'grass'})
        self.assertTrue(guessed)
        self.assertTrue(guessed.isdisjoint(route | observed | mapped))
        self.assertEqual((kinds, how), gl.classify(cell, live, osm, rgb, fp, set(garden), route))

        guessed = set()
        kinds, _ = gl.classify(cell, live, osm, rgb, fp, guessed_out=guessed)
        self.assertTrue(guessed.isdisjoint(garden))     # converted to paving by the road/house rule

    def test_guessed_out_preserves_mapped_grass_soft_grass_survivors(self):
        lawn = {(x, z) for x in range(2, 20) for z in range(2, 12)}
        osm = self.Osm({q: 'grass' for q in lawn}, {q: 10 for q in lawn})
        live = {q: (50, 'grass_block') for q in lawn}
        rgb = {q: (.84, .76, .69) for q in lawn}
        guessed = set()
        kinds, how = gl.classify((0, 0), live, osm, rgb, guessed_out=guessed)
        self.assertEqual(how['aerial brick away from paths -> lawn'], len(lawn))
        self.assertEqual(guessed, lawn)
        self.assertTrue(all(kinds[q] == 'grass' for q in guessed))

    def _strip(self):
        cell = (48, -44)
        x0, z0 = 6144, -5632
        road = {(x0 + i, z0): 'tarmac' for i in range(6)}
        osm = self.Osm(dict(road), {q: 90 for q in road}, road=road)
        fp = {(x0 + i, z0 + 5) for i in range(6)}
        garden = [(x0 + i, z0 + j) for i in range(6) for j in (2, 3)]
        live = {q: (50, 'stone') for q in garden}
        rgb = {q: (0.44, 0.39, 0.27) for q in garden}              # shade: lawn guessed, not seen
        return cell, osm, fp, garden, live, rgb

    def test_keep_class_frontage_never_becomes_paving_but_paving_class_does(self):
        """Behaviour change (#254, owner-confirmed): guessed lawn stays lawn in park, rural and natural land."""
        import garden_sources as gs
        cell, osm, fp, garden, live, rgb = self._strip()

        def front(cls):
            return {'eligible': cls in ('park', 'commercial'), 'private_surface': 'keep' if cls != 'commercial' else 'paving',
                    'extent': garden, 'surface_keep': garden if cls in ('rural', 'natural') else []}
        for cls in ('park', 'rural', 'natural'):
            kept = gs.private_frontage_columns([front(cls)])
            kind, _ = gl.classify(cell, live, osm, rgb, fp, kept)
            self.assertTrue(all(kind[q] == 'grass' for q in garden), cls)
        kind, _ = gl.classify(cell, live, osm, rgb, fp, gs.private_frontage_columns([front('commercial')]))
        self.assertTrue(all(kind[q] == 'paving' for q in garden))

    def _paving_field(self, mapped=(), wood=()):
        """A 12x12 patch the aerial reads as neutral paving (worn grass and shade), with optional mapped ways and wood."""
        cell, x0, z0 = (48, -44), 6144, -5632
        cols = [(x0 + i, z0 + j) for i in range(12) for j in range(12)]
        kind, pri = {}, {}
        for q in mapped:
            kind[q], pri[q] = 'paving', 60
        for q in wood:
            kind[q], pri[q] = 'grass', 20
        osm = self.Osm(kind, pri)
        live = {q: (50, 'stone') for q in cols}
        rgb = {(x0 + i, z0 + j): (0.85, 0.85, 0.85) for i in range(-4, 16) for j in range(-4, 16)}
        return cell, osm, live, rgb, cols

    def test_unmapped_paving_takes_the_class_kind_off_mapped_ways(self):
        """Aerial paving off a mapped way is dirt in a park and grass on rural land; residential keeps paving (#316)."""
        cell, osm, live, rgb, cols = self._paving_field()
        for cls, want in (('park', 'dirt'), ('rural', 'grass'), ('natural', 'grass')):
            kind, how = gl.classify(cell, live, osm, rgb, unmapped_paving={q: want for q in cols})
            self.assertEqual({kind[q] for q in cols}, {want}, cls)
            self.assertEqual(how['aerial paving'], 0, cls)
            self.assertEqual(how[f'aerial paving off a mapped way -> {want}'], len(cols), cls)
        for mapping in (None, {}):                                # residential: no setting, no change
            kind, how = gl.classify(cell, live, osm, rgb, unmapped_paving=mapping)
            self.assertEqual({kind[q] for q in cols}, {'paving'})
            self.assertEqual(how['aerial paving'], len(cols))
        self.assertEqual(gl.classify(cell, live, osm, rgb), gl.classify(cell, live, osm, rgb, unmapped_paving={}))

    def test_unmapped_paving_leaves_mapped_ways_and_unlisted_columns(self):
        x0, z0 = 6144, -5632
        way = [(x0 + i, z0 + 5) for i in range(12)]
        cell, osm, live, rgb, cols = self._paving_field(mapped=way)
        residential = {(x0 + i, z0 + j) for i in range(4) for j in range(12)} - set(way)
        mapping = {q: 'dirt' for q in cols if q not in residential}
        kind, how = gl.classify(cell, live, osm, rgb, unmapped_paving=mapping)
        self.assertTrue(all(kind[q] == 'paving' for q in way))     # a mapped way keeps its surface
        self.assertTrue(all(kind[q] == 'paving' for q in residential))
        self.assertTrue(all(kind[q] == 'dirt' for q in cols if q in mapping and q not in way))

    def test_unmapped_paving_inside_wood_is_grass_even_in_a_dirt_class(self):
        x0, z0 = 6144, -5632
        wood = [(x0 + i, z0 + j) for i in range(12) for j in range(6)]
        cell, osm, live, rgb, cols = self._paving_field(wood=wood)
        kind, how = gl.classify(cell, live, osm, rgb, unmapped_paving={q: 'dirt' for q in cols})
        self.assertTrue(all(kind[q] == 'grass' for q in wood))
        self.assertTrue(all(kind[q] == 'dirt' for q in cols if q not in set(wood)))
        self.assertEqual(how['aerial paving in mapped wood -> grass'], len(wood))

    def _riverside_path(self):
        """Riverside path fixture (#325): a mapped asphalt path 2 wide along z0+5..6, an aerial paving band 6 wide
        (z0+3..8, the width the aerial shows) between lawn, and a worn paving-coloured strip far from the path (z0 and north)."""
        x0, z0 = 6144, -5632
        way = [(x0 + i, z0 + j) for i in range(12) for j in (5, 6)]
        cell, osm, live, rgb, cols = self._paving_field(mapped=way)
        for q in way:
            osm.kind[q], osm.feat[q] = 'tarmac', 1
        band = {(x0 + i, z0 + j) for i in range(-4, 16) for j in range(3, 9)}
        worn = {q for q in rgb if q[1] <= z0}
        rgb = {q: (0.85, 0.85, 0.85) if q in band | worn else (0.64, 0.60, 0.54) for q in rgb}
        return cell, osm, live, rgb, cols, way, band

    def test_path_widen_takes_the_path_surface_beside_a_mapped_path(self):
        """A park path reads as one path of the aerial width, not asphalt in a coarse-dirt band (#325)."""
        cell, osm, live, rgb, cols, way, band = self._riverside_path()
        wide = {q: 3 for q in cols}
        dirt = {q: 'dirt' for q in cols}
        kind, how = gl.classify(cell, live, osm, rgb, unmapped_paving=dirt, path_widen=wide)
        inside = band & set(cols)
        self.assertTrue(all(kind[q] == 'tarmac' for q in inside), {kind[q] for q in inside})
        self.assertEqual(how['aerial paving beside a mapped path -> the path surface'], len(inside) - len(way))
        self.assertTrue(all(kind[q] == 'dirt' for q in cols if q[1] <= -5632))  # worn ground beyond the reach
        self.assertTrue(all(kind[q] == 'grass' for q in cols if q[1] in (-5632 + 1, -5632 + 9)))   # lawn is untouched
        before, _ = gl.classify(cell, live, osm, rgb, unmapped_paving=dirt)         # without the key: the bug
        self.assertEqual({before[q] for q in inside if q not in way}, {'dirt'})

    def test_path_widen_stops_at_its_reach_and_takes_the_nearest_path(self):
        cell, osm, live, rgb, cols, way, band = self._riverside_path()
        x0, z0 = 6144, -5632
        kind, _ = gl.classify(cell, live, osm, rgb, unmapped_paving={q: 'dirt' for q in cols},
                              path_widen={q: 1 for q in cols})
        self.assertEqual([kind[(x0 + 4, z0 + j)] for j in range(3, 9)],
                         ['dirt', 'tarmac', 'tarmac', 'tarmac', 'tarmac', 'dirt'])    # one block off the way, not two
        self.assertEqual(gl.nearest_path_kind((x0, z0 + 4), 3, {(x0, z0 + 5): 'gravel', (x0, z0 + 6): 'tarmac'}), 'gravel')
        self.assertIsNone(gl.nearest_path_kind((x0, z0), 3, {(x0, z0 + 5): 'gravel'}))

    def test_path_widen_unlisted_columns_and_roads_are_unchanged(self):
        cell, osm, live, rgb, cols, way, band = self._riverside_path()
        base = gl.classify(cell, live, osm, rgb)
        for mapping in (None, {}):
            self.assertEqual(gl.classify(cell, live, osm, rgb, path_widen=mapping), base)
        x0, z0 = 6144, -5632
        listed = {q: 3 for q in cols if q[0] >= x0 + 6}                                # residential west half: not listed
        kind, _ = gl.classify(cell, live, osm, rgb, path_widen=listed)
        inside = band & set(cols)
        self.assertTrue(all(kind[q] == 'paving' for q in inside if q[0] < x0 + 6 and q not in way))
        self.assertTrue(all(kind[q] == 'tarmac' for q in inside if q[0] >= x0 + 6))
        for q in way:                                                                   # a mapped road is not a path to widen
            osm.pri[q] = 90
        kind, how = gl.classify(cell, live, osm, rgb, path_widen={q: 3 for q in cols})
        self.assertEqual(how['aerial paving beside a mapped path -> the path surface'], 0)

    def test_path_widen_columns_follow_the_land_use_class(self):
        from unittest import mock
        classes = {(0, 0): ('park', 'w1', 'use'), (1, 0): ('rural', 'w2', 'use'), (2, 0): ('residential', 'w4', 'use')}
        with mock.patch('coverage.area_classes', return_value=classes):
            self.assertEqual(gl.path_widen_columns((0, 0), object()), {(0, 0): 3})
        self.assertEqual(gl.path_widen_columns((0, 0), object(), classes), {(0, 0): 3})

    def test_unmapped_paving_columns_follow_the_land_use_class(self):
        from unittest import mock
        classes = {(0, 0): ('park', 'w1', 'use'), (1, 0): ('rural', 'w2', 'use'), (2, 0): ('natural', 'w3', 'cover'),
                   (3, 0): ('residential', 'w4', 'use'), (4, 0): ('commercial', 'w5', 'use')}
        with mock.patch('coverage.area_classes', return_value=classes):
            got = gl.unmapped_paving_columns((0, 0), object())
        self.assertEqual(got, {(0, 0): 'dirt', (1, 0): 'grass', (2, 0): 'grass'})

    BRICK, SHADE, LAWN = (0.84, 0.76, 0.69), (0.44, 0.39, 0.27), (0.64, 0.60, 0.54)

    def _yard(self, rgb, size=12):
        """A square open patch of one aerial colour with no mapped way, and the hardstanding mapping over it."""
        cell, x0, z0 = (48, -44), 6144, -5632
        live = {(x0 + i, z0 + j): (50, 'stone') for i in range(size) for j in range(size)}
        aerial = {(x0 + i, z0 + j): rgb for i in range(-4, size + 4) for j in range(-4, size + 4)}
        return cell, self.Osm(), live, aerial, {q: 'paving' for q in live}

    def test_hardstanding_paves_brick_colour_and_unseen_ground_away_from_ways(self):
        """Industrial and commercial ground is paved unless lawn is seen (#727); elsewhere it stays guessed lawn."""
        for rgb, how_key in ((self.BRICK, 'aerial brick away from paths on hardstanding -> paving'),
                             (self.SHADE, 'unseen ground on hardstanding -> paving')):      # nothing seen at all
            cell, osm, live, aerial, yard = self._yard(rgb)
            guessed = set()
            kind, how = gl.classify(cell, live, osm, aerial, hardstanding=yard, guessed_out=guessed)
            self.assertEqual(set(kind.values()), {'paving'})
            self.assertEqual(how[how_key], len(live))
            self.assertEqual(guessed, set())                                              # no planting on a yard
            for mapping in (None, {}):                                                   # unknown land use
                self.assertEqual(set(gl.classify(cell, live, osm, aerial, hardstanding=mapping)[0].values()), {'grass'})

    def test_hardstanding_paves_shade_whose_surroundings_are_brick(self):
        """Unseen ground beside brick colour away from ways takes paving, not brick."""
        cell, osm, live, aerial, yard = self._yard(self.BRICK)
        x0, z0 = 6144, -5632
        shaded = {(x0 + i, z0 + j) for i in range(4, 8) for j in range(4, 8)}
        aerial.update({q: self.SHADE for q in shaded})
        block = {(x0 + i, z0 + j) for i in range(2, 10) for j in range(2, 10)}   # brick colour two deep around it
        kind, how = gl.classify(cell, live, osm, aerial, hardstanding={q: 'paving' for q in block})
        self.assertEqual({kind[q] for q in block}, {'paving'})
        self.assertEqual({kind[q] for q in live if q not in block}, {'grass'})
        self.assertGreater(how['unseen ground on hardstanding -> paving'], 0)

    def test_hardstanding_leaves_seen_and_mapped_lawn_and_private_frontage(self):
        cell, osm, live, aerial, yard = self._yard(self.LAWN)
        x0, z0 = 6144, -5632
        shaded = {(x0 + i, z0 + j) for i in range(4, 8) for j in range(4, 8)}
        aerial.update({q: self.SHADE for q in shaded})           # shade takes the seen lawn around it
        kind, _ = gl.classify(cell, live, osm, aerial, hardstanding=yard)
        self.assertEqual(set(kind.values()), {'grass'})
        for rgb in (self.BRICK, self.SHADE):
            cell, osm, live, aerial, yard = self._yard(rgb)
            osm.kind, osm.pri = {q: 'grass' for q in live}, {q: 10 for q in live}
            self.assertEqual(set(gl.classify(cell, live, osm, aerial, hardstanding=yard)[0].values()), {'grass'})
            cell, osm, live, aerial, yard = self._yard(rgb)
            kind, _ = gl.classify(cell, live, osm, aerial, private_frontage=set(live), hardstanding=yard)
            self.assertEqual(set(kind.values()), {'grass'})

    def test_hardstanding_keeps_brick_beside_a_mapped_way(self):
        cell, osm, live, aerial, yard = self._yard(self.BRICK)
        way = {(6144 + i, -5632) for i in range(12)}
        osm.kind, osm.pri = {q: 'paving' for q in way}, {q: 60 for q in way}
        kind, _ = gl.classify(cell, live, osm, aerial, hardstanding=yard)
        self.assertEqual(kind[(6148, -5630)], 'brick')           # within reach of the way: brick as before
        self.assertEqual(kind[(6148, -5622)], 'paving')          # beyond it: yard

    def test_hardstanding_entrance_route_survives_denoising(self):
        """A one-wide route on a yard among seen lawn is still a path, as where the guess was lawn."""
        cell, osm, live, aerial, _ = self._yard(self.LAWN)
        route = {(6148, -5632 + j) for j in range(3, 8)}
        aerial.update({q: self.BRICK for q in route})
        with mock.patch.object(gl, 'majority', lambda aer, _cols: dict(aer)):   # keep the one-wide colour
            kind, _ = gl.classify(cell, live, osm, aerial, frontage_route=route,
                                  hardstanding={q: 'paving' for q in live})
        self.assertEqual({kind[q] for q in route}, {'paving'})

    def test_hardstanding_columns_follow_the_land_use_class(self):
        classes = {(i, 0): (cls, f'w{i}', 'use') for i, cls in enumerate(
            ('industrial', 'commercial', 'residential', 'unknown', 'transport', 'park'))}
        with mock.patch('coverage.area_classes', return_value=classes):
            got = gl.hardstanding_columns((0, 0), object())
        self.assertEqual(got, {(0, 0): 'paving', (1, 0): 'paving'})

    # sun-lit concrete (reads lawn, reads brick) against greener lawn, parched straw lawn and darker tan
    PALE_LAWN, PALE_BRICK = (0.84, 0.78, 0.70), BRICK
    GREEN, STRAW, DIM = (0.62, 0.66, 0.50), (0.66, 0.60, 0.50), (0.60, 0.55, 0.50)

    def test_pale_warm_ground_is_paved_only_where_the_signal_applies(self):
        """Hazy concrete on unclassed land is hard standing, not lawn or a shed-roof bed (#731)."""
        for rgb, read in ((self.PALE_LAWN, 'lawn'), (self.PALE_BRICK, 'brick')):
            cell, osm, live, aerial, _ = self._yard(rgb)
            self.assertEqual(gl.ground_class(rgb), read)
            guessed = set()
            kind, how = gl.classify(cell, live, osm, aerial, pale_ground=set(live), guessed_out=guessed)
            self.assertEqual(set(kind.values()), {'paving'})
            self.assertEqual(how[f'pale warm {read} on unclassed or hardstanding ground -> paving'], len(live))
            self.assertEqual(guessed, set())
            for absent in (None, set()):                                      # a named land-use class keeps lawn
                self.assertEqual(set(gl.classify(cell, live, osm, aerial, pale_ground=absent)[0].values()), {'grass'})

    def test_greener_parched_or_darker_lawn_is_not_paved(self):
        for rgb in (self.GREEN, self.STRAW, self.DIM):
            cell, osm, live, aerial, _ = self._yard(rgb)
            self.assertEqual(set(gl.classify(cell, live, osm, aerial, pale_ground=set(live))[0].values()), {'grass'})

    def test_pale_warm_leaves_mapped_lawn_private_frontage_and_brick_beside_a_way(self):
        cell, osm, live, aerial, _ = self._yard(self.PALE_LAWN)
        kind, _ = gl.classify(cell, live, osm, aerial, private_frontage=set(live), pale_ground=set(live))
        self.assertEqual(set(kind.values()), {'grass'})
        osm.kind, osm.pri = {q: 'grass' for q in live}, {q: 10 for q in live}
        self.assertEqual(set(gl.classify(cell, live, osm, aerial, pale_ground=set(live))[0].values()), {'grass'})
        cell, osm, live, aerial, _ = self._yard(self.PALE_BRICK)
        way = {(6144 + i, -5632) for i in range(12)}
        osm.kind, osm.pri = {q: 'paving' for q in way}, {q: 60 for q in way}
        kind, _ = gl.classify(cell, live, osm, aerial, pale_ground=set(live))
        self.assertEqual(kind[(6148, -5630)], 'brick')

    def test_pale_warm_needs_neighbours_and_ignores_registered_aerials(self):
        import ground_sources as gs
        block = {(x, z): self.GREEN for x in range(5) for z in range(5)}
        self.assertEqual(gs.pale_warm_columns({**block, (2, 2): self.PALE_LAWN}), set())
        pale = {q: self.PALE_LAWN for q in block}
        self.assertIn((2, 2), gs.pale_warm_columns(pale))
        self.assertEqual(gs.pale_warm_columns({q: gs.RegRGB(c) for q, c in pale.items()}), set())

    def test_pale_ground_columns_are_unclassed_or_hardstanding_land(self):
        names = ('industrial', 'commercial', 'unknown', 'residential', 'park', 'rural', 'natural', 'transport')
        classes = {(i, 0): (cls, f'w{i}', 'use') for i, cls in enumerate(names)}
        with mock.patch('coverage.area_classes', return_value=classes):
            got = gl.pale_ground_columns((0, 0), object())
        self.assertEqual({q for q in classes if q in got}, {(0, 0), (1, 0), (2, 0)})
        self.assertIn((0, 1), got)                                             # no land-use class at all
        self.assertEqual(gl.pale_ground_columns((0, 0), object(), classes), got)

    # tan concrete (reads brick, too dim for pale warm) and neutral paving around it
    TAN, NEUTRAL, BARE_HOW = (0.66, 0.56, 0.50), (0.60, 0.60, 0.60), \
        'aerial brick with no vegetation around on unclassed ground -> paving'

    def _tan_yard(self, size=12, veg=None):
        """A tan patch in neutral paving, the aerial reaching past the vegetation window; ``veg`` columns are green."""
        import ground_sources as gs
        cell, osm, live, _, _ = self._yard(self.TAN, size)
        reach = gs.BARE_REACH
        aerial = {(6144 + i, -5632 + j): self.NEUTRAL
                  for i in range(-reach, size + reach) for j in range(-reach, size + reach)}
        aerial.update({q: self.TAN for q in live})
        aerial.update({q: self.GREEN for q in veg or ()})
        return cell, osm, live, aerial

    def test_brick_colour_with_no_vegetation_around_is_a_yard_on_unclassed_ground(self):
        """Tan concrete off a mapped way has no hedge or tree near it; a lawn does (#758)."""
        cell, osm, live, aerial = self._tan_yard()
        self.assertEqual(gl.ground_class(self.TAN), 'brick')
        guessed = set()
        kind, how = gl.classify(cell, live, osm, aerial, pale_ground=set(live), guessed_out=guessed)
        self.assertEqual(set(kind.values()), {'paving'})
        self.assertEqual(how[self.BARE_HOW], len(live) - 4)        # the majority filter rounds the corners off
        self.assertEqual(guessed, set())
        self.assertEqual(set(gl.classify(cell, live, osm, aerial)[0].values()), {'grass'})        # named class
        kind, _ = gl.classify(cell, live, osm, aerial, pale_ground=set(live), private_frontage=set(live))
        self.assertEqual(set(kind.values()), {'grass'})
        osm.kind, osm.pri = {q: 'grass' for q in live}, {q: 10 for q in live}
        self.assertEqual(set(gl.classify(cell, live, osm, aerial, pale_ground=set(live))[0].values()), {'grass'})

    def test_brick_colour_beside_vegetation_or_without_paving_stays_lawn(self):
        garden = {(6144 + i, -5632 - j) for i in range(-4, 16) for j in range(2, 6)}     # a hedge beside the patch
        cell, osm, live, aerial = self._tan_yard(veg=garden)
        self.assertEqual(gl.classify(cell, live, osm, aerial, pale_ground=set(live))[1][self.BARE_HOW], 0)
        cell, osm, live, aerial = self._tan_yard()
        no_paving = {q: self.TAN for q in aerial}
        self.assertEqual(gl.classify(cell, live, osm, no_paving, pale_ground=set(live))[1][self.BARE_HOW], 0)

    def test_shaded_greenery_and_dark_water_are_not_paving(self):
        """A clearing or a shaded garden with bare earth is not a yard (#758)."""
        # weak bluish-green canopy, blue-green canopy, weak olive canopy, blue-grey and brown dark water
        dim = ((0.33, 0.374, 0.352), (0.308, 0.365, 0.377), (0.355, 0.366, 0.329), (0.32, 0.34, 0.38),
               (0.40, 0.38, 0.36))
        for around in dim:
            cell, osm, live, aerial = self._tan_yard()
            aerial.update({q: around for q in aerial if q not in live})
            kind, how = gl.classify(cell, live, osm, aerial, pale_ground=set(live))
            self.assertEqual(how[self.BARE_HOW], 0, around)
            self.assertEqual(kind[(6149, -5627)], 'grass', around)

    def test_shaded_greenery_counts_as_vegetation_beside_paving(self):
        for canopy in ((0.33, 0.374, 0.352), (0.308, 0.365, 0.377), (0.355, 0.366, 0.329)):
            hedge = {(6144 + i, -5632 - j) for i in range(-4, 16) for j in range(2, 6)}
            cell, osm, live, aerial = self._tan_yard()
            aerial.update({q: canopy for q in hedge})
            self.assertEqual(gl.classify(cell, live, osm, aerial, pale_ground=set(live))[1][self.BARE_HOW], 0, canopy)

    def test_bare_surround_thresholds(self):
        """One column each side of the vegetation hue and saturation, both shares and the sampled share."""
        import colorsys
        import ground_sources as gs
        def colour(hue, sat, value=0.7):
            return colorsys.hsv_to_rgb(hue / 360, sat, value)
        offsets = [(a, b) for a in range(-gs.BARE_REACH, gs.BARE_REACH + 1)
                   for b in range(-gs.BARE_REACH, gs.BARE_REACH + 1)]
        near = [q for q in offsets if max(map(abs, q)) <= gs.BARE_PAVING_REACH and q != (0, 0)]
        far = [q for q in offsets if max(map(abs, q)) > gs.BARE_PAVING_REACH]
        def counts(paving=100, green=0, leaf=colour(80, 0.3), seen=len(offsets)):
            rgb = {q: self.TAN for q in offsets}
            rgb.update({q: self.NEUTRAL for q in near[:paving]})
            rgb.update({q: leaf for q in far[:green]})
            for q in far[len(far) - (len(offsets) - seen):]:
                del rgb[q]
            return gs.bare_surround_columns(rgb, [(0, 0)]) == {(0, 0)}
        self.assertTrue(counts(paving=73))                           # 25% of 289 is 72.25
        self.assertFalse(counts(paving=72))
        self.assertTrue(counts(green=21))                            # 2% of 1089 is 21.78
        self.assertFalse(counts(green=22))
        self.assertTrue(counts(seen=981))                            # 90% of 1089 is 980.1
        self.assertFalse(counts(seen=980))
        for leaf, vegetation in ((colour(46, 0.3), True), (colour(44, 0.3), False), (colour(199, 0.3), True),
                                 (colour(201, 0.3), False), (colour(80, 0.14), True), (colour(80, 0.12), False)):
            self.assertEqual(counts(green=22, leaf=leaf), not vegetation, leaf)

    def test_surroundings_come_from_the_wider_aerial_and_must_be_seen(self):
        import ground_sources as gs
        cell, osm, live, aerial = self._tan_yard()
        near = {q: c for q, c in aerial.items() if 6140 <= q[0] < 6160 and -5636 <= q[1] < -5616}
        self.assertEqual(gl.classify(cell, live, osm, near, pale_ground=set(live))[1][self.BARE_HOW], 0)
        self.assertEqual(gl.classify(cell, live, osm, near, pale_ground=set(live), surround=aerial)[1][self.BARE_HOW],
                         len(live) - 4)
        registered = {q: gs.RegRGB(c) if q in live else c for q, c in aerial.items()}
        self.assertEqual(gs.bare_surround_columns(registered, live), set())

    def test_public_pavement_strip_paves_guessed_lawn(self):
        cell = (48, -44)
        x0, z0 = 6144, -5632
        road = {(x0 + i, z0): 'tarmac' for i in range(12)}
        osm = self.Osm(dict(road), {q: 90 for q in road}, road=road)
        fp = {(x0 + i, z0 + 5) for i in range(12)}
        strip = {(x0 + i, z0 + 2) for i in range(12)}
        private = {(x0 + i, z0 + 3) for i in range(12)}
        live = {q: (50, 'stone') for q in strip | private}
        rgb = {q: (0.44, 0.39, 0.27) for q in live}                # shade: lawn guessed, not seen
        kind, how = gl.classify(cell, live, osm, rgb, fp, frozenset(private), frozenset(), strip)
        self.assertTrue(all(kind[q] == 'paving' for q in strip))
        self.assertTrue(all(kind[q] == 'grass' for q in private))
        self.assertEqual(how['guessed lawn on public pavement strip -> paving'], 12)

    def test_forecourt_paving_reads_apart_from_public_pavement(self):
        kind = {(0, 0): 'paving', (1, 0): 'paving', (2, 0): 'grass', (3, 0): 'gravel', (4, 0): 'tarmac', (5, 0): 'brick'}
        how = gl.split_forecourt(kind, {(0, 0), (2, 0), (3, 0), (4, 0), (5, 0), (9, 9)}, fp={(5, 0)})
        self.assertEqual(kind, {(0, 0): 'forecourt', (1, 0): 'paving', (2, 0): 'grass', (3, 0): 'gravel',
                                (4, 0): 'tarmac', (5, 0): 'brick'})
        self.assertEqual(sum(how.values()), 1)
        self.assertNotEqual(gl.MATERIAL['forecourt'], gl.MATERIAL['paving'])
        self.assertEqual(lc.BLOCK_KIND[gl.MATERIAL['forecourt']], 'forecourt')
        self.assertIn('forecourt', gl.KIND_RGB)

    def test_entrance_route_paves_guessed_ground_but_keeps_seen_lawn(self):
        """The onward route paves guessed (shaded) ground only; observed lawn stays (#240)."""
        cell = (48, -44)
        x0, z0 = 6144, -5632
        osm = self.Osm({}, {})
        area = [(x0 + i, z0 + j) for i in range(8) for j in range(8)]
        live = {q: (50, 'stone') for q in area}
        shade, lawn = (0.44, 0.39, 0.27), (0.64, 0.60, 0.54)
        rgb = {(x0 + i, z0 + j): lawn for i in range(-4, 12) for j in range(-4, 12)}
        patch = [(x0 + i, z0 + j) for i in range(2, 7) for j in range(2, 7)]    # shaded: lawn guessed, not seen
        for q in patch:
            rgb[q] = shade
        shaded = [(x0 + 4, z0 + j) for j in range(2, 7)]
        route = set(shaded) | {(x0 + 6, z0 + 1)}                   # one route column is seen lawn
        guessed = set()
        kind, how = gl.classify(cell, live, osm, rgb, set(), frozenset(), route, guessed_out=guessed)
        self.assertEqual(how['guessed ground on entrance route -> paving'], 5)
        self.assertTrue(all(kind[q] == 'paving' for q in shaded))
        self.assertEqual(kind[(x0 + 6, z0 + 1)], 'grass')          # seen lawn kept
        self.assertTrue(guessed.isdisjoint(route))
        self.assertTrue(all(kind[q] == 'grass' for q in guessed))
        plain, _ = gl.classify(cell, live, osm, rgb, set())
        self.assertTrue(all(plain[q] == 'grass' for q in shaded))

    def test_registered_aerial_lawn_beats_mapped_plaza_but_mosaic_lawn_does_not(self):
        import ground_sources as gs
        cell = (47, -45)
        x0, z0 = 6130, -5740
        cols = [(x0 + i, z0 + j) for i in range(8) for j in range(8)]
        live = {q: (50, 'stone') for q in cols}
        osm = self.Osm({q: 'paving' for q in cols}, {q: gs.PRI['pedestrian'] for q in cols})
        sharp = {q: gs.RegRGB((0.35, 0.45, 0.35)) for q in cols}          # registered user aerial: green
        kind, how = gl.classify(cell, live, osm, sharp)
        self.assertTrue(all(kind[q] == 'grass' for q in cols))
        self.assertGreater(how['registered aerial lawn inside mapped plaza'], 0)
        blurry = {q: (0.64, 0.60, 0.54) for q in cols}                    # mosaic lawn colour: plaza stays paved
        kind, _ = gl.classify(cell, live, osm, blurry)
        self.assertTrue(all(kind[q] == 'paving' for q in cols))

    def test_mosaic_aerial_never_turns_a_mapped_surface_car_park_to_grass(self):
        """#338: aerial lawn, brick, shade and tinted paving inside a surface car park stay tarmac."""
        import ground_sources as gs
        cell = (47, -45)
        x0, z0 = 6130, -5740
        cols = [(x0 + i, z0 + j) for i in range(8) for j in range(8)]
        live = {q: (50, 'stone') for q in cols}
        osm = self.Osm({q: 'tarmac' for q in cols}, {q: gs.PRI['parking'] for q in cols})
        osm.soft = set(cols)
        for colour in ((0.64, 0.60, 0.54), (0.84, 0.76, 0.69), (0.44, 0.39, 0.27), (0.62, 0.60, 0.56)):
            kind, how = gl.classify(cell, live, osm, {q: colour for q in cols})
            self.assertTrue(all(kind[q] == 'tarmac' for q in cols), colour)
            self.assertEqual(how['vector map surface'], len(cols))
            self.assertEqual(how['aerial lawn inside mapped car park'], 0)

    def test_sharp_registered_aerial_lawn_still_shows_through_a_mapped_car_park(self):
        """Observed difference kept: a sharp registered aerial that shows lawn is grass (as in a plaza)."""
        import ground_sources as gs
        cell = (47, -45)
        x0, z0 = 6130, -5740
        cols = [(x0 + i, z0 + j) for i in range(8) for j in range(8)]
        live = {q: (50, 'stone') for q in cols}
        osm = self.Osm({q: 'tarmac' for q in cols}, {q: gs.PRI['parking'] for q in cols})
        osm.soft = set(cols)
        kind, how = gl.classify(cell, live, osm, {q: gs.RegRGB((0.35, 0.45, 0.35)) for q in cols})
        self.assertTrue(all(kind[q] == 'grass' for q in cols))
        self.assertEqual(how['aerial lawn inside mapped car park'], len(cols))
        aisle = {q: gs.PRI['service'] for q in cols}                      # a mapped aisle through it stays tarmac
        osm.pri = aisle
        kind, _ = gl.classify(cell, live, osm, {q: gs.RegRGB((0.35, 0.45, 0.35)) for q in cols})
        self.assertTrue(all(kind[q] == 'tarmac' for q in cols))

    def test_poly_cells_matches_the_per_column_reference(self):
        """The numpy even-odd fill must equal the old pure-Python scan, column for column."""
        import math
        import random
        import ground_sources as gs

        def reference(rings_list):
            out = set()
            for rings in rings_list:
                o = rings[0]
                for x in range(math.floor(min(p[0] for p in o)), math.ceil(max(p[0] for p in o)) + 1):
                    for z in range(math.floor(min(p[1] for p in o)), math.ceil(max(p[1] for p in o)) + 1):
                        c = (x + .5, z + .5)
                        if gs.inside(*c, o) and not any(gs.inside(*c, h) for h in rings[1:]):
                            out.add((x, z))
            return out

        rnd = random.Random(7)
        shapes = []
        for _ in range(40):
            cx, cz = rnd.uniform(-50, 50), rnd.uniform(-50, 50)
            n = rnd.randint(3, 12)
            ring = [(cx + rnd.uniform(3, 25) * math.cos(2 * math.pi * i / n),
                     cz + rnd.uniform(3, 25) * math.sin(2 * math.pi * i / n)) for i in range(n)]
            hole = [(cx + 1.5 * math.cos(2 * math.pi * i / 5), cz + 1.5 * math.sin(2 * math.pi * i / 5)) for i in range(5)]
            shapes.append([ring, hole] if rnd.random() < .4 else [ring])
        shapes.append([[(0, 0), (10, 0), (10, 0.5), (0, 0.5)]])                 # thin sliver, horizontal edges
        shapes.append([[(0.5, 0.5), (8.5, 0.5), (8.5, 8.5), (0.5, 8.5)]])       # edges exactly on column centres
        shapes.append([[(1, 1), (2, 2), (3, 3)]])                               # degenerate
        for s in shapes:
            self.assertEqual(gs.poly_cells([s]), reference([s]))
        self.assertEqual(gs.poly_cells(shapes), reference(shapes))

    def test_only_isolated_hard_spikes_are_levelled(self):
        live = {(x, z): (50, 'x') for x in range(5) for z in range(5)}
        live[(2, 2)] = (51, 'x')
        kind = {q: 'paving' for q in live}
        self.assertEqual(gl.level_spikes(live, kind, set())[(2, 2)], 50)
        kind[(2, 2)] = 'grass'
        self.assertEqual(gl.level_spikes(live, kind, set())[(2, 2)], 51)

    def test_ground_heights_raise_live_below_lidar(self):
        """#167: lidar base is HOW HIGH; a live dip below lidar rises to lidar.

        Wide wrong-baseline voids that neighbour-rim pits would leave low still
        rise. Footprint columns are not in ``live`` so stay untouched. Kind /
        paving hints are decided elsewhere and are not rewritten here.
        """
        from block_store import MemoryBlocks
        from site_kit import Plan, World

        # Live sits at 36–39 across a wide patch; lidar ground is 48 everywhere.
        live = {(x, z): (36 + (x % 4), 'grass_block') for x in range(0, 12) for z in range(0, 8)}
        lidar = {q: 48 for q in live}
        kind = {q: 'grass' for q in live}
        # Neighbour-rim pit fill would leave this wide depression at live height.
        self.assertGreater(gl._pit_chebyshev_radius(set(live)), gl.PIT_MAX_RADIUS)
        ys = gl.ground_heights(live, lidar)
        for q in live:
            self.assertEqual(ys[q], 48, q)
        self.assertEqual(ys.get('_from_lidar'), len(live))

        # MemoryBlocks: raise fill under the new lidar top; live-only paving
        # kind dict is unchanged; footprint columns (never in ``live``) stay absent.
        fp = {(-1, 0), (-2, 0)}  # excluded by free_columns; must not appear in ys
        blocks = {}
        for (x, z), (y, b) in live.items():
            blocks[(x, y, z)] = f'minecraft:{b}'
            for yy in range(y - 2, y):
                blocks[(x, yy, z)] = 'minecraft:dirt'
        world = World(store=MemoryBlocks(blocks, default='air'))
        plan = Plan('test_lidar_height')
        for (x, z), (old, _) in live.items():
            gy = ys[(x, z)]
            plan.set(x, gy, z, gl.MATERIAL[kind[(x, z)]])
            for y in range(old + 1, gy):
                if (world.block(x, y, z) or 'air').endswith('air'):
                    plan.set(x, y, z, gl.RAISE_FILL)
        self.assertEqual(plan.cells[(5, 48, 3)], 'minecraft:grass_block')
        self.assertEqual(plan.cells[(5, 40, 3)], 'minecraft:dirt')
        self.assertEqual(kind[(5, 3)], 'grass')
        for q in fp:
            self.assertNotIn(q, ys)

    def test_ground_heights_keep_lidar_depression(self):
        """#167: a real low in lidar stays low; live matching it is not raised to neighbours."""
        live = {(x, z): (40, 'grass_block') for x in range(6) for z in range(6)}
        lidar = {q: 40 for q in live}
        # Surrounding would-be rim at 48 is not in lidar_ys for these columns.
        ys = gl.ground_heights(live, lidar)
        for q in live:
            self.assertEqual(ys[q], 40, q)

    def test_ground_heights_fall_back_to_live_when_lidar_missing(self):
        """#167: missing lidar base (0 / absent) keeps the live surface Y."""
        live = {(0, 0): (42, 'grass_block'), (1, 0): (43, 'grass_block')}
        ys = gl.ground_heights(live, {(0, 0): 0})
        self.assertEqual(ys[(0, 0)], 42)
        self.assertEqual(ys[(1, 0)], 43)
        self.assertEqual(ys.get('_from_lidar'), 0)

    def test_lidar_base_map_reads_maps_across_columns(self):
        """#172: free columns prefer Maps.get(..., 'terrain'); fall back to 'base' (#167)."""
        fields = []

        class StubMaps:
            def get(self, x, z, field='h'):
                fields.append(field)
                if field == 'terrain':
                    raise KeyError('terrain')
                return 50 if x == 10 else 0

        got = lc.lidar_base_map([(10, 20), (11, 20)], StubMaps())
        self.assertEqual(got, {(10, 20): 50})
        self.assertEqual(fields, ['terrain', 'base', 'terrain', 'base'])

    def test_lidar_base_map_prefers_terrain_over_surface_base(self):
        """#172: car/planter surface above DTM must not raise free ground (I-026).

        Before/after on a cell after ground apply — count road/paving columns
        whose live Y is above the 8-neighbour median of the same kind (expect
        near 0)::

            python3 scripts/run_tests.py --only test_ground_layer
            # in-game / after apply, e.g. cell of I-026:
            # python3 -c "from lidar_heightmap import Maps; m=Maps(); ...
            #   sum(1 for ... if m.get(x,z,'base')>m.get(x,z,'terrain'))"
        """
        class StubMaps:
            def get(self, x, z, field='h'):
                # Surface (DSM top) is 45; bare terrain (DTM) is 40 — a parked car.
                if field == 'terrain':
                    return 40
                if field == 'base':
                    return 45
                raise KeyError(field)

        got = lc.lidar_base_map([(5, 5)], StubMaps())
        self.assertEqual(got, {(5, 5): 40})
        live = {(5, 5): (40, 'stone')}
        ys = gl.ground_heights(live, got)
        self.assertEqual(ys[(5, 5)], 40)
        self.assertEqual(ys.get('_from_lidar'), 1)

    def test_narrow_pit_is_raised_wide_depression_is_not(self):
        """#155: a 3-wide deep pit fills to the rim; a wide sunken area stays low."""
        from block_store import MemoryBlocks
        from site_kit import Plan, World

        # 20×12 patch of level ground at y=44; a 3-wide 8-deep pit; a 10-wide depression.
        live = {(x, z): (44, 'grass_block') for x in range(20) for z in range(12)}
        pit = {(x, z) for x in (5, 6, 7) for z in range(2, 10)}
        wide = {(x, z) for x in range(10, 20) for z in range(2, 10)}
        for q in pit:
            live[q] = (36, 'grass_block')
        for q in wide:
            live[q] = (36, 'grass_block')
        self.assertLessEqual(gl._pit_chebyshev_radius(pit), gl.PIT_MAX_RADIUS)
        self.assertGreater(gl._pit_chebyshev_radius(wide), gl.PIT_MAX_RADIUS)
        kind = {q: 'grass' for q in live}
        ys = gl.level_spikes(live, kind, set())
        ys = gl.level_pits(live, kind, set(), ys)
        for q in pit:
            self.assertEqual(ys[q], 44, q)
        for q in wide:
            self.assertEqual(ys[q], 36, q)

        # MemoryBlocks: raise fill under the new top for the narrow pit only.
        blocks = {}
        for (x, z), (y, b) in live.items():
            blocks[(x, y, z)] = b
            for yy in range(y - 2, y):
                blocks[(x, yy, z)] = 'dirt'
        world = World(store=MemoryBlocks(blocks, default='air'))
        plan = Plan('test_pit')
        for (x, z), (old, _) in live.items():
            gy = ys[(x, z)]
            plan.set(x, gy, z, 'grass_block')
            for y in range(old + 1, gy):
                plan.set(x, y, z, gl.RAISE_FILL)
        for x, z in ((6, 5),):
            self.assertEqual(plan.cells[(x, 44, z)], 'minecraft:grass_block')
            self.assertEqual(plan.cells[(x, 37, z)], 'minecraft:dirt')
        for x, z in ((15, 5),):
            self.assertEqual(plan.cells[(x, 36, z)], 'minecraft:grass_block')
            self.assertNotIn((x, 37, z), plan.cells)

    def test_wall_side_pit_beside_footprint_fills_to_outside_rim(self):
        """#160 / S-019: free columns next to a footprint fill; footprint tops are not the rim."""
        # Outside strip at y=44; 3-wide pit at y=36 hugging the east face of a building
        # whose interior columns sit at y=39 (must not become the fill target).
        live = {(x, z): (44, 'grass_block') for x in range(0, 10) for z in range(0, 8)}
        fp = {(x, z) for x in range(0, 4) for z in range(0, 8)}
        for q in fp:
            live.pop(q, None)  # footprint columns are not free
        pit = {(x, z) for x in (4, 5, 6) for z in range(1, 7)}
        for q in pit:
            live[q] = (36, 'grass_block')
        # Interior-like lows just west of the pit stay in fp (absent from live); add a
        # decoy free column far north that must not pull the rim down.
        kind = {q: 'grass' for q in live}
        ys = gl.level_pits(live, kind, fp)
        for q in pit:
            self.assertEqual(ys[q], 44, q)
        for q in live:
            if q not in pit:
                self.assertEqual(ys[q], 44, q)
        self.assertGreaterEqual(ys.get('_pits_filled', 0), len(pit))
        # Footprint never appears in the height map as a raised free column.
        for q in fp:
            self.assertNotIn(q, ys)

    def test_long_diagonal_thin_band_fills_despite_wide_bbox(self):
        """#160: thin diagonal snake (bbox wide, Chebyshev radius 1) fills; pond does not."""
        live = {(x, z): (44, 'grass_block') for x in range(0, 20) for z in range(0, 24)}
        # 3-wide diagonal with bbox x-span 12 — bbox gate would skip; radius gate must not.
        pit = set()
        for i, z in enumerate(range(2, 20)):
            x0 = 2 + i // 2
            for dx in (0, 1, 2):
                pit.add((x0 + dx, z))
        for q in pit:
            live[q] = (36, 'grass_block')
        # bbox x-span is 12 — old width gate would skip; Chebyshev radius still fills.
        self.assertLessEqual(gl._pit_chebyshev_radius(pit), gl.PIT_MAX_RADIUS)
        kind = {q: 'grass' for q in live}
        ys = gl.level_pits(live, kind, set())
        for q in pit:
            self.assertEqual(ys[q], 44, q)

    def test_path_is_carried_straight_across_shade(self):
        # a 3-wide brick path along x with a 9-long shaded gap; lawn above and below
        kind = {(x, z): 'brick' for x in list(range(0, 8)) + list(range(17, 25)) for z in (10, 11, 12)}
        kind.update({(x, z): 'grass' for x in range(0, 25) for z in list(range(4, 10)) + list(range(13, 19))})
        gap = {(x, z) for x in range(8, 17) for z in range(4, 19)}
        out = gl.bridge_paths(kind, gap)
        self.assertTrue(all(out.get((x, 11)) == 'brick' for x in range(8, 17)))
        self.assertNotIn((12, 5), out)                                     # lawn either side is not path

    def test_unrelated_paths_are_not_joined(self):
        kind = {(x, z): 'paving' for x in range(0, 6) for z in (0, 1)}
        kind.update({(x, z): 'paving' for x in range(0, 6) for z in (20, 21)})
        gap = {(x, z) for x in range(0, 6) for z in range(2, 20)}           # ends face sideways, not each other
        self.assertEqual(gl.bridge_paths(kind, gap), {})

    def test_road_is_not_carried_across_shade(self):
        # a 3-wide road and a 3-wide brick path facing each other over a 9-long shaded gap
        kind = {(x, z): 'brick' for x in range(0, 8) for z in (10, 11, 12)}
        kind.update({(x, z): 'tarmac' for x in range(17, 25) for z in (10, 11, 12)})
        kind.update({(x, z): 'grass' for x in range(0, 25) for z in list(range(4, 10)) + list(range(13, 19))})
        gap = {(x, z) for x in range(8, 17) for z in range(4, 19)}
        road = {q for q, k in kind.items() if k == 'tarmac'}
        self.assertEqual(gl.bridge_paths(kind, gap)[(16, 11)], 'tarmac')           # any other tarmac way
        out = gl.bridge_paths(kind, gap, road)
        self.assertEqual(out[(8, 11)], 'brick')
        self.assertNotIn('tarmac', out.values())

    def test_noise_pass_does_not_turn_a_speck_beside_a_road_into_road(self):
        notch = {(10, 5), (11, 5)}                                # off the mapped width, at the road edge
        road = {(x, z) for x in range(30) for z in range(6)} - notch
        kind = {q: 'tarmac' for q in road}
        kind.update({(x, z): 'grass' for x in range(30) for z in range(6, 20)})
        kind.update({q: 'brick' for q in notch})
        self.assertEqual({gl.denoise(kind, road, Counter())[q] for q in notch}, {'tarmac'})
        out = gl.denoise(kind, road, Counter(), road)
        self.assertEqual({out[q] for q in notch}, {'paving'})
        self.assertTrue(all(out[q] == 'tarmac' for q in road))

    def test_path_surface_is_not_carried_across_shade(self):
        """#729: two facing ends of a mapped tarmac, gravel or dirt path are not bridged; paving still is."""
        for surface in ('tarmac', 'gravel', 'dirt', 'paving'):
            kind = {(x, z): surface for x in list(range(0, 8)) + list(range(17, 25)) for z in (10, 11, 12)}
            path = set(kind)
            kind.update({(x, z): 'grass' for x in range(0, 25) for z in list(range(4, 10)) + list(range(13, 19))})
            gap = {(x, z) for x in range(8, 17) for z in range(4, 19)}
            self.assertEqual(gl.bridge_paths(kind, gap)[(12, 11)], surface)         # not a mapped path: carried
            out = gl.bridge_paths(kind, gap, paths=path)
            self.assertEqual(set(out.values()), {'paving'} if surface == 'paving' else set(), surface)

    def test_noise_pass_does_not_turn_a_speck_beside_a_path_into_path(self):
        """#729: a speck off the mapped width takes lawn, not the path's surface or a paving halo."""
        notch = {(10, 5), (11, 5)}
        path = {(x, z) for x in range(30) for z in range(6)} - notch
        for surface in ('tarmac', 'gravel', 'dirt'):
            kind = {q: surface for q in path}
            kind.update({(x, z): 'grass' for x in range(30) for z in range(6, 20)})
            kind.update({q: 'brick' for q in notch})
            out = gl.denoise(kind, set(), Counter(), paths=path, on_path=path)
            self.assertEqual({out[q] for q in notch}, {'grass'}, surface)
            self.assertTrue(all(out[q] == surface for q in path))
            inside = gl.denoise(kind, set(), Counter(), paths=path | notch, on_path=path | notch)
            self.assertEqual({inside[q] for q in notch}, {surface})                  # within the width: as before

    def test_noise_pass_leaves_lawn_beside_a_path(self):
        path = {(x, z) for x in range(30) for z in range(6)}
        kind = {q: 'gravel' for q in path}
        kind.update({(10, 6): 'grass', (11, 6): 'grass'})
        how = Counter()
        out = gl.denoise(kind, set(), how, paths=path, on_path=path)
        self.assertEqual((out[(10, 6)], out[(11, 6)], how['noise removed']), ('grass', 'grass', 0))

    def test_noise_pass_removes_specks_but_keeps_long_thin_paths(self):
        kind = {(x, z): 'grass' for x in range(30) for z in range(30)}
        kind.update({(x, 15): 'paving' for x in range(30)})               # a 1-wide path, 30 long
        kind[(5, 5)] = 'brick'                                             # a single stray block
        kind.update({(10, 25): 'brick', (11, 25): 'brick'})                # a stray pair
        out = gl.denoise(kind, set(), Counter())
        self.assertEqual(out[(5, 5)], 'grass')
        self.assertEqual(out[(10, 25)], 'grass')
        self.assertEqual(out[(20, 15)], 'paving')

    def test_ignored_builds_forget_old_passes_but_not_neighbours(self):
        ign = lc.ignored_builds((48, -44))
        self.assertIn(place_config.plan_name((48, -44), 'trees'), ign)
        self.assertIn('ghost_48_m44_ground', ign)
        self.assertNotIn('ghost_48_m44_features', ign)
        self.assertNotIn(place_config.plan_name((48, -45), 'trees'), ign)


class TestPlanting(unittest.TestCase):
    """Ground planting uses synthetic plot geometry and an in-memory world only."""

    def setUp(self):
        from types import SimpleNamespace
        from block_store import MemoryBlocks
        from site_kit import Plan, World
        self.lawn = {(x, z) for x in range(2, 20) for z in range(2, 12)}
        self.fp = {(x, 12): 1 for x in range(2, 20)}
        self.idx = SimpleNamespace(cells=lambda: self.fp)
        self.owner = {q: 1 for q in self.lawn}
        self.info = {1: {'street': 'Test Road', 'number': '1', 'land_use': {'class': 'residential'}}}
        self.plots = (self.owner, self.info, {}, self.idx)
        self.segments = {(1, 'front'): [(x, 2) for x in range(2, 20)],
                         (1, 'side_front'): [(2, z) for z in range(2, 12)]}
        self.ys = {q: 50 for q in self.lawn}
        self.blocks = {(x, 50, z): 'grass_block' for x, z in self.lawn}
        self.world = World(store=MemoryBlocks(self.blocks, default='air'))
        self.plan = Plan('planting-test')
        for p, b in self.blocks.items():
            self.plan.set(*p, b)

    def planting(self, **kwargs):
        return gd.plan_planting(self.plan, self.world, self.lawn, self.ys, self.plots, self.segments, **kwargs)

    @staticmethod
    def items(row, kind):
        return [item for item in row['items'] if item['kind'] == kind]

    def test_shrub_density_order_height_and_provenance(self):
        rows = self.planting()
        row = rows[0]
        self.assertEqual(row['shrubs'], 21)                          # edge-limited: well under len(lawn) // 6 == 30
        self.assertEqual(row['items'][0]['position'], [2, 51, 11])  # nearest wall, then boundary, then x,z
        for n, item in enumerate(self.items(row, 'shrubs'), 1):
            x, y, z = item['position']
            self.assertEqual(item['height'], 2 if n % 3 == 0 else 1)
            self.assertEqual(item['label'], 'shrub inference (#265)')
            self.assertEqual(item['provenance']['source'], 'inference')
            self.assertEqual(item['provenance']['confidence'], 'low')
            self.assertIn((x, z), self.lawn)
            for dy in range(item['height']):
                self.assertEqual(self.plan.cells[(x, y + dy, z)], 'minecraft:oak_leaves[persistent=true]')
        positions = [i['position'] for i in self.items(row, 'shrubs')]
        for n, (x, _, z) in enumerate(positions):
            self.assertTrue(all(max(abs(x - xx), abs(z - zz)) > 1 for xx, _, zz in positions[:n]))

    def test_shrubs_stay_on_the_edge_and_leave_open_lawn_bare(self):
        row = self.planting()[0]
        walls, bounds = [(x, 12) for x in range(2, 20)], self.segments[(1, 'front')] + self.segments[(1, 'side_front')]
        shrubs = [(i['position'][0], i['position'][2]) for i in self.items(row, 'shrubs')]
        self.assertTrue(shrubs)
        for x, z in shrubs:
            near = min((x - a) ** 2 + (z - b) ** 2 for a, b in walls + bounds)
            self.assertLessEqual(near, gd.SHRUB_EDGE_REACH_SQ, (x, z))
        self.assertFalse(any(6 <= x <= 16 and 5 <= z <= 8 for x, z in shrubs))   # open middle of the lawn

    def test_cover_mixes_grass_tufts_and_ferns_near_the_edge_without_crowding(self):
        row = self.planting()[0]
        cover = self.items(row, 'cover')
        self.assertEqual(row['cover'], len(cover))
        self.assertEqual({i['block'] for i in cover}, {'short_grass', 'fern'})
        taken = {(i['position'][0], i['position'][2]) for i in self.items(row, 'shrubs') + self.items(row, 'flowers')}
        walls, bounds = [(x, 12) for x in range(2, 20)], self.segments[(1, 'front')] + self.segments[(1, 'side_front')]
        for item in cover:
            x, y, z = item['position']
            self.assertNotIn((x, z), taken)
            self.assertEqual(y, 51)
            self.assertLessEqual(min((x - a) ** 2 + (z - b) ** 2 for a, b in walls + bounds), gd.COVER_EDGE_REACH_SQ)
            self.assertEqual(self.plan.cells[(x, y, z)], gl.full(item['block']))
            self.assertEqual(item['label'], 'cover inference (#339)')
            self.assertEqual((item['provenance']['source'], item['provenance']['confidence']), ('inference', 'low'))

    def test_shrubs_exclude_observed_or_non_grass_columns(self):
        observed = {(x, z) for x, z in self.lawn if x < 8}
        guessed = self.lawn - observed
        paved = {(x, z) for x, z in guessed if x < 12}
        for x, z in paved:
            self.plan.set(x, 50, z, 'light_gray_concrete')
        rows = gd.plan_planting(self.plan, self.world, guessed, self.ys, self.plots, self.segments)
        planted = {(x, z) for item in rows[0]['items'] for x, _, z in [item['position']]}
        self.assertTrue(planted)
        self.assertTrue(planted <= guessed - paved)

    def test_shrubs_clear_routes_openings_footprints_masks_and_barriers(self):
        clear = {(x, z) for x, z in self.lawn if x == 10} | {(2, 11)}
        masked = {(4, 90, 11): 'trees 0,0', (6, 70, 11): 'decor 0,0'}
        owned = {(8, 60, 11)}
        self.fp[(12, 11)] = 1
        barrier = {(14, 11)}
        rows = self.planting(clear=clear, masked=masked, owned=owned, barriers=barrier)
        planted = {(x, z) for item in rows[0]['items'] for x, _, z in [item['position']]}
        self.assertTrue(planted)
        self.assertTrue(planted.isdisjoint(clear | set(self.fp) | {(4, 11), (6, 11), (8, 11)}))
        shrubs = {(x, z) for item in self.items(rows[0], 'shrubs') for x, _, z in [item['position']]}
        self.assertTrue(all(max(abs(x - 14), abs(z - 11)) > 1 for x, z in shrubs))

    def test_shrubs_require_known_air_for_every_leaf(self):
        from unittest import mock
        with mock.patch.object(self.world, 'block', side_effect=lambda x, y, z: (
                None if x < 8 else 'minecraft:stone' if x < 14 else 'minecraft:air')):
            rows = self.planting()
        self.assertTrue(rows[0]['items'])
        self.assertTrue(all(item['position'][0] >= 14 for item in rows[0]['items']))

    def test_null_classes_and_missing_class_infer_nothing(self):
        for cls in ('park', 'rural', 'natural', 'water', 'unknown', None):
            self.info[1]['land_use'] = cls
            with self.subTest(cls=cls):
                row = self.planting()[0]
                self.assertEqual((row['shrubs'], row['flowers']), (0, 0))

    def test_planting_uses_class_rule_without_residential_branch(self):
        from unittest import mock
        import land_use
        self.info[1]['land_use'] = {'class': 'park'}
        with mock.patch.object(land_use, 'planting_rule', side_effect=lambda cls, kind: (
                {'per_columns': 12} if kind == 'shrubs' else None)) as rule:
            row = self.planting()[0]
        self.assertEqual(rule.call_args_list, [mock.call('park', 'shrubs'), mock.call('park', 'flowers'),
                                               mock.call('park', 'cover')])
        self.assertEqual(row['shrubs'], len(self.lawn) // 12)
        self.assertEqual(row['flowers'], 0)

    def test_flowers_use_beds_one_kind_and_low_confidence_with_shrubs_first(self):
        row = self.planting()[0]
        flowers = self.items(row, 'flowers')
        self.assertEqual(row['flowers'], round(.08 * len(self.lawn)))
        self.assertEqual(len(flowers), row['flowers'])
        self.assertEqual(len({item['block'] for item in flowers}), 1)
        shrubs = {(item['position'][0], item['position'][2]) for item in self.items(row, 'shrubs')}
        for item in flowers:
            x, y, z = item['position']
            self.assertEqual(y, 51)
            self.assertIn((x, z), self.lawn - shrubs)
            self.assertTrue(z >= 10 or z <= 4 or x <= 4)  # wall, front or side boundary within two
            self.assertIn(item['block'], ('poppy', 'dandelion'))
            self.assertEqual(self.plan.cells[(x, y, z)], gl.full(item['block']))
            self.assertEqual(self.plan.cells[(x, y - 1, z)], 'minecraft:grass_block')
            self.assertEqual(item['label'], 'flower inference (#266)')
            self.assertEqual((item['provenance']['source'], item['provenance']['confidence']), ('inference', 'low'))

    def test_flowers_ignore_rear_edges_and_can_run_without_shrubs(self):
        from unittest import mock
        import land_use
        self.fp.clear()                                  # no house-wall alternative
        self.info[1]['land_use'] = {'class': 'park'}
        with mock.patch.object(land_use, 'planting_rule', side_effect=lambda cls, kind: (
                {'share': .08, 'kinds': ['poppy']} if kind == 'flowers' else None)):
            self.segments = {(1, 'rear'): list(self.lawn)}
            row = self.planting()[0]
            self.assertEqual((row['shrubs'], row['flowers']), (0, 0))
            self.segments = {(1, 'side_back'): [(0, z) for z in range(2, 12)]}
            row = self.planting()[0]
        # Target is round(.08*180)=14, capped by ten side-bed columns (not .08*10).
        self.assertEqual(row['flowers'], 10)
        self.assertTrue(all(item['position'][0] == 2 for item in self.items(row, 'flowers')))

    def test_flowers_and_plot_kinds_stable_across_input_order_and_two_runs(self):
        other = {(x + 30, z) for x, z in self.lawn}
        self.lawn.update(other)
        self.owner.update({q: 2 for q in other})
        self.info[2] = {'street': 'Test Road', 'number': '2', 'land_use': {'class': 'residential'}}
        self.fp.update({(x + 30, 12): 2 for x in range(2, 20)})
        self.ys.update({q: 50 for q in other})
        self.segments[(2, 'front')] = [(x + 30, 2) for x in range(2, 20)]
        self.segments[(2, 'side_front')] = [(32, z) for z in range(2, 12)]
        first, first_stats = self.ground_plan(self.world)
        self.ys = dict(reversed(list(self.ys.items())))
        self.segments = {key: list(reversed(cols)) for key, cols in reversed(list(self.segments.items()))}
        second, second_stats = self.ground_plan(self.world)
        self.assertEqual(first.cells, second.cells)
        self.assertEqual(first_stats['planting'], second_stats['planting'])
        for row in first_stats['planting']:
            flowers = self.items(row, 'flowers')
            self.assertTrue(flowers)
            self.assertEqual(len({item['block'] for item in flowers}), 1)

    def test_ground_flowers_leave_routes_openings_footprints_and_masks_clear(self):
        route = {(6, z) for z in range(2, 12)}
        opening, clearance = {(7, 11)}, {(8, 11)}
        self.fp[(12, 11)] = 1
        frontages = [{'eligible': True, 'route': sorted(route), 'opening': sorted(opening),
                      'clearance': sorted(clearance)}]
        _, stats = self.ground_plan(self.world, frontages=frontages,
                                    masked={(9, 90, 11): 'trees 0,0', (10, 70, 11): 'decor 0,0'},
                                    owned={(11, 60, 11)})
        flowers = {tuple(item['position'][::2]) for row in stats['planting'] for item in self.items(row, 'flowers')}
        self.assertTrue(flowers)
        self.assertTrue(flowers.isdisjoint(route | opening | clearance | set(self.fp)
                                          | {(9, 11), (10, 11), (11, 11)}))

    def test_observed_lawn_gets_no_inferred_flowers(self):
        _, stats = self.ground_plan(self.world, rgb={q: (.64, .60, .54) for q in self.lawn})
        self.assertEqual(stats['flowers'], 0)
        self.assertEqual(stats['planting'][0]['guessed_lawn'], 0)

    def test_feature_margin_air_column_is_surfaced_below_the_owned_air(self):
        """Task 286: a feature's margin owns only air, so ground surfaces it, capped below that air."""
        margin = (5, 5)
        owned = {(margin[0], y, margin[1]) for y in range(50, 56)}
        plan, stats = self.ground_plan(self.world, owned=owned, owned_air=owned)
        self.assertEqual(stats['capped_under_feature_margin'], 1)
        self.assertIn((margin[0], 49, margin[1]), plan.cells)
        self.assertFalse(any(pos in plan.cells for pos in owned))
        self.assertIn((6, 50, 5), plan.cells)                   # an unowned neighbour keeps lidar height

    def test_owned_solid_keeps_the_column_a_structure_column(self):
        solid, ceilings = lc.owned_air_ceilings({(1, 50, 1), (1, 51, 1), (2, 52, 2), (2, 50, 2)},
                                                {(1, 51, 1), (2, 52, 2), (2, 50, 2)})
        self.assertEqual(solid, {(1, 1)})
        self.assertEqual(ceilings, {(2, 2): 50})

    def ground_plan(self, world, *, vmap=None, rgb=None, masked=None, owned=(), frontages=(), owned_air=()):
        from unittest import mock
        from types import SimpleNamespace
        from site_kit import Plan
        live = {q: (50, 'grass_block') for q in self.lawn}
        ev = {'vmap': vmap if vmap is not None else TestGroundDecisions.Osm(),
              'rgb': rgb if rgb is not None else {q: (.44, .39, .27) for q in self.lawn},
              'private_frontage': self.lawn, 'unmapped_paving': {}, 'path_widen': {}, 'hardstanding': {}, 'pale_ground': set(),
              'ground_texture': {}, 'frontages': frontages, 'plots': self.plots,
              'segments': self.segments,
              'lidar_maps': SimpleNamespace(get=lambda x, z, field='h': 50)}
        plan = Plan('ground-planting-test')
        with mock.patch('osm_footprints.OSMIndex', return_value=self.idx), \
                mock.patch.object(gl, 'free_columns', return_value=(live, Counter())), \
                mock.patch.object(gl, 'stitch_seams', return_value=0):
            stats, conflicts, _, _ = gl.plan_cell((0, 0), masked or {}, set(owned), plan, world, evidence=ev,
                                                  owned_air=set(owned_air))
        self.assertEqual(conflicts, [])
        return plan, stats

    def test_ground_planting_excludes_mapped_soft_grass(self):
        vmap = TestGroundDecisions.Osm({q: 'grass' for q in self.lawn}, {q: 10 for q in self.lawn})
        plan, stats = self.ground_plan(self.world, vmap=vmap,
                                       rgb={q: (.84, .76, .69) for q in self.lawn})
        self.assertEqual(stats['how: aerial brick away from paths -> lawn'], len(self.lawn))
        self.assertEqual(stats['shrubs'], 0)
        self.assertEqual(stats['flowers'], 0)
        self.assertEqual(stats['planting'][0]['guessed_lawn'], 0)
        self.assertFalse(any('leaves' in b for b in plan.cells.values()))

    def test_ground_shrubs_leave_gap_from_retained_neighbour_shrub(self):
        from block_store import MemoryBlocks
        from site_kit import World
        pos = (1, 51, 11)
        world = World(store=MemoryBlocks({**self.blocks, pos: 'oak_leaves[persistent=true]'}, default='air'))
        plan, stats = self.ground_plan(world, owned={pos})
        self.assertGreater(stats['shrubs'], 0)
        self.assertNotIn(pos, plan.cells)
        self.assertTrue(all(max(abs(item['position'][0] - pos[0]), abs(item['position'][2] - pos[2])) > 1
                            for row in stats['planting'] for item in self.items(row, 'shrubs')))

    def test_ground_shrubs_leave_gap_from_unmapped_masked_fence(self):
        from block_store import MemoryBlocks
        from site_kit import World
        for y in (51, 54):
            for material in ('spruce_fence', 'brick_wall', 'spruce_planks', 'iron_bars',
                             'spruce_shelf[facing=north]', 'pale_oak_shelf[facing=east]'):
                with self.subTest(y=y, material=material):
                    pos = (1, y, 11)
                    world = World(store=MemoryBlocks({**self.blocks, pos: material}, default='air'))
                    plan, stats = self.ground_plan(world, masked={pos: 'decor 0,0'})
                    self.assertGreater(stats['shrubs'], 0)
                    self.assertNotIn(pos, plan.cells)
                    self.assertTrue(all(max(abs(item['position'][0] - pos[0]), abs(item['position'][2] - pos[2])) > 1
                                        for row in stats['planting'] for item in self.items(row, 'shrubs')))

    def test_shrub_clearance_uses_planned_air_over_old_own_shrub(self):
        from block_store import MemoryBlocks
        from site_kit import World
        pos = (3, 51, 11)
        self.world = World(store=MemoryBlocks({**self.blocks, pos: 'oak_leaves[persistent=true]'}, default='air'))
        self.plan.set(*pos, 'air')
        row = self.planting()[0]
        self.assertGreater(row['shrubs'], 0)
        self.assertEqual(row['items'][0]['position'], [2, 51, 11])

    def test_shrub_clearance_reads_planned_air_over_protected_fence(self):
        from block_store import MemoryBlocks
        from site_kit import World
        pos = (3, 51, 11)
        self.world = World(store=MemoryBlocks({**self.blocks, pos: 'spruce_fence'}, default='air'))
        self.plan.set(*pos, 'air')
        row = self.planting(masked={pos: 'decor 0,0'})[0]
        self.assertEqual(row['items'][0]['position'], [2, 51, 11])

    def test_ground_rerun_is_idempotent(self):
        from block_store import MemoryBlocks
        from site_kit import World
        first, stats = self.ground_plan(self.world)
        self.assertGreater(stats['shrubs'], 0)
        self.assertGreater(stats['flowers'], 0)
        self.assertGreater(stats['cover'], 0)
        after = World(store=MemoryBlocks({**self.blocks, **first.cells}, default='air'))
        second, again = self.ground_plan(after)
        self.assertEqual(first.cells, second.cells)
        self.assertEqual(stats['planting'], again['planting'])


class TestGroundTexture(unittest.TestCase):
    """Rough grass and mottled dirt (#319): tag-gated, aerial-driven, own class key."""

    def setUp(self):
        from block_store import MemoryBlocks
        from site_kit import Plan, World
        self.cols = {(x, z) for x in range(0, 20) for z in range(0, 20)}
        self.ys = {q: 40 for q in self.cols}
        self.kind = {q: 'grass' for q in self.cols}
        self.blocks = {(x, 40, z): 'grass_block' for x, z in self.cols}
        self.world = World(store=MemoryBlocks(self.blocks, default='air'))
        self.plan = Plan('ground-texture-test')
        for p, b in self.blocks.items():
            self.plan.set(*p, b)
        # Varied aerial: high local contrast in the east, pale/brown in the north.
        self.rgb = {}
        for x, z in self.cols:
            if z < 4:
                self.rgb[(x, z)] = (0.72, 0.68, 0.50)          # pale dry
            elif x >= 12:
                self.rgb[(x, z)] = (0.35 + 0.08 * ((x + z) % 3), 0.45, 0.25)  # textured
            else:
                self.rgb[(x, z)] = (0.42, 0.48, 0.30)          # even green

    def texture(self, palettes, **kwargs):
        return gd.plan_ground_texture(
            self.plan, self.world, (87, -48), self.ys, self.kind, self.rgb, palettes, **kwargs)

    def test_farmland_gets_tufts_and_mottling_park_lawn_stays_clean(self):
        farmland = {(x, z) for x, z in self.cols if z >= 4}
        lawn = {(x, z) for x, z in self.cols if z < 4}
        report = self.texture({q: 'pasture' for q in farmland})
        self.assertGreater(report['tufts'] + report['tall_grass'], 0)
        self.assertGreater(report['bare'], 0)
        planted = {(item['position'][0], item['position'][2]) for item in report['items']
                   if item['kind'] in ('tufts', 'tall_grass', 'flowers')}
        bare = {(item['position'][0], item['position'][2]) for item in report['items']
                if item['kind'] == 'bare'}
        self.assertTrue(planted <= farmland)
        self.assertTrue(bare <= farmland)
        self.assertTrue(planted.isdisjoint(lawn) and bare.isdisjoint(lawn))
        self.assertTrue(all(self.plan.cells[(x, 40, z)] == 'minecraft:grass_block' for x, z in lawn))
        self.assertTrue(all(item['provenance']['source'] == 'inference' for item in report['items']))
        self.assertTrue(all('#319' in item['label'] for item in report['items']))

    def test_meadow_flowers_reuse_refine_plants_vocabulary(self):
        from surface_probe import REFINE_PLANTS
        meadow = {(x, z) for x, z in self.cols if z >= 8}
        # Even green so bare mottling does not consume every column before flowers.
        rgb = {q: (0.42, 0.48, 0.30) for q in self.cols}
        report = gd.plan_ground_texture(
            self.plan, self.world, (1, 2), self.ys, self.kind, rgb, {q: 'meadow' for q in meadow})
        flowers = [item for item in report['items'] if item['kind'] == 'flowers']
        self.assertGreater(report['flowers'], 0)
        self.assertEqual(len(flowers), report['flowers'])
        self.assertTrue(all(item['block'] in REFINE_PLANTS for item in flowers))
        self.assertTrue(all(item['block'] in ('oxeye_daisy', 'cornflower', 'dandelion') for item in flowers))
        self.assertTrue(all(item['position'][1] == 41 for item in flowers))

    def test_masks_routes_and_barriers_block_placement(self):
        palettes = {q: 'pasture' for q in self.cols}
        report = self.texture(
            palettes,
            clear={(5, z) for z in range(20)},
            masked={(10, 90, 10): 'trees 0,0'},
            owned={(11, 60, 11)},
            barriers={(12, 12)})
        taken = {(item['position'][0], item['position'][2]) for item in report['items']}
        self.assertTrue(taken)
        self.assertTrue(taken.isdisjoint({(5, z) for z in range(20)} | {(10, 10), (11, 11), (12, 12)}))

    def test_seeded_per_cell_and_column_is_stable(self):
        palettes = {q: 'pasture' for q in self.cols}
        first = self.texture(palettes)
        from site_kit import Plan
        self.plan = Plan('ground-texture-test-2')
        for p, b in self.blocks.items():
            self.plan.set(*p, b)
        second = self.texture(palettes)
        self.assertEqual(first, second)

    def test_aerial_texture_field_marks_pale_and_scales_variance(self):
        field = gd.aerial_texture_field(self.rgb, self.cols)
        self.assertTrue(any(row['bare'] for q, row in field.items() if q[1] < 4))
        scores = [row['score'] for row in field.values()]
        self.assertGreater(max(scores), min(scores))
        self.assertTrue(all(0 <= s <= 1 for s in scores))

    def test_rough_grass_columns_gate_tags_and_skip_lawns(self):
        from types import SimpleNamespace
        from unittest import mock

        def sq(x0, z0, x1, z1):
            return [[(x0, z0), (x1, z0), (x1, z1), (x0, z1), (x0, z0)]]

        farmland = (sq(0, 0, 9, 9), {'landuse': 'farmland'})
        meadow = (sq(10, 0, 19, 9), {'landuse': 'meadow'})
        lawn = (sq(0, 10, 19, 19), {'landuse': 'grass'})
        classes = {}
        for x in range(20):
            for z in range(20):
                if z >= 10:
                    classes[(x, z)] = ('park', 'lawn', 'cover')
                elif x < 10:
                    classes[(x, z)] = ('rural', 'farm', 'use')
                else:
                    classes[(x, z)] = ('rural', 'meadow', 'use')
        idx = SimpleNamespace(areas=[farmland, meadow, lawn])
        with mock.patch('coverage.area_classes', return_value=classes):
            got = gd.rough_grass_columns((0, 0), idx, classes)
        self.assertTrue(all(0 <= z < 10 for _x, z in got))
        self.assertTrue(all(got[(x, z)] == 'pasture' for x in range(10) for z in range(10) if (x, z) in got))
        self.assertTrue(all(got[(x, z)] == 'meadow' for x in range(10, 20) for z in range(10) if (x, z) in got))
        self.assertFalse(any(z >= 10 for _x, z in got))

    def test_residential_class_without_ground_texture_places_nothing(self):
        from types import SimpleNamespace
        from unittest import mock
        classes = {q: ('residential', 'r', 'use') for q in self.cols}
        idx = SimpleNamespace(areas=[])
        with mock.patch('coverage.area_classes', return_value=classes):
            self.assertEqual(gd.rough_grass_columns((0, 0), idx, classes), {})


class TestWoodlandFloor(unittest.TestCase):
    """Woodland floor blocks (#348): config shares at lidar height, grass on the polygon edge."""

    SIDE = 64

    def square(self, y_of=None):
        from block_store import MemoryBlocks
        from site_kit import Plan, World
        cols = [(x, z) for x in range(self.SIDE) for z in range(self.SIDE)]
        ys = {q: 40 if y_of is None else y_of(*q) for q in cols}
        blocks = {}
        plan = Plan('woodland-floor-test')
        for q, gy in ys.items():
            blocks[(q[0], gy, q[1])] = 'grass_block'
            blocks[(q[0], gy - 1, q[1])] = 'stone'
            plan.set(q[0], gy, q[1], 'grass_block')
            plan.set(q[0], gy - 1, q[1], 'stone')
        world = World(store=MemoryBlocks(blocks, default='air'))
        return cols, ys, plan, world

    def place(self, plan, world, ys, columns, mask, **kwargs):
        return gd.plan_woodland_floor(
            plan, world, (63, -45), ys, {q: 'grass' for q in ys}, columns, mask, **kwargs)

    def test_shares_edge_height_and_seed(self):
        cols, ys, plan, world = self.square(lambda x, z: 40 + (x % 3))
        saved = dict(ys)
        mask = set(cols)
        columns = {q: 'natural' for q in cols}
        held = {(10, 10), (11, 11), (12, 12), (13, 13)}
        report = self.place(
            plan, world, ys, columns, mask,
            owned={(10, ys[(10, 10)], 10)},
            masked={(11, ys[(11, 11)], 11): 'trees 0,0'},
            clear={(12, 12)},
            barriers={(13, 13)})
        self.assertEqual(ys, saved)
        rim = [q for q in cols if min(q[0], self.SIDE - 1 - q[0], q[1], self.SIDE - 1 - q[1]) < 2]
        interior = [q for q in cols if q not in rim]
        rolled = [q for q in interior if q not in held]
        self.assertEqual(report['edge'], len(rim))
        self.assertEqual(report['skipped'], len(held))
        self.assertEqual(report['podzol'] + report['coarse_dirt'] + report['moss_block'] + report['grass'],
                         len(rolled))
        n = len(rolled)
        for block, share in (('podzol', 0.30), ('coarse_dirt', 0.10), ('moss_block', 0.08)):
            self.assertAlmostEqual(report[block] / n, share, delta=0.04)
        self.assertAlmostEqual(report['grass'] / n, 0.52, delta=0.04)
        placed = {}
        for item in report['items']:
            x, gy, z = item['position']
            placed[(x, z)] = item
            self.assertEqual(gy, ys[(x, z)])
            self.assertEqual(item['provenance']['source'], 'inference')
            self.assertIn('#348', item['label'])
            self.assertEqual(report[item['block']], sum(1 for it in report['items'] if it['block'] == item['block']))
        self.assertTrue(placed)
        self.assertTrue(set(placed).isdisjoint(set(rim) | held))
        for q in rim + list(held):
            self.assertEqual(plan.cells[(q[0], ys[q], q[1])], 'minecraft:grass_block')
        for q, gy in ys.items():
            self.assertEqual(plan.cells[(q[0], gy - 1, q[1])], 'minecraft:stone')
            self.assertNotIn((q[0], gy + 1, q[1]), plan.cells)
            surface = plan.cells[(q[0], gy, q[1])]
            self.assertIn(surface, {
                'minecraft:grass_block', 'minecraft:podzol',
                'minecraft:coarse_dirt', 'minecraft:moss_block'})
        again_cols, again_ys, again_plan, again_world = self.square(lambda x, z: 40 + (x % 3))
        again = self.place(
            again_plan, again_world, again_ys, {q: 'natural' for q in again_cols}, set(again_cols),
            owned={(10, again_ys[(10, 10)], 10)},
            masked={(11, again_ys[(11, 11)], 11): 'trees 0,0'},
            clear={(12, 12)},
            barriers={(13, 13)})
        self.assertEqual(again, report)
        self.assertEqual(again_plan.cells, plan.cells)

    def test_meadow_and_lawn_match_rough_grass(self):
        """Neighbours keep the #319 blocks; the wood polygon takes the floor."""
        from block_store import MemoryBlocks
        from site_kit import Plan, World
        meadow = {(x, z) for x in range(16) for z in range(16)}
        lawn = {(x, z) for x in range(20, 36) for z in range(16)}
        wood = {(x, z) for x in range(24) for z in range(40, 64)}
        cols = meadow | lawn | wood
        ys = {q: 40 for q in cols}
        rgb = {}
        for x, z in cols:
            if z < 4 and (x, z) in meadow:
                rgb[(x, z)] = (0.72, 0.68, 0.50)
            elif x >= 8 and (x, z) in meadow:
                rgb[(x, z)] = (0.35 + 0.08 * ((x + z) % 3), 0.45, 0.25)
            else:
                rgb[(x, z)] = (0.42, 0.48, 0.30)

        def fresh():
            blocks = {(x, 40, z): 'grass_block' for x, z in cols}
            plan = Plan('woodland-neighbours')
            for p, b in blocks.items():
                plan.set(*p, b)
            world = World(store=MemoryBlocks(blocks, default='air'))
            return plan, world

        palettes = {q: 'meadow' for q in meadow}
        kind = {q: 'grass' for q in cols}
        plan, world = fresh()
        before = gd.plan_ground_texture(plan, world, (46, -46), ys, kind, rgb, palettes)
        plan, world = fresh()
        after = gd.plan_ground_texture(plan, world, (46, -46), ys, kind, rgb, palettes)
        floor = gd.plan_woodland_floor(
            plan, world, (46, -46), ys, kind, {q: 'natural' for q in wood}, set(wood))
        self.assertGreater(floor['podzol'], 0)
        self.assertTrue(set(wood).isdisjoint(meadow | lawn))
        meadow_items = [item for item in before['items']
                        if (item['position'][0], item['position'][2]) in meadow]
        meadow_after = [item for item in after['items']
                        if (item['position'][0], item['position'][2]) in meadow]
        self.assertEqual(meadow_items, meadow_after)
        self.assertTrue(meadow_items)
        only, _world = fresh()
        gd.plan_ground_texture(only, _world, (46, -46), ys, kind, rgb, palettes)
        for q in meadow | lawn:
            self.assertEqual(plan.cells[(q[0], 40, q[1])], only.cells[(q[0], 40, q[1])])
        self.assertTrue(any(plan.cells[(x, 40, z)] == 'minecraft:podzol' for x, z in wood))
        self.assertFalse(any(item['position'][1] != 40 for item in floor['items']))

    def test_tags_skip_lawn_meadow_and_scrub_until_config_says_otherwise(self):
        from types import SimpleNamespace
        from unittest import mock
        import land_use

        def sq(x0, z0, x1, z1):
            return [[(x0, z0), (x1, z0), (x1, z1), (x0, z1), (x0, z0)]]

        areas = [
            (sq(0, 0, 40, 40), {'natural': 'wood', 'osm_way_id': '1'}),
            (sq(10, 10, 25, 25), {'landuse': 'meadow', 'osm_way_id': '2'}),
            (sq(0, 50, 40, 70), {'landuse': 'meadow', 'osm_way_id': '3'}),
            (sq(50, 0, 70, 20), {'landuse': 'grass', 'osm_way_id': '4'}),
            (sq(50, 50, 70, 70), {'natural': 'scrub', 'osm_way_id': '5'}),
            (sq(0, 80, 20, 100), {'landuse': 'forest', 'osm_way_id': '6'}),
        ]
        classes = {}
        for x in range(0, 110):
            for z in range(0, 110):
                if 50 <= z < 80 and x < 40:
                    classes[(x, z)] = ('rural', 'meadow', 'use')
                elif x >= 50 and z < 30:
                    classes[(x, z)] = ('park', 'lawn', 'cover')
                else:
                    classes[(x, z)] = ('natural', 'cover', 'cover')
        idx = SimpleNamespace(areas=areas)
        got, mask = gd.woodland_floor_columns((0, 0), idx, classes)
        self.assertEqual(got[(32, 32)], 'natural')
        self.assertIn((32, 32), mask)
        self.assertNotIn((20, 20), got)          # meadow overlapping the wood stays #319
        self.assertNotIn((20, 60), got)
        self.assertNotIn((60, 10), got)
        self.assertNotIn((60, 60), got)
        self.assertNotIn((60, 60), mask)
        self.assertEqual(got[(10, 90)], 'natural')
        self.assertIn((10, 90), mask)

        residential = {q: ('residential', 'r', 'use') for q in classes}
        none, still = gd.woodland_floor_columns((0, 0), idx, residential)
        self.assertEqual(none, {})
        self.assertIn((32, 32), still)

        real_texture = land_use.ground_texture

        def scrub_on(cid):
            texture = real_texture(cid)
            if cid != 'natural' or not texture:
                return texture
            return dict(texture, wood=dict(texture['wood'], scrub=True))

        with mock.patch('land_use.ground_texture', side_effect=scrub_on):
            opted, opted_mask = gd.woodland_floor_columns((0, 0), idx, classes)
        self.assertEqual(opted[(60, 60)], 'natural')
        self.assertIn((60, 60), opted_mask)
        self.assertNotIn((20, 60), opted)

    def test_overlapping_scrub_requires_opt_in_in_either_polygon_order(self):
        from types import SimpleNamespace
        from unittest import mock
        import land_use

        def sq(x0, z0, x1, z1):
            return [[(x0, z0), (x1, z0), (x1, z1), (x0, z1), (x0, z0)]]

        areas = [
            (sq(0, 0, 40, 40), {'natural': 'wood', 'osm_way_id': '1'}),
            (sq(10, 10, 25, 25), {'natural': 'scrub', 'osm_way_id': '2'}),
        ]
        classes = {(x, z): ('natural', 'wood', 'cover')
                   for x in range(40) for z in range(40)}
        real_texture = land_use.ground_texture

        def scrub_on(cid):
            texture = real_texture(cid)
            if cid != 'natural' or not texture:
                return texture
            return dict(texture, wood=dict(texture['wood'], scrub=True))

        results = []
        for ordered in (areas, list(reversed(areas))):
            idx = SimpleNamespace(areas=ordered)
            got, mask = gd.woodland_floor_columns((0, 0), idx, classes)
            self.assertEqual(got[(5, 5)], 'natural')
            self.assertFalse((15, 15) in got, 'scrub must keep its pasture palette until opted in')
            self.assertIn((15, 15), mask)  # preserve the enclosing wood's edge geometry
            with mock.patch('land_use.ground_texture', side_effect=scrub_on):
                opted, opted_mask = gd.woodland_floor_columns((0, 0), idx, classes)
            self.assertEqual(opted[(15, 15)], 'natural')
            results.append((got, mask, opted, opted_mask))
        self.assertEqual(results[0], results[1])

    def test_edge_reach_zero_covers_the_rim(self):
        from unittest import mock
        cols, ys, plan, world = self.square()
        rule = {'podzol': 1, 'coarse_dirt': 0, 'moss_block': 0, 'edge': 0, 'scrub': False}
        with mock.patch('land_use.ground_texture', return_value={'wood': rule}):
            report = self.place(plan, world, ys, {q: 'natural' for q in cols}, set(cols))
        self.assertEqual(report['edge'], 0)
        self.assertEqual(report['podzol'], self.SIDE * self.SIDE)
        self.assertEqual(plan.cells[(0, 40, 0)], 'minecraft:podzol')


class TestWarmSurfaceProbe(unittest.TestCase):
    """The surface probe must batch its reads, not issue one MCP call per block."""

    def test_prefetches_every_probed_block_in_strips(self):
        calls = []

        class Stub:
            def prefetch(self, positions):
                calls.append(set(positions))

        lc.warm_surface_probe(Stub(), 0, 0, 33, 1)
        ylo, yhi = lc.probe_y_range()
        self.assertEqual(len(calls), 3)                      # 34 x columns in strips of 16
        got = set().union(*calls)
        self.assertEqual(len(got), 34 * 2 * (yhi - ylo + 1))
        self.assertIn((33, lc.SCAN_TOP, 1), got)
        self.assertEqual(yhi, lc.SCAN_TOP)
        self.assertIn((0, ylo, 0), got)
        self.assertNotIn((0, ylo - 1, 0), got)

    def test_world_without_prefetch_is_fine(self):
        lc.warm_surface_probe(object(), 0, 0, 3, 3)

    def test_warm_up_covers_every_read_of_a_low_ground_probe(self):
        """Ground at Y 14 (y_offset 11): every block ``surface_y`` reads was prefetched, so none is a paced call."""
        import surface_probe
        from test_surface_probe import bound_world

        class Low:
            """Grass up to ``ground`` (None: an empty column); records reads the warm-up missed."""

            def __init__(self, ground):
                self.ground, self.warmed, self.cold = ground, set(), []

            def prefetch(self, positions):
                self.warmed.update(positions)

            def block(self, x, y, z):
                if (x, y, z) not in self.warmed:
                    self.cold.append((x, y, z))
                return 'minecraft:grass_block' if self.ground is not None and y <= self.ground else 'minecraft:air'

        for ground in (14, None):
            with self.subTest(ground=ground), bound_world(11):
                w = Low(ground)
                lc.warm_surface_probe(w, 0, 0, 3, 3)
                got = {gl.surface_y(w, x, z) for x in range(4) for z in range(4)}
                self.assertEqual(got, {(14, 'grass_block')} if ground else {None})
                self.assertEqual(w.cold, [])
                self.assertEqual(lc.probe_y_range(), (11 - surface_probe.LOW_GROUND_MARGIN_M + 1, lc.SCAN_TOP))



class SyntheticGroundBox:
    """A small synthetic cell box over stone at y40, with a lidar flight of steps rising toward +x."""

    BOX = (0, 0, 15, 7)                                   # small synthetic cell box (x0, z0, x1, z1)
    STEPS = {(x, z): 'x' for x in range(2, 12) for z in range(3, 6)}  # way runs along x at z 3..5

    class Osm:
        def __init__(self, steps=None, bridge=(), tunnel=(), water_line=(), water=()):
            self.kind, self.pri, self.feat, self.soft = {}, {}, {}, set()
            self.road, self.marks = set(), set()
            self.hedge, self.wall, self.fence = set(), set(), set()
            self.water, self.water_line = set(water), set(water_line)
            self.deck, self.tunnel = set(bridge), set(tunnel)
            self.bridge = self.deck | self.tunnel
            self.steps = dict(steps or {})

    @staticmethod
    def lidar(x, z):
        """Flat at 48 to x=3, then up one block every two columns (a flight of steps toward +x)."""
        return 48 + max(0, (x - 2) // 2)

    def world(self, extra=None):
        from block_store import MemoryBlocks
        from site_kit import World
        x0, z0, x1, z1 = self.BOX
        blocks = {(x, 40, z): 'minecraft:stone' for x in range(x0 - 1, x1 + 2) for z in range(z0 - 1, z1 + 2)}
        blocks.update(extra or {})
        return World(store=MemoryBlocks(blocks, default='air'))

    def box(self, cell, margin=0):
        x0, z0, x1, z1 = self.BOX
        return (x0 - margin, z0 - margin, x1 + margin, z1 + margin)

    def ground_evidence(self, vmap):
        from types import SimpleNamespace
        x0, z0, x1, z1 = self.BOX
        cols = [(x, z) for x in range(x0 - 4, x1 + 5) for z in range(z0 - 4, z1 + 5)]
        return {'vmap': vmap, 'rgb': {q: (.64, .60, .54) for q in cols},
                'private_frontage': set(), 'frontage_route': set(), 'forecourt': set(), 'pavement': set(),
                'unmapped_paving': {}, 'path_widen': {}, 'hardstanding': {}, 'pale_ground': set(), 'frontages': [],
                'plots': ({}, {}, {}, SimpleNamespace(cells=lambda: {})), 'segments': {},
                'lidar_maps': SimpleNamespace(get=lambda x, z, field='h': self.lidar(x, z))}

    def run_plan(self, vmap, world=None, fp=(), settled_fp=(), owned=(), owned_states=None, doorway_sills=frozenset(),
                 masked=None):
        from types import SimpleNamespace
        from unittest import mock
        from site_kit import Plan
        plan = Plan('steps-test')
        with mock.patch('osm_footprints.OSMIndex', return_value=SimpleNamespace(cells=lambda: set(fp))), \
                mock.patch.object(gl.cellmath, 'bounds', side_effect=self.box), \
                mock.patch.object(gl, 'stitch_seams', return_value=0):
            owned = set(owned) | set(owned_states or {})
            owned_air = {q for q, b in (owned_states or {}).items() if block_id(b, policy='read') in lc.AIRS}
            stats, conflicts, kind, skipped = gl.plan_cell((0, 0), masked or {}, owned, plan, world or self.world(),
                                                           evidence=self.ground_evidence(vmap), settled_fp=set(settled_fp),
                                                           owned_air=owned_air, owned_states=owned_states,
                                                           doorway_sills=doorway_sills)
        self.assertEqual(conflicts, [])
        return plan, stats, kind, skipped


class TestPaleGroundPlan(SyntheticGroundBox, unittest.TestCase):
    """#731: the planner itself finds where the pale warm signal applies."""

    def test_plan_paves_pale_ground_off_a_named_class_only(self):
        from types import SimpleNamespace
        from site_kit import Plan
        x0, z0, x1, z1 = self.BOX
        evidence = self.ground_evidence(self.Osm())
        del evidence['pale_ground']
        evidence['rgb'] = {q: (0.84, 0.78, 0.70) for q in evidence['rgb']}
        park = {(x, z): ('park', 'w1', 'use') for x in range(x0 - 4, x1 + 5) for z in range(z0 - 4, z1 + 5)}
        for classes, want in (({}, 'paving'), (park, 'grass')):
            with mock.patch('osm_footprints.OSMIndex', return_value=SimpleNamespace(cells=lambda: set())), \
                    mock.patch('coverage.area_classes', return_value=classes), \
                    mock.patch.object(gl.cellmath, 'bounds', side_effect=self.box), \
                    mock.patch.object(gl, 'stitch_seams', return_value=0):
                _, _, kind, _ = gl.plan_cell((0, 0), {}, set(), Plan('pale'), self.world(), evidence=evidence)
            self.assertEqual(set(kind.values()), {want})

    def test_plan_reads_a_wider_aerial_for_the_surroundings_of_pale_ground(self):
        from types import SimpleNamespace
        from site_kit import Plan
        import ground_sources as gs
        x0, z0, x1, z1 = self.BOX
        evidence = self.ground_evidence(self.Osm())
        evidence['pale_ground'] = {(x, z) for x in range(x0, x1 + 1) for z in range(z0, z1 + 1)}
        del evidence['rgb']
        reads = []

        def aerial(cell, margin=gs.MARGIN):
            reads.append(margin)
            return {(x, z): (0.66, 0.56, 0.50) if x0 <= x <= x1 and z0 <= z <= z1 else (0.6, 0.6, 0.6)
                    for x in range(x0 - margin, x1 + margin + 1) for z in range(z0 - margin, z1 + margin + 1)}

        with mock.patch('osm_footprints.OSMIndex', return_value=SimpleNamespace(cells=lambda: set())), \
                mock.patch.object(gl, 'aerial_rgb', side_effect=aerial), \
                mock.patch.object(gl.cellmath, 'bounds', side_effect=self.box), \
                mock.patch.object(gl, 'stitch_seams', return_value=0):
            _, _, kind, _ = gl.plan_cell((0, 0), {}, set(), Plan('bare'), self.world(), evidence=evidence)
        self.assertEqual(reads, [gs.MARGIN, gs.MARGIN + gs.BARE_REACH])
        self.assertEqual(set(kind.values()), {'paving'})


class TestGroundOverStream(SyntheticGroundBox, unittest.TestCase):
    """#726: a ground redo around landed stream water neither clashes with it nor writes over it."""

    @staticmethod
    def lidar(x, z):
        return 40

    def test_redo_keeps_water_weir_cleared_air_and_banks(self):
        from journal_testkit import JournalWorld
        from site_kit import World
        x0, z0, x1, z1 = self.BOX
        grass = 'minecraft:grass_block'
        with JournalWorld() as jw:
            jw.blocks.write_many({(x, y, z): 'minecraft:stone' for x in range(x0 - 1, x1 + 2)
                                  for z in range(z0 - 1, z1 + 2) for y in range(30, 41)})
            jw.build('cell_0_0_ground', 'ground',
                     {(x, 40, z): grass for x in range(x0, x1 + 1) for z in range(z0, z1 + 1)}, cell=(0, 0))
            jw.build('cell_0_0_decor', 'decor', {(5, 41, 3): 'minecraft:fern'}, cell=(0, 0))
            stream = {(x, 40, 3): 'minecraft:water' for x in range(x0, x1 + 1)}
            stream.update({(x, 39, 3): 'minecraft:gravel' for x in range(x0, x1 + 1)})
            stream.update({(5, 41, 3): 'minecraft:cave_air', (7, 41, 4): 'minecraft:mossy_cobblestone'})
            stream.update({(x, 40, z1): grass for x in range(x0, x1 + 1)})      # bank strip away from the water
            givers = frozenset({'cell_0_0_ground', 'cell_0_0_decor'})
            jw.build('stream_w1_0_0', 'feature', stream, cell=(0, 0), meta={'kind': 'stream_water', 'way': 'w1'},
                     modifies_by_column={(x, z): givers for x, _y, z in stream})
            states = {p: s for p, s in lc.neighbour_owned_states((0, 0)).items() if p in stream}
            self.assertEqual(states, stream)
            plan, *_ = self.run_plan(self.Osm(), World(store=jw.blocks), owned_states=states)
            self.assertTrue(plan.cells)
            self.assertFalse(set(plan.cells) & set(stream))
            jw.build('cell_0_0_ground', 'ground', plan.cells, cell=(0, 0))      # a clash would raise
            self.assertEqual({p: jw.blocks.read(p) for p in stream}, stream)
            self.assertEqual(jw.reg.owned(stream), {p: ('stream_w1_0_0', s) for p, s in stream.items()})


class TestRoofOverhangGround(SyntheticGroundBox, unittest.TestCase):
    """#576: real roof tops stay owned while terrain below the fringe becomes ground."""

    BODY = {(x, z) for x in range(4, 9) for z in range(2, 6)}
    FRINGE = (3, 3)
    ROOF = 'minecraft:brick_stairs[facing=east,half=bottom,shape=straight]'

    @staticmethod
    def lidar(x, z):
        return 44

    def world(self, extra=None):
        from block_store import MemoryBlocks
        from site_kit import World
        blocks = {(x, y, z): 'minecraft:stone' for x in range(-1, 17) for z in range(-1, 9)
                  for y in range(1, 40)}
        blocks.update({(x, 40, z): 'minecraft:black_concrete' for x in range(-1, 17) for z in range(-1, 9)})
        blocks.update(extra or {})
        return World(store=MemoryBlocks(blocks, default='air'))

    def states(self):
        x, z = self.FRINGE
        return {(x, 54, z): self.ROOF, (x, 53, z): 'minecraft:air',
                **{(bx, y, bz): 'minecraft:bricks' for bx, bz in self.BODY for y in range(40, 54)}}

    def roof_plan(self, states=None, *, extra=None, settled=True, vmap=None, owned=()):
        states = self.states() if states is None else states
        world = self.world({**states, **(extra or {})})
        result = self.run_plan(vmap or self.Osm(), world, fp=self.BODY,
                               settled_fp=self.BODY if settled else (), owned_states=states, owned=owned)
        self.assertFalse(set(states) & set(result[0].cells))
        return result

    def test_real_probe_sees_roof_then_ground_surfaces_below_it(self):
        x, z = self.FRINGE
        states = self.states()
        self.assertEqual(gl.surface_y(self.world(states), x, z), (54, 'brick_stairs'))
        plan, stats, _, _ = self.roof_plan()
        self.assertEqual(plan.cells[(x, 44, z)], 'minecraft:grass_block')
        self.assertEqual([plan.cells[(x, y, z)] for y in range(41, 44)], ['minecraft:dirt'] * 3)
        self.assertEqual(stats['below_overhead_feature'], 1)
        self.assertEqual(stats['above_buried_feature'], 0)
        self.assertEqual(stats['floating_columns'], [])
        after = self.world({**states, **plan.cells})
        for pos, state in states.items():
            self.assertEqual(after.block(*pos), state)
        self.assertFalse(any((x, z) in self.BODY for x, _y, z in plan.cells))

    def test_real_probe_surfaces_over_buried_eave_margin_fill(self):
        x, z = self.FRINGE
        states = {**self.states(), **{(x, y, z): 'minecraft:stone' for y in range(41, 44)}}
        placeholder = {(x, 44, z): 'minecraft:black_concrete'}
        world = self.world({**states, **placeholder})
        self.assertEqual(gl.surface_y(world, x, z), (54, 'brick_stairs'))
        self.assertEqual(gl.surface_y(world, x, z, top=53), (44, 'black_concrete'))

        plan, stats, _, _ = self.roof_plan(states, extra=placeholder)

        self.assertEqual({y: b for (px, y, pz), b in plan.cells.items() if (px, pz) == (x, z)},
                         {44: 'minecraft:grass_block'})
        self.assertEqual(stats['below_overhead_feature'], 1)
        self.assertEqual(stats['above_buried_feature'], 1)
        self.assertEqual(stats['floating_columns'], [])
        rerun, _, _, _ = self.roof_plan(states, extra=plan.cells)
        self.assertEqual(rerun.cells[(x, 44, z)], 'minecraft:grass_block')

    def test_real_probe_preserves_obstacle_at_terrain_height_under_eaves(self):
        x, z = self.FRINGE
        states = {**self.states(), (x, 43, z): 'minecraft:stone'}
        obstacle = {(x, 44, z): 'minecraft:lantern'}
        world = self.world({**states, **obstacle})
        self.assertEqual(gl.surface_y(world, x, z), (54, 'brick_stairs'))
        self.assertEqual(gl.surface_y(world, x, z, top=53), (44, 'lantern'))

        plan, stats, _, _ = self.roof_plan(states, extra=obstacle)

        self.assertFalse(any((px, pz) == (x, z) for px, _y, pz in plan.cells))
        self.assertIn({'x': x, 'z': z, 'reason': 'structure build'}, stats['excluded_columns'])

    def test_owned_terrain_air_and_exposed_foundation_remain_protected(self):
        x, z = self.FRINGE
        for pos, state in (((x, 44, z), 'minecraft:smooth_stone'),
                           ((x, 44, z), 'minecraft:air'),
                           ((x, 42, z), 'minecraft:air'),
                           ((x, 40, z), 'minecraft:stone')):
            with self.subTest(pos=pos, state=state):
                plan, _, _, skipped = self.roof_plan({**self.states(), pos: state})
                self.assertFalse(any((px, pz) == (x, z) for px, _y, pz in plan.cells))
                self.assertGreater(skipped['structure build'], 0)

    def test_eaves_over_buried_fill_leave_obstacles_and_mapped_structures(self):
        x, z = self.FRINGE
        states = {**self.states(), (x, 43, z): 'minecraft:stone'}
        placeholder = {(x, 44, z): 'minecraft:black_concrete'}
        for vmap, extra in ((self.Osm(), {**placeholder, (x, 46, z): 'minecraft:lantern'}),
                            (self.Osm(bridge={self.FRINGE}), placeholder),
                            (self.Osm(tunnel={self.FRINGE}), placeholder)):
            with self.subTest(vmap=vmap, extra=extra):
                plan, _, _, skipped = self.roof_plan(states, extra=extra, vmap=vmap)
                self.assertFalse(any((px, pz) == (x, z) for px, _y, pz in plan.cells))
                self.assertGreater(skipped['structure build'], 0)

    def test_owned_interior_ceiling_is_not_a_roof_fringe(self):
        x, z = (6, 3)
        states = {(x, 54, z): self.ROOF}
        plan, _, _, _ = self.roof_plan(states)
        self.assertFalse(any((px, pz) == (x, z) for px, _y, pz in plan.cells))

    def test_missing_evidence_states_or_settlement_keep_conservative_exclusion(self):
        from unittest import mock
        x, z = self.FRINGE
        for missing in ('terrain', 'states', 'incomplete states', 'settlement'):
            with self.subTest(missing=missing):
                if missing == 'terrain':
                    with mock.patch.object(self, 'lidar', return_value=0):
                        plan, *_ = self.roof_plan()
                elif missing == 'states':
                    plan, *_ = self.run_plan(self.Osm(), self.world(self.states()), fp=self.BODY,
                                             settled_fp=self.BODY, owned=set(self.states()))
                else:
                    plan, *_ = self.roof_plan(settled=missing != 'settlement',
                                              owned={(x, 42, z)} if missing == 'incomplete states' else ())
                self.assertFalse(any((px, pz) == (x, z) for px, _y, pz in plan.cells))

    def test_water_obstacle_and_railway_under_roof_stay_protected(self):
        from unittest import mock
        x, z = self.FRINGE
        for obstacle in ('minecraft:water', 'minecraft:oak_fence',
                         'minecraft:oak_stairs[facing=east,half=bottom,waterlogged=true]'):
            with self.subTest(obstacle=obstacle):
                plan, *_ = self.roof_plan(extra={(x, 40, z): obstacle})
                self.assertFalse(any((px, pz) == (x, z) for px, _y, pz in plan.cells))
        with mock.patch.object(lc, 'railway_reserved_columns', return_value={self.FRINGE}):
            plan, *_ = self.roof_plan()
        self.assertFalse(any((px, pz) == (x, z) for px, _y, pz in plan.cells))

    def test_built_bridge_and_tunnel_preserve_reserved_volume_and_water(self):
        x, z = self.FRINGE
        states = {(x, 54, z): 'minecraft:oak_planks', (x, 45, z): 'minecraft:air'}
        for mapped in (self.Osm(bridge={self.FRINGE}), self.Osm(tunnel={self.FRINGE})):
            with self.subTest(mapped=mapped):
                plan, *_ = self.run_plan(mapped, self.world(states), owned_states=states)
                self.assertIn((x, 44, z), plan.cells)
                self.assertFalse(set(states) & set(plan.cells))
                wet = {**states, (x, 40, z): 'minecraft:water'}
                plan, *_ = self.run_plan(mapped, self.world(wet), owned_states=states)
                self.assertFalse(any((px, pz) == (x, z) for px, _y, pz in plan.cells))
        buried = {(x, 35, z): 'minecraft:stone', (x, 36, z): 'minecraft:air'}
        plan, *_ = self.run_plan(self.Osm(tunnel={self.FRINGE}), self.world(buried), owned_states=buried)
        self.assertIn((x, 44, z), plan.cells)
        self.assertFalse(set(buried) & set(plan.cells))

    def test_ground_after_surface_covered_passage_keeps_house_cover_and_bore(self):
        import numpy as np
        import structure_evidence as se
        import structure_feature as S
        from journal_testkit import JournalWorld

        ways = [{'osm_id': '1', 'points': [(2, 3), (12, 3)],
                 'tags': {'highway': 'footway', 'tunnel': 'yes', 'layer': '-1'}}]
        structure = se.to_dict(se.build_structures(ways)[0])
        spec = {'kind': 'structure', 'name': S.structure_name((0, 0), 1), 'cell': [0, 0], 'n': 1,
                'members': [{'structure': structure, 'params': {'headroom': 2, 'portal_len': 1}}]}
        terrain = np.full((24, 18), 40, dtype=np.int16)
        hm = {'x0': -4, 'z0': -4, 'terrain': terrain, 'h': terrain.copy(),
              'kind': np.zeros(terrain.shape, dtype=np.int16)}
        hm['h'][7:16, :] = 54
        hm['kind'][7:16, :] = 1
        cover = {(x, 54, z): self.ROOF for x in range(3, 12) for z in range(2, 5)}
        with JournalWorld() as jw:
            jw.build('house_a', 'feature', cover, cell=(0, 0))
            passage, doc = S.build(spec, jw.reg, hm)
            jw.build(spec['name'], 'feature', passage.cells, cell=(0, 0), meta=S.metadata(spec, doc))
            states = lc.neighbour_owned_states((0, 0))
            world = self.world({**cover, **passage.cells})
            mapped = self.Osm(tunnel={(x, 3) for x in range(2, 13)})
            plan, *_ = self.run_plan(mapped, world, owned_states=states)
        self.assertTrue(plan.cells)  # the surrounding ground still receives work
        self.assertFalse(set(plan.cells) & (set(cover) | set(passage.cells)))
        after = self.world({**cover, **passage.cells, **plan.cells})
        self.assertEqual({p: after.block(*p) for p in cover}, cover)
        self.assertEqual(after.block(7, 41, 3), 'minecraft:air')
        self.assertEqual(after.block(7, 43, 3), 'minecraft:stone_bricks')

    def test_unowned_obstacle_between_roof_and_owned_air_stays_excluded(self):
        x, z = self.FRINGE
        for roof_levels in ((54,), (54, 50), (54, 46)):
            for obstacle in ('minecraft:water', 'minecraft:oak_fence',
                             'minecraft:oak_stairs[facing=east,half=bottom,waterlogged=true]'):
                with self.subTest(roof_levels=roof_levels, obstacle=obstacle):
                    states = {**self.states(), (x, 45, z): 'minecraft:cave_air',
                              **{(x, y, z): self.ROOF for y in roof_levels}}
                    world = self.world({**states, (x, 48, z): obstacle})
                    self.assertEqual(gl.surface_y(world, x, z), (54, 'brick_stairs'))
                    plan, stats, _, skipped = self.roof_plan(states, extra={(x, 48, z): obstacle})
                    self.assertFalse(any((px, pz) == (x, z) for px, _y, pz in plan.cells))
                    reason = 'structure top oak_fence' if obstacle == 'minecraft:oak_fence' else 'water / bank'
                    self.assertGreater(skipped[reason], 0)
                    self.assertIn({'x': x, 'z': z, 'reason': reason}, stats['excluded_columns'])
                    if reason == 'water / bank':
                        self.assertFalse(any((px, pz) == (x - 1, z) for px, _y, pz in plan.cells))

    def test_both_builders_keep_roof_extent_ownership_readback_clashes_and_undo(self):
        from contextlib import redirect_stdout
        import io
        import feature_build as F
        import house_build as H
        from cell_journal import Build, Clash, Undo
        from feature_build_fixtures import build_spec
        from journal_testkit import JournalWorld
        from site_kit import Plan, World

        for kind in ('house', 'feature'):
            with self.subTest(kind=kind), JournalWorld() as jw, redirect_stdout(io.StringIO()):
                if kind == 'house':
                    group = {'nos': ['A'], 'front': 'N', 'mode': 'each'}
                    builder = H.Build.__new__(H.Build)
                    builder.groups = [group]
                    builder.houses = [H.House('A', self.BODY, group)]
                    builder.houses[0].b = 44
                    builder.owner = dict.fromkeys(self.BODY, 0)
                    builder.foreign, builder.shared = set(), set()
                    builder.spec = {'roofs': {'A': 'bricks'}, 'roof_pitch': {'A': 1}}
                    builder.p = Plan('house')
                    builder.shell(0, builder.houses[0])
                else:
                    builder = F.Build(build_spec(storeys=2, kind='pitched', material='brick', floor_y=44),
                                      footprints={'A': self.BODY}, world=self.world())
                    builder.foreign, builder.shared = set(), set()
                    builder.features[0].b = 44
                    builder.shell(0, builder.features[0])
                builder.roof()
                feature = builder.p
                x, z = self.FRINGE
                roof = {p: s for p, s in feature.cells.items() if (p[0], p[2]) == (x, z)}
                self.assertTrue(roof)
                self.assertTrue(any('stairs' in s or 'slab' in s for s in roof.values()))
                # cave_air is an intentional, journal-owned air state; ordinary air cancels.
                air = (x, min(p[1] for p in roof) - 1, z)
                feature.set(*air, 'cave_air')
                ground_y, footprint = jw.reg._feature_ground_plan(feature.cells)
                self.assertEqual(ground_y, 40)
                self.assertNotIn((x, z), footprint)
                lo, hi = feature.bounds()
                for pos in roof:
                    self.assertTrue(all(lo[i] <= pos[i] <= hi[i] for i in range(3)))
                ghost = {(gx, y, gz): 'minecraft:stone' for gx in range(-1, 17) for gz in range(-1, 9)
                         for y in range(1, 41)}
                ghost[(x, 40, z)] = 'minecraft:black_concrete'
                jw.build('ghost_0_0_ground', 'ghost-ground', ghost, cell=(0, 0))
                jw.build(feature.name, 'feature', feature.cells, strict=True, cell=(0, 0))
                states = jw.reg.owner_states([(0, 0)], exclude={'ghost_0_0_ground'})
                self.assertEqual(states[air], 'minecraft:cave_air')
                self.assertTrue(set(roof) <= set(states))
                self.assertEqual(jw.reg.recorded(feature.name), feature.cells)
                self.assertTrue(jw.reg.reconcile().clean)
                with self.assertRaises(Clash):
                    jw.reg.change(Build('clash', 'feature', {next(iter(roof)): 'minecraft:stone'}), jw.apply)
                ground, stats, _, _ = self.run_plan(self.Osm(), World(store=jw.blocks), fp=self.BODY,
                                                   settled_fp=self.BODY, owned_states=states)
                self.assertIn((x, 44, z), ground.cells)
                self.assertFalse(set(feature.cells) & set(ground.cells))
                self.assertEqual(stats['floating_columns'], [])
                jw.build('ground', 'ground', ground.cells, strict=True, cell=(0, 0))
                self.assertTrue(set(roof) <= set(jw.reg.owned(roof)))
                self.assertEqual(jw.blocks.read(air), 'minecraft:cave_air')
                pos = next(iter(roof))
                jw.blocks.write_many({pos: 'minecraft:stone'})
                self.assertFalse(jw.reg.reconcile().clean)
                jw.blocks.write_many(roof)
                self.assertTrue(jw.reg.reconcile().clean)
                jw.reg.change(Undo(feature.name), jw.apply)
                self.assertTrue(all(jw.blocks.read(p) == 'minecraft:air' for p in roof))
                self.assertEqual(jw.blocks.read(air), 'minecraft:air')
                self.assertEqual(jw.blocks.read((x, 44, z)), ground.cells[(x, 44, z)])


class TestMappedOutdoorSteps(SyntheticGroundBox, unittest.TestCase):
    """#294: ground-level highway=steps columns are surfaced at lidar height, stairs facing up the slope."""

    def test_steps_way_is_surfaced_at_lidar_height(self):
        plan, stats, kind, _ = self.run_plan(self.Osm(self.STEPS))
        self.assertEqual(stats['steps_surfaced'], len(self.STEPS))
        for (x, z) in self.STEPS:
            y = self.lidar(x, z)
            with self.subTest(x=x, z=z):
                self.assertEqual(kind[(x, z)], 'paving')
                self.assertIn((x, y, z), plan.cells)
                self.assertEqual(plan.cells[(x, y - 1, z)], 'minecraft:dirt')   # the hole below is filled
                self.assertNotIn((x, y + 1, z), plan.cells)
        self.assertEqual(plan.cells[(2, 48, 4)], 'minecraft:light_gray_concrete')

    def test_stairs_follow_rising_lidar_and_face_up_the_slope(self):
        plan, stats, _, _ = self.run_plan(self.Osm(self.STEPS))
        risers = {x for x in range(3, 12) if self.lidar(x, 0) > self.lidar(x - 1, 0)}
        self.assertEqual(risers, {4, 6, 8, 10})
        self.assertEqual(stats['steps_stairs'], len(risers) * 3)
        for (x, z) in self.STEPS:
            top = plan.cells[(x, self.lidar(x, z), z)]
            with self.subTest(x=x, z=z):
                if x in risers:
                    self.assertEqual(top, 'minecraft:polished_andesite_stairs[facing=east,half=bottom]')
                else:
                    self.assertEqual(top, 'minecraft:light_gray_concrete')

    def test_step_stairs_face_toward_the_higher_side_on_either_axis(self):
        ys = {(0, 0): 50, (0, 1): 49, (0, 2): 49, (5, 0): 49, (6, 0): 50, (7, 0): 50}
        got = gl.step_stairs({(0, 0): 'z', (0, 1): 'z', (6, 0): 'x', (7, 0): 'x'}, ys)
        self.assertEqual(got, {(0, 0): 'north', (6, 0): 'east'})

    def test_existing_step_stair_top_is_not_a_structure(self):
        stair = 'minecraft:polished_andesite_stairs[facing=east,half=bottom]'
        world = self.world({(4, 49, 4): stair})
        plan, _, _, skipped = self.run_plan(self.Osm(self.STEPS), world)
        self.assertFalse([r for r in skipped if 'structure top' in r])
        self.assertEqual(plan.cells[(4, 49, 4)], stair)

    def test_bridge_steps_leave_the_ground_below_surfaced(self):
        bridge = set(self.STEPS)
        plan, stats, _, skipped = self.run_plan(self.Osm(bridge=bridge))
        self.assertEqual(skipped['bridge / steps'], 0)
        self.assertEqual(stats['steps_surfaced'], 0)             # the raised steps themselves are not ground's
        self.assertEqual(stats['bridge_ground'], len(bridge))

    def test_steps_inside_a_footprint_are_skipped_and_named(self):
        fp = {q for q in self.STEPS if q[0] >= 8}
        plan, stats, _, skipped = self.run_plan(self.Osm(self.STEPS), fp=fp)
        self.assertEqual(skipped['steps: building footprint'], len(fp))
        self.assertEqual(stats['steps_surfaced'], len(self.STEPS) - len(fp))
        self.assertFalse(any((x, z) in fp for x, _, z in plan.cells))


if __name__ == '__main__':
    unittest.main()


class TestSettledFootprint(SyntheticGroundBox, unittest.TestCase):
    """Task 295: between the feature and the ground every column is accounted for."""

    FP = {(x, z) for x in range(4, 10) for z in range(2, 6)}     # a building outline in the synthetic box

    def test_unowned_column_of_a_settled_building_is_surfaced(self):
        plan, stats, _, skipped = self.run_plan(self.Osm(), fp=self.FP, settled_fp=self.FP)
        self.assertEqual(skipped['building footprint'], 0)
        self.assertEqual(stats['settled_footprint_surfaced'], len(self.FP))
        for x, z in self.FP:
            self.assertIn((x, self.lidar(x, z), z), plan.cells)

    def test_unsettled_building_outline_stays_skipped(self):
        plan, stats, _, skipped = self.run_plan(self.Osm(), fp=self.FP)
        self.assertEqual(skipped['building footprint'], len(self.FP))
        self.assertEqual(stats['settled_footprint_surfaced'], 0)
        self.assertFalse(any((x, z) in self.FP for x, _, z in plan.cells))

    def test_owned_column_of_a_settled_building_stays_skipped(self):
        owned = {(5, y, 3) for y in range(41, 60)}
        plan, _, _, skipped = self.run_plan(self.Osm(), fp=self.FP, settled_fp=self.FP, owned=owned)
        self.assertEqual(skipped['structure build'], 1)
        self.assertFalse(any((x, z) == (5, 3) for x, _, z in plan.cells))


class TestApplyReporting(unittest.TestCase):
    def test_apply_prints_exclusion_counts_and_saves_all_details(self):
        import io
        import json
        import tempfile
        from contextlib import redirect_stdout
        from pathlib import Path
        from unittest import mock
        from layer_reports import write_report

        excluded = [{'x': x, 'z': 0, 'reason': reason}
                    for reason in ('building footprint', 'water / bank', 'bridge / steps')
                    for x in range(20)]
        retained = [{'position': [x, 65, 0], 'reason': 'tree/decor mask'} for x in range(30)]
        stats = Counter(columns=1, top=1)
        stats['excluded_columns'] = excluded
        stats['retained_positions'] = retained
        items = [{'kind': 'cover', 'position': [x, 65, 0], 'block': 'short_grass'} for x in range(3000)]
        nested = {'planting': [{'plot': 'p', 'cover': len(items), 'items': items}],
                  'ground_texture': {'tufts': len(items), 'items': items},
                  'woodland_floor': {'podzol': len(items), 'items': items}}
        for key, full in nested.items():
            stats[key] = full
        skipped = Counter(item['reason'] for item in excluded)

        def plan_cell(cell, masked, owned, plan, world, **_ownership):
            plan.set(0, 64, 0, 'grass_block')
            return stats, [], {(0, 0): 'grass'}, skipped

        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(lc, 'MASK_DIR', Path(tmp) / 'no-masks'), \
                mock.patch.dict('os.environ', {'SITE_OWNER': 'test'}), \
                mock.patch('readiness_evidence.require_ready'), \
                mock.patch.object(gl, '_fresh_world') as fresh_world, \
                mock.patch.object(lc, 'load_masked_positions', return_value={}), \
                mock.patch.object(lc, 'neighbour_owned_states', return_value={}), \
                mock.patch.object(gl, 'plan_cell', side_effect=plan_cell), \
                mock.patch.object(gl, 'settled_footprint', return_value=set()), \
                mock.patch('site_kit.apply', return_value={'planned': 1, 'mismatches': 0}) as apply, \
                mock.patch.object(gl, 'report_journal_floats'), \
                mock.patch('layer_reports.write_report', side_effect=lambda n, r, **kw: write_report(n, r, Path(tmp), **kw)), \
                redirect_stdout(io.StringIO()) as output:
            self.assertEqual(gl.apply_cell((0, 0)), 0)
            saved = json.loads((Path(tmp) / 'cell_0_0_ground-report.json').read_text())

        self.assertEqual(saved['stats']['excluded_columns'], excluded)
        self.assertEqual(saved['stats']['retained_positions'], retained)
        for key, full in nested.items():
            self.assertEqual(saved['stats'][key], full)
        self.assertEqual(saved['skipped'], dict(skipped))
        self.assertEqual(saved['planned_positions'], 1)
        self.assertEqual(saved['conflicts'], [])
        self.assertIn('skipped: building footprint 20, water / bank 20, bridge / steps 20', output.getvalue())
        self.assertIn('full report:', output.getvalue())
        self.assertNotIn('excluded_columns', output.getvalue())
        self.assertNotIn('retained_positions', output.getvalue())
        self.assertIn("'planting': 1,", output.getvalue())
        self.assertIn("'ground_texture': {'tufts': 3000, 'items': 3000}", output.getvalue())
        self.assertIn("'woodland_floor': {'podzol': 3000, 'items': 3000}", output.getvalue())
        self.assertLess(len(output.getvalue()), 1000)
        self.assertLess(len(output.getvalue().splitlines()), 10)
        fresh_world.assert_called_once_with(strict=True)
        apply.assert_called_once()
        self.assertEqual(apply.call_args.args[0].cells, {(0, 64, 0): 'minecraft:grass_block'})


class TestBuriedFeatureBlock(SyntheticGroundBox, unittest.TestCase):
    """#297: a feature block buried under the lidar surface leaves the column the ground's above it."""

    STOOP = (10, 2)      # a feature's door stoop at y40 under a stale top at y46; lidar says y49
    CLEARED = (12, 2)    # the same stoop with the feature's own clearance air owned at y41-43
    TOPPED = (12, 5)     # a feature wall from y40 up through the surface: the structure's

    @staticmethod
    def lidar(x, z):
        return 49

    def world(self, extra=None):
        from block_store import MemoryBlocks
        from site_kit import World
        x0, z0, x1, z1 = self.BOX
        blocks = {(x, y, z): 'minecraft:stone' for x in range(x0 - 1, x1 + 2) for z in range(z0 - 1, z1 + 2)
                  for y in range(31, 40)}
        for x, z in (self.STOOP, self.CLEARED):
            blocks[(x, 40, z)] = 'minecraft:smooth_stone'
            blocks[(x, 46, z)] = 'minecraft:gray_concrete'          # stale ground top over air
        for y in range(40, 53):
            blocks[(self.TOPPED[0], y, self.TOPPED[1])] = 'minecraft:bricks'
        blocks.update(extra or {})
        return World(store=MemoryBlocks(blocks, default='air'))

    def owned(self):
        (sx, sz), (cx, cz), (tx, tz) = self.STOOP, self.CLEARED, self.TOPPED
        states = {(sx, 40, sz): 'minecraft:smooth_stone', (cx, 40, cz): 'minecraft:smooth_stone'}
        states.update({(cx, y, cz): 'minecraft:air' for y in (41, 42, 43)})
        states.update({(tx, y, tz): 'minecraft:bricks' for y in range(40, 53)})
        return states

    def test_railway_cut_column_is_not_refilled_above_buried_rails(self):
        from unittest import mock
        with mock.patch.object(lc, 'railway_reserved_columns', return_value={self.STOOP}):
            plan, _, _, _ = self.run_plan(self.Osm(), owned_states=self.owned())
        self.assertFalse(any((x, z) == self.STOOP for x, _y, z in plan.cells))

    def test_ground_fills_above_a_buried_feature_block(self):
        plan, stats, _, skipped = self.run_plan(self.Osm(), owned_states=self.owned())
        x, z = self.STOOP
        self.assertIn((x, 49, z), plan.cells)
        self.assertEqual([plan.cells.get((x, y, z)) for y in range(41, 49)], ['minecraft:dirt'] * 8)
        self.assertNotIn((x, 40, z), plan.cells)                    # the feature's stoop stays
        self.assertEqual(stats['floating_columns'], [])
        self.assertEqual(stats['above_buried_feature'], 2)

    def test_fill_never_overwrites_the_feature_s_owned_air(self):
        plan, stats, _, _ = self.run_plan(self.Osm(), owned_states=self.owned())
        x, z = self.CLEARED
        self.assertIn((x, 49, z), plan.cells)
        for y in (40, 41, 42, 43):
            self.assertNotIn((x, y, z), plan.cells)
        self.assertEqual([plan.cells.get((x, y, z)) for y in range(44, 49)], ['minecraft:dirt'] * 5)
        self.assertEqual(stats['floating_columns'], [])           # the ground answers above the feature only

    def test_a_column_with_a_feature_block_at_the_surface_is_skipped(self):
        plan, _, _, skipped = self.run_plan(self.Osm(), owned_states=self.owned())
        x, z = self.TOPPED
        self.assertFalse([p for p in plan.cells if (p[0], p[2]) == (x, z)])
        self.assertEqual(skipped['structure build'], 1)

    def test_without_owned_states_any_owned_solid_keeps_the_column(self):
        plan, _, _, skipped = self.run_plan(self.Osm(), owned=set(self.owned()))
        for x, z in (self.STOOP, self.CLEARED, self.TOPPED):
            self.assertFalse([p for p in plan.cells if (p[0], p[2]) == (x, z)])
        self.assertEqual(skipped['structure build'], 3)

    def test_owned_water_is_never_a_buried_floor(self):
        states = {(1, 40, 1): 'minecraft:water', (1, 39, 1): 'minecraft:smooth_stone', (2, 40, 2): 'minecraft:stone'}
        self.assertEqual(lc.owned_floors(states, {(1, 1), (2, 2)}), {(2, 2): 40})


class TestNeighbourCrownGround(SyntheticGroundBox, unittest.TestCase):
    """Task 803: a neighbour's tree crown does not keep the ground below it unbuilt."""

    Q = (0, 1)                                            # lidar terrain Y 48
    CROWN = (0, 52, 1)
    MASKED = {CROWN: 'trees -1,0'}

    def plan_over(self, states, masked):
        plan, _, _, skipped = self.run_plan(self.Osm(), world=self.world(states), owned_states=states,
                                            masked=masked)
        return plan, skipped

    def test_ground_is_built_under_the_crown_and_the_crown_is_left(self):
        for block in ('minecraft:oak_leaves[persistent=true]', 'minecraft:oak_log[axis=y]'):
            with self.subTest(block=block):
                plan, skipped = self.plan_over({self.CROWN: block}, self.MASKED)
                self.assertEqual(skipped.get('structure build', 0), 0)
                self.assertIn((0, 48, 1), plan.cells)
                self.assertNotIn(self.CROWN, plan.cells)

    def test_a_structure_block_keeps_its_column(self):
        roof = {self.CROWN: 'minecraft:stone_bricks'}
        for states, masked in ((roof, {}), (roof, self.MASKED),
                               ({self.CROWN: 'minecraft:oak_leaves', (0, 55, 1): 'minecraft:stone_bricks'},
                                self.MASKED),
                               ({(0, 48, 1): 'minecraft:oak_log'}, {(0, 48, 1): 'trees -1,0'})):
            with self.subTest(states=states, masked=masked):
                _, skipped = self.plan_over(states, masked)
                self.assertEqual(skipped['structure build'], 1)


class TestDoorwayGround(SyntheticGroundBox, unittest.TestCase):
    BODY = {(x, z) for x in range(4, 11) for z in range(2, 6)}

    @staticmethod
    def lidar(x, z):
        return 47

    def test_landed_legacy_feature_keeps_each_leafs_headroom_sill_and_support(self):
        from contextlib import redirect_stdout
        from io import StringIO
        from unittest import mock
        import feature_build as F
        from feature_build_fixtures import _entrance_row, build_spec
        from journal_testkit import JournalWorld
        from site_kit import World

        doors = [_entrance_row(leaves=2, at=[7, 5])]
        spec = build_spec(storeys=2, floor_y=44)
        spec['facade_plan'] = {'A': {'faces': {}, 'entrances': doors}}
        margin = (4, 6)
        supports = {(x, x + 36, 6): 'minecraft:stone' for x in (6, 7, 8)}
        with JournalWorld() as jw, redirect_stdout(StringIO()):
            world = World(store=jw.blocks)
            jw.blocks.write_many({(x, 40, z): 'minecraft:stone' for x in range(16) for z in range(8)})
            jw.blocks.write_many(supports)
            builder = F.Build(spec, footprints={'A': self.BODY}, world=world)
            builder.foreign, builder.shared = set(), set()
            house = builder.features[0]
            house.b = 44
            builder.shell(0, house)
            # Leaves at different heights: builds from before #669 still stand in the world.
            for x, hinge in ((7, 'left'), (8, 'right')):
                builder._set_door_leaf((x, 5), 'S', 'iron_door', hinge, x + 37)
            builder.roof()
            feature = builder.p
            feature.set(margin[0], 47, margin[1], 'cave_air')
            jw.build(feature.name, 'feature', feature.cells, cell=(0, 0), strict=True)
            recorded = jw.reg.recorded(feature.name)
            self.assertEqual(jw.reg.entries(plan=feature.name)[0].meta, {'covered_features': {}})
            leaves = sorted((x, y, z) for (x, y, z), b in recorded.items() if 'half=lower' in b
                            and 'iron_door' in b)
            self.assertEqual(len(leaves), 2)
            (x0, y0, z0), (x1, y1, z1) = leaves
            self.assertEqual((x1 - x0, y1 - y0, z1 - z0), (1, 1, 0))

            states = lc.neighbour_owned_states((0, 0))
            adjacent = (x1 + 1, z1 + 1)
            mapped = self.Osm()
            mapped.kind.update({q: 'tarmac' for q in (adjacent, margin)})
            mapped.pri.update({q: gl.PRI['service'] for q in (adjacent, margin)})
            plan, *_ = self.run_plan(mapped, world, fp=self.BODY, settled_fp=self.BODY, owned_states=states,
                                     doorway_sills=gl.landed_doorway_sills((0, 0), states))
            for x, y, z in leaves:
                sill, support = (x, y - 1, z + 1), (x, y - 2, z + 1)
                opening = {(x, yy, z + dz) for yy in (y, y + 1) for dz in (-1, 1)}
                self.assertEqual(states[sill], 'minecraft:smooth_stone')
                self.assertEqual(world.block(*support), 'minecraft:stone')
                for pos in opening:
                    self.assertEqual(recorded[pos], 'minecraft:air')
                    self.assertNotIn(pos, states)
                self.assertEqual(({sill, support} | opening) & set(plan.cells), set())
            self.assertEqual(plan.cells[adjacent[0], 47, adjacent[1]], 'minecraft:gray_concrete')
            self.assertEqual(plan.cells[margin[0], 46, margin[1]], 'minecraft:gray_concrete')

    def test_squared_shop_uses_its_own_opening_and_neighbour_owned_margin_can_surface(self):
        from journal_testkit import JournalWorld
        from site_kit import World

        footprint = {(x, z) for x in range(5, 9) for z in (2, 3)} | {(6, 7)}
        door = 'minecraft:oak_door[facing=north,half=lower,hinge=left,open=false]'
        feature = {(6, 44, 6): 'minecraft:smooth_stone', (6, 44, 4): 'minecraft:smooth_stone'}
        for x in (6, 7):
            feature[(x, 45, 5)] = door
            feature[(x, 46, 5)] = door.replace('lower', 'upper')
            for y in (45, 46):
                feature[(x, y, 6)] = 'minecraft:air'
        with JournalWorld() as jw:
            jw.blocks.write_many({(x, 40, z): 'minecraft:stone' for x in range(16) for z in range(8)})
            jw.build('shop', 'feature', feature, cell=(0, 0), strict=True)
            jw.build('neighbour', 'feature', {(7, 44, 6): 'minecraft:smooth_stone'}, cell=(0, 0), strict=True)
            states = lc.neighbour_owned_states((0, 0))
            sills = gl.landed_doorway_sills((0, 0), states)
            self.assertEqual(sills, {(6, 6): {44}})
            plan, *_ = self.run_plan(self.Osm(), World(store=jw.blocks), fp=footprint, settled_fp=footprint,
                                     owned_states=states, doorway_sills=sills)
            self.assertNotIn((6, 45, 6), plan.cells)
            self.assertNotIn((6, 46, 6), plan.cells)
            self.assertIn((7, 47, 6), plan.cells)

    def doorway_world(self, jw, ground=None, ground_name='box_ground'):
        """A landed door with a sill at (6, 44, 6), then a landed ground pass writing ``ground``."""
        door = 'minecraft:oak_door[facing=north,half=lower,hinge=left,open=false]'
        feature = {(6, 44, 6): 'minecraft:smooth_stone', (6, 45, 5): door,
                   (6, 46, 5): door.replace('lower', 'upper'),
                   (6, 45, 6): 'minecraft:air', (6, 46, 6): 'minecraft:air'}
        jw.blocks.write_many({(x, 40, z): 'minecraft:stone' for x in range(16) for z in range(8)})
        jw.build('shop', 'feature', feature, cell=(0, 0), strict=True)
        if ground:
            jw.build(ground_name, 'ground', ground, cell=(0, 0), strict=True)

    def plan_doorway(self, jw, masked=()):
        """Plan ground through the shared dry/live entry point, on the synthetic box."""
        from types import SimpleNamespace
        from unittest import mock
        from site_kit import Plan, World

        footprint = {(6, 4), (6, 5)}
        plan, real = Plan('box_ground'), gl.plan_cell
        with mock.patch('osm_footprints.OSMIndex', return_value=SimpleNamespace(cells=lambda: footprint)), \
                mock.patch.object(gl.cellmath, 'bounds', side_effect=self.box), \
                mock.patch.object(gl, 'stitch_seams', return_value=0), \
                mock.patch.object(gl, 'plan_name', return_value='box_ground'), \
                mock.patch.object(gl, 'settled_footprint', return_value=footprint), \
                mock.patch.object(gl.lc, 'load_masked_positions', return_value=dict.fromkeys(masked, 'decor 0,0')), \
                mock.patch.object(gl, 'plan_cell', side_effect=lambda *a, **k: real(
                    *a, evidence=self.ground_evidence(self.Osm()), **k)), \
                mock.patch('structure_feature.landed_bridge_columns', return_value=set()):
            _, _, (stats, conflicts, *_) = gl._plan_ground((0, 0), plan, World(store=jw.blocks))
        self.assertEqual(conflicts, [])
        return plan, stats

    def test_ground_keeps_headroom_over_a_door_step_below_the_road(self):
        from unittest import mock
        from journal_testkit import JournalWorld
        from site_kit import World

        # #742: the door floor (y46) is one below the mapped ground (y47); its steps are level with it.
        door = 'minecraft:oak_door[facing=north,half=lower,hinge=left,open=false]'
        stair = 'minecraft:stone_stairs[facing=north,half=bottom]'
        flights = {'stair beside the sill': {(6, 46, 7): stair},
                   'lowered ledge before the stair': {(6, 46, 7): 'minecraft:stone', (6, 46, 8): stair}}
        headroom = [(6, y, 7) for y in (47, 48)]
        for name, flight in flights.items():
            own = mock.patch.object(gl.lc, 'ignored_builds', return_value=frozenset({'box_ground'}))
            with self.subTest(name), own, JournalWorld() as jw:
                jw.blocks.write_many({(x, 40, z): 'minecraft:stone' for x in range(16) for z in range(8)})
                jw.build('shop', 'feature', {(6, 46, 6): 'minecraft:smooth_stone', (6, 47, 5): door,
                                             (6, 48, 5): door.replace('lower', 'upper'), **flight},
                         cell=(0, 0), strict=True)
                plan, _ = self.plan_doorway(jw)
                self.assertFalse([p for p in plan.cells if (p[0], p[2]) == (6, 7)])
                self.assertIn((8, 47, 7), plan.cells)

                # an earlier apply paved over the step: the next one opens it again
                jw.build('box_ground', 'ground', {headroom[0]: 'minecraft:light_gray_concrete'},
                         cell=(0, 0), strict=True)
                again, stats = self.plan_doorway(jw)
                self.assertEqual({p: b for p, b in again.cells.items() if (p[0], p[2]) == (6, 7)},
                                 {headroom[0]: 'minecraft:air'})
                self.assertEqual(stats['doorway_cleared'], 1)
                jw.build('box_ground', 'ground', again.cells, cell=(0, 0), strict=True)
                world = World(store=jw.blocks)
                self.assertEqual([lc.full(world.block(*p)) for p in headroom], ['minecraft:air'] * 2)
                self.assertEqual(lc.full(world.block(6, 46, 7)), flight[(6, 46, 7)])

    def test_ground_keeps_the_approach_step_out_lowers_into_higher_ground(self):
        from types import SimpleNamespace
        from unittest import mock
        from block_store import MemoryBlocks
        from journal_testkit import JournalWorld
        from site_kit import World
        import stoop

        # #742: blocks from the real stoop.step_out, door floor y46 below mapped ground y47. It cuts
        # columns that hold no step (and, for ledge_stair, a stair facing away from the door).
        door = 'minecraft:oak_door[facing=south,half=lower,hinge=left,open=false]'
        ghost = {(x, y, z): 'minecraft:gray_concrete' for x in range(16) for z in range(16) for y in range(40, 48)}
        cases = {'lowered, no stair': (False, 4, {}),
                 'ledge stair': (True, 13, {(6, 47, 8): 'minecraft:stone_stairs[facing=south,half=bottom]'})}
        for name, (ledge_stair, step_max, ledge) in cases.items():
            placed = {}
            build = SimpleNamespace(live=World(store=MemoryBlocks(ghost)), owner={}, foreign=set(),
                                    p=SimpleNamespace(cells={}),
                                    spec={'step_max': step_max, 'ledge_stair': ledge_stair})
            stoop.step_out(build, (6, 3), 'S', 46, lambda x, y, z, st: placed.__setitem__((x, y, z), lc.full(st)))
            self.assertEqual({p: placed.get(p) for p in ledge}, ledge)
            lowered = [(6, z) for z in range(4, 8)]
            own = mock.patch.object(gl.lc, 'ignored_builds', return_value=frozenset({'box_ground'}))
            tall = mock.patch.object(self, 'BOX', (0, 0, 15, 15))
            with self.subTest(name), own, tall, JournalWorld() as jw:
                jw.blocks.write_many(ghost)
                jw.build('shop', 'feature', {(6, 46, 3): 'minecraft:smooth_stone', (6, 47, 2): door,
                                             (6, 48, 2): door.replace('lower', 'upper'), **placed},
                         cell=(0, 0), strict=True)
                plan, _ = self.plan_doorway(jw)
                self.assertFalse([p for p in plan.cells if (p[0], p[2]) in lowered])
                world = World(store=jw.blocks)
                self.assertEqual([lc.full(world.block(x, 47, z)) for x, z in lowered], ['minecraft:air'] * 4)
                for pos, state in ledge.items():
                    self.assertNotIn(pos, plan.cells)
                    self.assertEqual(lc.full(world.block(*pos)), state)

    def test_ground_clears_a_surface_left_high_above_a_door_step(self):
        from unittest import mock
        from journal_testkit import JournalWorld

        # #742: mapped ground stood three above the tread, so the old surface sits above the headroom.
        door = 'minecraft:oak_door[facing=north,half=lower,hinge=left,open=false]'
        old = {(6, y, 7): 'minecraft:light_gray_concrete' for y in (45, 46, 47)}
        own = mock.patch.object(gl.lc, 'ignored_builds', return_value=frozenset({'box_ground'}))
        with own, JournalWorld() as jw:
            jw.blocks.write_many({(x, 40, z): 'minecraft:stone' for x in range(16) for z in range(8)})
            jw.build('shop', 'feature', {(6, 45, 6): 'minecraft:smooth_stone', (6, 46, 5): door,
                                         (6, 47, 5): door.replace('lower', 'upper'),
                                         (6, 44, 7): 'minecraft:stone_stairs[facing=north,half=bottom]'},
                     cell=(0, 0), strict=True)
            jw.build('box_ground', 'ground', old, cell=(0, 0), strict=True)
            plan, _ = self.plan_doorway(jw)
            self.assertEqual({p: b for p, b in plan.cells.items() if (p[0], p[2]) == (6, 7)},
                             dict.fromkeys(old, 'minecraft:air'))

    def test_ground_clears_its_own_leftovers_from_a_doorway_once(self):
        from journal_testkit import JournalWorld
        from site_kit import World

        leftovers = {(6, 45, 6): 'minecraft:gray_concrete', (6, 46, 6): 'minecraft:gray_concrete'}
        with JournalWorld() as jw:
            self.doorway_world(jw, leftovers)
            plan, stats = self.plan_doorway(jw)
            self.assertEqual({p: b for p, b in plan.cells.items() if (p[0], p[2]) == (6, 6)},
                             dict.fromkeys(leftovers, 'minecraft:air'))
            self.assertEqual(stats['doorway_cleared'], 2)
            self.assertIn((8, 47, 6), plan.cells)

            jw.build('box_ground', 'ground', plan.cells, cell=(0, 0), strict=True)
            world = World(store=jw.blocks)
            self.assertEqual(lc.full(world.block(6, 45, 6)), 'minecraft:air')
            self.assertEqual(lc.full(world.block(6, 44, 6)), 'minecraft:smooth_stone')
            again, stats = self.plan_doorway(jw)
            self.assertFalse([p for p in again.cells if (p[0], p[2]) == (6, 6)])
            self.assertEqual(stats['doorway_cleared'], 0)

    def test_ground_leaves_doorway_blocks_it_does_not_own_or_that_changed(self):
        from journal_testkit import JournalWorld

        pos = (6, 45, 6)

        def clean(jw):
            self.doorway_world(jw)

        def unowned(jw):
            self.doorway_world(jw)
            jw.blocks.write_many({pos: 'minecraft:gray_concrete'})

        def drifted(jw):
            self.doorway_world(jw, {pos: 'minecraft:gray_concrete'})
            jw.blocks.write_many({pos: 'minecraft:oak_planks'})

        def other_ground(jw):
            self.doorway_world(jw, {pos: 'minecraft:gray_concrete'}, ground_name='next_ground')

        def decor(jw):
            self.doorway_world(jw, {(12, 41, 2): 'minecraft:dirt'})
            jw.build('box_decor', 'decor', {pos: 'minecraft:lantern'}, cell=(0, 0), strict=True)

        for setup in (clean, unowned, drifted, other_ground, decor):
            with self.subTest(setup.__name__), JournalWorld() as jw:
                setup(jw)
                plan, stats = self.plan_doorway(jw)
                self.assertFalse([p for p in plan.cells if (p[0], p[2]) == (6, 6)])
                self.assertEqual(stats['doorway_cleared'], 0)

    def test_ground_leaves_a_masked_doorway_block(self):
        from journal_testkit import JournalWorld

        with JournalWorld() as jw:
            self.doorway_world(jw, {(6, 45, 6): 'minecraft:gray_concrete'})
            plan, stats = self.plan_doorway(jw, masked=[(6, 45, 6)])
            self.assertNotIn((6, 45, 6), plan.cells)
            self.assertEqual(stats['doorway_cleared'], 0)


class TestRegisteredAerial(unittest.TestCase):
    """Registered user aerials (Google 3D render) as a higher-priority colour source (I-042/I-057)."""

    def test_registered_green_is_lawn_but_same_colour_as_mosaic_is_not(self):
        import ground_sources as gs
        green = (0.35, 0.49, 0.38)                                   # Google lawn beside Building 2
        self.assertEqual(gs.aerial_class(gs.RegRGB(green)), 'lawn')
        self.assertNotEqual(gs.aerial_class(green), 'lawn')          # mosaic thresholds untouched (hue > 110)
        self.assertEqual(gs.aerial_class((0.64, 0.60, 0.54)), 'lawn')
        self.assertEqual(gs.aerial_class((0.84, 0.76, 0.69)), 'brick')

    def test_registered_paving_roof_and_brick(self):
        import ground_sources as gs
        R = gs.RegRGB
        self.assertEqual(gs.aerial_class(R((0.85, 0.81, 0.77))), 'light')    # cream promenade (hue 28, s 0.10)
        self.assertEqual(gs.aerial_class(R((0.93, 0.95, 0.96))), 'light')    # white roof / neutral paving
        self.assertEqual(gs.aerial_class(R((0.79, 0.56, 0.55))), 'brick')    # salmon block paving
        self.assertEqual(gs.aerial_class(R((0.72, 0.64, 0.66))), 'brick')    # pale pink block paving
        self.assertEqual(gs.aerial_class(R((0.44, 0.49, 0.61))), 'shade')    # leaning blue roof: ground unseen
        self.assertEqual(gs.aerial_class(R((0.1, 0.1, 0.1))), 'dark')


class TestFloatingSurface(SyntheticGroundBox, unittest.TestCase):
    """#296: ground fills under its surface down to solid ground, never just to a live top that floats."""

    FLOAT = (5, 3)       # a stale surface at y49 over air down to the ghost stone top at y36
    REMNANT = (8, 4)     # a stale three-block remnant at y47-49 over the same void
    PLAIN = (2, 2)       # live top is the ghost stone at y36

    @staticmethod
    def lidar(x, z):
        return 49

    def world(self, extra=None):
        from block_store import MemoryBlocks
        from site_kit import World
        x0, z0, x1, z1 = self.BOX
        blocks = {(x, y, z): 'minecraft:stone' for x in range(x0 - 1, x1 + 2) for z in range(z0 - 1, z1 + 2)
                  for y in range(31, 37)}
        blocks[(self.FLOAT[0], 49, self.FLOAT[1])] = 'minecraft:light_gray_concrete'
        for y in (47, 48, 49):
            blocks[(self.REMNANT[0], y, self.REMNANT[1])] = 'minecraft:stone'
        blocks.update(extra or {})
        return World(store=MemoryBlocks(blocks, default='air'))

    def test_rise_of_twelve_or_more_is_filled_down_to_solid(self):
        plan, stats, _, _ = self.run_plan(self.Osm())
        for x, z in (self.FLOAT, self.REMNANT, self.PLAIN):
            with self.subTest(x=x, z=z):
                self.assertIn((x, 49, z), plan.cells)
                for y in range(37, 49):
                    self.assertEqual(plan.cells.get((x, y, z)), 'minecraft:dirt', y)
                self.assertNotIn((x, 36, z), plan.cells)
        self.assertEqual(stats['floating_columns'], [])
        self.assertEqual(stats['filled_under_floating_top'], 12 + 12)   # both stale columns, y37..48

    def test_support_needs_a_run_of_ground_not_a_remnant(self):
        col = {y: 'minecraft:stone' for y in [*range(31, 37), 47, 48, 49]}
        block = lambda x, y, z: col.get(y)   # noqa: E731
        self.assertEqual(lc.support_y(block, 0, 50, 0), 36)
        self.assertEqual(lc.support_y(lambda x, y, z: None, 0, 50, 0), None)
        self.assertEqual(lc.support_y(lambda x, y, z: 'minecraft:stone' if y <= 32 else None, 0, 50, 0), 32)

    def test_surface_on_the_probe_floor_rests_on_the_baseline(self):
        """A surface at the lowest probed y has nothing readable below it; that is not a float."""
        floor_y = lc.probe_y_range()[0]
        stone = lambda x, y, z: 'minecraft:stone' if y <= floor_y else None   # noqa: E731
        self.assertEqual(lc.support_y(stone, 0, floor_y, 0), floor_y - 1)
        self.assertEqual(gl.floating_tops({}, stone, {(0, 0): floor_y}), [])
        # one block up the run is still read, and a column with nothing at all still floats
        self.assertEqual(lc.support_y(stone, 0, floor_y + 1, 0), floor_y)
        self.assertEqual(lc.support_y(lambda x, y, z: None, 0, floor_y + 1, 0), None)
        self.assertEqual(len(gl.floating_tops({}, lambda *_: None, {(0, 0): floor_y + 1})), 1)

    def test_guard_fires_on_a_surface_left_floating(self):
        world = self.world()
        x, z = self.FLOAT
        top_only = {(x, 49, z): 'minecraft:light_gray_concrete'}
        got = gl.floating_tops(top_only, world.block, {(x, z): 49})
        self.assertEqual(got, [{'x': x, 'z': z, 'surface_y': 49, 'support_y': 36, 'air': 12}])
        filled = {**top_only, **{(x, y, z): 'minecraft:dirt' for y in range(37, 49)}}
        self.assertEqual(gl.floating_tops(filled, world.block, {(x, z): 49}), [])
        self.assertEqual(len(gl.floating_tops({}, lambda *_: None, {(x, z): 49})), 1)   # nothing holds it up

    def test_guard_reports_when_an_owned_position_blocks_the_fill(self):
        x, z = self.FLOAT
        owned_air = {(x, 40, z)}
        from types import SimpleNamespace
        from unittest import mock
        from site_kit import Plan
        x0, z0, x1, z1 = self.BOX
        cols = [(a, b) for a in range(x0 - 4, x1 + 5) for b in range(z0 - 4, z1 + 5)]
        ev = {'vmap': self.Osm(), 'rgb': {q: (.64, .60, .54) for q in cols},
              'private_frontage': set(), 'frontage_route': set(), 'forecourt': set(), 'pavement': set(),
              'unmapped_paving': {}, 'path_widen': {}, 'hardstanding': {}, 'pale_ground': set(), 'frontages': [], 'plots': ({}, {}, {}, SimpleNamespace(cells=lambda: {})), 'segments': {},
              'lidar_maps': SimpleNamespace(get=lambda a, b, field='h': 49)}
        with mock.patch('osm_footprints.OSMIndex', return_value=SimpleNamespace(cells=lambda: set())), \
                mock.patch.object(gl.cellmath, 'bounds', side_effect=lambda c, m=0: (x0 - m, z0 - m, x1 + m, z1 + m)), \
                mock.patch.object(gl, 'stitch_seams', return_value=0), \
                mock.patch.object(lc, 'owned_air_ceilings', return_value=(set(), {})):
            stats, *_ = gl.plan_cell((0, 0), {}, owned_air, Plan('t'), self.world(), evidence=ev)
        self.assertEqual([(r['x'], r['z'], r['air']) for r in stats['floating_columns']], [(x, z, 1)])

    def test_apply_refuses_a_floating_plan(self):
        import io
        from contextlib import redirect_stdout
        from pathlib import Path
        from unittest import mock
        stats = Counter(columns=1, top=1)
        stats['floating_columns'] = [{'x': 0, 'z': 0, 'surface_y': 49, 'support_y': 36, 'air': 12}]

        def plan_cell(cell, masked, owned, plan, world, **_ownership):
            plan.set(0, 49, 0, 'grass_block')
            return stats, [], {(0, 0): 'grass'}, Counter()

        with mock.patch.dict('os.environ', {'SITE_OWNER': 'test'}), \
                mock.patch.object(lc, 'MASK_DIR', Path('/nonexistent-ground-masks')), \
                mock.patch('readiness_evidence.require_ready'), \
                mock.patch.object(gl, '_fresh_world'), \
                mock.patch.object(lc, 'load_masked_positions', return_value={}), \
                mock.patch.object(lc, 'neighbour_owned_states', return_value={}), \
                mock.patch.object(gl, 'plan_cell', side_effect=plan_cell), \
                mock.patch.object(gl, 'settled_footprint', return_value=set()), \
                mock.patch('layer_reports.write_report'), \
                mock.patch('site_kit.apply') as apply, \
                redirect_stdout(io.StringIO()) as output:
            self.assertEqual(gl.apply_cell((0, 0)), 1)
        apply.assert_not_called()
        self.assertIn('REFUSED: 1 ground surface(s) would float', output.getvalue())

    def test_apply_refuses_a_plan_that_lands_on_a_mask(self):
        """A finished plan that touches a mask is refused before apply."""
        import io
        import tempfile
        from contextlib import redirect_stdout
        from pathlib import Path
        from unittest import mock
        from pass_mask import build_mask, write_mask

        stats = Counter(columns=1, top=1)

        def plan_cell(cell, masked, owned, plan, world, **_ownership):
            plan.set(0, 64, 0, 'grass_block')
            return stats, [], {(0, 0): 'grass'}, Counter()

        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.dict('os.environ', {'SITE_OWNER': 'test'}), \
                mock.patch.object(lc, 'MASK_DIR', Path(tmp)), \
                mock.patch('readiness_evidence.require_ready'), \
                mock.patch.object(gl, '_fresh_world'), \
                mock.patch.object(lc, 'load_masked_positions', return_value={}), \
                mock.patch.object(lc, 'neighbour_owned_states', return_value={}), \
                mock.patch.object(gl, 'plan_cell', side_effect=plan_cell), \
                mock.patch.object(gl, 'settled_footprint', return_value=set()), \
                mock.patch('layer_reports.write_report'), \
                mock.patch('site_kit.apply') as apply, \
                redirect_stdout(io.StringIO()) as output:
            mask = build_mask('decor', (0, 0), 'unit', {(0, 64, 0): 'minecraft:oak_fence'}, lambda _p: True)
            write_mask(mask, Path(tmp))
            self.assertEqual(gl.apply_cell((0, 0)), 1)
        apply.assert_not_called()
        self.assertIn('REFUSED: 1 mask conflict', output.getvalue())


class TestBridgeTunnelAndCavity(SyntheticGroundBox, unittest.TestCase):
    """Task 298: no hole under a mapped bridge, none under a crust; the surface above a tunnel is ground."""

    LIDAR = 44

    def lidar(self, x, z):
        return self.LIDAR

    def world(self, extra=None, crust=False, ghost_top=36):
        """Ghost stone y1..``ghost_top`` everywhere (as ``lidar_ghost`` fills it); with ``crust`` another run
        at y49-52 (cavity y37..48)."""
        from block_store import MemoryBlocks
        from site_kit import World
        x0, z0, x1, z1 = self.BOX
        blocks = {}
        for x in range(x0 - 1, x1 + 2):
            for z in range(z0 - 1, z1 + 2):
                blocks.update({(x, y, z): 'minecraft:stone' for y in range(1, ghost_top + 1)})
                if crust:
                    blocks.update({(x, y, z): 'minecraft:stone' for y in range(49, 53)})
        blocks.update(extra or {})
        return World(store=MemoryBlocks(blocks, default='air'))

    DECK = {(x, z) for x in range(4, 9) for z in range(2, 6)}

    def test_bridge_column_gets_ground_at_lidar_terrain_height(self):
        plan, stats, _, skipped = self.run_plan(self.Osm(bridge=self.DECK))
        self.assertEqual(skipped['bridge / steps'], 0)
        self.assertEqual(stats['bridge_ground'], len(self.DECK))
        for x, z in self.DECK:
            with self.subTest(x=x, z=z):
                self.assertIn((x, 44, z), plan.cells)
                self.assertEqual(plan.cells[(x, 37, z)], 'minecraft:dirt')     # solid from the ghost top to it
                self.assertNotIn((x, 45, z), plan.cells)

    def test_bridge_over_a_mapped_stream_is_still_ground(self):
        stream = {(6, z) for z in range(0, 8)}
        plan, _, _, skipped = self.run_plan(self.Osm(bridge=self.DECK, water_line=stream))
        self.assertIn((6, 44, 3), plan.cells)                                   # under the deck: ground
        self.assertNotIn((6, 44, 0), plan.cells)                                # the open stream keeps its bank
        self.assertEqual(skipped['water / bank'], len({q for q in
                         {(x + a, z + b) for x, z in stream for a in (-1, 0, 1) for b in (-1, 0, 1)}
                         if 0 <= q[0] <= 15 and 0 <= q[1] <= 7} - self.DECK))

    def test_bridge_over_built_water_is_not_surfaced(self):
        water = {(x, z): 'minecraft:water' for x, z in ((6, 3), (6, 4))}
        world = self.world({(x, 36, z): b for (x, z), b in water.items()})
        plan, _, _, skipped = self.run_plan(self.Osm(bridge=self.DECK), world)
        self.assertFalse(any((x, z) in {(6, 3), (6, 4)} for x, _, z in plan.cells))
        self.assertGreater(skipped['water / bank'], 0)

    def test_tunnel_column_is_surfaced(self):
        tunnel = {(x, 3) for x in range(2, 12)}
        plan, stats, _, skipped = self.run_plan(self.Osm(tunnel=tunnel))
        self.assertEqual(skipped['bridge / steps'], 0)
        self.assertEqual(stats['tunnel_ground'], len(tunnel))
        self.assertEqual(stats['bridge_ground'], 0)
        for x, z in tunnel:
            self.assertIn((x, 44, z), plan.cells)

    def test_cavity_under_a_crust_is_filled_and_the_crust_kept(self):
        self.LIDAR = 54
        plan, stats, _, _ = self.run_plan(self.Osm(), self.world(crust=True))
        for x, z in ((3, 3), (9, 5)):
            with self.subTest(x=x, z=z):
                for y in range(37, 49):
                    self.assertEqual(plan.cells[(x, y, z)], 'minecraft:dirt')
                self.assertEqual(plan.cells[(x, 53, z)], 'minecraft:dirt')
                self.assertNotIn((x, 49, z), plan.cells)                        # the crust is not rewritten
                self.assertNotIn((x, 36, z), plan.cells)
        self.assertEqual(stats['cavity_columns'], 16 * 8)
        self.assertEqual(stats['cavity_filled'], 16 * 8 * 12)
        self.assertEqual(stats['floating_columns'], [])

    def test_no_cavity_means_nothing_filled(self):
        self.LIDAR = 54
        _, stats, _, _ = self.run_plan(self.Osm(), self.world(ghost_top=52))
        self.assertEqual(stats['cavity_filled'], 0)

    def test_feature_owned_air_in_a_cavity_is_left_alone(self):
        self.LIDAR = 54
        owned = {(3, y, 3) for y in (40, 41)}
        states = {p: 'minecraft:air' for p in owned}                           # a feature's own clear
        plan, stats, _, _ = self.run_plan(self.Osm(), self.world(crust=True), owned_states=states)
        self.assertFalse({(3, 40, 3), (3, 41, 3)} & set(plan.cells))            # never planned over a feature's air
        self.assertIn((4, 40, 3), plan.cells)                                  # the next column's cavity still is

    def test_hollow_ys_lists_air_under_the_support_down_to_the_floor(self):
        solid = {y for y in list(range(1, 37)) + list(range(49, 53))}

        def block(x, y, z):
            return 'minecraft:stone' if y in solid else 'minecraft:air'
        self.assertEqual(gl.hollow_ys(block, 0, 0, 52), list(range(37, 49)))
        self.assertEqual(gl.hollow_ys(block, 0, 0, 52, owned_floor=40), list(range(41, 49)))
        self.assertEqual(gl.hollow_ys(block, 0, 0, None), [])
        self.assertEqual(gl.hollow_ys(block, 0, 0, 36), [])                    # solid all the way down


class GroundEntryPoints(SyntheticGroundBox):
    """Plans the synthetic cell from a real journal through both the dry run and the apply."""

    @staticmethod
    def lidar(x, z):
        return 44

    def ground_entry_points(self, journal, vmap, footprint=frozenset(), *, settled=None, buildings=()):
        from contextlib import redirect_stdout
        from io import StringIO
        from types import SimpleNamespace
        from unittest import mock
        from site_kit import World

        evidence = self.ground_evidence(vmap)
        planned = []
        plan_cell = gl.plan_cell

        def plan_with_evidence(cell, masked, owned, plan, world, **ownership):
            result = plan_cell(cell, masked, owned, plan, world, evidence=evidence, **ownership)
            planned.append(dict(plan.cells))
            return result

        with mock.patch.object(gl.cellmath, 'bounds', side_effect=self.box), \
                mock.patch('osm_footprints.OSMIndex', return_value=SimpleNamespace(cells=lambda: footprint)), \
                mock.patch('cell_features.OSMIndex', return_value=SimpleNamespace(buildings=list(buildings))), \
                mock.patch.object(gl, 'settled_footprint', return_value=footprint if settled is None else settled), \
                mock.patch.object(gl, 'stitch_seams', return_value=0), \
                mock.patch.object(gl, '_fresh_world', side_effect=lambda **kw: World(store=journal.blocks)), \
                mock.patch.object(gl, 'plan_cell', side_effect=plan_with_evidence), \
                mock.patch.object(gl, 'kinds_image'), mock.patch.object(gl, 'report_journal_floats'), \
                mock.patch.object(lc, 'load_masked_positions', return_value={}), \
                mock.patch.object(lc, 'mask_plan_overlaps', return_value=[]), \
                mock.patch('layer_reports.artifact_path'), mock.patch('layer_reports.write_report') as report, \
                mock.patch('readiness_evidence.require_ready'), mock.patch.dict('os.environ', SITE_OWNER='test'), \
                mock.patch('site_kit.apply', return_value={'planned': 1, 'mismatches': 0}) as apply, \
                redirect_stdout(StringIO()):
            self.assertEqual(gl.run((0, 0), skip_preview=True), 0)
            self.assertEqual(gl.apply_cell((0, 0)), 0)
        self.assertEqual(len(planned), 2)
        self.assertEqual(planned[0], planned[1])
        self.assertEqual(planned[1], apply.call_args.args[0].cells)
        self.assertEqual(report.call_args_list[0].args[1]['stats'], report.call_args_list[1].args[1]['stats'])
        return planned[0], report.call_args.args[1]['stats']['excluded_columns']

    def seed_terrain(self, journal):
        x0, z0, x1, z1 = self.box((0, 0), 1)
        journal.blocks.write_many({(x, y, z): 'minecraft:stone'
                                   for x in range(x0, x1 + 1) for z in range(z0, z1 + 1)
                                   for y in range(lc.probe_floor() + 1, 41)})


class TestLandedBridgeGround(GroundEntryPoints, unittest.TestCase):
    """Task 662: durable deck geometry extends the existing ground eligibility check."""

    STONE = 'minecraft:stone_bricks'

    @staticmethod
    def metadata(top, clearance=()):
        return {'kind': 'structure', 'members': [{'kind': 'bridge', 'level': {'top': top, 'underside': top}}],
                'protected_air': list(clearance)}

    def test_dry_and_apply_surface_edges_below_bridges_over_building_and_bridge(self):
        from journal_testkit import JournalWorld

        footprint = {(5, 4), (6, 4)}
        building = {(x, y, z): 'minecraft:bricks' for x, z in footprint for y in range(40, 56)}
        lower = {(x, 51, z): self.STONE for x in (9, 10) for z in range(3, 6)}
        lower.update({(10, y, 4): self.STONE for y in range(40, 51)})
        lower_air = [(x, z, 52, 53) for x in (9, 10) for z in range(3, 6)]
        upper = {(x, 60, 4): self.STONE for x in range(3, 13)}
        upper.update({(7, y, 4): self.STONE for y in range(40, 60)})
        upper[(8, 61, 4)] = 'minecraft:iron_bars'
        upper.update({(x, 60, 1): self.STONE for x in (7, 13, 14)})
        upper_air = [(x, 4, 62, 64) for x in range(3, 13)]
        upper_air += [(9, 4, 54, 59), (10, 4, 54, 59), (3, 4, 44, 45)]
        with JournalWorld() as journal:
            self.seed_terrain(journal)
            journal.build('building', 'feature', building, cell=(0, 0), strict=True)
            journal.build('lower', 'feature', lower, cell=(0, 0), meta=self.metadata(51, lower_air), strict=True)
            journal.build('upper', 'feature', upper, cell=(0, 0), meta=self.metadata(60, upper_air), strict=True)
            journal.blocks.write_many({(8, 43, 4): 'minecraft:black_concrete', (9, 43, 4): 'minecraft:black_concrete',
                                       (9, 54, 4): 'minecraft:black_concrete', (12, 42, 4): 'minecraft:water',
                                       (4, 44, 4): 'minecraft:stone_slab', (7, 47, 1): 'minecraft:bricks',
                                       (13, 44, 1): 'minecraft:bricks', (14, 44, 1): 'minecraft:lantern'})
            plan, exclusions = self.ground_entry_points(journal, self.Osm(bridge={(5, 4), (6, 4)}), footprint)

        self.assertEqual(plan[8, 44, 4], 'minecraft:grass_block')
        self.assertEqual(plan[9, 44, 4], 'minecraft:grass_block')
        clearance = {(x, y, z) for x, z, lo, hi in lower_air + upper_air for y in range(lo, hi + 1)}
        self.assertEqual(plan.keys() & (building.keys() | lower.keys() | upper.keys() | clearance), set())
        reasons = {(row['x'], row['z']): row['reason'] for row in exclusions}
        self.assertEqual(reasons[4, 4], 'structure top stone_slab')
        for q in ((7, 1), (13, 1), (14, 1)):
            self.assertEqual(reasons[q], 'bridge ground obstruction')
        self.assertEqual(reasons[12, 4], 'water / bank')
        for q in ((3, 4), (7, 4), (10, 4)):
            self.assertEqual(reasons[q], 'structure build')
        refused = footprint | {(3, 4), (4, 4), (7, 1), (7, 4), (10, 4), (12, 4), (13, 1), (14, 1)}
        self.assertEqual({(x, z) for x, _, z in plan} & refused, set())

    def test_dry_and_apply_keep_mapped_fallback_and_reject_inactive_geometry(self):
        from cell_journal import Build, Undo
        from journal_testkit import JournalWorld

        with JournalWorld() as journal:
            self.seed_terrain(journal)
            journal.build('legacy', 'feature', {(2, 60, 2): self.STONE, (3, 60, 2): self.STONE},
                          cell=(0, 0), meta={'kind': 'structure'}, strict=True)
            journal.blocks.write_many({(2, 44, 2): 'minecraft:bricks'})
            multi = self.metadata(60)
            multi['members'].extend(self.metadata(64)['members'])
            journal.build('multi', 'feature', {(4, 60, 2): self.STONE}, cell=(0, 0), meta=multi, strict=True)
            reused = {(5, 60, 2): self.STONE}
            journal.build('superseded', 'feature', reused, cell=(0, 0), meta=self.metadata(60), strict=True)
            journal.build('replacement', 'feature', reused, cell=(0, 0), modifies=('superseded',), strict=True)
            undone = {(7, 60, 2): self.STONE}
            journal.build('undone', 'feature', undone, cell=(0, 0), meta=self.metadata(60), strict=True)
            journal.reg.change(Undo('undone'), journal.apply)
            journal.build('other_owner', 'feature', undone, cell=(0, 0), strict=True)
            mismatched = Build('unlanded', 'feature', {(9, 60, 2): self.STONE, (9, 61, 2): self.STONE},
                               cell=(0, 0), meta=self.metadata(60))
            receipt = journal.reg.change(mismatched, lambda writes:
                                         journal.blocks.write_many({(9, 60, 2): self.STONE}))
            self.assertEqual(receipt.status, 'mismatched')
            mixed = self.metadata(60)
            mixed['members'].append({'kind': 'tunnel', 'level': {'floor_start': 55}})
            journal.build('mixed', 'feature', {(11, 60, 2): self.STONE}, cell=(0, 0), meta=mixed, strict=True)
            journal.build('drifted', 'feature', {(13, 60, 2): self.STONE},
                          cell=(0, 0), meta=self.metadata(60), strict=True)
            journal.blocks.write_many({(13, 60, 2): 'minecraft:bricks'})
            stair = 'minecraft:stone_brick_stairs[facing=east,half=bottom]'
            journal.build('rotated', 'feature', {(15, 60, 2): stair},
                          cell=(0, 0), meta=self.metadata(60), strict=True)
            journal.blocks.write_many({(15, 60, 2): stair.replace('east', 'west')})
            journal.build('defaulted', 'feature', {(1, 60, 2): stair.replace(',half=bottom', '')},
                          cell=(0, 0), meta=self.metadata(60), strict=True)
            journal.blocks.write_many({(1, 60, 2): stair})
            plan, exclusions = self.ground_entry_points(journal, self.Osm(bridge={(2, 2)}))

        self.assertIn((1, 44, 2), plan)
        self.assertIn((2, 44, 2), plan)
        self.assertNotIn((2, 60, 2), plan)
        refused = {(x, 2) for x in (3, 4, 5, 7, 9, 11, 13, 15)}
        self.assertEqual({(x, z) for x, _, z in plan} & refused, set())
        self.assertEqual({(r['x'], r['z']) for r in exclusions if r['reason'] == 'structure build'}, refused)

    def test_dry_and_apply_surface_the_low_wing_of_a_graded_rail_deck(self):
        from journal_testkit import JournalWorld
        import structure_evidence
        import structure_feature
        import structure_plan

        self.BOX = (0, 0, 47, 7)
        way = {'osm_id': '1', 'points': [(2, 4), (44, 4)],
               'tags': {'railway': 'rail', 'bridge': 'yes', 'layer': '1'}}
        ends = [{'track_index': 0, 'at': (x, 4), 'level': level, 'direction': direction,
                 'min_step_run': 12, 'run': 0}
                for x, level, direction in ((2, 57, 'east'), (44, 59, 'west'))]
        structures = structure_evidence.build_structures([way])
        doc = structure_plan.plan_structures(structures, self.lidar, rail_ends={'structure-1': ends},
                                              params={'max_span': 128, 'deck_thickness': 1})
        self.assertEqual(doc['failures'], [])
        complex_doc, = doc['complexes']
        member, = complex_doc['members']
        self.assertEqual(member['level']['end_tops'], [56, 58])
        self.assertEqual(member['level']['underside'], 58)
        writes = {tuple(pos): 'minecraft:air' for pos in complex_doc['clear']}
        writes.update({(x, y, z): block for x, y, z, block in member['blocks']})
        wing = (5, 5)
        self.assertEqual(writes[5, 56, 5], member['params']['deck_block'])
        self.assertFalse(any(y >= 58 and writes[x, y, z] != 'minecraft:air'
                             for x, y, z in writes if (x, z) == wing))
        name = 'graded_rail_bridge'
        meta = structure_feature.metadata({'name': name, 'cell': (0, 0), 'members': []}, doc)
        with JournalWorld() as journal:
            self.seed_terrain(journal)
            journal.build(name, 'feature', writes, cell=(0, 0), meta=meta, strict=True)
            plan, _ = self.ground_entry_points(journal, self.Osm(bridge={(x, 4) for x in range(3, 44)}))

        self.assertIn((5, 44, 5), plan)
        self.assertFalse(plan.keys() & writes.keys())


class TestRoofCoverGround(GroundEntryPoints, unittest.TestCase):
    """Task 795: open columns under a landed roof cover get ground; nothing else gains the exception."""

    HALL = {(x, z) for x in range(4, 10) for z in range(0, 2)}
    ROOF = {(x, z) for x in range(4, 10) for z in range(2, 6)}       # open columns against the hall
    COVER_Y = 49
    SLAB = 'minecraft:smooth_stone_slab[type=bottom]'

    def buildings(self):
        def ring(x0, z0, x1, z1):
            return [[(float(x), float(z)) for x, z in ((x0, z0), (x1, z0), (x1, z1), (x0, z1), (x0, z0))]]
        return [(ring(4, 0, 10, 2), {'building': 'retail', 'osm_way_id': '1'}),
                (ring(4, 0, 10, 6), {'building': 'roof', 'osm_way_id': '100'})]     # the outline overlaps the hall

    def cover(self, columns=None):
        return {(x, self.COVER_Y, z): self.SLAB for x, z in columns or self.ROOF}

    def seed_ghost(self, journal):
        """Lidar placeholder ground at terrain height, as before any real ground."""
        self.seed_terrain(journal)
        x0, z0, x1, z1 = self.box((0, 0), 1)
        ghost = {(x, y, z): 'minecraft:stone' for x in range(x0, x1 + 1) for z in range(z0, z1 + 1)
                 for y in range(41, self.lidar(x, z))}
        ghost.update({(x, self.lidar(x, z), z): 'minecraft:black_concrete'
                      for x in range(x0, x1 + 1) for z in range(z0, z1 + 1)})
        journal.blocks.write_many(ghost)

    def plan(self, journal, vmap=None, settled=None):
        plan, rows = self.ground_entry_points(journal, vmap or self.Osm(), self.HALL | self.ROOF, settled=settled,
                                              buildings=self.buildings())
        owned = {p for p in plan if p in journal.reg.owned([p], exclude={'ghost_0_0_ground'})}
        self.assertEqual(owned, set())                          # covers, posts, walls and treads all stay
        return {(x, z): (y, b) for (x, y, z), b in sorted(plan.items()) if b != 'minecraft:air'}, \
            {(r['x'], r['z']): r['reason'] for r in rows}

    def test_ghost_ground_under_a_landed_cover_is_replaced_and_protected_columns_stay(self):
        from journal_testkit import JournalWorld

        hall = {(x, y, z): 'minecraft:bricks' for x, z in self.HALL for y in range(40, 52)}
        hall.update({(9, y, 2): 'minecraft:bricks' for y in range(40, 49)})         # its body passes its outline
        hall[4, 42, 3] = 'minecraft:stone'                                          # margin fill below the terrain
        hall[6, 44, 2] = 'minecraft:smooth_stone'                                   # its door sill
        posts = {(4, y, 5): 'minecraft:stone_bricks' for y in range(45, 49)}
        with JournalWorld() as journal:
            self.seed_ghost(journal)
            journal.build('w1', 'feature', hall, cell=(0, 0), strict=True)
            journal.build('w100', 'feature', {**self.cover(), **posts}, cell=(0, 0), strict=True)
            journal.blocks.write_many({(5, 45, 4): 'minecraft:lantern', (7, 46, 4): 'minecraft:light_gray_concrete',
                                       (8, 49, 4): 'minecraft:bricks'})             # the cover drifted here
            tops, reasons = self.plan(journal)

        refused = {(9, 2): 'structure build', (6, 2): 'structure build', (8, 4): 'structure build',
                   (5, 4): 'roof cover ground obstruction', (7, 4): 'roof cover ground obstruction'}
        self.assertEqual({q: reasons.get(q) for q in refused}, refused)
        expected = dict.fromkeys(self.ROOF - refused.keys(), (44, 'minecraft:grass_block'))
        expected[4, 5] = (44, 'minecraft:dirt')                                     # under the post
        self.assertEqual({q: tops.get(q) for q in expected}, expected)
        self.assertFalse(tops.keys() & (refused.keys() | self.HALL))

    def test_only_bare_terrain_evidence_frees_a_covered_column(self):
        from journal_testkit import JournalWorld
        from types import SimpleNamespace
        from unittest import mock

        def get(x, z, field='h'):
            if field == 'terrain' and x >= 7:
                raise KeyError(field)
            return 44
        evidence = self.ground_evidence
        with JournalWorld() as journal, mock.patch.object(
                self, 'ground_evidence', side_effect=lambda v: {**evidence(v), 'lidar_maps': SimpleNamespace(get=get)}):
            self.seed_ghost(journal)
            journal.build('w100', 'feature', self.cover(), cell=(0, 0), strict=True)
            tops, reasons = self.plan(journal)
        self.assertEqual({q for q in self.ROOF if q in tops}, {q for q in self.ROOF if q[0] < 7})
        self.assertEqual({reasons[q] for q in self.ROOF if q[0] >= 7}, {'structure build'})

    def test_another_builds_eave_over_an_unbuilt_or_dismissed_roof_gains_nothing(self):
        from journal_testkit import JournalWorld

        eave = {q for q in self.ROOF if q[1] < 5}                # most of the outline, but not its own cover
        with JournalWorld() as journal:
            self.seed_ghost(journal)
            journal.build('w1', 'feature', self.cover(eave), cell=(0, 0), strict=True)
            unbuilt, held = self.plan(journal, settled=self.HALL)
            dismissed, reasons = self.plan(journal, settled=self.HALL | self.ROOF)
        self.assertFalse(unbuilt.keys() & self.ROOF)
        self.assertEqual({held[q] for q in self.ROOF}, {'building footprint'})
        self.assertEqual(dismissed.keys() & self.ROOF, self.ROOF - eave)     # unowned columns are ordinary ground
        self.assertEqual({reasons[q] for q in eave}, {'structure build'})

    def test_mapped_steps_under_a_cover_keep_owned_treads_and_headroom(self):
        from journal_testkit import JournalWorld
        from unittest import mock

        steps = {(x, z): 'x' for x in range(4, 10) for z in (3, 4)}
        treads = {(6, 45, 4): 'minecraft:stone_stairs[facing=east,half=bottom]',     # at the terrain
                  (5, 45, 4): 'minecraft:smooth_stone'}                              # standing on it
        with JournalWorld() as journal, \
                mock.patch.object(self, 'lidar', side_effect=lambda x, z: 44 + (x >= 6) + (x >= 8)):
            self.seed_ghost(journal)
            journal.build('w1', 'feature', treads, cell=(0, 0), strict=True)
            journal.build('w100', 'feature', self.cover(), cell=(0, 0), strict=True)
            tops, reasons = self.plan(journal, self.Osm(steps))
        stair = 'minecraft:polished_andesite_stairs[facing=east,half=bottom]'
        self.assertEqual([tops[x, 3] for x in range(4, 10)],
                         [(44, 'minecraft:light_gray_concrete')] * 2 + [
                             (45, stair), (45, 'minecraft:light_gray_concrete'),
                             (46, stair), (46, 'minecraft:light_gray_concrete')])
        self.assertEqual(reasons[6, 4], 'steps: structure build')
        self.assertEqual(tops[5, 4], (44, 'minecraft:light_gray_concrete'))


class TestDryArtifacts(unittest.TestCase):
    def test_dry_artifacts_preserve_apply_and_mask_conflicts_remain_visible(self):
        import io
        import json
        import tempfile
        from contextlib import redirect_stdout
        from pathlib import Path
        from unittest import mock
        from layer_reports import artifact_path
        from PIL import Image

        conflicts = [((0, 64, 0), 'grass_block', 'decor 0,0')]

        def plan(cell, masked, owned, plan, world, **kw):
            self.assertEqual(masked, {(0, 64, 0): 'decor 0,0'})
            plan.set(0, 64, 0, 'grass_block')
            stats = Counter(columns=1)
            stats['woodland_floor'] = {
                'podzol': 0, 'coarse_dirt': 0, 'moss_block': 0, 'grass': 0,
                'edge': 0, 'skipped': 0, 'items': []}
            return stats, conflicts, {(0, 0): 'grass'}, Counter()

        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(lc, 'MASK_DIR', Path(tmp) / 'no-masks'), \
                mock.patch.object(gl, '_fresh_world', return_value=mock.Mock(block=lambda *p: 'minecraft:air')), \
                mock.patch.object(lc, 'load_masked_positions', return_value={(0, 64, 0): 'decor 0,0'}), \
                mock.patch.object(lc, 'neighbour_owned_states', return_value={}), \
                mock.patch.object(gl, 'settled_footprint', return_value=set()), \
                mock.patch.object(gl, 'report_journal_floats'), \
                mock.patch.object(gl, 'plan_cell', side_effect=plan), \
                mock.patch('aerial_coverage.cell_image', return_value=Image.new('RGB', (128, 128))), \
                mock.patch('layer_reports.artifact_path', side_effect=lambda n, a, **kw:
                    artifact_path(n, a, **{**kw, 'directory': Path(tmp)})), \
                redirect_stdout(io.StringIO()) as output:
            directory = Path(tmp)
            name = place_config.plan_name((0, 0), 'ground')
            originals = {directory / f'{name}-{suffix}': b'last apply' for suffix in
                         ('report.json', 'preview.png', 'kinds.png')}
            for path, data in originals.items():
                path.write_bytes(data)
            self.assertEqual(gl.run((0, 0)), 1)
            for path, data in originals.items():
                self.assertEqual(path.read_bytes(), data)
            for suffix in ('report.json', 'preview.png', 'kinds.png'):
                self.assertTrue((directory / f'{name}-dry-{suffix}').exists())
            report = json.loads((directory / f'{name}-dry-report.json').read_text())
            self.assertEqual(report['conflicts'], [[[0, 64, 0], 'grass_block', 'decor 0,0']])
            self.assertIn('NOT SAFE TO APPLY: undo the listed mask first', output.getvalue())
