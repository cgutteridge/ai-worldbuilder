# Non-house building features

Read before any hall, shed or odd-mass building feature (not houses or
terraces). Roof and fabric rules: `rules/craftsmanship.md`. Houses stay on
`rules/house-builds.md` (the house build path).

## Topic files

Read this core file, then only the topic files the feature needs.

| Work | Read |
| --- | --- |
| Any roof: `roofs`, `zones`, `roof_parts`, roof lint, roof colour evidence | [feature-roofs.md](feature-roofs.md) |
| Shop fronts: `signs`, fascia colour from street imagery; `sign` detail rows on any building | [feature-signs.md](feature-signs.md) |
| `details` (greeblies, dormers, chimneys), `parts`, `passages`, `volumes` | [feature-details.md](feature-details.md) |
| `roof_read.py` roof volumes, `typology_spec.py` rows, split runs, `--replan` | [feature-reads.md](feature-reads.md) |
| Railway, level crossing, bridge, tunnel, structures, floor/door join pins | [feature-rail-structures.md](feature-rail-structures.md) |

## Live path

Every non-house building feature apply uses **`scripts/feature_build.py`** with
a JSON spec at `site/builds/<name>.json`. Relative spec arguments resolve against the explicit
`--world` checkout, independent of cwd; absolute paths remain supported. Applies
record builder kind/path in journal metadata. Reapply runs the current recorded
builder with current inputs; it does not reproduce historical blocks exactly.
`python3 scripts/reapply_feature.py --world <world> <name>` validates and dry-runs;
`--apply` owns one lock through validation, undo and rebuilding, including the
[layer sequence](../docs/agents/world-and-live-commands.md#layer-sequence-around-a-reapply)
for ground, trees and decor under the footprint. Before undo it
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

A dry run of either builder prints a brief report: warnings, gaps and counts, with window and
glazing lines folded per building. The whole report is in the world's
`instance/dryrun/<spec>.txt` (the run before it in `<spec>.prev.txt`); search that file for a
detail, or pass `--full` to print everything.

## Join pins

A neighbouring station, structure or other feature can pin a building's floor or door level
(`join_pins`, `building_join_pins`, `build_alone`). When a neighbour pins the building, or this
feature publishes pins, read [join pins](feature-rail-structures.md#building-floor-and-door-join-pins).

## Evidence handback lines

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
spec notes. See [the street-photo gate](#when-a-building-has-no-usable-street-photo)
for when that absence blocks apply. Omit `--frames` (or use the existing design
route) to retain legacy missing/unrecorded fields.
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

## When a building has no usable street photo

For an existing standalone non-landmark plan, use the mapped footprint and checked aerial
evidence. Set `evidence_reads.<label>.street_photos` to `[]` and record why no frame was usable
in the spec `notes`. Cite the aerial in `front_aerial` if it verifies the chosen front. Run
`python3 scripts/feature_build.py --world WORLD site/builds/PLAN.json` and include the
`street photo absent (none read)` line in the handback. Follow the normal
[live path](#live-path) after the dry run passes and the owner approves the apply.
Landmark apply has a [separate street-level check](building-review.md#landmark-street-level-check-tier-a)
with two documented paths, recording owner-supplied street evidence or using the reasoned override.

A spec with two or more walled buildings requires a completed street read for each. If usable
frames exist, read the full run with `python3 scripts/typology_spec.py --world WORLD --full --ways ...`.
The command prints the candidate spec for review. Save the reviewed spec under the planned ID
before rerunning the feature dry run. Under `UNATTENDED`, the command skips reads by default.
Use `--read` only under the model limit in the [row-read rule](feature-reads.md#row-read-typology-specs-read-each-building-on-its-own).

If a member has no usable frame, record the member and reason in the handback and leave the
combined plan blocked. `--no-street-read` skips acquisition and reads while leaving the gap.
Live apply refuses before journal begin and reapply refuses before undo. A one-building spec
under the combined plan ID would leave the other members unbuilt.

If the owner chooses to omit the entire planned feature, dismiss it in its home cell.
Include the owner's decision and the evidence gap in `REASON`.

```sh
python3 scripts/cell_registry.py --world WORLD dismiss-feature --feature PLAN --reason 'REASON' -- TX,TZ
```

Any landed build stays in place. A later preparation can propose released buildings in a new
combined plan under the [cell readiness rules](../docs/cell-readiness.md#combined-non-house-plans).

## Viewing and editing specs

Use `scripts/site_spec.py` rather than inline scripts or reading builder source. It covers house and
feature specs; `<spec>` is a name under `site/builds`, a path, or (for `show`) a quoted glob.
`set` writes only plain files under the world's `site/builds`, never a symlink.

```sh
python3 scripts/site_spec.py --world W show <spec>                        # brief summary
python3 scripts/site_spec.py --world W show '<glob>' -k 'groups.*.front'  # values at paths
python3 scripts/site_spec.py --world W find <way id>                      # which specs use a way
python3 scripts/site_spec.py --world W set <spec> roofs.A.material=brick 'notes+=why' --unset zones.A
python3 scripts/site_spec.py schema feature roofs                         # keys; also house, facade
```

`set` checks the result with the builder's own loader before writing and leaves the file untouched on
refusal (`--dry-run` only checks). The build dry run is still the full check.

## Spec keys

This file is the spec reference; `lib/builds/feature_spec.py` validates these keys:

- `name` — plan / cells-record name
- `ways` — `{osm_way_id: label}` footprints to build
- `storeys` — `{label: int >= 1}` clear storeys (each 3 blocks high); with
  `zones`, this is the facade storey grid count (openings still use
  `STOREY_H=3` from the median-ground datum)
- `roofs` (required), optional `zones`, `roof_parts`, `roof_rules` — roof kind, material, edge, stairs, finish,
  lidar plateaus and fitted surfaces: [feature-roofs.md](feature-roofs.md).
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
- optional `parts` — explicit rear extension on a feature-path parent: [feature-details.md](feature-details.md).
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
  built); door floor y follows outside ground + `floor_offset` for the transition, capped below the roof so both leaves and lintel fit. A two-leaf door has one floor, at the higher of its two sides (#669). Built work overhead, such as a neighbour's roof cover, is not read as outside ground and the door's clears never cut it (#795). Missing outside ground falls back to lidar floor. A rule-built shopfront (glass, door, fascia) stands on the outside ground when that is above the column floor and the band still fits, so a footprint whose median ground sits under the pavement no longer sinks its door. The live rim never sets shell height. The old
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
  Mapped entrance roofs are built in the building's feature. Each `building=roof`
  outline of useful size (4 or more columns outside walled buildings) is listed as
  its own `kind: roof` candidate and plan id, straight after the building it
  touches; one build whose `ways` include both satisfies both plans, and a roof
  not wanted is dismissed alone (the ground then takes its columns). Add the
  `building=roof` way to `ways` under the owning
  building label and reference its numeric ID string in `awning_like.way`,
  for example `ways: {"99": "A", "100": "A"}` and an entrance on `A` with
  `awning_like: {"kind": "covered_area", "way": "100", "height": 6}`.
  If that building is already built, give the roof a spec of its own (below).
  A roof with no entrance under it, including a free-standing one, takes a
  `covers` row instead: `covers: {"A": {"material": "oak_planks", "height": 3}}`
  over the roof ways labelled `A`, which get no `storeys`, `roofs` or group. It is
  one roof layer (bottom slab where the material has one) with wall-material posts
  near the outline's corners, none against a wall (`post`: another block or
  `"none"`), and the massing under it cleared. A spec of `name` (the roof's plan
  id), `ways` and `covers` only is a canopy build; `house_build` specs take the
  same `covers` key for porches. An earlier feature's blocks stay; a decor shed on
  the outline is refused with its undo command. A roof reads as built only from a
  build whose refs name it, so a neighbour's eaves never satisfy it.
  The mapped polygon (including holes) supplies the cover footprint; omit
  `depth` and `width` for this form. Kind must be `awning` or `covered_area`;
  mapped roofs do not infer posts. Roof ways add no shell, floor or foundation,
  and do not hide the main building's entrance wall. Building-mass and foreign
  building columns remain protected, and normal journal ownership filtering
  still applies. A listed roof way with neither a `covers` row nor an entrance
  reference is refused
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
  windows from rows too. On a two-column tread the flat column takes the window and the corner
  column stays a pier. A row with an explicit `rhythm` keeps it per run.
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
- optional `signs` — shopfront and street-face sign options: [feature-signs.md](feature-signs.md).
- optional `details` — roof and facade greeblies from the aerial and street photos:
  [feature-details.md](feature-details.md).
- optional `exclude` — per-label boxes cut out of that label's map footprint,
  `{"wing": [[x0, z0, x1, z1], ...]}` (inclusive block coords). Use when the
  vector outline is larger than the real building (lidar shows open ground, or
  separate houses, inside it). Clips only the named label; clipped cells are
  not treated as another building's footprint. Dry run still prints the
  footprint counts, so check `cover` after clipping. It cuts the full height, roof included; for a passage
  under a roof use `passages`.
- optional `passages` (through-passages under the roof) and `volumes` (masses outside the map way):
  [feature-details.md](feature-details.md).

## Writing and checking the spec

Write the spec from **this** run's evidence (footprint ways, lidar storeys/roof,
Street View / aerial). Do not copy a peer spec or a per-run build script. Do
not extend `house_build` for odd shapes. Prefer `zones` over a custom
`site_kit` script when one way has several roof plateaus.

Designer / builder models: name both before writing the spec
(`rules/build-roles.md`, `python3 scripts/build_roles.py --world <world> show`). The JSON spec
is the hand-off when designer and builder differ; the builder applies with
`feature_build.py` and does not redesign massing from scratch.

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
