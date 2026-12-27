# Width signal for carriageways wider than their lanes tag (task 794, 2026-12-26)

**Result: negative.** No reliable signal in the data the ground layer reads gives the width of
the stretch in question, so `ground_sources.road_width` is unchanged. Mapped kerb-to-kerb
crossings are a promising measurement elsewhere, but the cached map clips do not carry them
and none lies near the stretch.

Stretch: a `highway=primary`, `lanes=2`, `sidewalk=no` road with no width tag, built 6 blocks
(1 block is about 1 m); the owner reports the real paved width is nearly twice that. Cell and
road name are in the task. All figures are numerical; no image was looked at.

## Map tags and neighbours

- Width tags cannot calibrate or correct the rule. Two-way `primary`, `lanes=2` ways with a
  `width` tag in the Hampshire extract: 7, all `width=4`.
- `area:highway` polygons: 21 in the county extract. 4 are tagged `unclassified` (multipolygon relations
  16504897, 16504898, 16504899, 16504902), all in one place about 30 km from the stretch; none
  is tagged for the stretch's class.
- Class convention (for example "primary two-lane is N m"): rejected. It is inference, not an
  observation, and measured primary two-lane widths span 7.5 to 11.1 m (p10 to p90, below).
- Taking a neighbour's width along the same road, beyond #634's short stretches: rejected. A
  49-block `lanes=3` junction approach shares an end node with a 202-block `lanes=2` way of the
  stretch, so the whole way would be drawn 9 wide from a junction flare.

## Aerial cross-sections

Cached z19/z18 mosaics. Every 4 blocks along a way, a profile across it (16 blocks each side,
0.25 step, median of 3 pixels along the road). "Colour t": walk out from the centre until 1 m
differs from the centre colour by more than t (RGB 0..1). "Edge": strongest luminance step
2 to 10 blocks out on each side. Median width in blocks (p25 to p75):

| road | n | colour 0.08 | colour 0.12 | colour 0.18 | edge |
|---|---|---|---|---|---|
| stretch (lanes=2, untagged) | 66 | 6.8 (6.2-7.2) | 8.0 (7.2-9.5) | 13.0 (10.8-16.8) | 16.6 (14.0-18.0) |
| same road, lanes=2 width=4 | 133 | 5.5 (4.5-6.5) | 7.5 (6.5-8.5) | 9.8 (8.5-11.0) | 13.8 (11.0-16.2) |
| residential A, lanes=2 | 93 | 5.0 (4.0-6.2) | 6.2 (5.0-7.5) | 8.5 (6.8-12.2) | 11.8 (8.8-13.5) |
| residential B, lanes=2 | 130 | 5.4 (3.8-7.0) | 6.8 (4.8-8.5) | 9.6 (6.8-13.2) | 10.9 (8.8-13.0) |

- The answer for the stretch runs from 6.8 to 16.6 with the method and threshold. Nothing
  independent says which is right.
- False positives on the ordinary two-lane controls, share of stations at 9 or more: colour
  0.12 gives 9% and 21%; edge gives 70% and 74%.
- False negatives, if the owner's report is right: at colour 0.12 only 19 of 66 stretch
  stations (29%) reach 9 blocks or more, and 23 of 133 (17%) on the `width=4` segments.
- At colour 0.12 the stretch is 1.2 to 1.8 above the controls, less than the spread within one road.
- Walking to the first vegetation or shade instead gives 7.5 for the stretch against 18.8 and
  23.5 for the residential controls (pavements and drives are not separated from carriageway).

Shoulders, parking and shadow were not separated by any variant.

Lidar was not tested. Assumption, not measured: a kerb upstand of about 0.1 m cannot be
resolved in the cached 1 m DTM and DSM. No lidar intensity is cached.

## Kerb-to-kerb on mapped crossings

Method, to reproduce from the cached Hampshire `.pbf`:

