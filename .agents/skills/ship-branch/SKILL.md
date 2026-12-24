---
name: ship-branch
description: >-
  Finish a task/* tool-repository code change: test, review, fix blockers, merge.
  Use when the user says ship branch, merge my branch, finish this ticket, or wants the
  test-review-merge loop after implementing on a task branch. Pure world builds
  follow their build workflow instead.
---

Builder session on a `task/*` branch after the code change is written. Loop:
test → review → fix blockers → re-review (cap 3) → merge. Workers never edit
`tasks/index.json` or `tasks/done.json`. Merge only via
`python3 scripts/ship_branch.py merge <branch>`.

First check the [review scope](../../../docs/adr/005-branch-gate.md#review-scope-2026-12-20).
Continue this loop for tool-repository code changes; route pure world builds and
trials to their build checks and owner verdicts. The `builderTask` flag selects
builder eligibility, not whether code review is needed.

## Opt-outs (owner words or ticket)

| Signal | Path |
| --- | --- |
| `no review` / `skip review` | Build → test → merge (no reviewer). |
| Ticket field `review: skip` | Same as skip review. |
| `leave on branch` / `don't merge` | Stop after build (and tests if you ran them). Report the branch name. Implies no review and no merge. |

Everything else in this skill is automatic once invoked. Ask the owner before
using Opus or any other high-cost model; default models need no ask.

Before resuming a task builder or dispatching a fixer, read the ticket's
`builderTask` flag and follow the dispatch gate in
[`docs/agents/model-and-effort.md`](../../../docs/agents/model-and-effort.md#task-model-requirement).
This applies to the fixer defaults below too: a flagged task needs an eligible
Claude runner, including confirmed external-model budget when hosted in Cursor.
On refusal leave the branch unmerged and report the handoff needed.

At preflight, select the reviewer using the project's
[reviewer selection](../../../docs/agents/parallel-task-wave.md#reviewer-selection)
and record that choice once. Reuse it for this loop.

## Loop

Work in the branch worktree. Round counter starts at 0; each fixer dispatch
(including a pre-review test-fix) increments it. Cap is **3**.

### 1. Tests

Prefer a focused suite from the branch diff (same mapping `ship_branch`
uses): map `main...HEAD` changed paths to module stems, then:

```bash
python3 scripts/run_tests.py --only test_foo --only test_bar
```

Fall back to the full suite when the map is empty but code changed, or when
the branch touched `run_tests` / `pre_commit_checks` / `ship_branch` / git
hooks. Docs/tracker/skill-only diffs may skip tip tests. The commit hook on
`task/*` runs the same subset for the files being committed. Done when the
command exits 0. On failure → step 3 (fixer), then back here. That fixer hop
counts toward the cap.

### 2. Reviewer (fresh context, read-only)

Dispatch a **read-only** subagent with fresh context and a model suited to the diff
(see [reviewer selection](../../../docs/agents/parallel-task-wave.md#reviewer-selection); no exact model ID). It must
not edit files or run mutating git commands.

**Fixed brief** (give all of this; do not invent a different checklist):

1. Diff: this branch vs `main` (`git diff main...HEAD` and the commit log).
2. `CODING_STANDARDS.md` (judgement; mechanical rules are the hook).
3. `GLOSSARY.md` and accepted ADRs under `docs/adr/`.
4. The ticket text from `tasks/index.json` (title + notes for this id).
5. Test coverage for the change (did `run_tests.py` exercise what landed?).

**Return shape** (only):

Include the exact reviewed SHA with the verdict.

- `APPROVE` — no blockers; list any nonblocking **nits** once.
- `CHANGES` — list blockers preventing merge, each tagged **blocker**.

File nits as follow-ups on main, or drop trivial ones. Nits do not trigger a
fixer, re-review or another test run. Only blockers continue the loop.

### 3. Fixer (same worktree)

On `CHANGES` with blockers, or on test failure: dispatch a **fixer** at the
default model and normal effort in this worktree. Fix blockers only (or the
failing tests).

Done when the fixer reports the blockers/tests addressed and exits. Increment
the round counter. If rounds > 3 → **stop** (below). Else re-run tests
(step 1), then reviewer again (step 2).

### 4. Main moved

If `main` advanced while the branch was open, the fixer merges `main` into the
branch (`git merge main` in the worktree). Tracker files arriving from `main`
unchanged pass the hook; edits to them are still refused. Re-review only when the resolution
changed more than conflict-marker cleanup (real code/docs edits beyond
markers). Marker-only resolution → continue without a fresh review round.

### 5. Merge

On `APPROVE` (or after skip-review with green tests):

```bash
python3 scripts/ship_branch.py merge <branch>
```

Call it directly, once per branch; concurrent calls queue on the merge lock.
Done when that command exits 0. It merges into `main`, re-tests, cleans up the
local branch, and pushes `main` to its upstream (or `origin`). If the tests on
`main` fail it reverts the merge and keeps the branch: fix it
there and merge again (when the message gives `git revert` commands, run them in
the branch first). If it says the merge is STILL on `main`, stop and report. Do
not merge by hand. Follow the owner's destination authorization before any push; without an
explicitly authorized remote/action, use `--no-push` and finish locally.

Full suites and the merge lock use a bounded flock wait (default 1800 seconds;
`merge --timeout SECS` changes it). For a direct suite use
`python3 scripts/run_tests.py --wait --timeout 1800`. A timeout exits 2: report
the lock path and timeout, then retry the real command when appropriate. Never wait
on process-name matches or the persistent lock file's existence.

## Stop (cap or any halt)

Leave the branch **unmerged**. Tell the owner the branch name, last verdict,
and what is left. Optional cues: `docs/agents/world-and-live-commands.md#sound-cues`.

## Model policy

| Role | Model / effort |
| --- | --- |
| Reviewer | Model suited to the diff, read-only, fresh context |
| Fixer | Default model, normal effort, same worktree |
| Opus / other high-cost | Ask the owner first |

## Tracker

This skill never writes the system tracker. Archiving the ticket is an
orchestrator hop on `main` after merge (see parallel-task-wave / wave owner).

## Check (dry-run verification)

Bootstrapping tickets on `task/*` are merged by the wave orchestrator after a
manual pass — do not burn a full live review cycle just to validate this skill.

Verification performed when authoring:

1. Skill path and frontmatter present under `.agents/skills/ship-branch/` (with a stub in `.claude/skills/`).
2. Commands named above match the repo (`scripts/run_tests.py`,
   `scripts/ship_branch.py merge <branch>`).
3. Review inputs exist: `CODING_STANDARDS.md`, `GLOSSARY.md`, `docs/adr/`.
4. Mental walk of a trivial noop change: green tests → reviewer APPROVE →
   `ship_branch.py merge` — or CHANGES blockers → fixer (round 1) → re-test →
   re-review, stopping at round 3 if still blocked.
