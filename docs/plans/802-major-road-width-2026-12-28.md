# Major-road width from kerb crossings and aerial data (task 802, 2026-12-28)

Follows [the task 794 findings](794-carriageway-width-signal-2026-12-26.md). The section below was
written and committed before any prediction or aerial profile was measured.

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
