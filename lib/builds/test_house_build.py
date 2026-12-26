import hashlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from contextlib import redirect_stdout
from unittest import mock

import numpy as np

import house_build as H
from journal_testkit import LiveApplyCase


class DirectApplyTest(LiveApplyCase):
    def test_existing_house_requires_override_and_undo_allows_a_clean_rebuild(self):
        from site_kit import Plan
        spec = {'name': 'demo', 'ways': {'1': 'A'}, 'roofs': {'A': 'bricks'},
                'groups': [{'nos': ['A'], 'front': 'N'}]}
        path = self.t / 'demo.json'
        path.write_text(json.dumps(spec))
        old = Plan('demo')
        old.set(1, 60, 1, 'bricks')
        old.set(2, 60, 1, 'bricks')
        self.run_apply(old)
        before = self.reg().journal_path.read_bytes()
        new = Plan('demo')
        new.set(1, 60, 1, 'stone')
        with mock.patch.object(H, 'build', return_value=new) as planner, \
                mock.patch.object(H, 'preview'), mock.patch('site_lock.check'), \
                mock.patch('readiness_evidence.require_feature_ready'), redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(SystemExit, '--overwrite'):
                H.main([str(path), '--apply'])
            planner.assert_not_called()
            self.assertEqual(self.reg().journal_path.read_bytes(), before)
            H.main([str(path)])  # Dry runs remain available for an existing build.
            self.assertEqual(self.reg().journal_path.read_bytes(), before)
            H.main([str(path), '--apply', '--overwrite'])
            self.assertEqual(self.blocks.read((1, 60, 1)), 'minecraft:stone')
            self.assertEqual(self.blocks.read((2, 60, 1)), 'minecraft:bricks')
            self.run_undo('demo')
            H.main([str(path), '--apply'])
        self.assertEqual(self.blocks.read((1, 60, 1)), 'minecraft:stone')
        self.assertEqual(self.blocks.read((2, 60, 1)), 'minecraft:air')
        self.assertEqual(self.entries('demo')[-1].meta['builder_name'], 'house_build')

    def test_relative_house_spec_is_resolved_against_the_world(self):
        from site_kit import Plan
        spec = {'name': 'demo', 'ways': {'1': 'A'}, 'roofs': {'A': 'bricks'},
                'groups': [{'nos': ['A'], 'front': 'N'}]}
        (self.t / 'demo.json').write_text(json.dumps(spec))
        plan = Plan('demo')
        plan.set(1, 60, 1, 'bricks')
        with mock.patch('active_world.world_root', return_value=self.t), \
                mock.patch.object(H, 'build', return_value=plan), mock.patch.object(H, 'preview'), \
                mock.patch('site_lock.check'), mock.patch('readiness_evidence.require_feature_ready'), \
                redirect_stdout(io.StringIO()):
            H.main(['demo.json', '--apply'])
        self.assertEqual(self.entries('demo')[0].meta['spec_path'], 'demo.json')

    def test_cwd_relative_spec_and_missing_path_message(self):
        """#501: accept a path that exists from cwd; refuse missing paths with the accepted forms."""
        import os
        from site_kit import Plan
        import builder_provenance as BP
        outside = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__('shutil').rmtree(outside, ignore_errors=True))
        spec = {'name': 'cwd_demo', 'ways': {'1': 'A'}, 'roofs': {'A': 'bricks'},
                'groups': [{'nos': ['A'], 'front': 'N'}]}
        (outside / 'cwd_demo.json').write_text(json.dumps(spec))
        plan = Plan('cwd_demo')
        plan.set(1, 60, 1, 'bricks')
        original = Path.cwd()
        try:
            os.chdir(outside)
            with mock.patch('active_world.world_root', return_value=self.t), \
                    mock.patch.object(H, 'build', return_value=plan), mock.patch.object(H, 'preview'), \
                    mock.patch('site_lock.check'), mock.patch('readiness_evidence.require_feature_ready'), \
                    redirect_stdout(io.StringIO()):
                H.main(['cwd_demo.json'])
                with self.assertRaises(SystemExit) as caught:
                    H.run('site/builds/missing-house.json')
                message = str(caught.exception)
                self.assertIn('not a readable file', message)
                self.assertIn('world-relative', message)
                self.assertEqual(
                    message,
                    BP.missing_builder_path_message(
                        'site/builds/missing-house.json',
                        BP.resolve_builder_path('site/builds/missing-house.json')),
                )
        finally:
            os.chdir(original)

class SpecTest(unittest.TestCase):
    def write(self, spec):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        f = Path(tmp.name) / 's.json'
        f.write_text(json.dumps(spec))
        return f

    def test_missing_key_and_unknown_label_are_refused(self):
        good = {'name': 'x', 'ways': {'1': 'A'}, 'roofs': {'A': 'brick'},
                'groups': [{'nos': ['A'], 'front': 'S'}]}
        spec = H.load_spec(self.write(good))
        self.assertEqual((spec['step_max'], spec['ledge_stair'], spec['keep_edits'], spec['floor_min']), (4, False, False, None))
        for bad in ({k: v for k, v in good.items() if k != 'roofs'},
                    {**good, 'groups': [{'nos': ['B'], 'front': 'S'}]},
                    {**good, 'groups': [{'nos': ['A'], 'front': 'X'}]}):
            with self.assertRaises(SystemExit):
                H.load_spec(self.write(bad))

    def test_feature_specs_are_refused_with_correct_builder(self):
        good = {'name': 'x', 'ways': {'1': 'A'}, 'roofs': {'A': 'brick'},
                'groups': [{'nos': ['A'], 'front': 'S'}]}
        for change in ({'roofs': {'A': {'kind': 'pitched', 'material': 'brick'}}},
                       {'roofs': []}, {'storeys': []}, {'facade_plan': {}},
                       {'notes': 'FEATURE PATH (scripts/feature_build.py)'}):
            with self.subTest(change=change), self.assertRaisesRegex(SystemExit, 'scripts/feature_build.py'):
                H.load_spec(self.write({**good, **change}))


class RoofSpecTest(unittest.TestCase):
    write = SpecTest.write

    def spec(self, **changes):
        return {'name': 'roof', 'ways': {'1': 'A', '2': 'B'},
                'roofs': {'A': 'brick', 'B': 'brick'},
                'groups': [{'nos': ['A', 'B'], 'front': 'N', 'mode': 'group'}],
                **changes}

    def test_pitch_values_and_labels_are_checked(self):
        for pitch in (-1, 1.01, 10 ** 400, True, False, '1', None, float('nan'), float('inf')):
            with self.subTest(pitch=pitch), self.assertRaisesRegex(SystemExit, 'roof_pitch'):
                H.load_spec(self.write(self.spec(roof_pitch={'A': pitch})))
        for pitches in ([], None, {'C': 1}):
            with self.subTest(pitches=pitches), self.assertRaisesRegex(SystemExit, 'roof_pitch'):
                H.load_spec(self.write(self.spec(roof_pitch=pitches)))
        missing_roof = self.spec(roofs={'A': 'brick'}, roof_pitch={'B': 1})
        with self.assertRaisesRegex(SystemExit, 'needs a way and a roof'):
            H.load_spec(self.write(missing_roof))

    def test_shared_roof_pitch_requires_equal_effective_values(self):
        for pitches in ({'A': 1}, {'A': 0.5, 'B': 0.25}):
            with self.subTest(pitches=pitches), self.assertRaisesRegex(SystemExit, 'equal roof_pitch'):
                H.load_spec(self.write(self.spec(roof_pitch=pitches)))
        for pitches in ({}, {'A': 0.5}, {'A': 1, 'B': 1}):
            self.assertEqual(H.load_spec(self.write(self.spec(roof_pitch=pitches)))['roof_pitch'], pitches)
        each = [{'nos': ['A', 'B'], 'front': 'N', 'mode': 'each'}]
        H.load_spec(self.write(self.spec(groups=each, roof_pitch={'A': 1})))

    def test_shared_material_validation_uses_the_half_pitch_boundary(self):
        for pitch in (0, 0.5):
            H.load_spec(self.write(self.spec(roofs={'A': 'smooth_stone', 'B': 'terracotta'},
                                             roof_pitch={'A': pitch, 'B': pitch})))
        for material in ('smooth_stone', 'terracotta'):
            with self.subTest(material=material), self.assertRaisesRegex(SystemExit, 'not a pitched triad'):
                H.load_spec(self.write(self.spec(roofs={'A': material, 'B': material},
                                                 roof_pitch={'A': 0.501, 'B': 0.501})))


