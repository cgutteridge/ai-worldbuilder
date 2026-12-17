"""Synthetic acceptance fixtures for explicit rear-extension parts on the feature builder."""
from __future__ import annotations

from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock
import hashlib
import io
import json
import tempfile
import unittest

from feature_build_fixtures import (
    _StoneWorld,
    build_spec,
    start_lidar_fixture as setUpModule,
    stop_lidar_fixture as tearDownModule,
)
from cellmath import DIRS, cell_of
import feature_build as F
import feature_parts as FP
from roof_material import family_variants

CENTRE = (12, 22)   # parent spans 5x5 columns around this point


def columns(front, centre, u_range, w_range):
    """Columns across (u) and behind (w) the parent for any front direction/mirror."""
    dx, dz = DIRS[front]
    rear = (-dx, -dz)
    across = (-rear[1], rear[0])
    return [(centre[0] + u * across[0] + w * rear[0], centre[1] + u * across[1] + w * rear[1])
            for u in u_range for w in w_range]


def polygon(cols):
    xs, zs = [c[0] for c in cols], [c[1] for c in cols]
    x0, x1, z0, z1 = min(xs), max(xs) + 1, min(zs), max(zs) + 1
    return [[x0, z0], [x1, z0], [x1, z1], [x0, z1]]


def part_row(front='S', centre=CENTRE, u=(-1, 0, 1), w=range(3, 7), **updates):
    cols = columns(front, centre, u, w)
    a, b = columns(front, centre, (0,), (2, 3))
    row = {'name': 'rear', 'parent': 'A', 'kind': 'rear_extension', 'polygon': polygon(cols),
           'connection': [list(a), list(b)], 'wall_height': 3,
           'roof': {'kind': 'flat', 'material': 'brick'},
           'evidence': [{'source': 'synthetic fixture', 'date': '2000-01-01',
                         'supports': ['outline', 'height', 'parent', 'rear', 'connection']}]}
    row.update(updates)
    return row, set(cols), tuple(a), tuple(b)


def parent_cells(centre=CENTRE):
    return {(x, z) for x in range(centre[0] - 2, centre[0] + 3)
            for z in range(centre[1] - 2, centre[1] + 3)}


class Fixture(unittest.TestCase):
    def plan(self, parts=None, *, front='S', storeys=2, centre=CENTRE, cells=None, spec_extra=None,
             heights=None, part_height=3, owners=None, foreign=None, inject=None, part_cols=None,
             second=False, second_centre=(60, 22)):
        cells = cells if cells is not None else parent_cells(centre)
        spec = build_spec(storeys=storeys, kind='flat')
        spec['groups'][0]['front'] = front
        spec.update(spec_extra or {})
        footprints = {'A': set(cells)}
        if second:   # a second, independent parent B far to the east
            spec['ways']['98'] = 'B'
            spec['storeys']['B'] = storeys
            spec['roofs']['B'] = dict(spec['roofs']['A'])
            spec['groups'].append({'nos': ['B'], 'front': front, 'mode': 'each'})
            footprints['B'] = parent_cells(second_centre)
        if parts is not None:
            spec['parts'] = parts
        if heights is None:
            heights = dict.fromkeys(cells, 50 + 3 * storeys + 2)
            heights.update(dict.fromkeys(footprints.get('B', ()), 50 + 3 * storeys + 2))
            heights.update(dict.fromkeys(part_cols or (), 50 + part_height))
            for row in parts or ():
                try:
                    import house_parts
                    heights.update(dict.fromkeys(house_parts.requested_columns(row), 50 + row.get('wall_height', 3)))
                except Exception:
                    pass
        detail = F.Build.details

        def details(builder):
            detail(builder)
            if inject:
                inject(builder)

        out = io.StringIO()
        with mock.patch('feature_parts.house_parts.surface_heights', return_value=heights) as dsm, \
                mock.patch('feature_parts.feature_build_owners', return_value=owners or {}) as own, \
                mock.patch.object(F.Build, 'details', details), \
                mock.patch.object(F, 'guard_door_frames'), \
                mock.patch.object(F.Build, '_foreign_cells', return_value=set(foreign or ())), \
                redirect_stdout(out):
            builder = F.Build(spec, footprints=footprints, world=_StoneWorld())
            plan = builder.build()
        return plan, builder, out.getvalue(), dsm, own

    def base_cells(self, **kw):
        kw.pop('parts', None)
        return self.plan(**kw)[0].cells


