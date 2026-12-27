#!/usr/bin/env python3
"""Merge a tested task branch into main, then clean up and push; sweep strays.

Branch-gate policy: code lands on ``task/*`` branches and always ends merged.

  python3 scripts/ship_branch.py merge <branch>
  python3 scripts/ship_branch.py sweep

``merge`` maps ``main...branch`` paths to ``run_tests --only`` modules on the
tip (skip for docs/tracker/skill-only; full suite when mapping is empty but
code changed, or when the runner / pre-commit / ship_branch / git hooks
changed). The full suite is default discovery and does not collect the
frozen ``bakeoff/`` tests. When a mapped ``--only`` stem lives only under
``bakeoff/``, tip tests pass ``--bakeoff``. After tip tests pass it takes
the full-suite flock, waiting up to a bounded timeout if busy.
Under the lock it merges ``--no-ff``, runs the full suite
on main with ``--parent-holds-lock``, then cleans up. After the lock releases,
it pushes main to its upstream (or ``origin``). A ``--no-ff`` merge that fails
part-way (a conflict, say) is aborted so main is not left half-merged. A merge
already in progress is left alone: the run is refused before any checkout, which
would silently drop it. Main test failures revert the merge
(:func:`undo_failed_merge`) and keep the branch. Use ``--no-push`` to keep the
merge local only.
Sweep uses the same ``merge_branch`` policy.

A code merge claims the site lock of every initialized world under the main
checkout's ``worlds/`` (owner ``merge-<pid>``), so it is refused, naming the lock owner,
while a rebuild lock (fresh or stale) holds one, and no rebuild can start during it. Concurrent
merges queue on the directory flocks. The claim comes
before waiting for the full-suite lock after tip tests, or before the first
checkout when the branch has no worktree. This consistent site-then-suite order
prevents concurrent merge paths from deadlocking. Docs/tracker/skill-only merges
claim nothing. A killed merge's claim
goes stale like any other, or ``site_lock.py release merge-<pid>`` clears it.

``sweep`` lists local branches not merged into main and leftover linked
worktrees. Each unmerged branch is labelled tracker/docs-only or code (with
commit count). Tracker/docs-only strays emit an owner question, or may be merged
with ``--merge-docs-only`` after authorization. Code strays are reported only;
sweep never deletes or merges code on its own.
"""
from __future__ import annotations

import argparse
import contextlib
import os
import signal
import subprocess
import sys
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from functools import partial
from shared_git import git_output, git_run
import run_tests as run_tests_mod
import script_env  # noqa: F401 — shared library import paths
import active_world
import site_lock
from owner_question import owner_question

# Shipping targets explicit repositories, including subprocesses from git hooks.
git = partial(git_run, scrub_hook_env=True)
git_out = partial(git_output, scrub_hook_env=True)

RunTestsFn = Callable[[Path], int]

# Paths that may appear on a tracker/docs-only stray. Anything outside this
# allowlist is treated as code (conservative: scripts/, providers/, tests,
# config JSON, etc. all count as code).
_ROOT_DOCS_NAMES = frozenset(
    {
        'AGENTS.md',
        'CODING_STANDARDS.md',
        'CLAUDE.md',
        '.gitignore',
    }
)

# Tip tests always fall back to a full suite when any of these change.
_FULL_SUITE_FORCE_PREFIXES = (
    '.githooks/',
)
_FULL_SUITE_FORCE_PATHS = frozenset(
    {
        'scripts/run_tests.py',
        'scripts/pre_commit_checks.py',
        'scripts/ship_branch.py',
        'scripts/install_git_hooks.py',
    }
)


def default_repo_root() -> Path:
    """Repository root assumed when the CLI omits ``--repo-root``.

    @returns: parent of ``scripts/``
    """
    return Path(__file__).resolve().parent.parent


def branch_exists(repo_root: Path, branch: str) -> bool:
    """Whether a local branch ref exists.

    @param repo_root: repository root
    @param branch: local branch name
    @returns: True when ``refs/heads/<branch>`` exists
    """
    result = git(
        repo_root,
        'show-ref',
        '--verify',
        '--quiet',
        f'refs/heads/{branch}',
        check=False,
    )
    return result.returncode == 0


def current_branch(repo_root: Path) -> str:
    """Return the current branch name (empty when detached).

    @param repo_root: repository root
    @returns: branch name or empty string
    """
    try:
        return git_out(repo_root, 'symbolic-ref', '--short', 'HEAD')
    except subprocess.CalledProcessError:
        return ''


def worktree_path_for_branch(repo_root: Path, branch: str) -> Path | None:
    """Absolute path of a worktree that currently has ``branch`` checked out.

    @param repo_root: any worktree of the same repository
    @param branch: local branch name
    @returns: worktree path, or None when no such worktree is listed
    """
    out = git_out(repo_root, 'worktree', 'list', '--porcelain')
    current_path: Path | None = None
    want = f'refs/heads/{branch}'
    for line in out.splitlines():
        if line.startswith('worktree '):
            current_path = Path(line[len('worktree '):]).resolve()
        elif line.startswith('branch ') and current_path is not None:
            if line[len('branch '):] == want:
                return current_path
    return None


