"""Regression: ground/decor load the osm_footprints OSGB cache (#113, #127)."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import cellmath
import ground_sources as GS
import osm_footprints as OF


def _write_cache(cache: Path, name: str, features: list) -> None:
    (cache / name).write_text(json.dumps({'type': 'FeatureCollection', 'features': features}))


class LoadOsmCacheNamesTest(unittest.TestCase):
    def test_projection_refreshes_same_timestamp_source_edits(self):
        import os
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            source = root / 'clips' / 'fixture' / 'buildings.geojson'
            source.parent.mkdir(parents=True)
            source.write_text('{"type":"FeatureCollection","features":[],"revision":1}')
            cache = root / 'cache'

            def project(argv, **kwargs):
                Path(argv[-2]).write_bytes(Path(argv[-1]).read_bytes())

            with mock.patch.object(OF, 'CACHE', cache), \
                    mock.patch.object(OF.subprocess, 'run', side_effect=project):
                first = OF.cached_geojson_paths(source.parent.parent)[0]
                stamp = source.stat()
                source.write_text(source.read_text().replace('"revision":1', '"revision":2'))
                os.utime(source, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
                refreshed = OF.cached_geojson_paths(source.parent.parent)[0]
                self.assertEqual(json.loads(refreshed.read_text())['revision'], 2)
                self.assertEqual(first, refreshed)

    def test_underscore_cache_names_yield_roads_and_hedges(self):
        """A world with only ``dir__clip.geojson`` cache files still loads roads/hedges."""
        with tempfile.TemporaryDirectory() as td:
            cache = Path(td)
            _write_cache(cache, 'campus__highways.geojson', [
                {
                    'type': 'Feature',
                    'properties': {
                        'osm_id': '1',
                        'highway': 'residential',
                        'surface': 'asphalt',
                        'name': 'Test Road',
                    },
                    'geometry': {
                        'type': 'LineString',
                        'coordinates': [[10.0, 20.0], [40.0, 20.0]],
                    },
                },
                {
                    'type': 'Feature',
                    'properties': {
                        'osm_id': '2',
                        'barrier': 'hedge',
                    },
                    'geometry': {
                        'type': 'LineString',
                        'coordinates': [[12.0, 30.0], [12.0, 50.0]],
                    },
                },
            ])
            empty_clips = cache / 'no-clips'
            empty_clips.mkdir()
            with mock.patch.object(OF, 'CACHE', cache), \
                    mock.patch.object(OF, '_resolve_vector_map_clips', return_value=empty_clips), \
                    mock.patch('world_frame.osgb_to_mc', side_effect=lambda e, n: (e, n)):
                paths = OF.cached_geojson_paths()
                self.assertEqual([p.name for p in paths], ['campus__highways.geojson'])
                ground = GS.OSMGround((0, 0))
        self.assertEqual(ground.n_features, 2)
        self.assertTrue(any(ground.kind.get(q) == 'tarmac' for q in ground.kind),
                        f'expected tarmac road columns, got kinds={set(ground.kind.values())}')
        self.assertTrue(ground.hedge, 'expected hedge columns from barrier=hedge')


class LoadOsmStreetFurniturePointsTest(unittest.TestCase):
    """Part (1): Point features in the OSGB cache become OSMGround.furniture."""

    def test_point_features_are_classified_into_furniture(self):
        with tempfile.TemporaryDirectory() as td:
            cache = Path(td)
            _write_cache(cache, 'campus__furniture.geojson', [
                {
                    'type': 'Feature',
                    'properties': {'osm_id': '10', 'amenity': 'bench'},
                    'geometry': {'type': 'Point', 'coordinates': [25.2, 40.8]},
                },
                {
                    'type': 'Feature',
                    'properties': {'osm_id': '11', 'highway': 'street_lamp'},
                    'geometry': {'type': 'Point', 'coordinates': [26.1, 41.2]},
                },
                {
                    'type': 'Feature',
                    'properties': {'osm_id': '12', 'natural': 'tree'},
                    'geometry': {'type': 'Point', 'coordinates': [27.0, 42.0]},
                },
            ])
            empty_clips = cache / 'no-clips'
            empty_clips.mkdir()
            with mock.patch.object(OF, 'CACHE', cache), \
                    mock.patch.object(OF, '_resolve_vector_map_clips', return_value=empty_clips), \
                    mock.patch('world_frame.osgb_to_mc', side_effect=lambda e, n: (e, n)):
                ground = GS.OSMGround((0, 0))
        self.assertEqual(sorted(ground.furniture), [
            (25, 40, 'bench'),
            (26, 41, 'street_lamp'),
        ])
        self.assertEqual(ground.trees, [(27, 42)])


class LoadOsmTreeRowLinesTest(unittest.TestCase):
    """#157: natural=tree_row lines are kept as polylines for the trees layer."""

    def test_tree_row_line_is_stored_not_rasterised_as_surface(self):
        ground = _ground_from_features([
            {
                'type': 'Feature',
                'properties': {'osm_id': '20', 'natural': 'tree_row'},
                'geometry': {
                    'type': 'LineString',
                    'coordinates': [[10.0, 40.0], [30.0, 40.0]],
                },
            },
        ])
        self.assertEqual(len(ground.tree_rows), 1)
        self.assertEqual(ground.tree_rows[0][0], (10.0, 40.0))
        self.assertEqual(ground.tree_rows[0][-1], (30.0, 40.0))
        self.assertFalse(ground.kind, 'tree_row must not paint a ground kind')


