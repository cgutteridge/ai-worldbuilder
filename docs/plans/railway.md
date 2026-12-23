# Railway trial (task 256): findings

Spike, 2026-11-22. World `southampton-build`. Plan context: [vibe-at-scale](vibe-at-scale.md) sections 5 and 6.
Study area and rebuild permission: `worlds/southampton-build/site/task-256-railway-trial.md`.
The prototype was throwaway scripts in the session scratchpad (not on a branch); the method below is enough to rewrite it.

**Owner verdict (2026-11-22, in game): yes, the run reads as a railway and the corridor looks natural.** The owner
also raised two points, below: powered rail on straight cells, and junctions left to humans. A cart ride end to end
is not recorded (see Game rules, not checked).

## What was built (since restored to ghost ground; see "Not in the normal workflow yet")

The owner's curve and branch: a double-track main line (South West Main Line, running NNE) and a double-track
branch (West Coastway Line) leaving it near 6830,-4090 and arcing round to about 7415,-4107.

| Track | Source ways (vector map) | Path cells | Rail level |
| --- | --- | --- | --- |
| main P | one way | 465 | 16 flat |
| main Q | two ways | 383 | 16 flat |
| branch U | four ways | 1156 | 16 to 20, four 1-block steps |
| branch V | four ways | 1175 | 16 to 20, four 1-block steps |

Main line clipped at z -4400 (north). South of the junction toward point A the main line widens to four or five
tracks plus yards; it was left out (first version). Bridges, tunnels, road crossings, fences, stations and signals
were left out as the brief said; the branch has two short mapped bridge segments near 7285,-4290 and 7415,-4107
that are built as ordinary embankment.

## Method (what worked)

1. **Lines.** The `railway` preset already exists in `shims/osm_extract.py`. It was not in `CELL_EXTRACT_LAYERS` during the trial; #379 added it.
   One-off extract: `shims/osm_extract.py --bbox-mc 6650,-4800,7500,-3800 --layers railway --dir rail_trial_256`
   gave 53 lines from the Hampshire PBF. Double track is two separate ways, so each way chain is its own track.
2. **Rail-legal snap.** Densify each polyline to 0.25 blocks, take the block cell under each point, and where two
   consecutive cells touch diagonally insert the corner cell nearer the line. Remove loops and backtracks. Result:
   every step is a cardinal move, so every cell is a straight or a 90-degree corner. A diagonal run becomes a staircase.
3. **Profile.** Ground height is the lidar DTM (`terrain` from `lidar_heightmap.heightmap`, block Y already including
   the world y-offset). Target per cell is the average of the cell and the nearest cell on the paired track, median
   smoothed over 9. A dynamic programme picks an integer rail level per cell minimising total distance to the
   target, with a step penalty. A step is allowed only where the cell and both neighbours are collinear (an ascending
   rail needs a straight run), and only 100 cells after the previous step. All four tracks start at one shared level.
4. **Corridor.** Columns within 2.3 blocks of any track cell take the level of the nearest track cell: gravel top,
   dirt fill under. Beyond that, grass side slopes at 2 blocks across per 1 block of height, out to 40 blocks, meeting
   lidar ground. 16,677 columns written.
5. **Apply.** Under `site_lock.py run`: 14 structure backups (`southampton_refine:before_rail256_<tx>_<tz>`, tiles of
   up to 128 by 128), 6,904 box fills, then 3,179 rail writes, all through `block_fill_batch`.
6. **Owner change: powered rail.** Straight cells (including ascending) became `powered_rail[powered=true]` with a
   redstone torch two blocks below the rail (air, rail, ground, torch). Corners stay plain rail because a powered
   rail cannot turn. 1,164 powered rails and 1,165 torches.

## Gradient

Owner decision (2026-11-22): no further research on the real figure. Build best effort from Minecraft's rail
quirks, and **fail loudly when a stretch cannot be made rail-legal**, assuming a human fixes any complex bit if they
care. The trial used **1 in 100 as the minimum run between 1-block steps**, a plausible figure (Wikipedia, Grade
(slope): 1 in 100 for the Settle and Carlisle "long drag", 1 in 80 for a secondary main line ruling grade), kept as a
plain config constant. On this floodplain the ground barely constrains it: the main line is flat and the branch rises
4 blocks over about 1,150 cells.

## Game rules (checked against the live client, Minecraft 26.2)

Confirmed by reading the placed blocks back with `block_scan_region`:

- Plain rail with an explicit `shape` is accepted through `/fill`-style writes for straight, corner and ascending
  shapes. Of 3,164 distinct rail cells, 3,151 read back exactly as planned. The 13 that did not are all where two
  tracks' staircases occupy the same cell near the junction (the last write wins; see Junctions).
- Powered rail: all 1,164 read back with `powered=true`, i.e. a torch under the ground block does power the rail
  above it, ascending rails included.
- A rail can sit on a gravel bed with a torch cell under the gravel.

Not checked: that a minecart actually travels the whole line, and that a corner immediately after an ascending
rail connects for a cart. Nobody has ridden it yet.

## Cost

| Item | Value | Method |
| --- | --- | --- |
| Wall clock, session start to built and verified | about 50 minutes | session created 08:29, last activity 09:19 (UTC) |
| Ghost ground for 21 corridor cells (18 applied) | about 11 minutes, about 35 s per cell | cell journal timestamps 08:50 to 09:01 |
| Backup of 14 tiles | 16 s | `apply_log.json` |
| Corridor fills (6,904 entries) | 4.7 s | same |
| Rails (3,179 entries) | 2.3 s | same |
| Powered pass (torches and rails) | about 1 s plus a 39-rail and 6-torch fix pass | script output |
| Session tokens | about 207k context at writing (window, not billed total) | `get_usage` context reading; the ghost session is separate and was not measured |
| Model and effort | Sonnet 5.5, session effort `high` | `get_session` |

Blocks changed: corridor fills 22,250; rails 3,173; torches 1,163; powered rails 1,163. All writes are inside the
planned corridor columns; nothing was written outside them. The corridor is 16,677 columns including slopes.

## What looked right and wrong

The owner's verdict was a plain yes (see the top of this file); no specific visual faults were reported beyond
the two points below.

- **Owner, powered rail:** wants powered rail so carts go fast, on straight cells only, with a torch two blocks
  below the rail. Done.
- **Owner, junctions:** junctions are too hard for AI; humans can fix them after a world is built. The builder should
  not try to model a junction.

Observed from the data, not yet judged in game:

- The 4-connected path is longer than the line: the branch is about 1,150 cells for about 850 blocks of true length,
  and about two thirds of branch cells are corners. Only the straight third can be powered, so carts will coast through
  the staircase stretches.
- Paired tracks stay within one level of each other; they differ in only 4 of 1,156 branch cells.
- The first powered pass missed 45 cells (39 rails, 6 torches) at the far end of the branch, around x 7376 to 7414,
  and a retry placed them. Cause not found; a builder should read back and retry.

## Junctions

Where the branch tracks meet the main line the snapped paths share or touch cells, giving the 13 overlap rails.
Per the owner, leave junctions to humans: the builder should stop each track short of the join (or keep them apart)
and note the location, not try a switch.

## Not in the normal workflow yet

The trial wrote to the world directly under the site lock. It was not a journalled feature build: the cell journal
had no entry for the corridor, no feature owned its blocks, `cell_registry.py` does not propose railway features, and
`railway` was not in `CELL_EXTRACT_LAYERS` until #379. A later real ground, trees or decor pass over these cells was free to
overwrite the corridor.