def run_unit_tests(
    repo_root: Path,
    *,
    only: Sequence[str] | None = None,
    parent_holds_lock: bool = False,
    include_bakeoff: bool = False,
    lock_timeout: float = run_tests_mod.DEFAULT_LOCK_TIMEOUT,
) -> int:
    """Run ``scripts/run_tests.py`` in ``repo_root``.

    The default command is the default suite, which does not collect
    ``bakeoff/``. Pass ``include_bakeoff`` only for an explicit opt-in
    (mapped ``--only`` stems that live under that tree).

    @param repo_root: repository root whose tip is under test
    @param only: optional module stems for ``--only`` (repeatable)
    @param parent_holds_lock: pass ``--parent-holds-lock`` (merge under flock)
    @param include_bakeoff: pass ``--bakeoff`` so frozen bake-off tests load
    @param lock_timeout: maximum seconds waiting for a full-suite lock
    @returns: process exit code (0 success)
    """
    script = repo_root / 'scripts' / 'run_tests.py'
    if not script.is_file():
        print(
            f'ship_branch: missing {script} (cannot run tests)',
            file=sys.stderr,
        )
        return 1
    cmd: list[str] = [sys.executable, str(script)]
    if include_bakeoff:
        cmd.append('--bakeoff')
    if only:
        for stem in only:
            cmd.extend(['--only', stem])
    if parent_holds_lock:
        cmd.append('--parent-holds-lock')
    elif not only:
        cmd.extend(['--wait', '--timeout', str(lock_timeout)])
    return subprocess.call(cmd, cwd=repo_root)


def _norm_rel(rel_path: str) -> str:
    return rel_path.replace('\\', '/').lstrip('./')


def forces_full_suite_path(rel_path: str) -> bool:
    """Whether a changed path forces a full tip suite (runner / hooks / ship).

    @param rel_path: path relative to the repository root
    @returns: True when tip tests must not use ``--only``
    """
    # Not _norm_rel: its lstrip also eats the dot of ``.githooks/``.
    normalised = rel_path.replace('\\', '/').removeprefix('./')
    if normalised in _FULL_SUITE_FORCE_PATHS:
        return True
    return any(normalised.startswith(p) for p in _FULL_SUITE_FORCE_PREFIXES)


def is_ignored_for_test_mapping(rel_path: str) -> bool:
    """Whether a path is ignored when mapping changes to test modules.

    Docs, skills, tasks, and rules never contribute modules. Provider / world
    trees are also ignored (no invented tests).

    @param rel_path: path relative to the repository root
    @returns: True when the path must not map to a ``--only`` stem
    """
    normalised = _norm_rel(rel_path)
    if not normalised or normalised == '.':
        return True
    for prefix in (
        'docs/',
        'tasks/',
        'rules/',
        'skills/',
        '.agents/skills/',
        '.claude/skills/',
        'providers/',
        'worlds/',
    ):
        if normalised == prefix.rstrip('/') or normalised.startswith(prefix):
            return True
    if normalised.endswith('.md'):
        return True
    return False


def is_tip_test_skip_path(rel_path: str) -> bool:
    """Whether a path is docs/tracker/skill/rules-only for tip-test skip.

    @param rel_path: path relative to the repository root
    @returns: True when tip tests may be skipped for this path alone
    """
    if is_docs_only_path(rel_path):
        return True
    normalised = _norm_rel(rel_path)
    for prefix in ('skills/', '.agents/skills/', '.claude/skills/', 'rules/'):
        if normalised == prefix.rstrip('/') or normalised.startswith(prefix):
            return True
    return False


def _test_files(stem: str, repo_root: Path) -> list[Path]:
    """Find concrete test files for a stem across the supported discover roots."""
    roots = [repo_root / 'scripts', *run_tests_mod.lib_test_dirs(repo_root),
             repo_root / 'bakeoff']
    return [root / f'{stem}.py' for root in roots if (root / f'{stem}.py').is_file()]


def _library_test_module(path: str, repo_root: Path) -> str | None:
    """Map one flat library module only when its colocated test is unambiguous."""
    relative = Path(path)
    if len(relative.parts) != 3 or relative.parts[0] != 'lib' or relative.suffix != '.py':
        return None
    stem = relative.stem if relative.stem.startswith('test_') else f'test_{relative.stem}'
    target = repo_root / relative.with_name(f'{stem}.py')
    if target.is_file() and len(_test_files(stem, repo_root)) == 1:
        return stem
    return None


def map_changed_paths_to_modules(
    paths: Sequence[str],
    repo_root: Path,
) -> list[str]:
    """Map ``main...branch`` paths to ``run_tests --only`` module stems.

    Rules: ``scripts/test_foo.py`` or ``bakeoff/test_foo.py`` → ``test_foo``;
    ``scripts/foo.py``, ``bakeoff/foo.py``, or ``shims/foo.py`` → ``test_foo``
    only when a matching test exists in a supported test root. Library modules
    map to their colocated ``test_foo.py``; ambiguous/deleted tests do not map.
    Docs/skills/tasks/rules/providers/worlds are ignored.

    A stem that exists only under ``bakeoff/`` still maps here, but the
    default suite does not discover that tree. Callers pass ``--bakeoff``
    for those stems (see :func:`modules_require_bakeoff`).

    @param paths: changed paths relative to the repo root
    @param repo_root: checkout used to probe for ``scripts/test_*.py`` /
        ``bakeoff/test_*.py``
    @returns: sorted unique module stems
    """
    found: set[str] = set()

    def _has_test(stem: str) -> bool:
        return bool(_test_files(stem, repo_root))

    for raw in paths:
        normalised = _norm_rel(raw)
        if is_ignored_for_test_mapping(normalised):
            continue
        if normalised.startswith('lib/'):
            candidate = _library_test_module(normalised, repo_root)
            if candidate:
                found.add(candidate)
            continue
        if normalised.startswith('scripts/') and normalised.endswith('.py'):
            name = Path(normalised).name
            stem = Path(name).stem
            if stem.startswith('test_'):
                if _has_test(stem):  # a deleted test cannot be run
                    found.add(stem)
                continue
            candidate = f'test_{stem}'
            if _has_test(candidate):
                found.add(candidate)
            continue
        if normalised.startswith('bakeoff/') and normalised.endswith('.py'):
            name = Path(normalised).name
            stem = Path(name).stem
            if stem.startswith('test_'):
                if _has_test(stem):
                    found.add(stem)
                continue
            candidate = f'test_{stem}'
            if _has_test(candidate):
                found.add(candidate)
            continue
        if normalised.startswith('shims/') and normalised.endswith('.py'):
            stem = Path(normalised).stem
            candidate = f'test_{stem}'
            if _has_test(candidate):
                found.add(candidate)
    return sorted(found)


