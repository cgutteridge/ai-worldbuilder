"""Evidence summaries use synthetic reads and finished plans, never a live save."""
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest import mock

import build_evidence as E
import feature_build as F
import house_build as H
from feature_build_fixtures import (
    _StoneWorld, build_spec, start_lidar_fixture as setUpModule,
    stop_lidar_fixture as tearDownModule,
)
from site_kit import Plan


class SummaryTest(unittest.TestCase):
    def test_combined_run_needs_reads_not_just_available_photos(self):
        spec = {'ways': {'1': 'a', '2': 'b'},
                'evidence_reads': {'a': {'street_photos': ['read-1']}, 'b': {'street_photos': []}}}
        gap, = E.street_read_gaps(spec)
        self.assertIn('missing for b', gap['text'])
        self.assertIn('--ways 1 2', gap['clear'])
        spec['evidence_reads']['b']['street_photos'] = ['read-2']
        self.assertEqual(E.street_read_gaps(spec), [])
        self.assertEqual(E.street_read_gaps({'ways': {'1': 'a'}}), [])

    def test_photo_front_needs_its_read_ids_and_reports_its_direction(self):
        good = {'street_photos': ['read-1'], 'front_street': {'face': 'N', 'evidence_ids': ['read-1']}}
        spec = {'ways': {'1': 'a'}, 'evidence_reads': {'a': good}}
        E.validate_reads(spec, 'fixture')
        self.assertIn('front N checked against street photos: read-1', E.read_parts(spec, 'a'))
        for checked in ({'face': 'bad', 'evidence_ids': ['read-1']},
                        {'face': 'N', 'evidence_ids': []},
                        {'face': 'N', 'evidence_ids': ['not-read']}):
            with self.subTest(checked=checked), self.assertRaises(SystemExit):
                E.validate_reads({**spec, 'evidence_reads': {'a': {**good, 'front_street': checked}}}, 'fixture')

    def test_reads_are_explicit_and_old_photo_provenance_is_recognized(self):
        spec = {'ways': {'1': 'hall'}, 'notes': 'photos/aerial.png: verified'}
        self.assertIn('street photo read unrecorded', E.read_parts(spec, 'hall'))
        self.assertIn('front unverified', '; '.join(E.read_parts(spec, 'hall')))
        spec['evidence_reads'] = {'hall': {
            'street_photos': [], 'front_aerial': 'aerial-1',
            'roof_colour_override': {'measured': 'red tile', 'image': 'brick', 'reason': 'aerial-1 brown roof'},
        }}
        E.validate_reads(spec, 'fixture')
        parts = E.read_parts(spec, 'hall')
        self.assertIn('street photo absent (none read)', parts)
        self.assertIn('front checked against aerial: aerial-1', parts)
        self.assertIn('measured red tile -> brick', parts[-1])
        spec['facade_plan'] = {'hall': {'entrances': [{'provenance': {
            'source': 'photo_read', 'evidence_ids': ['street-1'], 'unresolved_reason': ''}}]}}
        self.assertEqual(E.read_parts(spec, 'hall')[0], 'street photo read: street-1')
        for change in ({'street_photos': True}, {'front_aerial': True},
                       {'roof_colour_override': {'image': 'brick'}},
                       {'roof_colour': {'source': 'image (measured colour)', 'family': 'brick'}},
                       {'roof_colour': {'source': 'image', 'family': ''}}, {'typo': True}):
            with self.subTest(change=change), self.assertRaises(SystemExit):
                E.validate_reads({**spec, 'evidence_reads': {'hall': change}}, 'fixture')

    def test_house_roof_colour_source_survives_summary(self):
        spec = {'ways': {'1': 'a'}, 'evidence_reads': {'a': {'roof_colour': {
            'source': 'image', 'family': 'deepslate_brick', 'look': 'grey_slate'}}}}
        E.validate_reads(spec, 'fixture')
        self.assertIn('roof colour deepslate_brick (image)', E.read_parts(spec, 'a')[-1])

    def test_counts_are_per_building_and_face_and_do_not_change_the_plan(self):
        spec = {'name': 'pair', 'ways': {'1': 'hall', '2': 'house'},
                'facade_plan': {'hall': {'entrances': [{'leaves': 2}, {}]}}}
        plan = Plan('pair')
        plan.set(0, 1, 0, 'oak_door[half=lower]')
        plan.set(1, 1, 0, 'oak_door[half=lower]')
        hall = SimpleNamespace(no='hall', cells={(0, 0), (1, 0)},
                               door_provenance={(0, 0): {'source': 'register_entry'}},
                               entrance_placements={0: {(0, 0)}, 1: {(1, 0)}})
        house = SimpleNamespace(no='house', cells={(9, 9)})
        before = dict(plan.cells)
        with redirect_stdout(io.StringIO()):
            lines = E.attach_summary(plan, spec, [hall, house], {
                'hall': {'W': {'outcomes': {'panes': 15, 'jamb outside wall': 2},
                               'intended_openings': 17, 'dropped_openings': 2, 'partial_openings': 0},
                         'S': {'outcomes': {'solid-glass': 3, 'corner pier / tread too short': 4},
                               'intended_openings': 2, 'dropped_openings': 1, 'partial_openings': 0}},
                'house': {}})
        self.assertIn('doors guessed 1, missing 1 (hall; 2 placed leaves)', lines[0])
        self.assertIn('west face 2 of 17 openings dropped', lines[0])
        self.assertIn('2 of 17 glass voxels dropped (jamb outside wall=2)', lines[0])
        self.assertIn('south face 1 of 2 openings dropped', lines[0])
        self.assertIn('doors guessed 0, missing 1 (house; 0 placed leaves)', lines[1])
        self.assertIn('WARNING: no door', lines[1])
        self.assertEqual(plan.cells, before)
        self.assertEqual(plan.evidence_summary, lines)

    def test_a_shop_door_on_the_squared_line_outside_the_footprint_still_counts(self):
        # #511: a squared front puts its door on the line, which can be one block outside the footprint
        plan = Plan('shop')
        plan.set(5, 1, 0, 'oxidized_copper_door[half=lower]')
        shop = SimpleNamespace(no='shop', cells={(6, 0), (7, 0)}, door_cells={(5, 0)})
        with redirect_stdout(io.StringIO()):
            lines = E.attach_summary(plan, {'name': 'shop', 'ways': {'1': 'shop'}}, [shop], {'shop': {}})
        self.assertIn('doors guessed 1, missing 0 (shop; 1 placed leaves)', lines[0])
        self.assertNotIn('WARNING: no door', lines[0])

    def test_six_glass_voxels_are_one_window_and_partial_loss_is_distinct(self):
        from window_openings import Window
        candidates = [Window((x, y, 0), 'N') for x in range(3) for y in range(2)]
        fit = E.window_fit_summary(candidates, {}, {'N': {'jamb outside wall': 6}})['N']
        self.assertEqual((fit['intended_openings'], fit['dropped_openings'], fit['partial_openings']), (1, 1, 0))
        fit = E.window_fit_summary(candidates, {(0, 0, 0): 'glass'},
                                    {'N': {'panes': 1, 'jamb outside wall': 5}})['N']
        self.assertEqual((fit['intended_openings'], fit['dropped_openings'], fit['partial_openings']), (1, 0, 1))

    def test_status_uses_latest_landed_snapshot_and_reports_legacy_unknown(self):
        entry = lambda lines, **kw: SimpleNamespace(
            kind='build', status='landed', undone=False, meta={'evidence_summary': lines}, **kw)
        old, latest, undone = entry(['old']), entry(['latest']), entry(['undone'])
        undone.undone = True
        reg = SimpleNamespace(entries=lambda **kw: [old, latest, undone])
        self.assertEqual(E.status_lines(reg, 'hall'), ['latest'])
        latest.meta = {}
        self.assertEqual(E.status_lines(reg, 'hall'), ['evidence summary unrecorded'])

    def test_typology_keeps_read_metadata_and_defers_fit_counts_to_the_builder(self):
        import typology_spec as T
        building = {'way_id': '1', 'cells': {(x, z) for x in range(8) for z in range(7)},
                    'tags': {'building': 'retail', 'building:levels': '2'},
                    'lidar_m': 6, 'profile': None}
        streets = [[(-20, 30), (80, 30)]]
        plain = T.generate([building], streets)
        self.assertIn('street photo absent (none read)', plain['evidence_summary'][0])
        read = {'way_id': '1', 'status': 'read', 'fields': {}, 'notes': '', 'asks': [],
                'unsure': [], 'patch': {'evidence_reads': {'street_photos': ['street-frame']}}}
        report = T.generate([building], streets, reader=lambda *_: read)
        self.assertIn('street photo read: street-frame', report['evidence_summary'][0])
        self.assertIn('window fit not evaluated', report['evidence_summary'][0])
        self.assertEqual(report['specs'][0]['spec']['evidence_reads']['a']['street_photos'], ['street-frame'])


