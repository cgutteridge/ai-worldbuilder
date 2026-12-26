# Named-cell readiness and preparation

Use `python3 scripts/cell_registry.py --world WORLD check --cell TX,TZ [--json]`
for read-only checks outside queue order. `--operation ground|feature|trees|decor|labels`
adds the requested operation's prerequisites. Finish all planned features before ground;
trees/decor require generated, current ground and landed features; labels additionally require
fresh trees and decor. Run the operation check
before dispatching a layer designer or builder; refusals name the pending feature ids.

`prepare --cell TX,TZ` reports local repairs and costs. Explicit `--apply` claims
and releases the site lock (or reuses the caller's held lock), completes query
coverage from the local PBF, records missing feature plans with existing IDs, and
applies a cached-lidar ghost to a cold focus cell. It checks the actual result
after each step. Reruns resume without rebuilding landed work. Preparation leaves
the marker in place. Missing downloads, provider failures, holds and recovery stay
blockers. Acquire aerial tiles separately after stating source, filename and size
and obtaining human authorization.

Checks report queried map fraction, usable aerial fraction, missing DTM/DSM tiles
including interpolation edges, terrain state, unaccounted eligible candidates,
validation identity, layer freshness and next actions. Map query coverage measures
where the map was queried, not whether reality is fully mapped. Existing candidate
thresholds and dismissals remain in force; ambiguous legacy street IDs with no
readable handoff spec are flagged for audit. `prepare`, `propose-features` and
cell status list each suppressed group by name and house count as **deferred,
not planned**. Valid plan coverage and deliberate ref-scoped dismissals remain
accounted for, rather than deferred.

Deferred groups do not block preparation or acknowledged layer work, but the cell
cannot count as complete while any remain. The validation note retains their list,
so `next` keeps this reason without generating candidates. Run `prepare --apply`
again after auditing the legacy plans or supplying their handoff refs to refresh
that list. The policy version change requires older validations to be prepared again.

Before applying ground, features, trees, decor or labels, the apply gate prints deferred
groups and asks for an explicit `yes`; a missing answer cancels before journal
begin or block writes. With the shared `UNATTENDED=1` run mode it proceeds without
asking. The group list is retained in the build journal metadata and the command's
step-log row (`deferred_groups`), including in unattended runs.

Instead of answering for each apply, the owner can run `cell_registry.py approve-deferred
<tx,tz>` once in a terminal. The approval covers every apply that touches that cell while its
deferred groups stay identical (see [owner confirmation](../rules/owner-confirmation.md)).

Local mosaics may jointly cover a cell. Canonical `mosaic-zZ-NxM-centre-X-Y.png`
and legacy northwest-tile names are supported. Exact black fill (including
transparent pixels composited to black) marks no-data gaps; dark real evidence
still counts. Trees and ground sampling refuse incomplete core-cell coverage and
name the uncovered column count with the fraction; checks, preparation and queue
selection never download imagery.

## Combined non-house plans

Touching non-house buildings of the same building tag and home cell are proposed
as one feature, with at most 20 buildings. Longer runs split deterministically,
preferring street changes, gaps and corners, then the nearest even split. The
lowest map ref identifies each group. Explicit non-house `typology_spec --ways`
lists keep their membership and use the same plan ID.

Preparation records all member refs in the `plan_feature` note, so repeat
preparation and readiness do not need a hand-written note or a builder spec.
Existing recorded and landed plans retain their buildings. Remaining buildings
are regrouped on each side of those plans. Cleanly undone or dismissed plans
may yield buildings to a new combined run; a live or interrupted build stays
protected. A dismissed standalone building remains deliberately excluded.
This changes new proposals without invalidating preparations in built cells.

## Validation and completion

Readiness validations are journal notes. Identities cover policy version, source
contents, world frame, local raster cache, cell plans, handoff specs and dismissals.
Each new command hashes contents, detecting file additions/removals and edits with
preserved timestamps. Within a command the evidence snapshot is stable; external
edits require a fresh invocation/audit. Preparation refreshes after repairs, and
each live apply creates a fresh snapshot under the world lock. This is conservative:
an evidence change elsewhere in the world may also require revalidation.
Spec files keyed by cell (`reference/decor-furniture.json`, `supplement-roads.json`,
`trees-extra-crowns.json`) count only the cell's own entry, and `trees-aerial-crowns.json`
also any entry reaching into the cell; a key that is not a cell counts everywhere.
A recorded stamp with per-file hashes still matches inputs hashed by an older rule when
they can be produced again and give the cell what it reads now: a keyed file less entries
added since or as committed in the world's git history, the imagery log less later lines,
and the recorded mosaics sampled again (never for a registered aerial whose image the stamp
did not hash, such as a `.jpg`, or has lost). A stamp without per-file hashes matches only when
nothing it hashed under the previous rules has changed.

`site_kit.Plan` captures source and durable journal planning identities when constructed.
`site_kit.apply` checks them before live scans/backups and the live registry checks
them again before `begin`.
Direct `live_session`/`open_registry` callers supplying a real `Build` must carry
`meta={'evidence_revision': CHECK_SOURCE_REVISION, 'journal_revision': CHECK_JOURNAL_REVISION}`
from their planning inputs or pass the originating Plan as `payload`. A stale or
absent identity is refused.
A feature's primary (home) cell is the cell whose plan holds it (a live `plan_feature`
note), even when most written blocks lie in another cell; the gate and the journal use the
same rule (`CellRegistry.feature_home`). If several cells hold the plan, the one with most
written columns is primary (ties lowest `TX,TZ`). If none does, the primary cell is the one
with most written columns, and the apply is refused there as absent from the cell plan unless
another rule authorizes it (parent follow-up, stream water, landed feature). A build that
names its cell explicitly keeps it.
A cross-cell feature's neighbour (a touched cell that is not its home cell) needs only
current evidence: `prepare --cell TX,TZ --apply --evidence-only` runs the same coverage and
terrain repairs, then journals a `readiness_evidence` note (policy and evidence identity, no
plans). It records no feature plans, and a full validation whose evidence still matches also
counts. The neighbour's own builds still need full validation.
Evidence needs depend on the feature kind. Map query coverage and the lidar cache are always
required. Aerial coverage is required except for a railway feature (`railway_<tx>_<tz>`,
which reads no aerial imagery): its apply gate waives aerial in every cell it touches, the
home cell included, and `prepare --cell TX,TZ --apply [--evidence-only] --feature railway_<tx>_<tz>`
does the same for preparation (no early stop on aerial; the extract still runs). The waiver
applies only when the build records `kind: railway` and the plan id is `railway_<tx>_<tz>` for
a plan on that cell's journalled plan; ground, trees, decor, every other feature and a cell's
own full builds keep requiring aerial. The table is `FEATURE_EVIDENCE` in `cell_readiness.py`.
Every touched cell is checked, including neighbouring cells of a feature, except
for leaf-only tree canopy overhang: that needs readiness only in the trunk-owning
cell. All touched cells remain tracked for ownership, in-flight exclusion and undo.
The
journal planning identity covers landed geometry and plan/dismissal assumptions;
validation, marker and review notes, and abandoned attempts do not change it.
This identity protects unexecuted plans and is separate from layer completion:
a ground redo can stale an old unexecuted plan while preserving landed trees/decor.
The journal snapshot is conservative across the registry: geometry work elsewhere
may require replanning an unexecuted plan.

