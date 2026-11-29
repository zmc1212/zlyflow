"""Concurrency contracts, using isolated files and no model or real publishing."""
from __future__ import annotations

import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from backend.app.drama.codex_client import CodexClient
from backend.app.drama.library import Library, atomic_json
from backend.app.drama.runner import ACTIVE, WorkflowRunner


class ConcurrencyCase(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.base = Path(self.folder.name)
        self.projects = [self.base / 'workspace/01_剧集项目' / name for name in ['甲剧', '乙剧']]
        for project in self.projects:
            for episode in ['S01E01', 'S01E02', 'S01E03']:
                (project / f'02_分集制作/{episode}').mkdir(parents=True)
        self.library = Library(self.base / 'data')
        projects = self.library.set_workspace(str(self.base / 'workspace'))['projects']
        self.pids = {p['name']: p['id'] for p in projects}
        self.skill = self.base / 'skills/local-drama-workflow/SKILL.md'
        self.skill.parent.mkdir(parents=True)
        self.skill.write_text('fixture only', encoding='utf-8')
        shot_skill = self.skill.parent.parent / 'workrally-shotlist-video/SKILL.md'
        shot_skill.parent.mkdir(parents=True)
        shot_skill.write_text('fixture only', encoding='utf-8')
        self.runner = WorkflowRunner(self.library)
        self.runner.save_settings({'codexExe': sys.executable, 'skillPath': str(self.skill)})
        self.production_gate = None
        self.publish_gates = {}
        self.production_calls, self.publish_calls = [], []
        self.needs_verification = set()
        self.unsubmitted_pause = set()
        self.unverified_completion = set()
        self.states = {}
        self.handoff = True
        self.mock_turn = patch.object(self.runner, '_run_turn', side_effect=self.turn)
        self.mock_turn.start()
        self.addCleanup(self.mock_turn.stop)

    def tearDown(self):
        if self.production_gate:
            self.production_gate.set()
        for gate in self.publish_gates.values():
            gate.set()
        for task in self.runner.list_tasks():
            if task.get('status') in ACTIVE:
                try:
                    self.runner.stop(task['id'])
                except ValueError:
                    pass
        self.wait(lambda: not self.runner.has_active_work())

    def wait(self, predicate, timeout=4):
        until = time.monotonic() + timeout
        while time.monotonic() < until:
            if predicate():
                return
            time.sleep(.01)
        self.fail('condition timed out: ' + repr(self.runner.list_tasks()))

    def start(self, episode='S01E01', target='publish', project='甲剧'):
        return self.runner.start(self.pids[project], episode, 'v001', target, '仅本地夹具')

    def state_path(self, task):
        return Path(task['projectRoot']) / f"02_分集制作/{task['episode']}/06_后期工程/工作流/{task['episode']}_工作流_{task['version']}.json"

    def write_state(self, task, verified=False):
        state = {'project': task['projectName'], 'episode': task['episode'], 'version': task['version'],
                 'status': 'ready_for_review', 'publishing': {'account': '同一账号'},
                 'finalVideo': {'sha256': 'fixture'}, 'covers': {'landscape': {}, 'portrait': {}}}
        state.update(self.states.get(task['episode'], {}))
        if verified:
            state.update(status='published', publication={'status': 'published', 'verification': {
                'platform': 'douyin', 'source': 'creator_ui', 'url': 'https://fixture.invalid/1',
                'observedAt': '2026-10-27T10:00:00+08:00'}})
        atomic_json(self.state_path(task), state)
        return state

    def turn(self, task, resume, extra):
        if not task.get('sessionId'):
            task['sessionId'] = 'session-' + task['id']
        task.update(status='running')
        self.runner._save(task)
        if task.get('phase') != 'publication':
            self.production_calls.append((task['projectName'], task['episode']))
            if self.production_gate:
                self.production_gate.wait(5)
            self.write_state(task)
            task.update(status='completed', message='制作完成', readyForPublication=self.handoff)
        else:
            self.assertTrue(resume)
            self.publish_calls.append((task['episode'], task['sessionId'], extra))
            task['publishQueue']['attempted'] = True
            self.runner._save(task)
            state = self.write_state(task)
            state.update(status='publishing', publication={'status': 'publishing'})
            atomic_json(self.state_path(task), state)
            gate = self.publish_gates.get(task['episode'])
            if gate:
                gate.wait(5)
            if task['episode'] in self.unverified_completion:
                task.update(status='completed', message='缺少回执的模型完成文字')
            elif task['episode'] in self.needs_verification:
                task.update(status='needs_user', message='等待本人验证')
                if task['episode'] in self.unsubmitted_pause:
                    self.write_unsubmitted_intent(task)
                    task.update(stage='publication_evidence_tool', message='尚未点击发布，截图工具暂不可用')
            else:
                self.write_state(task, verified=True)
                task.update(status='completed', message='真实夹具核验完成')
        self.runner._save(task)

    def write_unsubmitted_intent(self, task, **changes):
        relative = f"02_分集制作/{task['episode']}/07_质检/抖音发布/{task['episode']}_发布记录_{task['version']}.json"
        state = self.write_state(task)
        state.update(status='publishing', publication={'status': 'publishing', 'receipt': relative,
                                                       'method': 'existing_chrome_extension'})
        record = {'episode': task['episode'], 'version': task['version'], 'status': 'publishing',
                  'method': 'existing_chrome_extension', 'account': state['publishing']['account'],
                  'startedAt': task['publishQueue']['startedAt'], 'phase': 'awaiting_browser_action',
                  'publishClicked': False, 'publishClickCount': 0}
        record.update(changes)
        atomic_json(self.state_path(task), state)
        path = Path(task['projectRoot']) / relative
        atomic_json(path, record)
        return path

    def test_different_projects_and_episodes_make_progress_together(self):
        self.production_gate = threading.Event()
        first = self.start(target='review')
        self.start('S01E02', target='review')
        self.start(target='review', project='乙剧')
        self.wait(lambda: len(self.production_calls) == 3)
        self.assertTrue(all(t['status'] == 'running' for t in self.runner.list_tasks()))
        for target in ['publish', 'review']:
            with self.assertRaisesRegex(FileExistsError, '其他集数可并行'):
                self.start(target=target)
        with self.assertRaises(FileExistsError):
            self.runner.resume(first['id'], '同一任务不能并发续跑')
        self.production_gate.set()
        self.wait(lambda: not self.runner.has_active_work())

    def test_simultaneous_starts_of_one_episode_admit_only_one(self):
        self.production_gate = threading.Event()
        barrier = threading.Barrier(2)

        def submit():
            barrier.wait()
            try:
                self.start(target='review')
                return 'started'
            except FileExistsError:
                return 'conflict'

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: submit(), range(2)))
        self.assertCountEqual(results, ['started', 'conflict'])
        self.assertEqual(len(self.runner.list_tasks()), 1)

    def test_same_account_queues_and_automatically_resumes_original_sessions(self):
        self.publish_gates['S01E01'] = threading.Event()
        first = self.start()
        self.wait(lambda: len(self.publish_calls) == 1)
        second = self.start('S01E02')
        self.wait(lambda: self.runner.get(second['id'])['status'] == 'queued_for_publish')
        third = self.start('S01E03')
        self.wait(lambda: self.runner.get(second['id'])['status'] == 'queued_for_publish'
                  and self.runner.get(third['id'])['status'] == 'queued_for_publish')
        self.assertEqual(len(self.production_calls), 3, 'production must finish while another episode is publishing')
        self.assertEqual(len(self.publish_calls), 1)
        tasks = {t['id']: t for t in self.runner.list_tasks()}
        self.assertEqual(tasks[second['id']]['publishQueue']['position'], 1)
        self.assertEqual(tasks[third['id']]['publishQueue']['position'], 2)
        with self.assertRaises(FileExistsError):
            self.start('S01E02', target='review')
        self.publish_gates['S01E01'].set()
        self.wait(lambda: not self.runner.has_active_work())
        self.assertEqual([p[0] for p in self.publish_calls], ['S01E01', 'S01E02', 'S01E03'])
        for task in [first, second, third]:
            saved = self.runner.get(task['id'])
            self.assertEqual(saved['status'], 'completed')
            self.assertEqual(saved['publishQueue']['state'], 'done')
            self.assertIn((saved['episode'], saved['sessionId'], ''), self.publish_calls)

    def test_cancel_queued_task_preserves_production_and_can_rejoin(self):
        self.publish_gates['S01E01'] = threading.Event()
        first = self.start()
        self.wait(lambda: len(self.publish_calls) == 1)
        second = self.start('S01E02')
        self.wait(lambda: self.runner.get(second['id'])['status'] == 'queued_for_publish')
        original = self.state_path(second).read_bytes()
        self.runner.stop(second['id'])
        self.wait(lambda: second['id'] not in self.runner.workers)
        saved = self.runner.get(second['id'])
        self.assertEqual(saved['status'], 'interrupted')
        self.assertEqual(saved['publishQueue']['state'], 'cancelled')
        self.assertEqual(self.state_path(second).read_bytes(), original)
        self.runner.resume(second['id'], '重新加入发布队列')
        self.wait(lambda: self.runner.get(second['id'])['status'] == 'queued_for_publish')
        self.publish_gates['S01E01'].set()
        self.wait(lambda: not self.runner.has_active_work())
        self.assertEqual(len(self.production_calls), 2, 'requeue must not remake the episode')
        self.assertEqual(self.runner.get(second['id'])['sessionId'], saved['sessionId'])
        self.assertEqual(self.publish_calls[-1][2], '重新加入发布队列')
        self.assertEqual(self.runner.get(first['id'])['publishQueue']['state'], 'done')

    def test_verification_or_unknown_result_reserves_browser_until_same_task_resumes(self):
        self.needs_verification.add('S01E01')
        first = self.start()
        self.wait(lambda: not self.runner.has_active_work())
        self.assertEqual(self.runner.get(first['id'])['publishQueue']['state'], 'held')
        second = self.start('S01E02')
        self.wait(lambda: self.runner.get(second['id'])['status'] == 'queued_for_publish')
        time.sleep(.05)
        self.assertEqual(len(self.publish_calls), 1)
        self.start('S01E03', target='review')
        self.wait(lambda: ('甲剧', 'S01E03') in self.production_calls)
        self.needs_verification.clear()
        self.runner.resume(first['id'], '本人已完成验证')
        self.wait(lambda: not self.runner.has_active_work())
        self.assertEqual([p[0] for p in self.publish_calls], ['S01E01', 'S01E01', 'S01E02'])

    def test_recorded_account_cooldown_waits_without_launching_a_model(self):
        deadline = time.time() + 1
        self.states['S01E01'] = {'publication': {'status': 'deferred',
            'nextAllowedAt': datetime.fromtimestamp(deadline, timezone.utc).isoformat()}}
        task = self.start()
        self.wait(lambda: bool(self.runner.get(task['id']).get('publishQueue', {}).get('notBefore')))
        self.assertEqual(self.publish_calls, [])
        self.wait(lambda: not self.runner.has_active_work())
        self.assertEqual(self.runner.get(task['id'])['status'], 'completed')
        self.assertEqual(len(self.publish_calls), 1)

    def test_model_completion_without_receipt_holds_the_queue(self):
        self.unverified_completion.add('S01E01')
        task = self.start()
        self.wait(lambda: not self.runner.has_active_work())
        saved = self.runner.get(task['id'])
        self.assertEqual(saved['status'], 'needs_user')
        self.assertEqual(saved['publishQueue']['state'], 'held')
        self.start('S01E02')
        self.wait(lambda: any(t['status'] == 'queued_for_publish' for t in self.runner.list_tasks()))
        self.assertEqual(len(self.publish_calls), 1)

    def test_unsubmitted_pause_yields_queue_and_can_resume_original_session(self):
        self.needs_verification.add('S01E01')
        self.unsubmitted_pause.add('S01E01')
        first = self.start()
        self.wait(lambda: not self.runner.has_active_work())
        paused = self.runner.get(first['id'])
        self.assertEqual(paused['status'], 'needs_user')
        self.assertEqual(paused['publishQueue']['state'], 'paused')
        self.assertEqual(paused['publishQueue']['releaseReason'], 'not_submitted')
        workflow = self.state_path(first).read_bytes()
        second = self.start('S01E02')
        self.wait(lambda: not self.runner.has_active_work())
        self.assertEqual(self.runner.get(second['id'])['publishQueue']['state'], 'done')
        self.assertEqual(self.state_path(first).read_bytes(), workflow)
        self.assertEqual(self.runner.get(first['id'])['message'], paused['message'])
        self.needs_verification.clear()
        self.runner.resume(first['id'], '')
        self.wait(lambda: not self.runner.has_active_work())
        saved = self.runner.get(first['id'])
        self.assertEqual(saved['sessionId'], paused['sessionId'])
        self.assertEqual(saved['publishQueue']['state'], 'done')
        self.assertNotIn('releaseReason', saved['publishQueue'])
        self.assertEqual([call[0] for call in self.publish_calls], ['S01E01', 'S01E02', 'S01E01'])
        self.assertEqual(len(self.production_calls), 2)

    def test_periodic_reconciliation_yields_legacy_unsubmitted_holder(self):
        self.needs_verification.add('S01E01')
        first = self.start()
        self.wait(lambda: not self.runner.has_active_work())
        original = self.runner.get(first['id'])
        condition_wait = self.runner.changed.wait
        with patch.object(self.runner.changed, 'wait', side_effect=lambda seconds: condition_wait(min(seconds, .05))):
            second = self.start('S01E02')
            self.wait(lambda: self.runner.get(second['id']).get('publishQueue', {}).get('waitingFor'))
            record = self.write_unsubmitted_intent(original)
            workflow, receipt = self.state_path(first).read_bytes(), record.read_bytes()
            self.wait(lambda: not self.runner.has_active_work())
        saved = self.runner.get(first['id'])
        self.assertEqual(saved['status'], original['status'])
        self.assertEqual(saved['message'], original['message'])
        self.assertEqual(saved['publishQueue']['state'], 'paused')
        self.assertEqual(self.state_path(first).read_bytes(), workflow)
        self.assertEqual(record.read_bytes(), receipt)
        self.assertEqual([call[0] for call in self.publish_calls], ['S01E01', 'S01E02'])
        self.assertEqual(self.runner.get(second['id'])['publishQueue']['state'], 'done')

    def test_restart_yields_unsubmitted_pause_without_replaying_old_task(self):
        self.needs_verification.add('S01E01')
        first = self.start()
        self.wait(lambda: not self.runner.has_active_work())
        original = self.runner.get(first['id'])
        record = self.write_unsubmitted_intent(original)
        workflow, receipt = self.state_path(first).read_bytes(), record.read_bytes()
        recovered = WorkflowRunner(self.library)
        saved = recovered.get(first['id'])
        self.assertEqual(saved['status'], 'needs_user')
        self.assertEqual(saved['publishQueue']['state'], 'paused')
        self.assertEqual(saved['sessionId'], original['sessionId'])
        self.assertEqual(self.state_path(first).read_bytes(), workflow)
        self.assertEqual(record.read_bytes(), receipt)
        self.assertEqual(len(self.publish_calls), 1)
        self.assertFalse(recovered.has_active_work())

    def test_unsubmitted_release_requires_matching_explicit_unclicked_receipt(self):
        self.needs_verification.add('S01E01')
        first = self.start()
        self.wait(lambda: not self.runner.has_active_work())
        original = self.runner.get(first['id'])
        for change in [{'publishClicked': True}, {'publishClicked': None}, {'publishClickCount': 1},
                       {'publishClickCount': False}, {'publishClickCount': None}, {'phase': 'uncertain'},
                       {'status': 'submitted'}, {'episode': 'S01E02'}, {'version': 'v002'},
                       {'account': '其他账号'}, {'project': '其他剧目'}, {'submittedAt': original['updatedAt']},
                       {'verification': {'source': 'model'}}, {'securityVerification': {'observed': True}},
                       {'startedAt': '2000-01-01T00:00:00+08:00'}, {'startedAt': 'invalid'},
                       {'startedAt': '2099-01-01T00:00:00+08:00'},
                       {'startedAt': '2099-01-01T00:00:00'}]:
            with self.subTest(change=change):
                self.write_unsubmitted_intent(original, **change)
                self.runner.refresh_tasks()
                self.assertEqual(self.runner.get(first['id'])['publishQueue']['state'], 'held')
        self.write_unsubmitted_intent(original)
        state = self.write_state(first)
        state['publication'] = {'status': 'publishing', 'method': 'existing_chrome_extension', 'receipt': '../outside.json'}
        atomic_json(self.state_path(first), state)
        self.runner.refresh_tasks()
        self.assertEqual(self.runner.get(first['id'])['publishQueue']['state'], 'held')

    def test_unclicked_intent_keeps_abnormal_and_busy_turns_reserved(self):
        self.needs_verification.add('S01E01')
        first = self.start()
        self.wait(lambda: not self.runner.has_active_work())
        original = self.runner.get(first['id'])
        self.write_unsubmitted_intent(original)
        for status in ['failed', 'interrupted', 'running', 'waiting_for_input', 'completed']:
            with self.subTest(status=status):
                self.runner._save({**original, 'status': status})
                self.runner.refresh_tasks()
                self.assertEqual(self.runner.get(first['id'])['publishQueue']['state'], 'held')
        self.runner._save(original)
        for active in [self.runner.workers, self.runner.clients]:
            if isinstance(active, set):
                active.add(first['id'])
            else:
                active[first['id']] = object()
            try:
                self.runner.refresh_tasks()
                self.assertEqual(self.runner.get(first['id'])['publishQueue']['state'], 'held')
            finally:
                if isinstance(active, set):
                    active.discard(first['id'])
                else:
                    active.pop(first['id'])

        shared = {**original, 'id': 'e' * 32, 'target': 'review', 'publishQueue': None}
        (self.runner.directory / shared['id']).mkdir()
        self.runner._save(shared)
        self.runner.workers.add(shared['id'])
        try:
            self.runner.refresh_tasks()
            self.assertEqual(self.runner.get(first['id'])['publishQueue']['state'], 'held')
        finally:
            self.runner.workers.discard(shared['id'])

    def test_external_verification_releases_all_idle_holders_and_continues_queue(self):
        self.needs_verification.add('S01E01')
        first = self.start()
        self.wait(lambda: not self.runner.has_active_work())
        original = self.runner.get(first['id'])
        duplicate = {**original, 'id': 'd' * 32, 'status': 'schedule_missed',
                     'publishQueue': dict(original['publishQueue'])}
        (self.runner.directory / duplicate['id']).mkdir()
        self.runner._save(duplicate)
        history = (self.runner.directory / first['id'] / 'events.jsonl').read_bytes()
        # Shorten only the timed wait, so the test exercises periodic disk reconciliation.
        condition_wait = self.runner.changed.wait
        with patch.object(self.runner.changed, 'wait', side_effect=lambda seconds: condition_wait(min(seconds, .05))):
            second = self.start('S01E02')
            self.wait(lambda: self.runner.get(second['id']).get('publishQueue', {}).get('waitingFor'))
            self.write_state(first, verified=True)
            workflow = self.state_path(first).read_bytes()
            self.wait(lambda: not self.runner.has_active_work())
        self.assertEqual([call[0] for call in self.publish_calls], ['S01E01', 'S01E02'])
        for task in [first, duplicate]:
            saved = self.runner.get(task['id'])
            self.assertEqual(saved['status'], 'completed')
            self.assertEqual(saved['publishQueue']['state'], 'done')
            self.assertEqual(saved['sessionId'], original['sessionId'])
        self.assertEqual(self.state_path(first).read_bytes(), workflow)
        self.assertTrue((self.runner.directory / first['id'] / 'events.jsonl').read_bytes().startswith(history))

    def test_manual_publication_confirmation_wakes_next_task_and_releases_duplicate_holders(self):
        self.needs_verification.add('S01E01')
        first = self.start()
        self.wait(lambda: not self.runner.has_active_work())
        original = self.runner.get(first['id'])
        duplicate = {**original, 'id': 'd' * 32, 'publishQueue': dict(original['publishQueue'])}
        self.runner._save(duplicate)
        second = self.start('S01E02')
        self.wait(lambda: self.runner.get(second['id']).get('publishQueue', {}).get('waitingFor'))
        self.runner.mark_published(first['id'], first['version'], original['updatedAt'])
        self.wait(lambda: not self.runner.has_active_work())
        self.assertEqual([call[0] for call in self.publish_calls], ['S01E01', 'S01E02'])
        for task in [first, duplicate]:
            saved = self.runner.get(task['id'])
            self.assertEqual(saved['status'], 'completed')
            self.assertEqual(saved['publishQueue']['state'], 'done')
            self.assertEqual(saved['manualPublication']['source'], 'manager_user')
            self.assertEqual(saved['sessionId'], original['sessionId'])
        self.assertEqual(self.runner.get(second['id'])['publishQueue']['state'], 'done')

    def test_restart_releases_verified_holder_without_starting_a_turn(self):
        self.needs_verification.add('S01E01')
        first = self.start()
        self.wait(lambda: not self.runner.has_active_work())
        self.write_state(first, verified=True)
        workflow = self.state_path(first).read_bytes()
        recovered = WorkflowRunner(self.library)
        saved = recovered.get(first['id'])
        self.assertEqual(saved['status'], 'completed')
        self.assertEqual(saved['publishQueue']['state'], 'done')
        self.assertEqual(self.state_path(first).read_bytes(), workflow)
        self.assertEqual(len(self.publish_calls), 1)
        self.assertFalse(recovered.has_active_work())

    def test_refresh_reconciles_external_publication_without_a_turn_or_session_cleanup(self):
        self.needs_verification.add('S01E01')
        first = self.start()
        self.wait(lambda: not self.runner.has_active_work())
        self.write_state(first, verified=True)
        workflow = self.state_path(first).read_bytes()
        saved = self.runner.get(first['id'])
        session_id = saved['sessionId']
        events = self.runner.directory / first['id'] / 'events.jsonl'
        history = events.read_bytes()
        with patch.object(self.runner, '_launch') as launch, \
                patch.object(self.runner, '_cleanup_publication_session') as cleanup:
            saved = next(t for t in self.runner.refresh_tasks() if t['id'] == first['id'])
            launch.assert_not_called()
            cleanup.assert_not_called()
        self.assertEqual(saved['status'], 'completed')
        self.assertEqual(saved['publishQueue']['state'], 'done')
        self.assertEqual(saved['sessionId'], session_id)
        self.assertEqual(self.state_path(first).read_bytes(), workflow)
        self.assertTrue(events.read_bytes().startswith(history))
        reconciled_events = events.read_bytes()
        self.runner.refresh_tasks()
        self.assertEqual(events.read_bytes(), reconciled_events)
        self.assertEqual(len(self.publish_calls), 1)
        self.assertFalse(self.runner.has_active_work())

    def test_reconciliation_preserves_active_connections_and_unverified_holders(self):
        self.needs_verification.add('S01E01')
        first = self.start()
        self.wait(lambda: not self.runner.has_active_work())
        for status in ['published', 'reviewing', 'rejected']:
            with self.subTest(status=status):
                state = self.write_state(first, verified=True)
                state['publication']['status'] = status
                state['publication']['verification']['source'] = 'model'
                atomic_json(self.state_path(first), state)
                self.runner.refresh_tasks()
                self.assertEqual(self.runner.get(first['id'])['publishQueue']['state'], 'held')
        self.write_state(first, verified=True)
        for active in [self.runner.workers, self.runner.clients]:
            if isinstance(active, set):
                active.add(first['id'])
            else:
                active[first['id']] = object()
            try:
                self.runner.refresh_tasks()
                self.assertEqual(self.runner.get(first['id'])['publishQueue']['state'], 'held')
            finally:
                if isinstance(active, set):
                    active.discard(first['id'])
                else:
                    active.pop(first['id'])
        for change in [{'project': '其他剧目'}, {'publication': {'status': 'published'}}, {'publication': {'status': 'needs_check'}}]:
            state = self.write_state(first)
            state.update(change)
            atomic_json(self.state_path(first), state)
            self.runner.refresh_tasks()
            self.assertEqual(self.runner.get(first['id'])['publishQueue']['state'], 'held')

    def test_reconciliation_accepts_verified_reviewing_and_rejected_results(self):
        for episode, status in [('S01E01', 'reviewing'), ('S01E02', 'rejected')]:
            self.needs_verification.add(episode)
            task = self.start(episode)
            self.wait(lambda: not self.runner.has_active_work())
            state = self.write_state(task, verified=True)
            state['publication']['status'] = status
            atomic_json(self.state_path(task), state)
            self.runner._reconcile_publication_holders(self.runner.list_tasks())
            self.assertEqual(self.runner.get(task['id'])['publishQueue']['state'], 'done')
            self.assertEqual(self.runner.get(task['id'])['status'], 'completed')

    def test_stopping_active_publication_keeps_unknown_submission_reserved(self):
        self.publish_gates['S01E01'] = threading.Event()
        self.needs_verification.add('S01E01')
        task = self.start()
        self.wait(lambda: len(self.publish_calls) == 1)
        second = self.start('S01E02')
        self.wait(lambda: self.runner.get(second['id'])['status'] == 'queued_for_publish')
        self.runner.stop(task['id'])
        self.publish_gates['S01E01'].set()
        self.wait(lambda: task['id'] not in self.runner.workers)
        self.assertEqual(self.runner.get(task['id'])['status'], 'interrupted')
        self.assertEqual(self.runner.get(task['id'])['publishQueue']['state'], 'held')
        self.assertEqual(len(self.publish_calls), 1)

    def test_project_authorization_can_keep_existing_cooldown_disabled(self):
        self.states['S01E01'] = {'publication': {'status': 'deferred',
            'nextAllowedAt': '2099-10-27T10:00:00+08:00'}}
        atomic_json(self.projects[0] / '00_项目管理/本地工作流配置.json', {
            'project': self.projects[0].name, 'publishing': {'localCooldown': {
                'enabled': False, 'account': '同一账号', 'disabledBy': 'user', 'recordedAt': '2026-10-27T10:00:00+08:00'}}})
        task = self.start()
        self.wait(lambda: not self.runner.has_active_work())
        self.assertEqual(self.runner.get(task['id'])['status'], 'completed')
        self.assertEqual(len(self.publish_calls), 1)

    def test_quality_hold_or_unknown_account_prevents_publication(self):
        for change in [{'qualityHold': {'active': True}}, {'publishing': {'account': ''}}]:
            self.states['S01E01'] = change
            task = self.start()
            self.wait(lambda: not self.runner.has_active_work())
            self.assertEqual(self.runner.get(task['id'])['status'], 'blocked')
        self.assertEqual(self.publish_calls, [])

    def test_shared_daily_chrome_serializes_even_distinct_accounts(self):
        self.states['S01E02'] = {'publishing': {'account': '另一个账号'}}
        self.publish_gates['S01E01'] = threading.Event()
        self.start()
        self.wait(lambda: len(self.publish_calls) == 1)
        second = self.start('S01E02')
        self.wait(lambda: self.runner.get(second['id'])['status'] == 'queued_for_publish')
        self.assertEqual(len(self.publish_calls), 1)
        self.publish_gates['S01E01'].set()
        self.wait(lambda: not self.runner.has_active_work())
        self.assertEqual(len(self.publish_calls), 2)

    def test_missing_or_wrong_workflow_never_enters_publication(self):
        self.states['S01E01'] = {'project': '其他剧目'}
        task = self.start()
        self.wait(lambda: not self.runner.has_active_work())
        self.assertEqual(self.runner.get(task['id'])['status'], 'blocked')
        self.assertEqual(self.publish_calls, [])

    def test_completion_without_explicit_handoff_does_not_start_publication(self):
        self.handoff = False  # A production turn may honor a new "先不发布" instruction.
        task = self.start()
        self.wait(lambda: not self.runner.has_active_work())
        self.assertEqual(self.runner.get(task['id'])['status'], 'completed')
        self.assertEqual(self.publish_calls, [])

    def test_restart_keeps_reservation_and_does_not_automatically_publish(self):
        self.needs_verification.add('S01E01')
        task = self.start()
        self.wait(lambda: not self.runner.has_active_work())
        snapshot = self.runner.get(task['id'])
        snapshot['status'] = 'running'
        snapshot['publishQueue']['state'] = 'running'
        self.runner._save(snapshot)
        recovered = WorkflowRunner(self.library)
        saved = recovered.get(task['id'])
        self.assertEqual(saved['status'], 'interrupted')
        self.assertEqual(saved['publishQueue']['state'], 'held')
        self.assertEqual(saved['sessionId'], snapshot['sessionId'])
        self.assertFalse(recovered.has_active_work())

    def test_real_stdio_protocol_splits_turns_and_retains_session_and_permissions(self):
        self.mock_turn.stop()
        fixture = Path(__file__).parent / 'fixtures/codex_app_server.py'
        calls = []

        def client(argv, cwd, stderr, on_event, on_request):
            instance = CodexClient([sys.executable, str(fixture), '--publish-stages'], cwd, stderr, on_event, on_request)
            original = instance.request

            def request(method, params, **kwargs):
                calls.append((method, params))
                return original(method, params, **kwargs)

            instance.request = request
            return instance

        with patch('backend.app.drama.runner.CodexClient', side_effect=client):
            task = self.start()
            self.wait(lambda: not self.runner.has_active_work())
        saved = self.runner.get(task['id'])
        self.assertEqual(saved['status'], 'completed', saved['message'])
        self.assertEqual(saved['publishQueue']['state'], 'done')
        self.assertEqual([method for method, _ in calls].count('thread/start'), 1)
        self.assertEqual([method for method, _ in calls].count('thread/resume'), 1)
        turns = [params for method, params in calls if method == 'turn/start']
        self.assertEqual(len(turns), 2)
        self.assertEqual(turns[0]['threadId'], turns[1]['threadId'])
        self.assertIn('本回合只制作到', turns[0]['input'][0]['text'])
        self.assertIn('禁止 publish --execute', turns[0]['input'][0]['text'])
        self.assertIn('取得发布队列执行资格', turns[1]['input'][0]['text'])
        self.assertTrue(all(t['sandboxPolicy'] == {'type': 'dangerFullAccess'} for t in turns))

    def test_real_stdio_waiting_for_input_keeps_next_publication_queued(self):
        self.mock_turn.stop()
        fixture = Path(__file__).parent / 'fixtures/codex_app_server.py'

        def client(argv, cwd, stderr, on_event, on_request):
            return CodexClient([sys.executable, str(fixture), '--publish-stages', '--publish-wait'],
                               cwd, stderr, on_event, on_request)

        with patch('backend.app.drama.runner.CodexClient', side_effect=client):
            first = self.start()
            self.wait(lambda: self.runner.get(first['id'])['status'] == 'waiting_for_input')
            second = self.start('S01E02')
            self.wait(lambda: self.runner.get(second['id'])['status'] == 'queued_for_publish')
            self.assertNotEqual(self.runner.get(first['id'])['sessionId'], self.runner.get(second['id'])['sessionId'])
            self.assertEqual(self.runner.pending_requests(second['id']), [])
            pending = self.runner.pending_requests(first['id'])[0]
            self.runner.reply_request(first['id'], pending['id'], 'answer', {'permission': '允许本次测试'})
            self.wait(lambda: self.runner.get(second['id'])['status'] == 'waiting_for_input')
            self.assertEqual(self.runner.get(first['id'])['publishQueue']['state'], 'done')
            pending = self.runner.pending_requests(second['id'])[0]
            self.runner.reply_request(second['id'], pending['id'], 'answer', {'permission': '允许本次测试'})
            self.wait(lambda: not self.runner.has_active_work())
        self.assertEqual(self.runner.get(second['id'])['publishQueue']['state'], 'done')

    def publication_holder(self, episode, marker, *, state='held', attempted=False,
                           channel='manager', status='blocked', order=1):
        task = {'id': marker * 32, 'projectId': self.pids['甲剧'], 'projectName': '甲剧',
                'projectRoot': str(self.projects[0]), 'episode': episode, 'version': 'v001',
                'target': 'publish', 'phase': 'publication', 'status': status,
                'publishChannel': channel, 'settings': {'agentId': 'codex'}, 'sessionId': '',
                'publishQueue': {'state': state, 'attempted': attempted,
                                 'account': '同一账号', 'order': order}}
        self.runner._save(task)
        return self.runner.get(task['id'])

    def write_preparation(self, task, state):
        directory = Path(task['projectRoot']) / f"02_分集制作/{task['episode']}/07_质检/抖音发布"
        directory.mkdir(parents=True, exist_ok=True)
        atomic_json(directory / f"{task['episode']}_管理器发布准备_2026-11-05T10-00-00_{task['version']}.json",
                    {'taskId': task['id'], 'state': state})
        return task

    def test_only_a_live_reservation_blocks_the_episode_being_published(self):
        fresh = self.publication_holder('S01E03', '9', state='queued', order=90)
        failed = self.write_preparation(self.publication_holder('S01E01', '1', order=10), 'failed')
        running = self.publication_holder('S01E02', '2', state='running', order=20)

        # A never-submitted failed turn must not block the episode being published.
        self.assertFalse(self.runner._holds_publication_channel(self.runner.get(failed['id'])))
        self.assertIsNone(self.runner._publication_blocker([fresh, self.runner.get(failed['id'])], fresh))

        # Episodes that are merely still waiting keep their fair order behind each other.
        ahead = self.publication_holder('S01E01', '1', state='queued', status='queued_for_publish', order=10)
        self.assertEqual(self.runner._publication_blocker([fresh, ahead], fresh)['episode'], 'S01E01')
        self.assertIsNone(self.runner._publication_blocker([fresh, ahead], ahead))

        # A submission without a receipt yet keeps the channel until the same task resumes.
        self.assertTrue(self.runner._holds_publication_channel(running))
        self.assertEqual(self.runner._publication_blocker([fresh, running], fresh)['episode'], 'S01E02')

        # A live unconfirmed publish tab really is occupying shared Chrome, so it still blocks.
        awaiting = self.write_preparation(
            self.publication_holder('S01E02', '2', status='needs_user', order=20),
            'awaiting_publish_confirm')
        self.assertTrue(self.runner._holds_publication_channel(self.runner.get(awaiting['id'])))

        # Abandoning that turn releases it again.
        self.write_preparation(awaiting, 'abandoned')
        self.assertFalse(self.runner._holds_publication_channel(self.runner.get(awaiting['id'])))

        # Codex-path wreckage with no submission carries no browser reservation.
        self.assertFalse(self.runner._holds_publication_channel(
            self.publication_holder('S01E01', '3', channel='codex')))

        # The task list hands the interface this verdict, so it can't re-derive occupancy from
        # the raw `held` flag and lock a released episode's review and publish controls.
        submitted = self.publication_holder('S01E04', '8', attempted=True, status='needs_user', order=40)
        shown = {item['id']: item for item in self.runner.tasks_for_ui()}
        self.assertTrue(shown[submitted['id']]['publishQueue']['holdsChannel'])
        self.assertFalse(shown[failed['id']]['publishQueue']['holdsChannel'])

    def test_submitted_turn_without_receipt_still_outranks_a_clean_workflow(self):
        stalled = self.publication_holder('S01E01', '4', attempted=True, status='needs_user')
        self.write_preparation(stalled, 'failed')
        self.write_state(stalled)
        # Disk carries no publish intent: nothing was ever submitted, so the channel is free
        # and the same episode stays open to a fresh publish entry.
        self.assertFalse(self.runner._holds_publication_channel(self.runner.get(stalled['id'])))
        self.runner._assert_episode_available(self.projects[0], self.pids['甲剧'], 'S01E01')

        # The same turn with a persisted publishing intent must keep the channel until it resumes.
        self.states['S01E01'] = {'publication': {'status': 'publishing'}}
        self.write_state(self.runner.get(stalled['id']))
        self.assertTrue(self.runner._holds_publication_channel(self.runner.get(stalled['id'])))
        with self.assertRaisesRegex(FileExistsError, '请先处理该集原任务'):
            self.runner._assert_episode_available(self.projects[0], self.pids['甲剧'], 'S01E01')
        self.states.pop('S01E01')


if __name__ == '__main__':
    unittest.main()
