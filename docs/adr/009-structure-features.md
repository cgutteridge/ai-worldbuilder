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
