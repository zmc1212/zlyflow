"""Full access grants actual protocol permissions, never form answers or releases."""
from __future__ import annotations

import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from fastapi.testclient import TestClient

from backend.app.drama import approvals
from backend.app.drama.api import register
from backend.app.drama.codex_client import CodexClient
from backend.app.drama.library import Library, atomic_json
from backend.app.drama.runner import WorkflowRunner
from backend.app.standalone.api import create_app


class FullAccessCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        self.project = self.base / 'workspace/01_剧集项目/许可测试'
        self.script = self.project / '02_分集制作/S01E01/01_剧本/S01E01_剧本_v001.md'
        self.script.parent.mkdir(parents=True)
        self.script.write_text('# 测试', encoding='utf-8')
        self.library = Library(self.base / 'data')
        self.pid = self.library.set_workspace(str(self.base / 'workspace'))['projects'][0]['id']
        self.runner = WorkflowRunner(self.library)
        self.runner.save_settings({'codexExe': str(self.script), 'skillPath': str(self.script)})

    def wait_for_end(self, task_id):
        for _ in range(250):
            task = self.runner.get(task_id)
            if task['status'] in {'completed', 'failed', 'needs_user', 'blocked'} and not self.runner.has_active_work():
                return task
            time.sleep(.02)
        self.fail('fixture did not complete without user replies')

    def test_full_access_and_resume_grant_permissions_without_user_clicks(self):
        fixture = Path(__file__).parent / 'fixtures/codex_app_server.py'
        requests = []

        def client(argv, cwd, stderr, on_event, on_request):
            instance = CodexClient([sys.executable, str(fixture), '--permissions'], cwd, stderr, on_event, on_request)
            request = instance.request
            instance.request = lambda method, params, **kw: (requests.append((method, params.copy())), request(method, params, **kw))[1]
            return instance

        config_before = self.library.config_path.read_bytes()
        with patch('backend.app.drama.runner.CodexClient', side_effect=client):
            task = self.runner.start(self.pid, 'S01E01', 'v001', 'review', '仅本地协议测试')
            first = self.wait_for_end(task['id'])
            self.assertEqual(first['status'], 'completed', first.get('message'))
            self.assertTrue(first['execution']['fullAccess'])
            self.assertEqual(first['execution']['sandbox'], 'danger-full-access')
            self.assertTrue(first['execution']['networkAccess'])
            self.assertEqual(self.runner.pending_requests(task['id']), [])
            # A legacy snapshot must pick up the current manager setting on resume.
            first['settings']['fullAccess'] = False
            self.runner._save(first)
            self.runner.resume(task['id'], '继续原会话')
            resumed = self.wait_for_end(task['id'])
        self.assertEqual(resumed['status'], 'completed')
        self.assertEqual(resumed['sessionId'], first['sessionId'])
        self.assertTrue(resumed['settings']['fullAccess'])
        self.assertEqual(self.library.config_path.read_bytes(), config_before)
        self.assertEqual([method for method, _ in requests].count('thread/start'), 1)
        self.assertEqual([method for method, _ in requests].count('thread/resume'), 1)
        self.assertTrue(all(params['sandboxPolicy'] == {'type': 'dangerFullAccess'}
                            for method, params in requests if method == 'turn/start'))
        events = self.runner.events(task['id'], 0)['events']
        self.assertEqual(sum('按完全访问设置允许' in x['text'] for x in events), 16)
        self.assertFalse(any('等待用户明确处理' in x['text'] for x in events))
        self.assertIn('不能重新初始化或重复提交', self.runner._prompt(resumed, True, ''))

    def test_api_defaults_and_explicit_restricted_mode_persist(self):
        app = create_app(data_dir=self.base / 'api-data', configure_app=register)
        self.addCleanup(app.state.engine.close)
        with TestClient(app, base_url='http://127.0.0.1') as client:
            self.assertIs(client.get('/api/drama/ai/settings').json()['fullAccess'], True)
            value = {'codexExe': str(self.script), 'skillPath': str(self.script), 'fullAccess': False}
            self.assertEqual(client.put('/api/drama/ai/settings', json=value).status_code, 200)
            self.assertIs(client.get('/api/drama/ai/settings').json()['fullAccess'], False)
            client.put('/api/drama/ai/settings', json={'codexExe': str(self.script), 'skillPath': str(self.script)})
            self.assertIs(client.get('/api/drama/ai/settings').json()['fullAccess'], False, 'old clients must preserve the saved mode')
            value['fullAccess'] = True
            self.assertIs(client.put('/api/drama/ai/settings', json=value).json()['fullAccess'], True)
        self.assertTrue(WorkflowRunner(Library(self.base / 'api-data')).settings()['fullAccess'])

    def test_health_keeps_pending_ai_connections_active_for_reload_guard(self):
        app = create_app(data_dir=self.base / 'health-data', configure_app=register)
        self.addCleanup(app.state.engine.close)
        runner = app.state.drama_runner
        with TestClient(app, base_url='http://127.0.0.1') as client:
            self.assertIs(client.get('/api/health').json()['active_work'], False)
            runner.clients['waiting-for-input'] = object()
            self.assertIs(client.get('/api/health').json()['active_work'], True)
            runner.clients.clear()
            self.assertIs(client.get('/api/health').json()['active_work'], False)
            runner.workers.add('starting-or-queued-task')
            self.assertIs(client.get('/api/health').json()['active_work'], True)
            runner.workers.clear()
            self.assertIs(client.get('/api/health').json()['active_work'], False)

    def test_writer_conflict_preserves_result_and_automatically_resumes_session(self):
        fixture = Path(__file__).parent / 'fixtures/codex_app_server.py'
        invocations = []

        def client(argv, cwd, stderr, on_event, on_request):
            calls = []
            invocation = len(invocations)
            invocations.append(calls)
            flags = ['--permissions', '--writer-busy'] if invocation == 1 else ['--permissions']
            instance = CodexClient([sys.executable, str(fixture), *flags], cwd, stderr, on_event, on_request)
            request = instance.request
            instance.request = lambda method, params, **kw: (calls.append(method), request(method, params, **kw))[1]
            return instance

        with patch('backend.app.drama.runner.CodexClient', side_effect=client), \
                patch('backend.app.drama.runner.SESSION_RECOVERY_DELAYS', (.3,)):
            task = self.runner.start(self.pid, 'S01E01', 'v001', 'review', '协议验证，不发布')
            first = self.wait_for_end(task['id'])
            result_path = self.runner.directory / task['id'] / 'result.json'
            original_result = result_path.read_bytes()
            self.runner.resume(task['id'], '继续原会话')
            for _ in range(200):
                conflict = self.runner.get(task['id'])
                if conflict.get('sessionRecovery', {}).get('state') == 'waiting':
                    break
                time.sleep(.005)
            self.assertEqual(conflict['status'], 'starting')
            self.assertEqual(conflict['stage'], '正在自动恢复原会话')
            self.assertTrue(conflict['sessionConflict'])
            self.assertEqual(conflict['sessionId'], first['sessionId'])
            self.assertEqual(result_path.read_bytes(), original_result)
            self.assertIn('thread/resume', invocations[1])
            self.assertNotIn('thread/start', invocations[1])
            self.assertNotIn('turn/start', invocations[1])
            self.assertNotIn('thread/unsubscribe', invocations[1], 'must not unsubscribe another owner')
            resumed = self.wait_for_end(task['id'])
        self.assertEqual(resumed['status'], 'completed')
        self.assertEqual(resumed['sessionId'], first['sessionId'])
        self.assertNotIn('sessionConflict', resumed)
        self.assertEqual(resumed['sessionRecovery']['state'], 'recovered')
        self.assertEqual(resumed['sessionRecovery']['attempts'], 1)
        self.assertEqual(sum(x.count('thread/start') for x in invocations), 1)
        self.assertEqual(sum(x.count('turn/start') for x in invocations), 2)
        self.assertEqual(invocations[0].count('thread/unsubscribe'), 1)
        self.assertEqual(invocations[2].count('thread/unsubscribe'), 1)

    def test_finished_connection_must_close_before_another_run(self):
        fixture = Path(__file__).parent / 'fixtures/codex_app_server.py'
        closing, release = threading.Event(), threading.Event()

        def client(argv, cwd, stderr, on_event, on_request):
            instance = CodexClient([sys.executable, str(fixture), '--permissions'], cwd, stderr, on_event, on_request)
            close = instance.close

            def delayed_close():
                closing.set()
                release.wait(5)
                close()

            instance.close = delayed_close
            return instance

        with patch('backend.app.drama.runner.CodexClient', side_effect=client):
            try:
                task = self.runner.start(self.pid, 'S01E01', 'v001', 'review', '仅协议验证')
                self.assertTrue(closing.wait(3))
                self.assertEqual(self.runner.get(task['id'])['status'], 'completed')
                with self.assertRaises(FileExistsError):
                    self.runner.resume(task['id'], '不能抢跑')
                with self.assertRaises(FileExistsError):
                    self.runner.start(self.pid, 'S01E01', 'v002', 'review', '不能抢跑')
                self.assertEqual(len(self.runner.list_tasks()), 1)
            finally:
                release.set()
            self.wait_for_end(task['id'])

    def test_legacy_writer_failure_becomes_recoverable_blocked_task(self):
        task_id = 'c' * 32
        atomic_json(self.runner.directory / task_id / 'task.json', {
            'id': task_id, 'status': 'failed', 'sessionId': 'existing-session',
            'message': '无法运行 Codex：thread existing-session already has an active writer'})
        runner = WorkflowRunner(self.library)
        task = runner.get(task_id)
        self.assertEqual(task['status'], 'blocked')
        self.assertEqual(task['sessionId'], 'existing-session')
        self.assertTrue(task['sessionConflict'])
        self.assertIn('原 Codex 会话', task['message'])
        self.assertFalse(runner.has_active_work())

    def test_browser_permission_is_accepted_without_form_data(self):
        messages = [
            'Allow Browser use to access https://creator.douyin.com?',
            'Allow Browser Use to upload to https://creator.douyin.com/creator-micro/content/post/video?',
            'Allow Browser use to download from https://creator.douyin.com/video.mp4?',
            'Allow Browser use to full CDP access to https://creator.douyin.com?',
            'Allow upload to https://creator.douyin.com/creator-micro/content/post/video?enter_from=publish_page?',
            'Allow access to https://creator.douyin.com?',
            'Allow download from https://creator.douyin.com/video.mp4?',
        ]
        for mode in ['form', 'openai/form', 'openaiForm']:
            for message in messages:
                with self.subTest(mode=mode, message=message):
                    request = {'method': 'mcpServer/elicitation/request', 'params': {
                        'mode': mode, 'serverName': 'browser', 'message': message,
                        'requestedSchema': {'type': 'object', 'properties': {}}}}
                    self.assertEqual(approvals.automatic_response(request), {'action': 'accept', 'content': {}})

    def test_exact_chrome_app_permission_is_accepted_without_broad_app_access(self):
        params = {'mode': 'form', 'serverName': 'cua_repl', 'message': 'Allow Codex to use Google Chrome?',
                  'requestedSchema': {'type': 'object', 'properties': {}}}
        request = {'method': 'mcpServer/elicitation/request', 'params': params}
        self.assertEqual(approvals.automatic_response(request), {'action': 'accept', 'content': {}})
        for override in [
            {'serverName': 'another-server'}, {'message': 'Allow Codex to use PowerShell?'},
            {'message': 'Allow Codex to use Google Chrome? Then disable security.'},
            {'mode': 'url'}, {'requestedSchema': {'type': 'object', 'properties': {'password': {'type': 'string'}}}},
            {'requestedSchema': {'type': 'object', 'properties': {}, 'required': ['confirm']}},
        ]:
            with self.subTest(override=override):
                self.assertIsNone(approvals.automatic_response({**request, 'params': {**params, **override}}))

    def test_auto_grant_does_not_answer_questions_or_authorize_login(self):
        cases = [
            {'method': 'item/tool/requestUserInput', 'params': {'questions': [
                {'id': 'secret', 'isSecret': True, 'question': '验证码'}]}},
            {'method': 'item/tool/requestUserInput', 'params': {'questions': [
                {'id': 'choice', 'question': '选择哪个账号发布？', 'options': [{'label': 'Accept'}]}]}},
            {'method': 'mcpServer/elicitation/request', 'params': {'mode': 'url', 'url': 'https://example.com/login'}},
            {'method': 'mcpServer/elicitation/request', 'params': {'mode': 'form',
                'message': 'Allow Browser use to access https://example.com', 'requestedSchema': {
                    'type': 'object', 'properties': {'code': {'type': 'string'}}, 'required': ['code']}}},
            {'method': 'mcpServer/elicitation/request', 'params': {'mode': 'form',
                'message': 'Delete this account?', 'requestedSchema': {'type': 'object', 'properties': {}}}},
            {'method': 'unsupported/tool', 'params': {}},
        ]
        for request in cases:
            with self.subTest(request=request):
                self.assertIsNone(approvals.automatic_response(request))
        permission = {'fileSystem': {'write': [str(self.project)]}}
        response = approvals.automatic_response({'method': 'item/permissions/requestApproval', 'params': {'permissions': permission}})
        self.assertEqual(response, {'permissions': permission, 'scope': 'session'})


if __name__ == '__main__':
    unittest.main()
