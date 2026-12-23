# Feature build algorithm and history notes

Background moved out of the rules reading path. Rules live in [feature-builds.md](../rules/feature-builds.md) and its topic files.

## Surface fit flank correction

  Feature surface fitting also regularises an extreme asymmetric flank on a small gable
  touching a perpendicular gable with at least four times its columns. The steep flank must exceed
  both 1.5 times the larger gable's maximum pitch and twice its own gentle flank. Only that flank
  is capped to the larger roof's pitch; the ridge and gentle flank stay, and dry run reports the
  correction. Isolated steep roofs and house roofs keep their existing fit.

## Zone pipeline

  Pipeline: 1-block-stair squaring (close then open, no fixed halo) → 5×5
  median DSM → snap to `levels` (or `"auto"` plateaus) → mode-filter →
  bucket on the building's rotated grid so zone edges are straight runs.

## Roof lint gap metric

The column count is the fitter's `feature_roof_fit.grooves` metric: roof columns containing a slot
one or two half-block cells wide, lower than both sides along a row or column. It uses the highest
block per column in the built features' roof families, including accepted volumes, zone/material-region
overrides and any details in those same materials. The quarter count reproduces the roof-gap harness:
each low half-block-grid position is counted for each affected axis, including both positions of a
two-quarter slot. Several occurrences can belong to one column. Both counts use the fitter's shared
detector. They are geometric slot counts, not proof of a sealed roof. Shape checks use
all planned stairs and their same-height neighbours; they report the stair's facing and expected shape.
There is no separate fitted-surface facing or isolated-interior-step detector in roof lint.

## Aerial palette

  **Palette**: `config/roof-materials.json` families that carry an `aerial` colour (three 0..255 ints: how a
  roof of that kind reads from the air, separate from the block's own `colour`) are the candidates: deepslate
  tile, cobbled deepslate, polished blackstone (dark and slate roofs), stone, andesite, tuff brick, brick, mud
  brick, dark oak, spruce, weathered cut copper, stone brick. A pitched roof only takes a full/slab/stairs triad.
  Stair, slab and block variants stay in `roof_material.family_variants`. Added families: `cobbled_deepslate`,
  `blackstone`, `polished_blackstone_brick`. Only `cobbled_deepslate` has an `aerial` colour; `blackstone` and
  `polished_blackstone_brick` are catalogue-only (nameable in a spec, never picked from colour). All three carry
  `membrane_match: false`, so `roof_aerial.nearest_roof_material` (flat-roof membrane, `roofs[label].material`
  from `roof_aerial derive`) ignores them and answers as before. Colour picks a *family*, it is not proof: aerial date, sun and haze
  shift it, the `aerial` values are calibrated by eye (deepslate_tile from the Papa John's slate, rgb about
  (98,96,130)), and the pick rests on one aerial source.

## Aerial cast and calibration

  **Cast, calibration and hue check**: the aerial reads hazy with a blue cast (B 20..50 above R over a clay roof),
  so distance alone ranked a slate or clay roof 10th to 24th. Three changes, all in `lib/builds/roof_colour_evidence.py`:
  (1) *Cast gain*: `config/roof-materials.json` `aerial_cast` is an optional `{aerial file: {gain: [r, g, b], basis}}`
  table (empty now: no neutral reference surface has been measured on any mosaic). When a sampled column's aerial file
  has an entry, the gain is applied per column before the median, ranking and hue check; the block records `rgb_raw`
  and `cast_gain` and the caveat says so. `roof_colour_evidence.fit_cast_gain(measured, expected)` makes an entry from a
  reference of known colour (gains outside 0.7..1.4 are refused as a wrong reference). `aerial_sampled` values are
  measured with no gain, so add a gain only together with a fresh calibration on that aerial.
  (2) *Calibration*: a family may carry `aerial_sampled` (rgb) and `aerial_sampled_from` (which roofs, their rgb, which
  aerial file); `basis` `sampled` outranks `aerial`, then `block`. Only roofs whose material is certain count: a street
  frame names the roof material, not the wall. Today `deepslate_brick` (127,119,147; 8 roofs, 3 independent) and
  `mud_brick` (153,138,155; 5 roofs, wide spread) are calibrated, both on one mosaic. `cinnabar_brick` has no
  certain-material roof (no street frame shows a red tile roof), so it stays on its block colour (`basis block`, rank
  20+) rather than a guess. The row-read palette (`aerial`, cast-corrected) is not touched.

## Adding a row read step

- Adding another per-building field (fascia colour, roof material from the aerial): write a step
  `step(ctx, record)` and append it to `row_read.STEPS`. `ctx.ask(key, png, prompt)` is the cached designer
  ask (cost recorded on the record); the step adds `record['fields'][name]` and label-keyed spec keys to
  `record['patch']` (a dict value merges over the generated one for that label). The generator needs no change.
