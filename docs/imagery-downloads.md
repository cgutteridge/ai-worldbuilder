# Imagery download plan and log

Every imagery source follows the same rule, regardless of provider or catalogue
home: describe the whole request, print the plan, append it to the world step
log, then download. There is no size threshold, no authorization flag and no
owner permission step; the owner does not refuse downloads. Read the
`--dry-run` plan first when it helps to check the source, host and count. The
estimate covers the whole request before its first image fetch, rather than
each tile separately. Transfer and saved-file sizes depend on compression and
are not the estimate.

`run_mode.is_unattended()` remains the shared detector for explicit unattended
runs (deferred-group confirmation); it has no part in downloads. Nothing about
terminal state, scheduling or environment variables changes what a download
does.

Use `--dry-run` on `google_aerial sheet`, both `google_window` modes,
`aerial_mosaic`, Street View `sample` / `keep` / `show` / `positions`, and `kartaview_fetch get` /
`commons_fetch get`. Dry runs do not download images. Both photo get commands may query photo
metadata to discover the image URLs and dimensions. Each dry and real request
prints its source name, actual image host, zoom (`null` for photos), tile/frame
count, and uncompressed size. Those same fields, plus whether it was a dry run, are appended as
`imagery` rows under the selected world's `steplog/world.jsonl`. Logging a dry run does not write image output.
Older rows may also carry a `download_authorized` field; readers ignore it.

Unknown photo dimensions are reported as an unknown size and the request proceeds.
`kartaview_fetch get --image-size WIDTHxHEIGHT` supplies an explicit
per-image pixel estimate when its metadata omits dimensions. `commons_fetch` uses its
returned thumbnail dimensions. Cached imagery may make the estimate conservative.
The generic `ref_fetch_agent --get` transport also accepts `--dry-run`,
`--source` and `--image-size`; its plan goes to stderr
to preserve binary stdout. Provider calls forward their declared pixel plan
through `planned_download`, including when using the localhost sidecar. Unknown
standalone requests and connectivity probes print and log their plan too.

Street View samples remain under gitignored `instance/streetview/`;
never commit those frames. Other licence and retention restrictions in the
provider catalogue continue to apply.

### Panorama positions

Street View `sample` and `keep`, and building-directed frames, first look up the
nearest panorama (`pano_position` in the provider package), one metadata request
per aim point, planned and logged as `panorama positions` with `metadata_requests`.
The image is then fetched by panorama id, so its `camera_mc` is the real camera. The lookup is keyless but undocumented by its host and may stop
working: the owner accepted that on 2026-12-23 (task 650), after rejecting any
required API key. When it fails the frame is still fetched, with `camera_mc` null
and a `position_reason`. The requested aim is never used as the camera position.

A photo of a building or shopfront is turned to face its target from the real
camera, not from the requested point. A building photo's record keeps both
directions: `yaw` is the one fetched and `requested_yaw` the original. Shopfront
photos record neither, and the yaw in their id is the requested one. With no known
position the requested direction stands. Photos already kept are reused as they are.

Sample positions are stored in `instance/streetview/<cell>/positions.json`; kept
frames carry theirs in `site/cells/`. For frames saved without one, run
`python3 shims/streetview_sample.py --world NAME positions --cell TX,TZ --dry-run`,
then without `--dry-run`. It looks up each possible aim point and accepts a
panorama only when that panorama's own frame matches the saved image. Blank saved
frames (the service's answer where it has no imagery) are never placed.

Sample ids carry the grid size (`n3-g01-y90`). Older ids do not, and sampling one
cell with two grids left images of the first grid under the second grid's names;
`positions --grids 3,4,5` tries each grid for those.

## Provider API

Provider code imports `download_plan` (or `photo_plan`), `report_download` and
`planned_download` from `imagery_download`. Describe the complete request
with source, actual image URLs, zoom, count and estimated RGB byte size. Call
`report_download(plan, dry_run=...)` before any image request or output
creation. It prints and logs the plan and never refuses; `dry_run=True` only
describes it. Direct image APIs must also report their own plan. Imports have
no file/network side effects; library calls without a selected world print
without logging. Use `planned_download(plan)` when invoking the generic byte
transport, so it inherits the reported source, host and size instead of treating
the response size as unknown. A nested real request inside `planned_download`
stays quiet; the outer plan already covers it.

The tool's `aerial_mosaic` shim adapts the world-owned mosaic interface using
its declared `source_for_zoom`, `tile_url`, `TILE_PX`, `mosaic_offsets` and CLI
geometry helpers. Both its aggregate stitch API and single-tile API print and log their plan.
Missing metadata fails clearly rather than guessing a source or dimensions.
New provider implementations should use the shared API directly. LiDAR-derived
image downloads use the same API; raw point-cloud archives are not pixel images.

## Building-directed street frames

`python3 scripts/street_frames.py --world NAME --ways WAY1,WAY2 --source SOURCE_ID --dry-run`
prints one aggregate request for the explicit catalogue source. The selected
source must have `streetlevel` capability; its package resolves through the
catalogue's system or world home. The first acquisition route uses the existing
directed-frame API (`frame_url`, `save_frame`, `load_kept`, `kept_path`). Other
packages return an unavailable reason, with metadata discovery explicitly not
performed and zero network requests. There is no automatic listing or fallback.

Remove `--dry-run` to execute the printed selection under the shared plan-and-log rule.
`--extra WAY=DETAIL` selects a second frame only for that named dispute. The
plan distinguishes candidate URLs from selected images, cache hits from remaining
fetches, metadata requests from image requests, and unknown dimensions from a
known aggregate RGB estimate. Dry runs append the normal imagery log when there
are pending images but never fetch images. An extra view or different source
requires another explicit plan.

`lib/builds/street_frame_acquisition.py` supplies the delivery seam:
`prepare(buildings, source=..., root=..., to_latlon=...)` accepts supplied
footprints/front evidence and returns JSON-compatible `buildings` records.
`execute(plan, provider=..., root=..., dry_run=...)`
returns the same records with selected frames' `status` set to `available` or
`unavailable`, preserving failure reasons. Each building has `way_id`, `target`,
`front`, `candidates`, `selected` and uncertainty. Each selected frame has `id`,
`role`, `reason`, `source`, `url`, absolute `path`, `reference_path`, `target_way`,
`target`, `attribution`, `captured` (null if unknown) and `cached`.

Cache reuse requires a kept record matching the target way, geometry and URL,
plus an existing image. Manifest camera points are never treated as target
coverage. Acquisition uses the existing saver/manifest deduplication and keep
metadata under `site/cells/`; images remain in gitignored
`reference/photos/streetview/`. Existing sampler calls retain their behavior.
Available or attached frames do not establish target identity, prove coverage,
or record completed designer reads.
