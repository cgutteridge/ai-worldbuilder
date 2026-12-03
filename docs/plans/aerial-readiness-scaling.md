# Aerial readiness scaling — task 541

Measured 2026-12-03 from task branch based on
`588e1c592e6dd61bb95350a060c363e36eebb099`. No evidence, world blocks,
registry records or remote systems were written.

## Behavior and bounds

`LocalEvidence` now discovers mosaic dimensions/geolocation once per evidence
snapshot. Each sampling query transforms its column centres to WGS84 once and
calculates canonical XYZ pixels once per encountered zoom. Image extents reject
distant mosaics before per-column mosaic offsets or RGB decoding. The extent
test uses the same subtraction/multiplication order as final pixel selection.
Coverage counts gather exact nonblack pixels with NumPy; sample colours/windows
retain the previous algorithm and finest-zoom/path ordering.

An LRU retains at most **64 MiB of RGB arrays** per evidence snapshot or explicit
`rgb_cache` context. Oversized images can be decoded for the current query but
are not retained. This is a retained-array budget, not a process RSS limit:
the current decode, PIL buffers, coordinate dictionaries and caller references
also consume memory. Evicted images may be decoded again. Refresh discards
discovery and RGB state; each new evidence audit still hashes source contents.
The file stamp includes device/inode/size/mtime/ctime, so preserved-mtime
rewrites invalidate RGB reuse. Discovered images that change, disappear or
cannot be read fail visibly; they never silently become missing coverage.

Differential tests compare the previous sampling algorithm with fractional
edge coordinates, multiple zooms/scales, gaps, partial mosaics, exact black and
dark nonblack pixels, and radii 0/1/2. Counting tests cover fixed cells with
growing distant mosaics, proportional cell/mosaic growth and shared CRS work
across zooms. Cache tests cover LRU eviction, oversize images, preserved-mtime
rewrites, snapshot refresh and unreadable/missing images. No wall-time assertion
is part of CI.

## Named Southampton fixture

Reproduce from this checkout (read-only place evidence):

```sh
python3 scripts/benchmark_aerial_readiness.py --world southampton-build --cell 50,-8
```

The fixture has 34 discovered mosaics. Its facts report map/aerial coverage 1,
16,384 covered columns, zero uncovered columns and no missing lidar. Full facts,
including revision identities, matched the pre-change implementation exactly.
The observed revision was
`893d62d953c98463e7f7fc493a2e4378ce5d6fdae2fa95ce10c3ea09a207f040`.

| Run | Cold wall / CPU s | Warm wall / CPU s |
| --- | ---: | ---: |
| First unprofiled | 2.670 / 2.482 | 0.127 / 0.121 |
| Repeat unprofiled | 3.241 / 2.822 | 0.122 / 0.115 |
| cProfile, separate run | 2.892 / 2.663 | 0.180 / 0.174 |

Warm means recomputing facts after clearing only their final per-cell memo;
source identities, source extents, the lidar client and RGB cache stay warm.
Cold means a fresh `LocalEvidence` object in a fresh Python process, timed
inside the benchmark after its imports/world selection, with no OS cache flush.
Both temperatures perform one CRS batch and 32,768 scalar XYZ conversions
(two zooms), and four intersecting RGB loads. Cold opens 46 images including
headers and lidar; warm opens zero. Retained RGB is **19,660,800 bytes**
(18.75 MiB), below the 67,108,864-byte budget.

The warm <=1 s target passed. Cold <=3 s passed once and missed by **0.241 s**
on the repeat; stable cold acceptance is **not established**. The machine was
not idle: Minecraft/desktop applications and the owning task wave were active.
The first named run had no other benchmark launched by this worker; the repeat
overlapped its focused unit test. An additional full-facts old/new comparison
took 4.973 / 3.031 s while a synthetic benchmark was active, so those timings
are equivalence evidence and a rough comparison, not quiet latency acceptance.

A serial, bounded profile of cold + warm facts attributes **2.240 s** cumulative
to `lidar_status` (2.052 s in `mc_heights`), **0.520 s** to aerial coverage and
0.153 s to settings revision. These inclusive times overlap and cover both
temperatures; they are not additive cold-only phase timings. Remaining cold
latency is chiefly lidar sampling/initialization, outside the aerial change.
No lidar optimization was attempted.

Local logs: `/tmp/541-real-benchmark.log`,
`/tmp/541-real-benchmark-repeat.log`, `/tmp/541-profile.log`,
`/tmp/541-facts.prof`. These are ephemeral supporting records.

## Fixed and proportional growth

Reproduce synthetic geolocated PNGs in a temporary directory, with persistent
black gaps so every source must be considered:

```sh
python3 scripts/benchmark_aerial_readiness.py
```

The synthetic frame maps centres to canonical XYZ input with a test double;
actual CRS behavior is also exercised by the named fixture above. Discovery
and fixture creation precede these timings. Each 256x256 image covers two
adjacent cells; unused images remain spatially distant.

| Cells | Mosaics | Cold / warm wall s | XYZ conversions | Cold / warm image opens |
| ---: | ---: | ---: | ---: | ---: |
| 4 | 34 | 0.104 / 0.089 | 65,536 | 2 / 0 |
| 4 | 68 | 0.094 / 0.091 | 65,536 | 2 / 0 |
| 4 | 170 | 0.099 / 0.097 | 65,536 | 2 / 0 |
| 8 | 68 | 0.188 / 0.180 | 131,072 | 4 / 0 |
| 20 | 170 | 0.494 / 0.517 | 327,680 | 10 / 0 |

RGB load calls equal cell count; cache hits avoid actual redecodes. Geographic
cell/mosaic growth no longer multiplies per-column conversions or decodes by
all sources. Each query still sorts/scans source metadata and checks stamps;
this is not a spatial tree or an assertion of constant metadata cost at
unbounded source counts. Tests gate the avoided expensive work, not the
small wall-time differences. Local complete output:
`/tmp/541-growth-benchmark.log`.
