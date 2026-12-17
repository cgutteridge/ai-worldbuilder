# Handoff: run the cost-audit swarm on cell 48,-47

Written 2026-11-30 for a **new thread whose job is to run the audit build**, not to plan it. The plan is
settled and owner-approved: `docs/plans/cost-audit-single-build-plan-2026-11-25.md` (sections 5 and 7).
The tracker task is **Cost audit run: logged build of cell 48,-47, run B and designer comparison**
(#490, builder task, no blockers now). Reference numbers for comparison:
`docs/plans/cost-audit-reference-run-tokens-2026-11-25.md`. What went wrong in the earlier run (cell
53,-41): `docs/archive/cell-53-41-swarm-run-review-2026-11-25.md`. Do not redo either.

## 1. What the audit is

One fresh cell (48,-47 in `southampton-build`, chosen by the owner on 2026-11-28) built end to end with
the **step log on at audit level**: cell prepare, one small house feature, one small non-house feature,
then ground, trees, decor and label. The audit is a report over the step logs; there is no separate
"run A". Two extra runs sit beside it:

- **Run B:** a second build of a throwaway cell with scripted builders (no model builds), so model cost
  separates from script cost.
- **Designer comparison:** the designer step for the same feature run once on Sonnet and once on Opus;
  diff the two specs. No extra build.

The owner wants to see every download, script and LLM step, **especially failed, redone or low-value
ones**, and whether the tokens buy value. Tokens are the peak concern.

## 2. What is already in place (all landed)

- Step log wrapper and `steplog/` folders: `docs/agents/step-log.md`.
- `llm` rows from agent sessions (`SubagentStop` and `Stop` hooks, already in `.claude/settings.json`
  and run by `scripts/step_log_hook.py`) and actor tagging of script rows: `docs/agents/step-log-hooks.md`.
- Audit level (per-turn rows, image references, no image bytes): `docs/agents/step-log-audit.md`.
- Converted scripts and the report command: `docs/agents/step-log-report.md`.
- Fixes the plan asked for before the audit: per-cell patrol (#498), dismissal scope (#492),
  sizing and malformed-input hardening (#491, #495, #499). #493, #494 and #496 are not blockers.

## 3. State found on 2026-11-30 (re-check before acting)

- Cell 48,-47: ground ghost only, no features registered (seen 2026-11-28; the world registry has
  changed since, so run `check` again).
- `worlds/southampton-build/steplog/cell/48,-47.jsonl` already has **two script rows from 2026-11-28**:
  a read-only `status` and a failed `cell_marker.py --raise` (exit 2). They are noise from tool testing.
  Keep them (append-only) and label them in the report as pre-audit.
- Log level is **brief** (no `config/step-log.json`). It must be set to audit **before** the build.
- The world repo `worlds/southampton-build` has many uncommitted changes from other work (registry,
  site builds, RUN-LOG, issues). **Commit only** `steplog/` and `config/step-log.json`; never sweep the rest.
- Open claims to leave alone: #461 (live Portswood Road rebuild, claimed by Claude at the primary
  checkout), #481, #505 and #511 (a separate worktree trial). Task #461 uses the live world, so check
  `site/LOCK.json` and `site_recover.py status` first; an unknown lock holder means stop and tell the owner.
- `scripts/which_world.py` reported the Minecraft MCP server unavailable on port 8765 when I tried.
  The owner must have the save open before any live step.

## 4. Gates before the first build step

1. **Dispatch gate** (`docs/agents/model-and-effort.md#task-model-requirement`). #490 is a builder task.
   `node scripts/tasks.mjs check-run 490 --tool claude-code --model <model>` refuses an unnamed model:
   it needs a Claude Sonnet or Opus model. Use the real build-role models, because the audit must test
   what real builds use. Current defaults (`build_roles.py show`): designer `claude-opus-5-5-low`, builder
   `claude-sonnet-5-5-medium`. Then `node scripts/tasks.mjs status 490 doing --app claude --working-in <path>`
   on main, commit at once.
2. **Attended start**, up to a day. The owner is present at launch.
3. Set the level and confirm it, then commit:

   ```bash
   python3 scripts/step_log.py --world southampton-build level audit
   python3 scripts/step_log.py --world southampton-build level
   ```

4. **Check the hooks work before trusting them.** The `SubagentStop` path is the part that was least
   proven. After the first subagent ends, confirm new `llm` rows and a sibling `*.llm.jsonl` detail file
   exist. If not, stop and fix before spending more tokens. The orchestrator's own prompts stay unscoped
   unless the hook runs with `--world southampton-build --cell 48,-47` (see `step-log-hooks.md`); decide
   with the owner whether to add that to `.claude/settings.local.json` for this run.
5. Do not read the harness "subagent tokens" total as cost; the transcript rows are the figure.

## 5. The build, in order

Follow `.agents/skills/cell-orchestrator/SKILL.md`, `rules/build-workflow.md` and `rules/build-roles.md`.
Stop point: **the whole cell**, plus the two special runs below.

1. `cell_registry.py --world southampton-build check --cell 48,-47`, then `prepare --cell 48,-47`
   (read-only dry run), then an owner-approved `prepare --apply`. Any download needs the source, filename
   and size stated and the owner's yes (`docs/agents/world-and-live-commands.md`).
2. **Pick the two features with the owner:** one small house (the small houses along Burgess Road are
   candidates) and one small non-house feature (the Highfield campus has several buildings, one under
   construction; the map evidence also lists small items such as a seating area). Neither should be large.
   Record the pick and why in the report.
3. Raise the marker, then designer (evidence table, spec, dry run) and builder (readiness check, apply,
   readback 0, per-cell patrol after each apply) per the workflow. Then ground, trees, decor and label.
4. Do not hand-patch specs when something looks wrong; the project rule is to fix the tool that made it
   and respin (memory: snags get process fixes). Redo or purge go through their skills so the log rolls
   correctly.

## 6. The two special runs

- **Designer comparison.** Run the designer step for the chosen feature once on Sonnet and once on
  Opus, from the same evidence. Compare the two specs field by field and time and token them. Only the
  designer is compared; no extra build and no Haiku builder yet.
- **Run B.** Needs a throwaway cell or a copy of the world, and a scripted builder. This has no existing
  tool and no chosen cell. **Ask the owner** before building anything: which cell, and whether to build
  a scripted builder first or defer run B. It may be better filed as its own task (builder task flag
  applies) if it needs new code.

## 7. After the build

1. Commit the logs: `steplog/` and `config/step-log.json` in the world repo, only those paths.
2. Report: `python3 scripts/step_log_report.py --world southampton-build --format markdown` and the
   JSON form. Save the read-out under `docs/plans/` with a date, and say which commands are **not
   covered** (unconverted scripts are not zero cost).
3. Add a short owner-facing list: failed, redone and no-value steps first, then top ten by tokens,
   active time and disk, then the stall figure (machine clock minus active clock). A step is "no value"
   if the same inputs would give the same output or no later step read it.
4. Owner views the built result **only** for steps the logs flag as cheaper or removable, and gives the
   quality verdict. No quality scoring without that view.
5. Close #490 with delivery evidence, and open the second grilling round on what to change.

## 8. Rules that apply (memory and project)

- Name each issue or task by its title first; say where in words and landmarks, never block coordinates.
- Note the player's position before moving the player.
- Lidar is height truth; the roof follows lidar only as a guide.
- No homemade wait loops; retry the real command or use `--wait`.
- Generic, UK-wide first: any tool fix keys by land-use class, not Southampton only.
- The `done` skill, then `python3 scripts/ship_branch.py sweep`, closes the thread.

## 9. Open questions for the owner

1. Run B: which throwaway cell, and is a scripted builder worth building now?
2. Should the orchestrator's own turns be scoped to cell 48,-47 with a local hook setting?
3. Which two features (proposed at prepare time).
