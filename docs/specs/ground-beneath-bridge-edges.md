# Surface ground beneath built bridge edges

## Evidence

The Thomas Lewis Way ground was rebuilt after the bridge and passed write readback. A subsequent live scan around the photographed border lines found 60 black concrete positions still owned by ghost ground. The ground reports for both cells record all 60 columns as `structure build`. All pass the existing vertical clearance test when admitted as candidates. The built bridge owns blocks above them, but all 60 fall outside the mapped deck outline and were therefore excluded from the bridge candidate set. This sample does not establish the cause of every dark block under the bridge.

The house-eaves follow-up (#655, [ground beneath eaves](ground-beneath-eaves.md)) shares the ground eligibility code and has a different source for its candidate outline. Coordinate changes to shared helpers and tests. The bridge task has no implementation dependency on #655. The earlier mapped-bridge ground repair (#298) and rebuild-order repair (#641) address different parts of the workflow. The water-body task (#661) owns support depth and water placement.

## Deliverable

In `lib/layers/ground_layer.py`, extend the bridge candidate set using supported geometry from active, landed bridge records. Use the built deck and edge as a hint for where to test, then decide at the evidenced ground elevation using the actual owned blocks and protected clear air. Preserve piers, foundations, buildings, both decks in a crossing, water and required clearance. Retain mapped-deck handling for existing records without reliable built geometry. Stale, undone, unlanded or ambiguous geometry cannot extend the candidate set.

Keep the change bounded to ground eligibility and its inputs. Reuse `layer_common.py` and `structure_feature.py` where suitable. Document the landed-data source and precedence. Keep one shared path for eligibility so the dry and apply planners receive the same inputs. Bridge geometry changes, pier extensions, water-body generation and world rebuilds are outside this task.

Ground planning reads levels and written blocks from the latest active, landed structure journal entry. A single bridge with usable levels can extend the mapped candidate area where a recorded deck-level state still matches the current owner and the saved block. Rail bridges write within the deck columns, so the highest recorded solid in each column anchors sloping decks and their wings. Multi-member records and records without usable levels rely on the mapped outline. At a built edge, the bridge clearance check takes precedence over the eave allowance for buried margin fill. Ground planning requires a recognized terrain or placeholder surface at or below the lidar elevation and checks current ownership and protected air from every neighboring structure.

## Acceptance

- A synthetic landed deck extends past its mapped outline. The ground pass plans evidenced terrain beneath the built edge at the correct height. A pier or other obstruction at terrain still refuses the column. The existing mapped-only case still passes.
- A bridge crosses over a building. Ground is planned on eligible terrain beyond the building under the deck edge. No write enters the building, its foundation, the deck or reserved air.
- A bridge crosses over another bridge. Ground is planned below both spans where eligible. No write touches either deck, either set of supports or either reserved clearance volume. Include a column blocked at terrain.
- Exercise the landed ownership and clearance inputs through both normal ground planning entry points with synthetic data. Cover the mapped fallback and the rejection of inactive geometry. Keep existing water and structure-top refusals.

For a separately authorised world refresh after landing, check both snags on the bridge-ground issue (I-103). For the original ghost ground under the span (S-190), finished terrain should replace the photographed ghost strip wherever eligible. For the black lines at the borders (S-195), the lines should disappear beneath eligible built edges while both the roadway and the bridge supports and clearance stay intact.