def _ground_from_features(features: list) -> GS.OSMGround:
    """Build OSMGround((0, 0)) from a synthetic OSGB-cache Feature list."""
    with tempfile.TemporaryDirectory() as td:
        cache = Path(td)
        _write_cache(cache, 'campus__water.geojson', features)
        empty_clips = cache / 'no-clips'
        empty_clips.mkdir()
        with mock.patch.object(OF, 'CACHE', cache), \
                mock.patch.object(OF, '_resolve_vector_map_clips', return_value=empty_clips), \
                mock.patch('world_frame.osgb_to_mc', side_effect=lambda e, n: (e, n)):
            return GS.OSMGround((0, 0))


class UndergroundWaterwayTest(unittest.TestCase):
    """#162: culverts / covered / below-grade waterways are not open-water columns."""

    def test_culvert_beside_stream_gives_only_stream_columns(self):
        stream_pts = [[10.0, 20.0], [40.0, 20.0]]
        culvert_pts = [[10.0, 50.0], [40.0, 50.0]]
        ground = _ground_from_features([
            {
                'type': 'Feature',
                'properties': {'osm_id': '1', 'waterway': 'stream'},
                'geometry': {'type': 'LineString', 'coordinates': stream_pts},
            },
            {
                'type': 'Feature',
                'properties': {
                    'osm_id': '2',
                    'waterway': 'stream',
                    'tunnel': 'culvert',
                    'layer': '-1',
                },
                'geometry': {'type': 'LineString', 'coordinates': culvert_pts},
            },
        ])
        stream_cols = set(GS.line_cells([(10.0, 20.0), (40.0, 20.0)], 0.8))
        culvert_cols = set(GS.line_cells([(10.0, 50.0), (40.0, 50.0)], 0.8))
        self.assertFalse(ground.water, 'stream lines are water_line, not pond water (#163)')
        self.assertTrue(ground.water_line, 'open stream should rasterise to water_line columns')
        self.assertTrue(ground.water_line <= stream_cols,
                        f'water_line {ground.water_line - stream_cols} not on the open stream')
        self.assertFalse(ground.water_line & culvert_cols,
                         'culvert (tunnel=culvert, layer=-1) must not become open water')

    def test_covered_and_negative_layer_streams_give_no_water(self):
        ground = _ground_from_features([
            {
                'type': 'Feature',
                'properties': {
                    'osm_id': '3',
                    'waterway': 'stream',
                    'covered': 'yes',
                },
                'geometry': {
                    'type': 'LineString',
                    'coordinates': [[10.0, 20.0], [40.0, 20.0]],
                },
            },
            {
                'type': 'Feature',
                'properties': {
                    'osm_id': '4',
                    'waterway': 'stream',
                    'layer': '-1',
                },
                'geometry': {
                    'type': 'LineString',
                    'coordinates': [[10.0, 50.0], [40.0, 50.0]],
                },
            },
        ])
        self.assertFalse(ground.water_line,
                         'covered=yes and layer=-1 streams must not rasterise as open water')
        self.assertFalse(ground.water)

    def test_building_passage_highway_still_lands_in_bridge(self):
        """Highway bridge/tunnel/layer columns stay in .bridge (unchanged by #162)."""
        # Non-zero layer is the existing path that puts a highway in .bridge; include
        # tunnel=building_passage so the waterway exception cannot swallow it.
        ground = _ground_from_features([
            {
                'type': 'Feature',
                'properties': {
                    'osm_id': '5',
                    'highway': 'residential',
                    'surface': 'asphalt',
                    'tunnel': 'building_passage',
                    'layer': '1',
                },
                'geometry': {
                    'type': 'LineString',
                    'coordinates': [[10.0, 20.0], [40.0, 20.0]],
                },
            },
        ])
        self.assertTrue(ground.bridge, 'expected building_passage+layer highway in .bridge')
        self.assertFalse(ground.water)
        self.assertFalse(ground.water_line)
        self.assertFalse(any(ground.kind.get(q) == 'tarmac' for q in ground.bridge),
                         'bridge columns are not ours to surface')


class BridgeAndTunnelSplitTest(unittest.TestCase):
    """#298: a way's columns are a deck (bridge, layer>0) or a tunnel (tunnel=yes, layer<0); .bridge holds both."""

    @staticmethod
    def _way(**tags):
        return {'type': 'Feature', 'properties': {'osm_id': '7', 'highway': 'footway', **tags},
                'geometry': {'type': 'LineString', 'coordinates': [[10.0, 20.0], [30.0, 20.0]]}}

    def test_bridge_and_raised_layer_are_deck(self):
        for tags in ({'bridge': 'yes', 'layer': '1'}, {'bridge': 'viaduct'}, {'layer': '1'}):
            with self.subTest(tags=tags):
                ground = _ground_from_features([self._way(**tags)])
                self.assertIn((20, 20), ground.deck)
                self.assertFalse(ground.tunnel)
                self.assertEqual(ground.bridge, ground.deck)

    def test_tunnel_and_underground_layer_are_tunnel(self):
        for tags in ({'tunnel': 'yes'}, {'layer': '-1'}, {'tunnel': 'yes', 'layer': '-1'}):
            with self.subTest(tags=tags):
                ground = _ground_from_features([self._way(**tags)])
                self.assertIn((20, 20), ground.tunnel)
                self.assertFalse(ground.deck)
                self.assertEqual(ground.bridge, ground.tunnel)

    def test_a_bridge_wins_over_a_negative_layer(self):
        ground = _ground_from_features([self._way(bridge='yes', layer='-1')])
        self.assertIn((20, 20), ground.deck)
        self.assertFalse(ground.tunnel)


