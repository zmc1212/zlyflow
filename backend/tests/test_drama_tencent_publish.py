"""视频号发布通道：平台隔离守卫、SAU 调用与回执（离线夹具，不访问网络、不真实发布）。"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from backend.app.drama import tencent_publish
from backend.app.drama.api import register
from backend.app.drama.library import Library, atomic_json, digest, stamp
from backend.app.drama.runner import WorkflowRunner
from backend.app.standalone.api import create_app


def fake_run(returncode=0, stdout='', stderr=''):
    def run(command, **kwargs):
        return subprocess.CompletedProcess(command, returncode, stdout=stdout, stderr=stderr)
    return run


class TencentPublishCase(unittest.TestCase):
    """抖音已发布的工作流（status=published）必须仍能发视频号，且抖音字段不被触碰。"""

    def setUp(self):
        temporary_root = Path(__file__).resolve().parents[2] / 'tmp'
        temporary_root.mkdir(exist_ok=True)
        temporary = tempfile.TemporaryDirectory(prefix='tencent-publish-test-', dir=temporary_root)
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.root = self.base / 'workspace/01_剧集项目/视频号发布夹具'
        self.episode = 'S01E01'
        self.ep = self.root / '02_分集制作' / self.episode
        self.ep.mkdir(parents=True)
        self.final = self.root / '03_交付成片/S01E01/S01E01_成片_v001.mp4'
        self.final.parent.mkdir(parents=True)
        self.final.write_bytes(b'tencent publish fixture final')
        info = self.final.stat()
        self.cover_dir = self.ep / '04_生成素材/图片/封面/v001'
        self.cover_dir.mkdir(parents=True)
        self.cover_landscape = self.cover_dir / 'S01E01_封面_横版_4x3_v001.png'
        self.cover_portrait = self.cover_dir / 'S01E01_封面_竖版_3x4_v001.png'
        Image.new('RGB', (40, 30)).save(self.cover_landscape)
        Image.new('RGB', (30, 40)).save(self.cover_portrait)
        self.sau = self.base / 'sau-fixture'
        (self.sau / '.venv/Scripts').mkdir(parents=True)
        (self.sau / 'sau_cli.py').write_text('# offline fixture', encoding='utf-8')
        self.fake_python = self.sau / '.venv/Scripts/python.exe'
        self.fake_python.write_text('', encoding='utf-8')
        self.state_path = self.ep / '06_后期工程/工作流/S01E01_工作流_v001.json'
        self.state = {
            'project': self.root.name, 'episode': self.episode, 'version': 'v001',
            'status': 'published',
            'finalVideo': {'path': self.final.relative_to(self.root).as_posix(),
                           'sha256': digest(self.final), 'durationSeconds': 45.25,
                           'sizeBytes': info.st_size},
            'publishing': {'account': 'douyin-account', 'title': '视频号测试标题',
                           'description': '测试简介文案', 'tags': ['话题A', '话题B'],
                           'declaration': '内容由AI生成'},
            'covers': {'landscape': {'path': '02_分集制作/S01E01/04_生成素材/图片/封面/v001/S01E01_封面_横版_4x3_v001.png',
                                     'sha256': '', 'ratio': '4:3'},
                       'portrait': {'path': '02_分集制作/S01E01/04_生成素材/图片/封面/v001/S01E01_封面_竖版_3x4_v001.png',
                                    'sha256': '', 'ratio': '3:4'}},
            'publication': {'status': 'published',
                            'manualConfirmation': {'platform': 'douyin', 'status': 'published',
                                                   'confirmedAt': stamp()}},
            'humanReview': {'source': 'manager_user', 'reviewedAt': stamp(), 'version': 'v001',
                            'path': self.final.relative_to(self.root).as_posix(),
                            'sha256': digest(self.final), 'size': info.st_size,
                            'mtimeNs': info.st_mtime_ns},
            'integrations': {'publisherRoot': str(self.sau)},
        }
        atomic_json(self.state_path, self.state)
        self.library = Library(self.base / 'data')
        self.pid = self.library.set_workspace(str(self.base / 'workspace'))['projects'][0]['id']
        self.runner = WorkflowRunner(self.library)
        self.addCleanup(tencent_publish._LOGIN_PROCS.clear)

    def final_item(self):
        detail = self.library.episode(self.pid, self.episode)
        return next(item for item in detail['videos'] if item['kind'] == 'final')

    def rewrite_state(self, **changes):
        atomic_json(self.state_path, {**json.loads(self.state_path.read_text(encoding='utf-8')), **changes})

    def current_tencent(self):
        return (json.loads(self.state_path.read_text(encoding='utf-8')).get('channels') or {}).get('tencent') or {}

    def wait_tencent(self, timeout=8.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            record = self.current_tencent()
            if record and record.get('status') != 'publishing':
                return record
            time.sleep(0.05)
        self.fail('视频号发布未在预期时间内结束')

    def publish_once(self, *, returncode=0, stdout='🥳 视频发布成功', stderr='', draft=False, headed=True,
                     cover_source='local'):
        with patch('backend.app.drama.tencent_publish.subprocess.run',
                   side_effect=fake_run(returncode, stdout, stderr)) as mock_run:
            self.runner.publish_final_to_tencent(self.pid, self.episode, self.final_item()['id'],
                                                 digest(self.final), draft=draft, headed=headed,
                                                 cover_source=cover_source)
            record = self.wait_tencent()
        return record, mock_run

    def test_douyin_published_version_publishes_to_tencent(self):
        record, mock_run = self.publish_once()
        self.assertEqual(record['status'], 'published')
        self.assertEqual(record['mode'], 'publish')
        self.assertEqual(record['account'], 'wechat_channels')
        command = mock_run.call_args[0][0]
        self.assertEqual(command[command.index('--account') + 1], 'wechat_channels')
        self.assertEqual(command[command.index('--title') + 1], '视频号测试标题')
        self.assertEqual(command[command.index('--tags') + 1], '话题A,话题B')
        self.assertEqual(command[command.index('--thumbnail-landscape') + 1], str(self.cover_landscape))
        self.assertEqual(command[command.index('--thumbnail-portrait') + 1], str(self.cover_portrait))
        self.assertIn('--headed', command)
        self.assertNotIn('--draft', command)
        self.assertIn(str(self.final), command)
        data = json.loads(self.state_path.read_text(encoding='utf-8'))
        self.assertEqual(data['status'], 'published')
        self.assertEqual(data['publication']['status'], 'published')
        self.assertEqual(data['publication']['manualConfirmation']['platform'], 'douyin')
        self.assertEqual(data['humanReview']['sha256'], digest(self.final))
        receipt_dir = self.root / '02_分集制作/S01E01/07_质检/视频号发布'
        receipts = list(receipt_dir.glob('S01E01_视频号发布记录_*.json'))
        self.assertEqual(len(receipts), 1)
        receipt = json.loads(receipts[0].read_text(encoding='utf-8'))
        self.assertEqual(receipt['status'], 'published')
        self.assertEqual(receipt['platform'], 'tencent')
        self.assertEqual(receipt['finalVideoSha256'], digest(self.final))
        self.assertTrue((self.root / receipt['log']).is_file())
        self.assertEqual(record['receipt'], receipts[0].relative_to(self.root).as_posix())

    def test_missing_title_is_generated_instead_of_blocking_publish(self):
        state = json.loads(self.state_path.read_text(encoding='utf-8'))
        state['publishing']['title'] = ''
        atomic_json(self.state_path, state)
        record, mock_run = self.publish_once()
        self.assertEqual(record['status'], 'published')
        self.assertEqual(record['copyAutoFilled'], ['title'])
        command = mock_run.call_args[0][0]
        self.assertEqual(command[command.index('--title') + 1], '视频号发布夹具 第1集')
        saved = json.loads(self.state_path.read_text(encoding='utf-8'))
        self.assertEqual(saved['publishing']['title'], '视频号发布夹具 第1集')
        self.assertEqual(saved['publishing']['autoCopy']['fields'], ['title'])

    def test_duplicate_tencent_publish_blocked(self):
        self.publish_once()
        with patch('backend.app.drama.tencent_publish.subprocess.run') as mock_run, \
                self.assertRaisesRegex(ValueError, '已发布过视频号'):
            self.runner.publish_final_to_tencent(self.pid, self.episode, self.final_item()['id'],
                                                 digest(self.final))
        mock_run.assert_not_called()

    def test_unreviewed_version_rejected(self):
        self.rewrite_state(humanReview={})
        with patch('backend.app.drama.tencent_publish.subprocess.run') as mock_run, \
                self.assertRaisesRegex(ValueError, '标记已审'):
            self.runner.publish_final_to_tencent(self.pid, self.episode, self.final_item()['id'],
                                                 digest(self.final))
        mock_run.assert_not_called()

    def test_draft_mode_records_draft_saved(self):
        record, mock_run = self.publish_once(draft=True, stdout='🥳 视频草稿保存成功')
        self.assertEqual(record['status'], 'draft_saved')
        self.assertIn('--draft', mock_run.call_args[0][0])

    def test_headless_mode_explicit(self):
        record, mock_run = self.publish_once(headed=False)
        self.assertEqual(record['status'], 'published')
        command = mock_run.call_args[0][0]
        self.assertIn('--headless', command)
        self.assertNotIn('--headed', command)

    def test_missing_covers_skip_thumbnails(self):
        self.rewrite_state(covers={})
        record, mock_run = self.publish_once()
        self.assertEqual(record['status'], 'published')
        command = mock_run.call_args[0][0]
        self.assertNotIn('--thumbnail-landscape', command)
        self.assertNotIn('--thumbnail-portrait', command)
        # 本地封面模式：缺失时尝试 AI 生成；生图不可用（未配置）不阻塞发布，改用平台自动选帧
        self.assertIn('AI 封面生成未完成', record.get('coverWarning') or '')

    def test_wrong_ratio_cover_skipped(self):
        Image.new('RGB', (40, 40)).save(self.cover_dir / 'S01E01_封面_误比例_v001.png')
        self.rewrite_state(covers={'landscape': {'path': '02_分集制作/S01E01/04_生成素材/图片/封面/v001/S01E01_封面_误比例_v001.png',
                                                 'ratio': '4:3'},
                                   'portrait': {'path': '02_分集制作/S01E01/04_生成素材/图片/封面/v001/S01E01_封面_竖版_3x4_v001.png',
                                                'ratio': '3:4'}})
        record, mock_run = self.publish_once()
        self.assertEqual(record['status'], 'published')
        command = mock_run.call_args[0][0]
        self.assertNotIn('--thumbnail-landscape', command)
        self.assertIn('--thumbnail-portrait', command)
        # 比例不符的横版被跳过后，本地封面模式尝试生成，但夹具简介过短无法生成，降级为平台选帧
        self.assertIn('AI 封面生成未完成', record.get('coverWarning') or '')

    def test_local_cover_source_generates_and_attaches(self):
        self.rewrite_state(covers={}, publishing={'account': 'douyin-account', 'title': '视频号测试标题',
                                                  'description': '这是一段足够长的测试简介文案，用于驱动 AI 封面自动生成流程',
                                                  'tags': ['话题A'], 'declaration': '内容由AI生成'})
        generated = {'landscape': {'path': str(self.cover_landscape), 'sha256': 'x'},
                     'portrait': {'path': str(self.cover_portrait), 'sha256': 'y'}}
        with patch('backend.app.drama.cover_image.generate_pair', return_value=generated) as gen, \
                patch('backend.app.drama.cover_image.availability', return_value=(True, '')) as avail, \
                patch('backend.app.drama.cover_generation.register_covers') as reg, \
                patch('backend.app.drama.tencent_publish.subprocess.run',
                      side_effect=fake_run(0, 'ok')) as mock_run:
            self.runner.publish_final_to_tencent(self.pid, self.episode, self.final_item()['id'],
                                                 digest(self.final))
            record = self.wait_tencent()
        self.assertEqual(record['status'], 'published')
        self.assertEqual(record.get('coverWarning') or '', '')
        command = mock_run.call_args[0][0]
        self.assertEqual(command[command.index('--thumbnail-landscape') + 1], str(self.cover_landscape))
        self.assertEqual(command[command.index('--thumbnail-portrait') + 1], str(self.cover_portrait))
        gen.assert_called_once()
        reg.assert_called_once()

    def test_douyin_recommended_skips_generation_for_tencent(self):
        self.rewrite_state(covers={})
        with patch('backend.app.drama.cover_image.generate_pair') as gen:
            record, mock_run = self.publish_once(cover_source='douyin_recommended')
        self.assertEqual(record['status'], 'published')
        command = mock_run.call_args[0][0]
        self.assertNotIn('--thumbnail-landscape', command)
        self.assertNotIn('--thumbnail-portrait', command)
        self.assertEqual(record.get('coverWarning') or '', '')
        gen.assert_not_called()

    def test_sau_failure_records_failed_and_allows_retry(self):
        record, mock_run = self.publish_once(returncode=1, stderr='cookie文件不存在或已失效')
        self.assertEqual(record['status'], 'failed')
        self.assertIn('cookie', record['lastError'])
        receipt_dir = self.root / '02_分集制作/S01E01/07_质检/视频号发布'
        self.assertEqual(len(list(receipt_dir.glob('S01E01_视频号发布记录_*.json'))), 1)
        record, _ = self.publish_once()
        self.assertEqual(record['status'], 'published')
        self.assertEqual(len(list(receipt_dir.glob('S01E01_视频号发布记录_*.json'))), 2)
        self.assertIn('--tags', mock_run.call_args[0][0])

    def test_missing_sau_tool_rejected(self):
        self.rewrite_state(integrations={'publisherRoot': str(self.base / 'no-sau')})
        with patch('backend.app.drama.tencent_publish.subprocess.run') as mock_run, \
                self.assertRaisesRegex(ValueError, 'social-auto-upload'):
            self.runner.publish_final_to_tencent(self.pid, self.episode, self.final_item()['id'],
                                                 digest(self.final))
        mock_run.assert_not_called()

    def test_settings_publisher_root_fallback(self):
        self.rewrite_state(integrations={})
        self.runner.save_settings({'tencentPublisherRoot': str(self.sau)})
        record, _ = self.publish_once()
        self.assertEqual(record['status'], 'published')

    def test_search_up_discovers_workspace_tools(self):
        """同一资料库下多剧共用：剧目根向上找到 workspace/tools/social-auto-upload 即可用。"""
        tools = self.base / 'workspace' / 'tools' / 'social-auto-upload'
        (tools / '.venv/Scripts').mkdir(parents=True)
        (tools / 'sau_cli.py').write_text('# fixture', encoding='utf-8')
        (tools / '.venv/Scripts/python.exe').write_text('', encoding='utf-8')
        self.rewrite_state(integrations={})
        record, mock_run = self.publish_once()
        self.assertEqual(record['status'], 'published')
        command = mock_run.call_args[0][0]
        self.assertIn(str(tools / 'sau_cli.py'), command)

    def test_status_check_parses_cookie_validity(self):
        with patch('backend.app.drama.tencent_publish.subprocess.run', side_effect=fake_run(0, 'valid')):
            status = self.runner.tencent_channel_status(self.pid, self.episode, self.final_item()['id'],
                                                        check=True)
        self.assertTrue(status['sauReady'])
        self.assertTrue(status['cookieValid'])
        self.assertEqual(status['record'], {})

    def test_api_routes_for_tencent_publish_and_login(self):
        app = create_app(data_dir=self.base / 'api-data', configure_app=register)
        self.addCleanup(app.state.engine.close)
        from fastapi.testclient import TestClient
        client = TestClient(app, base_url='http://127.0.0.1')
        client.put('/api/drama/workspace', json={'path': str(self.base / 'workspace')})
        base = f'/api/drama/projects/{self.pid}/episodes/{self.episode}'
        detail = client.get(base).json()
        item = next(current for current in detail['videos'] if current['kind'] == 'final')
        path = base + f"/finals/{item['id']}"
        status = client.get(path + '/tencent-status', params={'account': 'wechat_channels'})
        self.assertEqual(status.status_code, 200, status.text)
        self.assertTrue(status.json()['sauReady'])
        self.assertEqual(status.json()['record'], {})
        settings_put = client.put('/api/drama/ai/settings', json={'tencentPublisherRoot': str(self.sau)})
        self.assertEqual(settings_put.status_code, 200, settings_put.text)
        self.assertEqual(settings_put.json().get('tencentPublisherRoot'), str(self.sau))
        with patch('backend.app.drama.tencent_publish.subprocess.run', side_effect=fake_run(0, 'ok')):
            self.assertEqual(client.post(path + '/publish-tencent',
                                         json={'sha256': item['sha256']}).status_code, 201)
            record = self.wait_tencent()
        self.assertEqual(record['status'], 'published')
        self.assertEqual(client.post(path + '/publish-tencent',
                                     json={'sha256': item['sha256']}).status_code, 400)
        with patch('backend.app.drama.tencent_publish.subprocess.Popen') as popen:
            popen.return_value.poll.return_value = None
            login = client.post(path + '/tencent-login', json={'account': 'wechat_channels'})
            self.assertEqual(login.status_code, 200, login.text)
            self.assertTrue(login.json()['running'])
            poll = client.get(path + '/tencent-status', params={'check': False})
            self.assertTrue(poll.json()['loginRunning'])


if __name__ == '__main__':
    unittest.main()
