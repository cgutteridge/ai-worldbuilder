# Handoff: task #554, aerial hedges need green hue and lidar height

## Codex continuation checkpoint (2026-12-05)

**Current status: code merged locally; audit and final previews complete; owner approved live cleanup, waiting for the other session’s world lock.** This checkpoint supersedes the original remaining-work list below. Task #554 remains `doing`; do not close it until the remaining world acceptance work is resolved.

- Merged SHA: `8e880e78b55f18c6c77e6fc36d03cd3f1bd1a5de` on local `main`. No push performed. The task branch and worktree were removed by `ship_branch.py` after successful checks. The Codex claim now points to `/Users/cjg/Projects/ai-worldbuilder`, chat `01a24621-8570-7210-997f-0dfe2b2b7262`.
- Final reviewed SHA: `08499f656a5ff65bd4e3db53ad4bc53d7ba7d9dc`, independent fresh reviewer verdict **APPROVE**. Initial review of `47a5dfa7a1af93c57d5f5c4865a8b8972ea80bce` found one blocker: raised columns occupied by mapped/garden barriers could validate flat surviving hedge columns. Round 1 fixed this by rechecking relief after overlap removal. A synthetic integration regression failed before the fix and passed afterward for both overlap sources; raised-survivor controls still pass.
- Checks: initial full suite passed; direct synthetic tests now cover `raised_columns` height, terrain, kind and unavailable-data behavior; focused modules passed; both implementation commit hooks passed their full suites; ship-branch ran full suites on the final tip and merged main, both passed. Logs: `/tmp/t554-full-suite.log`, `/tmp/t554-focused.log`, `/tmp/t554-commit.log`, `/tmp/t554-fix-before.log`, `/tmp/t554-fix-focused.log`, `/tmp/t554-fix-commit.log`, `/tmp/t554-merge.log`.
- Local ownership inventory: only the task worktree existed during this continuation; it is now removed. Unrelated tracker commit `08a4de8` adding #555 was preserved. No code strays were merged outside #554.
- At final inventory, another world session owned lock `portswood-undo` for `undo w160637245` in cell 50,-36. Its undo landed as journal entries 3043/3044 with zero mismatches; the lock was still present. The resulting dirty journal, new blob and site-apply log belong to that other session: preserve them, do not commit or clean them here, and do not clear its lock. This does not invalidate the completed code/audit scope; refresh cleanup readiness after owner consent and lock release.

### Audit and preview evidence

World artifacts are committed in Southampton at `e1a357479e5906d6c36790f9aabd40b3ba976cd2` and `4e97696b2d01db2b98a2b793b4816a2cb192e654`.

- Start with `worlds/southampton-build/verification/task-554/README.md`; `hedge-audit.md` gives the requested per-cell counts and `hedge-audit.json` lists every item and sampled column.
- All three existing registries were inspected. Sheffield and bakeoff have no recorded decor hedge items. Southampton has 1,997 historical items, 1,971 flagged; 242 items belong to landed non-undone builds and 240 are flagged (214 aerial, 18 vector-map, 8 inference). A flag means at least one sampled column lies outside hue 60–170 or has zero DSM–DTM relief. These are review candidates, not confirmed errors; mixed items and independent vector-map evidence are retained. Evidence is the current local cache, not a reconstruction of historical imagery. No downloads occurred and no live drift audit was performed.
- Final deterministic previews used the corrected code and exited 0 with no clashes. Every column of the three false shopfront strips and the two suspect garden perimeters is absent. Both known real hedge strips retain all eleven columns. Additional old aerial strips also fail the new gates; inspect the complete reports because a redo replaces the whole decor pass, including furniture and outbuildings.
- Both guarded redo preflights passed. Both readiness checks had no blockers or deferred groups. Reports and original-item retention checks are under `verification/task-554/`. Final command logs: `/tmp/t554-shop-west-preview-final.log`, `/tmp/t554-shop-east-preview-final.log`.
- This continuation changed no live blocks, did not undo/rebuild decor, and did not move the player. Audit flags do not authorize changes elsewhere.

### Only remaining work

