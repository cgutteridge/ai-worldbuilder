# Default two-seat bench

Use two side-by-side bottom-half spruce stairs for the default decor bench. Both stairs face the same direction, with their raised halves along the same long edge to form a continuous backrest.

Use the observed coordinate as one seat. At rotation zero, face both stairs north and place the second seat one column east. Rotate the offsets and stair facing together. Use the existing multi-block designer rotation rules, with the default when omitted and an unresolved item for invalid input.

Use the existing whole-item furniture placement checks for both seats, including ground support, occupied blocks, cell edges and protected clearance. If two benches would overlap, report the placement refusal and retain both evidence records. The cross-source association behavior from the confirmed Hartley bench fix (#656) stays in effect.

Start with `lib/sources/street_furniture.py` and its tests. Update the existing decor planner and placement fixtures that expect one stair per bench. Synthetic tests should verify all supported rotations, a valid two-seat placement, refusal when the second seat is blocked or crosses the cell edge, and separate reporting for overlapping observed benches. Update footprint documentation as needed for the new anchor and directional states.
