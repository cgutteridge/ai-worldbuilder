"""Tests for ship_branch.merge and sweep using throwaway git repositories.

Pure helpers (``git_env``, ``classify_changed_paths``, tip-plan path policy)
live in TestCase classes that create neither a Git repository nor commits.
Merge, sweep, worktree, and lock behaviour keep real temporary repositories.
"""

from __future__ import annotations

import io
import json
import os
import subprocess
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from shared_git import git_env
import ship_branch as sb


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ['git', *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
        env=git_env(),
    )
    return result.stdout.strip()


def _init_repo(root: Path) -> None:
    _git(root, 'init', '-b', 'main')
    _git(root, 'config', 'user.email', 'ship-branch-test@example.com')
    _git(root, 'config', 'user.name', 'Ship Branch Test')
    _git(root, 'config', 'commit.gpgsign', 'false')
    (root / 'README').write_text('main\n', encoding='utf-8')
    _git(root, 'add', 'README')
    _git(root, 'commit', '-m', 'initial')


def _add_branch_commit(root: Path, branch: str, filename: str, body: str) -> None:
    _git(root, 'checkout', '-b', branch)
    path = root / filename
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding='utf-8')
    _git(root, 'add', filename)
    _git(root, 'commit', '-m', f'work on {branch}')
    _git(root, 'checkout', 'main')


class ShipBranchGitEnvTest(unittest.TestCase):
    """Pure ``git_env`` behaviour — no repository fixture."""

    def test_git_env_clears_hook_overrides(self) -> None:
        """Inherited GIT_DIR must not pin throwaway-repo commands to the host."""
        poisoned = dict(os.environ)
        poisoned['GIT_DIR'] = '/nonexistent/git-dir'
        poisoned['GIT_WORK_TREE'] = '/nonexistent/work-tree'
        cleaned = git_env(poisoned)
        self.assertNotIn('GIT_DIR', cleaned)
        self.assertNotIn('GIT_WORK_TREE', cleaned)


class ClassifyChangedPathsTest(unittest.TestCase):
    """Pure path classification — no repository fixture."""

    def test_classify_docs_only_allowlist(self) -> None:
        self.assertEqual(
            sb.classify_changed_paths(['tasks/index.json', 'docs/plans/x.md']),
            'tracker/docs-only',
        )
        self.assertEqual(
            sb.classify_changed_paths(['AGENTS.md', 'CODING_STANDARDS.md']),
            'tracker/docs-only',
        )
        self.assertEqual(
            sb.classify_changed_paths(['rules/process.md']),
            'tracker/docs-only',
        )
        self.assertEqual(
            sb.classify_changed_paths(['scripts/ship_branch.py']),
            'code',
        )
        self.assertEqual(
            sb.classify_changed_paths(['tasks/index.json', 'scripts/foo.py']),
            'code',
        )


class TipTestPlanPathPolicyTest(unittest.TestCase):
    """Tip-plan kinds decided from path rules alone — no tree fixture."""

    def test_plan_skip_docs_tracker_skill_only(self) -> None:
        # repo_root unused when every path is tip-test-skip.
        plan = sb.plan_tip_tests(
            [
                'docs/a.md',
                'tasks/index.json',
                '.agents/skills/x/SKILL.md',
                '.claude/skills/x/SKILL.md',
                'rules/process.md',
            ],
            Path('/nonexistent-repo-root'),
        )
        self.assertEqual(plan.kind, 'skip')
        self.assertEqual(plan.modules, ())

    def test_plan_full_when_runner_or_hooks_touched(self) -> None:
        for path in (
            'scripts/run_tests.py',
            'scripts/pre_commit_checks.py',
            'scripts/ship_branch.py',
            'scripts/install_git_hooks.py',
            '.githooks/pre-commit',
        ):
            plan = sb.plan_tip_tests([path], Path('/nonexistent-repo-root'))
            self.assertEqual(plan.kind, 'full', path)


