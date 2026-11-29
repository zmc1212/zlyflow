"""Writer recovery uses isolated stdio fixtures, never a model or real publishing."""
from __future__ import annotations

import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from backend.app.drama.codex_client import CodexClient, CodexSessionArchivedError, CodexSessionBusyError
from backend.app.drama.library import Library, atomic_json
from backend.app.drama.runner import WorkflowRunner


class SessionRecoveryCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        project = self.base / 'workspace/01_剧集项目/连接恢复测试'
        script = project / '02_分集制作/S01E01/01_剧本/S01E01_剧本_v001.md'
        script.parent.mkdir(parents=True)
        script.write_text('# 协议测试', encoding='utf-8')
        self.library = Library(self.base / 'data')
        self.pid = self.library.set_workspace(str(self.base / 'workspace'))['projects'][0]['id']
        self.runner = WorkflowRunner(self.library)
        self.runner.save_settings({'codexExe': str(script), 'skillPath': str(script)})
        self.calls = []
        self.busy_until = 0
        self.failure = None
        self.override_session = False
        self.archived_connections = set()
        self.metadata_override = {}
        self.override_unarchive = False
        self.after_unarchive_error = None
        self.rearchive_after_unarchive = False
        self.read_gate = None
        self.read_started = threading.Event()
        self.publication_fixture = False
        self.turn_override = {}
        self.fork_override = {}
        self.after_fork_error = None
        self.source_advanced = False
        self.after_fork = None
        client_patch = patch('backend.app.drama.runner.CodexClient', side_effect=self.client)
        client_patch.start()
        self.addCleanup(client_patch.stop)
        delays = patch('backend.app.drama.runner.SESSION_RECOVERY_DELAYS', (.02, .02))
        delays.start()
        self.addCleanup(delays.stop)
        self.task = self.runner.start(self.pid, 'S01E01', 'v001', 'review', '仅本地夹具')
        self.wait(lambda: not self.runner.has_active_work())
        self.task = self.runner.get(self.task['id'])
        self.assertEqual(self.task['status'], 'completed')
        self.result_path = self.runner.directory / self.task['id'] / 'result.json'
        self.original_result = self.result_path.read_bytes()

    def tearDown(self):
        for task in self.runner.list_tasks():
            if task['id'] in self.runner.workers:
                try:
                    self.runner.stop(task['id'])
                except ValueError:
                    pass
        self.wait(lambda: not self.runner.has_active_work())

    def client(self, argv, cwd, stderr, on_event, on_request):
        index = len(self.calls)
        calls = []
        self.calls.append(calls)
        flags = ['--permissions']
        if self.publication_fixture:
            flags.extend(['--publish-stages', '--models'])
        if 0 < index <= self.busy_until:
            flags.append('--writer-busy')
        if index in self.archived_connections:
            flags.append('--archived')
        fixture = Path(__file__).parent / 'fixtures/codex_app_server.py'
        client = CodexClient([sys.executable, str(fixture), *flags], cwd, stderr, on_event, on_request)
        request = client.request

        def tracked(method, params, **kwargs):
            calls.append((method, params.copy()))
            if index > 0 and self.failure and method == self.failure[0]:
                raise self.failure[1]
            if method == 'thread/read' and self.read_gate:
                self.read_started.set()
                self.read_gate.wait(4)
            response = request(method, params, **kwargs)
            if method == 'thread/read':
                response['thread'].update(self.metadata_override)
            if method == 'thread/turns/list':
                response['data'][0].update(self.turn_override)
            if method == 'thread/fork':
                response['thread'].update(self.fork_override)
                if self.after_fork:
                    self.after_fork()
                if self.source_advanced:
                    self.turn_override['id'] = 'another-original-turn'
                if self.after_fork_error:
                    raise self.after_fork_error
            if method == 'thread/unarchive':
                if self.override_unarchive:
                    response['thread']['id'] = 'unexpected-session'
                if self.after_unarchive_error:
                    raise self.after_unarchive_error
                if self.rearchive_after_unarchive:
                    self.failure = ('thread/resume', CodexSessionArchivedError(
                        f"session {self.task['sessionId']} is archived", self.task['sessionId']))
            if index > 0 and self.override_session and method == 'thread/resume':
                response['thread']['id'] = 'unexpected-session'
            return response

        client.request = tracked
        return client

    def wait(self, predicate, timeout=6):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return
            time.sleep(.005)
        self.fail('fixture timed out: ' + repr(self.runner.get(self.task['id'])))

    def resume(self):
        self.runner.resume(self.task['id'], '保留这条本次续跑要求')
        self.wait(lambda: not self.runner.has_active_work())
        return self.runner.get(self.task['id'])

    def methods(self):
        return [method for calls in self.calls for method, _ in calls]

    def publication_task(self):
        task = self.runner.get(self.task['id'])
        task.update(target='publish', phase='publication', coverSource='douyin_recommended',
                    publishQueue={'state': 'held', 'account': '同一账号', 'order': 1, 'attempted': True})
        task['settings']['model'] = 'fixture-selected-model'
        root = Path(task['projectRoot'])
        final = root / '03_交付成片/S01E01/待核验/S01E01_成片_v001.mp4'
        final.parent.mkdir(parents=True, exist_ok=True)
        final.write_bytes(b'unchanged-final-fixture')
        state = {'project': task['projectName'], 'episode': task['episode'], 'version': task['version'],
                 'status': 'ready_for_review', 'publishing': {'account': '同一账号'},
                 'finalVideo': {'path': final.relative_to(root).as_posix()}}
        atomic_json(root / '02_分集制作/S01E01/06_后期工程/工作流/S01E01_工作流_v001.json', state)
        self.runner._save(task)
        self.publication_fixture = True
        self.busy_until = 3
        cleanup = patch.object(self.runner, '_cleanup_publication_session', return_value=None)
        cleanup.start()
        self.addCleanup(cleanup.stop)
        return task

    def test_publication_recovers_idle_writer_in_same_task_and_submits_one_turn(self):
        before = self.publication_task()
        task = self.resume()
        self.assertEqual(task['status'], 'completed', task['message'] + '\n' +
                         (self.runner.directory / task['id'] / 'stderr.log').read_text(encoding='utf-8', errors='replace'))
        self.assertEqual(task['id'], before['id'])
        self.assertNotEqual(task['sessionId'], before['sessionId'])
        record = task['publicationSessionRecovery']
        self.assertEqual(record['sourceSessionId'], before['sessionId'])
        self.assertEqual(record['sessionId'], task['sessionId'])
        self.assertEqual(record['state'], 'ready')
        self.assertEqual(task['sessionRecovery']['state'], 'recovered')
        self.assertEqual(task['publishQueue']['state'], 'done')
        self.assertEqual(task['publishQueue']['account'], before['publishQueue']['account'])
        self.assertEqual(len(self.runner.list_tasks()), 1)
        self.assertEqual(self.methods().count('thread/fork'), 1)
        self.assertEqual(self.methods().count('thread/start'), 1)
        self.assertEqual(self.methods().count('turn/start'), 2)
        fork = next(p for calls in self.calls for m, p in calls if m == 'thread/fork')
        self.assertEqual(fork['lastTurnId'], 'fixture-turn')
        self.assertTrue(fork['deferGoalContinuation'])
        self.assertEqual(fork['sandbox'], 'danger-full-access')
        turn = next(p for m, p in self.calls[-1] if m == 'turn/start')
        self.assertEqual(turn['threadId'], task['sessionId'])
        self.assertEqual(turn['model'], 'fixture-selected-model')
        self.assertIn('保留这条本次续跑要求', turn['input'][0]['text'])
        self.assertIn('有提交迹象只读核验', turn['input'][0]['text'])
        self.assertIn('无需让用户另行提供文案', turn['input'][0]['text'])
        self.assertNotIn('thread/archive', self.methods())
        self.assertNotIn('thread/delete', self.methods())

    def test_active_or_unfinished_source_and_wrong_metadata_cannot_fork(self):
        self.publication_task()
        for metadata, turn in [({'status': {'type': 'active'}}, {}), ({'cwd': str(self.base)}, {}),
                               ({'originator': 'another-app'}, {}), ({}, {'status': 'inProgress'}),
                               ({}, {'status': 'interrupted'})]:
            with self.subTest(metadata=metadata, turn=turn):
                self.busy_until = 100
                self.metadata_override, self.turn_override = metadata, turn
                task = self.resume()
                self.assertIn(task['status'], {'failed', 'blocked'})
                self.assertEqual(task['sessionId'], self.task['sessionId'])
                self.assertNotIn('thread/fork', self.methods())
                self.assertEqual(self.methods().count('turn/start'), 1)
                self.assertEqual(self.result_path.read_bytes(), self.original_result)

    def test_uncertain_fork_is_recorded_before_rpc_and_never_replayed(self):
        self.publication_task()
        self.after_fork_error = RuntimeError('Codex 接口响应超时：thread/fork')
        task = self.resume()
        self.assertEqual(task['publicationSessionRecovery']['state'], 'failed')
        self.assertTrue(task['publicationSessionRecovery']['requestedAt'])
        self.assertEqual(self.methods().count('thread/fork'), 1)
        self.assertEqual(self.methods().count('turn/start'), 1)
        self.assertEqual(self.result_path.read_bytes(), self.original_result)
        self.after_fork_error = None
        self.busy_until = 100
        self.resume()
        self.assertEqual(self.methods().count('thread/fork'), 1)
        self.assertEqual(self.methods().count('turn/start'), 1)

    def test_wrong_fork_or_original_activity_never_receives_a_publish_turn(self):
        for changed, override in [(False, {'forkedFromId': 'another-session'}),
                                  (False, {'id': self.task['sessionId']}), (True, {})]:
            with self.subTest(changed=changed, override=override):
                task = self.publication_task()
                task.pop('publicationSessionRecovery', None)
                task['sessionId'] = self.task['sessionId']
                self.runner._save(task)
                self.fork_override, self.source_advanced = override, changed
                self.turn_override = {}
                self.busy_until = 100
                result = self.resume()
                self.assertIn(result['status'], {'blocked', 'failed'})
                self.assertEqual(self.methods().count('turn/start'), 1)
                self.assertEqual(self.result_path.read_bytes(), self.original_result)
                if changed:
                    self.busy_until = 0
                    self.resume()
                    self.assertEqual(self.methods().count('turn/start'), 1)

    def test_changed_delivery_during_recovery_cannot_receive_a_publish_turn(self):
        task = self.publication_task()
        final = Path(task['projectRoot']) / '03_交付成片/S01E01/待核验/S01E01_成片_v001.mp4'
        self.after_fork = lambda: final.write_bytes(b'changed-during-connection-recovery')
        task = self.resume()
        self.assertIn('发生变化', task['message'])
        self.assertEqual(self.methods().count('thread/fork'), 1)
        self.assertEqual(self.methods().count('turn/start'), 1)
        self.assertEqual(self.result_path.read_bytes(), self.original_result)
        self.after_fork = None
        self.busy_until = 0
        self.resume()
        self.assertEqual(self.methods().count('thread/fork'), 1)
        self.assertEqual(self.methods().count('turn/start'), 1)

    def test_stop_before_recovery_fork_keeps_the_original_session_and_results(self):
        self.publication_task()
        self.read_gate = threading.Event()
        self.runner.resume(self.task['id'], '')
        try:
            self.assertTrue(self.read_started.wait(3))
            self.runner.stop(self.task['id'])
        finally:
            self.read_gate.set()
        self.wait(lambda: not self.runner.has_active_work())
        task = self.runner.get(self.task['id'])
        self.assertEqual(task['status'], 'interrupted')
        self.assertEqual(task['sessionId'], self.task['sessionId'])
        self.assertNotIn('thread/fork', self.methods())
        self.assertEqual(self.methods().count('turn/start'), 1)
        self.assertEqual(self.result_path.read_bytes(), self.original_result)

    def test_exhaustion_preserves_results_then_a_later_resume_can_recover(self):
        self.busy_until = 3
        task = self.resume()
        self.assertEqual(task['status'], 'blocked')
        self.assertEqual(task['sessionRecovery']['state'], 'exhausted')
        self.assertEqual(task['sessionRecovery']['attempts'], 2)
        self.assertNotIn('nextRetryAt', task['sessionRecovery'])
        self.assertEqual(task['sessionId'], self.task['sessionId'])
        self.assertEqual(self.result_path.read_bytes(), self.original_result)
        self.assertEqual(self.methods().count('thread/resume'), 3)
        self.assertEqual(self.methods().count('turn/start'), 1)
        self.assertEqual(self.methods().count('thread/start'), 1)
        self.assertNotIn('thread/archive', self.methods())
        self.assertNotIn('thread/delete', self.methods())
        task = self.resume()
        self.assertEqual(task['status'], 'completed')
        self.assertEqual(task['sessionId'], self.task['sessionId'])
        self.assertEqual(self.methods().count('turn/start'), 2)

    def test_recovery_keeps_permissions_model_and_the_requested_instruction(self):
        self.busy_until = 1
        self.runner.save_settings({'codexExe': self.runner.settings()['codexExe'],
                                   'skillPath': self.runner.settings()['skillPath'], 'fullAccess': False})
        self.runner.resume(self.task['id'], '保留这条本次续跑要求', model='fixture-selected-model')
        self.wait(lambda: self.runner.get(self.task['id'])['status'] == 'waiting_for_input')
        task = self.runner.get(self.task['id'])
        self.assertEqual(task['status'], 'waiting_for_input', 'restricted permissions still require a real reply')
        self.assertEqual(task['sessionRecovery']['state'], 'recovered')
        self.assertEqual(self.methods().count('turn/start'), 2)
        resumed = next(params for method, params in self.calls[-1] if method == 'turn/start')
        self.assertEqual(resumed['model'], 'fixture-selected-model')
        self.assertEqual(resumed['sandboxPolicy']['type'], 'workspaceWrite')
        self.assertIn('保留这条本次续跑要求', resumed['input'][0]['text'])
        self.assertEqual(resumed['threadId'], self.task['sessionId'])
        self.runner.stop(self.task['id'])

    def test_waiting_is_cancellable_and_keeps_the_episode_and_reload_guard_busy(self):
        self.busy_until = 100
        with patch('backend.app.drama.runner.SESSION_RECOVERY_DELAYS', (30,)):
            self.runner.resume(self.task['id'], '')
            self.wait(lambda: self.runner.get(self.task['id']).get('sessionRecovery', {}).get('state') == 'waiting')
            self.assertTrue(self.runner.has_active_work())
            self.assertNotIn(self.task['id'], self.runner.clients)
            with self.assertRaises(FileExistsError):
                self.runner.resume(self.task['id'], '')
            with self.assertRaises(FileExistsError):
                self.runner.start(self.pid, 'S01E01', 'v002', 'review', '')
            started = time.monotonic()
            self.runner.stop(self.task['id'])
            self.wait(lambda: not self.runner.has_active_work(), timeout=2)
        self.assertLess(time.monotonic() - started, 2)
        task = self.runner.get(self.task['id'])
        self.assertEqual(task['status'], 'interrupted')
        self.assertEqual(task['sessionRecovery']['state'], 'cancelled')
        self.assertIn('本轮尚未提交新的执行回合', task['message'])
        self.assertEqual(self.methods().count('thread/resume'), 1)
        self.assertEqual(self.methods().count('turn/start'), 1)
        self.assertEqual(self.result_path.read_bytes(), self.original_result)

    def test_unrelated_resume_errors_are_not_retried(self):
        self.failure = ('thread/resume', RuntimeError('fixture authentication failed'))
        task = self.resume()
        self.assertEqual(task['status'], 'failed')
        self.assertIn('fixture authentication failed', task['message'])
        self.assertEqual(self.methods().count('thread/resume'), 1)
        self.assertEqual(self.methods().count('turn/start'), 1)
        self.assertEqual(self.result_path.read_bytes(), self.original_result)

    def test_new_session_conflicts_are_not_retried(self):
        self.failure = ('thread/start', CodexSessionBusyError('thread new-session already has an active writer'))
        before = len(self.calls)
        task = self.runner.start(self.pid, 'S01E01', 'v002', 'review', '')
        self.wait(lambda: not self.runner.has_active_work())
        self.assertEqual(len(self.calls), before + 1)
        self.assertEqual(self.runner.get(task['id'])['sessionId'], '')
        self.assertEqual(self.methods().count('turn/start'), 1)

    def test_errors_at_turn_submission_are_never_replayed(self):
        for error in [RuntimeError('Codex 接口响应超时：turn/start'),
                      CodexSessionBusyError('thread fixture-session already has an active writer')]:
            with self.subTest(error=str(error)):
                before = len(self.calls)
                self.failure = ('turn/start', error)
                self.resume()
                self.assertEqual(len(self.calls), before + 1)
                self.assertEqual([method for method, _ in self.calls[-1]].count('turn/start'), 1)
                self.assertEqual(self.result_path.read_bytes(), self.original_result)

    def test_a_different_session_cannot_receive_the_pending_turn(self):
        self.override_session = True
        task = self.resume()
        self.assertEqual(task['status'], 'failed')
        self.assertEqual(task['sessionId'], self.task['sessionId'])
        self.assertIn('不同的会话', task['message'])
        self.assertEqual(self.methods().count('turn/start'), 1)

    def test_restart_marks_recovery_interrupted_without_replaying_it(self):
        task = self.runner.get(self.task['id'])
        task.update(status='starting', sessionConflict=True, sessionRecovery={
            'state': 'waiting', 'attempts': 1, 'maxAttempts': 5, 'startedAt': task['createdAt'],
            'nextRetryAt': task['createdAt'], 'unarchive': {'state': 'running'}})
        atomic_json(self.runner.directory / task['id'] / 'task.json', task)
        calls = len(self.calls)
        restarted = WorkflowRunner(self.library)
        task = restarted.get(task['id'])
        self.assertEqual(task['status'], 'interrupted')
        self.assertEqual(task['sessionRecovery']['state'], 'interrupted')
        self.assertNotIn('nextRetryAt', task['sessionRecovery'])
        self.assertEqual(task['sessionRecovery']['unarchive']['state'], 'interrupted')
        self.assertEqual(len(self.calls), calls)
        self.assertFalse(restarted.has_active_work())

    def test_archived_session_is_restored_and_resumed_without_an_extra_turn(self):
        self.archived_connections = {1}
        task = self.resume()
        self.assertEqual(task['status'], 'completed', task['message'])
        self.assertEqual(task['sessionId'], self.task['sessionId'])
        self.assertEqual(task['sessionRecovery']['state'], 'recovered')
        self.assertEqual(task['sessionRecovery']['unarchive']['state'], 'restored')
        self.assertEqual(task['sessionRecovery']['unarchive']['sessionId'], self.task['sessionId'])
        methods = [method for method, _ in self.calls[1]]
        self.assertEqual(methods[:5], ['initialize', 'thread/resume', 'thread/read', 'thread/unarchive', 'thread/resume'])
        self.assertEqual(self.methods().count('thread/start'), 1)
        self.assertEqual(self.methods().count('turn/start'), 2)
        self.assertEqual(self.methods().count('thread/unarchive'), 1)
        self.assertNotIn('thread/archive', self.methods())
        self.assertNotIn('thread/delete', self.methods())

    def test_writer_conflict_then_archived_session_then_release(self):
        self.busy_until = 2
        self.archived_connections = {2}
        task = self.resume()
        self.assertEqual(task['status'], 'completed', task['message'])
        self.assertEqual(task['sessionRecovery']['attempts'], 2)
        self.assertEqual(task['sessionRecovery']['unarchive']['state'], 'restored')
        self.assertEqual(self.methods().count('thread/unarchive'), 1)
        self.assertEqual(self.methods().count('turn/start'), 2)
        self.assertEqual(self.methods().count('thread/start'), 1)

    def test_unarchive_rejects_unrelated_or_active_session_metadata(self):
        cases = [{'id': 'wrong-session'}, {'cwd': str(self.base / 'different-project')},
                 {'originator': 'another-app'}, {'status': {'type': 'active'}},
                 {'parentThreadId': 'parent-session'}, {'ephemeral': True}]
        for metadata in cases:
            with self.subTest(metadata=metadata):
                self.archived_connections.add(len(self.calls))
                self.metadata_override = metadata
                before = self.methods().count('thread/unarchive')
                task = self.resume()
                self.assertEqual(task['status'], 'failed')
                self.assertEqual(task['sessionRecovery']['unarchive']['state'], 'failed')
                self.assertEqual(self.methods().count('thread/unarchive'), before)
                self.assertEqual(self.result_path.read_bytes(), self.original_result)
        self.assertEqual(self.methods().count('turn/start'), 1)

    def test_archived_error_for_a_different_id_cannot_restore_another_session(self):
        self.failure = ('thread/resume', CodexSessionArchivedError('session another-session is archived', 'another-session'))
        task = self.resume()
        self.assertEqual(task['status'], 'failed')
        self.assertIn('会话与本任务不匹配', task['message'])
        self.assertNotIn('thread/read', self.methods())
        self.assertNotIn('thread/unarchive', self.methods())
        self.assertEqual(self.methods().count('turn/start'), 1)

    def test_unarchive_failure_preserves_result_and_does_not_retry_a_turn(self):
        self.archived_connections = {1}
        self.failure = ('thread/unarchive', RuntimeError('fixture unarchive unavailable'))
        task = self.resume()
        self.assertEqual(task['status'], 'failed')
        self.assertIn('自动解除归档未完成', task['message'])
        self.assertEqual(task['sessionRecovery']['unarchive']['state'], 'failed')
        self.assertEqual(self.methods().count('thread/unarchive'), 1)
        self.assertEqual(self.methods().count('thread/resume'), 1)
        self.assertEqual(self.methods().count('turn/start'), 1)
        self.assertEqual(self.result_path.read_bytes(), self.original_result)

    def test_lost_unarchive_acknowledgement_is_not_replayed(self):
        self.archived_connections = {1}
        self.after_unarchive_error = RuntimeError('Codex 接口响应超时：thread/unarchive')
        task = self.resume()
        self.assertEqual(task['status'], 'failed')
        self.assertEqual(self.methods().count('thread/unarchive'), 1)
        self.assertEqual(self.methods().count('turn/start'), 1)
        self.assertEqual(self.result_path.read_bytes(), self.original_result)
        self.after_unarchive_error = None
        task = self.resume()
        self.assertEqual(task['status'], 'completed')
        self.assertEqual(self.methods().count('thread/unarchive'), 1)
        self.assertEqual(self.methods().count('turn/start'), 2)

    def test_wrong_unarchive_response_prevents_the_pending_turn(self):
        self.archived_connections = {1}
        self.override_unarchive = True
        task = self.resume()
        self.assertEqual(task['status'], 'failed')
        self.assertEqual(self.methods().count('thread/resume'), 1)
        self.assertEqual(self.methods().count('turn/start'), 1)
        self.assertEqual(self.result_path.read_bytes(), self.original_result)

    def test_a_second_archive_does_not_cause_an_unarchive_loop(self):
        self.archived_connections = {1}
        self.rearchive_after_unarchive = True
        task = self.resume()
        self.assertEqual(task['status'], 'failed')
        self.assertIn('再次归档', task['message'])
        self.assertEqual(self.methods().count('thread/unarchive'), 1)
        self.assertEqual(self.methods().count('thread/resume'), 2)
        self.assertEqual(self.methods().count('turn/start'), 1)

    def test_stop_during_metadata_check_prevents_unarchive_and_turn_submission(self):
        self.archived_connections = {1}
        self.read_gate = threading.Event()
        self.runner.resume(self.task['id'], '')
        try:
            self.assertTrue(self.read_started.wait(3))
            self.runner.stop(self.task['id'])
        finally:
            self.read_gate.set()
        self.wait(lambda: not self.runner.has_active_work())
        task = self.runner.get(self.task['id'])
        self.assertEqual(task['status'], 'interrupted')
        self.assertEqual(task['sessionRecovery']['state'], 'cancelled')
        self.assertEqual(task['sessionRecovery']['unarchive']['state'], 'cancelled')
        self.assertNotIn('thread/unarchive', self.methods())
        self.assertEqual(self.methods().count('turn/start'), 1)
        self.assertEqual(self.result_path.read_bytes(), self.original_result)
