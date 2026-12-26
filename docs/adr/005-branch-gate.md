# ADR 005: Branch gate for code changes

**Status:** Accepted (2026-10-22).

## Context

System-tracker work was landing on mixed branches and merges without a single
path through tests and review. Tracker edits on `task/*` were already blocked
by the pre-commit hook (`scripts/pre_commit_checks.py`); code still needed a
clear merge ritual so “committed on a branch” is not mistaken for “on main”.

## Decision

1. **Code on `task/*`.** Tool code and tests land on `task/<id>-…` branches (or
   an equivalent task branch). They go through the **ship-branch** gate
   (`.agents/skills/ship-branch/SKILL.md`): tests, independent review,
   blocker fixes (cap 3), then `python3 scripts/ship_branch.py merge <branch>`.
   A code merge is refused while any world's site lock is held, naming the
   owner; retry once the rebuild releases it.
   The owner may opt out with `no review` / `skip review`, `leave on branch` /
   `don't merge`, or ticket field `review: skip`.
2. **Tracker and docs on main.** Tracker-only and docs-only edits commit
   straight to `main` under the existing pre-commit checks. Tracker edits
   under `tasks/` are committed immediately (one change, one commit); do not
   leave them sitting uncommitted. Do **not** invent `tracker/*` branches for
   system-tracker archive hops. Eligibility is `ship_branch.is_docs_only_path`:
   `tasks/`, `docs/`, any `.md`, and the root documentation files listed there.
   This differs from the hook fast path: markdown under `rules/`, `.agents/`
   and `.claude/` still runs the unit suite for audits and skill-stub checks.
   Other docs/tracker-only commits skip it but validate staged tracker JSON;
   mixed/code commits keep the full checks.
3. **Sweep on start and done.** Agents run `python3 scripts/ship_branch.py sweep`
   from Start and from the closing-a-thread rule (both in AGENTS.md; the project
   `done` skill that first carried it was removed, see the note below), so unmerged
   branches and leftover worktrees stay visible. Sweep may merge
   tracker/docs-only strays on request; it never merges or deletes code strays
   on its own.
4. **Waves.** Parallel waves use the project rules
   (`docs/agents/parallel-task-wave.md`, with the generic skill
   `.agents/skills/parallel-task-wave/SKILL.md`): workers stay code-only; the
   orchestrator runs ship-branch before each merge and alone archives the
   tracker after the branch is on `main`.
5. **Pre-commit.** No hook change required for this ADR: tracker path edits on
   `task/*` remain refused; main may edit `tasks/`. Verified against
   `scripts/pre_commit_checks.py` when accepting this policy.

## Review scope (2026-12-20)

Code review follows the diff in the main worldbuilder tool repository, regardless
of the task's `builderTask` flag. Tool code and test changes use the gate above;
docs-only and tracker-only changes keep their direct-to-main path.

Pure world builds and trials use their build workflow: evidence checks, dry runs,
apply/read-back checks and the owner's in-game verdict where required. World-local
build scripts, specs, registry entries and run logs do not require code review or
the ship-branch loop, even when the trial is tracked as a system task.

When a build exposes a tool change, split the engineering work into a tool task
under the tracker sizing rules. Review the tool-repository diff; assess the
resulting build through the world workflow. A code-review approval never replaces
the owner's visual verdict.

## Consequences

- Merge is always via `ship_branch.py merge` (or an explicit owner opt-out), not
  an ad-hoc `git merge` that skips tip/main tests.
- A successful merge pushes `main` to its upstream (or `origin`) unless
  `--no-push` is set; a failed push leaves the local merge in place.
- Unmerged code branches accumulate until the owner reviews or deletes them;
  sweep only reports them.
- Bootstrap tickets that introduced the gate (#61–#65) used orchestrator manual
  pass + merge; later waves use the full ship-branch path.

## Amendment (2026-12-24)

To stop builders queueing on the full-suite lock, the pre-commit hook on
`task/*` runs only the changed-file subset (`ship_branch.plan_tip_tests`;
unmapped code and runner or hook changes still run everything). Commits on
`main` and the post-merge run stay full, so some breaks first show at merge:
`ship_branch.py merge` then reverts the merge (never a reset: the checkout is
shared) and keeps the branch. This replaces
"leave the failed merge on main" and the full task-commit check of 2026-11-30.

## Amendment (2026-11-05)

The project `done` and `parallel-task-wave` override skills were replaced. The
sweep-on-close rule now lives in AGENTS.md ("Closing a thread"), and the wave
gate lives in `docs/agents/parallel-task-wave.md`, read by the generic
`parallel-task-wave` skill installed from the `local-tasks` kit. The decision
itself is unchanged.

## Amendment (2026-11-30)

Reviewer host/model/effort is selected once at preflight under the project wave
settings: honor the owner, otherwise use the available host default at normal
effort. This replaces the fixed Sonnet reviewer assumption while retaining a
fresh, independent, read-only review and the existing builder-family/budget gates.
Full commit, tip and main checks remain unchanged. Native bounded flock waiting
queues contention; it never authorizes skipping a suite. Close inventory is
bounded to local ownership evidence; unrelated gaps are preserved and reported
without expanding a completed wave into another owner's work.

## Amendment (2026-12-02)

The reviewer is no longer tied to an exact model, nor to a recorded host/model/effort
selection. The dispatcher asks for a model suited to the diff (host default, stronger
for a stretch change, lighter for docs or tracker work). Fresh, independent,
read-only review and the builder-family/budget gates are unchanged.
