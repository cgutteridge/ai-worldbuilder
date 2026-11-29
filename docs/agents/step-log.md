# Step logs

Converted CLIs wrap their library execution in `step_log.script_run` after
explicit world activation. Importing a library logs nothing.
`step_log.COVERED_SCRIPTS` exports the converted commands; unconverted commands
produce no row. Reports distinguish missing coverage from zero cost.

For agent token rows and script attribution, read [hook setup and routing](step-log-hooks.md).
For the cost ledger, coverage inventory and quality evidence, read [the audit report](step-log-report.md).
For per-turn detail and image references, read [audit-level configuration](step-log-audit.md).

Logs belong to the world repository in `steplog/`. Routing is feature id first,
then a named layer and cell, then cell, then `world.jsonl`. Each kind has its
own directory: `feature/`, `ground/`, `trees/`, `decor/`, `label/`, `cell/`.
Cell filenames use `tx,tz.jsonl`; feature ids are percent-encoded filenames.
A layer command without a cell uses `world.jsonl`.

## Rows and writer API

`append_row(root, row, feature=None, layer=None, cell=None)` is the shared
writer for script, LLM and attribution rows. It adds `schema: 1`. Writers use
the same advisory lock for appends and rolls, including concurrent processes.
An actor correction is a new row referencing the script's stable `run_id`;
existing script rows are never rewritten.

`script_run(script, argv=None, root=None, feature=None, layer=None, cell=None,
action=None)` yields the current `ScriptRun`. With no explicit root or selected
world it yields `None` and logs nothing. Call it with the original argv before
world activation strips `--world`, and with an absolute script path. It records:

- `type: script`, `run_id`, `parent_run_id`, `pid`, UTC `time` and `finished`;
- `script`, `subcommand`, original `argv`, exact `command` list, and `cwd`;
- `actor: human-or-unknown`, awaiting append-only transcript attribution;
- `wall_seconds`, `user_seconds`, `system_seconds`, `peak_memory_bytes`, and `exit_status`;
- `download_bytes`, `backup_bytes`, `disk_bytes` (folder-to-byte-delta map), and `load`.

`load` counts other processes at startup using at least 25 percent CPU or
512 MiB RSS, or is null when `ps` is unavailable. CPU includes waited children.
Peak memory is the larger high-water mark of this process or its waited
children, not a simultaneous sum. Wall and CPU measurements exclude log setup
and final sizing. Dispatch-wrapped CLIs also exclude startup and imports before
world activation. Script exceptions retain their original output and exit
behavior; log I/O failures do not change that behavior. Abrupt process death
(including an uncaught operating-system signal or `os._exit`) cannot emit a
completion row.

An outer `site_apply` row includes its subprocess cost. Converted descendants
inherit `WORLDBUILDER_STEP_PARENT` only to populate `parent_run_id`. Reports
must use the outer row or the descendants for totals, rather than adding both.
This variable carries no actor identity. The prior value is restored when the
context exits.

Producing code calls `record_download(bytes, source=None)` or
`record_backup(bytes)`; both do nothing outside a converted CLI context.
Downloads are received payload bytes, not a network-interface estimate.
The apply writer records each specific saved structure NBT file's size through
`record_structure_backup(name)`. It never traverses the save.

`DISK_FOLDERS` declares the short folder list for each kind. Feature logs size
`site/builds`, `verification/site` and `registry`; layer logs size
`verification/site` and `registry`; cell logs also size `site/cells`; world logs
include both build and cell folders. Masks are inside `verification/site`.
Sizing excludes `steplog/`, symlinks, Git metadata, configured Minecraft saves,
directories containing `level.dat`, region/dimension folders and `.mca`/`.mcr`
files. It never scans the whole world directory or Minecraft save.

Files disappearing during sizing do not discard the cost row. Unreadable
measurements produce a null folder delta, with before/after path, error-class
and errno diagnostics in `disk_errors`; other command metrics remain recorded.

## Lifecycle commands

Refine simply appends. `redo_layer.py` marks its live layer commands with
`--step-action redo`; the apply writer rolls the layer log at the new Build's
journal sequence before its first block write. Dry runs do not roll. Existing
`cell_registry` feature-dismiss notes append a `dismissed` row after the note
lands, only for the explicitly selected world.

Purge and feature renames are skill-driven operations without their own full
CLI. After the actual journalled operation, record their lifecycle explicitly:

```sh
python3 scripts/step_log.py --world WORLD purge --feature FEATURE --journal-seq SEQ
python3 scripts/step_log.py --world WORLD purge --layer ground --cell TX,TZ --journal-seq SEQ
python3 scripts/step_log.py --world WORLD alias --feature OLD --new-id NEW --journal-seq SEQ
```

These commands only update logs; they do not purge blocks or rename registry
features. Use the actual operation's journal sequence. Feature redo performed
outside `redo_layer.py` can record `redo` the same way before rebuilding. For a
cell purge, roll its cell log and each affected feature/layer log separately
using the journal sequence that cleared that target. World logs are never
rolled automatically.

The equivalent public APIs are `roll_log(root, action, journal_seq, ...)`,
`alias_feature(root, old, new, journal_seq=None)` and
`dismiss_feature(root, feature, journal_seq, reason)`. Purge and redo rename the
current log to `<id>.reset-<seq>.jsonl`. The new log starts with a `reset` row
containing `action`, `time`, `journal_seq` and `rolled_file`. Retrying the same
sequence does not roll twice. Alias rows link both retained feature histories;
dismissal retains the feature log. Commit `steplog/` with the world files.
