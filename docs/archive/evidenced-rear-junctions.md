# Evidenced rear-extension junctions (task 559)

Status: implemented (task 559). Tool scope only; all place interpretation stays
with task 521 in the world repo.

### Implementation clarifications

- Overhang projection was checked against the real roof code: `edge_distance_field`
  grows the parent body by one N8 ring unless a column is `blocked`, so a band
  column adjacent to the body receives the unchanged eave ring. Band columns are
  removed from `blocked` (as part columns already were); no roof code changed.
- `P` in the geometry gates is the retained parent body (`cells - part`), because
  the roof is planned from that set.
- Coverage is read from the parent roof recorded in `Build.roof()` (`parent_roof`),
  not from the highest plan block, so walls, chimneys, neighbours or the part
  cannot satisfy it. The planned roof block must also survive later deletions.
- `build(spec)` retries with a growing set of refused part names, at most one
  retry per part row, and re-raises if a name repeats.

## Problem (generic)

A rotated or staircase parent footprint stops about one column short of an
observed main-height surface. A low `rear_extension` behind it either leaves the
gap out (hole; connection fails full N8 clearance) or includes the gap in its
polygon (main-height DSM; fails the every-low-column height rule). Both refusals
are correct under the current contract: it has no way to say "this column is
under the main roof but belongs to the low room".

## Chosen semantics: `roof_overhang` junction band

One new optional field on a part row, `junction`. It declares a bounded band of
columns, outside the original parent footprint and directly behind its rear
edge, whose **observed main-height surface is the existing main roof's eave
overhang**, and whose **ground storey is a continuation of the low room**.

Physical meaning: low room floor and interior continue under a main-roof eave
that projects over it. The band asserts:

- no main wall in the band (the main wall stays on the original parent rear edge);
- no new high mass, no change to main roof datums, pitch, material, fit or `own`;
- low-room walls on band exterior faces, same height as the part.

The wall-vs-overhang question is *not* resolved by the tool. The caller must
supply evidence for `roof_overhang` and `low_room`; the tool then checks that the
unchanged main-roof planner actually produces roof blocks over every band column
at the observed height. If it does not, the request refuses. A main-body
correction (moving the parent wall back by one column) is a different claim and
is explicitly refused in this version (`kind` other than `roof_overhang`).

## Field shape

```json
"junction": {
  "kind": "roof_overhang",
  "columns": [[x, z], ...],
  "evidence": [{"source": "...", "date": "...",
    "supports": ["extent", "surface_height", "roof_overhang", "low_room"]}],
  "unresolved": []
}
```

- Absent `junction` key: code path and output byte-identical to today, including
  every existing refusal and its message text and order.
- Present but not a dict, `kind` not `roof_overhang`, malformed columns, duplicate
  columns, missing supports, any reference lacking source/date/supports, or
  nonempty `unresolved`: whole part refused (part and band), before any height read.
- Explicit integer columns only (no polygon, no inference). `len(columns)` 1..64.

## Geometry gates (pure, in `house_parts.resolve`)

Let `P` = original parent cells (`cells` argument), `d = DIRS[front]`,
`rear(c) = -d.x*c.x - d.z*c.z`, `part` = rasterized polygon, `J` = band.

1. `J ∩ P = ∅`, `J ∩ part = ∅`.
2. Rear-edge adjacency, one column deep: every `c ∈ J` satisfies either
   (a) `c + d ∈ P` (directly behind a parent column), or
   (b) staircase notch: at least two N4 neighbours of `c` are in `P`, and at least
   one of them is `c + d` or `c ± perp(d)` with that neighbour itself having
   `neighbour - d ∉ P`.
   No column may satisfy the rule only via another band column (no recursive growth).
3. `rear(c) > mean(rear(P))` for every `c ∈ J` (no front/side bands).
4. `len(J) <= |{p ∈ P : p - d ∉ P}|` (rear-edge width cap; "too wide").
5. `J` one connected N4 piece; `J ∪ part` connected; every `c ∈ J` N4-adjacent to
   `part` or to another band column that is (single piece touching `part`).
6. `J ∩ (blocked | owned) = ∅` (foreign ways, shared fringe, other houses'
   cells, feature ownership).
7. Home cell: `majority_cell(way_columns | part | J) == majority_cell(way_columns)`.
8. Connection `[a, b]`: `a ∈ P` (body), `b ∈ part ∪ J`, `b == a - d`. Existing
   behind-connection and centroid rules apply to `part ∪ J` as "low".
9. Clearance: `union = body ∪ part ∪ J`; `a` and `b` both N8-interior of `union`.

## Height gates

- `part` columns: unchanged rule `|h - (floor+height)| <= 1`, all finite.
- Band columns: finite, `h >= floor + height + 2` and
  `h <= eave + 2` where `eave = floor + storeys*STOREY`. Low-DSM rule is not
  applied to band columns; no threshold changes elsewhere.
