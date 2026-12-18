# Combined feature member claims

The cell registry treats non-house rows, structure complexes and stations as
combined features. Their proposal `refs` list names the way members reserved by
the combined plan. Stations additionally expose `claims` and retain their full
source refs as `evidence_refs`: railway tracks remain owned by railway features,
and station nodes are evidence rather than buildable way members.

Before coverage filtering or writing any `plan_feature` note, the registry
compares claims. The combined proposal with more distinct member refs wins an
overlap; stable proposal ids break ties. A smaller overlapping proposal is
withheld in full and the CLI prints which combined feature claims its members.
An unrelated bridge or row remains eligible. This rule also runs during local
readiness audits and prepare, so the same member cannot become separate plans
through those paths.

If a station or structure complex includes independently landed members, its
deferred row names each owning feature and the shared refs, with an explicit owner regroup
decision. Recording proposals leaves those members and the combined plan alone.
There is no automatic undo, dismissal or rebuild of landed members. An owner can
choose the existing split-member workflow or decide how to regroup separately.
Saved split-member specs release those refs to their separate feature proposals.
Non-house rows retain their existing behavior: landed buildings stay with their
recorded owners, while only the unbuilt remainder can form a new row.

Newly recorded combined plans store every claim on the note's `refs:` line, so
coverage works before a build spec exists. Saved specs supply durable member
refs. The shared rules in `lib/journal/feature_kinds.py` define typed feature
identity, spec validation, proposal dispatch and member extraction; readiness
and prepare consume those same rules. Registry verification validates station
specs as well as structure and railway specs. All three typed kinds need map
and lidar coverage for a feature-scoped check, including touched neighbours.