class ShipBranchMergeTest(unittest.TestCase):
    """Merge / worktree / lock integration against a real temporary repository."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / 'repo'
        self.root.mkdir()
        _init_repo(self.root)
        self.branch = 'task/61-example'
        _add_branch_commit(self.root, self.branch, 'feature.txt', 'ok\n')

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _head_subject(self) -> str:
        return _git(self.root, 'log', '-1', '--pretty=%s')

    def _branches(self) -> set[str]:
        out = _git(self.root, 'branch', '--format=%(refname:short)')
        return {line for line in out.splitlines() if line}

    def test_green_merge_deletes_branch_and_worktree(self) -> None:
        wt = Path(self._tmp.name) / 'wt-feature'
        _git(self.root, 'worktree', 'add', str(wt), self.branch)
        self.assertTrue(wt.is_dir())
        self.assertIsNotNone(sb.worktree_path_for_branch(self.root, self.branch))

        calls: list[str] = []

        def runner(repo: Path) -> int:
            calls.append(sb.current_branch(repo))
            return 0

        code = sb.merge_branch(
            self.root, self.branch, run_tests=runner, push=False
        )
        self.assertEqual(code, 0)
        self.assertEqual(calls, [self.branch, 'main'])
        self.assertEqual(sb.current_branch(self.root), 'main')
        self.assertIn(self.branch, self._head_subject())
        self.assertNotIn(self.branch, self._branches())
        self.assertFalse(wt.exists())
        # merge commit, not a fast-forward tip
        parents = _git(self.root, 'rev-list', '--parents', '-n', '1', 'HEAD').split()
        self.assertGreaterEqual(len(parents), 3)

    def test_failing_tip_aborts_without_merge(self) -> None:
        main_before = _git(self.root, 'rev-parse', 'HEAD')
        calls: list[str] = []

        def runner(repo: Path) -> int:
            calls.append(sb.current_branch(repo))
            return 1

        code = sb.merge_branch(
            self.root, self.branch, run_tests=runner, push=False
        )
        self.assertEqual(code, 1)
        self.assertEqual(calls, [self.branch])
        self.assertEqual(_git(self.root, 'rev-parse', 'HEAD'), main_before)
        self.assertIn(self.branch, self._branches())
        self.assertEqual(sb.current_branch(self.root), 'main')

    def _conflict_on_main(self) -> None:
        """Commit on main a different ``feature.txt`` from the task branch's."""
        (self.root / 'feature.txt').write_text('main side\n', encoding='utf-8')
        _git(self.root, 'add', 'feature.txt')
        _git(self.root, 'commit', '-m', 'conflicting work on main')

    def _merge_capturing_stderr(
        self, run_tests: sb.RunTestsFn = lambda _r: 0
    ) -> tuple[int, str]:
        err = io.StringIO()
        with redirect_stderr(err):
            code = sb.merge_branch(
                self.root, self.branch, run_tests=run_tests, push=False
            )
        return code, err.getvalue()

    def test_conflicted_merge_is_aborted_and_main_left_clean(self) -> None:
        self._conflict_on_main()
        main_before = _git(self.root, 'rev-parse', 'main')

        code, err = self._merge_capturing_stderr()

        self.assertEqual(code, 1)
        self.assertIn('Ran git merge --abort', err)
        self.assertEqual(sb.current_branch(self.root), 'main')
        self.assertEqual(_git(self.root, 'rev-parse', 'HEAD'), main_before)
        self.assertEqual(sb._merge_head(self.root), '')
        self.assertEqual(
            _git(self.root, 'status', '--porcelain', '--untracked-files=no'), ''
        )
        self.assertEqual(
            (self.root / 'feature.txt').read_text(encoding='utf-8'),
            'main side\n',
        )
        self.assertIn(self.branch, self._branches())

    def _leave_resolved_merge(self) -> str:
        """Merge the task branch by hand, resolve it and do not commit."""
        with self.assertRaises(subprocess.CalledProcessError):
            _git(self.root, 'merge', '--no-ff', self.branch)
        (self.root / 'feature.txt').write_text('resolved\n', encoding='utf-8')
        _git(self.root, 'add', 'feature.txt')
        return sb._merge_head(self.root)

    def _assert_resolved_merge_kept(self, merge_head: str) -> None:
        self.assertEqual(sb.current_branch(self.root), 'main')
        self.assertEqual(sb._merge_head(self.root), merge_head)
        self.assertEqual(
            (self.root / 'feature.txt').read_text(encoding='utf-8'),
            'resolved\n',
        )

    def test_open_merge_refuses_before_tip_checkout(self) -> None:
        self._conflict_on_main()
        merge_head = self._leave_resolved_merge()

        code, err = self._merge_capturing_stderr()

        self.assertEqual(code, 1)
        self.assertIn('already in progress', err)
        self._assert_resolved_merge_kept(merge_head)

    def test_merge_opened_during_tip_tests_is_never_aborted(self) -> None:
        self._conflict_on_main()
        _git(self.root, 'worktree', 'add',
             str(Path(self._tmp.name) / 'wt-feature'), self.branch)
        # Someone else's merge of the same branch, started while tests run.
        opened: list[str] = []

        def runner(_repo: Path) -> int:
            opened.append(self._leave_resolved_merge())
            return 0

        code, err = self._merge_capturing_stderr(runner)

        self.assertEqual(code, 1)
        self.assertIn('already in progress', err)
        self._assert_resolved_merge_kept(opened[0])

    def test_failing_main_after_merge_reverts_it_and_keeps_branch(self) -> None:
        wt = Path(self._tmp.name) / 'wt-feature'
        _git(self.root, 'worktree', 'add', str(wt), self.branch)
        main_before = _git(self.root, 'rev-parse', 'main')
        calls: list[str] = []

        def runner(repo: Path) -> int:
            branch = sb.current_branch(repo)
            calls.append(branch)
            # Tip green; post-merge main red.
            return 0 if branch == self.branch else 1

        code = sb.merge_branch(
            self.root, self.branch, run_tests=runner, push=False
        )
        self.assertEqual(code, 1)
        self.assertEqual(calls, [self.branch, 'main'])
        self.assertEqual(sb.current_branch(self.root), 'main')
        self.assertEqual(_git(self.root, 'diff', main_before, 'main'), '')
        self.assertTrue(self._head_subject().startswith('Revert'))
        # No cleanup.
        self.assertIn(self.branch, self._branches())
        self.assertTrue(wt.exists())
        self.assertIsNotNone(sb.worktree_path_for_branch(self.root, self.branch))

    def test_failing_main_that_moved_is_reverted_keeping_later_commits(self) -> None:
        def runner(repo: Path) -> int:
            if sb.current_branch(repo) == self.branch:
                return 0
            (repo / 'later.txt').write_text('later\n', encoding='utf-8')
            _git(repo, 'add', 'later.txt')
            _git(repo, 'commit', '-m', 'tracker commit during tests')
            return 1

        code = sb.merge_branch(
            self.root, self.branch, run_tests=runner, push=False
        )
        self.assertEqual(code, 1)
        self.assertTrue(self._head_subject().startswith('Revert'))
        self.assertTrue((self.root / 'later.txt').exists())
        self.assertFalse((self.root / 'feature.txt').exists())
        self.assertIn(self.branch, self._branches())

    def _fail_on_main(self, during_main_tests) -> str:
        def runner(repo: Path) -> int:
            if sb.current_branch(repo) == self.branch:
                return 0
            during_main_tests(repo)
            return 1

        err = io.StringIO()
        with redirect_stderr(err):
            code = sb.merge_branch(
                self.root, self.branch, run_tests=runner, push=False
            )
        self.assertEqual(code, 1)
        return err.getvalue()

    def test_branch_commit_during_main_tests_still_reverts(self) -> None:
        def commit_to_branch(repo: Path) -> None:
            tip = _git(repo, 'commit-tree', '-p', self.branch, '-m', 'late',
                       f'{self.branch}^{{tree}}')
            _git(repo, 'update-ref', f'refs/heads/{self.branch}', tip)

        report = self._fail_on_main(commit_to_branch)
        self.assertIn('reverted', report)
        self.assertFalse((self.root / 'feature.txt').exists())

    def test_later_hand_merge_of_the_branch_is_not_the_one_reverted(self) -> None:
        def merge_again(repo: Path) -> None:
            _git(repo, 'checkout', self.branch)
            (repo / 'late.txt').write_text('late\n', encoding='utf-8')
            _git(repo, 'add', 'late.txt')
            _git(repo, 'commit', '-m', 'late')
            _git(repo, 'checkout', 'main')
            _git(repo, 'merge', '--no-ff', '-m', f"Merge branch '{self.branch}'",
                 self.branch)

        self._fail_on_main(merge_again)
        self.assertFalse((self.root / 'feature.txt').exists())
        self.assertTrue((self.root / 'late.txt').exists())

    def test_staged_work_of_another_session_survives(self) -> None:
        def stage(repo: Path) -> None:
            (repo / 'other.txt').write_text('staged\n', encoding='utf-8')
            _git(repo, 'add', 'other.txt')

        report = self._fail_on_main(stage)
        self.assertIn('STILL on', report)
        self.assertEqual(_git(self.root, 'diff', '--cached', '--name-only'),
                         'other.txt')

    def test_failure_after_no_new_merge_leaves_main_alone(self) -> None:
        _git(self.root, 'merge', '--no-ff', '-m', 'earlier merge', self.branch)
        main_before = _git(self.root, 'rev-parse', 'main')

        def runner(repo: Path) -> int:
            return 0 if sb.current_branch(repo) == self.branch else 1

        code = sb.merge_branch(
            self.root, self.branch, run_tests=runner, push=False
        )
        self.assertEqual(code, 1)
        self.assertEqual(_git(self.root, 'rev-parse', 'main'), main_before)

    def test_missing_branch_reports_and_exits(self) -> None:
        code = sb.merge_branch(
            self.root, 'task/does-not-exist', run_tests=lambda _r: 0, push=False
        )
        self.assertEqual(code, 1)
        self.assertEqual(sb.current_branch(self.root), 'main')

    def test_cli_merge_missing_branch(self) -> None:
        code = sb.main(
            [
                'merge',
                'task/does-not-exist',
                '--repo-root',
                str(self.root),
                '--no-push',
            ],
        )
        self.assertEqual(code, 1)
        self.assertEqual(sb.current_branch(self.root), 'main')

    def test_busy_full_suite_lock_refuses_merge(self) -> None:
        import run_tests

        main_before = _git(self.root, 'rev-parse', 'HEAD')
        with run_tests.full_suite_lock(self.root):
            code = sb.merge_branch(
                self.root, self.branch, run_tests=lambda _r: 0, push=False,
                lock_timeout=0.02,
            )
        self.assertEqual(code, 2)
        self.assertEqual(_git(self.root, 'rev-parse', 'HEAD'), main_before)
        self.assertIn(self.branch, self._branches())

    def test_green_merge_without_remote_fails_push(self) -> None:
        """Default push=True with no origin leaves the merge but exits 1."""
        code = sb.merge_branch(
            self.root, self.branch, run_tests=lambda _r: 0
        )
        self.assertEqual(code, 1)
        self.assertEqual(sb.current_branch(self.root), 'main')
        self.assertIn(self.branch, self._head_subject())
        self.assertNotIn(self.branch, self._branches())
        self.assertIsNone(sb.resolve_push_target(self.root, 'main'))

    def test_green_merge_pushes_to_origin(self) -> None:
        bare = Path(self._tmp.name) / 'remote.git'
        _git(self.root, 'clone', '--bare', str(self.root), str(bare))
        _git(self.root, 'remote', 'add', 'origin', str(bare))
        _git(self.root, 'push', '-u', 'origin', 'main')
        remote_before = _git(bare, 'rev-parse', 'main')

        code = sb.merge_branch(
            self.root, self.branch, run_tests=lambda _r: 0
        )
        self.assertEqual(code, 0)
        self.assertNotEqual(_git(bare, 'rev-parse', 'main'), remote_before)
        self.assertEqual(
            _git(self.root, 'rev-parse', 'main'),
            _git(bare, 'rev-parse', 'main'),
        )
        self.assertEqual(
            sb.resolve_push_target(self.root, 'main'),
            ('origin', 'main'),
        )


