# Shop and terrace recipe gaps: task 556

Tool changes use synthetic fixtures only. No place spec, world block or owner
visual verdict is changed by this task. Each numbered item follows task 556.

| Item | Disposition | Recipe behaviour or remaining work |
| --- | --- | --- |
| 1. Missing shop tag | Fixed with an explicit evidence choice | `signs[label].shopfront: true` selects the commercial shop recipe on commercial/civic premises, including offices. `false` disables dressing; omission retains tag defaults. Use the building's own street photos. Classification and names do not imply display glazing. |
| 2. Cloth and diagonal awnings | Fixed for explicit facade details | `details.awning_like` accepts an exact `material`, positive `depth` and adjacent wall-anchor `path`. A stepped path follows a diagonal frontage; the common `face` is the outward projection. Use separate details for a corner changing direction. Entrance covers keep their existing recipe. No automatic awnings. |
| 3. Missing doors on stepped/diamond plots | Deferred until combined-run evaluation after #555 | Existing placement requires an exposed wall with interior behind it. A combined footprint can change those candidates. Do not relax framing/approach guards before testing combined plans; independent flat/shop entrances still need their own resolved entrance rows. |
| 4. Diagonal/corner windows and neighbour walls | Deferred until combined-run evaluation after #555 | Two-column treads still lose corner glazing under the current pier rule; explicit evidenced `corner_glazing` remains available. Retain structural corner/entrance protection. Combined plans suppress internal faces; compare intended/selected counts on the affected faces before changing the window policy. No claim that #555 closes these losses. |
| 5. Zoned `floor_min` | Fixed | Raise local building floors below the minimum and the storey/window reference. Keep higher terrain, outside DTM and absolute lidar roof heights. Does not translate roofs or force a single floor on sloping ground. |
| 6. Party-wall glass and boundary roof details | Deferred until combined-run evaluation after #555 | Exposure currently sees this plan's ownership, so independent neighbours can still acquire party-wall windows. Combined plans can remove those internal faces. Shared roof-detail authorship still needs an explicit owning label and supported roof footprint; do not invent ownership or overwrite another feature. |
| 7. Domestic stacks and unfitted roofs | Stacks fixed; roof selection already supported, existing-spec repair deferred | Explicit chimney diameters 1 and 2 form solid domestic stacks; larger stacks keep their hollow/tapered geometry and roof-support guard. No implicit stacks. Generated pitched feature roofs already default to `stairs: fit` (`typology_spec._default_roof_stairs`, #472); older hand specs must request it. Check the named roofs after #555 before changing shared roof geometry. |
| 8. Independent-spec eave/ridge/parapet seams | Deferred to #555 plus subsequent owner review | #555 owns grouping/registration/replan for touching non-houses. It is in progress independently. Grouping is not proof of aligned roof heights: preserve per-building reads and verify the resulting combined spec. No rebuild of existing plans is authorized here. |

The remaining items depend on evaluating combined plans, not on eight separate
street-specific patches. Keep them visible in this recipe record; task 556's
completion criterion permits a deliberate deferral with a reason. Representative
AI build trials are separate builder work: reassess `builderTask`, use the
configured Claude designer/builder roles, and establish runner access/budget
before dispatch. No Codex substitute and no stronger model without approval.

Owner: Codex chat `01a24652-0a47-78d1-9ad3-6434410387c3`.
Branch/worktree: `task/556-shop-terrace-gaps`,
`/Users/cjg/Projects/ai-worldbuilder/.worktrees/task-556`.
Runner gate: task 556 `builderTask: false`; Codex/default eligible.
Claude is reserved for actual model build work, which is not part of these
synthetic code checks. Reviewer: fresh independent host default, normal diff.
Measurements: `/tmp/task-556-metrics.jsonl`; unavailable usage stays unknown.