class AcceptedTest(Fixture):
    def check_accepted(self, front, **kw):
        row, part, a, b = part_row(front, **{k: v for k, v in kw.items() if k in ('u', 'w', 'wall_height', 'roof')})
        extra = {k: v for k, v in kw.items() if k not in ('u', 'w', 'wall_height', 'roof')}
        base = self.base_cells(front=front, **extra)
        plan, builder, out, _, _ = self.plan([row], front=front, **extra)
        report = plan.part_reports[0]
        self.assertEqual(report['status'], 'accepted', report)
        floor = builder.features[0].b
        height = row['wall_height']
        cells = parent_cells()
        # parent roof and everything above the part roof, outside the part, is unchanged
        keep = lambda cs: {q: s for q, s in cs.items()
                           if q[1] >= floor + height and (q[0], q[2]) not in part}
        self.assertEqual(keep(plan.cells), keep(base))
        contact = {c for c in cells if any((c[0] + u, c[1] + v) in part for u, v in FP.N4)}
        changed = {q for q in set(plan.cells) | set(base) if plan.cells.get(q) != base.get(q)}
        self.assertTrue(all((q[0], q[2]) in part or (q[0], q[2]) in contact for q in changed))
        self.assertTrue(all(q[1] < floor + height for q in changed if (q[0], q[2]) not in part))
        wall = 'minecraft:bricks'
        for c in contact - {a}:
            for y in range(floor + 1, floor + height):
                self.assertEqual(plan.cells[c[0], y, c[1]], wall)
        for c in (a, b):
            self.assertEqual(plan.cells[c[0], floor, c[1]], 'minecraft:smooth_stone')
            for y in (floor + 1, floor + 2):
                self.assertEqual(plan.cells[c[0], y, c[1]], 'minecraft:air')
        for c in part:
            self.assertNotIn('_door', plan.cells[c[0], floor + 1, c[1]])
            self.assertEqual(plan.cells[c[0], floor + height, c[1]],
                             'minecraft:' + family_variants(row['roof']['material'])['full'])
            self.assertEqual(plan.cells[c[0], floor - 1, c[1]], 'minecraft:stone')
            self.assertEqual(plan.cells[c[0], floor + height + 3, c[1]], 'minecraft:air')
        self.assertTrue(all(not any('_door' in s for (x, y, z), s in plan.cells.items() if (x, z) in part)
                            for _ in (0,)))
        self.assertIn('feature part', out)
        return plan

    def test_every_direction_and_mirror(self):
        for front in 'NSEW':
            with self.subTest(front=front):
                self.check_accepted(front)

    def test_differing_dimensions_heights_and_materials(self):
        plan = self.check_accepted('E', storeys=3, wall_height=4, u=(-2, -1, 0, 1, 2), w=range(3, 6),
                                   roof={'kind': 'flat', 'material': 'stone'}, part_height=4)
        self.assertEqual(plan.part_reports[0]['roof_y'], 54)

    def test_entry_exposes_inputs_stamp_and_metadata(self):
        row, part, _, _ = part_row()
        plan = self.plan([row])[0]
        self.assertIn(cell_of(*next(iter(part))), plan._input_cells)
        self.assertIn('explicit rear-extension parts', plan.outside_footprint_ok)
        self.assertEqual(plan.part_reports[0]['evidence'], row['evidence'])
        self.assertEqual(plan.part_reports[0]['parent'], 'A')

    def test_shared_face_glazing_is_suppressed_and_reported(self):
        def glaze(builder):
            builder.set(11, 51, 20, 'glass_pane')
            builder.set(10, 51, 22, 'glass_pane')    # side face, not shared
        row, part, _, _ = part_row()
        base = self.plan(inject=glaze)[0].cells
        shared = {c for c in parent_cells() if any((c[0] + u, c[1] + v) in part for u, v in FP.N4)}
        expected = sum('glass' in base.get((c[0], y, c[1]), '') for c in shared for y in (51, 52))
        self.assertGreaterEqual(expected, 1)
        plan = self.plan([row], inject=glaze)[0]
        self.assertEqual(plan.part_reports[0]['suppressed_glazing'], expected)
        self.assertEqual(plan.cells[11, 51, 20], 'minecraft:bricks')
        self.assertEqual(plan.cells[10, 51, 22], 'minecraft:glass_pane')

    def test_parent_entrance_or_detail_on_shared_face_refuses_whole_part(self):
        for block in ('oak_door[half=lower]', 'lantern'):
            def inject(builder, block=block):
                builder.set(11, 51, 20, block)
            base = self.base_cells(inject=inject)
            plan = self.plan([part_row()[0]], inject=inject)[0]
            self.assertEqual(plan.part_reports[0]['status'], 'refused')
            self.assertEqual(plan.cells, base)

    def test_parent_stoop_on_part_column_refuses(self):
        row, part, _, _ = part_row()
        col = sorted(part)[0]
        def stoop(builder):
            builder.set(col[0], 50, col[1], 'stone_stairs')
        plan = self.plan([row], inject=stoop)[0]
        self.assertIn('occupies', plan.part_reports[0]['reason'])