class ShipBranchSiteLockTest(unittest.TestCase):
    """A code merge and a rebuild exclude each other through a synthetic world's site lock."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / 'repo'
        self.root.mkdir()
        _init_repo(self.root)
        self.lock = self.root / 'worlds' / 'synthetic' / 'site' / 'LOCK.json'
        self.lock.parent.mkdir(parents=True)

    def _merge(self, run_tests=lambda _repo: 0) -> tuple[int, str]:
        err = io.StringIO()
        with redirect_stdout(io.StringIO()), redirect_stderr(err):
            code = sb.merge_branch(self.root, 'task/x', run_tests=run_tests, push=False)
        return code, err.getvalue()

    def test_code_merge_refuses_while_a_rebuild_holds_the_lock_then_holds_it(self) -> None:
        _add_branch_commit(self.root, 'task/x', 'feature.py', 'x = 1\n')
        worktree = self.root.parent / 'wt'
        _git(self.root, 'worktree', 'add', str(worktree), 'task/x')
        before = _git(self.root, 'rev-parse', 'main')
        sb.site_lock.claim('rebuild-7', 'reapply shop', path=self.lock)

        code, err = self._merge()

        self.assertEqual(code, sb.run_tests_mod.EXIT_LOCKED)
        self.assertIn('Held by rebuild-7 ', err)
        self.assertIn('reapply shop', err)
        self.assertEqual(_git(self.root, 'rev-parse', 'main'), before)
        self.assertTrue(sb.branch_exists(self.root, 'task/x'))
        self.assertEqual(sb.site_lock.read(self.lock)['owner'], 'rebuild-7')

        sb.site_lock.release('rebuild-7', path=self.lock)
        refused: list[str] = []

        def tests_on(repo: Path) -> int:
            if repo == self.root:       # the run on main, after the merge
                try:
                    sb.site_lock.claim('rebuild-8', 'reapply shop', path=self.lock)
                except SystemExit as exc:
                    refused.append(str(exc))
            return 0

        self.assertEqual(self._merge(tests_on)[0], 0)
        self.assertEqual(len(refused), 1)
        self.assertIn('Held by merge-', refused[0])
        self.assertFalse(self.lock.exists())

    def test_branch_without_worktree_is_not_checked_out_under_a_rebuild(self) -> None:
        _add_branch_commit(self.root, 'task/x', 'feature.py', 'x = 1\n')
        sb.site_lock.claim('rebuild-7', 'reapply shop', path=self.lock)
        ran: list[Path] = []

        code, _err = self._merge(lambda repo: ran.append(repo) or 0)

        self.assertEqual(code, sb.run_tests_mod.EXIT_LOCKED)
        self.assertEqual(ran, [])
        self.assertFalse((self.root / 'feature.py').exists())

    def test_rebuild_starting_during_tip_tests_stops_the_merge(self) -> None:
        _add_branch_commit(self.root, 'task/x', 'feature.py', 'x = 1\n')
        _git(self.root, 'worktree', 'add', str(self.root.parent / 'wt'), 'task/x')

        def claim_during_tip(_repo: Path) -> int:
            sb.site_lock.claim('rebuild-7', 'reapply shop', path=self.lock)
            return 0

        self.assertEqual(self._merge(claim_during_tip)[0], sb.run_tests_mod.EXIT_LOCKED)
        self.assertTrue(sb.branch_exists(self.root, 'task/x'))
        self.assertEqual(sb.site_lock.read(self.lock)['owner'], 'rebuild-7')

    def test_failed_merge_releases_the_lock(self) -> None:
        _add_branch_commit(self.root, 'task/x', 'feature.py', 'x = 1\n')
        self.assertEqual(self._merge(lambda repo: int(repo == self.root and (repo / 'feature.py').exists()))[0], 1)
        self.assertFalse(self.lock.exists())

    def test_docs_only_merge_ignores_the_lock(self) -> None:
        _add_branch_commit(self.root, 'task/x', 'docs/note.md', 'note\n')
        sb.site_lock.claim('rebuild-7', 'reapply shop', path=self.lock)
        self.assertEqual(self._merge()[0], 0)
        self.assertEqual(sb.site_lock.read(self.lock)['owner'], 'rebuild-7')

    def test_a_linked_worktree_finds_the_main_checkouts_world_locks(self) -> None:
        worktree = self.root.parent / 'wt'
        _git(self.root, 'worktree', 'add', str(worktree), '-b', 'task/x')
        self.assertEqual(sb.world_lock_paths(worktree), [self.lock])

    def test_non_world_directories_do_not_get_site_directories(self) -> None:
        scratch = self.root / 'worlds' / 'downloads'
        scratch.mkdir(parents=True)
        hidden = self.root / 'worlds' / '.cache'
        hidden.mkdir()

        self.assertEqual(sb.world_lock_paths(self.root), [self.lock])
        self.assertFalse((scratch / 'site').exists())
        self.assertFalse((hidden / 'site').exists())

    def test_stale_rebuild_lock_is_preserved_for_recovery(self) -> None:
        _add_branch_commit(self.root, 'task/x', 'feature.py', 'x = 1\n')
        _git(self.root, 'worktree', 'add', str(self.root.parent / 'wt'), 'task/x')
        sb.site_lock.claim('rebuild-7', 'reapply shop', path=self.lock)
        before = self.lock.read_bytes()

        with mock.patch.object(sb.site_lock, 'STALE_MIN', 0):
            code, err = self._merge()

        self.assertEqual(code, sb.run_tests_mod.EXIT_LOCKED)
        self.assertIn('(stale)', err)
        self.assertEqual(self.lock.read_bytes(), before)

    def test_corrupt_lock_refuses_merge_without_rewriting_it(self) -> None:
        _add_branch_commit(self.root, 'task/x', 'feature.py', 'x = 1\n')
        _git(self.root, 'worktree', 'add', str(self.root.parent / 'wt'), 'task/x')
        self.lock.write_text('{broken', encoding='utf-8')

        code, err = self._merge()

        self.assertEqual(code, sb.run_tests_mod.EXIT_LOCKED)
        self.assertIn('Corrupt site lock', err)
        self.assertEqual(self.lock.read_text(encoding='utf-8'), '{broken')

    def test_partial_acquisition_releases_every_earlier_world(self) -> None:
        other = self.root / 'worlds' / 'synthetic-2' / 'site' / 'LOCK.json'
        other.parent.mkdir(parents=True)
        sb.site_lock.claim('rebuild-7', 'busy', path=other)

        with sb._site_locks([self.lock, other], 'merge') as (hold, _release):
            with self.assertRaises(sb.SiteBusy):
                hold()

        self.assertFalse(self.lock.exists())
        self.assertEqual(sb.site_lock.read(other)['owner'], 'rebuild-7')

    def test_concurrent_merge_lock_acquisitions_queue(self) -> None:
        first_entered = threading.Event()
        release_first = threading.Event()
        second_entered = threading.Event()

        def first():
            with sb._site_locks([self.lock], 'first') as (hold, _release):
                hold()
                first_entered.set()
                release_first.wait(5)

        def second():
            first_entered.wait(5)
            with sb._site_locks([self.lock], 'second') as (hold, _release):
                hold()
                second_entered.set()

        with mock.patch.object(sb.signal, 'signal', return_value=None):
            threads = [threading.Thread(target=first), threading.Thread(target=second)]
            for thread in threads:
                thread.start()
            self.assertTrue(first_entered.wait(5))
            time.sleep(.1)
            self.assertFalse(second_entered.is_set())
            release_first.set()
            for thread in threads:
                thread.join(5)
        self.assertTrue(second_entered.is_set())
        self.assertFalse(self.lock.exists())

    def test_mixed_merge_paths_use_one_lock_order(self) -> None:
        """A linked-worktree merge cannot deadlock a no-worktree merge."""
        no_worktree = 'task/no-worktree'
        linked = 'task/linked-worktree'
        _add_branch_commit(self.root, no_worktree, 'first.py', 'first = 1\n')
        _add_branch_commit(self.root, linked, 'second.py', 'second = 1\n')
        linked_worktree = self.root.parent / 'wt-linked'
        _git(self.root, 'worktree', 'add', str(linked_worktree), linked)

        no_worktree_tip = threading.Event()
        linked_tip_done = threading.Event()
        results: dict[str, int] = {}

        def no_worktree_tests(repo: Path) -> int:
            if sb.current_branch(repo) == no_worktree:
                no_worktree_tip.set()
                self.assertTrue(linked_tip_done.wait(5))
            return 0

        def linked_tests(repo: Path) -> int:
            if repo == linked_worktree:
                linked_tip_done.set()
            return 0

        def merge_no_worktree() -> None:
            results['no-worktree'] = sb.merge_branch(
                self.root, no_worktree, run_tests=no_worktree_tests,
                push=False, lock_timeout=.5,
            )

        def merge_linked() -> None:
            self.assertTrue(no_worktree_tip.wait(5))
            results['linked-worktree'] = sb.merge_branch(
                self.root, linked, run_tests=linked_tests,
                push=False, lock_timeout=.5,
            )

        def process_id() -> int:
            return 1001 if threading.current_thread().name == 'no-worktree' else 1002

        threads = [
            threading.Thread(target=merge_no_worktree, name='no-worktree'),
            threading.Thread(target=merge_linked, name='linked-worktree'),
        ]
        with (
            mock.patch.object(sb.signal, 'signal', return_value=None),
            mock.patch.object(sb.os, 'getpid', side_effect=process_id),
        ):
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(5)

        self.assertTrue(all(not thread.is_alive() for thread in threads))
        self.assertEqual(results, {'no-worktree': 0, 'linked-worktree': 0})
        self.assertFalse(self.lock.exists())

    def test_sigterm_path_releases_claim(self) -> None:
        handlers = []

        def install(_sig, handler):
            handlers.append(handler)
            return None

        with mock.patch.object(sb.signal, 'signal', side_effect=install):
            with self.assertRaises(SystemExit) as raised:
                with sb._site_locks([self.lock], 'merge') as (hold, _release):
                    hold()
                    handlers[0](sb.signal.SIGTERM, None)
        self.assertEqual(raised.exception.code, 128 + sb.signal.SIGTERM)
        self.assertFalse(self.lock.exists())


class TipTestPlanMappingTest(unittest.TestCase):
    """Map changed paths to --only modules; needs a scripts/ tree, not Git."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        scripts = self.root / 'scripts'
        scripts.mkdir()
        (scripts / 'test_foo.py').write_text(
            'import unittest\n', encoding='utf-8'
        )
        (scripts / 'foo.py').write_text('x = 1\n', encoding='utf-8')
        (scripts / 'bar.py').write_text('x = 2\n', encoding='utf-8')
        # bar has no test_bar.py
        shims = self.root / 'shims'
        shims.mkdir()
        (shims / 'foo.py').write_text('shim\n', encoding='utf-8')

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_map_test_module_and_impl_and_shim(self) -> None:
        modules = sb.map_changed_paths_to_modules(
            [
                'scripts/test_foo.py',
                'scripts/foo.py',
                'shims/foo.py',
                'scripts/bar.py',
                'docs/plan.md',
                'tasks/index.json',
                'rules/process.md',
                '.agents/skills/ship-branch/SKILL.md',
                '.claude/skills/ship-branch/SKILL.md',
                'providers/x/mod.py',
            ],
            self.root,
        )
        self.assertEqual(modules, ['test_foo'])

    def test_plan_only_when_mapping_nonempty(self) -> None:
        plan = sb.plan_tip_tests(['scripts/foo.py'], self.root)
        self.assertEqual(plan.kind, 'only')
        self.assertEqual(plan.modules, ('test_foo',))

    def _library(self, category='builds', stem='sample'):
        directory = self.root / 'lib' / category
        directory.mkdir(parents=True, exist_ok=True)
        (directory / f'{stem}.py').write_text('x = 1\n')
        (directory / f'test_{stem}.py').write_text('import unittest\n')
        return directory

    def test_library_source_and_test_join_script_selection(self):
        self._library()
        paths = ['lib/builds/sample.py', 'lib/builds/test_sample.py', 'scripts/foo.py']
        self.assertEqual(sb.map_changed_paths_to_modules(paths, self.root),
                         ['test_foo', 'test_sample'])
        plan = sb.plan_tip_tests(paths, self.root)
        self.assertEqual(plan.kind, 'only')
        self.assertEqual(plan.modules, ('test_foo', 'test_sample'))
        self.assertFalse(plan.include_bakeoff)

    def test_shim_can_find_its_library_test(self):
        self._library('evidence', 'imagery')
        plan = sb.plan_tip_tests(['shims/imagery.py'], self.root)
        self.assertEqual(plan.modules, ('test_imagery',))
        self.assertFalse(plan.include_bakeoff)

    def test_unmapped_or_deleted_library_test_forces_full_even_with_script_match(self):
        directory = self._library()
        (directory / 'test_sample.py').unlink()
        for path in ('lib/builds/sample.py', 'lib/builds/test_sample.py'):
            with self.subTest(path=path):
                plan = sb.plan_tip_tests([path, 'scripts/foo.py'], self.root)
                self.assertEqual(plan.kind, 'full')
                self.assertFalse(plan.include_bakeoff)

    def test_shadowed_library_stem_forces_full(self):
        self._library('builds')
        self._library('evidence')
        plan = sb.plan_tip_tests(['lib/builds/sample.py', 'scripts/foo.py'], self.root)
        self.assertEqual(plan.kind, 'full')

    def test_runner_change_still_forces_full_with_library_matches(self):
        self._library()
        plan = sb.plan_tip_tests(['lib/builds/sample.py', 'scripts/run_tests.py'], self.root)
        self.assertEqual(plan.kind, 'full')

    def test_hook_change_forces_full_beside_a_mapped_script(self) -> None:
        plan = sb.plan_tip_tests(['.githooks/pre-commit', 'scripts/foo.py'], self.root)
        self.assertEqual(plan.kind, 'full')

    def test_deleted_test_module_is_not_selected(self) -> None:
        paths = ['scripts/test_gone.py', 'scripts/foo.py']
        self.assertEqual(sb.map_changed_paths_to_modules(paths, self.root),
                         ['test_foo'])

    def test_plan_full_when_code_but_no_mapped_tests(self) -> None:
        plan = sb.plan_tip_tests(['scripts/bar.py'], self.root)
        self.assertEqual(plan.kind, 'full')
        self.assertFalse(plan.include_bakeoff)

    def test_bakeoff_change_opts_in_without_joining_the_default_suite(self) -> None:
        bakeoff = self.root / 'bakeoff'
        bakeoff.mkdir()
        (bakeoff / 'model_bakeoff.py').write_text('x = 1\n', encoding='utf-8')
        (bakeoff / 'test_model_bakeoff.py').write_text(
            'import unittest\n', encoding='utf-8'
        )
        plan = sb.plan_tip_tests(['bakeoff/model_bakeoff.py'], self.root)
        self.assertEqual(plan.kind, 'only')
        self.assertEqual(plan.modules, ('test_model_bakeoff',))
        self.assertTrue(plan.include_bakeoff)
        self.assertTrue(
            sb.modules_require_bakeoff(('test_model_bakeoff',), self.root)
        )
        self.assertFalse(sb.modules_require_bakeoff(('test_foo',), self.root))

        script = self.root / 'scripts' / 'run_tests.py'
        script.write_text('# runner\n', encoding='utf-8')
        with mock.patch.object(sb.subprocess, 'call', return_value=0) as call:
            code = sb.run_unit_tests(
                self.root,
                only=plan.modules,
                include_bakeoff=plan.include_bakeoff,
            )
            full = sb.run_unit_tests(self.root)
        self.assertEqual(code, 0)
        opted = call.call_args_list[0].args[0]
        default = call.call_args_list[1].args[0]
        self.assertIn('--bakeoff', opted)
        self.assertIn('--only', opted)
        self.assertIn('test_model_bakeoff', opted)
        self.assertNotIn('--bakeoff', default)
        self.assertIn('--wait', default)
        self.assertIn('--timeout', default)
        self.assertNotIn('--wait', opted)


