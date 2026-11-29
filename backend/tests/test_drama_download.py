"""Existing-video download scope, delivery evidence and real App Server resume."""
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
from backend.app.drama.library import Library, atomic_json, digest, read_json
from backend.app.drama.runner import WorkflowRunner
from backend.app.standalone.api import create_app


class DownloadTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.project = self.base / 'workspace/01_剧集项目/下载测试'
        self.ep = self.project / '02_分集制作/S01E01'
        self.ep.mkdir(parents=True)
        self.record = self.ep / '03_生成方案/生成记录/S01E01_原片交付记录_v001.json'
        self.video = self.ep / '04_生成素材/视频/v001/S01E01_U01_视频_v001_take01.mp4'
        self.local = self.ep / '04_生成素材/视频/v002/S01E01_U02_视频_v002_take01.mp4'
        self.local.parent.mkdir(parents=True)
        self.local.write_bytes(b'existing-video-fixture')
        atomic_json(self.record, {'outputs': [
            {'unit': 'U01', 'path': self.video.relative_to(self.project).as_posix(), 'assetId': 'existing-asset-01', 'take': 1},
            {'unit': 'U02', 'path': self.local.relative_to(self.project).as_posix(), 'assetId': 'existing-asset-02', 'take': 1},
        ]})
        self.library = Library(self.base / 'data')
        self.pid = self.library.set_workspace(str(self.base / 'workspace'))['projects'][0]['id']
        self.runner = WorkflowRunner(self.library)
        self.workflow_skill = self.base / 'skills/local-drama-workflow/SKILL.md'
        self.skill = self.base / 'skills/workrally-shotlist-video/SKILL.md'
        self.skill.parent.mkdir(parents=True)
        self.skill.write_text('Local protocol fixture only', encoding='utf-8')
        self.workflow_skill.parent.mkdir(parents=True)
        self.workflow_skill.write_text('Local protocol fixture only', encoding='utf-8')
        self.runner.save_settings({'codexExe': sys.executable, 'skillPath': str(self.workflow_skill)})
        self.workflow_skill.unlink()
        self.file_id = next(item['id'] for item in self.library.episode(self.pid, 'S01E01')['videos'] if item['unit'] == 'U01')

    def start(self, version='all', file_id=None):
        with patch.object(self.runner, '_launch'):
            return self.runner.download_videos(self.pid, 'S01E01', version, file_id)

    def test_episode_snapshots_all_versions_without_requiring_postproduction_skill(self):
        before = {file: file.read_bytes() for file in self.project.rglob('*') if file.is_file()}
        task = self.start()
        self.assertFalse(self.runner.settings()['ready'])
        self.assertTrue(self.runner.settings()['downloadSupported'])
        self.assertEqual(task['target'], 'download')
        self.assertEqual(task['version'], 'all')
        self.assertEqual(task['download']['scope'], 'episode')
        self.assertEqual({item['version'] for item in task['download']['items']}, {'v001', 'v002'})
        self.assertEqual(task['skillName'], 'workrally-shotlist-video')
        self.assertEqual(task['settings']['skillPath'], str(self.skill))
        self.assertEqual(before, {file: file.read_bytes() for file in self.project.rglob('*') if file.is_file()})
        prompt = self.runner._prompt(task, False, '')
        for text in ['仅为已有视频', '禁止为补下载调用 shotlist_generate_video', 'asset_details.download_url',
                     'ffprobe', 'SHA-256', '不运行整集制作', '全部已有原片版本', '不覆盖任何已有文件']:
            self.assertIn(text, prompt)
        self.assertNotIn('请使用 $local-drama-workflow', prompt)
        self.assertNotIn('ready_to_publish', read_json(self.runner.directory / task['id'] / 'result-schema.json')['properties']['status']['enum'])

    def test_single_file_and_version_filter_keep_original_identity(self):
        task = self.start('v001', self.file_id)
        self.assertEqual(task['version'], 'v001')
        self.assertEqual(task['download']['scope'], 'file')
        self.assertEqual(len(task['download']['items']), 1)
        self.assertEqual(task['download']['items'][0]['assetId'], 'existing-asset-01')
        self.assertEqual(task['download']['items'][0]['availability'], 'missing')
        self.assertEqual(task['download']['items'][0]['take'], 1)
        self.assertIn('唯一 assetId/镜号/版本/take', self.runner._prompt(task, False, ''))

    def test_source_validation_and_same_episode_exclusion(self):
        for version, file_id in [('v1', None), ('../v001', None), ('all', 'unknown'), ('v002', self.file_id)]:
            with self.assertRaises(ValueError):
                self.start(version, file_id)
        task = self.start('v001')
        with self.assertRaises(FileExistsError):
            self.start()
        # A different episode has its own download lock and can discover platform results.
        (self.project / '02_分集制作/S01E02').mkdir()
        with patch.object(self.runner, '_launch'):
            other = self.runner.download_videos(self.pid, 'S01E02')
        self.assertEqual(other['download']['items'], [])
        self.assertIn('没有本地 outputs', self.runner._prompt(other, False, ''))
        self.assertEqual(self.runner.get(task['id'])['status'], 'starting')

    def test_cross_episode_record_and_foreign_prompt_are_rejected(self):
        other = self.project / '02_分集制作/S01E02/04_生成素材/视频/v001/S01E02_U03_视频_v001.mp4'
        atomic_json(self.record, {'outputs': [{'path': other.relative_to(self.project).as_posix(), 'assetId': 'foreign'}]})
        with self.assertRaises(ValueError):
            self.start()
        atomic_json(self.record, {'promptFile': '02_分集制作/S01E02/03_生成方案/foreign.md', 'outputs': [
            {'path': self.video.relative_to(self.project).as_posix(), 'assetId': 'existing-asset-01'}]})
        with self.assertRaises(ValueError):
            self.start()
        self.assertEqual(self.runner.list_tasks(), [])

    def test_finished_turn_requires_actual_hashed_local_delivery_and_preserves_selection(self):
        task = self.start('v001', self.file_id)
        task['status'] = 'completed'
        self.runner._verify_download(task)
        self.assertEqual(task['status'], 'blocked')
        self.video.parent.mkdir(parents=True)
        self.video.write_bytes(b'downloaded-video-fixture')
        # A file alone is insufficient without a matching delivery hash.
        task['status'] = 'completed'
        self.runner._verify_download(task)
        self.assertEqual(task['status'], 'blocked')
        record = read_json(self.record)
        record['outputs'][0]['sha256'] = digest(self.video)
        atomic_json(self.record, record)
        selection = self.library.selection(self.pid, 'S01E01')
        task['status'] = 'completed'
        self.runner._verify_download(task)
        self.assertEqual(task['status'], 'completed')
        self.assertEqual(self.library.selection(self.pid, 'S01E01'), selection)
        self.video.write_bytes(b'truncated')
        self.runner._verify_download(task)
        self.assertEqual(task['status'], 'blocked')

    def test_api_validates_scope_and_reports_conflicts(self):
        app = create_app(data_dir=self.base / 'engine', configure_app=register)
        self.addCleanup(app.state.engine.close)
        client = TestClient(app, base_url='http://127.0.0.1')
        library, runner = app.state.drama_library, app.state.drama_runner
        library.set_workspace(str(self.base / 'workspace'))
        library.config['ai'] = self.library.config['ai']
        endpoint = f'/api/drama/projects/{self.pid}/episodes/S01E01/download'
        self.assertEqual(client.post(endpoint, json={'version': '../v001'}).status_code, 422)
        self.assertEqual(client.post(endpoint, json={'fileId': 'unknown'}).status_code, 400)
        self.assertEqual(client.post(endpoint, json={}, headers={'Origin': 'https://foreign.example'}).status_code, 403)
        with patch.object(runner, '_launch'):
            response = client.post(endpoint, json={'version': 'all', 'fileId': self.file_id})
            self.assertEqual(response.status_code, 201)
            self.assertEqual(response.json()['target'], 'download')
            self.assertEqual(response.json()['version'], 'v001')
            self.assertEqual(client.post(endpoint, json={}).status_code, 409)

    def test_real_stdio_uses_download_skill_and_resumes_original_session(self):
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
                self.fail('Local protocol fixture never requested input')
            for _ in range(250):
                if not self.runner.has_active_work():
                    return
                time.sleep(.02)
            self.fail('Local protocol fixture did not finish')

        with patch('backend.app.drama.runner.CodexClient', side_effect=fixture_client):
            task = self.runner.download_videos(self.pid, 'S01E01', 'v001', self.file_id)
            finish(task)
            finish(self.runner.resume(task['id'], '继续补下载缺项'))
        turns = [params for method, params in calls if method == 'turn/start']
        self.assertEqual(len(turns), 2)
        for turn in turns:
            self.assertEqual(turn['input'][1], {'type': 'skill', 'name': 'workrally-shotlist-video', 'path': str(self.skill)})
            self.assertIn('existing-asset-01', turn['input'][0]['text'])
            self.assertIn('禁止为补下载调用 shotlist_generate_video', turn['input'][0]['text'])
        self.assertIn('原下载任务续跑', turns[1]['input'][0]['text'])
        self.assertEqual([params['threadId'] for method, params in calls if method == 'thread/resume'], ['fixture-session'])
        self.assertEqual(self.runner.get(task['id'])['download'], task['download'])


if __name__ == '__main__':
    unittest.main()