class RoofGeometryTest(unittest.TestCase):
    """Synthetic footprint plans only; legacy hashes were captured before #366."""

    @staticmethod
    def footprints(kind):
        if kind == 'square':
            return [{(x, z) for x in range(7) for z in range(7)}]
        if kind == 'L':
            return [{(x, z) for x in range(10) for z in range(10) if x < 5 or z < 5}]
        return [{(x, z) for x in range(lo, hi) for z in range(8)}
                for lo, hi in ((0, 6), (6, 12))]

    def plan(self, kind='square', pitch=None, material='brick', mode='group', parts=None,
             fit=None, chimneys=None, shell=False):
        from site_kit import Plan
        parts = parts or self.footprints(kind)
        labels = [str(i) for i in range(len(parts))]
        group = {'nos': labels, 'front': 'N', 'mode': mode}
        b = H.Build.__new__(H.Build)
        b.groups, b.houses = [group], []
        for label, cells in zip(labels, parts):
            house = H.House(label, cells, group)
            house.b = 30
            b.houses.append(house)
        b.owner = {c: i for i, cells in enumerate(parts) for c in cells}
        b.foreign, b.shared = set(), set()
        b.spec = {'roofs': dict.fromkeys(labels, material)}
        if pitch is not None:
            b.spec['roof_pitch'] = dict.fromkeys(labels, pitch)
        if fit is not None:
            b.spec['roof_fit'] = fit if isinstance(fit, dict) else dict.fromkeys(labels, fit)
        if chimneys is not None:
            if isinstance(chimneys, (str, list)):
                b.spec['chimneys'] = dict.fromkeys(labels, chimneys)
            else:
                b.spec['chimneys'] = chimneys
        b.p = Plan('synthetic_roof')
        if shell:
            for k, h in enumerate(b.houses):
                b.shell(k, h)
        b.roof()
        return b.p

    def test_legacy_flatish_plans_match_pre_change_output(self):
        expected = {
            'square': '7064076ad3685a3200f7754feb188c7510428bd58d9acea287d5bb611169d8e0',
            'L': '4d42eae5036129354e47c70c47cc097250f4132c2157131a1ca35bcc829d885b',
            'group': '4da5be58289db1ca95333f5abb8922aa388ec881b6a06a223eb7323c85640dd7',
        }
        for kind, digest in expected.items():
            for pitch in (None, 0, 0.25, 0.5):
                with self.subTest(kind=kind, pitch=pitch):
                    # Preserve the historical roof geometry with an explicitly requested stack.
                    parts = [set.union(*self.footprints(kind))]
                    plan = self.plan(kind, pitch, parts=parts, chimneys='per_house')
                    short = {q: state.removeprefix('minecraft:')
                             for q, state in plan.cells.items()}
                    self.assertEqual(hashlib.sha256(json.dumps(sorted(short.items())).encode()).hexdigest(), digest)

    def test_rotated_rectangle_gets_a_clean_hip(self):
        """#415: heights come from the fitted axes, so the roof lints clean and reads as one hip."""
        from roof_lint import ridge_jogs, stair_shape_mismatches
        from test_roof_geometry import rotated_rect
        for degrees in (20, 35, 55, 70):
            for pitch in (0.75, 1):
                with self.subTest(degrees=degrees, pitch=pitch):
                    cells = rotated_rect(14, 8, degrees)
                    p = self.plan(parts=[cells], pitch=pitch, mode='each')
                    self.assertEqual(ridge_jogs(p.cells), [])
                    self.assertEqual(stair_shape_mismatches(p.cells), [])
                    H.guard_roof_jogs(p)
                    ys = [y for (x, y, z), s in p.cells.items() if y >= 36 and 'brick' in s]
                    self.assertTrue(3 <= max(ys) - 36 <= 6, max(ys))
                    stairs = [q for q, s in p.cells.items() if '_stairs[' in s and q[1] >= 36]
                    self.assertGreaterEqual(len(stairs), 20)
                    self.assertEqual(sorted({s.split('facing=')[1].split(',')[0]
                                             for s in (p.cells[q] for q in stairs)}),
                                     ['east', 'north', 'south', 'west'])

    def test_rotated_roofs_keep_the_eave_edge_and_never_refuse_more_than_the_grid_field(self):
        """#415: the eave ring stays a slab or stair on rotated footprints, and the jog fallback holds."""
        from roof_lint import ridge_jogs, stair_shape_mismatches
        from test_roof_geometry import rotated_rect
        refused = {'rotated': 0, 'grid': 0}
        rotated_used = 0
        for degrees in range(3, 88, 6):
            for length, width in ((14, 8), (9, 9), (12, 5), (20, 10)):
                for pitch in (0.75, 1):
                    cells = rotated_rect(length, width, degrees)
                    with self.subTest(degrees=degrees, size=(length, width), pitch=pitch):
                        plan = self.plan(parts=[cells], pitch=pitch, mode='each')
                        with mock.patch.object(H, 'rotated_hip_depth', return_value=None):
                            grid = self.plan(parts=[cells], pitch=pitch, mode='each')
                        for name, p in (('rotated', plan), ('grid', grid)):
                            if ridge_jogs(p.cells) or stair_shape_mismatches(p.cells):
                                refused[name] += 1
                        rotated_used += plan.cells != grid.cells
                        ring = {(x, z) for (x, y, z) in plan.cells if (x, z) not in cells and y >= 36
                                and plan.cells[x, y, z] != 'minecraft:air'}
                        for x, z in ring:
                            column = {y for (qx, y, qz) in plan.cells if (qx, qz) == (x, z) and y >= 36}
                            self.assertEqual(column, {36})
                            state = plan.cells[x, 36, z]
                            self.assertTrue('_stairs[' in state or 'brick_slab[type=bottom' in state, state)
        self.assertLessEqual(refused['rotated'], refused['grid'])
        self.assertGreater(rotated_used, 40)     # the rotated heights are really used, not always the fallback

    def test_column_terrace_stairs_must_climb_the_designed_hip(self):
        from test_roof_geometry import rotated_rect
        from roof_geometry import ROOF_DELTA, hip_roof_gradient
        cells = rotated_rect(14, 8, 10)
        with mock.patch.object(H, 'SlopeStairRule', side_effect=lambda roof, **kw: lambda c, f: True):
            before = self.plan(parts=[cells], pitch=0.9, mode='each', chimneys='none')
        after = self.plan(parts=[cells], pitch=0.9, mode='each', chimneys='none')
        gradient = hip_roof_gradient(cells, 0.9)
        removed = []
        for pos, state in before.cells.items():
            if '_stairs[' in state and '_stairs[' not in after.cells.get(pos, ''):
                facing = state.split('facing=')[1].split(',')[0]
                dx, dz = ROOF_DELTA[facing]
                gx, gz = gradient((pos[0], pos[2]))
                self.assertLessEqual(gx * dx + gz * dz, 1e-9)
                removed.append(pos)
        self.assertTrue(removed, 'the fixture must exercise interior terrace stairs')

    def test_octant_fit_option_builds_a_clean_rectangular_roof(self):
        """#415: roof_fit octant fits blocks to a half-block-cell design and keeps eave, lint and chimney."""
        from roof_lint import ridge_jogs, stair_shape_mismatches
        from test_roof_geometry import rotated_rect
        for degrees in (0, 20, 35, 55):
            with self.subTest(degrees=degrees):
                cells = rotated_rect(14, 8, degrees)
                with redirect_stdout(io.StringIO()) as out:
                    p = self.plan(parts=[cells], pitch=0.75, mode='each', fit='octant',
                                  chimneys='per_house')
                self.assertIn('roof_fit octant: rectangle at', out.getvalue())
                self.assertEqual(ridge_jogs(p.cells), [])
                self.assertEqual(stair_shape_mismatches(p.cells), [])
                H.guard_roof_jogs(p)
                self.assertEqual(sum('flower_pot' in s for s in p.cells.values()), 1)
                roof = cells | {(x + dx, z + dz) for x, z in cells for dx in (-1, 0, 1) for dz in (-1, 0, 1)}
                rim = {(x, z) for x, z in roof - cells
                       if any((x + dx, z + dz) not in roof for dx, dz in ((1, 0), (-1, 0), (0, 1), (0, -1)))}
                self.assertTrue(rim)
                for x, z in rim:
                    column = {y: p.cells[qx, y, qz] for (qx, y, qz) in p.cells
                              if (qx, qz) == (x, z) and y >= 36 and p.cells[qx, y, qz] != 'minecraft:air'}
                    if column:       # one block layer, nothing under it (#414, #462)
                        self.assertEqual(set(column), {36}, (x, z))
                        self.assertTrue('_stairs[' in column[36] or 'brick_slab[type=bottom' in column[36]
                                        or column[36] == 'minecraft:bricks', column[36])
                self.assertTrue(any('_stairs[' in s for s in p.cells.values()))

    def test_octant_chimney_is_a_full_column_to_the_ridge_with_a_pot_above(self):
        from test_roof_geometry import rotated_rect
        cells = rotated_rect(14, 8, 35)
        with redirect_stdout(io.StringIO()):
            p = self.plan(parts=[cells], pitch=0.75, mode='each', fit='octant',
                          chimneys='per_house')
        pots = [q for q, s in p.cells.items() if 'flower_pot' in s]
        self.assertEqual(len(pots), 1)
        px, py, pz = pots[0]
        self.assertEqual([p.cells.get((px, y, pz)) for y in range(36, py)], ['minecraft:bricks'] * (py - 36))
        near = [y for (x, y, z), s in p.cells.items()
                if abs(x - px) <= 1 and abs(z - pz) <= 1 and (x, z) != (px, pz) and 'brick' in s]
        # The fitted roof may have a one-block apex in the chimney's own column.
        self.assertIn(py - max(near), (2, 3))

    def test_octant_falls_back_to_columns_when_the_fitted_ridge_would_jog(self):
        from test_roof_geometry import rotated_rect
        cells = rotated_rect(14, 8, 35)
        from roof_lint import ridge_jogs
        calls = []

        def jog_first(volume):         # the octant check comes first; the column path's own check is real
            calls.append(1)
            return [{'jog': 1}] if len(calls) == 1 else ridge_jogs(volume)

        with mock.patch.object(H.Build, '_ridge_jogs_of', side_effect=jog_first), \
                redirect_stdout(io.StringIO()) as out:
            fitted = self.plan(parts=[cells], pitch=0.75, mode='each', fit='octant')
        with redirect_stdout(io.StringIO()):
            plain = self.plan(parts=[cells], pitch=0.75, mode='each')
        self.assertIn('the fitted ridge would jog; using columns', out.getvalue())
        self.assertEqual(fitted.cells, plain.cells)

    def test_an_octant_house_beside_a_column_roof_house_lints_clean(self):
        from roof_lint import ridge_jogs, stair_shape_mismatches
        left = {(x, z) for x in range(10, 20) for z in range(20, 28)}
        right = {(x, z) for x in range(20, 30) for z in range(20, 28)}      # shares a wall with the first
        with redirect_stdout(io.StringIO()) as out:
            p = self.plan(parts=[left, right], pitch=0.75, mode='each', fit={'0': 'octant'})
        self.assertIn('0 roof_fit octant', out.getvalue())
        self.assertEqual(stair_shape_mismatches(p.cells), [])
        self.assertEqual(ridge_jogs(p.cells), [])

    def test_octant_fit_falls_back_to_columns_for_an_l_shape(self):
        ell = {(x, z) for x in range(10) for z in range(10) if x < 5 or z < 5}
        with redirect_stdout(io.StringIO()) as out:
            fitted = self.plan(parts=[ell], pitch=0.75, mode='each', fit='octant')
        plain = self.plan(parts=[ell], pitch=0.75, mode='each')
        self.assertIn('not close to a rectangle; using columns', out.getvalue())
        self.assertEqual(fitted.cells, plain.cells)

    def test_roof_fit_spec_is_validated(self):
        base = {'name': 'demo', 'ways': {'1': 'A'}, 'roofs': {'A': 'brick'}, 'roof_pitch': {'A': 0.75},
                'groups': [{'nos': ['A'], 'front': 'N', 'mode': 'each'}]}
        def load(**changes):
            spec = {**base, **changes}
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / 's.json'
                path.write_text(json.dumps(spec))
                return H.load_spec(path)
        self.assertEqual(load(roof_fit={'A': 'octant'})['roof_fit'], {'A': 'octant'})
        for bad, text in (({'A': 'sphere'}, 'columns" or "octant'), ({'B': 'octant'}, 'needs a way and a roof'),
                          (['A'], 'label-to-fit object')):
            with self.subTest(fit=bad), self.assertRaisesRegex(SystemExit, text):
                load(roof_fit=bad)
        with self.assertRaisesRegex(SystemExit, 'above 0.5'):
            load(roof_fit={'A': 'octant'}, roof_pitch={'A': 0.5})
        with self.assertRaisesRegex(SystemExit, 'mode "each"'):
            load(roof_fit={'A': 'octant'}, groups=[{'nos': ['A'], 'front': 'N', 'mode': 'group'}])

    def test_every_stair_is_shaped_against_the_plan_and_the_world(self):
        """#415: the final pass reads the world, and the finished plan agrees with the neighbour rule."""
        from roof_lint import stair_shape_mismatches
        ground = lambda x, z: 49 - min(3, max(0, z - 26))
        with mock.patch.object(H, 'align_stair_shapes', wraps=H.align_stair_shapes) as aligned:
            cells = MarginShelfTest().plan(ground)[0]
        outside = aligned.call_args.args[1]
        self.assertTrue(callable(outside))
        self.assertTrue(any('_stairs[' in s for s in cells.values()))
        self.assertEqual(stair_shape_mismatches(cells), [])

    def test_pitched_eave_edge_is_a_slab_or_stair_with_nothing_under_it(self):
        """#414: the overhanging eave ring starts at wall-top level as a slab (shallow) or stair (steep)."""
        for kind in ('square', 'L', 'group'):
            own = set().union(*self.footprints(kind))
            for pitch in (0.6, 0.75, 1):
                with self.subTest(kind=kind, pitch=pitch):
                    p = self.plan(kind, pitch)
                    ring = {(x, z) for (x, y, z) in p.cells
                            if (x, z) not in own and y >= 36 and p.cells[x, y, z] != 'minecraft:air'}
                    self.assertTrue(ring)
                    for x, z in ring:
                        column = {y: p.cells[x, y, z] for (qx, y, qz) in p.cells
                                  if (qx, qz) == (x, z) and y >= 36}
                        self.assertEqual(list(column), [36], f'eave column {(x, z)} spans {sorted(column)}')
                        state = column[36]
                        self.assertTrue('_stairs[' in state or 'brick_slab[type=bottom' in state, state)
                        self.assertNotIn((x, 35, z), p.cells)   # no full block stacked under the overhang
                    if pitch >= 1:
                        self.assertTrue(all('_stairs[' in p.cells[x, 36, z] for x, z in ring))
                    if pitch <= 0.75:
                        self.assertTrue(any('brick_slab' in p.cells[x, 36, z] for x, z in ring))

    def test_pitched_underlay_keeps_the_wall_top_course(self):
        """#429: a membrane at eave level must not replace the wall's top course with roof material.

        The course above that stays the roof skin, and a stair or slab there still sits on a solid
        block (the wall, or the roof underlay once the membrane has risen clear of it).
        """
        own = self.footprints('square')[0]
        walls = {c for c in own if any((c[0] + dx, c[1] + dz) not in own for dx, dz in H.N8)}
        floor = 30
        wall_top = floor + H.STOREY * 2 - 1
        self.assertEqual(wall_top, 35)
        cases = [(0.6, None), (0.75, None), (1, None), (0.6, 'octant')]
        for pitch, fit in cases:
            with self.subTest(pitch=pitch, fit=fit):
                with redirect_stdout(io.StringIO()):
                    p = self.plan('square', pitch, material='deepslate_tile', mode='each',
                                  chimneys='none', fit=fit, shell=True)
                for x, z in walls:
                    self.assertEqual(p.cells.get((x, wall_top, z)), 'minecraft:bricks')
                self.assertFalse(any(y == wall_top and 'deepslate' in state
                                      for (x, y, z), state in p.cells.items()))
                tops = {}
                for (x, y, z), state in p.cells.items():
                    if (x, z) in own and 'deepslate' in state:
                        tops[x, z] = max(tops.get((x, z), 0), y)
                self.assertEqual(set(tops), own)
                for (x, z), y in tops.items():
                    self.assertGreater(y, wall_top)
                    if fit == 'octant':
                        continue
                    below = p.cells[(x, y - 1, z)]
                    if y - 1 == wall_top:
                        self.assertEqual(below, 'minecraft:bricks', (x, z))
                    else:
                        self.assertEqual(below, 'minecraft:deepslate_tiles', (x, y, z))
                ring = {(x, z) for (x, y, z), state in p.cells.items()
                        if (x, z) not in own and 'deepslate' in state}
                self.assertTrue(ring)
                for x, z in ring:
                    self.assertNotIn((x, wall_top, z), p.cells)

    def test_pitched_shapes_lint_and_full_underlay(self):
        from roof_lint import ridge_jogs, stair_shape_mismatches
        for kind in ('square', 'L', 'group'):
            with self.subTest(kind=kind):
                p = self.plan(kind, 1)
                stairs = {q: s for q, s in p.cells.items() if '_stairs[' in s}
                self.assertTrue(stairs)
                self.assertTrue(any('shape=outer_' in s for s in stairs.values()))
                if kind == 'L':
                    self.assertTrue(any('shape=inner_' in s for s in stairs.values()))
                self.assertEqual(stair_shape_mismatches(p.cells), [])
                self.assertEqual(ridge_jogs(p.cells), [])
                H.guard_roof_jogs(p)
                own = set().union(*self.footprints(kind))
                for (x, y, z), state in stairs.items():
                    self.assertIn('shape=', state)
                    if (x, z) in own:      # the overhanging eave ring hangs free (#414)
                        self.assertEqual(p.cells[x, y - 1, z], 'minecraft:bricks')
                for q in p.keep_slab_cells:
                    self.assertIn('type=bottom', p.cells[q])
                    x, y, z = q
                    if (x, z) in own:
                        self.assertEqual(p.cells[x, y - 1, z], 'minecraft:bricks')
                # Owned roof columns stay solid from wall plate to the membrane.
                from roof_lint import _tops
                for cells in self.footprints(kind):
                    for x, z in cells:
                        for y in range(36, _tops(p.cells)[x, z][0]):
                            self.assertEqual(p.cells[x, y, z], 'minecraft:bricks')
                from site_kit import rewrite_bottom_half_slabs
                before = dict(p.cells)
                self.assertEqual(rewrite_bottom_half_slabs(p), 0)
                self.assertEqual(p.cells, before)

    def test_pitched_slopes_face_uphill_and_caps_meet(self):
        from roof_lint import _tops
        from block_store import state_props
        parts = [{(x, z) for x in range(7) for z in range(11)}]
        p = self.plan(pitch=1, parts=parts)
        top = _tops(p.cells)
        self.assertIn('facing=east', top[0, 5][1])
        self.assertIn('facing=west', top[6, 5][1])
        self.assertIn('facing=south', top[3, 0][1])
        self.assertIn('facing=north', top[3, 10][1])
        self.assertIn('type=bottom', top[3, 5][1])
        delta = {'north': (0, -1), 'east': (1, 0), 'south': (0, 1), 'west': (-1, 0)}
        for (x, z), (y, state) in top.items():
            if '_stairs[' not in state:
                continue
            dx, dz = delta[state_props(state)['facing']]
            nx, nz = x + dx, z + dz
            neighbor = top[nx, nz]
            # At a hip corner only the diagonal is higher; cardinal join stays level.
            self.assertGreaterEqual(neighbor[0], y)
            self.assertTrue(any(top.get((x + a, z + c), (-1,))[0] > y
                                for a, c in H.N8))
        even = self.plan(pitch=1, parts=[{(x, z) for x in range(8) for z in range(12)}])
        tops = _tops(even.cells)
        self.assertIn('facing=east', tops[3, 6][1])
        self.assertIn('facing=west', tops[4, 6][1])
        self.assertEqual(tops[3, 6][0], tops[4, 6][0])

    def test_pitch_changes_ridge_and_chimney_height(self):
        for pitch, ridge in ((0.5, 38), (0.75, 39), (1, 40)):
            with self.subTest(pitch=pitch):
                p = self.plan(pitch=pitch, chimneys='per_house')
                pots = [q for q, state in p.cells.items() if state == 'minecraft:flower_pot']
                self.assertEqual(pots, [(3, ridge + 2, 3)])
                for y in range(36, ridge + 2):
                    self.assertEqual(p.cells[3, y, 3], 'minecraft:bricks')

    def test_group_roof_uses_union_and_each_roof_keeps_its_shape(self):
        parts = self.footprints('group')
        group = self.plan('group', 1)
        single = self.plan(pitch=1, parts=[set.union(*parts)])
        self.assertEqual(group.cells, single.cells)
        each = self.plan('group', 1, mode='each')
        self.assertEqual(sum(s == 'minecraft:flower_pot' for s in each.cells.values()), 0)
        self.assertNotEqual(group.cells, each.cells)

    def test_materials_use_shared_catalogue_and_full_only_flatish(self):
        import roof_material as RM
        ids = RM.block_id_names()
        for material, family in RM.load_catalogue()['families'].items():
            for pitch in ((None, 1) if family['triad'] else (None,)):
                with self.subTest(material=material, pitch=pitch):
                    cells = self.plan(pitch=pitch, material=material).cells
                    self.assertTrue(all(s.removeprefix('minecraft:').split('[')[0] in ids
                                        for s in cells.values()))
                    if pitch == 1:
                        self.assertTrue(any(s.startswith('minecraft:' + family['stairs'] + '[')
                                            for s in cells.values()))
                    elif 'slab' not in family:
                        self.assertTrue(any(s == 'minecraft:' + family['full'] for s in cells.values()))
                        self.assertFalse(any('_slab[' in s for s in cells.values()))
        for alias in ('minecraft:brick_slab[type=bottom]', 'brick_stairs'):
            self.assertEqual(self.plan(pitch=1, material=alias).cells, self.plan(pitch=1).cells)
        unknown = self.plan(material='legacy_unknown').cells
        self.assertTrue(any('legacy_unknown_slab[' in s for s in unknown.values()))

    def test_stair_helper_accepts_explicit_shape_without_changing_legacy_states(self):
        self.assertEqual(H.stair('spruce', 'north'), 'spruce_stairs[facing=north,half=bottom]')
        self.assertEqual(H.stair('brick_stairs', 'east', shape='inner_left'),
                         'brick_stairs[facing=east,half=bottom,shape=inner_left]')


