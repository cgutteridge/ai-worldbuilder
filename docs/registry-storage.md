# Registry storage audit and growth budgets

Run the read-only audit with an explicit world:

```sh
python3 scripts/audit_registry_storage.py --world southampton-build
python3 scripts/audit_registry_storage.py --world southampton-build --json > /tmp/registry-storage.json
```

The text summary is bounded; JSON includes every image's bytes, dimensions and
format, all metadata field estimates, direct blob/prior reference counts,
missing references and excluded paths. The command opens no registry writer,
block store or Minecraft client. It creates no registry directory, lock, cache
or report file; redirect stdout to a chosen location to retain a report.

## Accounting and retention

Totals sum **logical stored file bytes** (`st_size`), once per regular-file path,
under `registry/`. Compressed blob files count their compressed stored bytes,
not their decoded size; allocated disk usage and content deduplication by the
filesystem are different measures. Open and closed snag images, issue JSON,
journal, blobs, evidence records and decisions have separate buckets. Other
regular files remain in an explicit bucket so the total reconciles.

Game saves, Git history, downloads, reference media, verification output and
site/build scripts outside `registry/` are excluded by scope. Symlinks, nested
`.git` entries and non-regular files are excluded and listed, without following
them. A symlinked registry root is refused. Unreadable files/directories and
malformed journal records fail the audit; missing registry directories are empty
inventories and are never created. This is a non-atomic snapshot. Stop concurrent
registry writers for reproducible measurements; a journal changing during its
read is refused, but a file changing after its inventory can still affect totals.

Registered cells are the union of historical `begin.cells` and `note.cell`, as
in the registry's known-cell view; repair-only cells do not add registrations.
Build attempts count build begins, including retries, unfinished work and builds
subsequently undone. Landed build attempts count their last recorded finish
status, without claiming that those builds still own blocks. Gross history bytes
per cell and per build attempt are ratios of current stored history, **not
marginal forecasts**. Image bytes per apply are descriptive only: screenshots
grow with snag reporting, not mechanically with cells or applies. Zero
denominators produce JSON `null` and text `n/a`.

The audit keeps references from **all** historical begins: plans, priors, undo,
abandoned and unfinished work. Multiple encodings of one blob ID count separately
in bytes, but share reference identity. It does not decode or hash-validate blobs;
reference presence is not proof of valid recovery content. A directly
unreferenced blob is an inventory observation, never authorization to delete it.
Issue image links are checked against the inventory without following paths
outside the registry. Both open and closed evidence must remain accessible.

Metadata is broken down by journal pass, including undo begins. Begin line byte
counts are exact, including newlines. Metadata estimates use compact, sorted JSON
with the journal writer's encoding. Per-field estimates serialize each value
alone, excluding its key/separators, and are **not additive exact on-disk
contributions**. Item counts are immediate list/dictionary lengths, or one for
scalars; they are not deduplicated domain objects.

## Initial advisory budgets

| Measure | Default threshold | Override |
| --- | ---: | --- |
| Registry | >1 GiB | `--registry-mib 1024` |
| Journal + blobs per registered cell | >0.5 MiB | `--history-mib-per-cell 0.5` |
| Individual snag screenshot | >1 MiB | `--screenshot-mib 1` |
| Screenshot dimensions | >1600 wide or >1000 high | `--screenshot-width 1600 --screenshot-height 1000` |

Thresholds must be finite and positive. They are configurable per invocation;
equality is within budget. Exceeding them prints advisory warnings and **returns
success**. An unreadable/invalid audit input returns 2. No capture is rejected,
resized, transcoded, moved or discarded by this command. Image header failures
are reported alongside budget warnings while their stored bytes remain counted.

For new ordinary landscape captures, aim for at most 1600×1000 and typically
at most 1 MiB. Inspect text, block boundaries and the relevant snag detail before
choosing dimensions. Keep larger originals when detail needs them; a focused
close-up or crop can supplement the original. These are reporting budgets, not
a mandatory evidence quality reduction or a guarantee that a given scene fits.

## Read-only Southampton measurement, 2026-12-03

Measured with task #543's audit against the Southampton registry, without
applying builds or altering evidence. This is a later snapshot than #539:
389 cells, 835 build attempts, 2,801 nonblank journal records and one unfinished
entry. Journal SHA-256:
`c654031b658547eab43939325e20c76e19cd5207b58562672df764ff8d57acf6`.

| Component | Files | Logical bytes | MiB |
| --- | ---: | ---: | ---: |
| Open snag images | 75 | 269,026,698 | 256.564 |
| Closed snag images | 42 | 97,631,830 | 93.109 |
| Blobs | 1,622 | 42,097,411 | 40.147 |
| Journal | 1 | 22,452,757 | 21.413 |
| Issue JSON | 2 | 574,306 | 0.548 |
| Evidence records | 106 | 35,002 | 0.033 |
| Decisions | 27 | 66,611 | 0.064 |
| Other (empty lock file) | 1 | 0 | 0 |
| **Total** | **1,876** | **431,884,615** | **411.877** |

