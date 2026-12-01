# Non-builder task wave, 2026-12-01

Owner/coordinator: Codex chat `01a230ed-28aa-7292-b3c2-89db58f9cdd6`.
Wave lock: `nonbuilder-20261201`, held by that chat. One wave only.
The owner approved stretch work using the default model at medium effort.
Reviewer selection: Codex host default model, normal effort, fresh read-only
context per implementation; concrete model ID unavailable (unknown).
No remote write is authorized; merges use `--no-push`.

## Dispatch

| Task | Worker | Branch / worktree | Scope and state |
| --- | --- | --- | --- |
| #503 | `/root/task_503` | `task/503-house-shape-design`, `/Users/cjg/Projects/ai-worldbuilder/.worktrees/503-house-shape-design` | Merged and archived; branch/worktree removed by ship-branch. Accepted rear-extension-first design; follow-ups #520/#521. |
| #507 | `/root/task_507` | `task/507-street-frame-design`, `/Users/cjg/Projects/ai-worldbuilder/.worktrees/507-street-frame-design` | Draft recovered by coordinator after worker credit failure. Committed and independently approved; local merge next. No network or new image interpretation. |
| #465 | `/root/task_465` | `task/465-roof-preflight`, `/Users/cjg/Projects/ai-worldbuilder/.worktrees/465-roof-preflight` | Audit finished without changes. Returned to todo in `17b1187`; fresh rebuild/owner review required before a fix. |

All three current tickets have `builderTask: false`; their Codex dispatch gates
passed. Claims were committed separately on main. Workers never edit trackers,
merge or push. No live-world writes are part of this wave.

## Preserved holds and other ownership

- #461 remains claimed by Claude in the primary checkout; chat identity unknown.
  This wave does not take over the live parade review.
- #519 remains todo: its corrected premise requires the owner to see a clearly
  under-glazed shop before reopening the fix.
- #384, #385, #432 and #490 are builder tasks and outside the requested scope.
- Primary checkout was clean at launch; no pre-existing worktrees or unmerged
  branches. The nested world checkout contains unrelated uncommitted work,
  already recorded in #461, which this wave will preserve.

## Checks and measurements

Starting main: `4e6122e`. Open save identified as `southampton-build` /
`SouthamptonAI`. Sweep found no strays. Git hooks already configured.
Ledger: `/tmp/worldbuilder-nonbuilder-20261201.jsonl`, supplied explicitly to
participating commands. Unknown actor usage stays null. Host family usage will
be captured once at close; it includes this chat's preceding preflight turn,
so it is not an isolated implementation-only total.

At landing, record exact worker/reviewed/merged SHAs, verdicts, checks and
remaining actions here. Archive only after local merge. Reconcile tracker
changes against current main before every mutation.

## Roof prerequisite audit

West's latest journal build is begin 1725 / finish 1726, builder `25e206d`,
2026-11-22 00:39:30Z. Kiddle's is begin 1718 / finish 1719, builder `528dcbd`,
2026-11-22 00:11:54Z. Both readbacks had zero mismatches. These predate #462's
default slope filtering. #472's explicit fit mode is not selected by either
current spec; surface fit also remains opt-in. Existing owner verdicts still
leave I-019 S-024/S-068/S-069 unresolved, S-118 unreviewed, and I-048 S-088
unresolved. They cannot establish the next rebuild's appearance. The #460
counting script was never committed, so its old counts are not a current check.
No live rebuild, new visual judgement, code or world changes were made.

## House-shape design landed

Owner accepted the recommended rear-extension-first scope, conservative
omission/reporting and unchanged legacy specs; other shapes are deferred.
Worker tip and reviewed SHA: `ea7a47ebbe62ecda3fcdea09e972d477fa2c15df`.
Fresh reviewer `/root/review_503`: APPROVE. Link checks, whitespace, normal
docs hooks and ship-branch main suite passed. Tip suite skipped by the
documented docs-only policy. Merge: `90fedcae4ea64a0b7aab8a115e626d0ce8c4b93d`.
Log: `/tmp/nonbuilder-503-merge.log`. Tracker archive: `fdc3bf1`.
Follow-ups: #520 opt-in rear-extension code (non-builder), #521 dependent
evidence/build trial (builder). Their implementation is a separate task scope;
the design ticket explicitly files follow-ups rather than building them.

## Street-photo recovery and review

Worker `/root/task_507` stopped with a workspace-credit error after writing
the plan and offline probe. Coordinator preserved and completed its patch.
Commit/reviewed SHA: `6cbc0beac782dcb37de9011882ae464f098e3de0`.
Fresh reviewer `/root/review_507`: APPROVE. Three links, whitespace and full
normal commit hooks passed (`/tmp/task507-commit.log`). The provider audit keeps
only four mandatory quoted endpoint URLs as legitimate baseline entries.
No source listing, image download, new imagery interpretation or world write.
The worker's usage remains unknown in the role ledger, preserving its seed.
