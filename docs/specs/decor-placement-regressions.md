# Decor placement regressions

## Overlapping observed furniture at Hartley (I-098 / S-179)

The saved report places two distinct mapped bench points and a nearby aerial bench as three separate stairs. Exact-coordinate deduplication misses nearby cross-source duplicates. The physical bench count and orientation are unverified.

In `lib/layers/decor_plan.py`, associate same-kind mapped and designer observations conservatively. Keep distinct mapped points and separate aerial observations. Report ambiguous matches and different-kind conflicts explicitly. For suppressed observations, retain kind, coordinate, source, evidence IDs and note, the winning observation or group, distance and reason. Cover the Hartley pattern, a separate aerial bench and different-kind evidence with synthetic tests in `lib/layers/test_decor_plan.py`.

After the tool change lands and a separately authorised decor redo runs, check that the Hartley bench arrangement has no extra stair in front and that both mapped items remain represented. Bench recipe, orientation and material changes are outside this task.

## Blocked garage doorway at Ripstone Gardens (I-104 / S-193)

The live garage has a persistent oak-leaf block immediately inside its west-facing door. The landed decor plan contains no write at the leaf position. Its origin is unverified. The outbuilding placement check currently tests only the voxels written by the recipe, so it can accept a shell around an existing obstruction.

In `lib/layers/decor_layer.py`, check the hollow interior and two-block doorway clearance against the planned and live state. Report a refusal with the blocking position when clearance fails. Reserve the accepted footprint and the column immediately outside the door against later barrier joins. Keep valid joins outside that area. Test both paths synthetically in `lib/layers/test_outbuildings.py` and `lib/layers/test_decor_layer.py`. The earlier shallow-outbuilding door task (#504) addressed minimum dimensions.

After the tool change lands and a separately authorised decor redo runs, check clear headroom on both sides of the garage door if retained, and no `door_to_wall` finding there. If the garage is refused, report the obstruction for a separate world decision.
