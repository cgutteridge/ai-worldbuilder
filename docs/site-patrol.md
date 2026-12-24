# Cell patrol

After each apply, builders run the patrol on the cell they built:

```sh
python3 scripts/site_patrol.py --world WORLD --cell TX,TZ
```

For example, `--cell 53,-41` checks that cell. For a negative first index use
`--cell=-1,-2`. `sweep --cell TX,TZ` is also accepted and keeps the same cell scope.
`--world` is required. Patrol reads blocks and writes its report and step log;
it does not change Minecraft blocks or the cell journal.

Run after the apply and its readback have finished. Each invocation creates a
fresh `World`/`LiveBlocks` reader over MCP `block_scan_region`; it sees live
blocks without waiting for a disk save. Its cache lasts only for this run,
and each batch releases its requested positions. Patrol does not lock out
another writer, so complete the apply before starting the check. It does not
perform an evidence readiness check or mark an element complete.

The command prints and flushes progress when it starts loading cell owners,
after loading them (position and owner counts), and on completion. Positions
are read in batches of up to 1,024; a batch count follows at most once every
30 seconds. Each progress line names the cell and elapsed seconds. It then
prints finding counts, up to six examples of each kind, and ends with one
result line: the cell, the total findings and the full report path.

```text
patrol cell 53,-41: loading cell owners (0.0s)
patrol cell 53,-41: 2 owned positions, 1 owners (0.0s)
patrol cell 53,-41: complete: 2 positions checked; findings are nonblocking (0.1s)
...
patrol cell 53,-41: 1 findings; report: <world>/verification/site/patrol/<UTC timestamp>/report.json
```

The JSON report includes `cell`, `checked_positions`, `wall_seconds`,
`requested_context_positions`, `found`, and `links`. The context count sums
the requested positions in each batch; overlapping batches can count a
position more than once. It is not an MCP request or scanned-volume count.
Timestamped folders include microseconds so repeated runs keep separate reports.
The existing step-log wrapper retains the command's stdout, stderr and exit
status conventions.

Findings do **not** fail the build: a completed patrol exits 0 even when it
finds anomalies. Builders report the findings and report path, then use the
[snag skill](../.agents/skills/snag/SKILL.md) to match or file them as snags
with source `agent` and confidence `suspected`. An agent snag may omit a
picture. Patrol does not automatically create issues, block a cell, demand a
repair, or replace the owner's review. Input errors, unavailable block reads
that raise an error, or report-write failures still fail the command; report
those failures separately from anomaly counts.

## Scope and cost

Per-cell patrol queries `CellRegistry.owners([cell], real_only=True)` and
checks only current owned positions in that cell. Air cancellations, undone
builds and ghost owners are excluded by the registry's ownership rules. An
owner spanning several cells contributes only positions in the selected cell.
Door pairs, adjacent walls, beds and supports still need neighbor reads:
the detector reads up to one block horizontally or vertically outside the
target positions. Findings always refer to positions inside the target cell.

The append-only journal's metadata must still be read/folded to locate the
cell's owners. Only blobs of builds touching that cell are expanded; a
cross-cell owner's blob may contain positions elsewhere. There is no
whole-world owner, cell-view or block enumeration. Live block reads are
prefetched in spatial batches and released afterward. MCP can read the
bounding volumes needed for a batch, including its neighbor context.
The existing step-log wrapper also counts filesystem sizes in its declared
output folders before/after the command; this shared metadata overhead is
outside the report's patrol `wall_seconds` measurement.

The intended cost is minutes for an ordinary cell, bounded by its owned
positions, touching build history/blob sizes and MCP latency. This is not a
wall-clock timeout or a measured performance guarantee. Synthetic fixtures
verify the selected scope, batch progress, boundary context and exclusion of
unrelated plan blobs; no real-world performance sweep was used. The patrol
checks the existing attachable/door/bed/post heuristics, rather than all terrain
voxels, unowned blocks or visual quality.

## Owner-started world sweep and views

The whole-world command remains available only when explicitly requested:

```sh
python3 scripts/site_patrol.py --world WORLD sweep
```

Builders never run this command after applies. It enumerates recorded builds
across the world and can take hours. Invoking patrol without a mode shows an
input error; it never starts a whole-world sweep implicitly. Random screenshot
patrols remain available through the existing owner-controlled `views` command.
