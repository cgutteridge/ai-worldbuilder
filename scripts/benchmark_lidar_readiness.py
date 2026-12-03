#!/usr/bin/env python3
"""Read-only lidar readiness timings and operation counts; no CI wall-time gates."""
import argparse
import contextlib
import json
from pathlib import Path
import tempfile
import time
from unittest import mock

import script_env  # noqa: F401
import numpy as np
from PIL import Image


def timed(label, operation, module, **details):
    """Print a bounded result and raster decode counts for one measured operation."""
    counts = dict(windows=0, blocks=0, encoded_bytes=0, decoded_pixels=0,
                  largest_block_pixels=0)
    original_window, original_decode = module.Tile.window, module._decode_block

    def window(*args):
        counts['windows'] += 1
        return original_window(*args)

    def decode(encoded, width, height, layout):
        counts['blocks'] += 1
        counts['encoded_bytes'] += len(encoded)
        counts['decoded_pixels'] += width*height
        counts['largest_block_pixels'] = max(counts['largest_block_pixels'], width*height)
        return original_decode(encoded, width, height, layout)

    with mock.patch.object(module.Tile, 'window', window), \
            mock.patch.object(module, '_decode_block', decode):
        start, cpu = time.perf_counter(), time.process_time()
        result = operation()
        row = dict(case=label, wall_s=time.perf_counter()-start,
                   cpu_s=time.process_time()-cpu, **details, **counts, result=result)
    print(json.dumps(row, sort_keys=True), flush=True)
    return result


def synthetic():
    """Fixed and proportional cell/source growth with geolocated float32 rasters."""
    from cell_sources import SYSTEM_PROVIDERS
    from lidar_provider import load_lidar_module
    catalogue = json.loads(SYSTEM_PROVIDERS.read_text())
    for row in catalogue['providers']:
        row['home'] = 'system'
    module = load_lidar_module('tiles', data=catalogue)
    with tempfile.TemporaryDirectory(prefix='lidar-547-') as tmp:
        cache = Path(tmp)
        grid = np.arange(256*256, dtype=np.float32).reshape(256, 256)/1024
        for model in ('DTM', 'DSM'):
            (cache/model).mkdir()
            for index in range(170):
                image = Image.fromarray(grid)
                image.save(cache/model/f'{index:03}.tif', compression='tiff_lzw',
                           tiffinfo={33550: (1., 1., 0.),
                                     33922: (0., 0., 0., float(index*5000), 256., 0.)})
        for cells, sources in ((4, 34), (4, 68), (4, 170), (8, 68), (20, 170)):
            client = module.DefraLidar(cache)
            # Discovery uses the selected source subset without changing fixtures.
            for model in ('DTM', 'DSM'):
                all_tiles = client.tiles(model)
                client._tiles[model] = dict(list(all_tiles.items())[:sources])
            selected = client._tiles.copy()

            def run():
                results = []
                for index in range(cells):
                    e, n = np.meshgrid(np.arange(10, 140)+index*5000,
                                       np.arange(10, 140), indexing='ij')
                    heights = client.readiness_samples(e, n)
                    results.append({key: int(np.isfinite(value).sum())
                                    for key, value in heights.items()})
                return results

            with mock.patch.object(client, 'tiles', side_effect=lambda model: selected[model]):
                for temperature in ('cold', 'warm'):
                    timed('synthetic-'+temperature, run, module, cells=cells, sources=sources)


def named(world, cell, baseline=False):
    """Recompute full named facts with a fresh evidence snapshot and then warm metadata."""
    from active_world import set_world
    from readiness_evidence import LocalEvidence
    from world_frame import load_frame
    from lidar_provider import load_lidar_module, mc_heights_float
    import cellmath
    root = set_world(world)
    load_frame(reload=True)
    cellmath.reload_grid()
    module = load_lidar_module('tiles')
    evidence = LocalEvidence(root)
    with contextlib.ExitStack() as stack:
        if baseline:
            stack.enter_context(mock.patch.object(module, 'mc_readiness_heights',
                                                 side_effect=mc_heights_float))
        for temperature in ('cold', 'warm'):
            evidence._facts.clear()
            timed('named-facts-'+temperature, lambda: evidence.facts(cell), module,
                  world=world, cell=cell, baseline=baseline)


def main():
    """Require explicit world and cell together; otherwise use temporary synthetic data."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--world')
    parser.add_argument('--cell')
    parser.add_argument('--baseline', action='store_true', help='compare full-tile named facts')
    args = parser.parse_args()
    if bool(args.world) != bool(args.cell) or (args.baseline and not args.world):
        parser.error('--world and --cell are required together; --baseline needs both')
    if args.world:
        try:
            cell = tuple(map(int, args.cell.split(',')))
            if len(cell) != 2:
                raise ValueError()
        except ValueError:
            parser.error('--cell must be tx,tz integers')
        named(args.world, cell, args.baseline)
    else:
        synthetic()


if __name__ == '__main__':
    main()
