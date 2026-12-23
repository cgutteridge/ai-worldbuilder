# Build both leaves of a double door at one floor height

World issue I-106 (S-196), found at entrance 28-A of `w66696198`.

## Problem

`FacadeDoors.plan_doors` asks `_outside_door_floor` for each leaf and passes each its own floor to `_set_door_leaf`. Ground that changes height across the opening therefore splits the pair. At 28-A bare-earth lidar outside is y53 and y52, and a dry run on 2026-12-23 still plans floors 53 and 52. A journal scan found 60 double doors in built features, 9 uneven (eight by one block, one by two).

## Wanted

A two-leaf entrance has one floor: the higher of its two leaf floors, because a door never sits below the ground outside. It stays capped so both leaves and the lintel fit under the lower of the two roofs, as single leaves already are. A leaf raised above its own outside ground gets the existing step out in its own lane, so the lower side is not a bare ledge. Where the ground falls more than one block, the level neighbouring lane is the way in; longer flights are outside this task.

Single doors, level pairs, shopfronts and house doors keep their current output.

## Acceptance

Synthetic fixtures through the feature builder: a slope across the opening in either direction gives equal leaf heights at the higher level, sills level, and a step on the lower lane; a level pair and a single door are unchanged; a low roof over one leaf caps both. The ground planner's coverage of older uneven landed doors stays.

Rebuilding the eight affected buildings is separate, owner-authorised world work.
