"""图文发布通道：上传页默认视频 tab 时的切换与就绪判断。"""
from __future__ import annotations

import unittest
from unittest.mock import patch

from backend.app.drama import browser_channel, photo_channel

VIDEO_BODY = """发布视频
发布图文
发布全景视频
发布文章
点击上传 或直接将视频文件拖入此区域
上传视频"""

PHOTO_BODY = """发布视频
发布图文
图片格式
推荐jpg、jpeg、png、webp格式，不支持gif格式
点击上传 或直接将图片文件拖入此区域
最多支持上传35张图片
上传图文"""


class FakeCDP:
    def __init__(self, body: str = VIDEO_BODY, switches: bool = True):
        self.body = body
        self.switches = switches
        self.clicked = False

    def eval(self, expression: str):
        if expression == "document.body?.innerText || ''":
            return self.body
        if 'input[type=file][accept*="image"]' in expression:
            return self.body == PHOTO_BODY
        if 'candidates' in expression and '发布图文' in expression:
            self.clicked = True
            if self.switches:
                self.body = PHOTO_BODY
            return True
        if expression == 'location.href':
            return 'https://creator.douyin.com/creator-micro/content/upload'
        raise AssertionError(f'unexpected expression: {expression[:80]}')


class FakeCollectionCDP:
    def eval(self, expression: str):
        if '?.innerText' in expression:
            return ''
        if 'const select =' in expression:
            return False
        raise AssertionError(f'unexpected expression: {expression[:80]}')


class PhotoChannelCase(unittest.TestCase):
    def test_video_upload_page_is_ready_but_not_a_photo_editor(self):
        cdp = FakeCDP()
        photo_channel._wait_photo_upload_page(cdp, timeout=0.1)
        self.assertFalse(photo_channel._photo_editor_ready(cdp))

    def test_switch_clicks_photo_tab_and_waits_for_image_editor(self):
        cdp = FakeCDP()
        self.assertTrue(photo_channel._switch_to_photo_tab(cdp))
        self.assertTrue(cdp.clicked)
        self.assertTrue(photo_channel._photo_editor_ready(cdp))

    def test_already_open_photo_editor_needs_no_click(self):
        cdp = FakeCDP(PHOTO_BODY)
        self.assertTrue(photo_channel._switch_to_photo_tab(cdp))
        self.assertFalse(cdp.clicked)

    def test_failed_switch_is_reported(self):
        cdp = FakeCDP(switches=False)
        with patch.object(photo_channel.time, 'time', side_effect=[0, 0, 100]), \
                patch.object(photo_channel.time, 'sleep'):
            self.assertFalse(photo_channel._switch_to_photo_tab(cdp))
        self.assertTrue(cdp.clicked)

    def test_missing_collection_can_be_optional(self):
        cdp = FakeCollectionCDP()
        self.assertEqual('', browser_channel._select_collection(cdp, 'gta大赏', required=False))
        with self.assertRaises(browser_channel.ChannelError):
            browser_channel._select_collection(cdp, 'gta大赏')


if __name__ == '__main__':
    unittest.main()