class OutdoorStepsTest(unittest.TestCase):
    """#294: ground-level highway=steps is its own set, apart from bridges."""

    @staticmethod
    def _steps(coords, **tags):
        return {'type': 'Feature', 'properties': {'osm_id': '9', 'highway': 'steps', **tags},
                'geometry': {'type': 'LineString', 'coordinates': coords}}

    def test_ground_level_steps_are_steps_not_bridge(self):
        ground = _ground_from_features([self._steps([[10.0, 20.0], [20.0, 20.0], [20.0, 40.0]])])
        self.assertTrue(ground.steps)
        self.assertFalse(ground.bridge)
        self.assertEqual(ground.steps[(15, 20)], 'x')
        self.assertEqual(ground.steps[(20, 30)], 'z')

    def test_bridge_tunnel_and_layer_steps_stay_in_bridge(self):
        for tags in ({'bridge': 'yes'}, {'tunnel': 'yes'}, {'layer': '1'}):
            with self.subTest(tags=tags):
                ground = _ground_from_features([self._steps([[10.0, 20.0], [20.0, 20.0]], **tags)])
                self.assertFalse(ground.steps)
                self.assertIn((15, 20), ground.bridge)


class WaterPolyVsLineTest(unittest.TestCase):
    """#163: polygon water keeps way refs; streams stay on water_line only."""

    def test_polygon_water_refs_and_stream_separated(self):
        ground = _ground_from_features([
            {
                'type': 'Feature',
                'properties': {'osm_way_id': '141657072', 'natural': 'water'},
                'geometry': {
                    'type': 'Polygon',
                    'coordinates': [[
                        [20.0, 20.0], [28.0, 20.0], [28.0, 28.0], [20.0, 28.0], [20.0, 20.0],
                    ]],
                },
            },
            {
                'type': 'Feature',
                'properties': {'osm_id': '999', 'waterway': 'stream'},
                'geometry': {
                    'type': 'LineString',
                    'coordinates': [[80.0, 10.0], [80.0, 100.0]],
                },
            },
        ])
        self.assertTrue(ground.water)
        self.assertTrue(ground.water_line)
        self.assertFalse(ground.water & ground.water_line)
        self.assertTrue(ground.water_refs)
        self.assertEqual(set(ground.water_refs.values()), {'w141657072'})
        self.assertEqual(set(ground.water_refs), set(ground.water))


_AREA_RING = [[
    [20.0, 20.0], [28.0, 20.0], [28.0, 28.0], [20.0, 28.0], [20.0, 20.0],
]]
_AREA_SAMPLE = (24, 24)  # column centre inside _AREA_RING


def _area_feature(osm_id: str, tags: dict) -> dict:
    """One OSGB-cache polygon Feature with the given OSM tags."""
    props = {'osm_id': osm_id, **tags}
    return {
        'type': 'Feature',
        'properties': props,
        'geometry': {'type': 'Polygon', 'coordinates': _AREA_RING},
    }


class GroundAreaTagsTest(unittest.TestCase):
    """#158: leisure / landuse / natural areas map to kind + priority; surface/sport choose floor."""

    # One row per tag (or tag+surface/sport case): (label, tags, expected_kind, expected_pri_key).
    CASES = [
        ('leisure=pitch default', {'leisure': 'pitch'}, 'grass', 'pitch'),
        ('leisure=pitch surface=asphalt', {'leisure': 'pitch', 'surface': 'asphalt'}, 'tarmac', 'pitch'),
        ('leisure=pitch surface=tartan', {'leisure': 'pitch', 'surface': 'tartan'}, 'tarmac', 'pitch'),
        ('leisure=pitch surface=grass', {'leisure': 'pitch', 'surface': 'grass'}, 'grass', 'pitch'),
        ('leisure=pitch sport=tennis', {'leisure': 'pitch', 'sport': 'tennis'}, 'tarmac', 'pitch'),
        ('leisure=pitch sport=soccer', {'leisure': 'pitch', 'sport': 'soccer'}, 'grass', 'pitch'),
        ('leisure=playground', {'leisure': 'playground'}, 'paving', 'pitch'),
        ('leisure=playground surface=asphalt',
         {'leisure': 'playground', 'surface': 'asphalt'}, 'tarmac', 'pitch'),
        ('leisure=track', {'leisure': 'track'}, 'tarmac', 'pitch'),
        ('leisure=track surface=tartan', {'leisure': 'track', 'surface': 'tartan'}, 'tarmac', 'pitch'),
        ('landuse=construction', {'landuse': 'construction'}, 'dirt', 'pitch'),
        ('landuse=allotments', {'landuse': 'allotments'}, 'dirt', 'grass'),
        ('natural=wetland', {'natural': 'wetland'}, 'grass', 'grass'),
        ('natural=grassland', {'natural': 'grassland'}, 'grass', 'grass'),
        ('natural=shrubbery', {'natural': 'shrubbery'}, 'grass', 'wood'),
    ]

    def test_each_area_tag_maps_kind_and_priority(self):
        for i, (label, tags, want_kind, pri_key) in enumerate(self.CASES):
            with self.subTest(label=label):
                ground = _ground_from_features([_area_feature(str(100 + i), tags)])
                self.assertEqual(ground.kind.get(_AREA_SAMPLE), want_kind,
                                 f'{label}: kind at {_AREA_SAMPLE}')
                self.assertEqual(ground.pri.get(_AREA_SAMPLE), GS.PRI[pri_key],
                                 f'{label}: priority at {_AREA_SAMPLE}')

    def test_built_landuse_stays_unread(self):
        """landuse=residential/retail/commercial/industrial must not paint under houses."""
        for lu in ('residential', 'retail', 'commercial', 'industrial'):
            with self.subTest(landuse=lu):
                ground = _ground_from_features([_area_feature('200', {'landuse': lu})])
                self.assertFalse(ground.kind, f'landuse={lu} must leave kind empty')
                self.assertFalse(ground.pri, f'landuse={lu} must leave pri empty')
            with self.subTest(landuse=lu, surface='asphalt'):
                ground = _ground_from_features([
                    _area_feature('201', {'landuse': lu, 'surface': 'asphalt'}),
                ])
                self.assertFalse(ground.kind,
                                 f'landuse={lu}+surface must still leave kind empty')