def modules_require_bakeoff(modules: Sequence[str], repo_root: Path) -> bool:
    """Whether ``--only`` stems need ``--bakeoff`` to load.

    A stem under ``scripts/`` or ``lib/`` loads on the default suite path.
    A stem that exists only under ``bakeoff/`` does not: that tree is opt-in.

    @param modules: ``run_tests --only`` stems
    @param repo_root: checkout used to probe for test files
    @returns: True when the runner must be passed ``--bakeoff``
    """
    scripts = repo_root / 'scripts'
    lib_root = repo_root / 'lib'
    bakeoff = repo_root / 'bakeoff'
    lib_dirs: list[Path] = []
    if lib_root.is_dir():
        lib_dirs = [
            p for p in lib_root.iterdir()
            if p.is_dir() and not p.name.startswith('.')
        ]
    for stem in modules:
        if (scripts / f'{stem}.py').is_file():
            continue
        if any((category / f'{stem}.py').is_file() for category in lib_dirs):
            continue
        if (bakeoff / f'{stem}.py').is_file():
            return True
    return False


@dataclass(frozen=True)
class TipTestPlan:
    """How tip tests should run before a merge.

    ``kind`` is ``skip`` (docs/tracker/skill-only), ``only`` (``--only``
    modules), or ``full`` (default discover suite, which skips ``bakeoff/``).
    ``include_bakeoff`` is set only for an ``only`` plan whose stems need
    the bake-off opt-in. Full-suite plans leave it false.
    """

    kind: str
    modules: tuple[str, ...]
    include_bakeoff: bool = False


def plan_tip_tests(paths: Sequence[str], repo_root: Path) -> TipTestPlan:
    """Decide tip-test policy from changed paths.

    @param paths: ``main...branch`` changed paths
    @param repo_root: checkout that holds ``scripts/test_*.py``
    @returns: tip test plan
    """
    if not paths or all(is_tip_test_skip_path(p) for p in paths):
        return TipTestPlan('skip', ())
    if any(forces_full_suite_path(p) for p in paths):
        return TipTestPlan('full', ())
    # A mapped script must not hide an unmapped or shadowed library change.
    if any(_norm_rel(p).startswith('lib/') and not is_tip_test_skip_path(p)
           and _library_test_module(_norm_rel(p), repo_root) is None for p in paths):
        return TipTestPlan('full', ())
    modules = map_changed_paths_to_modules(paths, repo_root)
    if modules:
        return TipTestPlan(
            'only',
            tuple(modules),
            include_bakeoff=modules_require_bakeoff(modules, repo_root),
        )
    return TipTestPlan('full', ())

def _checkout(repo_root: Path, ref: str) -> None:
    git(repo_root, 'checkout', ref)


def _merge_no_ff(repo_root: Path, branch: str) -> None:
    git(
        repo_root,
        'merge',
        '--no-ff',
        branch,
        '-m',
        f"Merge branch '{branch}'",
    )


def _merge_head(repo_root: Path) -> str:
    """Commit being merged in ``repo_root``, or empty when no merge is open."""
    result = git(
        repo_root, 'rev-parse', '--quiet', '--verify', 'MERGE_HEAD', check=False
    )
    return result.stdout.strip() if result.returncode == 0 else ''


def _abort_failed_merge(repo_root: Path, branch: str, main_branch: str) -> str:
    """Abort the merge a failed :func:`_merge_no_ff` left open, if any.

    Call only when no merge was open before that attempt. An open merge of some
    other commit is not this run's and is left alone.

    @param repo_root: checkout where the merge failed
    @param branch: branch that was being merged
    @param main_branch: destination branch
    @returns: sentence describing the state left behind
    """
    head = _merge_head(repo_root)
    if not head:
        return f'No merge was left open on {main_branch!r}.'
    if head != git_out(repo_root, 'rev-parse', f'refs/heads/{branch}^{{commit}}'):
        return 'The open merge is not of this branch; left as-is.'
    result = git(repo_root, 'merge', '--abort', check=False)
    if result.returncode != 0:
        err = (result.stderr or result.stdout or '').strip()
        return (
            f'git merge --abort also failed, so {main_branch!r} is still '
            f'half-merged in {repo_root}: {err}'
        )
    return f'Ran git merge --abort; {main_branch!r} has no half-finished merge.'


def _remove_worktree_if_present(repo_root: Path, branch: str) -> Path | None:
    """Remove a linked worktree that has ``branch`` checked out, if any.

    Skips when that worktree is ``repo_root`` itself (caller already moved off
    the branch).

    @param repo_root: checkout performing the merge (usually main)
    @param branch: branch whose worktree should be removed
    @returns: path that was removed, or None
    """
    path = worktree_path_for_branch(repo_root, branch)
    if path is None:
        return None
    if path.resolve() == repo_root.resolve():
        return None
    git(repo_root, 'worktree', 'remove', '--force', str(path))
    return path


def _delete_branch(repo_root: Path, branch: str) -> None:
    git(repo_root, 'branch', '-d', branch)