class PitchedParentTest(Fixture):
    PITCHED = {'roofs': {'A': {'kind': 'pitched', 'material': 'brick'}}}

    def run_case(self, inject=None, **row_kw):
        row, part, _, _ = part_row(**row_kw)
        base = self.plan(spec_extra=self.PITCHED, inject=inject)
        plan, builder, *_ = self.plan([row], spec_extra=self.PITCHED, inject=inject)
        return row, part, base[0].cells, plan, builder

    def test_parent_roof_and_details_survive_over_part_columns(self):
        def details(builder):
            b = builder.features[0].b
            for x, z in sorted(part_row()[1]):
                if any((x, y, z) in builder.p.cells for y in range(b + 6, b + 9)):
                    builder.set(x, b + 5, z, 'lantern')    # under an eave overhang
                    builder.set(x, b + 8, z, 'lantern')    # above the old clear range start
                    return
        row, part, base, plan, builder = self.run_case(details)
        self.assertEqual(plan.part_reports[0]['status'], 'accepted', plan.part_reports[0])
        b, height = builder.features[0].b, row['wall_height']
        fringe = {q for q in base if (q[0], q[2]) in part and q[1] > b + height and base[q] != 'minecraft:air'}
        self.assertTrue(any('_stairs' in s for s in (base[q] for q in fringe)), 'fixture lacks overhang')
        self.assertTrue(any(base[q] == 'minecraft:lantern' for q in fringe), 'fixture lacks detail')
        # the complete parent above the deck, part columns included, is unchanged
        above = lambda cs: {q: s for q, s in cs.items() if q[1] > b + height and s != 'minecraft:air'}
        self.assertEqual(above(plan.cells), above(base))

    def test_writes_stay_inside_the_shared_extent(self):
        row, part, base, plan, builder = self.run_case()
        b, height = builder.features[0].b, row['wall_height']
        low, solid, top = FP._extent(b, height)
        changed = {q for q in set(plan.cells) | set(base) if plan.cells.get(q) != base.get(q)}
        self.assertTrue(changed)
        self.assertTrue(all(low <= q[1] <= top for q in changed))
        self.assertEqual({q[1] for q in changed if (q[0], q[2]) in part and q[1] < b}, set(range(low, b)))

    def test_any_parent_block_from_footing_to_deck_refuses_whole_part(self):
        row, part, _, _ = part_row()
        col = sorted(part)[0]
        b = 50
        low, solid, _ = FP._extent(b, row['wall_height'])
        for y in range(low, solid + 1):
            with self.subTest(y=y):
                def inject(builder, y=y):
                    builder.set(col[0], y, col[1], 'lantern')
                base = self.plan(spec_extra=self.PITCHED, inject=inject)[0].cells
                plan = self.plan([row], spec_extra=self.PITCHED, inject=inject)[0]
                self.assertEqual(plan.part_reports[0]['status'], 'refused')
                self.assertEqual(plan.cells, base)


