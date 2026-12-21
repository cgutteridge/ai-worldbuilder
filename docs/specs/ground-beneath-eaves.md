# Surface outdoor ground beneath house eaves; keep tree and decor clearances

Status: owner-agreed scope, implementation pending. Priority: medium. Complexity: m. builderTask: false. blockedBy: [].

## Problem and evidence

The ground-ring issue (I-096) was reopened by the owner after grey/black strips appeared beside house walls beneath overhanging roofs (S-192, cell 52,-43). The earlier Grosvenor report (S-173, cell 53,-41) was confirmed fixed and must retain that verdict. The completed task Keep minor roof overhangs outside a feature's ground footprint (#576, merged at 03cf30f435749a34dd8ad5ea20691abe2e5c17b5) already implemented a ground-footprint/written-extent distinction; this task follows up the new regression rather than repeating that work.

Read the issue and both snag records in worlds/southampton-build/registry/issues.json, their referenced images, and the saved highfield_52_m43_ground-dry-report.json and ground-result.json under that world's verification/site/. The saved dry report has structure-build exclusions near the reported view and also reports 46 below-overhead-feature columns. In current ground_layer.plan_cell, the roof exception is limited to the immediate ring outside settled mapped footprints, plus mapped bridge/tunnel candidates. These facts identify an existing partial implementation, not a proven cause of S-192. The exact affected columns, ownership, terrain height and reason for exclusion still need to be established. Do not assert that every black strip, or every house, has the same cause.

## Owner decision, 2026-12-21

Use the building's occupied ground footprint for ground exclusion, separately from its full written extent. Walls and floors occupy the building's ground; a minor roof overhang does not reserve the outdoor terrain beneath it. The ground pass surfaces that outdoor strip up to the wall using the normal ground evidence and material rules. Every roof block remains feature-owned for collisions, readback and undo.

This is a narrow ground repair. Trees and decor retain their current feature-collision and clearance rules; surfacing the strip grants neither pass additional placement permission. Do not change roof shape, stretch walls to the roof edge, invent a perimeter material, add a feature-to-ground request protocol, or switch the build order. No new persistent footprint schema or journal migration is planned; report evidence before broadening that scope.

## Deliverable and scope

Establish why the reopened example escapes the existing repair using saved records and read-only ownership/terrain measurements as needed. Capture that cause in a generic synthetic regression fixture, then correct the existing feature/ground integration with the smallest supported change. If the record instead shows stale output or a different cause with no tool defect, record that finding and the required world follow-up rather than adding a speculative repair.

Primary paths: lib/layers/ground_layer.py, lib/layers/layer_common.py and their colocated tests. Investigate the actual ground-footprint inputs: OSMIndex and lib/journal/cell_features.py:settled_footprint_columns; ground_layer.plan_cell currently derives a one-column fringe from those inputs. The separate _feature_ground_plan helper in lib/journal/cell_journal.py serves layout invalidation; do not assume ground already consumes that derived occupied footprint. Existing integration in lib/builds/house_build.py or lib/builds/feature_build.py may change only if the reproduction requires it. Journal changes require evidence and a scope decision before proceeding. Read lib/layers/trees_layer.py and lib/layers/decor_layer.py to preserve their protections; changing their placement policy is outside scope. If correcting an eligibility rule, replace the conflicting old branch and update its tests/docstrings rather than layering another workaround. Update docs/adr/010-layered-pass-decisions.md only if its existing eaves wording needs clarification of the ground-only exception.

## Acceptance

- Record the measured cause and uncertainties. If a tool defect is reproduced, add a synthetic fixture that fails before the repair and passes afterwards, distinguishing this regression from the completed repair. Otherwise record the measured cause and required world follow-up; no failing fixture or landed-fix claim is required. Keep coverage of the earlier repaired case. The repair-specific acceptance checks below apply when a code repair is warranted.
- With terrain evidence present, eligible outdoor ground beneath minor eaves receives its normal classified material up to the wall. Exercise the real surface probe selecting the roof, not a mocked surface already below it.
- Preserve walls, floors, foundations, roofs, intentional feature air, occupied interiors, water, live obstacles, railway/structure reservations and conservative missing-evidence behavior. Ground writes never replace a protected feature position.
- Preserve tree and decor protections: a trunk cannot grow through an owned roof; leaves cannot replace feature blocks; an item refused by the existing decor clearance remains refused after the ground change. Use existing focused suites plus a targeted regression where a touched helper is shared; do not broaden placement policy.
- Run focused ground and affected builder/helper tests and the normal tool-repository review/merge checks. Tests use synthetic inputs; no model interprets place evidence into a build design or performs a representative build trial, so builderTask is false.
- Later world check for the reopened house-ring report (S-192): after a separately authorised ground refresh at the photographed Ripstone Gardens frontage, supported ground reaches the walls beneath the eaves; grey/black ghost strips are gone, and roof, walls, entrances and neighbouring features remain intact. This is a future owner check, not an acceptance claim made by the engineering task. The earlier Grosvenor report (S-173) stays fixed.

No live apply, undo, rebuild, place-spec hand edit or visual verdict belongs to this task. Log the landed repair on the ground-ring issue with a check for S-192; the later world rebuild waits for that repair. If no repair is warranted, log the evidence instead without claiming a landed fix.

Task draft independently reviewed by /root/review_eaves_task on 2026-12-21. Applied the requested conditional no-defect acceptance and corrected footprint-source references; no pending duplicate or blocker found. Diagnosis remains required, so follow the documented stretch gate before dispatch.
