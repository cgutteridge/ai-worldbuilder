# ADR 011: Built layers stay done

**Status:** Accepted (2026-12-26, task #798).

## Context

A finished ground, trees, decor or labels layer was reopened by almost anything that came after
it: a feature landed or rebuilt, another layer, a plan-list, evidence or policy change, or a gap
in its build stamp. The queue then offered to build it again. Most of those layers still looked
right in the world, and rebuilding and reviewing them cost the owner time and tokens.

## Decision

1. A ground, trees, decor or labels layer that stands in the world stays done. Nothing that lands,
   fails or changes later makes it invalid, blocks another layer or queues it for redo. It reads
   done with a warning that says what changed. For ground the only warning is for features landed
   after it.
2. A built layer is rebuilt only when the owner agrees or a sherlock review decides it is needed.
3. A layer that was never built, was undone, or whose latest apply is unfinished or mismatched is
   not done.
4. The rule is applied when the journal is read. No journal entry is rewritten or added.

## Consequences

- A warning can stand for real damage, such as ground moved under a tree or a feature written
  through decor. `check` and `status` name the columns, and the owner or sherlock decides.
- `next` offers no `ground-redo` and no redo of a built layer. The redo commands are unchanged.
- `clear-dirty` records that the owner inspected a trees, decor or labels layer and drops its
  warning.
- Unbuilt work is unaffected: a layer still needs its planned features and generated ground
  before its first build.

This supersedes the stale-ground redo offer (tasks 285, 592) and the hard invalidation of trees
and decor (tasks 775, 781, 796 narrowed it).
