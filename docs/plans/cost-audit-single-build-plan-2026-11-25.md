# Plan: cost audit of one build (prepare, feature, ground, trees, decor)

Draft for owner review, 2026-11-25. Nothing in this plan has been run against a world. Everything
marked **measured** below came from read-only parsing of the reference run's transcripts and from
read-only `cell_registry.py` calls on the finished cell 53,-41. Source brief:
`docs/plans/cost-audit-single-build-handoff-2026-11-25.md`. Reference run:
`docs/plans/cell-53-41-swarm-run-review-2026-11-25.md`.

## 1. What the reference run already tells us (measured)

Method: one script parses the 27 subagent transcripts and the orchestrating session's transcript.
Assistant records are split per content block, so the same API call appears up to three times; the
script keeps one record per message id. **The handoff's worked example double counted**: the Grosvenor
designer made 36 API calls, not 49; cache read is 2,533,608, not 3,458,143 (cache creation 85,358,
output 7,831, fresh input 72). Every figure below is de-duplicated.

| Actor | API calls | Cache creation | Cache read | Output |
| --- | --- | --- | --- | --- |
| 12 designers (Opus 5.5) | 219 | 0.91 M | 14.24 M | 58.6 k |
| 15 builders (Sonnet 5.5) | 209 | 0.83 M | 13.03 M | 45.7 k |
| **27 agents together** | 428 | 1.74 M | 27.28 M | 104 k |
| **Orchestrating session (Sonnet 5.5)** | 221 | 0.77 M | **43.43 M** | 150 k |

Saved with the full per-agent table: `docs/plans/cost-audit-reference-run-tokens-2026-11-25.md`
(regenerated 2026-11-28: one designer was resumed hours after the run, so cache creation for the 27
agents is now 1.82 M and calls 429; cache read is unchanged; the idle gap cost an 83 k context re-sent
from scratch).

Four things stand out.

1. **The orchestrator cost more than every agent combined** (1.6 times the cache read, and more
   output). Its 221 turns include 34 `cell_registry.py` calls, 19 agent launches, 9 marker calls, 7
   aerial calls and 7 patrol calls. The handoff guessed this; it is now a number.
2. **Every agent starts with about 55,500 tokens of context before its own prompt** (first-call
   context was 55.5 k for all 27, designers and builders alike). That is the inherited system prompt
   and tool list, not the task. Each later call re-reads it. Estimate: 428 calls times 55.5 k is
   about 85 percent of all agent cache read. So an agent's cost is dominated by its call count, not
   by what it reads.
3. **Agents barely use the Read tool** (18 Read calls against 354 Bash). Rules and docs are read by
   `sed`/`cat` through Bash, so "count Read calls" (handoff item 2) undercounts; the audit must
   classify Bash commands.
4. **The harness's reported "subagent tokens" (62 k to 86 k) match none of the usage fields.** Use
   transcript usage only; do not quote the harness figure as billing.

Other settled or reframed items:

- **Handoff item 7 not reproduced.** In isolation, on the finished cell, `cell_registry.py status`
  takes 6.8 s (894 MB peak memory), `check` 4.7 s, `next` 3.0 s, read-only `prepare` 3.0 s. The run
  recorded 2 to 12 minutes. A profile of `status` shows no journal replay problem (journal read is
  2.2 of 6.6 s; lidar sampling 1.9 s). So the slowness was most likely **contention** (parallel
  agents, patrol sweeps, live applies) or a different cell state, not the registry code. The audit's
  serial, alone run (section 5) is what can tell; do not assume the code is slow.
- **Handoff item 12 partly settled.** `scripts/pre_commit_checks.py` already skips the unit suite
  for tracker, `docs/` and most markdown-only commits. Still unmeasured: a code commit's hook time.
- **Instrumentation gap is narrower than stated.** The apply logs already print per-stage
  `timing elapsed:` lines. Across the 11 reference applies the writer stage ranged from 2 s to 667 s
  (the Somerset and Welbeck ten-house applies took 560 s and 667 s; most others took 25 to 100 s), and readiness,
  backup and journal begin were each under about 10 s. The missing parts are CPU, disk delta and
  anything outside `site_apply`.
