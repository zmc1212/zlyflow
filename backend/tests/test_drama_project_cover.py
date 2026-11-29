"""Project-level collection covers for the project library."""
from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from backend.app import llm_client
from backend.app.drama import cover_image, project_cover
from backend.app.drama.library import Library, digest
from backend.app.drama.runner import WorkflowRunner
from backend.app.local_credential_key import ensure_local_credential_key


def _png_bytes(width: int, height: int) -> bytes:
    buffer = io.BytesIO()
    Image.new('RGB', (width, height), '#442266').save(buffer, format='PNG')
    return buffer.getvalue()


class ProjectCoverCase(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='project-cover-')
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.workspace = self.base / 'workspace'
        self.project = self.workspace / '01_剧集项目/测试剧目'
        for episode, version, text in [
                ('S01E01', 'v001', '# 第一集 雨夜重逢\n\n周野在雨夜推开旧书店的门，发现林晚抱着那封没有寄出的信。'),
                ('S01E02', 'v002', '# 第二集 灯下告白\n\n林晚把信放到灯下，周野终于说出藏了很久的话。')]:
            path = self.project / f'02_分集制作/{episode}/01_剧本/{episode}_剧本_{version}.md'
            path.parent.mkdir(parents=True)
            path.write_text(text, encoding='utf-8')
        self.library = Library(self.base / 'data')
        self.pid = self.library.set_workspace(str(self.workspace))['projects'][0]['id']
        self.runner = WorkflowRunner(self.library)
        key = ensure_local_credential_key(self.library.data_dir / 'credential.key')
        self.library.config.setdefault('ai', {})['coverImage'] = cover_image.update(
            None, key, {'enabled': True, 'apiKey': 'sk-x'})

    def _fake_generate(self, config, credential_key, out_dir, name, prompt, **kwargs):
        path = Path(out_dir) / f'{name}.png'
        path.write_bytes(_png_bytes(1080, 1080))
        return {'path': str(path), 'sha256': digest(path), 'ratio': '1:1',
                'width': 1080, 'height': 1080, 'provider': 'openai_images',
                'model': 'gpt-image-1', 'observedAt': '2026-11-18T10:00:00+08:00'}

    def test_context_uses_newest_script_and_project_title(self):
        context = self.runner.project_cover_context(self.pid)
        self.assertTrue(context['available'])
        self.assertEqual(context['projectName'], '测试剧目')
        self.assertEqual(context['title'], '测试剧目')
        self.assertEqual(context['episode'], 'S01E02')
        self.assertEqual(context['scriptName'], 'S01E02_剧本_v002.md')
        self.assertIn('灯下告白', context['prompt'])
        self.assertIn('1:1', context['prompt'])
        self.assertIn('1080×1080', context['prompt'])
        self.assertIsNone(context['existing'])
        self.assertEqual([item['episode'] for item in context['scripts']], ['S01E02', 'S01E01'])

    def test_generation_writes_versioned_cover_prompt_record_and_manifest(self):
        with patch.object(cover_image, 'generate_project_cover', self._fake_generate):
            result = self.runner.generate_project_cover(self.pid, {'scriptId': '', 'title': '', 'prompt': ''})
        self.assertEqual(result['version'], 'v001')
        self.assertEqual(result['cover']['ratio'], '1:1')
        image = self.project / result['cover']['path']
        self.assertTrue(image.is_file())
        with Image.open(image) as opened:
            self.assertEqual(opened.size, (1080, 1080))
        self.assertEqual(image.parent.name, 'v001')
        self.assertEqual(image.parent.parent.name, '合集')
        self.assertTrue((self.project / result['promptPath']).is_file())
        record = json.loads((self.project / result['recordPath']).read_text(encoding='utf-8'))
        self.assertEqual(record['kind'], 'project_collection_cover')
        self.assertEqual(record['image']['sha256'], digest(image))
        manifest = json.loads((self.project / project_cover.MANIFEST).read_text(encoding='utf-8'))
        self.assertEqual(manifest['image']['path'], result['cover']['path'])
        self.assertEqual(result['project']['coverPath'], str(image))
        self.assertTrue(result['project']['cover'])

        # The explicit manifest must win over a later-sorting old collection image.
        old = self.project / '01_公共资产/封面/合集封面_v999.png'
        old.write_bytes(_png_bytes(40, 25))
        from backend.app.drama.library import collection_cover
        self.assertEqual(collection_cover(self.project), image)

    def test_regeneration_uses_a_new_version_and_keeps_old_image(self):
        with patch.object(cover_image, 'generate_project_cover', self._fake_generate):
            first = self.runner.generate_project_cover(self.pid, {})
            second = self.runner.generate_project_cover(self.pid, {})
        self.assertEqual(first['version'], 'v001')
        self.assertEqual(second['version'], 'v002')
        self.assertTrue((self.project / first['cover']['path']).is_file())
        self.assertTrue((self.project / second['cover']['path']).is_file())
        manifest = json.loads((self.project / project_cover.MANIFEST).read_text(encoding='utf-8'))
        self.assertEqual(manifest['version'], 'v002')

    def test_project_without_scripts_explains_the_blocker(self):
        empty = Library(self.base / 'empty-data')
        workspace = self.base / 'empty-workspace'
        (workspace / '01_剧集项目/空白剧/02_分集制作').mkdir(parents=True)
        pid = empty.set_workspace(str(workspace))['projects'][0]['id']
        runner = WorkflowRunner(empty)
        context = runner.project_cover_context(pid)
        self.assertFalse(context['available'])
        self.assertIn('剧本', context['unavailableReason'])
        with self.assertRaisesRegex(ValueError, '剧本'):
            runner.generate_project_cover(pid, {})


class ProjectCoverRenderingCase(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='project-cover-render-')
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        key = ensure_local_credential_key(self.base / 'credential.key')
        self.config = cover_image.update(None, key, {'enabled': True, 'apiKey': 'sk-x'})
        self.key = key

    def test_renders_1080_square_image_without_overwrite(self):
        requested_sizes = []

        def fake_generate(self_client, *, prompt, model, size, timeout):
            requested_sizes.append(size)
            width, height = (int(value) for value in size.split('x'))
            return _png_bytes(width, height)

        out = self.base / 'covers'
        with patch.object(llm_client.OpenAICompatibleClient, 'generate_image', fake_generate):
            first = cover_image.generate_project_cover(
                self.config, self.key, out, '测试剧目_合集封面_1080x1080_v001',
                '雨夜旧书店重逢', digest_fn=digest)
            second = cover_image.generate_project_cover(
                self.config, self.key, out, '测试剧目_合集封面_1080x1080_v001',
                '雨夜旧书店重逢', digest_fn=digest, avoid_overwrite=True)
        path = Path(first['path'])
        self.assertEqual(requested_sizes, ['1024x1024', '1024x1024'])
        self.assertEqual(first['ratio'], '1:1')
        self.assertEqual(first['outputSize'], '1080x1080')
        self.assertEqual(path.name, '测试剧目_合集封面_1080x1080_v001.png')
        with Image.open(path) as image:
            self.assertEqual(image.size, (1080, 1080))
        self.assertNotEqual(second['path'], first['path'])
        self.assertTrue(path.is_file())


if __name__ == '__main__':
    unittest.main()
