"""Transcript ingestion uses disposable worlds and no selected/live world."""
from __future__ import annotations

import importlib.util
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import active_world
from script_env import TOOL_ROOT
import step_log
import step_log_transcript as hooks


class TranscriptHookTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.worlds = self.base / 'worlds'
        self.root = self.worlds / 'fixture'
        self.root.mkdir(parents=True)
        self.cwd = self.base / 'tool'
        self.cwd.mkdir()
        self.path = self.base / 'agent.jsonl'
        self.argv = ['python3', 'scripts/ground_layer.py', '--world', 'fixture', '--cell', '3,-4']
        self.payload = {'hook_event_name': 'SubagentStop', 'session_id': 'session',
                        'agent_id': 'agent', 'agent_type': 'builder',
                        'agent_transcript_path': str(self.path), 'cwd': str(self.cwd)}
        self.usage = dict(zip(hooks.TOKEN_FIELDS, (2, 30, 100, 4)))

    def assistant(self, message_id='m1', content=None, model='sonnet', stamp=0, usage=True):
        message = {'id': message_id, 'model': model, 'content': content or [], 'stop_reason': 'tool_use'}
        if usage:
            message['usage'] = self.usage
        return {'type': 'assistant', 'timestamp': f'2026-01-01T00:00:0{stamp}Z',
                'cwd': str(self.cwd), 'message': message}

    def tool(self, tool_id='tool', argv=None):
        import shlex

        return {'type': 'tool_use', 'id': tool_id, 'name': 'Bash',
                'input': {'command': shlex.join(argv or self.argv)}}

    def tool_result(self, tool_id='tool', stamp=3):
        return {'type': 'user', 'timestamp': f'2026-01-01T00:00:0{stamp}Z', 'message': {
            'content': [{'type': 'tool_result', 'tool_use_id': tool_id, 'content': 'done'}]}}

    def write(self, rows, mode='w'):
        with self.path.open(mode) as stream:
            for row in rows:
                stream.write(json.dumps(row) + '\n')

    def ingest(self, **options):
        with mock.patch.object(step_log, 'heavy_processes', return_value=0):
            return hooks.record_hook(self.payload, worlds_dir=self.worlds, **options)

    def rows(self):
        return [row for _, row in hooks._log_rows(self.root)]

    def script(self, run_id='run', argv=None, **route):
        argv = argv or self.argv
        row = {'type': 'script', 'run_id': run_id, 'actor': 'human-or-unknown',
               'time': '2026-01-01T00:00:01Z', 'finished': '2026-01-01T00:00:02Z',
               'cwd': str(self.cwd),
               'command': [sys.executable, str(self.cwd / argv[1]), *argv[2:]]}
        step_log.append_row(self.root, row, **(route or {'layer': 'ground', 'cell': '3,-4'}))
        return row

    def test_split_records_count_once_and_keep_all_tools_and_results(self):
        self.write([self.assistant(content=[{'type': 'text', 'text': 'thinking'}]),
                    self.assistant(content=[self.tool('one')]),
                    self.assistant(content=[self.tool('two')]), self.tool_result('one'),
                    self.tool_result('two')])
        parsed = hooks.read_transcript(self.path)
        self.assertEqual(len(parsed.calls), 1)
        self.assertEqual(len(parsed.calls[0].content), 3)
        self.assertEqual(set(parsed.calls[0].results), {'one', 'two'})
        self.assertEqual(parsed.calls[0].usage, self.usage)

    def test_actor_and_delta_rows_are_append_only_and_resumable(self):
        original = self.script()
        self.write([self.assistant(content=[self.tool()]), self.tool_result()])
        result = self.ingest()
        self.assertEqual(result.written, ['m1'])
        self.assertEqual(result.actor_tags, 1)
        first = self.rows()
        self.assertEqual(first[0], {'schema': 1, **original})
        self.assertEqual(first[1]['input_tokens'], 2)
        self.assertEqual(first[2]['actor'], 'builder')
        self.assertEqual(self.ingest().written, [])
        self.assertEqual(self.rows(), first)
        self.write([self.assistant('m2', model='opus', stamp=4)], mode='a')
        resumed = self.ingest()
        self.assertEqual(resumed.transcript_id, result.transcript_id)
        self.assertEqual(resumed.written, ['m2'])
        llm = [row for row in self.rows() if row['type'] == 'llm']
        self.assertEqual([row['api_calls'] for row in llm], [1, 1])
        self.assertEqual([row['model'] for row in llm], ['sonnet', 'opus'])

    def test_changed_parent_session_does_not_recount_message_ids(self):
        self.write([self.assistant(content=[self.tool()])])
        original = self.ingest()
        self.assertEqual(original.written, ['m1'])
        first = self.rows()
        self.payload['session_id'] = 'resumed-session'
        resumed = self.ingest()
        self.assertNotEqual(resumed.transcript_id, original.transcript_id)
        self.assertEqual(resumed.written, [])
        self.assertEqual(self.rows(), first)
        self.write([self.assistant('m2')], mode='a')
        self.assertEqual(self.ingest().written, ['m2'])
        self.assertEqual(self.ingest().written, [])
        llm = [row for row in self.rows() if row['type'] == 'llm']
        self.assertEqual([row['message_ids'] for row in llm], [['m1'], ['m2']])

    def test_copied_transcript_does_not_recount_message_ids(self):
        self.write([self.assistant(content=[self.tool()])])
        original = self.ingest()
        self.assertEqual(original.written, ['m1'])
        first = self.rows()
        copied = self.base / 'copied-agent.jsonl'
        copied.write_bytes(self.path.read_bytes())
        self.path = copied
        self.payload['agent_transcript_path'] = str(copied)
        resumed = self.ingest()
        self.assertNotEqual(resumed.transcript_id, original.transcript_id)
        self.assertEqual(resumed.written, [])
        self.assertEqual(self.rows(), first)
        self.write([self.assistant('m2')], mode='a')
        self.assertEqual(self.ingest().written, ['m2'])
        self.assertEqual(self.ingest().written, [])
        llm = [row for row in self.rows() if row['type'] == 'llm']
        self.assertEqual([row['message_ids'] for row in llm], [['m1'], ['m2']])

    def test_rolled_history_is_seen_and_tag_targets_stable_run_id(self):
        self.script()
        step_log.roll_log(self.root, 'redo', 7, layer='ground', cell='3,-4')
        self.write([self.assistant(content=[self.tool()]), self.tool_result()])
        self.assertEqual(self.ingest().actor_tags, 1)
        step_log.roll_log(self.root, 'redo', 8, layer='ground', cell='3,-4')
        self.assertEqual(self.ingest().written, [])
        self.assertEqual(len([row for row in self.rows() if row['type'] == 'actor']), 1)

    def test_partial_missing_and_malformed_transcripts_do_not_lose_later_calls(self):
        self.assertEqual(self.ingest().written, [])
        self.write([self.assistant(content=[self.tool()])])
        with self.path.open('a') as stream:
            stream.write('{"type":"assistant"')
        self.assertEqual(self.ingest().written, ['m1'])
        self.write([self.assistant(content=[self.tool()]), self.assistant('m2')])
        self.assertEqual(self.ingest().written, ['m2'])

    def test_usage_free_partial_call_can_be_completed_later(self):
        self.write([self.assistant(content=[self.tool()], usage=False)])
        self.assertEqual(self.ingest().written, [])
        self.write([self.assistant()], mode='a')
        self.assertEqual(self.ingest().written, ['m1'])

    def test_no_world_and_quoted_example_commands_never_write(self):
        for argv in (['echo', *self.argv], ['python3', '-c', 'example --world fixture'],
                     ['python3', 'scripts/run_tests.py']):
            self.write([self.assistant(content=[self.tool(argv=argv)])])
            with mock.patch.object(active_world, 'world_root', side_effect=AssertionError('default')):
                self.assertEqual(self.ingest().written, [])
            self.assertFalse((self.root / 'steplog').exists())

    def test_explicit_world_logs_thinking_and_invalid_world_skips(self):
        self.write([self.assistant()])
        self.assertEqual(self.ingest(world='missing').written, [])
        self.assertEqual(self.ingest(world='../fixture').written, [])
        self.assertEqual(self.ingest(world='fixture', feature='house').written, ['m1'])
        self.assertTrue(step_log.log_path(self.root, feature='house').exists())

    def test_mixed_targets_fall_back_to_world_without_duplicate_tokens(self):
        argv = ['python3', 'scripts/trees_layer.py', '--world', 'fixture', '--cell', '3,-4']
        self.write([self.assistant(content=[self.tool(), self.tool('two', argv)])])
        self.ingest()
        rows = self.rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['api_calls'], 1)
        self.assertEqual(rows[0]['cache_read_input_tokens'], 100)
        self.assertTrue(step_log.log_path(self.root).exists())

    def test_multiple_worlds_are_not_guessed_or_duplicated(self):
        (self.worlds / 'other').mkdir()
        argv = [*self.argv]
        argv[3] = 'other'
        self.write([self.assistant(content=[self.tool(), self.tool('two', argv)])])
        self.assertEqual(self.ingest().written, [])
        self.assertEqual(self.ingest(world='fixture').written, [])
        self.assertFalse((self.root / 'steplog').exists())

    def test_invalid_or_conflicting_nested_world_flags_are_not_inherited(self):
        for argv in ([*self.argv[:3], 'missing', *self.argv[4:]],
                     [*self.argv, '--', 'python3', 'child.py', '--world', 'missing']):
            self.write([self.assistant(content=[self.tool('valid')]),
                        self.assistant('m2', content=[self.tool('invalid', argv)])])
            result = self.ingest()
            self.assertNotIn('m2', result.routes)
            self.assertNotIn('m2', self.ingest(world='fixture').routes)

    def test_later_split_tools_can_tag_scripts_without_recounting_call(self):
        self.script()
        self.write([self.assistant(content=[{'type': 'text', 'text': 'prefix'}])])
        self.assertEqual(self.ingest(world='fixture').written, ['m1'])
        self.write([self.assistant(content=[self.tool()]), self.tool_result()], mode='a')
        result = self.ingest()
        self.assertEqual(result.written, [])
        self.assertEqual(result.actor_tags, 1)
        self.assertEqual(len(result.transcript.calls[0].content), 2)

    def test_rolled_feature_names_keep_punctuation_and_encoding(self):
        path = self.root / 'steplog/feature/house.reset-special%2Fone.reset-7.jsonl'
        self.assertEqual(hooks._path_target(path), {'feature': 'house.reset-special/one'})

    def test_main_stop_scopes_human_turns_and_does_not_charge_later_reviews(self):
        self.payload = {**self.payload, 'hook_event_name': 'Stop', 'transcript_path': str(self.path)}
        self.write([{'type': 'user', 'message': {'content': 'build'}},
                    self.assistant(content=[self.tool()]), self.tool_result(),
                    self.assistant('m2', stamp=4),
                    {'type': 'user', 'message': {'content': 'review tool code'}},
                    self.assistant('m3', stamp=5)])
        result = self.ingest()
        self.assertEqual(result.written, ['m1', 'm2'])
        self.assertEqual(set(result.routes), {'m1', 'm2'})
        self.assertEqual(self.rows()[0]['actor'], 'orchestrator')
        self.assertIsNone(self.rows()[0]['agent_id'])

    def test_attribution_requires_command_cwd_and_completed_time_window(self):
        row = self.script()
        self.write([self.assistant(content=[self.tool()])])
        self.assertEqual(self.ingest().actor_tags, 0)
        self.write([self.tool_result()], mode='a')
        self.assertEqual(self.ingest().actor_tags, 1)
        command = hooks.commands(hooks.read_transcript(self.path))[0]
        self.assertFalse(hooks._matches({**row, 'cwd': str(self.base)}, command))
        self.assertFalse(hooks._matches({**row, 'finished': '2026-01-01T00:00:09Z'}, command))
        self.assertFalse(hooks._matches({**row, 'command': ['python3', 'other.py']}, command))

    def test_ambiguous_same_command_runs_are_left_unknown(self):
        self.script('first')
        self.script('second')
        self.write([self.assistant(content=[self.tool()]), self.tool_result()])
        self.assertEqual(self.ingest().actor_tags, 0)

    def test_competing_sibling_transcript_leaves_actor_unknown(self):
        self.script()
        directory = self.base / 'subagents'
        directory.mkdir()
        self.path = directory / 'agent-one.jsonl'
        self.payload['agent_transcript_path'] = str(self.path)
        self.write([self.assistant(content=[self.tool()]), self.tool_result()])
        (directory / 'agent-two.jsonl').write_text(self.path.read_text())
        self.assertEqual(self.ingest().actor_tags, 0)

    def test_incomplete_competing_sibling_tool_is_an_open_ended_window(self):
        self.script()
        directory = self.base / 'subagents'
        directory.mkdir()
        self.path = directory / 'agent-one.jsonl'
        self.payload['agent_transcript_path'] = str(self.path)
        self.write([self.assistant(content=[self.tool()]), self.tool_result()])
        other = directory / 'agent-two.jsonl'
        other.write_text(json.dumps(self.assistant(content=[self.tool('pending')])) + '\n')
        self.assertEqual(self.ingest().actor_tags, 0)
        other.write_text(json.dumps(self.assistant(content=[self.tool('pending')], usage=False)) + '\n')
        self.assertEqual(self.ingest().actor_tags, 0)

    def test_late_route_change_deduplicates_across_explicit_worlds(self):
        other = self.worlds / 'other'
        other.mkdir()
        argv = [*self.argv]
        argv[3] = 'other'
        self.write([self.assistant(), self.assistant('m2', content=[self.tool()])])
        self.assertEqual(self.ingest().written, ['m1', 'm2'])
        self.write([self.assistant(content=[self.tool('late', argv)]),
                    self.assistant('m3', content=[self.tool('new', argv)])], mode='a')
        self.assertEqual(self.ingest().written, ['m3'])
        rows = [row for root in (self.root, other) for _, row in hooks._log_rows(root)
                if row['type'] == 'llm']
        self.assertEqual(sum(row['api_calls'] for row in rows), 3)
        self.assertEqual(sum(row['message_ids'].count('m1') for row in rows), 1)

    def test_cd_prefix_and_nested_apply_children_match(self):
        import shlex

        child = self.argv
        outer = ['python3', 'scripts/site_apply.py', '--world', 'fixture', 'run', '--', *child]
        self.script('child')
        self.script('outer', outer)
        tool = self.tool(argv=outer)
        tool['input']['command'] = f'cd {shlex.quote(str(self.cwd))} && ' + tool['input']['command']
        self.write([self.assistant(content=[tool]), self.tool_result()])
        self.assertEqual(self.ingest().actor_tags, 2)

    def test_concurrent_hook_processes_append_each_call_and_actor_once(self):
        self.script()
        self.write([self.assistant(content=[self.tool()]), self.tool_result()])
        code = ('import json,sys; from script_env import ensure_import_paths; ensure_import_paths(); '
                'from step_log_transcript import record_hook; '
                'record_hook(json.load(sys.stdin),worlds_dir=sys.argv[1])')
        workers = [subprocess.Popen([sys.executable, '-c', code, str(self.worlds)],
                                   cwd=TOOL_ROOT / 'scripts', stdin=subprocess.PIPE,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                   for _ in range(3)]
        for worker in workers:
            worker.stdin.write(json.dumps(self.payload))
            worker.stdin.close()
        for worker in workers:
            self.assertEqual(worker.wait(timeout=20), 0, worker.stderr.read())
            worker.stdout.close()
            worker.stderr.close()
        self.assertEqual([row['type'] for row in self.rows()], ['script', 'llm', 'actor'])

    def test_cli_reports_unscoped_calls_and_uses_injected_world_catalogue(self):
        spec = importlib.util.spec_from_file_location('step_log_hook_cli', TOOL_ROOT / 'scripts/step_log_hook.py')
        cli = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cli)
        self.write([self.assistant()])
        stderr = io.StringIO()
        with mock.patch.object(cli.sys, 'stdin', io.StringIO(json.dumps(self.payload))), \
                mock.patch.object(cli.sys, 'stderr', stderr), \
                mock.patch.object(cli.active_world, 'worlds_root', return_value=self.worlds):
            cli.main([])
        self.assertIn('1 unscoped', stderr.getvalue())
        self.assertFalse((self.root / 'steplog').exists())

    def test_installed_hooks_are_synchronous_and_keep_commit_guard(self):
        settings = json.loads((TOOL_ROOT / '.claude/settings.json').read_text())['hooks']
        self.assertIn('git', settings['PreToolUse'][0]['hooks'][0]['command'])
        for event in ('Stop', 'SubagentStop'):
            hook = settings[event][0]['hooks'][0]
            self.assertEqual(hook['type'], 'command')
            self.assertIn('scripts/step_log_hook.py', hook['command'])
            self.assertNotIn('async', hook)


if __name__ == '__main__':
    unittest.main()
