# Dirty layers after a feature rebuild

Owner request (2026-12-17): rebuilding a feature must not force regeneration of the
cell's trees and decor. Flag them "maybe done but dirty" and let the owner decide.

## Today

`CellReadiness.check` (`lib/journal/cell_readiness.py`) marks a trees/decor layer
current only when its landed build's `meta.readiness_revision` equals the cell's
present revision. A new or rebuilt feature moves the revision across its cells
(`docs/cell-readiness.md`, "Effective completion"), and a successful trees
generation invalidates decor. Consequences:

- `complete` goes false for the cell.
- `registry_verify.check_readiness` raises an ERROR ("inputs stale or legacy unvalidated").
- `registry_next` queues the layer, so `burn` and the cell orchestrator regenerate it
  with nobody choosing to.

## Wanted

A third layer state, **dirty**, between current and invalid:

- Landed content is kept and counts as done. The registry records the cause
  (for example `feature <id> rebuilt`) and the revision it was built against.
- `status` / `check` list each dirty layer with its cause and the ready-made redo
  command. `verify` reports a WARN, not an ERROR.
- `next`, `burn`, overnight and orchestrator runs never regenerate a dirty layer.
  Only an explicit owner `redo` / `refine` does (same stance as stale ground:
  "offered, never started automatically").
- Regenerating trees makes decor dirty, not invalid.
- Dirty clears when the layer is regenerated, or by an explicit owner verdict
  command ("inspected, fine") that re-stamps the layer to the present revision.

## Stays hard-invalid

Where the layer would be physically wrong, keep today's invalidation:

- a ground redo that changes heights under the layer;
- changed evidence (evidence revision moved);
- legacy layers with no input identity at all.

Only the "feature new/rebuilt" cause, and the trees-to-decor chain, soften to dirty.

## Open questions for the task to settle

- Can a feature rebuild overwrite trees/decor inside its footprint? If so the dirty
  cause must say so, and `check` should show which trees/decor overlap the footprint.
- Where the dirty marker is stored (journal entry meta vs a new note kind) and whether
  that is a journal schema change needing migration (ADR 004).
- How `next` reports a cell whose only gap is dirty layers: complete-with-warning, not
  queued.

## Acceptance

- Synthetic-fixture tests: feature rebuild leaves trees/decor landed, cell reports
  dirty with cause, `verify` WARN not ERROR, `next` does not queue it.
- Ground redo and evidence change still invalidate hard.
- Trees regeneration marks decor dirty.
- Owner clear-dirty command and regeneration both clear the flag.
- `docs/cell-readiness.md` updated; no change to existing completion semantics for
  worlds with no dirty layers.
