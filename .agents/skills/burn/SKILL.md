---
name: burn
description: Use up the remaining token budget productively with nobody answering. Works three lanes in strict order (system-level tracker tasks, rebuilds that verify those tasks, fresh world building) and parks every question instead of stopping. Use when the user says burn, burn mode, use up tokens, spend the budget, or run until the limit; for a bounded overnight cell run use cell-orchestrator instead.
---

# Burn mode

Goal: never idle and never wait on the owner. Spend tokens on the most useful doable thing, in this order, until a hard stop or the owner's limit. Thin orchestrator: dispatch each item to a fresh subagent or session and keep one line per item in this context.

Differences from `cell-orchestrator` overnight mode: that mode stops on `needs-prep`, `blocked`, a null task, an ambiguous task or any owner question. Burn mode converts each of those into a **parked item** and moves to the next lane or item.

## Grant (what the invocation authorizes)

Saying "burn" authorizes, for this run only:

- `UNATTENDED=1` for the orchestrator and every child (see `lib/runtime/run_mode.py`); builders still never set it themselves.
- Claiming tracker tasks (`status doing`), worktrees, and `ship-branch` merges to `main` when the green bar holds (tests plus review, ADR 005).
- `prepare --apply` and imagery fetches under the [shared imagery plan-and-log rule](../../../docs/imagery-downloads.md).
- Rebuilds in lane 2 on targets that pass its filter.

It does not authorize: pushing, committing hand-edits to hand-made cells, clearing a lock you do not own, deleting anything, answering an `OWNER_QUESTION`, visual/place verdicts, raising model or effort above the session's (or the ceiling named in the invocation), or running a stretch task.

## Setup

1. `python3 scripts/which_world.py`, then confirm the world with `--world <name>`. Unknown or ambiguous: the only pre-start stop.
2. `python3 scripts/ship_branch.py sweep`; note leftover branches in the parked list, do not merge code.
3. Create the run record `worlds/<world>/site/burn/<UTC start>.md` with sections **Done**, **Parked**, **Skipped (stretch)**, **Needs owner eyes**, **Rebuild queue**. Every other lane writes there as it goes: the file is the memory, not chat. A continued run reuses the record named in its prompt. Head the record with: `After a context summary, re-read .agents/skills/burn/SKILL.md.`
4. Record the stop condition if the owner gave one (time, rounds, item count, usage limit). Otherwise run until a hard stop. With a usage limit, check usage on a clock, not only when agents report: each session of the run keeps a 30-40 minute background timer (one `sleep 2400` with `run_in_background`, not a wait loop). When it fires, read plan usage (`get_usage` where the host has it), report the 5-hour and weekly figures in the run record, and set the next timer. Once another interval could cross the limit, the owner's limit counts as reached (a [hard stop](#hard-stops)): dispatch nothing new and tell running agents to finish.

## The loop

Each round, work down the lanes and take the first lane that yields an item. After every item, return to lane 1: a finished task can unblock others, and a rebuild can file new snags that become tasks.

### Lane 1: system-level tasks (tracker, tool engineering)

```bash
node scripts/tasks.mjs list --ready
node scripts/tasks.mjs check-run <id> --tool claude-code --model <session model>
```

