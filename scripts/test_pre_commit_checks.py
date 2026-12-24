"""Tests for pre-commit guardrails (tracker ownership + wave lock helpers)."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pre_commit_checks as pcc
from shared_git import git_env


class QueuedSuiteTest(unittest.TestCase):
    def test_hook_uses_supported_wait_and_preserves_failure(self):
        with mock.patch.object(pcc.subprocess, 'call', return_value=2) as call:
            self.assertEqual(pcc.run_unit_tests(Path('/tmp/repo')), 2)
        self.assertIn('--wait', call.call_args.args[0])

    def test_subset_takes_no_lock(self):
        with mock.patch.object(pcc.subprocess, 'call', return_value=0) as call:
            pcc.run_unit_tests(Path('/tmp/repo'), only=['test_a', 'test_b'])
        self.assertEqual(call.call_args.args[0][2:],
                         ['--only', 'test_a', '--only', 'test_b'])


class BranchTestSelectionTest(unittest.TestCase):
    """task/* commits run the changed-file subset; main runs everything."""

    def _run(self, branch, paths, *, heads=(), against_main=()):
        def staged(_root, base='HEAD'):
            return list(paths if base == 'HEAD' else against_main)

        root = Path(__file__).resolve().parent.parent
        with mock.patch.object(pcc, 'checkout_branch_names', return_value=[branch]), \
                mock.patch.object(pcc, 'staged_paths', side_effect=staged), \
                mock.patch.object(pcc, 'merged_main_heads', return_value=list(heads)), \
                mock.patch.object(pcc, 'run_provider_name_audit', return_value=0), \
                mock.patch.object(pcc, 'run_unit_tests', return_value=0) as tests, \
                mock.patch('builtins.print'):
            self.assertEqual(pcc.run_pre_commit(root), 0)
        return tests

    def test_task_branch_runs_mapped_modules(self):
        tests = self._run('task/1-x', ['scripts/shared_git.py', 'scripts/test_run_tests.py'])
        self.assertEqual(tests.call_args.kwargs['only'],
                         ['test_run_tests', 'test_shared_git'])

    def test_main_runs_the_full_suite(self):
        tests = self._run('main', ['scripts/test_run_tests.py'])
        self.assertEqual(tests.call_args.kwargs, {})

    def test_unmapped_code_and_runner_changes_stay_full(self):
        for path in ('config/unmapped.json', 'scripts/run_tests.py'):
            with self.subTest(path=path):
                tests = self._run('task/1-x', [path])
                self.assertEqual(tests.call_args.kwargs, {})

    def test_checked_markdown_runs_the_tests_that_read_it(self):
        tests = self._run('task/1-x', ['rules/process.md'])
        self.assertEqual(tests.call_args.kwargs['only'],
                         list(pcc.CHECKED_MARKDOWN_TESTS))

    def test_merging_main_tests_the_branch_work_only(self):
        tests = self._run('task/1-x', ['scripts/run_tests.py'], heads=['abc'],
                          against_main=['scripts/test_run_tests.py'])
        self.assertEqual(tests.call_args.kwargs['only'], ['test_run_tests'])


class TrackerOwnershipTest(unittest.TestCase):
    def test_worker_branch_rejects_system_tracker_paths(self) -> None:
        forbidden = pcc.forbidden_tracker_paths(
            ['task/22-provider-dual-roots'],
            ['scripts/foo.py', 'tasks/index.json', 'README.md'],
        )
        self.assertEqual(forbidden, ['tasks/index.json'])

    def test_worker_branch_rejects_done_archive(self) -> None:
        forbidden = pcc.forbidden_tracker_paths(
            ['task/17-contact-sheet'],
            ['tasks/done.json'],
        )
        self.assertEqual(forbidden, ['tasks/done.json'])

    def test_main_allows_tracker_edits(self) -> None:
        forbidden = pcc.forbidden_tracker_paths(
            ['main'],
            ['tasks/index.json', 'tasks/done.json'],
        )
        self.assertEqual(forbidden, [])

    def test_unrelated_branch_allows_tracker_edits(self) -> None:
        forbidden = pcc.forbidden_tracker_paths(
            ['feature/hooks'],
            ['tasks/index.json'],
        )
        self.assertEqual(forbidden, [])

    def test_worker_branch_allows_non_tracker_paths(self) -> None:
        forbidden = pcc.forbidden_tracker_paths(
            ['task/15-cell-gaps'],
            ['lib/journal/cell_gaps.py', 'lib/journal/test_cell_gaps.py'],
        )
        self.assertEqual(forbidden, [])

    def test_detached_head_with_task_tip_still_rejects(self) -> None:
        """Detached HEAD plus a task/* tip at the commit still forbids tracker edits."""
        forbidden = pcc.forbidden_tracker_paths(
            ['task/22-provider-dual-roots'],
            ['tasks/index.json'],
        )
        self.assertEqual(forbidden, ['tasks/index.json'])


class MergeMainTrackerTest(unittest.TestCase):
    """Merging main into a task worktree, against a real temporary repository."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        # The suite runs inside the hook: drop its GIT_* overrides.
        env = mock.patch.dict(os.environ, git_env(), clear=True)
        env.start()
        self.addCleanup(env.stop)
        self.main = Path(tmp.name) / 'repo'
        self.main.mkdir()
        self._git(self.main, 'init', '-q', '-b', 'main')
        for key, value in (('user.email', 'hook-test@example.com'),
                           ('user.name', 'Hook Test'),
                           ('commit.gpgsign', 'false'),
                           ('core.hooksPath', os.devnull)):
            self._git(self.main, 'config', key, value)
        self._commit(self.main, 'tasks/index.json', self._tracker('one'))
        self.task = Path(tmp.name) / 'task'
        self._git(self.main, 'worktree', 'add', '-q', str(self.task), '-b', 'task/1-x')
        self._commit(self.task, 'work.py', 'x = 1\n')
        self._commit(self.main, 'tasks/index.json', self._tracker('two'))

    @staticmethod
    def _git(root: Path, *args: str) -> None:
        subprocess.run(['git', *args], cwd=root, check=True, capture_output=True)

    @staticmethod
    def _tracker(title: str) -> str:
        return json.dumps({'tasks': [{'title': title, 'builderTask': False}]})

    def _write(self, root: Path, name: str, body: str) -> None:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding='utf-8')
        self._git(root, 'add', name)

    def _commit(self, root: Path, name: str, body: str) -> None:
        self._write(root, name, body)
        self._git(root, 'commit', '-q', '-m', name)

    def _check(self) -> int:
        with mock.patch('builtins.print'):
            return pcc.run_pre_commit(self.task, skip_tests=True)

    def test_tracker_identical_to_merged_main_is_allowed(self) -> None:
        self._git(self.task, 'merge', '--no-commit', '--no-ff', 'main')
        self.assertEqual(self._check(), 0)
        # main advancing after the merge started changes nothing.
        self._commit(self.main, 'tasks/index.json', self._tracker('three'))
        self.assertEqual(self._check(), 0)

    def test_real_edit_during_merge_is_refused(self) -> None:
        self._git(self.task, 'merge', '--no-commit', '--no-ff', 'main')
        self._write(self.task, 'tasks/index.json', self._tracker('edited'))
        self.assertEqual(self._check(), 1)

    def test_merging_a_branch_outside_main_is_refused(self) -> None:
        self._git(self.main, 'checkout', '-q', '-b', 'side')
        self._commit(self.main, 'tasks/index.json', self._tracker('side'))
        self._git(self.task, 'merge', '--no-commit', '--no-ff', 'side')
        self.assertEqual(self._check(), 1)

    def test_edit_or_deletion_without_a_merge_is_refused(self) -> None:
        self._write(self.task, 'tasks/index.json', self._tracker('two'))
        self.assertEqual(self._check(), 1)
        self._git(self.task, 'rm', '-q', '-f', 'tasks/index.json')
        self.assertEqual(self._check(), 1)


class CheckoutBranchNamesTest(unittest.TestCase):
    """``checkout_branch_names`` must not treat sibling task/* tips as the checkout."""

    def test_attached_main_ignores_task_tips_at_same_commit(self) -> None:
        """Attached main with task/* at HEAD: current branch alone (tracker allowed)."""
        root = Path('/tmp/repo')
        with mock.patch.object(pcc, 'current_branch', return_value='main'):
            with mock.patch.object(
                pcc,
                'git_output',
                return_value='main\ntask/70-foo\ntask/71-bar',
            ) as git_mock:
                names = pcc.checkout_branch_names(root)
        self.assertEqual(names, ['main'])
        git_mock.assert_not_called()
        self.assertEqual(
            pcc.forbidden_tracker_paths(names, ['tasks/index.json']),
            [],
        )

    def test_detached_head_includes_task_tips_at_head(self) -> None:
        """Detached HEAD still gathers points-at tips so task/* cannot bypass."""
        root = Path('/tmp/repo')

        def fake_git(_repo: Path, *args: str) -> str:
            if args[:2] == ('branch', '--points-at'):
                return 'task/70-foo\ntask/71-bar'
            raise AssertionError(f'unexpected git args: {args!r}')

        with mock.patch.object(pcc, 'current_branch', return_value=''):
            with mock.patch.object(pcc, 'git_output', side_effect=fake_git):
                names = pcc.checkout_branch_names(root)
        self.assertEqual(names, ['task/70-foo', 'task/71-bar'])
        self.assertEqual(
            pcc.forbidden_tracker_paths(names, ['tasks/index.json']),
            ['tasks/index.json'],
        )

    def test_attached_task_branch_uses_current_alone(self) -> None:
        """Attached task/* checkout is still a worker branch (tracker blocked)."""
        root = Path('/tmp/repo')
        with mock.patch.object(
            pcc,
            'current_branch',
            return_value='task/79-tracker-hook-points-at-head',
        ):
            with mock.patch.object(pcc, 'git_output') as git_mock:
                names = pcc.checkout_branch_names(root)
        self.assertEqual(names, ['task/79-tracker-hook-points-at-head'])
        git_mock.assert_not_called()
        self.assertEqual(
            pcc.forbidden_tracker_paths(names, ['tasks/index.json']),
            ['tasks/index.json'],
        )


class WaveLockTest(unittest.TestCase):
    def test_acquire_creates_lock_when_absent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = pcc.acquire_wave_lock(root, wave_id='wave-1', holder='orch-a')
            self.assertTrue(path.is_file())
            data = json.loads(path.read_text(encoding='utf-8'))
            self.assertEqual(data['wave_id'], 'wave-1')
            self.assertEqual(data['holder'], 'orch-a')

    def test_acquire_refuses_different_holder(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pcc.acquire_wave_lock(root, wave_id='wave-1', holder='orch-a')
            with self.assertRaises(pcc.WaveLockError):
                pcc.acquire_wave_lock(root, wave_id='wave-2', holder='orch-b')

    def test_acquire_same_holder_refreshes_wave_id(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pcc.acquire_wave_lock(root, wave_id='wave-1', holder='orch-a')
            path = pcc.acquire_wave_lock(root, wave_id='wave-2', holder='orch-a')
            data = json.loads(path.read_text(encoding='utf-8'))
            self.assertEqual(data['wave_id'], 'wave-2')

    def test_release_removes_lock_for_owner(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pcc.acquire_wave_lock(root, wave_id='wave-1', holder='orch-a')
            pcc.release_wave_lock(root, holder='orch-a')
            self.assertFalse((root / pcc.WAVE_LOCK_NAME).exists())

    def test_release_refuses_other_holder(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pcc.acquire_wave_lock(root, wave_id='wave-1', holder='orch-a')
            with self.assertRaises(pcc.WaveLockError):
                pcc.release_wave_lock(root, holder='orch-b')
            self.assertTrue((root / pcc.WAVE_LOCK_NAME).exists())


class CheckSummaryFormatTest(unittest.TestCase):
    """One-line summaries printed after each pre-commit check."""

    def test_ok_summary_without_counts(self) -> None:
        self.assertEqual(
            pcc.format_check_summary('provider-name audit', ok=True),
            'provider-name audit: OK',
        )

    def test_ok_summary_with_total(self) -> None:
        self.assertEqual(
            pcc.format_check_summary('unit tests', ok=True, failed=0, total=412),
            'unit tests: OK',
        )

    def test_failed_summary_includes_counts(self) -> None:
        self.assertEqual(
            pcc.format_check_summary('unit tests', ok=False, failed=3, total=412),
            'unit tests: FAILED 3/412',
        )

    def test_failed_audit_summary(self) -> None:
        self.assertEqual(
            pcc.format_check_summary('provider-name audit', ok=False),
            'provider-name audit: FAILED',
        )


class FailureExcerptTest(unittest.TestCase):
    """Failing test ids + capped tracebacks for quiet pre-commit output."""

    def test_caps_traceback_to_last_n_lines(self) -> None:
        traceback = '\n'.join(f'line-{i}' for i in range(1, 51))
        excerpt = pcc.format_failure_excerpt(
            'pkg.mod.TestCase.test_foo',
            traceback,
            max_lines=40,
        )
        lines = excerpt.splitlines()
        self.assertEqual(lines[0], 'FAIL pkg.mod.TestCase.test_foo')
        self.assertEqual(lines[1], 'line-11')
        self.assertEqual(lines[-1], 'line-50')
        self.assertEqual(len(lines), 41)

    def test_short_traceback_unchanged(self) -> None:
        traceback = 'Traceback (most recent call last):\n  AssertionError'
        excerpt = pcc.format_failure_excerpt('a.b.T.t', traceback, max_lines=40)
        self.assertEqual(
            excerpt,
            'FAIL a.b.T.t\nTraceback (most recent call last):\n  AssertionError',
        )

    def test_formats_multiple_failures(self) -> None:
        report = pcc.format_failure_report(
            [
                ('mod.T.test_a', 'tb-a\nend-a'),
                ('mod.T.test_b', 'tb-b\nend-b'),
            ],
            max_lines=40,
        )
        self.assertIn('FAIL mod.T.test_a', report)
        self.assertIn('FAIL mod.T.test_b', report)
        self.assertIn('end-a', report)
        self.assertIn('end-b', report)


class PreCommitSuiteAlwaysRunsTest(unittest.TestCase):
    """Disposable-world unit suite runs without an env world gate."""

    def test_empty_staging_runs_unit_tests(self) -> None:
        with mock.patch.object(pcc, 'checkout_branch_names', return_value=['main']):
            with mock.patch.object(pcc, 'staged_paths', return_value=[]):
                with mock.patch.object(
                    pcc, 'run_provider_name_audit', return_value=0
                ) as audit:
                    with mock.patch.object(
                        pcc, 'run_unit_tests', return_value=0
                    ) as tests:
                        with mock.patch('builtins.print'):
                            code = pcc.run_pre_commit(Path('/tmp/repo'))
        self.assertEqual(code, 0)
        audit.assert_called_once()
        tests.assert_called_once()


class TrackerOnlySkipTestsTest(unittest.TestCase):
    """Archive commits: only system-tracker paths auto-skip the unit suite (#82)."""

    def test_tracker_only_staged_skips_suite(self) -> None:
        """Main archive: tracker-only succeeds without running the suite."""
        with mock.patch.object(pcc, 'checkout_branch_names', return_value=['main']):
            with mock.patch.object(
                pcc,
                'staged_paths',
                return_value=['tasks/index.json', 'tasks/done.json'],
            ):
                with mock.patch.object(
                    pcc, 'invalid_tracker_files', return_value=[]
                ), mock.patch.object(
                    pcc, 'run_provider_name_audit', return_value=0
                ) as audit:
                    with mock.patch.object(pcc, 'run_unit_tests') as tests:
                        code = pcc.run_pre_commit(Path('/tmp/repo'))
        self.assertEqual(code, 0)
        audit.assert_not_called()
        tests.assert_not_called()

    def test_administrative_only_predicate(self) -> None:
        self.assertTrue(pcc.is_administrative_only_paths(['docs/x.md']))
        self.assertTrue(
            pcc.is_administrative_only_paths(['tasks/index.json', 'AGENTS.md'])
        )
        self.assertFalse(pcc.is_administrative_only_paths([]))
        self.assertFalse(pcc.is_administrative_only_paths(['rules/x.md']))
        self.assertFalse(
            pcc.is_administrative_only_paths(['.agents/skills/x/SKILL.md'])
        )
        self.assertFalse(
            pcc.is_administrative_only_paths(['.claude/skills/x/SKILL.md'])
        )
        self.assertFalse(
            pcc.is_administrative_only_paths(['docs/x.md', 'scripts/foo.py'])
        )
        self.assertFalse(pcc.is_administrative_only_paths(['config/world.json']))

    def test_docs_only_staged_skips_suite(self) -> None:
        with mock.patch.object(pcc, 'checkout_branch_names', return_value=['main']):
            with mock.patch.object(
                pcc, 'staged_paths', return_value=['docs/a.md', 'AGENTS.md']
            ):
                with mock.patch.object(pcc, 'run_provider_name_audit') as audit:
                    with mock.patch.object(pcc, 'run_unit_tests') as tests:
                        code = pcc.run_pre_commit(Path('/tmp/repo'))
        self.assertEqual(code, 0)
        audit.assert_not_called()
        tests.assert_not_called()

    def test_docs_plus_code_runs_suite(self) -> None:
        with mock.patch.object(pcc, 'checkout_branch_names', return_value=['main']):
            with mock.patch.object(
                pcc, 'staged_paths', return_value=['docs/a.md', 'lib/x.py']
            ):
                with mock.patch.object(
                    pcc, 'run_provider_name_audit', return_value=0
                ) as audit:
                    with mock.patch.object(
                        pcc, 'run_unit_tests', return_value=0
                    ) as tests:
                        pcc.run_pre_commit(Path('/tmp/repo'))
        audit.assert_called_once()
        tests.assert_called_once()

    def test_empty_staging_runs_suite(self) -> None:
        with mock.patch.object(pcc, 'checkout_branch_names', return_value=['main']):
            with mock.patch.object(pcc, 'staged_paths', return_value=[]):
                with mock.patch.object(
                    pcc, 'run_provider_name_audit', return_value=0
                ) as audit:
                    with mock.patch.object(
                        pcc, 'run_unit_tests', return_value=0
                    ) as tests:
                        pcc.run_pre_commit(Path('/tmp/repo'))
        audit.assert_called_once()
        tests.assert_called_once()

    def test_malformed_staged_tracker_json_fails_fast_path(self) -> None:
        with mock.patch.object(pcc, 'checkout_branch_names', return_value=['main']):
            with mock.patch.object(
                pcc, 'staged_paths', return_value=['tasks/index.json']
            ):
                with mock.patch.object(
                    pcc, 'invalid_tracker_files', return_value=['tasks/index.json']
                ):
                    with mock.patch.object(pcc, 'run_unit_tests') as tests:
                        with mock.patch('builtins.print'):
                            code = pcc.run_pre_commit(Path('/tmp/repo'))
        self.assertEqual(code, 1)
        tests.assert_not_called()

    def test_tracker_plus_code_still_runs_suite(self) -> None:
        """Mixed staging keeps provider audit + unit suite."""
        with mock.patch.object(pcc, 'checkout_branch_names', return_value=['main']), \
                mock.patch.object(pcc, 'invalid_tracker_files', return_value=[]):
            with mock.patch.object(
                pcc,
                'staged_paths',
                return_value=['tasks/index.json', 'scripts/foo.py'],
            ):
                with mock.patch.object(
                    pcc, 'run_provider_name_audit', return_value=0
                ) as audit:
                    with mock.patch.object(
                        pcc, 'run_unit_tests', return_value=0
                    ) as tests:
                        with mock.patch('builtins.print'):
                            code = pcc.run_pre_commit(Path('/tmp/repo'))
        self.assertEqual(code, 0)
        audit.assert_called_once()
        tests.assert_called_once()

    def test_worker_branch_tracker_edit_still_blocked(self) -> None:
        """Ownership check wins before any tracker-only skip."""
        printed: list[str] = []

        def capture_print(*args: object, **_kwargs: object) -> None:
            printed.append(' '.join(str(a) for a in args))

        with mock.patch.object(
            pcc,
            'checkout_branch_names',
            return_value=['task/82-tracker-only-skip-tests'],
        ):
            with mock.patch.object(
                pcc,
                'staged_paths',
                return_value=['tasks/index.json'],
            ):
                with mock.patch.object(
                    pcc, 'run_provider_name_audit', return_value=0
                ) as audit:
                    with mock.patch.object(pcc, 'run_unit_tests') as tests:
                        with mock.patch('builtins.print', side_effect=capture_print):
                            code = pcc.run_pre_commit(Path('/tmp/repo'))
        self.assertEqual(code, 1)
        audit.assert_not_called()
        tests.assert_not_called()
        self.assertTrue(
            any('must not edit the system tracker' in line for line in printed),
            printed,
        )


class TrackerModelFlagsTest(unittest.TestCase):
    def test_active_tasks_require_explicit_boolean_flags(self) -> None:
        for flag in ('missing', None, 'true', 1, [], {}):
            task = {'id': 1}
            if flag != 'missing':
                task['builderTask'] = flag
            with self.subTest(flag=flag), mock.patch.object(
                pcc, 'git_output', return_value=json.dumps({'tasks': [task]})
            ):
                self.assertEqual(
                    pcc.invalid_tracker_files(Path('/tmp/repo'), ['tasks/index.json']),
                    ['tasks/index.json'],
                )
        for flag in (True, False):
            with mock.patch.object(pcc, 'git_output', return_value=json.dumps(
                {'tasks': [{'builderTask': flag}]}
            )) as staged:
                self.assertEqual(pcc.invalid_tracker_files(
                    Path('/tmp/repo'), ['tasks/index.json']), [])
                staged.assert_called_once_with(Path('/tmp/repo'), 'show', ':tasks/index.json')

    def test_archive_accepts_legacy_tasks_and_checks_present_flags(self) -> None:
        for task, expected in (({}, []), ({'builderTask': True}, []),
                               ({'builderTask': False}, []),
                               ({'builderTask': 'false'}, ['tasks/done.json'])):
            with mock.patch.object(pcc, 'git_output', return_value=json.dumps({'tasks': [task]})):
                self.assertEqual(pcc.invalid_tracker_files(
                    Path('/tmp/repo'), ['tasks/done.json']), expected)

    def test_invalid_flags_fail_even_with_code_or_skip_tests(self) -> None:
        for skip_tests in (False, True):
            with mock.patch.object(pcc, 'checkout_branch_names', return_value=['main']), \
                    mock.patch.object(pcc, 'staged_paths', return_value=['tasks/index.json', 'scripts/foo.py']), \
                    mock.patch.object(pcc, 'git_output', return_value='{"tasks":[{"builderTask":"true"}]}'), \
                    mock.patch.object(pcc, 'run_unit_tests') as tests, \
                    mock.patch('builtins.print'):
                self.assertEqual(pcc.run_pre_commit(Path('/tmp/repo'), skip_tests=skip_tests), 1)
                tests.assert_not_called()


if __name__ == '__main__':
    unittest.main()
