# Prep before the next swarm trial

Owner: Codex chat `01a22ca2-351e-75c3-a870-01d906094270`.
Scope: #468 supported suite waiting; #508 library test mapping;
#509 lightweight measurements; #510 reviewer/checkpoint/ownership rules.
All are non-builder engineering tasks. Implementation is serial because the
runner and merge gate are shared. Independent reviewers use fresh Codex context.
Existing full commit, tip and main checks remain intact. Merges stay local.
No next trial or live-world build is authorized by this pass.

Coordination lock: `prep-468-mapping-rules-metrics`, holder `codex-prep-20261130`.
Claims live in the tracker. Record landing/block/ownership-transfer checkpoints
here; routine implementation and test progress stays in chat.

| Task | Branch / worktree | State |
| --- | --- | --- |
| #468 | `task/468-suite-wait`, worktree removed by gate | Merged and archived |
| #508 | `task/508-lib-test-map`, worktree removed by gate | Merged and archived |
| #509 | `task/509-run-metrics`, worktree removed by gate | Merged and archived |
| #510 | `task/510-prep-rules`, `.worktrees/task-510-prep-rules` | Claimed; implementing |

Acceptance: bounded flock wait and timeout fixtures; library test-selection
fixtures; opt-in local timings/suite counts/lock waits and explicit unknown
tokens; accurate rules with recorded chat ownership and bounded cleanup.

## #468 landed

Codex reviewer `prep_review468` approved
`0be565f0f91959847d5c069d34f13e8e8c9f14b4`, no blockers/nits. Local merge:
`3ba2eca92cc983443c6b2194408af58bdfd73d07`. Focused checks and full commit,
tip and main suites passed. Logs: `/tmp/prep-468-{focused,commit,merge}.log`.
#508 implementation began from approved #468 while its gates ran; the #508
hook queued through the new wait rather than manual lock polling. Implementation
remains single-owner and serial; test gates can overlap subsequent coding.

## #508 landed; #509 path correction

Codex reviewer `prep_review508` approved
`8e910f5f2ff4f9434f439cf695bd6b42e8cb53fc`, no blockers/nits. Local merge:
`f23a46e2e65b2ba6b4724f919158bc69a03da869`. Focused mapping fixtures and
full commit, tip and main suites passed (`/tmp/prep-508-{focused,commit,merge}.log`).

Reviewer `prep_review509` approved `625e7104127b261c0fda0c168d2e36d023aed252`
but identified an unknown-username expansion edge case. Coordinator treated
this as an acceptance blocker because optional tracing could stop the real
command. Fix round 1 guards resolution and tests that the runner still executes
and preserves its failure. Focused checks passed; full hook and delta review
are required before merge. Original logs: `/tmp/prep-509-{focused,commit}.log`;
fix logs: `/tmp/prep-509-fix1-{focused,commit}.log`.

## #509 landed

Delta reviewer approved `6eb6b9c09395b6063fccbae8c21120308c077b7d`, no
remaining findings. Main integration was conflict-free; full tip and main
checks passed (`/tmp/prep-509-merge.log`). Local merge:
`695be04180a691ec55a6b9a84a0ca2f3c7743821`. The task is archived and its
branch/worktree removed. #510 now documents existing wait/measurement commands.
