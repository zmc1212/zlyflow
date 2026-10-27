from __future__ import annotations

import io
import json
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.drama.api import register
from app.drama.library import Library, atomic_json, identity, version_of
from app.drama.runner import WorkflowRunner
from app.drama.codex_client import CodexClient
from app.drama import approvals
from app.standalone.api import create_app


class LibraryCase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.workspace = self.base / '工作区'
        self.project = self.workspace / '01_剧集项目/测试剧目'
        self.ep = self.project / '02_分集制作/S01E01'
        self.script = self.ep / '01_剧本/S01E01_剧本_v010.md'
        self.script.parent.mkdir(parents=True)
        self.script.write_text('# 第1集：本地真实资料\n\n正文测试', encoding='utf-8')
        self.video = self.ep / '04_生成素材/视频/v002/S01E01_U01_视频_v002_take01.mp4'
        self.video.parent.mkdir(parents=True)
        self.video.write_bytes(b'fixture-video')
        self.missing = self.ep / '04_生成素材/视频/v001/S01E01_U02_视频_v001_take01.mp4'
        record = self.ep / '03_生成方案/生成记录/S01E01_原片交付记录_v002.json'
        atomic_json(record, {'version': 'v002', 'promptFile': '02_分集制作/S01E01/03_生成方案/提示词_v002.md',
                             'outputs': [{'unit': 'U01', 'path': self.video.relative_to(self.project).as_posix(), 'assetId': 'asset-real-001', 'take': 1},
                                         {'unit': 'U02', 'path': self.missing.relative_to(self.project).as_posix(), 'assetId': 'asset-real-002'}]})
        self.library = Library(self.base / 'data')
        data = self.library.set_workspace(str(self.workspace))
        self.pid = data['projects'][0]['id']

    def test_scan_versions_metadata_and_missing_media(self):
        detail = self.library.episode(self.pid, 'S01E01')
        self.assertEqual(len(detail['videos']), 2)
        self.assertEqual(detail['videos'][0]['assetId'], 'asset-real-001')
        self.assertEqual(detail['videos'][1]['availability'], 'missing')
        self.assertEqual(version_of('S01E01_剧本_v010.md'), 'v010')
        self.assertEqual(self.library.project_detail(self.pid)['episodes'][0]['title'], '第1集：本地真实资料')
        self.assertFalse((self.ep / '06_后期工程').exists(), 'scan must not write production state')

    def test_cleanup_requires_matching_path_receipt(self):
        atomic_json(self.project / '00_项目管理/发布后清理记录.json', {'files': [{'path': self.missing.relative_to(self.project).as_posix(), 'status': 'deleted'}]})
        detail = self.library.episode(self.pid, 'S01E01')
        self.assertEqual(detail['videos'][1]['availability'], 'cleaned')
        self.assertFalse(self.missing.exists())

    def test_selection_hash_conflict_and_cross_episode_protection(self):
        detail = self.library.episode(self.pid, 'S01E01')
        file_id = detail['videos'][0]['id']
        result = self.library.save_selection(self.pid, 'S01E01', 0, [{'fileId': file_id, 'note': '对白完整'}])
        self.assertEqual(result['revision'], 1)
        self.assertEqual(len(result['items'][0]['sha256']), 64)
        with self.assertRaises(FileExistsError):
            self.library.save_selection(self.pid, 'S01E01', 0, [])
        with self.assertRaises(ValueError):
            self.library.save_selection(self.pid, 'S01E01', 1, [{'fileId': detail['videos'][1]['id']}])
        with self.assertRaises(ValueError):
            self.library.episode_root(self.pid, '../S01E01')

    def test_tampered_paths_are_not_registered(self):
        outside = self.base / 'outside.mp4'
        outside.write_bytes(b'secret')
        atomic_json(self.ep / '03_生成方案/bad.json', {'outputs': [{'path': str(outside)}]})
        detail = self.library.episode(self.pid, 'S01E01')
        self.assertTrue(detail['warnings'])
        self.assertNotIn(identity(str(self.project) + '/../outside.mp4'), self.library.files)

    def test_invalid_json_is_reported_and_other_files_still_load(self):
        bad = self.ep / '03_生成方案/bad.json'
        bad.write_text('{broken', encoding='utf-8')
        detail = self.library.episode(self.pid, 'S01E01')
        self.assertEqual(len(detail['videos']), 2)
        self.assertEqual(len(detail['warnings']), 1)

    def test_new_project_rejects_duplicate_and_path_injection(self):
        for name in ['../other', 'bad/name', '测试剧目', '']:
            with self.assertRaises(ValueError):
                self.library.create_project(name)
        self.assertTrue(self.script.is_file())

    def test_codex_runner_preserves_config_and_session(self):
        runner = WorkflowRunner(self.library)
        runner.save_settings({'codexExe': str(self.script), 'skillPath': str(self.script), 'model': ''})
        invocations = []

        fixture = Path(__file__).parent / 'fixtures/codex_app_server.py'
        def fixture_client(argv, cwd, stderr, on_event, on_request):
            invocations.append(argv)
            return CodexClient([sys.executable, str(fixture)], cwd, stderr, on_event, on_request)

        with patch('app.drama.runner.CodexClient', side_effect=fixture_client):
            task = runner.start(self.pid, 'S01E01', 'v002', 'review', '保留完整对白')
            for _ in range(200):
                result = runner.get(task['id'])
                if result.get('pendingRequestCount'):
                    break
                time.sleep(.02)
            pending = runner.pending_requests(task['id'])
            self.assertEqual(result['status'], 'waiting_for_input')
            self.assertEqual(len(pending), 1)
            time.sleep(.05)
            self.assertEqual(runner.get(task['id'])['status'], 'waiting_for_input', 'waiting cannot silently decline')
            with self.assertRaises(ValueError):
                runner.reply_request(task['id'], pending[0]['id'], 'answer', {'permission': 'grant everything'})
            runner.reply_request(task['id'], pending[0]['id'], 'answer', {'permission': '允许本次测试'})
            for _ in range(200):
                result = runner.get(task['id'])
                if result['status'] == 'needs_user' and not runner.has_active_work():
                    break
                time.sleep(.02)
            with self.assertRaises(FileExistsError):
                runner.reply_request(task['id'], pending[0]['id'], 'answer', {'permission': '允许本次测试'})
        self.assertEqual(result['status'], 'needs_user')
        self.assertEqual(result['sessionId'], 'fixture-session')
        self.assertEqual(result['transport'], 'app-server')
        self.assertEqual(result['execution']['sandbox'], 'workspace-write')
        args = invocations[0]
        self.assertNotIn('--dangerously-bypass-approvals-and-sandbox', args)
        self.assertEqual(args[-1], 'app-server')
        self.assertIn('--data-dir', runner._prompt(task, False, ''))
        self.assertIn('--cli-exe', runner._prompt(task, False, ''))
        self.assertIn('明确回答', result['message'])
        self.assertEqual(runner.pending_requests(task['id']), [])

    def test_permission_response_never_broadens_requested_scope(self):
        request = {'method': 'item/permissions/requestApproval', 'params': {'permissions': {'fileSystem': {'write': [str(self.ep)]}}}}
        granted = approvals.response(request, 'accept', content={'network': {'enabled': True}})
        self.assertEqual(granted, {'permissions': request['params']['permissions'], 'scope': 'turn'})
        self.assertEqual(approvals.response(request, 'decline')['permissions'], {})
        form = {'method': 'mcpServer/elicitation/request', 'params': {'mode': 'form', 'requestedSchema': {
            'type': 'object', 'required': ['allowed'], 'properties': {'allowed': {'type': 'boolean'}}}}}
        self.assertEqual(approvals.response(form, 'accept', content={'allowed': False})['content'], {'allowed': False})
        with self.assertRaises(ValueError):
            approvals.response(form, 'accept', content={'allowed': True, 'unrequested': True})

    def test_secret_question_cannot_be_accepted_by_manager(self):
        request = {'method': 'item/tool/requestUserInput', 'params': {'questions': [
            {'id': 'secret', 'header': '验证', 'question': '密码', 'isSecret': True}]}}
        self.assertFalse(approvals.view(request, 'test')['canAccept'])
        with self.assertRaises(ValueError):
            approvals.response(request, 'answer', {'secret': 'not-collected'})

    def test_recover_abandoned_task_without_restarting(self):
        task_id = 'a' * 32
        atomic_json(self.base / 'data/ai-tasks' / task_id / 'task.json', {'id': task_id, 'status': 'running'})
        runner = WorkflowRunner(self.library)
        self.assertEqual(runner.get(task_id)['status'], 'interrupted')
        self.assertFalse(runner.has_active_work())


