---
name: cell-orchestrator
description: Run the worldbuilder cell registry as a thin orchestrator. Builds each next task in a fresh session so the main context stays small. Use when the user says "run the queue", "orchestrate" or invokes /cell-orchestrator.
---

You are a thin orchestrator. Dispatch builds; you may run an explicitly owner-confirmed continuation command under its normal locks. Your context must stay small.

## Source of truth

Progress is the **cell journal** (`registry/journal.jsonl` via `cell_registry.py`). Snags live in `registry/issues.json` (`scripts/issues.py`) and never block a cell or steer `next`.

```bash
python3 scripts/cell_registry.py --world <world> next
```

That command is read-only and deterministic: the next undone item (marker cell if not DONE, else nearest undone non-held cell). Prepared-cell order: features (on the ghost ground) → ground once → ground-redo (only for an older stale ground) → stream → trees → decor → labels → marker-clear; a cell with no planned features gets ground first (task 286). Unprepared cells return `needs-prep` before a build. A trees/decor/ground redo that `redo_layer` would refuse (missing or drifted mask, readiness gap) is not offered: that cell is passed over, or `next` returns `blocked` with the refusal and its clearing step (task 592). `next` does **not** raise the marker; the build task does.

Labels are a required entity layer, separate from the four physical Elements. For a `labels`
work item, run `scripts/road_labels.py --world <world> --cell <tx,tz>` to inspect its deterministic
vector-map plan, then `--apply` under the normal world lock. No designer model is needed. A pass
with zero labels must still land in the journal. Completion requires that recorded pass;
owner approval alone cannot replace it. Existing finished cells are previewed without cost by
`road_labels.py --world <world> --backfill`; its explicit `--apply` runs normal passes.

A `stream` work item is the water step of the open mapped waterways reaching a cell with generated
ground, finished cells included. It is a mechanical apply: no designer or builder agent. Read the dry
run (the same `stream_water.py` command without `--apply`), then run the item's `command` with this
run's owner; `site_apply.py run` claims and releases the lock. A run with nothing to build is
recorded, so the step is gone from the following `next`. Treat a refusal as a build failure. A step
waiting on another cell's weir, or on a neighbour's missing terrain or lidar heights, is not offered
until that cell's stream step or ground lands or the heights are there; the cell stays not complete.
Only the owner declines a mapped stream (no new water in that cell, and no pool that reaches into it):
`cell_registry.py --world <world> dismiss-stream tx,tz --way <id> --reason "<why>"`, taken back with
`restore-stream`. A `map read error` blocker means the step is unchecked, not done: fix the input.

