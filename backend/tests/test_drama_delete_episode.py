from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from fastapi.testclient import TestClient

from backend.app.drama.api import register
from backend.app.drama.library import Library, atomic_json, digest, read_json
from backend.app.drama.runner import WorkflowRunner
from backend.app.standalone.api import create_app


class EpisodeDeleteCase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.workspace = self.base / '工作区'
        self.project = self.workspace / '01_剧集项目/测试剧目'
        self.root = self.project / '02_分集制作'
        self.episodes = {}
        for episode in ('S01E01', 'S01E02'):
            ep = self.root / episode
            video = ep / f'04_生成素材/视频/v001/{episode}_U01_视频_v001_take01.mp4'
            final = self.project / f'03_交付成片/{episode}/{episode}_成片_v001.mp4'
            video.parent.mkdir(parents=True)
            final.parent.mkdir(parents=True)
            (ep / '01_剧本').mkdir(parents=True)
            (ep / f'01_剧本/{episode}_剧本_v001.md').write_text(f'# {episode}', encoding='utf-8')
            video.write_bytes(f'video-{episode}'.encode())
            final.write_bytes(f'final-{episode}'.encode())
            atomic_json(ep / f'03_生成方案/生成记录/{episode}_原片交付记录_v001.json', {
                'episode': episode, 'version': 'v001',
                'outputs': [{'unit': 'U01', 'take': 1, 'assetId': f'asset-{episode}',
                             'path': video.relative_to(self.project).as_posix()}]})
            atomic_json(ep / f'06_后期工程/工作流/{episode}_工作流_v001.json', {
                'project': '测试剧目', 'episode': episode, 'version': 'v001', 'status': 'edited',
                'finalVideo': {'path': final.relative_to(self.project).as_posix(), 'sha256': digest(final)},
                'inputs': [{'path': video.relative_to(self.project).as_posix(), 'sha256': digest(video)}],
                'publishing': {}, 'covers': {}, 'options': {}})
            atomic_json(ep / f'06_后期工程/选片/{episode}_选片.json',
                        {'revision': 0, 'items': [], 'edits': {}})
            temporary = self.project / f'99_临时文件/{episode}_工作流_v001/result.json'
            temporary.parent.mkdir(parents=True)
            temporary.write_text('{}', encoding='utf-8')
            self.episodes[episode] = {'dir': ep, 'video': video, 'final': final,
                                      'workflow': ep / f'06_后期工程/工作流/{episode}_工作流_v001.json',
                                      'temporary': temporary.parent}
        unrelated = self.project / '99_临时文件/S01E010_工作流_v001/result.json'
        unrelated.parent.mkdir(parents=True)
        unrelated.write_text('{}', encoding='utf-8')
        self.unrelated_temp = unrelated.parent
        self.ledger = self.project / '00_项目管理/成片保留记录.json'
        self.published = self.project / '00_项目管理/发布后清理记录.json'
        self.versions = self.project / '00_项目管理/版本保留记录.json'
        atomic_json(self.ledger, {'episodes': {
            'S01E01': {'path': '03_交付成片/S01E01/S01E01_成片_v001.mp4', 'version': 'v001'},
            'S01E02': {'path': '03_交付成片/S01E02/S01E02_成片_v001.mp4', 'version': 'v001'}}})
        atomic_json(self.published, {'schemaVersion': 1, 'episodes': {
            'S01E01': {'publications': {}, 'files': {'old.mp4': {'status': 'removed'}}},
            'S01E02': {'publications': {}, 'files': {}}}})
        atomic_json(self.versions, {'schemaVersion': 1, 'files': {
            '02_分集制作/S01E01/01_剧本/S01E01_剧本_v001.md': {'status': 'removed'},
            '02_分集制作/S01E02/01_剧本/S01E02_剧本_v001.md': {'status': 'removed'},
            '01_公共资产/封面/合集/v001/测试剧目_合集封面_1x1_v001.png': {'status': 'removed'}}})

    def library(self) -> Library:
        library = Library(self.base / 'data')
        self.pid = library.set_workspace(str(self.workspace))['projects'][0]['id']
        return library


