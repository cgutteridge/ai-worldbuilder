#!/usr/bin/env python3
"""Read-only aerial readiness timings; synthetic growth or an explicit world's named cell.

No wall-time assertions: CI uses the counting and differential unit tests instead.
"""
from __future__ import annotations

import argparse
import contextlib
import json
import tempfile
import time
from pathlib import Path
from unittest import mock

import script_env  # noqa: F401
import aerial_coverage as aerial
from PIL import Image


@contextlib.contextmanager
def operation_counts():
    """Count real work without retaining mock arguments for every column."""
    counts = {}
    with contextlib.ExitStack() as stack:
        for owner, name, label in ((aerial, 'load_rgb', 'rgb_loads'),
                                   (Image, 'open', 'image_opens'),
                                   (aerial, 'mc_batch_to_wgs84', 'crs_batches'),
                                   (aerial, 'wgs84_to_wm_global_px', 'xyz_columns')):
            original = getattr(owner, name)
            counts[label] = 0

            def counted(*args, _original=original, _label=label, **kwargs):
                counts[_label] += 1
                return _original(*args, **kwargs)

            stack.enter_context(mock.patch.object(owner, name, counted))
        yield counts


def timed(label, operation, **details):
    """Print bounded JSON with elapsed/CPU time, counters and result."""
    with operation_counts() as counts:
        start, cpu = time.perf_counter(), time.process_time()
        result = operation()
        row = dict(case=label, wall_s=time.perf_counter() - start,
                   cpu_s=time.process_time() - cpu, **details, **counts, result=result)
    print(json.dumps(row, sort_keys=True), flush=True)


def synthetic():
    """Fixed-cell and proportional cell/mosaic growth, including persistent gaps."""
    with tempfile.TemporaryDirectory(prefix='aerial-541-') as tmp:
        folder = Path(tmp) / 'reference' / 'aerial'
        folder.mkdir(parents=True)
        for tile in range(170):
            Image.new('RGB', (256, 256), (0, 0, 0)).save(
                folder / f'mosaic-z19-1x1-{tile}-0.png')
        with mock.patch.object(aerial, 'mc_batch_to_wgs84', lambda points: points), \
                mock.patch.object(aerial, 'wgs84_to_wm_global_px', lambda x, z, zoom: (x, z)):
            sources = sorted(aerial.mosaics(tmp), key=lambda source: source.tile_x)
            for cells, mosaics in ((4, 34), (4, 68), (4, 170), (8, 68), (20, 170)):
                cache = aerial.RGBCache()

                def run():
                    with aerial.rgb_cache(cache=cache):
                        return [aerial.coverage_counts((x, 0), sources[:mosaics])
                                for x in range(cells)]

                for temperature in ('cold', 'warm'):
                    timed('synthetic-' + temperature, run, cells=cells, mosaics=mosaics)


def world_facts(world, cell):
    """Recompute named readiness facts cold/warm, retaining the evidence snapshot."""
    from active_world import set_world
    from readiness_evidence import LocalEvidence
    from world_frame import load_frame
    import cellmath

    root = set_world(world)
    load_frame(reload=True)
    cellmath.reload_grid()
    evidence = LocalEvidence(root)
    for temperature in ('cold', 'warm'):
        # Bypass only the final per-cell facts memo for an honest warm recomputation.
        # Source identities, lidar client, extents and bounded RGB cache remain warm.
        evidence._facts.clear()
        timed('named-facts-' + temperature, lambda: evidence.facts(cell), world=world, cell=cell)
    print(json.dumps({'rgb_cache_bytes': evidence._aerial.cache.bytes,
                      'rgb_cache_budget': evidence._aerial.cache.max_bytes}), flush=True)


def main():
    """Run synthetic growth by default; place evidence requires explicit --world/--cell."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--world')
    parser.add_argument('--cell', help='named tx,tz (required with --world)')
    args = parser.parse_args()
    if bool(args.world) != bool(args.cell):
        parser.error('--world and --cell must be supplied together')
    if args.world:
        try:
            cell = tuple(map(int, args.cell.split(',')))
        except ValueError:
            parser.error('--cell must be tx,tz integers')
        if len(cell) != 2:
            parser.error('--cell must be tx,tz integers')
        world_facts(args.world, cell)
    else:
        synthetic()


if __name__ == '__main__':
    main()
