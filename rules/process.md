REFINE PROCESS — HOW A PLACE BUILD IS RUN
Tool-repo rules (ai-worldbuilder/rules/). Derived from the Newtownton
process (Minecraft Magic), stripped of districts / vibe / whimsy.
Goal: real-world accuracy. Place memory stays in the active world's site/.

------------------------------------------------------------------------
1. WHERE THINGS LIVE
------------------------------------------------------------------------
 File inventory: docs/agents/layout.md. Place memory is in the active world's
 site/, registry/ and reference/; shared craft and process rules stay in this repo.

Naming: builds are <street>_<numbers>_<thing> for properties (e.g.
example_rd_20_22), <place>_<thing> otherwise. Modifications
of a built thing get a new name and declare `modifies=()`. Never edit a
BUILT plan in place to “fix” the world.

------------------------------------------------------------------------
2. THE CADENCE
------------------------------------------------------------------------
 Every build phase   frontage + plots survey (osm_footprints.py frontage /
                     plots; describe photo + aerial in 3–5 lines) → plan → preview → dry-run
                     guards (footprint + roof ridge-jog on the plan in site_kit.apply)
                     → apply → readback → walk → osm_footprints.py check →
                     python3 scripts/roof_lint.py --world <world> --all (recorded journal plans;
                     must exit 0 after pitched-roof builds) → client view from the
                     photo's camera beside the photo + top-down beside the aerial
                     (contact sheet) → notes.
                     Craftsmanship (rules/craftsmanship.md): airtight shell,
                     flanked glass, squared footprint, roof pitch/overhang —
                     reject lattice/carpet roofs and jagged 1:1 footprint walls in
                     preview, not after apply.
                     Readback/walk/patrol = blocks match the PLAN; only the
                     photo/footprint comparison shows they match THE REAL PLACE.
 Stop rule          a new build that needs a fix build for its own geometry
                     (blocked doors, wall in road) → revert + re-survey; never
                     stack _b/_c patches.
 After every apply   GLITCH PATROL of the cell just built:
                     scripts/site_patrol.py --world <world> --cell tx,tz
                     (docs/site-patrol.md). Log in REVIEWS.txt; file snags via
                     scripts/issues.py. The whole-world `sweep` and `views` are
                     owner-started only.
 Every 3 phases      scripts/cell_registry.py reconcile: drift from the journal.
                     Log REVIEWS; file snags.
 After a place done  FULL REVIEW of that place against photos / aerial.
                     Fix or schedule high issues before starting the next.

