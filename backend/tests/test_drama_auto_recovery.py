"""Automatic cover recovery and publication, with local stdio fixtures only."""
from __future__ import annotations

import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from backend.app.drama.codex_client import CodexClient
from backend.app.drama.library import Library, atomic_json, digest
from backend.app.drama.publication import missing_covers
from backend.app.drama.runner import WorkflowRunner


class AutomaticRecoveryCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        self.project = self.base / 'workspace/01_剧集项目/自动发布测试'
        (self.project / '02_分集制作/S01E01').mkdir(parents=True)
        self.library = Library(self.base / 'data')
        self.pid = self.library.set_workspace(str(self.base / 'workspace'))['projects'][0]['id']
        skill = self.base / 'skills/local-drama-workflow/SKILL.md'
        skill.parent.mkdir(parents=True)
        skill.write_text('Local test fixture only.', encoding='utf-8')
        self.runner = WorkflowRunner(self.library)
        self.runner.save_settings({'codexExe': sys.executable, 'skillPath': str(skill)})
        self.calls, self.questions, self.landscapes = [], [], []
        self.cover_dir = self.project / '02_分集制作/S01E01/04_生成素材/图片/封面/v001'

    def fixture(self, *flags):
        script = Path(__file__).parent / 'fixtures/codex_app_server.py'

        def client(argv, cwd, stderr, on_event, on_request):
            def request_user(request):
                self.questions.append(request)
                on_request(request)

            instance = CodexClient([sys.executable, str(script), '--publish-stages', '--cover-recovery', *flags],
                                   cwd, stderr, on_event, request_user)
            original_request, original_close = instance.request, instance.close

            def request(method, params, **kwargs):
                self.calls.append((method, params))
                return original_request(method, params, **kwargs)

            def close():
                try:
                    original_close()
                finally:
                    path = self.cover_dir / 'S01E01_抖音封面_横版_4x3_v001.png'
                    if path.is_file():
                        self.landscapes.append((digest(path), path.stat().st_mtime_ns))

            instance.request, instance.close = request, close
            return instance

        return patch('backend.app.drama.runner.CodexClient', side_effect=client)

    def wait_for_end(self, task_id):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if not self.runner.has_active_work():
                return self.runner.get(task_id)
            time.sleep(.02)
        self.fail('Automatic fixture did not finish: ' + repr(self.runner.get(task_id)))

    def test_one_submission_recovers_portrait_and_publishes_in_the_same_session(self):
        with self.fixture():
            task = self.runner.start(self.pid, 'S01E01', 'v001', 'publish', '')
            saved = self.wait_for_end(task['id'])
        self.assertEqual(saved['status'], 'completed', saved['message'])
        self.assertEqual(saved['publishQueue']['state'], 'done')
        recovery = saved['automation']['coverRecovery']
        self.assertEqual(recovery['attempts'], 1)
        self.assertEqual(recovery['orientations'], ['portrait'])
        self.assertEqual(recovery['state'], 'completed')
        self.assertEqual(self.questions, [])
        methods = [method for method, _ in self.calls]
        self.assertEqual(methods.count('thread/start'), 1)
        self.assertEqual(methods.count('thread/resume'), 2)
        turns = [params for method, params in self.calls if method == 'turn/start']
        self.assertEqual(len(turns), 3)
        self.assertEqual(len({turn['threadId'] for turn in turns}), 1)
        self.assertIn('管理器自动补齐封面：', turns[1]['input'][0]['text'])
        self.assertIn('获准补齐的方向：竖版3:4', turns[1]['input'][0]['text'])
        self.assertIn('取得发布队列执行资格', turns[2]['input'][0]['text'])
        self.assertEqual(len(set(self.landscapes)), 1, 'Validated landscape must retain its bytes and mtime')
        self.assertEqual(len(self.landscapes), 4)  # Three execution connections and the cleanup connection.
        self.assertEqual(saved['sessionCleanup']['state'], 'completed')
        self.assertTrue((self.cover_dir / 'S01E01_抖音封面_竖版_3x4_v001.png').is_file())

    def test_legacy_needs_user_cover_result_is_automatically_recovered(self):
        with self.fixture('--legacy-recovery'):
            task = self.runner.start(self.pid, 'S01E01', 'v001', 'publish', '')
            saved = self.wait_for_end(task['id'])
        self.assertEqual(saved['publishQueue']['state'], 'done')
        self.assertEqual(saved['automation']['coverRecovery']['attempts'], 1)
        self.assertEqual(self.questions, [])

    def test_structured_retryable_does_not_depend_on_a_free_text_stage(self):
        with self.fixture('--cover-named-stage'):
            task = self.runner.start(self.pid, 'S01E01', 'v001', 'publish', '')
            saved = self.wait_for_end(task['id'])
        self.assertEqual(saved['publishQueue']['state'], 'done')
        self.assertEqual(saved['automation']['coverRecovery']['orientations'], ['portrait'])
        self.assertEqual(self.questions, [])

    def test_late_images_are_registered_without_regenerating_either_orientation(self):
        self.cover_dir.mkdir(parents=True)
        paths = [self.cover_dir / 'S01E01_抖音封面_横版_4x3_v001.png',
                 self.cover_dir / 'S01E01_抖音封面_竖版_3x4_v001.png']
        for path, size in zip(paths, [(40, 30), (30, 40)]):
            Image.new('RGB', size, 'red').save(path)
        before = [(digest(path), path.stat().st_mtime_ns) for path in paths]
        with self.fixture():
            task = self.runner.start(self.pid, 'S01E01', 'v001', 'publish', '')
            saved = self.wait_for_end(task['id'])
        self.assertEqual(saved['publishQueue']['state'], 'done')
        self.assertEqual(saved['automation']['coverRecovery']['orientations'], [])
        self.assertEqual([(digest(path), path.stat().st_mtime_ns) for path in paths], before)

    def test_empty_resume_of_legacy_paused_task_requires_no_magic_instruction(self):
        with patch.object(self.runner, '_launch'):
            task = self.runner.start(self.pid, 'S01E01', 'v001', 'publish', '')
        task.update(status='needs_user', stage='cover_recovery', sessionId='legacy-existing-session',
                    message='竖版原调用没有交付，请允许重试一次')
        self.runner._save(task)
        atomic_json(self.runner.directory / task['id'] / 'result.json', {
            'status': 'needs_user', 'stage': 'cover_recovery', 'summary': task['message']})
        state = {'project': self.project.name, 'episode': 'S01E01', 'version': 'v001',
                 'status': 'edited', 'finalVideo': {'sha256': 'fixture'}, 'covers': None}
        atomic_json(self.project / '02_分集制作/S01E01/06_后期工程/工作流/S01E01_工作流_v001.json', state)
        self.cover_dir.mkdir(parents=True)
        Image.new('RGB', (40, 30), 'blue').save(self.cover_dir / 'S01E01_抖音封面_横版_4x3_v001.png')
        with self.fixture():
            self.runner.resume(task['id'], '')
            saved = self.wait_for_end(task['id'])
        self.assertEqual(saved['publishQueue']['state'], 'done')
        self.assertEqual(saved['sessionId'], 'legacy-existing-session')
        self.assertEqual(saved['automation']['coverRecovery']['lastError'], task['message'])
        self.assertEqual([method for method, _ in self.calls].count('thread/start'), 0)
        self.assertEqual(self.questions, [])

    def test_recovery_limit_survives_resume_without_repeated_generation(self):
        with self.fixture('--cover-recovery-fails'):
            task = self.runner.start(self.pid, 'S01E01', 'v001', 'publish', '')
            saved = self.wait_for_end(task['id'])
            self.assertEqual(saved['status'], 'blocked')
            recovery = saved['automation']['coverRecovery']
            self.assertEqual(recovery['attempts'], 1)
            self.assertEqual(recovery['state'], 'exhausted')
            self.assertIn('模拟失败', recovery['lastError'])
            self.assertNotIn('publishQueue', saved)
            self.runner = WorkflowRunner(self.library)
            self.runner.resume(task['id'], '')
            resumed = self.wait_for_end(task['id'])
        self.assertEqual(resumed['automation']['coverRecovery']['attempts'], 1)
        prompts = [params['input'][0]['text'] for method, params in self.calls if method == 'turn/start']
        self.assertEqual(sum('管理器自动补齐封面：' in text for text in prompts), 1)
        self.assertFalse(any('取得发布队列执行资格' in text for text in prompts))
        self.assertEqual(self.questions, [])

    def test_cover_inspection_rejects_wrong_ratio_scope_hold_and_pending_publication(self):
        self.cover_dir.mkdir(parents=True)
        task = {'projectRoot': str(self.project), 'episode': 'S01E01', 'version': 'v001'}
        state = {'finalVideo': {'path': 'existing.mp4'}, 'covers': None}
        landscape = self.cover_dir / 'S01E01_抖音封面_横版_4x3_v001.png'
        portrait = self.cover_dir / 'S01E01_抖音封面_竖版_3x4_v001.png'
        Image.new('RGB', (40, 30)).save(landscape)
        Image.new('RGB', (40, 30)).save(portrait)
        self.assertEqual(missing_covers(task, state), ['portrait'])
        Image.new('RGB', (30, 40)).save(portrait)
        self.assertEqual(missing_covers(task, state), [])
        cases = [
            {'qualityHold': {'active': True}},
            {'publication': {'status': 'publishing'}},
            {'publishedRetention': {'status': 'completed'}},
            {'paths': {'coverDir': '02_分集制作/S01E02/封面'}},
            {'covers': {'portrait': {'path': '../outside.png'}}},
        ]
        for change in cases:
            with self.subTest(change=change), self.assertRaises(ValueError):
                missing_covers(task, {**state, **change})


if __name__ == '__main__':
    unittest.main()
