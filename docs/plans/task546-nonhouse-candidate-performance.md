# Non-house candidate coverage — task 546

Touching non-house expansion checks tags and bounding-box contact before reading
whole footprint geometry or journal plans. Source order and repeated passes keep
transitive contacts and duplicate-ref selection unchanged. Each accepted member
retains its own home cell; packaging still groups only same-tag, same-home
members and filters the result to the queried cell.

Connected whole polygons use the existing even-odd scanline spans for area and
majority-cell counts, including holes, negative coordinates and tie order.
`FeatureCoverage.count_spans` selects potentially overlapping plan names from the
existing cell metadata index, decodes each plan once within the audit, and counts
the union of recorded columns within those spans. Latest live geometry still
comes from `recorded(plan)`, including a later unfinished or non-feature entry.
Coverage is constructed afresh for each audit; no persistent cache was added.

## Differential and operation checks

```sh
AI_WORLDBUILDER_RUN_METRICS_FILE=/tmp/ai-worldbuilder-wave-546-547.jsonl \
python3 scripts/run_tests.py --only test_nonhouse_candidates --only test_cell_features --only test_feature_coverage
```

The test oracle retains the former eager expansion. Complete `LocalEvidence`
candidate dictionaries match across five cells, spanning shops and a university
outline, transitive neighbours in reversed source order, a landmark with registered
picture metadata, water/bank-only clips, a deliberate dismissal, landed feature
plans, reapply and undo. Existing water, edge-feature, plan-ref and plan-id suites
also passed. Span counts independently match whole-column area and home decisions
for holes, sloping fractional rings and negative coordinates.

Disconnected map/history growth from 10 to 200 polygons and 100 to 2,000 unrelated
plans (with polygon height growing twentyfold) retains exactly one touching whole
geometry query, one relevant plan decode and 760 seed columns iterated. A connected
polygon widened from 1,000 to 100,000 blocks retains 20 row spans, zero individual
coverage membership calls and zero unrelated plan decodes. Whole area grows from
20,000 to 2,000,000 columns without expanding those columns.

## Synthetic footprint timings

Measured 2026-12-03, three fresh coverage adapters per case. One 20-by-20 seed
straddles the cell boundary, one touching neighbour lies outside it, and each
unrelated retail rectangle has 10,000 columns and one overlapping plan-metadata
entry. The plans return empty recorded geometry so the test isolates traversal
and decode selection rather than blob parsing. Both paths use the actual
`footprint_progress` packaging and produce equal complete result dictionaries.
Raw observations: `/tmp/546-synthetic.json`.

| Unrelated polygons / plans | Former median wall / CPU s | Bounded median wall / CPU s | Former / bounded decodes |
| ---: | ---: | ---: | ---: |
| 20 | 0.18461 / 0.18283 | 0.000673 / 0.000673 | 20 / 0 |
| 200 | 1.79743 / 1.78587 | 0.001657 / 0.001657 | 200 / 0 |

## Limits and end-to-end measurement

Map and journal metadata are still scanned once per audit. Tag/bbox contact work
can grow with the number of connected buildings; polygon work scales with row
spans and crossed cell intervals. A relevant recorded plan is still decoded in
full, and intersection work visits its recorded columns. Initial in-cell seed
judgements and `_big_home` retain their existing behavior. No source loading,
aerial/lidar facts, CLI startup or production block access appears in these
synthetic timings.

The preceding Southampton named check on main `6d58f43` took 11.200 s wall /
9.284 s CPU during other activity; its profile attributed 4.793 s inclusive to
this eager expansion. A quiet integrated named check after both #546 and #547
finish belongs to the wave coordinator. These isolated measurements do not
establish the <=5 s typical / <=10 s large end-to-end targets. No production
registry, evidence or block mutation was performed.
