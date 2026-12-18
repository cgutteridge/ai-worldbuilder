# `lib/` — shared libraries

Importable tool code, grouped by topic. Bare imports (`import cell_journal`)
still work: `script_env` puts each `lib/<category>/` directory on `sys.path`
ahead of `scripts/` (where CLI wrappers with the same names live).

| Category | What lives here |
| --- | --- |
| `geo/` | World frame, cell maths and segment distances (`cellmath.segment_distance`), OSGB / WGS84 helpers |
| `blocks/` | BlockStore; block IDs and state properties (`block_store.block_id`, `state_props`, `state_prop`); surface and plant recognition (`surface_probe`); shared ground surface palette (`ground_palette`); MCP / player helpers, atomic JSON |
| `journal/` | Cell journal, registry helpers, completion gaps (`cell_gaps`), registry coverage rollup |
| `sources/` | Place sources, lidar, vector map, OSM footprints, railway and structure (bridge/tunnel deck height) evidence |
| `layers/` | Ground / trees / decor passes; shared ownership, mask and probe helpers (`layer_common`); seeded ground dressing (`ground_dressing`); tree voxels, masks |
| `builds/` | House builder; feature orchestration (`feature_build.py`), spec validation (`feature_spec.py`), roof zones (`feature_roof_zones.py`), doors (`feature_doors.py`), facades (`feature_facade.py`), details and PV (`feature_details.py`); shared roof geometry, door-stoop helpers (`stoop.py`), half-block-cell roof fit (`roof_octant.py`), pure railway corridor plans (`railway_plan.py`), journalled railway feature integration (`railway_feature.py`) and the pure structure recipe planner for bridges, footbridges, viaducts, culverts and tunnels (`structure_plan.py`, #597; journalled structure feature `structure_feature.py`, #598) |
| `site/` | site_kit (canonical `AIR_IDS`; callers name their own air extras/exclusions), lock, live apply wrapper (`site_apply.py`), review archiving, recover, status, cleanup |
| `evidence/` | Evidence / contact sheets, registered aerials, shared imagery download plans and run-log records |
| `runtime/` | Explicit unattended execution (`run_mode.is_unattended`) |
| `audit/` | Floaters, roof lint, name / stale-term / documentation-path audits |

Colocated `test_*.py` modules are discovered by `scripts/run_tests.py`.

Agent-facing commands stay under `scripts/` (often thin wrappers that run the
library module as `__main__`). Prefer `python3 scripts/<name>.py …` so skills
and rules keep working without path rewrites.
