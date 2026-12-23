# Token review of builds, 2026-12-23

Baseline for the tasks filed from this review. Saved because agent transcripts are deleted
after about 30 days. Measured from Claude Code transcripts dated 2026-12-01 to 2026-12-23,
one record per message id. No transcript text is kept here.

## Limits

- "Build" and "tool" sessions were separated by the commands each ran, so splits are approximate.
- Byte-to-token and image-token figures are estimates. Savings have not been trialled.
- No Codex session classified as a build. Deleted transcripts are missing.
- Journal and dry-run timings are one reviewer's reading of step logs and a profile, not re-run.

## Measured

| | API calls | Cache write | Cache read | Output |
| --- | --- | --- | --- | --- |
| Build, main sessions | 5,215 | 14.8 M | 958 M | 2.57 M |
| Build, subagents | 6,125 | 22.5 M | 709 M | 3.57 M |
| Tool, main sessions | 3,732 | 10.2 M | 755 M | 2.97 M |
| Tool, subagents | 2,235 | 14.3 M | 199 M | 1.86 M |

- First-call context since 2026-12-16: 75.7 k main, 50.3 k subagent. Re-reading it is about
  43 percent of build cache read.
- Context above 100 k is 47 percent of build main-session cache read (about 27 percent of all
  build cache read; overlaps the figure above). The largest sessions passed 500 calls and
  peaked at 366 k to 421 k.
- Build tool results total 21.7 MB: `rules/*.md` 3.0 MB, tool source read by agents 2.95 MB,
  registry 1.0 MB, skills 0.9 MB.
- `rules/feature-builds.md` (103 KB) was read 123 times across 53 transcripts, median 7 KB and
  up to 58 KB per read, 1.48 MB in all.
- 2,559 commands carried 2.4 MB of hand-written inline code (about 0.7 M output tokens, 11
  percent of build output) and returned 3.1 MB. 1,184 of them touched site specs.
- Images: 697, about 0.72 M tokens. Waiting and status calls: about 8 percent of build calls.
- Feature dry runs in one world's step logs since 1 December: 779, about 10 hours in all,
  median 32 s and 1 GB peak memory.

## Starting context (task 681, measured 2026-12-23)

First-call context is input plus cache write plus cache read of an agent's first API call.

Headless CLI (`claude -p`, 2.1.357, Sonnet 5.6, run from the repository, no-op agents):

| Agent | First call |
| --- | --- |
| general-purpose subagent (before) | 26,831 |
| `cell-builder` subagent (after), two runs | 11,505 |
| `cell-builder` plus the Skill tool | 20,758 |
| main session, for reference | 32,787 |

Desktop app, from transcripts since 2026-12-16 (medians): main 75.6 k (32 sessions),
general-purpose subagent 50.3 k (130). **The desktop figure with `cell-builder` is not
measured.** The CLI and the desktop app load different tools, so the CLI saving of 15.3 k
does not carry over as a number. Main sessions are unchanged by the agent definition.

`cell-builder` keeps Bash, Read, Edit, Write, Monitor, TaskStop, ToolSearch and both Minecraft
servers (names confirmed by the agent's own listing). It drops the Skill tool, which alone
with its listing cost 9.3 k. In 111 past build subagents, one used Skill (`snag`, now read
from its file), three used a browser and none used web search or fetch.

What fills the desktop first call, from the latest transcripts. Characters are counted;
tokens are estimates at about 3 characters each.

| Part | Characters | Tokens (estimate) |
| --- | --- | --- |
| Skill listing, 62 skills | 26.8 k | 9 k |
| of which built-in and user skills | 11.3 k | 4 k |
| of which `anthropic-skills` plugin | 10.0 k | 3 k |
| of which project skills | 4.4 k | 1.5 k |
| of which `cape-data-query`, `query-biosamples` | 0.8 k | 0.3 k |
| Deferred tool names (`minecraft_world` is 5.3 k) | 13 k | 4 k |
| Connector instructions (main session) | 9.6 k | 3 k |
| Instruction files (`AGENTS.md` is 6.6 k) | 8.2 k | 2.5 k |
| System prompt, main / subagent | 36.8 k / 3.2 k | 12 k / 1 k |
| Schemas of tools loaded up front | not in transcripts | most of the rest |

Owner settings that would cut desktop context for this project (not changed; no build subagent
used them, and no saving has been trialled):

- Connectors Claude Docs, Claude Data, Meetings and Microsoft 365: about 3 k in names and
  instructions, plus any schemas loaded up front (not measured).
- Artifacts: about 1.5 k in names and instructions, plus its publish tool schemas (not measured).
- Plugins `anthropic-skills` (about 3 k), `cape-data-query` and `query-biosamples` (0.3 k).
- iOS Simulator tool: schema size not measured.

## Suggested but not filed

Run the queue items that need no design (ground, labels, marker clear, post-raise prepare) from
one script instead of an orchestrator session, keeping the owner stop points.

## Not worth doing for token cost

Cutting images, or removing retired code and archived documents.

## Earlier work

[Cost audit plan](cost-audit-single-build-plan-2026-11-25.md) and its
[reference run figures](cost-audit-reference-run-tokens-2026-11-25.md).