class UntaggedConstructionTest(unittest.TestCase):
    """#733: construction land with no surface tag is dirt unless the aerial shows hard standing."""

    SITE = {'landuse': 'construction'}
    # mosaic colours, one per aerial_class
    LIGHT, DARK = (0.70, 0.69, 0.68), (0.30, 0.30, 0.31)
    LAWN, BRICK, SHADE = (0.64, 0.60, 0.54), (0.70, 0.45, 0.35), (0.44, 0.39, 0.27)

    def kinds(self, tags, colour):
        """Kinds ``classify`` gives a lone area polygon under one aerial colour (None: no aerial)."""
        import ground_layer as gl
        g = _ground_from_features([_area_feature('300', tags)])
        cols = sorted(g.kind)
        rgb = {q: colour for q in cols} if colour else {}
        kind, _ = gl.classify((0, 0), {q: (50, 'stone') for q in cols}, g, rgb)
        return set(kind.values())

    def test_only_untagged_construction_is_marked_and_keeps_pitch_priority(self):
        g = _ground_from_features([_area_feature('300', self.SITE)])
        self.assertEqual(g.untagged_construction, set(g.kind))
        self.assertEqual({g.pri[q] for q in g.kind}, {GS.PRI['pitch']})
        for tags in (dict(self.SITE, surface='dirt'), dict(self.SITE, surface='sand'),
                     dict(self.SITE, leisure='pitch'), {'landuse': 'allotments'}, {'leisure': 'pitch'}):
            self.assertFalse(_ground_from_features([_area_feature('300', tags)]).untagged_construction, tags)

    def test_a_later_surface_over_the_site_takes_the_mark(self):
        for tags in ({'leisure': 'pitch'}, dict(self.SITE, surface='dirt'), {'amenity': 'parking'}):
            g = _ground_from_features([_area_feature('300', self.SITE), _area_feature('301', tags)])
            self.assertFalse(g.untagged_construction, tags)
        under = _ground_from_features([_area_feature('301', {'amenity': 'parking'}), _area_feature('300', self.SITE)])
        self.assertFalse(under.untagged_construction, 'the car park outranks the site')

    def test_light_and_dark_hard_standing_is_paved(self):
        for colour in (self.LIGHT, self.DARK):
            self.assertEqual(self.kinds(self.SITE, colour), {'paving'}, colour)

    def test_lawn_brick_shade_and_no_aerial_stay_dirt(self):
        for colour in (self.LAWN, self.BRICK, self.SHADE, None):
            self.assertEqual(self.kinds(self.SITE, colour), {'dirt'}, colour)

    def test_explicit_surface_tag_and_other_areas_win_over_the_aerial(self):
        for tags, want in ((dict(self.SITE, surface='dirt'), 'dirt'), (dict(self.SITE, surface='gravel'), 'gravel'),
                           ({'leisure': 'pitch'}, 'grass')):
            self.assertEqual(self.kinds(tags, self.LIGHT), {want}, tags)


class SurfaceCarParkTest(unittest.TestCase):
    """#338: a surface amenity=parking polygon is tarmac at PRI['parking']; covered parking is not ground paint."""

    SQUARE = [[[10.0, 10.0], [30.0, 10.0], [30.0, 30.0], [10.0, 30.0], [10.0, 10.0]]]

    def ground(self, tags):
        return _ground_from_features([{'type': 'Feature', 'properties': dict(tags, osm_id='7'),
                                       'geometry': {'type': 'Polygon', 'coordinates': self.SQUARE}}])

    def test_surface_car_park_is_tarmac_at_parking_priority(self):
        for tags in ({'amenity': 'parking'}, {'amenity': 'parking', 'parking': 'surface'}):
            g = self.ground(tags)
            self.assertTrue(g.kind)
            self.assertEqual({g.kind[q] for q in g.kind}, {'tarmac'})
            self.assertEqual({g.pri[q] for q in g.kind}, {GS.PRI['parking']})
            self.assertEqual(g.soft, set(g.kind))
            self.assertEqual(len(g.parking_areas), 1)

    def test_multi_storey_underground_and_rooftop_parking_paint_nothing(self):
        for kind in ('multi-storey', 'underground', 'rooftop'):
            g = self.ground({'amenity': 'parking', 'parking': kind})
            self.assertFalse(g.kind, kind)
            self.assertFalse(g.soft, kind)
            self.assertFalse(g.parking_areas, kind)

    def test_car_park_through_classify_stays_tarmac_under_mosaic_lawn_colour(self):
        import ground_layer as gl
        g = self.ground({'amenity': 'parking'})
        cols = sorted(g.kind)
        live = {q: (50, 'stone') for q in cols}
        for colour in ((0.64, 0.60, 0.54), (0.84, 0.76, 0.69), (0.44, 0.39, 0.27)):
            kind, _ = gl.classify((0, 0), live, g, {q: colour for q in cols})
            self.assertEqual({kind[q] for q in cols}, {'tarmac'}, colour)


