# Feature reads: roof volumes and typology rows

Image and lidar reads that propose or generate specs. Topic file of [feature-builds.md](feature-builds.md); read that core file first.

## Read step: roof volumes for one way

`python3 scripts/roof_read.py --world <world> --way <map way id> --out <dir> [--ask | --answer <file>]`
reads one building and writes four files under `--out` (refused under `site/builds`): the rotated aerial
crop the designer sees (`read-<way>-crop.png`, street at the bottom, plot band in white, volumes in
yellow), the question (`-prompt.txt`), the read with trust flags (`read-<way>.json`) and a
`feature_build` spec proposal (`-proposal.json`). It never edits a world spec; copying the proposal into
`site/builds/<planned id>.json` is a designer's choice. No new spec keys: the proposal uses `zones[label]`
`regions` and `surface: "fit"`, `roofs[label].stairs: "slope"` (pitched), `roofs[label].finish: "carpet"`
(when a volume inside the way is flat on a zoned pitched roof) and `volumes[label]` (a volume beyond the
way whose height rests on lidar).

- Volumes come from the lidar profile along the plot axis (street end first): flat, ridge across the
  plot, slope along it, falling across it, hip. A wall step between volumes is split between them; mass
  beyond the way is kept only when it joins the way. Each volume's form is a `roof_surface` fit (or the
  profile kind when no clean shape fits), eave and top from the fit, storeys from the eave
  (`terrace_body.storeys_from_eave`, per volume, so a low front or rear wing no longer drags the body).
