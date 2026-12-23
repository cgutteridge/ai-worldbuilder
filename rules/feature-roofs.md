# Feature roofs

Spec keys, lint and colour evidence for feature roofs. Topic file of [feature-builds.md](feature-builds.md); read that core file first.

## `roofs` key

- `roofs` — `{label: {kind: flat|pitched, material: <slab mat>,
  edge?: {block, where: outer|all}, flat_tol_m?: <m>, stairs?: "slope"|"fit", frame?: "plot",
  finish?: "carpet"|"<dye>_carpet", zone_materials?: {<level_m_AOD>: <mat>},
  material_regions?: [{level: <m_AOD>, polygon: [[x,z], ...]}]}}`.
  Absent `edge` = no roof
  edging (default). When set, `block` is the parapet/coping mat;
  `where: outer` skips zone steps, `where: all` edges every step.
  Zoned flat decks resolve slab-family material names to their full-block form
  (for example deepslate_tile becomes deepslate_tiles); unzoned flat roofs
  retain slabs. Dry run lists unknown planned IDs with counts and the vendored
  Minecraft 26.2 client-blockstate list used to check them.
  Flat-roof overhang fringe only when `edge` is set (pitched overhang
  unchanged). Optional `zone_materials` overrides `material` per lidar
  plateau (same level keys as `zones`). A pitched roof with `zones` may also
  declare `material_regions` from photo/aerial evidence when a lidar zone cuts
  across a roof. Each row assigns its polygon's roof columns to a declared
  plateau's material, resolved through `zone_materials` and then the default
  `material`. This applies to stairs, slabs and full blocks alike; roof geometry
  and snapped evidence zones are unchanged. `level` is a finite number from
  `zones[label].levels` (for `auto`, an observed plateau). It need not have any
  columns snapped to it when explicitly declared. `polygon` has at least three
  distinct finite `[x,z]` vertices in MC coordinates; the existing even-odd
  rasterizer tests block centres and clips membership to the prepared footprint.
  Regions with no roof columns, unknown levels or overlapping assigned columns
  are rejected. Unassigned columns retain the legacy zone-based material; no
  geometry heuristic guesses roof ownership. Keep adjacent lower decks out of
  the main roof's polygon. Flat roofs do not accept `material_regions`.
  Dry run prints each material region's label, plateau and assigned column count,
  then each zone's mean
  aerial colour and a suggested block from the site_kit colour table
  (suggestion only — not a gate).
  Material choice uses one slope rule (`lib/builds/roof_material.py`,
  catalogue `config/roof-materials.json`). Flat(ish) means rise/run up to
  1 in 2 (`<= 0.5`): any catalogue full block or slab. Pitched means steeper
  than that: the material must be a triad (full block, slab and stairs).
  `kind: flat` is flatish and `kind: pitched` is pitched. The rule gates
  materials only; lidar flattening stays its own detection step. A pitched
  material with no triad keeps the full-block fallback, and the dry run lists
  a warning without rewriting the spec. Names outside the catalogue, including
  wall and floor materials, keep their historical full/slab/stairs names.
  Pick the roof by **type** from what the aerial shows (colour and pattern),
  then write the recommended family into the spec: `roof_type_blocks(<type>)` in
  `lib/builds/roof_material.py` returns the triad (flatish types return the full
  block and slab) and one to three alternates, from the catalogue's `types`
  section. Types are generic, never tied to a place:
  `red_clay_tile` (cinnabar_brick, chosen by look; alt cut_copper, brick, mud_brick), `grey_slate`
  (deepslate_brick, chosen by look; alt deepslate_tile, tuff_brick,
  polished_deepslate), `grey_tile` (stone_brick; alt andesite,
  tuff), `brown_tile` (mud_brick; alt spruce, dark_oak), `weathered_copper`
  (weathered_cut_copper; alt oxidized_cut_copper, cut_copper) and `flat_deck`
  (smooth_stone; alt light_gray_concrete, gray_concrete). Thatch has no vanilla
  triad, so it is not a type; use a flatish block or a near triad and say so.
  The aerial is hazier and lighter than the vanilla textures, so judge pale
  grey against `grey_tile` and dark blue-grey against `grey_slate`.

- optional `roof_parts` and `roof_rules` — the designer's roof-parts table and the roof-rule version it
  was checked against (`lib/builds/roof_parts.py`, checklist in `rules/building-review.md`). Informational: the dry run
  prints the table summary and warns on a missing table, unexpressible parts (`gap`), lidar-only parts and stale specs.

