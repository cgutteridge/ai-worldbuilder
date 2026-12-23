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

## Adding a row read step

- Adding another per-building field (fascia colour, roof material from the aerial): write a step
  `step(ctx, record)` and append it to `row_read.STEPS`. `ctx.ask(key, png, prompt)` is the cached designer
  ask (cost recorded on the record); the step adds `record['fields'][name]` and label-keyed spec keys to
  `record['patch']` (a dict value merges over the generated one for that label). The generator needs no change.
