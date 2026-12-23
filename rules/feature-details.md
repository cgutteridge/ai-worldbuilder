# Feature details, parts and passages

Optional `parts`, `details`, `passages` and `volumes` spec keys. Topic file of [feature-builds.md](feature-builds.md); read that core file first.

## `parts`: rear extension

- optional `parts` — explicit, opt-in rear extension on a feature-path parent
  (`lib/builds/feature_parts.py`; same row shape and conservative resolver as
  `parts` in [house builds](house-builds.md#explicit-rear-extension-opt-in), via
  `house_parts.resolve`). Deliberately narrower here: the main spec, `exclude`,
  `facade_plan`, floor and roof datums and the main roof plan are untouched, and
  a part is never converted into a house spec. Supported: one `rear_extension`
  per parent (unique name), parent `mode: each` with no `zones` or `volumes`, a
  flat full-block roof with `wall_height` 3 or 4 strictly below the parent eave
  (so a parent needs at least two storeys), a mass **entirely outside the
  parent's original way**. A mass touching the original way, or any column
  `exclude` removed from it, is refused: partitioning in-way columns stays in
  `house_build`. The refusals are the resolver's (evidence, height, connection,
  rear plane, per-column cached DSM within one block of the roof and at least two
  above the join, neighbour/fringe/real-feature ownership, unchanged home cell
  counted over every original way column before excludes) plus: unsupported kind
  or roof, parent zones or volumes, an entrance, other detail or earlier
  block already on the part columns or its shared face. A refusal omits the whole
  part, leaves the parent plan byte-identical and is recorded in
  `plan.part_reports`, a `feature part` dry-run line and journal metadata
  `house_parts`. Specs without `parts` plan exactly as before.
  An accepted part is staged after the parent's shell, doors, roof, windows and
  details: stone footing, walls, floor, air and a flat roof deck, with
  clearing above it of cells the parent plan left empty (parent eave overhangs
  and details above the deck stay; any parent block from footing to deck refuses
  the part). Parts are admitted in spec order only while their combined columns
  keep the plan's home cell; a part that would move it is refused whole. The shared lower faces (floor+1 up to the part's roof)
  are closed in the parent's wall; glazing there is replaced and counted as
  `suppressed_glazing`; only the connection column is a two-high passable
  opening, never an exterior entrance. No windows or details are invented on the
  part. Every requested column, including a refused or cross-cell one, is
  stamped as a plan input cell. Mass is also recorded in `outside_footprint_ok`.

## `details`: greeblies