def undo_failed_merge(
    repo_root: Path,
    branch: str,
    main_branch: str,
    base: str,
) -> str:
    """Revert this run's merge after the tests on main failed.

    Always a new revert commit, never a reset: other sessions share this
    checkout, so their commits and staged work must survive. Git refuses the
    revert over staged work, and the report then says the merge remains.

    @param repo_root: checkout that performed the merge
    @param branch: branch that was merged
    @param main_branch: integration branch
    @param base: main's commit before this run merged
    @returns: what happened, for the failure report
    """
    subject = f"Merge branch '{branch}'"
    # Found by subject: main or the branch may have gained commits since.
    # Oldest first: this run's merge precedes any later merge of the branch.
    log = git_out(repo_root, 'log', '--reverse', '--merges', '--first-parent',
                  '--format=%H %s', f'{base}..refs/heads/{main_branch}')
    merged = next((line.split(' ', 1)[0] for line in log.splitlines()
                   if line.split(' ', 1)[1] == subject), None)
    if merged is None:
        return f'This run made no merge commit; {main_branch!r} is unchanged.'
    still = f'Merge {merged[:8]} is STILL on {main_branch!r}'
    if current_branch(repo_root) != main_branch:
        return f'{still}: the checkout left {main_branch!r} during the tests. Undo it by hand.'
    try:
        git(repo_root, 'revert', '--no-edit', '-m', '1', merged)
    except subprocess.CalledProcessError as exc:
        pending = git(repo_root, 'rev-parse', '-q', '--verify', 'REVERT_HEAD', check=False)
        if pending.stdout.strip() == merged:
            git(repo_root, 'revert', '--abort', check=False)
        err = (exc.stderr or exc.stdout or str(exc)).strip()
        return f'{still}; reverting it failed: {err}'
    revert = git_out(repo_root, 'log', '-1', '--format=%h',
                     f'--grep=This reverts commit {merged}')
    return (
        f'The merge was reverted in {revert}. Before shipping again, run in the '
        f'branch: git merge {main_branch} && git revert {revert}'
    )


def resolve_push_target(
    repo_root: Path,
    branch: str,
) -> tuple[str, str] | None:
    """Remote and remote-branch name to push ``branch`` to.

    Prefers the configured upstream (``branch@{upstream}``). Falls back to
    ``origin/<branch>`` when that remote exists, else the sole configured
    remote if there is exactly one.

    @param repo_root: repository root
    @param branch: local branch to publish
    @returns: ``(remote, remote_branch)``, or None when nowhere to push
    """
    result = git(
        repo_root,
        'rev-parse',
        '--abbrev-ref',
        f'{branch}@{{upstream}}',
        check=False,
    )
    if result.returncode == 0:
        upstream = (result.stdout or '').strip()
        if '/' in upstream:
            remote, remote_branch = upstream.split('/', 1)
            if remote and remote_branch:
                return remote, remote_branch
    remotes = [line for line in git_out(repo_root, 'remote').splitlines() if line]
    if 'origin' in remotes:
        return 'origin', branch
    if len(remotes) == 1:
        return remotes[0], branch
    return None


def push_branch(repo_root: Path, branch: str) -> int:
    """Push ``branch`` to its resolved remote target.

    @param repo_root: repository root (should already be on ``branch``)
    @param branch: local branch to publish
    @returns: 0 on success, 1 when no target or ``git push`` fails
    """
    target = resolve_push_target(repo_root, branch)
    if target is None:
        print(
            f'ship_branch: merge succeeded locally but cannot push: '
            f'no upstream for {branch!r} and no origin remote',
            file=sys.stderr,
        )
        return 1
    remote, remote_branch = target
    print(f'ship_branch: pushing {branch!r} to {remote}/{remote_branch}…')
    try:
        git(repo_root, 'push', remote, f'{branch}:{remote_branch}')
    except subprocess.CalledProcessError as exc:
        err = (exc.stderr or exc.stdout or str(exc)).strip()
        print(
            f'ship_branch: push of {branch!r} to {remote}/{remote_branch} '
            f'failed: {err}',
            file=sys.stderr,
        )
        return 1
    print(f'ship_branch: pushed {branch!r} to {remote}/{remote_branch}')
    return 0


def _run_tip_tests(
    tip_checkout: Path,
    branch: str,
    main_branch: str,
    *,
    run_tests: RunTestsFn | None,
    lock_timeout: float = run_tests_mod.DEFAULT_LOCK_TIMEOUT,
) -> int:
    """Run tip tests according to the path→module plan (or an injected runner).

    @param tip_checkout: worktree or primary checkout with ``branch`` checked out
    @param branch: branch under test
    @param main_branch: integration branch (for ``main...branch`` diff)
    @param run_tests: optional injected runner (bypasses mapping; both tip+main)
    @param lock_timeout: maximum wait for a full tip suite
    @returns: tip test exit code
    """
    if run_tests is not None:
        return run_tests(tip_checkout)
    paths = changed_files_vs_main(tip_checkout, branch, main_branch)
    plan = plan_tip_tests(paths, tip_checkout)
    if plan.kind == 'skip':
        print(
            f'ship_branch: skipping tip tests on {branch!r} '
            '(docs/tracker/skill-only changes)'
        )
        return 0
    if plan.kind == 'only':
        joined = ', '.join(plan.modules)
        bakeoff_flag = ' --bakeoff' if plan.include_bakeoff else ''
        print(
            f'ship_branch: tip tests on {branch!r} with --only {joined}'
            f'{bakeoff_flag}'
        )
        return run_unit_tests(
            tip_checkout,
            only=plan.modules,
            include_bakeoff=plan.include_bakeoff,
        )
    print(f'ship_branch: tip tests on {branch!r} (full suite)')
    return run_unit_tests(tip_checkout, lock_timeout=lock_timeout)


