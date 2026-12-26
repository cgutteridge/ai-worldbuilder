# Houses and terraces

Read before any house or terrace build. Roof and fabric rules:
`rules/craftsmanship.md`.

## Live path

Every house feature apply uses **`scripts/house_build.py`** with a JSON spec at
`site/builds/<name>.json`. Dry run unless `--apply`. Non-house building masses
(halls, sheds and other non-house masses) follow `rules/feature-builds.md`.
Both builders accept the optional `evidence_reads` table and print evidence
handback lines described in `rules/feature-builds.md`. House door positions are
guessed by the house builder; reading a street photo does not make those generated
positions measured. No-door and dropped-window warnings do not block ready.

For inspection, `--plan-only` builds and prints the summary without calling apply
(even dry apply) or writing a preview PNG. Repeat `--column X,Z` to print planned
states and earlier real owners in selected columns, including neighbour fringe
cells preserved by the ownership filter. Use `--column=-2,-3` for negative coordinates.
`--compact-windows` folds the per-face window report into one count line; counts
are face candidates, so a shared corner can count on both faces. Missing door-frame
pieces are printed individually. `--plan-only --allow-missing-door-frames` continues
past those pieces for inspection; ownership and other guards still apply. This flag
cannot accompany apply and does not authorize an unframed live build.