1. Owner explicitly approved **cleanup-portswood-shop-row** in chat: “yeah, but use claude cli for any steps that need artistic interpretations”. Approval is recorded in `worlds/southampton-build/verification/task-554/cleanup-owner-question.json` with state `approved`; do not ask again for this unchanged scope. Pure scripted decor redo needs no artistic interpretation; use Claude CLI if evidence/design decisions arise. Both fresh redo preflights passed after approval, and the configured player is online. The other session still owns a fresh `portswood-undo` lock and is undoing nearby features; preserve it and wait for release.
2. After the other session releases its lock, record current player position before either wrapper moves the player, recheck the gates and execute the recorded commands **sequentially**, stopping on failure:

   ```sh
   python3 scripts/redo_layer.py --world southampton-build --cell 51,-37 --layers decor --owner codex-554-01a24621-west --apply
   python3 scripts/redo_layer.py --world southampton-build --cell 52,-37 --layers decor --owner codex-554-01a24621-east --apply
   ```

   The wrapper owns its lock and readiness/undo guards. No `--confirm-deferred` is currently needed; a new deferred-group refusal requires a real owner answer. Do not manually erase hedges or patch individual building specs. Inspect recovery/readback on any failure.
3. Ask the owner to inspect the three shopfronts after both reruns. Visual judgement is owner-only; record the verdict. Commit resulting world evidence locally.
4. Once remaining acceptance work is resolved, close #554 on main citing `8e880e78b55f18c6c77e6fc36d03cd3f1bd1a5de`, commit the tracker change immediately, and archive this handoff when no active task still cites it. Do not push without destination authorization. Other flagged cells remain report-only unless separately authorized.

### Review actors and usage snapshot

Root coordinator: chat `01a24621-8570-7210-997f-0dfe2b2b7262`; first reviewer `/root/review_554` (CHANGES); blocker fixer `/root/fix_554_overlap` (round 1); final reviewer `/root/review_554_r2` (APPROVE). Reviews were independent/read-only with fresh context. No model or effort escalation was requested.

Local host usage snapshot before the final bookkeeping: agents input 9,829,847 tokens (cached 9,551,872, uncached 277,975), output 40,416. Automatic approval input 466,338, output 1,935, reported separately. Input includes cached input; output includes reasoning. This is a partial whole-chat/family snapshot, not a per-task allocation or billed cost. Final completion capture can add later responses. Local report: `/tmp/t554-usage-report.json`; private ledger: `~/.codex/usage/host-usage.sqlite`. Coverage: local indexed family with available rollouts; absent telemetry stays unknown.

## Original handoff (historical; continuation checkpoint above takes precedence)

Status when handed off (2026-12-05): code and tests written, not committed; full suite not yet run; ship-branch gate, world cleanup and tracker close not started.

## Problem

Southampton cells 51,-37 and 52,-37 got hedges in front of three shops that have none: International Foods (way 122706797), Xionqi Hotpot (way 122706803) and Trago Lounge (way 149855647). The owner confirmed all are false positives.

Evidence from the decor-pass journal builds (`worlds/southampton-build/registry/journal.jsonl`, lines 3030 and 3032, 2026-12-04 21:36Z and 21:41Z):

| Venue | Item | Columns | Aerial hue | Lidar |
|---|---|---|---|---|
| International Foods | `hedge-border-10-6561--4634` | 9 | 216-222 (blue) | ground, no raise |
| Hotpot | `hedge-border-22-6608--4685` | 5 | 207-212 | ground / roof |
| Trago | `hedge-border-26-6631--4699` | 9 | 214-220 | ground / roof |

Also suspect (same cause, mostly non-green hues): `garden-4318-perimeter` (property 168, 10 columns) and `garden-4322-perimeter` (property 190-192, 13 columns). Every item has source `aerial`, confidence `medium`, empty `evidence_ids`.

## Root cause

`ground_sources.aerial_class` returns `'shade'` for any colour with luminance under 0.50 and saturation of at least 0.22, with no hue test. Blue-grey building shadow on pavement qualifies. Three paths used `'shade'` alone as hedge evidence:

- `decor_plan.aerial_building_border_hedges`: every `'shade'` pixel beside a footprint. Only the lidar tree-canopy mask was excluded.
- `garden_sources.hedge_share`: a boundary becomes a hedge at 60% `'shade'` columns.
- `decor_plan.aerial_free_hedges`: already had an optional lidar gate; the hue gap still applied.

