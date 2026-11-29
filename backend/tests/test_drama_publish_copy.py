"""视频号自动发布文案：只补空字段、按真实剧集记录生成（离线夹具）。"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from backend.app.drama import publish_copy
from backend.app.drama.library import atomic_json, stamp


class PublishCopyCase(unittest.TestCase):
    def setUp(self):
        temporary_root = Path(__file__).resolve().parents[2] / 'tmp'
        temporary_root.mkdir(exist_ok=True)
        temporary = tempfile.TemporaryDirectory(prefix='publish-copy-test-', dir=temporary_root)
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.root = self.base / 'workspace/01_剧集项目/我的同事都开挂了'
        self.episode = 'S01E11'
        self.version = 'v006'
        self.ep = self.root / '02_分集制作' / self.episode
        self.script = self.ep / '01_剧本/S01E11_剧本_v005.md'
        self.script.parent.mkdir(parents=True)
        self.script.write_text(
            '# S01E11《两个页签互相盖掉》剧本与构图执行稿 v005\n\n'
            '- 状态：draft\n\n'
            '## U01｜后保存的把前面的盖了\n\n'
            '**事故与推进**：用户两个页签同时修改同一记录，后保存的覆盖前一个版本。\n\n'
            '**周屿**：两个页签改一条，后面的把前面的盖了。\n', encoding='utf-8')
        (self.root / 'README.md').write_text('# 女同事轮流来我工位\n\n项目说明。\n', encoding='utf-8')
        self.state_path = self.ep / '06_后期工程/工作流/S01E11_工作流_v006.json'
        self.state = {
            'project': self.root.name, 'episode': self.episode, 'version': self.version,
            'status': 'edited', 'episodeTitle': '两个页签互相盖掉',
            'script': {'path': self.script.relative_to(self.root).as_posix()},
            'publishing': {'account': 'tiana16919'},
            'humanReview': {'sha256': 'a' * 64}, 'covers': {},
            'publication': {'status': 'published', 'manualConfirmation': {'platform': 'douyin', 'status': 'published',
                                                                         'confirmedAt': stamp()}},
        }
        atomic_json(self.state_path, self.state)

    def read_state(self) -> dict:
        return json.loads(self.state_path.read_text(encoding='utf-8'))

    def test_fills_title_and_description_from_episode_records(self):
        result = publish_copy.ensure_publishing_copy(self.root, self.episode, self.version, self.read_state())
        self.assertEqual(result['title'], '女同事轮流来我工位 第11集｜两个页签互相盖掉')
        self.assertIn('用户两个页签同时修改同一记录', result['description'])
        self.assertIn('《女同事轮流来我工位》第11集', result['description'])
        self.assertLessEqual(len(result['title']), publish_copy.TITLE_LIMIT)
        self.assertEqual(result['autoFilled'], ['description', 'title'])
        saved = self.read_state()
        self.assertEqual(saved['publishing']['title'], result['title'])
        self.assertEqual(saved['publishing']['description'], result['description'])
        self.assertEqual(saved['publishing']['autoCopy']['fields'], ['description', 'title'])
        # 发布文案回写不得触碰发布结果、审看记录和封面。
        self.assertEqual(saved['publication'], self.state['publication'])
        self.assertEqual(saved['humanReview'], self.state['humanReview'])
        self.assertEqual(saved['covers'], {})

    def test_never_overwrites_existing_copy(self):
        state = self.read_state()
        state['publishing'].update(title='用户已经写好的标题', description='用户已经写好的简介文案')
        atomic_json(self.state_path, state)
        result = publish_copy.ensure_publishing_copy(self.root, self.episode, self.version, state)
        self.assertEqual(result['title'], '用户已经写好的标题')
        self.assertEqual(result['description'], '用户已经写好的简介文案')
        self.assertEqual(result['autoFilled'], [])
        self.assertEqual(self.read_state()['publishing']['title'], '用户已经写好的标题')

    def test_long_hook_is_trimmed_to_publish_title_limit(self):
        state = self.read_state()
        state['episodeTitle'] = '两个页签同时修改同一条记录后保存的版本把前一次修改整个盖住' * 2
        atomic_json(self.state_path, state)
        result = publish_copy.ensure_publishing_copy(self.root, self.episode, self.version, state)
        self.assertLessEqual(len(result['title']), publish_copy.TITLE_LIMIT)
        self.assertIn('第11集', result['title'])
        self.assertTrue(result['title'].endswith('集') or '｜' in result['title'])

    def test_reuses_previous_edition_copy_when_current_is_empty(self):
        previous = {**self.state, 'version': 'v005', 'episodeTitle': '',
                    'script': {},
                    'publishing': {'title': '女同事轮流来我工位 第11集｜两个页签同时改，前面的被盖了',
                                   'description': '两个页签同时修改同一条记录，后保存的覆盖前一次修改。'}}
        atomic_json(self.ep / '06_后期工程/工作流/S01E11_工作流_v005.json', previous)
        self.script.unlink()
        state = self.read_state()
        state.pop('episodeTitle')
        state['script'] = {}
        atomic_json(self.state_path, state)
        result = publish_copy.ensure_publishing_copy(self.root, self.episode, self.version, state)
        self.assertEqual(result['title'], '女同事轮流来我工位 第11集｜两个页签同时改，前面的被盖了')
        self.assertEqual(result['description'], '两个页签同时修改同一条记录，后保存的覆盖前一次修改。')

    def test_deduplicates_series_and_episode_hook(self):
        state = self.read_state()
        state['episodeTitle'] = '女同事轮流来我工位'
        atomic_json(self.state_path, state)
        result = publish_copy.ensure_publishing_copy(self.root, self.episode, self.version, state)
        self.assertEqual(result['title'], '女同事轮流来我工位 第11集')

    def test_falls_back_to_project_folder_without_script_or_review_data(self):
        self.script.unlink()
        minimal_root = self.base / 'workspace/01_剧集项目/临时项目'
        episode = 'S01E01'
        path = minimal_root / f'02_分集制作/{episode}/06_后期工程/工作流/{episode}_工作流_v001.json'
        state = {'project': minimal_root.name, 'episode': episode, 'version': 'v001',
                 'publishing': {}, 'covers': {}}
        atomic_json(path, state)
        result = publish_copy.ensure_publishing_copy(minimal_root, episode, 'v001', state)
        self.assertEqual(result['title'], '临时项目 第1集')
        self.assertGreaterEqual(len(result['description']), 20)
        saved = json.loads(path.read_text(encoding='utf-8'))
        self.assertEqual(saved['publishing']['title'], '临时项目 第1集')

    def test_identity_mismatch_is_not_written(self):
        other = self.base / 'workspace/01_剧集项目/其他项目'
        result = publish_copy.ensure_publishing_copy(other, self.episode, self.version, self.read_state())
        self.assertTrue(result['title'])
        self.assertEqual(result['autoFilled'], [])
        self.assertNotIn('title', self.read_state()['publishing'])


if __name__ == '__main__':
    unittest.main()