- **Builder agent runs for small houses cost the same fixed overhead as large ones.** The cheapest
  builder (Upper Grosvenor) made 5 calls (282 k cache read) to run one apply, while a 10-house builder
  made 24 (1.65 M). The apply itself was 2 to 100 s.
- **Rework lower bound (agents only):** the ground redo (1.54 M cache read), the Welbeck pair builder
  that stopped before applying (0.25 M) and its second builder (0.47 M) come to about 2.3 M, roughly
  8 percent of agent cache read. Orchestrator turns spent on the same recovery are not attributed yet.

## 2. Suspicious steps, ranked

Rank is by expected tokens or clock saved if the hypothesis holds. "Status" says whether the reference
run already gives evidence. Items 1 to 6 are the handoff's token list, challenged and re-ordered; 7 onward
cover clock, disk and rework.

| # | Hypothesis | Test | Settled by | Status |
| --- | --- | --- | --- | --- |
| 1 | The orchestrator's turns, not the agents, are the main token cost; most are waiting, polling and status calls | Classify each of the 221 turns (launch, wait, poll, verify, answer owner); count context re-read per class | Transcript of the orchestrating session | Totals measured; classification to do |
| 2 | A fixed ~55 k prefix per call makes call count the cost driver; fewer, fatter calls or a script beat many small agent calls | Launch one no-op agent and record first-call context; repeat with a restricted tool set if the harness allows | One trial per agent type | Prefix size measured; levers untested |
| 3 | Builders are mechanical: one script could do readiness, apply, readback, roof lint and registry check for zero tokens | Split each builder's Bash commands into reading, deciding and acting; run the same sequence as a script on the audit cell | Builder transcripts plus a scripted second run | Not started; floor is 5 calls (282 k) per builder |
| 4 | Designer output is mostly tool output plus defaults; the model adds few decisions at low effort | Diff each of the 10 specs against `typology_spec.py` / tool output from evidence alone; list changed fields and why | Spec diffs, designer transcripts | Not started |
| 5 | Designer and builder as two sessions pays the 55 k prefix and the rules reading twice | Compare one split run with one single-session run on the audit feature (quality and tokens) | Second audit run | Not started |
| 6 | Rules and doc re-reading is a small share, because the prefix dwarfs it | Measure bytes of rule documents each agent pulled through Bash against its total context | Transcripts (classify Bash `sed`/`cat` of `rules/`, `AGENTS.md`) | Not started; likely lower priority than item 2 |
| 7 | Waiting is paid for in calls: `Monitor` (23 calls), `ToolSearch` (6) and interim re-wakes each cost a full-prefix call; hung or slow commands multiply it | Count turns spent waiting per agent; time the waited-on commands | Transcripts, apply-log timings | Counts measured; classification to do |
| 8 | `site_patrol.py sweep` is world-wide, silent and unbounded; value is real (it found 4 decor doors) but per-cell cost is unknown | Time a sweep alone on an idle machine; check whether a per-cell mode would find the same | One timed sweep; per-cell prototype is out of scope | Not started; the audit must not start a world sweep unattended |
| 9 | `cell_registry.py` slowness in the run was contention | Re-time `status/check/next/prepare` on the audit cell, once alone, once while a dry run is running | Serial and contended timings | Alone: 3 to 7 s measured on a finished cell; contended not tested |
| 10 | Prepare and evidence churn: re-prepare after evidence changes, evidence-only neighbours, repeated PBF extraction | Count extractions in logs; time one `prepare --apply` on the unbuilt cell | Audit prepare run, logs | Not started |
| 11 | Repeated dry runs load lidar and aerial 3 to 4 times per feature | Count dry runs per feature in transcripts; time one | Transcripts, timing lines | Not started |
| 12 | Marker raise/clear walks hundreds of ghost cells for a temporary visual aid | Time `cell_marker.py --raise/--clear` alone; check what changed on disk | Timing lines in `raise.log`/`clear.log`, one fresh run | Not started |
| 13 | `roof_lint.py --live` and the pre-commit hook are cheap but never find anything | Time both; search journal and run logs for any non-zero finding | Timing, log search | Not started |
| 14 | Disk: dry and apply reports, issue blobs, aerial outer tiles and backups grow per build without being read | Before and after snapshot of the world dir per step (file level); trace readers of the large files | Audit run snapshots | Sizes known (section 5 of the handoff); growth per step not measured |
| 15 | Rework: dropped groups, wrong front, killed sweeps cost real tokens, clock and disk | Tag each ledger row `redone` or `failed`; roll up by outcome | Ledger roll-up | Agent lower bound measured (above); orchestrator share not |

