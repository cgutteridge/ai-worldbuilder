# Roof stair defaults (#462)

The owner called the Papa John's roof “great” in the November 30 parade handoff, satisfying the
feature-roof verdict needed before making #434's slope rule the default. The house in-game check is
still a separate rebuild step for the coordinator and owner; this ticket makes no live changes.

## Change

Omitted `roofs[label].stairs` now uses the slope rule on feature heightfield roofs. Explicit `"fit"`
still selects the existing volume fit; the surface-fit option remains opt-in. Both volume fits share
the corrected rim candidates: one overhang layer, with full blocks allowed when they fit the design.
House columns use the designed rectangular hip gradient to reject interior terrace stairs facing across
or downhill on the unsnapped surface. Creases combine their tied planes so both valid uphill facings
survive. Irregular outlines without a rectangular surface retain heightfield stairs; flatish house
roofs are unchanged.

A slope passes the 0.15 m/m gradient-magnitude threshold and must have a positive component toward its
stair facing. This preserves gentle rotated slopes. A fitted slope crossing into another fitted sloped
volume survives the seam; a flat or unfitted neighbour remains a volume step. Known flat layers stay
level. Unfitted feature slopes keep heightfield stairs and produce a warning to request `surface: "fit"`.
`flat_tol_m` stays at 1.5 m; gentle fitted gables may still need a lower value (the regression uses 0.3 m).

## Read-only dry runs

Baseline: `7f9ac2584b72e057e347203eacd0756da4c65840`. Both cases use existing Southampton specs and
cached evidence, without changing them. The house modes override `roof_fit` in memory; feature default
removes `stairs` in memory, while feature fit explicitly selects it. Counts below include every placed
block in the roof-material family, including underlay, and exclude air and other material families.
The script calls the planners directly with read-only region-file access: no preview, journal, apply,
server save, player move, spec write or model call.

| Case | Before stairs / slabs / full blocks | After stairs / slabs / full blocks |
| --- | --- | --- |
| Upper Grosvenor house, columns | 420 / 26 / 350 | 419 / 27 / 350 |
| Same house, octant | 284 / 10 / 1432 | 265 / 10 / 1451 |
| Papa John's, omitted stairs | 33 / 50 / 35 | 33 / 50 / 35 |
| Papa John's, explicit fit | 30 / 51 / 56 | 30 / 51 / 56 |

The octant house misses 511 of 13,629 designed half-block cells, down from 543. The feature default
reports 36 kept stair candidates (16 rim, 20 slope) and two flat-layer candidates made level blocks;
later deck/facade finishing already replaces those cells, so its final family totals stay equal. An unchanged
final count here is not evidence that the default rule was bypassed. The synthetic three-volume fixture
shows the final membrane effect directly: 136 / 0 / 124 before, 118 / 2 / 140 after (stairs / slabs / full).

Input SHA-256 (world specs remain uncommitted and may change independently):

- `houses_upper_grosvenor_road_w176492529.json`: `4a6c42d4f6c217e14e9d909d77d28adeafba4b56c85e6f15c6f153ef09ebbeb3`
- `w149814013.json`: `5e683864026851f9845a4e3bdb568461b21ca728bb52ecf6b12c497f23ea38bf`

Save the following snippet as `/tmp/roof-default-counts-462.py`, then run it against both checkouts:

```sh
AI_WORLDBUILDER_RUN_METRICS_FILE=/tmp/ai-worldbuilder-swarm-502-515-462.jsonl \
python3 /tmp/roof-default-counts-462.py --tool-root <checkout> --world southampton-build \
  --world-root /Users/cjg/Projects/ai-worldbuilder/worlds/southampton-build
```

```python
import argparse, contextlib, io, json, sys
from pathlib import Path
from unittest.mock import patch
p=argparse.ArgumentParser(); p.add_argument('--tool-root', required=True); p.add_argument('--world', required=True); p.add_argument('--world-root', required=True); a=p.parse_args()
sys.path[:0]=[a.tool_root, str(Path(a.tool_root)/'scripts')]
import script_env
from active_world import set_world_root
set_world_root(Path(a.world_root))
import house_build as H, feature_build as F
from site_kit import planning_world
from roof_material import family_variants

def counts(plan, materials):
 names={n for m in materials for n in family_variants(m).values()}
 out=dict(stairs=0, slabs=0, blocks=0)
 for s in plan.cells.values():
  n=s.removeprefix('minecraft:').split('[')[0]
  if n in names: out['stairs' if '_stairs' in n else 'slabs' if '_slab' in n else 'blocks']+=1
 return out
root=Path(a.world_root)
for mode in ('columns','octant'):
 s=H.load_spec(root/'site/builds/houses_upper_grosvenor_road_w176492529.json')
 s['roof_fit']=dict.fromkeys(s['roofs'],mode)
 with patch.object(H,'fresh_planning_world',planning_world), contextlib.redirect_stdout(io.StringIO()) as log:
  b=H.Build(s); plan=b.build()
 print(json.dumps({'case':'house '+mode,'counts':counts(plan,s['roofs'].values()),'roof_lines':[x for x in log.getvalue().splitlines() if 'roof' in x]}),flush=True)
for mode in ('default','fit'):
 s=F.load_spec(root/'site/builds/w149814013.json')
 for r in s['roofs'].values():
  if mode=='default': r.pop('stairs',None)
  else: r['stairs']='fit'
 with contextlib.redirect_stdout(io.StringIO()) as log:
  b=F.Build(s,world=planning_world()); plan=b.build()
 materials=[r['material'] for r in s['roofs'].values()]
 print(json.dumps({'case':'feature '+mode,'counts':counts(plan,materials),'roof_lines':[x for x in log.getvalue().splitlines() if 'roof stairs' in x]}),flush=True)

```

## Checks

Focused runner stems: `test_slope_stairs`, `test_house_build`, `test_roof_octant`,
`test_roof_geometry`, `test_feature_build`, `test_feature_roof_fit`, and `test_feature_roof_zones`.
Synthetic regressions cover default flat-layer steps, uphill versus downhill gentle diagonal slopes,
a fitted region seam through the full feature builder, a seam into flat/unfitted neighbours, house
terrace stairs, full rim blocks, and the unfitted-surface warning. Historical geometry digests remain
unchanged. The material-ownership zone test now expects a full brick at its known flat-layer step.
Normal pre-commit hooks run the complete single-flight suite with the bounded flock wait.

Temporary full logs: `/tmp/462-before.log`, `/tmp/462-after-final.log`, `/tmp/462-*-test.log`,
and `/tmp/462-commit.log`. These logs support the run; the evidence and reproduction recipe above
are durable. Independent review and the local merge belong to the coordinator.
