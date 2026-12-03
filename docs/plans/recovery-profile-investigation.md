# Recovery profile investigation — task 544

The historical multi-minute recovery report remains **unreproduced**. A generated
journal with Southampton-scale history volume completed the actual recovery
function in 0.10–0.19 seconds under cProfile. This establishes a safe, repeatable
measurement loop; it does not establish the latency of the unfinished production
entry. No recovery behavior change or cache is justified by these results.

## Reproduction and safety

Run from the tool checkout, without selecting a world:

```sh
python3 scripts/profile_recovery.py --output /tmp/recovery-profile-new
```

The output directory must not exist. The script binds disposable world
configuration before importing world-dependent modules, generates valid journals
and content-addressed blobs through `CellRegistry`, and supplies `MemoryBlocks`,
flush and loader functions explicitly. It accepts no source journal, selected
world or live factory. Every scenario receives an independent copy of the
fixture. No production journal, unfinished entry, lock, block or evidence was
read or changed during this investigation.

The default fixture has 389 cells, 832 landed history builds, 1,120 inert review
notes and one ground build: **2,786 lines / 21,292,807 bytes** before each scenario
adds its interruption records. Each historical build carries 25,000 bytes of
inert metadata and writes 256 positions. Repeated builds of a cell use the same
plan and footprint. Recovery plans contain 16,384 positions. Journal line count
and metadata volume approximate the earlier snapshot; geometry is explicitly
synthetic, smaller and less diverse than the real world's full build history.
This is a representative history-volume fixture, not a captured production
replay or a claim to reproduce production ownership complexity.

Each scenario writes `stages.jsonl` and `recovery.prof`; `summary.json` records
fixture dimensions, wall/CPU totals and the slow-symptom verdict. Files remain
under the requested output directory for inspection. `--history`, `--cells`,
`--history-blocks`, `--plan-blocks`, `--metadata-bytes` and `--notes` vary the
fixture. Block footprints must fit one 128×128 cell. Generation/copying and
scenario setup are excluded from recovery timings.

The command exits 1 if any recovery exceeds `--slow-seconds` (default 120), and
0 otherwise. This provides a red-capable latency loop through the actual code
path. A unit test forces an extremely small threshold to check that failure
signal; it is not evidence that the reported slowdown reproduced. Unexpected
outcomes fail independently of the timing threshold. The redo scenario asserts
that both structure restores occur, the pending build is abandoned and the
pre-undo tree ownership and blocks return.

## Measurements

Measured 2026-12-03 on the task branch; one sequential fixture run under cProfile.
Artifacts: `/tmp/task544-representative-v2/`, command output:
`/tmp/task544-profile-v2.log`. Other desktop processes were active. A focused test
run overlapped fixture generation, not the intentionally profiled recovery
sections; no idle-machine latency acceptance is claimed.

| Scenario | Wall s | CPU s | Result |
| --- | ---: | ---: | --- |
| No unfinished entry | 0.100 | 0.099 | `none`; no flush or block read |
| Plan already present, dry run | 0.145 | 0.145 | `would-applied`; entry remains unfinished |
| Interrupted redo after landed undo | 0.191 | 0.190 | `rolled-back`; two injected structure restores |

Selected stage totals below are inclusive. Nested rows overlap, so do not add
`reconcile`, ownership and readback to estimate command duration.

| Stage | Matching plan wall / CPU s | Interrupted redo wall / CPU s |
| --- | ---: | ---: |
| Journal entries / initial fold | 0.088 / 0.088 | 0.085 / 0.085 |
| Ticket reconstruction | 0.014 / 0.014 | 0.011 / 0.011 |
| Reconcile, including ownership and readback | 0.042 / 0.041 | 0.048 / 0.048 |
| Ownership reconstruction | 0.0014 / 0.0013 | 0.0010 / 0.0010 |
| Planned-block readback | 0.011 / 0.011 | 0.012 / 0.012 |
| Earlier-owner readback | 0.0002 / 0.0002 | 0.0002 / 0.0002 |
| Restore pre-apply state | — | 0.014 / 0.014 |
| Restore pre-undo state | — | 0.014 / 0.014 |

The profiles show initial journal folding/JSON decode as the largest cost in
this fixture; neither that cost nor the separately measured ownership/readback
approaches the reported minutes. Memory flush/factory calls are effectively
zero here. That is a measurement of the substitute, not a bound on live I/O.
The first scenario also includes cold imports inside `open_registry`; subsequent
scenarios share imported modules, but each opens a fresh registry with empty
ownership/blob caches. cProfile and timing/logging add overhead. Fixture setup
warms filesystem caches, so these are not cold-disk measurements.

The diagnosis skill's reproduction/minimization gate has not been satisfied for
the original slow symptom. No ranked causal theory, optimization, or new fix
ticket follows from this non-reproduction. Larger geometry, sparse MCP readback,
server flush latency and real structure-loading behavior remain unmeasured.

## Timing a later authorized recovery

`site_recover recover` now accepts optional `--timings /tmp/recovery.jsonl`.
Use it only as an additional argument to a separately authorized recovery
command. A dry-run recovery can still flush and read live blocks; this task did
not run that command against a real world.

The append-only JSONL records contain stage starts and finishes, wall seconds,
process CPU seconds and exception outcome. Starts are flushed before work so an
interrupted command retains its last boundary. The stages cover total recovery,
registry open, journal entries, ticket reconstruction, reconcile, flush,
block-store construction, block readback and each rollback restore/flush. Normal
stdout and recovery decisions remain unchanged when timing is enabled. Timing adds no
file writes or clock reads without the option. Ownership timing is supplied by a
scoped harness wrapper around the actual fold; it is not a production cache or
an alternative ownership implementation.

On a later trace, a high `flush`, `open-block-store`, `readback` or restore wall
cost with low CPU distinguishes waiting on the injected/live boundary. High
`entries`/`ticket` CPU or reconcile CPU outside those boundaries identifies a
local-work region for a narrower profile. These are interpretation rules, not a
finding about the historical incident. Capture cProfile as well when authorized
if reconcile CPU needs to be split further into ownership/classification work.
Nested start/finish events can be matched by stage and stack order; repeated
readback/flush stages are intentionally separate calls. Process termination
without unwinding can leave a start without a finish.

## Verification

`python3 scripts/run_tests.py --only test_profile_recovery --only test_site_recover`
checks isolation from live defaults, three actual recovery outcomes, redo
ownership/block restoration, complete timing artifacts, CLI stdout/append
behavior, a failing-stage wall/CPU split and the opt-out's lack of clock reads.
No new tests read a world checkout. The existing recovery suite remains the
behavioral regression gate for lock ownership, failure handling and mask undo.
