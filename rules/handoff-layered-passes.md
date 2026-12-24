LAYERED PASSES AND MASK UNDO
Tool-repo rules (ai-worldbuilder/rules/handoff-layered-passes.md).
Written 2026-10-14; cell-journal cut-over 2026-10-21. Pass order for empty-world refine;
ring focus and holds live in the active world's **registry/** (journal views: marker + hold).
In-flight applies are `begun` journal entries; mess-in-a-cell → `cell_registry.py reconcile`.

------------------------------------------------------------------------
1. PASS ORDER (per cell, in this order, never out of order)
------------------------------------------------------------------------
 The four kinds below are the cell's Elements (GLOSSARY): feature, ground, trees, decor —
 lasting physical place content, not lidar ghost. Layered passes are ground/trees/decor
 plus the required labels entity layer; labels do not become a fifth Element.

 1. MAJOR FEATURES — buildings, and anything large that gets its own thing:
    bridges, tunnels, other big structures. Each is its own build with its own
    undo (see §4; ADR 004). Not mask-undone.
 2. GROUND — redo every ground-level block not covered by a major feature.
    Includes the above-ground strip of all non-air blocks not owned by a neighbour, because trees and decor may only
    go on air. Clipped to the cell bounds. Not mask-undone (rerun the pass).
 3. TREES — placed only on air. Writes a mask (§3).
 4. DECOR — hedges, street furniture and other minor things we are sure work.
    Placed only on air. Writes a mask (§3). Hedges live here, not in ground.
 5. ROAD-NAME LABELS — required after decor. Floating `text_display` entities, not blocks.
    Journal the pass even when zero labels are planned. No mask. Use `road_labels.py --undo`
    to clear this cell's labels and journal the undo.
    Spec: `docs/specs/road-name-labels.md`.

 DEFINITION OF DONE (ADR 003 empty-world): a cell is done when evidence-backed feature
 builds cover mapped buildings, ground/trees/decor/labels are applied, and the trees mask follows the
 overhang rule (§6; masks carry rule 'overhang-v1'). Not “no unrefined vendor lump left” — vendor
 lumps alone do not keep a cell open. A zero-item labels pass counts; an unrun labels layer keeps
 the cell open. `cell_registry.py next` / `cell_gaps.cell_gaps`
 report missing feature builds, layer passes, and trees-mask currency; a finished cell with an
 old tree mask is reopened for a trees re-run.

Cell approvals: `cell_registry.py approve tx,tz --layers ghost,buildings,ground,trees,decor,dressing,labels`
records which layers the owner signed off (latest note replaces the earlier one; read with
`CellRegistry.approved_layers`). An approval never stands in for a pass: ground-layer work
(`Plan.ground_marking`) is refused on any cell without a landed ground pass.

Gardens (user, 2026-10-14): a house feature is the house only. Gardens belong to the later
passes: lawn/paving = GROUND, trees and shrubs = TREES, fences, hedges, sheds, planting and
other small things = DECOR. Feature builds must not lay garden cells.

Rule: a later pass may not change a block an earlier pass owns. Trees and decor
check the live world before every write.

