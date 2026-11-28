# Agent costs and script attribution

The repository's `.claude/settings.json` installs synchronous command hooks for
`SubagentStop` and main-session `Stop`. Both run `scripts/step_log_hook.py` with
the event JSON on stdin; the existing commit guard remains in place. There is
no actor environment variable. The hook emits no decision and does not continue
or block the agent. I/O and incomplete-input errors are nonblocking diagnostics.

[Claude Code's hook reference](https://code.claude.com/docs/en/hooks#subagentstop-input)
documents `agent_id`, `agent_type`, and `agent_transcript_path` for
`SubagentStop`; `transcript_path` identifies the parent session. The main
`Stop` event uses `transcript_path` and records actor `orchestrator`.
Synchronous execution retains costs before teardown. Transcript retention is
finite, so the hooks run during normal production use rather than requiring
later manual extraction.

## Explicit world scope

Automatic routing requires an executed Python script command with an explicit
`--world NAME` or `--world=NAME` argument naming an existing checkout. Shell
commands are tokenized without execution; quoted Python snippets, echoed
examples, substitutions, pipelines and ambiguous shell syntax provide no world
evidence. Cwd, the selected-world pointer and historical configuration never
select a world. Named world directories must resolve directly under the shared
`worlds/` catalogue.

Each API call gets one route, using the script writer's feature/layer/cell
rules. Multiple targets in the same world put that call in `world.jsonl` once.
Conflicting worlds or invalid explicit world arguments leave the call unscoped.
A subagent's thinking-only calls inherit its one unambiguous transcript target
(or world scope when that world has several targets).

For automatic main-session hooks, scope is confined to each human prompt and
its response. User records containing only tool results do not start a new
prompt. A later tool-engineering review with no world-bearing command stays
unscoped, even if earlier prompts built a world. Complete orchestrator coverage
for prompts with no world-bearing command requires an explicitly scoped hook
command, for example:

```sh
python3 "${CLAUDE_PROJECT_DIR}/scripts/step_log_hook.py" --world WORLD --cell TX,TZ
```

Optional `--feature ID` and `--layer ground|trees|decor|label` establish the
default target for otherwise unscoped calls in that explicitly selected world.
Commands that name a different or invalid world remain unscoped. Hook stderr
reports counts of new logged calls, unscoped calls and actor tags; unscoped
cost is unavailable, not zero.

## Rows and replay

Brief `llm` rows use the shared step-log writer and contain:

- `actor`, `agent_id` (null for the orchestrator), `session_id`, `model`;
- `api_calls`, `input_tokens`, `cache_creation_input_tokens`,
  `cache_read_input_tokens`, `output_tokens`;
- `transcript_id`, a stable SHA256 of canonical path/session/agent identity,
  and the `message_ids` counted by this row;
- `time`, `finished`, `wall_seconds`, and `load`.

There is one row per model and destination for each newly seen message batch.
`wall_seconds` spans that batch's assistant-record timestamps: it is machine
span, includes gaps between calls, and is not active command time. Separate
delta batches do not measure gaps between stops. `load` is measured when the
hook writes, not retroactively during model execution.

One assistant API call can be split across several records with the same
message ID. The parser uses the last usage-bearing record, while retaining
every distinct content/tool block and matching tool results. Incomplete JSON
records are ignored; missing transcripts produce no writes. Calls without
usage wait for a later complete record.

`step_log.transaction(root)` serializes scanning and appending against normal
writers and log rolls. Existing `llm.message_ids`, including rows in rolled
logs, are the durable checkpoint across transcript identities; `transcript_id`
is provenance only. Repeated, resumed and concurrent hooks add
only new message IDs. There is no separate cursor that can advance without
the cost row. A committed row remains authoritative if a partially written
transcript later repeats its usage or gains another content block.
When the transcript explicitly scopes calls to several worlds, those world
locks are acquired in canonical order and existing message IDs are checked
across their histories before any new row is appended.

Append-only actor rows contain `type: actor`, the script's `run_id`, `actor`,
`agent_id`, `session_id`, `transcript_id`, `tool_use_id`, and `time`. They join
to script rows by `run_id`, including after a log roll; original script rows
remain unchanged. Tags are appended to the current log for that script's
target, even when its script row is in rolled history.

Attribution requires normalized command and cwd equality and a script interval
fully inside the tool-call start/result interval. Python interpreter versions
and absolute/relative script paths normalize; argument order and values remain
exact. Simple `cd ... && command` and nested `site_apply ... -- child` commands
are supported. Missing results, repeated matching runs, competing matching
tools, or matching commands in available sibling/parent transcripts leave the
actor `human-or-unknown`. Background completion without a matching tool-result
interval also remains unknown. Another actor's existing tag is never replaced.
Pending sibling calls remain competitors even before their usage is recorded;
a missing result leaves their possible execution interval open-ended.

## Parser and audit seam

`lib/site/step_log_transcript.py` exposes `read_transcript(path)` and
`record_hook(payload, worlds_dir=..., world=None, feature=None, layer=None,
cell=None)`. Parsing alone performs no world reads or writes.

`Transcript.calls` contains one `Call` per message ID, with `model`, `usage`,
merged `content`, matching `results`, `started`/`finished` timestamps, `cwd`,
`stop_reason`, and human `turn` number. Results map each tool ID to full
tool-result blocks under `content` and its `finished` timestamp. `records`
retains assistant/user/attachment records for audit extraction, avoiding large
repeated API-request blobs. Nothing prints or commits raw transcript material.
`pending_calls` retains usage-free calls for conservative ambiguity detection
without counting them as completed API calls.

`record_hook` returns an `Ingestion` with the parsed transcript, stable
`transcript_id`, chosen `routes` for all scoped message IDs, newly `written`
message IDs and actor-tag count. `scripts/step_log_hook.py`'s `main` returns
that result after brief ingestion. A future audit writer can use this boundary
and independently deduplicate detail, including repairing a previous detail
write interrupted after its brief cost row landed.

Synthetic temporary-world tests cover scope isolation, split content, replay,
resume, partial input, actor ambiguity, rolled history and concurrent processes.
The saved reference's 27 agents match 429 calls, 884 fresh input tokens,
1,824,159 cache-creation tokens, 27,275,213 cache-read tokens and 104,368 output
tokens. Its orchestrator matches 225 calls, 580 fresh, 850,755 cache creation,
43,712,214 cache read and 150,510 output. The comparison reads transcripts only
and retains aggregate counts; reference transcripts are not test fixtures.
