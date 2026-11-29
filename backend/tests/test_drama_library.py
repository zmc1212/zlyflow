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

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from fastapi.testclient import TestClient

from backend.app.drama.api import register
from backend.app.drama import manager_publications
from backend.app.drama.library import Library, atomic_json, digest, identity, read_json, version_of
from backend.app.drama.runner import WorkflowRunner
from backend.app.drama.codex_client import CodexClient
from backend.app.drama import approvals
from backend.app.standalone.api import create_app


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

    def test_workspace_storage_counts_files_for_each_project(self):
        second = self.project.parent / '第二部剧'
        (second / '02_分集制作').mkdir(parents=True)
        second_asset = second / '01_公共资产/封面/合集/v001/封面.png'
        second_asset.parent.mkdir(parents=True)
        second_asset.write_bytes(b'x' * 2048)
        data = self.library.set_workspace(str(self.workspace))
        expected = {
            item['id']: sum(path.stat().st_size for path in Path(item['path']).rglob('*')
                            if path.is_file() and not path.is_symlink())
            for item in data['projects']
        }
        result = self.library.workspace_storage()
        self.assertEqual(result['workspace'], str(self.workspace.resolve()))
        self.assertEqual({item['projectId']: item['bytes'] for item in result['projects']}, expected)
        self.assertEqual(len(result['projects']), 2)
        self.assertEqual(result['failures'], [])
        self.assertTrue(all(item['files'] > 0 and item['scannedAt'] for item in result['projects']))

    def test_project_detail_reports_douyin_publication(self):
        workflow_dir = self.ep / '06_后期工程/工作流'
        workflow_dir.mkdir(parents=True)
        atomic_json(workflow_dir / 'S01E01_工作流_v010.json', {'version': 'v010', 'status': 'reviewing',
                                                             'publication': {'status': 'reviewing', 'method': 'manager_chrome_cdp'}})
        self.assertEqual(self.library.project_detail(self.pid)['episodes'][0]['douyinPublication'], 'reviewing')
        atomic_json(workflow_dir / 'S01E01_工作流_v011.json', {'version': 'v011', 'status': 'published',
                                                             'publication': {'status': 'published'}})
        atomic_json(workflow_dir / 'S01E01_工作流_v012.json', {'version': 'v012', 'status': 'ready_for_review'})
        detail = self.library.project_detail(self.pid)['episodes'][0]
        self.assertEqual(detail['douyinPublication'], 'published', '任一版本已发布即标记，不被后续无发布版本抹掉')
        second = self.project / '02_分集制作/S01E02/01_剧本'
        second.mkdir(parents=True)
        (second / 'S01E02_剧本_v001.md').write_text('# 第2集\n\n正文', encoding='utf-8')
        episodes = self.library.project_detail(self.pid)['episodes']
        self.assertEqual(episodes[1]['douyinPublication'], '')

    def test_scoped_manager_publication_is_exposed_and_updates_episode_badge(self):
        workflow_dir = self.ep / '06_后期工程/工作流'
        workflow_dir.mkdir(parents=True, exist_ok=True)
        final = self.project / '03_交付成片/S01E01/S01E01_成片_v010.mp4'
        final.parent.mkdir(parents=True, exist_ok=True)
        final.write_bytes(b'fixture-reviewed-final')
        reviewed_at = '2026-11-02T11:00:00+08:00'
        review = {'source': 'manager_user', 'reviewedAt': reviewed_at, 'version': 'v010',
                  'path': final.relative_to(self.project).as_posix(), 'sha256': digest(final),
                  'size': final.stat().st_size, 'mtimeNs': final.stat().st_mtime_ns}
        secondary = '次账号'
        key = manager_publications.account_receipt_key(secondary)
        atomic_json(workflow_dir / 'S01E01_工作流_v010.json', {
            'project': self.project.name, 'episode': 'S01E01', 'version': 'v010', 'status': 'reviewing',
            'finalVideo': {'path': review['path'], 'sha256': review['sha256']},
            'humanReview': review, 'publishing': {'account': '主账号'},
            'publication': {'status': 'reviewing', 'method': 'manager_chrome_cdp'},
            'managerPublications': {key: {'account': secondary, 'status': 'published',
                                          'taskId': 'secondary-task', 'confirmedAt': reviewed_at,
                                          'url': 'https://www.douyin.com/video/secondary'}},
        })
        detail = self.library.episode(self.pid, 'S01E01')
        workflow = detail['workflows'][0]
        self.assertTrue(workflow['managerPublishAvailable'])
        self.assertTrue(workflow['reviewReason'], '旧发布路径仍应保留原有阻断原因')
        self.assertEqual({item['account'] for item in workflow['managerPublications']}, {'主账号', secondary})
        episode = self.library.project_detail(self.pid)['episodes'][0]
        self.assertTrue(episode['managerPublishAvailable'])
        self.assertEqual({item['account'] for item in episode['managerPublications']}, {'主账号', secondary})
        self.assertEqual(episode['douyinPublication'], 'published',
                         '次账号发布成功时，分集徽标不能只看主账号 publication')
        state = read_json(workflow_dir / 'S01E01_工作流_v010.json')
        state['status'] = 'ready_for_review'
        state['publication'] = {}
        state['managerPublications'][key]['status'] = 'reviewing'
        atomic_json(workflow_dir / 'S01E01_工作流_v010.json', state)
        with self.assertRaisesRegex(ValueError, '待核对'):
            self.library._assert_episode_removable(self.ep, 'S01E01')
        state['managerPublications'][key]['status'] = 'published'
        atomic_json(workflow_dir / 'S01E01_工作流_v010.json', state)
        final_item = next(item for item in self.library.episode(self.pid, 'S01E01')['videos'] if item['kind'] == 'final')
        self.assertEqual(self.library._assert_episode_removable(self.ep, 'S01E01'), ['v010'])
        self.library.delete_video(self.pid, 'S01E01', final_item['id'])
        self.assertFalse(final.exists())
        self.assertFalse((workflow_dir / 'S01E01_工作流_v010.json').exists())

    def test_project_cover_prefers_collection_asset_then_episode(self):
        self.assertIsNone(self.library.list_projects()['projects'][0]['cover'])
        self.assertEqual(self.library.list_projects()['projects'][0]['coverPath'], '')
        episode = self.ep / '04_生成素材/图片/封面/S01E01_封面_v010.png'
        episode.parent.mkdir(parents=True)
        episode.write_bytes(b'episode-cover')
        expected = identity(str(self.project) + '/' + episode.relative_to(self.project).as_posix())
        project = self.library.list_projects()['projects'][0]
        self.assertEqual(project['cover'], f'/api/drama/files/{expected}/media')
        self.assertEqual(project['coverPath'], str(episode))
        reference = self.project / '01_公共资产/封面/参考图/CHAR_脸部参考_合集封面_v001.png'
        reference.parent.mkdir(parents=True)
        reference.write_bytes(b'fixture-reference')
        collection = self.project / '01_公共资产/封面/合集/v001/测试剧目_合集封面_1x1_v001.png'
        collection.parent.mkdir(parents=True)
        collection.write_bytes(b'fixture-cover')
        expected = identity(str(self.project) + '/' + collection.relative_to(self.project).as_posix())
        project = self.library.list_projects()['projects'][0]
        self.assertEqual(project['cover'], f'/api/drama/files/{expected}/media')
        self.assertEqual(project['coverPath'], str(collection))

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
        runner.save_settings({'codexExe': str(self.script), 'skillPath': str(self.script), 'model': '', 'fullAccess': False})
        invocations = []

        fixture = Path(__file__).parent / 'fixtures/codex_app_server.py'
        def fixture_client(argv, cwd, stderr, on_event, on_request):
            invocations.append(argv)
            return CodexClient([sys.executable, str(fixture)], cwd, stderr, on_event, on_request)

        with patch('backend.app.drama.runner.CodexClient', side_effect=fixture_client):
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
        client = TestClient(app, base_url='http://127.0.0.1')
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
