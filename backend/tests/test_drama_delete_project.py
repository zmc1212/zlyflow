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


class ProjectDeleteCase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.workspace = self.base / '工作区'
        self.data = self.base / 'data'
        self.project = self.workspace / '01_剧集项目/测试剧目'
        self.sibling = self.workspace / '01_剧集项目/保留剧目'
        for project in (self.project, self.sibling):
            episode = project / '02_分集制作/S01E01'
            (episode / '01_剧本').mkdir(parents=True)
            (episode / '01_剧本/S01E01_剧本_v001.md').write_text(f'# {project.name}', encoding='utf-8')
            video = episode / '04_生成素材/视频/v001/S01E01_U01_视频_v001_take01.mp4'
            video.parent.mkdir(parents=True)
            video.write_bytes(b'video')
            final = project / '03_交付成片/S01E01/S01E01_成片_v001.mp4'
            final.parent.mkdir(parents=True)
            final.write_bytes(b'final')
            atomic_json(episode / '06_后期工程/工作流/S01E01_工作流_v001.json', {
                'project': project.name, 'episode': 'S01E01', 'version': 'v001', 'status': 'edited',
                'finalVideo': {'path': final.relative_to(project).as_posix(), 'sha256': digest(final)},
                'inputs': [{'path': video.relative_to(project).as_posix(), 'sha256': digest(video)}],
                'publishing': {}, 'covers': {}, 'options': {}})
            atomic_json(episode / '06_后期工程/选片/S01E01_选片.json',
                        {'revision': 0, 'items': [], 'edits': {}})
            atomic_json(project / '00_项目管理/成片保留记录.json', {'episodes': {
                'S01E01': {'path': '03_交付成片/S01E01/S01E01_成片_v001.mp4', 'version': 'v001'}}})
        cover = self.project / '01_公共资产/封面/合集/v001/测试剧目_合集封面_1x1_v001.png'
        cover.parent.mkdir(parents=True)
        cover.write_bytes(b'cover')
        self.cover = cover
        self.workflow = self.project / '02_分集制作/S01E01/06_后期工程/工作流/S01E01_工作流_v001.json'

    def library(self) -> Library:
        library = Library(self.data)
        projects = library.set_workspace(str(self.workspace))['projects']
        self.pid = next(item['id'] for item in projects if item['name'] == '测试剧目')
        self.sibling_id = next(item['id'] for item in projects if item['name'] == '保留剧目')
        return library


class ProjectDeleteTests(ProjectDeleteCase):
    def test_requires_the_exact_typed_project_name(self):
        library = self.library()
        for typed in ('', '测试', '保留剧目', '测试剧目整'):
            with self.assertRaises(ValueError) as caught:
                library.delete_project(self.pid, typed)
            self.assertIn('完整剧名', str(caught.exception))
        self.assertTrue(self.project.is_dir())
        self.assertTrue(self.workflow.is_file())
        self.assertFalse((self.data / 'project-deletions.json').exists())

    def test_deletes_every_file_of_one_project_only(self):
        library = self.library()
        result = library.delete_project(self.pid, ' 测试剧目 ')
        self.assertEqual(result['deleted'], '测试剧目')
        self.assertEqual(result['episodes'], ['S01E01'])
        self.assertFalse(self.project.exists())
        self.assertFalse(self.cover.exists())
        self.assertTrue(self.sibling.is_dir())
        self.assertTrue((self.sibling / '02_分集制作/S01E01/01_剧本/S01E01_剧本_v001.md').is_file())
        self.assertGreater(result['summary']['files'], 0)
        self.assertGreater(result['summary']['bytes'], 0)
        names = [item['name'] for item in library.list_projects()['projects']]
        self.assertEqual(names, ['保留剧目'])
        receipt = read_json(self.data / 'project-deletions.json')
        entry = receipt['deletions'][-1]
        self.assertEqual(entry['name'], '测试剧目')
        self.assertEqual(entry['episodes'], ['S01E01'])
        self.assertEqual(entry['workflowVersions'], ['v001'])
        self.assertEqual(entry['summary'], result['summary'])
        with self.assertRaises(ValueError):
            library.project(self.pid)

    def test_refuses_a_project_with_pending_publication(self):
        library = self.library()
        state = read_json(self.workflow)
        state['publication'] = {'status': 'reviewing', 'account': 'fixture'}
        atomic_json(self.workflow, state)
        with self.assertRaises(ValueError) as caught:
            library.delete_project(self.pid, '测试剧目')
        self.assertIn('待核对', str(caught.exception))
        self.assertTrue(self.project.is_dir())
        self.assertTrue(self.cover.is_file())

    def test_refuses_single_drama_workspace_root(self):
        library = Library(self.base / 'single')
        library.set_workspace(str(self.project))
        single_id = library.list_projects()['projects'][0]['id']
        with self.assertRaises(ValueError) as caught:
            library.delete_project(single_id, '测试剧目')
        self.assertIn('单剧目录', str(caught.exception))
        self.assertTrue(self.project.is_dir())


