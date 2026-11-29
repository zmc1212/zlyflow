"""Blocked manager preparations keep a Douyin draft and continue from it on retry."""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from backend.app.drama import browser_channel
from backend.app.drama.library import digest


class FakeCdp:
    def __init__(self):
        self.calls = []
        self.closed = False

    def call(self, method, **params):
        self.calls.append(method)
        return {}

    def eval(self, expression):
        if 'location.href' in expression:
            return 'https://creator.douyin.com/creator-micro/content/post/video'
        if 'elementFromPoint' in expression:
            return '存草稿'
        return None

    def shot(self, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'png')
        return digest(path)

    def close(self):
        self.closed = True


class SaveDraftCase(unittest.TestCase):
    def test_the_actual_douyin_button_label_is_recognised(self):
        self.assertIn('暂存离开', browser_channel.DRAFT_SAVE_TEXTS)

    def test_a_verified_toast_marks_the_draft_saved(self):
        cdp = FakeCdp()
        with patch.object(browser_channel, '_draft_button', return_value={
                'text': '存草稿', 'rect': {'x': 10, 'y': 10, 'width': 40, 'height': 20}, 'disabled': False}), \
                patch.object(browser_channel, '_body_text', side_effect=['发布页', '草稿保存成功']):
            draft = browser_channel._save_draft(cdp)
        self.assertEqual('saved', draft['state'])
        self.assertIn('Input.dispatchMouseEvent', cdp.calls)

    def test_security_challenge_never_triggers_an_extra_click(self):
        cdp = FakeCdp()
        with patch.object(browser_channel, '_body_text', return_value='请完成验证'):
            draft = browser_channel._save_draft(cdp)
        self.assertEqual({'state': 'skipped', 'reason': 'security'}, draft)
        self.assertNotIn('Input.dispatchMouseEvent', cdp.calls)

    def test_a_missing_button_is_reported_not_raised(self):
        with patch.object(browser_channel, '_draft_button', return_value=None), \
                patch.object(browser_channel, '_body_text', return_value='发布页'):
            draft = browser_channel._save_draft(FakeCdp())
        self.assertEqual('unavailable', draft['state'])
        self.assertEqual('button_missing', draft['reason'])

    def test_a_covered_button_is_not_clicked(self):
        cdp = FakeCdp()
        with patch.object(cdp, 'eval', side_effect=lambda expression: '发布' if 'elementFromPoint' in expression else None), \
                patch.object(browser_channel, '_body_text', return_value='发布页'), \
                patch.object(browser_channel, '_draft_button', return_value={
                    'text': '存草稿', 'rect': {'x': 10, 'y': 10, 'width': 40, 'height': 20}, 'disabled': False}):
            draft = browser_channel._save_draft(cdp)
        self.assertEqual('unavailable', draft['state'])
        self.assertEqual('button_covered', draft['reason'])
        self.assertNotIn('Input.dispatchMouseEvent', cdp.calls)

    def test_returning_to_the_upload_entry_counts_as_saved(self):
        cdp = FakeCdp()

        def evaluate(expression):
            if 'elementFromPoint' in expression:
                return '暂存离开'
            if 'location.href' in expression:
                return 'https://creator.douyin.com/creator-micro/content/upload?enter_from=publish'
            return None

        with patch.object(cdp, 'eval', side_effect=evaluate), \
                patch.object(browser_channel, '_body_text', return_value='上传视频'), \
                patch.object(browser_channel, '_post_form_present', return_value=False), \
                patch.object(browser_channel, '_draft_button', return_value={
                    'text': '暂存离开', 'rect': {'x': 10, 'y': 10, 'width': 120, 'height': 32}, 'disabled': False}):
            draft = browser_channel._save_draft(cdp)
        self.assertEqual('saved', draft['state'])
        self.assertIn('/content/upload', draft['url'])


class ResumeCandidateCase(unittest.TestCase):
    def test_a_clicked_preparation_never_resumes(self):
        self.assertEqual({}, browser_channel._resume_candidate(
            {'state': 'unverified', 'publishClickCount': 1}, 'sha'))

    def test_a_changed_final_invalidates_the_saved_draft(self):
        previous = {'state': 'failed', 'draft': {'state': 'saved', 'videoSha256': 'old', 'targetId': 't'}}
        self.assertEqual({}, browser_channel._resume_candidate(previous, 'new'))

    def test_a_saved_draft_exposes_its_target_and_copy(self):
        previous = {'state': 'failed', 'id': 'p0', 'targetId': 't', 'accountProfile': 'p',
                    'draft': {'state': 'saved', 'videoSha256': 'sha', 'title': '标题'}}
        candidate = browser_channel._resume_candidate(previous, 'sha')
        self.assertEqual('t', candidate['targetId'])
        self.assertEqual('saved', candidate['state'])
        self.assertEqual('标题', candidate['title'])
        self.assertTrue(candidate['draftReady'])

    def test_a_missing_draft_keeps_the_tab_but_is_not_resumable_as_a_draft(self):
        previous = {'state': 'failed', 'targetId': 't',
                    'draft': {'state': 'unavailable', 'reason': 'button_missing'}}
        candidate = browser_channel._resume_candidate(previous, '')
        self.assertEqual('t', candidate['targetId'])
        self.assertFalse(candidate['draftReady'])


