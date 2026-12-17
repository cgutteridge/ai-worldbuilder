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
| #507 | `/root/task_507` | `task/507-street-frame-design`, `/Users/cjg/Projects/ai-worldbuilder/.worktrees/507-street-frame-design` | Recovered, independently approved, merged and archived. Branch/worktree removed by ship-branch; follow-ups #522–#525. |
| #465 | `/root/task_465` | `task/465-roof-preflight`, `/Users/cjg/Projects/ai-worldbuilder/.worktrees/465-roof-preflight` | Audit finished without changes. Returned to todo in `17b1187`; fresh rebuild/owner review required. Empty branch/worktree removed. |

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

Main was integrated without conflicts at branch tip
`c0aed825d49de532cb5bfe13da0256499a2ee71d`; the task patch was byte-identical
to the approved patch, with no semantic resolution to re-review. Full tip and
main suites passed. Merge: `d6be3f000b057094c570f2c67c2f72a5ead5b589`.
Log: `/tmp/nonbuilder-507-merge.log`. Tracker archive: `73dc4c0`.
The design's four scoped follow-ups were filed separately, not implemented here.

## Successor work and close

| Task | Scope | State / dependency |
| --- | --- | --- |
| #520 | Opt-in single-storey rear-extension support | Non-builder, todo; complexity l, apply stretch policy before dispatch. |
| #521 | Rear-extension evidence and representative trial | Builder, waits for #520 and owner-approved place/examples. |
| #522 | Pure building-directed street-frame picker | Non-builder, todo. |
| #523 | Aggregate request plan and bounded acquisition | Non-builder, waits for #522; reuse the existing shared guard. |
| #524 | Prepared-frame designer brief and completed-read adapter | Non-builder, waits for #522/#523; reuse existing evidence reporting. |
| #525 | SCHOOL frame interpretation against lidar | Builder, waits for #522/#523/#524 and the owner's exact trial request approval. |

This coordinator's wave ends after the original design tasks and prerequisite
audit. A successor coordinator must read these notes and current task/Git state,
acquire its own wave lock and record ownership before dispatching follow-ups.
#461's Claude claim and #519's corrected-premise owner hold remain unchanged.
#465 remains pending as described above. Existing builder tasks were untouched.

Close verification: both reviewed commits and merge commits are ancestors of
main; #503/#507 are archived and absent from the active index. Neither worker
patch edits tracker files. All wave worktrees and branches are removed, and
there was no unrelated tool-checkout work to clean. The nested world's existing
uncommitted work and Claude's claim are preserved. No push or world write.
Release this wave's lock after the final handoff commit.

## Measurement report

`/tmp/nonbuilder-wave-metrics-report.json`: four full suites started and
finished, all passed, none incomplete; 658.514 seconds summed suite execution.
Four lock acquisitions succeeded, with 138.573 seconds summed waiting.
These are observed command durations, not total wall time. All three roles
have seeds; six per-role token reports remain unknown rather than zero.

The coordinator captured the local indexed chat-family host usage once before
close, separately from the role ledger. Full report:
`/tmp/nonbuilder-host-usage-report.json`; capture receipt:
`/tmp/nonbuilder-host-usage-capture.json`. Agent aggregate: 12,979,820 tokens
(12,911,778 input including 12,521,216 cached; 68,042 output including reasoning).
Automatic approvals are separate: 926,030 tokens. The report covers the whole
chat family, including the preceding preflight turn, and is not a per-ticket
or isolated implementation total; absent telemetry remains unknown.
The agent-only estimate is 67.84164 Standard-speed credit equivalents,
**not billed cost or plan deduction**. The automatic-approval credit estimate
is unknown because its model rates are unsupported. No aggregate was charged
to multiple tasks or roles. The worker's earlier partial capture was idempotent;
its report was not added to this aggregate.

## Post-wave review of the six follow-up briefs

The owner asked whether the tasks address general problems through examples,
without changing the whole system to fit individual cases. Fresh independent
reviewers `/root/scope_standards` and `/root/scope_spec` approved the proposed
scope corrections and regression safeguards. Both reviewed the six corrected
briefs, not implementation code. Their proposed-text review artifacts are
`/tmp/nonbuilder-task-scope-corrections.md` and
`/tmp/nonbuilder-task-scope-corrections.json`.

The coordinator found and repaired its earlier filing error: #522–#525 had
multi-section titles and #522–#524 had the wrong acceptance paragraph. Each
now has its own intended scope and a one-line title. All six briefs explicitly
protect general behavior: varied cases and unchanged controls, no example-ID
branches, preserved shared defaults and existing callers, bounded opt-in
changes, and separate justified tasks for broader heuristic changes. Trials
may return unresolved/negative findings; the school does not predetermine a
two-storey conclusion. Builder flags, dependencies and statuses are unchanged.

Applied on main after the owner's editing handoff:

| Task | Tracker commit |
| --- | --- |
| #520 | `e96f740` |
| #521 | `74dd6ad` |
| #522 | `4ceecae` |
| #523 | `044327b` |
| #524 | `e43a9a4` |
| #525 | `5cb0e2b` |

Every CLI update was committed immediately with normal tracker hooks. Before
each mutation, current HEAD and task fields were checked; unrelated active
records and the completed tracker remained unchanged. No production code,
world files or external destinations changed. Implementation and its code
review remain future work; these approvals establish task-brief quality only.

The standards reviewer also raised a separate documentation-boundary concern:
#507 requested the actual SCHOOL probe output in this system plan, while
general placement rules put world dry-run history in the world repository.
That tension remains recorded for separate reconciliation. This task-scope
correction leaves those artifacts untouched.

Review ledger: `/tmp/nonbuilder-task-scope-review-20261201.jsonl`. Host capture
and report: `/tmp/nonbuilder-scope-review-host-capture.json` and
`/tmp/nonbuilder-scope-review-host-report.json`. Host totals cover the whole
chat family, including the earlier wave, rather than an isolated review total.
