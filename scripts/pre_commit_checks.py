#!/usr/bin/env python3
"""Pre-commit guardrails for the worldbuilder tool repo.

Mechanical checks only:

- On ``task/*`` worker branches, refuse staged edits to the system tracker
  (``tasks/index.json``, ``tasks/done.json``). While ``main`` is being merged
  in, tracker content identical to the merged ``main`` commit is allowed.
- On ``task/*`` branches the unit tests are the changed-file subset
  (``ship_branch.plan_tip_tests``); ``ship_branch`` runs the full suite after
  the merge. Other branches run the full suite here.
- When staged paths are administrative-only (tracker files, ``docs/``, markdown,
  the root docs files; the same allowlist as ``ship_branch.is_docs_only_path``),
  skip provider-name audit and the unit suite, but validate that any staged
  tracker file is well-formed JSON with valid model flags. Anything else is code and keeps
  the full checks.
- Provider-name audit (#28): no new line-level hits outside allowed homes.
- Wave lock helpers for the parallel-task-wave orchestrator (one open wave).

Invoked by ``.githooks/pre-commit``. Install with
``python3 scripts/install_git_hooks.py``.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, Sequence

_TOOL_ROOT = Path(__file__).resolve().parent.parent
if str(_TOOL_ROOT) not in sys.path:
    sys.path.insert(0, str(_TOOL_ROOT))

from shared_git import git_output, git_run
import python_runtime  # noqa: E402

python_runtime.ensure_python_runtime()

TRACKER_PATHS = frozenset({'tasks/index.json', 'tasks/done.json'})
WAVE_LOCK_NAME = '.wave-lock'
DEFAULT_TRACEBACK_LINES = 40
# Tests that read the checked markdown itself; no module name maps to them.
CHECKED_MARKDOWN_TESTS = (
    'test_build_roles', 'test_doc_paths_audit', 'test_skill_stubs',
    'test_stale_terms_audit',
)


class WaveLockError(RuntimeError):
    """Raised when a wave lock cannot be acquired or is held by another orchestrator."""


def format_check_summary(
    name: str,
    *,
    ok: bool,
    failed: int = 0,
    total: int = 0,
) -> str:
    """Return a one-line status summary for a pre-commit check.

    @param name: check label (e.g. ``unit tests``, ``provider-name audit``)
    @param ok: whether the check passed
    @param failed: number of failing cases (used when ``ok`` is False and total > 0)
    @param total: total cases run (used when ``ok`` is False)
    @returns: single-line summary such as ``unit tests: FAILED 3/412``
    """
    if ok:
        return f'{name}: OK'
    if total > 0:
        return f'{name}: FAILED {failed}/{total}'
    return f'{name}: FAILED'


def format_failure_excerpt(
    test_id: str,
    traceback: str,
    *,
    max_lines: int = DEFAULT_TRACEBACK_LINES,
    label: str = 'FAIL',
) -> str:
    """Format one failing test id with a capped traceback.

    @param test_id: unittest id (``module.Class.method``)
    @param traceback: full failure/error traceback text
    @param max_lines: keep only the last N traceback lines
    @param label: ``FAIL`` or ``ERROR``
    @returns: multi-line block starting with ``FAIL <id>`` / ``ERROR <id>``
    """
    tb_lines = traceback.rstrip('\n').splitlines()
    if len(tb_lines) > max_lines:
        tb_lines = tb_lines[-max_lines:]
    body = '\n'.join(tb_lines)
    if body:
        return f'{label} {test_id}\n{body}'
    return f'{label} {test_id}'


def format_failure_report(
    failures: Sequence[tuple[str, str]],
    *,
    max_lines: int = DEFAULT_TRACEBACK_LINES,
    label: str = 'FAIL',
) -> str:
    """Format several failing test excerpts separated by blank lines.

    @param failures: sequence of ``(test_id, traceback)`` pairs
    @param max_lines: traceback line cap per failure
    @param label: ``FAIL`` or ``ERROR``
    @returns: combined report text (empty when ``failures`` is empty)
    """
    blocks = [
        format_failure_excerpt(test_id, tb, max_lines=max_lines, label=label)
        for test_id, tb in failures
    ]
    return '\n\n'.join(blocks)


def is_worker_branch(branch: str) -> bool:
    """Return True when ``branch`` is a parallel-wave worker branch.

    @param branch: current git branch name
    @returns: whether tracker edits are forbidden on this branch
    """
    return branch.startswith('task/')


def forbidden_tracker_paths(branch_names: Iterable[str], paths: Iterable[str]) -> list[str]:
    """Return staged tracker paths that a worker checkout must not commit.

    Any matching ``task/…`` name among ``branch_names`` counts (covers detached
    HEAD when a worker branch still points at the commit).

    @param branch_names: candidate branch names for this checkout
    @param paths: staged file paths relative to the repo root
    @returns: sorted list of forbidden paths present in ``paths``
    """
    if not any(is_worker_branch(name) for name in branch_names):
        return []
    hit = {p for p in paths if p in TRACKER_PATHS}
    return sorted(hit)


# Markdown that audits or tests inspect (provider-name and stale-term audits on
# rules/, skill stub check on skills): never on the fast path.
CHECKED_MARKDOWN_PREFIXES = ('rules/', '.agents/', '.claude/')


def _is_checked_markdown(path: str) -> bool:
    normalised = path.replace('\\', '/')
    return normalised.startswith(CHECKED_MARKDOWN_PREFIXES)


def is_administrative_only_paths(paths: Iterable[str]) -> bool:
    """Return True when staged paths are non-empty and all tracker or docs.

    Uses ``ship_branch.is_docs_only_path`` (``tasks/``, ``docs/``, any ``.md``,
    a few root docs files) minus markdown under ``rules/``, ``.agents/`` and
    ``.claude/``, which the provider-name audit and skill-stub tests cover. Empty staging is not administrative.

    @param paths: staged file paths relative to the repo root
    @returns: whether the commit may skip the provider audit and unit suite
    """
    import ship_branch

    staged = list(paths)
    if not staged:
        return False
    return all(
        ship_branch.is_docs_only_path(p) and not _is_checked_markdown(p)
        for p in staged
    )


def merged_main_heads(repo_root: Path) -> list[str]:
    """Return the commits being merged in that ``main`` already contains.

    @param repo_root: repository root or linked worktree root
    @returns: ``MERGE_HEAD`` commit ids reachable from ``main`` (empty when no
        merge is in progress)
    """
    try:
        path = repo_root / git_output(repo_root, 'rev-parse', '--git-path', 'MERGE_HEAD')
    except (OSError, subprocess.CalledProcessError):
        return []  # cannot tell: every tracker edit stays refused
    if not path.is_file():
        return []
    return [
        head for head in path.read_text(encoding='utf-8').split()
        if git_run(repo_root, 'merge-base', '--is-ancestor', head,
                   'refs/heads/main', check=False).returncode == 0
    ]


def drop_merged_main_paths(repo_root: Path, paths: Iterable[str]) -> list[str]:
    """Drop paths whose staged content is identical to the merged-in ``main``.

    @param repo_root: repository root or linked worktree root
    @param paths: staged tracker paths a worker checkout would otherwise refuse
    @returns: the paths that are still real edits
    """
    remaining = list(paths)
    for head in merged_main_heads(repo_root) if remaining else []:
        remaining = [
            path for path in remaining
            if git_run(repo_root, 'diff', '--cached', '--quiet', head, '--', path,
                       check=False).returncode != 0
        ]
    return remaining


def invalid_tracker_files(repo_root: Path, paths: Iterable[str]) -> list[str]:
    """Return staged tracker files with invalid JSON or builderTask flags.

    @param repo_root: repository root
    @param paths: staged file paths relative to the repo root
    @returns: sorted tracker paths that fail JSON or builderTask validation
    """
    bad: list[str] = []
    for path in sorted(set(paths) & TRACKER_PATHS):
        try:
            text = git_output(repo_root, 'show', f':{path}')
            data = json.loads(text)
            tasks = data['tasks']
            if not isinstance(tasks, list) or any(
                not isinstance(task, dict)
                or (path == 'tasks/index.json' or 'builderTask' in task)
                and type(task.get('builderTask')) is not bool
                for task in tasks
            ):
                bad.append(path)
        except (subprocess.CalledProcessError, ValueError, KeyError, TypeError):
            bad.append(path)
    return bad


def acquire_wave_lock(
    repo_root: Path,
    *,
    wave_id: str,
    holder: str,
) -> Path:
    """Create or refresh ``.wave-lock`` for this orchestrator.

    Same ``holder`` may re-acquire (crash recovery) and refreshes ``wave_id``.
    A different holder fails.

    @param repo_root: repository root
    @param wave_id: short id for this wave
    @param holder: orchestrator identity (chat id, hostname+pid, etc.)
    @returns: path to the lock file
    @raises WaveLockError: when another holder already owns the lock
    """
    path = repo_root / WAVE_LOCK_NAME
    if path.is_file():
        data = json.loads(path.read_text(encoding='utf-8'))
        if data.get('holder') != holder:
            raise WaveLockError(
                f"wave lock held by {data.get('holder')!r} "
                f"(wave_id={data.get('wave_id')!r}); refuse second orchestrator"
            )
    payload = {
        'wave_id': wave_id,
        'holder': holder,
        'acquired_at': datetime.now(timezone.utc).isoformat(),
    }
    path.write_text(json.dumps(payload, indent=2) + '\n', encoding='utf-8')
    return path


def release_wave_lock(repo_root: Path, *, holder: str) -> None:
    """Remove ``.wave-lock`` when ``holder`` owns it.

    @param repo_root: repository root
    @param holder: orchestrator identity that must match the lock
    @raises WaveLockError: when the lock is missing or held by someone else
    """
    path = repo_root / WAVE_LOCK_NAME
    if not path.is_file():
        raise WaveLockError('no .wave-lock to release')
    data = json.loads(path.read_text(encoding='utf-8'))
    if data.get('holder') != holder:
        raise WaveLockError(
            f"wave lock held by {data.get('holder')!r}; "
            f"refusing release by {holder!r}"
        )
    path.unlink()


def staged_paths(repo_root: Path, base: str = 'HEAD') -> list[str]:
    """List paths staged for commit, deletions and both sides of renames included.

    @param repo_root: repository root
    @param base: commit the index is compared with
    @returns: relative path strings
    """
    out = git_output(repo_root, 'diff', '--cached', '--name-only', '--no-renames', base)
    if not out:
        return []
    return [line for line in out.splitlines() if line]


def current_branch(repo_root: Path) -> str:
    """Return the current branch name (empty when detached).

    @param repo_root: repository root
    @returns: branch name or empty string
    """
    try:
        return git_output(repo_root, 'symbolic-ref', '--short', 'HEAD')
    except subprocess.CalledProcessError:
        return ''


def checkout_branch_names(repo_root: Path) -> list[str]:
    """Branch names that apply to this checkout for tracker ownership.

    Attached HEAD uses the current branch alone. Points-at-HEAD tips are
    included only when HEAD is detached, so a ``task/…`` worktree cannot
    bypass the tracker rule by detaching, while ``main`` (or any non-worker
    branch) is not blocked merely because fresh ``task/…`` branches share
    the same commit tip.

    @param repo_root: repository root
    @returns: unique branch names, current first when set
    """
    current = current_branch(repo_root)
    if current:
        return [current]
    names: list[str] = []
    try:
        pointed = git_output(
            repo_root,
            'branch',
            '--points-at',
            'HEAD',
            '--format=%(refname:short)',
        )
    except subprocess.CalledProcessError:
        pointed = ''
    for name in pointed.splitlines():
        if name and name not in names:
            names.append(name)
    return names


def run_provider_name_audit(repo_root: Path) -> int:
    """Fail when new provider-id wording appears outside allowed homes (#28).

    Captures the audit CLI's own chatter and prints a one-line summary instead.

    @param repo_root: repository root
    @returns: process exit code from ``scripts/check_provider_names.py``
    """
    script = repo_root / 'scripts' / 'check_provider_names.py'
    result = subprocess.run(
        [sys.executable, str(script)],
        cwd=repo_root / 'scripts',
        capture_output=True,
        text=True,
    )
    ok = result.returncode == 0
    if not ok:
        detail = (result.stderr or result.stdout or '').rstrip()
        if detail:
            print(detail, file=sys.stderr)
    print(format_check_summary('provider-name audit', ok=ok), file=sys.stderr)
    return result.returncode


def run_unit_tests(
    repo_root: Path,
    *,
    only: Sequence[str] = (),
    include_bakeoff: bool = False,
) -> int:
    """Run the repo's stdlib unit tests (quiet reporter).

    @param repo_root: repository root
    @param only: module stems; empty runs the full suite, waiting for its lock
    @param include_bakeoff: pass ``--bakeoff`` with ``only``
    @returns: process exit code from ``scripts/run_tests.py``
    """
    script = repo_root / 'scripts' / 'run_tests.py'
    flags = ['--bakeoff'] if include_bakeoff else []
    for stem in only:
        flags += ['--only', stem]
    return subprocess.call(
        [sys.executable, str(script), *(flags or ['--wait'])], cwd=repo_root)


def run_worker_tests(repo_root: Path, paths: Sequence[str]) -> int:
    """Run the tests a ``task/*`` commit needs, per ``ship_branch.plan_tip_tests``.

    While ``main`` is being merged in, the plan covers what differs from that
    ``main`` commit (the branch's own work), not everything ``main`` brought.

    @param repo_root: repository root or linked worktree root
    @param paths: staged paths
    @returns: process exit code (0 when nothing needs testing)
    """
    import ship_branch

    heads = merged_main_heads(repo_root)
    if heads:
        paths = staged_paths(repo_root, heads[0])
    plan = ship_branch.plan_tip_tests(paths, repo_root)
    modules = set(plan.modules)
    if plan.kind != 'full' and any(_is_checked_markdown(p) for p in paths):
        modules.update(CHECKED_MARKDOWN_TESTS)
    if plan.kind == 'full':
        return run_unit_tests(repo_root)
    if not modules:
        print('unit tests: skipped (nothing to test)', file=sys.stderr)
        return 0
    only = sorted(modules)
    print(
        f'pre-commit: task branch, running --only {", ".join(only)}; '
        'the full suite runs after the merge',
        file=sys.stderr,
    )
    return run_unit_tests(repo_root, only=only, include_bakeoff=plan.include_bakeoff)


def run_pre_commit(repo_root: Path, *, skip_tests: bool = False) -> int:
    """Run all pre-commit checks; print failures to stderr.

    Tracker ownership always runs. Provider-name audit and the unit suite are
    skipped when ``skip_tests`` is True, or when staged paths are administrative-only
    (:func:`is_administrative_only_paths`: tracker, docs, markdown) so archive and
    docs commits on ``main`` need no ``--skip-tests``; staged tracker files must
    still parse as JSON. Otherwise the disposable-world unit tests always run
    (no env gate): the changed-file subset on ``task/*`` branches
    (:func:`run_worker_tests`), the full suite elsewhere.

    @param repo_root: repository root
    @param skip_tests: when True, skip provider audit and unit suite (ownership only)
    @returns: 0 on success, 1 on failure
    """
    branches = checkout_branch_names(repo_root)
    paths = staged_paths(repo_root)
    forbidden = drop_merged_main_paths(
        repo_root, forbidden_tracker_paths(branches, paths))
    if forbidden:
        print(
            'pre-commit: worker branch must not edit the system tracker:\n  '
            + '\n  '.join(forbidden)
            + '\nOrchestrator archives tasks after merge (parallel-task-wave).',
            file=sys.stderr,
        )
        return 1
    bad = invalid_tracker_files(repo_root, paths)
    if bad:
        print(
            'pre-commit: staged tracker has invalid JSON or builderTask flags (every task in tasks/index.json needs an explicit true or false):\n  '
            + '\n  '.join(bad),
            file=sys.stderr,
        )
        return 1
    if skip_tests or is_administrative_only_paths(paths):
        return 0
    code = run_provider_name_audit(repo_root)
    if code != 0:
        return code
    if any(is_worker_branch(name) for name in branches):
        return run_worker_tests(repo_root, paths)
    return run_unit_tests(repo_root)


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry for the git hook and wave-lock helpers.

    @param argv: argument list (defaults to ``sys.argv[1:]``)
    @returns: process exit code
    """
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='cmd', required=True)

    check = sub.add_parser('check', help='run pre-commit checks')
    check.add_argument(
        '--skip-tests',
        action='store_true',
        help='only enforce tracker ownership (no provider audit or unit suite)',
    )
    check.add_argument(
        '--repo-root',
        type=Path,
        default=None,
        help='repository root (default: parent of scripts/)',
    )

    acq = sub.add_parser('wave-lock-acquire', help='acquire .wave-lock')
    acq.add_argument('--wave-id', required=True)
    acq.add_argument('--holder', required=True)
    acq.add_argument('--repo-root', type=Path, default=None)

    rel = sub.add_parser('wave-lock-release', help='release .wave-lock')
    rel.add_argument('--holder', required=True)
    rel.add_argument('--repo-root', type=Path, default=None)

    args = parser.parse_args(argv)
    root = args.repo_root
    if root is None:
        root = Path(__file__).resolve().parent.parent
    root = root.resolve()

    if args.cmd == 'check':
        return run_pre_commit(root, skip_tests=args.skip_tests)
    if args.cmd == 'wave-lock-acquire':
        try:
            path = acquire_wave_lock(root, wave_id=args.wave_id, holder=args.holder)
        except WaveLockError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        print(path)
        return 0
    if args.cmd == 'wave-lock-release':
        try:
            release_wave_lock(root, holder=args.holder)
        except WaveLockError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        return 0
    return 2


if __name__ == '__main__':
    sys.exit(main())
