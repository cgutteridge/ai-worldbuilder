# Reference run token table: cell 53,-41 swarm run, 2026-11-25

Saved 2026-11-28 because sub-agent transcripts are deleted after about 30 days by default
(`cleanupPeriodDays`). Source for the cost-audit plan
(`docs/plans/cost-audit-single-build-plan-2026-11-25.md`). No transcript text is kept here.

## Method

- Source: `~/.claude/projects/-Users-cjg-Projects-ai-worldbuilder/3f5c0228-e49a-41de-9ee0-74bcf631545d/subagents/agent-<id>.jsonl`
  (27 agents) and `.../3f5c0228-e49a-41de-9ee0-74bcf631545d.jsonl` (orchestrating session).
- One assistant API call appears as up to three records (one per content block, same usage). The
  script keeps one record per message id. The handoff's 49-turn figure for the Grosvenor designer
  counted records, not calls (36 calls).
- Columns: calls = API calls; fresh = `input_tokens`; cache create = `cache_creation_input_tokens`;
  cache read = `cache_read_input_tokens`; output = `output_tokens`; ctx0 = total context of the
  agent's first call; span = seconds from first to last record (machine clock, includes waiting; not
  active time). Start is local machine time.
- The harness's own "subagent tokens" figures match none of these fields; do not use them as billing.
- **Transcripts can still grow.** The Somerset designer (`Design Somerset Rd w176491784`) was resumed
  at 15:31 on 2026-11-25, after the run ended. That one call re-created an 83,386-token context from
  scratch (cache read 0), so its cache creation here is about double what I first measured (and it
  shows 30 calls, not 29). It is a concrete example of what an idle gap costs: the cache expired
  and the whole context was sent again. The earlier figures in the plan (calls 428, cache creation
  1.74 M) were taken before this and are slightly low; cache read is unchanged.

## Per agent