- Missing/nonfinite band height returns `MISSING_HEIGHT` (same two-phase flow:
  the no-heights pre-check must still return exactly `MISSING_HEIGHT` for a
  valid request).
- Connection main column `a`: unchanged separation rule.

Return dict gains `'junction': J` (empty set when the field is absent) and
`'junction_heights': {c: h}`. `upper` stays computed from body columns adjacent
to `part` only, plus body columns adjacent to `J` (closing the main rear wall
above the low roof on the original edge).

## Composition in `house_build.py` (supported path)

Order inside `Planner.build()`:

1. `prepare_parts`: owned query and `surface_heights` include `cols | J | h.cells`;
   stamped inputs include `J`. On accept: `h.cells = body | part | J`,
   `h.body = body` (main roof `own` unchanged), owners include `J`.
2. Shell/walls: band columns are treated exactly as part columns for wall height
   and storeys (`wall_top`, window suppression), exterior faces computed on the
   full union.
3. `roof()`: `own = h.body` unchanged; `blocked -= part | J` so the existing
   overhang may cover the band. No other roof change.
4. `part_shells`: part as today. Band: floor at `b`, interior air to
   `b+height-1`, low walls on exterior band faces, deck at `b+height` only where
   the planned cell is air (never overwrite main roof blocks).
5. Coverage check after roof and part shells: for every `c ∈ J`, the highest
   non-air planned block `y_top(c)` must satisfy `|y_top(c) - h(c)| <= 1` and lie
   at or above `floor + height + 2`. Failure raises an internal
   `JunctionCoverage(name)`.
6. Atomicity: `build(spec)` catches `JunctionCoverage`, rebuilds the plan from
   scratch with that part name forced-refused (reason
   `'main roof does not cover junction band; omitted'`). Result equals the
   no-part legacy plan for that parent. At most one retry per part name.

Reports add `junction_columns`, `junction_kind`, `junction_evidence`. Journal
metadata `house_parts` is an existing free-form list; no schema migration.

## Unsupported paths (explicit refusals)

- `feature_parts` (legacy feature builder): any row with `junction` refuses with
  `'junction bands supported only by house_build'`. No mapping.
- Terrace `body` recipes, `mode: group`, zones/volumes: existing refusals, first.
- `roof_fit: octant` parent: refuse junction (`'junction needs column roof planner'`)
  before height reads; the post-check would otherwise be the only guard.
- Pitched/lean-to low roofs: unchanged refusal.

## Limits

No auto-inference of bands, no map-footprint correction, no source shift, no floor or
height tuning, no global threshold change, no shed roofs or straightening, no
new main-height blocks. One band per part; one part per parent (unchanged).

## Minimal changes

- `lib/builds/house_parts.py`: `_junction(row, ...)` validator + gates above,
  integrated in `resolve`; `requested_columns` unchanged.
- `lib/builds/house_build.py`: prepare_parts inputs, shell/roof/part_shells band
  handling, coverage check, single-retry refusal in `build`.
- `lib/builds/feature_parts.py`: one early refusal.
- `rules/house-builds.md`: short section on `junction`.

## Synthetic test matrix

All inputs synthetic; `surface_heights`, footprint index, ownership and frame stubbed.
Pure (`test_house_parts.py`) and normal planner integration
(`test_house_build.py`, through `build(spec)` with provider doubles).

| # | Case | Expect |
|---|------|--------|
| 1 | Staircase parent, part behind, one-column band, evidence complete, overhang present | accepted; band floor/air/low walls; connection clear N8; main roof blocks over band unchanged vs no-part roof planned on same body |
| 2 | Same, no `junction` key | identical to current refusal (hole/clearance) |
| 3 | Same geometry, band columns merged into polygon | current low-height refusal unchanged |
| 4 | Missing one support / missing date / nonempty `unresolved` / kind `parent_body` | whole part refused, no height read |
| 5 | Band height missing/NaN | `MISSING_HEIGHT` refusal |
| 6 | Band DSM low (`< floor+height+2`) or above `eave+2` | refused |
| 7 | Part column at main height (true high low-part column) | refused as today |
| 8 | True narrow passage (connection not N8-interior even with band) | refused |
| 9 | Band on foreign way / shared fringe / other house / owned feature | refused |
| 10 | Band moves home cell | refused |
| 11 | Band at front, side, remote, two columns deep, disconnected, wider than rear edge, overlapping part or parent | refused |
| 12 | Main roof emits no overhang over a band column (e.g. stubbed roof) | coverage refusal; plan equals no-part plan |
| 13 | Octant fit parent with junction | refused |
| 14 | Feature builder row with `junction` | refused |
| 15 | Control: plans without `parts`, and with legacy parts lacking `junction` | byte-identical to baseline |
| 16 | Accepted case: main eave Y, ridge, material, chimney sites unchanged; band deck never overwrites roof; no writes outside `P ∪ part ∪ J ∪` legacy fringe | asserted |