**The trial corridor has been removed (2026-11-22, owner's call, so other things can be built there before the real
trial).** All 14 backup tiles (`southampton_refine:before_rail256_*`) were loaded back under the site lock. A scan
found no rail, powered rail, redstone torch, gravel, grass or dirt left in the backup boxes, and 25 random
corridor columns matched the lidar ghost surface again. The 21 corridor cells keep their ghost ground. The restore
bypassed the journal, as the trial apply did. The backup tiles remain in the save's structures if they are wanted.

## Recommendation

Make railway a **feature** (one Element, like bridges and tunnels), not decor and not a new layer: it moves terrain,
crosses many cells, and a later ground, trees or decor pass should skip the blocks it owns. Decor stays right for
fences and signals later. The method above worked end to end in under a minute of world time, so the cost is the
design effort, not the apply.

## Owner decisions (2026-11-22), to carry into the tickets

None of these may be lost when the tickets are written. Each ticket should quote the ones it depends on.

1. **Prototype kept for reference** in [railway-prototype/](railway-prototype/README.md) as `.py.txt` files. The
   production builder is a clean port into `lib/` with tests, not a copy.
2. **Railway planning is part of the normal per-cell workflow**, not a manual extract. A cell with no railway is
   skipped at once. A cell already covered by an earlier railway feature is skipped at once. Otherwise a railway
   feature is planned starting from that cell. (This replaces the earlier idea of a separate corridor extract.)