class SiteBusy(Exception):
    """A world's site lock is held, so code must not change."""


def world_lock_paths(repo_root: Path) -> list[Path]:
    """Site lock file of every world that runs tool code from this repository.

    @param repo_root: main checkout or any linked worktree of it
    @returns: lock paths under the main checkout's ``worlds/``; empty without worlds
    """
    worlds = active_world.worlds_root(repo_root)
    if not worlds.is_dir():
        return []
    return [world / 'site' / 'LOCK.json' for world in sorted(worlds.iterdir())
            if world.is_dir() and not world.name.startswith('.') and (world / 'site').is_dir()]


@contextlib.contextmanager
def _site_locks(paths: Sequence[Path], task: str) -> Iterator[tuple[Callable[[], None], Callable[[], None]]]:
    """Yield ``(hold, release)`` for one merge's claim on ``paths``.

    ``hold`` claims each lock, or refreshes one already claimed, and raises
    :class:`SiteBusy` naming the holder. ``release`` may be called early and
    runs again on exit, including Ctrl-C and SIGTERM.

    @param paths: lock files to claim; empty makes both calls do nothing
    @param task: lock task text
    """
    owner = f'merge-{os.getpid()}'
    held: list[Path] = []
    guards = contextlib.ExitStack()
    guarded = False

    def hold() -> None:
        nonlocal guards, guarded
        try:
            if not guarded:
                for path in sorted(paths):
                    guards.enter_context(site_lock.serialized(path))
                guarded = True
            # Validate the complete set before writing the first claim. Stale
            # rebuild evidence belongs to site_recover and must survive.
            for path in paths:
                lk = site_lock.read(path)
                if lk and lk['owner'] != owner:
                    state = 'fresh' if site_lock.fresh(lk) else 'stale'
                    raise SystemExit(
                        f'Held by {lk["owner"]} since {lk["claimed_at"]} '
                        f'for: {lk["task"]} ({state})'
                    )
            for path in paths:
                site_lock._hold_locked(owner, task, path, takeover_stale=False)
                if path not in held:
                    held.append(path)
        except (OSError, SystemExit) as exc:
            release()
            raise SiteBusy(f'{path}: {exc}') from exc

    def release() -> None:
        nonlocal guards, guarded
        while held:
            # A lock another owner has since taken over is theirs to release.
            with contextlib.suppress(SystemExit):
                site_lock._release_locked(owner, held.pop())
        guards.close()
        guards = contextlib.ExitStack()
        guarded = False

    def terminate(signum: int, _frame: object) -> None:
        raise SystemExit(128 + signum)

    previous = signal.signal(signal.SIGTERM, terminate) if paths else None
    try:
        yield hold, release
    finally:
        try:
            release()
        finally:
            if previous is not None:
                signal.signal(signal.SIGTERM, previous)


def merge_branch(
    repo_root: Path,
    branch: str,
    *,
    main_branch: str = 'main',
    run_tests: RunTestsFn | None = None,
    push: bool = True,
    lock_timeout: float = run_tests_mod.DEFAULT_LOCK_TIMEOUT,
) -> int:
    """Test ``branch``, merge into main under the full-suite lock, re-test, push.

    A code merge also holds every world's site lock (module docstring) and is
    refused while a rebuild holds one. Tip tests prefer ``run_tests --only`` from the path map; see module
    docstring. After tip green, waits for the full-suite flock up to the
    configured timeout. Under the lock: ``--no-ff`` merge (aborted if it
    fails part-way), full suite on main with parent-holds-lock, cleanup. After
    the lock releases, pushes ``main_branch`` unless ``push`` is False. Main
    failures revert the merge.

    @param repo_root: primary checkout (must be able to check out ``main_branch``)
    @param branch: local branch to merge
    @param main_branch: destination branch (default ``main``)
    @param run_tests: optional test runner for tip and main (tests); default
        uses path mapping + ``scripts/run_tests.py``
    @param push: when True (default), push ``main_branch`` after a green merge
    @param lock_timeout: maximum seconds waiting per full-suite acquisition
    @returns: 0 on success, 1 on failure, 2 when the full-suite wait times out
        or a site lock is held
    """
    root = repo_root.resolve()

    if branch == main_branch:
        print(
            f'ship_branch: refusing to merge {branch!r} into itself',
            file=sys.stderr,
        )
        return 1
    if not branch_exists(root, branch):
        print(
            f'ship_branch: branch {branch!r} does not exist',
            file=sys.stderr,
        )
        return 1
    if not branch_exists(root, main_branch):
        print(
            f'ship_branch: destination branch {main_branch!r} does not exist',
            file=sys.stderr,
        )
        return 1
    # A checkout drops a resolved, uncommitted merge without complaint.
    if _merge_head(root):
        print(
            f'ship_branch: a merge is already in progress in {root}; left '
            f'as-is. Merge of {branch!r} refused.',
            file=sys.stderr,
        )
        return 1

    changed = changed_files_vs_main(root, branch, main_branch)
    locks = ([] if plan_tip_tests(changed, root).kind == 'skip'
             else world_lock_paths(root))
    with _site_locks(locks, f'code merge of {branch}') as (hold, release):
        return _test_and_merge(
            root, branch, main_branch, run_tests=run_tests, push=push,
            lock_timeout=lock_timeout, hold=hold, release=release,
        )


