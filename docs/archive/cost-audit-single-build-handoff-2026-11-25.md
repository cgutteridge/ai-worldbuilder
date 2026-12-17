# Handoff: plan a cost audit of one build (prepare, feature, ground, trees, decor)

Written 2026-11-25 at the end of the cell 53,-41 swarm run, for a **new thread whose job is to
plan the audit, not to run it**. The owner reviews the plan before anything is measured.

Related: `docs/archive/cell-53-41-swarm-run-review-2026-11-25.md` (what went wrong in that run; task
#485 is the owner's grill session on it). Do not redo that review here; use it as the reference run.

## 1. The ask (owner's words, tidied)

Plan a detailed audit of a **single new feature build plus the ground, tree and decor builds, plus
cell prepare**, covering:

- disk use
- wall clock
- CPU (less important)
- tokens (**the peak thing to audit**: are we on the right model, and do the tokens buy value?)

The owner suspects a lot of wasted effort, and cost that is not needed: "the usual AI bloat of steps
added long ago that don't do much". Reporting this for a human to review is itself a problem. The
owner needs to see **each download, each script, and what was done by an LLM** (agentic, not API, but
the same question), **especially calls that failed, were redone, or produced little or no value**.

First deliverable the owner asked for: **an audit of suspicious steps that the measurement audit must
cover**. Section 4 is a starting list from the reference run; the new thread should challenge and
extend it, not just adopt it.

## 2. What the new thread should produce

A plan (a document under `docs/plans/`, owner-reviewed), not measurements. It should settle:

1. The suspicious-steps list (ranked, each with a hypothesis, how to test it, and what evidence
   would settle it).
2. What to measure per step, with which instrument, and what needs adding (section 5).
3. The report format a human can actually review (section 6).
4. The audit subject: which unbuilt feature and cell, and how to run it in isolation (section 7).
5. What is explicitly out of scope.

Use the grilling skill with the owner for the choices in section 8; the owner is time-poor, so batch
the questions and give a recommended default for each.

## 3. The reference run: 2026-11-25, cell 53,-41, world `southampton-build`

27 agent runs (12 designers on Opus, 15 builders on Sonnet; 10 features, ground, ground redo, trees,
decor), about 14 hours of machine clock from 00:41 to 14:17 (much of it the session sitting idle between owner replies),
10 features landed.

Stages and who did them (everything an agent ran was a shell command the repo already has):

| Stage | Actor | What actually runs |
| --- | --- | --- |
| Aerial fetch | me (orchestrator) | `shims/aerial_mosaic.py --at ... --zoom 19 --add` (9 tiles) |
| Cell prepare | me | `cell_registry.py prepare --cell C --apply` (local PBF extract), plus `--evidence-only` for 5 neighbours, plus re-prepare after evidence changed |
| Marker | me | `cell_marker.py --raise/--clear` under `site_lock.py run` (ghost ring walk) |
| Feature design | Opus agent, no apply | reads rules, writes `site/builds/<name>.json`, runs `house_build.py` or `feature_build.py` dry run |
| Feature build | Sonnet agent | readiness dry run, `site_apply.py` wrapping `house_build.py`/`feature_build.py --apply`, `roof_lint.py --live`, registry status |
| Ground | Sonnet agent | `ground_layer.py --cell C` dry run then `--apply` (and `redo_layer.py --layers ground --apply`) |
| Trees | Opus designer then Sonnet builder | `trees_layer.py` dry run, then `site_lock.py run ... -- trees_layer.py --apply` |
| Decor | Opus designer then Sonnet builder | `decor_layer.py` dry run, then lock-runner apply |
| Checks | me and agents | `cell_registry.py status/check/next`, `site_recover.py status`, `site_patrol.py sweep` |
| Close | me | `site_status.py log`, `site_pages.py`, marker clear |

## 4. Suspicious steps the audit must cover (hypotheses, not findings)

Each is something I saw in this run. Evidence is where to look; "test" is how to settle it.

**Tokens**

1. **LLM doing mechanical work (builders).** A builder's job is preflight, one apply command,
   readback, roof lint, registry check. Each builder run cost 62k to 81k reported tokens and 4 to 27
   tool calls (table in section 5). Hypothesis: a deterministic script could do all of it for zero
   tokens, and the model adds only a stop-on-failure judgement. Test: split each builder transcript
   into reading versus acting; run the same sequence as a script on a throwaway cell and compare.
   The same question applies to ground, trees and decor builders and to my own orchestrator turns.
2. **Rule and doc re-reading.** Every agent prompt said "read AGENTS.md, rules/build-roles.md,
   rules/build-workflow.md, rules/house-builds.md, rules/slow-commands.md ...". 27 agents re-read the
   same documents. Test: count Read calls and bytes per agent from transcripts; estimate the share of
   each agent's context that is just those documents.
3. **Designer value at low effort.** Designers ran at "low" effort (build roles config) and none read
   a street photo. One designer generated its spec with `typology_spec.py --write` and renamed it.
   Hypothesis: much of each spec is tool output plus defaults, and the LLM contribution is small
   (front side, roof pitch, a colour override). Test: diff each spec against what the tool would
   generate from evidence alone; list the fields the model changed and why.
4. **Designer then builder split.** Two sessions per feature means two readings of the rules plus a
   hand-off. `rules/build-roles.md` allows one session when designer and builder are the same model.
   Test: compare token cost and quality of split versus single for one feature.
5. **Interim re-wakes and resumes.** Several agents returned "waiting on its own background work",
   then reported later; one builder reported three times and its session lasted about 3.1 hours.
   Each wake re-sends context. Test: count assistant turns and cache-read per agent.
6. **Orchestrator overhead.** The main session handled dozens of agent notifications (not counted), each a turn over a
   large cached context. Test: usage of the main transcript, split by what each turn did.

**Wall clock and CPU**

7. **`cell_registry.py status|check|next|prepare` take 2 to 12 minutes per call**, and I ran dozens
   of them (not counted). They likely replay the 21 MB journal (2,426 lines; hedge records dominate) on every call.
   Test: profile one `status`; count calls from transcripts; check for a cache or incremental view.
8. **Repeated prepare / evidence churn.** `prepare --apply` re-extracts about 15 layers from the 59 MB
   Hampshire PBF each time; run 3 times on the home cell and 5 times evidence-only on neighbours.
   Fetching aerial changed the evidence revision and made validation stale, forcing a re-prepare.
   Test: count extractions in logs; measure per-extraction time and what actually changed.
9. **Repeated dry runs.** A spec is dry-run by its designer, again by me for readiness, again by the
   builder as a readiness check, and once more inside the apply. Each loads lidar and aerial.
   Test: count dry runs per feature from the transcripts and apply logs; time each.
10. **Marker raise/clear ghost-ring walk.** `raise.log` lists hundreds of cells ("skipped
    (layers-complete)") on every raise; the marker is only a temporary visual aid (508 wool blocks).
    Test: time a raise/clear; ask whether the walk is needed when nothing needs ghosting.
11. **`site_patrol.py sweep`.** World-wide, silent until finished, three sweeps (one hung 36+ minutes,
    one over an hour, one that finished), builder-invented as a step. It found four real problems at
    the end. Test: per-cell cost versus value; see whether a per-cell mode would do.
12. **Git pre-commit hook** runs `scripts/run_tests.py` on every commit (four commits today, each
    backgrounded because it was slow; duration not measured). Test: time the hook; ask whether a docs- or tracker-only commit
    needs the full suite (the hook may already skip; verify, do not assume).
13. **`roof_lint.py --live` after every house build.** Seven runs, all "0 differ". Cheap or not? Test:
    time it; count how often it has ever found something (journal, run logs).

**Disk**

14. **Duplicate dry and apply reports.** `verification/site/<cell>_ground-dry-report.json` and
    `...-report.json` are 6.2 MB each for one cell; decor reports 2.8 MB each. Test: per-cell totals;
    what reads them afterwards.
15. **`registry/issues`** is 288 MB (of a 346 MB registry); `registry/blobs` 37 MB in 1,396 files;
    `verification/site` 97 MB; `downloads/defra-lidar` 533 MB; the Minecraft save 1.2 GB; per-apply
    backups (`southampton_refine:before_<name>`). Which of these grow per build, and which are caches
    that could be pruned? Not known: nobody has measured growth per step.
16. **Aerial tiles.** A 3x3 z19 mosaic (9 tiles, 768x768) per cell and per neighbour (3 this run).
    Test: does anything read the outer tiles; are neighbour mosaics needed for evidence-only prepare?

**Failed and redone work (count as waste explicitly)**

17. Welbeck: 3 groups dropped silently, so a second designer wave, a ground redo and extra prepares
    were needed. A wrong front on one Welbeck pair cost a builder run and a designer respin. Two
    patrol sweeps hung and were killed. A first `trees` and `decor` "not ready" scare turned out to be a
    dry-run label artefact. Test: attribute tokens, minutes and disk to each of these as "rework".

## 5. What can be measured today

**Tokens (verified feasible).** Every agent has a transcript at
`~/.claude/projects/-Users-cjg-Projects-ai-worldbuilder/<session-id>/subagents/agent-<agentId>.jsonl`;
the orchestrating session's own transcript is `.../<session-id>.jsonl`. This run's session id is
`3f5c0228-e49a-41de-9ee0-74bcf631545d`. Assistant records carry `message.usage` (`input_tokens`,
`cache_creation_input_tokens`, `cache_read_input_tokens`, `output_tokens`) and `message.model`.
Worked example for one designer (feature `houses_grosvenor_road_w175875550`, agent
`a93cbc660b5dd4b11`): 49 assistant turns, model `claude-opus-5-5`, input 98, cache creation 102,468,
**cache read 3,458,143**, output 11,251. The harness's reported "subagent_tokens" for that agent was
86,052, which does not equal any of those, so **do not trust that figure as billed usage**; its meaning
is unverified. The large cache-read number is the real throughput: each turn re-reads the context.
Do not `cat` these files (about 1 MB each); parse them with a script. Related tools: the
`anthropic-skills:explain-usage` skill, and deferred session tools `mcp__ccd_session_mgmt__get_usage`
and `...export_transcript` (load via ToolSearch).

This also settles one unverified item from the run review: designers really ran on `claude-opus-5-5`
(the parent session was Sonnet 5.5).

Reported figures from this run (from the harness's task notifications; tokens as the harness reported,
wall ms as reported; builders marked with `*` include a hung patrol sweep, not the build):

| Agent run | Reported tokens | Tool calls | Wall |
| --- | --- | --- | --- |
| Designer, Grosvenor pair | 86,052 | 35 | 356 s |
| Designer, Grosvenor three | 82,223 | 29 | 426 s |
| Designer, Somerset ten | 82,919 | 28 | 516 s |
| Designer, Upper Grosvenor | 81,934 | 23 | 533 s |
| Designer, kindergarten | 69,187 | 6 | 143 s |
| Designer, brick hall | 77,214 | 16 | 156 s |
| Designer, Drummond Arms | 77,934 | 13 | 125 s |
| Designer, Welbeck pair (first, then resumed) | 72,459 / 75,333 | 11 / 3 | 126 s / 54 s |
| Designer, Welbeck south pair | 72,794 | 14 | 156 s |
| Designer, Welbeck ten | 78,914 | 15 | 328 s |
| Designer, trees | 66,747 | 7 | 67 s |
| Designer, decor | 66,967 | 9 | 79 s |
| Builder, kindergarten * | 75,509 | 24 | 11,182 s |
| Builder, Drummond Arms | 63,107 | 7 | 193 s |
| Builder, brick hall | 65,362 | 5 | 277 s |
| Builder, Grosvenor pair | 71,318 | 15 | 266 s |
| Builder, Grosvenor three | 71,293 | 12 | 170 s |
| Builder, Upper Grosvenor | 64,457 | 4 | 202 s |
| Builder, Somerset ten | 78,420 | 27 | 699 s |
| Builder, Welbeck pair (stopped, no apply) | 68,703 | 6 | 84 s |
| Builder, Welbeck ten | 81,041 | 23 | n/a |
| Builder, Welbeck pair (second) | 65,763 | 7 | 196 s |
| Builder, Welbeck south pair | 64,423 | 6 | 99 s |
| Builder, ground | 63,713 | 5 | 177 s |
| Builder, ground redo | 77,097 | 24 | about 770 s |
| Builder, trees | 64,621 | 6 | 93 s |
| Builder, decor * | 71,858 | 25 | 2,357 s |

Sum of the reported tokens is about 1.96 million across 27 runs; treat it as indicative only.

**Wall clock and CPU.** `lib/site/stage_timing.py` (`timed_stage`) already prints `timing start:` and
`timing elapsed:` lines in places (`cell_marker.py` and `clear.log` show them; check whether the apply logs do). Apply logs:
`worlds/southampton-build/verification/site/site-apply-20261125*.log` (11 files). `site_lock.py run`
has `--budget-min`; `site_status.py morning` lists budgeted builds of 8 minutes or more. CPU is not
recorded anywhere I found; `/usr/bin/time -l` around a command would give it.

**Disk.** Snapshot sizes today: world dir `downloads` 593 MB (lidar 533, PBF 59), `registry` 346 MB
(`issues` 288, `blobs` 37, `journal.jsonl` 21), `reference` 105 MB (aerial 64), `verification` 114 MB
(`site` 97), `instance` 156 MB, save `SouthamptonAI` 1.2 GB. Files modified on 2026-11-25 in the world
repo: 612 files, 36.6 MB by size, **but that is not growth** (it counts whole rewritten files, e.g. the
21 MB journal after about 50 appended lines). Real growth needs a before/after snapshot or a
file-level diff; none exists for this run. The Minecraft region files are rewritten wholesale, so
their size says little; measure changed chunks or use the apply backups instead.

**Gaps in instrumentation:** no per-stage CPU; no record of which stage took how long across a whole
cell build; no per-agent "reading versus acting" split; no per-step disk delta; downloads are logged
only by the commands' own output.

## 6. The report-format problem (for the plan to resolve)

A human cannot review 27 transcripts. Suggest the plan evaluate a single **step ledger**, one row per
step, with columns such as: step, actor (script / LLM / human), exact command or purpose, wall,
CPU, disk delta, downloads (source, bytes), tokens (fresh input, cache create, cache read, output,
model), outcome (landed / failed / redone / no-op), and a **value flag** (did the output change a later
decision or artifact?). Roll-ups: totals by actor; totals by outcome (so rework is visible); top ten
steps by each metric; a "mechanical steps done by an LLM" list. The value flag needs the owner's
judgement and a rule for "no value", for example: output identical to what a script would have
produced, or nothing downstream read it. Cost: this run is on a subscription, not per-token billing,
so tokens (not money) are the unit.

## 7. Audit subject and conditions

- Pick an **unbuilt cell and a small single feature** so prepare, feature, ground, trees and decor
  all run fresh; do not reuse 53,-41 (done) or 46,-46 (unfinished; its marker was cleared).
- Run it **serially and alone**: no parallel agents and nothing else heavy on the machine, so wall clock
  and CPU are attributable. The swarm run cannot be used for those two metrics.
- Run once with the current process as the baseline; any "scripted" alternative is a second run, not a
  replacement.
- It builds into the live world, takes the world lock, and writes registry, journal, specs and logs:
  the owner chooses the cell; the audit must not be started unattended.

## 8. Questions to settle with the owner (grill)

1. Which cell and which feature type (house path versus non-house feature path differ; one of each?).
2. What counts as "no value" for a step (section 6)?
3. Is the audit allowed to run a scripted comparison (for example, builders replaced by a script) on a
   throwaway cell?
4. Which model comparisons are in scope (designers on Sonnet or Haiku versus Opus; builders on Haiku)?
5. Is wall clock measured with or without human wait time? (This run's wall includes hours of idle.)
6. May the plan add instrumentation (timing, CPU, disk deltas) to shared scripts, or only wrap them?
7. How long may the audit run take, and may it be left unattended?
8. Should the output feed a standing cost report for every cell, or a one-off?

## 9. First moves for the new thread

1. Read this file and the run review; skim `rules/build-roles.md`, `rules/build-workflow.md`,
   `.agents/skills/cell-orchestrator/SKILL.md` for the process as written.
2. Parse the 27 agent transcripts for the reference run (script, not `cat`): per agent, reading versus
   acting, turn counts, cache read, model. That alone gives a first token picture.
3. Profile one `cell_registry.py status` (item 7) and one `prepare` (item 8); they are read-only enough
   to try without a build.
4. Draft the plan, check it with the owner using section 8, and only then propose the audit run.

Guardrails for that thread: do not run builds against cells that are not the audit subject; do not
start sweeps of the whole world (patrol hung); do not record plans or dismiss anything in the registry;
tracker edits go on `main` through `worldbuilder-tasks`, with the owner's own pending edit to task 465
left uncommitted.
