"""Audit metadata uses temporary transcripts/worlds; no live evidence or model calls."""
from contextlib import redirect_stderr, redirect_stdout
import base64
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from script_env import TOOL_ROOT
import script_env
import step_log
import step_log_audit as audit
import step_log_transcript as hooks


class AuditTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.worlds = self.base / 'worlds'
        self.root = self.worlds / 'fixture'
        self.root.mkdir(parents=True)
        self.path = self.base / 'agent.jsonl'
        self.payload = {'hook_event_name': 'SubagentStop', 'agent_type': 'builder',
                        'agent_id': 'agent', 'session_id': 'session',
                        'agent_transcript_path': str(self.path), 'cwd': str(self.base)}
        self.usage = dict(zip(hooks.TOKEN_FIELDS, (2, 30, 100, 4)))
        self.image_bytes = b'\x89PNG\r\nsynthetic image\x00\xff'
        self.encoded = base64.b64encode(self.image_bytes).decode()
        self.image = {'type': 'image', 'source': {'type': 'base64', 'media_type': 'image/png',
                                               'data': self.encoded}}

    def assistant(self, mid='m1', tools=None, usage=True):
        message = {'id': mid, 'model': 'native-sonnet', 'content': tools or [],
                   'stop_reason': 'tool_use'}
        if usage:
            message['usage'] = self.usage
        return {'type': 'assistant', 'timestamp': '2026-01-01T00:00:00Z',
                'cwd': str(self.base), 'message': message}

    def tool(self, tid='tool', command=None):
        return {'type': 'tool_use', 'id': tid, 'name': 'Bash', 'input': {'command': command or
                'python3 scripts/ground_layer.py --world fixture --cell 3,-4'}}

    def result(self, tid='tool', content=None):
        return {'type': 'user', 'timestamp': '2026-01-01T00:00:01Z', 'message': {
            'content': [{'type': 'tool_result', 'tool_use_id': tid,
                         'content': content if content is not None else [self.image]}]}}

    def write(self, records):
        self.path.write_text(''.join(json.dumps(row) + '\n' for row in records))

    def ingest(self):
        with mock.patch.object(step_log, 'heavy_processes', return_value=0):
            ingestion = hooks.record_hook(self.payload, worlds_dir=self.worlds)
        return ingestion, audit.write_audit(ingestion)

    def details(self):
        return [(path, json.loads(line)) for path in sorted((self.root / 'steplog').rglob('*.llm.jsonl'))
                for line in path.read_text().splitlines()]

    def enable(self):
        audit.set_level(self.root, 'audit')

    def test_brief_is_default_and_emits_no_detail_or_setting(self):
        self.assertEqual(audit.get_level(self.root), 'brief')
        self.assertFalse((self.root / 'steplog').exists())
        self.write([self.assistant(tools=[self.tool()]), self.result()])
        result, written = self.ingest()
        self.assertEqual((result.written, written), (['m1'], 0))
        self.assertFalse((self.root / 'config/step-log.json').exists())
        self.assertEqual(self.details(), [])
        summary = list(hooks._log_rows(self.root))[0][1]
        self.assertEqual(summary['type'], 'llm')
        self.assertNotIn('tools', summary)
        self.assertNotIn('images', summary)

    def test_audit_native_turn_tools_result_sizes_images_and_no_payload(self):
        self.enable()
        result_record = self.result(content=[{'type': 'text', 'text': 'é'}, self.image])
        self.write([self.assistant(tools=[self.tool('tool'), self.tool('two')]),
                    self.assistant(tools=[self.tool('tool')]), result_record,
                    self.result('two', 'second result'), self.assistant('m2')])
        _, count = self.ingest()
        self.assertEqual(count, 2)
        rows = [row for _, row in self.details()]
        self.assertEqual([row['turn'] for row in rows], [1, 2])
        row = rows[0]
        self.assertEqual(row['model'], 'native-sonnet')
        self.assertEqual(row['stop_reason'], 'tool_use')
        self.assertEqual(row['actor'], 'builder')
        for key, value in self.usage.items():
            self.assertEqual(row[key], value)
        self.assertEqual([t['id'] for t in row['tools']], ['tool', 'two'])
        expected_size = len(json.dumps(result_record['message']['content'], sort_keys=True,
                                     separators=(',', ':'), ensure_ascii=False).encode())
        self.assertEqual(row['tools'][0]['result_size_bytes'], expected_size)
        image, = row['images']
        self.assertEqual(image['sha256'], hashlib.sha256(self.image_bytes).hexdigest())
        self.assertEqual(image['size_bytes'], len(self.image_bytes))
        self.assertIsNone(image['source'])
        self.assertIn(str(self.path) + '#records/2/', image['location'])
        self.assertEqual(image['producing_command'], self.tool()['input']['command'])
        for path, _ in self.details():
            self.assertNotIn(self.encoded, path.read_text())
            self.assertNotIn('media_type', path.read_text())

    def test_inline_user_nested_image_data_url_and_attachment(self):
        self.enable()
        file = self.base / 'explicit.png'
        file.write_bytes(self.image_bytes)
        user = {'type': 'user', 'message': {'content': [self.image]}}
        attachment = {'type': 'attachment', 'attachment': {'type': 'image', 'filePath': str(file)}}
        data_url = {'type': 'image_url', 'image_url': {'url': 'data:image/png;base64,' + self.encoded}}
        self.write([user, attachment, self.assistant(tools=[self.tool()]),
                    self.result(content=[{'nested': [data_url]}])])
        self.ingest()
        row = self.details()[0][1]
        self.assertEqual(len(row['images']), 3)
        self.assertEqual([image['status'] for image in row['images']], ['embedded', 'file', 'embedded'])
        self.assertTrue(all(image['size_bytes'] == len(self.image_bytes) for image in row['images']))
        self.assertNotIn(self.encoded, json.dumps(row))

    def test_read_file_hint_and_explicit_relative_path(self):
        self.enable()
        file = self.base / 'image.png'
        file.write_bytes(self.image_bytes)
        read = {'type': 'tool_use', 'id': 'read', 'name': 'Read', 'input': {'file_path': str(file)}}
        path_image = {'type': 'image', 'source': {'type': 'file', 'path': 'image.png'}}
        self.write([self.assistant(tools=[read, self.tool()]), self.result('read'),
                    self.result(content=[path_image])])
        self.ingest()
        row = self.details()[0][1]
        self.assertEqual(row['tools'][0]['files_read'], [str(file)])
        self.assertEqual([image['source'] for image in row['images']], [str(file), 'image.png'])
        self.assertEqual([image['status'] for image in row['images']], ['embedded', 'file'])

    def test_malformed_and_missing_images_never_guess_measurements(self):
        self.enable()
        images = [{'type': 'image', 'source': {'type': 'base64', 'data': 'invalid!'}},
                  {'type': 'image', 'source': {'path': str(self.base / 'missing.png')}},
                  {'type': 'image_url', 'image_url': {'url': 'https://example.invalid/image.png'}},
                  {'type': 'image', 'source': []},
                  {'type': 'input_image', 'image_url': 'data:image/png,unsupported'}]
        self.write([self.assistant(tools=[self.tool()]), self.result(content=images)])
        with self.path.open('a') as stream:
            stream.write('{incomplete\n')
        self.ingest()
        row = self.details()[0][1]
        self.assertEqual([image['status'] for image in row['images']],
                         ['invalid-base64', 'missing-file', 'remote-unfetched', 'unsupported',
                          'unsupported-data-url'])
        self.assertTrue(all(image['sha256'] is None and image['size_bytes'] is None
                            for image in row['images']))
        self.assertNotIn('invalid!', json.dumps(row))

    def test_repeated_images_and_data_bearing_metadata_keep_only_references(self):
        self.enable()
        command = self.tool()['input']['command'] + ' data:image/png;base64,' + self.encoded
        first = self.result(content=[self.image, self.image])
        self.write([self.assistant(tools=[self.tool(command=command), self.tool('second')]),
                    first, first, self.result('second')])
        self.ingest()
        row = self.details()[0][1]
        self.assertEqual(len(row['images']), 3)
        self.assertNotIn(self.encoded, json.dumps(row))
        self.assertTrue(all(image['source'] is None for image in row['images']))
        self.assertTrue(all(image['sha256'] for image in row['images']))

    def test_malformed_assistant_fields_do_not_drop_other_calls(self):
        self.enable()
        malformed = self.assistant('malformed', tools=[{'type': 'tool_use', 'id': []}])
        malformed['message'].update(model=[], stop_reason={})
        malformed['cwd'] = []
        self.write([malformed, self.assistant(tools=[self.tool()]), self.result()])
        self.assertEqual(self.ingest()[1], 2)
        self.assertEqual(len(self.details()), 2)

    def test_replay_resume_and_copied_transcript_native_ids_are_global(self):
        self.enable()
        self.write([self.assistant(tools=[self.tool()]), self.result()])
        self.assertEqual(self.ingest()[1], 1)
        original = self.details()
        self.assertEqual(self.ingest()[1], 0)
        copied = self.base / 'copied.jsonl'
        copied.write_bytes(self.path.read_bytes())
        self.path = copied
        self.payload.update(agent_transcript_path=str(copied), session_id='resumed')
        self.assertEqual(self.ingest()[1], 0)
        self.assertEqual(self.details(), original)
        with copied.open('a') as stream:
            stream.write(json.dumps(self.assistant('m2')) + '\n')
        self.assertEqual(self.ingest()[1], 1)
        self.assertEqual([row['message_id'] for _, row in self.details()], ['m1', 'm2'])

    def test_repairs_after_brief_append_even_after_roll_and_route_change(self):
        self.enable()
        self.write([self.assistant(tools=[self.tool()]), self.result()])
        with mock.patch.object(step_log, 'heavy_processes', return_value=0):
            ingestion = hooks.record_hook(self.payload, worlds_dir=self.worlds)
        step_log.roll_log(self.root, 'redo', 7, layer='ground', cell='3,-4')
        # Same message gains another explicit target: durable brief destination wins.
        self.write([self.assistant(tools=[self.tool(), self.tool('other',
                    'python3 scripts/trees_layer.py --world fixture --cell 3,-4')]), self.result()])
        result, count = self.ingest()
        self.assertEqual((result.written, count), ([], 1))
        path, row = self.details()[0]
        self.assertEqual(path.name, '3,-4.reset-7.llm.jsonl')
        self.assertEqual(path.parent.name, 'ground')
        self.assertEqual(row['message_id'], 'm1')
        self.assertEqual(audit.write_audit(ingestion), 0)

    def test_partial_detail_failure_repairs_remaining_rows_without_duplicates(self):
        self.enable()
        self.write([self.assistant(tools=[self.tool()]), self.result(), self.assistant('m2')])
        with mock.patch.object(step_log, 'heavy_processes', return_value=0):
            ingestion = hooks.record_hook(self.payload, worlds_dir=self.worlds)
        append = step_log._append
        attempts = 0

        def interrupted(path, row):
            nonlocal attempts
            attempts += 1
            if attempts == 2:
                raise OSError('synthetic interruption after first durable detail')
            append(path, row)

        with mock.patch.object(step_log, '_append', side_effect=interrupted):
            with self.assertRaises(OSError):
                audit.write_audit(ingestion)
        self.assertEqual(len(self.details()), 1)
        result, count = self.ingest()
        self.assertEqual((result.written, count), ([], 1))
        self.assertEqual([row['message_id'] for _, row in self.details()], ['m1', 'm2'])

    def test_roll_siblings_idempotently_and_leave_brief_only_rolls_unchanged(self):
        self.enable()
        self.write([self.assistant(tools=[self.tool()]), self.result()])
        self.ingest()
        for seq in (7, 7):
            step_log.roll_log(self.root, 'purge', seq, layer='ground', cell='3,-4')
        path, _ = self.details()[0]
        self.assertEqual(path.name, '3,-4.reset-7.llm.jsonl')
        self.assertEqual(self.ingest()[1], 0)
        step_log.roll_log(self.root, 'redo', 8, feature='empty')
        self.assertFalse(step_log.log_path(self.root, feature='empty').with_suffix('.llm.jsonl').exists())
        self.assertEqual(len(self.details()), 1)

    def test_pending_calls_are_metadata_never_extra_billable_rows(self):
        self.enable()
        self.write([self.assistant(tools=[self.tool()]),
                    self.assistant('streaming', tools=[self.tool('pending')], usage=False),
                    self.result('pending')])
        _, count = self.ingest()
        self.assertEqual(count, 1)
        row = self.details()[0][1]
        self.assertEqual(row['pending_tools'][0]['message_id'], 'streaming')
        self.assertEqual(len(row['images']), 1)
        self.assertIsNone(row['tools'][0]['result_size_bytes'])
        self.assertEqual(row['pending_tools'][0]['tools'][0]['result_size_bytes'],
                         audit._size(self.result('pending')['message']['content']))

    def test_level_cli_requires_world_and_rejects_bad_levels_without_writes(self):
        spec = importlib.util.spec_from_file_location('audit_step_log_cli', TOOL_ROOT / 'scripts/step_log.py')
        cli = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cli)
        with mock.patch.object(script_env, 'activate_world_from_args', return_value=self.root) as activate, \
                redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()):
            for argv in (['level', 'audit'], ['--world', 'fixture', 'level', 'bogus']):
                with self.assertRaises(SystemExit):
                    cli.main(argv)
            activate.assert_not_called()
            self.assertFalse((self.root / 'config/step-log.json').exists())
            self.assertEqual(cli.main(['--world', 'fixture', 'level', 'audit']), 0)
            self.assertEqual(audit.get_level(self.root), 'audit')
            cli.main(['--world=fixture', 'level'])
            cli.main(['--world', 'fixture', 'level', 'brief'])
            self.assertEqual(out.getvalue().splitlines(), ['audit', 'audit', 'brief'])
        with self.assertRaises(ValueError):
            audit.set_level(self.root, 'unknown')
        (self.root / 'config/step-log.json').write_text('malformed')
        self.assertEqual(audit.get_level(self.root), 'brief')

    def test_hook_copies_detail_synchronously(self):
        self.enable()
        self.write([self.assistant(tools=[self.tool()]), self.result()])
        spec = importlib.util.spec_from_file_location('audit_hook_cli', TOOL_ROOT / 'scripts/step_log_hook.py')
        cli = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cli)
        with mock.patch.object(cli.sys, 'stdin', io.StringIO(json.dumps(self.payload))), \
                mock.patch.object(cli.active_world, 'worlds_root', return_value=self.worlds), \
                redirect_stderr(io.StringIO()):
            result = cli.main([])
        self.assertEqual(result.written, ['m1'])
        self.assertEqual(len(self.details()), 1)

    def test_concurrent_copied_hooks_and_roll_keep_single_detail_and_summary(self):
        self.enable()
        self.write([self.assistant(tools=[self.tool()]), self.result()])
        copied = self.base / 'copied.jsonl'
        copied.write_bytes(self.path.read_bytes())
        code = ('import json,sys; from script_env import ensure_import_paths; ensure_import_paths(); '
                'from step_log_transcript import record_hook; '
                'from step_log_audit import write_audit; '
                'from step_log import roll_log; '
                'p=json.load(sys.stdin); '
                'write_audit(record_hook(p,worlds_dir=sys.argv[1])); '
                'roll_log(sys.argv[2],"redo",7,layer="ground",cell="3,-4")')
        workers = []
        for index in range(4):
            payload = {**self.payload, 'agent_transcript_path': str(copied if index % 2 else self.path)}
            workers.append((subprocess.Popen([sys.executable, '-c', code, str(self.worlds), str(self.root)],
                                             cwd=TOOL_ROOT / 'scripts', stdin=subprocess.PIPE,
                                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True), payload))
        for worker, payload in workers:
            worker.stdin.write(json.dumps(payload))
            worker.stdin.close()
        for worker, _ in workers:
            self.assertEqual(worker.wait(timeout=20), 0, worker.stderr.read())
            worker.stdout.close()
            worker.stderr.close()
        self.assertEqual(len(self.details()), 1)
        self.assertEqual(self.details()[0][0].name, '3,-4.reset-7.llm.jsonl')
        summaries = [row for _, row in hooks._log_rows(self.root) if row.get('type') == 'llm']
        self.assertEqual(sum(row['api_calls'] for row in summaries), 1)


if __name__ == '__main__':
    unittest.main()
