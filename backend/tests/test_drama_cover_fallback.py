"""Cover-image fallback: OpenAI render + browser-channel upload on recommendation timeout."""
from __future__ import annotations

import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from backend.app import llm_client
from backend.app.drama import browser_channel, cover_image
from backend.app.drama.library import atomic_json, digest
from backend.app.drama.runner import WorkflowRunner
from backend.app.drama.library import Library
from backend.app.local_credential_key import ensure_local_credential_key


def _png_bytes(width: int, height: int) -> bytes:
    buffer = io.BytesIO()
    Image.new('RGB', (width, height), 'red').save(buffer, format='PNG')
    return buffer.getvalue()


class CoverImageSettingsCase(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='cover-image-')
        self.addCleanup(temporary.cleanup)
        self.key = ensure_local_credential_key(Path(temporary.name) / 'credential.key')

    def test_disabled_by_default(self):
        config = cover_image.normalize(None)
        self.assertFalse(config['enabled'])
        available, reason = cover_image.availability(config, self.key)
        self.assertFalse(available)
        self.assertIn('未启用', reason)

    def test_update_encrypts_key_and_enables(self):
        config = cover_image.update(None, self.key, {'enabled': True, 'apiKey': 'Bearer sk-secret-value'})
        self.assertTrue(config['apiKeyEncrypted'])
        self.assertNotIn('sk-secret-value', str(config))
        available, _ = cover_image.availability(cover_image.normalize(config), self.key)
        self.assertTrue(available)
        public = cover_image.public_config(config, self.key)
        self.assertTrue(public['hasApiKey'])
        self.assertNotIn('secret', public['apiKeyMasked'])

    def test_missing_key_is_unavailable(self):
        config = cover_image.update(None, self.key, {'enabled': True})
        available, reason = cover_image.availability(config, self.key)
        self.assertFalse(available)
        self.assertIn('API Key', reason)


class CoverImageGenerationCase(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='cover-gen-')
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.key = ensure_local_credential_key(self.base / 'credential.key')
        self.config = cover_image.update(None, self.key, {'enabled': True, 'apiKey': 'sk-x'})

    def test_generate_pair_writes_both_ratios(self):
        out = self.base / 'covers'

        def fake_generate(self_client, *, prompt, model, size, timeout):
            width, height = (int(n) for n in size.split('x'))
            return _png_bytes(width, height)

        with patch.object(llm_client.OpenAICompatibleClient, 'generate_image', fake_generate):
            covers = cover_image.generate_pair(self.config, self.key, out, 'S01E01', 'v001',
                                               digest_fn=digest, stamp_fn=lambda: '2026-11-06')
        self.assertEqual({'portrait', 'landscape'}, set(covers))
        for kind, expected in (('portrait', (3, 4)), ('landscape', (4, 3))):
            path = Path(covers[kind]['path'])
            self.assertTrue(path.is_file())
            with Image.open(path) as image:
                ratio = image.width / image.height
            self.assertAlmostEqual(ratio, expected[0] / expected[1], places=2)
            self.assertEqual(covers[kind]['sha256'], digest(path))

    def test_generate_pair_blocked_when_unavailable(self):
        with self.assertRaises(llm_client.LlmError):
            cover_image.generate_pair({'enabled': False}, self.key, self.base / 'x', 'S01E01', 'v001')


