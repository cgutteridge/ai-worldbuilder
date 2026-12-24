#!/usr/bin/env python3
"""Default designer / builder model roles for place refine and bake-offs.

Every feature, trees, or decor task must name which model designs and which
builds. Defaults live in ``config/build-roles.json``; callers may override
per task or sitting. Lidar ghosts are mechanical and do not use this module.

Same designer and builder id → one session (both roles still declared).
Elements listed in the config's ``one_session_elements`` default the designer to
the builder. Different ids → designer writes the hand-off only; builder is sole apply owner.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from script_env import TOOL_ROOT

DEFAULT_PATH = TOOL_ROOT / 'config' / 'build-roles.json'

# Reading lists: the one place that says which rules each build role reads.
ROLES = ('orchestrator', 'designer', 'builder')
ELEMENTS = ('house', 'feature', 'ground', 'trees', 'decor')

_EVIDENCE = ('rules/evidence-order.md', 'rules/reference-token-budget.md')
_LIVE_EDIT = 'rules/radial-good-enough.md'
_DESIGNER_QUESTIONS = 'rules/build-roles.md#designer-questions-from-aerial--street-level'
_LAYERS = (
    'rules/handoff-layered-passes.md',
    'docs/adr/010-layered-pass-decisions.md',
)

_ORCHESTRATOR = (
    '.agents/skills/cell-orchestrator/SKILL.md',
    'rules/build-roles.md',
    'rules/slow-commands.md#execution',
    'rules/owner-confirmation.md (only when a confirmation or owner question arises)',
    'rules/owner-communication.md (only when asking the owner)',
)
_BUILDER = (
    'the hand-off (spec or evidence table)',
    'rules/build-workflow.md',
    'rules/slow-commands.md#execution',
    'rules/owner-confirmation.md (only when a command asks for confirmation)',
)
_GUARDS = 'rules/build-roles.md#guard-refusals-and-what-a-builder-may-change'
_HANDBACK = 'rules/feature-builds.md#evidence-handback-lines'
_SPECS = 'rules/feature-builds.md#viewing-and-editing-specs (scripts/site_spec.py)'
_LAYER_BUILDER = (
    'rules/handoff-layered-passes.md',
    'rules/process.md (section 2a, undo and repair)',
)

_DESIGNER = {
    'house': (
        _DESIGNER_QUESTIONS,
        *_EVIDENCE,
        _LIVE_EDIT,
        'rules/build-workflow.md',
        'rules/house-builds.md',
        _SPECS,
        'rules/frontage-and-evidence.md',
        'rules/craftsmanship.md',
        'rules/building-review.md',
    ),
    'feature': (
        _DESIGNER_QUESTIONS,
        *_EVIDENCE,
        _LIVE_EDIT,
        'rules/build-workflow.md',
        'rules/feature-builds.md (core; then only the topic files its table names)',
        _SPECS,
        'rules/craftsmanship.md',
        'rules/building-review.md',
        'rules/water-body-builds.md (water features only)',
    ),
    'ground': (
        *_EVIDENCE,
        _LIVE_EDIT,
        *_LAYERS,
        'rules/craftsmanship.md (ground palette)',
        "the cell's ground-finish evidence",
    ),
    'trees': (
        *_EVIDENCE,
        _LIVE_EDIT,
        *_LAYERS,
        'rules/craftsmanship.md (ground palette)',
        'rules/foliage.md',
        "the cell's ground-finish evidence",
    ),
    'decor': (
        *_EVIDENCE,
        _LIVE_EDIT,
        *_LAYERS,
        'rules/process.md (per-cell pass flow)',
        'rules/frontage-and-evidence.md (frontage work)',
    ),
}
_BUILDER_EXTRA = {
    'house': ('rules/house-builds.md#live-path', _SPECS, _HANDBACK, _GUARDS),
    'feature': (
        'rules/feature-builds.md#live-path',
        _SPECS,
        'rules/water-body-builds.md#live-path (water features only)',
        _HANDBACK,
        _GUARDS,
    ),
    'ground': _LAYER_BUILDER,
    'trees': _LAYER_BUILDER,
    'decor': _LAYER_BUILDER,
}


def reading_list(role: str, element: str) -> tuple[str, ...]:
    """Entries one role reads for one element type.

    An entry is a repo path, optionally with ``#heading-anchor`` and a
    parenthesised condition, or a short description of a non-rule input.

    @param role: one of ``ROLES``
    @param element: one of ``ELEMENTS``
    @returns: entries in reading order
    @raises ValueError: on an unknown role or element
    """
    if role not in ROLES:
        raise ValueError(f'unknown role {role!r}; expected one of {ROLES}')
    if element not in ELEMENTS:
        raise ValueError(f'unknown element {element!r}; expected one of {ELEMENTS}')
    if role == 'orchestrator':
        return _ORCHESTRATOR
    if role == 'designer':
        return _DESIGNER[element]
    return _BUILDER + _BUILDER_EXTRA[element]


def format_reading_lists(element: str) -> str:
    """Per-role reading lists for one element type, for agent prompts.

    @param element: one of ``ELEMENTS``
    @returns: prompt fragment
    """
    lines = [
        f'Reading lists ({element}). Read the list for the assigned role; a session '
        'with both roles reads both. Do not read rules/ as a whole.'
    ]
    for role in ROLES:
        lines.append(f'{role.capitalize()}:')
        lines.extend(f'- {entry}' for entry in reading_list(role, element))
    return '\n'.join(lines)


@dataclass(frozen=True)
class BuildRoles:
    """Resolved designer and builder models for one unit of work.

    @param tool: agent host id (e.g. claude-code, cursor)
    @param designer: model id that writes the evidence table / hand-off
    @param builder: model id that applies (sole SITE_OWNER apply owner)
    """

    tool: str
    designer: str
    builder: str

    @property
    def same_model(self) -> bool:
        """True when one model covers both roles."""
        return self.designer == self.builder

    @property
    def split_sessions(self) -> bool:
        """True when designer and builder must run as separate sessions."""
        return not self.same_model


def load_build_roles(path: Path | None = None) -> dict[str, Any]:
    """Load the build-roles config JSON.

    @param path: optional override path (tests); default ``config/build-roles.json``
    @returns: raw config dict
    @raises FileNotFoundError: when the file is missing
    @raises ValueError: when required keys are missing or empty
    """
    cfg_path = path or DEFAULT_PATH
    data = json.loads(cfg_path.read_text(encoding='utf-8'))
    if not isinstance(data, dict):
        raise ValueError(f'build-roles config must be an object: {cfg_path}')
    for key in ('tool', 'designer', 'builder'):
        val = data.get(key)
        if not isinstance(val, str) or not val.strip():
            raise ValueError(f'build-roles config missing non-empty {key!r}')
    single = data.get('one_session_elements', [])
    if not isinstance(single, list) or any(e not in ELEMENTS for e in single):
        raise ValueError(f'build-roles one_session_elements must be a list from {ELEMENTS}')
    return data


def resolve_roles(
    *,
    designer: str | None = None,
    builder: str | None = None,
    tool: str | None = None,
    element: str | None = None,
    config: dict[str, Any] | None = None,
    config_path: Path | None = None,
) -> BuildRoles:
    """Resolve designer/builder/tool with config defaults and overrides.

    When ``tool`` matches the config tool (or tool is omitted), missing
    designer/builder fall back to the config. When ``tool`` differs from the
    config tool and designer is omitted, designer defaults to the builder so
    both roles stay named without pulling another host's model ids. An
    ``element`` in the config's ``one_session_elements`` also defaults the
    designer to the builder; an explicit designer still wins.

    @param designer: optional designer override
    @param builder: optional builder override
    @param tool: optional tool override
    @param element: optional one of ``ELEMENTS``; selects per-element session rules
    @param config: optional pre-loaded config (skips disk)
    @param config_path: optional config path when ``config`` is None
    @returns: resolved roles
    @raises ValueError: when builder cannot be resolved
    """
    cfg = config if config is not None else load_build_roles(config_path)
    cfg_tool = str(cfg['tool']).strip()
    tool_out = (tool or cfg_tool).strip()
    builder_out = (builder or str(cfg.get('builder') or '')).strip()
    if not builder_out:
        raise ValueError('builder model id required (pass builder= or set config)')

    if designer is not None:
        designer_out = designer.strip()
        if not designer_out:
            raise ValueError('designer model id must be non-empty when passed')
    elif tool_out == cfg_tool and element not in cfg.get('one_session_elements', ()):
        designer_out = str(cfg['designer']).strip()
    else:
        designer_out = builder_out

    return BuildRoles(tool=tool_out, designer=designer_out, builder=builder_out)


def format_roles_line(roles: BuildRoles) -> str:
    """One-line declaration for prompts and sitting cards.

    @param roles: resolved roles
    @returns: human-readable designer/builder line
    """
    mode = 'one session' if roles.same_model else 'designer then builder'
    return (
        f'tool={roles.tool} designer={roles.designer} '
        f'builder={roles.builder} ({mode})'
    )


def format_roles_block(roles: BuildRoles, element: str | None = None) -> str:
    """Multi-line role brief for orchestrator / redo agent prompts.

    @param roles: resolved roles
    @param element: one of ``ELEMENTS`` to append that element's reading lists
    @returns: prompt fragment naming both roles and the session rule
    """
    lines = [
        f'Build roles: {format_roles_line(roles)}',
        f'- Designer model: {roles.designer} — evidence table + hand-off artefact; do not apply.',
        f'- Builder model: {roles.builder} — sole apply owner (SITE_OWNER); do not redesign from scratch.',
    ]
    if roles.same_model:
        lines.append(
            '- Same model for both roles: one session that still names design then build; '
            'do not skip the evidence table.'
        )
    else:
        lines.append(
            '- Different models: run the designer session first (no apply), record the '
            'hand-off path, then run the builder session to apply only.'
        )
    lines.append(
        '- Hand-off: non-house features → site/builds/<name>.json (feature_build); '
        'trees/decor → evidence table then layer script apply; ghosts are not AI work.'
    )
    lines.append(
        '- Scratch: other agents may share your scratchpad. Before writing a helper script '
        'or working file, make your own folder with `mktemp -d <scratchpad>/<task>-XXXXXX` '
        '(system temp folder if the session has no scratchpad) and keep those files there. Never '
        "run or edit another agent's files; read one only when the brief names it."
    )
    if element is None:
        lines.append(
            f'- Reading lists: rerun with --element {"|".join(ELEMENTS)}.'
        )
    else:
        lines.append(format_reading_lists(element))
    return '\n'.join(lines)


def main(argv: list[str] | None = None) -> int:
    """CLI: show defaults or resolve overrides.

    @param argv: optional arg list
    @returns: exit code
    """
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument(
        '--config',
        type=Path,
        default=None,
        help='override config/build-roles.json path',
    )
    sub = ap.add_subparsers(dest='cmd', required=True)

    p_show = sub.add_parser('show', help='print default roles from config')
    p_show.add_argument(
        '--block',
        action='store_true',
        help='print the multi-line role brief for agent prompts',
    )
    p_show.add_argument(
        '--element',
        choices=ELEMENTS,
        help='with --block, resolve roles for this element and append its reading lists',
    )

    p_res = sub.add_parser('resolve', help='resolve roles with optional overrides')
    p_res.add_argument('--tool', default=None)
    p_res.add_argument('--designer', default=None)
    p_res.add_argument('--builder', default=None)
    p_res.add_argument(
        '--element',
        choices=ELEMENTS,
        help='with --block, resolve roles for this element and append its reading lists',
    )
    out = p_res.add_mutually_exclusive_group()
    out.add_argument(
        '--json',
        action='store_true',
        help='print JSON instead of the one-line declaration',
    )
    out.add_argument(
        '--block',
        action='store_true',
        help='print the multi-line role brief for agent prompts',
    )

    args = ap.parse_args(argv)
    if args.element and not args.block:
        ap.error('--element needs --block')
    if args.cmd == 'show':
        roles = resolve_roles(element=args.element, config_path=args.config)
        print(format_roles_block(roles, args.element) if args.block else format_roles_line(roles))
        return 0
    if args.cmd == 'resolve':
        roles = resolve_roles(
            designer=args.designer,
            builder=args.builder,
            tool=args.tool,
            element=args.element,
            config_path=args.config,
        )
        if args.json:
            payload = asdict(roles)
            payload['same_model'] = roles.same_model
            payload['split_sessions'] = roles.split_sessions
            print(json.dumps(payload, indent=2))
        elif args.block:
            print(format_roles_block(roles, args.element))
        else:
            print(format_roles_line(roles))
        return 0
    return 2


if __name__ == '__main__':
    sys.exit(main())