class EpisodeDeleteTests(EpisodeDeleteCase):
    def test_requires_exact_typed_episode_confirmation(self):
        library = self.library()
        with self.assertRaises(ValueError) as caught:
            library.delete_episode(self.pid, 'S01E01', 'S01E02')
        self.assertIn('完整集号', str(caught.exception))
        self.assertTrue(self.episodes['S01E01']['dir'].is_dir())
        self.assertTrue(self.episodes['S01E01']['final'].is_file())
        self.assertFalse((self.project / '00_项目管理/剧集删除记录.json').exists())

    def test_deletes_episode_delivery_temporary_and_project_records_only(self):
        library = self.library()
        result = library.delete_episode(self.pid, 'S01E01', 's01e01')
        self.assertEqual(result['deleted'], 'S01E01')
        self.assertFalse(self.episodes['S01E01']['dir'].exists())
        self.assertFalse(self.episodes['S01E01']['final'].parent.exists())
        self.assertFalse(self.episodes['S01E01']['temporary'].exists())
        self.assertTrue(self.episodes['S01E02']['dir'].is_dir())
        self.assertTrue(self.episodes['S01E02']['final'].is_file())
        self.assertTrue(self.episodes['S01E02']['temporary'].is_dir())
        self.assertTrue(self.unrelated_temp.is_dir(), 'S01E010 must not be treated as S01E01')
        self.assertEqual([item['id'] for item in result['project']['episodes']], ['S01E02'])
        self.assertEqual(list(read_json(self.ledger)['episodes']), ['S01E02'])
        self.assertEqual(list(read_json(self.published)['episodes']), ['S01E02'])
        version_files = read_json(self.versions)['files']
        self.assertNotIn('02_分集制作/S01E01/01_剧本/S01E01_剧本_v001.md', version_files)
        self.assertIn('02_分集制作/S01E02/01_剧本/S01E02_剧本_v001.md', version_files)
        self.assertIn('01_公共资产/封面/合集/v001/测试剧目_合集封面_1x1_v001.png', version_files)
        receipt = read_json(self.project / '00_项目管理/剧集删除记录.json')
        entry = receipt['deletions'][-1]
        self.assertEqual(entry['episode'], 'S01E01')
        self.assertEqual(entry['delivery'], '03_交付成片/S01E01')
        self.assertEqual(entry['temporary'], ['S01E01_工作流_v001'])
        self.assertEqual(entry['workflowVersions'], ['v001'])
        self.assertGreater(entry['summary']['files'], 0)
        self.assertGreater(entry['summary']['bytes'], 0)
        self.assertIn('00_项目管理/成片保留记录.json', entry['updatedLedgers'])
        self.assertIn('00_项目管理/版本保留记录.json', entry['updatedLedgers'])

    def test_refuses_episode_with_pending_publication(self):
        library = self.library()
        state = read_json(self.episodes['S01E01']['workflow'])
        state['publication'] = {'status': 'reviewing', 'account': 'fixture'}
        atomic_json(self.episodes['S01E01']['workflow'], state)
        with self.assertRaises(ValueError) as caught:
            library.delete_episode(self.pid, 'S01E01', 'S01E01')
        self.assertIn('待核对', str(caught.exception))
        self.assertTrue(self.episodes['S01E01']['dir'].is_dir())
        self.assertTrue(self.episodes['S01E01']['final'].is_file())

    def test_batch_delete_requires_count_phrase_and_leaves_files_on_mismatch(self):
        library = self.library()
        with self.assertRaises(ValueError) as caught:
            library.delete_episodes(self.pid, ['S01E01', 'S01E02'], '删除1集')
        self.assertIn('删除2集', str(caught.exception))
        self.assertTrue(self.episodes['S01E01']['dir'].is_dir())
        self.assertTrue(self.episodes['S01E02']['dir'].is_dir())

    def test_batch_delete_clears_all_selected_and_writes_two_receipts(self):
        library = self.library()
        result = library.delete_episodes(self.pid, ['S01E01', 'S01E02'], ' 删除2集 ')
        self.assertEqual(result['deleted'], ['S01E01', 'S01E02'])
        self.assertEqual(result['failures'], [])
        self.assertFalse(self.episodes['S01E01']['dir'].exists())
        self.assertFalse(self.episodes['S01E02']['dir'].exists())
        self.assertEqual(result['project']['episodes'], [])
        self.assertEqual(read_json(self.ledger)['episodes'], {})
        self.assertEqual(read_json(self.published)['episodes'], {})
        version_files = read_json(self.versions)['files']
        self.assertEqual(list(version_files),
                         ['01_公共资产/封面/合集/v001/测试剧目_合集封面_1x1_v001.png'])
        receipt = read_json(self.project / '00_项目管理/剧集删除记录.json')
        self.assertEqual([item['episode'] for item in receipt['deletions']], ['S01E01', 'S01E02'])

    def test_batch_preflight_rejects_invalid_or_pending_episode_without_partial_delete(self):
        library = self.library()
        with self.assertRaises(ValueError):
            library.delete_episodes(self.pid, ['S01E01', 'S01E99'], '删除2集')
        self.assertTrue(self.episodes['S01E01']['dir'].is_dir())
        self.assertTrue(self.episodes['S01E02']['dir'].is_dir())
        state = read_json(self.episodes['S01E02']['workflow'])
        state['publication'] = {'status': 'reviewing', 'account': 'fixture'}
        atomic_json(self.episodes['S01E02']['workflow'], state)
        with self.assertRaises(ValueError):
            library.delete_episodes(self.pid, ['S01E01', 'S01E02'], '删除2集')
        self.assertTrue(self.episodes['S01E01']['dir'].is_dir())
        self.assertTrue(self.episodes['S01E02']['dir'].is_dir())

    def test_runner_batch_refuses_when_any_selected_episode_has_active_task(self):
        library = self.library()
        runner = WorkflowRunner(library)
        task_id = 'e' * 32
        atomic_json(self.base / 'data/ai-tasks' / task_id / 'task.json', {
            'id': task_id, 'projectId': self.pid, 'projectRoot': str(self.project),
            'episode': 'S01E02', 'status': 'waiting_for_input'})
        with self.assertRaises(FileExistsError):
            runner.delete_episodes(self.pid, ['S01E01', 'S01E02'], '删除2集')
        self.assertTrue(self.episodes['S01E01']['dir'].is_dir())
        self.assertTrue(self.episodes['S01E02']['dir'].is_dir())

    def test_runner_refuses_episode_delete_while_task_is_active(self):
        library = self.library()
        runner = WorkflowRunner(library)
        task_id = 'd' * 32
        atomic_json(self.base / 'data/ai-tasks' / task_id / 'task.json', {
            'id': task_id, 'projectId': self.pid, 'projectRoot': str(self.project),
            'episode': 'S01E01', 'status': 'waiting_for_input'})
        with self.assertRaises(FileExistsError):
            runner.delete_episode(self.pid, 'S01E01', 'S01E01')
        self.assertTrue(self.episodes['S01E01']['dir'].is_dir())