View, edit and look up specs with `scripts/site_spec.py` (`show`, `set`, `find`,
`schema house`; [commands](feature-builds.md#viewing-and-editing-specs)), not inline scripts.

Spec keys (full list in the `house_build` module
docstring):

- `name` — plan / cells-record name
- `ways` — `{osm_way_id: label}` footprints to build
- `covers` — `{label: {material, height?, post?}}` open roof over `building=roof` ways under that
  label (porch, awning); no roof or group for the label. See `rules/feature-builds.md`.
- `roofs` — `{label: roof_material}` (e.g. brick, mud_brick, deepslate_tile).
  The same flat(ish)/pitched rule as features: rise/run up to 1 in 2 may be
  any full block or slab in `config/roof-materials.json`; steeper than that
  needs a triad (full block, slab and stairs). See `rules/feature-roofs.md`.
- Stair shapes: every stair in a house or feature plan, a roof stair or a step, is given its
  shape at the end of the build from the stairs beside it at the same height in the plan and in
  the world, whatever their material (`roof_geometry.align_stair_shapes`). The dry run names
  earlier stairs in the world that this plan's stairs will retarget. The apply readback ignores
  stair `shape` because the game rewrites it, so after an apply check the world with
  `python3 scripts/roof_lint.py --world <w> --live <build>`.
- `roof_fit` — optional `{label: "columns"|"octant"}` (default `columns`). `octant`
  designs a pitched roof over a rectangular footprint as a solid volume of half-block
  cells (each block is 2 x 2 x 2), with the surface a plane through the footprint's fitted
  rectangle, then fits each block to the closest of air, full block, bottom or top slab and
  bottom stair (four facings, five shapes) by cells matched. A stair's corner shape comes
  from the same-height neighbour rule inside the fit, whatever the stair material, so
  corners come out of the design. Only the rim (the outermost overhanging columns, with an
  open side) is limited to one block layer with nothing under it; full blocks are allowed when
  closest to the designed surface, alongside bottom-half slabs and stairs; columns in a notch of a
  rotated outline are fitted freely. It needs `roof_pitch` above 0.5 and `mode: each`. A
  footprint that is not close to a rectangle, or a fitted ridge that would jog, falls back
  to `columns` with a printed note. The dry run prints how many half-block cells it missed.
  Column roofs also use the slope stair rule by default: on rectangular hips an interior
  stair must face uphill on the designed continuous surface, before half-height snapping. This removes
  terrace stairs that face across a level or downhill plane. Rim stairs stay; irregular footprints
  without a rectangular fit retain their heightfield stairs. Flatish roofs at pitch 0.5 or below stay
  unchanged.
- `roof_pitch` — optional `{label: rise_per_run}`, finite numbers from 0 to 1.
  Missing labels default to 0.5. At or below 0.5 the existing half-block slab
  rings remain unchanged; above 0.5 the roof rises inward at the supplied ratio,
  snapped down to half-block heights, with stairs, explicit corner shapes,
  solid underlay and slab or opposed-stair ridge caps. The overhanging eave
  ring starts at wall-top level as a bottom slab (shallow pitch) or a stair
  (steep pitch), with no full block under it. A footprint that is a rotated
  rectangle (drawn square to an angled road: at least 3 degrees off the grid and
  filling 75% of its fitted rectangle) takes its pitched heights from the fitted
  axes, giving a straight ridge with hips; other shapes use the grid edge
  distance. If the rotated roof would step its ridge sideways (about one in ten
  sizes), the roof falls back to the grid distance, so it never refuses a roof the
  grid distance would plan. Full-only flatish
  materials use full blocks instead of inventing a slab variant. Pitched
  materials without a catalogue triad are refused with shared suggestions.
  `mode: group` labels must have equal effective pitches; the first label's
  material covers the shared roof, as before. Different pitches need `mode: each`.
- `groups` — `[{nos, mode: each|group, front: N|S|E|W}]`. For a hand terrace
  spec, use `mode: group` for a connected run of houses that share roof family
  and pitch (one ridge along that run). Start a new group where family or pitch
  changes, or where the floor step under a shared floor would bury more than
  one storey (3 blocks). Semi-detached and detached stay `mode: each`.
- `walls` — optional `{label: "<block>"}`: wall material per house (default bricks), one of
  `house_build.WALL_BLOCKS` (concrete, terracotta, planks, bricks and plain stones; no partial,
  falling, block-entity or hazard blocks). Attic backing and the gable triangle follow it; chimneys stay brick. A party wall takes
  the block of the earlier-listed house.
- `gables` — optional `{label: [{"at": "left"|"centre"|"right", "width": 3..15}]}` front
  gables (defaults centre, 5), left and right as seen from the street, wall flush with the
  front. They take the house's `roof_pitch`, never rise above the main ridge and need
  `roof_pitch` above 0.5, `roof_fit` columns and no body dormers. A width over the house's
  is narrowed. The ridge-jog guard judges the main roof under the gables; a later
  `roof_lint` of the journal plan may still list the gable seams.
- `modifies` — earlier builds this plan may overwrite (explicit list;
  `site_kit.apply` refuses cells owned by builds not listed here). House and feature
  planning preserve up to four differing block positions owned by other builds,
  allowing a small neighbour roof fringe. Greater loss refuses before apply and
  names each owning plan and its `element_undo` command. Intentional overlaps must
  name the earlier plan in `modifies`; those positions remain in the new plan.
- optional: `floor_min`, `step_max`, `ledge_stair`, `door_frame`, `keep_edits`,
  `notes`

Write the spec from **this** run's evidence (footprint ways, lidar storeys/roof,
Street View / aerial frontage). Do not copy a peer spec or a per-run build
script.

Doors and windows on angled walls (#724):

- Every house gets a front door wherever a wall cell can take one. A cell takes
  a door when the main room is directly behind it, or, on an angled wall with no
  such cell, when the enclosed wall column behind it can be cleared into that
  room (the feature builder's rule, shared). With none on the front, the builder
  tries the other faces and prints `door on face`; it warns by house number only
  when no wall cell at all can take a door. A missing jamb on an angled wall is
  built in the wall material (`door_frame: false` skips this).
- Windows follow every-other-column rhythm on glazeable columns only. Corner
  piers are not intended glass, so they are not reported as drops. On a
  stepped face, a two-column tread whose rhythm falls on the corner glazes its
  flat column instead, and a face that would otherwise have no glass takes
  another glazeable column. Straight faces keep the plain rhythm.

House only: no gardens. Lawn is GROUND; trees/shrubs TREES; fences, sheds,
planting DECOR.

## Evidence and layout

- The image identifies zones (hipped front, flat rear extension, bin store); lidar supplies highs,
  lows and flats. A model reads the image per building and builders do the geometry. Keep it
  general, with no street- or shop-specific code, and check ONE building in game before a row.
  The owner's overhead reading of a property is the reference when judging read against build.
- One build for the whole run on the street (shared frontage, roofs, party
  walls), not a separate apply per pair.
- Party walls: squared columns, pitch 4 or 5 so the row keeps the real ~4.5 m
  frontage. Pick wall x's at the midpoints between map centroids and round;
  each house centre should land within ~1.5 of its map centroid.
- Front from evidence / map front edge; floor height from pavement at the
  door (see lidar ground Y).
- Door side alternates in pairs when the street photo shows it; label `hint`
  if unseen.
- Roof material per house from the image read when that read names a family
  (`roofs` in the spec); otherwise the class or district default. Name the roof
  **type** first (`red_clay_tile`, `grey_slate`, `grey_tile`, `brown_tile`,
  `weathered_copper`, `flat_deck`); `roof_type_blocks(<type>)` in
  `lib/builds/roof_material.py` gives the family and alternates (see
  `rules/feature-roofs.md`). The catalogue maps a type to blocks by how they look:
  `red_clay_tile` is cinnabar brick (deep red), `weathered_copper` is the green
  oxidised copper. Copper is a choice from the aerial, never a default for a street.
  A typology terrace does not invent pair alternation from the class
  `terrace_roofs` list; that list stays for other readers.
- Find terrace ends first: `.venv/bin/python scripts/aerial_annot.py x0,z0,x1,z1 out.png`.
- Plot angle: `python3 scripts/geo.py slope --bearing …` or `--points x0,z0,x1,z1`
  (snaps via `geo.snap_slope`). Frontage pitch: `geo.py party --bbox …`.
- Pass every earlier build that touched the plots in `modifies`.

## Explicit rear extension (opt-in)

`parts` supports one named `rear_extension` per parent in `mode: each`, without
an existing `body` recipe. It partitions in-way columns out of the main roof or
adds outside-way columns. No part inference or legacy recipe/default changes.
Only a **flat full-block roof**, with explicit material and `wall_height` 3 or 4
blocks above the original parent floor, is supported. Pitched/lean-to joins,
multiple parts, terrace-body combinations and ambiguous rear intersections are
omitted with a refusal. The main roof uses the existing planner, material,
pitch and fit on the resolved main body; its eave datum and parent floor do not
change to the lower part's height.

Synthetic coordinate example (not a place design):

```json
"parts": [{
  "name": "rear", "parent": "A", "kind": "rear_extension",
  "polygon": [[2,10], [6,10], [6,14], [2,14]],
  "wall_height": 3, "roof": {"kind": "flat", "material": "brick"},
  "connection": [[3,9], [3,10]],
  "evidence": [{"source": "source identifier", "date": "source observation date",
    "supports": ["outline", "height", "parent", "rear", "connection"]}],
  "unresolved": []
}]
```

The caller supplies an evidenced outline, parent, rear position, height and
internal connection. References need source, date and supported attributes;
nonempty `unresolved` means omit. The two connection columns are adjacent
`[main, part]` columns crossing opposite the parent's `front`. Both need full
interior clearance in the combined footprint. The part must lie
behind the connection's rear plane and its centre must be behind the main
body's centre. The main body may have other rear projections; this does not
assume a rectangular or convex parent. Parts crossing forward of their
connection are refused. Both resulting column sets must remain connected.

Cached DSM must cover every part column within one block of the specified roof
Y (whole-block sampling allowance), with the main connection column at least
two blocks higher. The part roof must be below the main eave. Missing/nonfinite
heights or conflicting heights refuse the whole request, rather than trimming
an uncertain polygon. These checks validate supplied geometry; they do not
establish that source evidence resolves an extension. A map outline alone is
insufficient. No new imagery or live judgement is required by the tool tests.

Neighbouring map ways/fringes, overlapping requests and other feature ownership
refuse the whole part. Added columns must preserve the build's home cell.
Original footprint and all requested part input cells are stamped, including
refused cross-cell requests. Accepted geometry enters the same clearing,
footprint, clash and `modifies`/apply/undo path under the original build name.
Internal ground-storey shell faces are suppressed; the explicit connection is
kept open, and upper main walls close above the lower roof. This mode adds no
external extension door, windows or other details. Existing front-door planning
continues; the guessed rear door is omitted when a part is accepted.

Dry runs print each requested name, accepted/refused status, evidence,
refusal reason and omitted details as `house part` JSON. The same reports are
available on `plan.part_reports` and journal metadata `house_parts`. A refused
part leaves the parent's legacy block plan intact. No `parts` retains the
byte-equivalent legacy plan.

### `junction`: evidenced roof-overhang band (house_build only)

A part row may carry an optional `junction` object. Only the key opts in; without
it every plan, report and refusal is unchanged. It declares explicit columns
directly behind the parent's rear edge whose observed main-height surface is the
parent roof's own eave overhang, with the ground storey continuing the low room:

```json
"junction": {"kind": "roof_overhang", "columns": [[x, z], ...],
  "evidence": [{"source": "...", "date": "...",
                "supports": ["extent", "surface_height", "roof_overhang", "low_room"]}],
  "unresolved": []}
```

The caller must hold evidence for all four supports; the tool cannot tell an
overhang from a wall. `unresolved` must be an empty list. Missing, malformed or
unresolved input refuses the whole part before any height is read. Limits: kind
`roof_overhang` only, 1 to 64 unique integer columns, one connected band touching the part, at most
the parent's rear-edge width, one column deep (a notch needs a rear-edge column
beside it and a second parent neighbour), behind the parent mean, outside
foreign, fringe, other-house and feature-owned columns, home cell unchanged,
every connection column with full N8 clearance. Part columns keep the
low-height rule; band heights must be finite and between `floor + height + 2` and
`eave + 2`. The band gets low-room floor, air and walls only; the parent roof,
datums, material, fit and `own` are unchanged and no wall or high mass is added.
After roofing, the parent's own roof must cover every band column within one block
of the observed height; otherwise the build is replanned once without that part
(reason `main roof does not cover junction band; omitted`). `roof_fit: octant`
parents, the feature builder and group/terrace paths refuse. Reports gain
`junction_columns`, `junction_kind` and `junction_evidence` only when opted in.

If something looks wrong, fix the **spec** (or `house_build.py` if the bug is
shared) and re-apply the same build name. Never stack `_b`/`_c` patch builds.

Verify: readback, `osm_footprints.py check`, walks door to first floor and
door to back garden for every house, contact sheet (photo camera, front 3/4,
rear, top).