class FloorReferenceTest(unittest.TestCase):
    def build(self, floor_min=None):
        b = H.Build.__new__(H.Build)
        b.name = 'low_house'
        b.spec = {'floor_min': floor_min}
        b.by_no_all_cells = {(0, 0)}
        b.live = mock.Mock()
        b.live.block.side_effect = lambda x, y, z: 'minecraft:stone' if y <= 28 else 'minecraft:air'
        return b, H.House('A', {(0, 0)}, {'front': 'N'})

    def floor(self, b, h, height=28):
        from world_frame import load_frame
        lidar = mock.Mock()
        lidar.missing.return_value = []
        lidar.sample.side_effect = lambda product, east, north, *args: np.full(
            np.asarray(east).shape, height - load_frame().y_offset)
        with mock.patch('lidar_provider.tile_client', return_value=lidar), redirect_stdout(io.StringIO()):
            return b.floor_y(h)

    def test_low_ground_floor_and_floor_min(self):
        for floor_min, expected in ((None, 28), (30, 30), (25, 28)):
            with self.subTest(floor_min=floor_min):
                b, h = self.build(floor_min)
                self.assertEqual(self.floor(b, h), expected)

    def test_floor_uses_lidar_instead_of_live_buildings(self):
        b, h = self.build()
        b.live.block.side_effect = lambda x, y, z: 'minecraft:stone' if y <= 60 else 'minecraft:air'
        self.assertEqual(self.floor(b, h), 28)
        b.live.block.assert_not_called()

    def test_missing_or_invalid_lidar_is_refused(self):
        b, h = self.build()
        with mock.patch('lidar_provider.tile_client') as client:
            client.return_value.missing.return_value = ['missing DTM']
            with self.assertRaisesRegex(SystemExit, 'low_house A: lidar DTM cache missing'):
                b.floor_y(h)
        with self.assertRaisesRegex(SystemExit, 'no valid ground under footprint'):
            self.floor(b, h, height=float('nan'))


