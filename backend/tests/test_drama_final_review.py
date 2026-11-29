"""Review and publication of a pinned local final, without a model or real upload."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from backend.app.drama import final_review, publication
from backend.app.drama.api import register
from backend.app.drama.library import Library, atomic_json, digest, read_json
from backend.app.drama.runner import WorkflowRunner
from backend.app.standalone.api import create_app


class FinalReviewCase(unittest.TestCase):
    def setUp(self):
        temporary_root = Path(__file__).resolve().parents[2] / 'tmp'
        temporary_root.mkdir(exist_ok=True)
        temporary = tempfile.TemporaryDirectory(prefix='final-review-test-', dir=temporary_root)
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.root = self.base / 'workspace/01_剧集项目/审看片夹具'
        self.episode = 'S01E01'
        self.ep = self.root / '02_分集制作' / self.episode
        self.ep.mkdir(parents=True)
        self.final = self.root / '03_交付成片/S01E01/S01E01_成片_v001.mp4'
        self.final.parent.mkdir(parents=True)
        self.final.write_bytes(b'existing final for human review')
        self.state_path = self.ep / '06_后期工程/工作流/S01E01_工作流_v001.json'
        self.state = {'project': self.root.name, 'episode': self.episode, 'version': 'v001',
                      'status': 'ready_for_review', 'options': {'stopBeforePublish': True},
                      'finalVideo': {'path': self.final.relative_to(self.root).as_posix(), 'sha256': digest(self.final)},
                      'publishing': {'account': 'fixture-account'}, 'covers': {}, 'customField': {'preserve': True}}
        atomic_json(self.state_path, self.state)
        self.library = Library(self.base / 'data')
        self.pid = self.library.set_workspace(str(self.base / 'workspace'))['projects'][0]['id']
        self.runner = WorkflowRunner(self.library)
        self.skill = self.base / 'SKILL.md'
        self.skill.write_text('offline fixture only', encoding='utf-8')
        self.runner.save_settings({'codexExe': sys.executable, 'skillPath': str(self.skill)})

    def detail(self):
        return self.library.episode(self.pid, self.episode)

    def approve(self):
        detail = self.detail()
        final = next(item for item in detail['videos'] if item['kind'] == 'final')
        return self.runner.review_final(self.pid, self.episode, final['id'],
                                        detail['workflows'][0]['workflowSha256'], final['sha256'])

    def publish(self):
        final = next(item for item in self.detail()['videos'] if item['kind'] == 'final')
        return self.runner.publish_reviewed_final(self.pid, self.episode, final['id'], final['sha256'])

    def test_mark_only_saves_explicit_human_review_and_keeps_stop_before_publish(self):
        before = self.state_path.read_bytes()
        self.detail()
        self.assertEqual(before, self.state_path.read_bytes(), 'scanning must be read only')
        with patch.object(self.runner, '_launch') as launch:
            detail = self.approve()
        launch.assert_not_called()
        state = read_json(self.state_path)
        self.assertEqual(state['humanReview']['sha256'], digest(self.final))
        self.assertEqual(state['humanReview']['source'], 'manager_user')
        self.assertTrue(state['options']['stopBeforePublish'])
        self.assertEqual(state['customField'], {'preserve': True})
        self.assertEqual(state['status'], 'ready_for_review')
        self.assertEqual(detail['workflows'][0]['reviewState'], 'approved')
        self.assertEqual(self.library.project_detail(self.pid)['episodes'][0]['status'], 'reviewed')
        self.assertEqual(self.runner.list_tasks(), [])

    def test_changed_workflow_or_video_cannot_be_approved_from_stale_page(self):
        for change in ['workflow', 'video']:
            atomic_json(self.state_path, self.state)
            self.final.write_bytes(b'existing final for human review')
            detail = self.detail()
            item = detail['videos'][0]
            if change == 'workflow':
                atomic_json(self.state_path, {**self.state, 'customField': {'new': True}})
            else:
                self.final.write_bytes(b'changed final')
            with self.subTest(change=change), self.assertRaises(FileExistsError):
                self.runner.review_final(self.pid, self.episode, item['id'], detail['workflows'][0]['workflowSha256'], item['sha256'])
            self.assertNotIn('humanReview', read_json(self.state_path))

    def test_human_review_overrides_quality_hold_without_erasing_evidence(self):
        hold = {'active': True, 'reason': '画面坐姿前景膝腿，待用户裁决', 'report': '07_质检/问题.md'}
        atomic_json(self.state_path, {**self.state, 'status': 'needs_revision', 'qualityHold': hold})
        detail = self.approve()
        state = read_json(self.state_path)
        self.assertEqual(state['qualityHold'], hold)
        self.assertEqual(state['status'], 'needs_revision')
        self.assertTrue(state['options']['stopBeforePublish'])
        self.assertEqual(state['humanReview']['qualityOverride'], {'status': 'needs_revision', 'reason': hold['reason']})
        self.assertEqual(detail['workflows'][0]['reviewReason'], '')
        self.assertEqual(detail['workflows'][0]['reviewState'], 'approved')
        self.assertEqual(self.library.project_detail(self.pid)['episodes'][0]['status'], 'reviewed')

    def test_submission_unfinished_and_replaced_edition_cannot_be_bypassed(self):
        for values in [{'publication': {'status': 'submitted'}},
                       {'status': 'editing'}, {'finalRetention': {'status': 'superseded'}}]:
            atomic_json(self.state_path, {**self.state, **values})
            with self.subTest(values=values), self.assertRaises(ValueError):
                self.approve()
            self.assertNotIn('humanReview', read_json(self.state_path))

    def test_manual_quality_override_reaches_cover_preparation_and_publication_slot(self):
        atomic_json(self.state_path, {**self.state, 'status': 'needs_revision',
                                    'qualityHold': {'active': True, 'reason': '人工决定保留本版'}})
        self.approve()
        with patch.object(self.runner, '_launch'):
            task = self.publish()
        state = read_json(self.state_path)
        self.assertEqual(publication.missing_covers(task, state), ['landscape', 'portrait'])
        self.assertTrue(self.runner._prepare_cover_recovery(task))
        state['covers'] = {}
        for kind, size in [('landscape', (40, 30)), ('portrait', (30, 40))]:
            path = self.ep / f'04_生成素材/图片/封面/v001/{kind}.png'
            path.parent.mkdir(parents=True, exist_ok=True)
            Image.new('RGB', size, 'white').save(path)
            state['covers'][kind] = {'path': path.relative_to(self.root).as_posix(), 'sha256': digest(path)}
        atomic_json(self.state_path, state)
        self.assertTrue(self.runner._enqueue_publication(task))
        self.assertTrue(self.runner._wait_for_publication(task))
        self.assertEqual(task['publishQueue']['state'], 'running')
        self.assertTrue(read_json(self.state_path)['qualityHold']['active'])
        prompt = self.runner._prompt(task, True, '')
        self.assertIn('人工审看是本版成片质量的最终决定', prompt)
        self.assertIn('即使 qualityHold.active=true', prompt)
        self.assertIn('技能发布预检若因上述质量意见拒绝', prompt)

    def test_quality_hold_still_blocks_tasks_without_explicit_reviewed_final(self):
        atomic_json(self.state_path, {**self.state, 'qualityHold': {'active': True, 'reason': '字幕漏句'}})
        self.approve()
        state = read_json(self.state_path)
        ordinary_task = {'projectRoot': str(self.root), 'episode': self.episode, 'version': 'v001'}
        with self.assertRaisesRegex(ValueError, '质检阻断'):
            publication.validate_ready(state, task=ordinary_task)
        with self.assertRaisesRegex(ValueError, '制作检查'):
            publication.missing_covers(ordinary_task, state)
        with self.assertRaisesRegex(ValueError, '质检阻断'):
            publication.schedule_snapshot(ordinary_task, allow_missing_covers=True)

    def test_quality_override_cannot_publish_a_changed_video(self):
        atomic_json(self.state_path, {**self.state, 'status': 'needs_revision',
                                    'qualityHold': {'active': True, 'reason': '已人工审看'}})
        self.approve()
        with patch.object(self.runner, '_launch'):
            task = self.publish()
        self.final.write_bytes(b'a different video after review')
        for check in [lambda: self.runner._enqueue_publication(task),
                      lambda: publication.missing_covers(task, read_json(self.state_path))]:
            with self.assertRaisesRegex(ValueError, '已审成片发生变化'):
                check()

    def test_other_episode_and_outside_paths_cannot_be_reviewed(self):
        other = self.root / '03_交付成片/S01E02/S01E02_成片_v001.mp4'
        other.parent.mkdir(parents=True)
        other.write_bytes(b'other episode')
        for raw in [str(other), str(self.base / 'outside.mp4')]:
            atomic_json(self.state_path, {**self.state, 'finalVideo': {'path': raw}})
            with self.subTest(path=raw), self.assertRaises(ValueError):
                final_review.final_path({'projectRoot': str(self.root), 'episode': self.episode}, read_json(self.state_path))

    def test_mutated_final_becomes_pending_and_hash_checked_even_with_same_stat(self):
        self.approve()
        info = self.final.stat()
        self.final.write_bytes(b'X' * info.st_size)
        os.utime(self.final, ns=(info.st_atime_ns, info.st_mtime_ns))
        self.assertEqual(self.detail()['workflows'][0]['reviewState'], 'stale')
        with patch.object(self.runner, '_launch') as launch, self.assertRaises(FileExistsError):
            self.publish()
        launch.assert_not_called()

    def test_publish_requires_review_and_starts_only_the_chosen_final(self):
        with self.assertRaises(FileExistsError):
            self.publish()
        self.approve()
        with patch.object(self.runner, '_launch') as launch:
            task = self.publish()
        launch.assert_called_once()
        self.assertEqual(task['target'], 'publish')
        self.assertEqual(task['reviewedFinal']['sha256'], digest(self.final))
        prompt = self.runner._prompt(task, False, '')
        self.assertIn('禁止重新剪辑、转写、生视频', prompt)
        self.assertIn('只处理已审快照对应的本版成片', prompt)
        self.assertFalse(self.runner._adopt_publication_successor(task))

    def test_direct_publish_can_register_a_missing_publishing_account(self):
        atomic_json(self.state_path, {**self.state, 'publishing': {}})
        self.approve()
        final = next(item for item in self.detail()['videos'] if item['kind'] == 'final')
        with patch.object(self.runner, '_launch') as launch, \
                self.assertRaises(publication.AccountRequired) as raised:
            self.publish()
        launch.assert_not_called()
        self.assertIn('发布账号', str(raised.exception))
        with patch.object(self.runner, '_launch') as launch:
            task = self.runner.publish_reviewed_final(self.pid, self.episode, final['id'], final['sha256'],
                                                      account=' 补填账号 ')
        launch.assert_called_once()
        self.assertEqual(task['target'], 'publish')
        state = read_json(self.state_path)
        self.assertEqual(state['publishing']['account'], '补填账号')
        self.assertEqual(state['publishing']['accountRecordedBy'], 'manager_user')
        self.assertEqual(state['customField'], {'preserve': True})

    def test_recommended_publish_uses_reviewed_final_without_generating_local_covers(self):
        atomic_json(self.state_path, {**self.state, 'status': 'needs_revision',
                                    'qualityHold': {'active': True, 'reason': '人工确认保留'}})
        self.approve()
        final = next(item for item in self.detail()['videos'] if item['kind'] == 'final')
        with patch.object(self.runner, '_launch'):
            task = self.runner.publish_reviewed_final(self.pid, self.episode, final['id'], final['sha256'], 'douyin_recommended')
        self.assertEqual(task['coverSource'], 'douyin_recommended')
        self.assertEqual(publication.missing_covers(task, read_json(self.state_path)), [])
        self.assertFalse(self.runner._prepare_cover_recovery(task))
        self.assertNotIn('automation', task)
        self.assertTrue(self.runner._enqueue_publication(task))
        self.assertTrue(self.runner._wait_for_publication(task))
        self.assertEqual(read_json(self.state_path)['covers'], {})
        self.assertTrue(read_json(self.state_path)['qualityHold']['active'])
        prompt = self.runner._prompt(task, True, '')
        self.assertIn('不生成、不补做本地封面', prompt)
        self.assertIn('第一张推荐图', prompt)
        self.assertIn('不擅自改选其他图或回退生图', prompt)
        self.assertNotIn('封面需要真实生图', prompt)
        self.assertNotIn('封面生成失败或原结果丢失', prompt)

    def test_cover_choice_can_change_in_the_original_unsubmitted_session(self):
        with patch.object(self.runner, '_launch'):
            old = self.runner.start(self.pid, self.episode, 'v001', 'publish', '')
        self.assertIn('优先于项目或原会话中的平台推荐默认要求', self.runner._prompt(old, False, ''))
        old.update(status='blocked', sessionId='original-session', stage='cover_recovery')
        self.runner._save(old)
        with patch.object(self.runner, '_launch') as launch:
            task = self.runner.resume(old['id'], '', cover_source='douyin_recommended')
        launch.assert_called_once()
        self.assertEqual(task['id'], old['id'])
        self.assertEqual(task['sessionId'], old['sessionId'])
        self.assertEqual(task['coverSource'], 'douyin_recommended')
        with patch.object(self.runner, '_prepare_cover_recovery') as generate, patch.object(self.runner, '_run_turn') as turn:
            self.runner._run_production(task, True, '')
        generate.assert_not_called()
        turn.assert_called_once()

    def test_cover_source_cannot_change_after_a_publication_attempt(self):
        with patch.object(self.runner, '_launch'):
            task = self.runner.start(self.pid, self.episode, 'v001', 'publish', '', cover_source='douyin_recommended')
        task.update(status='blocked', sessionId='original-session', phase='publication',
                    publishQueue={'account': 'fixture-account', 'state': 'held', 'attempted': True})
        self.runner._save(task)
        with patch.object(self.runner, '_launch') as launch, self.assertRaisesRegex(ValueError, '发布现场'):
            self.runner.resume(task['id'], '', cover_source='local')
        launch.assert_not_called()
        self.assertEqual(self.runner.get(task['id'])['coverSource'], 'douyin_recommended')

    def test_recommended_source_is_explicit_and_invalid_values_do_not_start_a_task(self):
        with patch.object(self.runner, '_launch') as launch, self.assertRaises(ValueError):
            self.runner.start(self.pid, self.episode, 'v001', 'publish', '', cover_source='unknown')
        launch.assert_not_called()
        self.assertEqual(self.runner.list_tasks(), [])
        with patch.object(self.runner, '_launch'):
            task = self.runner.start(self.pid, self.episode, 'v001', 'review', '', cover_source='douyin_recommended')
        prompt = self.runner._prompt(task, False, '')
        self.assertIn('本次终点为待发布', prompt)
        self.assertIn('不进入发布队列', prompt)
        self.assertIn('不要为选封面提前操作抖音页面', prompt)

    def test_existing_production_task_continues_original_session(self):
        self.approve()
        with patch.object(self.runner, '_launch'):
            old = self.runner.start(self.pid, self.episode, 'v001', 'review', '先不发布')
        old.update(status='completed', sessionId='original-session')
        self.runner._save(old)
        with patch.object(self.runner, '_launch') as launch:
            task = self.publish()
        self.assertEqual(task['id'], old['id'])
        self.assertEqual(task['sessionId'], 'original-session')
        self.assertEqual(task['publicationAuthorization']['previousInstruction'], '先不发布')
        self.assertEqual(len(self.runner.list_tasks()), 1)
        self.assertTrue(launch.call_args.args[1], 'must resume instead of creating a new session')

    def test_active_task_blocks_review_and_publish(self):
        detail = self.approve()
        with patch.object(self.runner, '_launch'):
            self.runner.start(self.pid, self.episode, 'v001', 'review', '')
        final = detail['videos'][0]
        with self.assertRaises(FileExistsError):
            self.runner.review_final(self.pid, self.episode, final['id'], detail['workflows'][0]['workflowSha256'], final['sha256'])
        with self.assertRaises(FileExistsError):
            self.publish()

    def test_attempted_publication_keeps_original_context(self):
        self.approve()
        with patch.object(self.runner, '_launch'):
            old = self.runner.start(self.pid, self.episode, 'v001', 'publish', 'original instruction')
        old.update(status='failed', sessionId='original-session', phase='publication',
                   publishQueue={'attempted': True, 'state': 'cancelled'})
        self.runner._save(old)
        with patch.object(self.runner, '_launch') as launch, self.assertRaises(FileExistsError):
            self.publish()
        launch.assert_not_called()
        self.assertEqual(self.runner.get(old['id'])['instruction'], 'original instruction')

    def test_review_snapshot_cannot_follow_a_different_version(self):
        with self.assertRaises(ValueError):
            final_review.validate({'version': 'v002', 'reviewedFinal': {'version': 'v001'}})

    def test_stale_review_stops_before_model_call_and_queue(self):
        self.approve()
        with patch.object(self.runner, '_launch'):
            task = self.publish()
        self.final.write_bytes(b're-exported video')
        with patch('backend.app.drama.runner.CodexClient') as client, self.assertRaises(ValueError):
            self.runner._run_turn(task, False, '')
        client.assert_not_called()
        with self.assertRaises(ValueError):
            self.runner._enqueue_publication(task)

    def test_api_review_conflict_and_explicit_publish(self):
        atomic_json(self.state_path, {**self.state, 'status': 'needs_revision',
                                    'qualityHold': {'active': True, 'reason': '画面问题，待人工裁决'}})
        app = create_app(data_dir=self.base / 'api-data', configure_app=register)
        self.addCleanup(app.state.engine.close)
        client = TestClient(app, base_url='http://127.0.0.1')
        client.put('/api/drama/workspace', json={'path': str(self.base / 'workspace')})
        base = f'/api/drama/projects/{self.pid}/episodes/{self.episode}'
        detail = client.get(base).json()
        item = detail['videos'][0]
        path = base + f"/finals/{item['id']}"
        self.assertEqual(client.post(path + '/publish', json={'sha256': item['sha256']}).status_code, 409)
        self.assertEqual(client.post(path + '/review', json={'sha256': item['sha256'], 'workflowSha256': '0' * 64}).status_code, 409)
        result = client.post(path + '/review', json={'sha256': item['sha256'], 'workflowSha256': detail['workflows'][0]['workflowSha256']})
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json()['workflows'][0]['reviewState'], 'approved')
        app.state.drama_runner.save_settings({'codexExe': sys.executable, 'skillPath': str(self.skill)})
        with patch.object(app.state.drama_runner, '_launch'):
            result = client.post(path + '/publish', json={'sha256': item['sha256']})
        self.assertEqual(result.status_code, 201, result.text)


class ImportedFinalCase(unittest.TestCase):
    """Externally imported finals with no workflow record can be registered, reviewed, and published."""
    def setUp(self):
        temporary_root = Path(__file__).resolve().parents[2] / 'tmp'
        temporary_root.mkdir(exist_ok=True)
        temporary = tempfile.TemporaryDirectory(prefix='imported-final-test-', dir=temporary_root)
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.root = self.base / 'workspace/01_剧集项目/导入片夹具'
        self.episode = 'S01E02'
        self.ep = self.root / '02_分集制作' / self.episode
        self.ep.mkdir(parents=True)
        (self.root / '02_分集制作' / self.episode / '06_后期工程').mkdir(parents=True, exist_ok=True)
        delivery = self.root / '03_交付成片' / self.episode
        delivery.mkdir(parents=True)
        self.final = delivery / 'S01E02_成片_v002.mp4'
        self.final.write_bytes(b'imported final with a version in the name')
        self.colliding = delivery / 'S01E02_成片_v002_重导.mp4'
        self.colliding.write_bytes(b'another import claiming the same version')
        self.unnamed = delivery / '外部导出成片.mp4'
        self.unnamed.write_bytes(b'imported final without a version in the name')
        self.library = Library(self.base / 'data')
        self.pid = self.library.set_workspace(str(self.base / 'workspace'))['projects'][0]['id']
        self.runner = WorkflowRunner(self.library)
        self.skill = self.base / 'SKILL.md'
        self.skill.write_text('offline fixture only', encoding='utf-8')
        self.runner.save_settings({'codexExe': sys.executable, 'skillPath': str(self.skill)})

    def item(self, path: Path):
        detail = self.library.episode(self.pid, self.episode)
        return next(item for item in detail['videos'] if item['kind'] == 'final' and item['path'] == path.relative_to(self.root).as_posix())

    def test_imported_final_is_registered_reviewed_and_publishable(self):
        with patch.object(self.runner, '_launch') as launch:
            detail = self.runner.review_final(self.pid, self.episode, self.item(self.final)['id'], '', '')
        launch.assert_not_called()
        state_path = self.ep / '06_后期工程/工作流/S01E02_工作流_v002.json'
        state = read_json(state_path)
        self.assertEqual(state['project'], self.root.name)
        self.assertEqual(state['episode'], self.episode)
        self.assertEqual(state['version'], 'v002')
        self.assertEqual(state['status'], 'ready_for_review')
        self.assertEqual(state['source']['type'], 'external_import')
        self.assertEqual(state['finalVideo']['sha256'], digest(self.final))
        self.assertEqual(state['humanReview']['sha256'], digest(self.final))
        self.assertEqual(state['humanReview']['source'], 'manager_user')
        workflow = detail['workflows'][0]
        self.assertEqual(workflow['version'], 'v002')
        self.assertEqual(workflow['reviewState'], 'approved')
        self.assertEqual(workflow['finalFileId'], self.item(self.final)['id'])
        self.assertEqual(self.library.project_detail(self.pid)['episodes'][0]['status'], 'reviewed')
        with self.assertRaisesRegex(publication.AccountRequired, '发布账号'):
            self.runner.publish_reviewed_final(self.pid, self.episode, workflow['finalFileId'], digest(self.final))
        with patch.object(self.runner, '_launch') as launch:
            task = self.runner.publish_reviewed_final(self.pid, self.episode, workflow['finalFileId'],
                                                      digest(self.final), account='导入直发账号')
        launch.assert_called_once()
        self.assertEqual(task['target'], 'publish')
        self.assertEqual(task['version'], 'v002')
        self.assertEqual(task['reviewedFinal']['sha256'], digest(self.final))
        self.assertEqual(read_json(state_path)['publishing']['account'], '导入直发账号')
        prompt = self.runner._prompt(task, False, '')
        self.assertIn('禁止重新剪辑、转写、生视频', prompt)

    def test_unnamed_imported_final_gets_the_next_free_version(self):
        detail = self.runner.review_final(self.pid, self.episode, self.item(self.unnamed)['id'], '', '')
        state = read_json(self.ep / '06_后期工程/工作流/S01E02_工作流_v001.json')
        self.assertEqual(state['version'], 'v001')
        self.assertEqual(state['finalVideo']['path'], self.unnamed.relative_to(self.root).as_posix())
        self.assertEqual(detail['videos'][0]['version'], 'v001')
        self.assertEqual(detail['workflows'][0]['finalFileId'], self.item(self.unnamed)['id'])

    def test_version_collision_and_registered_finals_cannot_be_reimported(self):
        self.runner.review_final(self.pid, self.episode, self.item(self.final)['id'], '', '')
        with self.assertRaisesRegex(ValueError, '已有工作流记录'):
            self.runner.review_final(self.pid, self.episode, self.item(self.colliding)['id'], '', '')
        with self.assertRaisesRegex(ValueError, '已登记工作流'):
            self.runner.review_final(self.pid, self.episode, self.item(self.final)['id'], '', '')

    def test_active_task_blocks_imported_review_and_missing_finals_are_rejected(self):
        with patch.object(self.runner, '_launch'):
            self.runner.start(self.pid, self.episode, 'v001', 'review', '')
        with self.assertRaises(FileExistsError):
            self.runner.review_final(self.pid, self.episode, self.item(self.unnamed)['id'], '', '')
        self.assertFalse((self.ep / '06_后期工程/工作流/S01E02_工作流_v001.json').exists())





if __name__ == '__main__':
    unittest.main()