3. **Size limit: a 2048 by 2048 box around the starting cell.** *Superseded by decision 17 (512 by 512); kept for
   the record.* It is a rough limiting rule, so keep the maths
   simple. A line that leaves the box is cut where it leaves; both features record the join (cell, level, direction,
   tracks) and the next feature starts at the recorded level. Ghost ground is needed across the box (about 16 to 25
   cells; roughly 10 to 15 minutes at the trial's 35 seconds a cell).
4. **Through line = `railway=rail` with no `service` tag**, whatever `usage` says. Sidings, crossovers, yards,
   depots, miniature, disused and turntables are best-effort **decor**: laid only where they make a clean unbroken
   run, skipped otherwise, never tied into junctions or the main line. Junctions are left to humans.
5. **The main line is a feature; the rest is decor.** Powered rail on every straight cell (ascending included) with
   a redstone torch two blocks below the rail; corners stay plain rail.
6. **Best effort, fail loudly.** Use Minecraft's rail quirks. Where a stretch cannot be made rail-legal, fail with a
   clear message and leave it for a human. No gradient research: the step spacing is a config constant, default 100.
7. **The rail feature trumps the road.** Within its footprint it lays its own ground and uses the road data to pick the
   surface where a road crosses (not the ground layer). The cell trees and decor passes skip the footprint.
8. **The line feature also owns the planting in its footprint.** Lidar decides it: where the surface model is above the
   ground model, bushes (gaps in the grass); elsewhere grass; no tall trees.
9. **Each level crossing, bridge and tunnel is its own feature.** It is Claude-designed from evidence, like any
   feature, and it MAY include rail lines, recording which abutting railway features it joins. Gates, lights and bell
   exist only if the map tags say so (`crossing:barrier`, `crossing:light`, `crossing:bell`); their style and
   colours come from Street View as part of that crossing's build. There is no separate style survey and no
   "unstyled" default. A crossing with no such tags is a plain crossing.
   Furniture bases follow the support at each column (#595): the planned road deck where it is paved, otherwise
   the cached lidar terrain top used by this builder. Saved position Y values preserve only the vertical offsets
   from the lowest furniture piece in that column, shared across barriers, lights and bells. Raising the line/deck
   therefore leaves furniture on unchanged pavement at its old height. Missing ground evidence refuses derivation.
   An absolute base needs a `furniture_y_overrides` row, e.g.
   `{"column": [10, 20], "base_y": 32, "reason": "surveyed mounting height"}`; overrides enter the journal.
   The dry run checks the final planned block below every piece (including gaps within a column), falling back
   to cached terrain outside the plan. Planned air takes precedence; unknown support is also flagged. Apply
   refuses either finding unless `--accept-floating REASON` records why the unsupported pieces are intentional.
   This check predicts support from the plan and cached ground; it does not scan the live world.
10. **Order at a crossing, bridge or tunnel:** the line is planned straight through the span, builds nothing in the
    gap, and records level, direction and tracks at each end of the gap. The crossing, bridge or tunnel is built
    afterwards, reads those records, and refuses ("not ready") until both abutting line features exist.
11. **Trial D reuses the trial corridor.** It already has one mapped level crossing (a node on each of its two tracks, about 4 blocks apart, near
    6980,-4343, cell 54,-34: `crossing:barrier=double_half`, `crossing:light=yes`, `crossing:bell=yes`, `crossing:activation=remote`,
    description "Manually Controlled Barriers monitored with Closed-Circuit Television (MCB-CCTV)"), 19 rail
    switches, and two mapped rail bridges. A hillier stretch can be a later ticket.
12. **Trial corridor removed.** The 14 backup tiles were loaded back and checked; the corridor cells keep ghost ground.
13. **Bridges and tunnels are general work** ([bridges-and-tunnels](bridges-and-tunnels.md)). File one decisions
    ticket now; write the evidence, planner and integration tickets after it closes.
15. **Bridges over rail are not gaps.** A road or path bridge over the line is tagged on the road, not the rails (example:
    the viaduct near MC 1901,-3299, `bridge=viaduct`, with many rails under it). The line runs under it at ground level.
    The evidence ticket (#379) returns these overhead spans; the planner (#381) keeps bushes and slope changes off the
    deck columns and fails if the profile would leave under 5 blocks of clearance. Deck heights come from the structure
    evidence (#450, [bridges-and-tunnels](bridges-and-tunnels.md)): a measured underside is the ceiling; a deck whose
    height is unknown, or only inferred while `railway_plan.INFERRED_DECK_USABLE` is false (the default), is an
    `overhead` gap with end records for a human, not a failure (#451). A usable height under 5 blocks still fails. The complex area at about
    50.91436,-1.45871 (MC 1901,-3299) is a yard of 17 sidings, 3 crossovers, 2 spurs and 20 switches with only 2
    through ways, so it suits the unfiled decor sidings ticket and a junction stress test, not trial D.
16. **Junction rule (#452, decided in the #384 grilling 2026-11-23).** Through lines that share rail columns in one
    feature: the main line (more tracks, then more rail columns, then lowest line id) keeps its rails; each side track
    leaves a `junction` gap over its overlapping columns and over any rail stub the overlap orphans, with end records
    and a `where` coordinate listed in the feature metadata for a person. Specified in
    [feature-rail-structures](../../rules/feature-rail-structures.md) ("Railway line features"). Shared columns of three lines go to the
    best ranked; the planner fails loudly only when an overlap covers a box join or a line is wholly overlapped.
    **Corner at the join (#480).** When the winning rail is the first or last cell of its own track (nothing beyond it),
    the side track that ends next to it is its second neighbour: the rail becomes the corner joining both, an unpowered
    rail with no torch, and the track profile records the joiner as `meets`. A cell with a neighbour on both sides, one
    that two tracks join, or one on a slope keeps its through shape (a person finishes those).
14. **Not filed yet:** decor sidings, yards and spurs. **Study area chosen by the owner (2026-11-22):** the yard around
    50.91436,-1.45871 (MC 1901,-3299, cell 23,-32), which also has the viaduct over rail (decision 15). Probe extracts
    are in the world repo under `reference/vector_map/rail_probe_complex/`. Note it in D's ticket as the next step and file it once D has
    shown what a real line looks like.
17. **Planner box 512 by 512 (#464, owner decision 2026-11-23, replaces decision 3).** Trial D showed a 2048 box
    makes one feature span 42 cells and about 437,000 columns (apply read-back alone would take about 77 minutes),
    and needs ghost ground and evidence across all of them. `railway_evidence.PLANNER_BOX` is now 512, centred on
    the starting cell (the cell centre plus or minus 256, so 3 by 3 cells are fully inside and 5 by 5 are touched).
    The cut-and-join rule of decision 3 is unchanged, but it is now the normal path: a corridor like trial D (about
    690 by 510) needs five chained features. Rules, all in `railway_plan` and `railway_feature`:
    - **Live and spent joins.** A join is spent once its `next` column lies inside any landed box. Only live joins
      lead a new feature, so a chain grows from either end and a join that is still inside a later box is ignored.
      Two live joins of one track inside one box (a hole between two built features) are refused with both
      coordinates; so is a track that runs from an earlier box into new ground with no recorded join (a start cell
      whose box misses the join). Start from the cell of the live join instead.
      When the hole is shorter than the box, any start cell whose box includes one join also includes the other, so
      choosing another start cell does not resolve it; that hole is a job for a person.
    - **Territory a re-plan keeps (#590).** Exclusion and join liveness both go by what a neighbour *built* (its recorded
      plan columns), never its 512 planner box. A join whose `at` column its feature did not build is the planner-box
      edge crossed over ground an earlier feature owned (railway_53_m32 recorded such joins over railway_54_m34's
      territory); it is ignored, otherwise re-planning the earlier feature (after undoing it) treated it as a live
      lead-in and cut the re-plan to the part past it (62,551 of 100,826 positions). Chosen over honouring every join
      and trimming afterwards, and over re-levelling in place without undo, because the rule is local to join
      matching, needs no new journal data and leaves a never-built hole as a hole. The position report now lists
      the landed positions missing from a re-plan, how many lie under columns a neighbour built (named) and how many
      do not; apply refuses (`--accept-shrink`) for a net drop beyond what neighbours rebuilt or any unaccounted gross loss (#594).
    - **Landed positions a re-level drops (#593).** Re-planning `railway_54_m34` (read-only, Trial D extracts) held
      100,826 landed positions against 101,474 planned, but 2,375 landed positions were absent and 3,023 planned ones
      new, all on line `line-19071533-236572191-880996761-880996762` (x 6886 to 7078). Cause: the planner, not
      evidence. With `railway_plan.py` from before #573 (18c1b7f) the re-plan reproduces the saved spec exactly (0
      columns differ); with #573 (2add735, join pin) it gives the 2,375 / 3,023. The pin lifts the level profile of the
      approach to the 54,-34 crossing by one block (crossing ends 16 to 17): 393 rails of 1,442 rise by 1 (the approach
      runs of 187 and 161 cells, short runs just past the crossing and near x 7064 to 7077),
      1,309 bed columns change surface 15 to 16, and the slope fringe moves (220 slope columns only in the old
      spec, 171 only in the new). This is the change #574 expects ("about 397 rails along roughly 170 cells before the crossing"). The dropped positions are
      classified by two rules that `position_report` applies and names:
      - *re-levelled foundation* (390 positions, `regraded`): the column is still built but the position lies below the
        re-plan's lowest one in it, at most three blocks below (#594). The stone foundation sits three blocks under
        the lower of ground and surface, so a bed raised one block raises the base one block;
      - *slope fringe released* (1,985 positions, `released`): the column is gone but lies within `SLOPE_MAX` (40)
        blocks of the re-plan's own bed (rail and gap columns): within reach of the re-levelled bed; cause not verified
        per column. Ground already at the new surface, missing ground evidence, or a column skipped as support,
        gap or deck can all cause absence; this is a reach check, not a verified explanation.
      The report's `elsewhere` key is the gross count under no neighbour (`regraded` + `released` + `unaccounted`);
      `unexplained` and `shrunk` stay net-based. `unaccounted` positions (no neighbour, no rule) warn and block apply
      unless `--accept-shrink`, even with net growth.
      The 54,-34 re-plan reports 0 unaccounted. Both rules assume the landed entry is undone before the re-plan is
      applied (the #574 steps), which restores the original ground under the released positions; applied over the
      live entry they would keep the old cut or fill, so the report warns while that entry is live.
      See the #590 bullet above for the undo-first requirement.
    - **Re-entering tracks.** A track that leaves the box and re-enters it (a U or S bend across the edge), with or
      without an incoming join, is refused with the exit and re-entry coordinates: its second visit would lie inside
      this box and be planned by no feature. Choose a start cell whose box holds the whole bend.
    - **Proposals.** A cell on the edge of a landed box is only partly covered. It is proposed only when a through
      line has a block in the uncovered part of the cell.
    - **Gaps are found on the visit plus a 64-block margin** (`railway_plan.EDGE_MARGIN`). A crossing, bridge, tunnel
      or overhead gap wholly inside the box is recorded as before. One wholly outside belongs to the neighbouring
      feature. One that starts exactly at the cut is the next feature's: its first end record is the earlier
      feature's last rail (`from_join: true`, with that rail's cell, level and direction). One that straddles the
      box edge, or ends on the last inside column with no abutting rail, **fails loudly** with the edge coordinates.
      A crossing outside the box plus margin is another feature's and needs no road tags; the roads and points
      extracts must cover the box plus 64 blocks.
    - **Junctions.** A junction that begins on an incoming join is allowed (same first end record). A junction that
      covers any other cut fails loudly with coordinates. A junction gap touching or overlapping a structure gap
      becomes one `junction` stretch (`source` joins both ids, `also` lists the structure kinds) for a person to finish.
    - **Choosing another start cell.** A failure that names a box edge is cured by moving the box: `railway_build.py
      --cell TX,TZ` takes any cell whose box (centre plus or minus 256) holds the join's next column and the whole
      gap or junction; step the start cell by one or two cells away from the edge the message names. In the trial D
      replay from cell 54,-34, cell 56,-34 failed (a bridge straddled its south edge at 7461,-4033) and cell 56,-35
      worked.

18. **Join pin (#573, from the #571 diagnosis).** At a crossing, bridge or tunnel gap the planner pins the join
    formation to the lidar terrain (deviation 0 at each abutting rail) and holds it flat for 16 rail cells either side
    (`railway_plan.RAIL_JOIN_PIN_RUN`); gradient limits, junction handling and the box rules are unchanged. See
    "Join pin" in [feature-rail-structures](../../rules/feature-rail-structures.md). (#585: when a diagonal approach leaves no straight
    cell for the one-block step before the pin, the flat run shortens to 8, 4 or 2 cells so the step sits on the
    nearest straight cell; chosen over ramping the abutment in the crossing builder, which would have to rewrite
    landed rails, and over changing the earlier feature's join level.)
    **Stagger (#589).** A pure 45 degree staircase has no straight cell at all (the 54,-34 approach: 111 cells,
    longest equal run two moves), and a rail only ascends on a straight cell, so the shortened run could not help.
    When every shortened run fails, the planner regroups one six-move window of the staircase (ESESES becomes
    EEESSS) so three equal moves run together and the one-block step sits there. The window is the earliest one
    that is free ground, clear of gaps, pins, other tracks and deck or structure columns, and solves; both window
    end cells and the cell count are unchanged, and no cell is more than 1.41 blocks (cap 2) from the mapped line.
    The gap records `join_stagger` and the track profile `stagger` (`index`, `from`, `to`, `shift`), so the dry run
    says so. Of the three #585 options this one keeps the rails continuous and the deck flush with the banks, and
    touches no landed rail or journal entry: (c) as worded (a step on a corner or diagonal edge) is impossible, since
    ascending rail shapes are straight only; (a) a ramped abutment would rewrite landed rails or leave a road step
    that the owner declined (2026-12-16, wait for this fix); (b) the earlier feature is landed at formation 15, so its
    join level cannot move without undoing it. A train sees one extra corner pair in place of a run of curves.
    Not covered: a step of two or more blocks needs two windows a hundred cells apart; the unreachable report stays
    for that and for approaches with no free window.

## Trial D (#384): production line feature in the live world

Written 2026-11-24, half way through the trial: feature 1 of the chain is built and ridden; features 2 to 5 are not
built. (Updated 2026-12-02: see "Overnight run" below; feature 1 is re-applied and features 2 to 4 are built, none
ridden yet; the verdict below is still the one from the first ride of feature 1. **Final verdict (owner, 2026-12-03): good enough**; see "Ride result" and "Final cost and footprint scan".) First-ride verdict: **not good enough yet, one planner fix away.** The owner rode feature 1 and called the rail
"not bad", then "otherwise good". The only defects were four straight rails that should be corners, all at junction
joins (#480), and one of them is the first cell of the main line. Under the pass bar a main-line defect means "not
good enough yet". Nothing derailed or stalled in what the owner rode, and the bridge, crossing and junction gaps were
expected.

### What was built

Feature `railway_54_m34`, start cell 54,-34, planning box 512 by 512 (decision 17), applied 2026-11-24 with the
production builder through the journal. Five lines, nine tracks, 2,850 rails (powered rail on straight cells), 1,284
torches, about 100,826 planned positions of which 17,185 changed (the rest were already correct). Spec:
`worlds/southampton-build/site/builds/railway_54_m34.json`. Read-back checked all 100,826 positions: 0 mismatches
after one retry round of 37 positions; the journal's write positions equal the planned positions and no guard
positions were added. I did not separately scan for blocks changed outside the footprint.

Chain joins recorded for the next features: main line ends at cell 56,-34 going east at level 19 (two tracks);
branch ends at 54,-36 going north at level 16; the two spur lines start at 53,-32 going south at level 16. Cell
56,-34 cannot be a start cell because a bridge gap straddles its edge.

### Ride result

The owner rode a cart from the main-line start at 6817,-4078 and along the spurs. Per-track coordinates were not
recorded cell by cell; the owner reported only the items below. No derail or stall was reported on any ridden
stretch. The east end of the main line (x 7198 to 7231) and the plan 1 far end (6975 to 6986, -4524 to -4543) were
not confirmed ridden.

**Partial ride, 2026-12-02 (after the overnight apply; owner, in game).** Method: the owner's position sampled every
3 seconds (read-only `player_get_info`, a throwaway script, not in the repo), compared afterwards with the rail
positions in the saved specs. This shows where the owner went and how fast; it does not show that a cart was ridden
or why it stopped. Owner's report: no derailments except at the gaps for unbuilt features. The log supports that.
- **Feature 1 track from its south-west start (junction corner 6817,-4078) into feature 2, to the second bridge gap
  (about 7414,-4107).** One continuous run of about 2.5 minutes. Pulled away from the junction corner cleanly to full
  speed (about 9 blocks/s) within 3 seconds. Stopped or slowed only at gaps: footbridge gap (6873,-4194; stopped about
  6 s, restarted), level crossing gap (slowed to 3 to 4 blocks/s, carried on; how the gap was crossed is not in the
  log), the first bridge gap (about 7284,-4293; slow for about 10 s, about 3 blocks off the rail, recovered to full
  speed), then stopped at the second bridge gap where the rail ends. Speed held at about 8 blocks/s up the rising
  stretch (levels 16 to 19), so the low powered share did not stall it there.
- **Feature 4 first track, from its join end (7552,-3904) to the south end (7728,-3649).** Steady about 9 blocks/s
  on the long straight. At the two footbridge gaps near Bitterne Road West (7654,-3752 and 7672,-3726) the position
  dropped about 3 blocks and slowed to 0.7 to 5 blocks/s, then recovered to full speed within about 10 s. The
  facade-guard raised-rail cells (7660..7686, -3739..-3713) lie on this stretch; the log shows no stall or derail
  there, but nobody looked at the rail by eye. Left the rail at its south end (7728,-3649), the open end the planner
  leaves unbuilt on purpose.
- **Feature 3 first spur piece, then feature 1's main line and branch to its far north end.** From the south end
  of the piece (6699,-3777) up its staircase, through its footbridge gap (about 6747,-3902), then onto feature 1's
  main line at the junction corner (6817,-4078), on to the branch's far north end (about 6982,-4545), the end the first
  trial never confirmed ridden. No slowdown away from gaps, no off-rail samples. At the join the owner said the spur
  "ended on an odd angle for connection", then agreed to leave it until the connecting side-track rails are built
  (decision 1 leaves the side track as a gap); not filed as a snag.
- **Feature 1 second main-line track, from its second junction corner (6825,-4088), through the crossing gap and
  feature 2 to the second bridge gap.** About 4 minutes. **Defect: derail.** At full speed (about 9 blocks/s) the cart
  stopped dead at about 7404,-4117, roughly 11 blocks before the second bridge gap on this track. Live read at that
  moment: the rail at 7404,19,-4117 was air; the saved spec `railway_57_m33` has a `south_west` rail there. The
  rails on either side matched the spec, and so did every other cell in the 8 by 9 block area scanned (x 7402 to 7409,
  z -4120 to -4112, y 19). The block under it (7404,18,-4117) is gravel, so it was not a lost-support pop-off. The
  overnight apply reported 0 read-back mismatches for this feature, so either the read-back missed the cell or the
  rail was removed after the apply; the cause is not established. The owner restored the rail by hand the same day
  (live now: `south_west` rail). Filed in the world repo as snag S-152 on issue I-079 for the tool-side question:
  why read-back passed, and whether anything removed the rail. This is a main-line defect, so under the pass bar the
  result is "not good enough yet" until that is answered.
- **Feature 4 second track, from its join end (7548,-3904) to its south end.** About 50 s after a 30 s wait at the
  start. No slowdown or off-rail sample away from the footbridge gaps; left the rail at the open south end.
- **Feature 2 first track from just past the second bridge gap (7473,-4020) through to feature 4's south end.** One run
  of about 70 s. No slowdown or off-rail sample before the Bitterne Road West footbridge gaps, where it slowed and
  dropped slightly as on the other rides. This closes the stretch between the two features.
- **Feature 3 spur piece 4, second track (from 6706,-3777 up to the junction at 6797,-4025), continuing on the main
  line over the crossing gap and feature 2 to the second bridge gap.** About 3.5 min. The owner bounced off a loose
  minecart on the line shortly before the level crossing and had to recover (about 10 s of crawling in the log); no
  derailment. The spur-to-main-line join rode without slowing. The cart is not part of the build.
- **Sampled, not ridden:** by the owner's decision on 2026-12-02 ("we're not testing all track like this") the rest was
  not ridden: the other two pieces of the spur group that start beside piece 4, feature 1's other branch tracks, and the
  open south end of feature 3. Every ridden pattern (staircase curves, powered straights, junction corners, footbridge,
  crossing and bridge gaps, open ends) rode clean apart from the missing rail above.
- **Owner's closing word:** "I think we're good" (2026-12-02, after the last ride). I recorded this as their
  word on the rides, not as the formal verdict, because a main-line defect counts as "not good enough yet" under the
  pass bar. **Formal verdict (owner, 2026-12-03): good enough.** The owner accepted it with S-152 (cause of the missing
  rail and the passing readback, I-079) kept open as a tool follow-up, so the pass bar's main-line-defect rule was
  waived for this trial by the owner's decision. The final cost figures and the footprint scan are in "Final cost and
  footprint scan" below; the decor-sidings brief (step 7) is cleared to start.

### Missing-rail investigation (#551, 2026-12-04)

The fresh, read-only MCP audit of `railway_57_m33` checked **all 1,159 rails** against
the saved spec: **zero mismatches**, including `7404,19,-4117` (`south_west`, with
the game's additional `waterlogged=false`). Every spec rail also matches journal
entry **2699**, whose planned-write blob is `beae9438dd066948a378306117828d0f`.
The target is a planned write, rather than an omitted cell. The evidence is retained
in the world's `verification/task-551/rail-audit.json`.

Entry 2699 began at `2026-12-02T04:15:51Z` and landed with zero mismatches at
`04:18:10Z` (finish entry 2700). Its result report records 62,900 readback positions
and one retry of nine positions. The recorded builder revision
`f578bb866e304277f7bd00e20f0d11096aca3f66` reads **the entire plan again** after
each retry, so the retry does not intentionally drop non-retried cells. No later
journal build/undo entry touches this cell or writes the target position. The
original report does not retain individual observed states or the nine retry
coordinates; the journal blob records intended states, not observed states.

**Cause boundary:** the historical removal mechanism remains unknown. The owner's
repair prevents reproduction of the original missing block, and the retained records
cannot establish when it disappeared. The loose minecart is not evidence that it
removed the rail. A separate, deterministic regression does reproduce a timing gap:
a rail disappears after its position was read during a broad scan, yet the old apply
lands from the earlier observation. This demonstrates a possible failure path,
not proof that S-152 followed that path.

The apply now freshly rechecks every planned rail after the broad readback, evicting
rail positions from the live cache first. It uses these newer states for the existing
bounded retry and journal-finish checks. Missing rails are retried; persistent loss
keeps a strict apply begun. Result reports retain `rail_audits` for the initial check
and each retry: time, checked count, mismatch count and every observed rail state.
This adds a small rail-only scan after each broad scan, including crossing applies;
applies without rails incur no additional scan. It cannot detect removal after the
last observation. Synthetic tests cover loss during a scan, persistent loss, and
fresh MCP reads despite cached earlier states. No live blocks were changed for #551.

**S-152 check line:** all current feature rails match the spec; a reproduced readback
timing gap has regression coverage and retained audit evidence. The historical cause
remains unestablished. The owner subsequently chose to skip further investigation,
suggesting the rail might have been removed by accident. Task #551 and I-079/S-152
are closed on that basis, with accidental removal recorded as a possibility rather
than an established cause. The landed audit remains. Trial D's accepted verdict is
unchanged.

### Human-fix list (coordinates)

Defects (fixed by #480 plus a re-apply of feature 1, not by hand):

| Cell | Built as | Should be |
| --- | --- | --- |
| 6805,16,-4047 | east-west | north-west corner (plan 3 spur meets plan 4) |
| 6807,16,-4061 | north-south | north-west corner (plan 1 main line starts; plans 2 and 3 arrive) |
| 6817,16,-4078 | north-south | north-west corner (start of the main line; plan 4 arrives) |
| 6825,16,-4088 | north-south | north-west corner (plan 0 track 1 start; plan 2 arrives) |

Expected gaps for a person or a later feature:

| Where | Kind | Cells |
| --- | --- | --- |
| 6872,-4194 to 6873,-4195 and 6875,-4193 to 6876,-4194 (plan 0); 6857,-4199 to 6858,-4201 and 6860,-4198 to 6861,-4200 (plan 1) | footbridge (way 28019377), deck height unknown | 3, 3, 4, 4 |
| 6976,-4342 to 6983,-4345 and 6976,-4337 to 6982,-4340 | level crossing | 11, 10 |
| 6975,-4524 to 6977,-4529, 6979,-4525 to 6982,-4531, 6979,-4536 to 6982,-4542, 6983,-4537 to 6986,-4543 | overhead decks (ways 153798212, 746773187), height unknown | 8, 10, 10, 10 |
| 6817,-4078 to 6822,-4092 and 6826,-4103 (plan 1 track 1); 6796,-4034 to 6807,-4061 (plan 3 track 0); 6807,-4061, 6825,-4088, 6805,-4047 (single cells) | junction side tracks | 20, 1, 39, 1, 1, 1 |

The two mapped rail bridge spans (near 7285,-4290 and 7415,-4107) lie beyond feature 1's box and are not built.

### What it cost

| Item | Value | Method |
| --- | --- | --- |
| Models and efforts | main thread Sonnet 5.5, effort `high`; implementation and review subagents Sonnet | `get_session`; subagent briefs |
| Wall clock | about 19 hours session time (2026-11-23 15:48 to 2026-11-24 10:58 UTC), mostly waiting on world access, a usage limit pause and tickets | `get_session` timestamps; not active time |
| Session tokens | not measured; no billed total was read | `get_usage` was not called, so none is claimed |
| First apply, 2048 box (abandoned) | about 1 hour, stopped by the owner, nothing landed | apply log; cause: unordered batching made about 4,031 paced scans instead of 516 (#464) |
| Second apply, 512 box, 24 leaf mismatches | landed, then rolled back | readback report; cause: oak leaves planted without `persistent` (#469) |
| Third apply, 512 box, clean | about 4 minutes: readiness 22 s, surface warm-up 52 s, backup 11 s, journal begin 75 s, writes 13 s, flush 3 s, readback 51 s plus retry | result report `timings_seconds` |
| Ghost ground | applied in two runs (29 and 20 cells) for the corridor and its margin; 11 corridor cells had been missed | scratchpad logs; the ticket's claim that the corridor had ghost ground was wrong |

### What looked right and wrong

Right: the line follows the real alignment; corners inside runs and next to bridge and crossing gaps are correct (a scan
of all 2,850 rails against their path neighbours found only the four cells above); powered rail and torches landed
as planned; the cut-and-join chain works as designed across plans; the junction rule left side tracks as gaps with
end records.

Wrong or costly: the four junction corners; a read-back that treated leaf properties as mismatches; an apply
prefetch that scaled with scan count, not volume; the readiness gate refusing a railway for missing aerial
(#454); the lock wrapper losing the lock for the builder (#478).

A height comparison with the old 2048 plan found only 94 rails differing, all by +2 and all at the east end of the
main line (x 7198 to 7231, z -4349 to -4330, join level 19 against 17). The probable cause is the profile fit near
the clipped box edge; not confirmed. The owner should look at that stretch next ride.

### Process fixes this trial caused

Merged: #450 structure evidence, #451 deck gaps, #452 junction gaps, #453 apply stage name, #454 railway readiness
without aerial, #464 box 512 and ordered scan batching, #469 leaf state. Filed: #468 supported wait for a busy
suite, #478 live apply wrapper, #479 dry-run lists every readiness gap, #480 corner shape at junction join cells.
No world snags were filed: the defects are tool defects with tickets.

### Overnight run, 2026-12-02: feature 1 re-applied, features 2 to 4 built, no ride yet

Run by an unattended Sonnet 5.5 session on #384. **Ride result per track: pending (nobody has ridden features 2 to 4
or the re-applied feature 1). Owner verdict: pending.** Nothing below is a verdict; it is what was built and read back.

**Feature 1 re-applied with the #480 fix.** `site_recover.py recover 54,-34 --apply` does nothing here: it resolves an
unfinished journal entry, and none was in flight. The whole-feature rollback is `element_undo.py railway_54_m34 --apply`
under `site_apply.py run`. Without `--force` it refused before writing (the readiness gate for rebuilding a whole cell:
validation, unaccounted feature plans, aerial), after about 6 minutes of checks. With `--force` it undid the entry in
about 2 minutes (100,826 positions, 15,798 blocks changed back to ghost ground). The saved spec dated from 2026-11-24,
before #480, so it was moved aside (git history keeps it) and the feature was re-planned with
`railway_build.py --cell 54,-34`: the same 100,826 positions (11,374 boxes against 11,375), five lines, nine tracks,
2,850 rails (1,280 powered), 1,280 torches. Applied with `site_apply.py run`: 15,840 positions changed, read-back 0
mismatches after one retry round of 34 positions. All four junction cells read back **live** as `north_west` corners:
6805,16,-4047; 6807,16,-4061; 6817,16,-4078; 6825,16,-4088.

**Features 2 to 4.** Start cells 56,-35 and 56,-34 were not usable. 56,-35 is no longer proposable (after feature 1 no through line has a
block in the part of that cell its box leaves uncovered); 56,-34 and 57,-34 fail loudly: `bridge gap straddles the planning box edge at 7461,-4033`
and `7465,-4033` (their boxes end at z -4033; the bridge from 7415,-4107 to 7474,-4020 crosses it). The proposable start cells after each landing
were chosen from the live joins; nothing was improvised. All planned with failures lists empty.

| Feature | Start cell | Footprint (x, z) | Own rails (powered) | Torches | Planned positions | Changed | Read-back | Apply (UTC) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `railway_54_m34` (again) | 54,-34 | 6793..7231, -4544..-4033 | 2,850 (1,280) | 1,280 | 100,826 | 15,840 | 0 mismatches after 1 retry of 34 | 03:50 to 03:57 |
| `railway_57_m33` | 57,-33 | 7232..7555, -4342..-3905 | 1,159 (201) | 201 | 62,900 | 12,288 | 0 after 1 retry of 9 | about 04:05 to 04:18 |
| `railway_53_m32` | 53,-32 | 6696..6806, -4032..-3777 | 1,362 (633) | 633 | 43,580 | 7,166 | 0 after 1 retry of 23 | 04:36 to 04:39 |
| `railway_58_m31` | 58,-31 | 7545..7731, -3904..-3649 | 829 (157) | 157 | 42,550 | 12,353 | 0 after 1 retry of 4 | 04:46 to 04:50 |

Read-back covers every planned position (the apply's own readback, `verification/site/<name>-result.json`); journal write
positions equal planned positions and no guard positions were added in any feature. I also read back live: the four
junction cells, and a rail plus its torch for features 1, 2, 3 and 4 (powered, torch lit two blocks below). I did not scan
for blocks outside the footprint beyond that. The house-façade guard (I-009) wrote footprint-hit reports for two features
that did not stop the apply: 3 cells at Priory Road (7280..7281, -4290..-4289, the first bridge gap) and 122 cells at Bitterne Road West
(7660..7686, -3739..-3713, the overhead gaps there): raised gravel, stone and rail that the guard reads as a façade standing
more than 2 blocks above lidar ground. Look at both places on the ride; they are embankment beside a road overpass, not extra writes.

**Seams.** Every outgoing join of an earlier feature lands on a rail of the next feature at the recorded level:
the two main-line tracks at 7231/7232 (level 19), the four spur tracks at z -4033/-4032 (level 16), the two main-line tracks
at z -3905/-3904 (level 19), and the two feature-3 tracks that run north into feature 1 (level 16). Checked from the saved specs.

**Open ends (live joins outside the trial corridor, deliberately not built).** Branch, north end of feature 1: 6982,-4544 and
6986,-4544, heading north at level 16 (a feature starting at 54,-36 plans cleanly, about 29,000 positions, and would continue
to z -4800). Spurs, south end of feature 3: five tracks at z -3777, x 6699, 6703, 6706, 6711, heading south at level 16
(start cell 52,-30). Main line, south end of feature 4: 7723 and 7728 at z -3649, heading south at level 19 (start cell 60,-29).
The corridor in the ticket stops at cells 52..58, -35..-31; every cell in it with a through line is now covered.

**Human-fix and gap list (coordinates), features 1 to 4.** Each gap has end records (level and direction) in the feature's saved
spec under `site/builds/`. Gaps are columns the line deliberately did not build; nothing here is a defect unless the ride says so.

| Kind | Where | Cells | Notes |
| --- | --- | --- | --- |
| level crossing | 6976,-4342 to 6984,-4345 and 6975,-4337 to 6982,-4341 | 11, 10 | cell 54,-34; ends level 16; for #385 |
| junction (side track) | 6796,-4034 (39); 6817,-4078 (20); 6805,-4047, 6807,-4061, 6825,-4088, 6826,-4103 (1 each) | feature 1 | main line laid through, side track left a gap |
| junction (side track) | 6795,-4032 (8); 6759,-3908, 6777,-3979, 6797,-4025 (1 each) | feature 3 | |
| overhead deck, height unknown | 6857,-4199; 6860,-4198; 6872,-4194; 6875,-4193 (footbridge, way 28019377) | 4, 4, 3, 3 | |
| overhead deck, height unknown | 6975,-4524; 6979,-4525; 6979,-4536; 6983,-4537 | 8, 10, 10, 10 | ways 153798212, 746773187 |
| overhead deck, height unknown | 6746,-3907; 6747,-3901; 6751,-3900; 6755,-3898 | 7, 8, 7, 8 | way 174607442, feature 3 |
| overhead deck, height unknown | 7651,-3753; 7654,-3755; 7667,-3730; 7672,-3729 | 4, 4, 12, 14 | ways 87257681, 167974361, feature 4 |
| rail bridge (carries the rail) | 7282,-4290 and 7284,-4293 | 20, 20 | map bridge E15/1; ends level 19, east side 7281..7283, north side 7291..7293 |
| rail bridge (carries the rail) | 7411,-4106 to 7473,-4020 and 7414,-4108 to 7474,-4020 | 147, 147 | ends level 19; no source way |

Feature 2 has only 201 powered rails of 1,159 (17%), so carts will coast through its staircase stretches.
Feature 4's 157 of 829 (19%) is the same pattern. This is the corner-heavy staircase noted in the first trial, not a new fault.

**Cost of the overnight run.**

| Item | Value | Method |
| --- | --- | --- |
| Models and efforts | main thread Sonnet 5.5, session effort `high`; no subagents; the build role in `build_roles.py show` is `claude-sonnet-5-5-medium`, so effort was one level above the role (set when the session was started, not raised by me) | `get_session` on this session |
| Wall clock | about 85 minutes, 03:29 to 04:55 UTC, mostly readiness preparation and dry-runs (feature 3: about 14 minutes of preparation, feature 4: about 6) and four applies of 3 to 13 minutes | session timestamps; apply logs |
| Session tokens | about 203k tokens in the context window at 04:55 UTC (20% of a 1M window); this is a window reading, not a billed total, and does not include subagents (none were used) | `get_usage` context reading |
| Plan limit | 45% of the 5-hour window and 17% of the weekly limit used at that moment (account-wide, shared with other sessions) | `get_usage` plan reading |
| Apply stages (feature 1) | readiness 30 s, surface warm-up 65 s, backup 12 s, journal begin 96 s, writes 13 s, flush 5 s, readback 64 s plus retry | result report `timings_seconds` |

**Process findings (tool; filed 2026-12-03 as #552, and the missing-rail readback question S-152 as #551).**
1. `railway_build.py --cell` reads WGS84 GeoJSON and crashes with `OverflowError: cannot convert float infinity` on the OSGB copies in
   `verification/site/osm27700/rail_trial_384__*`; the usable inputs are `reference/vector_map/rail_trial_384/*`. It should refuse a
   file whose `crs` is EPSG:27700 with a clear message.
2. The whole-feature undo asks for whole-cell rebuild readiness (validation, aerial, unaccounted plans) that a railway never needs, and its check takes
   about 6 minutes; the railway undo should use the railway readiness gate (as `apply` does) so it does not need `--force`.
3. A new railway spec cannot be prepared until its plan is journalled: `prepare --feature` says `not a railway feature planned in the journal`
   until `cell_registry.py propose-features --cell <home> --record` has run, which also records houses and ponds in the same cell. The dry-run does not say so.
4. Whole-feature rollback uses `element_undo.py --world <world> <railway-feature> --apply` under `site_apply.py run`.
   `site_recover.py recover` only resolves an interrupted apply; it cannot undo a completed railway feature.

Features 2 to 4 were ridden (sampled) on 2026-12-02 and the verdict was recorded on 2026-12-03; see "Ride result" and
"Final cost and footprint scan" above and below.

### Final cost and footprint scan (2026-12-03)

**Footprint scan: nothing written outside the footprint.** Method: read-only, offline. The journal's begin entry for
each railway apply (seq 2686, 2699, 2717, 2736) stores the position set it wrote (blob `registry/blobs/<id>.json.zst`,
run-length coded `x, z, y0, y1, prior block`). Every position was compared with the plan boxes in the saved spec
(`site/builds/<feature>.json`, `plans[*].box`). No live world access, no player move, no lock.

| Feature | Journal positions (= planned, = `n` on the begin entry) | Outside plan boxes | Written x range | Written z range | Written y range |
| --- | --- | --- | --- | --- | --- |
| `railway_54_m34` | 100,826 | 0 | 6793..7231 | -4544..-4033 | 11..28 |
| `railway_57_m33` | 62,900 | 0 | 7232..7555 | -4342..-3905 | 8..28 |
| `railway_53_m32` | 43,580 | 0 | 6696..6806 | -4032..-3777 | 9..24 |
| `railway_58_m31` | 42,550 | 0 | 7545..7731 | -3904..-3649 | 12..29 |

The four footprints do not overlap each other in x and z (feature 54 ends at z -4033 where 53 starts at -4032; 54 ends at
x 7231 where 57 starts at 7232; 57 ends at z -3905 where 58 starts at -3904), so no feature overwrote another's blocks.
The façade-guard "outside" reports (3 cells in `railway_57_m33`, 122 in `railway_58_m31`) are the house-façade check
reading raised embankment near road overpasses as a façade; they are reports, not writes, and the journal positions above
all lie inside the boxes. Not covered by this scan: blocks changed by the game after the apply (lighting, falling or
decaying blocks), the owner's hand fix of the rail at 7404,19,-4117, and a loose minecart on the line (an entity, not a
build block). Nothing seen on the rides or in the read-backs suggested a stray change.

**Cost, all of Trial D.** Figures come from the rows already recorded above; where a figure was not measured it is
marked so and no total is claimed.

| Item | Value | Method |
| --- | --- | --- |
| Models and efforts | Sonnet 5.5 on the main thread: first-day session `high` with Sonnet subagents; overnight run `high` (role `medium`); ride and verdict sessions not recorded | `get_session` and briefs (see the two cost tables above) |
| Applies landed | 4 features, 250,000-odd planned positions (100,826 + 62,900 + 43,580 + 42,550 = 249,856), feature 1 applied twice (first apply 2026-11-24, re-apply 2026-12-02 after #480) | result reports |
| Apply time (clean applies) | about 4 minutes for feature 1 (first time), 3 to 13 minutes each for the four overnight applies | result `timings_seconds`; apply logs |
| Wall clock | first day about 19 hours session time (waiting, not active); overnight about 85 minutes (03:29 to 04:55 UTC, 2026-12-02); rides about 1.5 hours between the first and last ride commits (12:10 to 13:45 UTC, 2026-12-02) with the owner present | session timestamps; commit times |
| Session tokens | first day not measured; overnight about 203k in the window (a window reading, not a billed total); ride and verdict sessions not measured. No grand total is claimed. | `get_usage` was not called on the first-day and ride sessions |
| Rework paid for by the trial | one abandoned 2048-box apply (about 1 hour), one rollback (leaf state, #469), one whole-feature undo and re-apply (#480) | cost tables above |

Rework is the largest cost: the tool fixes listed under "Process fixes this trial caused" came from this trial, which is its
purpose. A clean run of the same four features, with those fixes in, took the overnight session about 85
minutes of mostly readiness preparation and dry-runs.

### Ready for decor sidings and yards?

**Yes, for clean runs (owner verdict 2026-12-03).** The owner ruled Trial D **good enough**, with the missing-rail
question (S-152 on I-079: why the readback passed, and whether anything removed the rail) carried as a tool follow-up
rather than a reason to wait. The brief for the study area (yard around 50.91436,-1.45871, MC 1901,-3299,
cell 23,-32; 17 sidings, 3 crossovers, 2 spurs, 20 switches, a viaduct) should say: best-effort decor, clean unbroken
runs only, never tied into junctions, reuse the cell journal, readiness gate and the new apply wrapper (#478), and
keep the powered-rail rule. Features 2 to 4 were built and ridden (sampled) for the verdict; feature 5 was not built
(start cells 56,-35, 56,-34 and 57,-34 failed, see the overnight run).

### Crossing (#385): the level crossing on Adelaide Road, cell 54,-34

**Verdict (owner, 2026-12-16): looks right**, after one correction (the first look found furniture hovering one block
above the pavement; see "What looked right and wrong"). Built as feature `crossing_54_m34_1` inside
`railway_54_m34`'s gap (6976,-4342 to 6984,-4345 and 6975,-4337 to 6982,-4341), joining the abutting line ends at level 17.

**What the evidence said.**
- Map evidence (nodes 2445985815 and 2674562937, one per track): `railway=level_crossing`, `crossing:barrier=double_half`,
  `crossing:light=yes`, `crossing:bell=yes`, `crossing:activation=remote`, a CCTV-monitored description. Road way 1206011,
  residential, asphalt, two lanes.
- Street View, seven frames from cell 54,-34 (`g00-y0`, `g00-y270`, `g01-y0/90/180/270`, `g10-y0`; saved under
  the world's `instance/streetview/`, never committed): the half barriers are shown raised in every frame, a thin white arm with red
  bands on a pale grey cabinet about 1.5 m high; the light units are a black panel with a red and white border and three
  red lamps, one each kerb, on a short dark post; the road is dark grey asphalt. No frame shows a bell housing or a
  lowered arm.

**Choices and why** (full record in the world repo, `registry/decisions/crossing_54_m34_1.json`).
- Barriers: two half barriers, one per approach, drawn raised: a 2-high `smooth_stone` cabinet (not light grey concrete,
  so it reads against the light-grey ghost ground) and a 6-high arm of alternating `white_stained_glass_pane` and
  `red_stained_glass_pane`, thin like the real arm. Posts are `polished_blackstone_wall`.
- Lights and bell: four units, one each kerb at both approaches, a one-block post with a `red_concrete` block as the lamp
  panel; two `bell` blocks, one per approach (a guess: no frame shows the housing).
- Road: tarmac (`gray_concrete`) laid by the crossing across both tracks, one spec holding both tracks through per-end
  `source` on the abutment ends. Centre line, zig-zags and pavements are ground-layer work, not this feature.
- Not built, because the tags do not say so: the warning-triangle sign, the CCTV pole, lighting columns.

**What looked right and wrong.**
- Wrong, first look: after the #589 and #590 planner fixes lifted the approach one block (#573 join pin), the spec was
  edited to raise every furniture piece by one. Only the pieces at the deck sit on ground that rose; four of the six
  columns (the far barrier and three lights, with the bell) then hovered one block above pavement that stayed at its old
  level. Fixed by lowering those four columns and re-laying the crossing. The cause was a blanket raise in the spec; the
  tool let it through without checking support, so the process fix is #595 (derive furniture height from the ground
  under each piece and flag floating pieces in the dry run), not a per-crossing patch.
- Right: after the fix, owner verdict looks right. Rails join the road with no step (deck y16, rail y17, step 0), and
  the approach rails, which the #589 staircase regroup can move up to 1.41 blocks from the mapped line, read fine.
- Styles were Claude's choices from frames, not owner-picked; the arm as thin glass panes and the red-concrete lamp were
  accepted as drawn.

**What it cost.** Figures not read from billing are marked.

| Item | Value | Method |
| --- | --- | --- |
| Model and effort | Sonnet 5.5 | session header |
| Design | one overnight session, 2026-12-14: frames, map tags, decision records, first specs | task notes; decision record timestamps (03:32 and 12:36 UTC) |
| Blocked time | about two days waiting on #574 and its planner fixes (#589, #590, #593); the owner chose to wait rather than build with `road.accept_step 1` | tracker notes |
| Build (old level) | built once at level 16, then undone for the re-land | world journal |
| Final apply | 305 positions, 0 mismatches, no retries; the correction was one undo plus one apply, not timed separately (logs start 15:29 and 15:30 UTC) | `site_apply.py` logs, 2026-12-16 |
| Session tokens | not measured; no billed total was read | `get_usage` was not called |

**Repeat for other crossings?** Yes, with two changes. Derive furniture height from the support under each piece rather
than editing y by hand (#595). Fetch frames once per crossing, record them as evidence, and keep the style choice in the
decision record so a rebuild repeats it without a second look. A crossing with no barrier, light or bell tags is a plain
crossing: road surface only, no furniture, no Street View needed.

## Ticket plan

Filed 2026-11-22 as #379 to #385 in `tasks/index.json`; the full text for each model is in its `notes`.

`builderTask` follows `docs/agents/model-and-effort.md`: true only for build design from evidence, a
representative build, or in-game judgement.

| Ticket | builderTask | Depends on | Scope in one line |
| --- | --- | --- | --- |
| #379 A. Railway evidence | false | none | Per-cell "has railway?" test; through line versus decor classification (decision 4); double-track pairing; points for level crossings (with barrier, light, bell tags), bridges, tunnels. Fixtures from the recorded GeoJSON and points. |
| #381 B. Line planner (pure function) | false | A | Snap, level profile, corridor, ballast, powered rail and torches, lidar planting (decisions 3 to 8); the planning box (2048 then, 512 since decision 17) with cut and join records; gaps at crossings, bridges and tunnels with end records (decision 10); fails loudly. Synthetic fixtures. |
| #382 C. Line feature integration | false | B | Journal ownership of the footprint, covered-cell marking and the instant skips (decision 2), structure backup, undo, read-back and retry, cell trees and decor skipping the footprint. `MemoryBlocks` tests. |
| #383 X. Crossing feature: spec and builder | false | C | Spec schema for a crossing (and the shared join records), the "not ready" gate, building the road surface, rails and gates/lights from a spec. Proposed addition: decisions 9 and 10 need this mechanism before Claude can design a crossing. |
| #384 D. Real-stretch trial | **true** | C | Build the trial corridor with the production builder and judge it in game (ride a cart, list spots for humans). Notes decor sidings as next step. |
| #385 Y. First crossing feature | **true** | D, X | Claude designs the crossing at about 6980,-4343 from the map tags and Street View, builds it, and judges it in game. |
| #380 G. Bridge and tunnel decisions | false | none | Owner conversation; output is glossary, rules and an ADR (see the scope note). |

Not filed: decor sidings (decision 14); the bridge and tunnel evidence, planner, integration and trial tickets
(decision 13).

### Add a newly recorded deck over a landed railway (#628)

Saving a station or structure spec reports any landed railway whose recorded deck
handoff differs. After recording the deck, re-run the railway planner with the
same cell and extracts, adding `--amend`:

```sh
python3 scripts/railway_build.py --world <world> --cell <tx>,<tz> --amend \
  --railway-extract <railway.geojson> --points-extract <points.geojson> \
  --roads-extract <roads.geojson>
```

This explicit path works on an already covered cell. It saves a separate spec
named `railway_<tx>_<tz>_deck_<original-journal-seq>_<amendment-number>.json`.
The spec contains the complete new corridor plan; dry-run and apply reduce it to
new positions only. Every recorded original position must still have its exact
planned state. Missing positions, changed formation or rails, moved profiles and
new solids colliding with another real owner refuse, including equal-state
collisions. New clear air at positions belonging to a later landed station or
crossing remains under that later owner's control, except that a solid inside
the new rails' required headroom is a conflict and refuses the amendment. No original railway,
station or crossing positions are rewritten. `--accept-shrink` cannot override
an amendment's addition-only checks.

Review the saved amendment with the usual saved-spec command, then apply it through
the normal locked `site_apply.py run` workflow:

```sh
python3 scripts/railway_build.py --world <world> <saved-amendment.json>
python3 scripts/railway_build.py --world <world> <saved-amendment.json> --apply
```

The amendment uses its exact landed parent's existing cell plan and railway
map/lidar evidence requirements; it needs no separate feature proposal. Ordinary
journal readback, recovery and ownership guards still apply. Railway coverage,
column reservations and station/structure/crossing readiness combine the original
railway with its current landed amendments. Undoing an amendment immediately
removes its deck metadata and its added positions from those views.

For rollback, target the **amendment name**, using the normal
`element_undo.py --world <world> <amendment-name> --apply` workflow. This restores
its pre-apply blocks while leaving the railway and later owners intact. Reapply
the same saved amendment normally. Multiple amendments must be undone newest
first and reapplied oldest first; the journal refuses undo or replacement of the
original railway or an earlier amendment while a dependent amendment remains
active. A changed/rebuilt original railway or changed predecessor list requires
a fresh amendment plan. Existing saved specs are never overwritten by `--amend`.