class StoopKeepTest(unittest.TestCase):
    """#243: the stoop outside a door survives the clash filter even when keep_edits is false."""

    def test_stoop_cells_are_kept_by_default(self):
        b = H.Build.__new__(H.Build)
        b.spec = {'keep_edits': False}
        b.keep = set()
        b.set = mock.Mock()
        b.stoop_set(5, 38, 7, 'minecraft:air')
        self.assertIn((5, 38, 7), b.keep)
        b.set.assert_called_once_with(5, 38, 7, 'minecraft:air')

    def test_step_out_cells_are_kept(self):
        b = H.Build.__new__(H.Build)
        b.spec = {'keep_edits': False, 'step_max': 4, 'ledge_stair': False}
        b.owner, b.foreign, b.keep = {}, set(), set()
        b.set = mock.Mock()
        b.live = mock.Mock()
        b.live.block.side_effect = lambda x, y, z: 'minecraft:stone' if y <= 47 else 'minecraft:air'
        with redirect_stdout(io.StringIO()):
            b.step_out((5, 5), 'S', 50)
        self.assertTrue(b.keep)
        self.assertEqual(b.keep, {c.args[:3] for c in b.set.call_args_list})

    def test_plan_receives_keep_set(self):
        import inspect
        self.assertIn('self.p.keep = set(self.keep)', inspect.getsource(H.Build))

    def test_door_code_uses_stoop_set(self):
        import inspect
        src = inspect.getsource(H.Build)
        self.assertIn("self.stoop_set(st[0], y, st[1], 'air')", src)
        self.assertIn("self.stoop_set(sx, y, sz, 'air')", src)
        self.assertIn('self.door_level(', src)


