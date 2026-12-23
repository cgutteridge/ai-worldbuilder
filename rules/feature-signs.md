# Feature shop signs and fascia

The `signs` spec key and the street-level fascia read. Topic file of [feature-builds.md](feature-builds.md); read that core file first.

## `signs` key

- optional `signs` — per-label shopfront / street-face sign options
  (`lib/builds/sign_options.py`, catalogue `config/sign-options.json`).
  `shopfront: true` explicitly selects the commercial class's shop recipe for a
  commercial or civic building whose own street photos show display glazing,
  including an office or untagged premises. It does not change land-use class.
  Omit it to keep tag defaults; `false` disables street-face dressing. No office,
  civic or unknown building gains a shopfront from its name alone.
  Recipe gap dispositions and the combined-run follow-up are recorded in
  [task 556's recipe record](../docs/plans/556-shop-terrace-gaps.md).
  Shape: `{"A": {"wood": "dark_oak", "fascia_colour": "black",
  "text_colour": "white"}}`. `wood` is a wall-sign / hanging-sign family
  (default `oak`). `fascia_colour` overrides the hashed concrete band
  (default unchanged; any catalogue dye including black, gray and cyan).
  `door` is the shop door block (`*_door`, in the target version's
  block list, e.g. `oxidized_copper_door` for the green copper door); omit it
  to use the land-use class default, `street_face.shop.door` in
  `config/land-use-classes.json` (now `oxidized_copper_door`, validated by
  `lib/sources/land_use.py`). Copper doors exist in 26.2; an explicit
  `facade_plan` entrance block on a moved door still wins.
  `text_colour` is a dye judged against the **board** map colour, not the
  fascia; omit it to pick the better of black and white. A low-contrast
  wood/text pair is refused at load (same catalogue gate style as roof
  materials). Class recipes and world data supply palette values;
  this key only accepts them. The big-box name sign path honours all of
  these keys. The shop frontage is glass and the door only, in place of the
  wall: no brick jamb beside the door, no wall block behind the glass
  (side-wall corners at a run end are exempt; a recessed notch is opened behind it, a stepped row glazes its risers), and
  the fascia runs unbroken over the door; only the building's own corner keeps
  wall behind its end column. On a diagonal shell a door may carry an off-footprint glass cell and
  fascia beside it where a brick jamb used to be. A shop front (shop recipe) places no wall sign and no trapdoor
  awning (owner decision: signs fixed to buildings look bad): its rows
  above the glass are plain fascia in `fascia_colour` (two rows unless the
  building's own read says otherwise), so only that key, `door` and the row
  keys below matter there. The row keys are per building, from its own
  street-level frames, and each is optional (the class recipe, two glass and two
  fascia rows with no wall base, stands where it is absent): `base_rows` 0..2 is a
  wall-material base under the glass (never in the door's column), `glass_rows`
  1..3 the glass above it, `fascia_rows` 0..2 the board (zero omits it); band fitting and window
  planning use all three. Newly generated feature-build shop specs always set `fascia_rows`: zero
  when fascia presence is unknown, with an omission reason in `notes`, including skipped or failed
  reads. Omission retains the independently read door/base/glass rows and does not fill the missing
  band with extra glass. A visible fascia or usable positive front-row fascia share supports a band
  even when its colour is uncertain; that case retains the hashed colour fallback and reports it.
  Saved specs without `fascia_rows` keep the class recipe. An authored override supplied to the builder
  can set positive `fascia_rows` and any supported colour, including lime. `fascia_colour` alone changes
  colour, not an explicit zero-row presence decision. No historical authorship is inferred from colours.
  Brick piers between shop units: `pier_every` 2..12 (glass columns between piers) and
  optional `pier_width` 1..2 (pier columns, default 1; needs `pier_every`) break the glass run with
  building-wall columns over the full glass height. The fascia runs unbroken over a pier. Columns are
  counted along each face over unbroken stretches of dressed columns, so a stair-stepped front keeps an
  even spacing; a stretch starts and ends with glass, and a pier that would land on the door column or
  the glass beside the door is dropped, so the door stands as a unit of its own. There is no per-unit
  position key: spacing is regular, and an irregular row of units is approximated by the nearest
  even `pier_every`. Absent, the glass runs unbroken (saved specs are unchanged). Upper windows over a
  shop front are the `facade_plan` glazing rows for storey 2 and up (the shop band owns only the
  ground storey); a `rhythm` there can line windows up with the piers. A window in a dormer
  or in the roof plane is not a facade row: use a `dormer` detail row.
  `door`, the rows and `fascia_colour` are written by
  the default `typology_spec.py` street-front read (one designer ask per shop over
  cropped street-level frames; door blocks come from the `doors` catalogue in
  `config/sign-options.json`, and a glass door has no block so it takes its
  frame's material). Example:

  ```json
  "signs": {
    "A": {
      "wood": "dark_oak",
      "fascia_colour": "black",
      "text_colour": "white"
    }
  }
  ```

  Every wall sign in the plan must stand on a full solid block that the finished plan
  keeps (checked last): a sign over air, glass, a trapdoor, a slab or any other
  non-full face is refused and named in the dry run (`wall sign "..." at (x, y, z)
  refused: back block ...`), with a `wall signs: N planned on solid support, M refused`
  count. Attachables are written after the solid blocks, so support lands first. A `sign` detail
  still adds a wall sign to any building, shop included.

## Fascia colour read from street-level imagery

`fascia_read.fascia_step` (`lib/builds/fascia_read.py`) is a **default** generation step through
`row_read.default_reader(fascia=True)`. Direct callers of `read_building` still choose their steps.
`typology_spec --no-street-read` skips street frames and their asks; `--no-read` skips all image reads.
`--fascia-read` remains a compatibility flag for the default. Provider licence and shared download-size
rules still apply (few requests, no loops). For each read shop the step finds street-level frames of
the shop front, asks the designer **one** question on a sheet of up to
three crops (cache key `fascia`), maps the answer to the nearest `config/sign-options.json` fascia colour
and writes `record['patch']['signs'] = {'fascia_colour': <name>}` (the generator keys it by label, so it wins
over the class palette for that shop only) with `record['fields']['fascia_colour']` (`value`, `rests_on`
`street-level imagery`, `flags`, `evidence` = frame ids and source).

A positive, confident `front.customer_front` answer records
`evidence_reads[label].front_street = {face, evidence_ids}`. The frame verifies the targeted
customer frontage; the map/camera target vector supplies its cardinal direction, rather than asking a
model to infer a compass bearing from a crop. Per-building front groups survive `--replan` relabelling.
A combined `feature_build` run missing any member's photo read reports a readiness gap in generated
output and in its dry-run survey; live apply refuses before begin. Available frames alone do not count.
Read the complete run with `typology_spec --world W --ways ...` and review/regenerate its spec to clear it.
This does not fetch imagery during readiness checks or apply, and house roof reads remain separate.

When a shopfront bends or projects beyond its footprint and no fascia band is evidenced, its glass
still gets one solid wall lintel row above it. This closes the top frame without adding a coloured sign
band or a roof-carpet extension.

- Frame sources, in order, are the configured `streetlevel` providers: first the one that lists positioned,
  headed photos (nearest frames on the shop's street side that face it, cropped to the shop with an assumed
  70 degree field of view), then the one that renders a frame at a heading (two requests aimed at the shop from
  12 blocks in front; keep requests few, its terms apply). A failing source falls to the next. Frames are saved
  under the world's `instance/fascia-frames` (gitignored; never commit them). No new provider or host.
- The only hint the designer gets is the shop's own `name` tag; no shop name is in code.
- No frame, no street front or a failed ask leaves fascia presence unknown and omits the generated
  band (`fascia_rows: 0`), with the reason in `unsure`; the dry run lists it. An unseen fascia also omits
  the band unless independently usable front shares establish its presence. `confident: false` in the
  fascia colour answer means colour uncertainty: a visible board still gets its supported rows and
  the disclosed hashed colour fallback. Door and front answers are independent. A colour name outside
  the catalogue is mapped by rgb and flagged.
- `python3 scripts/fascia_read.py --world W --way <map way id> [--spec path]` runs only this step for one
  building and prints the colour, frame ids, cost and a `spec_patch` (`signs.<label>.fascia_colour`, the
  label taken from `--spec`, read only). This is how a hand-specced shop gets a read: the CLI never edits a
  spec, apply the printed patch by hand.
- `roof_read.load` now also returns the building's `street` point, so the camera looks along the real
  front, not only the compass letter.
