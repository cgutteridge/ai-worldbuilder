# Street-level frames before the feature spec (#507)

Design decision, 2026-12-01. This is tool workflow design, with an offline
geometry example. No frame was listed, fetched or read, no model interpreted
place imagery, and no world was changed. Production implementation and the
school interpretation trial are separate follow-ups below.

## Current contracts and completed work

The ticket predates three completed tasks. Use their landed behavior:

| Foundation | Current behavior | Remaining gap |
| --- | --- | --- |
| #494, merged `240462fb4c969d20d4af7aec18a83156eff2500b` | One provider-independent imagery guard, aggregate uncompressed RGB estimate, authorization flag and explicit unattended helper; see [imagery downloads](../imagery-downloads.md). | A building-directed command must describe its complete request and call this guard. The guard itself is finished. |
| #496, merged `0dc52a8e408ce7ef5f3829a756a13c293e6ed796` | `build_evidence.read_parts`, `evidence_reads`, builder handback and registry summaries report absent/read/unrecorded photos without blocking ready. `typology_spec.generate` initializes empty reads; `fascia_read` records used IDs. | Feed prepared frames to ordinary feature designers and carry their completed reads into this existing schema. No new summary line or registry mechanism is needed. |
| #484, merged `54283f3df8690b0c5ea7fcb9f32ca2f17ed5654e` | Positioned-photo listing uses the corrected endpoint; the old certificate mismatch is diagnosed. Image URLs still resolved to private addresses and timed out on this network. | Coverage and image availability for these buildings are untested. Use the explicit Street View route for the first approved school trial. |

`rules/build-roles.md` asks the designer to read street evidence before the
handoff, while `rules/process.md` supplies a cell-level sources pass and manual
contact-sheet route. Neither selects a frame for each building. The ten
buildings in the [cell 53,-41 review](../archive/cell-53-41-swarm-run-review-2026-11-25.md)
had no street photo read. Weak evidence remains acceptable when reported.

## Reuse and boundaries

* `lib/builds/fascia_read.py`: reuse `target`, `bearing`, wrapped heading and
  `crop_share` geometry. `target` prefers the actual street point to the
  cardinal front. Reuse the positioned-photo street-side test, 6–38 m range, heading/FOV
  coverage test, distance-plus-heading score, stable ID tie-break and 4 m
  camera separation. Extract the selection from its network/download loop so
  fixtures can pass positioned, headed rows directly. Its 70° FOV is an
  assumption, not a measured camera calibration.
* Reuse the Street View aim formula: face depth plus 12 m standoff, heading
  toward the footprint centre; the second candidate slides 9 m along the face.
  Reuse `streetview_sample.frame_url` and `world_frame.mc_to_wgs84` rather than
  another CRS or URL implementation. Nearest-pano snapping means these are
  requested aim points, not proven camera positions.
* The fascia step is shop-only, opt-in, and answers fascia/door/ground-floor
  proportions. It tiles up to three crops and its Street View fallback uses
  the central half of each image. Those shop-band crops cannot stand in for
  an exterior read of upper storeys, eaves and roof. Keep a full-height,
  uncropped primary exterior frame; any target overlay/crop is a derivative
  with the original available. Coverage and occlusion still need interpretation.
* `row_read.STEPS` is `[roof_step, roof_colour_step]`.
  `default_reader(fascia=True)` appends the fascia step; it does not make every
  feature designer read street imagery. The small correction in
  `rules/feature-builds.md` names these two existing steps.
* The provider behind `shims/streetview_sample.py` already provides URL
  creation, image-size planning, caching/contact sheets, keep metadata and
  manifest storage. Its default 3×3 points × 4 headings is a 36-request cell
  sampler, not a directed per-building picker. Reuse its persistence and
  provenance rather than running the grid for each building.
* `require_landmark_street_check` checks recorded street-level sources on a
  limited landmark apply path; it neither obtains images nor proves that a
  designer read one. Leave its existing policy unchanged. Add no general
  missing-photo gate to the feature workflow.