| Start | Agent | Role | Model | Calls | Fresh | Cache create | Cache read | Output | ctx0 | Span (s) | Tool calls |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 01:08 | Design Drummond Arms w176491783 | designer | opus-5-5 | 14 | 28 | 77,257 | 888,582 | 3,562 | 55,546 | 124 | Bash 13, SubagentHandback 1 |
| 01:08 | Design Grosvenor Rd w176208517 | designer | opus-5-5 | 29 | 58 | 81,437 | 1,931,830 | 6,300 | 55,546 | 426 | Bash 27, TaskStop 1, Read 1, SubagentHandback 1 |
| 01:08 | Design building w176492029 | designer | opus-5-5 | 17 | 34 | 76,522 | 1,075,678 | 5,003 | 55,535 | 156 | Bash 15, Read 1, SubagentHandback 1 |
| 01:08 | Design Somerset Rd w176491784 | designer | opus-5-5 | 30 | 62 | 165,666 | 1,976,343 | 6,999 | 55,544 | 51,779 | Bash 27, Read 1, SubagentHandback 1 |
| 01:08 | Design Grosvenor Rd w175875550 | designer | opus-5-5 | 36 | 72 | 85,358 | 2,533,608 | 7,831 | 55,546 | 356 | Bash 34, Read 1, SubagentHandback 1 |
| 01:08 | Design kindergarten w175427579 | designer | opus-5-5 | 7 | 14 | 68,576 | 381,993 | 2,666 | 55,544 | 143 | Bash 6, SubagentHandback 1 |
| 01:08 | Design Upper Grosvenor w176492529 | designer | opus-5-5 | 24 | 48 | 81,258 | 1,629,876 | 7,112 | 55,549 | 532 | Bash 22, Read 1, SubagentHandback 1 |
| 01:33 | Build kindergarten w175427579 | builder | sonnet-5-5 | 26 | 58 | 181,358 | 1,595,188 | 4,411 | 55,491 | 11,182 | Bash 17, Monitor 3, Read 2, ToolSearch 1, TaskStop 1, SubagentHandback 1 |
| 01:52 | Build Drummond Arms w176491783 | builder | sonnet-5-5 | 8 | 16 | 62,653 | 423,644 | 1,681 | 55,520 | 192 | Bash 7, SubagentHandback 1 |
| 01:56 | Build hall w176492029 | builder | sonnet-5-5 | 6 | 12 | 26,887 | 347,608 | 1,549 | 55,580 | 276 | Bash 5, SubagentHandback 1 |
| 02:01 | Build Grosvenor pair w175875550 | builder | sonnet-5-5 | 17 | 38 | 32,857 | 1,091,364 | 3,115 | 55,630 | 266 | Bash 12, Monitor 2, ToolSearch 1, SubagentHandback 1 |
| 02:06 | Build Grosvenor three w176208517 | builder | sonnet-5-5 | 13 | 28 | 32,911 | 812,181 | 2,709 | 55,701 | 170 | Bash 9, Monitor 2, ToolSearch 1, SubagentHandback 1 |
| 02:09 | Build Upper Grosvenor w176492529 | builder | sonnet-5-5 | 5 | 10 | 26,078 | 281,743 | 1,540 | 55,708 | 202 | Bash 4, SubagentHandback 1 |
| 02:13 | Build Somerset Rd houses w176491784 | builder | sonnet-5-5 | 27 | 56 | 40,032 | 1,834,462 | 5,467 | 55,731 | 699 | Bash 20, Monitor 5, ToolSearch 1, mcp__terminal__read_terminal 1, SubagentHandback 1 |
| 02:35 | Apply ground layer 53,-41 | builder | sonnet-5-5 | 6 | 12 | 63,167 | 300,291 | 1,682 | 55,629 | 177 | Bash 5, SubagentHandback 1 |
| 08:24 | Design Welbeck 2 houses w176648804 | designer | opus-5-5 | 16 | 34 | 108,714 | 976,834 | 4,648 | 55,741 | 500 | Bash 13, SubagentHandback 2, Read 1 |
| 08:24 | Design Welbeck 10 houses w176492032 | designer | opus-5-5 | 16 | 32 | 78,259 | 1,032,400 | 5,529 | 55,793 | 327 | Bash 15, SubagentHandback 1 |
| 08:24 | Design Welbeck 2 houses w176208512 | designer | opus-5-5 | 13 | 26 | 72,119 | 790,870 | 3,944 | 55,780 | 156 | Bash 11, Read 2, Write 1, SubagentHandback 1 |
| 08:30 | Build Welbeck 2 houses w176648804 | builder | sonnet-5-5 | 5 | 10 | 66,777 | 246,507 | 2,972 | 55,814 | 84 | Bash 5, Read 1, SubagentHandback 1 |
| 08:32 | Build Welbeck 10 houses w176492032 | builder | sonnet-5-5 | 24 | 50 | 42,520 | 1,653,647 | 5,195 | 55,894 | 807 | Bash 16, Monitor 5, ToolSearch 1, Read 1, SubagentHandback 1 |
| 08:45 | Build Welbeck pair w176648804 | builder | sonnet-5-5 | 8 | 16 | 27,373 | 468,122 | 1,953 | 55,763 | 196 | Bash 7, SubagentHandback 1 |
| 08:49 | Build Welbeck south pair w176208512 | builder | sonnet-5-5 | 6 | 12 | 25,959 | 342,293 | 1,791 | 55,934 | 99 | Bash 6, SubagentHandback 1 |
| 09:09 | Redo ground layer 53,-41 | builder | sonnet-5-5 | 24 | 50 | 76,638 | 1,543,458 | 4,861 | 55,689 | 774 | Bash 18, Monitor 4, ToolSearch 1, Read 1, SubagentHandback 1 |
| 09:23 | Design trees layer 53,-41 | designer | opus-5-5 | 8 | 16 | 66,036 | 433,333 | 2,675 | 55,743 | 67 | Bash 7, SubagentHandback 1 |
| 09:26 | Apply trees layer 53,-41 | builder | sonnet-5-5 | 8 | 18 | 26,258 | 467,116 | 1,511 | 55,919 | 93 | Bash 5, Monitor 1, SubagentHandback 1 |
| 09:27 | Design decor layer 53,-41 | designer | opus-5-5 | 10 | 20 | 28,154 | 592,627 | 2,417 | 55,769 | 79 | Bash 8, Read 1, SubagentHandback 1 |
| 09:29 | Apply decor layer 53,-41 | builder | sonnet-5-5 | 26 | 54 | 103,335 | 1,623,615 | 5,245 | 55,928 | 2,357 | Bash 20, Read 4, Monitor 1, SubagentHandback 1 |