class RaisedDoorTest(unittest.TestCase):
    """#243: a door whose outside ground stands one above the floor is raised, not the street lowered."""

    def build(self, top):
        b = H.Build.__new__(H.Build)
        b.top_solid = lambda x, z, near: top
        b.set = mock.Mock()
        return b

    def test_door_level(self):
        self.assertEqual(self.build(31).door_level((0, 0), 30), 31)
        self.assertEqual(self.build(30).door_level((0, 0), 30), 30)
        self.assertEqual(self.build(29).door_level((0, 0), 30), 30)
        self.assertEqual(self.build(None).door_level((0, 0), 30), 30)
        self.assertEqual(self.build(32).door_level((0, 0), 30), 30)

    def test_raise_inner_adds_stair_and_headroom(self):
        b = self.build(31)
        b.keep = set()
        b.raise_inner((10, 10), 'S', 30, 31)
        calls = {c.args[:3]: c.args[3] for c in b.set.call_args_list}
        self.assertIn('stairs', calls[(10, 31, 9)])
        self.assertIn('facing=south', calls[(10, 31, 9)])
        self.assertEqual(calls[(10, 32, 9)], 'air')
        self.assertEqual(calls[(10, 33, 9)], 'air')

    def test_raise_inner_keeps_cell_clear_when_not_raised(self):
        b = self.build(30)
        b.keep = set()
        b.stoop_set = mock.Mock()
        b.raise_inner((10, 10), 'S', 30, 30)
        cells = {c.args[:3] for c in b.stoop_set.call_args_list}
        self.assertEqual(cells, {(10, 31, 9), (10, 32, 9), (10, 33, 9)})

    def test_door_halves_are_kept(self):
        import inspect
        src = inspect.getsource(H.Build.doors)
        self.assertNotIn("self.set(c0[0], y, c0[1], f\"spruce_door", src)
        self.assertNotIn("self.set(c1[0], y, c1[1], f'spruce_door", src)


