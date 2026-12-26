# ai-worldbuilder: agent entry point

Reusable AI tool for building Minecraft worlds from real-place evidence.
Exactly one **active world** at a time (`active_world.py`; CLIs take required `--world <name>`).

## Start

**Codex swarm (start or resume):** Check the [5-hour budget](docs/agents/parallel-task-wave.md#budget-first) before repository preflight. Then use `parallel-task-wave` for the tool tracker.

1. Identify the open save with `python3 scripts/which_world.py` (read-only; no selected world/providers; requires local `lsof` process visibility). Unknown or ambiguous identity fails. Pass `--world <dirname>` on place-touching commands (required; no silent default; e.g. `--world my-world`). Confirm: `python3 -c "from active_world import set_world, gameworld_id; print(set_world('my-world'), gameworld_id())"`.
2. Sweep unmerged branches and leftover worktrees: `python3 scripts/ship_branch.py sweep` (ADR 005).
3. System tracker first when work is **tool** engineering: use `worldbuilder-tasks` to read `tasks/index.json`. Before creating/updating tasks or starting/resuming a task builder, follow the builder-task flag and dispatch gate in [model and effort](docs/agents/model-and-effort.md#task-model-requirement). Tool task waves use `parallel-task-wave`.
4. If work is **world** (cell registry, issues, place builds), use the active checkout under `worlds/` — do not put world work in `tasks/`. If unclear tool vs world, **ask**.

## Always

- **Owner questions:** when a command or skill needs confirmation, a choice or an owner decision, follow [owner confirmation](rules/owner-confirmation.md); for wording, what to ask and what to decide, follow [owner communication](rules/owner-communication.md). Ask in chat directly or through the orchestrator; check before any undo. Visual/place judgements remain owner-only.
- Platforms: tool commands and skills use POSIX shell + `python3` (macOS/Linux/WSL 2); native Windows is WSL-first. Setup and GDAL/PROJ requirements: [instance setup](docs/minecraft-instance-setup.md#tool-platforms-and-dependencies).
- Place memory lives under the active world's `site/`, `registry/`, and `config/` (inside `worlds/`), not in the tool tracker. Progress SoT is `registry/` via `scripts/cell_registry.py`.
- Tests: colocated `lib/<category>/test_*.py` and `scripts/test_*.py`. Run with `python3 scripts/run_tests.py` or `python3 scripts/run_tests.py --only <stem>`. The closed bake-off under `bakeoff/` is historical and stays out of that default suite; `python3 scripts/run_tests.py --bakeoff` opts in.
- Once per clone: `python3 scripts/install_git_hooks.py` (blocks system-tracker edits on `task/*` branches; runs `scripts/run_tests.py`, on `task/*` only the changed-file subset).
- **Branch gate:** follow [ADR 005](docs/adr/005-branch-gate.md#decision) for task branches, direct-to-main documentation and tracker edits and hook checks. [Review scope](docs/adr/005-branch-gate.md#review-scope-2026-12-20) follows tool-repository changes; pure world builds use build checks and owner verdicts without code review.
- **Closing a thread:** after the `done` skill's green bar (a user-level skill, not in this repo; without it, confirm decisions are recorded and claimed work is finished) and before `thread-cleanup`, run `python3 scripts/ship_branch.py sweep`. Use [one local ownership inventory](docs/agents/parallel-task-wave.md#other-worktrees-at-close) to separate this scope from other work. Preserve/report unrelated or unknown work as a separate gap; it does not block closing completed work here. Tracker or docs-only strays may be merged with `--merge-docs-only` when that matches the owner's intent; never auto-merge code.
  **Mark the thread swept (last step, only when safe to archive):** the `🧹` means the thread can be archived without losing work or leaving stray files. Add it only after the sweep and `thread-cleanup` are finished and both checks pass: the sweep lists no unmerged branch or leftover worktree belonging to this thread, and `git status --short` shows no uncommitted or untracked file from this thread. Other owners' unrelated work does not block the broom; name it in the closing message. If either check fails, set no icon, and say what is left. Then rename the thread to `🧹 <thread name>` (broom, one space, then the name). Read the current name with the host's session or thread tool and set the new one with its title tool (for example `set_session_title`). If the name starts with `🧹` already, leave it; if new work starts in a thread that carries it, drop the icon until the thread is swept again. If no tool can read the current name, invent a short, sensible name for what this thread did, such as `🧹 tasks 134, 234, 209` or `🧹 task 134 footbridge fixes`. If no tool can set a title at all, say the intended name in the closing message instead.

## Read when needed

- Finding where something lives (tools, configs, providers, registry, bake-offs, ghost and dry-run commands): [docs/agents/layout.md](docs/agents/layout.md).
- Downloading imagery (shared plan-and-log rule, no size flag), adding a provider, converting coordinates, running a live-world command or a slow command, or using sound cues: [docs/agents/world-and-live-commands.md](docs/agents/world-and-live-commands.md).
- Reading, adding or changing a tool task, or being asked to publish or fetch a ticket: [docs/agents/issue-tracker.md](docs/agents/issue-tracker.md) (the system tracker is `tasks/index.json`; `scripts/tasks.mjs` lists, shows and updates status; mutate on `main` and commit immediately; `status doing` records `--app` and `--working-in` on the task row; never from a `task/*` worker).
- Starting a session or subagent, or planning an overnight run: [docs/agents/model-and-effort.md](docs/agents/model-and-effort.md) (when a task is a stretch, ask before raising model or effort; overnight skips stretch tasks).
- Spending spare token budget with nobody answering (tasks, then rebuild-tests, then fresh cells, parking every question): skill `burn`.
- Drafting or reviewing a tool task or spec generator (generic over place and provider, fixes go in the tool, scope limits): [docs/agents/tool-principles.md](docs/agents/tool-principles.md).
- Glossary or ADR work, or exploring an unfamiliar area: [docs/agents/domain.md](docs/agents/domain.md).
- Adding or renaming a skill: skills live in `.agents/skills/`; `.claude/skills/` holds generated stubs. Run `node scripts/check-skill-stubs.mjs --write`, then `python3 scripts/run_tests.py --only test_skill_stubs`.
- Review judgement: [CODING_STANDARDS.md](CODING_STANDARDS.md) (mechanical rules live in the hook).
