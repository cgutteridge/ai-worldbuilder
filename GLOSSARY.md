# ai-worldbuilder

Domain language for the reusable worldbuilder tool. World-specific vocabulary lives in each world repo.

## Worlds and tools

**Worldbuilder**:
The reusable AI tool for building and refining Minecraft worlds from real-place evidence. One checkout; many worlds possible; exactly one world active at a time.
_Avoid_: refine tool, legacy generator refine, Southampton Refine (as the tool name)

**World**:
One game place under construction (offsets, gameworld id, cell registry, issues, feature/tree build scripts, local providers). Lives in its own repository, checked out under the worldbuilder’s gitignored `worlds/` folder.
_Avoid_: site (as the name of the whole place), project, instance (unless meaning the Minecraft launcher instance)

**Active world**:
The single world the worldbuilder is pointed at right now. Chosen by system-level configuration (`active_world.py`), not by which folder you happened to open.
_Avoid_: current cell, current queue item

**System provider**:
A reference feed whose geographic scope is nationwide or wider (UK / England or above), kept in the worldbuilder so every world can use it (`config/system-providers.json`; code under tool `providers/<id>/` when `package` is set).
_Avoid_: global source, default source

**Local provider**:
A reference feed below national scope (city, campus, single site). Kept in that world’s repository (`config/local-providers.json`; tools under world `providers/<id>/` with a catalogue `package` field). When adding a provider, ask local vs system; rule of thumb: below national → local. Loaders resolve `package` against both system and world roots (`cell_sources.provider_package_dir`).
_Avoid_: place source (as the only term)

## Trackers

**System tracker**:
Matt-style task index for worldbuilder engineering (`tasks/`). Lives only in this repo.
_Avoid_: tooling queue, world-queue files (for system work)

**World tracker**:
That world’s cell registry (next work + issues). Never holds system engineering tasks.
_Avoid_: TODO.txt, retired world queue files, system tasks in the world registry

**Builder task**:
A system task (`builderTask: true`) whose process uses an AI model as the builder: a model interprets place evidence into a build design or spec, runs a representative build, or judges the built result in game. Includes spikes and trials. Runs on the same models and effort as real build runs, because it tests the model's decisions, not just the code. Rule: `docs/agents/model-and-effort.md`; sizing: `docs/agents/issue-tracker.md#sizing-tasks`.
_Avoid_: Claude task, requiresClaude, AI task

**Non-builder task**:
A system task (`builderTask: false`): no AI model is used in the process. It may still touch Minecraft (a scripted apply, a read-back scan, a live check with no model decision). Any model can do it; fixtures and unit tests are enough to finish it. A task with a lot of non-builder work and some builder work is split in two, builder task blocked by non-builder task.
_Avoid_: offline task (it can use the live world), coding task

## Cells and registry

**Cell**:
A 128×128 Minecraft block patch on the world grid (`tx,tz`), sized and given a home cell by `config/world-frame.json` via `cellmath`. Work is planned and recorded per cell.
_Avoid_: chunk (unless meaning an MC chunk), tile (unless meaning a map/lidar tile)

**Cell registry**:
`CellRegistry` over the cell journal (`registry/journal.jsonl`), driven by `scripts/cell_registry.py`. Progress, holds, ghost state, ownership and notes are views folded from the journal, not stored files. Paths are per active world — never share with a donor or bake-off save. See [ADR 004](docs/adr/004-cell-journal.md).
_Avoid_: stage-files-as-progress, retired queue/focus files, `*-cells.json`, `registry/cells.json` as a writable record

**Cell journal**:
The single append-only `registry/journal.jsonl`. Each entry is written `begun` (fsynced) before any block write, then `landed` or `mismatched` after readback. `CellRegistry.change(intent)` (Build, Undo, Note) is the only writer; `view()` returns a frozen per-cell `CellView`.
_Avoid_: stage files, apply log, verification JSON as progress SoT

**Reconcile**:
`cell_registry.py reconcile [CELL...] [--fix]`: compares the journal to actual blocks; with `--fix`, re-commits recorded plans over MCP. Replaces cell repair and `check_world_presence`. A "mess in a cell" is fixed this way, never by region restore.
_Avoid_: region restore, repair-by-snapshot

**Recover (interrupted apply)**:
`site_recover.py`: resolves **one** unfinished journal entry (land it if blocks already match the plan, or roll back to the pre-apply structure). Not for general drift — use reconcile for that.
_Avoid_: using recover as a substitute for reconcile

