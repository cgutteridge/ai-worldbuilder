# Parade handoff, 2026-11-30

For the next session continuing the Portswood Road parade rebuild (task #461). Written at the end of a long
session that fixed the roof material rule, then four door fixes, and rebuilt Papa John's four times.

## Where things stand

**Owner verdict:** Papa John's (plan `w149814013`, cell 50,-36 crossing into 51,-36) looks good: roof great,
shopfront and door good. Recorded in the notes of #461. The owner has not yet looked at Chaiiwala or any other
shop of the parade.

**Merged to `main` this session (all closed in the tracker):**

| Task | What it did |
| --- | --- |
| #483 Roof material: the image read decides the family | `row_read.roof_colour_step` keeps the designer's image-read family; measured aerial colour only confirms or flags (agree or disagree, unsure line). `roof_read.cast_gain` corrects the aerial colour cast against bare neutral ground in the crop. Dry-run lines list read family, measured colour, agreement. |
| #511 Door flush with the glass | Squared short fronts. **The squaring has since been removed by #514**: it pushed the ground floor a block proud of the wall above. `build_evidence` still counts a door on a squared line outside the footprint. |
| #513 Door panel on the street edge | A closed door panel hugs the block edge opposite its `facing`. `_set_door_leaf(inward=True)` writes the shop door facing into the building so the panel sits on the street edge. `entrance_approach.entrances_from_blocks` reads an inward-facing door correctly using the footprint. |
| #514 The owner's door framing rule | See below. |

**The owner's door rule (built in #514, drawn as overhead plans with the owner):**

- Each side of a door, at both door layers, needs a non-air framing block: directly beside the door, or on the
  diagonal at the panel's side.
- Solid block below; solid block or bottom-half slab above; air in front and behind.
- Inside-corner blocks at every step of a stepped front stay empty (no corner glass anywhere).
- Panel edge: street edge first; inner edge only when it alone frames both sides; if neither does (a mixed step),
  street edge plus glass beside the door on the side that lacks a frame.
- Code: `lib/builds/feature_facade.py` `_dress_shop_front`, `_frame_shop_door`, `_door_framed`, `_glaze_beside`;
  `lib/site/site_kit.py` `door_frame_issues` now accepts the diagonal frame for **every** door (house doors too).
- Known nits left open: `_glaze_beside` only guards the calling leaf's layers; the off-footprint jamb-to-glass
  conversion matches any off-footprint block of the wall material; registered-door jamb cleanup only happens through
  the glaze loop; mixed north and south fronts count as one axis.

## The live world

- Open save: `southampton-build`. Check with `python3 scripts/which_world.py`. The game must be open for the
  Minecraft MCP tools and for `reapply_feature --apply`; the owner closed it once by accident.
- Papa John's was rebuilt with `python3 scripts/reapply_feature.py --world southampton-build --apply --owner <name> w149814013`
  with stdin `y` four times. The rebuild asks twice whether to go ahead with 21 deferred houses
  (Brookvale Road, Portswood Road, Tennyson Road; no plans recorded). The owner confirmed that on 2026-11-30; ask again
  for a new rebuild, and never use unattended mode to skip the prompt.
- The apply needs both cells registry-ready: full `prepare` on 50,-36 and 51,-36 was run this session. Stale ground
  in 50,-36 is offered, never run automatically.
- The tool hops the owner's player to load chunks and puts them back. Note the position before any move you make
  yourself, and never put coordinates in messages to the owner (words and landmarks only).
- Readback of the last apply: 2,675 positions verified, 0 mismatches. A live scan at the front shows glass, door
  (facing east, panel on the street edge), an empty corner block, one forward pane.

## Specs

- The parade specs were regenerated with `typology_spec.py --bbox 6400 -4608 6655 -4481 --replan --write` using cached
  reads only (no new designer asks). `--replan` wrote the plan-recorded specs straight into
  `worlds/southampton-build/site/builds/` even with `--out` pointing at scratch. This overwrote uncommitted edits to
  `w122706794` and `w122706795`; their earlier content is lost.
- Not committed in the world repo (about 969 changed files, mostly rebuilt site pages). Commit only the parade specs
  if asked.
- Papa John's lost the hand-entered lime fascia colour; it returns only through the street-photo fascia read (#475,
  opt-in `--fascia-read`, needs the owner's OK before it fetches frames).
- Five buildings had no cached read and fall back to lidar only, so their roof comes from measured colour alone:
  149816367, 33831064, 1480342683, 166024531, 166029807.
- Hand edits of these specs are not wanted: fix the tool that made the spec (owner rule).

## Open work, in the order I would take it

1. **Chaiiwala row next** (owner's call; not started). Rebuild one shop first (Chaiiwala is `w122706795`, hotpot
   `w122706803`), ask the owner to look, then the group. Same protocol as Papa John's: dry run, readiness gates, site
   lock via `reapply_feature --apply`.
2. **Street-photo read** (#512, builder task, medium): door style and fascia colour from each building's own
   street-level frames. Needs the owner's OK to fetch frames. The class door is oxidized copper, so a matching door is
   luck; the owner wants each building's door to match.
3. Issues: I-066 (door built in front of the wall) has a fix logged for S-124 and S-143 (Papa John's) and is waiting
   on S-125 and S-129 (Chaiiwala) and S-144 (per-building door style). I-059 S-142 (fascia colour) waits on #512.
   I-064 roof snags S-092 and S-119 (Papa John's) were praised by the owner but the issue also holds Chaiiwala snags
   S-111 and S-120. The issue tool only records a verdict once every snag is covered, so the owner's confirmations
   are held in the notes of #461.
4. Other parade tasks still open: #506 terrace ridge, #502 roof_read slicing, #462 stair rule as default, #503 mass
   shapes (design first), #507 street-photo design (design first). Open issue I-073: building walls read one storey
   too low.

## Process notes

- Code goes on `task/*` branches and ships with `python3 scripts/ship_branch.py merge <branch>` after tests and a
  read-only reviewer. Tracker and docs edits go on `main`.
- The pre-commit hook runs the full suite (several minutes). Run commits in the background and confirm with
  `git log` that the commit actually landed; one commit was refused by a failing garden test this session.
- Another session rewrote `tasks/index.json` from an older copy once (commit `5d574db`) and dropped two new tasks.
  After any other session's tracker commit, check `git log -- tasks/index.json` and `node scripts/tasks.mjs tree`.
- `main` is ahead of `origin/main` by six commits at the time of writing, including another session's work; nothing
  has been pushed since the #514 merge.
- Live writes go through `reapply_feature --apply`, which holds the site lock across undo and rebuild. If the undo
  has run and the rebuild stops (for example on the deferred-houses prompt), the recorded builder is gone from the
  journal and the rebuild must be run directly with
  `python3 scripts/feature_build.py worlds/southampton-build/site/builds/<plan>.json --world southampton-build --apply`
  under `scripts/site_lock.py ... run`.
- Owner working preferences are in the project memory: name issues and tasks by title first; say where things are
  in words and landmarks, never coordinates; one question at a time with a yes default; record verdicts at once.
