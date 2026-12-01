# Next non-builder swarm

Handoff prepared 2026-12-01 for a fresh coordinator. Implement the four
non-builder follow-ups below, following dependencies. This handoff does not
start workers, claim tickets or transfer another owner's work.

## Starting state

Primary checkout: `/Users/cjg/Projects/ai-worldbuilder`, branch `main`.
Inspection baseline: `fe48204`. The tool checkout was clean, with no other
worktrees, unmerged branches or wave lock; main was 93 commits ahead of its
upstream. Nothing was pushed. Recheck current Git and tracker state before
dispatch; this is a checkpoint, not a snapshot to restore.

Predecessor coordinator: Codex chat `01a230ed-28aa-7292-b3c2-89db58f9cdd6`.
Its wave is closed and lock released. The fresh coordinator owns the next
wave only after acquiring its own lock and recording its identity/claims.

## Work and order

| Task | Deliverable | Dispatch order |
| --- | --- | --- |
| #520 | Opt-in single-storey rear-extension partition support | Independent of the photo chain; complexity l and stretch gate applies. |
| #522 | Pure building-directed street-frame picker with synthetic fixtures | Ready; can run alongside eligible #520. |
| #523 | Aggregate frame request planning and bounded acquisition | After #522 is merged and archived. |
| #524 | Prepared frames in designer briefs and completed-read provenance | After #522 and #523 are merged and archived. |

All four currently have `builderTask: false` and status todo. Read their full
current notes through the worldbuilder-tasks skill before every dispatch or
retry; those notes are the source of truth for acceptance and dependencies.
Continue through #523 and #524 as they unblock. Do not expand this wave into
the builder trials or unrelated backlog items.

Owner accepted rear extensions first, conservative omission/reporting and
unchanged existing specs; other house shapes remain deferred. This is scope
approval, not blanket approval for model/effort changes. The earlier explicit
stretch approval named #465/#503/#507. A separate stretch dispatch go-ahead
for new #520 has not been established; obtain it under the current model
policy, while progressing eligible independent work. Assess first-pass work
in #523/#524 against that policy too; small complexity alone is not an exemption.
Do not increase model or effort silently.

## Reviewed safeguards

Two fresh independent reviewers approved the corrected briefs and safeguards
(`/root/scope_standards`, `/root/scope_spec`). The corrections are committed:
#520 `e96f740`, #521 `74dd6ad`, #522 `4ceecae`, #523 `044327b`,
#524 `e43a9a4`, #525 `5cb0e2b`. These are task-design approvals;
implementation still requires its own tests and independent code review.

- Implement general behavior from explicit inputs. Example IDs, coordinates,
  names and school measurements must not become production branches/constants.
- Exercise contrasting synthetic cases, uncertain/refused cases and unchanged
  controls. Tool tests must not read an active world's evidence or builds.
- Preserve legacy house plans, fascia selections/frame budgets, existing
  provider resolution, download authorization, designer calls and defaults
  outside the explicit new workflow.
- Reuse the existing imagery guard and evidence reporting. Missing photos
  remain informational; attached/downloaded frames are not completed reads.
- Any broader roof, storey, palette, frontage or other heuristic/default change
  needs a separate justified task. Do not retune the system to pass one example.
- Implement and test these code tickets with fixtures/fake providers. No place
  imagery interpretation, representative build or live-world apply is included.

Read the accepted [house design](house-mass-shapes.md) and
[street-frame design](street-level-frames-for-designers.md). The latter's
SCHOOL geometry transcript is an example, not a fixture or universal rule.
Its separate documentation-placement concern is recorded in the
[predecessor handoff](non-builder-wave-2026-12-01.md); do not make that relocation
part of these implementation tickets.

## Preserve holds and ownership

- #461 is doing, owned by Claude in the primary checkout; owning chat unknown.
  Do not take over its parade rebuild or owner review.
- #465 waits for a fresh West/Kiddle rebuild and owner review establishing that
  a defect remains. Its latest recorded builds predate later roof fixes.
- #519's premise was corrected; it waits for an owner-observed under-glazed
  frontage. Do not revive its abandoned global alignment-threshold changes.
- #521 and #525 are builder trials and excluded, even after code dependencies
  land. #384/#385/#432/#490 are also builder tasks and excluded.