The provider `get` docstrings define the available routes: positioned-photo sources list
positioned/heading photos then fetch processed images; geotagged-photo sources find
geotagged named-building photos and retains per-file attribution; Street View
renders a nearest-pano heading without pano lookup. Geotagged photography is a possible
explicit second opinion, not an automatic search loop. Aerial imagery and
composite lidar answer overhead/height questions, not the missing exterior read.
Keep provider catalogue licences and host allowlists intact; no new provider
or host is part of this design.

## What a frame can establish

Each conclusion names the frame and building/face it actually shows. A camera
near the target can show another building; target identity is checked first.

| Question | Useful observation | Limit and cross-check |
| --- | --- | --- |
| Storeys and eave height | Visible floors, window rows, ground-to-eave proportion; a reason to challenge a lidar-only storey count. | Window rows are not automatically floors. A single uncalibrated perspective frame cannot establish absolute metres or hidden floor levels. Compare the same volume with lidar ground/eave and keep disagreements explicit. |
| Wall material | Visible brick/stone/render/cladding, colour family and surface changes. | Shadow, cast and compression limit exact colour; hidden/rear faces stay unread. Name assumptions when mapping to the block palette. |
| Front face | Public approach, frontage, forecourt and the visible facade. | A nearest street is a geometric proposal, not proof of the principal entrance. Check the footprint, aerial and portal evidence. |
| Entrances | Door leaf/frame, opening location on the visible face, glazed/solid appearance. | Vehicles, fences or trees may hide doors; absence from the frame does not mean no door. Private interiors are outside this read. |
| Window rows | Visible rows, spacing, proportions and interruptions on a named face. | Perspective and occlusion limit counts; use facade-plan coordinates only after matching the face. Do not copy unseen sides as observed. |
| Roof pitch/form | Visible eaves, gables, hips, parapets and roof-to-wall proportion. | Street views hide much of the roof. Aerial establishes plan form and lidar constrains rise; a frame alone does not supply exact pitch or ridge height. |

## Entry point, storage and read record

Frames enter the **designer brief before the feature spec**. This covers manual
feature specs, non-shop buildings and multi-building features. A row-read
adapter may consume the same brief later; adding a third default row step
alone would miss the manual designers and couple acquisition to a model ask.

The proposed sequence is:

1. Select world and target ways. Find reusable evidence in the manifest and
   kept metadata first; preserve the target identity, front source and any
   unread/ambiguous faces. Produce the pure candidate plan with no model call.
2. Print a bounded acquisition plan for the selected source and uncached
   requests, then execute only that plan under the shared guard. A provider
   failure returns an unavailable reason. A different source or extra view
   gets its own visible bounded plan before any request.
3. Attach one primary street frame per building to its designer brief, with
   way ID, footprint target/front, frame ID, path, URL/source, capture date if
   known and uncertainties. The designer checks identity and records which
   IDs it actually read before writing the spec.
4. Copy completed read IDs into `evidence_reads.<label>.street_photos` on the
   spec. A selected, downloaded or attached frame alone is not a completed
   read. The brief/spec adapter uses synthetic fixtures; interpreting photos
   belongs to the builder follow-up.

Use the existing kept-frame path under the selected world's
`reference/photos/streetview/<tx>_<tz>/<id>.jpg`, its `reference/manifest.jsonl`
record, and `site/cells/<tx>_<tz>-STREETVIEW.json` keep metadata. Images remain
local and gitignored. Reuse `save_frame`/manifest deduplication with any small
adapter needed for building-directed IDs; retain the target way and why it was
selected in metadata. Do not create a second general frame archive under
`instance/fascia-frames`; that remains the existing fascia step's cache.
Temporary sampler sheets stay under `instance/streetview`. Store actual camera
coverage separately from target identity: a camera point is not a building
coverage polygon, and a manifest hit must be checked against the target.

There is one no-photo wording, already supplied by #496:

> street photo absent (none read)

