# Major-road width from kerb crossings and aerial data (task 802, 2026-12-28)

**Result: negative. The rule below fails its test, so no tool code changed.** Kerb spans carried
along a road predict other sites well where the road has another span, but most of the failure is
reach: two of the four controls and 8 of 23 primary sites have none. The aerial check does not fill
that gap; the one width it adjusted moved further from the truth.

Follows [the task 794 findings](794-carriageway-width-signal-2026-12-26.md). The rule section was
committed (`f84b69bf`) before any prediction or aerial profile was measured, and is unchanged since.

## Rule, stated before measuring

**Observations.** Kerb-to-kerb spans extracted as in the 794 findings. A span counts only when over
20 m from a junction.

**Road identity.** Same `ref` (else `name`), road class, `lanes` and one-way state.

**Kerb width K.** Median of the (up to) three nearest spans on the same road within 1000 m in a
straight line. No span in range: no K.

**Aerial width A.** Numerical only. Stations every 1 m along the way, up to 30 m each side of the
target point. Luminance is sampled across the way from -12 to 12 m in 0.25 m steps; the median over stations
gives one profile. Edge strength at an offset is the absolute difference between the mean of the
1 m inside and the 1 m outside. For each width w from 5 to 16 m (0.25 step) and centre shift within
1.5 m, the score is the weaker of the two edge strengths; A is the best-scoring w. A is *read* only when
its score is at least 0.04 (luminance 0..1).

**Agreement.**

1. K and A read, within 1.5 m of each other: confirmed, use K.
2. K and A read, further apart: take the best-scoring width within 3 m of K. If it scores at least
   0.04 and at least 0.8 of A's score, use it (adjusted). Otherwise use K if its nearest span is
   within 400 m, else leave the width unchanged.
3. K without a read A: use K if its nearest span is within 400 m, else unchanged.
4. A without K: use A only when no width more than 1.5 m away scores 0.7 of A's score or more, and
   the two halves of the stretch, measured separately, both read within 1.5 m of A. Otherwise unchanged.

*Unchanged* means today's `road_width` from tags. An explicit `width` tag always wins. A result never
narrows a road below its lanes.

**Test.** Every site is predicted without its own span. The class gate (major roads only) is lifted
for the four residential controls, so that the rule is tested on them. A site the rule does not
reach takes the tag width and is scored on that. Reported separately, for kerbs alone and with
aerial: median absolute difference over the primary two-way `lanes=2` sites (bound 1.5 m) and each
control's difference from its own span (bound 1.5 m each). Kerbs alone are also reported for only
the primary sites that have a K. Secondary roads count as major only if they
meet the same median bound.

## Results

Extraction reproduces task 794: 6,973 crossings, 6,985 kerb nodes, 1,399 spans. This gives 23 primary
two-way `lanes=2` sites over 20 m from a junction, where 794 had 24; the one-site difference was not traced.

Primary sites, median absolute difference from the site's own span, m (bound 1.5):

| sites | n | tags only (today) | kerbs alone | kerbs + aerial |
|---|---|---|---|---|
| all | 23 | 3.33 | **1.74** | **2.14** |
| with another span on the same road (K) | 15 | 3.35 | 1.12 | 1.12 |
| inside the aerial source's coverage | 9 | 3.35 | 1.48 | 2.14 |

- With K, 10 of 15 sites are within 1.5 m and 13 of 15 beat the tag width; the worst is 3.7 m off, and
  3 are predicted more than 1.5 m too wide. Several sites predict each other, so there are fewer
  independent tests than 15.
- When a crossing meets the road where two mapped ways join, either way can own the span. File order was
  used. The reverse order gives 1.43 instead of 1.12 with K (14 sites), and 2.38 instead of 1.74 over all.

Controls, difference from own span, m (bound 1.5 each):

| control | own span | kerbs alone | kerbs + aerial | aerial width A alone |
|---|---|---|---|---|
| The Triangle | 9.2 | **3.2** | **3.2** | 7.75 (1.5 off), ambiguous |
| Anderson's Road | 10.8 | **4.8** | **4.8** | 6.0 (4.8 off), ambiguous |
| Bracken Place | 5.7 | 0.3 | 0.3 | not read |
| Old Redbridge Road | 5.7 | 0.3 | 0.3 | 14.75 (9.0 off), ambiguous |

No control has another qualifying span on its road, so all four keep the 6 m tag width. The two passes
are therefore the tag width being right, not the rule working.

**Aerial.** Source: the active world's keepable orthophoto provider (z18, about 0.38 m per pixel), 84 tiles
through the shared plan and log. It has imagery at all four controls, the S-219 stretch and 9 of the 23
primary sites; the other 14 returned blank tiles, so aerial is untested there. A second source was not
fetched: the controls already fail with real imagery.

- A was read at 7 of the 9 covered primary sites: 3 of 7 within 1.5 m of the own span, median 1.94 m off,
  correlation 0.4.
- It confirmed 2 kerb widths (errors 1.2 and 2.7 m), adjusted 1 (kerb error 1.4 m became 2.1 m) and was
  overruled by a nearby span at 4. It never supplied a width alone.
- Check of the measuring code: painted synthetic roads 6, 8.5, 11 and 14 m wide on the same way geometry
  came back within 0.75 m, and pixel positions match `world_frame`. The errors come from the scene or the
  mapped centreline, not the arithmetic. Which feature A locked on to was not examined.

**S-219 stretch.** The nearest qualifying spans on the same `ref` are 8.0 and 8.1 m, 541 m or more away, on
a differently named street. At seven points along the stretch A ran from 5.0 to 12.0 m and the rule gave
6.0 to 9.8 m. A 10.4 m span 451 m away is excluded, being 19.9 m from a junction. The rule would not
have settled this road.

**Secondary roads.** Kerbs alone meet the median bound on two-way `lanes=2` sites (0.43 m on 13 of 20 with K,
0.52 m over all 20). Aerial was not measured for them.

## What is left

- Kerbs alone, for major roads that have another span within 1000 m, meet the 1.5 m median there (1.12 m
  against 3.35 m today). That is a narrower rule than the one tested, it does not meet the control bound,
  and it would give S-219 about 8 m. Adopting it needs an owner decision on the acceptance test and a new ticket.
- S-219 needs a measured width for that road, such as an explicit `width` tag from a survey.