class DoorFrameTest(unittest.TestCase):
    def build(self, walls, door_frame=True):
        b = H.Build.__new__(H.Build)
        b.spec = {'door_frame': door_frame}
        h = type('h', (), {})()
        h.walls = set(walls)
        b.owner = {c: 0 for c in walls}               # nothing stands in front of the wall
        return b, h

    def test_door_prefers_cell_with_wall_each_side(self):
        # front N: a step at x=2 means (2,0) has air to its west; (4,0) sits in a straight run
        walls = [(2, 0), (3, 0), (4, 0), (5, 0), (6, 0)]
        b, h = self.build(walls)
        self.assertEqual(sorted(b.with_jamb_walls(h, walls, 'N')), [(3, 0), (4, 0), (5, 0)])

    def test_notch_then_unchanged_fallback(self):
        walls = [(0, 0), (1, 0)]
        b, h = self.build(walls)
        self.assertEqual(b.with_jamb_walls(h, walls, 'N'), walls)    # no cell has both neighbours: keep the old pick
        b, h = self.build(walls, door_frame=False)
        self.assertEqual(b.with_jamb_walls(h, walls, 'N'), walls)


class AngledDoorTest(unittest.TestCase):
    """#724: a house keeps its door and windows on an angled wall."""

    diamond = {(x, z) for x in range(-7, 8) for z in range(-7, 8) if abs(x) + abs(z) <= 7}
    rectangle = {(x, z) for x in range(9) for z in range(8)}

    def plan(self, *footprints, front='N', door_frame=True):
        from site_kit import Plan
        labels = [str(i) for i in range(len(footprints))]
        group = {'nos': labels, 'front': front, 'mode': 'each'}
        b = H.Build.__new__(H.Build)
        b.groups, b.houses = [group], []
        for label, cells in zip(labels, footprints):
            house = H.House(label, cells, group)
            house.b = 50
            b.houses.append(house)
        b.owner = {c: i for i, cells in enumerate(footprints) for c in cells}
        b.foreign, b.shared, b.keep = set(), set(), set()
        b.spec = {'door_frame': door_frame, 'keep_edits': False, 'step_max': 4, 'ledge_stair': False}
        b.p, b.window_reports = Plan('angled_door'), {}
        b.live = mock.Mock()
        b.live.block.side_effect = lambda x, y, z: 'minecraft:stone' if y <= 50 else 'minecraft:air'
        for k, house in enumerate(b.houses):
            b.shell(k, house)
        out = io.StringIO()
        with redirect_stdout(out), mock.patch('floor_reference.outside_ground',
                                              side_effect=lambda ps: dict.fromkeys(ps, 50)):
            for k, house in enumerate(b.houses):
                b.doors(k, house, set())
            for k, house in enumerate(b.houses):
                b.windows(k, house)
        return b, out.getvalue()

    def assert_way_in(self, b, house, door):
        from cellmath import DIRS, N4
        state = b.p.cells[(door[0], 51, door[1])]
        face = state.split('facing=')[1][0].upper()
        start = (door[0] - DIRS[face][0], door[1] - DIRS[face][1])

        def open_(c):
            return all(b.p.cells.get((c[0], y, c[1]), '?').split('[')[0].endswith(('air', '_stairs'))
                       for y in (51, 52))
        seen, todo = {start}, [start]
        while todo:
            x, z = todo.pop()
            for dx, dz in N4:
                n = (x + dx, z + dz)
                if n in house.cells and n not in seen and open_(n):
                    seen.add(n)
                    todo.append(n)
        self.assertTrue(open_(start))
        self.assertGreater(len(seen & H.without_pockets(house.inner)), 10, 'door opens into a pocket')

    def test_diagonal_front_gets_a_framed_door_into_the_house_and_windows(self):
        from site_kit import door_frame_issues
        for front in 'NESW':
            with self.subTest(front=front):
                b, out = self.plan(self.diamond, front=front)
                h = b.houses[0]
                self.assertIsNotNone(h.door)
                self.assertIn(f'facing={ {"N": "north", "S": "south", "E": "east", "W": "west"}[front]}',
                              b.p.cells[(h.door[0], 51, h.door[1])])
                self.assertEqual(door_frame_issues(b.p, b.live.block), [])
                self.assert_way_in(b, h, h.door)
                self.assertIsNotNone(h.rear)
                self.assert_way_in(b, h, h.rear)
                self.assertNotIn('no door', out)
                self.assertNotIn('corner pier', out)
                for face in 'NESW':
                    self.assertIn(f'0 face {face}: windows', out)

    def test_straight_front_keeps_the_middle_door_and_adds_no_jambs(self):
        b, out = self.plan(self.rectangle)
        h = b.houses[0]
        self.assertEqual((h.door, h.rear), ((4, 0), (4, 7)))
        walls = {(x, z) for x, z in h.cells if x in (0, 8) or z in (0, 7)}
        outside = {q for q, s in b.p.cells.items() if q[1] > 50 and (q[0], q[2]) not in walls | h.inner
                   and not s.endswith('air')}
        self.assertEqual(outside, set(), 'a straight wall needs no built jamb')
        self.assertNotIn('door on face', out)

    def test_front_taken_by_a_neighbour_puts_the_door_on_another_face(self):
        front = {(x, z) for x in range(9) for z in range(-8, 0)}
        b, out = self.plan(self.rectangle, front)
        h = b.houses[0]
        self.assertEqual(h.door[0], 8)
        self.assertIn('0 door on face E: no wall cell on front N can take one', out)

    def test_warns_by_house_number_only_when_no_wall_cell_can_take_a_door(self):
        b, out = self.plan({(0, 0), (1, 0), (0, 1), (1, 1)})
        self.assertIsNone(getattr(b.houses[0], 'door', None))
        self.assertIn('0 WARNING: no door; no wall cell can take one', out)

    def test_only_tiny_cut_off_pockets_are_dropped(self):
        room = {(x, z) for x in range(3) for z in range(3)}
        pockets = {(3, 3), (7, 7), (7, 8), (9, 0), (9, 1), (9, 2)}
        self.assertEqual(H.without_pockets(room | pockets), room)
        small_room = {(x, z) for x in (12, 13) for z in (0, 1)}
        self.assertEqual(H.without_pockets(room | small_room), room | small_room)
        self.assertEqual(H.without_pockets({(0, 0), (1, 1)}), {(0, 0), (1, 1)})
        self.assertEqual(H.without_pockets(set()), set())

    def test_room_behind_a_narrow_neck_keeps_its_street_door(self):
        def block(x0, z0, x1, z1):
            return {(x, z) for x in range(x0, x1) for z in range(z0, z1)}
        for front_block, door in ((block(0, 0, 6, 6), (3, 0)), (block(1, 2, 5, 6), (3, 2))):
            with self.subTest(front_room=len(front_block)):
                b, out = self.plan(front_block | block(2, 6, 4, 8) | block(0, 8, 9, 16))
                self.assertEqual(b.houses[0].door[1], door[1])
                self.assertIn(b.houses[0].door, {(2, door[1]), (3, door[1])})
                self.assertNotIn('door on face', out)
                self.assertNotIn('no door', out)