------------------------------------------------------------------------
2. WHY AIR-ONLY MATTERS
------------------------------------------------------------------------
Trees and decor only place into air (a leaf may also merge into a neighbour tree's leaf, §6). So undo of a tree or decor pass is exact:
the position was air before, so setting it back to air restores it. No need to
remember old blocks. This is the invariant the whole undo scheme depends on, so
the planner must check it at plan time AND again at apply time (the world can
change between the two).

------------------------------------------------------------------------
3. MASK FILE FORMAT
------------------------------------------------------------------------
Path: verification/site/masks/<pass>-<tx>_<tz>.mask.json
One file per pass per cell. Fields:

  pass        "trees" | "decor"
  cell        [tx, tz]
  plan        kit plan name that wrote it, e.g. cell_<tx>_<tz>_trees
  created     ISO timestamp
  bbox        [x0, y0, z0, x1, y1, z1]   inclusive; a trees mask may reach past the cell edge (§6)
  offset      [ox, oy, oz] = bbox minimum corner (positions below are relative to it)
  size        [sx, sy, sz]
  palette     list of block ids placed; palette[0] is always "minecraft:air"
  data        run-length list [palette_index, run] over the box in x, then z, then y order
              (air = index 0, so only placed blocks need listing)
  count       number of placed (non-air) blocks
  sha256      of the placed (x, y, z, block) list, for integrity
  air_only    true (the planner asserted air at every placed position)

Undo for one mask, in order:
  a. Verify integrity: recompute sha256 from the file and the live world.
  b. Conflict check: for every placed position, live block must still equal the
     palette block. If any differ, STOP and report; do not undo partially.
  c. Undo: write "minecraft:air" at every placed position, except positions another
     mask also lists (merged tree crowns, §6): the other cell still owns those.
Undo passes run in reverse order of the passes that wrote them.

------------------------------------------------------------------------
4. MAJOR FEATURES: UNDO IS NOT THE MASK
------------------------------------------------------------------------
Buildings, bridges and tunnels are big and do not write masks. Region snapshots and restores
no longer exist (ADR 004, task 40). Their undo is the journal Undo intent, or
`cell_registry.py reconcile [--fix]` when blocks have drifted. Interrupted kit applies
use `site_recover.py` (land or roll back to the structure backup). See
docs/adr/004-cell-journal.md.

------------------------------------------------------------------------
5. CELL JOURNAL (progress SoT)
------------------------------------------------------------------------
`registry/journal.jsonl` is the only progress record. In-flight applies are `begun`
entries; finish as `landed` / `mismatched`. Interrupted apply → `site_recover.py`.
Drift from recorded plans → `cell_registry.py reconcile [--fix]`.
A cell is done when the journal view says DONE (layers + features + no open
warnings/issues), readback was clean, the per-cell patrol ran (its findings are filed
as snags and do not block, docs/site-patrol.md), and a visual check against
aerial/photos passed.

------------------------------------------------------------------------
6. CLIPPING AND NEIGHBOURS
------------------------------------------------------------------------
TREES (user, 2026-10-15, replaces the old clip rule): a tree belongs to the cell its trunk is in.
Its crown may overhang into neighbouring cells, where the world block is AIR or a LEAF owned by a
neighbour's trees mask (crowns merge). Overhang is recorded in the PLANTING cell's own trees mask
(that mask may cross the cell edge) and never overwrites any other block: not a neighbour's trunk,
roof, wall, ground, decor or feature. Trunks are always in-cell. One check does it: trees_layer.may_plant.
Only the trunk-owning cell needs preparation and landed ground/features for this trees pass.
Leaf-only crown overhang may enter an unprepared neighbouring cell. The journal still records
all touched cells; ownership conflicts and in-flight applies in a neighbour remain protected.
Undo of a trees mask removes its overhang too, but leaves a block that another mask also lists.
Ground and decor still clip to the cell bounds (decor_layer, ground_layer); their masks never cross an edge.

------------------------------------------------------------------------
7. DECISIONS
------------------------------------------------------------------------
Ground step, cross-cell tree and decor after a feature, holds and masks are
accepted in docs/adr/010-layered-pass-decisions.md. Pass order in §1 stands.

LIDAR OBJECTS IN DECOR
  - Ground uses bare terrain; decor reads composite DSM minus DTM and groups
    connected raised columns outside building footprints and tree canopy/kinds.
  - Lidar is a guide, never the trigger. A lump seen only in lidar adds nothing to
    the plan (not even an unresolved row). Only a photo, POI, map or designer row
    says a feature exists; lidar then gives placement and size hints.
  - Conflicting, unknown and vehicle labels on a lump remain unresolved and place
    no blocks. A vehicle label also blocks generic map/designer furniture on that
    object; an unlabelled lump never does.
  - Classify an object after reading a street photo or aerial. Reuse the cell's
    reference/decor-furniture.json observations, for example:
      "observations": [{"kind":"waste_basket", "cell":[10,-20],
                        "source":"photo_read", "evidence_ids":["street-photo-1"]},
                       {"kind":"vehicle", "cell":[13,-20],
                        "source":"aerial", "evidence_ids":["aerial-1"]},
                       {"kind":"picnic_table", "cell":[20,-30], "rotation":90,
                        "source":"aerial", "evidence_ids":["aerial-1"]}]
    cell is the MC [x,z] of a detected column (not the registry cell); source is
    photo_read (default) or aerial. Known street_furniture recipe kinds identify
    permanent furniture. Unknown kinds never authorize a build. Keep uncertain
    observations unresolved with unresolved_reason; do not guess a label from
    lidar shape or colour samples alone.
  - A street lamp stands 6 blocks high, lantern included, or 8 beside a mapped
    motorway, trunk, primary or secondary road, at ground level or on a bridge.
    A road in a tunnel or below ground level does not raise a lamp. Where a street
    photo shows another height, record it as "height" (blocks, about metres; 3 to
    12) on the lamp's `street_lamp` item or observation. An item row counts only
    when it is observed: its source is photo_read or aerial, or its note or
    evidence (the cell's when the row has none) names a photo, street view or
    aerial. Under a canopy or other block the lamp is shortened, not dropped, and
    the report row carries shortened_from. With fewer than 3 clear blocks the
    lamp is not built and is listed as unplaced.
  - The owner can mark a decor item as not real in the cell's
    `reference/decor-furniture.json`. `rejected_items` is a list of
    `{"cell": [x, z], "by": "owner", "note": "..."}`. `by` records who made a
    rejection: `owner`, or `agent` where an agent has already recorded one. Each
    entry names one column inside the false item (a shed, garage, table, bin,
    bench, or any later furniture or outbuilding kind). The match is that column.
    The item is listed unresolved with reason `owner: not real` or
    `agent: not real`, following `by`, and builds nothing. An entry without `by`
    reads as `unknown: not real`.
  - One classified object places its kind's recipe at the observed column (the
    anchor) on the actual ground, subject to the usual paving, ownership, mask
    and clearance guards. A multi-block kind (`bench`, `picnic_table`, `picnic_table_round`;
    `docs/specs/decor-furniture-footprints.md`) places its whole footprint relative
    to that anchor at the optional `rotation` (0, 90, 180 or 270 degrees clockwise
    from above; the label cell is the table's centre, but for a bench it is one seat):
    bench rotation turns the second-seat offset and both stair facings together. Every footprint column
    must pass the guards and stand on one level (spread 0). If uneven, try the eight anchors within one block, then fill low columns at the original anchor with local surface material, never cutting and at most 2 blocks per column. Separate per-cell caps are ceil(30%) for 1-block fills and ceil(10%) for 2-block fills, each at least one, using final placed items as denominator and keeping smallest fills first. Report shifts, every fill, shares and refusals; hedges, fences and walls continue to follow terrain. See `docs/specs/decor-furniture-footprints.md` for the shared helper. The plan retains lidar_cells and lidar_height for
    inspection, and map, designer and photo furniture standing on a lump carries
    the same two hints; DSM height does not raise the ground or become a vehicle mesh.
  - Sheds and garages use that same shift-and-fill helper, including a shed taken from a
    mapped building outline. A move recomputes the cells, the door, the evidence cells and
    the plot share. Fills stay at most 2 blocks under a column and use the local surface
    block. Their 30% / 10% caps are a separate share from furniture: the two placers do not
    keep one list. Steeper than 2 blocks is refused. Hedges, fences and walls are unchanged.
  - Barriers (map, designer, border) whose height is only the kind's default take
    it from lidar when at least half their columns stand 1-3 blocks above bare
    terrain (tree, roof and structure columns excluded): height_source 'lidar'.
    An explicit height (garden convention) always wins.

## Residential frontage handoff
Ground and decor read the shared frontage description from `garden_sources`
(`rules/frontage-and-evidence.md`). Ground keeps private frontage lawn and joins the
route at the feature approach's outer end. Decor keeps `reserved.openings` clear of
barriers, furniture and final joins, and reports `reserved.conflicts` and `frontages`
in its plan. The feature pass is unchanged apart from the read-only
`entrance_approach.entrance_approach`.