Real hedges in the same cells have hue 117-147 (`hedge-border-11`, `hedge-border-15` in 52,-37) and must stay.

## Done (uncommitted, in the worktree)

Worktree: `/Users/cjg/Projects/ai-worldbuilder-t554`, branch `task/554-hedge-hue-lidar`, cut from `main` after the tracker commits for #554.

- `lib/sources/ground_sources.py`: `HEDGE_HUE = (60, 170)` and `is_hedge_green(rgb)` (`aerial_class == 'shade'` and hue in band). `aerial_class` itself is unchanged (other uses keep it).
- `lib/layers/decor_plan.py`: border hedges use `is_hedge_green`; new `lidar_hm` keyword, and a strip without 1-3 blocks of lidar relief (`_raised_fraction < MIN_RAISED_SHARE`) is listed unresolved with a lidar reason, never built. Free hedges use `is_hedge_green`. The plan function passes `lidar_hm` to the border call.
- `lib/sources/garden_sources.py`: new `raised_columns(cell, maps=None)` (returns `None` when lidar is unavailable); `hedge_share(..., raised=None)` counts only green columns, and with `raised` given only those with relief. The garden plan function computes `raised` once per cell.
- Tests: `lib/sources/test_garden_sources.py` (blue shadow scores 0; green without relief scores 0; `test_mixed_ground_without_canopy_unchanged` now uses green RGB) and `lib/layers/test_decor_plan.py` (shadow ring makes no item; green on flat lidar is unresolved, raised stays resolved).
- Both files pass: `python3 scripts/run_tests.py --only test_garden_sources` and `--only test_decor_plan`.

## Left to do

1. **Full suite** in the worktree: `python3 scripts/run_tests.py` (the run was interrupted). Fix any test that mocked `aerial_class` to `'shade'` with a non-green RGB; set the RGB to green rather than loosening the gate.
2. **Ship-branch gate** (ADR 005, `.agents/skills/ship-branch/SKILL.md`): commit on `task/554-hedge-hue-lidar`, independent review, fix blockers (cap 3), then `python3 scripts/ship_branch.py merge task/554-hedge-hue-lidar`. Never edit `tasks/` from the branch.
3. **Re-claim the task for Codex** from `main` (the claim currently says `--app claude --working-in /Users/cjg/Projects/ai-worldbuilder-t554`): `node scripts/tasks.mjs status 554 todo --reason "handoff to codex"`, then `status 554 doing --app codex --working-in <path>`, committing each change on `main`. Close with the full merged SHA after the merge.
4. **Sweep, report only:** list every hedge barrier item in all decor-pass journal builds (all worlds' registries that exist) whose aerial hue is outside 60-170 or whose lidar raise is 0. Report counts per cell to the owner; do not rebuild them without a go-ahead.
5. **Southampton cleanup (world work, owner confirmation first, see `rules/owner-confirmation.md`):** undo the decor builds for cells 51,-37 and 52,-37, then re-run decor with the merged fix. Note the player position before any move (see memory note on player position). Check the new dry-run report first: the three `hedge-border` items above and the `garden-4318` / `garden-4322` perimeters should be gone or unresolved, while `hedge-border-11` / `-15` remain. Not yet looked up: the exact undo and re-run commands for the decor pass (see `docs/agents/layout.md` and the `refine` / `redo` skills).
6. Ask the owner to look at the shop row (International Foods, Hotpot, Trago) after the re-run; visual judgement is owner-only. Record the verdict in-session.

## Risks to check

- The lidar gate may drop real hedges where the DSM/DTM relief is under 1 block or the column is labelled roof/structure beside a building. If the sweep shows real green hedges becoming unresolved, relax the border gate (for example accept kind `ROOF` neighbours) rather than removing the hue test.
- `garden_sources.raised_columns` lazily imports `HEDGE_RAISE` from `decor_plan`; keep it lazy to avoid a cycle.
- The registered aerial path (`_registered_class`) deliberately calls blue-violet `'shade'` (leaning roof or shadow); the hue band is what keeps it out of hedges.

## Rules that apply

Fix the tool that made the spec; never hand-edit one building's spec unless the owner asks. No coordinates in messages to the owner (landmarks in words). Claude Voice rules apply to commit messages and docs: no first-person pronouns.