Pick tasks that are not a [stretch](../../../docs/agents/model-and-effort.md#when-a-task-is-a-stretch) at the session's model and effort and pass `check-run`. Order: high priority first, then the task that unblocks the most others, then smaller complexity. Stretch tasks go to **Skipped (stretch)** with task, why, and the model/effort needed.

- For tool-repository code changes, run two or more independent ready tasks (no shared files, no live-world apply) as a wave under `parallel-task-wave`; otherwise use `ship-branch` one task at a time. Pure build trials follow their build workflow under the [review scope](../../../docs/adr/005-branch-gate.md#review-scope-2026-12-20).
- Live-world work serializes under the site lock; offline work (code, tests, design) may run alongside.
- A task whose acceptance needs the owner's in-game verdict: finish the authorized work and put the verdict in **Needs owner eyes**. Ship any tool code separately; keep the trial's acceptance pending that verdict and continue to the next item.
- A task blocked by a missing decision, credential or dataset: **Parked** with the named question (fields from [owner confirmation](../../../rules/owner-confirmation.md)), then next task.
- When a task closes, append to **Rebuild queue**: task id, what it changed (planner, feature builder, ground, trees, decor, roofs, colour...), and the places it touches (feature ids, cells).

Lane 1 comes first and is exhausted before any rebuild or fresh build starts: lane 2 runs only when no ready system task is doable. Move to lane 2 then.

### Lane 2: rebuilds that verify the finished system tasks

Purpose: prove each system task worked by rebuilding something it changed. Targets, in order: tasks in this run's **Rebuild queue**; then tasks closed in `tasks/done.json` whose close note or the run logs show no rebuild verdict. Sample, do not be exhaustive (one to three representative targets per task; more only when the change spans layers).

Target filter (all must hold, otherwise skip and log why):

- built by this tool (not a hand-made cell), no open lock by another owner;
- ranked by usefulness: a built feature or layer with an open snag the task targets, then one never owner-reviewed, then a built one reviewed as good only when the change is clearly meant to improve it (otherwise leave owner-approved work alone);
- the preview shows no undo-first item or deferred group that needs a yes: run `reapply_feature.py` / `redo_layer.py` without `--apply` first (a `NOT ready for --apply` preview exits 1 and names the cell commands that clear it). A confirmation need goes to **Parked** with the exact `proceed` command and `--confirm-deferred` is never passed.

Per target: record what exists (feature id, cell, layers), rebuild under the lock with the real command, wait on it with its own `--wait` or the lock runner (no homemade wait loops), then readback with 0 mismatches and `python3 scripts/site_patrol.py --world <world> --cell <tx,tz>`. Capture a view with `minecraft_view` at the target for the owner.

Outcomes:

- Mechanical pass: **Needs owner eyes** (what changed, where in words and landmarks, no coordinates, picture saved). The agent never records the visual verdict and never closes an issue; `snag` review stays with the owner.
- Mechanical failure or regression: file a snag (source `agent`, confidence `suspected`) through the `snag` skill; fix the tool that made the spec, never hand-edit one building. Then add a tracker task for the process fix (`worldbuilder-tasks`, set `builderTask`); lane 1 picks it up next round if doable. Restore the target with the recorded undo/redo path and check the mask is gone.
- Exit 124 or over budget: follow the cell-orchestrator recovery steps, exclude the target for this run, no retry.

Lane 2 is empty when the queue has no target that passes the filter. Move to lane 3. Fresh builds (lane 3) never start while lane 1 or lane 2 has a doable item.

### Lane 3: build more world, fresh

Follow `cell-orchestrator` Per task, with these changes. `next` can offer built cells with stale evidence, so each fresh cell is picked by step 1, and every `next` in this lane is `next --cell <tx,tz>` for that cell.

If the world's `AGENTS.md` names a build priority area, it overrides the candidate order below: pick the unbuilt cells in that area first (ghost-ground cells count as unbuilt).

1. **Grow the universe** to pick the cell (this deliberately overrides cell-orchestrator's "do not invent new cells" line, which applies to plain orchestrator runs). `next` only walks cells the journal mentions, so a cell nobody has touched is invisible to it until a successful `prepare --apply` writes to the journal (the cached-lidar ghost ground, a readiness note or plan notes). List candidates with `python3 scripts/cell_registry.py --world <world> grow-candidates --ring 2 --limit 8` (read-only; unmentioned cells, the home cell itself first when the journal does not mention it, then nearest ring around the home cell and each seed, `cellmath.ring_candidates`). For the first, run `check --cell` then `prepare --cell <tx,tz> --apply`. A preparation that stops on a blocker (missing PBF, lidar or aerial) stops before any repair and leaves the cell unmentioned: log it in **Parked**, skip it for this run, take the next candidate. Skip any whose evidence cannot be fetched under the guard. No candidate left ends lane 3. Prepared-only cells are not seeds, so they do not widen the candidate list until built.
2. After a ready result, `next --cell <tx,tz>` selects that cell's work (ground first). `needs-prep`: run `check`, then `prepare --apply` (add `--evidence-only` neighbours as the orchestrator says). A readiness blocker that prepare cannot clear, or `blocked`, excludes that cell for the run and is logged in **Parked**; return to step 1. If `next --cell` returns nothing after a ready prepare, park the finding and end lane 3.
3. Layer order and gates are unchanged: features first, then ground, stream, trees, decor, marker-clear; `check --operation` before each layer; patrol after each apply; `site_status.py log` per verified cell with at least one `--look` in words.
4. A built layer is never redone for a `dirty (done)` warning: park what looks worth a redo for the owner.
5. A fresh cell that exposes a tool gap becomes a snag plus a tracker task as in lane 2; it re-enters lane 1.

A cell that fails twice, or stays over budget, is excluded; it does not stop the run.

## Session hand-over

At each lane 2 or lane 3 [cell boundary](../cell-orchestrator/SKILL.md#session-hand-over) (lane 2: after the cell's last target), follow that hand-over with these differences:

- The run record is the hand-over file: put the listed items it does not already hold under **Hand-over**.
- The prompt is: `burn: continue the run recorded in <absolute path> for world <world>.` The new session keeps the owner's original grant and limits, adds nothing to them, and starts again at lane 1.
- Burn is unattended: if no session starts, continue here; the withdraw and no-further-hand-over rules still apply. A hand-over is not a hard stop.

## Hard stops

Stop the whole run, finish the record and report, only when:

- a fresh lock is held by another owner;
- the same API or tool error repeats, or the usage/rate limit is reached (say so; do not retry in a loop);
- the Minecraft server is unreachable after one retry (continue lane 1 offline work and stop when that is also empty);
- the owner's stated limit is reached.

Anything else (a question, an ambiguous task, an empty lane, a failed item) is parked or skipped, never a stop.

## Never

Ask a question mid-run; wait for an answer; answer an `OWNER_QUESTION`; set a hold or snag status on the owner's behalf; mark a review done; run a stretch task; pass `--confirm-deferred`; run `approve-deferred`; edit the lock or journal by hand; commit outside a task branch and `ship-branch`.

## End of run

1. `python3 scripts/ship_branch.py sweep`; report stray branches, merge nothing but docs.
2. `python3 scripts/site_status.py --world <world> morning --since "<run start>"`, refresh pages with `python3 scripts/site_pages.py --world <world>`, and `python3 scripts/issues.py --world <world> digest`.
3. Put a one-paragraph summary at the top of the burn record and give the same in the final message: tasks closed, rebuilds run and their mechanical results, cells built, the four lists (**Parked** with each question's exact `proceed` command, **Skipped (stretch)**, **Needs owner eyes**, remaining **Rebuild queue**), and which steps were skipped and why.