class WayLinesForFurnitureTest(unittest.TestCase):
    """#260: OSMGround keeps each mapped carriageway and path as a line."""

    @staticmethod
    def line(osm_id, props, pts):
        return {'type': 'Feature', 'properties': dict(props, osm_id=osm_id),
                'geometry': {'type': 'LineString', 'coordinates': pts}}

    def test_roads_and_paths_are_recorded_with_class_width_and_tags(self):
        ground = _ground_from_features([
            self.line('1', {'highway': 'residential', 'lit': 'yes', 'lanes': '2'}, [[10.0, 20.0], [60.0, 20.0]]),
            self.line('2', {'highway': 'footway', 'footway': 'sidewalk'}, [[10.0, 24.0], [60.0, 24.0]]),
            self.line('3', {'highway': 'path'}, [[10.0, 40.0], [60.0, 40.0]]),
            self.line('4', {'highway': 'residential', 'bridge': 'yes'}, [[10.0, 80.0], [60.0, 80.0]]),
            self.line('5', {'highway': 'steps'}, [[10.0, 90.0], [20.0, 90.0]]),
        ])
        roads = {(w['highway'], w['lit']): w for w in ground.road_lines}
        self.assertEqual(list(roads), [('residential', 'yes')])
        self.assertEqual(roads[('residential', 'yes')]['half'], GS.LANE_WIDTH)        # two lanes
        self.assertEqual(roads[('residential', 'yes')]['points'], [(10.0, 20.0), (60.0, 20.0)])
        paths = {w['highway']: w for w in ground.path_lines}
        self.assertEqual(sorted(paths), ['footway', 'path'])
        self.assertEqual(paths['footway']['footway'], 'sidewalk')
        self.assertEqual(paths['path']['half'], GS.PATH_WIDTH['path'] / 2)
        self.assertIsNone(paths['path']['lit'])                                        # absent stays None

    def test_bridge_and_raised_carriageways_are_kept_apart_and_tunnels_left_out(self):
        ways = [{'highway': 'primary', 'bridge': 'yes'}, {'highway': 'secondary', 'layer': '1'},
                {'highway': 'trunk', 'tunnel': 'yes'}, {'highway': 'trunk', 'layer': '-1'},
                {'highway': 'footway', 'bridge': 'yes'}]
        ground = _ground_from_features([
            self.line(str(i), props, [[10.0, 20.0 + i * 10], [60.0, 20.0 + i * 10]])
            for i, props in enumerate(ways)])
        self.assertEqual(ground.road_lines, [])
        self.assertEqual([w['highway'] for w in ground.deck_road_lines], ['primary', 'secondary'])


class RoadWidthTest(unittest.TestCase):
    """#634: a primary road is drawn as wide as its lanes and the road it continues into."""

    line = staticmethod(WayLinesForFurnitureTest.line)

    def halves(self, features):
        return sorted((w['points'][0], w['half'] * 2) for w in _ground_from_features(features).road_lines)

    def test_a_mapped_width_below_the_lanes_does_not_narrow_a_road(self):
        out = self.halves([self.line('1', {'highway': 'primary', 'width': '4', 'lanes': '2'},
                                     [[10.0, 20.0], [60.0, 20.0]])])
        self.assertEqual(out, [((10.0, 20.0), 6.0)])

    def test_a_wider_mapped_width_still_wins_and_other_classes_keep_their_tag(self):
        out = self.halves([self.line('1', {'highway': 'primary', 'width': '9', 'lanes': '2'},
                                     [[10.0, 20.0], [60.0, 20.0]]),
                           self.line('2', {'highway': 'service', 'width': '2'}, [[10.0, 50.0], [60.0, 50.0]])])
        self.assertEqual(out, [((10.0, 20.0), 9.0), ((10.0, 50.0), 2.0)])

    def test_a_narrow_stretch_takes_the_width_of_the_same_road_carrying_on(self):
        a = self.line('1', {'highway': 'primary', 'ref': 'A1', 'width': '9'}, [[10.0, 20.0], [40.0, 20.0]])
        b = self.line('2', {'highway': 'primary', 'ref': 'A1', 'width': '4', 'lanes': '2'}, [[40.0, 20.0], [60.0, 20.0]])
        c = self.line('3', {'highway': 'primary', 'ref': 'A1', 'lanes': '2'}, [[60.0, 20.0], [90.0, 20.0]])
        # one hop only: the stretch beside the wide one widens, the next one keeps its own lanes
        self.assertEqual(self.halves([a, b, c]),
                         [((10.0, 20.0), 9.0), ((40.0, 20.0), 9.0), ((60.0, 20.0), 6.0)])

    def test_a_different_road_or_class_does_not_widen_it(self):
        a = self.line('1', {'highway': 'primary', 'ref': 'A1', 'width': '9'}, [[10.0, 20.0], [40.0, 20.0]])
        other = self.line('2', {'highway': 'primary', 'ref': 'B2', 'lanes': '2'}, [[40.0, 20.0], [60.0, 20.0]])
        resid = self.line('3', {'highway': 'residential', 'ref': 'A1', 'lanes': '2'}, [[40.0, 20.0], [40.0, 50.0]])
        got = dict(self.halves([a, other, resid]))
        self.assertEqual(got[(40.0, 20.0)], 6.0)     # both ways start at the shared node: neither widens

    def test_only_a_short_stretch_takes_its_neighbours_width(self):
        a = self.line('1', {'highway': 'primary', 'ref': 'A1', 'width': '9'}, [[10.0, 20.0], [40.0, 20.0]])
        long = self.line('2', {'highway': 'primary', 'ref': 'A1', 'lanes': '2'}, [[40.0, 20.0], [200.0, 20.0]])
        self.assertEqual(dict(self.halves([a, long]))[(40.0, 20.0)], 6.0)

    def test_a_road_with_a_mapped_width_and_no_lanes_keeps_that_width(self):
        out = self.halves([self.line('1', {'highway': 'residential', 'width': '4'}, [[10.0, 20.0], [60.0, 20.0]]),
                           self.line('2', {'highway': 'unclassified', 'width': '3', 'oneway': 'yes'},
                                     [[10.0, 50.0], [60.0, 50.0]]),
                           self.line('3', {'highway': 'primary', 'width': '4', 'lanes': '1'}, [[10.0, 80.0], [60.0, 80.0]])])
        self.assertEqual(out, [((10.0, 20.0), 4.0), ((10.0, 50.0), 3.0), ((10.0, 80.0), 4.0)])