class ProjectDeleteRunnerTests(ProjectDeleteCase):
    def test_refuses_while_a_task_of_the_project_is_active(self):
        library = self.library()
        runner = WorkflowRunner(library)
        task_id = 'c' * 32
        atomic_json(self.data / 'ai-tasks' / task_id / 'task.json', {
            'id': task_id, 'projectId': self.pid, 'projectRoot': str(self.project),
            'episode': 'S01E01', 'status': 'waiting_for_input'})
        with self.assertRaises(FileExistsError):
            runner.delete_project(self.pid, '测试剧目')
        self.assertTrue(self.project.is_dir())
        self.assertTrue((self.data / 'ai-tasks' / task_id / 'task.json').is_file())

    def test_removes_finished_task_records_with_the_project(self):
        library = self.library()
        runner = WorkflowRunner(library)
        finished = 'a' * 32
        sibling_task = 'b' * 32
        atomic_json(self.data / 'ai-tasks' / finished / 'task.json', {
            'id': finished, 'projectId': self.pid, 'projectRoot': str(self.project),
            'episode': 'S01E01', 'status': 'completed'})
        (self.data / 'ai-tasks' / finished / 'events.jsonl').write_text('{}\n', encoding='utf-8')
        atomic_json(self.data / 'ai-tasks' / sibling_task / 'task.json', {
            'id': sibling_task, 'projectId': self.sibling_id, 'projectRoot': str(self.sibling),
            'episode': 'S01E01', 'status': 'completed'})
        result = runner.delete_project(self.pid, '测试剧目')
        self.assertEqual(result['tasksRemoved'], 1)
        self.assertFalse((self.data / 'ai-tasks' / finished).exists())
        self.assertTrue((self.data / 'ai-tasks' / sibling_task / 'task.json').is_file())
        self.assertFalse(self.project.exists())
        self.assertTrue(self.sibling.is_dir())


class ProjectDeleteApiTests(ProjectDeleteCase):
    def test_delete_endpoint_checks_confirm_origin_and_project_identity(self):
        app = create_app(data_dir=self.base / 'engine', configure_app=register)
        self.addCleanup(app.state.engine.close)
        client = TestClient(app, base_url='http://127.0.0.1')
        pid = next(item['id'] for item in client.put('/api/drama/workspace', json={'path': str(self.workspace)}).json()['projects']
                   if item['name'] == '测试剧目')
        url = f'/api/drama/projects/{pid}'
        self.assertEqual(client.delete(f'{url}?confirm=保留剧目').status_code, 400)
        self.assertTrue(self.project.is_dir())
        self.assertEqual(client.delete(f'{url}?confirm=测试剧目',
                                       headers={'Origin': 'https://untrusted.example'}).status_code, 403)
        self.assertTrue(self.project.is_dir())
        response = client.delete(f'{url}?confirm=测试剧目')
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertEqual(payload['deleted'], '测试剧目')
        self.assertEqual(payload['projectId'], pid)
        self.assertFalse(self.project.exists())
        self.assertEqual(client.delete(f'{url}?confirm=测试剧目').status_code, 400)
        remaining = client.get('/api/drama/workspace').json()['projects']
        self.assertEqual([item['name'] for item in remaining], ['保留剧目'])


if __name__ == '__main__':
    unittest.main()
