"""Desktop handoff is a checked, read-only opening of the original chat."""
from __future__ import annotations

import copy
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from backend.app.drama import final_review
from backend.app.drama.library import Library, atomic_json, digest, read_json
from backend.app.drama.publication_handoff import browser_host_unavailable
from backend.app.drama.runner import WorkflowRunner


class PublicationHandoffCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        base = Path(folder.name)
        self.root = base / 'workspace/01_剧集项目/桌面接管测试'
        episode = self.root / '02_分集制作/S01E21'
        episode.mkdir(parents=True)
        library = Library(base / 'data')
        pid = library.set_workspace(str(base / 'workspace'))['projects'][0]['id']
        self.runner = WorkflowRunner(library)
        self.task = {'id': 'a' * 32, 'projectId': pid, 'projectName': self.root.name, 'projectRoot': str(self.root),
                     'episode': 'S01E21', 'version': 'v016', 'target': 'publish', 'phase': 'publication',
                     'status': 'blocked', 'stage': 'browser_connection', 'instruction': '',
                     'sessionId': '01a19faa-75cc-7801-92e9-a9fbe42f3550',
                     'createdAt': '2026-11-03T12:28:19+08:00', 'updatedAt': '2026-11-03T12:51:15+08:00',
                     'message': 'The browser access host is unavailable', 'coverSource': 'douyin_recommended',
                     'settings': {'agentId': 'codex', 'skillPath': str(base / 'SKILL.md')},
                     'publishQueue': {'account': 'fixture-creator', 'state': 'held', 'attempted': True}}
        self.final = self.root / '03_交付成片/S01E21/待核验/S01E21_成片_v016.mp4'
        self.final.parent.mkdir(parents=True)
        self.final.write_bytes(b'fixture video is not uploaded')
        self.state = {'project': self.root.name, 'episode': 'S01E21', 'version': 'v016',
                      'status': 'ready_for_review', 'publishing': {'account': 'fixture-creator'},
                      'finalVideo': {'path': self.final.relative_to(self.root).as_posix(), 'sha256': digest(self.final)}}
        self.workflow = final_review.workflow_path(self.task)
        atomic_json(self.workflow, self.state)
        self.runner._save(self.task)

    def test_handoff_preserves_original_chat_queue_and_all_workflow_bytes(self):
        path = self.runner.directory / self.task['id'] / 'task.json'
        before = (path.read_bytes(), self.workflow.read_bytes())
        value = self.runner.publication_handoff(self.task['id'])
        self.assertEqual(value['url'], 'codex://threads/' + self.task['sessionId'])
        self.assertEqual(value['threadId'], self.task['sessionId'])
        for expected in ['S01E21', 'v016', 'fixture-creator', '第一张推荐图', '已有提交迹象只核对原结果']:
            self.assertIn(expected, value['prompt'])
        self.assertEqual(before, (path.read_bytes(), self.workflow.read_bytes()))
        self.assertEqual(self.runner.get(self.task['id'])['publishQueue']['state'], 'held')

    def test_open_uses_only_the_checked_original_chat_and_never_starts_execution(self):
        with patch('backend.app.drama.publication_handoff.open_chat') as open_chat, \
                patch.object(self.runner, '_launch') as launch:
            value = self.runner.open_publication_handoff(self.task['id'], self.task['updatedAt'], self.task['sessionId'])
        open_chat.assert_called_once_with('codex://threads/' + self.task['sessionId'])
        launch.assert_not_called()
        self.assertTrue(value['opened'])
        self.assertEqual(read_json(self.workflow), self.state)
        self.assertEqual(self.runner.get(self.task['id'])['status'], 'blocked')

    def test_stale_task_or_session_cannot_open_a_chat(self):
        with patch('backend.app.drama.publication_handoff.open_chat') as open_chat:
            for updated, sid in [('old', self.task['sessionId']), (self.task['updatedAt'], 'other-session')]:
                with self.assertRaises(FileExistsError):
                    self.runner.open_publication_handoff(self.task['id'], updated, sid)
            open_chat.assert_not_called()

    def test_login_or_permission_failures_and_other_agents_do_not_offer_host_handoff(self):
        for change in [{'stage': 'login_required'}, {'message': 'Chrome 需要登录'}, {'status': 'running'},
                       {'target': 'review'}, {'settings': {'agentId': 'qoder'}},
                       {'publishQueue': {'state': 'done'}}, {'manualPublication': {'source': 'manager_user'}}]:
            with self.subTest(change=change):
                self.assertFalse(browser_host_unavailable({**self.task, **change}))

    def test_busy_connections_invalid_ids_changed_video_and_account_conflicts_are_blocked(self):
        self.runner.workers.add(self.task['id'])
        with self.assertRaises(FileExistsError):
            self.runner.publication_handoff(self.task['id'])
        self.runner.workers.clear()
        self.runner._save({**self.task, 'sessionId': '../other?prompt=upload'})
        with self.assertRaises(ValueError):
            self.runner.publication_handoff(self.task['id'])
        self.runner._save(self.task)
        self.final.write_bytes(b'changed video')
        with self.assertRaises(ValueError):
            self.runner.publication_handoff(self.task['id'])
        self.final.write_bytes(b'fixture video is not uploaded')
        atomic_json(self.workflow, {**self.state, 'publishing': {'account': 'different-creator'}})
        with self.assertRaises(ValueError):
            self.runner.publication_handoff(self.task['id'])

    def test_other_browser_holders_prevent_handoff_and_real_receipt_completes_original_task(self):
        other = copy.deepcopy(self.task)
        other.update(id='b' * 32, episode='S01E22')
        self.runner._save(other)
        with self.assertRaises(FileExistsError):
            self.runner.publication_handoff(self.task['id'])
        other['publishQueue']['state'] = 'done'
        self.runner._save(other)
        atomic_json(self.workflow, {**self.state, 'status': 'published', 'publication': {
            'status': 'published', 'verification': {'platform': 'douyin', 'source': 'creator_ui',
                                                  'url': 'https://fixture.invalid/video/21',
                                                  'observedAt': self.task['updatedAt']}}})
        with self.assertRaises(ValueError):
            self.runner.publication_handoff(self.task['id'])
        self.runner.refresh_tasks()
        saved = self.runner.get(self.task['id'])
        self.assertEqual(saved['status'], 'completed')
        self.assertEqual(saved['sessionId'], self.task['sessionId'])
        self.assertEqual(saved['publishQueue']['state'], 'done')


if __name__ == '__main__':
    unittest.main()