class LinkRoadTest(unittest.TestCase):
    """#744: a ``highway=*_link`` slip road takes its parent road's class."""

    line = staticmethod(WayLinesForFurnitureTest.line)

    def test_a_link_takes_its_parents_class_and_other_values_stay(self):
        for parent in ('motorway', 'trunk', 'primary', 'secondary', 'tertiary'):
            self.assertEqual(GS.road_class(parent + '_link'), parent)
        for other in ('primary', 'service', 'footway', 'footway_link', None):
            self.assertEqual(GS.road_class(other), other)

    def test_a_link_is_painted_and_recorded_as_its_parent_road(self):
        link, parent = (_ground_from_features([
            self.line('1', {'highway': hw, 'width': '4', 'lanes': '2'}, [[10.0, 20.0], [60.0, 20.0]])])
            for hw in ('primary_link', 'primary'))
        self.assertEqual([(w['highway'], w['half']) for w in link.road_lines], [('primary', GS.LANE_WIDTH)])
        self.assertEqual(link.road_lines, parent.road_lines)
        self.assertEqual((link.kind, link.pri, link.road, link.marks),
                         (parent.kind, parent.pri, parent.road, parent.marks))
        self.assertEqual(link.kind[(30, 20)], 'tarmac')
        self.assertTrue(link.marks)

    def test_a_link_on_a_bridge_is_as_wide_as_its_parent_road(self):
        ground = _ground_from_features([
            self.line('1', {'highway': 'trunk_link', 'bridge': 'yes'}, [[10.0, 20.0], [60.0, 20.0]])])
        self.assertIn((30, 22), ground.deck)
        self.assertEqual([w['highway'] for w in ground.deck_road_lines], ['trunk'])

    def test_a_link_widens_only_from_the_same_link_road(self):
        main = self.line('1', {'highway': 'primary', 'ref': 'A1', 'width': '9'}, [[10.0, 20.0], [40.0, 20.0]])
        slip = self.line('2', {'highway': 'primary_link', 'ref': 'A1', 'lanes': '1', 'width': '3'},
                         [[40.0, 20.0], [60.0, 20.0]])
        on = self.line('3', {'highway': 'primary_link', 'ref': 'A1', 'width': '5'}, [[60.0, 20.0], [90.0, 20.0]])
        halves = {w['points'][0]: w['half'] * 2 for w in _ground_from_features([main, slip]).road_lines}
        self.assertEqual(halves[(40.0, 20.0)], 3.0)
        halves = {w['points'][0]: w['half'] * 2 for w in _ground_from_features([main, slip, on]).road_lines}
        self.assertEqual(halves[(40.0, 20.0)], 5.0)

    def test_level_crossings_treat_a_link_as_its_parent_road(self):
        import railway_evidence
        import railway_plan
        self.assertTrue(railway_plan.crossing_is_feature({'highway': 'secondary_link'}))
        points = [(10.0, 20.0), (40.0, 20.0)]
        self.assertEqual(railway_evidence._deck_columns({'highway': 'secondary_link'}, points),
                         railway_evidence._deck_columns({'highway': 'secondary'}, points))