Supported named follow-ups set `plan.parent_feature = 'base-feature'` (or the
equivalent `Build.meta` field) and explicitly list that built parent in `modifies`.
The parent is accounted for in the primary cell; readiness is checked in every
touched cell. `reset_to_base` supplies the parent linkage automatically. A name
suffix alone never bypasses feature accounting.

Ghost baselines, undo/recovery, explicit marker operations and air-only cleanup
operations have separate paths; generic `other` builds cannot bypass readiness.

Effective completion is shared by status, check, verify and next. The journal's
map-free `CellView.done` alone does not certify current evidence. Legacy validations
or layer entries lacking input identities are conservative: prepare, then review/
regenerate stale layers. Ground rewrites are judged by the surface standing in the
world, later ground entries over earlier ones: a column a rewrite leaves out keeps its
blocks, and only an undo removes them. Equal heights preserve trees/decor completion;
a changed height in a column holding the layer's blocks hard-invalidates it, and a
change clear of the layer only marks it dirty. Failed attempts never certify
completion; recover/reconcile first.

### Dirty trees and decor

New or rebuilt features mark previously landed trees/decor **dirty** across their
layout cells (roof-only neighbour overhang keeps its exemption, including when it
adds the neighbour's feature to the cell's feature list, unless it is unfinished,
crosses a column holding the layer's blocks, or a plan note for it here has changed;
labels hold no blocks, so no column applies to them). Trees regeneration
marks landed decor dirty, as does a ground height change clear of the layer's blocks.
A trees-only redo keeps decor and its mask; select
`--layers trees,decor` explicitly to regenerate both. Feature rebuilds also dirty
layers in the previous footprint after the old feature is undone and replaced by
a smaller one. Dirty means done with a warning: blocks remain in place,
`check` and `status` show the original build revision, causes, overlapping footprint
columns and overwritten-block counts, and the explicit redo command. Features can
overwrite layer blocks when the apply explicitly permits those owners, so inspection
must include the recorded overlap. Samples are bounded to eight columns/positions;
counts cover the whole recorded footprint.

