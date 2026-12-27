# Parallel task wave settings

The ai-worldbuilder side of the `parallel-task-wave` skill (installed from the `local-tasks` kit).

## Budget first

For a Codex swarm, read the account's current 300-minute Codex limit before
checking Git, the tracker, or the rest of preflight. Use the host's usage tool
(`get_usage_limits` in Codex desktop). Read `rateLimitsByLimitId.codex.primary`
when available, falling back to the legacy `rateLimits.primary` for the Codex
bucket. Confirm `windowDurationMins` is 300 and subtract `usedPercent` from
100. Return only the remaining percentage and reset time. If the reading is
unavailable, pause dispatch until it can be verified.

Refresh on resume, before claiming a task or merging, before each worker,
reviewer or fixer dispatch, and after an agent returns or a bounded wait ends. A reading
below 10% stops the swarm. If a worker is still running, interrupt it and
preserve its worktree. Record only the handoff and lock state needed for safe
resumption, release the wave lock if held, and report the remaining allowance
and next unfinished step.

## Reuse preflight

Keep one concise preflight record in the handoff with the main SHA, ownership
inventory, relevant policy pointers, reviewer choice, and ledger path. Reuse
stable findings and instructions already read. On resume or after a task lands,
check current main, worktree and lock ownership, and the next task's readiness
and runner eligibility. Re-run only affected checks when state or instructions
change, preserving the required opening and closing sweeps. Query the ready
list for the next candidate and read that ticket's full notes when selected.

## Coordination

Run one ticket at a time. Give each ticket a dedicated worktree and an
implementation subagent. Finish its checks, independent review, merge and
tracker close before starting the next ticket. Before dispatch, record the task,
app, absolute worktree path and owning chat/session with `status doing --app …
--working-in … --chat-id …`; pair that claim with the branch in the handoff.
Use the owning user chat for nested workers and record their agent IDs beside it.
Unknown identities stay explicitly unknown. See [claim lifecycle](issue-tracker.md#claiming-a-task-status-doing).

Maintain one concise handoff. Commit checkpoints at launch, a ticket landing,
a real block, ownership transfer and close. Reuse task/SHA/test records. Passing
a focused test, starting a review or an unchanged wait does not create another
handoff commit. Tracker mutations still commit immediately. Routine progress
stays in chat; keep any host-required waiting heartbeat to one brief line.

### Codex coordinator overhead

- Prefer completion notifications for subagents and background checks. When
  Codex needs to poll, use one bounded host wait for the active agent or command
  and combine the wake-up with the required budget reading. If nothing changed,
  return to waiting. Inspect Git, tracker state or logs when a job finishes, a
  check fails, or a decision is due. Use the current handoff for any status
  heartbeat and project tool output to the fields needed for the next decision.
- Under the wave lock, reserve the branch name and absolute worktree path. Commit
  the claim on `main`, then commit the launch checkpoint before branching from
  that tip. Record the agent ID when dispatch returns and include it in the next
  checkpoint. If setup fails, reconcile the claim before launching anything
  else. This keeps the coordinator's own launch commits from forcing another
  sync of the worker branch. Recheck actual changes on `main` before merge.

## Subagent briefs

Start workers, reviewers and fixers with fresh context. Give each the ticket
scope, branch and absolute worktree path, role boundaries, acceptance checks,
and pointers to relevant files and rules. Workers get the dispatch evidence
and test rules below. Reviewers get the exact commit, test results, and the
fixed ship-branch checklist. Fixers get the failing checks or review blockers
and the SHA they apply to. Leave the wider queue, coordinator history, and
full logs in the handoff or at their source for targeted lookup.

## Reviewer selection

Do not name an exact reviewer model. Ask the current host for a model suited to
the review and let it pick from its own tiers: the host default for a normal diff,
a stronger one for a stretch change (see [model and effort](model-and-effort.md#when-a-task-is-a-stretch)),
a lighter one for a docs, tracker or mechanical diff. An explicit owner preference
wins. Record the one-line choice and reason once at preflight and reuse it for the
wave; the concrete model ID is optional and may be left unknown. A review never
waits on model identity, and the reviewer need not match the builder's family.
Going above the host default still follows the owner-present rule in model and effort.

Each tool-repository code implementation gets a separate read-only reviewer with
fresh context and the fixed ship-branch checklist. Record reviewed SHA and verdict. Re-review
fixes against that SHA plus affected behavior. This changes no builder
family, access or budget gate below.
Apply the [review scope](../adr/005-branch-gate.md#review-scope-2026-12-20)
before dispatching a reviewer for a task that also contains a build trial.

## Measurements

Choose one local ledger per run using [engineering measurements](../engineering-run-measurements.md).
Pass `AI_WORLDBUILDER_RUN_METRICS_FILE` explicitly to every participating command
and child session. Seed an unknown role report when each coordinator, worker or
reviewer is dispatched; update it at completion with host-supplied elapsed time
and tokens. Unavailable usage stays null; a failed actor keeps its unknown seed.
Record a host usage aggregate once, without charging it to multiple tasks/roles.
Use `run_metrics.py report` at close for actual suite starts/completions, lock
waits and missing coverage. Keep concurrent role durations separate from wall time.

## Model gate before launch

Apply the [task model requirement](model-and-effort.md#task-model-requirement)
before each dispatch, including retries and handoffs. Copy its required ticket
flag, model/host, budget evidence and policy link into the worker brief.

## Gate before each merge

Before merging each returned worker branch, the **orchestrator** runs the
**ship-branch** loop (`.agents/skills/ship-branch/SKILL.md`) on that branch:
tests, review, fix blockers (cap 3), then `python3 scripts/ship_branch.py merge <branch>`.

## Test and run rules for workers

The orchestrator copies these worker rules into each worker's brief, because the
generic skill's brief does not include them. Workers stay code-only and should use `python3 scripts/run_tests.py --only ...`
for tip checks when the path map is non-empty. Full suites are single-flight
under the git common dir. Hooks and ship-branch queue on the flock with a bounded
wait; direct full runs use `python3 scripts/run_tests.py --wait --timeout 1800`.
Timeout exits 2 without running the blocked suite or merging. Wait on the flock,
never on process-name matches or the persistent lock file's existence.
Workers never review, never merge themselves, and never edit
`tasks/index.json` or `tasks/done.json`. Tracker archive remains an
orchestrator hop on `main` after the merge lands.

## Wave lock

Use `python3 scripts/pre_commit_checks.py wave-lock-acquire` and `wave-lock-release`
as the skill describes.

## Other worktrees at close

Make one bounded local ownership inventory: worktree list, tracker claims and
the existing handoff. Clean this wave's merged worktrees. Preserve unrelated or
unowned work and record its task/branch/path, owner (or unknown) and status as a
separate gap. That gap does not prevent closing this wave's completed scope.
Shared-checkout changes that actually block a safe merge remain blockers.
Further cross-chat investigation requires an actual blocker or owner request;
classification never authorizes committing, merging or deleting another owner's work.

## Opt-outs

Owner opt-outs on a returned branch follow ship-branch (`no review` /
`skip review`, `leave on branch` / `don't merge`, ticket `review: skip`).

## Bootstrap

Tickets that introduce the gate itself (branch-gate wave, historically #61 to #65)
may use an orchestrator manual pass plus `ship_branch.py merge` without the
full review loop. Later waves use the full ship-branch path.