# Carriageways the map clips omit. This is the table that used to live in ground_sources;
# A world may keep the same rows in reference/supplement-roads.json.
_MIGRATED_ROADS = [
    ((50, -42),
     [(6396, -5294), (6460, -5266), (6500, -5248), (6531, -5235)],
     {'highway': 'residential', 'surface': 'asphalt',
      'name': 'road S of Welbeck Ave houses (unmapped in map clip)', 'width': '9'}),
    ((49, -42),
     [(6350, -5322), (6351, -5314), (6355, -5297), (6360, -5282), (6365, -5263), (6370, -5246)],
     {'highway': 'residential', 'surface': 'asphalt',
      'name': 'University Rd south of the junction (unmapped in map clip)', 'width': '9'}),
    ((49, -42),
     [(6352, -5322), (6362, -5316), (6372, -5311), (6385, -5304), (6399, -5298)],
     {'highway': 'residential', 'surface': 'asphalt',
      'name': 'road E from the junction toward Welbeck Ave (unmapped in map clip)', 'width': '9'}),
]


def _supplement_document() -> dict:
    """JSON object ``load_osm`` reads, built from :data:`_MIGRATED_ROADS`."""
    doc: dict = {}
    for cell, pts, tags in _MIGRATED_ROADS:
        doc.setdefault(f'{cell[0]},{cell[1]}', []).append({
            'points': [list(p) for p in pts],
            'tags': dict(tags),
        })
    return doc


def _lines_for(cell: tuple[int, int]) -> list:
    """``load_osm`` line features for ``cell`` from :data:`_MIGRATED_ROADS`."""
    return [(dict(tags), 'line', list(pts)) for owner, pts, tags in _MIGRATED_ROADS if owner == cell]


class SupplementRoadsFileTest(unittest.TestCase):
    """Extra carriageways come only from the active world's optional file."""

    def setUp(self):
        import active_world
        self._previous = active_world.WORLD_ROOT
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        self.addCleanup(self._restore_world)
        active_world.set_world_root(self.root)

    def _restore_world(self):
        import active_world
        active_world.WORLD_ROOT = self._previous

    def _write_file(self, data) -> None:
        path = self.root / 'reference' / 'supplement-roads.json'
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(data))

    def _load(self, cell):
        with mock.patch.object(OF, 'cached_geojson_paths', return_value=[]):
            return GS.load_osm(cell)

    def test_world_without_the_file_gets_no_extra_roads(self):
        self.assertEqual(self._load((49, -42)), [])
        self.assertEqual(self._load((50, -42)), [])

    def test_file_returns_the_same_lines_as_the_old_table(self):
        self._write_file(_supplement_document())
        self.assertEqual(self._load((49, -42)), _lines_for((49, -42)))
        self.assertEqual(self._load((50, -42)), _lines_for((50, -42)))
        self.assertEqual(self._load((0, 0)), [])

    def test_no_selected_world_gets_no_extra_roads(self):
        import active_world
        self._write_file(_supplement_document())
        active_world.WORLD_ROOT = None
        self.assertEqual(self._load((49, -42)), [])
        self.assertEqual(self._load((50, -42)), [])

    def test_cache_lines_stay_ahead_of_the_file(self):
        self._write_file(_supplement_document())
        cache = self.root / 'cache.geojson'
        cache.write_text(json.dumps({
            'type': 'FeatureCollection',
            'features': [{
                'type': 'Feature',
                'properties': {'osm_id': '1', 'highway': 'residential', 'name': 'Mapped Road'},
                'geometry': {'type': 'LineString', 'coordinates': [[6300.0, -5300.0], [6320.0, -5300.0]]},
            }],
        }))
        with mock.patch.object(OF, 'cached_geojson_paths', return_value=[cache]), \
                mock.patch('world_frame.osgb_to_mc', side_effect=lambda e, n: (e, n)):
            feats = GS.load_osm((49, -42))
        self.assertEqual(feats[0][0]['name'], 'Mapped Road')
        self.assertEqual(feats[1:], _lines_for((49, -42)))

    def test_file_that_is_not_an_object_is_refused(self):
        self._write_file([])
        with self.assertRaises(ValueError):
            self._load((49, -42))

    def test_cell_entry_that_is_not_a_list_is_refused(self):
        self._write_file({'49,-42': {'points': []}})
        with self.assertRaises(ValueError):
            self._load((49, -42))


