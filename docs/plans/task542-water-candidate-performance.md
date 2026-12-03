# Named-cell water candidates — task 542

Candidate discovery retains whole-polygon N8 connectivity as inclusive scanline
spans. An interval sweep unions overlapping polygons while retaining the last
polygon's ref on shared columns, matching the former column map. Connected spans
provide whole-body size, ordering, bbox and refs. Only the named cell plus
`CLIP_REACH` is expanded into columns for candidate outlines and bank coverage.
Connections outside that extent still join local pieces; holes, separate islands,
diagonal contacts, global size thresholds and per-cell IDs retain their previous
meaning. Candidate dictionaries are compared directly with the former whole-column
path in synthetic differential tests.

Feature coverage indexes live journal plan metadata by the registry's cell size.
Membership queries decode only potentially overlapping plans and reuse each loaded
plan within that candidate audit. Eligibility and latest-live `recorded(plan)`
semantics remain unchanged, including undo/reapply and unfinished later entries.
A new index is built for each audit, so journal mutations need no cache invalidation.

## Reproduction and measurements

Run without selecting a world or connecting to Minecraft:

```sh
python3 scripts/benchmark_water_candidates.py --side 8000 --repeat 3 --reference-side 256
python3 scripts/run_tests.py --only test_water_candidates --only test_feature_coverage
```

Measured 2026-12-03, macOS 26.6.2 arm64, Python 3.14.7. These are fresh evidence
adapters through the real named `ReadinessPolicy.check`, with a disposable empty
journal, one synthetic square water polygon and fixed complete source facts.

| Water columns | Row spans | Expanded outline columns | Median wall s | Median CPU s |
| ---: | ---: | ---: | ---: | ---: |
| 262,144 (512 squared) | 512 | 20,736 | 0.0422 | 0.0419 |
| 64,000,000 (8,000 squared) | 8,000 | 20,736 | 0.0690 | 0.0686 |

Both reports retain the expected unready result: validation, an unaccounted
feature plan and the missing ghost baseline. A separate 65,536-column control
compares complete old/new candidate dictionaries: equal, with wall times 0.268 s
for the original materialization and 0.0365 s for the compact path. The
64-million-column case deliberately does not run the original memory-heavy path.
The operation-count test asserts exactly 8,000 generated row spans and a packaged
outline of `(cell_size + 2 * CLIP_REACH) squared` columns. The coverage index test
uses 10,000 unrelated plan entries and asserts a single relevant plan decode.

## Limits

This isolates candidate scaling. It excludes map loading, source hashing,
aerial/lidar work and CLI startup; it does **not** establish the real-world named
check targets of <=5 s typical / <=10 s large. No production-world benchmark or
model interpretation was run. Other desktop applications and workers were active,
so these timings are local observations rather than a quiet-host acceptance run.

Work and memory still scale with global polygon row spans, ring edges and ref
overlap events. Very tall or highly detailed polygons can therefore remain costly.
The coverage index scans journal metadata once per audit and still decodes a
whole relevant recorded plan on first membership query. It avoids decoding
unrelated plan geometry; it is not a persistent readiness or component cache.
The existing column-based water helper remains available for other callers.