def _refuse_busy_site(branch: str, exc: SiteBusy) -> int:
    """Report a merge stopped by a held site lock.

    @param branch: branch left unmerged
    @param exc: the refusal, naming the lock and its holder
    @returns: the lock-busy exit status
    """
    print(
        f'ship_branch: merge of {branch!r} refused; code cannot change while the '
        f'site lock is held. {exc}. Retry after it is released.',
        file=sys.stderr,
    )
    return run_tests_mod.EXIT_LOCKED


def _test_and_merge(
    root: Path,
    branch: str,
    main_branch: str,
    *,
    run_tests: RunTestsFn | None,
    push: bool,
    lock_timeout: float,
    hold: Callable[[], None],
    release: Callable[[], None],
) -> int:
    """The body of :func:`merge_branch`, after its refusals.

    @param hold: claim or refresh the site locks
    @param release: drop them once main has settled
    @returns: the :func:`merge_branch` status
    """
    tip_checkout = worktree_path_for_branch(root, branch)
    switched_to_tip = False
    if tip_checkout is None:
        tip_checkout = root
        # Checking the branch out here already changes the code a rebuild runs.
        try:
            hold()
        except SiteBusy as exc:
            return _refuse_busy_site(branch, exc)
        print(f'ship_branch: checking out {branch!r} to run tip tests…')
        try:
            _checkout(root, branch)
            switched_to_tip = True
        except subprocess.CalledProcessError as exc:
            err = (exc.stderr or exc.stdout or str(exc)).strip()
            print(
                f'ship_branch: could not check out {branch!r}: {err}',
                file=sys.stderr,
            )
            return 1
    else:
        print(
            f'ship_branch: running tip tests in worktree {tip_checkout} '
            f'({branch!r})…'
        )

    tip_code = _run_tip_tests(
        tip_checkout, branch, main_branch, run_tests=run_tests,
        lock_timeout=lock_timeout,
    )
    if tip_code != 0:
        print(
            f'ship_branch: tests failed on branch tip ({branch!r}); '
            'merge aborted',
            file=sys.stderr,
        )
        if switched_to_tip:
            try:
                _checkout(root, main_branch)
            except subprocess.CalledProcessError:
                pass
        return tip_code

    removed: Path | None = None
    try:
        # Every code-merge path takes site locks before the full-suite lock.
        # The no-worktree path already holds them across its tip checkout;
        # linked-worktree merges first claim them here after tip tests.
        hold()
        with run_tests_mod.full_suite_lock(root, wait=True, timeout=lock_timeout, purpose='merge'):
            base = git_out(root, 'rev-parse', f'refs/heads/{main_branch}')
            print(
                f'ship_branch: merging {branch!r} into {main_branch!r} '
                '(--no-ff)…'
            )
            # Only a merge this run starts may be aborted.
            may_abort = False
            try:
                if current_branch(root) != main_branch:
                    _checkout(root, main_branch)
                earlier_merge = bool(_merge_head(root))
                may_abort = not earlier_merge
                _merge_no_ff(root, branch)
            except subprocess.CalledProcessError as exc:
                err = (exc.stderr or exc.stdout or str(exc)).strip()
                if may_abort:
                    state = _abort_failed_merge(root, branch, main_branch)
                elif _merge_head(root):
                    state = (
                        f'A merge was already in progress in {root}; '
                        'left as-is.'
                    )
                else:
                    state = 'No merge was started.'
                print(
                    f'ship_branch: merge failed: {err}\nship_branch: {state}',
                    file=sys.stderr,
                )
                return 1

            print(
                f'ship_branch: running tests on {main_branch!r} after merge…'
            )
            if run_tests is not None:
                main_code = run_tests(root)
            else:
                main_code = run_unit_tests(root, parent_holds_lock=True)
            if main_code != 0:
                outcome = undo_failed_merge(root, branch, main_branch, base)
                print(
                    f'ship_branch: tests failed on {main_branch!r} after merge. '
                    f'{outcome} Branch and worktree were kept.',
                    file=sys.stderr,
                )
                return main_code

            try:
                removed = _remove_worktree_if_present(root, branch)
                _delete_branch(root, branch)
            except subprocess.CalledProcessError as exc:
                err = (exc.stderr or exc.stdout or str(exc)).strip()
                print(
                    'ship_branch: merge and tests succeeded, but cleanup '
                    f'failed: {err}',
                    file=sys.stderr,
                )
                return 1
            release()
    except SiteBusy as exc:
        if switched_to_tip:
            try:
                _checkout(root, main_branch)
            except subprocess.CalledProcessError:
                pass
        return _refuse_busy_site(branch, exc)
    except run_tests_mod.FullSuiteLocked as exc:
        print(
            f'ship_branch: full-suite lock wait failed; merge of {branch!r} refused. '
            f'{exc}.',
            file=sys.stderr,
        )
        if switched_to_tip:
            try:
                _checkout(root, main_branch)
            except subprocess.CalledProcessError:
                pass
        return run_tests_mod.EXIT_LOCKED

    if push:
        push_code = push_branch(root, main_branch)
        if push_code != 0:
            return push_code

    extra = f'; removed worktree {removed}' if removed is not None else ''
    pushed = f' and pushed {main_branch!r}' if push else ''
    print(
        f"ship_branch: merged {branch!r} into {main_branch!r} "
        f'and deleted the local branch{extra}{pushed}'
    )
    return 0

