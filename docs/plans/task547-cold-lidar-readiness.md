# Cold lidar readiness — task 547

The lidar readiness path reads the cell and one-column sampling edge from
intersecting TIFF storage blocks, preserving the existing float32 decoding,
four-corner interpolation, zero-weight NaN propagation, tile order and raw
DTM/DSM contract. MC coordinates still come from `world_frame.mc_grid_to_en`;
rounding, CRS and the normal build sampler are unchanged. DTM/DSM share their
coordinate preparation. Scalar extents reject distant rasters before allocating
per-column indices. Generic providers retain their existing float-height helper
unless they expose the optional `mc_readiness_heights` entrypoint. Helper errors
propagate rather than falling back to successful readiness.

Single-band float32 raw/LZW/deflate/PackBits TIFF strips or tiles are decoded
with the existing public Pillow reader: each original compressed block is wrapped
as a standard one-strip TIFF with its byte order, sample type, fill order and
predictor. No private Pillow decoder API, new dependency, source write or
persistent readiness cache is used. Unsupported layouts use public Pillow crop,
which may internally decode a whole raster. That fallback preserves compatibility
but has no partial-decode latency guarantee.

Memory is independent of the number of sampled cells and cached raster pixels:
no readiness raster arrays are retained. A check holds its coordinate/corner
arrays, small sampling windows and one compressed/decoded storage block at a
time, plus Pillow buffers and transient byte copies. The bound is therefore
source-block dependent, not a fixed RSS cap; a source with a single huge strip,
or a fallback format, can still require a whole-image decode. The named fixture
uses 128×128 blocks (64 KiB of float32 per block). Metadata scales with discovered
sources and storage-block counts. Discovery still scans source metadata; this is
not a spatial tree or constant-time metadata claim.

Input identities still hash source bytes once per evidence snapshot. Metadata,
cached full sampler data and window reads are guarded by device/inode/size/
mtime/ctime stamps. Rewrites with preserved mtime, replacements, disappearance,
unreadable data and changes during decode fail closed. Refresh creates a fresh
client and rehashes inputs. Additions are rediscovered. No live reads, downloads,
build design, registry mutation or remote writes formed part of this task.

## Named full-facts comparison

Measured 2026-12-03 with separate Python processes and serial commands while the
sibling worker held heavy checks. Desktop/Minecraft activity remained; OS caches
were not flushed. Cold means a new `LocalEvidence` after imports/world selection;
warm clears only its final facts memo and recomputes with metadata/hash/aerial
caches warm. The optimized lidar still decodes fresh blocks on the warm run.

```sh
AI_WORLDBUILDER_RUN_METRICS_FILE=/tmp/ai-worldbuilder-wave-546-547.jsonl python3 scripts/benchmark_lidar_readiness.py --world southampton-build --cell 50,-8 --baseline
AI_WORLDBUILDER_RUN_METRICS_FILE=/tmp/ai-worldbuilder-wave-546-547.jsonl python3 scripts/benchmark_lidar_readiness.py --world southampton-build --cell 50,-8
```

| Full facts | Cold wall / CPU s | Warm wall / CPU s |
| --- | ---: | ---: |
| Full-tile baseline | 3.370 / 2.828 | 0.263 / 0.212 |
| Windowed readiness | 0.826 / 0.634 | 0.239 / 0.188 |

All four result dictionaries match exactly, including revision
`893d62d953c98463e7f7fc493a2e4378ce5d6fdae2fa95ce10c3ea09a207f040`,
map/aerial coverage 1, 16,384 covered columns and no missing lidar. Both optimized
temperatures read 2 windows / 8 blocks / 131,072 decoded pixels / 288,222 encoded
bytes; largest decoded block 16,384 pixels. Named <=3s cold / <=1s warm passes
for this single isolated pair. Integrated early-next <=2s requires the combined
main measurement; these facts timings alone do not establish it.

Logs: `/tmp/547-named-baseline.log`, `/tmp/547-named-optimized.log`.
A rejected GDAL CLI window experiment produced an actual DSM disagreement and
was removed before this comparison. GDAL 3.13.3 is only an optional synthetic
test fixture writer; it is not a production window-reader dependency.

## Synthetic growth and differential gates

Run `python3 scripts/benchmark_lidar_readiness.py` for temporary geolocated
256×256 float32 LZW rasters. Source counts below are per product (DTM and DSM).
Fixture creation and metadata discovery precede timing, so synthetic cold means
cold raster decoding with metadata discovered. Every warm query still decodes
its blocks; no stale raster memo is measured.

| Cells | Sources | Cold / warm wall s | Windows | Blocks | Decoded pixels |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 4 | 34 | 0.085 / 0.095 | 8 | 24 | 393,216 |
| 4 | 68 | 0.059 / 0.042 | 8 | 24 | 393,216 |
| 4 | 170 | 0.094 / 0.066 | 8 | 24 | 393,216 |
| 8 | 68 | 0.167 / 0.205 | 16 | 48 | 786,432 |
| 20 | 170 | 0.369 / 0.400 | 40 | 120 | 1,966,080 |

These growth timings overlapped focused unit tests and are illustrative;
operation counts provide the deterministic scaling gate. Tests require two
shared coordinate floors and two small windows for a fixed query at 0/10/40
distant rasters, and exactly proportional block decodes as cell counts grow.
Differential tests cover fractional frame offsets, negative heights, partial
coverage, overlapping tile precedence, edge halos, no-data/infinities, byte
orders, padded tiles, raw/LZW/deflate compression and predictors 1/2/3. Predictor
fixture generation is optional when `gdal_translate` is absent; endian/tiled raw
fixtures and compressed strip tests always run. Readiness tests compare complete
facts and exact missing rows, reject no-data, refresh preserved-mtime identities,
and reject changed/missing/unreadable/corrupt inputs. No CI wall-time assertion.

Logs: `/tmp/547-growth.log`, `/tmp/547-focused-final.log`.