Things I would add that the handoff did not list:

- **Value of the 55 k prefix itself** (item 2): whether anything in it is used by a build agent.
- **Aerial and download authorisation** is a process cost, not a token cost, but each download should
  appear in the ledger with source, bytes and who authorised it (the run review, section 3.3).
- **Quality**: a cheaper route that produces worse houses is not a saving. Section 4 gives the audit a
  quality flag for each step, kept separate from the value flag.

## 3. What to measure, and with what

| Metric | Instrument | Needs adding? |
| --- | --- | --- |
| Tokens per call (fresh, cache create, cache read, output, model) | Transcript JSONL, one record per message id; script from this thread | No. Keep the script under `scripts/` as `audit_transcripts.py` if the owner wants it standing (decision 8) |
| Tokens by purpose | Classify each assistant turn by its tool call (read rules, dry run, apply, wait, answer) | Classification rules only |
| Wall clock per stage | `timed_stage` lines already in apply logs and `cell_marker.py` | Wrap the other scripts with `/usr/bin/time -l` if the owner does not want shared scripts changed (decision 6) |
| CPU and peak memory | `/usr/bin/time -l` (user, sys, max RSS), as used here | Wrapper only |
| Disk delta per step | `du`/file-level snapshot of the world dir and registry before and after each step | A small snapshot-diff script; it must ignore Minecraft region files and use the apply backup size instead |
| Downloads | Each command's own output; aerial and lidar manifests | Ledger entry added by hand per download; no tool records it today |
| Who ran it (script, LLM, human) | Transcript tool-use records | None |
| Contention | Record other heavy processes (`ps`) at each step start | One line per step |

Clock is reported two ways: **machine clock** (start to finish, including idle) and **active clock**
(command time only, from the timing lines). The reference run's 14 hours is mostly idle between
owner replies, so only the active figure is meaningful for the process.

## 4. Report format: the step ledger

One row per step, in a single table the owner can sort, as the handoff proposed. Columns: step,
actor (script / LLM / human), exact command or purpose, active wall, CPU (user+sys), peak memory,
disk delta, download (source, bytes, authorised by), tokens (fresh, cache create, cache read, output,
model), outcome (landed / failed / redone / no-op), **value flag**, **quality flag**.

Roll-ups, in this order:

1. Mechanical steps done by an LLM (the list the owner asked for), with tokens per step.
2. Failed, redone or no-op steps, with the cost of each (rework).
3. Totals by actor and by outcome.
4. Top ten steps by tokens, by active clock, by disk growth.
5. Comparison against the reference run's figures (section 1), so the audit run is not read alone.

Value flag rule (proposed, owner to amend, decision 2): a step has **no value** if its output is
identical to what a script would have produced from the same inputs, or if no later step, decision
or artifact read it. Quality flag: whether the built output differs from the baseline in a way the
owner would call better, worse or the same on inspection in the world.

## 5. Audit subject and protocol

- **Subject:** one unbuilt cell, one small feature, with all of prepare, feature, ground, trees and
  decor running fresh. Not 53,-41 (done) and not 46,-46 (unfinished). **Cell chosen by the owner on
  2026-11-28: 48,-47** (ground ghost only, nothing registered; Highfield campus buildings and small
  houses on Burgess Road). The two features are picked at prepare time. Filed as task #490.
- **Changed on 2026-11-25 (grill session): the audit is a report over the step logs.** There is no
  separate "run A". The first cell built with logging on becomes the baseline. The report can be
  made at any time, for any finished cell with logs.
- **Log levels.** *Brief* (default): script rows plus one `llm` summary row for each agent session
  (actor, model, API calls, fresh input, cache creation, cache read, output). *Audit* (set before the
  build): the same logs plus a sibling detail file (for example `steplog/feature/<id>.llm.jsonl`) with
  one row for each model turn (turn number, tool, command or file read, token counts, result size,
  stop reason) and a reference for every image the agent saw (source path or command, size, hash; no
  image bytes). Reason for setting it before the build: the detail is copied out when the agent
  ends, because the transcripts' retention is unknown. In the reference run 8 of 27 agents have image
  records, embedded in the transcript.
