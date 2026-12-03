# Registry scaling investigation — task 539

Measured 2026-12-03 against tool commit `22f508375efdbdba66fd6b5fc5a4ad154ef0a107`.
No production behavior or world blocks changed. Registry CLIs retain their normal
step logs. Southampton had 389 registered cells, 277 features, 2,786 journal lines
and one unfinished entry. The original report described 388 cells / 2,764 lines;
these are different snapshots. Journal SHA-256 at measurement start:
`a83269d9530177f4df86bf4d634f46e3a060ed7d6ca846fb243aa2206405823c`.

## Findings

Disk usage and runtime have different causes. Snag screenshots dominate storage.
`next` eagerly computes readiness for every registered cell before choosing one;
named `check` additionally constructs expensive feature candidates. Summary
`status` only folds journal views and remains fast. Do not delete evidence or
compact the journal as a first performance fix.

### Storage

Sizes are logical file bytes, in MiB (1,048,576 bytes), excluding Git history,
world saves, downloads, reference imagery and verification output.

| Southampton component | Files | MiB | Growth driver |
| --- | ---: | ---: | --- |
| Open snag images, `issues/img` | 75 | 256.56 | Screenshots per snag, not cells or applies |
| Closed snag images, `issues/img-closed` | 42 | 93.11 | Retained review history |
| Plan/prior blobs | 1,619 | 40.09 | Distinct content-addressed plans and pre-apply states |
| Journal | 1 | 21.39 | Appends, including verbose build metadata |
| Open + closed issue JSON | 2 | 0.55 | Snags and fix history |
| Evidence records | 106 | 0.033 | Evidence registrations; referenced media live elsewhere |
| Decisions | 27 | 0.064 | Recorded decisions |
| **Total** | | **411.79** | |

Images are 84.9% of registry bytes. Open-image median is 2.59 MiB; closed-image
median 1.83 MiB. Merely moving an image from open to closed does not reclaim space.
There is only one blob with no direct journal `blob`/`prior` reference (40 KiB);
that is an inventory finding, not proof that deletion is safe. Bulk blob pruning
would recover little and must preserve undo/recovery history.

The 832 build-begin lines occupy 20.69 MiB, averaging 25.47 KiB each. Serialized
metadata is chiefly `barriers`, then `unplaced`, `rooting` and `unresolved`.
These field estimates use ordinary JSON encoding and are not additive exact
on-disk byte totals. There are 1,037 plan references and 776 prior references;
content deduplication means these are not 1,813 distinct blob files. Gross current
ratios are 56.3 KiB of journal + 105.5 KiB of blobs per registered cell. Screenshot
rate cannot be inferred from cell count without assuming a snag/reporting rate.

### Command profiles

| Command / scope | Wall s | CPU s | Result |
| --- | ---: | ---: | --- |
| Southampton summary `status`, cProfile | 1.31 | 1.22 | 389 cells / 277 features |
| Southampton `check --cell 50,-8`, cProfile | 53.63 | 50.42 | Unready, exit 1 |
| Same check, normal CLI | 41.13 | — | Same blockers, exit 1 |
| Southampton `next`, bounded cProfile | 276.78 | 270.90 | Interrupted deliberately; 83 checks started, 82 finished |
| Southampton `next --cell 48,-44`, normal CLI | 5.48 | — | `needs-prep 48,-44`, exit 0 |
| Sheffield `next`, cProfile | 2.73 | 2.63 | Seven cells / 14 journal lines; unready |
| Shanklin / Ventnor `next`, cProfile | 0.34 / 0.28 | 0.27 / 0.26 | Empty journals; idle |

The complete global Southampton `next` was **not timed to completion**. Its
bounded profile is sufficient to identify the dominant work, not to establish
full-command latency or its eventual selected cell. The named-cell command is
a useful way to inspect a known cell without scanning the entire registry.

### Causes and falsification

1. **Eager readiness is confirmed.** `registry_next.next_task` builds `reports`
   over every view before applying holds/exclusions and selecting a cell. A probe
   with all cells requiring prep made 389 policy calls; the same function scoped
   to one cell made one. The journal/view work for the 389-call probe took only
   0.34 s. Preserve ordering, holds, exclusions and blocked/complete reporting
   when changing selection.
