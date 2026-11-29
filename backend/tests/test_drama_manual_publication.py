"""Manual publication closes isolated tasks without a model or a real platform."""
from __future__ import annotations

import copy
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from fastapi.testclient import TestClient

from backend.app.drama import manager_publications, publication
from backend.app.drama.api import register
from backend.app.drama.final_review import workflow_path
from backend.app.drama.library import Library, atomic_json, digest, read_json
from backend.app.drama.runner import ACTIVE, WorkflowRunner
from backend.app.drama.session_cleanup import published_session
from backend.app.standalone.api import create_app


class ManualPublicationCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        self.root = self.base / 'workspace/01_剧集项目/人工发布测试'
        self.episode = self.root / '02_分集制作/S01E01'
        self.episode.mkdir(parents=True)
        self.library = Library(self.base / 'data')
        pid = self.library.set_workspace(str(self.base / 'workspace'))['projects'][0]['id']
        self.runner = WorkflowRunner(self.library)
        self.task = {'id': 'a' * 32, 'projectId': pid, 'projectName': self.root.name,
                     'projectRoot': str(self.root), 'episode': 'S01E01', 'version': 'v016',
                     'target': 'publish', 'phase': 'publication', 'status': 'needs_user',
                     'sessionId': 'original-session', 'createdAt': '2026-11-02T10:00:00+08:00',
                     'settings': {'agentId': 'codex'}, 'message': '缺少发布截图',
                     'publishQueue': {'state': 'held', 'account': '同一账号', 'attempted': True}}
        self.runner._save(self.task)
        self.state = {'project': self.root.name, 'episode': 'S01E01', 'version': 'v016',
                      'status': 'needs_check', 'publishing': {'account': '同一账号'},
                      'qualityHold': {'active': True, 'reason': '原质检意见保留'},
                      'publication': {'status': 'needs_check', 'verification': {'source': 'creator_ui'},
                                      'receipt': '02_分集制作/S01E01/07_质检/抖音发布/原发布记录.json',
                                      'nextAllowedAt': '2026-11-02T12:00:00+08:00'}}
        self.path = workflow_path(self.task)
        atomic_json(self.path, self.state)
        self.old_receipt = self.root / self.state['publication']['receipt']
        atomic_json(self.old_receipt, {'status': 'needs_check', 'reason': '缺少截图'})

    def mark(self, **kwargs):
        return self.runner.mark_published(self.task['id'], kwargs.pop('version', 'v016'),
                                          kwargs.pop('expected_updated_at', self.task['updatedAt']), **kwargs)

    def discard(self, **kwargs):
        return self.runner.discard_publication(self.task['id'], kwargs.pop('version', 'v016'),
                                               kwargs.pop('expected_updated_at', self.task['updatedAt']),
                                               kwargs.pop('note', ''), **kwargs)

    def prepare_scoped_task(self):
        final = self.root / '03_交付成片/S01E01/S01E01_成片_v016.mp4'
        final.parent.mkdir(parents=True, exist_ok=True)
        final.write_bytes(b'fixture-reviewed-final')
        reviewed_at = '2026-11-02T11:00:00+08:00'
        review = {'source': 'manager_user', 'reviewedAt': reviewed_at, 'version': 'v016',
                  'path': final.relative_to(self.root).as_posix(), 'sha256': digest(final),
                  'size': final.stat().st_size, 'mtimeNs': final.stat().st_mtime_ns}
        primary = {'status': 'reviewing', 'method': 'manager_chrome_cdp',
                   'receipt': self.state['publication']['receipt'],
                   'verification': {'platform': 'douyin', 'source': 'creator_ui',
                                    'url': 'https://creator.douyin.com/creator-micro/content/manage',
                                    'observedAt': reviewed_at}}
        state = {**self.state, 'status': 'reviewing',
                 'finalVideo': {'path': review['path'], 'sha256': review['sha256']},
                 'humanReview': review, 'publication': primary}
        atomic_json(self.path, state)
        scoped = {**self.task, 'status': 'needs_user', 'stage': '发布结果待核对',
                  'managerTargetAccount': '另一个账号', 'reviewedFinal': review,
                  'publishQueue': {'state': 'held', 'account': '另一个账号', 'attempted': True}}
        self.runner._save(scoped)
        self.task = self.runner.get(scoped['id'])
        return final, primary

    def test_no_url_or_screenshot_required_and_original_evidence_is_retained(self):
        original_receipt = self.old_receipt.read_bytes()
        with patch.object(self.runner, '_launch') as launch, patch.object(self.runner, '_cleanup_publication_session') as cleanup:
            result = self.mark(note='  已手动在浏览器发布  ')
            launch.assert_not_called()
            cleanup.assert_not_called()
        self.assertEqual(result['status'], 'completed')
        self.assertEqual(result['publishQueue']['state'], 'done')
        self.assertEqual(result['sessionId'], self.task['sessionId'])
        self.assertEqual(result['manualPublication']['note'], '已手动在浏览器发布')
        self.assertEqual(result['manualPublication']['url'], '')
        state = publication.workflow(result)
        self.assertEqual(state['status'], 'published')
        self.assertTrue(publication.confirmed(state))
        self.assertFalse(publication.verified(state))
        for key in ['receipt', 'verification', 'nextAllowedAt']:
            self.assertEqual(state['publication'][key], self.state['publication'][key])
        self.assertEqual(state['qualityHold'], self.state['qualityHold'])
        self.assertEqual(self.old_receipt.read_bytes(), original_receipt)
        self.assertEqual(read_json(self.root / result['manualPublication']['receipt']), result['manualPublication'])
        self.assertEqual(self.library.project_detail(result['projectId'])['episodes'][0]['status'], 'published')
        self.assertEqual(self.library.episode(result['projectId'], 'S01E01')['workflows'][0]['status'], 'published')
        with self.assertRaises(ValueError):
            self.runner.resume(result['id'], '继续发布')
        with self.assertRaises(ValueError):
            self.runner.cleanup_session(result['id'])

    def test_completed_task_awaiting_platform_review_can_still_be_confirmed(self):
        """The manager task ends at 审核中; the user confirms the real result later from the finals page."""
        self.runner._save({**self.task, 'status': 'completed', 'stage': '发布核验完成',
                           'publishQueue': {'state': 'done', 'account': '同一账号', 'attempted': True, 'order': 3}})
        atomic_json(self.path, {**self.state, 'status': 'reviewing',
                                'publication': {**self.state['publication'], 'status': 'reviewing'}})
        saved = self.runner.get(self.task['id'])
        detail = self.library.episode(saved['projectId'], 'S01E01')['workflows'][0]
        self.assertEqual(detail['status'], 'reviewing')
        self.assertEqual(detail['publication']['status'], 'reviewing')
        self.assertEqual(detail['publication']['confirmedAt'], '')
        result = self.runner.mark_published(saved['id'], 'v016', saved['updatedAt'],
                                            url='https://www.douyin.com/video/1')
        self.assertEqual(result['status'], 'completed')
        self.assertEqual(result['publishQueue']['state'], 'done')
        state = publication.workflow(result)
        self.assertEqual(state['status'], 'published')
        self.assertEqual(state['publication']['status'], 'published')
        confirmed = self.library.episode(result['projectId'], 'S01E01')['workflows'][0]
        self.assertEqual(confirmed['status'], 'published')
        self.assertEqual(confirmed['publication']['confirmedAt'], result['manualPublication']['confirmedAt'])
        self.assertEqual(confirmed['publication']['url'], 'https://www.douyin.com/video/1')

    def test_repeat_confirmation_is_idempotent_and_restart_keeps_completed_state(self):
        result = self.mark(url='https://www.douyin.com/video/123', note='人工核实')
        workflow = self.path.read_bytes()
        events = (self.runner.directory / result['id'] / 'events.jsonl').read_bytes()
        self.assertEqual(self.mark(), result)
        self.assertEqual(self.path.read_bytes(), workflow)
        self.assertEqual((self.runner.directory / result['id'] / 'events.jsonl').read_bytes(), events)
        restored = WorkflowRunner(self.library)
        self.assertEqual(restored.get(result['id'])['manualPublication'], result['manualPublication'])
        self.assertFalse(restored.has_active_work())

    def test_scoped_manual_confirmation_preserves_primary_and_records_secondary_account(self):
        _, primary = self.prepare_scoped_task()
        state = publication.workflow(self.task)
        key = manager_publications.account_receipt_key('另一个账号')
        automatic_receipt = '02_分集制作/S01E01/07_质检/抖音发布/S01E01_管理器发布记录_v016_automatic.json'
        state['managerPublications'] = {key: {'account': '另一个账号', 'status': 'reviewing',
                                              'taskId': self.task['id'], 'receipt': automatic_receipt}}
        atomic_json(self.path, state)
        result = self.mark(url='https://www.douyin.com/video/secondary', note='第二账号已核实')
        state = publication.workflow(result)
        self.assertEqual(state['publication'], primary)
        scoped = state['managerPublications'][key]
        self.assertEqual(scoped['account'], '另一个账号')
        self.assertEqual(scoped['status'], 'published')
        self.assertEqual(scoped['manualConfirmation'], result['manualPublication'])
        self.assertEqual(scoped['receipt'], automatic_receipt)
        manual_receipt = scoped['manualConfirmation']['receipt']
        self.assertIn(f'_v016_{key}_', manual_receipt)
        self.assertEqual(read_json(self.root / manual_receipt), result['manualPublication'])
        self.assertEqual({item['account'] for item in manager_publications.summaries(state)},
                         {'同一账号', '另一个账号'})
        workflow = self.library.episode(result['projectId'], 'S01E01')['workflows'][0]
        self.assertTrue(workflow['managerPublishAvailable'])
        self.assertEqual({item['account'] for item in workflow['managerPublications']},
                         {'同一账号', '另一个账号'})
        self.assertEqual(self.library.project_detail(result['projectId'])['episodes'][0]['douyinPublication'], 'published')
        primary_workflow = self.library.project_detail(result['projectId'])['episodes'][0]
        self.assertTrue(primary_workflow['managerPublishAvailable'])
        self.assertEqual({item['account'] for item in primary_workflow['managerPublications']},
                         {'同一账号', '另一个账号'})
        before = self.path.read_bytes()
        events = (self.runner.directory / result['id'] / 'events.jsonl').read_bytes()
        self.assertEqual(self.mark(), result)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual((self.runner.directory / result['id'] / 'events.jsonl').read_bytes(), events)

    def test_scoped_manual_confirmation_does_not_overwrite_another_task_record(self):
        _, primary = self.prepare_scoped_task()
        state = publication.workflow(self.task)
        key = manager_publications.account_receipt_key('另一个账号')
        state['managerPublications'] = {key: {'account': '另一个账号', 'status': 'reviewing',
                                             'taskId': 'other-task', 'receipt': 'other.json'}}
        atomic_json(self.path, state)
        with self.assertRaisesRegex(ValueError, '其他任务'):
            self.mark()
        self.assertEqual(publication.workflow(self.task)['publication'], primary)
        self.assertFalse(list((self.root / '02_分集制作/S01E01/07_质检/抖音发布').glob('*人工确认发布*v016*')))

    def test_restart_recovers_a_confirmation_saved_before_the_task(self):
        completed = self.mark()
        for queue in [self.task['publishQueue'], None]:
            with self.subTest(queue=queue):
                old = copy.deepcopy(self.task)
                if queue is None:
                    old.pop('publishQueue')
                atomic_json(self.runner.directory / old['id'] / 'task.json', old)
                restored = WorkflowRunner(self.library)
                result = restored.get(old['id'])
                self.assertEqual(result['status'], 'completed')
                self.assertEqual(result['publishQueue']['state'], 'done')
                self.assertEqual(result['manualPublication'], completed['manualPublication'])
                self.assertFalse(restored.has_active_work())

    def test_running_connections_active_statuses_and_shared_sessions_cannot_be_marked(self):
        for active_set in [self.runner.workers, self.runner.clients]:
            with self.subTest(connection=type(active_set).__name__):
                if isinstance(active_set, set):
                    active_set.add(self.task['id'])
                else:
                    active_set[self.task['id']] = object()
                try:
                    with self.assertRaises(FileExistsError):
                        self.mark()
                finally:
                    if isinstance(active_set, set):
                        active_set.discard(self.task['id'])
                    else:
                        active_set.pop(self.task['id'])
        for status in ACTIVE:
            atomic_json(self.runner.directory / self.task['id'] / 'task.json', {**self.task, 'status': status})
            with self.subTest(status=status), self.assertRaises(FileExistsError):
                self.mark()
        self.runner._save(self.task)
        other = {**self.task, 'id': 'b' * 32, 'episode': 'S01E02', 'status': 'running'}
        self.runner._save(other)
        with self.assertRaises(FileExistsError):
            self.mark()
        self.assertEqual(self.runner.get(self.task['id'])['publishQueue']['state'], 'held')
        self.assertNotIn('manualConfirmation', publication.workflow(self.task)['publication'])

    def test_stale_task_version_and_invalid_or_superseded_workflows_are_rejected(self):
        for values in [{'version': 'v017'}, {'expected_updated_at': 'old-state'}]:
            with self.subTest(values=values), self.assertRaises(FileExistsError):
                self.mark(**values)
        for change in [{'episode': 'S01E02'}, {'version': 'v017'}, {'project': '其他剧目'},
                       {'status': 'superseded'}, {'finalRetention': {'status': 'superseded'}},
                       {'publishing': {'account': '其他账号'}}]:
            atomic_json(self.path, {**self.state, **change})
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.mark()
        self.path.unlink()
        with self.assertRaises(OSError):
            self.mark()

    def test_only_publication_tasks_and_valid_optional_links_are_accepted(self):
        for change in [{'target': 'review'}, {'target': 'shot_revision'},
                       {'phase': 'production', 'publishQueue': None}]:
            atomic_json(self.runner.directory / self.task['id'] / 'task.json', {**self.task, **change})
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.mark()
        self.runner._save(self.task)
        for url in ['javascript:alert(1)', 'file:///C:/test', 'https://', 'https://user:password@example.com', 'https://example.com/a b']:
            with self.subTest(url=url), self.assertRaises(ValueError):
                self.mark(url=url)
        self.assertFalse(list(self.episode.glob('07_质检/抖音发布/*人工确认*')))

    def test_manual_confirmation_never_qualifies_for_automatic_session_deletion(self):
        state = copy.deepcopy(self.state)
        state['publication']['verification'] = {'platform': 'douyin', 'source': 'creator_ui',
                                                'url': 'https://www.douyin.com/video/123', 'observedAt': self.task['createdAt']}
        atomic_json(self.path, state)
        result = self.mark()
        self.assertTrue(publication.verified(publication.workflow(result)))
        self.assertFalse(published_session(result))

    def test_changed_workflow_and_out_of_episode_receipt_do_not_overwrite_records(self):
        with patch('backend.app.drama.manual_publication.safe_path', return_value=self.base / 'outside.json'):
            with self.assertRaises(ValueError):
                self.mark()
        self.assertFalse((self.base / 'outside.json').exists())
        changed = {**self.state, 'changedExternally': True}
        def write_with_external_change(path, value):
            atomic_json(path, value)
            if path != self.path:
                atomic_json(self.path, changed)
        with patch('backend.app.drama.manual_publication.atomic_json', side_effect=write_with_external_change):
            with self.assertRaises(FileExistsError):
                self.mark()
        self.assertEqual(read_json(self.path), changed)
        self.assertEqual(self.runner.get(self.task['id'])['publishQueue']['state'], 'held')

    def test_api_validates_payload_and_conflicts_without_model_access(self):
        app = create_app(data_dir=self.base / 'api-data', configure_app=register)
        self.addCleanup(app.state.engine.close)
        runner = app.state.drama_runner
        app.state.drama_library.set_workspace(str(self.base / 'workspace'))
        runner._save(self.task)
        client = TestClient(app, base_url='http://127.0.0.1')
        path = f"/api/drama/ai/tasks/{self.task['id']}/mark-published"
        payload = {'version': 'v016', 'expectedUpdatedAt': self.task['updatedAt']}
        self.assertEqual(client.post(path, json={}).status_code, 422)
        self.assertEqual(client.post(path, json={**payload, 'version': 'v017'}).status_code, 409)
        runner.workers.add(self.task['id'])
        try:
            self.assertEqual(client.post(path, json=payload).status_code, 409)
        finally:
            runner.workers.discard(self.task['id'])
        self.assertEqual(client.post(path, json={**payload, 'url': 'file:///C:/bad'}).status_code, 400)
        with patch.object(runner, '_launch') as launch:
            response = client.post(path, json=payload)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()['publishQueue']['state'], 'done')
            launch.assert_not_called()


    def test_discard_voids_primary_record_and_frees_the_account(self):
        """用户在平台手动删除作品后作废记录：主记录 cancelled、工作流回到可发布、队列释放、原回执保留。"""
        self.runner._save({**self.task, 'status': 'completed', 'stage': '发布核验完成',
                           'publishQueue': {'state': 'done', 'account': '同一账号', 'attempted': True}})
        atomic_json(self.path, {**self.state, 'status': 'reviewing',
                                'publication': {**self.state['publication'], 'status': 'reviewing'}})
        self.task = self.runner.get(self.task['id'])
        original_receipt = self.old_receipt.read_bytes()
        result = self.discard(note='已在抖音手动删除')
        self.assertEqual(result['status'], 'completed')
        self.assertEqual(result['stage'], '发布记录已作废')
        self.assertEqual(result['publishQueue']['state'], 'done')
        self.assertIn('重新发布本版成片', result['message'])
        state = publication.workflow(result)
        self.assertEqual(state['status'], 'ready_to_publish')
        self.assertEqual(state['publication']['status'], 'cancelled')
        self.assertEqual(state['publication']['account'], '同一账号')
        self.assertEqual(state['publication']['discardNote'], '已在抖音手动删除')
        void_receipt = read_json(self.root / state['publication']['discardReceipt'])
        self.assertEqual(void_receipt['status'], 'cancelled')
        self.assertEqual(void_receipt['originalStatus'], 'reviewing')
        self.assertEqual(void_receipt['note'], '已在抖音手动删除')
        self.assertEqual(self.old_receipt.read_bytes(), original_receipt)
        self.assertEqual(manager_publications.summaries(state), [])
        self.assertFalse(manager_publications.has_scoped_publication(state, pending_only=True))
        # 再作废一次：记录已是 cancelled，不再可作废
        with self.assertRaisesRegex(ValueError, '才能作废'):
            self.discard()

    def test_discard_voids_scoped_record_even_with_click_evidence(self):
        """clickAttemptedAt 也会占道；作废后该账号必须能重新过 assert_can_publish。"""
        _, _ = self.prepare_scoped_task()
        state = publication.workflow(self.task)
        key = manager_publications.account_receipt_key('另一个账号')
        state['managerPublications'] = {key: {'account': '另一个账号', 'status': 'reviewing',
                                              'taskId': self.task['id'], 'publishClickedAt': '2026-11-02T11:30:00+08:00'}}
        atomic_json(self.path, state)
        entry = manager_publications.entry_for_task(self.task, state)
        with self.assertRaisesRegex(ValueError, '已有本版发布'):
            manager_publications.assert_can_publish(self.task, state)
        self.assertTrue(manager_publications._is_submission(entry))
        result = self.discard()
        state = publication.workflow(result)
        scoped = state['managerPublications'][key]
        self.assertEqual(scoped['status'], 'cancelled')
        self.assertEqual(scoped['account'], '另一个账号')
        self.assertIn('_v016_', scoped['discardReceipt'])
        self.assertTrue((self.root / scoped['discardReceipt']).exists())
        self.assertFalse(manager_publications._is_submission(scoped))
        self.assertFalse(manager_publications.has_scoped_publication(state, pending_only=True))
        # 释放后同账号可重新发布（不再抛「已有本版发布」）
        manager_publications.assert_can_publish(self.task, state)
        self.assertEqual(result['publishQueue']['state'], 'done')

    def test_discard_rejects_published_records_and_running_tasks(self):
        atomic_json(self.path, {**self.state, 'status': 'published',
                                'publication': {**self.state['publication'], 'status': 'published'}})
        with self.assertRaisesRegex(ValueError, '才能作废'):
            self.discard()
        atomic_json(self.path, {**self.state, 'status': 'reviewing',
                                'publication': {**self.state['publication'], 'status': 'reviewing'}})
        self.runner.workers.add(self.task['id'])
        try:
            with self.assertRaisesRegex(FileExistsError, '仍在运行'):
                self.discard()
        finally:
            self.runner.workers.discard(self.task['id'])
        with self.assertRaisesRegex(FileExistsError, '版本已变化'):
            self.discard(version='v017')

    def test_discard_api_route_releases_queue(self):
        app = create_app(data_dir=self.base / 'api-data', configure_app=register)
        self.addCleanup(app.state.engine.close)
        runner = app.state.drama_runner
        app.state.drama_library.set_workspace(str(self.base / 'workspace'))
        runner._save(self.task)
        client = TestClient(app, base_url='http://127.0.0.1')
        path = f"/api/drama/ai/tasks/{self.task['id']}/discard-publication"
        payload = {'version': 'v016', 'expectedUpdatedAt': self.task['updatedAt']}
        self.assertEqual(client.post(path, json={}).status_code, 422)
        self.assertEqual(client.post(path, json={**payload, 'version': 'v017'}).status_code, 409)
        runner.workers.add(self.task['id'])
        try:
            self.assertEqual(client.post(path, json=payload).status_code, 409)
        finally:
            runner.workers.discard(self.task['id'])
        response = client.post(path, json=payload)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()['publishQueue']['state'], 'done')
        self.assertEqual(publication.workflow(self.task)['publication']['status'], 'cancelled')


if __name__ == '__main__':
    unittest.main()
