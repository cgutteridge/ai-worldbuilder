# Imagery download size guard

Every imagery source follows the same rule, regardless of provider or catalogue
home: below **100,000,000 bytes (100 MB)** of estimated uncompressed RGB pixels
needs no flag. At or above that threshold, pass `--download-authorized` after
reading the dry-run plan. The agent passes it itself; the owner is not asked for
permission to download. The estimate covers the whole request before its
first image fetch, rather than each tile separately. Transfer and saved-file
sizes depend on compression and are not the threshold.

`run_mode.is_unattended()` is the shared detector for explicit unattended runs.
Its docstring defines the accepted `UNATTENDED` values. A manually run command
is attended unless that variable is set; terminal state, scheduling and other
environment variables do not authorize downloads. Unattended execution grants
the same download authorization as the flag.

Use `--dry-run` on `google_aerial sheet`, both `google_window` modes,
`aerial_mosaic`, Street View `sample` / `keep` / `show`, and `kartaview_fetch get` /
`commons_fetch get`. Dry runs do not download images. Both photo get commands may query photo
metadata to discover the image URLs and dimensions. Each dry and real request
prints its source name, actual image host, zoom (`null` for photos), tile/frame
count, and uncompressed size. Those same fields are appended as `imagery` rows
under the selected world's `steplog/world.jsonl`, including refused requests.
Logging a dry run does not write image output.

Unknown photo dimensions are reported as an unknown size and require
authorization. `kartaview_fetch get --image-size WIDTHxHEIGHT` supplies an explicit
per-image pixel estimate when its metadata omits dimensions. `commons_fetch` uses its
returned thumbnail dimensions. Cached imagery may make the estimate conservative.
`fascia_read --download-authorized` forwards authorization to its imagery sources.
The generic `ref_fetch_agent --get` transport also accepts `--dry-run`,
`--source`, `--image-size` and `--download-authorized`; its plan goes to stderr
to preserve binary stdout. Provider calls forward their declared pixel plan
through `planned_download`, including when using the localhost sidecar. Unknown
standalone requests and connectivity probes require authorization too.

Street View samples remain under gitignored `instance/streetview/`;
never commit those frames. Other licence and retention restrictions in the
provider catalogue continue to apply.

## Provider API

Provider code imports `download_plan` (or `photo_plan`), `report_download` and
`authorized_download` from `imagery_download`. Describe the complete request
with source, actual image URLs, zoom, count and estimated RGB byte size. Call
`report_download(plan, download_authorized=..., dry_run=...)` before any image
request or output creation. It prints/logs the plan and checks authorization;
`dry_run=True` only describes it. Wrap nested fetches in
`authorized_download(download_authorized)` to forward the explicit decision.
Direct image APIs must also check their own plan. Imports have no file/network
side effects; library calls without a selected world print/check without logging.
Use `planned_download(plan, download_authorized)` when invoking the generic byte
transport, so it inherits the checked source, host and size instead of treating
the response size as unknown.

The tool's `aerial_mosaic` shim adapts the world-owned mosaic interface using
its declared `source_for_zoom`, `tile_url`, `TILE_PX`, `mosaic_offsets` and CLI
geometry helpers. Both its aggregate stitch API and single-tile API are guarded.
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

Remove `--dry-run` to execute the printed selection under the shared guard.
`--extra WAY=DETAIL` selects a second frame only for that named dispute. The
plan distinguishes candidate URLs from selected images, cache hits from remaining
fetches, metadata requests from image requests, and unknown dimensions from a
known aggregate RGB estimate. Dry runs append the normal imagery log when there
are pending images but never fetch images. An extra view or different source
requires another explicit plan.

`lib/builds/street_frame_acquisition.py` supplies the delivery seam:
`prepare(buildings, source=..., root=..., to_latlon=...)` accepts supplied
footprints/front evidence and returns JSON-compatible `buildings` records.
`execute(plan, provider=..., root=..., dry_run=..., download_authorized=...)`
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