Journal + blobs are 165,938.74 bytes/cell (162.05 KiB) and 77,305.59
bytes/build attempt (75.49 KiB). There are 1,042 plan references and 779 prior
references, identifying 1,621 distinct stored blobs. No direct blob references
or issue image links are missing. One directly unreferenced blob is 41,265
bytes; deleting it would have negligible impact and is not recommended.
There are 115 image links and 117 image files; this alone does not establish
that either unmatched image can be removed.

87 images exceed 1 MiB (54 open, 33 closed); 71 exceed the dimension target
(52 open, 19 closed). The combined budget flags 98 captures. Open/closed image
median sizes are 2,711,021 / 1,920,536 bytes. Moving an image to the closed
directory retains its evidence and bytes.

### Screenshot inspectability and lossless storage comparison

Five existing PNGs sampled low, middle and high byte sizes, including a close-up
facade, a wider facade and an aerial roof view. With Pillow 12.3.0, decode each
original, re-encode in memory as PNG (`optimize=True, compress_level=9`) and
WebP (`lossless=True, exact=True, method=6`), then decode and compare **all RGBA
bytes** with the original. All ten lossless comparisons matched exactly.
Ancillary PNG metadata is not covered by a pixel equality check. Production
files and issue links were never changed.

| Image | Original dimensions | Original bytes | PNG level 9 bytes | Lossless WebP bytes | PNG at ≤1600×1000 bytes |
| --- | --- | ---: | ---: | ---: | ---: |
| S-129 | 2200×660 | 24,582 | 27,360 | 7,972 | 42,409 |
| S-149 | 1512×922 | 962,254 | 648,899 | 440,864 | 648,899 |
| S-112 | 3024×1844 | 2,711,021 | 1,704,862 | 1,184,808 | 977,015 |
| S-097 | 3024×1844 | 5,484,680 | 3,940,530 | 2,379,798 | 1,710,784 |
| S-049 | 2560×1600 | 8,994,642 | 6,489,069 | 4,222,356 | 3,062,967 |

For the dimension comparison, preserve aspect ratio with Pillow's Lanczos
`thumbnail((1600, 1000))`, then use the same PNG settings. **Resizing is lossy**;
this last column is separate from the lossless comparison. The wider facade
becomes 1600×976; its door/window outlines, roof steps and terrain edges remain
inspectable, while distant sign text is too small to rely on. The aerial view
becomes 1600×1000; roof joins, missing-block edges and window positions remain
visible. The existing 1512×922 close-up preserves clear doorway, glass and brick
detail below 1 MiB without resizing. These are image-fidelity checks, not build
design/verdict decisions, and do not validate every future snag or text label.

Native PNG optimization saved 28–37% in four samples but made the smallest
sample larger. Lossless WebP saved 53–68% in these five; encoder times ranged
0.08–5.23 s versus 0.07–3.52 s for PNG, on an active desktop (not a benchmark).
Even WebP does not bring every native capture below 1 MiB. Keep PNG as the
ordinary inspectable evidence format for now and prefer appropriately framed new
captures. A future optional lossless WebP capture/storage change needs viewer,
issue-link, alpha and ancillary-metadata compatibility checks. Do not batch
transcode retained evidence or silently change extensions based on this sample.

### Decor metadata before any schema proposal

The 124 historical decor begins (build and undo) occupy exactly 20,552,549
journal bytes. Their compact metadata estimate is 20,475,905 bytes.

| Decor field | Begins containing it | Immediate items | Estimated value bytes | MiB |
| --- | ---: | ---: | ---: | ---: |
| barriers | 67 | 41,418 | 16,607,226 | 15.838 |
| unplaced | 67 | 36,567 | 3,167,278 | 3.021 |
| unresolved | 67 | 3,757 | 448,709 | 0.428 |

`barriers` and `unplaced` together estimate 88.1% of the complete journal's
bytes, although field estimates omit keys and cannot be read as exact savings.
This is sufficient reason to investigate a **separate** schema change for
future verbose metadata, such as content-addressed lossless sidecars with full
payload retained. That work must first trace planning revisions, undo/recovery,
diagnostic consumers and history readers, and test reference/content validation.
No metadata truncation, schema change, destructive archival or journal
compaction is included here. Screenshot growth remains the larger storage driver.

## Reproduction and checks

Use the audit JSON to compare component totals, references, pass fields and gross
rates across dated snapshots. Screenshot sample paths above are relative to
`registry/issues/img/` in the explicitly selected Southampton world. The encoding
procedure and options above can be repeated entirely in memory; any resized
comparison artifacts belong in a temporary directory, never over evidence files.
Local measurement artifacts from this run: `/tmp/543-southampton-audit.json`,
`/tmp/543-southampton-audit.txt`, `/tmp/543-screenshot-comparison.json`.

`python3 scripts/run_tests.py --only test_registry_storage` uses temporary
synthetic fixtures only. It checks exact totals, all historical references,
rates, metadata estimates, image headers, advisory overrides, absent registries,
symlink exclusions, malformed/changing journals, issue links and CLI behavior.
