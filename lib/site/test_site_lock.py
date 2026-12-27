"""Tests for site_lock.run: claim, SITE_OWNER for the command, release on every exit path."""
import contextlib
import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import site_lock

PY = sys.executable


class RunTest(unittest.TestCase):
    """Seam: site_lock.run(owner, task, cmd) with LOCK redirected to a temp file."""

    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.lock = Path(t.name) / 'LOCK.json'
        self.budget = Path(t.name) / 'run-budget.jsonl'
        p = mock.patch.object(site_lock, 'LOCK', self.lock)
        p.start()
        self.addCleanup(p.stop)
        budget = mock.patch.object(site_lock, 'RUN_BUDGET', self.budget)
        budget.start()
        self.addCleanup(budget.stop)

    def test_holds_lock_and_exports_owner_during_command_then_releases(self):
        out = Path(self.lock.parent) / 'seen.txt'
        code = ('import os,json,sys;'
                f'open({str(out)!r},"w").write(os.environ["SITE_OWNER"]+"|"+json.load(open({str(self.lock)!r}))["owner"])')
        self.assertEqual(site_lock.run('me', 'task', [PY, '-c', code]), 0)
        self.assertEqual(out.read_text(), 'me|me')
        self.assertFalse(self.lock.exists())

    def test_missing_lock_names_the_file(self):
        with self.assertRaises(SystemExit) as caught:
            site_lock.check('me')
        message = str(caught.exception)
        self.assertIn('World lock not held by me: None (no file at ', message)
        self.assertIn(str(self.lock), message)

    def test_child_with_a_different_lock_file_is_told_the_paths(self):
        site_lock.claim('me', 'task')
        other = self.lock.parent / 'other-lock.json'
        other.write_text('{}\n', encoding='utf-8')
        with mock.patch.dict(os.environ, {'SITE_LOCK_FILE': str(other)}):
            with self.assertRaisesRegex(SystemExit, 'Pass the same --world'):
                site_lock.check('me')
        self.assertEqual(site_lock.read()['owner'], 'me')

    def test_failing_command_still_releases_and_returns_its_status(self):
        self.assertEqual(site_lock.run('me', 'task', [PY, '-c', 'raise SystemExit(7)']), 7)
        self.assertFalse(self.lock.exists())

    def test_interrupt_releases(self):
        with mock.patch('site_lock.subprocess.Popen', side_effect=KeyboardInterrupt):
            self.assertEqual(site_lock.run('me', 'task', ['x']), 130)
        self.assertFalse(self.lock.exists())

    def test_unexpected_error_releases_and_propagates(self):
        with mock.patch('site_lock.subprocess.Popen', side_effect=FileNotFoundError('nope')):
            with self.assertRaises(FileNotFoundError):
                site_lock.run('me', 'task', ['nope'])
        self.assertFalse(self.lock.exists())

    def test_permission_denied_cleanup_still_releases_and_preserves_exit_status(self):
        for failed_signal in (0, site_lock.signal.SIGTERM, site_lock.signal.SIGKILL):
            with self.subTest(signal=failed_signal):
                def killpg(pid, sig):
                    if sig == failed_signal:
                        raise PermissionError('macOS process group exited')
                    if sig == 0:
                        raise ProcessLookupError()
                with mock.patch('site_lock.os.killpg', side_effect=killpg):
                    self.assertEqual(site_lock.run('me', 'task', [PY, '-c', 'raise SystemExit(7)']), 7)
                self.assertFalse(self.lock.exists())

    def test_unexpected_cleanup_error_still_releases(self):
        with mock.patch('site_lock.os.killpg', side_effect=RuntimeError('cleanup failed')):
            with self.assertRaisesRegex(RuntimeError, 'cleanup failed'):
                site_lock.run('me', 'task', [PY, '-c', 'pass'])
        self.assertFalse(self.lock.exists())

    def test_refused_claim_runs_nothing_and_leaves_other_lock(self):
        site_lock.claim('other', 'theirs')
        with mock.patch('site_lock.subprocess.Popen') as sp:
            with self.assertRaises(SystemExit):
                site_lock.run('me', 'task', ['x'])
        sp.assert_not_called()
        self.assertEqual(site_lock.read()['owner'], 'other')

    def test_empty_command_refused_without_claiming(self):
        with self.assertRaises(SystemExit):
            site_lock.run('me', 'task', [])
        self.assertFalse(self.lock.exists())

    def test_termination_stops_child_before_releasing_lock(self):
        import os
        import signal
        import subprocess
        import time
        import script_env
        ready = self.lock.parent / 'ready'
        observed = self.lock.parent / 'terminated'
        child = ("import os,signal,time; from pathlib import Path; "
                 f"signal.signal(signal.SIGTERM, lambda *args: (Path({str(observed)!r}).write_text(str(Path({str(self.lock)!r}).exists())), exit(0))); "
                 f"Path({str(ready)!r}).write_text(str(os.getpid())); time.sleep(30)")
        code = ("import sys; from pathlib import Path; "
                f"sys.path.insert(0,{str(script_env.TOOL_ROOT / 'scripts')!r}); "
                "import script_env; script_env.ensure_import_paths(); import site_lock; "
                f"site_lock.LOCK=Path({str(self.lock)!r}); "
                f"raise SystemExit(site_lock.run('me','test',[sys.executable,'-c',{child!r}]))")
        process = subprocess.Popen([PY, '-c', code])
        try:
            deadline = time.monotonic() + 5
            while not ready.exists() and time.monotonic() < deadline:
                time.sleep(.01)
            self.assertTrue(ready.exists(), 'child did not start')
            process.terminate()
            process.wait(timeout=5)
            self.assertTrue(observed.exists(), 'child outlived lock owner')
            self.assertEqual(observed.read_text(), 'True')
            self.assertFalse(self.lock.exists())
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
            if ready.exists():
                try: os.kill(int(ready.read_text()), signal.SIGKILL)
                except ProcessLookupError: pass

    def test_killed_worker_stops_grandchild_before_releasing_lock(self):
        import os
        import signal
        import subprocess
        import time
        import script_env
        ready = self.lock.parent / 'grandchild-ready'
        worker_pid = self.lock.parent / 'worker-pid'
        observed = self.lock.parent / 'grandchild-terminated'
        child = ("import os,signal,time; from pathlib import Path; "
                 f"signal.signal(signal.SIGTERM, lambda *args: (Path({str(observed)!r}).write_text(str(Path({str(self.lock)!r}).exists())), exit(0))); "
                 f"Path({str(ready)!r}).write_text(str(os.getpid())); time.sleep(30)")
        worker = ("import os,subprocess,sys,time; from pathlib import Path; "
                  f"Path({str(worker_pid)!r}).write_text(str(os.getpid())); "
                  f"subprocess.Popen([sys.executable,'-c',{child!r}]); time.sleep(30)")
        code = ("import sys; from pathlib import Path; "
                f"sys.path.insert(0,{str(script_env.TOOL_ROOT / 'scripts')!r}); "
                "import script_env; script_env.ensure_import_paths(); import site_lock; "
                f"site_lock.LOCK=Path({str(self.lock)!r}); "
                f"raise SystemExit(site_lock.run('me','test',[sys.executable,'-c',{worker!r}]))")
        process = subprocess.Popen([PY, '-c', code])
        try:
            deadline = time.monotonic() + 5
            while not ready.exists() and time.monotonic() < deadline:
                time.sleep(.01)
            self.assertTrue(ready.exists(), 'grandchild did not start')
            self.assertIsNone(process.poll(), 'lock owner must remain running')
            os.kill(int(worker_pid.read_text()), signal.SIGKILL)
            self.assertEqual(process.wait(timeout=10), 128 + signal.SIGKILL)
            # The descendant records the lock at termination. PID existence is
            # unsuitable here because an exited orphan can remain a zombie.
            self.assertTrue(observed.exists(), 'grandchild outlived lock owner')
            self.assertEqual(observed.read_text(), 'True')
            self.assertFalse(self.lock.exists())
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
            if worker_pid.exists():
                try: os.killpg(int(worker_pid.read_text()), signal.SIGKILL)
                except ProcessLookupError: pass

    def test_cli_requires_double_dash(self):
        with mock.patch.object(sys, 'argv', ['site_lock.py', 'run', 'me', 'task', 'x']):
            self.assertEqual(site_lock.main(), 2)
        self.assertFalse(self.lock.exists())

    def _record(self):
        return json.loads(self.budget.read_text().strip())

    def test_without_budget_writes_no_record(self):
        self.assertEqual(site_lock.run('me', 'task', [PY, '-c', 'pass']), 0)
        self.assertFalse(self.budget.exists())
        self.assertFalse(self.lock.exists())

    def test_under_budget_finishes_untouched_and_records_ok(self):
        seen = self.lock.parent / 'seen'
        code = f'open({str(seen)!r},"w").write("done")'
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = site_lock.run('me', 'trees', [PY, '-c', code], budget_min=0.05, cell='46,-46')
        self.assertEqual(rc, 0)
        self.assertEqual(seen.read_text(), 'done')
        self.assertNotIn('OVER-BUDGET', buf.getvalue())
        self.assertFalse(self.lock.exists())
        rec = self._record()
        self.assertEqual(rec['verdict'], 'ok')
        self.assertEqual(rec['cell'], '46,-46')
        self.assertEqual(rec['exit'], 0)
        self.assertLess(rec['elapsed_sec'], 3)

    def test_over_budget_flags_once_then_lets_the_command_finish(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = site_lock.run(
                'me', 'trees', [PY, '-c', 'import time; time.sleep(1.0)'],
                budget_min=0.4 / 60, kill_factor=10, cell='46,-46')
        self.assertEqual(rc, 0)
        self.assertEqual(buf.getvalue().count('OVER-BUDGET'), 1)
        self.assertRegex(buf.getvalue(), r'OVER-BUDGET owner=me task=trees elapsed=\d+\.\d+s')
        self.assertFalse(self.lock.exists())
        rec = self._record()
        self.assertEqual(rec['verdict'], 'over-budget')
        self.assertEqual(rec['exit'], 0)
        self.assertGreaterEqual(rec['elapsed_sec'], 0.4)

    def test_budget_kills_at_the_factor_releases_and_records(self):
        import os
        pidfile = self.lock.parent / 'pid'
        code = ('import os,time; from pathlib import Path; '
                f'Path({str(pidfile)!r}).write_text(str(os.getpid())); time.sleep(30)')
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = site_lock.run(
                'me', 'trees', [PY, '-c', code],
                budget_min=0.5 / 60, kill_factor=1.5, cell='63,-45')
        self.assertEqual(rc, 124)
        self.assertEqual(buf.getvalue().count('OVER-BUDGET'), 1)
        self.assertIn('owner=me', buf.getvalue())
        self.assertIn('task=trees', buf.getvalue())
        self.assertFalse(self.lock.exists())
        self.assertTrue(pidfile.exists(), 'command never started')
        with self.assertRaises(ProcessLookupError):
            os.kill(int(pidfile.read_text()), 0)
        rec = self._record()
        self.assertEqual(rec['verdict'], 'killed')
        self.assertEqual(rec['exit'], 124)
        self.assertEqual(rec['cell'], '63,-45')
        self.assertGreaterEqual(rec['elapsed_sec'], 0.5)

    def test_cli_budget_flags_record_an_under_budget_run(self):
        argv = ['site_lock.py', 'run', 'me', 'trees', '--cell', '1,-2',
                '--budget-min', '0.05', '--kill-factor', '2', '--', PY, '-c', 'pass']
        with mock.patch.object(sys, 'argv', argv):
            self.assertEqual(site_lock.main(), 0)
        rec = self._record()
        self.assertEqual(rec['verdict'], 'ok')
        self.assertEqual(rec['cell'], '1,-2')
        self.assertEqual(rec['budget_min'], 0.05)
        self.assertFalse(self.lock.exists())

    def test_cli_rejects_a_bad_budget(self):
        argv = ['site_lock.py', 'run', 'me', 'trees', '--budget-min', '0', '--', PY, '-c', 'pass']
        with mock.patch.object(sys, 'argv', argv):
            self.assertEqual(site_lock.main(), 2)
        self.assertFalse(self.lock.exists())
        self.assertFalse(self.budget.exists())


class AtomicClaimTest(unittest.TestCase):
    """Two claimants at once, and a run nested inside another, with LOCK in a temp directory."""

    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.lock = Path(t.name) / 'LOCK.json'
        p = mock.patch.object(site_lock, 'LOCK', self.lock)
        p.start()
        self.addCleanup(p.stop)

    def test_two_concurrent_claimants_get_one_winner(self):
        write = site_lock.write_json

        def slow_write(path, value):
            time.sleep(0.2)     # holds open the gap between the read and the write
            write(path, value)

        start = threading.Barrier(2)
        won, refused = [], []

        def claimant(owner):
            start.wait()
            try:
                site_lock.claim(owner, 'task')
                won.append(owner)
            except SystemExit as exc:
                refused.append(str(exc))

        with mock.patch.object(site_lock, 'write_json', slow_write):
            threads = [threading.Thread(target=claimant, args=(name,)) for name in ('a', 'b')]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=10)
        self.assertEqual(len(won), 1, won)
        self.assertEqual(len(refused), 1, refused)
        self.assertIn(f'Held by {won[0]} ', refused[0])
        self.assertEqual(site_lock.read()['owner'], won[0])

    def test_nested_run_of_the_same_owner_leaves_the_outer_lock_held(self):
        site_lock.claim('me', 'sequence')
        inherited = {'SITE_OWNER': 'me', 'SITE_LOCK_FILE': str(self.lock.resolve())}
        with mock.patch.dict(os.environ, inherited):
            self.assertEqual(site_lock.run('me', 'step', [PY, '-c', 'pass']), 0)
        self.assertEqual(site_lock.read()['task'], 'sequence')

    def test_clear_stale_keeps_a_fresh_claim(self):
        site_lock.claim('me', 'task')
        site_lock.clear_stale()
        self.assertEqual(site_lock.read()['owner'], 'me')
        with mock.patch.object(site_lock, 'STALE_MIN', 0):
            site_lock.clear_stale()
        self.assertIsNone(site_lock.read())

    def test_corrupt_lock_fails_safe_with_its_path(self):
        self.lock.write_text('{broken', encoding='utf-8')
        with self.assertRaisesRegex(SystemExit, r'Corrupt site lock at .*LOCK.json.*refusing'):
            site_lock.claim('me', 'task')
        self.assertEqual(self.lock.read_text(encoding='utf-8'), '{broken')

    def test_replace_restores_saved_evidence_only_for_the_current_owner(self):
        site_lock.claim('crashed-builder', 'apply trees')
        saved = site_lock.read()
        with mock.patch.object(site_lock, 'STALE_MIN', 0):
            site_lock.claim('site-recover', 'recover')
        site_lock.replace('site-recover', saved)
        self.assertEqual(site_lock.read(), saved)
        with self.assertRaisesRegex(SystemExit, 'no longer held by site-recover'):
            site_lock.replace('site-recover', None)
        self.assertEqual(site_lock.read(), saved)