Wall-sign back support and board contrast rules cover `sign` rows on any building:
[feature-signs.md](feature-signs.md#signs-key).

- optional `details` — per-label roof and facade greeblies from the aerial
  sheet and street photos (`rules/building-review.md`). Each row is
  `{kind, at: [x,y,z], size: [sx,sy,sz], source, face?}`:
  roof kinds `plant_room`, `vent`, `louvred_vent`, `skylight`,
  `solar_panel`, `lift_overrun`, `chimney`; roof recipe `dormer` (below); facade kinds `drainpipe`, `sign`,
  `awning_like`, `ledge`, `fascia_band` (`face` required). Optional
  `wood` on `sign` (wall-sign block; the label's `signs.wood` when the
  row omits it) and `fascia_colour` on `fascia_band` (concrete instead of
  terracotta; the label's `signs.fascia_colour` when the row omits it).
  A `fascia_band` can read as a brick course instead (code
  `lib/builds/fascia_band.py`): `material` is a brick-family block id
  (any `*brick*` id, e.g. `bricks`, `polished_blackstone_bricks`,
  `deepslate_bricks`; exclusive with `fascia_colour`); `path` is a list of
  adjacent `[x, z]` wall columns (8-connected, so a diagonal wall is one row,
  not one row per run) and then `at[1]` / `size[1]` give the Y range while
  the `at` and `size` X/Z are ignored; `course` sets the height of one course:
  `block` (default, 1 m), `half` (the brick slab, 0.5 m) or `thin` (a flat
  trapdoor, 3/16 m, the nearest vanilla height to a ~0.2 m brick course; the
  `material` is then a `*_trapdoor` id, which has no brick texture), with
  `course_side` `bottom` (default) or `top`. A `half` or `thin` row needs
  `material` and `size[1]` 1. Rows with none of these keys behave as before.
  The band overwrites any window glass at its columns.
  A `dormer` (code `lib/builds/feature_dormer.py`) is a fitted gable on a
  sloped roof: a front wall with a window, two cheek walls and a stair gable
  whose horizontal ridge runs back until the main roof climbs up to it, so the
  join is the true valley and nothing hovers. `face` (N/S/E/W) is the way the
  slope descends and the window looks. `at` is the min corner of the footprint
  box (its Y is not used: the dormer seats on the built roof, like the roof
  kinds) and `size` `[sx, sy, sz]` is that box: the width across the face is
  odd and at least 3, the depth up the slope at least 2 (the ridge has to meet
  the roof inside it, otherwise the dormer is not built and the dry run says
  so), and `sy` >= 2 is the front-wall height (sill plus window rows) below the
  gable. Optional `material` (wall block, default the feature wall), `roof`
  (the dormer roof's material family; needs a stair variant, default the
  feature roof material), `window` (default `glass`) and `window_width` (odd,
  default 1, at most the width minus 2). A front wall column off the built roof
  stops the dormer; back columns off the roof are clipped and reported.
  One row per dormer: ~15 along an eave is 15 rows (a generator for evenly
  spaced rows is not part of the kind). The dormer is an exterior mass: the
  roof membrane under it stays, so the window does not open into a room.
  A `text_colour` on a detail `sign` is refused when it clashes with that
  board. Name lettering stays on the street-face sign. Entrance
  `awning_like` / covered area belongs on `facade_plan` entrances
  (kinds `none` / `awning` / `covered_area` / `porch_roof`; not a tree
  canopy; legacy key `canopy` and kind value `canopy` are refused).
  Placed after the shell; dry run prints each detail and its source.
  An evidenced facade awning can use `details` kind `awning_like` with
  `material: red_wool` (any known block id/state), `depth: 2` (integer >=1),
  and `path: [[x,z], ...]`: adjacent wall anchors along a stepped/diagonal front.
  Each anchor projects outward in `face` direction by 1..`depth` blocks at
  `at[1]`. Omit `path` for the existing straight run from `at` and `size`;
  omit `material` for the roof material's bottom-half slab/full block, and
  `depth` for one block. Material is the exact block, so wool never invents slabs.
  These explicit photo-based details do not add automatic shop awnings.
  `vent` fills its specified box with gray concrete and caps it with iron
  trapdoors. Only drainpipes use iron bars. `skylight.at` is roof-top Y:
  glass replaces one roof layer and nothing is placed above it. Its entire
  horizontal box must be on roof at that level; any off-roof cell rejects the
  whole skylight and prints label, position and offending cells. Other roof
  details seat each horizontal column on its built roof top + 1, keeping the
  recipe's vertical offsets and caps; the row's planned Y does not leave a gap
  or cause clipping when the built deck is lower. Full blocks, slabs and stairs
  support them; slab/stair pads become full roof blocks. Columns with no roof
  (including caps) are omitted and the dry run reports label, kind, position,
  seated base Y range and clipped column count. Lower floors beneath a missing
  membrane and other details do not count as roof support.
  For `chimney`, `at: [cx, base_y, cz]` names the centre block and first
  layer above the roof. Specify `base_diameter`, `top_diameter` (integers >=1),
  `height` (>=1), `shape: round|square`, and optional
  `material` (default white_concrete), `rim: <block>` and
  `band: {offset: <layer>, block: <block>}`. `size` is derived. Tapers use
  stepped one-block rings; one- and two-block layers are solid domestic stacks,
  while larger layers have an air bore and open top. Even
  diameters centre half a block toward +X/+Z. The entire base must have solid
  roof support or the stack is skipped. The whole stack translates rigidly to
  one block above the highest built roof top under its base, preserving rings,
  flare, band offsets and rim; it does not bend to stepped roof columns.
  Size stacks from photos and explicit
  spec dimensions; lidar is weak on hollow open stacks. Dry run prints planned
  height/top against lidar as a rough warning, never a dimension override.
  List what reads at street scale, or leave `details` empty / omit it
  when none are visible.
  Example: `"details": {"main": [{"kind": "plant_room", "at": [12, 59, 22],
  "size": [3, 2, 2], "source": "aerial NW plant box"}]}`

## `passages` and `volumes`

- optional `passages` — per-label through-passages cut **under** the roof (`lib/builds/roof_passage.py`).
  `exclude` removes whole columns including the roof; `passages` cuts only the walls, storey slabs and windows
  from the floor up and keeps the roof (or a ceiling slab) above. Off by default: a spec without it plans
  exactly as before.
  `{"main": [{"box": [x0, z0, x1, z1], "height": 2, "source": "street photo + aerial", "floor": "stone_bricks"}]}`.
  - `box`: inclusive block-column box. Only columns inside the label's footprint are cut; a box with none is
    refused.
  - `height`: air blocks above the floor row, an int from 2 up to 3 x storeys (3 blocks per storey). `2` leaves
    the first storey slab; `5` of two storeys leaves the roof.
  - `source`: required evidence. `floor`: optional known block that paves the floor row (default: spec `floor`).
  - Height is measured from each column's own ground (`zone_ground` when zoned), but storey slabs sit at the
    median ground. On sloping ground a cut can remove a slab; the row above the cut must be solid in the plan
    (not the live world) or the build is refused ("leaves no roof or ceiling above"). Lower `height`.
  - The cut runs after the shell, roof and windows, so a window inside it is cleared. Shop-front dressing and
    the shop door skip the passage columns and the column beside them, so a mouth on a street face stays open.
  - The dry run prints one `passage ...` line per row, read from the final plan (after shop fronts and details).
    `WARNING passage ... overwritten by <block> at x,y,z` means a later step re-closed the cut; `WARNING ...
    removes the planned door` means a `facade_plan` entrance sits inside the box; `WARNING only N column(s)
    touch the outside` means it is not a through-passage. Cut the box to the real opening only.
- optional `volumes` — per-label masses **outside** the map way, for a part of the building the map does
  not draw (a rear bin store, a single-storey rear extension). `exclude` can only remove columns; this key
  adds them. Off by default: a spec without it plans exactly as before. Example:

  ```json
  "volumes": {
    "main": [{"polygon": [[x, z], [x, z], [x, z], [x, z]], "kind": "flat", "storeys": 1,
              "material": "stone_brick", "mass_m": 2.0, "source": "aerial + lidar 2.5 m flat mass"}]
  }
  ```

  `polygon` (from the image or the owner; at least three distinct finite `[x, z]` vertices in MC block
  coordinates, a column is inside when its centre is) names the volume; lidar confirms it: a column is
  kept only where the surface stands at least `mass_m` above the ground (default 2.0 m, so a one-storey
  store of about 2.5 m passes and most fences do not). `kind` is `flat` or `pitched`, `storeys` an int
  >= 1 (3 blocks each); `material` defaults to `roofs[label].material`; `source` is a free note. Each
  volume is built as a plain mass of its own, labelled `<label>.v<n>` in the dry run: floor from the lidar
  ground under it (`floor_min` applies), walls in `wall`, its own roof form at floor + storeys x 3 (the
  `roofs[label]` keys `edge`, `finish`, `stairs` do not apply), no doors, windows or street face. It
  shares the wall where it touches the way. A column is refused, and the dry run lists it with the
  reason, when it is inside this build's map way (left to that label), inside another map way, inside an
  earlier volume, owned by another feature build in the journal (ground and decor do not count), shows no
  lidar mass, or is left in a piece under 3 columns. A volume that would move the plan's home cell (the
  cell holding most of its columns, where the build is planned) is refused whole; one that crosses into a
  neighbour cell is otherwise built and that cell's evidence must be current at apply, as for any
  cross-cell build. Dry run: `<label>.v<n> volume of <label>: <n> columns <kind> <material> storeys <n>;
  floor Y .., roof Y ..; lidar mass median .. m; touches the map way` and one `volume refused` line per
  reason.