------------------------------------------------------------------------
2a. UNDO AND REPAIR (no region backups, ADR 004)
------------------------------------------------------------------------
 Region-file backup and restore were removed (ADR 004, task 40). Do not copy,
 snap or restore .mca files by hand.

 1. Kit builds: site_kit structure backup (verification/site/*-backup.json)
    stays the undo for planned kit applies; `site_recover.py` uses it for an
    interrupted apply.
 2. Trees and decor undo: scripts/element_undo.py (the mask check stays in the library).
    Prefer `element_undo.py --cell tx,tz --pass trees|decor` (or `redo_layer.py`). The plan-name route
    archives the mask under `masks/undone/<plan>.mask.json` after a clean undo (task 570) but
    an interrupted undo may leave it. After any undo, confirm no old mask remains
    (`ls worlds/<w>/verification/site/masks | grep <cell>`) before reapplying: a stale mask makes the
    next apply see every old crown as "trunk blocked" and collapse.
 3. Mess in a cell (blocks drifted from the journal): 
    `python3 scripts/cell_registry.py reconcile [tx,tz] [--fix]`.
 4. Interrupted apply (journal entry still `begun`):
    `python3 scripts/site_recover.py status` then `recover <tx,tz> --apply`.

 Always `server_save` / save the world before reading region files so they
 match what you think you are editing.

------------------------------------------------------------------------
2b. REFERENCE PASS (before / beside builds)
------------------------------------------------------------------------
 Follow reference/LOGGING.txt:
 - grep manifest before any download;
 - append one JSONL line per new file; set useful once;
 - open mosaics/contact sheets first; full-size Read only for a named fact;
 - never re-Read useful=no assets.
 Scope: houses (all sides, roof, floors + stair) and streetscape; gardens come
 from the ground/trees/decor passes. Street photos for fronts; aerial for
 roofs, rears and back gardens; same-terrace hints labelled `hint`. Interior
 rules: rules/frontage-and-evidence.md.

------------------------------------------------------------------------
2c. SPATIAL STRATEGY — RADIAL, NO GAPS
------------------------------------------------------------------------
 Rebuild ALL of an area. Do not leave weird unprocessed holes.

 Origin: the world's home cell, from its world frame and the focus note in
 site/COVERAGE.txt. Expand outward in Chebyshev rings.

 128×128 MC cells (aligned with sparse mc_tiles), ring order per
 rules/radial-good-enough.md. When a session ends mid-cell, leave IN FLIGHT in
 COVERAGE.txt.

 REGISTRY COVERAGE (scripts/coverage.py): the cell registry is the progress
 source of truth. A cell is DONE when its layers and features are complete and
 no open coverage warnings remain. Holds stay visible as status=held until
 cleared through cell_registry.py; a generated rollup never grants completion.

   After builds:       python3 scripts/coverage.py --world <world> write
   Before planning:    cell_registry.py next / status --cell tx,tz
                       python3 scripts/coverage.py --world <world> status --cell tx,tz
 The generated block in COVERAGE.txt is written by coverage.py — never hand-edit
 it. Handwritten notes outside its markers are preserved. No area register or
 separate completion ledger is needed.

 Revisits of processed ground: see rules/radial-good-enough.md.

------------------------------------------------------------------------
2e. CELL CADENCE (128² active patch, layered passes)
------------------------------------------------------------------------
 One ACTIVE CELL at a time (registry marker up), on the lowest incomplete
 ring. Cell done = registry DONE (rules/radial-good-enough.md), not perfection on every shed.
 Pass order and undo: rules/handoff-layered-passes.md (features, ground, trees, decor).
 Do not stack extra passes over the same ground.
 Build order: `next` builds a cell's planned features first (by id) on the lidar ghost ground, then the ground once, fitted around them (ground surfaces a feature's air-only margin below that air), then trees and decor; a cell with no planned features gets its ground first.
 Cross-cell features: a feature is one build whatever cell lines it crosses (water bodies are the exception, built per cell: see rules/water-body-builds.md); it is proposed and planned once, whole, in its home cell (most columns; a tie goes to the lowest tx,tz), and the other cells it touches count it as accounted for when that plan or dismissal is in the home cell. A plan or dismissal in a different cell does not account for it: propose and record in the home cell again, which dismisses a stray plan left elsewhere. Its apply needs only each touched neighbour's evidence current: `prepare --cell <neighbour> --apply --evidence-only` records that check and writes no feature plans; the neighbour's own feature groups wait for its own full `prepare --cell <neighbour> --apply` when that cell is started.
 Built layers stay done (ADR 011): a feature landed after the ground, or any later change, is a `dirty (done)` warning in `check`, never a queued redo. Redo a built layer only when the owner agrees or a sherlock review needs it.
 Next work: `python3 scripts/cell_registry.py --world <world> next` (snags never steer next).

 Lidar ghosts: docs/specs/lidar-ghost-v2-and-dryrun-reset.md. After
 `cell_marker --raise`, ring-2 frontier cells get **ghost ground** only (DTM), with
 top colour from DSM−DTM (`light_gray_concrete` ≈0, `gray_concrete` 1–2,
 `black_concrete` >2) so you can check feature location against the footprint.
 There are no volumetric feature ghosts and no ghost-feature strip on apply.
 Real ground supersedes ghost ground. `feature_build` dry-run must still list full
 shell cells (it must not drop columns owned only by ghost ground).

 1. Activate — raise the hazard-stripe marker (REQUIRED, first action on every new
    cell; it sets the registry marker = FOCUS, stays up across chats):
    `python3 scripts/cell_marker.py --raise tx,tz`.
 1b. Sources pass (once per new cell, before the build batch). Goal: a durable guide,
     not a token bonfire in every later chat.
       python3 scripts/cell_sources.py --cell tx,tz --write
     → site/cells/<tx>_<tz>-SOURCES.txt (committed). Then: fetch any missing aerial
     mosaic / street refs listed there; `ref_manifest.py add` with useful=yes/maybe;
     fill CHARACTER + TOKEN NOTES in the file; judge imagery once (mosaic/contact
     sheet, not dozens of full-size photos). One good source is enough: use it and
     build; do not hunt for a perfect one. Street View via the fixed pano-URL +
     thumbnail-URL method is logged in reference/SOURCES.txt (Street View: download PNG contact
     sheet via streetview_sample; kept frames go to gitignored photos).
     SOURCE CHECKLIST in that file lists checklisted provider ids for the cell (from place-sources).
     Log each attempt, hit or miss:
       python3 scripts/cell_sources.py --cell tx,tz --record SOURCE --result found|partial|none|blocked --note "..."
     Never retry a fresh TRIED source for the same cell without good cause (the
     script refuses unless --retry-reason is given). Evidence older than ~6 months
     is STALE: `--todo` lists it and `--record` may refresh without --retry-reason.
     `cell_sources.py --cell tx,tz --todo` lists TODO + STALE (exit 1 if any).
 2. Review neighbours — ground, trees and decor read evidence across the cell edge
    (paths, roads, hedges, canopy), so first check neighbours' registry status, masks
    and the aerial across the edge for continuity.
      cell_registry.py status --cell tx,tz
      python3 scripts/coverage.py --world <world> status --cell tx,tz
    Light character pass: note distinctive local features as snags (`scripts/issues.py`).
 3. Plan — `cell_registry.py next` picks the next layer or feature (snags never steer next).
 4. Features — each its own build, normal cadence (§2); registry marks built on clean apply.
 5. Layered passes — live flow per cell: claim lock; ground_layer.py --apply; trees_layer.py
    --apply; decor_layer.py --apply; per-cell patrol (docs/site-patrol.md); clean applies land
    journal entries (CellRegistry); release lock. Redo built layers with redo_layer.py
    (`redo` skill §2): only the requested layers are undone, and a ground-only redo keeps
    trees and decor.
    Dry-run first and check verification/site/<plan>-kinds.png against the aerial.
    Python: .venv/bin/python. Vegetation rules: rules/foliage.md.
 6. Cell complete — registry DONE (layers + features + no open coverage warnings). Only then
    cell_marker.py --clear tx,tz and move on: next cell on the ring, or ring r+1 when the
    ring is done. Cell order: north centre of the ring (north is smaller tz), then clockwise.
    Holds: `cell_registry.py hold`. Snags do not block DONE.

 Focus: the registry marker is the single source of truth for the active cell.
 ONLY cell_marker.py raises/clears it; never hand-edit registry JSON for focus.
 Raise refuses while another cell holds focus or any other live cell_marker_* journal plan
 exists, so there is at most one ring. Moving focus = --clear old, then --raise new.
 `cell_marker.py --status` shows focus + strays; --stray-clear tx,tz removes a leftover
 ring; --adopt tx,tz is a one-off bootstrap for an already-raised ring.

 Cell boundary marker (scripts/cell_marker.py): one flat black/yellow wool square on
 the cell bbox outer edge, ~30 blocks above the highest ground sampled in the cell
 (alternating like hazard tape). Raise replaces air only. Teardown clears the marker journal plan
 plus any black/yellow wool still on the cell perimeter. Never a wool colour fill.
 Markers are excluded from touched-column evidence (cell_marker_* builds).

------------------------------------------------------------------------
2d. GOOD ENOUGH — see rules/radial-good-enough.md (the one home for this rule)
------------------------------------------------------------------------
 Prefer finishing the next contiguous cell over polishing one property forever.

------------------------------------------------------------------------
2d-i. NEWER THAN MAP / LIDAR (user rule, 2026-10-15)
------------------------------------------------------------------------
 Vector map, lidar, aerial and street-level photos come from different years and can disagree. If ANY
 photo source (aerial, look-only streetlevel, shared photo archives) shows a building that is absent
 from lidar or from the footprint map, build it anyway: house only, usual conventions, trace the
 footprint from the aerial and record source + year in the build docstring and a
 journal note on the cell. Check osm_extract.py first for ways outside the map clip.
 Missing footprint feature builds are driven via residual_features
 (empty-world DoD / ADR 003).

 LIDAR IS A DATED SNAPSHOT TOO (user, 2026-10-16). Lidar can disagree with newer (or older)
 photos on footprint, height or roof (extension, new roof, demolition). Lidar stays the
 default for ground / eaves / ridge Y; where a photo clearly shows a later change, follow
 the photo and record source + year and the lidar mismatch in the build docstring and a
 journal note on the cell. Do not "fix" the photo to match lidar.
 Some lidar products filter 1-2 m features (cars, street furniture, bins, signs, low walls)
 as noise; national lidar composites are noisier — strip transitory hits, keep street furniture where
 practical (`rules/evidence-order.md`). Absence from lidar proves nothing for them; add them in
 the decor phase when reference materials show them.

 PRIORITY RULE OF THUMB (user, 2026-10-16). Code / tooling changes come before most other
 tasks. Fixing existing things comes before new builds. Order a session's pick: code
 changes, then fixes to what is built, then new builds / new cells.

------------------------------------------------------------------------
3. FULL PLACE REVIEW CHECKLIST
------------------------------------------------------------------------
 Integrity   audit drift, readback holes, floating attachables, broken
             multi-block items (doors, beds).
 Footprint   plan matches surveyed / aerial outline within ~1–2 blocks after
             Minecraft squaring (footprint-map shape is a prior; craftsmanship:
             rules/craftsmanship.md). Legacy lump notes live in the active world site/.
 Frontage    house fronts on the footprint line (osm_footprints.py
             check = OK); doors face their own street; names = real addr:street.
 Height      lidar Y for massing; photos for storeys / relative eaves.
 Roads       centreline/route OK; width/kerbs vs aerial — not stock edges.
 Openings    doors and windows in the right places and sizes (street side);
             glass flanked L/R with sill + head (rules/craftsmanship.md).
 Roof        form from aerial; pitch per CRAFTSMANSHIP §3 (terrace stairs /
             shallow slabs); overhang; sealed skin — not lattice/carpet.
 Materials   palette reads as the real elevations from the public street
             (generator brick/carpet is placeholder only).
 Access      public routes stay walkable; no sealed dark voids on routes.
 Whole       every house: all elevations, roof form, floors + stair. Gardens
             and boundaries are ground/trees/decor (HANDOFF-LAYERED-PASSES §1).
 Privacy     rules/frontage-and-evidence.md (floors + stair only, no interiors).
 Done-bar    meets rules/radial-good-enough.md per property (not chimney pots /
             garden furniture).
 Evidence    client view from reference photo camera beside the photo;
             top-down view beside the aerial;
             3 written matches/mismatches in REVIEWS.
 Records     issue notes and reference/manifest match the world.
 Backups     kit structure backup present.

Outcome: each finding → a snag on an issue (`scripts/issues.py` / `snag` skill).
“Replace what does not match evidence” is a valid action.

------------------------------------------------------------------------
4. WHAT MAY BE REPLACED WITHOUT ASKING
------------------------------------------------------------------------
 - Anything built by this kit (recorded journal ownership) may be
   repaired or replaced after a review. Record as a modification build
   with its own backup; log the reason on the issue fix log.
 - Leftover vendor or generator terrain/buildings may be refined when
   evidence shows they are wrong. Back up first. Prefer local edits over
   regenerating wide areas.
 - Still careful with stocked containers (move contents, don’t destroy).

------------------------------------------------------------------------
5. MANY THREADS, ONE WORLD
------------------------------------------------------------------------
 - Live execution and lock ownership: rules/slow-commands.md#execution.
 - Player moves: import `mc_player.move_player(why=…)` from scripts, or
   `python3 scripts/mc_player.py --world <world> move --why "…" …` from an agent. Why is
   required and is spoken in Minecraft as `[AI-builder] …` before the
   hop. No raw MCP player teleport.
   The CLI refuses moves while another owner holds a fresh site lock and ignores
   `merge-<pid>` locks. On refusal, wait for the rebuild to release the lock.
   For moves under your own lock, use `site_lock.py run <owner>` or set
   `SITE_OWNER=<owner>`. Sessions with the same owner name share that identity.
   Use `--override` only when the owner asks. Moving the player away from a
   running apply unloads its chunks. The writer brings a displaced player back
   and repeats the write (also one that failed on an unloaded chunk); after four attempts at
   one write, or six pull-backs in one apply, it stops with the entry left `begun`.
   Within one apply, entity summons are never repeated: a move during them prints
   a warning (`writer_warnings` in the result file), so check those entities.
   Recovery that lands an interrupted apply summons only the journalled entities
   not already in the world (same type and place; item frames and leash knots by
   block). If that check or a summon fails, the entry stays `begun`. A re-apply
   keeps a failed apply's report as `<plan>-seq<N>-result.json`.
 - Apply path: site_kit.apply() journals `begun` before any live write and
   `landed`/`mismatched` after readback (CellRegistry). An unfinished `begun`
   entry keeps the cell from DONE.
 - Interrupted apply: `python3 scripts/site_recover.py status`, then
   `recover <tx,tz> --apply` (land if world matches plan, else roll back to the
   structure backup). Never with a fresh lock held by someone else.
 - Mess in a cell: `python3 scripts/cell_registry.py reconcile [tx,tz] [--fix]`.
 - Preflight blockers: every `needs-prep` blocker prints `[clear: <command>]`
   (`check --cell` prints `clear:` lines). Run that command; never hand-edit blocks
   or the journal. Mismatched apply: `reconcile <cell> --fix` first. If it says still
   mismatched, re-apply the plan (`reapply_feature.py <plan> --apply`, or `redo_layer.py`
   for a layer). A plan's redo or undo may pass its own mismatch; other plans stay
   blocked until it lands. A mismatch wholly superseded by later landed plans blocks
   nothing, and `reconcile --fix` marks it landed. Space a mismatched apply cleared counts
   too, even when it owns no position: `reconcile --fix` lands it once the owned and
   cleared positions read back (any water or lava in cleared space is accepted).
   Rule: docs/archive/284-preflight-blocker-commands.md.
 - Mismatched undo (`undo --no-strict`): the plan is not voided. `reconcile --fix`
   lands it only when every block it writes (and no later build has written) reads
   back, and never re-writes it; otherwise run the undo again under the site lock
   (`element_undo.py <plan> --apply`; this also removes a newer build of that plan).
 - Work selection and dispatch: the cell-orchestrator skill (below).
 - Offline work may run in parallel (design, photo markup, previews of
   region files) but must not apply builds.
 - The files are the memory. Leave nothing important only in a chat.

------------------------------------------------------------------------
6. RUNNING THE CELL REGISTRY
------------------------------------------------------------------------
 Use .agents/skills/cell-orchestrator/SKILL.md for `next`, dispatch, stop limits,
 unattended runs and end-of-run records. It builds each task in a fresh session.
 Read rules/rules-context.md for the task's context and use existing reference
 files through the manifest (rules/reference-token-budget.md).

 At the end of a build, release the lock and save the world; record reviews and
 token lessons in place memory. Run `python3 scripts/site_cleanup.py --world <world> due` (rules/cleanup.md), then refresh the coverage rollup with
 `python3 scripts/coverage.py --world <world> write`.
