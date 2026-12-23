# Clear ground's own leftover blocks from protected doorways

Follow-up to [doorway headroom](ground-refresh-door-clearance.md) (#666, I-105 / S-194).

## Problem

#666 keeps ground out of a landed feature's doorway column, so a refresh no longer fills the opening. It also never clears one: a block an earlier ground pass put in the two-block clearance stays, still owned by that ground plan. Measured 2026-12-23 after the redo of 49,-44 (seq 4044): the three Hartley openings still hold concrete from ground seq 3512.

A journal scan of all 24 cells with landed ground found five such blocks: 49,-44 (three), 48,-45 (one) and 48,-44 (one). It covers only doorways `landed_doorway_sills` recognises.

## Routes ruled out

- Undoing ground first restores ghost concrete in two of the three openings.
- The two Hartley-area buildings have no replayable builder record.
- A separate feature patch makes the cell's ground stale and leaves the tool fault.

## Wanted

When ground is planned for a cell, a solid block in either clearance position above a recognised doorway sill is set to air if this cell's own ground plan currently owns it and the live block still matches the journal. Report the count.

Leave alone: the sill and its support; positions owned by a feature, trees, decor or another plan; masked positions; unowned blocks; a live block that differs from the journal; ordinary columns. The doorway column stays excluded from surfacing.

## Acceptance

Synthetic fixtures through landed feature, landed ground and the ground planner: a leftover is cleared and the sill kept; an already clear doorway plans nothing; another owner's block, an unowned block and a drifted live block are untouched; after the clearing pass lands, a second plan writes nothing there. Dry and live entry points share the behaviour.

World check, separately authorised: preview and refresh ground in the three cells, read back the five positions, then the owner checks the doors. Approach grade stays out of scope; most openings will sit one block below the ground outside.