class DoorUpperHalfTest(unittest.TestCase):
    """#579: a one-storey house's door upper half stands in the wall's top course, under the eave."""

    def one_storey_plan(self, pitch):
        from site_kit import Plan
        cells = {(x, z) for x in range(8) for z in range(8)}
        group = {'nos': ['0'], 'front': 'S', 'mode': 'each'}
        b = H.Build.__new__(H.Build)
        b.groups, b.houses = [group], []
        house = H.House('0', cells, group)
        house.b, house.storeys = 30, 1
        b.houses.append(house)
        b.owner = {c: 0 for c in cells}
        b.foreign, b.shared = set(), set()
        b.spec = {'roofs': {'0': 'brick'}, 'roof_pitch': {'0': pitch}}
        b.p = Plan('one_storey_door')
        b.shell(0, house)
        door = (3, 7)
        for y, half in ((31, 'lower'), (32, 'upper')):
            b.p.set(door[0], y, door[1], f'spruce_door[facing=south,half={half},hinge=left,open=false]')
        b.roof()
        return b.p, door

    def test_roof_underlay_leaves_both_door_halves_on_a_one_storey_house(self):
        from site_kit import door_frame_issues
        for pitch in (0.5, 0.65, 0.9):
            with self.subTest(pitch=pitch):
                plan, (x, z) = self.one_storey_plan(pitch)
                self.assertIn('half=lower', plan.cells[(x, 31, z)])
                self.assertIn('half=upper', plan.cells[(x, 32, z)])
                self.assertEqual([m for m in door_frame_issues(plan, lambda *_: None) if m[3] == 'upper half'], [])

    def test_a_lower_leaf_without_its_upper_half_is_refused(self):
        from site_kit import Plan, door_frame_issues
        air = lambda x, y, z: None  # noqa: E731
        lower = 'spruce_door[facing=south,half=lower,hinge=left,open=false]'
        upper = lower.replace('lower', 'upper')

        def plan_with(above):
            plan = Plan('upper_half')
            plan.set(5, 31, 5, lower)
            if above:
                plan.set(5, 32, 5, above)
            for y in (31, 32):
                plan.set(4, y, 5, 'bricks')
                plan.set(6, y, 5, 'bricks')
            plan.set(5, 33, 5, 'bricks')
            return plan
        self.assertEqual(door_frame_issues(plan_with(upper), air), [])
        for wrong in (None, 'mud_bricks', 'air'):
            with self.subTest(above=wrong):
                self.assertEqual([m[3] for m in door_frame_issues(plan_with(wrong), air)], ['upper half'])
        # a leaf left by an earlier build counts when the plan does not set the cell
        live = lambda x, y, z: upper if (x, y, z) == (5, 32, 5) else None  # noqa: E731
        self.assertEqual(door_frame_issues(plan_with(None), live), [])