def is_docs_only_path(rel_path: str) -> bool:
    """Whether a changed path is allowed on a tracker/docs-only branch.

    Allowlist (documented here; keep conservative):

    - anything under ``tasks/`` or ``docs/``
    - root files ``AGENTS.md``, ``CODING_STANDARDS.md``, ``CLAUDE.md``,
      ``.gitignore``
    - any path ending in ``.md``

    Everything else (``scripts/``, ``providers/``, non-markdown sources, …)
    is treated as code.

    @param rel_path: path relative to the repository root (forward or backslash)
    @returns: True when the path is tracker/docs-only
    """
    normalised = rel_path.replace('\\', '/').lstrip('./')
    if not normalised or normalised == '.':
        return False
    if normalised in _ROOT_DOCS_NAMES:
        return True
    if normalised == 'tasks' or normalised.startswith('tasks/'):
        return True
    if normalised == 'docs' or normalised.startswith('docs/'):
        return True
    if normalised.endswith('.md'):
        return True
    return False


def classify_changed_paths(paths: Sequence[str]) -> str:
    """Label a file set as ``tracker/docs-only`` or ``code``.

    Empty change sets are ``tracker/docs-only`` (nothing to treat as code).

    @param paths: paths changed on the branch vs main
    @returns: ``tracker/docs-only`` or ``code``
    """
    if not paths:
        return 'tracker/docs-only'
    if all(is_docs_only_path(p) for p in paths):
        return 'tracker/docs-only'
    return 'code'


def list_unmerged_branches(repo_root: Path, main_branch: str = 'main') -> list[str]:
    """Local branch names not merged into ``main_branch``.

    @param repo_root: repository root
    @param main_branch: integration branch
    @returns: branch names (short), excluding ``main_branch``
    """
    out = git_out(repo_root, 'branch', '--no-merged', main_branch)
    names: list[str] = []
    for line in out.splitlines():
        # Current branch is marked '*'; a branch checked out in another
        # worktree is marked '+'.
        name = line.strip().lstrip('*+').strip()
        if not name or name == main_branch:
            continue
        names.append(name)
    return names


def commits_ahead(repo_root: Path, branch: str, main_branch: str = 'main') -> int:
    """How many commits ``branch`` has that ``main_branch`` lacks.

    @param repo_root: repository root
    @param branch: candidate branch
    @param main_branch: integration branch
    @returns: commit count in ``main_branch..branch``
    """
    out = git_out(repo_root, 'rev-list', '--count', f'{main_branch}..{branch}')
    return int(out) if out else 0


def changed_files_vs_main(
    repo_root: Path,
    branch: str,
    main_branch: str = 'main',
) -> list[str]:
    """Files changed on ``branch`` relative to the merge-base with main.

    @param repo_root: repository root
    @param branch: candidate branch
    @param main_branch: integration branch
    @returns: path strings (as reported by git)
    """
    out = git_out(
        repo_root,
        'diff',
        '--name-only',
        f'{main_branch}...{branch}',
    )
    return [line for line in out.splitlines() if line.strip()]


@dataclass(frozen=True)
class StrayBranch:
    """An unmerged local branch and its sweep classification."""

    name: str
    commits: int
    kind: str
    files: tuple[str, ...]


@dataclass(frozen=True)
class LinkedWorktree:
    """A linked worktree that is not the primary checkout."""

    path: Path
    branch: str | None
    head: str | None


def list_leftover_worktrees(repo_root: Path) -> list[LinkedWorktree]:
    """Linked worktrees other than the primary checkout.

    The primary worktree is the first entry from ``git worktree list``. Any
    other path (and any path that is not ``repo_root`` itself when it is the
    primary) is reported as leftover.

    @param repo_root: any worktree of the repository (used only for git cwd)
    @returns: leftover linked worktrees
    """
    out = git_out(repo_root, 'worktree', 'list', '--porcelain')
    entries: list[LinkedWorktree] = []
    current_path: Path | None = None
    current_head: str | None = None
    current_branch: str | None = None

    def _flush() -> None:
        nonlocal current_path, current_head, current_branch
        if current_path is not None:
            entries.append(
                LinkedWorktree(
                    path=current_path,
                    branch=current_branch,
                    head=current_head,
                )
            )
        current_path = None
        current_head = None
        current_branch = None

    for line in out.splitlines():
        if line.startswith('worktree '):
            _flush()
            current_path = Path(line[len('worktree '):]).resolve()
        elif line.startswith('HEAD '):
            current_head = line[len('HEAD '):].strip() or None
        elif line.startswith('branch '):
            ref = line[len('branch '):].strip()
            prefix = 'refs/heads/'
            current_branch = ref[len(prefix):] if ref.startswith(prefix) else ref
        elif line.startswith('detached'):
            current_branch = None
    _flush()

    if not entries:
        return []
    primary = entries[0].path.resolve()
    leftovers: list[LinkedWorktree] = []
    for entry in entries[1:]:
        leftovers.append(entry)
    # If the caller is not standing in the primary, still treat only
    # non-primary paths as leftovers (already entries[1:]).
    _ = primary  # documented: first list entry is primary
    return leftovers


def collect_stray_branches(
    repo_root: Path,
    main_branch: str = 'main',
) -> list[StrayBranch]:
    """Classify every local branch not merged into ``main_branch``.

    @param repo_root: repository root
    @param main_branch: integration branch
    @returns: stray branches with commit counts and kinds
    """
    strays: list[StrayBranch] = []
    for name in list_unmerged_branches(repo_root, main_branch):
        files = tuple(changed_files_vs_main(repo_root, name, main_branch))
        strays.append(
            StrayBranch(
                name=name,
                commits=commits_ahead(repo_root, name, main_branch),
                kind=classify_changed_paths(files),
                files=files,
            )
        )
    return strays