- Extract with `ogr2ogr`, `OSM_CONFIG_FILE=config/osmconf.ini`: `points` where
  `barrier = 'kerb'`; `lines` where `highway` is a road class or its `_link`, or `other_tags`
  has `footway=crossing` or `cycleway=crossing`. Local metres: x = longitude x 111320 x
  cos(50.95 degrees), y = latitude x 111320.
- A kerb node belongs to a crossing way when within 0.3 m of one of its segments.
- Where a crossing way intersects a road-class way, take the nearest kerb node more than 0.5 m
  along the crossing on each side, with no other road-class intersection between them.
- Span is the distance along the crossing times the sine of the crossing angle. Kept: 2 to
  30 m, sine at least 0.7 (within about 45 degrees of perpendicular). One span per
  intersection point, rounded to 1 m.
- A junction is a point (rounded to 0.1 m) with 3 or more road-class segment ends: a way's
  end vertex counts 1, an inner vertex 2. Service roads and drives do not count. Junction
  distance is the straight line from the intersection to the nearest such point.

6,973 crossing ways and 6,985 kerb nodes give 1,399 spans. Metres, two-way ways:

| class, lanes | all: n, median | over 20 m from a junction: n, p10 / median / p90 |
|---|---|---|
| primary, 2 | 62, 8.9 | 24, 7.5 / 9.4 / 11.1 |
| secondary, 2 | 48, 8.5 | 20, 5.8 / 7.5 / 8.8 |
| tertiary, 2 | 128, 8.9 | 45, 6.0 / 8.5 / 10.4 |
| residential, 2 | 197, 8.5 | 29, 5.7 / 7.7 / 10.8 |
| residential, untagged | 488, 8.8 | 59, 5.3 / 7.1 / 8.4 |

- Junction flare is visible and removable: untagged residential p75 is 11.7 m over all spans
  and 7.7 m over 20 m from a junction.
- Two spans on the same road (same ref or name, class, lanes and direction, both clear of
  junctions) differ by a median 0.7 m at 15-80 m apart (p90 3.5, 26 pairs), 1.0 m at 80-400 m
  (p90 2.6, 54 pairs) and 1.5 m at 400-1000 m (p90 4.8, 35 pairs).
- Shoulders and parking bays inside the kerbs count as width. Shadow does not apply.
- The same road as the stretch measures 10.4 m at a two-way `lanes=2` crossing 570 blocks from
  the cell centre (20 m from a junction) and 10.6 m on a one-way leg 356 blocks away (10 m from
  a junction). This fits the owner's report but does not observe the stretch.
- The ground layer cannot use any of this today: the cell extract's `barrier` preset reads
  barrier lines only, so no kerb node is in the cached clips.

## Next proposal

**Dropped.** Owner decision 2026-12-27: do not use Ordnance Survey data. Task 802 replaces this
proposal with mapped kerb crossings and aerial data.

Evaluate one external per-link width for adoption: OS NGD Road Link `roadwidth_average`,
`roadwidth_minimum` and `roadwidth_confidencelevel`
([attribute list](https://docs.os.uk/osngd/data-structure/transport/transport-network/road-link)).
It is Great Britain only, so it would be one vector-map provider's attribute, never an
assumption in tool code. It needs an OS Data Hub key and a licence check by the owner
(`evaluate-data-source`); no data was fetched here.

Bound: fetch links for the stretch, for the 24 two-way primary `lanes=2` kerb sites over
20 m from a junction, and for four ordinary two-lane controls, the nearest residential
`lanes=2` kerb sites to the stretch that are also over 20 m from a junction:

| control way | kerb span, m |
|---|---|
| The Triangle (way 5217169) | 9.2 |
| Anderson's Road (way 208692652) | 10.8 |
| Bracken Place (way 1128435587) | 5.8 |
| Old Redbridge Road (way 28835740) | 5.7 |

Compare `roadwidth_average` with each site's own kerb span, not with the built width. Accept
only if the median absolute difference over the primary sites is within 1.5 m and each control
is within 1.5 m of its own span. Otherwise close without adoption.
