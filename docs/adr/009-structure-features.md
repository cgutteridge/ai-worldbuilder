# Bridges and tunnels are structure features with three-dimensional ownership

Accepted by the owner on 2026-11-22 (#380). Bridges and tunnels share one structure
feature type, distinguished by kind, rather than adding a layer or splitting a
structure at cell boundaries. One named feature owns its changed blocks,
excavation and required clear air across every touched cell, with one logical
structure backup and whole-feature undo. Ground may remain underneath a bridge
or above a tunnel, whose entrances may be partly exposed. Later passes preserve
that volume; existing tree crowns outside it remain. This avoids treating a
structure as ownership of an entire vertical column, which would destroy ground
or vegetation that does not obstruct it.

Ordinary bridges, footbridges, simple viaducts, culverts and tunnels use
evidence-driven recipes; Claude designs landmarks and unusual structures. Deck
height comes from reliable lidar structure columns checked against the crossed
route/water and railway joins, with uncertain evidence labelled inference. When
the preferred design cannot fit, use a reported simpler fallback that preserves
route connection, usable clearance and the feature footprint. If even those
limits cannot be met, report the conflict before writing the failed structure.
This trades exact appearance for a usable result without silently blocking a route.

A railway-carrying structure supplies the rails through the gap left by the line
features and is not ready until both abutting ends are backed by landed feature
records. Level crossings remain separate features with the same join contract;
their equipment follows map tags and their appearance follows their own evidence.
The bridge/tunnel fallback does not supply a default crossing style. See the
[scope and four draft follow-ups](../plans/bridges-and-tunnels.md); these decisions
do not authorize real-place builds or filing those drafts.

## Amendment (2026-12-16): structure complexes

Accepted by the owner, following the combined shop-run precedent (one plan over
touching buildings, with per-building reads). Structures that share
three-dimensional volume or a carried route are planned and built as one
**structure complex**: one feature made of members. Typical members are a deck
with its supports, stair or ramp approaches, lift or stair towers, a shared
abutment, and parallel structures side by side.

- **Reads stay per member.** Each member keeps its own lidar deck height, evidence,
  recipe and fallback report. The combined plan sets only what is shared: matching
  levels at each join, approaches that meet ground, one clearance envelope and no
  duplicate supports where members touch.
- **Joining is a 3D test.** Members join when their volumes touch or overlap, or
  they carry one route. Structures that overlap only in plan view, on different
  layers, stay separate. A road, railway or river passing under a member is not a
  member: it keeps its own feature or ground, and the complex only protects its
  clearance.
- **Default is combined, built before any member exists.** A run built one member at
  a time cannot easily be regrouped (the shop-run lesson), so the grouping is
  decided before building.
- **A member can be split out and built alone.** Each member boundary records its
  cell, level and direction, as the railway join contract does. A member built alone
  refuses as not ready until its neighbour exists, or builds to the recorded level.
- **Undo.** The complex is the unit of undo, with one logical backup. A member has
  its own undo only if it was split out before building.

This replaces the first paragraph's one-feature-per-mapped-structure reading with
one-feature-per-complex; a lone structure is a complex of one member. The
three-dimensional ownership, recipe, fallback and railway-join decisions are
unchanged.

## Amendment (2026-12-26, PROPOSED, awaiting owner approval): bridge parts

Proposed under task 764. Not accepted; no code follows until the owner approves.
Cause (issue I-122): the pavements of a road bridge are mapped as their own
footway bridges, so each was planned as a separate stone footbridge with the road
railing between it and the road. The owner: "the real bridge is a single bridge
for both foot and road".

A bridge is planned as three kinds of part, as a roof is planned by parts:
**surfaces** (strips along the deck), **supports** (under the whole deck) and
**edges** (on the outer outline). Members keep their own evidence, lidar height,
recipe choice and fallback report. Only the parts are combined per complex.

### Which footway bridge is a pavement

The **host** is a road bridge, or the chain of road bridge members joined end to
end. A path bridge is a **pavement member** of a host only if all of these hold,
measured every block along the footway:

- **Beside.** The clear gap, centreline distance less half the mapped carriageway
  width less half the footway width (`width` tag, else 3), is at most 2 blocks.
  A negative gap (mapped overlap) qualifies. The river bridge's two footways
  measure about -0.8 to 1.4.
- **Parallel.** Local bearings differ by at most 20 degrees, and the footway stays
  on one side of the host centreline.
- **Within the span.** Both tests pass, between the host's ends (8 blocks of
  overrun allowed), for at least 90% of the footway's length. The host may be
  longer than the footway.
- **Same level.** Same map `layer`. When both deck heights are measured or
  inferred, they differ by at most 1 block. When either is unknown (as for all
  three river bridge members), the **settled ground** beyond each footway end is
  within 2 blocks of that beyond the matching host end. Settled ground is the
  median over the 15 columns continuing outward from the end. A single sample is
  not enough: one river footway end reads 3 below the road's on the abutment
  slope, while the settled values match.
- **Plain walkway.** Not steps, not `ramp`, `incline` or `covered`, and the road
  is not tagged as having no sidewalk on that side.

With two possible hosts, the smaller median gap wins. Anything else, including a
footbridge that stands apart, crosses over or runs at another level, stays its
own member with its own deck, supports and edges. A `split_out` member is never a
pavement. A member parameter `pavement_of` (a way id, or false) overrides the
test. Each path bridge near a host gets an inference line with the measured gap,
share alongside, level basis and verdict.

Known failures, all answered by the override:

- A detached footbridge within 2 blocks of the road, with unknown heights, is
  merged wrongly.
