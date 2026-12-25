# World frame, providers and live-world commands

Read this before adding a provider, converting coordinates, running a command that touches the live world, or starting a slow command.

- Providers: on add, ask **local vs system** (below national → local). Skills: `evaluate-data-source`, `add-data-source`.
- World frame: active world `config/world-frame.json` via `scripts/world_frame.py` (canonical CRS / MC / cell / XYZ). Preferred XYZ CLI: `to-wm` / `from-wm` / `batch-wm` — logical 256-px `east_px` (right) and `south_px` (down) from the tile NW corner; lat/lon needs no world; MC needs `--frame` or the active world. Do not reimplement slippy-map maths elsewhere. Tile-image fetch / evidence sheets (`google_aerial sheet`, etc.) stay separate.
- Imagery downloads: all aerial and street-level sources use the [shared plan-and-log rule](../imagery-downloads.md), including world-owned providers. No size threshold, flag or owner permission applies: read the `--dry-run` plan if useful, then run. Dry runs and real runs print source name, host, zoom, tile/frame count and size and record the plan in the world's run log. Licence rules still apply: Street View frames under `instance/streetview/` are never committed. `prepare` does not fetch imagery. Default aerial source for a cell: `google_aerial`; other sources are second opinions used when wanted.
- Live-world and slow commands: follow [locked execution and background runs](../../rules/slow-commands.md#execution). It defines wrapper ownership, failure handling and completion checks.
- Full-suite contention: use `python3 scripts/run_tests.py --wait --timeout 1800`; hooks and ship-branch use this bounded flock wait. Never wait on process-name matches or the persistent lock file's existence.

## Live feature apply

Use one command. It claims the world lock, runs the apply, writes a command log, always releases the lock (success, failure or interrupt), and prints one last line: `APPLY_EXIT=<n>, lock released, <command log>`.

```sh
python3 scripts/site_apply.py --world <world> run --owner <owner> --task "<what>" -- \
  python3 scripts/feature_build.py --world <world> site/builds/<name>.json --apply
```

Give `<owner>` a name no other session is using. If another owner holds the lock, the command prints who and does not start the apply.

Choose the runner by command:

| Command | How to run it |
| --- | --- |
| `feature_build.py --apply`, `stream_water.py --apply` | Inside `site_apply.py run`; it claims and releases the lock. |
| `site_recover.py recover <tx,tz> [--apply]` | Bare, without `site_apply.py run` or `site_lock.py run`. Recovery refuses an inherited lock-runner environment and exits nonzero. |
| `site_recover.py recover <tx,tz> --apply --confirm-nothing-landed` | Only after the owner's yes to the `close-nothing-landed-entry` OWNER_QUESTION. For a begun entry with no structure backup where the live scan shows none of its planned blocks present (typically a ghost-ground entry whose writes never landed). Journals it `abandoned` with the reason; writes and restores no block. Every planned position must read from a loaded chunk and differ; an unknown read (chunk not loaded) stays `unsure`, as does partly landed. A planned air cell that reads as air counts as a match, so a plan with air cells qualifies only if every one of them reads as non-air. Without the flag, `--apply` exits 1 (`unsure`) and prints the question: ask the owner, then rerun. |
| `site_recover.py status`, dry-run planners and other read-only inspection | Bare; no apply wrapper or lock claim is needed. |
| Other live writes (layers, ghost baseline) | Inside `site_lock.py run`, as described in [locked execution](../../rules/slow-commands.md#execution). |
| `redo_layer.py --apply`, `reapply_feature.py --apply` | Bare; these commands own their sequence locks. |

### Layer sequence around a reapply

For a recorded `house_build`, `feature_build` or `structure_build` builder,
`reapply_feature.py` includes every live generated ground, trees and decor layer of each cell
that the old or proposed footprint touches. The scope is the whole cell, not only the columns
under the footprint: one decor layer anywhere in a touched cell starts the sequence, and its
gates can refuse a rebuild that the feature's own gates would pass. Do not undo or redo those
layers by hand around it, except as a refusal's `[clear: ...]` says. The order is: undo decor,
trees, ground; undo the feature; rebuild it; refresh stale cell validation; apply ground, trees,
decor. A neighbouring cell's trees or decor that hold blocks the new plan would change are redone
too. A pass that also holds a plan other than the layer's own (a hand or trial build) refuses,
since its undo would remove that plan and no re-lay restores it. Every gate (layer and feature
readiness, mask drift, undo readiness, deferred groups) runs before the first undo. The default
run prints the numbered sequence and undoes and journals nothing. Each re-lay must land a new
entry with zero mismatches. A rebuild that leaves no room for any tree records an empty trees
pass (`--allow-empty-trees` on a by-hand `redo_layer.py` re-lay).

If other planned features still await building in a cell whose ground is redone, the run emits
`rebuild-ground-first` before any undo. After the owner's answer, pass
`--ground-first 'owner authorization and reason'` on that reapply invocation. It records a
fresh one-use ground-order override after the rebuild lands; a previous override does not
authorize this rebuild. Trees or decor cannot be re-laid in a cell with other pending features,
so that refuses: build those features first, or, with the owner's agreement, take the layers off
with the printed commands and re-lay them after the features land. Deferred groups still require
their separate confirmation (`--confirm-deferred`). A drifted trees/decor mask refuses;
`--skip-changed` leaves the drifted positions, as in `redo_layer.py`. A feature plan dismissed
from its home cell refuses; `cell_registry.py note <tx,tz> --kind plan_feature --ref <name>`
restores it when it is wanted.

A failure part way lists the steps done and not done and the commands that finish. Inspect
`site_recover.py status` first. Running reapply again does not re-lay layers already undone,
so run the listed commands.

Recover an unfinished journal entry without claiming first:

```sh
python3 scripts/site_recover.py --world <world> recover <tx,tz> --apply
```

A fresh lock, including one you already hold, makes bare recovery refuse and do nothing. For a command log, `site_apply.py recover -- <recovery command>` runs recovery without claiming a lock. Chain recover and the apply so a failed recover does not continue:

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
