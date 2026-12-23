# Non-house building features

Read before any hall, shed or odd-mass building feature (not houses or
terraces). Roof and fabric rules: `rules/craftsmanship.md`. Houses stay on
`rules/house-builds.md` (the house build path).

## Live path

Every non-house building feature apply uses **`scripts/feature_build.py`** with
a JSON spec at `site/builds/<name>.json`. Relative spec arguments resolve against the explicit
`--world` checkout, independent of cwd; absolute paths remain supported. Applies
record builder kind/path in journal metadata. Reapply runs the current recorded
builder with current inputs; it does not reproduce historical blocks exactly.
`python3 scripts/reapply_feature.py --world <world> <name>` validates and dry-runs;
`--apply` owns one lock through validation, undo and rebuilding. Before undo it
checks current feature readiness and the recorded script identity. It requires a new
landed feature entry with zero mismatches before reporting success. Execution follows `rules/slow-commands.md#execution`.

Provenance is supported for `feature_build` specs and world-owned `build_*.py`
entry points declaring a literal matching `NAME` and applying through
`site_kit.apply` as the feature pass. Script reapply assumes the same `--world`
and dry-run/default, `--apply` CLI contract; arbitrary command text is never run.
Other entry points remain unknown unless they explicitly supply builder metadata.
Filename discovery is labelled inferred and cannot authorize reapply. Missing or
invalid builders stop before undo; a failed rebuild after undo reports the
remaining undone/partial state and recovery route.

Dry run unless `--apply`; `--apply` refuses a plan that already has a landed build (`element_undo.py` it first, or `--overwrite`).

### Building floor and door join pins

Any neighbouring feature can publish `building_join_pins` in its saved spec and
landed journal metadata. Each row uses the shared `building_joins` contract:

```json
{"neighbour": "station_0_0_1", "building": "21", "kind": "floor",
 "level": 31, "columns": [[101, -10], [102, -10]]}
```

`neighbour` is the recording feature; `building` is a map way ID from the
receiving feature spec's `ways`. `kind` is `floor` or `door`; `level` is the
integer Y of the supporting floor/sill block, with the walking air/door's lower
leaf one block above it. `columns` is a nonempty list of building x,z columns.
Incoming pins can also be saved directly as the building spec's `join_pins`.

`feature_build` reads neighbouring saved specs and current journal metadata
before planning. It waits for an unlanded pinned neighbour, unless the spec
sets `build_alone` to a nonempty reason. That reason only waives ordering:
floors and final door leaves must still meet the recorded levels. A mismatch
reports the neighbour, column, planned level, required level and difference,
before apply. Floor checks follow group floor equalisation; door checks follow
shop facades, so a moved or omitted door cannot silently satisfy a pin.
Conflicting pins report both neighbours. No pins preserves the existing plan.

The latest active landed neighbour's metadata supersedes its saved pin set.
An undone neighbour's pins no longer apply, including copies on the building
spec. A later build can establish new pins. Prepared feature designer briefs
include current pins and preserve them through the designer handback.

Stations publish floor pins over the actual building footprint when a candidate
is saved, a building is split out, and station metadata is landed. Older station
split rows and landed floor joins adapt through the saved station's building
geometry. Structure specs can declare
`building_landings: [{"member": "structure-1", "end": 1, "building": "21", "columns": [[101, -10]]}]`;
the declared endpoint (0=start, 1=end) supplies the door sill level. Saving such
a structure candidate requires `ground` so its endpoint pins are recorded
before the building is designed; landed metadata records those same pins.
Splitting a structure keeps each landing declaration with its member and
regenerates its pins with the resulting feature's name. Explicit pins can add
`member` to identify their recording structure member. Without that hint,
split assigns each pin column by exact planned member geometry first, then by
the unique nearest geometry for adjacent building door columns. Ambiguity
between the two resulting features refuses with a request for `member`;
pins are never copied to both features. A row spanning two members can split
into one column subset per resulting feature.

Existing row code has no separate recorded neighbour floor/door join rows to
migrate: feature `groups[].mode="group"` equalises floors within one build,
and terrace floor maps record each house's own lidar floor. Those retain their
current meanings. A row built separately can publish `building_join_pins`
through the same contract as a station or structure.

Both builders print one `<plan> / <label> evidence: ...` handback line per building
in dry runs and applies. Copy these lines into the builder handback. They report
street photos read, guessed/missing door leaves, whole and partly dropped window
openings plus glass voxel counts per face, the front's aerial check, and image
overrides of measured roof colour. An opening is connected intended glazing
along its face and vertically; a shared corner counts on each face that requested glass. A no-door or
dropped-window warning is information for the owner and never blocks ready.
Applied lines are saved with the build; `cell_registry.py status --cell ...`
lists the latest live build's same lines per feature. Older builds say the summary
is unrecorded; editing a spec alone does not change its landed summary.

### Opt-in prepared street frames before designing a feature

For a manual, non-shop or multi-building feature, opt into the prepared-frame
route **before writing the spec**. Acquire the explicitly selected ways/source
with [street frames](../docs/imagery-downloads.md), then save its final JSON plan
(the result of `street_frame_acquisition.prepare` / `execute`) as `frames.json`.
This adapter performs no acquisition or model call.

The input brief is JSON with `ways: {"101": "hall", "202": "shed"}` and the
ordinary design instructions/evidence. Prepare it for the designer:

```sh
python3 scripts/feature_designer.py --world WORLD prepare \
  --brief brief.json --frames frames.json > designer-brief.json
```

Give `designer-brief.json` to the feature designer before asking for the spec.
Each target has its own way/label, footprint target, proposed front, one selected
full exterior primary (when available), source ID, absolute local path, URL,
attribution and capture date. Coverage and occlusion remain unknown unless
supplied; a camera location does not prove building identity. Missing fronts,
unavailable frames and mismatched target metadata retain their reasons. Do not
attach extras implicitly or replace a full exterior with a fascia crop.

The designer checks each photo against its target and writes a separate
`reads.json` keyed by label. Only explicit `identity: "matched"` plus
`status: "read"` records a completed read of that target's attached primary ID:

```json
{"hall": [{"id": "FRAME_ID", "identity": "matched", "status": "read", "reason": ""}],
 "shed": [{"id": "OTHER_FRAME_ID", "identity": "rejected", "status": "unread",
           "reason": "photo shows the neighbouring building"}]}
```

Use `identity: "unknown"` for unresolved identity and `status: "failed"` with a
reason for failed reads. Downloaded, cached or attached alone never means read.
After the designer writes `draft-spec.json`, reconcile the handback:

```sh
python3 scripts/feature_designer.py --world WORLD complete \
  --brief designer-brief.json --spec draft-spec.json --reads reads.json > final-spec.json
```

This copies only completed primary IDs to `evidence_reads.<label>.street_photos`.
A requested attempt without a completed read writes `[]`, preserving reasons in
spec notes. The existing evidence renderer supplies the same informational
no-photo wording below; readiness and geometry do not change. Omit `--frames`
(or use the existing design route) to retain legacy missing/unrecorded fields.
The prepared brief and feature dry run list portal-register entries by footprint,
including their labels and local photo paths, plus missing local manifest evidence.
Read these inputs before placing entrances. Availability does not record an evidence read.
An unavailable footprint match is reported separately from an empty register.

Programmatic feature designers can use `feature_designer.design` with the same
brief/handback contract; its optional `prepared_frames` argument enables this
route without altering legacy designer calls.