class ShipBranchSweepTest(unittest.TestCase):
    """Sweep / stray-branch integration against a real temporary repository."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / 'repo'
        self.root.mkdir()
        _init_repo(self.root)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _branches(self) -> set[str]:
        out = _git(self.root, 'branch', '--format=%(refname:short)')
        return {line for line in out.splitlines() if line}

    def test_detects_unmerged_and_labels_code_vs_docs(self) -> None:
        _add_branch_commit(
            self.root, 'task/docs-stray', 'tasks/notes.txt', 'tracker\n'
        )
        _add_branch_commit(
            self.root, 'task/code-stray', 'scripts/tool.py', 'print(1)\n'
        )
        # Second docs commit so count > 1 is exercised.
        _git(self.root, 'checkout', 'task/docs-stray')
        (self.root / 'docs').mkdir(exist_ok=True)
        (self.root / 'docs' / 'extra.md').write_text('more\n', encoding='utf-8')
        _git(self.root, 'add', 'docs/extra.md')
        _git(self.root, 'commit', '-m', 'more docs')
        _git(self.root, 'checkout', 'main')

        strays = {s.name: s for s in sb.collect_stray_branches(self.root)}
        self.assertIn('task/docs-stray', strays)
        self.assertIn('task/code-stray', strays)
        self.assertEqual(strays['task/docs-stray'].kind, 'tracker/docs-only')
        self.assertEqual(strays['task/docs-stray'].commits, 2)
        self.assertEqual(strays['task/code-stray'].kind, 'code')
        self.assertEqual(strays['task/code-stray'].commits, 1)

    def test_reports_leftover_worktree(self) -> None:
        branch = 'task/wt-stray'
        _add_branch_commit(self.root, branch, 'feature.txt', 'x\n')
        wt = Path(self._tmp.name) / 'wt-stray'
        _git(self.root, 'worktree', 'add', str(wt), branch)

        leftovers = sb.list_leftover_worktrees(self.root)
        self.assertEqual(len(leftovers), 1)
        self.assertEqual(leftovers[0].path.resolve(), wt.resolve())
        self.assertEqual(leftovers[0].branch, branch)

        buf = io.StringIO()
        with redirect_stdout(buf):
            code = sb.sweep(
                self.root,
                run_tests=lambda _r: 0,
                push=False,
            )
        self.assertEqual(code, 0)
        out = buf.getvalue()
        self.assertIn(str(wt.resolve()), out)
        self.assertIn(branch, out)

    def test_merge_docs_only_flag_merges_docs_not_code(self) -> None:
        _add_branch_commit(
            self.root, 'task/docs-only', 'docs/plan.md', 'plan\n'
        )
        _add_branch_commit(
            self.root, 'task/code-only', 'scripts/tool.py', 'print(1)\n'
        )
        main_before = _git(self.root, 'rev-parse', 'main')

        buf = io.StringIO()
        with redirect_stdout(buf):
            code = sb.sweep(
                self.root,
                merge_docs_only=True,
                run_tests=lambda _r: 0,
                push=False,
            )
        self.assertEqual(code, 0)
        out = buf.getvalue()
        self.assertIn('task/docs-only', out)
        self.assertIn('task/code-only', out)
        self.assertIn('code strays', out.lower())

        branches = self._branches()
        self.assertNotIn('task/docs-only', branches)
        self.assertIn('task/code-only', branches)
        self.assertNotEqual(_git(self.root, 'rev-parse', 'main'), main_before)
        # Docs content landed; code file did not.
        self.assertTrue((self.root / 'docs' / 'plan.md').is_file())
        self.assertFalse((self.root / 'scripts' / 'tool.py').exists())

    def test_cli_merge_docs_only(self) -> None:
        _add_branch_commit(
            self.root, 'task/cli-docs', 'AGENTS.md', 'agents\n'
        )
        _add_branch_commit(
            self.root, 'task/cli-code', 'providers/x.py', 'x\n'
        )

        # CLI path has no injected runner; stub run_unit_tests via attribute.
        original = sb.run_unit_tests

        def _stub_tests(_repo: Path, **_kwargs: object) -> int:
            return 0

        sb.run_unit_tests = _stub_tests  # type: ignore[assignment]
        try:
            code = sb.main(
                [
                    'sweep',
                    '--repo-root',
                    str(self.root),
                    '--merge-docs-only',
                    '--no-push',
                ],
            )
        finally:
            sb.run_unit_tests = original  # type: ignore[assignment]

        self.assertEqual(code, 0)
        branches = self._branches()
        self.assertNotIn('task/cli-docs', branches)
        self.assertIn('task/cli-code', branches)

    def test_sweep_questions_never_read_stdin_or_merge_on_tty_or_non_tty(self) -> None:
        _add_branch_commit(self.root, 'task/ask-docs', 'docs/plan.md', 'plan\n')
        main_before = _git(self.root, 'rev-parse', 'main')
        for tty in (False, True):
            out = io.StringIO()
            with mock.patch('sys.stdin.isatty', return_value=tty), \
                    mock.patch('builtins.input', side_effect=AssertionError('stdin read')), \
                    redirect_stdout(out):
                code = sb.sweep(self.root, push=False)
            self.assertEqual(code, 0)
            question = json.loads(out.getvalue().split('OWNER_QUESTION ', 1)[1])
            self.assertEqual(question['name'], 'merge-docs-only-branches')
            self.assertIn('task/ask-docs', question['changes'])
            self.assertIn('--merge-docs-only --no-push', question['proceed'])
            self.assertEqual(_git(self.root, 'rev-parse', 'main'), main_before)

    def test_code_stray_not_merged_with_docs_flag(self) -> None:
        _add_branch_commit(
            self.root, 'task/code-stay', 'scripts/tool.py', 'print(1)\n'
        )
        main_before = _git(self.root, 'rev-parse', 'main')
        code = sb.sweep(
            self.root,
            merge_docs_only=True,
            run_tests=lambda _r: 0,
            push=False,
        )
        self.assertEqual(code, 0)
        self.assertEqual(_git(self.root, 'rev-parse', 'main'), main_before)
        self.assertIn('task/code-stay', self._branches())


if __name__ == '__main__':
    unittest.main()
