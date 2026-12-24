# Designer and builder roles

Every **feature**, **trees**, or **decor** place task must name which model
**designs** and which model **builds**. Lidar ghosts are mechanical
(`lidar_ghost apply`) and do not use these roles.

## Defaults

Tool-repo defaults: [`config/build-roles.json`](../config/build-roles.json).

```bash
python3 scripts/build_roles.py --world <world> show
python3 scripts/build_roles.py --world <world> show --block
python3 scripts/build_roles.py --world <world> resolve --tool cursor --builder composer --json
python3 scripts/build_roles.py --world <world> resolve --tool cursor --builder composer --block
```

Add `--element house|feature|ground|trees|decor` to a `--block` command to
print the reading list for the orchestrator, designer and builder. The lists
live in `lib/builds/build_roles.py`.

`show` prints one line. `show --block` (and `resolve --block`) prints the
multi-line brief to paste into an agent prompt: both models, who applies, and
the hand-off.

Override per task (orchestrator / redo prompt). When the tool matches the
config tool and designer is omitted, the config designer is used. When the
tool differs, omitted designer equals the builder so both roles stay named
without borrowing another host's models.

## Behaviour

| Situation | What happens |
| --- | --- |
| Designer id ≠ builder id | Two sessions: designer writes the evidence table + hand-off (no apply); builder is sole `SITE_OWNER` apply owner and does not redesign from scratch |
| Designer id = builder id | One session that still names both roles: evidence table first, then apply |
| Ghosts / ground ghost frontier | No AI roles — scripts only |

Hand-off artefacts:

- Non-house features → `site/builds/<name>.json` via `scripts/feature_build.py`
  ([feature-builds.md](feature-builds.md))
- Houses / terraces → house/terrace build path as today
- Trees / decor → evidence table, then `trees_layer` / `decor_layer` apply
- House and feature specs are read and changed with `scripts/site_spec.py` (`show`, `set`, `schema`;
  [commands](feature-builds.md#viewing-and-editing-specs))

## Draft first for houses and shops

The designer of a house, terrace or shop corrects a generated draft instead of
writing the spec from nothing:

```bash
python3 scripts/typology_spec.py --world <world> --ways <way ids> --write
```

- Writes to `site/builds/` and never places blocks. It prints spec names,
  `needs_designer`, warnings and summary lines; `--full` prints everything.
- Where the planned feature has another name, give the spec and its file that
  name.
- It refuses to replace a spec file. Add `--out <new directory>` to draft beside
  an existing one. `--replan` overwrites built feature plans' recorded specs
  ([feature-reads.md](feature-reads.md)).
- Keep the image reads (no `--no-read` or `--no-street-read`). Check the draft
  against the evidence, fix what is wrong and add what it lacks, including the
  questions below. Under `UNATTENDED` the reads need `--read`: pass it only when
  the run's model limit covers the designer model named in the notice.
- Hand-write a spec only for a building listed under `needs_designer`, or a
  feature that is not a house or shop.

## Designer questions (from aerial / street level)

The designer already reads aerial and street-level evidence before writing the
hand-off. Fold these into that pass — they are not a separate step:

House, terrace and shop designers start from the
[generator draft](#draft-first-for-houses-and-shops).

For opt-in prepared feature frames, use the [feature designer brief and read
handback](feature-builds.md#opt-in-prepared-street-frames-before-designing-a-feature)
before spec writing, including manual specs, non-shops and multi-building features.
Keep one primary and an explicit target identity/read outcome per building.

- Storeys, wall material, openings and door type (as today)
- **Facade plan with entrances** ([feature-builds.md](feature-builds.md)).
  Write `facade_plan` per label. The brief lists every portal on the footprint
  with its position and photo when it has one — those are inputs, not a build
  stage. For each portal: place an entrance (face, leaf count, door block,
  `awning_like` or covered area, steps, `floor_offset` against outside ground)
  **or** declare it unresolved with `provenance.unresolved_reason` (shared
  provenance schema). Record `provenance.source` / `confidence` /
  `evidence_ids` on every entrance. No portal register? Still add entrances
  from street-level photos (`photo_read`). Unresolved entrances stay in the
  plan and show on the cell view via their `cell` / `cells`.
- **Glazing on every exposed face.** Write window rows only under
  `facade_plan[label].faces[face].glazing`. For each face with exposed wall (`N`/`S`/`E`/`W`), one row per
  storey the street photos and aerial show. Do not stop at the frontage.
  Where no evidence shows a face, copy the nearest face you did read and say
  so in the spec `notes` (e.g. "E copied from N — no street view"). Dry run
  lists every exposed face/storey glazed share and marks missing faces
  `no evidence read` ([feature-builds.md](feature-builds.md)).
- Roof form, colour and material — check the lidar profile before calling a roof flat
  (`scripts/roof_read.py` segments a building's roof volumes from lidar, asks the designer one image
  question and records per-source trust flags; see [feature-reads.md](feature-reads.md))
- Industrial chimneys: photo/spec diameter, taper and height; hollow open stacks are weak lidar targets. Use lidar only as a rough check, never to flatten them.
- Edge on the roof? what block? outer only or steps too?
  Default **none**: leave `roofs[label].edge` out unless the aerial (or a
  street-level cap) shows a parapet, coping or flat overhang fringe. When set,
  `{block, where: outer|all}` — `outer` skips zone steps; `all` edges every
  step ([feature-roofs.md](feature-roofs.md),
  [evidence-order.md](evidence-order.md)).
- **Roof and facade detail** ([building-review.md](building-review.md)). From
  the aerial sheet, list plant rooms, vents, louvred vents, skylights, solar
  panels and lift overruns that read at street scale; from street photos, list
  drainpipes, signs, ledges and fascia bands (entrance `awning_like` /
  covered area lives on the facade_plan entrance, not as a free-floating
  detail). Write each into the spec `details` table (`kind`, `at`, `size`,
  `source`; facade rows need `face`). Heights of large roof plant from lidar;
  XY from the aerial / photo. Omit `details` (or leave it empty) only when
  none are visible — say so in `notes`.

The closed bake-off used these same defaults on `open` when `--designer` was
omitted. Hybrid scoring and the ghost baseline stayed bake-off-only. That
experiment is historical
([bakeoff/PROTOCOL.md](../bakeoff/PROTOCOL.md)).

## Guard refusals and what a builder may change

The offline plan step (`feature_build.build`, `house_build.build`) runs the same
door-frame and roof-ridge guards as the live apply (`site_kit.guard_door_frames`,
`guard_roof_jogs`), with the same refusal text (feature and house builds; layer passes such as trees/decor/ground only meet the guards at the live apply). The designer must get a clean
offline plan before hand-off; a refusal there is the designer's to fix.

If a guard still refuses in the builder's live dry run or apply:

- The builder may change **only the refused element** (the door and its
  jambs/lintel, or the ridge that jogs). Nothing else in the designer's plan
  moves; anything wider goes back to the designer.
- Record it in the hand-off artefact (the `site/builds/<name>.json` spec or the
  house/terrace/layer hand-off) and in the task notes: which guard, which
  element, what was changed, and why the offline plan did not catch it.
- A real exception (free-standing door, genuine offset roof) is an explicit
  `allow_unframed_doors` / `roof_jog_ok` reason, never a silent edit.