- A real pavement behind a wide verge or cycle strip stays separate.
- With unknown heights, a walkway at another level whose settled ground is within
  2 blocks of the road's at both ends is merged.
- A missing or wrong `lanes` or `width` tag shifts the gap.
- A footway that flares away, or carries on past the road bridge, stays separate
  and may still be refused for overlap.

Grouping happens when complexes are proposed, so a host and its pavement members
are one spec and one feature although their carriers differ. A footway whose host
is already built without it is refused with a regroup message, not built beside it.

### Parts and vocabulary

The vocabulary is closed. A part outside it is a stated **gap**: recorded in the
plan with a reason and not built, never faked. As with roof parts, a spec may list
`bridge_parts` rows with `part`, `sources` and exactly one of `builds` or `gap`.

| Group | Parts | Rule |
| --- | --- | --- |
| surface | `carriageway`, `pavement`, `cycle_lane`, `kerb` | A strip has a side, an offset band, a material and a level. |
| support | `pier`, `abutment` | Placed once. |
| edge | `railing` (iron bars), `parapet` (stone brick wall), `wall` (covered decks), `none` | Outer outline only. |

Gaps at first: arches, trusses and cables; a continuous top rail; kerb bollards;
lamp posts; central reservations; pavements known only from the road's `sidewalk`
tags; raised or cantilevered walkways; strip width varying along the deck; rail
and water hosts.

**Surfaces.** The carriageway keeps the road's material and width. Each pavement
member gives one strip from the carriageway edge to its median outer offset, at
least a kerb column plus 2 walkable columns, filling any gap. Columns are assigned
by distance from the host centreline, so diagonal bridges have no holes. The
material follows the footway's `surface` tag (`paving` when untagged). A cycleway
not open to pedestrians is a `cycle_lane`; a shared one is a `pavement`. The kerb
is one smooth stone column beside the carriageway, as in the ground layer. Strips
are flush with the deck (see the open decisions). A pavement member's own
footbridge recipe (stairs, piers, parapets) is not built.

**Level.** The combined deck has one level: a measured height beats an inferred
one, which beats unknown, and the host wins a tie.

**Supports.** Pier spacing and recipe come from the host. Each pier row and
abutment spans the whole combined width once and avoids every member's crossed
routes. Pavement members add no supports.

**Edges.** A deck column gets no edge toward deck of the same complex at the same
level, so there is nothing between road and pavement, or between touching
carriageways. Each outer side takes the outermost strip's edge read, else the
host's, else the carrier default. Route ends, building landings and approach
mouths stay open. Pavement strips follow the host's approaches and keep a paved
connection to each mapped footway end.

### Built bridges, split, pins

- **Built bridges do not change by themselves.** Recorded plans stay as built;
  reconcile is unaffected. Spans with no qualifying footway plan as now.
- **Combining a built bridge** is a regroup: write one spec, retire the old specs
  (a leftover spec still reserves its volume), undo the old features newest
  first, apply the combined plan. Each live write needs the owner's go-ahead. A
  later overlapping build that blocks an undo is reported.
- **River bridge.** The built stone footbridge (`structure_54_m26_3`) stays, as
  the owner chose, until that regroup removes it and the built road bridge
  (`structure_54_m26_1`) and rebuilds both with the unbuilt second footway. The
  held road-over-railway bridge (`structure_54_m36_1`) records no mapped footway
  bridge and keeps its spec and planned deck levels.
- **Split.** A host splits out together with its pavement members. A pavement
  member alone cannot be split out, having no supports.
- **Pins.** A pinned host level applies to its strips. A footway with a saved
  `split_out` or a route pin at another level is not a pavement. Rail joins and
  railway planning are unchanged; a widened deck over rails re-saves its planned
  decks.

### No sideways shift

The task 760 shift (move an overlapping footbridge clear) is not wanted in any
case. A same-level overlap is a pavement; an overlap at another level is a real
crossing and must stay where mapped. Other overlaps keep the existing yield, else
a reported refusal. The work stays parked on `parked/760-footbridge-shift`; task
760 closes on approval.

### Acceptance

1. Synthetic, unknown heights: a 4-lane road bridge with a footway each side (one
   overlapping, one with a 1-block gap and one low ground sample at an end) gives
   one feature; carriageway, kerb and pavement strips; no edge block between
   strips; an unbroken outer rail; pier rows once, full width; a walkable route
   to all four footway ends; on a diagonal too.
2. Synthetic, each stays separate: 4-block gap, measured heights 3 apart, other
   layer, crossing, steps, no-sidewalk tag, `split_out`; the override works both
   ways.
3. Real dry run of the river road bridge: one deck with both pavements, no
   internal railing, gaps listed.
4. Owner verdict in game.

### Follow-up tasks

1. Pavement test, cross-carrier grouping, `pavement_of`, sidewalk tags in
   structure evidence, inference lines. Non-builder.
2. Combined surfaces, supports and edges, parts and gap report; acceptance 1 and
   2. Non-builder, after 1.
3. Regroup of saved and built specs; split and pin rules. Non-builder, after 2.
4. River bridge trial: dry run, undo and apply with go-ahead, verdict. Builder,
   after 3.

### Open owner decisions

- **Approve the pavement rule?** Recommended: yes.
- **Pavement flush or raised half a block?** Recommended: flush behind a stone
  kerb line, matching streets at both ends and keeping the tarmac colour (raising
  needs slabs, which have no matching grey).
- **Kerb bollards and lamp posts in the first version?** Recommended: no; list
  them as gaps. Lamp posts can follow as street furniture from mapped or
  photographed points.