## Zones, fitted surfaces, stairs and finish

- optional `zones` — per-label lidar roof plateaus **within one footprint**
  (one vector way, several roof heights). Use when a single `storeys`
  count cannot express that. Example:

  ```json
  "zones": {
    "main": {
      "from": "lidar",
      "levels": [41, 45, 46, 47, 48, 50],
      "bucket": 4,
      "axis_deg": "auto"
    }
  }
  ```

  Optional `zones[label].regions`: `[[[x, z], ...], ...]`, polygons in MC block
  coordinates (at least three distinct finite vertices each; a column is inside when
  its centre is, even-odd). The image says where a roof zone is (a hipped front, a flat
  rear extension) and lidar says how high: each region's level is the 20th percentile of
  the median DSM inside it, rounded to whole metres, so a ridge still rises from that
  eave and a flat plateau stays flat (`roofs[label].flat_tol_m` sets the rise below which
  a zone stays flat; default 1.5, lower it for a low hip). Columns outside every region
  keep their lidar zone. An empty polygon (no readable columns) or overlapping polygons
  refuse. `material_regions[].level` must name a declared or auto plateau. With `levels: auto` plus `regions`, auto plateaus no region-resolved zone uses are left out of the
  ridge clip (the rise is limited to the gap to the next used level) so they cannot flatten a ridge; `material_regions`
  may still name them.

  Optional `zones[label].surface: "fit"` (pitched roofs only): replace the noisy lidar heights of each roof
  zone with a fitted clean surface before the ridge logic, so noise, edge cells and canopy stop turning into
  stairs and slabs. Each zone is fitted by the simplest of three shapes that explains its heights (RMS up to
  0.4 m) without discarding more than 30% of its columns: `flat`, `plane` (one slope) or `gable` (two slopes
  at a ridge across or along the axis). Edge columns more than 1 m off the fit are trimmed from the fit but
  still take the fitted height. A zone is a `regions` polygon when regions are given (recommended: one region
  per roof volume), otherwise the columns of one zone level, which can cut one roof into strips. A zone no
  shape explains (a hip, a stepped roof) or with under 6 readable columns keeps its raw lidar heights and the
  dry run says so. Shallow, noisy gables (about 0.2 m/m) can come out `flat`. Off by default. Dry run prints
  one line per zone: `<label> region <i>: surface <shape>, rms <m> m, kept <n> of <m> columns`.

  Automatic flank correction in surface fitting: [algorithm notes](../docs/feature-build-algorithms.md#surface-fit-flank-correction).

  Optional `zones[label].sloped_ends` clips selected fitted regions to a hip-style end above a
  lower deck. It requires `regions`, `surface: "fit"` and explicit `roofs[label].stairs: "fit"`:

  ```json
  "sloped_ends": [
    {"regions": [1, 2], "edge": [[16, 20], [16, 32]], "level": 47, "pitch": 1}
  ]
  ```

  Region indices start at zero and must resolve to fitted slopes. `edge` gives two distinct finite
  `[x, z]` points in block coordinates defining the end's straight baseline. The cap rises by `pitch`
  metres per block of perpendicular distance from that line on either side, starting at `level`
  metres AOD. The lower of the original surface and cap wins; multiple caps take their minimum.
  Select only the roof volumes that end there. Away from the end, the original ridge is retained.
  The region's eave may lower to the cap's level so a lower deck can be reached. This changes
  geometry, not material membership. Empty, unfitted or flat selected regions refuse rather than
  silently ignoring the cap. Dry run reports each capped region. There is no automatic end cap.

  `roofs[label].flat_tol_m` with `surface: "fit"`: the default (1.5 m) stays and still applies after the fit.
  A fitted zone is already one clean shape, so a lower value is rarely needed (on a three-volume shop, 0.8 and
  the default differ by two columns of 105); lower it only for a fitted plane or gable that rises less than
  1.5 m, which otherwise builds flat.

  The default heightfield stair rule is `roofs[label].stairs: "slope"`; an explicit `"fit"`
  still selects the volume fit below. For pitched roofs with `zones[label]`, stairs stay on the rim
  (a side neighbour is outside the roof) or where a fitted surface slopes uphill in the stair's facing.
  Interior flat layers and steps into flat or unfitted volumes become level blocks (a full block, or a
  bottom-half slab on a half height). A fitted slope can continue across a region seam when both sides
  are fitted slopes. The slope threshold is the gradient magnitude, at least 0.15 m/m; a positive
  cardinal component is enough to face uphill, so gentle rotated slopes retain their stairs.
  Use `zones[label].surface: "fit"` to distinguish real slopes from raw lidar steps. Unfitted interior
  columns retain heightfield stairs apart from known flat layers and volume steps, and dry run warns
  when columns lack fitted surfaces. The surface fit remains opt-in. Unzoned rectangular hips use their
  designed slope; irregular outlines keep the heightfield fallback. Heights and walls stay unchanged;
  remaining stairs take their shape from the stairs that stay. Dry run prints
  `<label> roof stairs slope: kept <n> stair(s) (rim .., slope ..); <m> made level blocks
  (flat layer .., step between volumes .., no fitted slope ..)`.

  Optional `roofs[label].stairs: "fit"` (pitched roofs, with or without `zones[label]`): design the
  roof as a half-block-cell volume and fit blocks to it, the octant fit house roofs use (`roof_fit: "octant"`).
  Each block is matched to air, a full block, a bottom slab or a bottom stair (with the corner shape
  its stair neighbours give it) by the half-block cells it gets wrong, so stairs come only where the surface
  climbs across a block (a slope, or a layer's edge) and level blocks fill flat layers and one-block steps.
  The surface: a fitted plane or gable (`zones[label].surface: "fit"`) where there is one, in block units,
  not clipped to the next zone level and not flattened by `flat_tol_m` (lidar is a guide; where two sloped
  volumes meet, the column beside the other volume takes the higher surface, so a wing runs into the main
  roof); a flat layer at its built level; any other zoned column the built heightfield, interpolated within
  its roof volume so a step between volumes stays a step. Without zones the roof is a hip at 1 block per
  block: on the footprint's own rectangle when the rectangle follows the outline (as house roofs), else
  rising from every edge of the outline (an L, a rhombus); the outer overhang ring holds one layer at the
  eave, allowing a full block where the design fills it. Rules: no top slab is ever placed (it would sit over air); a stair faces only a way the surface
  rises across its block, never off the roof; an owned column's first layer is never air; a slot one or two
  quarters wide between stairs (a gap where they meet) is filled by re-picking or raising the blocks
  around it. Blocks under a column's top that the roof shows (through a stair's open half, or over a
  one-block step) are roof blocks; gable ends and taller steps stay wall. The fitted top replaces
  `zone_roof` before the walls are planned, so walls, clear height and carpets follow it; a carpet finish
  only lands on a full top block. A fit whose ridge would jog falls back to the default stairs with a
  dry-run line. Not with `frame: "plot"`. Not set by a hand spec unless it says so; `typology_spec` writes it for
  every generated pitched feature roof (existing builds and `house_build` roofs are unchanged). Dry run prints `<label> roof stairs fit: <surface>; top blocks: <n> stair(s), <m> bottom
  slab(s), <k> full; <c> of <t> half-block cells missed (<p>%)`.

  Optional `roofs[label].frame: "plot"` (pitched roofs without `zones[label]` only): build the hip in the
  plot's own frame, for a footprint drawn at an angle to the grid. The default hip raises each column by its
  Chebyshev distance from the outline and faces each stair at whichever neighbour is higher, so a diagonal
  face alternates east and north stairs (outer then inner corners) with wall showing through their open
  quarters. With `frame: "plot"` the footprint is fitted by a rectangle in its own frame (any angle; fill at
  least 0.75, 0.9 when square to the grid), grown by a one-block eave, and the roof is a hip on it: each column
  belongs to the face whose eave is nearest, and each face has one stair facing, the grid direction nearest
  its uphill side (an exact 45 degree face turns the same way round on every face, so the four faces still
  take four facings). Heights rise half a block per block along that facing (stair, slab, stair, slab).
  Blocks: on a whole-block height a column on the rim, or whose neighbour along its facing is higher, is a
  stair facing that way; anything else is the level block of its height (full block, or a bottom slab on a
  half-block height). The eave ring (columns outside the footprint) stays at the eave course, since no wall holds it up; an owned
  rim column on a half-block height drops half a block, so the rim is a stair. L and T footprints: one that fills
  its rectangle less than the threshold keeps the default hip; one that passes (a short arm, a ragged corner) is
  roofed as the hip of the whole rectangle with the notch held at the eave, and the footprint columns beside the
  notch show roof blocks down to it. For a real L or T roof, leave the key off or zone the roof.
  Wall fill that would show beside a lower roof column becomes the roof's full block. Stairs take their
  corner shape from same-height neighbours. A footprint that is not close to a rectangle keeps the default
  hip. Off by default (existing builds and `house_build` roofs are unchanged). Dry run prints
  `<label> roof frame plot: rectangle at <deg> degrees (fill ..); <n> stair(s), every face one facing`, or
  `<label> roof frame plot: footprint is not close to a rectangle; using the default hip`.

  Optional `roofs[label].finish`: a carpet finish on flat roofs only, so a flat roof shows a
  material different from the walls without gaining height. `"carpet"` takes each column's roof material's
  `carpet` colour from `config/roof-materials.json` (every family has one; grey tile `stone_brick` is
  `gray`); `"<dye>_carpet"` (one of the sixteen dyes) names the carpet outright. A material outside the
  catalogue needs the named form. On each carpeted column the old deck row becomes the wall's top course
  (`wall` material) and the carpet sits one row up. Which columns: every owned column of a flat roof (zoned
  or not); on a pitched roof, which needs `zones[label]`, only its flat columns: a zone the builder judges
  flat whose fitted surface (with `surface: "fit"`) is flat, at a full-block height (a slab-height deck keeps
  its slab). Never a sloped column; an unzoned pitched roof is refused. An `edge` block wins over the carpet
  on its column, and a flat roof's overhang fringe stays roof slab. An unzoned flat roof with a slab-family
  material is refused (its deck is a bottom slab, so a full top course would raise it half a block): zone
  the roof or use a full-block material such as a concrete; a spec dict that skips loading gets a dry-run
  refusal line and no carpet. Support check: after every later step, a carpet stays only on a full solid
  cube (the wall or floor material, a catalogue full roof block, concrete, terracotta, wool, planks, bricks,
  tiles or plain stone types); over anything else (air, glass, panes, fences, walls, trapdoors, signs,
  lanterns, doors, slabs, stairs, carpet) it is removed. Door clears stop under a carpeted deck row and its
  carpet. On a rule-built shopfront the
  carpeted deck row is the band's top course: one fascia row (the two fascia rows together) may be that
  deck row, so a one-storey flat shop (glass 2, fascia on the deck) dresses instead of printing `shell too
  low for a fascia band`. Off by default. Dry run prints `<label> roof finish <finish>: carpet <n> cells on
  solid blocks; dropped <m> without a solid block below`.

  Zone pipeline order: [algorithm notes](../docs/feature-build-algorithms.md#zone-pipeline).
  Empty readable zones refuse with the feature label, 3-cell minimum and
  3 m DSM-minus-DTM mass threshold. A single plateau is valid when mass survives.
  Walls rise from **local** lidar ground so downhill faces gain storeys.
  With `roofs[label].kind == "flat"`, each zone is a flat deck. With
  `kind == "pitched"`, within each zone a lidar ridge becomes stair-slab
  slopes from the zone eave up to the ridge; flat plateaus stay flat.
  Slab support: the top course of a half-step is a bottom-type slab (`type=bottom`) on a solid block
  or stair run. A `type=top` slab must never sit over air except for an intended overhang (eave,
  awning, ledge) declared in the spec; roof tasks name the slab type explicitly. Note that
  `site_kit.rewrite_bottom_slabs` turns bottom slabs into full blocks on apply unless
  `plan.keep_bottom_slabs`.
  Lidar heights are only a guide (a roof may be smoothed or snapped so stair facings and corners
  join cleanly; building in Minecraft needs compromises, so never force a cell-for-cell match): the builder regularises them so
  neighbouring columns within each roof zone differ by at most one stair
  (2 half-blocks); intentional steps between distinct zone levels stay. It then
  caps a one-wide ridge or 1x1 hip apex with a bottom-half slab, backed by
  a solid block below. A two-wide ridge uses two stairs facing each other
  at `roof_block_y(h)`, including odd half-heights. This lowers an even
  one-wide cap by half a block; an odd two-wide pair peaks half a block
  above the previous slabs. Ridge runs must be rectangular equal-height
  N4 maxima, bounded across their width by lower roof cells in the same
  zone. Missing cells and zone boundaries do not count as lower roof;
  2x2 squares, L/T shapes, runs with higher neighbours at an end, and
  decks three or more cells wide keep their existing states. The same
  cap rules apply to footprint-based Chebyshev hips. The builder then
  sets each stair's facing from the upslope and its `shape` from stairs
  at the **same block Y** (the game's neighbour rule — not from height
  differences on the diagonal). `python3 scripts/roof_lint.py --world <world>` checks
  planned stair shapes against that rule. Inside a zoned mass, an open upper
  stair edge facing a taller roof column gets wall backing at the lower
  stair's Y when that cell would otherwise be air; solid floors and exterior
  air stay as they are. Rebuilt hips and valleys also
  need an in-game check for light holes; a correct neighbour shape alone
  does not prove the roof is sealed. Roof edging is optional via
  `roofs[label].edge` (default none — no parapet, no flat overhang
  fringe). Facades, doors, and roofs reuse the same label keys. Dry run
  prints `footprint osm=N readable=M pad=P cover=C%`.

Acceptance check: a multi-plateau spec dry-runs end-to-end via `feature_build`
(no `--apply`). Add a `zones` entry as above and confirm 0 guard failures on
dry-run. Keep the fixture in tests or in the world repo, not as a named place
in this rule.

## Roof lint before apply

Before applying a roof change, lint the feature's dry plan:

```sh
python3 scripts/roof_lint.py --world <world> --spec site/builds/<name>.json
```

Repeat `--spec PATH` to check several specs. This runs `feature_build.Build` against the saved region
files and local evidence caches, without applying, writing the registry, flushing the server, reading
live blocks or downloading evidence. Save the world separately when the saved regions need updating.
The normal build keeps its ridge-jog guard; this lint path defers that guard so it can report the jogs.
It prints the same ridge-jog and stair-shape diagnostics as recorded-plan lint, plus
`<name>: <n> gap column(s) where stairs meet` and
`<name>: <n> gap quarter occurrence(s) (gap-quarter metric)`. Exit status is 1 for any finding, 0 when clean.

Gap column and quarter metric definitions: [algorithm notes](../docs/feature-build-algorithms.md#roof-lint-gap-metric).

For a recorded build, keep `python3 scripts/roof_lint.py --world <world> <name>` (or `--all`).
`--live <name>` additionally compares live stair shapes with the recorded plan and neighbour rule.
`--spec` cannot be combined with those recorded/live modes. A dry-plan check does not need an earlier
recorded build or a live readback.

## Roof colour evidence

- `feature_build` dry run prints, per roof zone, `roof colour mean rgb=... suggest <family> (distance, weak
  runner-up); spec uses <material> (agrees|differs)` from the same palette. A hand-written spec is not rewritten:
  read the line and set `roofs[label].material` (or `zone_materials` per plateau level) yourself.

  That palette: [algorithm notes](../docs/feature-build-algorithms.md#aerial-palette).
- **Roof colour evidence**: a roof material is never recorded from an eyeballed read alone. Every roof
  material in a feature or house spec (`roofs[label]` main, `zone_materials`, `material_regions`) carries a colour
  block at `evidence_reads[label].roof_samples[<scope>]` (scope `main`, `zone <level>`, `region <i>`): median aerial
  rgb, samples of columns asked, the sample window, the aerial file (and date when known), candidate catalogue
  families ranked by colour distance (`basis` `aerial` = the family's measured look from the air; `block` = only the
  block's own colour is known, so rougher), the chosen family and its rank and distance, and a `caveat` (shadow,
  leaf or moss, partial coverage, aerial date unrecorded, one source). The dry run prints a live block per building
  (`roof colour evidence <label> main ...`) with a `record:` command (in the full report,
  `instance/dryrun/<spec>.txt`); `python3 scripts/roof_colour.py --world <w> record
  <spec> --label L --scope main --block '<json>'` stores it and a `Roof colour ...` sentence in the spec `notes`.
  Sampling is `feature_roof_zones.sample_columns_detail`, the same sampler as the zone lines (no second sampler).
  The block is evidence, not a verdict: the chosen material stands and a rank far from 1 is a reason to look at the
  roof again, not an automatic swap. A roof material with no recorded block is **colour unsampled**: the evidence
  line, a `WARNING: roof colour unsampled` line and the readiness survey (`warnings`, not blocking) say so. It warns
  and does not block because every spec written before this record would otherwise refuse to reapply; apply is never
  refused for it. Aerial patch colour is not species or material proof, and aerial dates differ.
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
  (3) *Hue check*: every printed block carries `hue check agrees|ambiguous|DISAGREES|n/a: R-G=.. reads red|neutral|ambiguous;
  <family> expects ...` next to the rank (red/clay is R-G >= 12, neutral or cool <= 6, expectation from the family's block
  colour). R-G does not move with a blue cast, so it separates clay from slate where distance cannot. A DISAGREES is a
  reason to look at the roof again; like the rank it never swaps the material.
