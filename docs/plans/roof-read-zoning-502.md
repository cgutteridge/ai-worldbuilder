# Roof-read slicing: conservative improvement, original cases unresolved

Task #502, 2026-12-01. Baseline tool commit:
`84b256387a1a38bbb33aa4510396db45db5d4440`.
No model builder, live apply, world spec edit or terrain change was used.

## Cause and change

`classify_rows` compares the along-plot gradient of median local lidar rises with a
linear cross slope. A symmetric gable running along the plot has almost zero linear
cross slope: the two sides cancel. Small height variations along that ridge can
therefore win the classifier and create repeated `ridge_across` slices. Even when
each slice later fits as `gable_along`, proposal generation previously retained
every slice as its own fitting region. The fit could never reconsider the complete
ridge, and each slice could acquire its own eave and ridge height.

After row segmentation, the reader now tries the largest contiguous spans against
the existing flat/plane/gable surface fitter in both ridge directions. Only a gable
can join slices. In addition to the fitter's global limits, **each original slice**
must retain at least 70% of its points within 1 m and have retained RMS at most
0.4 m. This prevents trimming out a small genuine flat extension merely because
most of the combined roof fits a gable. Gaps and separately identified volumes
beyond the way remain boundaries. Existing mixed shop and hip fixtures also pass.

The change leaves local-ground height semantics intact. A separate cached-data
experiment replaced per-column DTM subtraction with one median ground datum for
shape measurement. This did not explain the real roofs: kindergarten volume count
rose from 8 to 9 and the hall stayed at 8; full-surface fits still failed. That
experiment was discarded. The regression fixtures nevertheless include gently
sloping ground beneath a roof whose absolute height has no longitudinal slope.

## Synthetic dry-run results

`simple_pitched_building` in `lib/builds/test_roof_read.py` supplies explicit
rectangles representative of the buildings' dimensions, not copies of their actual
vector footprints or lidar. Kindergarten is a rotated 40 by 20 m rectangle; hall
is 35 by 22 m. Each has one longitudinal gable, a 0.01 m/m ground slope and a
0.4 m sinusoidal lidar variation along the ridge. These fixtures reproduce false
transverse segmentation and run the proposal through actual roof-zone assignment
and surface fitting, without a world selection.

| Fixture | Volumes / regions before | After | Integer zone levels before → after | Surface fits before → after |
| --- | ---: | ---: | ---: | ---: |
| Kindergarten rectangle | 10 / 10 | 1 / 1 | 2 → 1 | 10 → 1 |
| Brick hall rectangle | 11 / 11 | 1 / 1 | 1 → 1 | 11 → 1 |

Both final surfaces have one longitudinal ridge and two opposite slopes, and their
cleaned absolute heights are constant along that ridge. Region count and integer
zone-level count are reported separately: separate regions can share one level.
Additional regressions preserve a short real flat deck (two regions) that a global
fit alone would trim away, and roofs across an empty yard (two volumes).

## Cached real-world dry runs: still unresolved

Read-only `roof_read.load` used the existing `southampton-build` vector-map/lidar/aerial
cache, with downloads disabled by the loader. The open save was identified as
`SouthamptonAI`. These are current cached reads, not the synthetic fixtures above.

| Cached building | Volumes before → after | Proposed regions before → after |
| --- | ---: | ---: |
| Kindergarten, way 175427579 | 8 → 8 | 7 → 7 |
| Brick hall, way 176492029 | 8 → 8 | 8 → 8 |

Neither whole roof meets the existing clean-surface limits, including after a
common-datum experiment and native-footprint inset checks. The kindergarten's
median cross profile has two peaks. This patch deliberately does not force these
inputs into one gable. **The two original cached cases remain unsolved; #502 must
not be closed as having repaired those cases.** Further evidence reconciliation
or a richer segmentation model is needed before proposing their replacement specs.

## Checks and downstream impact

Focused checks: `python3 scripts/run_tests.py --only test_roof_read --only
test_feature_roof_zones --only test_roof_surface`. Normal commit hooks run the full
suite under its bounded shared flock. Logs: `/tmp/task502-focused.log` and
`/tmp/task502-commit.log`. Numerical comparison: `/tmp/task502-comparison.log`.

To repeat synthetic comparisons, run each reader's `read(ev, None,
defaults=test_roof_read.DEFAULTS)` followed by `proposal(..., mass_cells=cells)`
using `test_roof_read.simple_pitched_building(40, 20, turned=True)` and
`simple_pitched_building(35, 22)`. Load the baseline reader from `git show
84b2563:lib/builds/roof_read.py`; the fixtures are entirely synthetic. Cached
reads can be repeated with `python3 scripts/roof_read.py --world
southampton-build --way <id> --out /tmp/task502-read-<id>` (no `--ask`).

No `roof_geometry`, `pitched_roof_states`, feature/house build interfaces, roof
defaults or existing world specs changed. Existing #465 West/Kiddle and #462
feature/house plans do not call `roof_read`; their numerical paths are unchanged
by this patch. Historical #465 counts were not remeasured, and concurrent #462
changes must not be attributed to this upstream proposal change. New proposals
can change geometry through their region count, as demonstrated above.
