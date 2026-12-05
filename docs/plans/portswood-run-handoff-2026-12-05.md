# Handoff to Codex: Portswood Road run as one feature (world work)

Status when handed off (2026-12-05): the four builds in the way are undone and the combined Papa John's row is live and liked. The Portswood run has no plan yet. Nothing from this handoff is committed in the tool repo. The world repo has uncommitted undo bookkeeping.

The owner is short on Claude tokens this week. Codex does the orchestration, commands and reasoning. Every step where a model interprets place evidence (the designer read, a hand-written or repaired spec, a roof-zone fix) runs through command-line Claude, not through Codex's own judgement. See [Model steps through command-line Claude](#model-steps-through-command-line-claude).

## Goal

Turn the shops along Portswood Road between two owner-chosen ends into one feature plan (max 20 buildings per feature, a few features if there are more). Then apply it, ask the owner to look in game, and record the verdict.

## The stretch

Two ends, read from the owner's player (spectator mode, nothing moved):

| End | Block position | Yaw / pitch | Where, in words |
|---|---|---|---|
| First | 6515.3, 36.3, -4628.3 | -37.5 / 42.9 | North end, between the shop row and the dark ground, a little beyond the combined Papa John's row |
| Second | 6472.1, 38.5, -4547.4 | -114.8 / 60.8 | South-west end, beside a brick shop gable, grey road to the right |

Never give coordinates to the owner; describe places in words and landmarks. Note the owner's position before any move (`mc_player`), so it can be restored.

Footprints within about 30 blocks of the straight line between the two ends, ordered from the first end (way id, shop, plan today):

| Order | Way | Shop | Plan today |
|---|---|---|---|
| outside | 160630507 | British Heart Foundation | `w160630507` built (journal 3002), keep |
| outside | 160630485 | Card Factory | `w160630485` built (journal 3000), keep |
| 1 | 113615216 | Roebridge (greengrocer) | none |
| 2 | 160637249 | The Salvation Army | none |
| 3 | 160637262 | Scope | was `w160637262`, undone |
| 4 | 160637248 | Viceroy | was `w160637248`, undone |
| 5 | 160637245 | Betfred | none (the plan named `w160637245` covered way 160637256, see below) |
| 6 | 160637265 | Mountbatten | none |
| 7 | 160637268 | Coffee#1 | was `w160637268` (house build), undone |
| 8 | 160637280 | Naomi House Children's Hospice | none |
| 9 | 160637276 | KFC | none, 8 blocks off the line |
| 10 | 160637260 | Pepe's | none, 9 off |
| 11 | 160637251 | Day Lewis Pharmacy | none, 7 off |
| 12 | 160637253 | Golden Touch (`building=yes`) | none, 11 off |
| 13 | 160637256 | Charcoal Grill Burger & Kebab Bar | was `w160637245`, undone |
| 14 | 160637272 | October Books | none |
| excluded | 149814015 | Admiral (`building=yes`) | none, 29 off the line, not part of the run |

That is 14 buildings in the run. An earlier chat message said 16; the correct count is 14 (the list above includes two outside the ends and Admiral is off the line).

