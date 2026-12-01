# Roof-read slicing: diagnosis and resolution

Task #502, 2026-12-01. The initial partial delivery below was resumed after the
owner challenged leaving the original cases unresolved. See the resolution section
for current results. Initial baseline tool commit:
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

## Initial cached real-world dry runs: unresolved at the partial delivery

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
That initial handoff is superseded by the resumed diagnosis below.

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

## Resumed diagnosis: the original cases

Resume baseline: `9718ce1` (tracker-only resume commit: `88c36a3`). The deterministic
original-input loop failed with 7 kindergarten regions and 8 hall regions. Reducing
it to the height profile alone reproduced eight measurement volumes per building,
excluding image decisions and proposal formatting as the source. Masking samples
to the footprint did not fix it (12/9 volumes).

The cached numerical profiles have a long roof spine with projecting wings and
several intersecting ridges. They are not one rectangular gable, which explains why
forcing a single clean surface fit failed. The damaging operation was assigning
each full-width strip its own eave. Those levels (30/31/32 m for the kindergarten
and 20/23/24/25 m for the hall) then cap the preceding strip's ridge rise at the next
plateau. A continuous-region numerical experiment isolated that effect.

The reader now retains all measurements and labels but records which belong to one
continuous roof for zoning. It compares extrapolated roof heights at boundaries,
using a one-sided continuation where the other window samples yard. Known fitted
flat/mono roofs and image/row-supported flat/mono choices stay separate; rough
canopy does not establish continuity.

A regression exposed another trap: segmentation can absorb a blurred real wall
inside a measurement volume. A second detector checks short steep runs, fitting
roofs outside the blur and requiring a coherent same-direction jump on at least
70% of shared mass columns. Confirmed wall positions split zoning even inside a
volume and replace nearby strip boundaries instead of creating thin third regions.
The read JSON carries `roof_region` per volume and `roof_steps`; the generated
feature spec uses existing region polygons, with no new spec key.

### Original cached inputs: fixed zoning

| Building | Measurement volumes before → after | Regions before → after | Flat columns before → after | Positive ridge-rise columns before → after |
| --- | ---: | ---: | ---: | ---: |
| Kindergarten, way 175427579 | 8 → 8 | 7 → 1 | 452 → 0 | 161 → 535 |
| Brick hall, way 176492029 | 8 → 8 | 8 → 1 | 200 → 8 | 248 → 454 |

There are 685/587 readable native roof columns. Flat means the actual
`zone_ridge_half_steps(..., flat_out=...)` result; positive-rise counts need not
sum with flat counts because pitched toes can have zero rise. The final region
uses a common eave of 31/24 m. Its intersecting ridges still fail a single clean
surface fit, so the existing fitter correctly retains raw float DSM. These
complex roofs have not been forced into one invented straight ridge.

Production CLI runs with cached footprint/lidar/aerial and normal class defaults
also produce one region each, retaining all eight measurement records:

```sh
python3 scripts/roof_read.py --world southampton-build --way 175427579 --out /tmp/502-kindergarten-final
python3 scripts/roof_read.py --world southampton-build --way 176492029 --out /tmp/502-hall-final
```

Neither uses `--ask` or applies a proposal. Logs: `/tmp/502-kindergarten-final.log`,
`/tmp/502-hall-final.log`. The numerical comparison uses `assign_roof_zones`,
`fit_clean_heights`, `ridge_clip_levels` and `zone_ridge_half_steps` against cached
native DSM/DTM. Harness: `/tmp/502-zoning-probe.py`; baseline/final logs:
`/tmp/502-zoning-probe.log`, `/tmp/502-zoning-final.log`. Fast captured-input loop:
`python3 /tmp/502-original-repro.py --tool-root <checkout>`.

### Regression and scope checks

New synthetic three/four-wing cases failed with 7/6 regions before this change.
They now produce one region through the real zoning path, with each ridge higher
than both slopes. Tests preserve distinct gables across a wall step, including
0.5/1.5 m blur and a quarter-metre offset, and a flat front meeting a gable without
a wall step. Historical short-deck, yard, shop, canopy and CLI cases still pass.
Focused stems: `test_roof_read`, `test_feature_roof_zones`, `test_roof_surface`.

The original simple-gable fixtures retain one fitted ridge and two slopes. No
roof geometry, builder defaults, live world, world spec, journal or provider
changed. Existing #465/#462 plans do not call the reader, so their existing-spec
numerical paths are unchanged; new reader proposals get repaired zoning.
Independent own-model review approved `4a169246451576e8c890e2887d1912607d40b7cf`.
Ship-branch tip and full main checks passed; local merge:
`5a1b51dcf3d1fe5d0b6dd7c3c05e18b0b2dfacd0`. The original-input assertion also
passed on main. Task #502 is closed; no live rebuild or push was performed.