**BlockStore**:
The one real seam under the journal, with `LiveBlocks` (MCP `block_scan_region`), `MemoryBlocks` (tests), and `RegionBlocks` (read-only `.mca` for planning / dry-run after a server save; #111). Live applies and readback stay on MCP. Planners that still say `World` use a duck-typed facade (`planning_world()` for disk, default `World()` for live).
_Avoid_: region backup, snapshot, writing or restoring region files; parsing `.mca` for live apply readback

**Element**:
One of the lasting kinds of physical place content a finished cell must cover: **feature**, **ground**, **trees**, or **decor**. Excludes **lidar ghost** (placeholder), neutral ownership and the required **road-name label** entity layer.
_Avoid_: aspect, strand, real pass (as the concept name), layer (as the superclass — features are not layers), build (the apply intent)

**Feature** (registry):
A named major build (house, bridge, …) with status `proposed|in_progress|built|…`, optional ownership files under `site/builds/`, and the list of cells its volume touches. One **Element**; not a layered pass.
_Avoid_: layer pass, decor prop, queue item

**Railway line feature**:
A named feature carrying one or more through railway tracks with their ballast, side slopes and low planting. It joins neighbouring route features and leaves structure gaps for their own features.
_Avoid_: railway layer, rail pass

**Structure feature**:
A bridge or tunnel carrying a mapped route, including its approaches and the space needed to use it. One feature may span several cells and extend below, through or above ground.
_Avoid_: bridge layer, tunnel layer, per-cell structure fragment

**Structure complex**:
One structure feature made of members that share three-dimensional volume or a carried route: a deck with its supports, approaches, towers, shared abutments, parallel structures. Each member is read on its own; the plan sets the shared levels, approaches and clearance. A lone structure is a complex of one member. The route or water passing under a member is not a member.
_Avoid_: bridge group, structure run

**Pavement member**:
A path bridge that runs beside a road bridge at the same level and is planned in one complex with it, as that bridge's pavement. The road bridge, or chain of road bridges joined end to end, is its **host**. The test and the `pavement_of` override are in ADR 009 (bridge parts).
_Avoid_: pavement bridge, footway twin

**Bridge part**:
One of the three kinds a bridge is planned as: a **surface** strip along the deck (carriageway, kerb, pavement, cycle lane), a **support** under the whole deck (pier, abutment) or an **edge** on the outer outline (railing, parapet, wall, none). The vocabulary is closed; anything else is a stated gap. The rules are in ADR 009 (bridge parts).
_Avoid_: bridge component, deck feature

**Bridge**:
A structure feature carrying a road, path, railway or waterway above terrain or another route. Its deck and the space underneath belong to the same structure.
_Avoid_: ground deck, railway-only bridge

**Tunnel**:
A structure feature carrying a route through the ground, including its bore and entrances. The entrances and approaches may be partly above ground.
_Avoid_: buried road surface, tunnel ground pass

**Crossing**:
A feature where a mapped road crosses a railway at the same level, or where the crossing has a barrier, light or bell tag. It includes the shared surface and any evidenced equipment. A footpath or private crossing with none of those tags is not its own feature: the line keeps continuous rails and lays the path surface across them.
_Avoid_: crossing layer, default-style crossing

**Join**:
A recorded connection between route features at a shared position and level, with the direction and tracks needed to continue the route.
_Avoid_: guessed connection, visual-only join

**Road-name label**:
A floating road name taken from the vector map and placed after decor. The required **labels layer** is separate from the four physical **Elements**: it contains entities rather than blocks. A cell with no named roads can have a recorded zero-item result; an unrun or invalid label layer keeps the cell open. Approval records an owner's verdict and cannot substitute for a run. Spec: [road-name-labels](docs/specs/road-name-labels.md).
_Avoid_: sign, road sign (blocks), decor (labels are entities, not decor props), fifth Element

**Registry marker**:
At most one cell may have `marker=up`. That cell is the focus ring (`cell_marker.py --raise` / `--clear`).
_Avoid_: focus file as a separate progress SoT

**In-flight apply**:
A `begun` journal entry with no `landed`/`mismatched` finish. `site_recover` lands or rolls it back; `reconcile` can also surface it. No per-cell stage files.
_Avoid_: stage files as progress

## Blocks

**Bottom-half slab / top-half slab**:
A slab block whose half sits in the lower (`type=bottom`) or upper (`type=top`) half of its own voxel. "Bottom" and "top" mean position inside the one block, never the bottom or top of a pile or stack of blocks. A bottom-half slab has its surface half a block below the voxel's top, so it is the low step of a pitched roof; a top-half slab's surface equals a full block's. Block-state strings stay `type=bottom` / `type=top`.
_Avoid_: bottom slab / top slab (read as a slab at the bottom or top of a stack), low slab, half block

## Issues and snags

**Issue**:
One hypothesised cause with one fix, kept in the active world's `registry/issues.json`. Holds one or more **snags**, a plain title, a cause statement, the stages where the cause lives (free text), and a **fix log**. Status: `open`, `fix-landed`, `confirmed`, `wontfix`. Never blocks a cell and never steers `next`. Managed with `scripts/issues.py`; the `snag` and `sherlock` skills drive it.
_Avoid_: ticket (for these; tickets are **System tracker** tasks), ISSUES.txt line, I-nnn registry issue (retired, #121)

**Snag**:
One observation of something wrong, living only inside an **issue** (never loose): the reporter's verbatim words, a picture, a position, the **Elements** it sits on, its source (`user` or `agent`) and confidence. A snag you report needs a picture; an agent snag may go without. Judged `fixed` or `unresolved` in review.
_Avoid_: bug report, defect, note

**Fix log / check line**:
Fix work logged on an issue (ticket, branch, summary, merge time) with one **check line** per covered snag: what should look different there. A fix without check lines is refused.

**fix-landed vs confirmed**:
`fix-landed` is derived, never typed: each snag not judged fixed is covered by the last logged active, unjudged fix with a check for it, and every **Element** of those snags has a new landed build in the cell journal after that fix merged (the latest merge for a shared Element), with changed content (a rebuild alone, or a rerun with identical content, does not count). `confirmed` needs the owner's verdict that ALL snags are fixed.

## Evidence

**Type**:
A stable class of evidence question. Named without vendors. Documented in `reference/TYPES.txt`.
_Avoid_: Source family, vendor-as-type naming, aerial-as-vendor

**Provider**:
A feed that fills one or more types. Either a system provider or a local provider.
_Avoid_: Type, source family keyed only by vendor

**World frame**:
How real geography maps into Minecraft: CRS, offsets, Y offset, bounds, anchor. Stored in the world’s `config/world-frame.json`; read via `scripts/world_frame.py`.
_Avoid_: scattering OFFSET_E / SEA_LEVEL / private CRS subprocesses across scripts

**Home cell**:
The cell containing the chosen starting point; ring 0 for radial planning. Stored as `cell.home` in the world frame and read with `cellmath.home_cell()`. Minecraft (0, 0) is the block origin and may be in a different cell.

**XYZ tile position**:
A Web Mercator slippy-map tile `z/x/y` plus floating-point pixel offsets on a 256-pixel *logical* tile: `east_px` rightward and `south_px` downward from the northwest corner (not northings; independent of downloaded image size). Convert with `scripts/world_frame.py` (`to-wm` / `from-wm` / `batch-wm`).
_Avoid_: inventing a second mercator helper, treating offsets as metres/northings, or conflating this with tile-image fetch / evidence-sheet tools

**Anchor**:
The real-world point mapped to Minecraft (0, 0) on the horizontal plane.
_Avoid_: origin (unless meaning the MC block origin), spawn (unless meaning the player spawn)

**Y offset**:
The constant added when mapping real elevation into Minecraft Y.
_Avoid_: sea level (unless that is the explicit datum chosen)

**Empty world**:
A game save started without a prior city mesh from another generator. Refine means building **Elements** from evidence (features plus layered passes), not clearing leftover vendor lumps.
_Avoid_: third-party generator refine (as the default workflow), lump sweep (as the definition of done)

**Lidar ghost**:
Placeholder **ground** in a cell from national lidar composite terrain (DTM fill + surface). The surface block colour encodes DSM − DTM height per column (`light_gray_concrete` ≈0, `gray_concrete` 1–2, `black_concrete` >2) so agents can check feature location against the footprint. No volumetric feature ghosts. Real ground replaces ghost ground later. Frontier membership comes from the registry (any **Element** started in a cell seeds a Chebyshev ring).
_Avoid_: finished ground pass, real feature build, vendor lump, baseline height sketch, grey DSM−DTM columns
