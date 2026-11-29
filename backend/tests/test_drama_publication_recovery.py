"""Restore unsubmitted forms without repeating a platform submission."""
from __future__ import annotations

import copy
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from backend.app.drama import publication_recovery
from backend.app.drama.final_review import workflow_path
from backend.app.drama.library import Library, atomic_json, digest, read_json
from backend.app.drama.runner import WorkflowRunner


class PublicationRecoveryCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        self.root = self.base / 'workspace/01_剧集项目/发布恢复测试'
        self.ep = self.root / '02_分集制作/S01E19'
        self.ep.mkdir(parents=True)
        self.library = Library(self.base / 'data')
        pid = self.library.set_workspace(str(self.base / 'workspace'))['projects'][0]['id']
        self.runner = WorkflowRunner(self.library)
        self.task = {'id': 'a' * 32, 'projectId': pid, 'projectName': self.root.name, 'projectRoot': str(self.root),
                     'episode': 'S01E19', 'version': 'v016', 'target': 'publish', 'phase': 'publication',
                     'status': 'needs_user', 'stage': 'awaiting_original_form', 'sessionId': 'original-session',
                     'message': '原表单丢失，尚未点击发布', 'instruction': '', 'createdAt': '2026-11-02T10:00:00+08:00',
                     'settings': {'agentId': 'codex', 'skillPath': str(self.base / 'SKILL.md')},
                     'publishQueue': {'state': 'held', 'account': '同一账号', 'order': 1, 'attempted': True}}
        self.runner._save(self.task)
        final = self.root / '03_交付成片/S01E19/待核验/S01E19_成片_v016.mp4'
        final.parent.mkdir(parents=True)
        final.write_bytes(b'unchanged reviewed final fixture')
        self.final = final
        video = {'path': final.relative_to(self.root).as_posix(), 'sha256': digest(final)}
        receipt = self.ep / '07_质检/抖音发布/S01E19_发布记录_v016.json'
        self.receipt = receipt
        self.state = {'project': self.root.name, 'episode': 'S01E19', 'version': 'v016', 'status': 'publishing',
                      'publishing': {'account': '同一账号'}, 'finalVideo': video,
                      'publication': {'status': 'publishing', 'method': 'existing_chrome_extension',
                                      'phase': 'awaiting_pre_publish_evidence', 'receipt': receipt.relative_to(self.root).as_posix()}}
        self.record = {'episode': 'S01E19', 'version': 'v016', 'account': '同一账号', 'status': 'publishing',
                       'method': 'existing_chrome_extension', 'phase': 'awaiting_pre_publish_evidence',
                       'startedAt': '2026-11-02T09:00:00+08:00', 'publishClicked': False,
                       'publishClickCount': 0, 'video': dict(video)}
        self.path = workflow_path(self.task)
        atomic_json(self.path, self.state)
        atomic_json(receipt, self.record)

    def test_matching_old_unclicked_receipt_allows_restoration_of_the_unchanged_final(self):
        before = self.receipt.read_bytes()
        proof = publication_recovery.snapshot(self.task)
        self.assertIsNotNone(proof)
        self.assertEqual(proof['videoSha256'], digest(self.final))
        self.assertEqual(proof['receiptSha256'], digest(self.receipt))
        self.assertEqual(proof['publishClickCount'], 0)
        prompt = self.runner._prompt(self.task, True, '')
        for expected in ['继续编辑', '草稿箱', '本轮允许使用同一已审成片重新上传一次',
                         '不重新运行 publish --execute', 'tab.screenshot({fullPage:false})', 'markHandoff()']:
            self.assertIn(expected, prompt)
        self.assertEqual(self.receipt.read_bytes(), before)
        self.assertEqual(read_json(self.path), self.state)

    def test_clicked_uncertain_verified_wrong_account_or_wrong_video_receipts_cannot_restore_upload(self):
        for change in [{'publishClicked': True}, {'publishClicked': None}, {'publishClickCount': 1},
                       {'publishClickCount': False}, {'publishClickCount': None}, {'phase': 'uncertain'},
                       {'status': 'submitted'}, {'episode': 'S01E18'}, {'version': 'v017'},
                       {'account': '其他账号'}, {'project': '其他剧目'}, {'submittedAt': self.task['createdAt']},
                       {'uncertain': True}, {'verification': {'source': 'creator_ui'}}, {'workId': '123'},
                       {'securityVerification': {'observed': True}},
                       {'video': {**self.record['video'], 'sha256': '0' * 64}}]:
            with self.subTest(change=change):
                atomic_json(self.receipt, {**self.record, **change})
                self.assertIsNone(publication_recovery.snapshot(self.task))
                self.assertNotIn('本轮允许使用同一已审成片重新上传一次', self.runner._prompt(self.task, True, ''))

    def test_publication_evidence_and_changed_or_missing_final_are_not_bypassed(self):
        for change in [{'status': 'submitted'}, {'publishClicked': True}, {'publishClickCount': 1},
                       {'verification': {'source': 'creator_ui'}}, {'phase': 'uncertain'},
                       {'receipt': '../outside.json'}]:
            with self.subTest(change=change):
                atomic_json(self.path, {**self.state, 'publication': {**self.state['publication'], **change}})
                self.assertIsNone(publication_recovery.snapshot(self.task))
        atomic_json(self.path, self.state)
        self.final.write_bytes(b'changed final')
        self.assertIsNone(publication_recovery.snapshot(self.task))
        self.final.unlink()
        self.assertIsNone(publication_recovery.snapshot(self.task))

    def test_active_quality_hold_requires_the_explicit_reviewed_final_of_this_task(self):
        atomic_json(self.path, {**self.state, 'qualityHold': {'active': True, 'reason': '原质检保留'}})
        self.assertIsNone(publication_recovery.snapshot(self.task))
        self.task['reviewedFinal'] = {**self.state['finalVideo'], 'version': 'v016'}
        self.assertIsNotNone(publication_recovery.snapshot(self.task))
        self.assertTrue(read_json(self.path)['qualityHold']['active'])

    def test_automatic_recovery_continues_original_session_without_releasing_browser_slot(self):
        calls = []
        original_receipt = self.receipt.read_bytes()
        def turn(task, resume, extra):
            self.assertTrue(resume)
            self.assertEqual(task['sessionId'], 'original-session')
            self.assertEqual(task['publishQueue']['state'], 'running')
            calls.append(task['publishQueue']['startedAt'])
            task['publishQueue']['attempted'] = True
            if len(calls) == 1:
                task.update(status='needs_user', stage='awaiting_original_form', message='原表单丢失，未提交')
            else:
                state = copy.deepcopy(self.state)
                state['publication'].update(status='published', verification={
                    'platform': 'douyin', 'source': 'creator_ui', 'url': 'https://fixture.invalid/video/19',
                    'observedAt': '2026-11-02T10:00:00+08:00'})
                state['status'] = 'published'
                atomic_json(self.path, state)
                task.update(status='completed', stage='published', message='模拟核验完成')
            self.runner._save(task)
        with patch.object(self.runner, '_run_turn', side_effect=turn), patch.object(self.runner, '_cleanup_publication_session'):
            self.runner._run(self.task, True, '')
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0], calls[1])
        saved = self.runner.get(self.task['id'])
        self.assertEqual(saved['automation']['publicationRecovery']['state'], 'completed')
        self.assertEqual(saved['publishQueue']['state'], 'done')
        self.assertEqual(self.receipt.read_bytes(), original_receipt)

    def test_repeated_failure_has_one_automatic_retry_and_retains_original_publication(self):
        calls = []
        workflow = self.path.read_bytes()
        def turn(task, resume, extra):
            calls.append(resume)
            task.update(status='needs_user', stage='awaiting_pre_publish_evidence', message='截图仍不可用')
            self.runner._save(task)
        with patch.object(self.runner, '_run_turn', side_effect=turn), patch.object(self.runner, '_cleanup_publication_session'):
            self.runner._run(self.task, True, '')
        self.assertEqual(calls, [True, True])
        saved = self.runner.get(self.task['id'])
        self.assertEqual(saved['automation']['publicationRecovery']['state'], 'exhausted')
        self.assertEqual(saved['publishQueue']['state'], 'held')
        self.assertEqual(saved['message'], '截图仍不可用')
        self.assertEqual(self.path.read_bytes(), workflow)

    def test_interrupted_login_permission_and_pending_requests_are_not_automatically_retried(self):
        for change in [{'status': 'interrupted'}, {'status': 'failed'}, {'status': 'waiting_for_input'},
                       {'stage': 'login_required'}, {'pendingRequestCount': 1},
                       {'permissionIssue': {'message': '浏览器权限拒绝'}}, {'target': 'review'}]:
            with self.subTest(change=change):
                task = copy.deepcopy({**self.task, **change})
                self.runner._save(task)
                self.assertFalse(self.runner._prepare_publication_recovery(task))
                self.assertNotIn('automation', task)

    def test_explicit_resume_instructions_are_not_automatically_retried(self):
        def turn(task, resume, extra):
            self.assertEqual(extra, '先只核对原表单')
            task.update(status='needs_user', stage='awaiting_original_form', message='按用户要求停止')
            self.runner._save(task)
        with patch.object(self.runner, '_run_turn', side_effect=turn) as run_turn, \
                patch.object(self.runner, '_cleanup_publication_session'):
            self.runner._run(self.task, True, '先只核对原表单')
        self.assertEqual(run_turn.call_count, 1)
        self.assertNotIn('automation', self.runner.get(self.task['id']))


if __name__ == '__main__':
    unittest.main()
