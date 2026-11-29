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


class ProjectRenameCase(unittest.TestCase):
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
                'publishing': {'collection': {'name': project.name}}, 'covers': {}, 'options': {}})
            atomic_json(episode / '06_后期工程/选片/S01E01_选片.json',
                        {'revision': 0, 'project': project.name, 'items': [], 'edits': {}})
            atomic_json(project / '00_项目管理/成片保留记录.json', {'episodes': {
                'S01E01': {'path': '03_交付成片/S01E01/S01E01_成片_v001.mp4', 'version': 'v001'}}})
            atomic_json(project / '00_项目管理/本地工作流配置.json', {
                'project': project.name, 'publishing': {'localCooldown': {'enabled': False}}})
        self.workflow = self.project / '02_分集制作/S01E01/06_后期工程/工作流/S01E01_工作流_v001.json'
        self.selection = self.project / '02_分集制作/S01E01/06_后期工程/选片/S01E01_选片.json'
        self.profile = self.project / '00_项目管理/本地工作流配置.json'

    def library(self) -> Library:
        library = Library(self.data)
        projects = library.set_workspace(str(self.workspace))['projects']
        self.pid = next(item['id'] for item in projects if item['name'] == '测试剧目')
        self.sibling_id = next(item['id'] for item in projects if item['name'] == '保留剧目')
        return library

    def renamed_workflow(self, name: str = '测试剧目') -> Path:
        return self.workspace / '01_剧集项目' / name / '02_分集制作/S01E01/06_后期工程/工作流/S01E01_工作流_v001.json'


class ProjectRenameTests(ProjectRenameCase):
    def test_renames_the_directory_and_syncs_live_records(self):
        library = self.library()
        result = library.rename_project(self.pid, ' 新剧目名称 ')
        self.assertEqual(result['oldName'], '测试剧目')
        self.assertEqual(result['name'], '新剧目名称')
        self.assertEqual(set(result['recordsUpdated']),
                         {'02_分集制作/S01E01/06_后期工程/工作流/S01E01_工作流_v001.json',
                          '02_分集制作/S01E01/06_后期工程/选片/S01E01_选片.json',
                          '00_项目管理/本地工作流配置.json'})
        self.assertFalse(self.project.exists())
        renamed = self.workspace / '01_剧集项目/新剧目名称'
        self.assertTrue(renamed.is_dir())
        workflow_data = read_json(renamed / '02_分集制作/S01E01/06_后期工程/工作流/S01E01_工作流_v001.json', {})
        self.assertEqual(workflow_data['project'], '新剧目名称')
        self.assertEqual(workflow_data['publishing']['collection']['name'], '新剧目名称')
        self.assertEqual(read_json(renamed / '02_分集制作/S01E01/06_后期工程/选片/S01E01_选片.json', {})['project'],
                         '新剧目名称')
        self.assertEqual(read_json(renamed / '00_项目管理/本地工作流配置.json', {})['project'], '新剧目名称')
        receipt = read_json(renamed / '00_项目管理/剧目重命名记录.json', {})
        self.assertEqual(receipt['renames'][0]['from'], '测试剧目')
        self.assertEqual(receipt['renames'][0]['to'], '新剧目名称')
        self.assertNotEqual(result['projectId'], self.pid)
        self.assertEqual(library.project(result['projectId']), renamed)
        with self.assertRaises(ValueError):
            library.project(self.pid)
        detail = library.project_detail(result['projectId'])
        self.assertEqual(detail['name'], '新剧目名称')

    def test_keeps_workflow_ownership_checks_passing_after_rename(self):
        library = self.library()
        result = library.rename_project(self.pid, '新剧目名称')
        detail = library.episode(result['projectId'], 'S01E01')
        self.assertEqual(detail['projectName'], '新剧目名称')
        self.assertEqual(detail['workflows'][0]['reviewReason'], '')
        self.assertEqual(detail['selection']['project'], '新剧目名称')

    def test_rewrites_receipt_project_fields_for_publishing_recovery(self):
        library = self.library()
        receipt = self.project / '02_分集制作/S01E01/07_质检/抖音发布/S01E01_发布回执_v001.json'
        receipt.parent.mkdir(parents=True)
        atomic_json(receipt, {'project': '测试剧目', 'episode': 'S01E01', 'version': 'v001',
                              'status': 'publishing', 'method': 'browser', 'phase': 'prepared',
                              'publishClicked': False, 'publishClickCount': 0})
        result = library.rename_project(self.pid, '新剧目名称')
        self.assertIn('02_分集制作/S01E01/07_质检/抖音发布/S01E01_发布回执_v001.json',
                      result['recordsUpdated'])
        renamed_receipt = (self.workspace / '01_剧集项目/新剧目名称'
                           / '02_分集制作/S01E01/07_质检/抖音发布/S01E01_发布回执_v001.json')
        self.assertEqual(read_json(renamed_receipt, {})['project'], '新剧目名称')

    def test_allows_a_case_only_rename_to_match_the_douyin_collection(self):
        library = self.library()
        first = library.rename_project(self.pid, 'Vibe知识大赏')
        second = library.rename_project(first['projectId'], 'vibe知识大赏')
        renamed = self.workspace / '01_剧集项目/vibe知识大赏'
        self.assertTrue(renamed.is_dir())
        self.assertEqual(second['name'], 'vibe知识大赏')
        self.assertEqual(read_json(self.renamed_workflow('vibe知识大赏'), {})['project'], 'vibe知识大赏')
        receipt = read_json(renamed / '00_项目管理/剧目重命名记录.json', {})
        self.assertEqual([item['from'] for item in receipt['renames']], ['测试剧目', 'Vibe知识大赏'])

    def test_rejects_invalid_names_conflicts_and_single_drama_mode(self):
        library = self.library()
        for bad in ('', 'x' * 81, '含/分隔', '含\\分隔', '测试剧目.', '测试剧目 '):
            with self.assertRaises(ValueError):
                library.rename_project(self.pid, bad)
        with self.assertRaises(ValueError) as caught:
            library.rename_project(self.pid, '测试剧目')
        self.assertIn('相同', str(caught.exception))
        with self.assertRaises(ValueError) as caught:
            library.rename_project(self.pid, '保留剧目')
        self.assertIn('同名剧目已存在', str(caught.exception))
        self.assertTrue(self.project.is_dir())
        single = self.base / '单剧'
        (single / '02_分集制作/S01E01').mkdir(parents=True)
        (single / 'README.md').write_text('# 单剧', encoding='utf-8')
        (single / '00_项目管理').mkdir()
        single_library = Library(self.data)
        projects = single_library.set_workspace(str(single))['projects']
        with self.assertRaises(ValueError) as caught:
            single_library.rename_project(projects[0]['id'], '另一个名字')
        self.assertIn('单剧目录', str(caught.exception))

    def test_keeps_sibling_projects_untouched(self):
        library = self.library()
        library.rename_project(self.pid, '新剧目名称')
        sibling_workflow = self.sibling / '02_分集制作/S01E01/06_后期工程/工作流/S01E01_工作流_v001.json'
        self.assertEqual(read_json(sibling_workflow, {})['project'], '保留剧目')
        ledger = read_json(self.sibling / '00_项目管理/成片保留记录.json', {})
        self.assertEqual(list(ledger['episodes']), ['S01E01'])