class BuilderOutputTest(unittest.TestCase):
    def test_unresolved_door_with_null_or_absent_leaves_is_reported_in_dry_run_and_apply(self):
        cells = {(x, z) for x in range(10, 15) for z in range(20, 25)}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'unresolved.json'
            for leaf_fields in ({}, {'leaves': None}, {'leaves': 2}):
                spec = build_spec(storeys=2)
                spec['facade_plan'] = {'A': {'entrances': [{
                    'id': 'unknown-door', **leaf_fields,
                    'provenance': {'source': 'inference', 'confidence': 'low',
                                   'evidence_ids': [], 'unresolved_reason': 'no portal or photo'},
                }]}}
                path.write_text(json.dumps(spec))
                for apply in (False, True):
                    with self.subTest(leaves=leaf_fields, apply=apply), redirect_stdout(io.StringIO()) as out, \
                            mock.patch.object(F, 'apply') as writer, mock.patch.object(F, 'preview'), \
                            mock.patch.object(F, 'landed_build_seqs', return_value=[]), \
                            mock.patch('readiness_evidence.require_feature_ready'), \
                            mock.patch('landmark_gate.require_landmark_street_check'):
                        plan = F.run(path, do_apply=apply, footprints={'A': cells}, world=_StoneWorld())
                    self.assertIn(f'missing {leaf_fields.get("leaves") or 1} (A;', out.getvalue())
                    self.assertIn('WARNING: no door; supplied entrances unresolved or not fitted', out.getvalue())
                    self.assertEqual(writer.call_args.kwargs['dry'], not apply)
                    self.assertEqual(writer.call_args.kwargs['meta']['evidence_summary'], plan.evidence_summary)

    def test_feature_dry_run_and_apply_share_warnings_and_journal_snapshot(self):
        spec = build_spec(storeys=2)
        spec['evidence_reads'] = {'A': {'street_photos': []}}
        cells = {(x, z) for x in range(10, 15) for z in range(20, 25)}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'hall.json'
            path.write_text(json.dumps(spec))
            for apply in (False, True):
                with self.subTest(apply=apply), redirect_stdout(io.StringIO()) as out, \
                        mock.patch.object(F, 'apply') as writer, mock.patch.object(F, 'preview'), \
                        mock.patch.object(F, 'landed_build_seqs', return_value=[]), \
                        mock.patch.object(F.Build, 'floor_y', return_value=29), \
                        mock.patch('readiness_evidence.require_feature_ready'), \
                        mock.patch('landmark_gate.require_landmark_street_check'):
                    plan = F.run(path, do_apply=apply, footprints={'A': cells}, world=_StoneWorld())
                self.assertIn('A: base Y=29; storeys=2;', out.getvalue())
                self.assertIn('street photo absent (none read)', out.getvalue())
                self.assertIn('WARNING: no door', out.getvalue())
                self.assertIn('front unverified', out.getvalue())
                self.assertIn('WARNING no roof_parts table', out.getvalue())
                self.assertIn('spec predates roof-rule fixes', out.getvalue())
                self.assertEqual(writer.call_args.kwargs['dry'], not apply)
                self.assertEqual(writer.call_args.kwargs['meta']['evidence_summary'], plan.evidence_summary)

    def test_house_dry_run_and_apply_report_missing_door_and_window_fit(self):
        cells = {'1': {(x, z) for x in range(10, 15) for z in range(20, 25)},
                 '2': {(x, 30) for x in range(20, 25)}}
        index = mock.Mock()
        index.buildings = [(None, {'osm_way_id': way}) for way in cells]
        index.cells.return_value = {c: i for i, columns in enumerate(cells.values()) for c in columns}
        live = SimpleNamespace(block=lambda x, y, z: 'minecraft:stone' if y <= 40 else 'minecraft:air')
        spec = {'name': 'houses', 'ways': {'1': 'house', '2': 'sliver'},
                'roofs': {'house': 'brick', 'sliver': 'brick'},
                'groups': [{'nos': ['house', 'sliver'], 'front': 'N'}],
                'evidence_reads': {'house': {'street_photos': []}}}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'houses.json'
            path.write_text(json.dumps(spec))
            for apply in (False, True):
                with self.subTest(apply=apply), redirect_stdout(io.StringIO()) as out, \
                        mock.patch.object(H.osm_footprints, 'OSMIndex', return_value=index), \
                        mock.patch.object(H.osm_footprints, 'guard', return_value={'outside': {}}), \
                        mock.patch.object(H, 'fresh_planning_world', return_value=live), \
                        mock.patch('floor_reference.floor_reference', return_value=40), \
                        mock.patch('readiness_evidence.require_feature_ready'), \
                        mock.patch.object(H, 'preview'), mock.patch.object(H, 'apply', return_value=None) as writer:
                    plan = H.run(path, do_apply=apply, overwrite=True)
                self.assertIn('WARNING: no door', out.getvalue())
                self.assertIn('missing 1 (sliver;', out.getvalue())
                self.assertIn('WARNING: windows dropped:', out.getvalue())
                self.assertEqual(writer.call_args.kwargs['dry'], not apply)
                self.assertEqual(writer.call_args.kwargs['meta']['evidence_summary'], plan.evidence_summary)
