# Step log audit report

Print a read-only report for one explicit world. The command does not log itself,
run builds, scan Minecraft saves, download evidence, or judge the built result.

```sh
python3 scripts/step_log_report.py --world WORLD --format markdown
python3 scripts/step_log_report.py --world WORLD --format json > /tmp/step-audit.json
```

The shared wrapper's `COVERED_SCRIPTS` is the coverage authority. This task adds
`cell_registry.py`, `cell_marker.py`, `site_patrol.py`, `shims/aerial_mosaic.py`,
`roof_lint.py`, `feature_build.py`, `road_labels.py`, `site_status.py` and
`site_recover.py` to the original apply and three layer entry points. Importing
these modules does not create rows. Return codes, exceptions, stdout, stderr and
the original `--world` argv survive conversion. Logging starts after successful
world activation/argument parsing; errors before that boundary and abrupt process
death cannot produce completion rows. A single named roof-lint build routes to
its feature; multi-build lint is world-scoped. A layer invocation naming multiple
distinct `--cell` targets routes once to
`world.jsonl`, retaining its full argv rather than charging every cell or only
the first cell. Explicit feature routing still takes priority.

Every generated report inventories the checkout's top-level `scripts/*.py` and
`shims/*.py` (excluding tests and private helpers), explicitly listing every
unconverted entry as **not covered**. This deliberately includes helper entry
points rather than guessing which ones were used. Direct library calls,
world-owned scripts, provider implementations and non-Python commands are outside
that inventory. Missing rows never mean zero cost. An unconverted command wrapped
by a covered outer command contributes only to the outer command's inclusive
resources; it still has no independent ledger row. Download bytes require the
producing provider to call the recording API; a zero field alone cannot prove
that an arbitrary provider transferred nothing.

## Ledger and roll-ups

`ledger` retains each script invocation and each LLM model/route summary; `events`
retains resets, actor corrections, lifecycle rows and optional audit evidence.
The reader ignores sibling `*.llm.jsonl` detail files so API tokens appear only
once. Rolled `*.reset-SEQ.jsonl` files contribute to `before-reset`, separate from
`current`. Actor corrections are joined by `run_id`, including corrections made
after a roll. Latest correction timestamp wins, with filename/line as a stable
fallback. Malformed lines and incomplete provenance generate warnings.

Report order is mechanical LLM invocations, failed/redone/no-op steps, totals by
actor and outcome for each history, top ten by tokens/active wall/disk growth,
reference comparison, ledger and coverage. JSON also retains every raw resource
field, original command, source file and line. Markdown lists download provenance;
older `imagery` rows that carry a `download_authorized` field still read normally (the field is ignored). The token comparison uses
the updated reference token table (429 agent API calls, 225 orchestrator calls),
with observed/reference fractions for each history. It does not infer savings
from different scopes or incomplete coverage.

An actor-attributed captured script command is direct evidence of mechanical
**execution by an LLM**. This says nothing about whether the agent's surrounding
reasoning could be removed. LLM summaries keep their own tokens; they are never
joined onto every script row. Script-level tokens remain unknown. Native
`message_ids` detect repeated API calls globally; `transcript_id` retains
provenance only: exact replay is excluded, partial overlap makes token totals
unknown and emits a warning.
Without those identities a summary is counted once with an uncertainty warning.

Nonzero exit status means `failed`; zero means `observed`, or `redone` when the
wrapper explicitly recorded `action=redo`. `landed`, `no-op` and other explicit
outcomes are retained when supplied. Successful execution by itself does not
prove a world build landed or that a command did nothing. Unfinished/unknown
execution stays `unknown`.

## Inclusive resources and clock

`parent_run_id` identifies enclosing measurements. The ledger retains nested
rows but only enclosing observed rows contribute CPU and disk totals. Resources
in actor/outcome groups therefore belong to the enclosing actor/outcome; child
rows still have their own inclusive measurements in the ledger and rankings.
A child whose parent is absent is counted with a warning. Download/backup
recordings are producer events, summed independently; those fields do not measure
subprocess totals. Peak memory remains per-step high-water memory and is never
summed.

Active clock is the union of script intervals, avoiding double counting nested
or independent concurrent commands. Each interval ends at `finished` and spans
at most `wall_seconds` within its recorded timestamps. LLM summary spans are
machine time, not active time. Machine clock runs from the earliest script/LLM
start to latest finish; actor-tag/hook ingestion times do not extend it. Stall
is machine minus active. It includes unmeasured reasoning/commands, waiting and
idle gaps; the report does not guess their cause. Explicit `type: stall` events
with `time`, `finished`, `cause` explain only the inactive portion of that range;
the remaining stall stays unknown. Per-history clocks are reported separately;
the top-level clock includes both histories and is not the sum of their spans.

Concurrent independent snapshots of the same output folder can both observe the
same disk writes. Those aggregate disk totals are **unknown**; the report exposes
the observed sum and `disk_overlap_uncertain` rather than claiming unique growth.
The #491 sizing race remains a separate task. Clock and costs outside converted
completion rows remain unmeasured.

## Optional evidence and owner quality

A report must not turn missing provenance into a no-value judgement. Append
`type: audit` evidence rows through `step_log.append_row`, referencing a script
`run_id`. This API is evidence input, not a result inferred by the report:

- `script_equivalence`: a nonempty description of proof that identical inputs
  produce identical scripted output; or `downstream_consumers: []` together with
  `consumer_audit_complete: true` and nonempty `consumer_audit_evidence` proving
  that a complete later read/decision/artifact trace has no consumer. Either
  establishes `value_flag: no-value` and a removable candidate.
- `candidate: cheaper|removable` records a candidate without claiming no value.
- `quality: better|worse|same` is accepted only for a candidate with
  `quality_by: owner`. It records the owner's inspection of the built result.
  Otherwise quality is unknown for candidates and not requested for other steps.
  The report never supplies an automatic visual-quality verdict.
- `mechanical: true` plus `mechanical_evidence` can add explicit classification
  evidence. Ordinary attributed script commands need no extra annotation.
- `outcome: landed|failed|redone|no-op|observed` can record a known result.

Evidence updates are append-only. Omitted evidence fields remain unknown; later
rows update only supplied fields. These annotations do not allocate API tokens
to commands. For example, an actor correction and equivalence evidence can be
written after a verified fixture comparison; a report can then identify that
specific invocation as a removable candidate awaiting the owner's quality check.