class ProjectRenameRunnerTests(ProjectRenameCase):
    def test_refuses_while_a_task_of_the_project_is_active(self):
        library = self.library()
        runner = WorkflowRunner(library)
        task_id = 'c' * 32
        atomic_json(self.data / 'ai-tasks' / task_id / 'task.json', {
            'id': task_id, 'projectId': self.pid, 'projectName': '测试剧目',
            'projectRoot': str(self.project), 'episode': 'S01E01', 'status': 'waiting_for_input'})
        with self.assertRaises(FileExistsError):
            runner.rename_project(self.pid, '新剧目名称')
        self.assertTrue(self.project.is_dir())
        record = read_json(self.data / 'ai-tasks' / task_id / 'task.json', {})
        self.assertEqual(record['projectId'], self.pid)
        self.assertEqual(record['projectName'], '测试剧目')

    def test_repoints_finished_task_records_after_rename(self):
        library = self.library()
        runner = WorkflowRunner(library)
        finished = 'a' * 32
        sibling_task = 'b' * 32
        atomic_json(self.data / 'ai-tasks' / finished / 'task.json', {
            'id': finished, 'projectId': self.pid, 'projectName': '测试剧目',
            'projectRoot': str(self.project), 'episode': 'S01E01', 'status': 'completed'})
        atomic_json(self.data / 'ai-tasks' / sibling_task / 'task.json', {
            'id': sibling_task, 'projectId': self.sibling_id, 'projectName': '保留剧目',
            'projectRoot': str(self.sibling), 'episode': 'S01E01', 'status': 'completed'})
        result = runner.rename_project(self.pid, '新剧目名称')
        self.assertEqual(result['tasksUpdated'], [finished])
        record = read_json(self.data / 'ai-tasks' / finished / 'task.json', {})
        self.assertEqual(record['projectId'], result['projectId'])
        self.assertEqual(record['projectName'], '新剧目名称')
        self.assertEqual(Path(record['projectRoot']), self.workspace / '01_剧集项目/新剧目名称')
        sibling_record = read_json(self.data / 'ai-tasks' / sibling_task / 'task.json', {})
        self.assertEqual(sibling_record['projectName'], '保留剧目')
        # 旧任务按新归属仍然可续跑、可清理。
        self.assertTrue(runner._task_belongs_to(record, result['projectId'], Path(record['projectRoot'])))
        self.assertEqual(runner._purge_project_tasks(Path(record['projectRoot']), result['projectId']), (1, []))


class ProjectRenameApiTests(ProjectRenameCase):
    def test_rename_endpoint_returns_the_new_project_identity(self):
        app = create_app(data_dir=self.base / 'engine', configure_app=register)
        self.addCleanup(app.state.engine.close)
        client = TestClient(app, base_url='http://127.0.0.1')
        client.put('/api/drama/workspace', json={'path': str(self.workspace)})
        pid = next(item['id'] for item in client.get('/api/drama/workspace').json()['projects']
                   if item['name'] == '测试剧目')
        response = client.post(f'/api/drama/projects/{pid}/rename', json={'name': '新剧目名称'})
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body['name'], '新剧目名称')
        self.assertNotEqual(body['projectId'], pid)
        self.assertFalse(self.project.exists())
        listing = client.get('/api/drama/workspace').json()
        self.assertEqual([item['name'] for item in listing['projects']], ['保留剧目', '新剧目名称'])

    def test_rename_endpoint_rejects_invalid_payloads(self):
        app = create_app(data_dir=self.base / 'engine', configure_app=register)
        self.addCleanup(app.state.engine.close)
        client = TestClient(app, base_url='http://127.0.0.1')
        client.put('/api/drama/workspace', json={'path': str(self.workspace)})
        pid = next(item['id'] for item in client.get('/api/drama/workspace').json()['projects']
                   if item['name'] == '测试剧目')
        for payload in ({}, {'name': ''}, {'name': '含/分隔'}, {'name': 'x' * 81}):
            response = client.post(f'/api/drama/projects/{pid}/rename', json=payload)
            self.assertIn(response.status_code, (400, 422), payload)
        self.assertTrue(self.project.is_dir())


if __name__ == '__main__':
    unittest.main()
