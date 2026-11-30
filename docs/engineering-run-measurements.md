# Engineering-run measurements

Opt in with one local JSONL file per engineering run. No selected world, account
or service is required. Set this environment in each participating command and
child session (a shell export does not configure separate agent tool sessions):

```sh
export AI_WORLDBUILDER_RUN_METRICS_FILE=/tmp/engineering-run.jsonl
```

`run_tests.py` records suite starts/completions, elapsed seconds and failures.
The shared full-suite lock records wait starts/completions, including timeout
and fail-fast outcomes. `ship_branch.py` uses that same instrumentation with
purpose `merge`; its child suite inherits the lock and does not charge a second
wait. Full-suite counts include every actual hook/tip/main run; no check is
removed or reused by these measurements. Fixtures and their child commands
are excluded from their enclosing ledger, while tests may explicitly opt into
their own disposable ledger.

At dispatch, seed a `record` row for each expected coordinator, worker and
reviewer, using its actual identity and omitting unavailable measurements.
At role completion, update that actor with only measurements available from
the host. If an actor fails without a report, its seeded unknown row remains:

```sh
python3 scripts/run_metrics.py record --role worker --actor AGENT_ID --task TASK_ID \
  --elapsed-seconds 120 --tokens 1234
python3 scripts/run_metrics.py record --role reviewer --actor REVIEWER_ID --task TASK_ID
python3 scripts/run_metrics.py record --role coordinator --actor CHAT_ID --elapsed-seconds 300
python3 scripts/run_metrics.py report
```

These numbers illustrate syntax, not expected usage or a run baseline. Omit
`--tokens` or `--elapsed-seconds` when unavailable: the ledger stores null and
the report keeps it unknown. `--file PATH` can replace the environment setting
for record/report. A later report for the same role, actor and task replaces
that actor's earlier report in the summary; distinct fixers use distinct actor
identities. Token totals remain null until every reported actor has known
tokens and all three roles have reports. A known subtotal and missing/unknown
coverage are shown separately; no transcript or account scraping is attempted.
Use per-task counts only when the host supplies them; record a session aggregate
once without `--task`, rather than charging it to each task.

Reports count observed commands only. `observed_span_seconds` is the interval
between recorded events, not proof of the whole run's duration. Concurrent
role durations are inclusive; do not add them into wall time. Killed commands
leave incomplete spans with unknown durations. Orphan ends are surfaced.
Malformed ledger rows fail with a line number rather than becoming zero work.

Append locking preserves complete rows across worktrees. Optional tracing
errors warn without masking command failures; explicit `record` returns 1 if
it cannot append. Preserve the ledger through close, alongside the handoff's
reviewed SHAs and check logs. Running synthetic measurement checks does not
authorize launching another trial.
