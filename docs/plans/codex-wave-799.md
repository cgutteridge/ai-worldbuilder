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

## Stop at 10% remaining

Implementation worker `/root/task799` produced `c347425b`. Review found a
mixed merge-path lock-order deadlock. Fixer `/root/fix799_1` corrected it at
`15e6b5b7`; fresh re-review approved that SHA with no nits. The full merge gate
passed and merged locally without a push as
`27d65075488fa3e8fb79419247bf4a08b0109a5f`. It removed the task worktree and
branch. Six full suites and six focused suites completed; all full suites and
five focused suites passed. The one focused error was an initial direct test
invocation without the required `PYTHONPATH`, followed by a passing corrected
run. The merge log is `/tmp/worldbuilder-codex-wave-799-merge.log`.

The account reached exactly 10% remaining after the merge, so the owner stop
applies. Task #799 remains `doing` in the tracker. The next action after budget
recovery is only `node scripts/tasks.mjs close 799 --sha
27d65075488fa3e8fb79419247bf4a08b0109a5f --note "..."`, followed by its
immediate tracker commit. Do not repeat implementation, review or merge.

Final pre-stop host capture, after subtracting the coordinator's launch
baseline, recorded 18,064,345 agent tokens for this run: 17,696,347 cached
input, 305,408 uncached input and 62,590 output. Automatic approval was
474,946 further tokens after its baseline and remains separate. Role totals:

- coordinator delta: 10,860,860 total, including 10,802,903 cached input and
  40,777 uncached input;
- implementation worker: 4,251,677 total, including 4,160,901 cached input and
  72,097 uncached input;
- fixer: 1,268,942 total, including 1,228,287 cached input and 31,967 uncached
  input;
- two review rounds and their four nested review axes: 1,682,866 total,
  including 1,504,256 cached input and 160,567 uncached input.

The clearest cause is response cadence over a large cached context. The
coordinator made 137 post-baseline responses, largely one-minute command/agent
waits plus mandatory budget refreshes. Those turns account for about 60% of
run tokens but only 13% of uncached input. Six full suites consumed about 44
minutes, turning test latency into many coordinator model invocations even
though the tests themselves needed no model reasoning. Review delegation was
the largest uncached-input category because each reviewer spawned two axis
subagents. The ticket was also mis-sized as `s`: it bundled seven concurrency
and recovery issues, changed eight files, and required a deadlock fix round.

This explains the measured Codex total, not a same-task Codex-versus-Claude
ratio. No isolated Claude telemetry for this exact ticket exists. A controlled
comparison still needs the same fixed task/diff and gates in a fresh Claude
run. The strongest optimization candidates are non-model completion
notifications for long commands, fewer model re-entries during waits, blocking
reviewer subdelegation for ordinary diffs, and reusing an exact-SHA green tip
suite inside the immediately following merge gate while retaining the
post-merge main suite.
