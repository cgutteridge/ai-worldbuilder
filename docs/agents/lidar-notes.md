# Lidar height evidence in specs

Quote a height with its datum. Feature and house specs may carry `lidar_heights`
keyed by the labels in `ways`. This is evidence only; it changes no storey, roof,
palette or frontage rule.

```json
"lidar_heights": {
  "A": {"datum": "above_ground", "eave_m": 9.5, "ridge_m": 12.6}
}
```

`above_ground` means DSM minus DTM **at each footprint column**, followed by the
height summary. Do not subtract a single terrain percentile from a DSM percentile
on sloping ground. `raw_dsm` is also allowed, with `eave_m` and `ridge_m` in the
provider's raw elevation datum, plus raw `dtm_m` (median) and the world's
`y_offset`. Raw DSM must never be reduced by world-Y ground. Unknown height fields,
missing datums and nonfinite values are refused on spec load and designer handback.

Check existing specs without editing them or fetching tiles:

```sh
python3 scripts/check_lidar_notes.py --world <name> /absolute/path/to/spec.json
```

The checker prints current estimates and reports absent structured notes,
unverified legacy eave/ridge prose, unavailable cached measurements and claims
that differ by more than 1 m. Exit 1 means findings, including unavailable evidence;
exit 0 means all structured claims reproduce within tolerance. It compares raw
DSM claims to raw DSM and checks their DTM and Y offset independently. It never
normalises raw DSM by subtracting a median terrain height.

The cache-only measurement uses p25 as an eave estimate and p90 as a ridge
estimate, after per-column subtraction. These are explicitly labelled proxies,
not roof-edge detection or a replacement for a fitted roof read. Edge mixing,
canopy and roof shape can affect them. At least half the footprint must have
finite paired samples. A discrepancy is a review finding, not an automatic spec
correction. Existing prose is never silently assigned a datum or rewritten.

`scripts/feature_designer.py --world <name> prepare --brief <brief.json>` also
loads these cached measurements, with or without prepared street frames. Each
`height_evidence_lines` entry puts the supplied `storeys[label]` beside measured
eave above ground. A difference strictly greater than 3 m between `storeys x 3 m`
and measured eave adds an informational mismatch and asks the designer to record
which evidence is trusted and why in spec notes. Exactly 3 m does not flag.
Missing counts or cached measurements stay explicitly unrecorded/unavailable;
no count is inferred. Current measurements are attached as `lidar_heights` for
use in the new spec. Library callers pass the same label-keyed measurement records
through `prepare_brief` or `design` as `height_measurements`; raw DSM is refused
at this boundary. One evidence line per label keeps the brief compact. Geometry
and defaults are unchanged.