class ResumedCopyCase(unittest.TestCase):
    def test_matching_title_and_description_allow_the_draft(self):
        cdp = FakeCdp()
        with patch.object(browser_channel, '_read_description', return_value='简介 #话题 '), \
                patch.object(cdp, 'eval', side_effect=lambda expression: '标题' if 'placeholder' in expression else None):
            self.assertTrue(browser_channel._resumed_draft_matches(
                cdp, {'title': '标题', 'description': '简介', 'tags': ['话题']}))

    def test_changed_title_keeps_the_saved_draft_unused(self):
        cdp = FakeCdp()
        with patch.object(browser_channel, '_read_description', return_value='简介 #话题 '), \
                patch.object(cdp, 'eval', side_effect=lambda expression: '别的标题' if 'placeholder' in expression else None):
            self.assertFalse(browser_channel._resumed_draft_matches(
                cdp, {'title': '标题', 'description': '简介', 'tags': ['话题']}))

    def test_the_restored_topic_marker_does_not_block_the_draft(self):
        cdp = FakeCdp()
        with patch.object(browser_channel, '_read_description', return_value='简介\n*#话题 '), \
                patch.object(cdp, 'eval', side_effect=lambda expression: '标题' if 'placeholder' in expression else None):
            self.assertTrue(browser_channel._resumed_draft_matches(
                cdp, {'title': '标题', 'description': '简介', 'tags': ['话题']}))