Not yet verified: that the 14 touch in one run on one side of the street. Several sit 7 to 11 blocks off the line (KFC, Pepe's, Day Lewis, Golden Touch, Charcoal Grill). Before trusting the list, run `typology_spec.py --bbox` with `--no-read` (free, no model call) and read `row_reason` / grouping, or use `lib/journal/cell_features.py` grouping, to see how many separate touching runs the 14 form. One feature per touching run, max 20 each.

## What is already done (world state)

- Combined row `w149814006` (11 shops of the Papa John's run) is landed (journal 3041). The owner looked and said "It looks great." Do not touch it.
- Four builds undone at the owner's explicit yes, deferred-groups consent given for those undos only: `w160637245` (was entry 2116), `w160637248` (2997), `w160637262` (2995), `w160637268` (2787). `landed_build_seqs` is empty for all four.
- Cells 50,-36 and 51,-36 were prepared (`prepare --apply`). The old four plan ids are still in the cell plan as unbuilt features; a new combined plan over the same ways may be flagged. Check with a dry run; if a leftover plan blocks readiness, dismiss it with an honest reason (`cell_registry.py dismiss-feature <cell> --feature <id> --reason "superseded by combined Portswood run plan"`) after the owner agrees.
- Deferred groups the owner accepted for the earlier apply, still unbuilt and unplanned: 2 houses on Brookvale Road (cell 50,-36) and 17 houses on Tennyson Road (cell 51,-36). Each new apply or undo may ask again; consent is per action (see Owner questions).
- Task #555 (tracker) covers building this into cell prep properly: combined feature plans for runs of touching non-houses, cap 20, no redo of built plans. The Portswood run here is the manual trial of that idea and is world work, not part of #555.

## Method that worked on the Papa John's run

1. Generate a combined spec: `python3 scripts/typology_spec.py --world southampton-build --ways <way ids...>` (stdout is JSON: `specs[0].spec`). The per-building read (one designer ask per building, cached in `worlds/southampton-build/instance/row-read-cache`) is on by default. Do not pass `--fascia-read` without the owner's OK (it fetches street imagery).
2. Name it. A plan id for a touching non-house run is `w` plus the lowest way id in the run (the tool uses the lowest ref). Set `spec["name"]` to it and write the spec to `worlds/southampton-build/site/builds/<name>.json`. Set `modifies` to any earlier plans it replaces.
3. Home cell: the cell with most footprint columns. Count columns per cell (`cellmath.cell_of`) or use `lib/journal/cell_features.py`. For the Papa John's run it was cell 50,-36 (689 columns against 663).
4. Register the plan in the cell journal: open the registry (`cell_registry.open_registry()`) and call `cell_registry.note(reg, (tx, tz), 'plan_feature', '<label>', '<plan id>')`. That is what `propose-features --record` does for a candidate. Without it `require_feature_ready` refuses with "no cell plan".
5. Dry run: `python3 scripts/feature_build.py --world southampton-build site/builds/<name>.json`. Read the readiness block, the closed-roof check and the per-building evidence lines. Fix readiness gaps with the `clear:` commands it prints (`prepare --cell X,Z --apply`).
6. Undo first anything that must be erased, apply under the lock, read back:
   `python3 scripts/site_apply.py --world southampton-build run --owner <name> --task "<what>" -- python3 scripts/feature_build.py --world southampton-build site/builds/<name>.json --apply`
7. Ask the owner to look in game; their visual verdict is the only judgement. Record the verdict in-session.

## Known problem: closed-roof gap

On the Papa John's run, the read gave Papa John's one roof zone and `feature_build` refused the combined spec (`closed-roof check failed`, 64 columns at roof level 26). The old live spec had three roof zones for that building and passed. The guard has no override flag; it raises on dry run and apply.

If the new run hits the same refusal, the order of preference is:

1. Fix the read or the spec (roof zones for that building) through command-line Claude, per the model-steps section. Prefer a fix in the tool that made the spec; never hand-edit one building's spec unless the owner asks.
2. Only with the owner's explicit say-so, apply with the guard reported but not enforced. This is what was done for the Papa John's run, with a one-off script (no repo change), and the owner accepted seeing the gap in game. Script, `apply_row.py` in a scratch directory:

```python
import sys
sys.path.insert(0, '<repo>/scripts'); sys.path.insert(0, '<repo>')
import script_env  # noqa
from active_world import set_world
set_world('southampton-build')
import feature_build as fb
from feature_roof_closed import closed_roof_lines
def report_only(gaps):
    if gaps:
        print('closed-roof check BYPASSED by owner request:\n' + '\n'.join(closed_roof_lines(gaps)), flush=True)
fb.guard_closed_roof = report_only
fb.run(sys.argv[1], do_apply='--apply' in sys.argv[2:], overwrite='--overwrite' in sys.argv[2:])
```

Run it through `site_apply.py run ... -- python3 apply_row.py site/builds/<name>.json --apply`. Ask the owner first; a bypass that is not requested is a weakened gate.

## Model steps through command-line Claude

The designer ask in the read step already shells out to `claude -p`: `lib/builds/designer_ask.py` builds the command (`claude -p --model <m> --effort <e> --tools '' --strict-mcp-config --no-session-persistence --system-prompt ... --input-format stream-json --output-format stream-json --verbose`) and returns exact token use. Running `typology_spec.py` from Codex therefore already spends Claude tokens through the CLI, not through Codex. Use that path for every model decision:

- Read step: `typology_spec.py` (designer `claude-opus-5-5-low`, from `config/build-roles.json`). Cost seen on the Papa John's run: about 4.9k to 5.4k tokens and about $0.05 per building, 11.6 s each, about $0.48 and 55k tokens for 11. Estimate for 14 buildings: roughly 70k tokens and about $0.65, less where reads are cached (cache key is image bytes, prompt and designer id).
- Builder-role work (writing or repairing a spec from evidence, roof zones, a `needs_designer` building): call `designer_ask.ask(png, prompt, role_id='claude-sonnet-5-5-medium')` or the same `claude -p --model claude-sonnet-5-5 --effort medium` command line. Resolve the roles with `python3 scripts/build_roles.py --world southampton-build resolve --tool codex --builder claude-sonnet-5-5-medium --block`. The designer and builder are the same model in that run, so it is one session that still names design then build; do not skip the evidence table.
- Codex does only the non-model work: listing, grouping, journal notes, dry-run reading, the lock-wrapped apply, git. Never substitute another model family for a model decision.
- A single row-level ask (one mosaic for the whole row) was prototyped and not adopted: 4.7 times fewer tokens and 4.5 times faster, but only 74 percent field agreement with the per-building reads, with roof-colour drift and "bay" fronts on 10 of 11. If tokens are the limit, a batch of 3 to 4 buildings per ask at native resolution is the untested middle path; try it on a copy of the read, not in place.
- Record per ask the model, effort, tokens, measured method (the CLI's usage fields), elapsed seconds and verdict in the findings.

## Owner questions

Follow [owner confirmation](../../rules/owner-confirmation.md). Ask in chat, one question per decision, with the exact scope.

- A deferred-groups question (`OWNER_QUESTION ... apply-deferred-groups`) needs a real owner yes per action. The builder never answers for the owner and never sets `UNATTENDED`. The earlier yes covered only `w149814006` and the four undos above. Its proceed command sets `AI_WORLDBUILDER_CONFIRMED_DEFERRED_PLAN=<plan>` for that one invocation.
- Keep the current build intact while a question is pending; check readiness and deferred groups before any undo.
- Ask before: undoing any further build, dismissing a leftover plan, bypassing the roof guard, any imagery fetch, committing the world repo.
- Visual and place judgements are owner-only.

## Check before starting

1. `python3 scripts/which_world.py` names `southampton-build` as the open save. The world lock is free (`site_apply.py` prints who holds it).
2. `landed_build_seqs` for `w149814006` is `[3041]` and empty for the four undone plans; the two outside builds (`w160630485` 3000, `w160630507` 3002) are still landed.
3. `python3 scripts/ship_branch.py sweep` for unmerged branches (see AGENTS.md). Task #554's worktree and the untracked `docs/plans/554-hedge-hue-lidar-handoff.md` belong to another thread; leave them.

## Rules that apply

Fix the tool that made the spec; never hand-edit one building's spec unless the owner asks. No coordinates in messages to the owner. Claude voice rules apply to commit messages and docs: no first-person pronouns. Tracker edits happen on `main`, committed at once (ADR 005). World repo commits are `world: ...` on `main`. Do not commit or push without the owner asking.

## Open follow-ups

- Owner look at the new run, then the verdict on whether a guard or read change is needed for the roof gap (task #555 notes carry this question).
- Commit the world repo changes from the undos and any new plan, with the owner's go-ahead.
- Optionally save any new lesson to memory (see `combined-row-plan-trial`).
