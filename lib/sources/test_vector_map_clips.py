#!/usr/bin/env python3
"""Tests for vector-map download/cache/reference contract (no network)."""
from __future__ import annotations

import math
import os
import random
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import vector_map_clips as vmc


def _write_clip(tree: Path, place: str = 'survey', name: str = 'buildings.geojson') -> Path:
    """Create a minimal ``place/*.geojson`` under a clip tree."""
    place_dir = tree / place
    place_dir.mkdir(parents=True, exist_ok=True)
    path = place_dir / name
    path.write_text('{"type":"FeatureCollection","features":[]}\n')
    return path


class VectorMapClipRoot(unittest.TestCase):
    """Clip tree prefers the type-named folder, with a legacy fallback."""

    def test_prefers_vector_map_when_present(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            preferred = root / 'reference' / 'vector_map'
            preferred.mkdir(parents=True)
            (root / 'reference' / 'osm').mkdir()
            self.assertEqual(vmc.vector_map_clip_root(root), preferred)

    def test_falls_back_to_legacy_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            legacy = root / 'reference' / 'osm'
            legacy.mkdir(parents=True)
            self.assertEqual(vmc.vector_map_clip_root(root), legacy)

    def test_empty_vector_map_does_not_hide_legacy_clips(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            preferred = root / 'reference' / 'vector_map'
            preferred.mkdir(parents=True)
            (preferred / 'survey').mkdir()
            legacy = root / 'reference' / 'osm'
            _write_clip(legacy, 'campus')
            self.assertEqual(vmc.vector_map_clip_root(root), legacy)

    def test_missing_tree_is_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(FileNotFoundError) as ctx:
                vmc.vector_map_clip_root(Path(tmp))
            msg = str(ctx.exception)
            self.assertIn('vector_map', msg)
            self.assertIn('downloads', msg)
            self.assertIn('osm_root', msg)


class VectorMapReferenceContract(unittest.TestCase):
    """Download → cache → project reference helpers (temp dirs; no network)."""

    def test_layout_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertEqual(vmc.downloads_dir(root), root / 'downloads')
            self.assertEqual(vmc.reference_dir(root), root / 'reference' / 'vector_map')
            self.assertEqual(
                vmc.default_pbf_path('hampshire-latest.pbf', root),
                root / 'downloads' / 'hampshire-latest.pbf',
            )
            self.assertEqual(
                vmc.place_clip_dir('riverside', root),
                root / 'reference' / 'vector_map' / 'riverside',
            )

    def test_pbf_and_place_reject_path_traversal(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with self.assertRaises(ValueError):
                vmc.default_pbf_path('../other.pbf', root)
            with self.assertRaises(ValueError):
                vmc.place_clip_dir('a/b', root)
            with self.assertRaises(ValueError):
                vmc.place_clip_dir('', root)

    def test_project_status_ready(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            status = vmc.project_status(root)
            self.assertFalse(status['ready'])
            self.assertEqual(status['clip_count'], 0)
            self.assertEqual(status['reference'], root / 'reference' / 'vector_map')
            self.assertEqual(status['downloads'], root / 'downloads')

            _write_clip(vmc.reference_dir(root), 'campus')
            status = vmc.project_status(root)
            self.assertTrue(status['ready'])
            self.assertEqual(status['clip_count'], 1)
            self.assertFalse(status['legacy_fallback'])
            self.assertEqual(status['path'], vmc.reference_dir(root))

    def test_project_status_legacy_fallback_flag(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            vmc.reference_dir(root).mkdir(parents=True)
            _write_clip(vmc.legacy_reference_dir(root), 'old')
            status = vmc.project_status(root)
            self.assertTrue(status['ready'])
            self.assertTrue(status['legacy_fallback'])


class VectorMapGuideLines(unittest.TestCase):
    """Cell guide treats vector_map as the project reference (not a parallel loader)."""

    def test_guide_reports_missing_and_ready(self):
        import cell_sources as cs

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake_idx = type('Idx', (), {
                'streets': [],
                'buildings': [],
                'areas': [],
                'covered': lambda self, x, z: False,
            })()
            with mock.patch.object(cs, 'ROOT', root), \
                    mock.patch.object(vmc, 'ROOT', root), \
                    mock.patch.object(cs, 'osm_summary', return_value={
                        'bbox_mc': [0, 0, 127, 127],
                        'osm_covered_centre': False,
                        'streets': [],
                        'buildings': 0,
                        'areas': [],
                        'osm_tree_or_forest_polygons': 0,
                    }):
                missing = cs.vector_map_guide_lines(0, 0, idx=fake_idx)
                self.assertTrue(any('MISSING' in line for line in missing))
                self.assertTrue(any('osm_root=' in line for line in missing))

                _write_clip(vmc.reference_dir(root), 'place')
                ready = cs.vector_map_guide_lines(0, 0, idx=fake_idx)
                self.assertTrue(any('HAVE' in line and 'geojson' in line for line in ready))


class MemoOverClips(unittest.TestCase):
    """The in-process memo must never serve rows built from other inputs."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.clip = self.dir / 'a.geojson'
        self.clip.write_text('one')
        self.frame = mock.Mock(offset_e=1, offset_n=2)
        self.builds = 0
        patch = mock.patch.dict(vmc._CLIP_RESULTS, clear=True)
        patch.start()
        self.addCleanup(patch.stop)

    def rows(self, sources=None, select=lambda row: True):
        sources = sorted(self.dir.glob('*.geojson')) if sources is None else sources

        def build():
            self.builds += 1
            return [{'text': [p.read_text() for p in sources]}]

        return vmc.memo_over_clips('t', sources, self.frame, build, select)

    def test_unchanged_inputs_build_once_and_callers_get_copies(self):
        self.rows()[0]['text'].append('mutated')
        self.assertEqual(self.rows(), [{'text': ['one']}])
        self.assertEqual(self.builds, 1)
        self.assertEqual(self.rows(select=lambda row: False), [])

    def test_edit_with_preserved_timestamp_add_and_remove_rebuild(self):
        self.rows()
        stamp = self.clip.stat()
        self.clip.write_text('two')
        os.utime(self.clip, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        self.assertEqual(self.rows(), [{'text': ['two']}])
        other = self.dir / 'b.geojson'
        other.write_text('more')
        self.assertEqual(self.rows(), [{'text': ['two', 'more']}])
        other.unlink()
        self.assertEqual(self.rows(), [{'text': ['two']}])
        self.assertEqual(self.builds, 4)

    def test_frame_offset_and_cell_size_rebuild(self):
        self.rows()
        self.frame.offset_e = 3
        self.rows()
        with mock.patch('cellmath.cell_size', return_value=64):
            self.rows()
        self.assertEqual(self.builds, 3)

    def test_clip_rewritten_during_the_build_is_not_remembered(self):
        def build():
            self.clip.write_text('later')
            return ['early']

        vmc.memo_over_clips('t', [self.clip], self.frame, build, bool)
        self.assertNotIn('t', vmc._CLIP_RESULTS)


class LineCellsScan(unittest.TestCase):
    """The narrowed scan keeps exactly the columns, values and order of a whole-box scan."""

    def test_matches_whole_box_scan(self):
        import cellmath
        from ground_sources import line_cells

        def whole_box(pts, half):
            out, acc = {}, 0.0
            for a, b in zip(pts, pts[1:]):
                for x in range(math.floor(min(a[0], b[0]) - half) - 1, math.ceil(max(a[0], b[0]) + half) + 1):
                    for z in range(math.floor(min(a[1], b[1]) - half) - 1, math.ceil(max(a[1], b[1]) + half) + 1):
                        d, t = cellmath.segment_distance((x + .5, z + .5), a, b, along=True)
                        if d <= half and ((x, z) not in out or d < out[(x, z)][0]):
                            out[(x, z)] = (d, acc + t)
                acc += math.dist(a, b)
            return out

        rng = random.Random(694)
        for trial in range(300):
            whole = trial % 2
            pts = [(rng.randint(-40, 40), rng.randint(-40, 40)) if whole
                   else (rng.uniform(-40, 40), rng.uniform(-40, 40)) for _ in range(rng.randint(2, 4))]
            if not trial % 7:
                pts += [pts[-1], (pts[-1][0], pts[-1][1] + 5), (pts[-1][0] + 1e-7, pts[-1][1] - 5)]
            half = rng.choice((0, 0.5, math.sqrt(0.5), 1.5, 2.5, 6.0))
            self.assertEqual(list(line_cells(pts, half).items()), list(whole_box(pts, half).items()), (pts, half))


if __name__ == '__main__':
    unittest.main()