## Totals

| Group | Calls | Fresh | Cache create | Cache read | Output |
| --- | --- | --- | --- | --- | --- |
| 12 designers | 220 | 444 | 989,356 | 14,243,974 | 58,686 |
| 15 builders | 209 | 440 | 834,803 | 13,031,239 | 45,682 |
| 27 agents | 429 | 884 | 1,824,159 | 27,275,213 | 104,368 |
| Orchestrating session (Sonnet 5.5), read 2026-11-28 | 225 | 580 | 850,755 | 43,712,214 | 150,510 |

Orchestrator tool calls by kind when first measured (221 calls): Bash 51 (other), `cell_registry.py`
34, Agent 19, git 10, `cell_marker.py` 9, `aerial_mosaic.py` 7, `site_patrol.py` 7, `update_plan` 7,
`wrap_up` 5, Write 2, Edit 2, and one each of Skill, Read, sleep, SendMessage, `site_status.py`.

## Script used (read-only; parses the agent transcripts)

```python
import json,glob,os,re,sys
from datetime import datetime
D=os.path.expanduser('~/.claude/projects/-Users-cjg-Projects-ai-worldbuilder/3f5c0228-e49a-41de-9ee0-74bcf631545d/subagents')
def ts(s): return datetime.fromisoformat(s.replace('Z','+00:00')).timestamp()
out=[]
for f in sorted(glob.glob(D+'/agent-*.jsonl')):
    aid=os.path.basename(f)[6:-6]
    meta=json.load(open(f[:-6]+'.meta.json'))
    rows=[json.loads(l) for l in open(f)]
    by={}; order=[]
    tool_uses={}
    for r in rows:
        if r.get('type')=='assistant':
            m=r['message']
            if m['id'] not in by: order.append(m['id'])
            by[m['id']]=r
            for c in m.get('content',[]):
                if c.get('type')=='tool_use': tool_uses[c['id']]=(c['name'],c['input'])
    u=[by[i]['message']['usage'] for i in order]
    S=lambda k:sum(x.get(k,0) for x in u)
    models={by[i]['message']['model'] for i in order}
    tools={}
    for nm,_ in tool_uses.values(): tools[nm]=tools.get(nm,0)+1
    stamps=[ts(r['timestamp']) for r in rows if r.get('timestamp')]
    out.append(dict(agent=aid,desc=meta.get('description'),model=sorted(models),calls=len(order),
      fresh=S('input_tokens'),cc=S('cache_creation_input_tokens'),cr=S('cache_read_input_tokens'),out=S('output_tokens'),
      first_ctx=(u[0].get('input_tokens',0)+u[0].get('cache_creation_input_tokens',0)+u[0].get('cache_read_input_tokens',0)) if u else 0,
      tools=tools,wall=round(max(stamps)-min(stamps)),start=datetime.fromtimestamp(min(stamps)).strftime('%H:%M')))
json.dump(out,open(sys.argv[1],'w'),indent=1)
```

The orchestrator totals were made with the same one-record-per-message-id rule over the session file.