class CoverReadBackCase(unittest.TestCase):
    """A stuck cover editor must not fail a page that already shows both covers."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='cover-readback-')
        self.addCleanup(temporary.cleanup)
        self.episode_dir = Path(temporary.name) / '抖音发布'
        self.episode_dir.mkdir(parents=True)

    def test_visually_set_covers_survive_a_stuck_editor(self):
        cdp = FakeCdp()
        with patch.object(browser_channel, '_window_id', return_value=1), \
                patch.object(browser_channel, '_open_cover'), \
                patch.object(browser_channel, '_select_first_ai_cover'), \
                patch.object(browser_channel, '_finish_cover_editor',
                             side_effect=browser_channel.ChannelError('封面编辑器没有关闭，请检查页面')), \
                patch.object(browser_channel, '_dismiss_cover_editor'), \
                patch.object(browser_channel, '_cover_state',
                             return_value={'count': 2, 'images': ['a', 'b'], 'visible': '横封面 4:3 | 竖封面 3:4'}):
            result = browser_channel._set_recommended_covers(cdp, self.episode_dir, 'p1', 'v001')
        self.assertEqual('selected_creator_ui_unconfirmed', result['status'])
        self.assertIn('封面编辑器没有关闭', result['warning'])
        self.assertTrue(Path(result['evidence'][0]['path']).is_file())

    def test_missing_covers_keep_the_original_cover_error(self):
        cdp = FakeCdp()
        with patch.object(browser_channel, '_window_id', return_value=1), \
                patch.object(browser_channel, '_open_cover'), \
                patch.object(browser_channel, '_select_first_ai_cover'), \
                patch.object(browser_channel, '_finish_cover_editor',
                             side_effect=browser_channel.ChannelError('封面编辑器没有关闭，请检查页面')), \
                patch.object(browser_channel, '_dismiss_cover_editor'), \
                patch.object(browser_channel, '_cover_state',
                             return_value={'count': 1, 'images': ['a'], 'visible': ''}):
            with self.assertRaisesRegex(browser_channel.ChannelError, '封面编辑器没有关闭'):
                browser_channel._set_recommended_covers(cdp, self.episode_dir, 'p1', 'v001')


class PrepareDraftCase(unittest.TestCase):
    """Drive prepare() through a fake CDP and assert what it saves and reuses."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='prepare-draft-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name) / 'project'
        self.final = self.root / '03_交付成片/S01E01/待核验/S01E01_成片_v001.mp4'
        self.final.parent.mkdir(parents=True)
        self.final.write_bytes(b'final bytes')
        self.cover = self.root / '02_分集制作/S01E01/07_质检/抖音发布/cover.png'
        self.cover.parent.mkdir(parents=True)
        self.cover.write_bytes(b'png')
        self.task = {'id': 't1', 'projectRoot': str(self.root), 'episode': 'S01E01',
                     'version': 'v001', 'coverSource': 'douyin_recommended', 'publishQueue': {}}
        self.state = {'publishing': {'account': 'acct', 'title': '标题', 'description': '简介', 'tags': []},
                      'finalVideo': {'path': self.final.relative_to(self.root).as_posix(),
                                     'sha256': digest(self.final)}}
        self.cdp = FakeCdp()
        self.handles = {}

    def _start(self, **overrides):
        values = {
            'launch': {'running': True, 'port': 9333, 'profile': str(self.root)},
            '_new_tab': {'id': 'tab-new'},
            '_connect': self.cdp,
            '_list_targets': [],
            '_wait_upload_page': 'upload',
            '_post_form_present': True,
            '_verify_account_identity': {'identity': {'uid': '101'}},
            '_prepare_topics': ('简介', [], '简介', {'input': 'text'}),
            '_select_collection': '',
            '_select_declaration': '',
            '_read_description': '简介',
            '_set_recommended_covers': {'method': 'douyin_ai_recommendation',
                                        'evidence': [{'path': str(self.cover),
                                                      'sha256': digest(self.cover)}]},
            '_ensure_form': {'url': 'u', 'editor': '简介'},
        }
        values.update(overrides)
        for name, value in values.items():
            if isinstance(value, Exception):
                handle = patch.object(browser_channel, name, side_effect=value)
            else:
                handle = patch.object(browser_channel, name, return_value=value)
            self.handles[name] = handle.start()
            self.addCleanup(handle.stop)
        for name in ('_wait_creator_origin', '_set_video', '_wait_post_form', '_wait_video_ready',
                     '_fill_title', '_fill_description', '_dismiss_cover_editor', '_accept_draft_prompt',
                     '_close_tab'):
            handle = patch.object(browser_channel, name, return_value=False)
            self.handles[name] = handle.start()
            self.addCleanup(handle.stop)
        publication_patch = patch.object(browser_channel, 'publication', autospec=True)
        publication_mock = publication_patch.start()
        self.addCleanup(publication_patch.stop)
        publication_mock.recommended_covers.return_value = True
        publication_mock.publishing_account.return_value = 'acct'
        publication_mock.account_key.return_value = 'acct'
        return self.handles

    def _previous(self, **draft):
        return {'id': 'p0', 'state': 'failed', 'targetId': 'tab-old', 'accountProfile': str(self.root),
                'draft': {'state': 'saved', 'targetId': 'tab-old', 'title': '标题',
                          'description': '简介', 'tags': [],
                          'videoSha256': digest(self.final), **draft}}

    def test_a_blocked_prepare_saves_the_draft_with_the_final_sha(self):
        handles = self._start(_ensure_form=browser_channel.ChannelError('封面生成失败'))
        with patch.object(browser_channel, '_save_draft',
                          return_value={'state': 'saved', 'savedAt': 'now'}) as save:
            with self.assertRaises(browser_channel.ChannelError) as raised:
                browser_channel.prepare(self.root, self.task, self.state)
        record = raised.exception.preparation
        self.assertEqual('saved', record['draft']['state'])
        self.assertEqual(digest(self.final), record['draft']['videoSha256'])
        self.assertEqual('tab-new', record['draft']['targetId'])
        self.assertEqual('标题', record['draft']['title'])
        save.assert_called_once()
        handles['_set_video'].assert_called_once()

    def test_reprepare_reuses_the_live_tab_without_reuploading(self):
        handles = self._start(_list_targets=[{'id': 'tab-old', 'type': 'page'}])
        record = browser_channel.prepare(self.root, self.task, self.state, previous=self._previous())
        self.assertEqual('saved_tab', record['resumedFrom'])
        handles['_new_tab'].assert_not_called()
        handles['_set_video'].assert_not_called()

    def test_a_changed_final_starts_a_fresh_upload(self):
        handles = self._start()
        previous = self._previous(videoSha256='stale-sha')
        record = browser_channel.prepare(self.root, self.task, self.state, previous=previous)
        self.assertEqual('', record['resumedFrom'])
        handles['_new_tab'].assert_called_once()
        handles['_set_video'].assert_called_once()

    def test_the_draft_box_is_used_when_the_old_tab_is_gone(self):
        handles = self._start()
        draft_cdp = FakeCdp()
        with patch.object(browser_channel, '_open_draft_box',
                          return_value=({'id': 'tab-draft', 'type': 'page'}, draft_cdp)) as open_box:
            record = browser_channel.prepare(self.root, self.task, self.state, previous=self._previous())
        open_box.assert_called_once()
        self.assertEqual('draft_box', record['resumedFrom'])
        self.assertEqual('tab-draft', record['targetId'])
        handles['_set_video'].assert_not_called()
        self.assertTrue(self.cdp.closed, '草稿箱恢复后应关闭空的重新上传标签页')


if __name__ == '__main__':
    unittest.main()
