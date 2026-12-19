"""Combined extraction compatibility through the real CLI, with synthetic data."""
from __future__ import annotations

import contextlib
import configparser
import io
import json
import runpy
import shutil
import subprocess
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import active_world
import cell_sources
import osm_extraction as extraction
import station_proposals
import world_frame
from station_fixtures import station_ways


PROVIDER = {'source': 'test-region', 'pbf_filename': 'test-region.osm.pbf',
            'pbf_url': 'https://example.test/region.osm.pbf', 'metadata_key': 'legacy_metadata'}


class RailwayPlatformTests(unittest.TestCase):
    def test_platform_query_fields_are_promoted(self):
        schema = configparser.ConfigParser(interpolation=None)
        schema.read_string('[general]\n' + extraction.OSM_CONFIG.read_text())
        promoted = schema['multipolygons']['attributes'].split(',')
        self.assertIn('railway', promoted)
        self.assertIn('public_transport', promoted)

    @unittest.skipUnless(shutil.which('ogr2ogr'), 'optional GDAL integration requires ogr2ogr')
    def test_closed_platforms_reach_station_with_tracks_through_combined_cli(self):
        frame = world_frame.WorldFrame({'crs': 'EPSG:3857',
                                       'offsets': {'easting': 0, 'northing': 0}, 'y_offset': 0})
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / 'station.osm'
            osm = ET.Element('osm', version='0.6', generator='synthetic-test')
            ways = []
            for row in station_ways(bridge=False):
                refs = {}
                for point in row['points']:
                    if point not in refs:
                        ident = str(len(osm) + 1000)
                        refs[point] = ident
                        lat, lon = world_frame.mc_to_wgs84(*point, frame)
                        ET.SubElement(osm, 'node', id=ident, lat=str(lat), lon=str(lon))
                way = ET.Element('way', id=row['osm_id'])
                ways.append(way)
                for point in row['points']:
                    ET.SubElement(way, 'nd', ref=refs[point])
                tags = dict(row['tags'])
                if row['osm_id'] in ('11', '12'):
                    tags['area'] = 'yes'
                    del tags['public_transport' if row['osm_id'] == '11' else 'railway']
                for key, value in tags.items():
                    ET.SubElement(way, 'tag', k=key, v=value)
            osm.extend(ways)
            ET.ElementTree(osm).write(source, encoding='unicode')
            with mock.patch.object(active_world, 'WORLD_ROOT', root), \
                    mock.patch.object(extraction, 'mc_bbox_to_wgs84_spat', return_value=(-180, -90, 180, 90)), \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(extraction.combined_extractor_main(PROVIDER, [
                    '--pbf', str(source), '--bbox-mc=-20,-40,220,40',
                    '--place', 'fixture', '--layers', 'railway']), 0)
            clip, = (root / 'reference/vector_map/fixture').glob('*.geojson')
            features = json.loads(clip.read_text())['features']
            self.assertEqual(len(features), 4)  # Two tracks, both platforms; no unrelated building/road.
            self.assertEqual({f['geometry']['type'] for f in features}, {'LineString', 'MultiPolygon'})
            proposal, = station_proposals.proposal((0, 0), SimpleNamespace(root=root), frame=frame)
            self.assertEqual({p['osm_id'] for p in proposal['platforms']}, {'11', '12'})
            self.assertTrue(all(p['area'] for p in proposal['platforms']))
            self.assertEqual({t['osm_id'] for t in proposal['tracks']}, {'1', '2'})
            self.assertEqual(proposal['claims'], ['w11', 'w12'])
            self.assertNotIn('refusal', proposal)


