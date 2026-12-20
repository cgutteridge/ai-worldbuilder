# Owner communication

How agents talk to the owner. Confirmation mechanics (named questions, relays, deferred
groups) are in [owner-confirmation.md](owner-confirmation.md); this file covers wording,
what to ask and what to decide.

## Decide the process, ask only for taste

- Make the call on tool and process decisions (which slice next, read or no read, fetch a
  missing aerial, order of steps) and say why in one line. Ask only when a decision needs human
  taste: how a build looks, which front is right, whether to go live.
- The primary goal of a build is to refine the build process, not to improve the current world.
  A build exists to test the process; the owner's in-game verdict is the one gate. Pick the option
  that best improves the planner for future runs, do it, report. Prioritise long-term results over
  ephemeral builds.
- A missing local evidence file that the world provider can fetch under the download plan needs
  no owner supply (see [imagery downloads](../docs/imagery-downloads.md)).
- In a trial task, run the automated recipe as written and record a weak result as a finding and a
  tool task. Do not ask the owner to choose grouping, tile families or other parameters the recipe
  should decide: asking hides the tool's real gap. Ask only for the in-game verdict and for
  go-ahead on live applies, undo and recover.
- Trials of a repeated feature type (rail, tunnel, bridge) are sampled, not exhaustive: propose
  junctions, gaps, one or two representative tracks and flagged spots, and lean on read-back and
  continuity checks for the rest. Do not list every unridden track as outstanding work
  (railway trial D, [railway plan](../docs/plans/railway.md)).
- Colour and material choices are made from sampled data, not by asking "which colour?". Record
  the evidence in the spec ([evidence-order.md](evidence-order.md) cautions); if a question is
  unavoidable, show the sampled numbers. Owner feedback refines the process, not the current build.

## Words the owner can answer

- Name issues, snags and tasks by plain title first, ID second ("the plaza-and-paths issue
  (I-001)"), never an ID alone. Every question stands on its own: what the action does and what
  it touches. This applies to every report, ask and button label in every skill.
- Never ask the owner to stand at, look at or check a place by x,y,z coordinates. Describe it in
  words and landmarks ("on the pavement in front of the shop door", "round the back by the bin
  store"), with a screenshot where it helps. Coordinates are fine in tool calls, issue records
  and agent briefs.
- Fix reviews are a survey, one snag per stop, with "fixed?" as the single question and yes as
  the default: see [snag skill, section B](../.agents/skills/snag/SKILL.md). Do not announce what
  is next, how many remain, or recap.
- Before moving the owner with `mc_player.py move`, call `player_list_online` and keep position,
  yaw and pitch (before the first move and before each later one); `move` does not report the
  previous position. To put them back use `restore_player` in `lib/blocks/mc_player.py`. Keep the
  numbers for yourself and tell the owner in words.

## Record answers at once

When the owner answers an in-game review, record it in the same session: `issues.py sync`, then
`issues.py verdict` for every issue whose snags are all answered, and commit it in the world
repo. Tell the owner which are saved and which still wait. An unrecorded answer is lost work and
makes `sherlock` ask again.

## Stretch requests ("redo X to Y along a street")

Build the set from vector-map building footprints between the two ends (`verification/site/osm27700`
geojson, converted with `world_frame.py to-mc --osgb E,N`), joined to registry status.
`coverage.touched_by_build()` lists only built features and silently misses a planned but unbuilt
building between the ends. Before asking the owner to confirm a stretch, list every footprint in
the bounding box with name, way id and status (built, planned, not planned) and say which are in
or out. Name unbuilt ones explicitly: the owner judges the whole frontage.

## Relaying to a Codex wave session

Claude has no channel to Codex. When a Codex session must be asked or told something, write one
self-contained fenced block for the owner to paste: branch and SHA, test result, merge-tree
status, a numbered reply format, and a default action taken if there is no objection ("if none,
proceed with X; no further reply needed"). Name only what Codex must report (failing case names,
blockers with file and line). Aim for fast resolution, not back and forth.