- Preserve the nested world's unrelated uncommitted work. No remote push,
  imagery acquisition or live-world write is authorized by this handoff.

## Execution and close

Use the parallel-task-wave and worldbuilder-tasks skills with current
`AGENTS.md`, `docs/agents/parallel-task-wave.md` and model policy. Acquire a
unique wave lock before workers; record the new coordinator, worker IDs,
task branches and absolute worktrees here as a launch checkpoint. Use isolated
`task/<id>-...` branches. Workers implement/test/commit their ticket only;
they never edit the tracker, merge, review themselves or push.

Use the actual runner's `check-run` gate. Only the coordinator mutates tracker
state on main through the project CLI, committing each mutation immediately.
Reconcile against current HEAD/records; never restore an earlier whole tracker.

Select the reviewer host/default model/normal effort once. Each implementation
gets a fresh read-only reviewer and the fixed ship-branch checklist. Record
reviewed SHA/verdict and run all required hooks, tip/main checks and blocker
fix/re-review gates. Use `ship_branch.py merge ... --no-push`; archive only
after the local merge. Full suites queue through the shared bounded flock.

Choose a new run ledger and pass `AI_WORLDBUILDER_RUN_METRICS_FILE` to every
participating command/session. Seed roles; unknown usage stays null. The old
chat's usage covers earlier work and must not be counted as this fresh wave.
Capture host usage once before close and report actual checks/coverage.

At close, record exact worker/review/merge SHAs, checks and remaining actions;
verify claimed completions are archived and on main, clean this wave's merged
branches/worktrees, preserve other ownership, and release this wave's lock.

## Active wave launch checkpoint (2026-12-01)

Coordinator: Codex chat `01a231dc-6e54-7833-b128-66a1331c0c16`; wave
`non-builder-2026-12-01-01a231dc`, lock held by that chat. Ownership starts
after the predecessor's closed wave. Rechecked baseline `c341282`; another
owner committed the initially observed unrelated tracker edits there. No
unmerged branches or leftover worktrees were present before this launch.

Reviewer selection: Codex `gpt-6.1-sol`, explicitly medium effort, fresh
read-only agent per implementation. Initial concrete model ID was unknown;
telemetry identified coordinator/#522 worker as inherited `gpt-6.1-sol/high`
(no settings were raised). The initial `gpt-6.2` check-run label was corrected
with an actual `gpt-6.1-sol` gate before merge. #522 reviewer telemetry confirms
medium effort. Owner explicitly approved #520/#523/#524 at the current model
and medium effort; all subsequent workers are explicitly dispatched that way.
Ledger: `/tmp/non-builder-swarm-01a231dc.jsonl`; this fresh
chat and its nested worker/reviewer family define the measurement boundary.
Unknown role usage remains null; host aggregate is recorded once at close.

| Task | Owner/worker | Branch | Absolute worktree | State |
| --- | --- | --- | --- | --- |
| #522 | This chat; `/root/worker522` | `task/522-street-frame-picker` | `/Users/cjg/Projects/ai-worldbuilder/.worktrees/522-street-frame-picker` (removed) | Landed and archived; details below |
| #520 | This chat; `/root/worker520` | `task/520-rear-extension` | `/Users/cjg/Projects/ai-worldbuilder/.worktrees/520-rear-extension` (removed) | Landed and archived; details below |
| #523 | This chat; `/root/worker523` | `task/523-street-frame-acquisition` | `/Users/cjg/Projects/ai-worldbuilder/.worktrees/523-street-frame-acquisition` (removed) | Landed and archived; details below |
| #524 | This chat; `/root/worker524` | `task/524-designer-street-frames` | `/Users/cjg/Projects/ai-worldbuilder/.worktrees/524-designer-street-frames` | Approved stretch; gate eligible; claim `988038d`; implementing |

Implementation checkpoint: #520 worker returned
`69f726f2289f3d45bf86a0c3d76a974d8cfcf6e3`; fresh reviewer `/root/review520`
returned CHANGES: the DSM adapter compared raw AOD heights with Minecraft Y,
and default integer sampling erased missing pixels. Fix round 1 (cap 3) is
assigned to the same medium-effort worker: offset-aware float sampling and
provider-boundary fixtures for nonzero offsets/missing pixels, then re-review
against the original SHA and affected behavior. 72 focused synthetic tests,
standalone full suite and full
commit hook passed. Logs `/tmp/520-focused-final4.log`,
`/tmp/520-full-suite-escalated.log`, `/tmp/520-commit-hook.log`.

