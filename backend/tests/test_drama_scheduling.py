"""Local publication timers: isolated deliveries, no model calls or real uploads."""
from __future__ import annotations

import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from backend.app.drama import browser_channel, publication
from backend.app.drama.api import register
from backend.app.drama.codex_client import CodexClient
from backend.app.drama.library import Library, atomic_json, digest, read_json
from backend.app.drama.runner import WorkflowRunner
from backend.app.drama.scheduling import publish_timestamp
from backend.app.standalone.api import create_app


class ScheduleCase(unittest.TestCase):
    def setUp(self):
        temporary_root = Path(__file__).resolve().parents[2] / 'tmp'
        temporary_root.mkdir(exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(prefix='publish-schedule-test-', dir=temporary_root)
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.project = self.base / 'workspace/01_剧集项目/定时发布夹具'
        self.library = Library(self.base / 'data')
        for episode in ['S01E01', 'S01E02', 'S01E03']:
            self.make_delivery(episode)
        self.pid = self.library.set_workspace(str(self.base / 'workspace'))['projects'][0]['id']
        self.runner = WorkflowRunner(self.library)
        self.skill = self.base / 'skills/local-drama-workflow/SKILL.md'
        self.skill.parent.mkdir(parents=True)
        self.skill.write_text('local scheduling fixture only', encoding='utf-8')
        self.runner.save_settings({'codexExe': sys.executable, 'skillPath': str(self.skill)})
        self.future = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(timespec='seconds')

    def tearDown(self):
        self.runner.stop_scheduler()
        for task in self.runner.list_tasks():
            if task['id'] in self.runner.workers:
                try:
                    self.runner.stop(task['id'])
                except ValueError:
                    pass
        self.wait(lambda: not self.runner.has_active_work())

    def path(self, episode):
        return self.project / f'02_分集制作/{episode}/06_后期工程/工作流/{episode}_工作流_v001.json'

    def make_delivery(self, episode):
        root = self.project / f'02_分集制作/{episode}'
        final = root / f'06_后期工程/成片/{episode}_成片_v001.mp4'
        final.parent.mkdir(parents=True)
        final.write_bytes(b'local existing final fixture')
        covers = {}
        directory = root / '04_生成素材/图片/封面/v001'
        directory.mkdir(parents=True)
        for kind, label, size in [('landscape', '横版_4x3', (40, 30)), ('portrait', '竖版_3x4', (30, 40))]:
            image = directory / f'{episode}_抖音封面_{label}_v001.png'
            Image.new('RGB', size, 'blue').save(image)
            covers[kind] = {'path': image.relative_to(self.project).as_posix(), 'sha256': digest(image)}
        state = {'project': self.project.name, 'episode': episode, 'version': 'v001', 'status': 'ready_for_review',
                 'publishing': {'account': 'fixture-account', 'stopBeforePublish': True},
                 'finalVideo': {'path': final.relative_to(self.project).as_posix(), 'sha256': digest(final)}, 'covers': covers}
        atomic_json(self.path(episode), state)

    def entry(self, episode='S01E01', when=None):
        return {'episode': episode, 'version': 'v001', 'publishAt': when or self.future}

    def set_account(self, episode: str, account: str):
        state = read_json(self.path(episode))
        state.setdefault('publishing', {})['account'] = account
        atomic_json(self.path(episode), state)

    def create(self, episodes=('S01E01',)):
        return self.runner.create_publish_schedules(self.pid, [self.entry(episode) for episode in episodes])

    def wait(self, condition, timeout=6):
        until = time.monotonic() + timeout
        while time.monotonic() < until:
            if condition():
                return
            time.sleep(.01)
        self.fail('condition timed out: ' + repr(self.runner.list_tasks()))

    def test_batch_creates_timers_without_launching_any_model_or_changing_deliveries(self):
        original = self.path('S01E01').read_bytes()
        with patch.object(self.runner, '_launch') as launch:
            tasks = self.create(('S01E01', 'S01E02'))
            self.runner.dispatch_schedules(publish_timestamp(self.future) - 1)
        launch.assert_not_called()
        self.assertEqual(len(tasks), 2)
        self.assertTrue(all(t['status'] == 'scheduled_for_publish' and t['phase'] == 'publication' for t in tasks))
        self.assertTrue(all(not t['sessionId'] for t in tasks))
        self.assertEqual(self.path('S01E01').read_bytes(), original)
        with self.assertRaises(FileExistsError):
            self.runner.start(self.pid, 'S01E01', 'v001', 'review', '')
        options = self.runner.publish_options(self.pid)
        self.assertFalse(options['episodes'][0]['versions'][0]['ready'])
        self.assertTrue(options['episodes'][2]['versions'][0]['ready'])
        self.assertEqual(options['knownAccounts'], ['fixture-account'])

    def test_scheduled_manager_publish_pins_the_selected_account_through_dispatch(self):
        self.set_account('S01E02', 'scheduled-account')
        state = read_json(self.path('S01E02'))
        state['publishing'].update(title='定时测试标题', description='定时测试简介文案')
        atomic_json(self.path('S01E02'), state)
        task = self.runner.create_publish_schedules(
            self.pid, [self.entry('S01E02')], cover_source='douyin_recommended',
            publish_channel='manager', auto_publish=True)[0]
        self.assertEqual(task['schedule']['snapshot']['account'], 'scheduled-account')
        self.assertEqual(task['schedule']['publishChannel'], 'manager')
        self.assertTrue(task['schedule']['autoPublish'])

        with patch.object(self.runner, '_manager_launch') as launch:
            self.runner.dispatch_schedules(publish_timestamp(self.future))
        launch.assert_called_once_with(task['id'], 'prepare')

        queued = self.runner.get(task['id'])
        self.assertEqual(queued['publishQueue']['account'], 'scheduled-account')
        captured = {}

        def fake_prepare(data_dir, current, state, cover_fallback=None, previous=None):
            captured['taskAccount'] = current['publishQueue']['account']
            captured['workflowAccount'] = state['publishing']['account']
            current['browserPreparation'] = {
                'state': 'awaiting_publish_confirm', 'account': current['publishQueue']['account'],
                'publishClickCount': 0, 'clickAttemptedAt': '',
            }
            self.runner._save(current)
            return current['browserPreparation']

        with patch.object(self.runner, '_manager_wait_slot', return_value=True), \
                patch('backend.app.drama.browser_channel.prepare', side_effect=fake_prepare):
            self.runner._manager_prepare_work(task['id'])
        self.assertEqual(captured, {'taskAccount': 'scheduled-account', 'workflowAccount': 'scheduled-account'})
        self.assertEqual(self.runner.get(task['id'])['browserPreparation']['account'], 'scheduled-account')

    def test_scheduled_account_identity_mismatch_blocks_before_click_and_releases_slot(self):
        self.set_account('S01E02', 'scheduled-account')
        state = read_json(self.path('S01E02'))
        state['publishing'].update(title='定时测试标题', description='定时测试简介文案')
        atomic_json(self.path('S01E02'), state)
        task = self.runner.create_publish_schedules(
            self.pid, [self.entry('S01E02')], cover_source='douyin_recommended',
            publish_channel='manager', auto_publish=True)[0]
        with patch.object(self.runner, '_manager_launch') as launch:
            self.runner.dispatch_schedules(publish_timestamp(self.future))
        launch.assert_called_once_with(task['id'], 'prepare')

        with patch.object(browser_channel, 'prepare',
                          side_effect=browser_channel.AccountIdentityError('Chrome 当前登录账号与任务账号不一致')):
            self.runner._manager_prepare_work(task['id'])

        result = self.runner.get(task['id'])
        self.assertEqual(result['status'], 'blocked')
        self.assertEqual(result['stage'], 'browser_account')
        self.assertEqual(result['publishQueue']['state'], 'paused')
        self.assertEqual(result['publishQueue']['releaseReason'], 'account_unverified')
        self.assertFalse(result['publishQueue'].get('attempted', False))
        acquired = self.runner.browser_lock.acquire(timeout=1)
        self.assertTrue(acquired, '定时账号身份不匹配且尚未提交时必须释放共享浏览器队列')
        if acquired:
            self.runner.browser_lock.release()

    def test_missing_account_can_be_registered_from_the_scheduling_request(self):
        state = read_json(self.path('S01E02'))
        atomic_json(self.path('S01E02'), {**state, 'publishing': {}})
        versions = {item['episode']: item['versions'][0] for item in self.runner.publish_options(self.pid)['episodes']}
        self.assertFalse(versions['S01E02']['ready'])
        self.assertTrue(versions['S01E02']['needsAccount'])
        self.assertIn('发布账号', versions['S01E02']['reason'])
        self.assertEqual(self.runner.publish_options(self.pid)['knownAccounts'], ['fixture-account'])
        for entry in [self.entry('S01E02'), {**self.entry('S01E02'), 'account': '   '}]:
            with self.subTest(entry=entry), self.assertRaisesRegex(ValueError, '发布账号'):
                self.runner.create_publish_schedules(self.pid, [entry])
            self.assertNotIn('account', read_json(self.path('S01E02'))['publishing'])
        task = self.runner.create_publish_schedules(self.pid, [{**self.entry('S01E02'), 'account': ' 手动账号 '}])[0]
        state = read_json(self.path('S01E02'))
        self.assertEqual(state['publishing']['account'], '手动账号')
        self.assertEqual(state['publishing']['accountRecordedBy'], 'manager_user')
        self.assertEqual(task['schedule']['snapshot']['account'], '手动账号')
        snapshot = publication.schedule_snapshot({'projectRoot': str(self.project), 'episode': 'S01E02', 'version': 'v001', 'coverSource': 'local'}, hash_files=False, allow_missing_covers=True)
        self.assertEqual(snapshot['account'], '手动账号')
        with self.assertRaisesRegex(ValueError, '已确定发布账号'):
            self.runner.create_publish_schedules(self.pid, [{**self.entry('S01E01'), 'account': '另一个账号'}])
        self.assertEqual(len(self.runner.list_tasks()), 1)
        # An established account is kept; the same account (normalized) is accepted.
        self.runner.create_publish_schedules(self.pid, [{**self.entry('S01E01'), 'account': 'FIXTURE-ACCOUNT'}])
        self.assertEqual(len(self.runner.list_tasks()), 2)
        self.assertEqual(read_json(self.path('S01E01'))['publishing']['account'], 'fixture-account')

    def test_invalid_batch_timezone_and_duplicate_entries_leave_no_partial_schedules(self):
        for entries in [[self.entry(), self.entry('S01E99')], [self.entry(), self.entry()],
                        [self.entry(when='2026-10-29T10:00:00')], [self.entry(when='2000-01-01T00:00:00Z')]]:
            with self.subTest(entries=entries), self.assertRaises(ValueError):
                self.runner.create_publish_schedules(self.pid, entries)
            self.assertEqual(self.runner.list_tasks(), [])
        for text in ['2026-10-28', 'bad', '2026-10-28T10:00:00']:
            with self.assertRaises(ValueError):
                publish_timestamp(text)
        self.assertEqual(publish_timestamp('2026-10-29T10:00:00+08:00'), publish_timestamp('2026-10-29T02:00:00Z'))

    def test_incomplete_batch_storage_does_not_leave_a_live_timer(self):
        schema_writes = []

        def write(path, value):
            if path.name == 'result-schema.json':
                schema_writes.append(path)
                if len(schema_writes) == 2:
                    raise OSError('simulated storage failure')
            atomic_json(path, value)

        with patch('backend.app.drama.runner.atomic_json', side_effect=write):
            with self.assertRaisesRegex(OSError, 'simulated storage failure'):
                self.create(('S01E01', 'S01E02'))
        self.assertTrue(self.runner.list_tasks())
        self.assertTrue(all(task['status'] == 'schedule_cancelled' for task in self.runner.list_tasks()))
        with patch.object(self.runner, '_launch') as launch:
            self.runner.dispatch_schedules(publish_timestamp(self.future))
        launch.assert_not_called()

    def test_imported_final_without_workflow_can_be_reserved(self):
        episode = 'S01E04'
        (self.project / f'02_分集制作/{episode}').mkdir(parents=True)
        final = self.project / f'03_交付成片/{episode}/{episode}_成片_v002.mp4'
        final.parent.mkdir(parents=True)
        final.write_bytes(b'imported final without any workflow record')
        state_file = self.project / f'02_分集制作/{episode}/06_后期工程/工作流/{episode}_工作流_v002.json'
        versions = {item['episode']: item['versions'] for item in self.runner.publish_options(self.pid)['episodes']}[episode]
        self.assertEqual([item['version'] for item in versions], ['v002'])
        self.assertFalse(versions[0]['ready'])
        self.assertTrue(versions[0]['needsRegistration'])
        self.assertTrue(versions[0]['needsAccount'])
        # Reading options must stay read-only: no workflow record yet.
        self.assertFalse(state_file.exists())
        entry = {**self.entry(episode), 'version': 'v002'}
        with self.assertRaisesRegex(ValueError, '发布账号'):
            self.runner.create_publish_schedules(self.pid, [entry])
        self.assertFalse(state_file.exists())
        task = self.runner.create_publish_schedules(self.pid, [{**entry, 'account': '外部账号'}])[0]
        state = read_json(state_file)
        self.assertEqual(state['source']['type'], 'external_import')
        self.assertEqual(state['finalVideo']['path'], f'03_交付成片/{episode}/{episode}_成片_v002.mp4')
        self.assertEqual(state['publishing']['account'], '外部账号')
        self.assertEqual(task['status'], 'scheduled_for_publish')
        self.assertEqual(task['schedule']['snapshot']['account'], '外部账号')
        self.assertEqual(task['schedule']['snapshot']['files'][0]['sha256'], digest(final))

    def test_rejects_published_unverified_hold_missing_and_cross_episode_material(self):
        original = read_json(self.path('S01E01'))
        changes = [{'publication': {'status': 'submitted'}}, {'qualityHold': {'active': True}},
                   {'finalVideo': {'path': '02_分集制作/S01E02/06_后期工程/成片/S01E02_成片_v001.mp4'}},
                   {'covers': {'portrait': {'path': '../outside.png'}}}, {'finalRetention': {'status': 'superseded'}},
                   {'finalVideo': {'path': '02_分集制作/S01E01/missing.mp4'}}, {'covers': ['invalid']},
                   {'finalVideo': {**original['finalVideo'], 'sha256': 'wrong'}}]
        for change in changes:
            atomic_json(self.path('S01E01'), {**original, **change})
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.create()
            self.assertEqual(self.runner.list_tasks(), [])

    def remove_covers(self, kinds=('landscape', 'portrait'), *, remove_files=True):
        state = read_json(self.path('S01E01'))
        for kind in kinds:
            cover = state['covers'].pop(kind)
            if remove_files:
                (self.project / cover['path']).unlink()
        state.update(status='edited')
        atomic_json(self.path('S01E01'), state)

    def cover_fixture(self, *flags):
        script = Path(__file__).parent / 'fixtures/codex_app_server.py'
        self.cover_calls = []

        def fixture(argv, cwd, stderr, on_event, on_request):
            client = CodexClient([sys.executable, str(script), '--publish-stages', '--scheduled-covers', *flags],
                                 cwd, stderr, on_event, on_request)
            request = client.request
            def capture(method, params, **kwargs):
                self.cover_calls.append((method, params))
                return request(method, params, **kwargs)
            client.request = capture
            return client

        return patch('backend.app.drama.runner.CodexClient', side_effect=fixture)

    def test_recommended_first_cover_needs_only_the_existing_final_and_waits_until_due(self):
        self.remove_covers()
        before = self.path('S01E01').read_bytes()
        local = self.runner.publish_options(self.pid)['episodes'][0]['versions'][0]
        recommended = self.runner.publish_options(self.pid, 'douyin_recommended')['episodes'][0]['versions'][0]
        self.assertTrue(local['needsCoverPreparation'])
        self.assertFalse(recommended['needsCoverPreparation'])
        self.assertEqual(recommended['missingCovers'], [])
        with patch.object(self.runner, '_launch') as launch, patch.object(self.runner, '_prepare_cover_recovery') as generate:
            task = self.runner.create_publish_schedules(self.pid, [self.entry()], cover_source='douyin_recommended')[0]
            self.runner.dispatch_schedules(publish_timestamp(self.future) - 1)
            launch.assert_not_called()
            self.assertFalse(task['schedule']['autoCovers'])
            self.assertFalse(task['schedule']['needsCoverPreparation'])
            self.assertEqual(task['coverSource'], 'douyin_recommended')
            self.assertEqual(task['schedule']['snapshot']['coverSource'], 'douyin_recommended')
            self.assertEqual(len(task['schedule']['snapshot']['files']), 1)
            self.runner.dispatch_schedules(publish_timestamp(self.future))
            launch.assert_called_once()
            generate.assert_not_called()
        queued = self.runner.get(task['id'])
        self.assertEqual(queued['status'], 'queued_for_publish')
        self.assertEqual(queued['phase'], 'publication')
        prompt = self.runner._prompt(queued, False, '')
        for text in ['第一张推荐图', '同一张推荐图', '3:4 竖封面', '4:3 横封面', '保存后读回', 'recommendationIndex=1', '不调用付费生图']:
            self.assertIn(text, prompt)
        self.assertEqual(self.path('S01E01').read_bytes(), before)

    def test_recommended_schedule_retains_source_across_restart_and_reschedule(self):
        self.remove_covers()
        task = self.runner.create_publish_schedules(self.pid, [self.entry()], cover_source='douyin_recommended')[0]
        restored = WorkflowRunner(Library(self.library.data_dir))
        self.addCleanup(restored.stop_scheduler)
        value = restored.reschedule_publish(task['id'], self.future, task['schedule']['publishAt'])
        self.assertEqual(value['coverSource'], 'douyin_recommended')
        self.assertFalse(value['schedule']['autoCovers'])
        self.assertFalse(value['schedule']['needsCoverPreparation'])
        with patch.object(restored, '_launch') as launch:
            restored.dispatch_schedules(publish_timestamp(self.future) - 1)
        launch.assert_not_called()

    def test_recommended_mode_keeps_quality_final_path_and_hash_guards(self):
        self.remove_covers()
        original = read_json(self.path('S01E01'))
        for changes in [{'qualityHold': {'active': True}}, {'publication': {'status': 'submitted'}},
                        {'finalVideo': {'path': '../outside.mp4'}},
                        {'finalVideo': {**original['finalVideo'], 'sha256': 'bad'}}, {'status': 'editing'}]:
            atomic_json(self.path('S01E01'), {**original, **changes})
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.runner.create_publish_schedules(self.pid, [self.entry()], cover_source='douyin_recommended')
            self.assertEqual(self.runner.list_tasks(), [])
        atomic_json(self.path('S01E01'), original)
        task = self.runner.create_publish_schedules(self.pid, [self.entry()], cover_source='douyin_recommended')[0]
        self.runner._check_schedule_snapshot(task)
        state = {**original, 'publishing': {'account': 'changed-account'}}
        atomic_json(self.path('S01E01'), state)
        with self.assertRaisesRegex(ValueError, '变更'):
            self.runner._check_schedule_snapshot(task)

    def test_recommended_api_validates_and_persists_the_selected_source(self):
        self.remove_covers()
        app = create_app(data_dir=self.library.data_dir, configure_app=register)
        self.addCleanup(app.state.engine.close)
        with TestClient(app, base_url='http://127.0.0.1') as client:
            self.assertTrue(client.get('/api/drama/ai/settings').json()['coverSourceSelectionSupported'])
            response = client.get(f'/api/drama/projects/{self.pid}/publish-options?coverSource=douyin_recommended')
            self.assertFalse(response.json()['episodes'][0]['versions'][0]['needsCoverPreparation'])
            payload = {'projectId': self.pid, 'entries': [self.entry()], 'coverSource': 'unknown'}
            self.assertEqual(client.post('/api/drama/ai/publish-schedules', json=payload).status_code, 422)
            self.assertEqual(client.get(f'/api/drama/projects/{self.pid}/publish-options?coverSource=unknown').status_code, 422)
            payload['coverSource'] = 'douyin_recommended'
            response = client.post('/api/drama/ai/publish-schedules', json=payload)
            self.assertEqual(response.status_code, 201, response.text)
            self.assertEqual(response.json()[0]['coverSource'], 'douyin_recommended')
            self.assertFalse(response.json()[0]['schedule']['autoCovers'])

    def test_missing_both_covers_can_be_reserved_and_prepared_before_the_due_time(self):
        self.remove_covers()
        version = self.runner.publish_options(self.pid)['episodes'][0]['versions'][0]
        self.assertTrue(version['ready'])
        self.assertEqual(version['missingCovers'], ['landscape', 'portrait'])
        final = read_json(self.path('S01E01'))['finalVideo']
        with self.cover_fixture():
            task = self.create()[0]
            self.runner.dispatch_schedules()
            self.wait(lambda: not self.runner.has_active_work())
            ready = self.runner.get(task['id'])
            self.assertEqual(ready['status'], 'scheduled_for_publish', ready)
            self.assertFalse(ready['schedule']['needsCoverPreparation'])
            self.assertNotIn('publishQueue', ready)
            self.assertEqual(read_json(self.path('S01E01'))['finalVideo'], final)
            with self.assertRaisesRegex(ValueError, '提前续跑'):
                self.runner.resume(task['id'], '')
            self.runner.dispatch_schedules(publish_timestamp(self.future) - 1)
            self.assertFalse(self.runner.has_active_work())
            self.runner.dispatch_schedules(publish_timestamp(self.future))
            self.wait(lambda: not self.runner.has_active_work())
        done = self.runner.get(task['id'])
        self.assertEqual(done['publishQueue']['state'], 'done', done)
        self.assertEqual(done['sessionId'], ready['sessionId'])
        turns = [params for method, params in self.cover_calls if method == 'turn/start']
        self.assertEqual(len(turns), 2)
        self.assertEqual(len({turn['threadId'] for turn in turns}), 1)
        self.assertIn('禁止自行提前发布', turns[0]['input'][0]['text'])
        self.assertIn('取得发布队列执行资格', turns[1]['input'][0]['text'])

    def test_one_missing_cover_reuses_the_other_without_rewriting_it(self):
        original = read_json(self.path('S01E01'))
        landscape = self.project / original['covers']['landscape']['path']
        pinned = (digest(landscape), landscape.stat().st_mtime_ns)
        self.remove_covers(('portrait',))
        with self.cover_fixture():
            task = self.create()[0]
            self.runner.dispatch_schedules()
            self.wait(lambda: not self.runner.has_active_work())
        self.assertEqual(self.runner.get(task['id'])['status'], 'scheduled_for_publish')
        self.assertEqual((digest(landscape), landscape.stat().st_mtime_ns), pinned)
        turn = next(params for method, params in self.cover_calls if method == 'turn/start')
        self.assertIn('获准补齐的方向：竖版3:4', turn['input'][0]['text'])

    def test_archived_but_unregistered_images_are_adopted_without_new_images(self):
        state = read_json(self.path('S01E01'))
        images = [self.project / cover['path'] for cover in state['covers'].values()]
        before = [(digest(path), path.stat().st_mtime_ns) for path in images]
        self.remove_covers(remove_files=False)
        with self.cover_fixture():
            task = self.create()[0]
            self.runner.dispatch_schedules()
            self.wait(lambda: not self.runner.has_active_work())
        self.assertEqual(self.runner.get(task['id'])['status'], 'scheduled_for_publish')
        self.assertEqual(before, [(digest(path), path.stat().st_mtime_ns) for path in images])
        turn = next(params for method, params in self.cover_calls if method == 'turn/start')
        self.assertIn('无缺图，仅补齐登记与验收', turn['input'][0]['text'])

    def test_missing_cover_recovery_uses_original_session_and_has_a_persistent_limit(self):
        self.remove_covers()
        with self.cover_fixture('--scheduled-cover-retry'):
            task = self.create()[0]
            self.runner.dispatch_schedules()
            self.wait(lambda: not self.runner.has_active_work())
        saved = self.runner.get(task['id'])
        self.assertEqual(saved['status'], 'scheduled_for_publish', saved)
        self.assertEqual(saved['automation']['coverRecovery']['attempts'], 2)
        self.assertEqual(saved['automation']['coverRecovery']['orientations'], ['portrait'])
        self.assertEqual(len([call for call in self.cover_calls if call[0] == 'thread/start']), 1)
        self.assertEqual(len([call for call in self.cover_calls if call[0] == 'thread/resume']), 1)

    def test_failed_cover_preparation_does_not_publish_or_retry_forever(self):
        self.remove_covers()
        with self.cover_fixture('--scheduled-cover-fails'):
            task = self.create()[0]
            self.runner.dispatch_schedules()
            self.wait(lambda: not self.runner.has_active_work())
            saved = self.runner.get(task['id'])
            self.assertEqual(saved['status'], 'blocked', saved)
            self.assertNotIn('publishQueue', saved)
            self.assertEqual(saved['automation']['coverRecovery']['attempts'], 2)
            self.runner.dispatch_schedules(publish_timestamp(self.future))
            self.runner.resume(task['id'], '')
            self.wait(lambda: not self.runner.has_active_work())
        self.assertEqual(len([call for call in self.cover_calls if call[0] == 'turn/start']), 2)

    def test_cancelling_preparation_keeps_the_future_upload_cancelled(self):
        self.remove_covers()
        gate = threading.Event()
        def turn(task, resume, extra):
            task.update(status='running', sessionId='cover-session')
            self.runner._save(task)
            gate.wait(3)
            task.update(status='completed', readyForPublication=True)
            self.runner._save(task)
        with patch.object(self.runner, '_run_turn', side_effect=turn):
            task = self.create()[0]
            self.runner.dispatch_schedules()
            self.wait(lambda: self.runner.get(task['id'])['status'] == 'running')
            self.runner.stop(task['id'])
            gate.set()
            self.wait(lambda: not self.runner.has_active_work())
        self.assertEqual(self.runner.get(task['id'])['status'], 'schedule_cancelled')
        with patch.object(self.runner, '_launch') as launch:
            self.runner.dispatch_schedules(publish_timestamp(self.future))
        launch.assert_not_called()

    def test_prepared_timer_can_be_rescheduled_with_its_original_session(self):
        self.remove_covers()
        with self.cover_fixture():
            task = self.create()[0]
            self.runner.dispatch_schedules()
            self.wait(lambda: not self.runner.has_active_work())
        saved = self.runner.get(task['id'])
        self.assertTrue(saved['sessionId'])
        later = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
        changed = self.runner.reschedule_publish(task['id'], later, saved['schedule']['publishAt'])
        self.assertEqual(changed['sessionId'], saved['sessionId'])
        self.assertEqual(changed['status'], 'scheduled_for_publish')

    def test_cover_preparation_cannot_change_the_existing_final_or_account(self):
        self.remove_covers(('portrait',))
        with self.cover_fixture():
            task = self.create()[0]
            self.runner.dispatch_schedules()
            self.wait(lambda: not self.runner.has_active_work())
        saved = self.runner.get(task['id'])
        state = read_json(self.path('S01E01'))
        state['publishing']['account'] = 'unexpected-account'
        atomic_json(self.path('S01E01'), state)
        with patch.object(self.runner, '_launch') as launch:
            self.runner.dispatch_schedules(publish_timestamp(self.future))
        launch.assert_not_called()
        self.assertEqual(self.runner.get(saved['id'])['status'], 'schedule_missed')

    def test_complete_late_results_are_reused_without_a_model_call(self):
        self.remove_covers()
        task = self.create()[0]
        state = read_json(self.path('S01E01'))
        directory = self.project / '02_分集制作/S01E01/04_生成素材/图片/封面/v001'
        covers = {}
        for kind, label, size in [('landscape', '横版_4x3', (40, 30)), ('portrait', '竖版_3x4', (30, 40))]:
            path = directory / f'S01E01_抖音封面_{label}_v001.png'
            Image.new('RGB', size, 'blue').save(path)
            covers[kind] = {'path': path.relative_to(self.project).as_posix()}
        state.update(status='ready_for_review', covers=covers)
        atomic_json(self.path('S01E01'), state)
        with patch.object(self.runner, '_launch') as launch:
            self.runner.dispatch_schedules()
        launch.assert_not_called()
        saved = self.runner.get(task['id'])
        self.assertEqual(saved['status'], 'scheduled_for_publish', saved)
        self.assertFalse(saved['schedule']['needsCoverPreparation'])

    def test_restart_during_cover_preparation_requires_the_original_session(self):
        self.remove_covers()
        task = self.create()[0]
        task.update(phase='cover_preparation', status='running', sessionId='original-cover-session')
        self.runner._save(task)
        restored = WorkflowRunner(self.library)
        saved = restored.get(task['id'])
        self.assertEqual(saved['status'], 'interrupted')
        self.assertEqual(saved['sessionId'], 'original-cover-session')
        self.assertNotIn('publishQueue', saved)
        with patch.object(restored, '_launch') as launch:
            restored.dispatch_schedules()
        launch.assert_not_called()

    def test_normal_skill_delivery_folder_is_accepted_without_cross_episode_access(self):
        state = read_json(self.path('S01E01'))
        source = self.project / state['finalVideo']['path']
        target = self.project / '03_交付成片/S01E01/待核验/S01E01_成片_v001.mp4'
        target.parent.mkdir(parents=True)
        target.write_bytes(source.read_bytes())
        state['finalVideo']['path'] = target.relative_to(self.project).as_posix()
        atomic_json(self.path('S01E01'), state)
        self.assertEqual(self.create()[0]['status'], 'scheduled_for_publish')

    def test_cancel_and_reschedule_are_durable_and_use_optimistic_time_check(self):
        task = self.create()[0]
        self.runner.stop(task['id'])
        self.assertEqual(WorkflowRunner(self.library).get(task['id'])['status'], 'schedule_cancelled')
        later = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat(timespec='seconds')
        self.runner.reschedule_publish(task['id'], later, task['schedule']['publishAt'])
        with self.assertRaisesRegex(FileExistsError, '已被修改'):
            self.runner.reschedule_publish(task['id'], self.future, task['schedule']['publishAt'])
        self.assertEqual(WorkflowRunner(self.library).get(task['id'])['status'], 'scheduled_for_publish')
        with patch.object(self.runner, '_launch') as launch:
            self.runner.dispatch_schedules(publish_timestamp(self.future))
        launch.assert_not_called()

    def test_restart_preserves_future_timers_but_never_catches_up_past_or_started_tasks(self):
        future, past, started = self.create(('S01E01', 'S01E02', 'S01E03'))
        past['schedule']['publishAt'] = '2000-01-01T00:00:00Z'
        self.runner._save(past)
        started.update(status='running', sessionId='original-session', publishQueue={'state': 'running', 'account': 'fixture-account'})
        self.runner._save(started)
        restored = WorkflowRunner(self.library)
        self.assertEqual(restored.get(future['id'])['status'], 'scheduled_for_publish')
        self.assertEqual(restored.get(past['id'])['status'], 'schedule_missed')
        recovered = restored.get(started['id'])
        self.assertEqual(recovered['status'], 'interrupted')
        self.assertEqual(recovered['publishQueue']['state'], 'held')
        self.assertEqual(recovered['sessionId'], 'original-session')

    def test_sleep_and_changed_delivery_or_account_do_not_dispatch(self):
        first, second, third = self.create(('S01E01', 'S01E02', 'S01E03'))
        state = read_json(self.path('S01E01'))
        final = self.project / state['finalVideo']['path']
        final.write_bytes(b'changed final file')
        state = read_json(self.path('S01E02'))
        state['publishing']['account'] = 'changed account'
        atomic_json(self.path('S01E02'), state)
        with patch.object(self.runner, '_launch') as launch:
            self.runner.dispatch_schedules(publish_timestamp(self.future))
            # The only unaffected timer was started; avoid leaving a mocked worker entry.
        self.assertEqual(launch.call_count, 1)
        self.assertEqual(launch.call_args.args[0]['episode'], 'S01E03')
        self.assertEqual(self.runner.get(first['id'])['status'], 'schedule_missed')
        self.assertEqual(self.runner.get(second['id'])['status'], 'schedule_missed')
        third['status'] = 'scheduled_for_publish'
        third.pop('publishQueue', None)
        self.runner._save(third)
        with patch.object(self.runner, '_launch') as launch:
            self.runner.dispatch_schedules(publish_timestamp(self.future) + 301)
        launch.assert_not_called()
        self.assertEqual(self.runner.get(third['id'])['status'], 'schedule_missed')

    def test_due_timers_publish_only_once_in_episode_order_and_respect_shared_browser(self):
        tasks = self.create(('S01E01', 'S01E02'))
        calls, gate = [], threading.Event()

        def turn(task, resume, extra):
            self.assertEqual(task['phase'], 'publication')
            self.assertFalse(resume, 'first publication gets a fresh, publication-only session')
            prompt = self.runner._prompt(task, False, '')
            self.assertIn('禁止生图、生视频、重新剪辑', prompt)
            self.assertIn('交付快照', prompt)
            calls.append(task['episode'])
            task['sessionId'] = 'session-' + task['id']
            task['publishQueue']['attempted'] = True
            self.runner._save(task)
            if task['episode'] == 'S01E01':
                gate.wait(3)
            state = read_json(self.path(task['episode']))
            state['publication'] = {'status': 'published', 'verification': {'platform': 'douyin', 'source': 'creator_ui',
                'url': 'https://fixture.invalid/1', 'observedAt': self.future}}
            atomic_json(self.path(task['episode']), state)
            task.update(status='completed')
            self.runner._save(task)

        with patch.object(self.runner, '_run_turn', side_effect=turn):
            self.runner.dispatch_schedules(publish_timestamp(self.future))
            self.wait(lambda: len(calls) == 1)
            self.assertEqual(self.runner.get(tasks[1]['id'])['status'], 'queued_for_publish')
            self.runner.dispatch_schedules(publish_timestamp(self.future))
            gate.set()
            self.wait(lambda: not self.runner.has_active_work())
        self.assertEqual(calls, ['S01E01', 'S01E02'])
        self.assertTrue(all(self.runner.get(task['id'])['publishQueue']['state'] == 'done' for task in tasks))

    def test_real_stdio_starts_publication_without_a_production_turn(self):
        task = self.create()[0]
        fixture = Path(__file__).parent / 'fixtures/codex_app_server.py'
        invocations = []

        def fixture_client(argv, cwd, stderr, on_event, on_request):
            client = CodexClient([sys.executable, str(fixture), '--publish-stages', '--models'], cwd, stderr, on_event, on_request)
            request = client.request
            def capture(method, params, **kwargs):
                invocations.append((method, params))
                return request(method, params, **kwargs)
            client.request = capture
            return client

        with patch('backend.app.drama.runner.CodexClient', side_effect=fixture_client):
            self.runner.dispatch_schedules(publish_timestamp(self.future))
            self.wait(lambda: not self.runner.has_active_work())
        saved = self.runner.get(task['id'])
        self.assertEqual(saved['status'], 'completed', saved)
        self.assertEqual(saved['publishQueue']['state'], 'done')
        self.assertEqual(len([item for item in invocations if item[0] == 'turn/start']), 1)
        self.assertEqual(len([item for item in invocations if item[0] == 'thread/start']), 1)
        self.assertTrue(publication.verified(publication.workflow(saved)))

    def test_live_scheduler_fires_once_without_a_polling_http_request(self):
        calls = []

        def run(task, resume, extra):
            calls.append(task['id'])
            state = read_json(self.path(task['episode']))
            state['publication'] = {'status': 'published', 'verification': {'platform': 'douyin', 'source': 'creator_ui',
                'url': 'https://fixture.invalid/scheduled', 'observedAt': self.future}}
            atomic_json(self.path(task['episode']), state)
            task.update(status='completed', sessionId='scheduled-original-session')
            self.runner._save(task)

        self.future = (datetime.now(timezone.utc) + timedelta(seconds=2)).isoformat()
        with patch.object(self.runner, '_run_turn', side_effect=run):
            task = self.create()[0]
            self.runner.start_scheduler()
            self.wait(lambda: len(calls) == 1 and not self.runner.has_active_work())
            self.runner.dispatch_schedules()
            self.runner.stop_scheduler()
        self.assertEqual(calls, [task['id']])

    def test_api_and_application_lifecycle(self):
        app = create_app(data_dir=self.library.data_dir, configure_app=register)
        self.addCleanup(app.state.engine.close)
        with TestClient(app, base_url='http://127.0.0.1') as client:
            settings = client.get('/api/drama/ai/settings').json()
            self.assertTrue(settings['publishSchedulingSupported'])
            self.assertTrue(settings['publishCoverPreparationSupported'])
            self.assertTrue(app.state.drama_runner._schedule_thread.is_alive())
            self.assertEqual(len(client.get(f'/api/drama/projects/{self.pid}/publish-options').json()['episodes']), 3)
            payload = {'projectId': self.pid, 'entries': [self.entry()]}
            response = client.post('/api/drama/ai/publish-schedules', json=payload)
            self.assertEqual(response.status_code, 201, response.text)
            task = response.json()[0]
            self.assertEqual(client.post('/api/drama/ai/publish-schedules', json=payload).status_code, 409)
            self.assertEqual(client.post(f"/api/drama/ai/tasks/{task['id']}/stop").status_code, 200)
            response = client.put(f"/api/drama/ai/tasks/{task['id']}/schedule", json={
                'publishAt': self.future, 'expectedPublishAt': task['schedule']['publishAt']})
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(client.get('/api/drama/ai/tasks').json()[0]['status'], 'scheduled_for_publish')
        self.assertFalse(app.state.drama_runner._schedule_thread.is_alive())


if __name__ == '__main__':
    unittest.main()
