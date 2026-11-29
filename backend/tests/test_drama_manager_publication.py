"""Manager-owned Chrome publication: prepare, confirm, abandon, and restart states."""
from __future__ import annotations

import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from backend.app.drama import browser_channel, final_review, manager_publications, publication
from backend.app.drama.api import register
from backend.app.drama.final_review import workflow_path
from backend.app.drama.library import Library, atomic_json, digest, read_json, stamp
from backend.app.drama.runner import WorkflowRunner
from backend.app.standalone.api import create_app

FAKE_CHANNEL = {'chrome': 'C:/Chrome/chrome.exe', 'chromeReady': True,
                'profile': 'C:/data/publish-chrome', 'profileReady': True,
                'loginRequired': False, 'port': 9333, 'running': True, 'browser': 'Chrome/156'}


class ManagerPublicationCase(unittest.TestCase):
    def setUp(self):
        temporary_root = Path(__file__).resolve().parents[2] / 'tmp'
        temporary_root.mkdir(exist_ok=True)
        temporary = tempfile.TemporaryDirectory(prefix='manager-publish-test-', dir=temporary_root)
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.root = self.base / 'workspace/01_剧集项目/管理器发布夹具'
        self.episode = 'S01E01'
        self.ep = self.root / '02_分集制作' / self.episode
        self.ep.mkdir(parents=True)
        self.final = self.root / '03_交付成片/S01E01/S01E01_成片_v001.mp4'
        self.final.parent.mkdir(parents=True)
        self.final.write_bytes(b'manager publication fixture final')
        self.state_path = self.ep / '06_后期工程/工作流/S01E01_工作流_v001.json'
        self.state = {'project': self.root.name, 'episode': self.episode, 'version': 'v001',
                      'status': 'ready_for_review',
                      'finalVideo': {'path': self.final.relative_to(self.root).as_posix(),
                                     'sha256': digest(self.final), 'durationSeconds': 45.25,
                                     'sizeBytes': self.final.stat().st_size},
                      'publishing': {'account': 'fixture-account', 'title': '测试标题',
                                     'description': '测试简介文案', 'tags': ['测试话题'],
                                     'collection': {'mode': 'name', 'name': ''}, 'declaration': ''},
                      'covers': {}}
        atomic_json(self.state_path, self.state)
        self.library = Library(self.base / 'data')
        self.pid = self.library.set_workspace(str(self.base / 'workspace'))['projects'][0]['id']
        self.runner = WorkflowRunner(self.library)
        self.skill = self.base / 'SKILL.md'
        self.skill.write_text('offline fixture only', encoding='utf-8')
        self.runner.save_settings({'codexExe': sys.executable, 'skillPath': str(self.skill)})
        self.status_patch = patch.object(browser_channel, 'status', return_value=dict(FAKE_CHANNEL))
        self.status_patch.start()
        self.addCleanup(self.status_patch.stop)

    def detail(self):
        return self.library.episode(self.pid, self.episode)

    def approve(self):
        detail = self.detail()
        final = next(item for item in detail['videos'] if item['kind'] == 'final')
        return self.runner.review_final(self.pid, self.episode, final['id'],
                                        detail['workflows'][0]['workflowSha256'], final['sha256'])

    def set_account(self, account: str):
        state = read_json(self.state_path)
        state.setdefault('publishing', {})['account'] = account
        atomic_json(self.state_path, state)

    def create_task(self, *, auto_publish=False):
        self.approve()
        final = next(item for item in self.detail()['videos'] if item['kind'] == 'final')
        with patch.object(self.runner, '_manager_launch') as launch, patch.object(self.runner, '_launch') as agent:
            task = self.runner.publish_final_with_manager(self.pid, self.episode, final['id'], final['sha256'],
                                                           auto_publish=auto_publish)
        launch.assert_called_once_with(task['id'], 'prepare')
        agent.assert_not_called()
        return task

    def write_preparation(self, task, *, state='awaiting_publish_confirm', click=False):
        directory = self.ep / '07_质检/抖音发布'
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f"S01E01_管理器发布准备_{task['id'][:8]}_v001.json"
        account = task.get('managerTargetAccount') or read_json(self.state_path).get('publishing', {}).get('account', '')
        record = {'id': task['id'][:8] + '_prep', 'state': state, 'taskId': task['id'],
                  'episode': self.episode, 'version': 'v001', 'method': 'manager_chrome_cdp',
                  'startedAt': stamp(), 'preparedAt': stamp(), 'account': account,
                  'targetId': 'target-1', 'url': browser_channel.UPLOAD_URL,
                  'title': '测试标题', 'description': '测试简介文案', 'tags': ['测试话题'],
                  'collection': '', 'declaration': '', 'evidence': [],
                  'coverSelection': {'method': 'douyin_ai_recommendation', 'recommendationIndex': 1},
                  'publishClicked': False, 'publishClickCount': 1 if click else 0,
                  'clickAttemptedAt': stamp() if click else '',
                  'preparationPath': path.relative_to(self.root).as_posix()}
        atomic_json(path, record)
        task = self.runner.get(task['id'])
        task['browserPreparation'] = record
        self.runner._save(task)
        return self.runner.get(task['id'])

    def prepare(self, task):
        def fake_prepare(data_dir, current, state, cover_fallback=None, previous=None):
            self.write_preparation(current)
            return self.runner._manager_preparation(self.runner.get(current['id']))
        with patch.object(self.runner, '_manager_wait_slot', return_value=True), \
                patch.object(browser_channel, 'prepare', side_effect=fake_prepare) as prepare_call:
            self.runner._manager_prepare_work(task['id'])
        self.assertTrue(prepare_call.called)
        return self.runner.get(task['id'])

    def test_manager_publish_requires_human_review_and_never_starts_an_agent(self):
        final = next(item for item in self.detail()['videos'] if item['kind'] == 'final')
        with self.assertRaises(FileExistsError):
            self.runner.publish_final_with_manager(self.pid, self.episode, final['id'], final['sha256'])
        self.assertEqual(self.runner.list_tasks(), [])
        task = self.create_task()
        self.assertEqual(task['publishChannel'], 'manager')
        self.assertEqual(task['coverSource'], 'douyin_recommended')
        self.assertEqual(task['publishQueue']['state'], 'held')
        self.assertEqual(task['publishQueue']['account'], 'fixture-account')
        self.assertEqual(task['status'], 'starting')
        self.assertEqual(task['reviewedFinal']['sha256'], digest(self.final))
        self.assertEqual(task['sessionId'], '')

    def test_manager_publish_can_register_a_missing_account(self):
        atomic_json(self.state_path, {**self.state, 'publishing': {}})
        self.approve()
        final = next(item for item in self.detail()['videos'] if item['kind'] == 'final')
        with self.assertRaises(publication.AccountRequired) as raised:
            self.runner.publish_final_with_manager(self.pid, self.episode, final['id'], final['sha256'])
        self.assertIn('发布账号', str(raised.exception))
        self.assertEqual(self.runner.list_tasks(), [])
        with patch.object(self.runner, '_manager_launch') as launch:
            task = self.runner.publish_final_with_manager(self.pid, self.episode, final['id'], final['sha256'],
                                                          account='补填账号')
        launch.assert_called_once_with(task['id'], 'copy_fill')
        self.assertEqual(task['publishQueue']['account'], '补填账号')
        self.assertEqual(task['publishQueue']['state'], 'held')
        state = read_json(self.state_path)
        self.assertEqual(state['publishing']['account'], '补填账号')
        self.assertEqual(state['publishing']['accountRecordedBy'], 'manager_user')

    def test_manager_can_publish_reviewed_final_to_second_account_after_first_published(self):
        self.approve()
        original = read_json(self.state_path)
        original.update(status='published', publication={
            'status': 'published', 'account': 'fixture-account', 'verification': {
                'platform': 'douyin', 'source': 'creator_ui', 'url': browser_channel.MANAGE_URL, 'observedAt': stamp()}})
        atomic_json(self.state_path, original)
        final = next(item for item in self.detail()['videos'] if item['kind'] == 'final')

        with self.assertRaisesRegex(ValueError, '本版已有发布'):
            self.runner.publish_final_with_manager(self.pid, self.episode, final['id'], final['sha256'],
                                                   account='FIXTURE-ACCOUNT')
        with patch.object(self.runner, '_manager_launch') as launch:
            second = self.runner.publish_final_with_manager(self.pid, self.episode, final['id'], final['sha256'],
                                                            account='fixture-secondary', auto_publish=False)
        launch.assert_called_once_with(second['id'], 'prepare')
        self.assertEqual(second['publishQueue']['account'], 'fixture-secondary')
        second = self.prepare(second)
        self.assertEqual(second['status'], 'needs_user')
        self.assertEqual(second['browserPreparation']['account'], 'fixture-secondary')
        self.runner._reconcile_publication_holders(self.runner.list_tasks())
        self.assertEqual(self.runner.get(second['id'])['status'], 'needs_user')
        self.assertEqual(original, read_json(self.state_path))

        latest = read_json(self.state_path)
        manager_publications.save_result(second, latest, {
            'status': 'reviewing', 'verification': original['publication']['verification']})
        atomic_json(self.state_path, latest)
        self.runner._reconcile_publication_holders(self.runner.list_tasks())
        self.assertEqual(self.runner.get(second['id'])['status'], 'completed')
        self.assertEqual(read_json(self.state_path)['publication'], original['publication'])
        with self.assertRaisesRegex(ValueError, 'fixture-secondary.*不能重复'):
            self.runner.publish_final_with_manager(self.pid, self.episode, final['id'], final['sha256'],
                                                   account='fixture-secondary')

    def test_different_account_label_cannot_bypass_an_existing_creator_uid(self):
        state = {**self.state, 'status': 'published', 'publication': {
            'status': 'published', 'account': 'old-account-label',
            'accountIdentity': {'identity': {'uid': '101'}}}}
        task = {'projectRoot': str(self.root), 'id': 'new-task', 'managerTargetAccount': 'new-label',
                'publishQueue': {'account': 'new-label'}}
        manager_publications.assert_can_publish(task, state)
        with self.assertRaisesRegex(ValueError, 'old-account-label.*不能重复'):
            manager_publications.assert_can_publish(task, state, identity={'uid': '101', 'unique_id': 'new-label'})

    def test_prepare_records_the_page_and_stops_before_the_publish_button(self):
        task = self.prepare(self.create_task())
        self.assertEqual(task['status'], 'needs_user')
        self.assertEqual(task['stage'], '等待你确认发布')
        self.assertEqual(task['browserPreparation']['state'], 'awaiting_publish_confirm')
        self.assertFalse(task['browserPreparation']['clickAttemptedAt'])
        self.assertEqual(task['publishQueue']['state'], 'held')
        self.assertIn('尚未点击发布', task['message'])

    def test_manager_prepare_uses_the_workflow_account_selected_for_the_task(self):
        self.set_account('manual-account')
        task = self.create_task()
        self.assertEqual(task['publishQueue']['account'], 'manual-account')
        captured = {}

        def fake_prepare(data_dir, current, state, cover_fallback=None, previous=None):
            captured['taskAccount'] = current['publishQueue']['account']
            captured['workflowAccount'] = state['publishing']['account']
            self.write_preparation(current)
            return self.runner._manager_preparation(self.runner.get(current['id']))

        with patch.object(self.runner, '_manager_wait_slot', return_value=True), \
                patch.object(browser_channel, 'prepare', side_effect=fake_prepare):
            self.runner._manager_prepare_work(task['id'])

        self.assertEqual(captured, {'taskAccount': 'manual-account', 'workflowAccount': 'manual-account'})
        preparation = self.runner.get(task['id'])['browserPreparation']
        self.assertEqual(preparation['account'], 'manual-account')

    def test_account_identity_mismatch_blocks_before_click_and_releases_browser_slot(self):
        task = self.create_task()
        with patch.object(browser_channel, 'prepare',
                          side_effect=browser_channel.AccountIdentityError('Chrome 当前登录账号与任务账号不一致')) as prepare:
            self.runner._manager_prepare_work(task['id'])

        result = self.runner.get(task['id'])
        prepare.assert_called_once()
        self.assertEqual(result['status'], 'blocked')
        self.assertEqual(result['stage'], 'browser_account')
        self.assertEqual(result['publishQueue']['state'], 'paused')
        self.assertEqual(result['publishQueue']['releaseReason'], 'account_unverified')
        self.assertFalse(result['publishQueue'].get('attempted', False))
        self.assertFalse(result['browserPreparation'].get('clickAttemptedAt'))
        self.assertEqual(result['browserPreparation'].get('publishClickCount', 0), 0)
        acquired = self.runner.browser_lock.acquire(timeout=1)
        self.assertTrue(acquired, '账号身份不匹配且尚未提交时必须释放共享浏览器队列')
        if acquired:
            self.runner.browser_lock.release()

    def test_confirm_account_identity_mismatch_blocks_before_click_and_allows_reprepare(self):
        task = self.prepare(self.create_task())
        prepared = task['browserPreparation']
        original_account = task['publishQueue']['account']
        with patch.object(self.runner, '_manager_launch') as launch:
            confirmed = self.runner.browser_confirm(task['id'], task['updatedAt'])
            launch.assert_called_once_with(task['id'], 'publish')

        with patch.object(browser_channel, 'publish',
                          side_effect=browser_channel.AccountIdentityError(
                              'Chrome 当前登录账号与任务账号不一致')) as publish:
            self.runner._manager_publish_work(task['id'])

        blocked = self.runner.get(task['id'])
        publish.assert_called_once()
        self.assertEqual(blocked['status'], 'blocked')
        self.assertEqual(blocked['stage'], 'browser_account')
        self.assertEqual(blocked['publishQueue']['state'], 'paused')
        self.assertEqual(blocked['publishQueue']['releaseReason'], 'account_unverified')
        self.assertFalse(blocked['publishQueue'].get('attempted', False))
        self.assertEqual(blocked['publishQueue']['account'], original_account)
        self.assertEqual(blocked['browserPreparation']['preparationPath'], prepared['preparationPath'])
        self.assertFalse(blocked['browserPreparation'].get('clickAttemptedAt'))
        self.assertEqual(blocked['browserPreparation'].get('publishClickCount', 0), 0)

        # A fixture may have edited the workflow while the task was blocked.  The
        # task's selected account remains authoritative; do not silently retarget it.
        self.set_account('fixture-edited-account')
        with self.assertRaisesRegex(ValueError, '工作流发布账号已变化'):
            self.runner.browser_prepare(task['id'], blocked['updatedAt'])
        still_blocked = self.runner.get(task['id'])
        self.assertEqual(still_blocked['publishQueue']['account'], original_account)
        self.assertEqual(still_blocked['publishQueue']['state'], 'paused')

        self.set_account(original_account)
        with patch.object(self.runner, '_manager_launch') as launch:
            reprepared = self.runner.browser_prepare(task['id'], still_blocked['updatedAt'])
            launch.assert_called_once_with(task['id'], 'prepare')
        self.assertEqual(reprepared['publishQueue']['account'], original_account)

        captured = {}

        def fake_prepare(data_dir, current, state, cover_fallback=None, previous=None):
            captured['taskAccount'] = current['publishQueue']['account']
            captured['workflowAccount'] = state['publishing']['account']
            self.write_preparation(current)
            return self.runner._manager_preparation(self.runner.get(current['id']))

        with patch.object(self.runner, '_manager_wait_slot', return_value=True), \
                patch.object(browser_channel, 'prepare', side_effect=fake_prepare):
            self.runner._manager_prepare_work(task['id'])

        finished_prepare = self.runner.get(task['id'])
        self.assertEqual(captured, {'taskAccount': original_account, 'workflowAccount': original_account})
        self.assertEqual(finished_prepare['publishQueue']['account'], original_account)
        self.assertEqual(finished_prepare['browserPreparation']['account'], original_account)
        self.assertEqual(finished_prepare['status'], 'needs_user')

    def test_confirm_launches_one_manager_publish_and_completes_the_queue(self):
        task = self.prepare(self.create_task())
        with patch.object(self.runner, '_manager_launch') as launch:
            confirmed = self.runner.browser_confirm(task['id'], task['updatedAt'])
            launch.assert_called_once_with(task['id'], 'publish')
        self.assertEqual(confirmed['status'], 'starting')
        self.assertIn('已收到你的发布确认', confirmed['message'])
        preparation = confirmed['browserPreparation']
        result = {'preparation': {**preparation, 'state': 'published',
                                  'clickAttemptedAt': stamp(), 'publishClickCount': 1},
                  'status': 'reviewing', 'receiptPath': '02_分集制作/S01E01/07_质检/抖音发布/记录.json',
                  'verification': {'platform': 'douyin', 'source': 'creator_ui'},
                  'publishClickedAt': stamp()}
        with patch.object(browser_channel, 'publish', return_value=result) as publish:
            self.runner._manager_publish_work(task['id'])
        finished = self.runner.get(task['id'])
        publish.assert_called_once()
        self.assertEqual(finished['status'], 'completed')
        self.assertEqual(finished['stage'], '发布核验完成')
        self.assertEqual(finished['publishQueue']['state'], 'done')
        self.assertIn('审核中', finished['message'])
        with self.assertRaises(ValueError):
            self.runner.browser_confirm(task['id'], finished['updatedAt'])

    def test_auto_publish_chains_prepare_into_publish_without_deadlock(self):
        # One-click auto publish runs publish inline from the prepare worker while that worker
        # already holds browser_lock; a non-reentrant lock would self-deadlock the same thread.
        final = next(item for item in self.detail()['videos'] if item['kind'] == 'final')
        self.approve()
        with patch.object(self.runner, '_manager_launch'), patch.object(self.runner, '_launch'):
            created = self.runner.publish_final_with_manager(self.pid, self.episode, final['id'],
                                                              final['sha256'], auto_publish=True)
        task = self.runner.get(created['id'])
        task.update(status='blocked', stage='AI 补齐文案未完成', copyFillAvailable=True,
                    copyFill={'state': 'failed', 'lastError': '本轮已结束但缺少结构化结果'})
        self.runner._save(task)
        with patch.object(self.runner, '_manager_launch') as launch:
            task = self.runner.browser_prepare(task['id'], task['updatedAt'])
        launch.assert_called_once_with(task['id'], 'prepare')
        self.assertTrue(task['autoPublish'])
        self.assertEqual(task['copyFill']['state'], 'completed')
        self.assertNotIn('lastError', task['copyFill'])
        self.assertNotIn('copyFillAvailable', task)
        self.assertIn('按原授权自动点击发布一次', task['message'])

        def fake_prepare(data_dir, current, state, cover_fallback=None, previous=None):
            self.write_preparation(current)
            return self.runner._manager_preparation(self.runner.get(current['id']))

        result = {'preparation': {'state': 'published', 'clickAttemptedAt': stamp(),
                                  'publishClickCount': 1, 'preparationPath': ''},
                  'status': 'reviewing',
                  'receiptPath': '02_分集制作/S01E01/07_质检/抖音发布/记录.json',
                  'verification': {'platform': 'douyin', 'source': 'creator_ui'},
                  'publishClickedAt': stamp()}
        outcome = {}

        def run():
            with patch.object(self.runner, '_manager_wait_slot', return_value=True), \
                    patch.object(browser_channel, 'prepare', side_effect=fake_prepare), \
                    patch.object(browser_channel, 'publish', return_value=result) as publish:
                self.runner._manager_prepare_work(task['id'])
                outcome['status'] = self.runner.get(task['id'])['status']
                outcome['publishCalls'] = publish.call_count

        worker = threading.Thread(target=run, daemon=True)
        worker.start()
        worker.join(5)
        self.assertFalse(worker.is_alive(), 'prepare→publish 内联调用应可重入 browser_lock，不得死锁')
        self.assertEqual('completed', outcome.get('status'))
        self.assertEqual(1, outcome.get('publishCalls'))
        finished = self.runner.get(task['id'])
        self.assertEqual('发布核验完成', finished['stage'])
        self.assertEqual('done', finished['publishQueue']['state'])

    def test_unverified_click_keeps_the_slot_and_blocks_a_second_click(self):
        task = self.prepare(self.create_task())
        with patch.object(self.runner, '_manager_launch'):
            self.runner.browser_confirm(task['id'], task['updatedAt'])
        task = self.runner.get(task['id'])

        def fail(*args, **kwargs):
            self.write_preparation(task, state='unverified', click=True)
            raise browser_channel.UnverifiedPublish('作品管理没有找到本集标题', clicked=True)

        with patch.object(browser_channel, 'publish', side_effect=fail):
            self.runner._manager_publish_work(task['id'])
        result = self.runner.get(task['id'])
        self.assertEqual(result['status'], 'needs_user')
        self.assertEqual(result['stage'], '发布结果待人工核对')
        self.assertEqual(result['publishQueue']['state'], 'held')
        self.assertTrue(result['publishQueue']['attempted'])
        self.assertIn('不会再次自动点击发布', result['message'])
        with self.assertRaisesRegex(ValueError, '点击记录'):
            self.runner.browser_confirm(result['id'], result['updatedAt'])
        with self.assertRaisesRegex(ValueError, '点击记录'):
            self.runner.browser_prepare(result['id'], result['updatedAt'])
        self.assertEqual(self.runner.get(task['id'])['publishQueue']['state'], 'held')

    def test_abandon_releases_the_queue_only_before_any_click(self):
        task = self.prepare(self.create_task())
        with patch.object(browser_channel, 'abandon',
                          return_value={**self.runner._manager_preparation(task), 'state': 'abandoned'}) as abandon:
            result = self.runner.browser_abandon(task['id'], task['updatedAt'])
        abandon.assert_called_once()
        self.assertEqual(result['status'], 'blocked')
        self.assertEqual(result['publishQueue']['state'], 'paused')
        self.assertEqual(result['publishQueue']['releaseReason'], 'not_submitted')
        self.assertIn('尚未点击发布', result['message'])
        clicked = self.write_preparation(task, state='unverified', click=True)
        with self.assertRaisesRegex(ValueError, '点击记录'):
            self.runner.browser_abandon(clicked['id'], clicked['updatedAt'])

    def test_restart_recovers_clicked_and_unclicked_manager_tasks_without_resubmitting(self):
        task = self.write_preparation(self.create_task(), state='publishing', click=True)
        atomic_json(self.runner.directory / task['id'] / 'task.json', {**task, 'status': 'starting'})
        restored = WorkflowRunner(self.library)
        result = restored.get(task['id'])
        self.assertEqual(result['status'], 'needs_user')
        self.assertEqual(result['stage'], '发布结果待核对')
        self.assertEqual(result['publishQueue']['state'], 'held')
        self.assertTrue(result['publishQueue']['attempted'])
        queued = {**task, 'id': 'c' * 32, 'status': 'queued_for_publish',
                  'browserPreparation': {}, 'publishQueue': {**task['publishQueue'], 'state': 'queued'}}
        atomic_json(self.runner.directory / queued['id'] / 'task.json', queued)
        restored = WorkflowRunner(self.library)
        result = restored.get(queued['id'])
        self.assertEqual(result['status'], 'interrupted')
        self.assertEqual(result['publishQueue']['state'], 'cancelled')
        self.assertEqual(result['browserPreparation'], {})
        self.assertFalse(restored.has_active_work())

    def test_api_exposes_channel_status_and_manager_actions(self):
        app = create_app(data_dir=self.base / 'api-data', configure_app=register)
        self.addCleanup(app.state.engine.close)
        client = TestClient(app, base_url='http://127.0.0.1')
        client.put('/api/drama/workspace', json={'path': str(self.base / 'workspace')})
        app.state.drama_runner.save_settings({'codexExe': sys.executable, 'skillPath': str(self.skill)})
        base = f'/api/drama/projects/{self.pid}/episodes/{self.episode}'
        detail = client.get(base).json()
        item = next(current for current in detail['videos'] if current['kind'] == 'final')
        path = base + f"/finals/{item['id']}"
        self.assertEqual(client.post(path + '/review', json={
            'sha256': item['sha256'], 'workflowSha256': detail['workflows'][0]['workflowSha256']}).status_code, 200)
        with patch.object(app.state.drama_runner, '_manager_launch'):
            self.assertEqual(client.post(path + '/publish-manager', json={'sha256': item['sha256']}).status_code, 201)
            status = client.get('/api/drama/ai/browser-channel')
            self.assertEqual(status.status_code, 200, status.text)
            self.assertTrue(status.json()['chromeReady'])
            tasks = client.get('/api/drama/ai/tasks').json()
            task = next(current for current in tasks if current.get('publishChannel') == 'manager')
            listed = client.post(f"/api/drama/ai/tasks/{task['id']}/browser-prepare",
                                 json={'expectedUpdatedAt': task['updatedAt']})
            self.assertEqual(listed.status_code, 200, listed.text)
            current = next(current for current in client.get('/api/drama/ai/tasks').json()
                           if current['id'] == task['id'])
            self.assertEqual(client.post(f"/api/drama/ai/tasks/{task['id']}/browser-confirm",
                                         json={'expectedUpdatedAt': current['updatedAt']}).status_code, 400)
            self.assertEqual(client.post(f"/api/drama/ai/tasks/{task['id']}/browser-abandon",
                                         json={'expectedUpdatedAt': current['updatedAt']}).status_code, 200)

    def test_browser_account_enrollment_routes_use_local_data_and_reject_cross_origin(self):
        from backend.app.drama import browser_accounts

        app = create_app(data_dir=self.base / 'accounts-api-data', configure_app=register)
        self.addCleanup(app.state.engine.close)
        data_dir = app.state.drama_library.data_dir
        enrollment_id = 'a' * 32
        pending = {'accounts': [], 'pending': {'id': enrollment_id}}
        account = {'account': 'creator_b', 'nickname': '测试乙号', 'douyinId': 'creator_b'}
        registered = {'accounts': [account], 'pending': None}
        route = '/api/drama/ai/browser-accounts'
        with TestClient(app, base_url='http://127.0.0.1') as client, \
                patch.object(browser_accounts, 'list_accounts', return_value=registered) as list_accounts, \
                patch.object(browser_accounts, 'begin_enrollment', return_value=pending) as begin, \
                patch.object(browser_accounts, 'poll_enrollment', return_value=registered) as check, \
                patch.object(browser_accounts, 'cancel_enrollment', return_value=registered) as cancel, \
                patch.object(browser_accounts, 'import_legacy', return_value=registered) as import_old:
            self.assertTrue(client.get('/api/drama/ai/settings').json()['managerAccountSettingsSupported'])
            self.assertEqual(client.get(route).json(), registered)
            self.assertEqual(client.post(route + '/enroll', headers={'Origin': 'https://example.test'}).status_code, 403)
            begin.assert_not_called()
            self.assertEqual(client.post(route + '/enroll').json(), pending)
            self.assertEqual(client.post(route + '/enroll/invalid/check').status_code, 422)
            self.assertEqual(client.post(f'{route}/enroll/{enrollment_id}/check').json(), registered)
            self.assertEqual(client.delete(f'{route}/enroll/{enrollment_id}').json(), registered)
            self.assertEqual(client.post(route + '/import-legacy').json(), registered)
        list_accounts.assert_called_once_with(data_dir)
        begin.assert_called_once_with(data_dir)
        check.assert_called_once_with(data_dir, enrollment_id)
        cancel.assert_called_once_with(data_dir, enrollment_id)
        import_old.assert_called_once_with(data_dir)

    def blank_copy(self):
        state = read_json(self.state_path)
        state['publishing']['title'] = ''
        state['publishing']['description'] = ''
        atomic_json(self.state_path, state)

    def fill_copy_task(self):
        task = self.create_task()
        self.blank_copy()
        return self.runner.get(task['id'])

    def test_publish_manager_auto_fills_missing_copy_before_publishing(self):
        self.approve()
        final = next(item for item in self.detail()['videos'] if item['kind'] == 'final')
        self.blank_copy()
        with patch.object(self.runner, '_manager_launch') as launch, patch.object(self.runner, '_launch') as agent:
            task = self.runner.publish_final_with_manager(self.pid, self.episode, final['id'], final['sha256'])
        # Missing copy no longer dead-ends: the task is created on the manager channel and the first
        # worker is the copy-fill Agent turn (not a doomed Chrome prepare); no agent publish is started.
        self.assertEqual(task['publishChannel'], 'manager')
        self.assertTrue(task['autoPublish'])
        self.assertEqual(task['status'], 'starting')
        self.assertEqual(task['stage'], 'AI 补齐发布文案')
        self.assertEqual(task['copyFill']['state'], 'running')
        launch.assert_called_once_with(task['id'], 'copy_fill')
        agent.assert_not_called()

    def test_publish_manager_blocks_when_copy_missing_and_no_agent_ready(self):
        self.approve()
        final = next(item for item in self.detail()['videos'] if item['kind'] == 'final')
        self.blank_copy()
        with patch.object(self.runner, 'settings', return_value={'ready': False, 'model': ''}), \
                patch.object(self.runner, '_manager_launch') as launch:
            task = self.runner.publish_final_with_manager(self.pid, self.episode, final['id'], final['sha256'])
        self.assertEqual(task['status'], 'blocked')
        self.assertTrue(task['copyFillAvailable'])
        self.assertIn('缺少发布标题或简介', task['message'])
        launch.assert_not_called()

    def test_reprepare_explains_missing_copy_when_no_agent_is_ready(self):
        task = self.fill_copy_task()
        with patch.object(self.runner, 'settings', return_value={'ready': False}), \
                patch.object(self.runner, '_manager_launch') as launch:
            with self.assertRaisesRegex(ValueError, '缺少发布标题或简介.*AI 设置'):
                self.runner.browser_prepare(task['id'], task['updatedAt'])
        launch.assert_not_called()

    def test_reprepare_routes_an_over_limit_title_back_into_copy_fill(self):
        task = self.fill_copy_task()
        state = read_json(self.state_path)
        state['publishing'].update(title='超长标题' + '字' * 30, description='有效简介文案')
        atomic_json(self.state_path, state)
        self.assertTrue(publication.title_over_limit(state))
        self.assertFalse(publication.copy_missing(state))
        with patch.object(self.runner, '_manager_launch') as launch:
            updated = self.runner.browser_prepare(task['id'], task['updatedAt'])
        launch.assert_called_once_with(task['id'], 'copy_fill')
        self.assertEqual(updated['stage'], 'AI 补齐发布文案')

    def test_reprepare_explains_over_limit_title_when_no_agent_is_ready(self):
        task = self.fill_copy_task()
        state = read_json(self.state_path)
        state['publishing'].update(title='超长标题' + '字' * 30, description='有效简介文案')
        atomic_json(self.state_path, state)
        with patch.object(self.runner, 'settings', return_value={'ready': False}), \
                patch.object(self.runner, '_manager_launch') as launch:
            with self.assertRaisesRegex(ValueError, '超过抖音 30 字限制'):
                self.runner.browser_prepare(task['id'], task['updatedAt'])
        launch.assert_not_called()

    def test_copy_fill_turn_fails_closed_when_the_title_still_exceeds_the_limit(self):
        task = self.fill_copy_task()
        state = read_json(self.state_path)
        state['publishing'].update(title='超长标题' + '字' * 30, description='有效简介文案')
        atomic_json(self.state_path, state)
        with patch.object(self.runner, '_run_turn', return_value={}), \
                patch.object(self.runner, '_manager_prepare_work') as prepare:
            stored = self.runner.get(task['id'])
            stored.update(status='completed')
            self.runner._save(stored)
            self.runner._manager_copy_fill_work(task['id'])
        final = self.runner.get(task['id'])
        self.assertEqual(final['status'], 'blocked')
        self.assertEqual(final['copyFill']['state'], 'failed')
        self.assertIn('超过抖音', final['copyFill']['lastError'])
        self.assertIn('重新准备', final['message'])
        prepare.assert_not_called()

    def test_reprepare_rebuilds_a_page_after_a_failed_confirmation_before_click(self):
        task = self.prepare(self.create_task())
        task.update(status='blocked', stage='发布未提交')
        self.runner._save(task)
        with patch.object(self.runner, '_manager_launch') as launch:
            started = self.runner.browser_prepare(task['id'], task['updatedAt'])
        launch.assert_called_once_with(task['id'], 'prepare')
        self.assertEqual(started['status'], 'starting')

    def test_reprepare_hands_the_blocked_record_to_prepare_and_keeps_its_tab(self):
        task = self.write_preparation(self.create_task(), state='failed')
        path = Path(self.root) / task['browserPreparation']['preparationPath']
        record = read_json(path)
        record['draft'] = {'state': 'saved', 'savedAt': stamp(), 'targetId': 'target-1',
                           'videoSha256': digest(self.final), 'title': '测试标题',
                           'description': '测试简介文案', 'tags': ['测试话题']}
        atomic_json(path, record)
        seen = {}

        def fake_prepare(data_dir, current, state, cover_fallback=None, previous=None):
            seen['previous'] = previous
            return {**previous, 'state': 'awaiting_publish_confirm', 'resumedFrom': 'saved_tab'}

        with patch.object(self.runner, '_manager_wait_slot', return_value=True), \
                patch.object(browser_channel, 'abandon') as abandon, \
                patch.object(browser_channel, 'prepare', side_effect=fake_prepare):
            self.runner._manager_prepare_work(task['id'])
        abandon.assert_not_called()
        self.assertEqual('saved', seen['previous']['draft']['state'])
        self.assertEqual('needs_user', self.runner.get(task['id'])['status'])

    def test_reprepare_mentions_the_saved_draft_in_the_blocked_message(self):
        task = self.write_preparation(self.create_task(), state='failed')
        path = Path(self.root) / task['browserPreparation']['preparationPath']
        record = read_json(path)
        record['draft'] = {'state': 'saved', 'savedAt': stamp(), 'targetId': 'target-1',
                           'videoSha256': digest(self.final)}
        atomic_json(path, record)
        error = browser_channel.ChannelError('抖音 AI 智能推荐封面在 240 秒内没有生成')
        error.preparation = {**record, 'state': 'failed', 'lastError': str(error)}
        with patch.object(self.runner, '_manager_wait_slot', return_value=True), \
                patch.object(browser_channel, 'prepare', side_effect=error):
            self.runner._manager_prepare_work(task['id'])
        final = self.runner.get(task['id'])
        self.assertEqual('blocked', final['status'])
        self.assertIn('已存入抖音草稿', final['message'])
        self.assertIn('优先续用', final['message'])
        self.assertEqual('saved', final['browserPreparation']['draft']['state'])

    def stale_holder(self, episode: str, ident: str, *, state='held', order=1):
        task = {'id': ident * 32, 'projectId': self.pid, 'projectName': self.root.name,
                'projectRoot': str(self.root), 'episode': episode, 'version': 'v001',
                'target': 'publish', 'phase': 'publication', 'status': 'blocked',
                'publishChannel': 'manager', 'settings': {'agentId': 'codex'}, 'sessionId': '',
                'publishQueue': {'state': state, 'attempted': False,
                                 'account': 'fixture-account', 'order': order}}
        self.runner._save(task)
        return self.runner.get(task['id'])

    def test_reprepare_uses_the_queue_verdict_instead_of_the_raw_held_flag(self):
        """Unsubmitted wreckage on another episode must not make 重新准备 flash 等待发布队列."""
        self.stale_holder('S01E09', 'a')
        task = self.create_task()
        self.assertEqual(task['publishQueue']['state'], 'held')
        with patch.object(self.runner, '_manager_launch'):
            started = self.runner.browser_prepare(task['id'], self.runner.get(task['id'])['updatedAt'])
        self.assertEqual(started['status'], 'starting')
        self.assertEqual(started['publishQueue']['state'], 'held')

    def test_reprepare_still_queues_behind_a_live_browser_reservation(self):
        self.stale_holder('S01E09', 'b', state='running')
        task = self.create_task()
        with patch.object(self.runner, '_manager_launch'):
            queued = self.runner.browser_prepare(task['id'], self.runner.get(task['id'])['updatedAt'])
        self.assertEqual(queued['status'], 'queued_for_publish')
        self.assertEqual(queued['publishQueue']['state'], 'queued')

    def test_waiting_for_another_task_leaves_chrome_available_to_that_task(self):
        holder = self.stale_holder('S01E09', 'b', state='running')
        task = self.create_task()
        waiting = threading.Event()
        blocker = self.runner._publication_blocker

        def observe_wait(tasks, current):
            other = blocker(tasks, current)
            if other and other['id'] == holder['id']:
                waiting.set()
            return other

        with patch.object(self.runner, '_publication_blocker', side_effect=observe_wait), \
                patch.object(browser_channel, 'prepare') as prepare:
            self.runner.browser_prepare(task['id'], task['updatedAt'])
            try:
                self.assertTrue(waiting.wait(5))
                acquired = self.runner.browser_lock.acquire(timeout=1)
                if acquired:
                    self.runner.browser_lock.release()
                self.assertTrue(acquired, '排队任务不能持有 Chrome 锁')
                prepare.assert_not_called()
            finally:
                self.runner.stop(task['id'])
                with self.runner.changed:
                    self.assertTrue(self.runner.changed.wait_for(lambda: task['id'] not in self.runner.workers, 5))

    def test_fill_copy_rejects_when_copy_is_already_present(self):
        task = self.create_task()
        with patch.object(self.runner, '_manager_launch') as launch, patch.object(self.runner, '_run_turn') as turn:
            with self.assertRaises(ValueError) as raised:
                self.runner.fill_copy(task['id'], task['updatedAt'])
        self.assertIn('发布文案已齐备', str(raised.exception))
        launch.assert_not_called()
        turn.assert_not_called()

    def test_fill_copy_prompt_keeps_the_turn_off_the_browser(self):
        task = self.fill_copy_task()
        prompt = self.runner._fill_copy_prompt(task, False, '')
        self.assertIn(task['episode'], prompt)
        self.assertIn(task['version'], prompt)
        self.assertIn('fixture-account', prompt)
        self.assertIn('禁止打开抖音上传、发布或作品管理页面', prompt)
        self.assertIn('publishing.title', prompt)

    def test_reprepare_reads_saved_copy_after_an_agent_turn_without_structured_result(self):
        fixture = Path(__file__).parent / 'fixtures/acp_agent.py'
        self.runner.save_settings({'agentId': 'acp', 'agentConfigs': {'acp': {
            'executable': sys.executable, 'args': [str(fixture), '--register-copy', str(self.state_path)]}}})
        task = self.fill_copy_task()

        def fake_prepare(data_dir, current, state, cover_fallback=None, previous=None):
            self.write_preparation(current)
            record = self.runner._manager_preparation(self.runner.get(current['id']))
            # The real prepare() fills the form from the workflow's registered copy.
            record['title'] = '补齐标题'
            record['description'] = '补齐简介文案'
            atomic_json(self.root / record['preparationPath'], record)
            return record

        with patch.object(browser_channel, 'prepare', side_effect=fake_prepare) as prepare, \
                patch.object(browser_channel, 'publish') as publish:
            started = self.runner.browser_prepare(task['id'], task['updatedAt'])
            self.assertEqual(started['status'], 'starting')
            self.assertEqual(started['stage'], 'AI 补齐发布文案')
            with self.runner.changed:
                self.assertTrue(self.runner.changed.wait_for(lambda: task['id'] not in self.runner.workers, 10))
            prepare.assert_called_once()
            publish.assert_not_called()
        result = self.runner.get(task['id'])
        self.assertEqual(result['transport'], 'acp')
        self.assertFalse((self.runner.directory / task['id'] / 'result.json').exists())
        self.assertEqual(result['status'], 'needs_user')
        self.assertEqual(result['stage'], '等待你确认发布')
        self.assertEqual(result['copyFill']['state'], 'completed')
        self.assertNotIn('copyFillAvailable', result)
        self.assertEqual(result['browserPreparation']['title'], '补齐标题')
        self.assertEqual(result['publishQueue']['state'], 'held')
        self.assertEqual(read_json(self.state_path)['publishing']['title'], '补齐标题')

    def test_fill_copy_failure_blocks_with_a_retry_entry(self):
        task = self.fill_copy_task()

        def fake_turn(current, resume, extra):
            current.update(status='failed', message='Agent 执行失败：无法读取技能')
            self.runner._save(current)

        with patch.object(self.runner, '_run_turn', side_effect=fake_turn), \
                patch.object(self.runner, '_manager_launch'), \
                patch.object(self.runner, '_manager_wait_slot', return_value=True), \
                patch.object(browser_channel, 'prepare') as prepare_call:
            self.runner.fill_copy(task['id'], task['updatedAt'])
            self.runner._manager_copy_fill_work(task['id'])
        prepare_call.assert_not_called()
        result = self.runner.get(task['id'])
        self.assertEqual(result['status'], 'blocked')
        self.assertEqual(result['stage'], 'AI 补齐文案未完成')
        self.assertTrue(result['copyFillAvailable'])
        self.assertEqual(result['copyFill']['state'], 'failed')
        self.assertIn('Agent 执行失败', result['message'])
        self.assertEqual(result['publishQueue']['state'], 'held')
        self.assertNotIn('browserPreparation', result)

    def agent_stall_task(self):
        """A scheduled agent publication dispatched to a browser-less executor and blocked at browser_connection."""
        task = {'id': 'd' * 32, 'projectId': self.pid, 'projectName': self.root.name,
                'projectRoot': str(self.root), 'episode': self.episode, 'version': 'v001',
                'target': 'publish', 'phase': 'publication', 'status': 'blocked',
                'stage': 'browser_connection', 'sessionId': 'sess-1',
                'settings': {'agentId': 'codebuddy'}, 'agentId': 'codebuddy', 'transport': 'acp',
                'schedule': {'publishAt': stamp(), 'attemptedAt': stamp(), 'snapshot': {'account': 'fixture-account'}},
                'publishQueue': {'state': 'held', 'attempted': True, 'holdsChannel': False,
                                 'account': 'fixture-account', 'order': 31}}
        self.runner._save(task)
        return self.runner.get(task['id'])

    def test_rescue_switches_a_stalled_agent_task_the_dispatch_marked_attempted(self):
        """browser_connection proves the executor never opened Chrome, so `attempted` must not block the switch."""
        task = self.agent_stall_task()
        with patch.object(publication, 'workflow', return_value={**self.state, 'publication': {}}), \
                patch.object(final_review, 'assert_reviewable'), \
                patch.object(publication, 'validate_ready'), \
                patch.object(publication, 'validate_publishing_copy'), \
                patch.object(publication, 'confirmed', return_value=False), \
                patch.object(publication, 'publishing_account', return_value='fixture-account'), \
                patch.object(self.runner, '_start_manager_publish', return_value=True) as start:
            self.runner.use_manager_publication(task['id'], task['updatedAt'])
        start.assert_called_once()
        self.assertFalse(start.call_args.kwargs['auto_publish'])
        self.assertEqual(start.call_args.args[0]['id'], task['id'])

    def test_rescue_refuses_when_the_workflow_already_records_a_submission(self):
        task = self.agent_stall_task()
        with patch.object(publication, 'workflow', return_value={**self.state, 'publication': {'status': 'submitted'}}), \
                patch.object(self.runner, '_start_manager_publish') as start:
            with self.assertRaisesRegex(ValueError, '发布提交迹象'):
                self.runner.use_manager_publication(task['id'], task['updatedAt'])
        start.assert_not_called()


if __name__ == '__main__':
    unittest.main()
