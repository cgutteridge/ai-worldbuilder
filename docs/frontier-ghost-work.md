# Explicit frontier ghost work

A clean feature or layer apply finishes after its requested writes and readback. It reports
pending ghost terrain: the missing cells in the current frontier, estimated blocks from local
cached height grids, and a command to run that work later. Undo also previews rather than
filling the frontier. Missing height data is reported as an unknown estimate, never zero.
The estimate includes solid fill and coloured tops before ownership filtering; it does not
allocate the potentially millions of planned blocks or download lidar.

Preview is read-only and requires an explicitly selected world:

```bash
python3 scripts/frontier_ghost.py --world <world> preview
```

Preview and apply use the same frontier ring: `LIDAR_GHOST_RING` when set, otherwise two
cells deep. Use the same setting when reviewing and executing the work.

Apply is an explicit operation under the normal world lock:

```bash
python3 scripts/site_lock.py --world <world> run <unique-owner> "frontier ghost terrain" -- \
  python3 -u scripts/frontier_ghost.py --world <world> apply --max-cells <reviewed-count>
```

The default limit is four cells. Review the preview before increasing it. Repeat `--cell tx,tz`
to restrict the command to selected pending cells. Execution snapshots the targets under the
lock and processes only those cells; it never expands its own scope. A missing-lidar skip or
failed readback stops the command, preserving the journal's normal recovery behavior.
Other owners' locks remain binding. Existing terrain and readiness requirements still apply.

Run long fills as their own background job using [checked background execution](../rules/slow-commands.md#execution).
The unbuffered command prints each cell's progress; its enclosing wrapper waits for command
completion. `site_apply` has no built-in idle-stop timer. Any external watcher must follow
this explicit job's completion and cell progress rather than apply a feature's idle cutoff.

Each cell is logged as a separate script step with its own run id, action `frontier-ghost`,
and `extra_work: frontier ghost ground`, in `steplog/cell/<tx,tz>.jsonl`. The cost report lists
these rows under “Extra work: frontier ghost ground”. The feature's apply row no longer
includes the fill. Nested command rows retain inclusive measurements under the existing
report accounting rules.

Long runs may request this preparation explicitly at a planning boundary. This change does
not make absent required terrain acceptable or introduce an automatic long-run batching policy.
Marker raise/adopt also preview this deferred work; they never apply frontier ghosts.
Every live marker change (including adopt) requires the same world lock before scans or
journal notes. Status and dry-run raise/clear are read-only. Before any worked frontier
exists, prepare the chosen cold cell explicitly; raising a marker does not create terrain.
Explicit cold-cell preparation retains its existing terrain behavior.
