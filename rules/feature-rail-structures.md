# Rail, crossing and structure features

Railway lines, level crossings, bridges, tunnels, structures and join pins. Topic file of [feature-builds.md](feature-builds.md); read that core file first.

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
  clearance would exceed refuses ("cannot be lowered"). A road bridge takes its pavement members (and
  the road members sharing them) with it, keeping the pins recorded on them; a pavement member cannot
  be split out alone, having no supports.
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

### Road bridges with pavements

A road bridge and its pavement members (ADR 009, bridge parts) are one deck: `plan_structures`
takes `pavements` (`{footway structure id: [host way ids]}`, from `structure_feature.pavement_hosts`),
and `lib/builds/bridge_parts.py` assigns the columns.

- **Surfaces.** By distance from the host centreline: carriageway to the road's half width, one
  `smooth_stone` kerb column, then the footway's strip out to its median outer offset (at least two
  walkable columns). The block follows the footway `surface` tag (paving when untagged); a `deck_block`
  on the member replaces it. Flush with the road. A cycleway tagged `foot=no` is a `cycle_lane`.
- **One level.** A measured height beats an inferred one, which beats unknown; the host wins a tie.
- **Supports.** The host's pier spacing, each row across the whole width and clear of every member's
  crossed routes. Pavements add none, and their own footbridge recipe is not built.
- **Edges.** Outer outline only, open at route ends and approach mouths. Each side takes the
  outermost strip's `parapet_block` / `parapet` read, else the host's, else iron bars.
- **Ends.** Strips follow the host's approaches, including the outside of a bend at an abutment; a
  footway end they do not reach is paved on to, level until past every crossed route, with rails beside
  any drop. Approach sides have no rail, as on a road bridge without pavements. An end the deck runs
  past opens no gap in the rail.
- **Parts and gaps.** The plan and the journal entry hold `bridge_parts` rows (`part`, `sources`, and
  `builds` or `gap`). A spec may add its own rows; `builds` takes a part of the closed vocabulary only.
  The dry run prints them.
- **Pins.** A pinned road level holds for its strips. A footway with `split_out`, or a route pin at
  another level than the road deck (and its own paved ends), is its own footbridge.

#### Regrouping built bridges

Built bridges do not change by themselves. To combine one with its footway bridges:

```bash
python3 scripts/structure_regroup.py --world WORLD structure_0_0_1 structure_0_0_2            # dry run
python3 scripts/structure_regroup.py --world WORLD structure_0_0_1 structure_0_0_2 --apply    # spec files only
python3 scripts/structure_regroup.py --world WORLD structure_0_0_1                            # steps left
```

Name every saved spec that records one of the ways; unrecorded pavements join from the cached map
clips. The dry run plans the combined deck as if the old features were undone and reports what blocks
it: a dependent or unfinished build that stops an undo, or a later build holding blocks the combined
plan would write. `--apply` writes the combined spec under the road bridge's name and moves the old
specs to `site/builds/retired/`; it writes no blocks or journal entries, and `registry_verify` reports
the retired features' specs missing until they are undone. To abandon before any undo, move the old
files back. A stopped `--apply` is finished by running the tool again: the road bridge's old spec
stays in place until the combined one replaces it, and any old spec still beside the combined one is
listed and moved by `--apply`. The tool prints the remaining commands (undo newest first, dismiss
retired plan names, prepare, apply); a dismissal that was skipped stays listed after the combined
bridge is built. A clash with ground or a later build blocks the regroup; where the overlap is intended,
rerun with `--modifies PLAN` (repeatable) for the plan the report names. It is recorded in the combined
spec, also in one already saved. Each live write needs the owner's go-ahead. The combined spec refuses to build while
a feature it replaces still stands (`retires`). A widened deck over rails records its planned decks
again, so re-plan the railway before the first undo when the dry run says so.

## Building floor and door join pins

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