Set `evidence_reads.<label>.street_photos` to `[]` after an attempted new
design with no completed street read. Record the reason (no front, unavailable
source, mismatch, occlusion or failed read) in the brief/spec notes; render the
line through `build_evidence`, not a parallel formatter. Legacy missing fields
keep the existing `street photo read unrecorded` meaning. Successful reads use
the existing `street photo read: <ids>` output. All three remain informational.

## Request and reference budget; one authorization guard

`rules/reference-token-budget.md` allows one primary street photo per build
step, with extras only to settle a named disputed detail. Treat each building's
exterior read as its own design step; a multi-building feature has one such
step per building, with the association explicit in its brief. Do not attach a
multi-frame sheet and count it as one photograph. Normal acquisition requests
one 900×600 primary frame per uncached building. The existing second Street
View aim is a candidate held back for a named dispute, not a default second
download. Reuse a read when the same frame genuinely covers another target;
still check target identity and record the building-specific conclusions.

For a cell with B buildings, U needing new imagery (U ≤ B), and D explicitly
named details needing one extra view, the Street View budget is **U + D image
requests**. The ordinary case is B × 1; the maximum planned two-view case is
B × 2, with D ≤ B. Each 900×600 RGB estimate is 1,620,000 bytes (1.62 MB):
ten uncached buildings cost 10 requests / 16.2 MB ordinarily, or 20 / 32.4 MB
when all ten have a named dispute. No thumbnail-preview-then-full duplicate
requests are included. Cached bytes need no network; print both total selected
frames and remaining fetches. Never loop over many cells/panos.

Positioned-photo sources need metadata listing (a network request) before supplied rows can
be ranked; missing `fileurlProc` may require one detail request per chosen
photo. Print those metadata counts separately from image counts and record
unknown dimensions as unknown. Do not claim an offline positioned-photo plan is an
available-image list. The first school route explicitly selects Street View,
so it requires zero listing/detail queries. Provider fallback never expands a
printed request budget silently.

Proposed command, **not implemented by #507**:

```sh
python3 scripts/street_frames.py --world southampton-build \
  --ways 175427579,176492029 --source SOURCE_ID --dry-run
```

It prints actual source and image host, `zoom: null`, target/front, candidate
URLs, selected primary/extra reasons, cached/missing frames, metadata request
count, image request count, output paths and aggregate uncompressed RGB bytes.
`SOURCE_ID` is the selected street-level provider's catalogue ID, never a silent
default. For these two uncached primaries on the Street View route, print its
catalogue ID and the endpoint host shown in the quoted URLs: 0 metadata + 2 image requests,
3,240,000 bytes / 3.24 MB. Listing both alternative URLs does not authorize
fetching both. Future `--dry-run` follows the existing printed/logged imagery
plan convention; the strictly read-only probe below deliberately does not call
`report_download`, because even a normal imagery dry run appends a world log.

The acquisition implementation calls `photo_plan`, `report_download` and
`planned_download` from `lib/evidence/imagery_download.py` for the **whole**
request before the first image fetch. Below 100,000,000 bytes needs no flag;
at/above it, or when size is unknown, use `--download-authorized` after reviewing
the plan. Explicit unattended execution uses `run_mode.is_unattended()`. This
is the #494 guard; do not add another threshold, authorization store or prompt.

#494 explicitly supersedes #507's older assumption that every small Street
View request asks the owner first. Licence restrictions still apply. This
design ticket itself authorizes **zero network requests**. Its later school
interpretation trial must first show the owner its exact plan and obtain the
requested trial approval; that is a condition of that trial, not an additional
runtime guard for every small image request.

## SCHOOL: offline dry-run result

Executed 2026-12-01 using a temporary local probe:

```sh
PYTHONDONTWRITEBYTECODE=1 python3 /tmp/task507-offline-school.py --world southampton-build
```

The probe imports the current primary checkout's `script_env`, calls
`set_world(args.world)` and `gameworld_id()`, then loads
`OSMIndex(read_only=True)`. `typology_spec.load_buildings` receives no-op lidar,
profile and rise callbacks. It uses `_centroid`, `_facing`/`_front` and
`fascia_read.target`; it never calls `roof_read.load` (which loads aerial RGB),
frame listing or a fetch function. A Python audit hook rejects socket
connection/DNS and world writes. The helper and full stdout are temporary
verification artifacts, not a shipped command.

