# Evidence order: what to trust for each question

Read before judging how a building, roof, surface or tree should look. One home
for the ranking; other rules point here. Types: `reference/TYPES.txt`. Providers:
`config/system-providers.json` plus the active world's `config/local-providers.json`
and that world's `reference/SOURCES.txt`.

Use the first **type** that answers the question and move on (good enough:
`rules/radial-good-enough.md`). Name the provider id in the note. Label anything
below the first row `hint` or `estimate`.

| Question | Best | Then | Last resort |
| --- | --- | --- | --- |
| Footprint, plan | `vector_map` polygon, and lidar roof columns where they agree (`building_register` outline cross-checks) | `aerial` roof outline | other `aerial` |
| Top height, roof surface Y | `lidar` (`lidar_query.py` / heightmap) | none: do not guess | |
| Storeys | `streetlevel` (walk photos, listing exteriors, `building_register` photo, other-side photos) | `vector_map` `building:levels` | `lidar` estimate (label it) |
| Roof form, ridge axis | `aerial` (look at the roof) | `lidar` interior columns, wide buildings only | same-terrace hint |
| Roof colour, material | `aerial` | `streetlevel` | hint (default tile) |
| Roof edge (parapet / coping / flat fringe) | `aerial` (is there an edge? which block? outer only or zone steps too?) | `streetlevel` when the cap shows | none: leave `roofs[].edge` absent |
| Walls, openings, doors, bays | `streetlevel` (incl. `building_register` photo) | `aerial` (wall colour, wings) | same-terrace hint |
| Where a building's entrances are, and their names | optional `entrance_register` role (`shims/portals.py`), exact position | portal photo / `streetlevel` | `vector_map` `entrance` nodes, same-building hint |
| Ground surface: lawn, paving, drive, car park, path | `aerial` | other `aerial`, `vector_map` surface/landuse | same-terrace / nearby hint |
| Trees, canopy cover | `aerial` cover + `lidar` tree columns (kind 2, 3) | other `aerial` | none: never invent crowns |
| Building missing from vector map or lidar | `streetlevel` or `aerial` show it: build it anyway | `lidar` standing height with no footprint polygon | |

Provider ids for this place live in `reference/SOURCES.txt`, place-sources catalogues, and the generated `site/cells/<cell>-SOURCES.txt` checklist — not in build rules.

## Cautions
- **Building sites are best effort** (owner decision 2026-12-27): a massively changed site cannot be got
  right, so good enough is the bar; do not let perfect be the enemy of good. Pick one version, build it, note
  which, and do not report the mismatch as a fault. The same holds wherever sources disagree because
  something was built, knocked down or cleared between captures, and it overrides the table above.
  With the owner there (not `burn` or unattended), asking which version is fine.
- Roof colour is read from sampled aerial data, not by eye: record the median rgb, sample count, ranked candidates
  and caveats with the choice (`rules/feature-roofs.md`, roof colour evidence). No sample means `colour unsampled`.
  The printed hue check (R-G) is read beside the distance rank: a clay roof that reads neutral, or a slate that reads red, is looked at again.
- Aerial imagery is stitched from different dates: a greener patch can be a different season, not
  greener trees or a different species. Never infer species, density or health from aerial colour;
  take tree presence and height from lidar (first return) and treat aerial colour as a weak hint.
- Aerial lean: a tall roof sits a few blocks off its ground footprint. Judge a
  roof on the roof, a wall on streetlevel.
- Lidar heights come from the active world's **composite** DTM + last-return DSM
  (lidar shim + `lidar_query.py` / `lidar_heightmap.py`). Unfiltered
  DSM is noisier than a filtered product: ignore transitory returns (cars, trains)
  but keep street furniture where practical. DSM−DTM (`lidar_query.py --layers
  diff`) finds walls and other standing objects. Rim reads low; ground_y is too
  low for a building on a bank. Newer photos win; record the mismatch.
  Heights and surfaces come from the lidar provider only; a baseline or import save is never read as evidence (ADR 003).
  Ground layer HOW HIGH for free columns is lidar bare terrain (``terrain`` /
  DTM), falling back to ``base`` when a map has no terrain array.
  ``base`` stays the solid surface top for footprint / roof work. The live game
  surface may inform transitional material choices (e.g. matching paving beside
  a feature) but never the target height — a wrong ghost baseline must be raised
  to lidar, not repainted. Decor and features place objects that sit above the
  terrain (cars, planters, kiosks); ground must not raise dirt under them.
  Decor and trees take heights from lidar, never from game-world heights. Under a roof overhang
  build them on the true lidar terrain level beneath it; never drop them or skip the column
  because the live top is higher. Treat any ground or build code that reads `surface_y` or live
  blocks for a height as a bug unless it only picks a material or compares against lidar.
- A portal gives the door's position and name, not its look (door type, awning_like, steps): read that from its photo or streetlevel
  into ``facade_plan`` entrances. A building with no portal can still have photo-read entrances.
- Some aerial and streetlevel providers are look-only for *durable* evidence: download a
  working copy if the tool does (e.g. aerial PNG under `instance/`), read it,
  write down what it shows — do not hash or commit into `reference/` (`reference/SOURCES.txt`,
  place-sources `look_only`). Prefer the URL download path over a browser pane.
- Never researched: private interiors; back gardens come from aerial,
  not from photos over fences (`rules/frontage-and-evidence.md`).