Record completed reads in optional `evidence_reads`, keyed by the same building
labels as `ways` (supported by both feature and house specs):

```json
{"evidence_reads": {"hall": {
  "street_photos": [],
  "front_aerial": "aerial-sheet-1",
  "roof_colour_override": {
    "measured": "red clay tile",
    "image": "brick",
    "reason": "aerial-sheet-1 shows a brown roof"
  }
}}}
```

`street_photos` lists evidence/frame ids actually read; `[]` explicitly records
none read. Existing resolved `photo_read` provenance in facade plans/details is
also recognized. `front_aerial` cites the aerial used to check the chosen front;
omit it when the front was taken from dry-run output only. Record
`roof_colour_override` only when an image read overrode the measured colour,
including both choices and the reason/evidence. Missing read fields remain
unrecorded; a photo path or available source is no proof of a read. Typology
generation lists read summaries but defers door/window counts to its named
builder's dry run, which evaluates the geometry.

This file is the spec reference; `lib/builds/feature_spec.py` validates these keys:

- `name` — plan / cells-record name
- `ways` — `{osm_way_id: label}` footprints to build
- `storeys` — `{label: int >= 1}` clear storeys (each 3 blocks high); with
  `zones`, this is the facade storey grid count (openings still use
  `STOREY_H=3` from the median-ground datum)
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
- `groups` — `[{nos, mode: each|group, front: N|S|E|W}]`
- `modifies` — earlier builds this plan may overwrite (explicit list;
  `site_kit.apply` refuses cells owned by builds not listed here)
- `allow_run_split` — optional reason string. `feature_build` (dry run and apply, so also `reapply_feature`
  before it undoes anything) refuses a plan whose buildings touch ordinary non-house neighbours across building tags that the plan does
  not cover, when that run fits under the 20-building cap (`lib/builds/run_guard.py`; houses, outbuildings and
  slivers are ignored; a longer run is split on purpose and passes). Plan the whole run as one feature, or give a
  reason for a deliberate exception: `--allow-run-split "<reason>"` on `feature_build` or `reapply_feature`
  (the flag is passed to a `feature_build` builder only, and wins over the spec key), or this key. The reason is
  printed on every run. The check needs the vector-map
  index, so a build given explicit footprints (tests) skips it.
- Party-wall gaps: when two buildings of one plan sit across a gap of at most 1.8 m, the columns in
  that gap are given to the nearer building, so the pair share a continuous party wall instead of a staircase
  slit along a diagonal wall (`lib/builds/party_gaps.py`). The dry run prints `party-wall gaps closed: N columns
  between a and b`. Wider passages, a gap beside a building outside the plan, and the corner where two shops meet
  the street stay open. It applies on reapply too, so a rebuilt plan gains the closed gaps; there is no spec key.
  A mapped passage under 1.8 m between two shops of one plan is closed as well; clip it back with `exclude`.
  A gap column an earlier build owns is dropped without counting toward the small-fringe limit.
- One building or several (evidence only): `python3 scripts/wall_levels.py --world W --ways <ids>` (or `--spec`)
  prints the lidar roof level either side of each shared wall, matched column to column across it
  (`lib/builds/wall_levels.py`). A step of 1.5 m or more is strong evidence of separate buildings (a stepped extension inside one building also
  steps); 0.6 m or less means one roof
  level, which may be one building or a uniform terrace, so the report names groups "same roof level" and flags
  a group that holds a step. Nothing in the planner reads it yet.
- optional: `wall`, `floor`, `floor_min`, `step_max`, `ledge_stair`,
  `door_frame`, `keep_edits`, `notes`. Unzoned floor is the median lidar DTM
  block Y under the footprint; `floor_min` can raise it, never lower it. DTM
  cache is required. Group mode keeps the lowest unzoned floor in that group;
  zoned masses retain local ground and are not flattened to the group floor.
  `floor_min` also raises each zoned building column below the minimum and its
  storey/window reference; higher ground, outside terrain and lidar roof heights stay as sampled.
