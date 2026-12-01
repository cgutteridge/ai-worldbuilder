# House mass shapes: accepted first slice

Task #503, 2026-12-01. **Owner accepted the recommended first slice.**
This is reusable UK-wide tool design, based on code and the written findings in
[the run review, sections 3.5 and 5](cell-53-41-swarm-run-review-2026-11-25.md).
No new place imagery, lidar interpretation, representative build or in-game
judgement was performed. The evidence limits below are proposed acceptance
rules, not a measured finding that current providers resolve these parts.

## Accepted scope and deferred decisions

On 2026-12-01, the owner accepted the recommendation: an opt-in first slice of
**evidence-backed single-storey rear extensions**, followed by a separate builder
task to interpret evidence and trial that slice. Unknown parts are omitted and
reported. Existing specs retain their behavior and legacy detail defaults.
Outriggers, broader dormers/bays and porches are deferred pending the trial.

This accepts tool-support scope and the conservative evidence policy; it does
not establish that current place evidence reliably resolves extensions. No model
read new place evidence here. Evidence viability, example selection and visual
judgement remain work for the separately gated builder evidence/trial task.
File the rear-extension code and builder trial follow-ups only; this document
implements neither and does not itself create tracker entries.

For later work, the proposed order remains outriggers → dormers → bays → porches,
subject to the trial and a new owner decision. This prioritizes shell shape
before smaller frontage details; it is not a measured prevalence or benefit claim.
The owner has not selected these later shapes or their forms: existing simplified
dormers/bays versus additional forms, and open porch canopies versus enclosed
porch masses, remain open. Changing legacy defaults also needs a separate
compatibility decision and task.

## What exists and where to extend it

- [house_build](../../lib/builds/house_build.py): `Build.__init__` creates one
  `House` per label from map-way columns; `House.body` may subtract a low front
  strip. One shell/roof treatment cannot express a lower rear section inside
  that same way. `body_details`, `bay_window` and `dormer` already provide a
  limited upper-storey square bay and flush, flat-capped front dormers. The
  historical statement that these forms are absent is therefore too broad.
- [terrace_body](../../lib/builds/terrace_body.py): pure column geometry and
  `derive` recipes are reusable. Attic rise currently triggers dormers, while
  two storeys without that rise can trigger a bay. These are class/height
  heuristics; roof room does not establish that a dormer exists, nor does wall
  height establish a bay. `front_depth` is a low front range, not a general porch.
- [feature_volumes](../../lib/builds/feature_volumes.py) and
  [feature_spec](../../lib/builds/feature_spec.py): an existing polygon-volume
  interface checks lidar mass, foreign ways, feature ownership, small pieces
  and home-cell movement. It explicitly rejects columns inside the map way.
  Reuse suitable validation/geometry functions; do not copy the mixin into
  houses or mistake outside-way volume support for inside-way partitioning.
  The volume report distinguishes attached/detached; a house extension needs
  an explicit attachment rule as well.
- [roof_read.proposal](../../lib/builds/roof_read.py) already emits feature-path
  zones/volumes; [typology_spec._emit](../../lib/builds/typology_spec.py) keeps
  ordinary houses on `house_build`, while read commercial/body rows can take
  the feature path. Do not route houses wholesale through feature specs.
- [feature cover planning](../../rules/feature-builds.md) already supports
  entrance `porch_roof` covers with posts. Reuse its geometry where applicable;
  house doors are currently guessed, so a cover requires an explicit evidenced
  anchor rather than treating a generated door as a measured entrance.

Proposed seam: optional, per-house named parts in the house spec, resolved by a
pure planning module before shell/roof placement. The caller supplies explicit
polygons, parent label, part kind, vertical/roof parameters and evidence references;
no class-to-part inference. The module accepts footprint/height/ownership context
and returns resolved body/part columns plus refusal reasons. Keep polygon
rasterization, partitioning and collision rules behind this small interface.
The concrete schema should be settled in the first approved implementation.

For the first slice, partition an in-way rear polygon out of the main body;
allow outside-way columns only under explicit evidence and ownership checks.
Reject overlap between parts, a missing parent, detached pieces, unsupported
heights or ambiguous intersections. A part shares the parent's floor datum;
its lower roof must not lower the main body's eave/ridge. Suppress internal
shell faces at the join and preserve a usable connection without inventing a
new external entrance. Unsupported connections are reported, not guessed.

Keep the same feature/build name, journal apply and undo path. Capture the
union of body/part input cells, including cross-cell columns, and include every
part in clearing, clash checks and reported bounds. A new geometry path must
not bypass `modifies` or neighbour protections. Missing part configuration
retains the legacy plan. Dry runs should name requested, accepted and refused
parts, their evidence references and omitted details.

## Proposed evidence limits