if __name__ == '__main__':
    unittest.main()


class HoldTest(unittest.TestCase):
    """site_lock.hold: keep or take again a lock across the steps of one sequence (#458)."""

    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.lock = Path(t.name) / 'LOCK.json'
        p = mock.patch.object(site_lock, 'LOCK', self.lock)
        p.start()
        self.addCleanup(p.stop)

    def test_own_fresh_lock_is_kept_and_its_heartbeat_refreshed(self):
        site_lock.claim('me', 'task')
        before = site_lock.read()['heartbeat']
        with mock.patch('site_lock.time.time', return_value=before + 60):
            self.assertEqual(site_lock.hold('me', 'task'), 'held')
        self.assertEqual(site_lock.read()['heartbeat'], before + 60)

    def test_missing_lock_is_claimed_again(self):
        self.assertEqual(site_lock.hold('me', 'task'), 'reclaimed')
        self.assertEqual(site_lock.read()['owner'], 'me')

    def test_stale_lock_of_the_same_owner_is_claimed_again(self):
        site_lock.claim('me', 'task')
        with mock.patch('site_lock.time.time', return_value=site_lock.read()['heartbeat'] + site_lock.STALE_MIN * 60 + 1):
            self.assertEqual(site_lock.hold('me', 'task'), 'reclaimed')

    def test_fresh_lock_of_another_owner_is_never_taken(self):
        site_lock.claim('other', 'their task')
        with self.assertRaisesRegex(SystemExit, 'Held by other'):
            site_lock.hold('me', 'task')
        self.assertEqual(site_lock.read()['owner'], 'other')
