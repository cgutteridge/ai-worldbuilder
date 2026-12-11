# Stepped flat-roof height reads (#558)

The offline replay used the saved parsed response (hidden, unsure form and roof,
null storeys) and the cached provider profile cited by task #558. All source
artifacts were read-only; a Python audit hook blocked writes and network access.
No model call, world spec edit, apply or visual judgement was involved.

Before the fix, the profile classified two flat plateaus separated by five steep
rows (2.5 m). Wall sharing assigned those rows to the adjoining runs, then
`_merge_same` immediately merged the two runs because both were named `flat`.
The resulting volume measured an eave of 3.04 m and top of 9.33 m, with local
roughness only 0.144 m. The flat-spread trust guard silenced lidar; height and one
storey rested on the row, while roof form rested on the class default. The
existing short-wall zoning detector also omitted this longer wall. Thus the
failure was at run merging, not proof of a record-status consumer defect.

The repair preserves flat-to-flat wall boundaries through cleanup and pitched
surface joining. The replay then retains separate flat measurements at 9.30 m
and 3.18 m, and the tallest block's three storeys rest on lidar. Supported stepped
flats use the existing automatic lidar plateau zoning to retain both heights.
Flat zones omit `surface` and region overrides; the region eave percentile would
otherwise include blurred wall and footprint-edge samples and lower the taller
plateau. Consumer fixtures demonstrate that automatic zoning keeps both measured
heights. Fitted regions, `surface: "fit"` and fitted stairs remain pitched-only
options. The trust
spread guard remains for unresolved uneven flats; roughness, leaf, row, tag and
class-default precedence remain in place. The later measured-colour step also
honours a hidden image label so it cannot override the silent roof material read.
Record status and schema stay unchanged.

Colocated tests construct anonymized synthetic plateaus and wall blends from
closed-form functions, with and without pitched row neighbours. They assert
separate heights, geometry, provenance and hidden-image silence through the roof
and complete per-building readers. Direct proposals and generated row specs also
pass the actual feature-spec loader and offline planner, asserting solid roof
blocks at both plateau heights. Controls retain single-flat behavior,
unresolved-flat fallback, absent-height defaults, noisy/leafy canopy rejection,
and pitched segmentation including #502. Tests do not load world artifacts.

Validation: `python3 scripts/run_tests.py --only test_roof_read --only test_row_read`.
The accepted local world repair remains separate. On the next relevant rebuild,
the owner checks the low shopfront and taller rear block at the report's recorded
position; no visual verdict is inferred from these offline tests.
