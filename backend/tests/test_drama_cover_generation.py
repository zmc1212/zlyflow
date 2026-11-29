"""Episode cover sources, direct/skill rendering and registration."""
from __future__ import annotations

import base64
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from backend.app import llm_client
from backend.app.drama import cover_generation, cover_image, publication
from backend.app.drama.api import register
from backend.app.drama.library import Library, atomic_json, digest
from backend.app.drama.runner import WorkflowRunner
from backend.app.local_credential_key import ensure_local_credential_key
from backend.app.standalone.api import create_app


def _png_bytes(width: int, height: int) -> bytes:
    buffer = io.BytesIO()
    Image.new('RGB', (width, height), '#335577').save(buffer, format='PNG')
    return buffer.getvalue()


def _write_png(path: Path, width: int, height: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(_png_bytes(width, height))


def _fake_image(self_client, *, prompt, model, size, timeout, reference_image=None):
    width, height = (int(value) for value in size.split('x'))
    return _png_bytes(width, height)


class CoverImageProviderCase(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='cover-provider-')
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.key = ensure_local_credential_key(self.base / 'credential.key')

    def test_skill_provider_has_its_own_default_model_and_encrypted_key(self):
        config = cover_image.update(None, self.key, {
            'enabled': True, 'provider': 'openai_api_skill', 'apiKey': 'sk-skill'})
        self.assertEqual(config['provider'], cover_image.PROVIDER_SKILL)
        self.assertEqual(config['model'], cover_image.DEFAULT_SKILL_MODEL)
        public = cover_image.public_config(config, self.key)
        self.assertTrue(public['available'])
        self.assertEqual(public['providerLabel'], 'openai-api-image 技能（本机）')
        self.assertNotIn('sk-skill', str(public))

    def test_switching_provider_without_model_uses_that_provider_default(self):
        config = cover_image.update(None, self.key, {
            'enabled': True, 'provider': 'openai_api_skill', 'apiKey': 'sk-skill'})
        config = cover_image.update(config, self.key, {'provider': 'openai_images'})
        self.assertEqual(config['model'], cover_image.DEFAULT_MODEL)

    def test_rejects_unknown_provider_and_missing_skill_script(self):
        with self.assertRaisesRegex(ValueError, '生图模式'):
            cover_image.update(None, self.key, {'provider': 'somewhere_else'})
        with self.assertRaisesRegex(ValueError, '技能脚本不存在'):
            cover_image.update(None, self.key, {
                'provider': 'openai_api_skill', 'skillScript': str(self.base / 'missing.py')})

    def test_lists_image_models_and_falls_back_to_the_full_catalog(self):
        config = cover_image.update(None, self.key, {'enabled': True, 'apiKey': 'sk-x'})
        rows = [{'id': 'gpt-4o'}, {'id': 'gpt-image-1'}, {'id': 'dall-e-3'}, {'id': 'whisper-1'}]
        with patch.object(llm_client.OpenAICompatibleClient, 'list_models', return_value=rows):
            result = cover_image.list_models(config, self.key)
        self.assertEqual([item['id'] for item in result['models']], ['gpt-image-1', 'dall-e-3'])
        self.assertTrue(result['filtered'])
        self.assertEqual(result['total'], 4)
        self.assertIn('图片模型', result['message'])

        with patch.object(llm_client.OpenAICompatibleClient, 'list_models',
                          return_value=[{'id': 'custom-1'}, {'id': 'custom-2'}]):
            fallback = cover_image.list_models(config, self.key)
        self.assertFalse(fallback['filtered'])
        self.assertEqual([item['id'] for item in fallback['models']], ['custom-1', 'custom-2'])
        self.assertIn('全部 2 个', fallback['message'])

    def test_model_catalog_rejects_skill_mode_missing_key_and_bad_url(self):
        skill = cover_image.update(None, self.key, {
            'enabled': True, 'provider': 'openai_api_skill', 'apiKey': 'sk-x'})
        with self.assertRaisesRegex(ValueError, '技能模式'):
            cover_image.list_models(skill, self.key)
        no_key = cover_image.update(None, self.key, {'enabled': True})
        with self.assertRaisesRegex(ValueError, 'API Key'):
            cover_image.list_models(no_key, self.key)
        with self.assertRaisesRegex(ValueError, 'Base URL'):
            cover_image.list_models(no_key, self.key, base_url='ftp://example.test/v1')


class ScriptPromptCase(unittest.TestCase):
    def test_prompt_uses_story_not_production_metadata(self):
        text = ('---\ntitle: 原始标题\n---\n'
                '# S01E01 雨夜重逢\n'
                '角色：林晚、周野\n'
                'BGM：雨声\n'
                '周野在雨夜推开旧书店的门，发现林晚正抱着那封没有寄出的信。\n'
                '林晚抬头，两人隔着一盏昏黄的灯对视。')
        title = cover_image.script_title(text, 'S01E01_剧本_v001.md')
        self.assertEqual(title, '雨夜重逢')
        prompt = cover_image.build_script_prompt(text, title)
        self.assertIn('雨夜重逢', prompt)
        self.assertIn('旧书店', prompt)
        self.assertIn('4:3', prompt)
        self.assertIn('3:4', prompt)
        self.assertNotIn('BGM', prompt)
        self.assertNotIn('角色：', prompt)

    def test_empty_script_is_rejected(self):
        with self.assertRaises(ValueError):
            cover_image.build_script_prompt('角色：只有元数据\nBGM：无')


class DirectGenerationCase(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='cover-direct-')
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.key = ensure_local_credential_key(self.base / 'credential.key')
        self.config = cover_image.update(None, self.key, {'enabled': True, 'apiKey': 'sk-x'})

    def test_direct_mode_writes_both_ratios_with_script_names(self):
        out = self.base / 'covers'

        def fake_generate(self_client, *, prompt, model, size, timeout):
            width, height = (int(value) for value in size.split('x'))
            return _png_bytes(width, height)

        with patch.object(llm_client.OpenAICompatibleClient, 'generate_image', fake_generate):
            covers = cover_image.generate_pair(
                self.config, self.key, out, 'S01E01', 'v001', prompt='雨夜旧书店重逢',
                digest_fn=digest, stamp_fn=lambda: '2026-11-18T10:00:00+08:00',
                name_prefix='S01E01_抖音封面')
        self.assertEqual(set(covers), {'portrait', 'landscape'})
        self.assertEqual(Path(covers['portrait']['path']).name, 'S01E01_抖音封面_竖版_3x4_v001.png')
        self.assertEqual(Path(covers['landscape']['path']).name, 'S01E01_抖音封面_横版_4x3_v001.png')
        for kind, (width, height) in {'portrait': (3, 4), 'landscape': (4, 3)}.items():
            with Image.open(covers[kind]['path']) as image:
                self.assertEqual(image.width * height, image.height * width)
            self.assertEqual(covers[kind]['sha256'], digest(Path(covers[kind]['path'])))

    def test_existing_canonical_cover_is_never_overwritten(self):
        out = self.base / 'covers'
        out.mkdir(parents=True)
        target = out / 'S01E01_抖音封面_竖版_3x4_v001.png'
        target.write_bytes(b'old-cover')
        with patch.object(llm_client.OpenAICompatibleClient, 'generate_image',
                          lambda *args, **kwargs: _png_bytes(30, 40)):
            covers = cover_image.generate_pair(
                self.config, self.key, out, 'S01E01', 'v001', prompt='雨夜重逢',
                name_prefix='S01E01_抖音封面', avoid_overwrite=True)
        self.assertEqual(target.read_bytes(), b'old-cover')
        self.assertNotEqual(Path(covers['portrait']['path']), target)


class SkillGenerationCase(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='cover-skill-')
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.key = ensure_local_credential_key(self.base / 'credential.key')
        self.capture = self.base / 'captures'
        self.capture.mkdir()
        self.script = self.base / 'openai_image.py'
        self.script.write_text(
            "import argparse, json, os, sys\n"
            "from pathlib import Path\n"
            "from PIL import Image\n"
            "p = argparse.ArgumentParser()\n"
            "p.add_argument('--status', action='store_true')\n"
            "p.add_argument('--prompt')\n"
            "p.add_argument('--prompt-file')\n"
            "p.add_argument('--output-dir')\n"
            "p.add_argument('--name')\n"
            "p.add_argument('--model')\n"
            "p.add_argument('--size')\n"
            "p.add_argument('--quality')\n"
            "p.add_argument('--format')\n"
            "p.add_argument('--timeout')\n"
            "p.add_argument('--reference')\n"
            "p.add_argument('--n', type=int, default=1)\n"
            "a = p.parse_args()\n"
            "if a.status:\n"
            "    print(json.dumps({'configured': True})); sys.exit(0)\n"
            "w, h = (int(v) for v in a.size.split('x'))\n"
            "out = Path(a.output_dir) / (a.name + '.png')\n"
            "Image.new('RGB', (w, h), '#775533').save(out)\n"
            "capture = Path(os.environ['CAPTURE_DIR']) / f\"key_{os.getpid()}_{a.size}.txt\"\n"
            "capture.write_text(os.environ.get('OPENAI_API_KEY', ''), encoding='utf-8')\n"
            "if a.reference:\n"
            "    capture.with_suffix('.png').write_bytes(Path(a.reference).read_bytes())\n"
            "print(json.dumps({'images': [{'path': str(out), 'sha256': 'fixture'}]}))\n",
            encoding='utf-8')
        self.config = cover_image.update(None, self.key, {
            'enabled': True, 'provider': 'openai_api_skill',
            'skillScript': str(self.script), 'apiKey': 'sk-skill-secret'})

    def test_skill_mode_passes_key_only_through_child_environment(self):
        out = self.base / 'covers'
        old = __import__('os').environ.get('CAPTURE_DIR')
        __import__('os').environ['CAPTURE_DIR'] = str(self.capture)
        try:
            covers = cover_image.generate_pair(
                self.config, self.key, out, 'S01E01', 'v001', prompt='雨夜重逢',
                name_prefix='S01E01_抖音封面')
        finally:
            if old is None:
                __import__('os').environ.pop('CAPTURE_DIR', None)
            else:
                __import__('os').environ['CAPTURE_DIR'] = old
        self.assertEqual(set(covers), {'portrait', 'landscape'})
        captured = sorted(path.read_text(encoding='utf-8') for path in self.capture.glob('key_*.txt'))
        self.assertEqual(captured, ['sk-skill-secret', 'sk-skill-secret'])
        for record in covers.values():
            with Image.open(record['path']) as image:
                self.assertGreater(image.width, 0)

    def test_skill_receives_the_same_reference_frame_for_both_covers(self):
        reference = _png_bytes(32, 24)
        with patch.dict(os.environ, {'CAPTURE_DIR': str(self.capture)}):
            cover_image.generate_pair(self.config, self.key, self.base / 'covers', 'S01E01', 'v001',
                                      prompt='保留画面中的人物和服装', reference_image=reference)
        self.assertEqual([p.read_bytes() for p in self.capture.glob('*.png')], [reference, reference])


class CoverRegistrationCase(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='cover-register-')
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.workspace = self.base / 'workspace'
        self.project = self.workspace / '01_剧集项目/测试剧目'
        self.ep = self.project / '02_分集制作/S01E01'
        self.script = self.ep / '01_剧本/S01E01_剧本_v001.md'
        self.script.parent.mkdir(parents=True)
        self.script.write_text('# S01E01 雨夜重逢\n\n周野在雨夜推开旧书店的门，发现林晚抱着那封没有寄出的信。',
                               encoding='utf-8')
        self.final = self.project / '03_交付成片/S01E01/待核验/S01E01_成片_v001.mp4'
        self.final.parent.mkdir(parents=True)
        self.final.write_bytes(b'final-v001')
        self.workflow = self.ep / '06_后期工程/工作流/S01E01_工作流_v001.json'
        atomic_json(self.workflow, {
            'project': '测试剧目', 'episode': 'S01E01', 'version': 'v001', 'status': 'edited',
            'finalVideo': {'path': self.final.relative_to(self.project).as_posix(),
                           'sha256': digest(self.final)},
            'publishing': {}, 'covers': {}, 'options': {'stopBeforePublish': True},
            'customField': {'preserve': True}})
        self.library = Library(self.base / 'data')
        self.pid = self.library.set_workspace(str(self.workspace))['projects'][0]['id']
        self.runner = WorkflowRunner(self.library)
        key = ensure_local_credential_key(self.library.data_dir / 'credential.key')
        self.library.config.setdefault('ai', {})['coverImage'] = cover_image.update(
            None, key, {'enabled': True, 'apiKey': 'sk-x'})

    def test_context_and_generation_register_both_covers(self):
        context = self.runner.cover_context(self.pid, 'S01E01')
        self.assertTrue(context['available'])
        self.assertEqual(context['title'], '雨夜重逢')
        self.assertIn('旧书店', context['prompt'])
        self.assertEqual(context['version'], 'v001')

        def fake_generate(config, credential_key, out_dir, episode, version, **kwargs):
            paths = {}
            for kind, label, size in [('portrait', '竖版_3x4', (30, 40)), ('landscape', '横版_4x3', (40, 30))]:
                path = Path(out_dir) / f'S01E01_抖音封面_{label}_v001.png'
                _write_png(path, *size)
                paths[kind] = {'path': str(path), 'sha256': digest(path),
                               'ratio': '3:4' if kind == 'portrait' else '4:3',
                               'provider': 'openai_images', 'model': 'gpt-image-1',
                               'observedAt': '2026-11-18T10:00:00+08:00'}
            return paths

        with patch.object(cover_image, 'generate_pair', fake_generate):
            result = self.runner.generate_cover(self.pid, 'S01E01', {
                'version': 'v001', 'prompt': '雨夜旧书店重逢，林晚抱着那封没有寄出的信，周野推门而入，昏黄灯光，电影感人像，横竖版都保留人物脸部。'})
        self.assertTrue(result['registered'], result['registrationError'])
        state = json.loads(self.workflow.read_text(encoding='utf-8'))
        self.assertEqual(state['covers']['portrait']['source'], 'script_generation')
        self.assertEqual(state['covers']['portrait']['path'],
                         '02_分集制作/S01E01/04_生成素材/图片/封面/v001/S01E01_抖音封面_竖版_3x4_v001.png')
        self.assertTrue(state['customField']['preserve'])
        self.assertEqual(state['coverGeneration']['title'], '雨夜重逢')
        task = {'projectRoot': str(self.project), 'episode': 'S01E01', 'version': 'v001'}
        candidates = publication.cover_candidates(task, state)
        self.assertEqual(Path(candidates['portrait']).name, 'S01E01_抖音封面_竖版_3x4_v001.png')
        self.assertEqual(Path(candidates['landscape']).name, 'S01E01_抖音封面_横版_4x3_v001.png')
        self.assertTrue(any(item['name'].endswith('竖版_3x4_v001.png') for item in result['detail']['images']))

    def test_published_version_cannot_be_regenerated(self):
        state = json.loads(self.workflow.read_text(encoding='utf-8'))
        state['publication'] = {'status': 'submitted'}
        atomic_json(self.workflow, state)
        with self.assertRaisesRegex(ValueError, '发布'):
            self.runner.generate_cover(self.pid, 'S01E01', {'version': 'v001'})

    def test_custom_prompt_works_without_script_video_or_workflow(self):
        self.workflow.unlink()
        self.script.unlink()
        self.final.unlink()
        context = self.runner.cover_context(self.pid, 'S01E01')
        self.assertTrue(context['available'])
        self.assertEqual(context['scripts'], [])
        self.assertEqual(context['version'], 'v001')
        with patch.object(llm_client.OpenAICompatibleClient, 'generate_image', _fake_image):
            result = self.runner.generate_cover(self.pid, 'S01E01', {
                'source': 'manual', 'title': '雨夜', 'prompt': '深夜书店，窗外下雨'})
        self.assertFalse(result['registered'])
        self.assertEqual(result['registrationError'], '')
        self.assertFalse(self.workflow.exists())
        self.assertIn('深夜书店，窗外下雨', result['prompt'])
        self.assertIn('“雨夜”', result['prompt'])
        self.assertEqual(len(result['covers']), 2)
        self.assertTrue(all(record['url'] for record in result['covers']))

    @unittest.skipUnless(shutil.which('ffmpeg'), 'FFmpeg is required for frame extraction')
    def test_imported_video_frame_generates_and_registers_both_exact_ratios(self):
        self.workflow.unlink()
        self.script.unlink()
        final = self.final.with_name('外部导入_v009.mp4')
        self.final.unlink()
        subprocess.run([
            shutil.which('ffmpeg'), '-loglevel', 'error', '-f', 'lavfi', '-i', 'color=red:s=96x64:d=1',
            '-f', 'lavfi', '-i', 'color=blue:s=96x64:d=1', '-filter_complex', 'concat=n=2:v=1:a=0',
            '-c:v', 'mpeg4', '-threads', '1', str(final),
        ], check=True, capture_output=True, timeout=30)
        context = self.runner.cover_context(self.pid, 'S01E01')
        video, = context['videos']
        self.assertEqual(context['scripts'], [])
        self.assertEqual(video['version'], 'v009')
        self.assertFalse(video['registered'])

        def render(client, *, reference_image, **kwargs):
            with Image.open(io.BytesIO(reference_image)) as ref:
                red, _, blue = ref.getpixel((20, 20))[:3]
                self.assertGreater(blue, red)
            return _fake_image(client, **kwargs)

        with patch.object(llm_client.OpenAICompatibleClient, 'generate_image', render):
            result = self.runner.generate_cover(self.pid, 'S01E01', {
                'source': 'video', 'videoId': video['id'], 'version': 'v009', 'frameTime': 1.2})
        self.assertTrue(result['registered'], result['registrationError'])
        path = self.workflow.with_name('S01E01_工作流_v009.json')
        state = json.loads(path.read_text(encoding='utf-8'))
        self.assertEqual(state['source']['type'], 'external_import')
        self.assertEqual(state['status'], 'ready_for_review')
        self.assertEqual(state['finalVideo']['sha256'], digest(final))
        self.assertEqual(state['coverGeneration']['video']['frameTime'], 1.2)
        self.assertEqual(state['covers']['portrait']['source'], 'video_frame')
        task = {'projectRoot': str(self.project), 'episode': 'S01E01', 'version': 'v009'}
        self.assertEqual(publication.missing_covers(task, state), [])

    def test_unversioned_import_can_retry_after_render_failure(self):
        self.workflow.unlink()
        self.script.unlink()
        self.final.rename(self.final.with_name('外部导入.mp4'))
        video, = self.runner.cover_context(self.pid, 'S01E01')['videos']
        self.assertEqual(video['version'], 'v001')

        def fail(*args, **kwargs):
            self.assertTrue(self.runner.has_active_work())
            with self.assertRaisesRegex(FileExistsError, '正在生成封面'):
                self.runner._assert_episode_available(self.project, self.pid, 'S01E01')
            self.runner._assert_episode_available(self.project, self.pid, 'S01E02')
            raise llm_client.LlmError('服务暂时不可用')

        request = {'source': 'video', 'videoId': video['id'], 'frameTime': 0}
        with patch.object(cover_generation, '_extract_frame', return_value=_png_bytes(32, 24)), \
                patch.object(cover_image, 'generate_pair', side_effect=fail):
            with self.assertRaisesRegex(ValueError, '服务暂时不可用'):
                self.runner.generate_cover(self.pid, 'S01E01', request)
        self.assertFalse(self.workflow.exists())
        self.assertFalse(self.runner.has_active_work())
        with patch.object(cover_generation, '_extract_frame', return_value=_png_bytes(32, 24)), \
                patch.object(llm_client.OpenAICompatibleClient, 'generate_image', _fake_image):
            result = self.runner.generate_cover(self.pid, 'S01E01', request)
        self.assertTrue(result['registered'], result['registrationError'])
        self.assertEqual(result['version'], 'v001')
        self.assertTrue(self.workflow.is_file())

    def test_stale_video_request_is_rejected_before_generation(self):
        video, = self.runner.cover_context(self.pid, 'S01E01')['videos']
        with patch.object(cover_image, 'generate_pair') as render:
            for change, error in [({'version': 'v007'}, '版本已变化'), ({'videoId': 'other'}, '请选择本集'),
                                  ({'frameTime': -1}, '选择参考画面')]:
                payload = {'source': 'video', 'videoId': video['id'], 'version': 'v001', 'frameTime': 0, **change}
                with self.subTest(change=change), self.assertRaisesRegex(ValueError, error):
                    self.runner.generate_cover(self.pid, 'S01E01', payload)
            render.assert_not_called()

    def test_registered_cover_wins_over_archived_canonical_images(self):
        state = json.loads(self.workflow.read_text(encoding='utf-8'))
        directory = self.ep / '04_生成素材/图片/封面/v001'
        directory.mkdir(parents=True)
        registered = directory / 'S01E01_抖音封面_竖版_3x4_v001_20261118.png'
        _write_png(registered, 30, 40)
        _write_png(directory / 'S01E01_抖音封面_竖版_3x4_v001.png', 30, 40)
        _write_png(directory / 'S01E01_抖音封面_竖版_3x4_v001_old.png', 30, 40)
        state['covers'] = {'portrait': {'path': registered.relative_to(self.project).as_posix(),
                                        'sha256': digest(registered)}}
        task = {'projectRoot': str(self.project), 'episode': 'S01E01', 'version': 'v001'}
        self.assertEqual(publication.cover_candidates(task, state)['portrait'], registered)


class _CatalogResponse:
    def __init__(self, payload, status: int = 200, text: str = ''):
        self._payload, self.status_code, self.text = payload, status, text

    def json(self):
        return self._payload


class OpenAICompatibleListModelsCase(unittest.TestCase):
    def test_reads_object_and_list_payloads(self):
        client = llm_client.OpenAICompatibleClient(base_url='https://example.test/v1', api_key='sk-x')
        with patch.object(client.session, 'get',
                          return_value=_CatalogResponse({'data': [{'id': 'gpt-image-1'}, {'id': 'gpt-4o'}]})):
            rows = client.list_models()
        self.assertEqual({row['id'] for row in rows}, {'gpt-image-1', 'gpt-4o'})
        with patch.object(client.session, 'get',
                          return_value=_CatalogResponse([{'id': 'custom-image-model'}])):
            rows = client.list_models()
        self.assertEqual([row['id'] for row in rows], ['custom-image-model'])

    def test_auth_failure_is_explicit(self):
        client = llm_client.OpenAICompatibleClient(base_url='https://example.test/v1', api_key='bad')
        response = _CatalogResponse({'error': {'message': 'invalid api key'}}, status=401, text='invalid api key')
        with patch.object(client.session, 'get', return_value=response), \
                self.assertRaisesRegex(llm_client.LlmAuthError, '鉴权失败'):
            client.list_models()

    def test_reference_uses_multipart_image_edits(self):
        client = llm_client.OpenAICompatibleClient(base_url='https://example.test/v1', api_key='sk-x')
        reference = _png_bytes(32, 24)
        generated = _png_bytes(40, 30)
        response = _CatalogResponse({'data': [{'b64_json': base64.b64encode(generated).decode('ascii')}]})
        with patch.object(client.session, 'post', return_value=response) as post:
            result = client.generate_image(prompt='保留人物表情', model='gpt-image-1', reference_image=reference)
        self.assertEqual(result, generated)
        args, kwargs = post.call_args
        self.assertEqual(args[0], 'https://example.test/v1/images/edits')
        self.assertNotIn('Content-Type', kwargs['headers'])
        self.assertEqual(kwargs['files']['image[]'], ('reference.png', reference, 'image/png'))
        self.assertEqual(kwargs['data']['prompt'], '保留人物表情')


class CoverModelsApiCase(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='cover-models-api-')
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        app = create_app(data_dir=self.base / 'data', configure_app=register)
        self.addCleanup(app.state.engine.close)
        self.client = TestClient(app, base_url='http://127.0.0.1')
        self.runner = app.state.drama_runner

    def test_route_forwards_unsaved_fields_and_maps_value_errors(self):
        catalog = {'models': [{'id': 'gpt-image-1', 'label': 'gpt-image-1', 'image': True}],
                   'total': 1, 'filtered': True, 'message': '已筛选 1 个图片模型（上游共 1 个）。'}
        with patch.object(self.runner, 'cover_models', return_value=catalog) as mocked:
            response = self.client.post('/api/drama/ai/cover-models', json={
                'provider': 'openai_images', 'baseUrl': 'https://example.test/v1', 'apiKey': 'sk-temp'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['models'][0]['id'], 'gpt-image-1')
        mocked.assert_called_once_with({'provider': 'openai_images', 'baseUrl': 'https://example.test/v1',
                                        'apiKey': 'sk-temp'})
        with patch.object(self.runner, 'cover_models', side_effect=ValueError('请先填写生图 API Key，再拉取模型')):
            response = self.client.post('/api/drama/ai/cover-models', json={})
        self.assertEqual(response.status_code, 400)
        self.assertIn('API Key', response.json()['detail'])


if __name__ == '__main__':
    unittest.main()