class PrepareFallbackCase(unittest.TestCase):
    """Drive browser_channel.prepare's timeout branch with a fake CDP and stubs."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='prepare-fallback-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name) / 'project'
        self.episode_dir = self.root / '02_分集制作/S01E01/07_质检/抖音发布'
        self.episode_dir.mkdir(parents=True)
        self.final = self.root / '03_交付成片/S01E01/待核验/S01E01_成片_v001.mp4'
        self.final.parent.mkdir(parents=True)
        self.final.write_bytes(b'final bytes')
        self.task = {'id': 't1', 'projectRoot': str(self.root), 'episode': 'S01E01',
                     'version': 'v001', 'coverSource': 'douyin_recommended', 'publishQueue': {}}
        self.state = {'publishing': {'account': 'acct', 'title': '标题', 'description': '简介', 'tags': []},
                      'finalVideo': {'path': self.final.relative_to(self.root).as_posix(),
                                     'sha256': digest(self.final)}}

    class FakeCdp:
        def call(self, method, **params):
            return {}

        def eval(self, expression):
            return None

        def shot(self, path):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b'png')
            return digest(path)

        def close(self):
            pass

    def _run(self, cover_fallback):
        generated = self.episode_dir / 'gen.png'
        generated.write_bytes(b'png')
        uploaded = {'method': 'openai_generated_upload', 'status': 'uploaded_creator_ui',
                    'evidence': [{'path': str(generated), 'sha256': digest(generated)}],
                    'portrait': {}, 'landscape': {}}
        patches = [
            patch.object(browser_channel, 'launch', return_value={'running': True, 'port': 9333, 'profile': str(self.root)}),
            patch.object(browser_channel, '_new_tab', return_value={'id': 'tab'}),
            patch.object(browser_channel, '_connect', return_value=self.FakeCdp()),
            patch.object(browser_channel, '_wait_creator_origin'),
            patch.object(browser_channel, '_verify_account_identity', return_value={'identity': {'uid': '101'}}),
            patch.object(browser_channel, '_wait_upload_page'),
            patch.object(browser_channel, '_set_video'),
            patch.object(browser_channel, '_wait_post_form'),
            patch.object(browser_channel, '_wait_video_ready'),
            patch.object(browser_channel, '_fill_title'),
            patch.object(browser_channel, '_fill_description', return_value=''),
            patch.object(browser_channel, '_select_collection', return_value=''),
            patch.object(browser_channel, '_select_declaration', return_value=''),
            patch.object(browser_channel, '_dismiss_cover_editor'),
            patch.object(browser_channel, '_read_description', return_value='简介'),
            patch.object(browser_channel, '_ensure_form', return_value={'url': 'u', 'editor': '简介'}),
        ]
        for handle in patches:
            handle.start()
            self.addCleanup(handle.stop)
        publication_patch = patch.object(browser_channel, 'publication', autospec=True)
        publication_mock = publication_patch.start()
        self.addCleanup(publication_patch.stop)
        publication_mock.recommended_covers.return_value = True
        publication_mock.publishing_account.return_value = 'acct'
        publication_mock.account_key.return_value = 'acct'

        def timeout(*a, **k):
            raise browser_channel.ChannelError('抖音 AI 智能推荐封面在 240 秒内没有生成')

        with patch.object(browser_channel, '_set_recommended_covers', side_effect=timeout), \
                patch.object(browser_channel, '_set_uploaded_covers', return_value=uploaded) as upload:
            record = browser_channel.prepare(self.root, self.task, self.state, cover_fallback=cover_fallback)
        return record, upload

    def test_timeout_without_fallback_still_fails(self):
        with self.assertRaises(browser_channel.ChannelError):
            self._run(None)

    def test_timeout_with_fallback_uploads_generated_covers(self):
        calls = []

        def cover_fallback(episode_dir):
            calls.append(episode_dir)
            path = str(episode_dir / 'gen.png')
            return {'portrait': {'path': path, 'sha256': 'a'}, 'landscape': {'path': path, 'sha256': 'b'}}

        record, upload = self._run(cover_fallback)
        self.assertEqual(1, len(calls))
        self.assertTrue(upload.called)
        self.assertEqual('awaiting_publish_confirm', record['state'])
        self.assertEqual('openai_generated', record['coverSource'])
        self.assertEqual('openai_generated_upload', record['coverSelection']['method'])


class RunnerFallbackGatingCase(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='runner-gating-')
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.library = Library(self.base / 'data')
        self.runner = WorkflowRunner(self.library)

    def test_returns_none_when_disabled(self):
        self.assertIsNone(self.runner._manager_cover_fallback({'episode': 'S01E01', 'version': 'v001'}))

    def test_returns_callable_when_available(self):
        with patch.object(cover_image, 'availability', return_value=(True, None)):
            fallback = self.runner._manager_cover_fallback({'episode': 'S01E01', 'version': 'v001'})
        self.assertTrue(callable(fallback))

    def test_fallback_releases_browser_lock_during_generation(self):
        # A cover timeout must not hold the single browser slot for the slow OpenAI
        # round-trips; another episode has to be able to take it while we generate.
        import threading
        episode_dir = self.base / 'covers'
        episode_dir.mkdir(parents=True, exist_ok=True)
        observed = {}

        def fake_generate(config, credential_key, out_dir, episode, version, **kwargs):
            def contender():
                observed['acquired'] = self.runner.browser_lock.acquire(timeout=2)
                if observed.get('acquired'):
                    self.runner.browser_lock.release()
            thread = threading.Thread(target=contender)
            thread.start()
            thread.join(3)
            return {'portrait': {'path': str(episode_dir / 'p.png'), 'sha256': 'a'},
                    'landscape': {'path': str(episode_dir / 'l.png'), 'sha256': 'b'}}

        with patch.object(cover_image, 'availability', return_value=(True, None)), \
                patch.object(cover_image, 'generate_pair', side_effect=fake_generate):
            fallback = self.runner._manager_cover_fallback({'episode': 'S01E28', 'version': 'v016'})
            self.runner.browser_lock.acquire()  # simulate _manager_prepare_work holding the slot
            try:
                covers = fallback(episode_dir)
            finally:
                self.runner.browser_lock.release()
        self.assertTrue(observed.get('acquired'), '回退生图期间必须释放 browser_lock，让其他集数可占用浏览器')
        self.assertEqual({'portrait', 'landscape'}, set(covers))
        # On return the closure has reacquired the lock exactly once, balanced with the outer acquire.
        self.assertTrue(self.runner.browser_lock.acquire(blocking=False))
        self.runner.browser_lock.release()


if __name__ == '__main__':
    unittest.main()