2. **Candidate discovery is a separate named-check cost.** A real
   `check --cell 50,-8` spent 45.10 s of its 53.63 s profile in
   `LocalEvidence.candidates`; `missing_water_bodies` accounted for 37.25 s,
   including 29.65 s in `water_body_components`. Whole mapped water polygons are
   rasterized and packaged before cell clipping. The candidate path also scans
   all landed feature plans for coverage. A cell touching a large water polygon
   therefore pays for far more than its own 16,384 columns. Cross-cell identity,
   bank-only candidates, connectivity and provenance prevent a blind early clip.
   Disabling only candidate inspection for the same cell took 5.84 s unprofiled,
   with identical blockers and the same unready/incomplete verdict. This was a
   diagnostic comparison, not a change to the build gate.
3. **Repeated aerial work dominates global `next`.** Of the bounded 276.78 s,
   266.31 s was `coverage_counts`; 138.30 s was mosaic pixel conversion and
   116.57 s was `load_rgb` (inclusive times overlap; do not add them). There were
   2,584 RGB loads and 39.67 million per-column coordinate conversions. The
   implementation decodes a mosaic before checking pixel overlap, then converts
   the same cell columns again for every mosaic. Southampton has 34 mosaics,
   about 143 MiB decoded RGB in total. Evidence file hashing cost 0.412 s,
   lidar facts 4.86 s, planning revisions 0.051 s and journal sync 0.323 s.
   A diagnostic context using the existing `aerial_coverage.rgb_cache()` cut
   16-cell runtime from 41.04 to 19.93 s and returned the identical complete
   task result. It did not remove repeated coordinate conversion or header I/O;
   cache reuse alone is not the whole fix.
4. **Journal replay / planning revision are not the leading explanation.** Raw
   parsing of all 22.43 MB took 0.295 s. `planning_revision` hashes journal
   geometry references/notes, not decoded block geometry, and caches each scope
   in the registry instance. Summary `status` took 1.31 s profiled end to end;
   about 0.60 s was step-log disk-size accounting. Check its cost again at much
   larger file counts before optimizing logging.

`site_recover.recover` opens the write-capable registry, locates unfinished work,
then may flush/read live blocks, reconstruct ownership and readback/rollback.
It does not call this named-cell readiness policy on the shown entry path.
No recovery/apply was run: Southampton has genuine unfinished work.
The separate [task 544 fixture investigation](recovery-profile-investigation.md)
adds safe recovery profiles and opt-in wall/CPU stage timing; the historical
slowdown remains unreproduced. The historical
multi-minute recover report is **not reproduced or explained** by the `next`
profile and should not be attributed to aerial checks without its own trace.

## Scaling and budgets

Fresh-registry, unprofiled calls through the real `next_task` and readiness
policy, restricted to prefixes of the actual Southampton views (same 34 mosaics):

| Cells checked | Normal s | RGB cache s | Image opens: normal / cached |
| ---: | ---: | ---: | ---: |
| 1 | 5.36 | 5.12 | 76 / 76 |
| 4 | 12.36 | 8.03 | 280 / 178 |
| 16 | 41.04 | 19.93 | 1,075 / 586 |

Image opens include mosaic header reads and lidar opens, not just RGB decodes.
Full selected-task dictionaries matched with/without the cache at every size.
These prefix runs include cold evidence setup, but exclude CLI startup/logging.
Shanklin and Ventnor are empty; Sheffield is too small and lacks the same source
coverage. They are sanity points, not a reliable scaling curve.

A separate disposable fixture kept the 389-cell geometry/history intact and
padded only valid inert review notes at the current average bytes/line. Three
fresh replay/view runs gave medians **0.263 / 0.323 / 0.608 s** for
**2,786 / 5,572 / 13,930 lines** and **22.43 / 44.76 / 111.77 MB**.
This isolates history/byte growth; it does not model 5x new geometry, applies or
ownership reconstruction. No live journal or blob was altered.

