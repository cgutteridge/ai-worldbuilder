# Bridges and tunnels: feature design (#380)

Accepted owner design, 2026-11-22, confirmed after the complete interview. See
[ADR 009](../adr/009-structure-features.md). Follow-up tickets remain
drafts and must not be added to the tracker without the owner's instruction.

## Decisions

- **One structure feature type**, with `kind: bridge|tunnel`. Each structure
  complex (a lone structure is a complex of one member) is its own named major
  feature; it is not a ground, trees or decor pass. See the next decision.
- **Structure complexes (2026-12-16).** Structures that share 3D volume or a
  carried route (deck and supports, stair/ramp approaches, towers, shared
  abutments, parallel structures) are planned and built as one feature of
  members, as touching shops are. Reads, recipes and fallbacks stay per member; the
  plan sets shared join levels, approaches, one clearance envelope and no
  duplicate supports. Joining is a 3D test: plan-view overlap on different layers
  does not join, and the road, rail or water passing under is not a member (only
  its clearance is protected). Combine before any member is built; a member may be
  split out and built alone using recorded join levels (cell, level, direction)
  and refuses until its neighbour exists. Undo is per complex, or per member only
  if split out before building. See [ADR 009](../adr/009-structure-features.md#amendment-2026-12-16-structure-complexes).
- **Three-dimensional ownership.** Its footprint covers every changed structural
  block, excavation and required clear-air position across all touched cells.
  A tunnel can run below ground, with entrances and approaches partly above it.
  Ground can remain under a bridge and over a tunnel; later passes must preserve
  the structure and its clearance rather than reserve an entire vertical column.
- **Whole-structure undo.** One feature, one logical backup and one undo across
  all cells. Large backups may be tiled by the existing structure-backup path.
  Every affected cell refers to the same feature. These are not mask-only undos.
- **Ordinary structures use recipes.** Beam road bridges, footbridges, simple rail
  viaducts, culverts/underpasses and simple tunnels use evidence-driven recipes.
  Claude designs distinctive landmarks and unusual structures individually.
- **Usable rough fallback.** If the preferred recipe cannot fit the evidence,
  simplify appearance, supports and terrain fit. Keep the carried route connected,
  clearance usable and all writes inside the footprint. Report the fallback and
  its reasons. If even these limits cannot be met, report the exact location and
  conflict before writing that structure; independent valid structures may proceed.
- **Height and crossing evidence.** Use reliable lidar structure columns for deck
  height, not the terrain beneath a deck. Check mapped carriers/layers and the
  road, rail or water crossed, plus any abutting railway join levels. Report
  uncertain heights as inference and use a simpler usable fallback where evidence
  is incomplete. A tunnel needs a usable bore and sufficient cover outside portals.
- **Railway joins retain their settled rule.** A line plans its level continuously
  through a structure span, builds nothing in that gap and records both ends
  (cell, level, direction, tracks). A rail-carrying structure builds after both
  abutting line features exist, refuses as not ready until then, and supplies
  the connecting rails at those recorded levels. The line feature keeps the span's ways
  (its proposal is not withheld by the structure's claim on them), and the structure's
  abutments are read from the landed line's gap records, one per end, never guessed (#643).
  Inside a tunnel gap the profile follows the banks (a straight line between them), not the
  hill above, so a bore can sit far below the surface the rails would otherwise be held to (#644).
  The railway's graded corridor stays out of the columns within 4.5 of a tunnel gap that lie beyond a
  portal plane (past the last approach cell, along the recorded join direction): the bore lining
  sits two columns either side of a centre line that can be a column or two off the track, so the
  structure can build its portal where the last approach columns would otherwise have claimed the
  shoulder. Every rail keeps its own column and the approach keeps its cutting up to the portal (#646).
  Rails of a rail-carrying structure run on a 4-connected staircase: through a tunnel along the bore
  centre line (so they stay inside the bore when the way bends), over a bridge along the line
  between the recorded ends (#645).
  A tunnel bore has no one-cell holes on a diagonal and no lining on a rail column, and a
  single track whose recorded end lies on the centre line inside the way's span starts its rails
  there (#762).
  No section's lining stands in another section's air: a wall there keeps only its courses at floor
  and roof height, which cover the steps of a sloped bore, and a lower section's roof is left out
  where a higher section excavates it. Every face neighbour of a floor column that is not floor is
  walled above floor level, because the edge columns of a diagonal bore only meet at their corners;
  the floor course is left to the abutting line's bed. The planner leaves the line's own rail, and
  the formation under it, at a recorded end, along the end's recorded continuation and, for a single
  track, on the centre line beyond an end inside the way's span, except where its own rail path
  runs over them: an end beside the centre line inside the span can still be written over (#772). A rail that leaves the interior (the leg to an end
  beside the centre line, or a parallel track running straight where the way bends or lies far from
  it) gets its own floor, headroom and walls, so a track far from the way has a narrow passage
  beside the main bore. The cover check still reads the centre line only (#766).
  A recorded end that sits a few columns off the bore is joined to it by a staircase, and a diagonal
  first or last step takes the corner the end's direction points along. Powered rails sit on straight
  cells, which a span near 45 degrees barely has, so such a span is mostly unpowered; spans count
  staircase cells, so a skewed rail bridge reaches its span limits sooner than its chord suggests.
  A double-track tunnel is mapped as one way per track. Rail tunnel ways whose deck columns overlap
  or lie one column apart (`structure_evidence.TWIN_GAP`) are one complex with one member per
  track, and the planner gives them one interior: a position inside one member's bore (floor and
  air, recorded as the plan's `bore`) is never lining for another member, so the wall between the
  tracks goes and only the outer walls stand (#647). Each track still takes its own level, rails and
  abutments from its own landed line. Road and path tunnels are not grouped this way.
  Limits: grouping reads the evidence deck width, so a recipe override that widens the bore beyond
  the default can leave tracks that still overlap ungrouped; splitting one track out of a twin
  complex builds it with full walls again, so its neighbour's interior would clash (#647).
- **Tree crowns follow the same volume rule.** Preserve crowns outside the
  structure and required clearance, including above tunnels. Clear intrusions
  through the normal feature/journal handling and existing neighbour follow-ups.
  Do not clear a whole vertical column solely because a structure passes through it.
- **Level crossings remain separate features.** They use the same railway join
  contract. Gates, lights and bell come from map tags; style and colours come from
  the crossing's own evidence/design. The bridge/tunnel recipe fallback does not
  introduce an unspecified crossing style.

## Current implementation and resulting boundary

Ground already leaves mapped bridge deck columns to a structure and uses lidar
terrain below; a tunnel's surface remains ordinary ground. There is no general
bridge deck, tunnel bore or portal builder. Road labels avoid decks/tunnels;
water profiling already recognises short bridge/culvert dips. Railway evidence
extraction exists in `lib/sources/railway_evidence.py`; production line integration
and crossing integration are #382 and #383.

Map tags (`bridge`, `tunnel`, `layer`, `bridge:structure`, carrier ways) and lidar
structure columns are the evidence inputs. A road/path bridge over a railway is
an overhead structure, not a railway gap. Keep railway clearance usable and do
not interpret a deck as vegetation. A structure that carries the railway is a gap
filled by that structure feature.

Domain definitions live in [GLOSSARY.md](../../GLOSSARY.md); pass and ownership
rules belong in [layered passes](../../rules/handoff-layered-passes.md) sections 4
and 7, which link to the accepted [layered-pass decisions](../adr/010-layered-pass-decisions.md)
and their structure-volume exception from ADR 009.
Implementation of the decisions is the follow-up work below.

## Follow-up A: bridge and tunnel evidence (#450, implemented)

**builderTask: false.** Implemented in `lib/sources/structure_evidence.py`:
`build_structures(ways, ground)` returns one record per mapped bridge or tunnel
(id, kind, form, carrier, layer, centre line and ends, deck columns, touched
cells, crossed ways, evidence refs and a `DeckHeight`). A deck height is
`measured` (at least 8 lidar structure columns agreeing within 2 blocks),
`inferred` (some, but too few or conflicting; the lowest is used) or `unknown`
(none, no lidar, only a higher deck visible, or a tunnel bore). Tree and roof
columns and the terrain beneath are never read as a deck. The underside assumes
a 1-block deck. The footbridge (way 28019377) near MC 6872,-4194 is a recorded
fixture: lidar shows no deck, so it is `unknown`. Original draft text follows.

**Goal:** a deterministic evidence list for mapped bridges and tunnels, independent
of route carrier. Read this design, the railway evidence types, vector-map provider
interfaces and lidar structure-column interpretation first.

**Inputs/output:** recorded GeoJSON and recorded height samples to records containing
stable identity, kind, carrier, crossed routes/water, layers, portal/span geometry,
touched cells, measured deck heights, uncertainty and evidence references. Keep
missing or conflicting evidence explicit; choose no real-place build design.

**Scope (owner, 2026-12-20):** no underground structures that are not for humans or cars. Culverts
and waterway tunnels are out of scope for building; tunnel trials and portal-ramp work cover road,
footway and cycle passages only. See [tool principles](../agents/tool-principles.md).

**Checks:** synthetic/recorded fixtures cover a road over rail, rail over water,
footbridge, culvert and tunnel; separate overlapping structures by layers; distinguish
an overhead span from a rail-carried span; retain missing/ambiguous height evidence;
use the shared world-frame/cell and provider interfaces. No live build or AI judgement.

## Follow-up B: structure recipe planner (#597, implemented)

**builderTask: false.** Implemented in `lib/builds/structure_plan.py` (see
[feature-rail-structures](../../rules/feature-rail-structures.md#structure-plans-bridge-footbridge-viaduct-culvert-tunnel));
C and D remain unfiled drafts. Original draft text follows.

**Goal:** a pure deterministic planner turning evidence records (one or several
members of a structure complex, see the 2026-12-16 decision), supplied recipe
parameters, terrain and optional railway end records into a JSON-able structure plan.
Read this design, evidence records, shared builder helpers and the railway join
contract first. A Claude design can supply parameters for an unusual structure;
this ticket neither selects one from real evidence nor trials it in game.

**Build:** ordinary bridge/footbridge/viaduct/culvert/tunnel recipes, deck/bore/portals,
supports and approaches; changed blocks, protected clear air, full 3D footprint,
rail joins, labelled inference, fallback report and explicit failures. Reuse railway
rail/power rules. Preserve terrain above a tunnel and below a bridge outside that
volume. Never hide an unusable fallback.

**Complex checks:** members join by a 3D volume test, not plan-view overlap; a route
passing under a member is not a member; shared join levels and one clearance
envelope; a member split out records its join level and direction.

**Checks:** synthetic examples for every recipe; underground bore with partly exposed
portals; bridge and tunnel crossing a cell boundary; measured deck rather than DTM
height; connected rail joins; cover/clearance; crowns outside the protected volume;
usable simplified fallback; unresolvable route/clearance conflict fails before apply;
repeat input gives identical plan. No MCP, journal writes or representative build.

## Follow-up C: structure feature integration (#598, implemented)

**builderTask: false.** Depends on B (#597, landed) and railway/crossing join mechanisms #382/#383
(landed). Filed 2026-12-16 on the owner's instruction; D remains an unfiled draft.

**Goal:** integrate a validated structure plan into normal feature proposal, readiness,
apply, ownership and whole-feature undo. Read the journal, feature, site_kit and
existing element-undo interfaces first; use those paths rather than new writers.

**Build:** validated specs, one feature per complex across all touched cells,
member-level split-out before building (with join-level readiness gate), tiled structure
backups, ownership of structural and clear-air positions, the two-neighbour railway
readiness gate, readback/retry, and complete undo including covered-cell markers.
Later ground/trees/decor respect the volume while preserving ground/crowns outside
it; neighbour effects use the existing journal mechanism.

**Checks:** MemoryBlocks/journal fixtures exercise bridge and partly buried tunnel,
missing neighbours (zero writes), readback miss/retry and persistent failure, no
out-of-footprint changes, later-pass protection, whole-structure undo restoring
exactly the previous blocks and ownership. No live world or AI build interpretation.

## Follow-up E: station complex (#605, implemented)

**builderTask: false.** Depends on #601 (network grouping) and #602 (steps, ramps, covered decks), both
landed. Found by the first #599 trial: the St Denys footbridge, planned alone, left no rails under its
span and ignored the platforms and station building.

**What the railway planner did before.** It builds nothing at a platform (`railway=platform` ways are
not through track). Under a road or path bridge it plans rails only when the deck's lidar height is
`measured` (or `inferred` with `INFERRED_DECK_USABLE`); otherwise the span is an `overhead` gap with no
rails, for a person to finish. The St Denys deck had no lidar deck columns, so its span was a gap. Also,
`structure_evidence` read a `railway=platform` way as a crossed rail route, raising a deck over a
platform by rail clearance; platforms, stations and similar place values are no longer routes
(`NOT_RAIL_ROUTES`).

**Evidence** (`lib/sources/station_evidence.py`). A station candidate groups the station node and
building (`building=train_station`), the rail platforms near them (a platform with no track within 8
blocks is skipped with that reason), the tracks beside the platforms, and any structure complex whose
member crosses a station track near a platform or ends on a platform or the building. The complex stays
whole. A station with no mapped node still groups from its platforms.

**Planning** (`lib/builds/station_plan.py`). One combined plan in a fixed order, each stage over what the
earlier stages fixed: tracks (owned by the railway feature), platforms (station), buildings (feature
builder; only the floor level each must meet is recorded), bridge (station, unless split out). The
bridge plans over a station surface: formation over the track footprint, platform tops over the
platforms. A crossing clears the planned formation, and a stair or approach coming down onto a platform
stops at its level. Stair and ramp ends are anchored at the platform top and at the level of the deck
they join. The planned deck goes back to the railway planner as deck evidence with status `planned`, so
the rails under the span are planned and checked against it. A track column under a planned deck with
no rail is a failure. Platforms stand one block above the nearest formation (level with the rail).

**Build control** (`lib/builds/station_feature.py`, `scripts/station_build.py`). One named feature,
`station_<tx>_<tz>_<n>`, writes the platforms and the bridge. It refuses until the named railway features
are landed with the planned rails under every span. At build time the platforms, the bridge's
surface and the rail checks use the landed railway's recorded rails, not a re-plan; a deck that no
longer plans at the recorded level over them is refused. The railway build reads saved station and structure specs'
`planned_decks` ahead of lidar deck evidence through `planned_decks.recorded_decks`.
Conflicting handoffs refuse with both spec names. Structure specs record top and underside
for every non-rail bridge member over tracks; readiness checks current landed rail owners
along the railway's recorded paths under the span, including the deck ceiling that railway
was planned against. Missing rails, old railway metadata, or a changed deck handoff require
a railway re-plan. A deck that changes at build time refuses until
`structure_build.py --world WORLD SPEC --resave-decks` explicitly records the new levels
and the railway is re-planned. The bridge can be split
out into a structure spec, with every member pinned at its planned level and the station surface
recorded (`surface`), so it plans the same blocks alone. The station then plans its tracks against the
recorded decks, still plans the bridge to reserve its positions, and builds only its platforms around it. If the
landed rails move a platform so that a recorded stair foot or deck level no longer meets it, the station
refuses and the bridge is split out again. A building split records its floor
join. Platforms and tracks are never split. Station entries record `protected_air` like structures do,
so later layers keep the headroom clear.

**General follow-ups.** #612 supplies every planned bridge deck to the railway planner
(stations are one case). #613: structure planners stand on
what is already built, from the journal, before lidar. #614: building builders meet join levels their
neighbours record (a station building's floor is one case). #615: combined features claim their members
in the cell registry, which is how stations get proposed. The real station trial is the #599 rerun.

## Follow-up D: real structure build trial (#599, paused after the first trial)

**builderTask: true.** Depends on C (#598, implemented). First trial 2026-12-16 (log in the world repo:
`site/task-599-structure-trial.md`): the St Denys station footbridge was built and judged "needs changes",
then undone exactly. The owner's verdict was that the build covered only one way of a nine-way footbridge
network (ramps, stair flights, covered green wrought-iron deck), left out the platforms and station
building and the tracks beneath, and that the station should be planned as one combined feature. The fix
is to the design system, not to that bridge: tasks #601 (network grouping), #602 (steps, ramps, covered
decks, materials), #603 (tunnel cover), #604 (planner gaps) and #605 (station complex), plus #600
(readiness evidence, done). #599 reruns after #601, #602 and #605 land.

**Goal:** interpret real evidence and choose/assess recipes for one road bridge over
road or rail, one river bridge, one footbridge and one tunnel; trial a bespoke design
only where the evidence warrants it. Establish eligible Claude models, host and
budget under the builder dispatch gate; use the configured build roles/efforts.

**Steps:** choose and record proving structures with the owner; store evidence/specs
and place artefacts in the active world repository; dry-run, obtain any required
world-operation authorization, apply under the site lock and read back; assess the
route, approaches, clearance, cover, surroundings and any fallback in game with the
owner. Existing candidate rail bridge spans near 7285,-4290 and 7415,-4107 to
7474,-4020 are only candidates, not permission to build them.

**Checks:** record the owner's verdict, failures/snags and coordinates, whether recipes
or a bespoke design were used, and a Cost table with actual models/efforts, tokens
and measurement method, elapsed time and build result. Prove no unintended changes
outside the footprint. Offline fixture success does not replace the in-game verdict.

## Follow-up F: landing strategy for raised structures (owner request, 2026-12-19)

Raised structures meet ordinary ground at their ends: road and rail bridges, ramps, footbridge stairs, path bridges. The Thomas Lewis Way bridge (#599) has a good deck, width, surface and rail, and a bad join at both ends. The joins are the one thing left, and the same fault will recur for every carrier, so this is a design rule, not a per-bridge patch.

### What the data shows (structure_55_m39_2)

The deck is level 18. Lidar ground along the road beyond each end:

| End | Ground under the first columns | Where the road beyond sits |
|---|---|---|
| North | 15 for five columns, then 16, then 17 | 17 |
| South | 15, 16, 16, 16, 17, 17, then 19 | 19 |

The planner builds a straight ramp strip from the deck end that descends until it reaches the terrain under the strip. That terrain is a cutting beside the crossed road, 2 to 4 blocks below the road. The ramp therefore dips toward the cutting floor and the road beyond climbs back out: the owner's "1m down then 2m up". The deck level was right. The landing target was wrong: it was the ground under the strip and not the surface of the road the structure joins.

### Rule

1. **Landing target is the continuing way's own surface.** At each end, take the level of the way the structure carries on into: its lidar ground along its own centreline, from the first column past the end to about the fifth, taking the median of the columns on the road width. Rail uses the recorded line-end levels. A path or stair uses the platform or path level it meets. Only when nothing continues does the terrain under the strip stand in.
2. **The deck profile ends flush at the target.** Deck end levels are the landing targets, not one inferred level. When the two targets differ (here 17 and 19) the deck climbs between them at the carrier's grade limit, and the crossing clearance sets the minimum. The inferred level is only the fallback when no target exists.
3. **Where the target is above the terrain under the landing, fill up to it.** A cutting or dip is bridged with embankment (fill block under the road width, sloping shoulders) so the surface stays continuous. The structure never descends into the dip and then climbs out. Where the target is below the terrain, a ramp or cut-free descent runs down to it.
4. **The landing follows the continuing way's alignment**, not a straight axis strip, so a way that bends or runs at a diagonal is met along its own centreline and width, with its surface block. Only where such a way exists: with nothing to align to, the squared-off axis strip stays, and is sometimes the right shape (owner, 2026-12-20; task #639).
5. **Grade and finish per carrier.** Roads: at most one block of rise per six columns, half-block slabs where the surface allows, or a stepped run with the step on the kerb line. Rail: the recorded join level, gradient from the line. Footpaths and footbridges: stairs, with a landing flush to the path.
6. **The join is audited.** After planning, each end reports the step between the last structure column and the first ground column of the continuing way (0 is flush, 1 is acceptable only with a slab or stair), and a dip: any column within eight of the join lower than both the landing and the target by more than one. A plan with a failing audit says so, with the column.

### Tasks

Filed from the owner's verdict. Road first because it has the evidence; the others reuse its landing-target and audit helpers.

- Landing target and audit helpers (road bridges first): task #636.
- Rail bridges and rail ramps (#637).
- Footbridge stairs, path bridges and station stairs (#638).