class EpisodeDeleteApiTests(EpisodeDeleteCase):
    def test_delete_endpoint_requires_confirm_and_returns_project(self):
        app = create_app(data_dir=self.base / 'engine', configure_app=register)
        self.addCleanup(app.state.engine.close)
        client = TestClient(app, base_url='http://127.0.0.1')
        pid = client.put('/api/drama/workspace', json={'path': str(self.workspace)}).json()['projects'][0]['id']
        path = f'/api/drama/projects/{pid}/episodes/S01E01'
        self.assertEqual(client.delete(f'{path}?confirm=S01E02').status_code, 400)
        self.assertTrue(self.episodes['S01E01']['dir'].is_dir())
        self.assertEqual(client.delete(f'{path}?confirm=S01E01',
                                       headers={'Origin': 'https://untrusted.example'}).status_code, 403)
        self.assertTrue(self.episodes['S01E01']['dir'].is_dir())
        response = client.delete(f'{path}?confirm=S01E01')
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertEqual(payload['deleted'], 'S01E01')
        self.assertEqual([item['id'] for item in payload['project']['episodes']], ['S01E02'])
        self.assertFalse(self.episodes['S01E01']['dir'].exists())
        self.assertEqual(client.delete(f'{path}?confirm=S01E01').status_code, 400)

    def test_batch_delete_endpoint_requires_count_phrase(self):
        app = create_app(data_dir=self.base / 'engine3', configure_app=register)
        self.addCleanup(app.state.engine.close)
        client = TestClient(app, base_url='http://127.0.0.1')
        pid = client.put('/api/drama/workspace', json={'path': str(self.workspace)}).json()['projects'][0]['id']
        url = f'/api/drama/projects/{pid}/episodes/delete'
        wrong = client.post(url, json={'episodes': ['S01E01', 'S01E02'], 'confirm': '删除3集'})
        self.assertEqual(wrong.status_code, 400)
        self.assertTrue(self.episodes['S01E01']['dir'].is_dir())
        response = client.post(url, json={'episodes': ['S01E01', 'S01E02'], 'confirm': '删除2集'})
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertEqual(payload['deleted'], ['S01E01', 'S01E02'])
        self.assertEqual(payload['failures'], [])
        self.assertEqual(payload['project']['episodes'], [])
        self.assertEqual(client.post(url, json={'episodes': ['S01E01'], 'confirm': '删除1集'}).status_code, 400)

    def test_invalid_episode_name_is_rejected(self):
        app = create_app(data_dir=self.base / 'engine2', configure_app=register)
        self.addCleanup(app.state.engine.close)
        client = TestClient(app, base_url='http://127.0.0.1')
        pid = client.put('/api/drama/workspace', json={'path': str(self.workspace)}).json()['projects'][0]['id']
        response = client.delete(f'/api/drama/projects/{pid}/episodes/S01E1?confirm=S01E1')
        self.assertEqual(response.status_code, 400)
        self.assertTrue(self.episodes['S01E01']['dir'].is_dir())


if __name__ == '__main__':
    unittest.main()