class ChimneyTest(unittest.TestCase):
    def test_chimney_has_brick_to_one_above_ridge_then_flower_pot(self):
        # Odd square footprints exercise both top- and bottom-slab ridges.
        for width, ridge in ((5, 37), (7, 38)):
            with self.subTest(width=width):
                group = {'nos': ['A'], 'mode': 'each', 'front': 'S'}
                cells = {(x, z) for x in range(width) for z in range(width)}
                house = H.House('A', cells, group)
                house.b = 30
                build = H.Build.__new__(H.Build)
                build.groups = [group]
                build.houses = [house]
                build.owner = {c: 0 for c in cells}
                build.foreign = set()
                build.shared = set()
                build.spec = {'roofs': {'A': 'brick'}, 'chimneys': {'A': 'per_house'}}
                blocks = {}
                build.set = lambda x, y, z, block: blocks.__setitem__((x, y, z), block)

                build.roof()

                cx = cz = width // 2
                self.assertEqual([p for p, block in blocks.items() if block == 'flower_pot'],
                                 [(cx, ridge + 2, cz)])
                for y in range(36, ridge + 2):
                    self.assertEqual(blocks[cx, y, cz], H.WALL)
                self.assertNotIn((cx, ridge + 3, cz), blocks)
                adjacent_roof_y = 36 + (width // 2) // 2
                self.assertTrue(blocks[cx + 1, adjacent_roof_y, cz].startswith('brick_slab['))


class ChimneyOptionTest(unittest.TestCase):
    """Explicit domestic chimney options; omitted options place no stacks (#538)."""

    @staticmethod
    def terrace(n=3, width=6, depth=8):
        """n side-by-side footprints sharing party walls along x."""
        return [{(x, z) for x in range(i * width, (i + 1) * width) for z in range(depth)}
                for i in range(n)]

    def pots(self, plan):
        return sorted((x, z) for (x, y, z), s in plan.cells.items() if 'flower_pot' in s)

    def test_omitted_chimneys_place_no_stacks(self):
        """No chimneys key means no stacks for either roof mode or fitting path."""
        parts = self.terrace(3)
        cases = [('group', 0.5, None), ('group', 1, None),
                 ('each', 0.5, None), ('each', 1, None), ('each', 1, 'octant')]
        for mode, pitch, fit in cases:
            with self.subTest(mode=mode, pitch=pitch, fit=fit):
                default = RoofGeometryTest().plan(parts=parts, pitch=pitch, mode=mode, fit=fit)
                none = RoofGeometryTest().plan(parts=parts, pitch=pitch, mode=mode, fit=fit,
                                              chimneys='none')
                self.assertEqual(self.pots(default), [])
                self.assertEqual(default.cells, none.cells)

    def test_unspecified_label_places_no_stack(self):
        plan = RoofGeometryTest().plan(parts=self.terrace(2), pitch=1, mode='each',
                                      chimneys={'0': 'per_house'})
        self.assertEqual(len(self.pots(plan)), 1)
        self.assertLess(self.pots(plan)[0][0], 6)

    def test_three_house_terrace_party_walls_and_per_house(self):
        parts = self.terrace(3)
        party = H.footprint_party_walls(parts)
        self.assertEqual(len(party), 2)
        for i, j, wall in party:
            self.assertEqual(j, i + 1)
            xs = {x for x, _z in wall}
            self.assertEqual(xs, {max(x for x, _z in parts[i]), min(x for x, _z in parts[j])})

        plan = RoofGeometryTest().plan(parts=parts, pitch=1, mode='group', chimneys='party_walls')
        pots = self.pots(plan)
        self.assertEqual(len(pots), 2)
        # Stable pick prefers the lower-x column of each party wall (5 and 11 for width 6).
        self.assertEqual([x for x, _z in pots], [5, 11])
        for _x, z in pots:
            self.assertTrue(2 <= z <= 5, z)

        per_house = RoofGeometryTest().plan(parts=parts, pitch=1, mode='group', chimneys='per_house')
        self.assertEqual(len(self.pots(per_house)), 3)

        none = RoofGeometryTest().plan(parts=parts, pitch=1, mode='group', chimneys='none')
        self.assertEqual(self.pots(none), [])

    def test_semi_party_walls_and_per_pair(self):
        parts = self.terrace(2)
        self.assertEqual(len(H.footprint_party_walls(parts)), 1)
        for mode in ('party_walls', 'per_pair'):
            with self.subTest(mode=mode):
                plan = RoofGeometryTest().plan(parts=parts, pitch=1, mode='group', chimneys=mode)
                pots = self.pots(plan)
                self.assertEqual(len(pots), 1)
                x, z = pots[0]
                self.assertEqual(x, 5)
                self.assertTrue(2 <= z <= 5, z)

    def test_per_pair_on_four_houses_skips_the_middle_party_wall(self):
        parts = self.terrace(4)
        plan = RoofGeometryTest().plan(parts=parts, pitch=1, mode='group', chimneys='per_pair')
        pots = self.pots(plan)
        self.assertEqual(len(pots), 2)
        # Pairs (0,1) and (2,3): walls at x=5 and x=17, not the middle party wall at x=11.
        self.assertEqual([x for x, _z in pots], [5, 17])

    def test_explicit_at_list_places_named_stacks(self):
        parts = self.terrace(2)
        plan = RoofGeometryTest().plan(
            parts=parts, pitch=1, mode='group',
            chimneys=[{'at': [3, 4]}, {'at': [9, 3, 4]}])
        self.assertEqual(self.pots(plan), [(3, 4), (9, 4)])


class ChimneySpecTest(unittest.TestCase):
    write = SpecTest.write

    def spec(self, **changes):
        return {'name': 'chim', 'ways': {'1': 'A', '2': 'B', '3': 'C'},
                'roofs': {'A': 'brick', 'B': 'brick', 'C': 'brick'},
                'groups': [{'nos': ['A', 'B', 'C'], 'front': 'N', 'mode': 'group'}],
                **changes}

    def test_chimney_modes_and_at_lists_are_checked(self):
        for mode in H.CHIMNEY_MODES:
            loaded = H.load_spec(self.write(self.spec(chimneys={'A': mode, 'B': mode, 'C': mode})))
            self.assertEqual(loaded['chimneys']['A'], mode)
        H.load_spec(self.write(self.spec(chimneys={'A': [{'at': [1, 2]}]})))
        for bad in ('per_roof', [], [{'at': [1]}], {'at': [1, 2]}, True, 1):
            with self.subTest(bad=bad), self.assertRaisesRegex(SystemExit, 'chimneys'):
                H.load_spec(self.write(self.spec(chimneys={'A': bad})))

    def test_group_chimney_options_must_match(self):
        with self.assertRaisesRegex(SystemExit, 'group chimney options must match'):
            H.load_spec(self.write(self.spec(chimneys={'A': 'party_walls', 'B': 'per_house'})))


if __name__ == '__main__':
    unittest.main()



class MarginShelfTest(unittest.TestCase):
    """Task 115 (T18): the margin around a house is cleared, not filled with a stone shelf at floor level."""

    def plan(self, ground):
        cells = {(x, z) for x in range(10, 17) for z in range(20, 27)}
        index = mock.Mock()
        index.cells.return_value = {c: 0 for c in cells}
        index.buildings = [(None, {'osm_way_id': 99})]
        spec = {'name': 'margin_house', 'ways': {'99': 'A'}, 'roofs': {'A': 'brick'},
                'groups': [{'nos': ['A'], 'front': 'S'}], 'floor_min': 50}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'house.json'
            path.write_text(json.dumps(spec))
            spec = H.load_spec(path)

        class Live:
            def block(self, x, y, z):
                g = ground(x, z)
                return 'minecraft:stone' if y < g else 'minecraft:grass_block' if y == g else 'minecraft:air'

        with mock.patch.object(H.osm_footprints, 'OSMIndex', return_value=index), \
                mock.patch.object(H.osm_footprints, 'guard', return_value={'outside': {}}), \
                mock.patch.object(H, 'fresh_planning_world', return_value=Live()), \
                mock.patch('floor_reference.floor_reference', return_value=50), \
                mock.patch('floor_reference.outside_ground', side_effect=lambda ps: {q: ground(*q) for q in ps}), \
                mock.patch('site_kit.interior_ground_clears', return_value=set()), \
                mock.patch('cell_registry.view_registry', return_value=mock.Mock(owned=lambda *a, **k: {}, owners=lambda *a, **k: {})), \
                redirect_stdout(io.StringIO()):
            return plan_cells(H.build(spec)), cells

    def test_margin_gets_no_stone_outside_the_footprint_except_stoops(self):
        # ground falls away toward the street (south), so a filled shelf would show at floor level
        cells_by_slope, footprint = self.plan(lambda x, z: 49 - min(3, max(0, z - 26)))
        stone = [(x, y, z) for (x, y, z), st in cells_by_slope.items()
                 if st == 'minecraft:stone' and y == 50 and (x, z) not in footprint]
        # stoop and step_out cells sit in the column outside the front door, a few blocks out
        door_columns = {x for (x, y, z), st in cells_by_slope.items() if '_door' in st}
        loose = [q for q in stone if not (abs(q[0] - min(door_columns)) <= 1 and q[2] >= 27)]
        self.assertEqual(loose, [], f'stone shelf outside footprint: {loose[:10]}')


def plan_cells(plan):
    return dict(plan.cells)


class InteriorGroundTest(unittest.TestCase):
    """Plan → journal: interior air clears ground without claiming neighbouring cells."""

    def test_interior_air_cancels_ground_and_preserves_neighbours(self):
        from journal_testkit import JournalWorld
        cells = {(x, z) for x in range(10, 17) for z in range(20, 27)}
        inside, neighbour, higher, feature = (13, 31, 23), (8, 31, 23), (13, 32, 23), (14, 31, 23)
        index = mock.Mock()
        index.cells.return_value = {c: 0 for c in cells}
        index.buildings = [(None, {'osm_way_id': 99})]
        with JournalWorld() as world:
            ground = {q: 'minecraft:gray_concrete' for q in (inside, neighbour, higher)}
            world.build('old_ground', 'ground', ground)
            world.build('other_feature', 'feature', {feature: 'minecraft:stone'})
            spec = {'name': 'new_house', 'ways': {'99': 'A'}, 'roofs': {'A': 'brick'},
                    'groups': [{'nos': ['A'], 'front': 'N'}], 'floor_min': 30}
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / 'house.json'
                path.write_text(json.dumps(spec))
                spec = H.load_spec(path)
            live = mock.Mock()
            live.block.side_effect = lambda x, y, z: world.blocks.read((x, y, z))
            with mock.patch.object(H.osm_footprints, 'OSMIndex', return_value=index), \
                    mock.patch.object(H.osm_footprints, 'guard', return_value={'outside': {}}), \
                    mock.patch.object(H, 'fresh_planning_world', return_value=live), \
                    mock.patch('floor_reference.floor_reference', return_value=30), \
                    redirect_stdout(io.StringIO()):
                plan = H.build(spec)
            self.assertEqual(plan.cells.get(inside), 'minecraft:air')
            self.assertNotIn(neighbour, plan.cells)
            self.assertNotIn(higher, plan.cells)
            self.assertNotIn(feature, plan.cells)
            world.build(plan.name, 'feature', plan.cells, payload=plan)
            self.assertEqual(world.blocks.read(inside), 'minecraft:air')
            self.assertNotIn(inside, world.reg.owned([inside]))
            for q in (neighbour, higher):
                self.assertEqual(world.blocks.read(q), 'minecraft:gray_concrete')
                self.assertEqual(world.reg.owned([q])[q][0], 'old_ground')
            self.assertEqual(world.reg.owned([feature])[feature][0], 'other_feature')