`verify` reports dirty layers as WARN. `next` counts them as done and never queues
their regeneration; burn, overnight and orchestrator callers follow the same queue.
A stale ground remains a separate owner decision with its existing offered redo.
A cell whose only remaining condition is dirty layers is complete with warnings.

Only an explicit owner redo/refine should regenerate dirty layers. Regeneration clears
that layer's flag; regenerating trees dirties decor again. After visually inspecting
and accepting a dirty layer, the owner can instead record the verdict:

```sh
python3 scripts/cell_registry.py --world WORLD clear-dirty --cell TX,TZ --layers trees,decor
```

This command records “inspected, fine” for the exact landed entries at the present
readiness revision. It is an owner verdict, so agents require that explicit verdict
before running it. The append-only `layer_inspected` journal note preserves the prior
causes and build revision; no existing journal entry or schema version changes.
Subsequent feature/tree changes dirty the layer again. Changed evidence, policy,
ground heights under the layer's blocks, missing legacy input identity and
interrupted/mismatched layer attempts remain hard-invalid and cannot be accepted with `clear-dirty`.
Existing stamped entries recover their evidence identity from the matching readiness
validation when available; identity-free legacy entries require regeneration.

## Queue selection

`next [--exclude-cell TX,TZ ...]` is read-only and deterministic. It preserves marker
preference and home/ring ordering over the journal's existing cell universe. It
does not generate feature candidates: current content identities validate existing
preparation records; stale/unknown inputs return `needs-prep`.

An unattended caller logs that cell's reasons, adds it to a run-local exclusion
set and requests next again. A known readiness skip does not count as a failed
build. `blocked` means unfinished cells remain but are held/excluded; null means
complete/empty. Prepared tasks are `layer`, `feature`, then `marker-clear` once
content has landed. Existing lock, ambiguity, failure and run-limit stop rules
remain in the orchestrator skill.

Readiness is checked lazily in marker/radial order, stopping at the first unfinished
eligible cell. Held and excluded cells are checked only when needed for the final
blocked/idle verdict. An immediately unready first cell therefore costs one policy
check at 389, 778 or 1,945 registered cells. Complete/blocked queues still require a
full readiness audit; the journal's `done` flag never replaces current evidence.
Unchanged validated complete cells still generate no candidates.

Use `next --progress` for optional flushed stderr observations at real cell-check
boundaries, throttled around five seconds, plus the final selection/audit boundary:

```text
next: stage=readiness event=cell-start cell=48,-44 cells_done=0/389 elapsed_s=0.0
next: stage=selection event=complete cell=48,-44 cells_done=1/389 elapsed_s=5.0
```

`cells_done` counts checks actually completed, not journal completion; a selection
can finish below the total. These are work observations, not periodic heartbeats.
A single slow check can remain silent until its next work boundary. Stdout text/JSON
and exit codes remain unchanged; `next --cell TX,TZ` limits the audit to a known cell.

Run large audits in a tool session/background log with 30–60-second polls and a
bounded total wait of 30 minutes for the measured 389-cell snapshot. Stop at the
bound and inspect the last cell/boundary; larger registries need an explicitly
chosen bound. Worst case checks every cell and retains its evidence cost; no full
Southampton audit latency is claimed. The target of <=2 seconds for normal early
prep results depends on the evidence optimizations in #541. See the
[scaling investigation](plans/registry-scaling-investigation.md) for measured costs,
full-audit projections and their limits. Selection regressions are reproducible with
`python3 scripts/run_tests.py --only test_registry_next_lazy` (synthetic fixtures;
operation counts and complete task equivalence, not a live-world latency claim).

## Feature dry-run: every readiness gap at once

A feature dry-run (`site_kit.apply(..., dry=True)` for a feature pass, including
`scripts/railway_build.py` without `--apply`) surveys every cell the footprint
touches before the expensive plan scans. For each cell it reports:

- ghost ground (`present` when ground is `ghost` or `generated`, else `missing`);
- evidence the feature needs (`FEATURE_EVIDENCE` in `cell_readiness.py`: railway needs
  map and lidar only; other features also need aerial), each as `present`, `missing`
  or `waived`, plus whether validation is current;
- journal state for the feature on that cell (`plan` planned/built/in-progress/absent,
  `apply` begun/landed/mismatched/none, and the recover command when an unfinished
  apply is left);
- site lock status (free, held by you, stale, or held by another owner).

It ends with one `ready` / `not ready` verdict and lists every gap with its `clear:`
command (for example scoped
`prepare --cell TX,TZ --apply --evidence-only --feature F`, or
`site_recover.py recover`). The survey is read-only: no journal writes and no lock
heartbeat refresh. The dry-run still prints the plan preview afterwards; fix every
gap before `--apply` so a slow live apply is not refused one gap at a time.