class CombinedHomeCellTest(Fixture):
    def pair(self, second_w=range(3, 13)):
        a = part_row(centre=(12, 2), w=range(3, 13))[0]
        b = {**part_row(centre=(60, 2), w=second_w, name='rear_b')[0], 'parent': 'B'}
        return a, b

    def test_union_moving_home_cell_refuses_later_part_and_keeps_plan(self):
        import house_parts
        from cellmath import majority_cell
        a, b = self.pair()
        kw = dict(second=True, second_centre=(60, 2), centre=(12, 2))
        cols_a, cols_b = (house_parts.requested_columns(r) for r in (a, b))
        original = parent_cells((12, 2)) | parent_cells((60, 2))
        self.assertEqual(majority_cell(original | cols_a), majority_cell(original))
        self.assertEqual(majority_cell(original | cols_b), majority_cell(original))
        self.assertNotEqual(majority_cell(original | cols_a | cols_b), majority_cell(original))
        base = self.base_cells(**kw)
        plan, builder, *_ = self.plan([a, b], **kw)
        self.assertEqual([r['status'] for r in plan.part_reports], ['accepted', 'refused'])
        self.assertIn('home cell', plan.part_reports[1]['reason'])
        done = {q for q in plan.cells if plan.cells.get(q) != base.get(q)}
        self.assertTrue(done and all((q[0], q[2]) not in cols_b for q in done
                                     if (q[0], q[2]) not in parent_cells((12, 2)) | cols_a))
        for q in base:      # parent B is untouched
            if (q[0], q[2]) in parent_cells((60, 2)):
                self.assertEqual(plan.cells[q], base[q])
        self.assertTrue({cell_of(*c) for c in cols_b} <= set(plan._input_cells))

    def test_independent_parts_that_keep_the_home_cell_both_stage(self):
        a, b = self.pair(second_w=range(3, 5))
        plan, *_ = self.plan([a, b], second=True, second_centre=(60, 2), centre=(12, 2))
        self.assertEqual([r['status'] for r in plan.part_reports], ['accepted', 'accepted'])