- `--ask` makes one designer-model call (`config/build-roles.json` designer, through the CLI with no tools)
  with the crop and a short lidar table; the answer labels each volume's form, roof type, hidden or not,
  storeys when visible, and bay, dormer or none at the front. Token use is measured and stored in the
  read. `--answer` replays a stored answer (an agent's own read of the crop, or an earlier call).
- Trust, per volume and attribute (height, form, colour, storeys, front): each source is `agree`,
  `disagree` or `silent` against the chosen value, with `rests_on` and the flags. Lidar is degraded when
  its roughness (mean distance to the 3x3 median of the volume's own columns) is above 0.45 m (clean roofs
  about 0.1 to 0.3 m), or a flat reading spreads over 1.5 m; the image when leaf green covers over 25% of
  the volume, it is under 0.6 of the local roofs' brightness, or the model says hidden. Green plus a row
  disagreement makes smooth lidar suspect. The row speaks only when both neighbours' columns at the same
  position agree within 1 m. Map tags check the main volume only (`building:levels` its storeys,
  `roof:shape` its form family). Storeys come from the lidar eave, except where no roof surface fits the
  volume: its low percentile may be a lower range or garden clutter, so a higher `building:levels` or else
  image count wins when the lidar top reaches it (flagged `reads as a low part`). A volume beyond the way
  with leaf green over more than 25% of it is not proposed. Fallback order: lidar (height, form), the image (form, colour), the row, the
  land-use class default. A value resting on one source is flagged (`height rests on lidar alone`).

## Row read: typology specs read each building on its own

`python3 scripts/typology_spec.py --world <w> --ways ...` reads each requested building of a commercial
(feature) row and each requested house roof by default. A footprint pulled in only because it touches a
requested one gets no new read: it takes an earlier run's cached read (no ask, no download) when the cache
still matches its present evidence, and keeps class or district defaults otherwise. A spec holding a building
on defaults is named `<name>_partial_<requested ways>` (a hash stands for more than three) and its notes list
those ways; it is a draft with no cell plan, so request every way of the row for the complete, plainly named
spec. A box request reads the buildings with columns inside the box, and `--replan` reads every way the built
plan covers. The brief report's `read_scope` line lists the ways reused and the ways left on defaults, and any
reused way whose cached shop front could not be replayed (no saved street frames), which loses that read until
the way is requested again. `lib/builds/row_read.py` loads that building's lidar and aerial, runs the
read step above with **one designer ask per building** (the `config/build-roles.json` designer, no
hard-coded model) and writes its own storeys, roof kind (`pitched` or `flat`), roof material and, for a
pitched roof, `zones[label]` (`surface: "fit"`, regions) and `volumes[label]` into the spec. Nothing is
copied from a neighbour or the district default where the read has an answer.

- A touching run of shops is one spec whatever recipe each building takes. A terrace-body shop (lidar
  eave and ridge) and a plain feature shop that touch are joined by `typology_spec` into one `feature_build`
  spec named for the lowest map ref, the id cell prep gives the combined plan; each building keeps its own storeys
  and roof form. A run of body shops only, with no reader, stays one `house_build` body spec. A house row is
  never joined to shops. A house row joins only outlines that share a wall (touching block columns are
  not enough; mapping slack is a 0.2 m gap or 0.25 m overlap, so wider gaps or overlaps up to about 0.5 m are ambiguous and mostly
  read as detached). A footprint wider than the class `body.max_span_m` is never drafted as a terrace-house body, and the roof read applies no dormer or bay rule to it. Ordinary non-house buildings join across `building` tags; civic/transport
  buildings and landmarks stay separate. A generic `building=yes` member attached to a run of one known
  commercial or industrial class takes that class with a recorded note, retaining its own geometry,
  storeys and roof evidence. A generic building alone still needs a designer.
  Each positive street-photo customer-front check supplies that building's own cardinal front;
  unverified buildings keep the mapped run vote. A corner run can therefore have several fronts.
- The mapped front is the nearest street. Back lanes and footpaths (`service`, `track`, `footway`, `path`,
  `cycleway`, `bridleway`, `steps`) give way to an ordinary street in reach unless under half its distance.
- A feature building with no street face gets one drafted front entrance, on its own front (without it
  the builder places no door). A class borrowed from the attached run brings no shopfront glazing or awning.
  Both are low-confidence defaults to check against evidence.
- Houses stay on `house_build`: their own read supplies roof kind and colour, while the house storeys,
  geometry, shared terrace ridge and party-wall chimney recipe stay in the house builder. Each image roof
  type (look) uses its catalogue family throughout the run, consolidating alternate family names for the
  same look without a measured-RGB decision. Different image-read roof types keep distinct tiles.
  `evidence_reads[label].roof_colour` records `source`, final `family`, the original `read_family`, `look`
  and supporting evidence. House roof colour comes from the image read only; measured aerial colour
  never supplies it. A missing or unusable family triggers one additional cached designer ask; if still
  unresolved, the report says `roof family unresolved` and records the retained class/district default.
  Missing imagery makes no ask. `--no-read` skips house and shop reads.
  Under `UNATTENDED` the reads (house, shop and street) are skipped unless `--read` is passed; pass it
  only when the run's model limit covers the designer model the notice names. `--replan --write` there
  needs `--read` or `--no-read`.
- A box selection keeps the complete touching house row. `outside_selection` lists every house with
  columns beyond the box, its `outside_columns` and `total_columns`, and whether it is fully `outside`
  or `crosses edge`. The generator therefore reports houses drawn across cell edges rather than
  silently extending the requested cell.
- Commercial rows on the terrace-body path become `feature_build` specs when read (a per-building `zones`/
  `volumes` body, not a `house_build` body spec); `--no-read` skips the read and restores the `house_build`
  body spec (class and district defaults, as before). `--read-cache DIR` sets the cache
  (default: the world's `instance/row-read-cache`, not committed).
- Asks are cached by building, plan table, image bytes and designer id; a re-run with the same plan and
  image costs nothing. Failed asks are never cached: a call that errors, or whose answer a step rejects
  (`ctx.ask(..., validate=fn)` raises before the answer is stored, e.g. text the read cannot parse), is asked
  again next run; its cost is still reported.
- Unsure or missing evidence is said, not hidden: no aerial over the plot means no ask and lidar plus the
  class default (`no aerial image over the plot`); a failed ask means the same; an unreadable building keeps
  its class default (`read unavailable`). The trust flags of the main volume (`height rests on lidar alone`
  and the like) are listed as `unsure`.
- The full report (`--full`) gains `reads` (per building: status, fields with value, `rests_on`, flags and evidence,
  asks with model, effort, tokens, cost, elapsed seconds and `cached`, unsure, patch) and `read_summary`
  (one line per building and a total of tokens, dollars and seconds actually spent).
- **Commercial roof material from measured aerial colour**: `row_read.roof_colour_step` (after the read, no
  extra ask) takes the mean aerial colour over the building's main-volume roof pixels and picks a family with
  `roof_material.pick_from_colour(rgb, slope)`. The pick overrides the type-derived `roof_material` (kept when it
  already is the pick, or the runner-up of a weak pick) and is written as `fields.roof_material` (value,
  `rests_on` `image (measured colour)`, flags, evidence with the rgb, distance and what it replaced) and the
  patch `roofs[label].material`. Skipped, and said in `unsure`, under leaf cover or deep shadow. One colour per
  building, not per roof zone (zone levels are only known when the builder runs).

  **Palette** candidates for the colour pick: [algorithm notes](../docs/feature-build-algorithms.md#aerial-palette).
- **Runs built one plan at a time (`split_runs.py`)**: cell prep combines only unbuilt touching shops, so a
  run built singly stays split. `python3 scripts/split_runs.py --world <w> [--cell tx,tz] [--json]` is read-only: it lists
  touching ordinary non-house runs across building tags whose members sit in different landed plans (`split`) or one plan beside unbuilt shops
  (`partial`), and proposes one combined feature per `split` run (cap 20, id the lowest ref). A proposal names the one-way
  plans it would replace (`replaces`), unbuilt shops that join (`joins`) and builds it leaves alone (`left_alone`:
  several-way plans, plans from other builders or without a recorded spec). It records nothing; applying one means
  undoing those plans and building the combined spec, with the owner's yes per run. Plans the owner approved are
  never replaced: list each in the world's `registry/approved-builds.json` as
  `{"plans": {"<plan>": {"reason": "...", "date": "YYYY-MM-DD"}}}` (member state `protected`, shown under
  `left_alone`; only on the owner's word, never inferred from closed issues). A missing file protects nothing; an
  unreadable one is an error.
- **Rebuilding a row from a regenerated read (`--replan`)**: a rebuild (`reapply_feature.py`) re-lays each
  existing plan from *its own* recorded spec, so a combined row spec under a new name is never built (the cell
  plan has no such feature). `python3 scripts/typology_spec.py --world <w> --ways ... --replan` matches every
  way to the built `feature_build` plan that covers it (`lib/builds/plan_specs.py`, from the registry's recorded
  builder spec) and emits one complete spec per plan, named for the plan. Several-way plans keep every
  building's own read and label tables together. Selecting one member with `--ways` expands to all ways
  of that plan. An incomplete regeneration refuses before replacing any files. Dry run lists
  `plan_summary` (plan, ways, storeys, roofs, stairs, replacement file) and `plans_skipped`
  (other builders, conflicting claims or missing specs, with the reason).
  With `--write` each replaces its plan's recorded spec file (git in the world repo is the record); ways with no
  plan stay one row spec under `--out`, which still refuses to overwrite. Then each plan is an ordinary
  `reapply_feature.py <plan>` (dry run validates, `--apply` undoes then re-lays, so the old awning, sign and
  facade blocks go with the undo). The tool never places blocks; a live rebuild is the owner's call. No
  block writes occur during spec generation; live replay retains its readiness and confirmation gates.
- **Default stair rule**: every generated pitched feature roof carries `roofs[label].stairs: "fit"` (the octant
  fit, one block higher in places is an accepted cost); a flat roof carries none; `frame` or an explicit rule
  in a hand spec is kept. The read's proposal (`roof_read.proposal`) also uses `"fit"`, no longer `"slope"`.

Adding a per-building read step: [algorithm notes](../docs/feature-build-algorithms.md#adding-a-row-read-step).