class ShopSchemaTests(unittest.TestCase):
    def test_shop_queries_have_promoted_fields_for_both_layers(self):
        schema = configparser.ConfigParser(interpolation=None)
        # GDAL has unsectioned global settings; a named section also works on Python 3.10.
        schema.read_string('[general]\n' + extraction.OSM_CONFIG.read_text())
        queries = extraction.LAYER_PRESETS['shops']
        self.assertEqual({layer for layer, _where, _tags in queries}, {'points', 'multipolygons'})
        for layer, _where, _tags in queries:
            with self.subTest(layer=layer):
                promoted = {name.strip() for name in schema[layer]['attributes'].split(',')}
                self.assertIn('shop', promoted, f'{layer} shop query requires a promoted shop field')

    @unittest.skipUnless(shutil.which('ogr2ogr'), 'optional GDAL smoke check requires ogr2ogr')
    def test_real_gdal_shop_queries_select_point_and_polygon(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / 'shops.osm'
            source.write_text('''<osm version="0.6" generator="synthetic-test">
              <node id="1" lat="0.1" lon="0.1"><tag k="shop" v="convenience"/></node>
              <node id="2" lat="0.2" lon="0.2"/>
              <node id="3" lat="0.2" lon="0.3"/>
              <node id="4" lat="0.3" lon="0.3"/>
              <node id="5" lat="0.3" lon="0.2"/>
              <way id="10"><nd ref="2"/><nd ref="3"/><nd ref="4"/><nd ref="5"/><nd ref="2"/>
                <tag k="building" v="yes"/><tag k="shop" v="supermarket"/>
              </way>
            </osm>''')
            for layer, where, _tags in extraction.LAYER_PRESETS['shops']:
                with self.subTest(layer=layer):
                    output = root / f'{layer}.geojson'
                    extraction.run_ogr2ogr(source, output, layer, where, (0, 0, 1, 1),
                                          schema=extraction.OSM_CONFIG)
                    features = json.loads(output.read_text())['features']
                    self.assertEqual(len(features), 1)
                    expected = 'convenience' if layer == 'points' else 'supermarket'
                    self.assertEqual(features[0]['properties']['shop'], expected)


class CombinedExtractionTests(unittest.TestCase):
    def setUp(self):
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.pbf = self.root / 'downloads' / PROVIDER['pbf_filename']
        self.pbf.parent.mkdir()
        self.pbf.touch()
        self.stack.enter_context(mock.patch.object(active_world, 'WORLD_ROOT', self.root))
        self.stack.enter_context(mock.patch.object(extraction, 'to_osgb', side_effect=lambda x, z: (x, z)))
        self.stack.enter_context(mock.patch.object(extraction, 'osgb_to_wgs84',
                                                   side_effect=lambda e, n: (n / 1000, e / 1000)))
        self.run = self.stack.enter_context(mock.patch.object(extraction.subprocess, 'run',
                                                             side_effect=self.write_extract))
        self.stdout, self.stderr = io.StringIO(), io.StringIO()
        self.stack.enter_context(contextlib.redirect_stdout(self.stdout))
        self.stack.enter_context(contextlib.redirect_stderr(self.stderr))

    @staticmethod
    def write_extract(command, **kwargs):
        """A real query produces one synthetic feature; command[-3] is its staging file."""
        Path(command[-3]).write_text(json.dumps({'type': 'FeatureCollection', 'features': [
            {'type': 'Feature', 'properties': {'osm_id': '123'},
             'geometry': {'type': 'Point', 'coordinates': [0, 0]}}]}))
        return subprocess.CompletedProcess(command, 0, '', '')

    def invoke(self, *args):
        return extraction.combined_extractor_main(PROVIDER, list(args))

    def output(self, filename, place='survey'):
        return self.root / 'reference' / 'vector_map' / place / filename

    def test_furniture_always_uses_explicit_schema_and_world_override(self):
        schema = self.pbf.parent / 'osmconf.ini'
        for override in (False, True):
            with self.subTest(override=override):
                if override:
                    schema.write_text('[points]\nattributes=amenity,highway\n')
                self.assertEqual(self.invoke('--at', '1,1', '--cell', '--place', 'survey',
                                             '--layers', 'furniture', '--force'), 0)
                command = self.run.call_args.args[0]
                offset = command.index('OSM_CONFIG_FILE')
                self.assertEqual(command[offset - 1], '--config')
                self.assertEqual(command[offset + 1], str(schema if override else extraction.OSM_CONFIG))
                self.assertIn('amenity', command[command.index('-where') + 1])
                self.assertEqual(command[-1], 'points')
                self.assertNotIn('-clipsrc', command)
                self.assertIn('COORDINATE_PRECISION=7', command)

    def test_inclusive_negative_cell_combines_layers_and_preserves_metadata(self):
        self.assertEqual(self.invoke('--at=-1,-1', '--cell', '--place', 'Survey',
                                     '--layers', 'amenity,shops'), 0)
        path = self.output('amenity+shops-cell--128--128.geojson')
        doc = json.loads(path.read_text())
        self.assertEqual(doc['name'], path.stem)
        self.assertEqual(doc['legacy_metadata'], {
            'source': PROVIDER['source'], 'pbf': 'downloads/test-region.osm.pbf',
            'pbf_url': PROVIDER['pbf_url'], 'bbox_mc': [-128, -128, -1, -1],
            'spat_wgs84': [-0.128, -0.128, -0.001, -0.001],
            'layers': ['amenity', 'shops'], 'place': 'Survey'})
        self.assertEqual([f['properties']['osm_layer'] for f in doc['features']],
                         ['amenity', 'amenity', 'shops', 'shops'])
        self.assertEqual(self.run.call_count, 4)
        self.assertFalse((self.root / 'reference/manifest.jsonl').exists())

    def test_add_registers_real_manifest_and_refuses_duplicates(self):
        args = ('--bbox-mc', '0,0,127,127', '--place', 'survey', '--layers', 'furniture',
                '--add', '--models', 'context,landscape', '--useful', 'maybe',
                '--not-for', 'roof,private_interior', '--notes', 'Surveyed furniture')
        self.assertEqual(self.invoke(*args), 0)
        manifest = self.root / 'reference/manifest.jsonl'
        before = manifest.read_bytes()
        row = json.loads(before)
        self.assertEqual(row['path'], 'vector_map/survey/furniture-bbox-0-0-127-127.geojson')
        self.assertEqual(row['source'], PROVIDER['source'])
        self.assertEqual(row['url'], PROVIDER['pbf_url'])
        self.assertEqual(row['bbox_mc'], [0, 0, 127, 127])
        self.assertEqual(row['mc_tiles'], ['128:0:0'])
        self.assertEqual(row['models'], ['context', 'landscape'])
        self.assertEqual(row['not_for'], ['roof', 'private_interior'])
        self.assertEqual(row['useful'], 'maybe')
        self.assertEqual(row['notes'], 'Surveyed furniture')
        self.assertEqual(self.invoke(*args, '--force'), 1)
        self.assertEqual(manifest.read_bytes(), before)

    def test_add_registers_extraction_through_linked_provider_folder(self):
        reference = self.root / 'reference'
        reference.mkdir()
        shared = self.root / 'shared-osm'
        shared.mkdir()
        (reference / 'osm').symlink_to(shared, target_is_directory=True)
        (reference / 'vector_map').symlink_to('osm', target_is_directory=True)
        self.assertEqual(self.invoke('--bbox-mc', '0,0,127,127', '--place', 'survey',
                                     '--layers', 'furniture', '--add'), 0)
        row = json.loads((reference / 'manifest.jsonl').read_text())
        self.assertEqual(row['path'], 'vector_map/survey/furniture-bbox-0-0-127-127.geojson')
        self.assertEqual((reference / row['path']).resolve(),
                         (shared / 'survey' / 'furniture-bbox-0-0-127-127.geojson').resolve())

    def test_existing_output_needs_force_and_failure_preserves_it(self):
        args = ('--at', '1,1', '--cell', '--place', 'survey', '--layers', 'buildings')
        path = self.output('buildings-cell-0-0.geojson')
        path.parent.mkdir(parents=True)
        path.write_bytes(b'previous-good-evidence')
        self.assertEqual(self.invoke(*args), 1)
        self.run.assert_not_called()
        self.run.side_effect = subprocess.CalledProcessError(1, 'ogr2ogr', stderr='no amenity column')
        self.assertEqual(self.invoke(*args, '--force'), 2)
        self.assertEqual(path.read_bytes(), b'previous-good-evidence')
        self.assertIn('no amenity column', self.stderr.getvalue())
        self.assertEqual(list(path.parent.iterdir()), [path])

    def test_failed_later_query_preserves_whole_combined_file(self):
        args = ('--at', '1,1', '--cell', '--place', 'survey', '--layers', 'amenity', '--force')
        path = self.output('amenity-cell-0-0.geojson')
        path.parent.mkdir(parents=True)
        path.write_bytes(b'previous-good-evidence')
        calls = 0

        def fail_second(command, **kwargs):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise subprocess.CalledProcessError(1, command, stderr='second query failed')
            return self.write_extract(command, **kwargs)

        self.run.side_effect = fail_second
        self.assertEqual(self.invoke(*args), 2)
        self.assertEqual(calls, 2)
        self.assertEqual(path.read_bytes(), b'previous-good-evidence')

    def test_malformed_geojson_does_not_replace_good_evidence(self):
        path = self.output('buildings-cell-0-0.geojson')
        path.parent.mkdir(parents=True)
        path.write_bytes(b'previous-good-evidence')
        self.run.side_effect = lambda command, **kw: Path(command[-3]).write_text('broken JSON')
        self.assertEqual(self.invoke('--at', '1,1', '--cell', '--place', 'survey', '--force'), 2)
        self.assertEqual(path.read_bytes(), b'previous-good-evidence')

    def test_dry_run_has_default_radius_and_makes_no_outputs(self):
        self.assertEqual(self.invoke('--at', '10,20', '--place', 'survey', '--dry-run'), 0)
        self.run.assert_not_called()
        self.assertFalse((self.root / 'reference').exists())
        self.assertIn('buildings-r200m-at-10-20.geojson', self.stdout.getvalue())
        self.assertIn('bbox_mc -190,-180 → 210,220', self.stdout.getvalue())

    def test_prepare_dir_interface_keeps_legacy_tree_and_output_name(self):
        self.assertEqual(self.invoke('--at', '128,256', '--cell', '--layers', 'buildings,highways',
                                     '--pbf', str(self.pbf), '--dir', 'osm/prepared-1-2', '--force'), 0)
        path = self.root / 'reference/osm/prepared-1-2/buildings+highways-cell-128-256.geojson'
        self.assertTrue(path.is_file())
        self.assertEqual(json.loads(path.read_text())['legacy_metadata']['place'], '')

    def test_osgb_and_custom_radius_preserve_centre_and_name(self):
        with mock.patch.object(extraction, 'to_mc', return_value=(10, 20)) as convert:
            self.assertEqual(self.invoke('--osgb', '100,200', '--radius-m', '12', '--place', 'survey'), 0)
        convert.assert_called_once_with(100.0, 200.0)
        self.assertTrue(self.output('buildings-r12m-at-10-20.geojson').is_file())

    def test_wgs_bbox_conversion_keeps_inclusive_normalised_box(self):
        with mock.patch.object(extraction.ref_manifest, 'wgs84_to_osgb',
                               side_effect=lambda lat, lon: (int(lon * 1000), int(lat * 1000))), \
                mock.patch.object(extraction, 'to_mc', side_effect=lambda e, n: (e, n)):
            self.assertEqual(self.invoke('--bbox-wgs', '0.01,0.02,0.03,0.04', '--place', 'survey'), 0)
        path = self.output('buildings-bbox-10-20-30-40.geojson')
        self.assertEqual(json.loads(path.read_text())['legacy_metadata']['bbox_mc'], [10, 20, 30, 40])

    def test_custom_gdal_query_and_external_pbf(self):
        pbf = self.root / 'custom.pbf'
        pbf.touch()
        self.assertEqual(self.invoke('--bbox-mc', '30,40,10,20', '--place', 'survey',
                                     '--pbf', str(pbf), '--gdal-layer', 'points',
                                     '--where', "amenity = 'bench'", '--add'), 0)
        command = self.run.call_args.args[0]
        self.assertEqual(command[-2:], [str(pbf), 'points'])
        self.assertEqual(command[command.index('-where') + 1], "amenity = 'bench'")
        row = json.loads((self.root / 'reference/manifest.jsonl').read_text())
        self.assertEqual(row['models'], ['context'])

    def test_missing_download_never_runs_gdal(self):
        self.pbf.unlink()
        self.assertEqual(self.invoke('--at', '1,1', '--place', 'survey'), 2)
        self.run.assert_not_called()
        self.assertFalse((self.root / 'reference').exists())
        self.assertIn(PROVIDER['pbf_url'], self.stderr.getvalue())

    def test_real_shim_calls_synthetic_combined_provider_with_full_default_set(self):
        package = self.root / 'providers/test-map'
        package.mkdir(parents=True)
        (package / 'osm_extract.py').write_text(
            'from script_env import ROOT\n'
            'from osm_extraction import LAYER_PRESETS, combined_extractor_main\n'
            f'CONFIG = {PROVIDER!r}\n'
            "DEFAULT_PBF = ROOT / 'downloads' / CONFIG['pbf_filename']\n"
            'def main(argv=None): return combined_extractor_main(CONFIG, argv)\n')
        rows = {'providers': [{'id': 'test-map', 'types': ['vector_map'], 'package': 'providers/test-map'}]}
        with mock.patch.object(cell_sources, 'load_place_sources', return_value=rows), \
                mock.patch.object(cell_sources, 'provider_package_dir', return_value=package):
            shim = runpy.run_path(str(extraction.TOOL_ROOT / 'shims/osm_extract.py'))
        self.assertEqual(Path(shim['DEFAULT_PBF']), self.pbf)
        self.assertEqual(shim['main'](['--at', '1,1', '--cell', '--dir', 'prepared', '--force']), 0)
        wheres = [call.args[0][call.args[0].index('-where') + 1] for call in self.run.call_args_list]
        self.assertTrue(any('amenity' in where and 'bench' in where for where in wheres))
        outputs = list((self.root / 'reference/vector_map/prepared').glob('*.geojson'))
        self.assertEqual(len(outputs), 1)
        doc = json.loads(outputs[0].read_text())
        self.assertIn('furniture', doc['legacy_metadata']['layers'])
        self.assertIn('trees', doc['legacy_metadata']['layers'])