class LegacyTest(Fixture):
    def test_no_parts_and_empty_parts_are_byte_equivalent(self):
        legacy = self.plan()[0]
        empty = self.plan([])[0]
        raw = lambda p: json.dumps(sorted(p.cells.items()), separators=(',', ':')).encode()
        self.assertEqual(raw(legacy), raw(empty))
        self.assertFalse(hasattr(legacy, 'part_reports'))

    def test_feature_spec_loader_keeps_parts_and_rejects_non_lists(self):
        import feature_spec as FS
        spec = {'name': 'x', 'ways': {'1': 'A'}, 'storeys': {'A': 2},
                'roofs': {'A': {'kind': 'flat', 'material': 'stone'}},
                'groups': [{'nos': ['A'], 'front': 'N'}], 'parts': [part_row()[0]]}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 's.json'
            path.write_text(json.dumps(spec))
            self.assertEqual(FS.load_spec(path)['parts'], spec['parts'])
            for bad in ({}, [1]):
                path.write_text(json.dumps({**spec, 'parts': bad}))
                with self.assertRaises(SystemExit):
                    FS.load_spec(path)

    def test_run_records_house_parts_metadata(self):
        import builder_provenance as BP
        plan = mock.Mock(part_reports=[{'name': 'rear', 'status': 'refused'}], roof_gaps=[], run_split=[])
        plan.summary.return_value = {}
        spec = {'name': 'x', 'ways': {'99': 'A'}, 'modifies': [], 'parts': [{}]}
        with mock.patch.object(BP, 'resolve_builder_path', return_value='p'), \
                mock.patch.object(BP, 'builder_record', return_value={}), \
                mock.patch.object(BP, 'provenance', return_value={}), \
                mock.patch.object(F, 'load_spec', return_value=spec), \
                mock.patch.object(F, 'build', return_value=plan), \
                mock.patch.object(F, 'guard_closed_roof'), mock.patch.object(F, 'preview'), \
                mock.patch.object(F, 'apply') as apply, redirect_stdout(io.StringIO()):
            F.run('p')
        self.assertEqual(apply.call_args.kwargs['meta']['house_parts'], plan.part_reports)
        spec.pop('parts')
        with mock.patch.object(BP, 'resolve_builder_path', return_value='p'), \
                mock.patch.object(BP, 'builder_record', return_value={}), \
                mock.patch.object(BP, 'provenance', return_value={}), \
                mock.patch.object(F, 'load_spec', return_value=spec), \
                mock.patch.object(F, 'build', return_value=plan), \
                mock.patch.object(F, 'guard_closed_roof'), mock.patch.object(F, 'preview'), \
                mock.patch.object(F, 'apply') as apply, redirect_stdout(io.StringIO()):
            F.run('p')
        self.assertNotIn('house_parts', apply.call_args.kwargs['meta'])