For each target, these are precisely the existing Street View candidate
formulas, with `slide` equal to 0 then 9:

```python
side = (-target['fz'], target['fx'])
cam_x = target['x'] + target['fx'] * (target['depth'] + 12) + side[0] * slide
cam_z = target['z'] + target['fz'] * (target['depth'] + 12) + side[1] * slide
yaw = round(fascia_read.bearing(cam_x, cam_z, target['x'], target['z']))
lat, lon = world_frame.mc_to_wgs84(cam_x, cam_z)
url = streetview_sample.frame_url(lat, lon, yaw)
```

Quoted output (coordinates rounded here to six decimals; URLs unchanged):

The four literal endpoint lines below are required evidence for #507. Only
these line keys are recorded as legitimate provider-name audit entries; the
reusable acquisition interface selects a source through the catalogue.

```text
world=southampton-build
root=/Users/cjg/Projects/ai-worldbuilder/worlds/southampton-build
gameworld_id=SouthamptonAI
mode=read-only map/config; no lidar/aerial/image load; network disabled

way=175427579 building=kindergarten cells=699 front=W
street=(6810.000318,-5219.506510)
target={x:6840.106581,z:-5218.037911,fx:-0.998812,fz:-0.048723,half_width:20.001202,depth:9.630460}
slide=0 aim_mc=(6818.501810,-5219.091803) latlon=(50.931284,-1.388534) yaw=93
id=streetview-6819_-5219-y93
https://streetviewpixels-pa.clients6.google.com/v1/thumbnail?cb_client=maps_sv.tactile&w=900&h=600&pitch=0&yaw=93&ll=50.931284,-1.388534
slide=9 aim_mc=(6818.940313,-5228.081114) latlon=(50.931365,-1.388527) yaw=115
id=streetview-6819_-5228-y115
https://streetviewpixels-pa.clients6.google.com/v1/thumbnail?cb_client=maps_sv.tactile&w=900&h=600&pitch=0&yaw=115&ll=50.931365,-1.388527

way=176492029 building=school cells=609 front=E
street=(6920.923632,-5204.193891)
target={x:6895.472085,z:-5206.605090,fx:0.995542,fz:0.094315,half_width:11.498124,depth:17.650552}
slide=0 aim_mc=(6924.990469,-5203.808612) latlon=(50.931139,-1.387020) yaw=275
id=streetview-6925_-5204-y275
https://streetviewpixels-pa.clients6.google.com/v1/thumbnail?cb_client=maps_sv.tactile&w=900&h=600&pitch=0&yaw=275&ll=50.931139,-1.387020
slide=9 aim_mc=(6924.141638,-5194.848730) latlon=(50.931058,-1.387034) yaw=292
id=streetview-6924_-5195-y292
https://streetviewpixels-pa.clients6.google.com/v1/thumbnail?cb_client=maps_sv.tactile&w=900&h=600&pitch=0&yaw=292&ll=50.931058,-1.387034

No requests, no photo listing, no images read, no world writes.
```

This prints geometry, not a representative build dry run. The old kindergarten
spec says `Front S assumed`; this map-derived candidate is W. The main school
block is separate and faces E. Neither candidate proves the correct public
front or photo/footprint match. The kindergarten's claimed eave at 31–32 over
ground 28 (3–4 blocks) comes from the existing spec/issue, not a new lidar
measurement. Coverage, storeys, eave height and whether a frame settles the
owner's two-storey observation remain unverified.

## Follow-up drafts for the owning coordinator

These four scopes correspond to the ticket's four pieces. They are drafts for
the coordinator to file on main; #507's worker does not edit the tracker. Attach
the origin issue, “Building walls read one storey too low, so the roof towers
over them,” and this plan. Completed #494/#496 behavior is explicitly reused,
not re-filed. All engineering checks use synthetic fixtures; only D uses a
model as builder.

