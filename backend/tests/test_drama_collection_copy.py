"""Project-level Douyin collection descriptions assembled from local copy."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from backend.app.drama import collection_copy
from backend.app.drama.api import register
from backend.app.drama.library import Library
from backend.app.drama.runner import WorkflowRunner
from backend.app.standalone.api import create_app


class CollectionCopyCase(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='collection-copy-')
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.workspace = self.base / 'workspace'
        self.project = self.workspace / '01_剧集项目/测试剧目'
        (self.project / '02_分集制作').mkdir(parents=True)
        self.library = Library(self.base / 'data')
        self.pid = self.library.set_workspace(str(self.workspace))['projects'][0]['id']
        self.runner = WorkflowRunner(self.library)

    def _script(self, episode: str, text: str, version: str = 'v001') -> Path:
        path = self.project / f'02_分集制作/{episode}/01_剧本/{episode}_剧本_{version}.md'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
        return path

    def _workflow(self, episode: str, version: str, publishing: dict, episode_title: str = '') -> Path:
        path = self.project / f'02_分集制作/{episode}/06_后期工程/工作流/{episode}_工作流_{version}.json'
        path.parent.mkdir(parents=True, exist_ok=True)
        body = {'schemaVersion': 1, 'project': '测试剧目', 'episode': episode, 'version': version,
                'episodeTitle': episode_title, 'publishing': publishing}
        path.write_text(json.dumps(body, ensure_ascii=False), encoding='utf-8')
        return path

    def _publishing(self, title: str, description: str, tags: list[str], collection: str = '女同事轮流来我工位') -> dict:
        return {'account': 'tiana16919', 'title': title, 'description': description, 'tags': tags,
                'collection': {'mode': 'name', 'name': collection}}

    def _seed_published_project(self):
        self._script('S01E01', '# S01E01《改个按钮颜色》技术剧情对白重写稿 v001\n\n- 人物：周屿（前端开发）；唐予宁（订单后端）。\n')
        self._script('S01E02', '# S01E02《刚报两小时》技术剧情对白重写稿 v001\n\n- 人物：周屿（前端开发）；唐予宁（订单后端）。\n')
        self._script('S01E03', '# S01E03《最新的坑》技术剧情对白重写稿 v001\n\n- 人物：周屿（前端开发）；唐予宁（订单后端）。\n')
        self._workflow('S01E01', 'v001', self._publishing(
            '女同事轮流来我工位 第1集｜改个按钮颜色，老板又加十二页',
            '王秀兰只让周屿改个按钮颜色，他却让AI顺便优化了整页。', ['女同事轮流来我工位', '程序员', '职场轻喜剧'],
        ), episode_title='改个按钮颜色，老板又加十二页')
        # The newest version only records the account; the copy still lives in v015.
        self._workflow('S01E02', 'v016', {'account': 'tiana16919', 'collection': {'mode': 'name', 'name': '女同事轮流来我工位'}})
        self._workflow('S01E02', 'v015', self._publishing(
            '女同事轮流来我工位 第2集｜刚报两小时，额度就没了',
            '二十个页面刚报两小时，Codex周额度就用完了。 #程序员 #职场日常',
            ['女同事轮流来我工位', '程序员', '职场日常'],
        ), episode_title='刚报两小时，额度就没了')
        self._workflow('S01E03', 'v001', {'account': 'tiana16919'})

    def test_context_uses_real_publishing_copy_and_never_writes(self):
        self._seed_published_project()
        before = sorted(path.relative_to(self.project).as_posix()
                        for path in self.project.rglob('*') if path.is_file())
        context = self.runner.collection_copy_context(self.pid)
        after = sorted(path.relative_to(self.project).as_posix()
                       for path in self.project.rglob('*') if path.is_file())
        self.assertEqual(before, after)

        self.assertEqual(context['projectName'], '测试剧目')
        self.assertEqual(context['collectionName'], '女同事轮流来我工位')
        self.assertEqual(context['collectionNameSource'], 'workflow')
        self.assertEqual(context['episodes'], {'total': 3, 'withCopy': 2, 'latest': 'S01E03'})
        self.assertEqual(context['workflowCount'], 3)
        self.assertEqual(context['characters'], ['周屿', '唐予宁'])
        self.assertIn('程序员', context['genre'])
        self.assertIn('职场', context['genre'])
        self.assertIn('轻喜剧', context['genre'])
        self.assertEqual(context['hooks'][0], {'episode': 'S01E02', 'text': '刚报两小时，额度就没了'})
        self.assertEqual(context['hooks'][1], {'episode': 'S01E01', 'text': '改个按钮颜色，老板又加十二页'})
        self.assertIn('程序员', context['tags'])
        self.assertIn('职场日常', context['tags'])

        description = context['description']
        self.assertTrue(description.startswith('《女同事轮流来我工位》｜程序员职场轻喜剧'))
        self.assertIn('刚报两小时，额度就没了', description)
        self.assertIn('全剧共 3 集，周屿、唐予宁的职场日常', description)
        self.assertIn('#女同事轮流来我工位', description)
        self.assertIn('#程序员', description)
        self.assertLessEqual(len(description.splitlines()), 4)

    def test_generate_accepts_a_manual_collection_name_and_rotates_hooks(self):
        self._seed_published_project()
        first = self.runner.generate_collection_copy(self.pid, {'collectionName': '', 'variant': 0})
        manual = self.runner.generate_collection_copy(self.pid, {'collectionName': '程序员生存指南', 'variant': 0})
        rotated = self.runner.generate_collection_copy(self.pid, {'collectionName': '程序员生存指南', 'variant': 1})
        self.assertTrue(manual['description'].startswith('《程序员生存指南》'))
        self.assertEqual(manual['collectionNameSource'], 'manual')
        self.assertIn('#程序员生存指南', manual['description'])
        self.assertNotEqual(first['description'].splitlines()[1], rotated['description'].splitlines()[1])

    def test_falls_back_to_the_newest_script_when_nothing_was_published(self):
        self._script('S01E01', '# S01E01《雨夜重逢》技术剧情对白重写稿 v001\n\n- 人物：周野（书店老板）；林晚（插画师）。\n')
        context = self.runner.collection_copy_context(self.pid)
        self.assertEqual(context['collectionName'], '测试剧目')
        self.assertEqual(context['collectionNameSource'], 'project')
        self.assertEqual(context['episodes']['withCopy'], 0)
        self.assertEqual(context['hooks'], [{'episode': 'S01E01', 'text': '雨夜重逢'}])
        self.assertTrue(context['description'].startswith('《测试剧目》'))
        self.assertIn('雨夜重逢', context['description'])
        self.assertIn('周野、林晚', context['description'])
        self.assertIn('#测试剧目', context['description'])
        self.assertIn('#漫剧', context['description'])

    def test_rejects_unknown_projects_and_overlong_names(self):
        with self.assertRaises(ValueError):
            self.runner.collection_copy_context('missing')
        with self.assertRaises(ValueError):
            self.runner.generate_collection_copy(self.pid, {'collectionName': '长' * (collection_copy.COLLECTION_LIMIT + 1)})

    def test_description_trims_description_hashtags_and_book_title_prefix(self):
        self.assertEqual(collection_copy._strip_hashtags('正文。 #程序员 #职场日常'), '正文。')
        self.assertEqual(collection_copy._hook_from_title(
            '《女同事轮流来我工位》第4集：一百张券，人人有份？', '女同事轮流来我工位'), '一百张券，人人有份？')
        self.assertEqual(collection_copy._hook_from_description(
            '《女同事轮流来我工位》第4集｜推送准备发给十万人，奖池却只有一百张券。 #程序员', '女同事轮流来我工位'),
            '推送准备发给十万人，奖池却只有一百张券。')


class CollectionCopyApiCase(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='collection-copy-api-')
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.workspace = self.base / 'workspace'
        self.project = self.workspace / '01_剧集项目/测试剧目'
        workflow = self.project / '02_分集制作/S01E01/06_后期工程/工作流/S01E01_工作流_v001.json'
        workflow.parent.mkdir(parents=True)
        workflow.write_text(json.dumps({'episodeTitle': '改个按钮颜色', 'publishing': {
            'title': '第1集｜改个按钮颜色', 'description': '只改一个按钮，整页都要跟着调。',
            'tags': ['程序员', '职场日常'], 'collection': {'mode': 'name', 'name': '工位日常'}},
        }, ensure_ascii=False), encoding='utf-8')
        app = create_app(data_dir=self.base / 'data', configure_app=register)
        self.addCleanup(app.state.engine.close)
        self.client = TestClient(app, base_url='http://127.0.0.1')
        self.pid = app.state.drama_library.set_workspace(str(self.workspace))['projects'][0]['id']

    def test_routes_return_a_draft_and_regenerate_with_the_edited_name(self):
        response = self.client.get(f'/api/drama/projects/{self.pid}/collection-copy')
        self.assertEqual(response.status_code, 200)
        draft = response.json()
        self.assertEqual(draft['collectionName'], '工位日常')
        self.assertTrue(draft['description'].startswith('《工位日常》'))

        response = self.client.post(f'/api/drama/projects/{self.pid}/collection-copy',
                                    json={'collectionName': '我的工位日常', 'variant': 1})
        self.assertEqual(response.status_code, 200)
        regenerated = response.json()
        self.assertEqual(regenerated['collectionNameSource'], 'manual')
        self.assertTrue(regenerated['description'].startswith('《我的工位日常》'))

    def test_overlong_names_are_rejected_before_touching_the_project(self):
        response = self.client.post(f'/api/drama/projects/{self.pid}/collection-copy',
                                    json={'collectionName': '长' * 41, 'variant': 0})
        self.assertEqual(response.status_code, 422)
        response = self.client.get('/api/drama/projects/missing/collection-copy')
        self.assertEqual(response.status_code, 400)
