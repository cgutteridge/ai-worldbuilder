# Confirmation inventory (#545)

Source audit: `input()` calls, `--confirm-*` arguments, refusal/clearing messages
requiring an owner, and ask/stop instructions in `rules/`, `.agents/skills/` and
`docs/agents/`. Historical plans/bake-offs and recorded decisions are not new
approval gates. Protocol: [owner confirmation](../../rules/owner-confirmation.md).

| Check and source | Classification and handling |
| --- | --- |
| Deferred groups: `lib/journal/deferred_confirmation.py`, `cell_readiness.py` | Plain go/no-go. Emit `apply-deferred-groups`, list every group/cell and continuation command; no stdin on any host. |
| Feature reapply: `lib/builds/feature_reapply.py`, `--confirm-deferred` | Plain go/no-go. Check all required cells and ask before undo; pass the owner's yes to this feature's apply only. |
| Layer redo: `lib/layers/layer_redo.py`, `--confirm-deferred` | Plain go/no-go. Ask in preflight before hover/undos; consent travels separately to each selected layer's apply. |
| Branch sweep: `scripts/ship_branch.py` | Plain choice. Emit `merge-docs-only-branches` or `unmerged-code-branches`; an unanswered sweep reports only. Code still requires review; the supplied docs continuation keeps merges local. |
| Readiness `clear_with`/refusals: `lib/journal/cell_readiness.py`, `readiness_evidence.py`, registry `next` and `prepare` | Plain choices (plan/dismiss candidates, resolve a coverage warning, wait/rebuild stale ground) become named questions with the reported clearing command. Missing data, holds and recovery retain their safety checks; ask the responsible owner and include the blocker and cell. Deterministic repair commands already authorized need no new question. |
| Fresh locks / uncertain recovery: `lib/site/site_recover.py`, `rules/slow-commands.md`, cell orchestrator preflight | Safety gate retained. Ask the owner/orchestrator for the next action; a relay does not clear/steal a fresh lock. Except for the case next, it does not authorize an uncertain recovery. Closing a begun entry that wrote nothing and has no backup is a named question (`close-nothing-landed-entry`; `--confirm-nothing-landed` records the yes). |
| Damaged/interrupted closure: `scripts/tasks.mjs` | Safety gate retained. Ask owner/orchestrator with the recovery error and file paths; preserve both trackers and the recovery record while waiting. |
| Source home/choice: `add-data-source`, `evaluate-data-source` skills | Plain choice. Ask local vs system or which source; relay the actual answer; licence limits still apply, no download consent is asked. |
| Run scope, ambiguous task, redo of stale ground and risk: `cell-orchestrator` | Plain choice. Ask owner/orchestrator; retain stop point, ordering and lock gates. No builder selects unattended mode. |
| Target/complaint ambiguity: `refine`, `purge`, `redo` | Plain text can clarify a target. Where the instruction requires the owner's position/view, naming or identifying the place, the owner must provide it. Purge still needs a yes to its counted scope before deletion. |
| Diagnosis/issue edits and tracker tasks: `sherlock` | No approval (owner decision 2026-12-18): applied and reported. `wontfix` is included; only the owner's verdict confirms a fix. |
| Task-to-element matches, wait/build and handoff choice: `sherlock` | Plain choices. Ask owner/orchestrator one at a time as the skill requires. |
| Model/effort/cost: `docs/agents/model-and-effort.md`, `ship-branch`, `rules/build-roles.md` | Plain permission question through owner/orchestrator; preserve model-family/access/budget checks and the existing high-cost approval. No relay invents access/budget evidence. |
| Bbox, CRS, Y offset and missing backend: `new-world-build` | Plain numeric/technical choices can be relayed after the owner answers; preserve all bounds and pre-apply confirmation. Home/place name, exact home point and terrain look remain owner-only. |
| Issue/snags intake and fix review: `snag`, `refine`, `sherlock`, `rules/building-review.md` | Owner-only wherever pictures, the in-world result or snag matching must be judged. Agents can still file suspected snags. A builder/orchestrator cannot supply the owner's verdict. |
| Entrances/levels, screenshot and whole-place reviews: `rules/building-review.md`, `rules/process.md`, `rules/craftsmanship.md` | Owner-only visual judgement retained, alongside the agent's numerical/evidence checks. |
| Download/local data/street-level licence and opt-ins: imagery plan-and-log rule, providers, `rules/feature-builds.md`, `rules/feature-signs.md`, `row_read.py`, `typology_spec.py`, source/new-world skills | Downloads need no owner permission (owner decision 2026-12-18): there is no authorization flag or size threshold, and every request still prints and logs source, host, size. Licence and retention limits still apply (look-only sources stay look-only). |
| Logout/reset/purge and data retirement: `--confirm-logged-out` (`dryrun_reset.py`, `lib/blocks/logout_gate.py`), `purge`, `rules/cleanup.md` | Existing deletion and logout gates retained. Scope consent and actual logout/lock/session checks still apply. `--force` remains only the existing logout-confirmation alias. |
| External publication/destinations: global instructions and ship/publish workflows | Existing explicit destination/action authorization retained. A merge question or relay cannot choose a remote destination. |

`input()` previously existed only in deferred apply and branch sweep. Both now
report questions even on a TTY. Existing `--confirm-logged-out` semantics are
unchanged; `--confirm-deferred` is an explicit consent path, not an automatic yes.