### A. Building-directed street-frame picker with offline fixtures

`builderTask: false`; complexity s; depends on #507.

Extract the pure geometry/ranking seam shared with fascia reads. Return target,
front source, supplied positioned-photo candidates and Street View aim/URL records,
without fetching or calling a model. The default selection is one full exterior
primary; a second aim needs a named dispute. Keep fascia behavior compatible.

Acceptance: deterministic fixtures cover rotated footprints and actual street
vectors, absent/ambiguous fronts, wrong-side/off-heading/too-close/far positioned-photo
rows, stable ranking/separation, candidate URLs and the one-primary budget.
Pure planning makes zero socket calls or world writes. Unknown coverage or
occlusion remains unknown. No place fixture or photo interpretation is needed.

### B. Print and execute one aggregate building street-frame request plan

`builderTask: false`; complexity s; depends on A. #494 is already satisfied.

Implement the proposed command and bounded acquisition from its plan. Print
source/actual hosts, target/front, candidate versus selected frames, URLs,
metadata and image request counts, cache misses, output paths and aggregate
RGB bytes. Use the existing manifest/keep route and the shared guard directly;
preserve attribution and gitignored images. Start with explicit Street View;
other selected providers report metadata queries and unknown dimensions honestly.

Acceptance: fixture-only dry run fetches no images; primary/extra/cache cases
match printed counts; an aggregate >=100 MB or unknown estimate refuses before
the first image request without authorization. Below threshold and explicit
unattended cases use #494 behavior. Source fallback cannot exceed the printed
budget, metadata querying is visible, and source failure preserves a reason.
Test the integration; do not rebuild the shared guard or its existing tests.

### C. Pass prepared frames into feature designer briefs and existing reads

`builderTask: false`; complexity s; depends on A and B. #496's wording, schema,
builder summaries and registry output are already satisfied.

Attach prepared primary frames to the feature designer entry point before spec
writing, preserving per-building target identity, source ID/path and uncertainty.
Carry the designer's explicit completed-read IDs into
`evidence_reads.<label>.street_photos`; leave the existing summary renderer in
charge. This is the missing delivery/provenance adapter, not another no-photo
reporting implementation.

Acceptance: synthetic multi-building briefs contain one primary per building;
available/downloaded/attached-only frames never become completed reads. An
attempt with no completed read writes `[]` and emits exactly
`street photo absent (none read)` through #496. Legacy missing fields remain
unrecorded. Missing front, unavailable source, identity rejection and failed
read all preserve readiness and explain the reason. Tests use a fake designer;
no model is asked to interpret place evidence.

### D. Interpret SCHOOL street frames against lidar in a designer handoff

`builderTask: true`; complexity s; depends on A, B and C. Follow the current
[builder dispatch policy](../agents/model-and-effort.md#task-model-requirement),
including configured role models/effort, actual Claude Sonnet/Opus access and
budget evidence. Owner approval of the exact request plan precedes acquisition
and model interpretation for this trial; #507's no-network scope supplies none.

Read the approved primary frames for kindergarten way 175427579 and separate
main school way 176492029. Check the photo/footprint identity and W/E candidates
against the old S assumption before assigning a facade. Compare visible
storeys/eaves with the kindergarten's claimed lidar eave of 3–4 blocks over
ground 28, then write the building-specific material, entrances, window-row and
roof-form handoff with source IDs and agree/disagree/silent judgments. Confirm
or revise that lidar claim from appropriate cached measurements; distinguish
measurement from interpretation. A second frame needs a named dispute and its
printed request budget.

Acceptance: evidence records actual reads, uncertainty and disagreements without
assuming the photo proves two storeys; unread/occluded parts retain explicit
defaults. If no usable photo exists, record the standard no-photo line and the
unresolved trial result, without a build gate or invented visual conclusion.
Record actual model/effort, tokens and measurement method, elapsed time, brief
and spec proposal. No live apply is required; findings and place artifacts
belong in the world repository, while reusable workflow changes stay here.
