# Audit detail

Brief remains the default. It writes the existing script and `llm` summary
rows without any audit fields or detail files. Select audit explicitly **before
the build**, in the world that will receive its logs:

```sh
python3 scripts/step_log.py --world WORLD level audit
python3 scripts/step_log.py --world WORLD level
python3 scripts/step_log.py --world WORLD level brief
```

The middle command displays the current level. `--world` is required, including
for reads; these commands never infer a world from cwd or the selected-world
pointer. Settings live at `worlds/<world>/config/step-log.json` as
`{"level":"audit"}` or `{"level":"brief"}`. Missing, malformed or unknown
settings use brief. Reads create nothing. Setting a level replaces the settings
file atomically under the shared step-log lock. Commit it with the world files.
`step_log_audit.get_level(root)` and `set_level(root, level)` are the equivalent
library interfaces for an already established world root.

Both levels keep the same brief summary schema. Audit adds a sibling detail
file: `feature/ID.jsonl` gets `feature/ID.llm.jsonl`, and `world.jsonl` gets
`world.llm.jsonl`. Synchronous Stop/SubagentStop hooks copy detail after brief
ingestion, before transcript teardown. Turning audit on later cannot guarantee
that earlier transcripts still exist. It does not recover missing transcripts.
No image or place is judged by this process.

## Rows and measurements

Each `schema: 1`, `type: llm_turn` row describes one usage-bearing native API
message, including thinking-only calls. `turn` is its one-based API-call index
in that transcript snapshot; `prompt_turn` is the parser's human-prompt index.
A native `message_id` is the durable identity. A copied or resumed transcript's
`transcript_id` is provenance, rather than another billable call.

Rows contain the native `model`, `stop_reason`, four native token counters
(`input_tokens`, `cache_creation_input_tokens`, `cache_read_input_tokens`,
`output_tokens`), assistant `time`/`finished` in UTC ISO format, and the brief
row's `actor`, `agent_id` and `session_id`. Unknown counters/timestamps are null;
there is no token estimation or conversion from harness totals.

`tools` contains each recorded tool's `id`, `name`, explicit `command` (Bash or
other command-bearing tools), `files_read` (explicit Read/view-image inputs),
`finished` (the result timestamp in UTC ISO format), and
`result_size_bytes`. A missing result is null, rather than zero bytes.

Result size is the length in bytes of the **original** merged tool-result
blocks serialized as canonical JSON: sorted keys, compact separators, literal
Unicode encoded as UTF-8. This includes tool-result wrappers, text and base64
encoding overhead exactly as represented by those blocks; it is not network
traffic, decoded image size, or the smaller persisted reference size. Result
content itself is not copied. Split records merge distinct content blocks and
results before measurement. Lone Unicode surrogate code points are JSON-escaped
before UTF-8 sizing, so malformed text does not discard other turn details.

Usage-free calls produce no extra row or token count. Their recorded tools
are retained under `pending_tools` on the last completed call in the snapshot,
with their own `message_id`. They describe incomplete transcript state, not
additional billable API calls. A transcript with no completed calls produces
no detail rows. Placement uses the last completed call in the whole snapshot,
including when only some missing rows are being repaired. Committed rows are
not rewritten: a later snapshot may retain the same pending tools on its new
last completed call, with the same native IDs.

## Image references

`images` contains references for inline user images, nested tool-result images,
assistant image blocks and image attachments. Each reference records:

- `source`: an explicitly recorded path/URL, or null when no file source exists;
- `location`: transcript path plus `#records/INDEX/JSON-LOCATION`; INDEX is the
  zero-based assistant/user/attachment record index retained by the parser;
  JSON keys escape `~` as `~0` and `/` as `~1`;
- `producing_command`: the matching tool command when known, otherwise null;
- `size_bytes`, `sha256`, and `status` explaining the measurement.

Embedded base64/data-URL images are decoded only in memory: size and SHA256
cover the decoded bytes. They use transcript location and, when known, the
actual producing command. They never acquire a guessed source filename.
Recorded local image paths are stream-hashed without modification; relative
paths require a recorded cwd. Only regular files are opened for hashing, with
a 32 MiB read limit. Larger files have `status: file-too-large`, null hash,
and their observed stat size. A file that grows past the limit while reading
has null size too, because its full size is unknown. Non-regular files have
`status: non-regular-file` and null size/hash. A Read tool's explicit file path
may supply the source of its image result. Sizes and hashes for file references describe the
file **at ingestion time**, so embedded bytes are preferable when the
transcript contains them. Remote URLs are retained as references and never
fetched. Missing files, invalid base64, unsupported encodings and unresolved
relative paths have null size/hash and an explanatory status.

Incoming user/attachment images attach to the next completed call. Tool-result
images attach to the call that invoked that tool; this records the producing
operation rather than claiming another API charge. Images from usage-free
tools remain metadata on the snapshot's last completed call. Repeated native
split records are deduplicated; distinct tools, distinct image positions and
distinct user-record IDs retain their own references even when their bytes
match. User records without native IDs count as separate occurrences.

No image bytes or base64 are persisted. Known embedded payloads and image
data URLs are removed from retained metadata too, including producing commands.
Invalid image payload strings are not used for substring replacement in other
metadata, because short strings could corrupt unrelated IDs and tool names.
Raw message text, thinking blocks and full tool results are not retained.

## Replay, interruption and lifecycle

`write_audit(ingestion)` consumes the hook's post-ingestion result. It checks
native message IDs across all available scoped world histories, including
archived detail, under the same canonical lock order as brief ingestion.
Repeated, resumed and concurrent hooks add no duplicate detail rows. A brief
summary committed before an interrupted detail write can be repaired on the
next hook, even when no new brief IDs are written. The durable brief row picks
the detail destination; a later inferred route cannot move that history.

Detail is an append-only snapshot, like brief usage. Once a detail row is
committed, later modifications to that native message's content/results do not
rewrite it. Hook I/O failures remain nonblocking and can be retried while the
transcript remains available.

Purge and redo roll both existing siblings while holding the common log lock:
`ID.reset-SEQ.jsonl` and `ID.reset-SEQ.llm.jsonl`. A repair after a roll writes to
the archived sibling belonging to the original brief summary. Brief-only and
empty logs create no detail files. If detail was rolled before an interruption
and another hook appends to the still-current brief history, retry merges the
new detail into that same archive by native ID before rolling brief.
Refine appends; aliases and dismissal keep their existing histories. World
logs are never automatically rolled. Report
readers exclude every filename ending in `.llm.jsonl`, including archived
siblings, so detail adds no duplicate summary cost.

Synthetic tests use temporary worlds/transcripts, including parallel hooks
and rolls. A read-only aggregate acceptance check against the saved reference
run extracted nine hashed embedded-image references across eight of its 27
agents. No source transcript, decoded image, or private fixture was retained.
