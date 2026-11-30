# World frame, providers and live-world commands

Read this before adding a provider, converting coordinates, running a command that touches the live world, or starting a slow command.

- Providers: on add, ask **local vs system** (below national → local). Skills: `evaluate-data-source`, `add-data-source`.
- World frame: active world `config/world-frame.json` via `scripts/world_frame.py` (canonical CRS / MC / cell / XYZ). Preferred XYZ CLI: `to-wm` / `from-wm` / `batch-wm` — logical 256-px `east_px` (right) and `south_px` (down) from the tile NW corner; lat/lon needs no world; MC needs `--frame` or the active world. Do not reimplement slippy-map maths elsewhere. Tile-image fetch / evidence sheets (`google_aerial sheet`, etc.) stay separate.
- Imagery downloads: all aerial and street-level sources use the [shared size guard](../imagery-downloads.md), including world-owned providers. Below 100 MB of estimated uncompressed RGB pixels needs no flag; 100 MB or more needs `--download-authorized`. Explicit unattended runs authorize through `run_mode.is_unattended()`. Dry runs and real runs print source name, host, zoom, tile/frame count and size and record the plan in the world's run log. Licence rules still apply: Street View frames under `instance/streetview/` are never committed. `prepare` does not fetch imagery. Default aerial source for a cell: `google_aerial`; other sources are second opinions used when wanted.
- Live-world and slow commands: follow [locked execution and background runs](../../rules/slow-commands.md#execution). It defines wrapper ownership, failure handling and completion checks.
- Full-suite contention: use `python3 scripts/run_tests.py --wait --timeout 1800`; hooks and ship-branch use this bounded flock wait. Never wait on process-name matches or the persistent lock file's existence.

## Live feature apply

Use one command. It claims the world lock, runs the apply, writes a command log, always releases the lock (success, failure or interrupt), and prints one last line: `APPLY_EXIT=<n>, lock released, <command log>`.

```sh
python3 scripts/site_apply.py --world <world> run --owner <owner> --task "<what>" -- \
  python3 scripts/feature_build.py --world <world> site/builds/<name>.json --apply
```

Give `<owner>` a name no other session is using. If another owner holds the lock, the command prints who and does not start the apply.

Recover an unfinished journal entry without claiming first. A fresh lock, including one you already hold, makes recover refuse and do nothing. Chain recover and the apply so a failed recover does not continue:

```sh
python3 scripts/site_apply.py --world <world> chain --owner <owner> --task "<what>" -- \
  python3 scripts/site_recover.py --world <world> recover <tx,tz> --apply -- \
  python3 scripts/feature_build.py --world <world> site/builds/<name>.json --apply
```

The result line is how you tell a background run has finished. Read the command log it names; do not treat that log as the journal.

## Sound cues

Optional local cues are for the user-facing parent agent only. Skip them when
`~/Projects/agent-soundboard/scripts/play.py` is absent; missing audio never
blocks work or changes a build verdict. After roughly 3+ minutes, use one cue
when useful, without waiting for playback:

```sh
python3 ~/Projects/agent-soundboard/scripts/play.py <id>
```

| ID | When |
| --- | --- |
| `done` | Substantive work finished |
| `party-cheer` | A player-standing redo finished successfully |
| `need-you` | Approval, a held lock or another human action is needed |
| `error` | A failure prevents safe continuation |

Check the command result before cueing success. Report the actual change or
remaining problem in chat; an audio cue is not the completion record.
