# Sequential Codex task wave from #799

Coordinator `01a2b9b9-2a86-75e0-a3ba-4c68665fbd34`, wave lock
`codex-wave-799`. Main was `d3c51ee0` at preflight and the task claim landed at
`aea45835`. The primary checkout was clean. Two detached `.claude/worktrees/`
checkouts belong to earlier Claude work and are preserved as unrelated. Use the
host default for independent review of ordinary code diffs.

Ledger `/tmp/worldbuilder-codex-wave-799-01a2b9b9.jsonl`. Start reading: 96%
remaining in the 300-minute Codex window, reset at 2026-12-28 03:58:02 GMT.
Stop below 10%, interrupting any active actor and preserving its worktree.

The run is also measuring why Codex consumes more tokens than Claude for
apparently similar task work. The pre-launch host baseline for the coordinator
was 477,801 input tokens (428,801 cached and 49,000 uncached) and 4,365 output
tokens across 12 responses. Automatic approval was separate: 62,154 input
(45,793 cached and 16,361 uncached) and 295 output across 3 responses. The
model `gpt-5.6-sol` has no pinned local credit rate, so token deltas and role
coverage are evidence; a billed-cost comparison is not available.

Measure coordinator, worker and reviewer separately. Count dispatches, fixer
rounds, full suites, branch syncs and merge attempts. Compare the closing host
delta with prior wave summaries, but do not call differing tickets a controlled
same-task comparison. Candidate explanations to test are repeated policy/context
loading, coordinator turns and budget checks, review/fix loops, and duplicate
test execution. Cached input is reported separately from uncached input because
large cached context is not equivalent to fresh model work.

Site lock and merge gate gaps left after 782 (#799) is claimed in
`/Users/cjg/Projects/ai-worldbuilder/.worktrees/799` for branch
`task/799-site-lock-followups`. It is a non-builder task; the default Codex
runner is eligible. The worker must remain code-only and cover the ticket's
seven synthetic follow-ups without editing the tracker.