class RefusalTest(Fixture):
    def refused(self, parts, reason=None, **kw):
        base = self.base_cells(**{k: v for k, v in kw.items() if k not in ('heights', 'owners')})
        plan = self.plan(parts, **kw)[0]
        self.assertEqual(plan.cells, base)
        self.assertTrue(all(r['status'] == 'refused' for r in plan.part_reports), plan.part_reports)
        if reason:
            self.assertIn(reason, plan.part_reports[0]['reason'])
        return plan

    def test_evidence_and_unsupported_forms(self):
        for changes in ({'evidence': []}, {'unresolved': ['height']}, {'wall_height': 5},
                        {'roof': {'kind': 'hip', 'material': 'brick'}}, {'kind': 'outrigger'},
                        {'zones': 1, 'kind': 'zone'}, {'name': ''}):
            with self.subTest(changes=changes):
                self.refused([part_row(**changes)[0]])

    def test_junction_rows_are_refused_not_ignored(self):
        junction = {'kind': 'roof_overhang', 'columns': [[12, 25]], 'unresolved': [],
                    'evidence': [{'source': 's', 'date': '2000-01-01',
                                  'supports': ['extent', 'surface_height', 'roof_overhang', 'low_room']}]}
        plan, *_, dsm, _own = self.plan([part_row(junction=junction)[0]])
        self.assertEqual(plan.part_reports[0]['status'], 'refused')
        self.assertEqual(plan.part_reports[0]['reason'], 'junction bands supported only by house_build')
        self.assertEqual(plan.cells, self.base_cells())
        dsm.assert_not_called()

    def test_parent_zone_and_volume_requests_refuse(self):
        row = part_row()[0]
        volume = {'polygon': polygon(columns('S', CENTRE, (0,), (4, 5))), 'kind': 'flat', 'storeys': 1}
        plan, *_ = self.plan([row], spec_extra={'volumes': {'A': [volume]}})
        self.assertIn('zones or volumes', plan.part_reports[0]['reason'])

    def test_excluded_and_in_way_masses_refuse(self):
        row, part, a, b = part_row()
        rear_rows = {c for c in columns('S', CENTRE, range(-2, 3), (2, 3, 4, 5, 6))}
        cells = parent_cells() | rear_rows
        box = [min(x for x, _ in part), min(z for _, z in part), max(x for x, _ in part), max(z for _, z in part)]
        plan = self.plan([row], cells=cells, spec_extra={'exclude': {'A': [box]}})[0]
        self.assertIn('excluded', plan.part_reports[0]['reason'])
        plan = self.plan([row], cells=parent_cells() | part)[0]
        self.assertIn('original way', plan.part_reports[0]['reason'])
        # every original excluded column is protected, even beside (not under) the part
        side = {(CENTRE[0] + 2, CENTRE[1] - 2 - k) for k in range(1, 3)}
        row2 = part_row()[0]
        plan, builder, *_ = self.plan([row2], cells=parent_cells() | side,
                                      spec_extra={'exclude': {'A': [[CENTRE[0] + 2, CENTRE[1] - 4, CENTRE[0] + 2, CENTRE[1] - 3]]}})
        self.assertEqual(plan.part_reports[0]['status'], 'accepted', plan.part_reports[0])
        self.assertTrue(side <= builder.excluded)
        self.assertFalse(any((x, z) in side for (x, y, z), s in plan.cells.items() if s == 'minecraft:bricks' and y > 49))

    def test_dsm_missing_conflicting_nonfinite_and_main_separation(self):
        row, part, a, b = part_row()
        cells = parent_cells()
        good = dict.fromkeys(cells, 56) | dict.fromkeys(part, 53)
        cases = {'missing': {}, 'part-missing': {c: h for c, h in good.items() if c not in part},
                 'conflict': good | {sorted(part)[0]: 58}, 'nan': good | {sorted(part)[0]: float('nan')},
                 'inf': good | {sorted(part)[0]: float('inf')},
                 'separation': good | {a: 54}, 'no-main': {c: h for c, h in good.items() if c != a}}
        for label, heights in cases.items():
            with self.subTest(label):
                self.refused([row], heights=heights)

    def test_overlap_multiple_duplicate_and_missing_parent(self):
        row = part_row()[0]
        self.refused([row, {**row, 'name': 'other'}])
        self.refused([row, {**row, 'name': 'other', 'polygon': polygon(columns('S', CENTRE, (4, 5), range(3, 6)))}])
        self.refused([{**row, 'parent': 'missing'}], 'missing parent')
        self.refused([row, {**row, 'name': 'second', 'polygon': polygon(columns('S', CENTRE, (4, 5), range(8, 10)))}], 'one part per parent')

    def test_part_names_must_be_unique_across_parents(self):
        a = part_row()[0]
        b = {**part_row(centre=(60, 22))[0], 'parent': 'B'}
        plan = self.plan([a, b], second=True)[0]
        self.assertEqual([r['status'] for r in plan.part_reports], ['refused', 'refused'])
        self.assertIn('unique', plan.part_reports[0]['reason'])
        plan = self.plan([a, {**b, 'name': 'rear_b'}], second=True)[0]
        self.assertEqual([r['status'] for r in plan.part_reports], ['accepted', 'accepted'])

    def test_neighbour_fringe_and_real_feature_ownership_refuse(self):
        row, part, a, b = part_row()
        col = sorted(part)[0]
        far = (col[0], col[1] - 1)
        self.refused([row], foreign={far})
        self.refused([row], owners={col: 'other_plan'})

    def test_home_cell_movement_and_cross_cell_inputs(self):
        centre = (12, 2)
        row, part, a, b = part_row(centre=centre, w=range(3, 17))
        self.refused([row], 'home cell', centre=centre)
        row, part, a, b = part_row(unresolved=['height'], w=range(3, 400))
        plan = self.refused([row])
        self.assertIn(cell_of(*sorted(part)[-1]), plan._input_cells)

    def test_single_storey_parent_cannot_host_part(self):
        self.refused([part_row()[0]], 'below main eave', storeys=1)


if __name__ == '__main__':
    unittest.main()