- optional `roof_parts` and `roof_rules` — the designer's roof-parts table and the roof-rule version it
  was checked against (`lib/builds/roof_parts.py`, checklist in `rules/building-review.md`). Informational: the dry run
  prints the table summary and warns on a missing table, unexpressible parts (`gap`), lidar-only parts and stale specs.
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
- optional `facade_plan` — per-label plan the designer fills from portals and
  street photos (`lib/builds/facade_plan.py`). Shape:
  `{"SU": {"faces": {"S": {"glazing": [{"storey": 1, "glazed_h": 2, "pier": 1}]}},
  "entrances": [{"id": "57-A", "portal_id": "57-A", "face": "S", "leaves": 1,
  "block": "iron_door", "awning_like": {"kind": "covered_area"}, "steps": 0,
  "floor_offset": 0, "cell": [48, -44],
  "provenance": {"source": "register_entry", "confidence": "high",
  "evidence_ids": [], "unresolved_reason": ""}}]}}`.
  Every portal on the footprint must be placed or listed unresolved
  (`provenance.unresolved_reason` non-empty). Provenance is shared
  (`lib/site/provenance.py`). No register → still add photo-read entrances.
  Build places doors from placed entrances only (unresolved are listed, not
  built); door floor y follows outside ground + `floor_offset` for the transition, capped below the roof so both leaves and lintel fit. A two-leaf door has one floor, at the higher of its two sides (#669). Missing outside ground falls back to lidar floor. A rule-built shopfront (glass, door, fascia) stands on the outside ground when that is above the column floor and the band still fits, so a footprint whose median ground sits under the pavement no longer sinks its door. The live rim never sets shell height. The old
  per-portal `doors` map is refused. Face slots `roof_edge` / `detail` are
  reserved; real roof edge and greeblies stay on `roofs.edge` / `details`.
  Window frames are checked against completed openings at build time.
  `plan_doors` reads each placed entrance's `awning_like` and queues its cover
  until after shell, roof and detail placement. `awning` and `covered_area`
  use roof-material bottom-half slabs at door top + 1, one block wider on each
  side than the actual leaves, projecting outward over the step-out by `depth`
  blocks (default 1 when omitted or 0). `covered_area` uses the same geometry
  with a larger specified depth; it does not carve walls. `porch_roof` adds
  wall-material posts at the two outer front corners, from step-out ground
  to the slab underside. Building-mass columns are skipped; the door approach
  stays walkable. Kind `none` and unresolved/unplaced entrances add no cover.
  Mapped entrance roofs belong to the building's feature, rather than separate
  proposed features. Add the `building=roof` way to `ways` under the owning
  building label and reference its numeric ID string in `awning_like.way`,
  for example `ways: {"99": "A", "100": "A"}` and an entrance on `A` with
  `awning_like: {"kind": "covered_area", "way": "100", "height": 6}`.
  The mapped polygon (including holes) supplies the cover footprint; omit
  `depth` and `width` for this form. Kind must be `awning` or `covered_area`;
  mapped roofs do not infer posts. Roof ways add no shell, floor or foundation,
  and do not hide the main building's entrance wall. Building-mass and foreign
  building columns remain protected, and normal journal ownership filtering
  still applies. A listed roof way without an entrance reference is refused
  with an authoring instruction; unlisted roof ways remain foreign footprints.
  Optional `height` is an integer >= 3 above the highest placed door floor
  (default 3). Optional `width` is an integer >= 1 giving the total lateral
  span (default placed leaf count + 2), centered over the leaves; an odd extra
  block goes to the lower x/z side. Width is set before clipping against walls,
  so blocked cells do not shift the remaining cover. Narrow porch roofs omit
  any corner post within the door-leaf span to keep the approach walkable.
  Dry run prints `door <id> cover <kind> depth <n> width <n> y <n>: placed <n>,
  skipped <n> roof blocks`, with building-cell and later-filtered skip counts.
  Counts describe roof blocks retained in the finished plan after ownership
  filtering, excluding porch posts. A requested cover retaining zero blocks
  emits a warning.
- Windows use `facade_plan[label].faces[face].glazing` only. Give a row list
  for every exposed face, and a row per evidenced storey: `{storey, glazed_h,
  pier, wall?, rhythm?}` (`rhythm` uses `W/B/_`). Copy an evidenced face only
  with a note naming the source. Dry run reports glazed share on every face
  and marks missing rows `no evidence read`. It also counts panes, bounded solid glass
  and omissions by reason (corner pier, incomplete frame, protected entrance, missing
  outside ground or below-ground sill). Doors/glazing cannot terminate an opening.
  Panes remain on coherent straight planes and need a frame (jamb, sill, lintel).
  A zoned wall above a lower part of the same building (a zone step) is a window
  face too, for the rows above the lower roof (carpet included); it follows the same
  rhythm and corner rules, and doors and the glazing-share report still see outside faces only.
  Full glass blocks need no frame: windows on a stepped face and potential extra pane
  connections use solid glass within the existing shell and skip the frame check.
  The tread corner of a one-block diagonal staircase (no neighbouring wall cell shares an
  exposed face) takes solid glass without a pier. A sharp corner with a straight run (an
  L-shape or setback corner, or the end of a longer tread) stays opaque unless that glazing
  row lists `corner_glazing: [{at: [x,z], provenance: {...}}]` with resolved
  `photo_read`/`aerial` provenance; that exception also uses solid glass and skips the frame
  check, and never replaces door framing. Door and protected-entrance cells, non-wall cells
  and below-sill or unknown outside ground are still refused.
  On a stair-stepped face, consecutive treads of one or two columns form one flight and the
  row's pier rhythm runs along the flight (its two ends stay piers), so a rotated front gets
  windows from rows too. A row with an explicit `rhythm` keeps it per run.
  A rule-built shopfront (land-use class `street_face` shop) owns only the ground storey of
  its street face: upper storeys and the other faces keep their windows, from rows or from the
  unevidenced storey grid. A storey-1 row on a street face is evidence and switches the
  shopfront off; rows on upper storeys or other faces add glazing around it.
  Frontage orientation uses the shared outside outline of each four-connected set of
  plan-owned columns after excludes and passage protection. Internal party edges
  between attached shops are not outside edges. Detached pieces and foreign buildings
  contribute no shared normals; foreign buildings still block street routes. Each label
  keeps its address street, owned columns, doors, heights and shopfront settings.
  The old top-level table is refused.
- optional `signs` — per-label shopfront / street-face sign options
  (`lib/builds/sign_options.py`, catalogue `config/sign-options.json`).
  `shopfront: true` explicitly selects the commercial class's shop recipe for a
  commercial or civic building whose own street photos show display glazing,
  including an office or untagged premises. It does not change land-use class.
  Omit it to keep tag defaults; `false` disables street-face dressing. No office,
  civic or unknown building gains a shopfront from its name alone.
  Recipe gap dispositions and the combined-run follow-up are recorded in
  [task 556's recipe record](../docs/plans/556-shop-terrace-gaps.md).
  Shape: `{"A": {"wood": "dark_oak", "fascia_colour": "black",
  "text_colour": "white"}}`. `wood` is a wall-sign / hanging-sign family
  (default `oak`). `fascia_colour` overrides the hashed concrete band
  (default unchanged; any catalogue dye including black, gray and cyan).
  `door` is the shop door block (`*_door`, in the target version's
  block list, e.g. `oxidized_copper_door` for the green copper door); omit it
  to use the land-use class default, `street_face.shop.door` in
  `config/land-use-classes.json` (now `oxidized_copper_door`, validated by
  `lib/sources/land_use.py`). Copper doors exist in 26.2; an explicit
  `facade_plan` entrance block on a moved door still wins.
  `text_colour` is a dye judged against the **board** map colour, not the
  fascia; omit it to pick the better of black and white. A low-contrast
  wood/text pair is refused at load (same catalogue gate style as roof
  materials). Class recipes and world data supply palette values;
  this key only accepts them. The big-box name sign path honours all of
  these keys. The shop frontage is glass and the door only, in place of the
  wall: no brick jamb beside the door, no wall block behind the glass
  (side-wall corners at a run end are exempt; a recessed notch is opened behind it, a stepped row glazes its risers), and
  the fascia runs unbroken over the door; only the building's own corner keeps
  wall behind its end column. On a diagonal shell a door may carry an off-footprint glass cell and
  fascia beside it where a brick jamb used to be. A shop front (shop recipe) places no wall sign and no trapdoor
  awning (owner decision: signs fixed to buildings look bad): its rows
  above the glass are plain fascia in `fascia_colour` (two rows unless the
  building's own read says otherwise), so only that key, `door` and the row
  keys below matter there. The row keys are per building, from its own
  street-level frames, and each is optional (the class recipe, two glass and two
  fascia rows with no wall base, stands where it is absent): `base_rows` 0..2 is a
  wall-material base under the glass (never in the door's column), `glass_rows`
  1..3 the glass above it, `fascia_rows` 0..2 the board (zero omits it); band fitting and window
  planning use all three. Newly generated feature-build shop specs always set `fascia_rows`: zero
  when fascia presence is unknown, with an omission reason in `notes`, including skipped or failed
  reads. Omission retains the independently read door/base/glass rows and does not fill the missing
  band with extra glass. A visible fascia or usable positive front-row fascia share supports a band
  even when its colour is uncertain; that case retains the hashed colour fallback and reports it.
  Saved specs without `fascia_rows` keep the class recipe. An authored override supplied to the builder
  can set positive `fascia_rows` and any supported colour, including lime. `fascia_colour` alone changes
  colour, not an explicit zero-row presence decision. No historical authorship is inferred from colours.
  Brick piers between shop units: `pier_every` 2..12 (glass columns between piers) and
  optional `pier_width` 1..2 (pier columns, default 1; needs `pier_every`) break the glass run with
  building-wall columns over the full glass height. The fascia runs unbroken over a pier. Columns are
  counted along each face over unbroken stretches of dressed columns, so a stair-stepped front keeps an
  even spacing; a stretch starts and ends with glass, and a pier that would land on the door column or
  the glass beside the door is dropped, so the door stands as a unit of its own. There is no per-unit
  position key: spacing is regular, and an irregular row of units is approximated by the nearest
  even `pier_every`. Absent, the glass runs unbroken (saved specs are unchanged). Upper windows over a
  shop front are the `facade_plan` glazing rows for storey 2 and up (the shop band owns only the
  ground storey); a `rhythm` there can line windows up with the piers. A window in a dormer
  or in the roof plane is not a facade row: use a `dormer` detail row.
  `door`, the rows and `fascia_colour` are written by
  the default `typology_spec.py` street-front read (one designer ask per shop over
  cropped street-level frames; door blocks come from the `doors` catalogue in
  `config/sign-options.json`, and a glass door has no block so it takes its
  frame's material). Example:

  ```json
  "signs": {
    "A": {
      "wood": "dark_oak",
      "fascia_colour": "black",
      "text_colour": "white"
    }
  }
  ```

  Every wall sign in the plan must stand on a full solid block that the finished plan
  keeps (checked last): a sign over air, glass, a trapdoor, a slab or any other
  non-full face is refused and named in the dry run (`wall sign "..." at (x, y, z)
  refused: back block ...`), with a `wall signs: N planned on solid support, M refused`
  count. Attachables are written after the solid blocks, so support lands first. A `sign` detail
  still adds a wall sign to any building, shop included.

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
- optional `exclude` — per-label boxes cut out of that label's map footprint,
  `{"wing": [[x0, z0, x1, z1], ...]}` (inclusive block coords). Use when the
  vector outline is larger than the real building (lidar shows open ground, or
  separate houses, inside it). Clips only the named label; clipped cells are
  not treated as another building's footprint. Dry run still prints the
  footprint counts, so check `cover` after clipping. It cuts the full height, roof included; for a passage
  under a roof use `passages`.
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

  Feature surface fitting also regularises an extreme asymmetric flank on a small gable
  touching a perpendicular gable with at least four times its columns. The steep flank must exceed
  both 1.5 times the larger gable's maximum pitch and twice its own gentle flank. Only that flank
  is capped to the larger roof's pitch; the ridge and gentle flank stay, and dry run reports the
  correction. Isolated steep roofs and house roofs keep their existing fit.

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

  Pipeline: 1-block-stair squaring (close then open, no fixed halo) → 5×5
  median DSM → snap to `levels` (or `"auto"` plateaus) → mode-filter →
  bucket on the building's rotated grid so zone edges are straight runs.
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

The column count is the fitter's `feature_roof_fit.grooves` metric: roof columns containing a slot
one or two half-block cells wide, lower than both sides along a row or column. It uses the highest
block per column in the built features' roof families, including accepted volumes, zone/material-region
overrides and any details in those same materials. The quarter count reproduces the roof-gap harness:
each low half-block-grid position is counted for each affected axis, including both positions of a
two-quarter slot. Several occurrences can belong to one column. Both counts use the fitter's shared
detector. They are geometric slot counts, not proof of a sealed roof. Shape checks use
all planned stairs and their same-height neighbours; they report the stair's facing and expected shape.
There is no separate fitted-surface facing or isolated-interior-step detector in roof lint.

For a recorded build, keep `python3 scripts/roof_lint.py --world <world> <name>` (or `--all`).
`--live <name>` additionally compares live stair shapes with the recorded plan and neighbour rule.
`--spec` cannot be combined with those recorded/live modes. A dry-plan check does not need an earlier
recorded build or a live readback.

Write the spec from **this** run's evidence (footprint ways, lidar storeys/roof,
Street View / aerial). Do not copy a peer spec or a per-run build script. Do
not extend `house_build` for odd shapes. Prefer `zones` over a custom
`site_kit` script when one way has several roof plateaus.

Designer / builder models: name both before writing the spec
(`rules/build-roles.md`, `python3 scripts/build_roles.py --world <world> show`). The JSON spec
is the hand-off when designer and builder differ; the builder applies with
`feature_build.py` and does not redesign massing from scratch.

Acceptance check: a multi-plateau spec dry-runs end-to-end via `feature_build`
(no `--apply`). Add a `zones` entry as above and confirm 0 guard failures on
dry-run. Keep the fixture in tests or in the world repo, not as a named place
in this rule.

**Lidar ghosts (ground only):** After `cell_marker --raise`, frontier cells show
ghost ground with DSM−DTM top colours (not volumetric grey columns). Real features
overwrite ghost ground where they sit (ghost owners yield). Use neighbouring
coloured tops to judge whether the build sits on the right footprint. Before
handoff, `python3 shims/lidar_ghost.py status --cell <home> --ring 2` should show
ghost ground applied on frontier neighbours that still lack real ground.

Greeblies are the decor step of the feature, written in its spec `details` table
(`rules/craftsmanship.md`, GREEBLIES). The dry run also prints the path-in-footprint
(footprint overlap) report. After apply, run
`python3 scripts/evidence_sheet.py --world <world> <name>` (portal-facing cameras, top-down,
aerial crop), and record the sheet path in the build review
(`rules/frontage-and-evidence.md` §4). This is review guidance, without an automated handoff gate.

If something looks wrong, fix the **spec** (or `feature_build.py` if the bug
is shared) and re-apply the same build name. Never stack `_b`/`_c` patch builds.

## Read step: roof volumes for one way

`python3 scripts/roof_read.py --world <world> --way <map way id> --out <dir> [--ask | --answer <file>]`
reads one building and writes four files under `--out` (refused under `site/builds`): the rotated aerial
crop the designer sees (`read-<way>-crop.png`, street at the bottom, plot band in white, volumes in
yellow), the question (`-prompt.txt`), the read with trust flags (`read-<way>.json`) and a
`feature_build` spec proposal (`-proposal.json`). It never edits a world spec; copying the proposal into
`site/builds/<planned id>.json` is a designer's choice. No new spec keys: the proposal uses `zones[label]`
`regions` and `surface: "fit"`, `roofs[label].stairs: "slope"` (pitched), `roofs[label].finish: "carpet"`
(when a volume inside the way is flat on a zoned pitched roof) and `volumes[label]` (a volume beyond the
way whose height rests on lidar).

- Volumes come from the lidar profile along the plot axis (street end first): flat, ridge across the
  plot, slope along it, falling across it, hip. A wall step between volumes is split between them; mass
  beyond the way is kept only when it joins the way. Each volume's form is a `roof_surface` fit (or the
  profile kind when no clean shape fits), eave and top from the fit, storeys from the eave
  (`terrace_body.storeys_from_eave`, per volume, so a low front or rear wing no longer drags the body).
- `--ask` makes one designer-model call (`config/build-roles.json` designer, through the CLI with no tools)
  with the crop and a short lidar table; the answer labels each volume's form, roof type, hidden or not,
  storeys when visible, and bay, dormer or none at the front. Token use is measured and stored in the
  read. `--answer` replays a stored answer (an agent's own read of the crop, or an earlier call).
- Trust, per volume and attribute (height, form, colour, storeys, front): each source is `agree`,
  `disagree` or `silent` against the chosen value, with `rests_on` and the flags. Lidar is degraded when
  its roughness (mean distance to the 3x3 median of the volume's own columns) is above 0.45 m (clean roofs
  about 0.1 to 0.3 m), or a flat reading spreads over 1.5 m; the image when leaf green covers over 25% of
  the volume, it is under 0.6 of the local roofs' brightness, or the model says hidden. Green plus a row
  disagreement makes smooth lidar suspect. The row speaks only when both neighbours' columns at the same
  position agree within 1 m. Map tags check the main volume only (`building:levels` its storeys,
  `roof:shape` its form family). Fallback order: lidar (height, form), the image (form, colour), the row, the
  land-use class default. A value resting on one source is flagged (`height rests on lidar alone`).

## Row read: typology specs read each building on its own

`python3 scripts/typology_spec.py --world <w> --ways ...` reads every building of a commercial (feature)
row and each house roof by default. `lib/builds/row_read.py` loads that building's lidar and aerial, runs the
read step above with **one designer ask per building** (the `config/build-roles.json` designer, no
hard-coded model) and writes its own storeys, roof kind (`pitched` or `flat`), roof material and, for a
pitched roof, `zones[label]` (`surface: "fit"`, regions) and `volumes[label]` into the spec. Nothing is
copied from a neighbour or the district default where the read has an answer.

- A touching run of shops is one spec whatever recipe each building takes. A terrace-body shop (lidar
  eave and ridge) and a plain feature shop that touch are joined by `typology_spec` into one `feature_build`
  spec named for the lowest map ref, the id cell prep gives the combined plan; each building keeps its own storeys
  and roof form. A run of body shops only, with no reader, stays one `house_build` body spec. A house row is
  never joined to shops. Ordinary non-house buildings join across `building` tags; civic/transport
  buildings and landmarks stay separate. A generic `building=yes` member attached to a run of one known
  commercial or industrial class takes that class with a recorded note, retaining its own geometry,
  storeys and roof evidence. A generic building alone still needs a designer.
  Each positive street-photo customer-front check supplies that building's own cardinal front;
  unverified buildings keep the mapped run vote. A corner run can therefore have several fronts.
- Houses stay on `house_build`: their own read supplies roof kind and colour, while the house storeys,
  geometry, shared terrace ridge and party-wall chimney recipe stay in the house builder. Each image roof
  type (look) uses its catalogue family throughout the run, consolidating alternate family names for the
  same look without a measured-RGB decision. Different image-read roof types keep distinct tiles.
  `evidence_reads[label].roof_colour` records `source`, final `family`, the original `read_family`, `look`
  and supporting evidence. House roof colour comes from the image read only; measured aerial colour
  never supplies it. A missing or unusable family triggers one additional cached designer ask; if still
  unresolved, the report says `roof family unresolved` and records the retained class/district default.
  Missing imagery makes no ask. `--no-read` skips house and shop reads.
- A box selection keeps the complete touching house row. `outside_selection` lists every house with
  columns beyond the box, its `outside_columns` and `total_columns`, and whether it is fully `outside`
  or `crosses edge`. The generator therefore reports houses drawn across cell edges rather than
  silently extending the requested cell.
- Commercial rows on the terrace-body path become `feature_build` specs when read (a per-building `zones`/
  `volumes` body, not a `house_build` body spec); `--no-read` skips the read and restores the `house_build`
  body spec (class and district defaults, as before). `--read-cache DIR` sets the cache
  (default: the world's `instance/row-read-cache`, not committed).
- Asks are cached by building, plan table, image bytes and designer id; a re-run with the same plan and
  image costs nothing. Failed asks are never cached: a call that errors, or whose answer a step rejects
  (`ctx.ask(..., validate=fn)` raises before the answer is stored, e.g. text the read cannot parse), is asked
  again next run; its cost is still reported.
- Unsure or missing evidence is said, not hidden: no aerial over the plot means no ask and lidar plus the
  class default (`no aerial image over the plot`); a failed ask means the same; an unreadable building keeps
  its class default (`read unavailable`). The trust flags of the main volume (`height rests on lidar alone`
  and the like) are listed as `unsure`.
- The dry-run report gains `reads` (per building: status, fields with value, `rests_on`, flags and evidence,
  asks with model, effort, tokens, cost, elapsed seconds and `cached`, unsure, patch) and `read_summary`
  (one line per building and a total of tokens, dollars and seconds actually spent).
- **Commercial roof material from measured aerial colour**: `row_read.roof_colour_step` (after the read, no
  extra ask) takes the mean aerial colour over the building's main-volume roof pixels and picks a family with
  `roof_material.pick_from_colour(rgb, slope)`. The pick overrides the type-derived `roof_material` (kept when it
  already is the pick, or the runner-up of a weak pick) and is written as `fields.roof_material` (value,
  `rests_on` `image (measured colour)`, flags, evidence with the rgb, distance and what it replaced) and the
  patch `roofs[label].material`. Skipped, and said in `unsure`, under leaf cover or deep shadow. One colour per
  building, not per roof zone (zone levels are only known when the builder runs).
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
- `feature_build` dry run prints, per roof zone, `roof colour mean rgb=... suggest <family> (distance, weak
  runner-up); spec uses <material> (agrees|differs)` from the same palette. A hand-written spec is not rewritten:
  read the line and set `roofs[label].material` (or `zone_materials` per plateau level) yourself.
- **Roof colour evidence**: a roof material is never recorded from an eyeballed read alone. Every roof
  material in a feature or house spec (`roofs[label]` main, `zone_materials`, `material_regions`) carries a colour
  block at `evidence_reads[label].roof_samples[<scope>]` (scope `main`, `zone <level>`, `region <i>`): median aerial
  rgb, samples of columns asked, the sample window, the aerial file (and date when known), candidate catalogue
  families ranked by colour distance (`basis` `aerial` = the family's measured look from the air; `block` = only the
  block's own colour is known, so rougher), the chosen family and its rank and distance, and a `caveat` (shadow,
  leaf or moss, partial coverage, aerial date unrecorded, one source). The dry run prints a live block per building
  (`roof colour evidence <label> main ...`) with a `record:` command; `python3 scripts/roof_colour.py --world <w> record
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
- **Runs built one plan at a time (`split_runs.py`)**: cell prep combines only unbuilt touching shops, so a
  run built singly stays split. `python3 scripts/split_runs.py --world <w> [--cell tx,tz] [--json]` is read-only: it lists
  touching ordinary non-house runs across building tags whose members sit in different landed plans (`split`) or one plan beside unbuilt shops
  (`partial`), and proposes one combined feature per `split` run (cap 20, id the lowest ref). A proposal names the one-way
  plans it would replace (`replaces`), unbuilt shops that join (`joins`) and builds it leaves alone (`left_alone`:
  several-way plans, plans from other builders or without a recorded spec). It records nothing; applying one means
  undoing those plans and building the combined spec, with the owner's yes per run. Plans the owner approved are
  never replaced: list each in the world's `registry/approved-builds.json` as
  `{"plans": {"<plan>": {"reason": "...", "date": "YYYY-MM-DD"}}}` (member state `protected`, shown under
  `left_alone`; only on the owner's word, never inferred from closed issues). A missing file protects nothing; an
  unreadable one is an error.
- **Rebuilding a row from a regenerated read (`--replan`)**: a rebuild (`reapply_feature.py`) re-lays each
  existing plan from *its own* recorded spec, so a combined row spec under a new name is never built (the cell
  plan has no such feature). `python3 scripts/typology_spec.py --world <w> --ways ... --replan` matches every
  way to the built `feature_build` plan that covers it (`lib/builds/plan_specs.py`, from the registry's recorded
  builder spec) and emits one complete spec per plan, named for the plan. Several-way plans keep every
  building's own read and label tables together. Selecting one member with `--ways` expands to all ways
  of that plan. An incomplete regeneration refuses before replacing any files. Dry run lists
  `plan_summary` (plan, ways, storeys, roofs, stairs, replacement file) and `plans_skipped`
  (other builders, conflicting claims or missing specs, with the reason).
  With `--write` each replaces its plan's recorded spec file (git in the world repo is the record); ways with no
  plan stay one row spec under `--out`, which still refuses to overwrite. Then each plan is an ordinary
  `reapply_feature.py <plan>` (dry run validates, `--apply` undoes then re-lays, so the old awning, sign and
  facade blocks go with the undo). The tool never places blocks; a live rebuild is the owner's call. No
  block writes occur during spec generation; live replay retains its readiness and confirmation gates.
- **Default stair rule**: every generated pitched feature roof carries `roofs[label].stairs: "fit"` (the octant
  fit, one block higher in places is an accepted cost); a flat roof carries none; `frame` or an explicit rule
  in a hand spec is kept. The read's proposal (`roof_read.proposal`) also uses `"fit"`, no longer `"slope"`.
- Adding another per-building field (fascia colour, roof material from the aerial): write a step
  `step(ctx, record)` and append it to `row_read.STEPS`. `ctx.ask(key, png, prompt)` is the cached designer
  ask (cost recorded on the record); the step adds `record['fields'][name]` and label-keyed spec keys to
  `record['patch']` (a dict value merges over the generated one for that label). The generator needs no change.

### Fascia colour read from street-level imagery

`fascia_read.fascia_step` (`lib/builds/fascia_read.py`) is a **default** generation step through
`row_read.default_reader(fascia=True)`. Direct callers of `read_building` still choose their steps.
`typology_spec --no-street-read` skips street frames and their asks; `--no-read` skips all image reads.
`--fascia-read` remains a compatibility flag for the default. Provider licence and shared download-size
rules still apply (few requests, no loops). For each read shop the step finds street-level frames of
the shop front, asks the designer **one** question on a sheet of up to
three crops (cache key `fascia`), maps the answer to the nearest `config/sign-options.json` fascia colour
and writes `record['patch']['signs'] = {'fascia_colour': <name>}` (the generator keys it by label, so it wins
over the class palette for that shop only) with `record['fields']['fascia_colour']` (`value`, `rests_on`
`street-level imagery`, `flags`, `evidence` = frame ids and source).

A positive, confident `front.customer_front` answer records
`evidence_reads[label].front_street = {face, evidence_ids}`. The frame verifies the targeted
customer frontage; the map/camera target vector supplies its cardinal direction, rather than asking a
model to infer a compass bearing from a crop. Per-building front groups survive `--replan` relabelling.
A combined `feature_build` run missing any member's photo read reports a readiness gap in generated
output and in its dry-run survey; live apply refuses before begin. Available frames alone do not count.
Read the complete run with `typology_spec --world W --ways ...` and review/regenerate its spec to clear it.
This does not fetch imagery during readiness checks or apply, and house roof reads remain separate.

When a shopfront bends or projects beyond its footprint and no fascia band is evidenced, its glass
still gets one solid wall lintel row above it. This closes the top frame without adding a coloured sign
band or a roof-carpet extension.

- Frame sources, in order, are the configured `streetlevel` providers: first the one that lists positioned,
  headed photos (nearest frames on the shop's street side that face it, cropped to the shop with an assumed
  70 degree field of view), then the one that renders a frame at a heading (two requests aimed at the shop from
  12 blocks in front; keep requests few, its terms apply). A failing source falls to the next. Frames are saved
  under the world's `instance/fascia-frames` (gitignored; never commit them). No new provider or host.
- The only hint the designer gets is the shop's own `name` tag; no shop name is in code.
- No frame, no street front or a failed ask leaves fascia presence unknown and omits the generated
  band (`fascia_rows: 0`), with the reason in `unsure`; the dry run lists it. An unseen fascia also omits
  the band unless independently usable front shares establish its presence. `confident: false` in the
  fascia colour answer means colour uncertainty: a visible board still gets its supported rows and
  the disclosed hashed colour fallback. Door and front answers are independent. A colour name outside
  the catalogue is mapped by rgb and flagged.
- `python3 scripts/fascia_read.py --world W --way <map way id> [--spec path]` runs only this step for one
  building and prints the colour, frame ids, cost and a `spec_patch` (`signs.<label>.fascia_colour`, the
  label taken from `--spec`, read only). This is how a hand-specced shop gets a read: the CLI never edits a
  spec, apply the printed patch by hand.
- `roof_read.load` now also returns the building's `street` point, so the camera looks along the real
  front, not only the compass letter.

## Railway line features

A through railway is a named feature, `railway_<tx>_<tz>` (negative cell coordinates
use the usual `m` prefix), containing its rails, ballast, formation, side slopes
and low planting. It uses the ordinary feature journal, backup, ownership and
undo paths. Service/decor lines remain outside this mechanism; junctions between
through lines are laid by rule (below) and finished by a person.

The per-cell proposal and preparation paths check the smallest complete railway
cell extract first. They return immediately when it has no through line or when
a landed railway box already covers the whole cell. A partially covered boundary
cell can start the next box. Planning uses whole, unclipped ways for a 512 by
512 box centred on the starting cell (`railway_evidence.PLANNER_BOX`; a line longer
than that is a chain of features, each continuing the last at its recorded join; see
decision 17 in `docs/plans/railway.md`), the explicit point and road extracts (they must
cover the box plus 64 blocks), cached lidar terrain/surface arrays and applicable joins from earlier features.
There are no implicit downloads or live planning reads. Readiness for a railway
needs map query coverage, the lidar cache and the terrain baseline in every cell it
touches, but not aerial coverage (the planner reads no aerial); prepare a touched cell
for it with `prepare --cell TX,TZ --apply --evidence-only --feature railway_<tx>_<tz>`
(see `docs/cell-readiness.md`).

Create a spec from those explicit local inputs:

```sh
python3 scripts/railway_build.py --world WORLD --cell TX,TZ \
  --railway-extract PATH --points-extract PATH --roads-extract PATH
```

This writes `site/builds/railway_<tx>_<tz>.json` and refuses to overwrite an
existing spec. Then review/dry-run the saved spec with
`python3 scripts/railway_build.py --world WORLD PATH`. The same command with
`--apply` uses the normal site lock and readiness gates. A planned failure,
invalid saved geometry or conflicting line plans refuses before block writes.

The schema and public adapters live in `lib/builds/railway_feature.py`:
`kind: railway`, `name`, starting `cell`, `plans` containing JSON-able
`railway_plan.plan_line` results, optional earlier `exclude_boxes` and `modifies`. `exclude_boxes` cover exactly the columns that
landed neighbours built (their recorded plan positions, via `railway_feature.built_boxes`), not their
512 planner boxes: a feature that continued from an earlier join builds only part of its box, and the
strip it left belongs to the feature before it, which must survive a re-plan.
Each plan records rails, torch supports, torches, corridor columns, surfaces,
planting, continuous profiles, gaps and joins; `clear_to` retains the surface
clearance evidence, capped below overhead decks. The registry verifies the
saved spec rather than merely checking that its file exists.

Every straight or ascending rail is powered with a torch two blocks below it;
corners remain ordinary rails. The block immediately below a powered rail must
not fall into its torch cavity: use hidden stone where the formation is gravel
or absent, retain a compatible nonfalling road carrier, and keep the surrounding
ballast gravel. `railway_feature.place_rails` is the shared placement seam.

Railway metadata records the boxes, line ids, gap end records and outgoing joins
on the feature's build entry. A join records rail Y, direction and track index;
box cuts also record the next cell, constituent track way ids and step-spacing
history. Continuations match those members and the directed boundary segment,
because an extract can add member ways and change the aggregate line id or track
ordering. The first uncovered rail must retain the recorded boundary level. The line leaves a gap for a mapped-road level crossing, for any crossing with a
barrier, light or bell tag, and for a bridge or tunnel that carries the rail.
A footpath or private crossing with none of those tags is not a gap: the rails
stay continuous and the line lays that path's surface across them
(`railway_plan.crossing_is_feature`). A road/path bridge over
the line is overhead evidence, not a railway gap; its deck is preserved and does
not become planting. Deck heights come from `lib/sources/structure_evidence.py`
(`measured`, `inferred` or `unknown`; never the terrain beneath or tree columns
over a deck); see `docs/plans/bridges-and-tunnels.md`. The planner takes them as
`structures=` (`structure_evidence.by_osm_id`; `railway_build.py` builds them from the
road and rail extracts). A measured underside replaces the lidar surface as the
clearance ceiling. An unknown height, or an inferred one while
`railway_plan.INFERRED_DECK_USABLE` is false, becomes an `overhead` gap (end records,
`where` and `reason` for a human) and the rest of the corridor still plans. A usable
height under 5 blocks of clearance still fails.

**Join pin.** At a `crossing`, `bridge` or `tunnel` gap the planner pins the join
formation to the lidar terrain: the level at each abutting rail equals the terrain block there
(deviation 0, so the deck is flush with the approach ground), and the formation stays flat at that
level for `railway_plan.RAIL_JOIN_PIN_RUN` (16) rail cells away from each abutting rail, so no unit
step falls in the approach. Beyond that the solver is unchanged: steps at least `RAIL_MIN_STEP_RUN`
cells apart, only on straight cells, within `RAIL_MAX_DEVIATION` of the terrain. The terrain is not
followed cell by cell over the run (lidar flickers by a block over a few cells). The pin may move the
last unit step earlier, to the previous straight run, and the formation can then sit up to a block
above ground for that stretch; that is the cost of a flush deck. `overhead` and `junction` gaps are
not pinned. Each pinnable gap record carries `join_pinned`. It is false, and the line is left free
there, when the abutting banks differ in height (the formation is constant across a gap), the pin
conflicts with another gap's or an incoming join's level, or no profile can hold the pins and the
step spacing; the crossing builder's `DeckStep` guard still applies. Lines planned before the join pin existed keep
their recorded levels until re-landed. When no straight cell exists for the unit step at all (a pure diagonal
staircase), the planner regroups one six-move window of the staircase so three equal moves run together and the
step sits there (the gap carries `join_stagger`, the track `stagger`, and the dry run says how many cells
moved and how far from the mapped line, at most 2 blocks). Only when no such window exists does the gap stay
`join_pinned: false` with reason `unreachable`.

An unpinned gap also carries `join_unpinned`: `reason` (`banks_differ`, `incoming_join_level`,
`other_pin` or `unreachable`), a `detail` sentence, and `banks` and `deck`, the terrain and formation
levels at the abutting rails, so the dry run shows how far off flush the deck is. `unreachable` is the
diagonal case: an incoming join fixes the formation at a level other than the pin, and the unit step can
only sit on a straight cell (four collinear cells on one axis; a rail cannot ascend along a diagonal
staircase). Before giving up, the planner shortens the flat run (`RAIL_JOIN_PIN_FALLBACK_RUNS`: 8, 4, then 2
cells, longest that solves) so the step can sit on the nearest straight cell before the abutment, and the
gap is then pinned and carries `join_pin_run`; the dry run line says the flat run was cut. Only when no straight
cell lies before even the 2-cell pin and no staircase window can be regrouped (above; for instance the crossing sits
on the staircase itself) is the gap `unreachable`: it is
planned free and the crossing builder or a person finishes it. A feature planned before gap levels were solved keeps its recorded
levels (a deck a block under the banks) until re-planned and re-landed. `railway_build.py` prints one line per
pinnable gap (pinned, or why not) and the planned position count against the earlier landed entry of
the same feature name; a re-plan with fewer positions prints `SHRUNK RE-PLAN`, and `--apply` refuses it
unless `--accept-shrink` is given.

**Junctions.** Where line plans in one feature share rail columns, the planner
(`railway_feature.plan_feature`, using `railway_plan.junction_gaps`) keeps the main
line's rails: main is the plan with more tracks, then more rail columns, then the
lowest `line_id`. Every other claimant of a column loses it, including a column that
three lines share (the best ranked of them keeps it). Each side track's lost rail
columns, plus any surviving rail run shorter than `railway_plan.JUNCTION_MIN_RUN`
columns that has nothing to connect to (junction gaps or a dead end on both sides;
runs beside a box join or a structure gap are kept), become a `junction` gap: `source`
is the main line's id (joined with `+` if several), `where` is its first column, and
`ends` carry rail Y, direction and track index like every other gap. The side line is
re-planned with these gaps, so its profile, ground and planting already leave them
empty. Columns that corridors write differently go to one owner (`share_footprints`):
the plan with a rail there, else the main line. Fails loudly, with coordinates, when
an overlap covers a box join or a line lies wholly inside the others. `build()` keeps
refusing hand-made specs whose plans still share a rail column or write a shared column
differently. Metadata lists each junction gap under `junctions` (side line, main line,
`where`, `last`, ends) so a person can find and finish it.

**Box edges.** A join is live until its next column lies inside a landed box; only live
joins lead a feature, two live joins of one track in one box (a hole between built features) and
a track that meets an earlier box with no recorded join are refused (a hole shorter than the box cannot be fixed by another start cell: it is for a person), as is a track that leaves the box and re-enters it (choose a start cell whose box holds the whole bend). A structure gap wholly inside
the box is recorded as above; one wholly outside is the neighbour's; one that starts at the cut
after a join is the next feature's, with the earlier feature's last rail as its first end record
(`from_join`). A gap that straddles the box edge, or ends on the last inside column, fails
loudly with the edge coordinates, as does a junction over any cut other than an incoming join.
Choose another start cell (`railway_build.py --cell TX,TZ`; the box is the cell centre plus or
minus 256) so the box holds the whole gap or junction. A junction gap touching a structure gap is
one `junction` stretch for a person.

The feature reserves every written footprint column from later ground, trees
and decor, including cuts below the old terrain. Ground must not refill above
buried rails; trees and decor must not place into that footprint. These
reservations and coverage marks are derived from active landed journal entries,
so ordinary whole-feature undo clears them while retaining the planned feature.

Applies request sparse structure-backup tiles, each at most 128 blocks per edge,
without changing legacy backup defaults for other builders. Undo checks the
recorded prior blocks against all tiles; interrupted tiled rollback restores only
the journalled positions, preserving unrelated blocks inside a tile. Readback
rescans the plan and retries only mismatches, at most twice within the same begun
entry and original backup. A persistent miss fails and leaves the entry available
for normal recovery. `element_undo.py` and recorded-builder `reapply_feature.py`
use the same feature paths.

## Crossing, bridge and tunnel features

A level crossing, a bridge and a tunnel share one spec header. The saved file
is `site/builds/<kind>_<tx>_<tz>_<n>.json` (a negative cell coordinate uses the
usual `m` prefix). `n` numbers the features that start in one cell. The schema
and the builder live in `lib/builds/crossing_feature.py`.

```sh
python3 scripts/crossing_build.py --world WORLD PATH
python3 scripts/crossing_build.py --world WORLD PATH --apply
```

The header is `kind` (`crossing`, `bridge` or `tunnel`), `name`, `cell`, `n`,
exactly two `abutments`, and `evidence`. Each abutment names one landed line
feature and the join records it must already hold: `line_id`, `source` (the
crossing node or the bridge/tunnel ref), and `ends` with track index, the rail
cell `at`, rail `level` and `direction` into the gap. An end may carry its own
`source`, which overrides the abutment's: one road over two tracks has one map
node per track, so a single spec lists both tracks. The evidence map holds
the tags the flags are checked against. `evidence.frames` holds the Street View
frame ids for a later design; it may be empty in a synthetic spec.

The builder reads those ends from the landed line features
(`crossing_feature.read_joins`). It refuses, exit non-zero, and writes nothing
while either abutment's feature is missing or undone (`NotReady`). A present
feature whose recorded end does not match the spec is rejected the same way:
nothing is written. Both ends may belong to one line feature. Bridge and tunnel
stop there. Their geometry is not built.

A crossing spec also carries `road` (way ids, a ground surface kind, and the
columns to pave), `tracks` (ordered columns that connect the two ends of each
track), and equipment only where the evidence tags say so. `barrier`, `light`
and `bell` each repeat the tag value as `flag`. Barrier block ids are `blocks`
(`bar`, `post`, or any part a position names). Light and bell each carry one
`block`. Positions are explicit. Block ids are checked with
`block_reference.known_block`; a barrier-vocabulary kind such as `iron_bars` or
`plank_fence` resolves through `barrier_vocab` instead of a private table.
There is no default style: a missing flag places nothing, and a flag that
disagrees with the recorded map tag is rejected.

The crossing lays the road surface across the rails at the recorded level, then
places rails with `railway_plan.rail_rows` and `railway_feature.place_rails`
(powered straight cells, torch two blocks below, plain corners). It journals
the footprint, asks for a tiled structure backup, read-back with retry, and
undoes as one feature. Only a mapped road, or a crossing with a barrier, light
or bell tag, is this feature. A plain footpath crossing is the line's job, as
above.

**Crossing levels.** The deck is the block under the recorded rail level (road
surface flush with the rail head), and it must also meet the approach road: the
builder reads the lidar ground beside the road columns, prints the deck level,
rail level and step per edge in the dry run, and refuses (`DeckStep`) when the
deck is not flush. Never hand-edit a crossing to hide a step. A step means the
abutting line was laid off the terrain at the gap (join formation below or above
ground); lines planned since the join pin existed pin the join to the terrain (see Join pin), so
re-land an older line to fix it at that gap, or record the owner's decision with
`road.accept_step` set to the measured step.

## Structure plans (bridge, footbridge, viaduct, culvert, tunnel)

`lib/builds/structure_plan.py` is the pure recipe planner behind the bridge and tunnel feature
(draft follow-up B in `docs/plans/bridges-and-tunnels.md`; [ADR 009](../docs/adr/009-structure-features.md)
and its structure-complex amendment). It writes nothing: it turns `structure_evidence` records,
parameters, terrain and (for rail) the line's recorded join ends into a JSON-able plan, and its
integration into a journalled feature is follow-up C.

```python
plan = structure_plan.plan_structures(structures, terrain, rail_ends=ends, params={...}, cell_size=128)
```

- **Complexes.** Members that touch in 3D (blocks touching or overlapping), or two structures of one
  carrier meeting end to end, are one complex (`complexes[].id` `complex-<lowest way id>`).
  Plan-view overlap on different layers does not join. The route or water crossed is not a member; its
  clearance is `clear_under`. A lone structure is a complex of one. A joined end gets no approach, and
  the lower end of a route join is raised so both decks share a level (reported as a fallback).
- **Reads stay per member.** Each member has its own recipe (`beam_bridge`, `footbridge`, `viaduct`,
  `tunnel`, `culvert`, from the evidence form or the member's `recipe`), `params`, `level`,
  `fallbacks`, `inferences` and `failures`. Parameter names are checked (`KNOWN_PARAMS`) and block ids
  go through `block_reference.known_block`.
- **Levels.** Measured and inferred deck heights are used (inferred is labelled); an unknown height
  is set from the abutment ground and the air needed over each crossed route (`UNDER_CLEARANCE`:
  road 5, rail `RAIL_CLEARANCE`, path and water 3, taken from the crossed route). A deck is only
  raised, never lowered, and a raise over a measured deck is reported. A rail-carrying structure
  takes its level from the recorded ends and fails as not ready without them; `rail_rows` lays the
  rails, torches and supports.
- **Fallback, then failure.** A long unsupported span thickens the deck, a tunnel that cannot reach
  its cover drops one block of cover at a time, and a pier with no clear position is omitted, each
  reported. Otherwise the member fails with a location and conflict (no terrain, deck buried, approach
  longer than `approach_max`, no cover, rail ends disagreeing), carries no blocks, and independent
  members still plan.
- **Split out.** A member given `split_out: True` keeps every block it would own (the other members drop
  the duplicates), lists the members it `requires`, and its `joins` record level and direction.
  `shared` lists the positions each non-split member dropped.

## Structure features (bridge, footbridge, viaduct, culvert, tunnel)

`lib/builds/structure_feature.py` journals a structure complex (follow-up C of
`docs/plans/bridges-and-tunnels.md`; [ADR 009](../docs/adr/009-structure-features.md) and its
structure-complex amendment). The spec is `site/builds/structure_<tx>_<tz>_<n>.json` (negative cells use
the `m` prefix): `members` (each a `structure_evidence` record, optional `recipe`, `params`,
`split_out`, and for a rail-carrying member exactly two `abutments` in the crossing form), shared
`params`, and the `join_pins` and `build_alone` fields that splitting writes.

```bash
python3 scripts/structure_build.py --world WORLD site/builds/structure_0_0_1.json            # dry run
python3 scripts/structure_build.py --world WORLD site/builds/structure_0_0_1.json --apply
```

- **One feature, many cells.** The whole complex is one named feature across every touched cell, applied
  under the site lock with a tiled structure backup, read-back with retry, and one undo
  (`site_kit.undo`) that restores the whole complex, including covered-cell markers. Persistent
  read-back failure leaves the entry unlanded and reports the positions.
- **Readiness.** A rail-carrying member refuses with nothing written (`NotReady`) until both abutting
  line features have landed and their recorded gap ends match (rail Y, formation one below). A member
  split out of a complex refuses until each neighbour feature has landed, unless the spec sets
  `build_alone` with a reason. A member the planner cannot make usable refuses with its location.
- **Split out.** `structure_feature.split_member(raw, member_id, n, ground)` returns the remaining spec
  and a split-out spec. Both record `join_pins` (neighbour, kind, cell, direction as a facing word,
  level for route joins). A route join builds at exactly the recorded level; a recorded level the
  clearance would exceed refuses ("cannot be lowered").
- **Ownership.** Solid blocks are owned in three dimensions by the journal. Clear air (headroom,
  cuttings, bores) is written, and the air over a crossed route (`clear_under`) is protected but never
  written, because the crossed route's blocks live there. Air writes never own positions in the journal,
  so the entry's `protected_air` meta lists them and `layer_common.neighbour_owned_states` adds them
  for ground, trees and decor. Ground stays under a bridge and over a tunnel; crowns outside the volume
  are kept. Trees cleared from the volume are not restored by undo; re-run the trees pass.
- **Readiness and the cell plan.** A structure needs map and lidar evidence but not aerial coverage
  (same rule as a railway feature): its planner reads mapped ways, lidar terrain and surface
  and the crossed routes' records. Put the saved complex on its home cell's plan first:
  `python3 scripts/cell_registry.py --world WORLD note TX,TZ --kind plan_feature --ref structure_TX_TZ_N --body "<label>"`
  (only a canonical structure name on its own home cell is accepted), then prepare each touched cell in
  feature scope: `prepare --cell TX,TZ --apply --evidence-only --feature structure_TX_TZ_N` for neighbours
  and `prepare --cell TX,TZ --apply --feature structure_TX_TZ_N` for the home cell.
- **Registered everywhere builders are.** `structure_build` is a builder name (provenance and reapply),
  and `registry_verify` validates `structure_*` specs.