**Projections, not full-world measurements:** the normal 4-to-16-cell slope is
2.39 s/cell after cold setup. At fixed source/mosaic count it suggests roughly
15–16 minutes now, 31 minutes at 778 cells (2x), and 78 minutes at 1,945 cells
(5x). The historical 13-minute report is consistent with this order of magnitude.
If geographic expansion also grows mosaics proportionally, the present
cell-by-mosaic work approaches quadratic growth: roughly **one hour at 2x**
and **six hours at 5x**, before cache/selection improvements. Coverage distribution,
image size, water area and journal shape can change these estimates substantially.
Do not project named-water checks just from cell count.

With the same snag/cell and apply/cell rates, registry storage projects to
**824 MiB at 2x** and **2.01 GiB at 5x**. If screenshot bytes stay fixed while
other registry content scales, those become **474 / 660 MiB**. These are scenarios,
not measured per-new-cell marginal costs; history grows on every reapply too.

Proposed initial budgets: normal summary status <=2 s; early-result `next` <=2 s
after both selection and evidence fixes; named check <=5 s typical / <=10 s for
the large-water fixture; new screenshots typically <=1 MiB; audit at >1 GiB
registry or >0.5 MiB/cell journal+blobs. Treat these as acceptance targets to
validate on a quiet machine, not achieved performance. Gate CI mainly with
operation counts and output equivalence, with a separate reproducible wall-time
benchmark and explicit image-cache memory bound.

`next` currently has no `--wait`. Use a tool session/background log and bounded
30–60-second polls. A caller waiting for today's full global audit should allow
about 30 minutes with genuine stage progress, rather than interpreting silence
as a hang. Do not merely extend the 15-minute no-progress rule. Emit flushed,
optional stderr lines such as `readiness cells_done=82/389 cell=... phase=aerial
elapsed_s=277`, plus starts/ends for long candidate stages, throttled around
5 seconds. Completed-cell/phase work must advance; an unchanged heartbeat alone
is not observable progress. Keep stdout machine-readable and bound total wait.

## Follow-up work

All are non-builder tasks; estimates are engineering effort, not promises:

| Task | Work | Rough effort |
| --- | --- | --- |
| #540, high | Lazy ordered selection; real progress; counting/differential regressions | 0.5–1 day |
| #541, high | Spatial aerial filtering, shared transforms, bounded cache and equivalence tests | 1–2 days |
| #542, medium | Avoid whole-water materialization; preserve bank/cross-cell candidates | 1–2 days |
| #543, low | Read-only storage audit, image/metadata budgets, retention proposal | 0.5–1 day |
| #544, medium | Safe recovery-path reproduction and separate CPU/live-I/O profile | 0.5 day |

Start with #540: selection alone can reduce an early-result scan from 389
readiness checks to one. Its cold cost is still about five seconds in the measured
named cell, so #541 remains justified. Keep append-only journal, recovery, undo,
content validation and issue-image links intact. Do not add a persistent readiness
cache until invalidation correctness and the cheaper changes have been measured.

## Measurement limits and reproduction

No production fix was attempted. Temporary diagnostic harnesses and complete
profiles/logs are under `/tmp/task539-registry/`; they are local investigation
artifacts, not durable fixtures. cProfile adds overhead, so profile wall times
are not interchangeable with normal command latency. Record CPU alongside wall
time. Minecraft and desktop applications were active; the task's requested
idle-machine condition was not met. Only the serial registry profiling workload
ran; brief inventory/probe commands are noted separately. Repeat final latency
acceptance on a quiet machine.

For a standard full profile (normal exit is needed to save cProfile output):

```sh
python3 -m cProfile -o /tmp/539-next.prof scripts/cell_registry.py --world southampton-build next
python3 -m cProfile -o /tmp/539-check.prof scripts/cell_registry.py --world southampton-build check --cell 50,-8
python3 -m cProfile -o /tmp/539-status.prof scripts/cell_registry.py --world southampton-build status
```

Named checks can correctly exit 1 for unready cells; that is a result, not a
profiler failure. A separate bounded wrapper used `setitimer`, a custom
`BaseException`, and `Profile.dump_stats` in `finally` to retain partial profiles
when a time budget expired. A five-second `next` run exited 124 after 5.35 s /
4.96 CPU s, still inside the first readiness check. Counts and timing for
truncated profiles are lower bounds, never full-command measurements.