class SidewalkClaimsTest(unittest.TestCase):
    def _ground(self, points, **tags):
        return GS.OSMGround((0, 0), feats=[({'highway': 'primary', **tags}, 'line', points)])

    def test_diagonal_uses_the_mapped_direction(self):
        points = [(20, 20), (90, 90)]
        left, right = (51, 48), (48, 51)
        for way, absent, present in ((points, left, right), (points[::-1], right, left)):
            with self.subTest(way=way):
                ground = self._ground(way, **{'sidewalk:left': 'no'})
                self.assertTrue({absent, present} <= ground.road)
                self.assertIn(absent, ground.no_kerb)
                self.assertNotIn(present, ground.no_kerb)

    def test_acute_bend_assigns_the_outer_corner_to_one_side(self):
        points = [(20, 40), (55, 40), (55, 40), (30, 65)]
        outer = {(57, 40), (57, 39)}
        inner = {(45, 42), (43, 48)}
        for way, sidewalk in ((points, 'right'), (points[::-1], 'left')):
            with self.subTest(sidewalk=sidewalk):
                ground = self._ground(way, sidewalk=sidewalk)
                self.assertTrue(outer | inner <= ground.road)
                self.assertTrue(outer <= ground.no_kerb)
                self.assertFalse(inner & ground.no_kerb)

    def test_side_claims_stop_at_the_cell_margin(self):
        x0, _, x1, _ = cellmath.bounds((0, 0), GS.MARGIN)
        with mock.patch.object(GS, '_left_of', wraps=GS._left_of) as side:
            ground = self._ground([(x0 - 50, 20), (x1 + 50, 20)], sidewalk='right')
        self.assertEqual({x for x, _ in ground.no_kerb}, set(range(x0, x1 + 1)))
        self.assertTrue({(x0 - 1, 19), (x1 + 1, 19)} <= ground.road)
        self.assertEqual(side.call_count, 6 * (x1 - x0 + 1))

    def test_same_way_extracts_supply_sidewalk_tags_in_either_order(self):
        road = {'type': 'Feature', 'properties': {'osm_id': '83', 'highway': 'primary', 'name': 'Mapped'},
                'geometry': {'type': 'LineString', 'coordinates': [[10, 20], [70, 20]]}}
        tagged = {**road, 'properties': {**road['properties'], 'name': 'Tagged',
                                         'other_tags': '"sidewalk:left"=>"no"'}}
        other_road = {**road, 'properties': {**road['properties'], 'name': 'Different way', 'osm_id': '84'}}
        route = {**road, 'properties': {**road['properties'], 'name': 'Route relation', 'type': 'route'},
                 'geometry': {'type': 'MultiLineString', 'coordinates': [road['geometry']['coordinates']]}}
        with tempfile.TemporaryDirectory() as td:
            cache = Path(td)
            paths = [cache / 'untagged.geojson', cache / 'tagged.geojson']
            _write_cache(cache, 'untagged.geojson', [road, other_road, route])
            for start in (10, 30):
                clipped = {**tagged, 'geometry': {'type': 'LineString', 'coordinates': [[start, 20], [70, 20]]}}
                _write_cache(cache, 'tagged.geojson', [clipped])
                for extracts, names in ((paths, ['Mapped', 'Tagged']), (paths[::-1], ['Tagged', 'Mapped'])):
                    with self.subTest(start=start, first=names[0]), \
                            mock.patch.object(OF, 'cached_geojson_paths', return_value=extracts), \
                            mock.patch('world_frame.osgb_to_mc', side_effect=lambda e, n: (e, n)), \
                            mock.patch.object(GS, '_supplement_road_lines', return_value=[]):
                        feats = GS.load_osm((0, 0))
                        unrelated = {'Different way', 'Route relation'}
                        self.assertEqual({t['name'] for t, _, _ in feats if 'sidewalk:left' not in t}, unrelated)
                        copies = [(t, g, p) for t, g, p in feats if t['name'] not in unrelated]
                        expected_names = names[:1] if start == 10 else names
                        self.assertEqual([t['name'] for t, _, _ in copies], expected_names)
                        self.assertEqual({p[0][0] for _, _, p in copies}, {10, start})
                        self.assertTrue(all(t['sidewalk:left'] == 'no' for t, _, _ in copies))
                        ground = GS.OSMGround((0, 0), feats=copies)
                        self.assertTrue({(20, 17), (40, 17)} <= ground.no_kerb)
                        self.assertNotIn((40, 22), ground.no_kerb)


class ManyCellsAndBoxedPolygonsTest(unittest.TestCase):
    """One read for many cells, and rasters bounded by a box, give the same columns (#738)."""

    def test_many_cells_match_one_cell_at_a_time(self):
        def feature(n, kind, coords):
            return {'type': 'Feature', 'properties': {'osm_id': str(n), 'highway': 'residential'},
                    'geometry': {'type': kind, 'coordinates': coords}}

        size = cellmath.CELL
        features = [feature(1, 'LineString', [[5, 5], [size * 3, 5]]),
                    feature(2, 'Point', [size + 5, 9]),
                    feature(3, 'Polygon', [[[0, 0], [size * 2, 0], [size * 2, 8], [0, 0]]])]
        cells = [(0, 0), (1, 0), (2, 0), (7, 7)]
        with tempfile.TemporaryDirectory() as td:
            cache = Path(td)
            _write_cache(cache, 'a.geojson', features)
            _write_cache(cache, 'b.geojson', features)          # duplicates are dropped per cell
            with mock.patch.object(OF, 'cached_geojson_paths', return_value=sorted(cache.glob('*'))), \
                    mock.patch('world_frame.osgb_to_mc', side_effect=lambda e, n: (e, n)):
                many = GS.load_osm_cells(cells)
                self.assertEqual({c: GS.load_osm(c) for c in cells}, many)
        self.assertEqual({(0, 0): ['1', '2', '3'], (1, 0): ['2', '3'], (2, 0): ['1', '3'], (7, 7): []},
                         {c: [t['osm_id'] for t, _kind, _g in rows] for c, rows in many.items()})

    def test_a_boxed_raster_is_the_full_one_cut_to_the_box(self):
        polys = [[[(0.0, 0.0), (90.5, 3.0), (60.0, 77.0), (2.0, 50.0)],
                  [(20.0, 20.0), (40.0, 22.0), (30.0, 45.0)]]]
        full = GS.poly_cells(polys)
        for box in ((10, 10, 35, 35), (-50, -50, 5, 5), (200, 200, 210, 210)):
            x0, z0, x1, z1 = box
            self.assertEqual({(x, z) for x, z in full if x0 <= x <= x1 and z0 <= z <= z1},
                             GS.poly_cells(polys, box), box)


if __name__ == '__main__':
    unittest.main()
