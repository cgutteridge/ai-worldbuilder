# kartaview

KartaView street-level photos (CC BY-SA, positioned and headed). Listing and metadata work; image download does not (checked 2026-11-30).

## Status

- **API host:** `https://api.kartaview.org/2.0/photo/`. The old `api.openstreetcam.org` serves a certificate for `*.apolloservice.openstreetcam.org`, so verification fails with "Hostname mismatch" (provider-side; same result from `curl` and a raw TLS handshake). TLS verification stays on; never bypass it.
- **Listing:** a query near Southampton returned 21 frames with `lat`, `lng`, `heading`, `shotDate` and `fileurlProc`.
- **Image download:** every `fileurlProc` points at `storage13.openstreetcam.org`, which resolved to a private address (`10.210.241.14`) and timed out. `storage13.kartaview.org` is unreachable and `kartaview.org/files/...` returns the website HTML, not a JPEG. DNS was checked from the system resolver only (public resolvers were unreachable from the sandbox), so retry on another network before treating it as dead everywhere.
- **Effect:** `fascia_read` lists frames, the download fails, and the step falls through to Street View. The failure is recorded in the record's `unsure` notes as `fascia colour: kartaview_frames failed (<error>)`, then Street View supplies the frames.

## Re-check

```bash
python3 shims/kartaview_fetch.py list --at CX,CZ --radius-m 80
python3 shims/kartaview_fetch.py get <id> --place P --dir photos/p --dry-run
```

When `get` saves a JPEG, update this file and drop the Street View fallback caveat.