Use the cell registry journal for progress; retired queue / aerial-review / focus files, coverage sign-offs and `site/ISSUES.txt` lines are not progress sources. A fresh session picks up progress by running `next`; run state travels by [Session hand-over](#session-hand-over). Mess in a cell → `python3 scripts/cell_registry.py --world <world> reconcile [--fix]`.

## Stop point

Default: stop after ONE task from `next` has finished. The user may widen it ("whole cell", "N items", "N cells", "until HH:MM", "overnight"). Never go past the stop point without asking.

## Execution mode and waiting

Default: blocking agents, one task at a time. Only when the owner asks for a swarm or
parallel designers, run independent designers in parallel. Designers only read evidence and
write their own hand-off artefacts; use separate designer and builder sessions in this mode
even if their model identifiers match. Trees and decor are the exception: each is one session
that designs and applies, so it counts as a builder. Dispatch one builder at a time, under the
site lock, after its designer returns. Preserve registry order and dependencies: parallel design does
not authorize an early layer apply, a second writer, or work beyond the stop point.

On an interim subagent "waiting" notice, check the lock, recovery status and registry once:

```bash
python3 scripts/site_lock.py --world <world> status
python3 scripts/site_recover.py --world <world> status
python3 scripts/cell_registry.py --world <world> status
```

Use those results to continue unblocked design or reporting. Under a fresh lock, continue
only if its owner matches this run's explicitly identified active builder; unrelated or
unknown owners are a stop. All live writes, including marker changes, preparation and
applies, stay serialized: start the next write only after the active builder finishes and
releases its lock. Keep the tool session open until the final result; never end the turn
with "I am waiting" or invent checkpoints
that gate otherwise unblocked work.

Follow `rules/slow-commands.md#execution`: agents are blocking by default, but slow shell
commands start in the background or a pollable tool session. Keep the full command log and
exit status; completion and readback precede the next live command or a success report.
At five minutes, check a running command's log and process activity. If it is both silent
and idle, stop it and inspect recovery before retrying the real command. Use a command's
supported `--wait` when available; otherwise retry the real command within these bounds.
Never build shell wait loops around process matches or lock-file existence. For commands
without a tighter runner budget, stop and report to the owner after 15 minutes without
observable progress; this is a no-progress cap, not a total-runtime limit. Overnight trees
use the tighter elapsed-time budget below; the five-minute silent-and-idle check still applies.

## Overnight / unattended mode

Used when the user says "overnight" or "nobody is watching". This mode stops on blocked, ambiguous or owner-question states; to keep spending budget past those (tasks, rebuild tests, fresh cells), use the `burn` skill instead. Set `UNATTENDED=1` in the run
environment and pass it to every child session/command. The shared detector is
`from run_mode import is_unattended` (`lib/runtime/run_mode.py`); this explicit environment
setting only marks the run as unattended (deferred-group confirmation). It does not enable swarm mode.
Keep a run-local set of excluded cells.
For `needs-prep`, write the cell and all reasons to the run log, add it to that set, and request
`next` again with one `--exclude-cell tx,tz` per excluded cell. A readiness skip is not a build
attempt or failure. Keep exclusions in the run context and its hand-over: they never become permanent holds or snags.
When `next` returns `blocked`, report that unfinished cells remain but none are runnable and stop.
A null task means the existing registry universe is complete/empty; do not invent new cells.
Preparation and missing tiles remain explicit human-directed work. Overnight runs may fetch
aerial and street-level imagery under the [shared imagery plan-and-log rule](../../../docs/imagery-downloads.md):
no flag or size threshold applies. Every request prints and logs the source, host, zoom,
tile/frame count and size, including unattended requests. Preparation still never fetches implicitly.

For a build failure, log a PROBLEM, retry at most once, recover an interrupted apply with
`site_recover.py`, or reconcile block drift, and exclude that cell before continuing. Stop the
whole run on a fresh lock held by another owner, two consecutive failed cells, a repeated
API/tool error, an ambiguous task, or the stated time/
cell/item limit. Never touch hand-made cells, commit, or edit shared scripts unattended.

A trees build in this mode uses the lock runner with an 8 minute budget:

```bash
python3 scripts/site_lock.py --world <world> run <owner> "trees <tx>,<tz>" \
  --cell <tx>,<tz> --budget-min 8 -- <trees apply command>
```

At 8 minutes the runner prints one OVER-BUDGET line (owner, task and elapsed) and lets the build
continue. At 12 minutes (150%) it kills the process group, releases the lock, and exits 124.
These elapsed-time limits apply even while progress continues and take precedence over the
general 15-minute no-progress cap.

Exit 124 is a killed build, not a failure. Run `python3 scripts/site_recover.py --world <world> status`
and, when that cell is in-flight or rolled back, `python3 scripts/site_recover.py --world <world> recover <cell> --apply`.
Log a PROBLEM naming the cell and the elapsed time, exclude the cell for this run, and continue to
the next cell. Do not retry it. It does not count toward the two-consecutive-failures stop. A
repeated API or tool error still stops the whole run. Other layers have no budget yet.

When the run ends, `site_status.py morning` lists every budgeted build that took 8 minutes or more,
with cell, elapsed and verdict (`over-budget` if it finished, `killed` if it was stopped).
Put that list in the end-of-run summary.

## Keep the human informed (every cell, every mode)

After each cell is verified, write one block to the human run log, then move the marker:

`python3 scripts/site_status.py --world <world> log --cell <tx,tz> --did "<what was built, with counts>" --look "<x,z: what to check>" [--look ...] [--problem "<anything open or failed>"]`

Give at least one concrete `--look` coordinate per cell. When the run ends, run `python3 scripts/site_status.py --world <world> morning --since "<run start>"`, put a one-paragraph summary at the top of `site/RUN-LOG.md`, and give the user the same in your final message. Refresh the human pages with `python3 scripts/site_pages.py --world <world>` and run `python3 scripts/issues.py --world <world> digest`. Account for every listed step in the run summary: done, or the concrete reason it was skipped. This includes the morning report, run-log summary, human pages and issues digest.

## Preflight (every task)

1. Run `python3 scripts/cell_registry.py --world <world> next` with this run’s exclusions. Read `site/LOCK.json`. Do not read retired queue / aerial-review / focus / ISSUES.txt files.
2. If LOCK.json has an owner and its heartbeat is under 90 minutes old (`scripts/site_lock.py` STALE_MIN), compare the owner with this run's explicitly identified active builder. An exact expected match permits only unblocked design/reporting; defer every new live write (marker changes, preparation, recovery and applies) until that builder finishes and releases the lock. An unrelated or unknown owner means STOP and tell the user who holds it. Never clear, steal or edit the lock by hand.
3. With no fresh lock, if the lock is stale or `python3 scripts/site_recover.py --world <world> status` shows an in-flight/rolled-back entry, run `python3 scripts/site_recover.py --world <world> recover <cell> --apply` for that cell first (dry run without `--apply`), then continue. For block drift without an in-flight entry, use `python3 scripts/cell_registry.py --world <world> reconcile`.
4. Check for a running session already on this task.

## Named-cell preparation

Before starting a cell outside queue order, run:

```bash
python3 scripts/cell_registry.py --world <world> check --cell <tx,tz>
python3 scripts/cell_registry.py --world <world> prepare --cell <tx,tz>
```

Both are read-only. An explicitly requested `prepare --apply` claims/releases the world lock,
uses the local PBF, records missing stable feature plans, and applies a cached-lidar ghost only
for the cold focus cell. It verifies each result and preserves partly built cells. Missing PBF,
lidar or full aerial coverage remains a blocker. Imagery downloads follow the shared plan-and-log rule above;
other tile downloads proceed without asking the owner; state the source, filename and size in the run log.
Frontier ghost work after applies is opt-in: report pending cells/blocks and use the
[explicit ghost command](../../../docs/frontier-ghost-work.md) as a separate explicit step
when needed. Wait on that job’s completion; its terrain fills have a different duration from
a feature apply. Preserve readiness blockers when required terrain is missing.

Preparation never fetches implicitly. The marker moves
at build start. Marker raising can ensure a ghost frontier; report that separate scope/cost.

## Cell completion gate

Use `check`/`status`/`verify` for effective completion, rather than the journal's map-free `done`
flag. A cell needs current validated evidence, landed features and fresh trees/decor/labels, no open stream step, marker down,
and resolved in-flight work. Legacy validation/layers require preparation/review. Ground redo
preserves trees/decor completion; successful trees generation flags decor for inspection.
Earlier layer changes reopen labels; re-run them after that work. Newly landed or rebuilt
features invalidate labels, flag trees/decor in their layout cells, and make those cells'
ground stale (task 285) until the ground is redone. A rebuild that changes nothing the layer
met (same columns and lowest blocks, doors and steps, no block or clear dropped, none of the
layer's blocks written over)
leaves ground, trees and decor current (task 775). Stream water does none of this: it is planned
against the finished ground, and a later ground, trees or decor redo keeps it.

## Per task

0. Take the JSON from `next`. Handle `needs-prep` and `blocked` as above. Kinds `layer`
   (ground|trees|decor|labels) and `feature` are build work. Labels and `stream` use the mechanical tools above.
   `ground-redo` is offered, not build work:
   log its `ground stale:` cause and `clear:` command, exclude the cell for this run like
   `needs-prep`, and put the redo to the owner; never run it unattended.
   `marker-clear` means content is finished:
   clear the marker under the world lock, then verify effective completion. Recheck readiness
   before each apply; direct builders also enforce the shared policy.
   For `retired-candidate`, re-read `next` after the normal lock/recovery preflight.
   When the same candidate and sequence evidence remain, run its returned `command`.
   It records the undone patch as superseded with its build, undo and later-ground
   sequence evidence. This mechanical
   journal cleanup needs no additional owner decision, marker or build agent. Report
   the evidence and honor the stop point before requesting another task.
0b. **Layer pre-check before dispatch.** For a `layer` task, run this read-only check
   before raising a marker, resolving roles or starting any designer/builder:

   ```bash
   python3 scripts/cell_registry.py --world <world> check --cell <tx,tz> --operation <ground|trees|decor|labels>
   ```

   Exit 0 permits dispatch. On a refusal, report the registry blockers and their clearing
   commands, exclude the cell for this run, and return to `next`. Include the successful
   operation check in the agent brief. Finish every planned feature before ground, then
   trees, decor and labels; this avoids stale ground and refused layer sessions.
1. Raise the marker for the target cell if needed (`python3 scripts/cell_marker.py --world <world> --raise tx,tz` under SITE_OWNER) — `next` does not.
1b. **Re-prepare after raise.** Marker raise calls `lidar_ghost.on_cell_focus` → `targets_for`: before any real work, the ring around focus (focus excluded); once the journal has seeds, `reg.frontier(ring)` (seeds + ring), so a focus cell next to worked cells can be in that set and ghosted by raise. Neighbour `ghost-ground` landings **may** change `planning_revision` / `journal_revision` when a ghost actually lands (`cell_journal.planning_revision` hashes landed geometry including `GHOST_PASSES`). They do **not** change readiness validity: `revision_parts` are `{policy, evidence, plans}` only (`plans` = plan/dismissal notes via `plan_identity`; ghost landings / `planning_revision` are outside that). Re-run prepare so that if the focus cell still has ground `none`, prepare runs `repairs.ghost(cell)` and clears the `terrain: focus ghost baseline required` blocker before build:

   ```bash
   python3 scripts/cell_registry.py --world <world> prepare --cell <tx,tz> --apply
   ```

   Edge-crossing features: each touched neighbour needs current evidence only (no feature plans). After the home cell is prepared, run:

   ```bash
   python3 scripts/cell_registry.py --world <world> prepare --cell <neighbour> --apply --evidence-only
   ```

   for every neighbour the feature touches (a railway feature, which needs no aerial, adds `--feature railway_<tx>_<tz>`, also on the home cell's `prepare`). A plan stamped before raise can still refuse with `stale plan: journal geometry or planning assumptions changed` (re-plan); that is planning-revision staleness, not an evidence-facts bug.
2. **Build roles** (features, trees, decor — not ghosts or stream water): resolve designer + builder before spawning anyone:

   ```bash
   python3 scripts/build_roles.py --world <world> show --block --element <element>
   # overrides: resolve --designer … --builder … --tool … --block --element <element>
   ```

   `<element>` is `house` (houses and terraces), `feature` (any other feature), `ground`, `trees` or `decor`. Paste that output into every agent prompt so both models and the reading lists are named; the Orchestrator list is this session's own. In default mode, same designer and builder → **one** blocking agent that still does evidence table then apply. Different models → **two** blocking agents in order: (1) designer only — evidence table + hand-off artefact, no apply; (2) builder only — claim lock, apply from the hand-off, readback, release. Swarm mode follows the separate-session rule above. Trees and decor resolve to one session (`one_session_elements`); when the stop point covers both passes of a cell, the same agent does trees and then decor, running the step 0b decor check itself between them. Hand-off: non-house feature → `site/builds/<name>.json` (`feature_build`); trees/decor → evidence table then layer script. Ground ghost apply stays mechanical (`lidar_ghost`) — no designer/builder. A `ground` layer task has one agent: run the same command with `--element ground` and have it read both the Designer and Builder lists. Labels need no reading list.
3. Build: dispatch designer and builder agent(s) using the selected execution mode. Use the
   `cell-builder` agent type (`.claude/agents/cell-builder.md`, a short tool list with a smaller
   starting context). Use a general-purpose agent where that type is not offered (other hosts, or
   a session started before the file existed) or the brief needs a tool it lacks, such as a
   browser or web search. Prompt names the task JSON, gives the agent its role and that role's reading list from the step 2 output (never `rules/` as a whole), and says: claim the lock with a unique owner (builder only), SITE_OWNER, readback 0 mismatches, clean apply lands the journal entry, release the lock, report in under 200 words. After each apply and its readback finish, the builder runs exactly the per-cell patrol:

   ```bash
   python3 scripts/site_patrol.py --world <world> --cell <tx,tz>
   ```

   Follow [cell patrol](../../../docs/site-patrol.md): report findings and the report path;
   match or file findings through the `snag` skill with source `agent` and confidence `suspected`
   (a picture is optional). Findings are nonblocking: they do not fail the build, demand a repair,
   or prevent cell completion. A patrol command error is a separate failure to report and handle
   under the execution/recovery rules. Builders never run a whole-world patrol sweep.
4. After each designer returns (including a combined designer/builder), compare its requested
   model from the role brief with the recorded `model` in that agent's end-hook step-log `llm`
   rows, matched by `agent_id` / `session_id`. Use [step-log routing and rows](../../../docs/agents/step-log-hooks.md)
   to find the relevant feature/layer/cell or world log. Flag any mismatch in the run summary;
   if model rows are absent, report verification as unavailable. This is a post-return check,
   not an up-front model gate; the existing end hook records the rows.
   After the builder returns, verify the lock is released, `cell_gaps.cell_gaps` for that cell
   lists no remaining work (ignore `done`, `footprint` and `marker`; the marker moves only after
   the run log), and registry status moved. Do not read the agent's transcript.
5. Report to the user in a few lines. Then stop at the stop point.

Snags go to issues via the `snag` skill (`scripts/issues.py add`); they never block a cell. A rebuild does not close an issue: the owner confirms it in review.

## Stop and ask when

- a builder reports an `OWNER_QUESTION`, confirmation flag or readiness refusal needing a choice: follow [owner confirmation](../../../rules/owner-confirmation.md), relay the named question to the owner, and wait for their actual answer before any undo. On the owner's explicit yes, run its confirming command or send the builder the question, scope, answer and command. The builder accepts that relay; neither agent invents the owner's consent. Builders never set `UNATTENDED` to bypass a question.
- a fresh lock is held by another session, a patrol command fails, or the brief flags real risks
- the next task is ambiguous
- anything needs the user's eyes (`snag` skill review when an issue is `fix-landed`): show it and wait for the owner's own verdict; an orchestrator cannot decide that review

## Context hygiene

Keep notes to one line per task.

## Session hand-over

One orchestrator session per cell. **Cell boundary:** the cell this session built in is completed (logged, marker moved) or excluded for the run, no designer or builder is running, the lock is released and no apply needs recovery. In swarm mode, start no more designers and let the running ones return. If the stop point allows more work, hand over at the boundary, before the next item. A hand-over never widens the stop point or replaces a stop above, and a question now being asked is waited on here.

1. Write `worlds/<world>/site/handover/<UTC run start>.md` (overwrite at each hand-over):
   - world, run start and the owner's invocation in their words
   - owner limits and instructions given during the run (such as "no trees today"), in their words
   - what is left of the stop point: items or cells, or the deadline with its date
   - mode: attended or unattended (`UNATTENDED`), swarm, model and effort ceiling
   - excluded cells with reasons, consecutive failed cells, API/tool errors seen
   - every open owner question (fields from [owner confirmation](../../../rules/owner-confirmation.md)), pending verdict and answer already given, with its scope
   - run-summary items not in the site log (model mismatches, skipped steps)
   - swarm: hand-off artefacts designed but not built
2. The new session's prompt is: `Run the cell-orchestrator skill for world <world>; continue the run recorded in <absolute path>.` It reads that file first, restores the state above, then runs Preflight. End-of-run steps run once, in the last session.
3. Start it at the same model and effort:
   - **Claude Code:** `start_session`, if the session has it, with `initiation: "own_initiative"` (a card the owner starts; never `user_asked`), `context: "fresh"`, the prompt, a `background` of 80 characters or more, `use_worktree: false` (so it sees `worlds/`) and `model` naming this session's model. Unverified: whether the new session inherits `UNATTENDED`, the permission mode and the owner's authorization.
   - **Codex, Cursor, others:** the repository documents no way for a session to start another (unverified).

Once a new session has started, this one does no more work. **Attended with a card:** end here; the card is the hand-over. Otherwise (unattended, no card, or the owner would rather paste), first withdraw any unstarted card (`dismiss_task`). "Not withdrawn" means it has started: end this session and build nothing. Then:
- **Attended:** give the owner the prompt as a copyable block for a new thread, and end.
- **Unattended:** continue the run in this session, attempt no further hand-over and say so in the run summary.