def sweep(
    repo_root: Path,
    *,
    main_branch: str = 'main',
    merge_docs_only: bool = False,
    run_tests: RunTestsFn | None = None,
    push: bool = True,
) -> int:
    """Report unmerged branches and leftover worktrees; optionally merge docs.

    Code strays are never merged or deleted. Tracker/docs-only strays are
    merged only when ``merge_docs_only`` is set. Otherwise a named question
    supplies a continuation command without reading stdin. Merges use the
    same ``push`` policy as ``merge_branch``.

    @param repo_root: primary checkout used for merge targets
    @param main_branch: integration branch (default ``main``)
    @param merge_docs_only: merge all tracker/docs-only strays without prompting
    @param run_tests: optional test runner passed through to ``merge_branch``
    @param push: when True (default), push ``main_branch`` after each green merge
    @returns: 0 when reporting (and any requested merges) succeed; 1 on failure
    """
    root = repo_root.resolve()
    if not branch_exists(root, main_branch):
        print(
            f'ship_branch: destination branch {main_branch!r} does not exist',
            file=sys.stderr,
        )
        return 1

    strays = collect_stray_branches(root, main_branch)
    leftovers = list_leftover_worktrees(root)

    print(f'ship_branch sweep: unmerged into {main_branch!r}')
    if not strays:
        print('  (none)')
    else:
        for stray in strays:
            noun = 'commit' if stray.commits == 1 else 'commits'
            print(
                f'  {stray.name}: {stray.kind}, {stray.commits} {noun}'
            )

    print('ship_branch sweep: leftover worktrees')
    if not leftovers:
        print('  (none)')
    else:
        for wt in leftovers:
            branch_bit = wt.branch if wt.branch else 'detached'
            print(f'  {wt.path} ({branch_bit})')

    docs_strays = [s for s in strays if s.kind == 'tracker/docs-only']
    code_strays = [s for s in strays if s.kind == 'code']

    if code_strays:
        print(
            'ship_branch sweep: code strays need an owner decision '
            '(review-and-merge or delete); not merged automatically:'
        )
        for stray in code_strays:
            print(f'  - {stray.name}')
        print(owner_question(
            'unmerged-code-branches', 'Which code branches should be reviewed for merge?',
            changes='Review the named branches before any merge: ' + ', '.join(s.name for s in code_strays),
            command='Invoke the ship-branch skill for each selected branch; preserve the others.',
            choices=('review selected branches', 'leave branches for their owners')))

    if not docs_strays:
        return 0

    if not merge_docs_only:
        import shlex
        print(owner_question(
            'merge-docs-only-branches', 'Merge all listed tracker/docs-only branches?',
            changes=f'Merge into {main_branch}: ' + ', '.join(s.name for s in docs_strays),
            command=shlex.join(['python3', 'scripts/ship_branch.py', 'sweep',
                                '--repo-root', str(root), '--main-branch', main_branch,
                                '--merge-docs-only', '--no-push'])))
        return 0

    for stray in docs_strays:
        print(f'ship_branch sweep: merging tracker/docs-only {stray.name!r}…')
        code = merge_branch(
            root,
            stray.name,
            main_branch=main_branch,
            run_tests=run_tests,
            push=push,
        )
        if code != 0:
            return code
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry for shipping a branch or sweeping strays.

    @param argv: argument list (defaults to ``sys.argv[1:]``)
    @returns: process exit code
    """
    parser = argparse.ArgumentParser(
        description=(
            'Merge a tested task branch into main, then clean up and push; '
            'or sweep unmerged branches and leftover worktrees.'
        ),
    )
    sub = parser.add_subparsers(dest='cmd', required=True)

    merge_p = sub.add_parser(
        'merge',
        help=(
            'test branch tip, merge --no-ff into main, re-test, '
            'clean up, push'
        ),
    )
    merge_p.add_argument('branch', help='local branch to merge')
    merge_p.add_argument('--timeout', type=run_tests_mod.positive_timeout,
                         default=run_tests_mod.DEFAULT_LOCK_TIMEOUT, metavar='SECS',
                         help='maximum wait per full-suite lock acquisition (default: 1800)')
    merge_p.add_argument(
        '--repo-root',
        type=Path,
        default=None,
        help='repository root (default: parent of scripts/)',
    )
    merge_p.add_argument(
        '--main-branch',
        default='main',
        help='destination branch (default: main)',
    )
    merge_p.add_argument(
        '--no-push',
        action='store_true',
        help='keep the merge local only (skip pushing main)',
    )

    sweep_p = sub.add_parser(
        'sweep',
        help=(
            'list unmerged branches and leftover worktrees; '
            'optionally merge tracker/docs-only strays'
        ),
    )
    sweep_p.add_argument(
        '--repo-root',
        type=Path,
        default=None,
        help='repository root (default: parent of scripts/)',
    )
    sweep_p.add_argument(
        '--main-branch',
        default='main',
        help='integration branch (default: main)',
    )
    sweep_p.add_argument(
        '--merge-docs-only',
        action='store_true',
        help=(
            'non-interactively merge all tracker/docs-only unmerged branches '
            'into the integration branch (never merges code strays). '
            'Without this flag, report a named question for the owner or orchestrator'
        ),
    )
    sweep_p.add_argument(
        '--no-push',
        action='store_true',
        help=(
            'when merging docs-only strays, keep those merges local '
            '(skip pushing main)'
        ),
    )

    args = parser.parse_args(argv)
    root = (
        args.repo_root if args.repo_root is not None else default_repo_root()
    ).resolve()
    if args.cmd == 'merge':
        return merge_branch(
            root,
            args.branch,
            main_branch=args.main_branch,
            push=not args.no_push,
            lock_timeout=args.timeout,
        )
    if args.cmd == 'sweep':
        return sweep(
            root,
            main_branch=args.main_branch,
            merge_docs_only=args.merge_docs_only,
            push=not args.no_push,
        )
    return 2


if __name__ == '__main__':
    sys.exit(main())
