"""Publication cleanup contracts; all files and RPC sessions are isolated fixtures."""
from __future__ import annotations

import copy
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from fastapi.testclient import TestClient

from backend.app.drama.api import register
from backend.app.drama.codex_client import CodexClient
from backend.app.drama.library import Library, atomic_json
from backend.app.drama.runner import WorkflowRunner
from backend.app.drama.session_cleanup import CACHE_FILES
from backend.app.standalone.api import create_app


class CleanupCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        self.project = self.base / 'workspace/01_剧集项目/会话清理测试'
        self.episode = self.project / '02_分集制作/S01E01'
        self.episode.mkdir(parents=True)
        self.library = Library(self.base / 'data')
        self.pid = self.library.set_workspace(str(self.base / 'workspace'))['projects'][0]['id']
        self.runner = WorkflowRunner(self.library)
        self.skill = self.base / 'skills/local-drama-workflow/SKILL.md'
        self.skill.parent.mkdir(parents=True)
        self.skill.write_text('fixture only', encoding='utf-8')
        self.runner.save_settings({'codexExe': sys.executable, 'skillPath': str(self.skill)})
        with patch.object(self.runner, '_launch'):
            self.task = self.runner.start(self.pid, 'S01E01', 'v001', 'publish', 'isolated cleanup')
        self.task.update(status='completed', sessionId='fixture-original-session', phase='publication',
                         message='已核验发布成功', publishQueue={'state': 'done', 'account': 'fixture-account'})
        self.runner._save(self.task)
        self.workflow_path = self.episode / '06_后期工程/工作流/S01E01_工作流_v001.json'
        self.state = {'project': self.project.name, 'episode': 'S01E01', 'version': 'v001', 'status': 'published',
                      'publishing': {'account': 'fixture-account'}, 'publication': {'status': 'published',
                      'verification': {'platform': 'douyin', 'source': 'creator_ui',
                                       'url': 'https://fixture.invalid/work/1', 'observedAt': '2026-10-28T10:00:00+08:00'}}}
        atomic_json(self.workflow_path, self.state)
        self.directory = self.runner.directory / self.task['id']
        for name in CACHE_FILES:
            (self.directory / name).write_text('disposable fixture cache', encoding='utf-8')
        self.user_file = self.episode / '成片.mp4'
        self.user_file.write_bytes(b'preserve user video')
        self.calls = []
        self.thread = {'id': self.task['sessionId'], 'cwd': str(self.project), 'originator': 'zly_drama_manager',
                       'status': {'type': 'notLoaded'}}
        self.fail_method = ''
        self.errors = {}
        self.runner._session_cleanup_client = self.client

    def client(self, task, stderr):
        case = self

        class Client:
            def request(self, method, params, **kwargs):
                case.calls.append((method, params))
                if method in case.errors:
                    raise RuntimeError(case.errors[method])
                if method == case.fail_method:
                    raise RuntimeError('fixture failure: ' + method)
                if method == 'thread/read':
                    return {'thread': copy.deepcopy(case.thread)}
                return {}

            def send(self, message):
                pass

            def close(self):
                case.calls.append(('close', {}))

        return Client()

    def test_archive_then_delete_and_trim_only_task_caches(self):
        workflow_before = self.workflow_path.read_bytes()
        saved = self.runner.cleanup_session(self.task['id'])
        self.assertEqual(saved['status'], 'completed')
        self.assertEqual(saved['message'], '已核验发布成功')
        self.assertEqual(saved['sessionCleanup']['state'], 'completed')
        self.assertEqual([m for m, _ in self.calls], ['initialize', 'thread/read', 'thread/archive', 'thread/delete', 'close'])
        self.assertTrue(all(p['threadId'] == self.task['sessionId'] for m, p in self.calls if m.startswith('thread/')))
        self.assertEqual(self.workflow_path.read_bytes(), workflow_before)
        self.assertEqual(self.user_file.read_bytes(), b'preserve user video')
        self.assertTrue((self.directory / 'task.json').is_file())
        self.assertTrue(all(not (self.directory / name).exists() for name in CACHE_FILES if name != 'events.jsonl'))
        self.assertEqual(len(self.runner.events(saved['id'], 0)['events']), 1)
        count = len(self.calls)
        self.runner.cleanup_session(saved['id'])
        self.assertEqual(len(self.calls), count, 'completed cleanup is idempotent')
        with self.assertRaisesRegex(ValueError, '清理'):
            self.runner.resume(saved['id'], '')

    def test_unverified_reviewing_failed_and_nonpublication_tasks_are_preserved(self):
        for change in [{'publication': {'status': 'published'}}, {'publication': {'status': 'submitted'}},
                       {'publication': {**self.state['publication'], 'status': 'reviewing'}},
                       {'publication': {**self.state['publication'], 'status': 'rejected'}}]:
            with self.subTest(change=change):
                atomic_json(self.workflow_path, {**self.state, **change})
                with self.assertRaises(ValueError):
                    self.runner.cleanup_session(self.task['id'])
        atomic_json(self.workflow_path, self.state)
        for change in [{'status': 'interrupted'}, {'status': 'needs_user'}, {'status': 'failed'}, {'target': 'review'}]:
            with self.subTest(change=change):
                self.runner._save({**self.task, **change})
                with self.assertRaises(ValueError):
                    self.runner.cleanup_session(self.task['id'])
        self.assertEqual(self.calls, [])
        self.assertTrue((self.directory / 'result.json').exists())

    def test_foreign_or_active_sessions_cannot_be_deleted(self):
        original = copy.deepcopy(self.thread)
        for change in [{'originator': 'codex_desktop'}, {'cwd': str(self.base)}, {'id': 'unrelated-session'},
                       {'parentThreadId': 'parent'}, {'status': {'type': 'active'}}, {'status': {}}]:
            with self.subTest(change=change):
                self.thread = {**original, **change}
                self.calls.clear()
                saved = self.runner.cleanup_session(self.task['id'])
                self.assertEqual(saved['sessionCleanup']['state'], 'failed')
                self.assertNotIn('thread/archive', [m for m, _ in self.calls])
                self.assertNotIn('thread/delete', [m for m, _ in self.calls])
                self.assertTrue((self.directory / 'result.json').exists())

    def test_failed_delete_retries_without_republishing_or_rearchiving(self):
        self.fail_method = 'thread/delete'
        first = self.runner.cleanup_session(self.task['id'])
        self.assertEqual(first['sessionCleanup']['state'], 'failed')
        self.assertTrue(first['sessionCleanup']['archivedAt'])
        self.assertTrue((self.directory / 'stderr.log').exists())
        self.fail_method = ''
        second = self.runner.cleanup_session(self.task['id'])
        self.assertEqual(second['sessionCleanup']['state'], 'completed')
        methods = [m for m, _ in self.calls]
        self.assertEqual(methods.count('thread/archive'), 1)
        self.assertEqual(methods.count('thread/delete'), 2)
        self.assertNotIn('thread/start', methods)
        self.assertNotIn('thread/resume', methods)
        self.assertNotIn('turn/start', methods)

    def test_archive_failure_keeps_every_cache_and_never_deletes(self):
        self.fail_method = 'thread/archive'
        saved = self.runner.cleanup_session(self.task['id'])
        self.assertEqual(saved['status'], 'completed')
        self.assertEqual(saved['sessionCleanup']['state'], 'failed')
        self.assertNotIn('thread/delete', [m for m, _ in self.calls])
        self.assertTrue(all((self.directory / name).exists() for name in CACHE_FILES))

    def test_desktop_originator_is_supported_and_pinned_origin_cannot_change(self):
        self.thread['originator'] = 'Codex Desktop'
        self.task['sessionOriginator'] = 'another_manager_origin'
        self.runner._save(self.task)
        failed = self.runner.cleanup_session(self.task['id'])
        self.assertEqual(failed['sessionCleanup']['state'], 'failed')
        self.assertNotIn('thread/delete', [m for m, _ in self.calls])
        failed['sessionOriginator'] = 'Codex Desktop'
        self.runner._save(failed)
        self.assertEqual(self.runner.cleanup_session(self.task['id'])['sessionCleanup']['state'], 'completed')

    def test_lost_delete_acknowledgement_confirms_missing_rollout_before_clearing_cache(self):
        self.task['sessionCleanup'] = {'state': 'failed', 'sessionId': self.task['sessionId'],
                                       'archivedAt': 'fixture', 'deleteRequestedAt': 'fixture'}
        self.runner._save(self.task)
        self.errors = {'thread/read': 'thread not loaded: ' + self.task['sessionId'],
                       'thread/delete': 'no rollout found for thread id ' + self.task['sessionId']}
        saved = self.runner.cleanup_session(self.task['id'])
        self.assertEqual(saved['sessionCleanup']['state'], 'completed')
        self.assertIn('thread/delete', [m for m, _ in self.calls])
        self.assertNotIn('thread/archive', [m for m, _ in self.calls])

    def test_arbitrary_read_errors_never_count_as_successful_deletion(self):
        self.task['sessionCleanup'] = {'state': 'failed', 'sessionId': self.task['sessionId'], 'deleteRequestedAt': 'fixture'}
        self.runner._save(self.task)
        self.errors = {'thread/read': 'transport not found'}
        saved = self.runner.cleanup_session(self.task['id'])
        self.assertEqual(saved['sessionCleanup']['state'], 'failed')
        self.assertTrue((self.directory / 'result.json').exists())
        self.assertNotIn('thread/delete', [m for m, _ in self.calls])

    def test_cache_failure_retries_locally_after_deletion(self):
        unlink = Path.unlink

        def locked(path, *args, **kwargs):
            if path.name == 'result.json':
                raise PermissionError('fixture cache is open')
            return unlink(path, *args, **kwargs)

        with patch.object(Path, 'unlink', locked):
            first = self.runner.cleanup_session(self.task['id'])
        self.assertEqual(first['sessionCleanup']['state'], 'failed')
        self.assertTrue(first['sessionCleanup']['deletedAt'])
        self.calls.clear()
        second = self.runner.cleanup_session(self.task['id'])
        self.assertEqual(second['sessionCleanup']['state'], 'completed')
        self.assertEqual(self.calls, [])

    def test_busy_task_and_shared_session_are_protected(self):
        self.runner.workers.add(self.task['id'])
        with self.assertRaises(FileExistsError):
            self.runner.cleanup_session(self.task['id'])
        self.runner.workers.clear()
        other = {**self.task, 'id': 'b' * 32}
        self.runner._save(other)
        saved = self.runner.cleanup_session(self.task['id'])
        self.assertEqual(saved['sessionCleanup']['state'], 'failed')
        self.assertEqual(self.calls, [])

    def test_restart_exposes_retry_instead_of_stuck_running_cleanup(self):
        self.task['sessionCleanup'] = {'state': 'running', 'sessionId': self.task['sessionId']}
        self.runner._save(self.task)
        restarted = WorkflowRunner(self.library).get(self.task['id'])
        self.assertEqual(restarted['sessionCleanup']['state'], 'failed')
        self.assertEqual(restarted['status'], 'completed')

    def test_real_stdio_publication_automatically_cleans_after_turn_closes(self):
        self.task.update(status='starting', sessionId='', phase='production')
        self.task.pop('publishQueue', None)
        self.runner._save(self.task)
        atomic_json(self.directory / 'result-schema.json', {'type': 'object', 'properties': {
            'status': {'enum': ['completed', 'ready_to_publish', 'needs_user', 'blocked', 'failed']}}})
        fixture = Path(__file__).parent / 'fixtures/codex_app_server.py'
        calls = []

        def create(argv, cwd, stderr, on_event, on_request):
            instance = CodexClient([sys.executable, str(fixture), '--publish-stages'], cwd, stderr, on_event, on_request)
            request = instance.request

            def capture(method, params, **kwargs):
                calls.append((method, params.copy()))
                return request(method, params, **kwargs)

            instance.request = capture
            return instance

        with patch('backend.app.drama.runner.CodexClient', side_effect=create):
            del self.runner._session_cleanup_client
            self.runner._run(self.task, False, '')
        saved = self.runner.get(self.task['id'])
        self.assertEqual(saved['sessionCleanup']['state'], 'completed', saved)
        self.assertEqual(saved['publishQueue']['state'], 'done')
        methods = [m for m, _ in calls]
        self.assertEqual(methods.count('turn/start'), 2)
        self.assertEqual(methods.count('thread/start'), 1)
        self.assertLess(max(i for i, m in enumerate(methods) if m == 'thread/unsubscribe'), methods.index('thread/archive'))
        self.assertEqual(methods[-2:], ['thread/archive', 'thread/delete'])
        self.assertTrue(all(p['threadId'] == saved['sessionId'] for m, p in calls if m in {'thread/archive', 'thread/delete'}))

    def test_api_cleans_historical_success_without_deleting_audit_record(self):
        app = create_app(data_dir=self.library.data_dir, configure_app=register)
        self.addCleanup(app.state.engine.close)
        with TestClient(app, base_url='http://127.0.0.1') as client, patch.object(app.state.drama_runner, '_session_cleanup_client', side_effect=self.client):
            response = client.post(f"/api/drama/ai/tasks/{self.task['id']}/cleanup-session")
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()['sessionCleanup']['state'], 'completed')
            self.assertEqual(len(client.get('/api/drama/ai/tasks').json()), 1)
            self.assertEqual(client.post(f"/api/drama/ai/tasks/{self.task['id']}/resume", json={}).status_code, 400)


if __name__ == '__main__':
    unittest.main()