class ManagerIntegration(LibraryCase):
    def test_api_file_ranges_and_origin_guard(self):
        app = create_app(data_dir=self.base / 'engine', configure_app=register)
        self.addCleanup(app.state.engine.close)
        client = TestClient(app)
        self.assertEqual(client.put('/api/drama/workspace', json={'path': str(self.workspace)}, headers={'Origin': 'https://untrusted.example'}).status_code, 403)
        body = client.put('/api/drama/workspace', json={'path': str(self.workspace)}).json()
        pid = body['projects'][0]['id']
        detail = client.get(f'/api/drama/projects/{pid}/episodes/S01E01').json()
        url = detail['videos'][0]['url']
        response = client.get(url, headers={'Range': 'bytes=0-3'})
        self.assertEqual(response.status_code, 206)
        self.assertEqual(response.content, b'fixt')
        self.assertEqual(client.get('/api/drama/files/unknown/media').status_code, 400)
        self.assertEqual(client.get('/api/drama/workspace', headers={'host': 'evil.example'}).status_code, 403)
        self.assertEqual(client.get('/api/standalone/projects').json(), [])

    @unittest.skipUnless(shutil.which('ffmpeg'), 'ffmpeg required for real editing import')
    def test_selected_clips_build_real_independent_edit_and_reuse(self):
        subprocess.run(['ffmpeg', '-hide_banner', '-loglevel', 'error', '-f', 'lavfi', '-i', 'color=c=blue:s=320x240:r=24',
                        '-t', '1', '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-y', str(self.video)], check=True)
        detail = self.library.episode(self.pid, 'S01E01')
        selection = self.library.save_selection(self.pid, 'S01E01', 0, [{'fileId': detail['videos'][0]['id']}])
        app = create_app(data_dir=self.base / 'engine')
        self.addCleanup(app.state.engine.close)
        imported = self.library.import_selection(self.pid, 'S01E01', selection['revision'], app.state.engine)
        repeated = self.library.import_selection(self.pid, 'S01E01', selection['revision'], app.state.engine)
        self.assertEqual(imported['projectId'], repeated['projectId'])
        self.assertTrue(repeated['reused'])
        self.assertEqual(len(app.state.engine.list_projects()), 1)
        self.video.write_bytes(b'changed')
        # A missing/deleted editable project may be recreated only after input hashes pass.
        app.state.engine.delete_project(imported['projectId'])
        with self.assertRaises(ValueError):
            self.library.import_selection(self.pid, 'S01E01', selection['revision'], app.state.engine)


if __name__ == '__main__':
    unittest.main()
