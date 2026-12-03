#!/usr/bin/env python3
"""Disposable synthetic named-check benchmark; never reads a world or live blocks.

Reports cold adapter/readiness checks of one square water polygon. Map loading,
lidar, aerial decoding and CLI startup are excluded, so these measurements isolate
candidate scaling and do not certify real-world end-to-end latency.
"""
from __future__ import annotations

import argparse
import json
import platform
import statistics
import time
from types import SimpleNamespace

import script_env  # noqa: F401
from cell_features import missing_water_bodies
from cell_readiness import ReadinessPolicy
from coverage import scan_polygon
from journal_testkit import JournalWorld
from readiness_evidence import LocalEvidence
from water_candidates import polygon_water_candidates


class SyntheticEvidence(LocalEvidence):
    """Real candidates with fixed complete terrain/aerial/map evidence facts."""

    def facts(self, cell):
        """Keep non-candidate source work outside this benchmark's scope."""
        return {'revision': 'synthetic-water', 'clip_coverage': 1., 'aerial_coverage': 1.,
                'lidar_missing': []}


def square(side):
    """A square crossing many cells and centred at the origin."""
    lo, hi = -(side // 2), side - side // 2
    return [[(lo, lo), (hi, lo), (hi, hi), (lo, hi)]]


def main():
    """Time fresh named checks and a small whole-column equivalence control."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--side', type=int, default=8000)
    parser.add_argument('--repeat', type=int, default=3)
    parser.add_argument('--reference-side', type=int, default=256)
    args = parser.parse_args()
    if min(args.side, args.repeat, args.reference_side) < 1:
        parser.error('side, repeat and reference-side must be positive')
    results = []
    for side in sorted({512, args.side}):
        wall, cpu = [], []
        with JournalWorld() as world:
            for _ in range(args.repeat):
                evidence = SyntheticEvidence(world.root)
                evidence._index = SimpleNamespace(areas=[(square(side), {'natural': 'water',
                                                                        'osm_way_id': '1'})],
                                                  buildings=[], streets=[])
                start_wall, start_cpu = time.perf_counter(), time.process_time()
                report = ReadinessPolicy(world.reg, evidence).check((0, 0))
                wall.append(time.perf_counter() - start_wall)
                cpu.append(time.process_time() - start_cpu)
                if len(report['candidates']) != 1:
                    raise RuntimeError(f'unexpected synthetic report: {report["blockers"]}')
        results.append({'side': side, 'whole_water_columns': side * side,
                        'scanline_rows': side, 'outline_columns': len(report['candidates'][0]['outline']),
                        'wall_seconds': wall, 'cpu_seconds': cpu,
                        'median_wall_seconds': statistics.median(wall),
                        'median_cpu_seconds': statistics.median(cpu),
                        'ready': report['ready'], 'blockers': report['blockers']})
    rings = square(args.reference_side)
    start = time.perf_counter()
    water = set(scan_polygon(rings, (-10**9, -10**9, 10**9, 10**9)))
    original = missing_water_bodies(0, 0, water_columns=water,
                                    water_refs={q: 'w1' for q in water}, covered=set())
    original_wall = time.perf_counter() - start
    start = time.perf_counter()
    compact = polygon_water_candidates([(rings, 'w1')], (0, 0), ())
    compact_wall = time.perf_counter() - start
    if original != compact:
        raise RuntimeError('whole-column control differs from compact candidates')
    print(json.dumps({'scope': 'synthetic named readiness check; fixed source facts; cold adapters',
                      'python': platform.python_version(), 'platform': platform.platform(),
                      'cases': results,
                      'equivalence_control': {'side': args.reference_side, 'equal': True,
                                              'original_candidate_wall_seconds': original_wall,
                                              'compact_candidate_wall_seconds': compact_wall}}, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
