"""纯图文作品：剧本识别、草稿校验与一次点击发布编排。"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image
from fastapi.testclient import TestClient

from backend.app.drama import browser_channel, photo_channel, photo_post
from backend.app.drama.api import register
from backend.app.drama.library import atomic_json, digest, read_json, stamp
from backend.app.drama.runner import WorkflowRunner
from backend.app.drama.library import Library
from backend.app.standalone.api import create_app

SCRIPT = """# 雨夜便利店
作品类型：图文
标签：都市情感 逆袭

## 第1页
文案：三年前，她在我最落魄的时候离开。
画面：雨夜，男人站在便利店门口，霓虹灯倒映在水洼里。
提示词：cinematic rain night, lonely man, neon reflections

## 第2页
文案：三年后，我成了她高攀不起的人。
画面：发布会现场，聚光灯下的男人。
"""


class PhotoPostCase(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='photo-post-test-')
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.root = self.base / 'workspace/01_剧集项目/图文夹具'
        self.ep = self.root / '02_分集制作/S01E01'
        (self.ep / '01_剧本').mkdir(parents=True)
        (self.ep / '01_剧本/S01E01_剧本_v001.md').write_text(SCRIPT, encoding='utf-8')
        self.images = []
        for index, name in enumerate(['p01.png', 'p02.png'], start=1):
            path = self.ep / '04_生成素材/图片/图文' / name
            path.parent.mkdir(parents=True, exist_ok=True)
            Image.new('RGB', (120 + index, 160), (30 * index, 20, 40)).save(path)
            self.images.append(path)
        self.library = Library(self.base / 'data')
        self.pid = self.library.set_workspace(str(self.base / 'workspace'))['projects'][0]['id']
        self.runner = WorkflowRunner(self.library)
        self.status = patch.object(browser_channel, 'status', return_value={
            'chrome': 'C:/Chrome/chrome.exe', 'chromeReady': True, 'running': True,
            'loginRequired': False, 'port': 9333, 'profileReady': True})
        self.status.start()
        self.addCleanup(self.status.stop)

    def rel(self, path: Path) -> str:
        return path.relative_to(self.root).as_posix()

    def draft_payload(self, **overrides):
        payload = {'revision': 0, 'scriptId': '', 'title': '雨夜便利店',
                   'description': '三年前她离开，三年后我回来了。', 'tags': ['都市情感'],
                   'collection': '', 'declaration': '', 'account': 'fixture-account',
                   'images': [{'path': self.rel(self.images[0]), 'caption': '第一页'},
                              {'path': self.rel(self.images[1]), 'caption': '第二页'}]}
        payload.update(overrides)
        return payload

    def test_context_detects_photo_script_and_lists_images(self):
        context = self.runner.photo_post_context(self.pid, 'S01E01')
        self.assertTrue(context['isPhoto'])
        self.assertEqual('photo', context['scriptType'])
        self.assertEqual(['第1页', '第2页'], [page['heading'] for page in context['pages']])
        self.assertEqual(2, len(context['images']))
        self.assertEqual(35, context['limits']['images'])
        self.assertEqual('雨夜便利店', context['suggested']['title'])
        self.assertIn('三年前', context['suggested']['description'])
        self.assertTrue(context['channel']['chromeReady'])

    def test_save_orders_images_and_records_hashes(self):
        context = self.runner.save_photo_post(self.pid, 'S01E01', self.draft_payload(
            images=[{'path': self.rel(self.images[1]), 'caption': '先发第二页'},
                    {'path': self.rel(self.images[0]), 'caption': ''}]))
        draft = context['draft']
        self.assertEqual(1, draft['revision'])
        self.assertEqual([self.rel(self.images[1]), self.rel(self.images[0])],
                         [item['path'] for item in draft['images']])
        self.assertEqual(digest(self.images[1]), draft['images'][0]['sha256'])
        self.assertEqual('先发第二页', draft['images'][0]['caption'])
        self.assertEqual('photo', draft['scriptType'])
        self.assertEqual(['都市情感'], draft['tags'])

    def test_upload_accepts_local_image_and_refreshes_candidates(self):
        data = self.images[0].read_bytes()
        result = self.runner.upload_photo_image(self.pid, 'S01E01', '我的 配图.png', 'image/png', data)
        image = result['image']
        self.assertTrue(image['path'].startswith('03_交付成片/S01E01/图文/'))
        saved = self.root / image['path']
        self.assertTrue(saved.is_file())
        self.assertEqual((121, 160), (image['width'], image['height']))
        self.assertEqual(digest(saved), image['sha256'])
        self.assertIn(image['path'], [item['path'] for item in result['context']['images']])
        self.assertIn('我的 配图', saved.name)

    def test_upload_never_overwrites_and_stays_inside_delivery_folder(self):
        data = self.images[1].read_bytes()
        first = self.runner.upload_photo_image(
            self.pid, 'S01E01', '../../同名.png', 'image/png', data)['image']
        second = self.runner.upload_photo_image(
            self.pid, 'S01E01', '../../同名.png', 'image/png', data)['image']
        self.assertNotEqual(first['path'], second['path'])
        self.assertTrue(first['path'].startswith('03_交付成片/S01E01/图文/'))
        self.assertNotIn('..', first['path'])
        self.assertTrue((self.root / first['path']).is_file())
        self.assertTrue((self.root / second['path']).is_file())

    def test_upload_rejects_empty_corrupt_gif_and_oversize(self):
        with self.assertRaises(ValueError):
            self.runner.upload_photo_image(self.pid, 'S01E01', 'empty.png', 'image/png', b'')
        with self.assertRaises(ValueError):
            self.runner.upload_photo_image(self.pid, 'S01E01', 'broken.png', 'image/png', b'not an image')
        gif = self.base / 'anim.gif'
        Image.new('RGB', (8, 8)).save(gif, format='GIF')
        with self.assertRaises(ValueError):
            self.runner.upload_photo_image(self.pid, 'S01E01', 'anim.gif', 'image/png', gif.read_bytes())
        with patch.object(photo_post, 'MAX_IMAGE_BYTES', 4):
            with self.assertRaises(ValueError) as too_big:
                self.runner.upload_photo_image(self.pid, 'S01E01', 'big.png', 'image/png', b'12345')
        self.assertIn('超过', str(too_big.exception))

    def test_folder_endpoint_creates_delivery_folder_and_manual_files_are_detected(self):
        info = self.runner.photo_post_folder(self.pid, 'S01E01')
        folder = Path(info['path'])
        self.assertTrue(folder.is_dir())
        self.assertEqual(self.root / '03_交付成片/S01E01/图文', folder)
        manual = folder / '手动放入.png'
        Image.new('RGB', (90, 120), (9, 8, 7)).save(manual)
        context = self.runner.photo_post_context(self.pid, 'S01E01')
        self.assertEqual(str(folder), context['imageFolderPath'])
        self.assertIn('03_交付成片/S01E01/图文/手动放入.png',
                      [item['path'] for item in context['images']])

    def test_upload_endpoint_accepts_multipart_and_rejects_non_image(self):
        app = create_app(data_dir=self.base / 'engine-upload', configure_app=register)
        self.addCleanup(app.state.engine.close)
        client = TestClient(app, base_url='http://127.0.0.1')
        pid = client.put('/api/drama/workspace', json={'path': str(self.base / 'workspace')}).json()['projects'][0]['id']
        url = f'/api/drama/projects/{pid}/episodes/S01E01/photo-post/images'
        response = client.post(url, files={'file': ('upload.png', self.images[0].read_bytes(), 'image/png')})
        self.assertEqual(201, response.status_code, response.text)
        body = response.json()
        self.assertTrue(body['image']['path'].startswith('03_交付成片/S01E01/图文/'))
        self.assertIn(body['image']['path'], [item['path'] for item in body['context']['images']])
        folder = client.post(f'/api/drama/projects/{pid}/episodes/S01E01/photo-post/folder')
        self.assertEqual(200, folder.status_code, folder.text)
        self.assertTrue(Path(folder.json()['path']).is_dir())
        rejected = client.post(url, files={'file': ('bad.txt', b'not an image', 'text/plain')})
        self.assertEqual(400, rejected.status_code)
        self.assertIn('图片', rejected.json()['detail'])

    def test_context_and_save_fill_defaults_without_script(self):
        for path in (self.ep / '01_剧本').glob('*'):
            path.unlink()
        context = self.runner.photo_post_context(self.pid, 'S01E01')
        self.assertEqual('图文夹具 S01E01', context['suggested']['title'])
        self.assertEqual('图文夹具', context['suggested']['collection'])
        self.assertEqual(['图文夹具'], context['suggested']['tags'])
        self.assertIn('图文夹具 S01E01', context['suggested']['description'])
        saved = self.runner.save_photo_post(self.pid, 'S01E01', self.draft_payload(
            title='', description='', tags=[], collection='', declaration=''))
        self.assertEqual('图文夹具 S01E01', saved['draft']['title'])
        self.assertIn('图文作品', saved['draft']['description'])
        self.assertEqual('内容由AI生成', saved['draft']['declaration'])

    def test_revision_conflict_and_invalid_images(self):
        self.runner.save_photo_post(self.pid, 'S01E01', self.draft_payload())
        with self.assertRaises(FileExistsError):
            self.runner.save_photo_post(self.pid, 'S01E01', self.draft_payload())
        with self.assertRaises(ValueError) as duplicate:
            self.runner.save_photo_post(self.pid, 'S01E01', self.draft_payload(
                revision=1, images=[{'path': self.rel(self.images[0])}, {'path': self.rel(self.images[0])}]))
        self.assertIn('重复', str(duplicate.exception))
        outside = self.base / 'outside.png'
        Image.new('RGB', (10, 10), (1, 2, 3)).save(outside)
        with self.assertRaises(ValueError):
            self.runner.save_photo_post(self.pid, 'S01E01', self.draft_payload(
                revision=1, images=[{'path': '../outside.png'}]))
        with self.assertRaises(ValueError):
            self.runner.save_photo_post(self.pid, 'S01E01', self.draft_payload(
                revision=1, images=[{'path': self.rel(self.images[0])}, {'path': '04_生成素材/图片/图文/missing.png'}]))

    def test_image_limit_and_title_limit(self):
        directory = self.ep / '04_生成素材/图片/批量'
        directory.mkdir(parents=True)
        paths = []
        for index in range(36):
            path = directory / f'{index:02d}.png'
            Image.new('RGB', (8, 8), (index, 0, 0)).save(path)
            paths.append({'path': self.rel(path)})
        with self.assertRaises(ValueError) as too_many:
            self.runner.save_photo_post(self.pid, 'S01E01', self.draft_payload(images=paths))
        self.assertIn('35', str(too_many.exception))
        with self.assertRaises(ValueError):
            self.runner.save_photo_post(self.pid, 'S01E01', self.draft_payload(title='一' * 21))

    def prepare_with_fake(self, revision):
        def fake_prepare(data_dir, root, draft, paths):
            return self.write_preparation(draft)
        with patch.object(photo_channel, 'prepare', side_effect=fake_prepare):
            return self.runner.prepare_photo_post(self.pid, 'S01E01', revision)

    def test_prepare_defaults_title_and_then_publishes_once(self):
        context = self.runner.save_photo_post(self.pid, 'S01E01', self.draft_payload(title=''))
        self.assertEqual('雨夜便利店', context['draft']['title'])
        revision = context['draft']['revision']
        prepared = self.prepare_with_fake(revision)
        self.assertEqual('prepared', prepared['draft']['status'])
        self.assertEqual('awaiting_publish_confirm', prepared['preparation']['state'])
        self.assertEqual(revision, prepared['draft']['revision'])

        result = {'status': 'published', 'receiptPath': 'receipt.json',
                  'publishClickedAt': stamp(), 'verification': {'visibleStatus': '作品管理：已发布'}}
        with patch.object(photo_channel, 'publish', return_value=result) as publish:
            confirmed = self.runner.confirm_photo_post(self.pid, 'S01E01', revision)
        publish.assert_called_once()
        self.assertEqual('published', confirmed['draft']['publication']['status'])
        self.assertEqual('published', confirmed['draft']['status'])
        with self.assertRaises(ValueError):
            self.runner.confirm_photo_post(self.pid, 'S01E01', confirmed['draft']['revision'])
        with self.assertRaises(ValueError):
            self.runner.save_photo_post(self.pid, 'S01E01', self.draft_payload(
                revision=confirmed['draft']['revision'], title='改标题'))

    def write_preparation(self, draft):
        directory = self.ep / '07_质检/抖音发布'
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / 'S01E01_图文发布准备_fixture.json'
        record = {'id': 'fixture', 'state': 'awaiting_publish_confirm',
                  'method': 'manager_chrome_cdp_photo', 'episode': 'S01E01',
                  'revision': draft['revision'], 'draftSha256': photo_channel.fingerprint(draft),
                  'startedAt': stamp(), 'preparedAt': stamp(), 'title': draft['title'],
                  'description': draft['description'], 'tags': draft['tags'],
                  'account': draft['account'], 'collection': '', 'declaration': '',
                  'images': [{'path': item['path'], 'sha256': item['sha256']} for item in draft['images']],
                  'imageCount': len(draft['images']), 'targetId': 'tab', 'url': photo_channel.UPLOAD_URL,
                  'publishClicked': False, 'publishClickCount': 0, 'clickAttemptedAt': '',
                  'evidence': [], 'preparationPath': path.relative_to(self.root).as_posix()}
        atomic_json(path, record)
        return record

    def test_changed_draft_cannot_confirm_old_preparation(self):
        context = self.runner.save_photo_post(self.pid, 'S01E01', self.draft_payload())
        revision = context['draft']['revision']
        self.prepare_with_fake(revision)
        changed = self.runner.save_photo_post(self.pid, 'S01E01', self.draft_payload(
            revision=revision, title='改过的标题'))
        with self.assertRaises(ValueError) as error:
            self.runner.confirm_photo_post(self.pid, 'S01E01', changed['draft']['revision'])
        self.assertIn('重新准备', str(error.exception))
        saved = read_json(photo_post.draft_path(self.root, 'S01E01'), {})
        self.assertNotIn('publishClickedAt', saved.get('publication') or {})

    def test_channel_refuses_a_changed_draft_before_clicking(self):
        context = self.runner.save_photo_post(self.pid, 'S01E01', self.draft_payload())
        record = self.write_preparation(context['draft'])
        changed = {**context['draft'], 'title': '另一个标题'}
        with patch.object(browser_channel, 'status', return_value={'running': True, 'port': 9333}), \
                patch.object(browser_channel, '_target', return_value={'id': 'tab'}), \
                patch.object(browser_channel, '_connect'), \
                patch.object(browser_channel, '_click_publish') as click:
            with self.assertRaises(browser_channel.ChannelError) as error:
                photo_channel.publish(self.base / 'data', self.root, changed, record)
        self.assertIn('已变化', str(error.exception))
        click.assert_not_called()

    def test_abandon_releases_preparation_without_click(self):
        context = self.runner.save_photo_post(self.pid, 'S01E01', self.draft_payload())
        revision = context['draft']['revision']
        self.prepare_with_fake(revision)
        with patch.object(photo_channel, 'abandon', return_value={}) as abandon:
            result = self.runner.abandon_photo_post(self.pid, 'S01E01')
        abandon.assert_called_once()
        self.assertEqual('draft', result['draft']['status'])
        self.assertEqual({}, result['draft']['preparation'])


if __name__ == '__main__':
    unittest.main()
