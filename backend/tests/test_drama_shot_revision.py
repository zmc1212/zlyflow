"""Single-shot revision scope, durable context, and real App Server transport."""
from __future__ import annotations

import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from fastapi.testclient import TestClient

from backend.app.drama.api import register
from backend.app.drama.codex_client import CodexClient
from backend.app.drama.library import Library, atomic_json, digest
from backend.app.drama.runner import WorkflowRunner
from backend.app.standalone.api import create_app


class ShotRevisionTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.project = self.base / 'workspace/01_剧集项目/返修测试'
        self.ep = self.project / '02_分集制作/S01E01'
        self.video = self.ep / '04_生成素材/视频/v002/S01E01_U01_视频_v002_take02.mp4'
        self.video.parent.mkdir(parents=True)
        self.video.write_bytes(b'source-shot')
        self.script = self.ep / '01_剧本/S01E01_剧本_v010.md'
        self.script.parent.mkdir(parents=True)
        self.script.write_text('# 返修测试\n完整剧本', encoding='utf-8')
        self.prompt = self.ep / '03_生成方案/S01E01_提示词_v002.md'
        self.prompt.parent.mkdir(parents=True)
        self.prompt.write_text('# U01\n原对白和角色参考\n# U02\n另一镜头', encoding='utf-8')
        self.record = self.ep / '03_生成方案/生成记录/S01E01_原片交付记录_v002.json'
        atomic_json(self.record, {'promptFile': self.prompt.relative_to(self.project).as_posix(), 'outputs': [
            {'path': self.video.relative_to(self.project).as_posix(), 'unit': 'U01', 'assetId': 'real-asset-001', 'take': 2},
        ]})
        self.library = Library(self.base / 'data')
        self.pid = self.library.set_workspace(str(self.base / 'workspace'))['projects'][0]['id']
        self.runner = WorkflowRunner(self.library)
        self.skill = self.base / 'skills/local-drama-workflow/SKILL.md'
        self.shot_skill = self.base / 'skills/workrally-shotlist-video/SKILL.md'
        for file in [self.skill, self.shot_skill]:
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text('Test skill fixture', encoding='utf-8')
        self.runner.save_settings({'codexExe': sys.executable, 'skillPath': str(self.skill)})
        self.file_id = self.library.episode(self.pid, 'S01E01')['videos'][0]['id']

    def create_revision(self, instruction='表情更克制，保留原对白'):
        with patch.object(self.runner, '_run'):
            return self.runner.revise_shot(self.pid, 'S01E01', self.file_id, instruction)

    def test_snapshots_exact_source_and_preserves_production_files(self):
        original = {file: file.read_bytes() for file in self.project.rglob('*') if file.is_file()}
        task = self.create_revision('  表情更克制，保留原对白  ')
        self.assertEqual(task['target'], 'shot_revision')
        self.assertEqual(task['version'], 'v011')
        self.assertEqual(task['instruction'], '表情更克制，保留原对白')
        self.assertEqual(task['shot']['unit'], 'U01')
        self.assertEqual(task['shot']['version'], 'v002')
        self.assertEqual(task['shot']['take'], 2)
        self.assertEqual(task['shot']['assetId'], 'real-asset-001')
        self.assertEqual(task['shot']['sha256'], digest(self.video))
        self.assertEqual(task['shot']['promptFile'], self.prompt.relative_to(self.project).as_posix())
        self.assertEqual(task['skillName'], 'workrally-shotlist-video')
        self.assertEqual(Path(task['settings']['skillPath']), self.shot_skill)
        self.assertEqual(self.runner.get(task['id'])['shot'], task['shot'])
        self.assertEqual(original, {file: file.read_bytes() for file in self.project.rglob('*') if file.is_file()})
        prompt = self.runner._prompt(task, False, '')
        self.assertIn('唯一目标镜号：U01', prompt)
        self.assertIn('S01E01_U01_视频_v011_takeNN.mp4', prompt)
        self.assertIn('S01E01_U01_原片交付记录_v011.json', prompt)
        self.assertIn('story_ids 只能包含本镜返修场次', prompt)
        self.assertIn('不运行整集制作、剪辑、转写、封面、发布或清理流程', prompt)
        self.assertNotIn('ready_for_review', prompt)

    def test_serializes_with_other_tasks_and_reserves_versions_after_restart(self):
        task = self.create_revision()
        with self.assertRaises(FileExistsError):
            self.create_revision()
        with self.assertRaises(FileExistsError):
            self.runner.start(self.pid, 'S01E01', 'v001', 'publish', '')
        self.runner = WorkflowRunner(self.library)
        self.assertEqual(self.runner.get(task['id'])['status'], 'interrupted')
        next_task = self.create_revision()
        self.assertEqual(next_task['version'], 'v012')
        self.assertNotEqual(task['id'], next_task['id'])

    def test_rejects_empty_unknown_or_cross_episode_sources(self):
        for instruction in [' ', '\n\t', '改' * 12001]:
            with self.assertRaises(ValueError):
                self.create_revision(instruction)
        with self.assertRaises(ValueError):
            self.runner.revise_shot(self.pid, 'S01E01', 'unknown-file', '改表情')
        other = self.project / '02_分集制作/S01E02/04_生成素材/视频/v001/S01E02_U03_视频_v001.mp4'
        other.parent.mkdir(parents=True)
        other.write_bytes(b'other-episode')
        # Even a tampered delivery record cannot promote another episode's video.
        atomic_json(self.record, {'outputs': [{'path': other.relative_to(self.project).as_posix(), 'unit': 'U03'}]})
        foreign = next(file for file in self.library.episode(self.pid, 'S01E01')['videos'] if file['unit'] == 'U03')
        with self.assertRaises(ValueError):
            self.runner.revise_shot(self.pid, 'S01E01', foreign['id'], '改表情')
        self.assertEqual(self.runner.list_tasks(), [])

    def test_missing_source_requires_asset_identity_and_keeps_recovery_context(self):
        self.video.unlink()
        task = self.create_revision()
        self.assertEqual(task['shot']['availability'], 'missing')
        self.assertEqual(task['shot']['assetId'], 'real-asset-001')
        self.assertIn('真实资产 ID', self.runner._prompt(task, False, ''))
        task['status'] = 'completed'
        self.runner._save(task)
        atomic_json(self.record, {'outputs': [{'path': self.video.relative_to(self.project).as_posix(), 'unit': 'U01'}]})
        with self.assertRaises(ValueError):
            self.create_revision()

    def test_unmarked_source_is_rejected(self):
        atomic_json(self.record, {'outputs': [{'path': self.video.relative_to(self.project).as_posix(), 'unit': '未标镜头'}]})
        with self.assertRaises(ValueError):
            self.create_revision()

    def test_new_delivery_is_visible_without_changing_existing_selection(self):
        selection = self.library.save_selection(self.pid, 'S01E01', 0, [{'fileId': self.file_id, 'note': '原采用版'}])
        task = self.create_revision()
        output = self.ep / f"04_生成素材/视频/{task['version']}/S01E01_U01_视频_{task['version']}_take01.mp4"
        output.parent.mkdir(parents=True)
        output.write_bytes(b'revised-shot')
        prompt = self.ep / f"03_生成方案/S01E01_U01_视频提示词_{task['version']}.md"
        prompt.write_text('## U01\n更克制的表情，原对白完整', encoding='utf-8')
        atomic_json(self.ep / f"03_生成方案/生成记录/S01E01_U01_原片交付记录_{task['version']}.json", {
            'promptFile': prompt.relative_to(self.project).as_posix(), 'source': task['shot'],
            'instruction': task['instruction'], 'outputs': [{'unit': 'U01', 'version': task['version'], 'take': 1,
            'path': output.relative_to(self.project).as_posix(), 'assetId': 'revised-asset', 'sha256': digest(output)}]})
        detail = self.library.episode(self.pid, 'S01E01')
        self.assertEqual(len(detail['videos']), 2)
        result = next(file for file in detail['videos'] if file['version'] == task['version'])
        self.assertEqual(result['promptFile'], prompt.relative_to(self.project).as_posix())
        self.assertEqual(result['unit'], 'U01')
        self.assertNotEqual(result['id'], self.file_id)
        self.assertEqual(detail['selection'], selection)
        self.assertEqual(self.video.read_bytes(), b'source-shot')

    def test_shot_skill_readiness_is_independent_of_full_workflow(self):
        self.skill.unlink()
        self.assertFalse(self.runner.settings()['ready'])
        self.assertTrue(self.runner.settings()['shotReady'])
        self.assertEqual(self.create_revision()['skillName'], 'workrally-shotlist-video')

    def test_api_creates_scoped_task_rejects_empty_and_reports_conflict(self):
        app = create_app(data_dir=self.base / 'engine', configure_app=register)
        self.addCleanup(app.state.engine.close)
        client = TestClient(app, base_url='http://127.0.0.1')
        library, runner = app.state.drama_library, app.state.drama_runner
        library.set_workspace(str(self.base / 'workspace'))
        runner.save_settings({'codexExe': sys.executable, 'skillPath': str(self.skill)})
        path = f'/api/drama/projects/{self.pid}/episodes/S01E01/shots/{self.file_id}/revise'
        self.assertEqual(client.post(path, json={'instruction': ''}).status_code, 422)
        self.assertEqual(client.post(path, json={'instruction': '   '}).status_code, 400)
        self.assertEqual(client.post(path, json={'instruction': '改' * 12001}).status_code, 422)
        self.assertEqual(client.post(path, json={'instruction': '改表情'}, headers={'Origin': 'https://foreign.example'}).status_code, 403)
        with patch.object(runner, '_run'):
            response = client.post(path, json={'instruction': '保留对白，改成近景', 'version': 'v001', 'unit': 'U02'})
            self.assertEqual(response.status_code, 201)
            task = response.json()
            self.assertEqual(task['shot']['unit'], 'U01')
            self.assertEqual(task['version'], 'v011')
            self.assertEqual(client.get('/api/drama/ai/tasks').json()[0]['id'], task['id'])
            self.assertEqual(client.post(path, json={'instruction': '再修改'}).status_code, 409)
        # The full-episode endpoint cannot bypass validated source selection.
        self.assertEqual(client.post('/api/drama/ai/tasks', json={'projectId': self.pid, 'episode': 'S01E01',
                         'version': 'v001', 'target': 'shot_revision', 'instruction': '改'}).status_code, 400)

    def test_app_server_receives_shot_skill_and_resume_keeps_same_scope(self):
        calls = []
        fixture = Path(__file__).parent / 'fixtures/codex_app_server.py'

        def fixture_client(argv, cwd, stderr, on_event, on_request):
            client = CodexClient([sys.executable, str(fixture)], cwd, stderr, on_event, on_request)
            request = client.request

            def record(method, params, **kwargs):
                calls.append((method, params))
                return request(method, params, **kwargs)

            client.request = record
            return client

        def finish(task):
            for _ in range(250):
                pending = self.runner.pending_requests(task['id'])
                if pending:
                    self.runner.reply_request(task['id'], pending[0]['id'], 'answer', {'permission': '允许本次测试'})
                    break
                time.sleep(.02)
            else:
                self.fail('Local App Server fixture never requested input')
            for _ in range(250):
                if not self.runner.has_active_work() and self.runner.get(task['id'])['status'] == 'needs_user':
                    return
                time.sleep(.02)
            self.fail('Local App Server fixture did not finish')

        with patch('backend.app.drama.runner.CodexClient', side_effect=fixture_client):
            task = self.runner.revise_shot(self.pid, 'S01E01', self.file_id, '只改表情，保留原对白')
            finish(task)
            resumed = self.runner.resume(task['id'], '表情再自然一点')
            finish(resumed)
        turns = [params for method, params in calls if method == 'turn/start']
        self.assertEqual(len(turns), 2)
        for turn in turns:
            self.assertEqual(turn['input'][1], {'type': 'skill', 'name': 'workrally-shotlist-video', 'path': str(self.shot_skill)})
            self.assertIn('唯一目标镜号：U01', turn['input'][0]['text'])
            self.assertIn('只改表情，保留原对白', turn['input'][0]['text'])
        self.assertIn('表情再自然一点', turns[1]['input'][0]['text'])
        self.assertIn('已有任务只查询/补下载', turns[1]['input'][0]['text'])
        self.assertEqual(self.runner.get(task['id'])['shot'], task['shot'])
        self.assertEqual(self.runner.get(task['id'])['sessionId'], 'fixture-session')
        self.assertEqual([params['threadId'] for method, params in calls if method == 'thread/resume'], ['fixture-session'])


if __name__ == '__main__':
    unittest.main()