#523 worker returned `b50f8c8d5ff265a6a61046fe7f80ce0d2fd5f7dc`;
reviewer `/root/review523` returned CHANGES: distinct URLs could collide on a
rounded frame ID, undercounting requests and misattributing cached bytes.
Fix round 1 (cap 3) is assigned to the same medium-effort worker. Require
source/URL request identity and collision coverage for counts, bytes, kept
metadata and cache reuse; re-review against that SHA plus affected behavior.
The original implementation passed focused, standalone full and full hook
checks (`/tmp/task523-{focused-final-pass,picker,full-second,commit}.log`),
which did not catch this collision. The blocker was fixed and landed below.

### #523 landing and #524 launch

#523 fix `271f924568ed14e7b1264a8c3428a738e06df61e` was independently
APPROVEd by `/root/review523` against original `b50f8c8` plus affected behavior.
Source/URL identity now distinguishes rounded-ID collisions and safely shares
identical requests. Fixer synced main in `8ff9804`; no semantic conflict.
Focused regression, full required hook and ship tip/main passed. Local merge
`d34e1601db0c786d6a907082a1d0e2df446c6692`; archive `3244be4`.
Logs `/tmp/task523-fix1-{regression-before,focused,commit,main-merge}.log`,
`/tmp/swarm523-{fix1-tip,merge}.log`. Branch/worktree removed; no push.

#524 dependencies are archived and actual Codex gate passed; owner medium
stretch approval covers this launch. API preparation/execution records are
documented in `docs/imagery-downloads.md`; the worker must keep completed reads
separate from availability/attachment and use the existing #496 renderer.

#520 fix `f7da1ea3f4ee16e739a2d55f629050c89401be11` was independently
APPROVEd by `/root/review520` after offset-aware float sampling and missing-pixel
regressions. Required hook and coordinator focused checks passed
(`/tmp/520-round1-{focused,commit-hook}.log`, `/tmp/swarm520-fix1-tip.log`).
Main sync was `b3bc5a6`; a further sync-only hop (round 2 of cap 3) is assigned
because #523 landed meanwhile. No semantic conflict means the approved house
code remains unchanged; ship gates still required.

### #520 landing

Sync-only tip `e9da5d9f6314a1b6204db8547f73653c837aa8ae` incorporated #523
with no conflicts; all five reviewed #520 files identical to approved `f7da1ea`.
Local merge `590812a3ee6a10e33a4d9f873fc43e298b3c6849`; archived on main.
Ship tip and full main checks passed (`/tmp/swarm520-merge.log`); branch and
worktree removed. Supported first slice is one explicit flat rear extension
per parent with 3/4-block wall height; other forms and uncertain evidence are
omitted/reported. No default inference or live trial was performed; #521 is
still excluded despite its code dependency now being resolved.

Open save identified read-only as `southampton-build` / `SouthamptonAI`.
This wave performs no place operation, imagery acquisition, live-world write
or remote push. All preserved holds above remain in force.

### #522 landing

Implementation `d3681e55509faae8144cd79430ad89a6a219ec4a`; independent
reviewer `/root/review522` approved that SHA without blockers. Merge
`e2c8d2cd0bcbf550720b3b95872fb08279dffe56`; archive `78bc297`.
26 existing fascia tests and 14 new fixtures passed, as did coordinator tip,
full commit hook and ship tip/main checks. Logs:
`/tmp/task522-{fascia-baseline,fascia-after,street-frames,commit}.log`,
`/tmp/swarm522-{tip,merge}.log`. Initial fixture expectations failed in three
assertions (yaw/crop/separation), corrected before the reviewed commit;
passing reruns and full checks cover the correction. The initial failed log
was overwritten by its passing rerun; failure details remain in worker tools.
Worker made no tracker edits; reviewed SHA is on main; branch/worktree removed.

An interim host usage snapshot was captured while awaiting approvals
(`/tmp/swarm-usage-report.json`); approvals then arrived before closure.
It is a partial snapshot, not the completed wave total. Capture/report the
completed family once at the actual close; do not add the interim snapshot.
