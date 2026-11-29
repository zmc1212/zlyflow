"""Agent catalogs and per-task model choices, without inference or publishing."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from fastapi.testclient import TestClient

from backend.app.drama import model_catalog
from backend.app.drama.api import register
from backend.app.drama.codex_client import CodexClient
from backend.app.drama.library import Library
from backend.app.drama.runner import WorkflowRunner
from backend.app.standalone.api import create_app


class ModelCase(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.project = self.base / 'workspace/01_剧集项目/模型测试'
        for episode in ['S01E01', 'S01E02']:
            (self.project / f'02_分集制作/{episode}').mkdir(parents=True)
        self.skill = self.base / 'SKILL.md'
        self.skill.write_text('Fixture only.', encoding='utf-8')
        self.library = Library(self.base / 'data')
        self.pid = self.library.set_workspace(str(self.base / 'workspace'))['projects'][0]['id']
        self.runner = WorkflowRunner(self.library)
        self.runner.save_settings({'codexExe': sys.executable, 'skillPath': str(self.skill), 'model': 'global-model'})
        self.fixture = Path(__file__).parent / 'fixtures/codex_app_server.py'
        self.calls = []

    def client(self, argv, cwd, stderr, on_event, on_request):
        instance = CodexClient([sys.executable, str(self.fixture), '--permissions', '--models'], cwd, stderr, on_event, on_request)
        request = instance.request
        instance.request = lambda method, params, **kw: (self.calls.append((method, params.copy())), request(method, params, **kw))[1]
        return instance

    def codebuddy_cli(self, help_text, calls):
        directory = self.base / 'codebuddy cli'
        directory.mkdir()
        script = directory / 'help_fixture.py'
        script.write_text('import json, sys\n'
                          f'open({str(calls)!r}, "w", encoding="utf-8").write(json.dumps(sys.argv[1:]))\n'
                          f'sys.stdout.write({help_text!r})\n', encoding='utf-8')
        if os.name == 'nt':
            executable = directory / 'codebuddy.cmd'
            executable.write_text(f'@echo off\r\n"{sys.executable}" "{script}" %*\r\n', encoding='utf-8')
        else:
            executable = directory / 'codebuddy'
            executable.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n', encoding='utf-8')
            executable.chmod(0o755)
        return executable

    def configure_codebuddy(self, executable):
        self.runner.save_settings({'agentId': 'codebuddy', 'skillPath': str(self.skill), 'model': '',
            'agentConfigs': {'codebuddy': {'executable': str(executable), 'args': ['--acp'], 'model': ''}}})

    def wait_for_end(self, identifier):
        until = time.monotonic() + 6
        while time.monotonic() < until:
            if not self.runner.has_active_work():
                task = self.runner.get(identifier)
                self.assertEqual(task['status'], 'completed', task['message'])
                return task
            time.sleep(.01)
        self.fail('Local protocol fixture did not finish')

    def test_catalog_pages_use_inference_ids_and_never_create_a_thread(self):
        before = self.library.config_path.read_bytes()
        with patch('backend.app.drama.model_catalog.CodexClient', side_effect=self.client):
            catalog = self.runner.models()
        self.assertEqual(catalog['agentId'], 'codex')
        self.assertEqual([item['id'] for item in catalog['models']], ['gpt-6.1-terra', 'provider/custom-model'])
        self.assertTrue(catalog['models'][0]['isDefault'])
        self.assertEqual([method for method, _ in self.calls], ['initialize', 'model/list', 'model/list'])
        self.assertEqual(self.calls[-1][1]['cursor'], 'fixture-next')
        self.assertEqual(self.library.config_path.read_bytes(), before)
        self.assertEqual(self.runner.list_tasks(), [])

    def test_catalog_failure_closes_process_and_can_be_retried(self):
        client = MagicMock()
        client.request.side_effect = [{}, {'data': [], 'nextCursor': 'repeat'}, {'data': [], 'nextCursor': 'repeat'}]
        with patch('backend.app.drama.model_catalog.CodexClient', return_value=client):
            with self.assertRaisesRegex(ValueError, '分页游标'):
                self.runner.models()
        client.close.assert_called_once()
        with patch('backend.app.drama.model_catalog.CodexClient', side_effect=self.client):
            self.assertEqual(len(self.runner.models()['models']), 2)

    def test_catalogs_are_scoped_to_the_agent(self):
        descriptor = {'id': 'other-agent', 'name': 'Other agent'}
        with patch.dict(model_catalog.AGENTS, {'other-agent': descriptor}), patch.dict(
                model_catalog.CATALOG_LOADERS, {'other-agent': lambda *_: {'models': [{'id': 'different/model'}]}}):
            self.assertEqual(self.runner.models('other-agent')['models'], [{'id': 'different/model'}])
        with self.assertRaisesRegex(ValueError, '尚未接入'):
            self.runner.models('missing-agent')

    def test_codebuddy_catalog_reads_cli_help_without_an_acp_session(self):
        calls = self.base / 'codebuddy-calls.json'
        help_text = ('  --model <model>  Model for the current session. Please provide the model ID. '
                     'Currently supported: (hy4std, glm-5.4,\n    deepseek-v4.1-flash, glm-5.4)\n')
        executable = self.codebuddy_cli(help_text, calls)
        self.configure_codebuddy(executable)
        catalog = self.runner.models('codebuddy')
        self.assertEqual(catalog['agentId'], 'codebuddy')
        self.assertEqual([item['id'] for item in catalog['models']], ['hy4std', 'glm-5.4', 'deepseek-v4.1-flash'])
        self.assertTrue(catalog['notice'])
        self.assertEqual(json.loads(calls.read_text(encoding='utf-8')), ['--help'])

    def test_codebuddy_catalog_falls_back_to_manual_when_help_has_no_models(self):
        executable = self.codebuddy_cli('Usage: codebuddy [options]\n', self.base / 'codebuddy-calls.json')
        self.configure_codebuddy(executable)
        with self.assertRaisesRegex(ValueError, '帮助中没有支持的模型列表'):
            self.runner.models('codebuddy')

    def test_per_task_model_and_resume_do_not_change_global_settings(self):
        before = self.library.config_path.read_bytes()
        with patch('backend.app.drama.runner.CodexClient', side_effect=self.client):
            task = self.runner.start(self.pid, 'S01E01', 'v001', 'review', '', 'codex', 'gpt-6.1-terra')
            first = self.wait_for_end(task['id'])
            self.assertEqual(first['model'], 'gpt-6.1-terra')
            self.runner.resume(task['id'], '')
            second = self.wait_for_end(task['id'])
            self.runner.resume(task['id'], '', 'provider/custom-model')
            third = self.wait_for_end(task['id'])
        self.assertEqual(first['sessionId'], third['sessionId'])
        self.assertEqual(second['model'], 'gpt-6.1-terra')
        self.assertEqual(third['model'], 'provider/custom-model')
        self.assertEqual([params['model'] for method, params in self.calls if method == 'turn/start'],
                         ['gpt-6.1-terra', 'gpt-6.1-terra', 'provider/custom-model'])
        self.assertEqual(sum(method == 'thread/start' for method, _ in self.calls), 1)
        self.assertEqual(self.library.config_path.read_bytes(), before)

    def test_empty_model_uses_and_pins_executor_default(self):
        with patch('backend.app.drama.runner.CodexClient', side_effect=self.client):
            task = self.runner.start(self.pid, 'S01E01', 'v001', 'review', '', model='')
            first = self.wait_for_end(task['id'])
            self.runner.save_settings({'codexExe': sys.executable, 'skillPath': str(self.skill), 'model': 'changed-default'})
            self.runner.resume(task['id'], '')
            second = self.wait_for_end(task['id'])
        self.assertEqual(first['model'], 'fixture-default-model')
        self.assertEqual(second['model'], 'fixture-default-model')
        self.assertNotIn('model', next(params for method, params in self.calls if method == 'thread/start'))
        self.assertEqual(next(params for method, params in self.calls if method == 'thread/resume')['model'], 'fixture-default-model')

    def test_automatic_publication_keeps_model_after_global_default_changes(self):
        def client(argv, cwd, stderr, on_event, on_request):
            instance = CodexClient([sys.executable, str(self.fixture), '--publish-stages', '--models'],
                                   cwd, stderr, on_event, on_request)
            request = instance.request

            def record(method, params, **kwargs):
                self.calls.append((method, params.copy()))
                if method == 'thread/start':
                    self.runner.save_settings({'codexExe': sys.executable, 'skillPath': str(self.skill), 'model': 'new-global-default'})
                return request(method, params, **kwargs)

            instance.request = record
            return instance

        with patch('backend.app.drama.runner.CodexClient', side_effect=client):
            task = self.runner.start(self.pid, 'S01E01', 'v001', 'publish', '', model='gpt-6.1-terra')
            finished = self.wait_for_end(task['id'])
        self.assertEqual(finished['publishQueue']['state'], 'done')
        self.assertEqual(finished['model'], 'gpt-6.1-terra')
        self.assertEqual(self.runner.settings()['model'], 'new-global-default')
        self.assertEqual([params['model'] for method, params in self.calls if method == 'turn/start'],
                         ['gpt-6.1-terra', 'gpt-6.1-terra'])
        self.assertEqual(sum(method == 'thread/start' for method, _ in self.calls), 1)

    def test_api_old_clients_defaults_overrides_and_invalid_agent(self):
        app = create_app(data_dir=self.base / 'api-data', configure_app=register)
        self.addCleanup(app.state.engine.close)
        runner = app.state.drama_runner
        with TestClient(app, base_url='http://127.0.0.1') as client, patch.object(runner, '_launch'):
            client.put('/api/drama/workspace', json={'path': str(self.base / 'workspace')})
            settings = {'codexExe': sys.executable, 'skillPath': str(self.skill), 'model': 'saved-model'}
            response = client.put('/api/drama/ai/settings', json=settings)
            self.assertEqual(response.json()['agentId'], 'codex')
            self.assertTrue(response.json()['modelSelectionSupported'])
            with patch('backend.app.drama.model_catalog.CodexClient', side_effect=self.client):
                catalog = client.post('/api/drama/ai/models', json={'agentId': 'codex'})
            self.assertEqual(catalog.status_code, 200)
            self.assertEqual(catalog.json()['models'][0]['id'], 'gpt-6.1-terra')
            payload = {'projectId': self.pid, 'episode': 'S01E01', 'version': 'v001'}
            old = client.post('/api/drama/ai/tasks', json=payload)
            self.assertEqual(old.status_code, 201)
            self.assertEqual(old.json()['model'], 'saved-model')
            payload.update(episode='S01E02', agentId='codex', model='gpt-6.1-terra')
            task = client.post('/api/drama/ai/tasks', json=payload).json()
            self.assertEqual(task['settings']['model'], 'gpt-6.1-terra')
            task.update(status='completed', sessionId='original-session')
            runner._save(task)
            resumed = client.post(f'/api/drama/ai/tasks/{task["id"]}/resume', json={'model': 'custom-next'})
            self.assertEqual(resumed.json()['model'], 'custom-next')
            self.assertEqual(resumed.json()['sessionId'], 'original-session')
            self.assertEqual(client.get('/api/drama/ai/settings').json()['model'], 'saved-model')
            payload['agentId'] = 'not-installed'
            self.assertEqual(client.post('/api/drama/ai/tasks', json=payload).status_code, 400)
            self.assertEqual(client.post('/api/drama/ai/models', json={'agentId': 'not-installed'}).status_code, 400)
            payload.update(agentId='codex', model='x' * 256)
            self.assertEqual(client.post('/api/drama/ai/tasks', json=payload).status_code, 422)


if __name__ == '__main__':
    unittest.main()
