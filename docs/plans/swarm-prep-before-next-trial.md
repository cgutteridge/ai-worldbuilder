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
| #468 | `task/468-suite-wait`, `.worktrees/task-468-suite-wait` | Claimed; implementing |
| #508 | To create after #468 | Todo |
| #509 | To create after #508; depends on #468 | Todo |
| #510 | To create after #509 | Todo |

Acceptance: bounded flock wait and timeout fixtures; library test-selection
fixtures; opt-in local timings/suite counts/lock waits and explicit unknown
tokens; accurate rules with recorded chat ownership and bounded cleanup.
