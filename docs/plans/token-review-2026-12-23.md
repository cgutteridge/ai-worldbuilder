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

## Suggested but not filed

Run the queue items that need no design (ground, labels, marker clear, post-raise prepare) from
one script instead of an orchestrator session, keeping the owner stop points.

## Not worth doing for token cost

Cutting images, or removing retired code and archived documents.

## Earlier work

[Cost audit plan](cost-audit-single-build-plan-2026-11-25.md) and its
[reference run figures](cost-audit-reference-run-tokens-2026-11-25.md).