- **Load figure.** Every row records how many other heavy processes ran, so busy steps are flagged
  and can be filtered out. This replaces the serial-and-alone condition for most rows; a clean serial
  run is still better for CPU and clock if the owner wants one.
- **Run B (comparison):** a second, special run on a throwaway cell or a copy, builders replaced by
  a script. The designer comparison (Sonnet against Opus, same feature, spec diff only) is the other
  special run. Neither can come from logs alone.
- **Order of work:** (1) finish the transcript classification (items 1, 3, 6, 7, 15 need no build);
  (2) owner reviews this plan; (3) build the wrapper, the `llm` row writer and the audit-level detail
  writer as system tasks (the tracker flag and dispatch rules in
  `docs/agents/model-and-effort.md#task-model-requirement` apply); (4) build one cell with audit
  level on; (5) report from the logs. Unverified: whether the agent launcher can run a script when
  an agent ends (needed for the `llm` rows); find out before settling (3).

## 6. Out of scope

- Fixing anything the audit finds (each finding becomes a tracker task via `worldbuilder-tasks`).
- The 12 tool gaps and the 10 grill questions in the run review (task #485).
- Whole-world patrol sweeps; per-cell patrol design.
- Changing the harness (the 55 k prefix) beyond measuring it and recording which levers exist.
- Money: this is a subscription, so tokens and time are the units.
- Quality review of the cell 53,-41 build itself.

## 7. Decisions (recommended default first)

Answered by the owner on 2026-11-25: **1** one house plus one non-house feature (cell still to be
chosen); **2** the two-test "no value" rule; **3** scripted comparison allowed, builders only, as run
B; **4** one model comparison only: designers on Sonnet against Opus on the same feature, spec diff,
no extra build; Haiku builders wait for run B; **5** report both machine clock and active clock,
and show the **stall** (machine minus active) as its own figure with its cause where known, because
stalls have been a problem; **6** step logs (below); **7** attended start, up to a day; **8** not a
one-off: the audit is a report over standing logs (section 5), with a brief and an audit level.

1. **Cell and feature types.** Default: one house-path feature and one non-house feature, both small,
   in one unbuilt cell. Alternative: house only.
2. **"No value" rule.** Default: the section 4 rule (script-identical, or nothing read it).
3. **Scripted comparison allowed?** Default: yes, as run B on a throwaway cell, builders only.
4. **Model comparisons in scope.** Default: designers Sonnet versus Opus on the same feature for item
   4 only (spec diff, no extra build); builders on Haiku not tried until item 3 is settled.
5. **Clock with or without human wait.** Default: report both, judge on active clock.
6. **May shared scripts be instrumented?** Owner's direction: information should go to logs, brief,
   available for review but easy to find when needed: "a log of the steps and their costs in each tool
   use". Proposal to settle: one append-only `step-log.jsonl` under the world's `verification/site/`,
   one short row per script run (time, script and subcommand, who ran it if known, active wall, user
   and system CPU, peak memory, exit status, bytes downloaded, disk delta for declared output
   folders), written from the one place scripts already share (`lib/site/stage_timing.py` and
   `site_lock.py run`) rather than edited into each script. Tokens cannot be seen from inside a
   script, so they stay in the transcript table and are joined to the log by time and agent id. The
   audit's run A would use this log as its ledger source. Checked: only six library modules import
   `stage_timing` (`site_kit`, the ground, trees and decor layers, `layer_common`, `layer_redo`), so
   the apply and layer paths are covered but `cell_registry.py`, `site_patrol.py`, `aerial_mosaic.py`,
   `roof_lint.py` and `cell_marker.py` are not; `site_lock.py run` would catch some of those only when
   they are launched through it. Owner answer (2026-11-25, typed "one small wrapper f", read as
   "one small wrapper"): add one thin wrapper entry point for the uncovered scripts. Owner answer: one log per **element** (feature,
   ground, trees, decor), not per world or per cell. Settled on 2026-11-25: (a) a separate **cell** log
   holds the steps that belong to no element (cell prepare, registry, marker, patrol, aerial fetch);
   (b) each feature has its own log; (c) ground, trees, decor and the road-name label each have their
   own log and never write into the cell log; (d) logs are append-only and never reset; (e) a hard
   reset (a purge, or any action that clears a feature's recorded information) **rolls the log**
   (owner, 2026-11-25): the current file `<id>.jsonl` is renamed `<id>.reset-<journal seq>.jsonl`,
   nothing in it is deleted, and a new `<id>.jsonl` starts. Its first row names the action, the time,
   the journal sequence number and the rolled file. The roll-ups read rolled files as "before reset",
   so their cost is not mixed with the rebuilt feature's cost.
   Location: the logs live in the world folder itself (`worlds/<world>/`), **not** under
   `verification/` (owner, 2026-11-25). Proposed name: a new top-level folder `steplog/`, with one
   subfolder per log kind (`cell/`, `feature/`, `ground/`, `trees/`, `decor/`, `label/`) and one file
   per cell or feature.
   **Settled (owner, 2026-11-25):** the roll trigger is **purge and redo**; refine adds to the current
   log; a renamed feature id adds an alias row and does not roll; a dismissed feature keeps its log and
   gets a `dismissed` row. Steps with no cell (world-wide patrol sweep, unit suite, git hooks) go to
   one file, `steplog/world.jsonl`, which is not rolled automatically.
   **Also settled (owner, grill session 2026-11-25):**
   (a) Routing: a command naming a feature id writes to that feature's log; a command naming a layer
   script (ground, trees, decor, label) writes to that layer's log; any other command with a cell
   writes to the cell log; a command with no cell writes to `world.jsonl`.
   (b) Actor: **changed 2026-11-28.** No environment variable. When an agent ends, the `SubagentStop`
   script reads that agent's transcript and tags its script rows by matching command and time
   (synthetic matching and replay tests pass; fallback is a variable set by hand in the brief if needed). The main session's rows are
   `orchestrator`; rows from the owner stay `human-or-unknown`.
   (c) `steplog/` is committed to the world repository with the other world files.
   (d) Disk change: each log kind has a short list of folders the wrapper sizes before and after a
   step; the Minecraft save is skipped and the apply backup size is recorded instead; downloads add
   their bytes.
   (e) Coverage: the wrapper is one shared entry point that each script calls in its first lines;
   the apply and layer scripts convert first, the rest one at a time; an unconverted script logs
   nothing and the report lists it as "not covered".
   (f) Quality flag: the owner sets it by looking at the built result in the world, only for steps the
   report marks as cheaper or removable ("er ok", read as a yes, 2026-11-28).
   Agent-hook check (docs, via a sub-agent): a `SubagentStop` hook exists and receives the agent id,
   agent type and agent transcript path, so `llm` rows and audit-level detail can be written when an
   agent ends. The docs show no way to set an environment variable for a subagent's commands, so (b)
   may not work as written. Sub-agent transcripts are deleted after 30 days by default
   (`cleanupPeriodDays`).
   Not a wrapper question: LLM thinking costs no script run, so the logs cover scripts only and
   tokens still come from transcripts.
   Accepted by the owner on 2026-11-25: the folder name `steplog/`, this layout and the row
   fields (time, script, who ran it, active time, CPU, memory, exit status, download bytes, disk
   change; a first row after each roll, see (e)).
7. **Duration and unattended.** Default: attended start, up to a working day, unattended only for
   read-only analysis.
8. **Standing report or one-off.** Settled: standing logs, audit as a report over them (section 5).
   `audit_transcripts.py` stays only as the way to fill logs for runs made before logging.

## 8. Next steps if the plan is accepted

1. Classify the 221 orchestrator turns and the agents' Bash commands (no world access).
2. Build the step-ledger skeleton and fill it for the reference run as far as transcripts allow, so the
   format is tested before the audit cell is built.
3. Build the logging tasks (wrapper, `llm` rows, audit-level detail), then the owner picks the cell
   and sets the audit level; build; report from the logs; second round of grilling on what to change.

### Implementation checkpoint (2026-11-28)

- #486: merged locally in `2d8a6d6` and archived after focused/full tests and Sonnet approval. JSON feature-spec routing fixed in `caa4f8e`; branch/worktree removed by the merge gate. Nonblocking disk-sizing race filed separately as #491.
- The owner explicitly authorized sending code diffs, task specs and relevant docs to Anthropic for Sonnet reviews of #486–#489. Reviews remain read-only; repository pushes and publication are outside this authorization.
- #487: merged locally in `344b7c1` and archived after Sonnet approval and focused/full tests. The parser reproduced the frozen reference totals; copied/resumed messages deduplicate by native message ID. Branch/worktree removed.
- #489: merged locally in `a2aabe3` and archived after final Sonnet approval and focused/full tests. Thirteen workflow CLIs are covered; the report lists the others explicitly. Fixture cleanup left a clean worktree after the full suite. Branch/worktree removed; nonblocking report edge cases filed as #495.
- #488: merged locally in `a950f5d` and archived after Sonnet approval and focused/full branch/main tests. Aggregate-only reference acceptance found nine hashed image occurrences across eight agents; no image payloads or private transcript fixtures retained. Branch/worktree removed. Nonblocking audit hardening is #499.
- Initial baseline: 1 failure among 3,317 tests, from three older provider-name documentation hits. Wording fixed on main in `14c8077`; the focused audit and #486's full suite now pass.
- #486–#489 are complete on local `main`. #491, #495 and #499 retain the nonblocking review findings for later work. #490 remains the separate attended build trial. This wave ran no live-world commands and made no repository push or publication.

### Followup wave checkpoint (2026-11-29)

- Recovered the interrupted #491/#495/#499 wave after its prior orchestrator stopped for workspace credits. Existing worktrees and saved changes were preserved; the same wave lock was recovered after confirming no active worktree processes.
- The owner approved high-effort workers and explicitly requested **Codex reviews** for these three tickets in the originating chat. This wave uses read-only Codex review, local merge gates and no repository push/publication.
- #491: merged locally in `4531975` and archived after focused/full branch/main checks and Codex approval; branch/worktree removed.
- #495: merged locally in `9193bcf` and archived after focused/full branch/main checks and fresh Codex approval of its routing fix; branch/worktree removed.
- #499: merged locally in `16123e7` and archived after focused/full branch/main checks and Codex approval without blockers or nits; branch/worktree removed.
- The three-ticket recovery wave is complete on local `main`; all changes are committed, with no live-world work or repository push/publication. #490 remains pending, now blocked only by #492 and #498; that world build trial is separate from this code-only recovery wave.

### Tool wave checkpoint (2026-11-29: #492, #498, #482)

- The owner requested these three ready non-builder tickets next, continuing the high-effort worker, Codex review and local-merge workflow. Each has its own claimed `task/*` worktree; full suites remain single-flight.
- #492: merged locally in `0efe85b` and archived after focused/full tests and Codex approval. Known dismissed refs stay excluded; an opaque dismissed ID invents no coverage. Read-only proposals for cell 51,-42 now include Welbeck Avenue's three houses (`w176387128`, `w176387152`, `w176387158`), with no journal or cell edits. The generated step-log row is committed in the world repo as `94269b0`; branch/worktree removed.
- #498: merged locally in `69702b9` and archived after focused/full branch/main tests and Codex approval without blockers or nits; branch/worktree removed. Target-only patrol, fresh live reader and progress are documented; orchestrator skill/builder-brief edits remain #500's scope. No live patrol was run.
- #482 (`task/482-dry-run-roof-lint`): implementation and three fix rounds are committed at `3bcad03`, synced with main at `7c87da3`; final full hook and post-sync focused tests pass. Optional material regions, accepted volume materials and ambiguous spec paths now have regressions. Recovered the original #472 metric: quarter-slot occurrences, rather than unique block columns. Public CLI reproduces **25 to 0** and **82 to 0** exactly; read-only numerical evidence and step-log rows are committed in the world repo as `2c0811e`. Existing specs/WIP are unchanged. Final fresh review and local merge remain: app Codex agents exhausted workspace credits, and automatic approval review rejected separate Codex CLI egress because the prior approval was recorded in another chat. Await explicit authorization here to send this ticket's diff/spec/docs to OpenAI Codex CLI; do not close or merge until reviewed. The three-round fixer cap is reached. Task #482 records the complete handoff.
- #490 is now unblocked by the completed tool tickets; it remains a separate attended builder trial and was not started.
- Tests use synthetic fixtures. This wave does not authorize live building or repository publication; #490 remains a separate attended trial.
