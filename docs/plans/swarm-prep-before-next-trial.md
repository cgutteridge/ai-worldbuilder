# Prep before the next swarm trial

Completed locally. Owner: Codex chat `01a22ca2-351e-75c3-a870-01d906094270`.
Scope: #468 supported suite waiting; #508 library test mapping;
#509 lightweight measurements; #510 reviewer/checkpoint/chat-ownership rules.
All four are non-builder tasks, merged and archived. No next trial, live-world
build, download or remote write ran. Stop point reached.

## Delivery and independent review

Reviewer selection: Codex on the current host, inherited default model/effort;
concrete API model ID unavailable. All reviewers used fresh read-only context.
Implementation remained single-owner and serial; test gates overlapped later
coding in separate worktrees. Full suites remained single-flight.

| Task | Branch (removed) | Approved implementation SHA | Local merge SHA |
| --- | --- | --- | --- |
| #468 | `task/468-suite-wait` | `0be565f0f91959847d5c069d34f13e8e8c9f14b4` | `3ba2eca92cc983443c6b2194408af58bdfd73d07` |
| #508 | `task/508-lib-test-map` | `8e910f5f2ff4f9434f439cf695bd6b42e8cb53fc` | `f23a46e2e65b2ba6b4724f919158bc69a03da869` |
| #509 | `task/509-run-metrics` | `6eb6b9c09395b6063fccbae8c21120308c077b7d` | `695be04180a691ec55a6b9a84a0ca2f3c7743821` |
| #510 | `task/510-prep-rules` | `f49499bcc5d1bf0792b25dc5e88f10583cff4595` | `1f444fbb72c59ccc7f90129b5de81b58d41a1d17` |

Reviewers: `prep_review468`, `prep_review508`, `prep_review509`,
`prep_review510`. Final verdicts: APPROVE, no remaining findings.
Coordinator main synchronizations were conflict-free; reviewed parents were
integrated without new manual code resolutions. Five implementation/fix commits
were audited: none changes `tasks/`.

The #509 reviewer initially approved `625e7104127b261c0fda0c168d2e36d023aed252`
with an unknown-username expansion finding. Coordinator treated it as an
acceptance blocker because optional tracing could prevent the command itself.
Fix round 1 guards resolution and verifies actual test execution plus preserved
exit 1; delta review approved the final SHA above.

## Behavior and checks

- #468 adds `run_tests.py --wait --timeout SECS` and bounded merge waits.
  Direct runs remain fail-fast by default. Hooks and merge gates queue on the
  flock itself; focused and parent-held runs keep their existing semantics.
- #508 maps colocated library tests, mixed script/library changes and shim tests
  located in libraries. Missing/deleted/ambiguous library tests conservatively
  force a full tip suite. Runner/hook forcing and bakeoff exclusion remain.
- #509 adds opt-in local suite/lock spans and role record/report commands.
  Unknown tokens/durations remain null; seeded actors expose missing reports.
  Internal test fixtures do not inflate the enclosing ledger. Concurrent append,
  timeout, incomplete-span and optional-tracing-failure cases are covered.
- #510 selects reviewers once, keeps fresh independent review and builder gates,
  bounds checkpoints and unrelated-worktree inventory, and adds optional
  `--chat-id` / `claimedChatId` lifecycle support. The actual owning chat was
  recorded on #510 before archival; cancellation/transfer/legacy retries and
  archival retention are covered synthetically.

Existing full-suite checks were retained. Successful receipts comprise five
full commit-hook runs, four full tip runs and four full main runs. Focused
checks also passed; skill generation reported 13/13 matching stubs.

Logs: `/tmp/prep-468-{focused,commit,merge}.log`,
`/tmp/prep-508-{focused,commit,merge}.log`, `/tmp/prep-509-{focused,commit,merge}.log`,
`/tmp/prep-509-fix1-{focused,commit}.log`, and
`/tmp/prep-510-{ownership,focused,commit,merge}.log`.

A public-CLI synthetic smoke check exercised role record -> focused cellmath
fixture -> report. It observed one focused suite, zero full suites and unknown
tokens for all three seeded fixture actors. Report:
`/tmp/prep-metrics-smoke-report.json`. This is validation, not a trial baseline;
no real LLM-usage dataset or serial comparison was collected.
Measurement usage: [engineering measurements](../engineering-run-measurements.md).

## Close

All four IDs are absent from the active tracker and archived with builder flags
preserved. Approved and merged SHAs are ancestors of main. Prep branches and
worktrees are gone. Main is clean; final sweep found no strays. Three verified
temporary task-input files were deleted; validation logs/report were retained.

Prep lock `prep-468-mapping-rules-metrics`, holder `codex-prep-20261130`, was
released after the final audit. No implementation, review or cleanup actions
remain. Starting the next trial requires a new owner instruction.