| Part | Minimum support to accept | Limit / unresolved case |
| --- | --- | --- |
| Single-storey rear extension | A connected outline in map/aerial evidence, a separable lower roof/height in usable lidar, and an explicit parent | A map outline alone does not separate the main body from the extension. Occlusion, conflicting dates, vegetation or unresolved height means omit/report; do not force every low rear patch to one storey. |
| Outrigger | Attached rear wing outline plus its own supported roof direction and height | A full-depth profile can mix main roof and narrow wing. Do not extrude a slice across the whole plot or assume a matching outrigger for the neighbour. |
| Dormer | Visible roof projection and supported position/count; street-level or oblique evidence where overhead evidence is ambiguous | Attic clearance only proves capacity. Small dormers can merge with roof noise or be hidden; no automatic dormer from ridge/eave rise. Existing flush form is not a general dormer model. |
| Bay | Evidenced facade projection, position and affected storeys, normally requiring readable frontage evidence | Aerial/lidar may show an outline without resolving glazing, ground-floor depth or upper-storey extent. Existing square upper bay cannot stand in for every canted or two-storey bay. |
| Porch | Evidenced entrance and cover/enclosure footprint, with usable clearance/height | A tiny canopy, shadow, front range and enclosed porch are different forms. An unseen door or assumed class recipe cannot anchor an evidenced porch. |

Evidence references should identify the source/date and which attribute is
supported, with unresolved attributes explicit. `evidence_reads` and existing
handback reporting are useful starting points, but currently do not validate
this proposed part-level contract. A part's absent evidence is not evidence
that the real building lacks it. No new thresholds or automatic detector are
justified by this design inspection.

## Candidate follow-up ticket drafts

**Ticket drafts.** The rear-extension code and builder trial are the accepted
follow-up scope; the other four drafts are deferred reference. Each code ticket is a
separately shippable, opt-in tool change verified with synthetic inputs; it must
not interpret place evidence, run a representative build or judge a world.
If that scope changes, reassess `builderTask` before doing the extra work.

| Draft title | builderTask | Scope and acceptance | Dependency |
| --- | --- | --- | --- |
| House rear extensions: opt-in single-storey partition support | false | Add the proposed part seam for one attached lower rear mass, inside or outside the way. Synthetic cases cover an in-way L shape, outside-way attachment, unchanged main ridge/floor, joined shell, neighbouring ownership, missing/conflicting height context, overlap/detachment refusal, cross-cell inputs and unchanged legacy plans. Document dry-run omissions and supported roof forms; no inference or default changes. | Scope and evidence policy accepted; synthetic verification only. |
| Deferred — House outriggers: explicit attached rear-wing geometry | false | Extend the part seam with a separately directed pitched rear wing and explicit height parameters. Synthetic cases cover wing/main roof joins, narrow wings, party-wall ownership and unsupported intersections; reject unsupported forms visibly. No automatic wing detection. | Rear-extension seam; owner selects supported roof joins. |
| Deferred — House dormers: explicit placement for the existing flush form | false | Add opt-in evidenced count/positions and per-part handback to the existing flush front dormer planner. Synthetic cases cover roof clearance, rotated/unsupported frontage refusal, overlap and requested-versus-built counts. In this mode attic rise alone adds none; legacy recipes remain unchanged. New dormer forms are excluded. | Owner selects this limited form; no dependency on rear-extension release. |
| Deferred — House bays: explicit placement for the existing upper square form | false | Add opt-in position/storey and evidence reporting around existing upper square bay geometry. Synthetic cases cover neighbour collisions, wall opening/support and accepted/refused counts; no bay from wall-storey count in this mode. Ground-floor, canted and two-storey bays are excluded. | Owner selects this limited form; no dependency on rear-extension release. |
| Deferred — House porches: explicit entrance canopy with posts | false | Add an opt-in open canopy over an explicit entrance anchor, reusing cover geometry where possible. Synthetic cases cover post support, door/approach clearance, collisions and missing-anchor refusal. Enclosed porches and guessed anchors are excluded. | Owner chooses open canopy scope; no full entrance-system rewrite. |
| Rear-extension evidence and representative build trial | true | With the owner, inspect chosen evidence for a clear extension, an in-way extension and an ambiguous/occluded case. Record supported/unknown attributes; author only justified part specs. Trial the approved support through normal dry-run/apply and visual judgement, check main-roof preservation and passage, and report omissions/failures and whether to continue. Keep all place artifacts in the world repo. A failed evidence case is a valid finding, not permission to guess. | Rear-extension code landed; owner supplies/approves trial scope and world. |

The last ticket requires the normal eligible builder model/access/budget gate
and configured build roles. The code tickets do not satisfy its acceptance.
If any later shape is approved, draft its own builder evidence/trial ticket
blocked by that shape's code; do not bundle five shape trials into one branch.
