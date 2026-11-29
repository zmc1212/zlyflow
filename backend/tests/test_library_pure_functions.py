"""library.py 模块级纯函数的行为基线：natural / identity / safe_path / version_of / UNIT。"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from backend.app.drama.library import UNIT, identity, natural, safe_path, version_of

REPO_TMP = Path(__file__).resolve().parents[2] / 'tmp'


class NaturalCase(unittest.TestCase):
    """natural() 自然排序键：大小写、多段数字与中文。"""

    def test_case_insensitive(self):
        self.assertEqual(natural('IMG_002.PNG'), natural('img_002.png'), '大小写不同应生成相同键')

    def test_lowercases_text_segments(self):
        self.assertEqual(natural('ABC'), ['abc'], '文本段应转为小写')

    def test_multi_digit_segments(self):
        self.assertEqual(natural('IMG_002.PNG'), ['img_', 2, '.png'], '数字段应转为整数')
        self.assertEqual(natural('v12a3'), ['v', 12, 'a', 3, ''], '多段数字应逐一转整数，尾部保留空串')

    def test_chinese_text(self):
        self.assertEqual(natural('第10集'), ['第', 10, '集'], '中文与数字混排应拆分出整数')

    def test_numeric_ordering(self):
        self.assertLess(natural('a9'), natural('a10'), '数字段应按数值比较，9 在 10 之前')
        names = ['img10', 'img2', 'IMG_10', 'img_2', '第10集', '第2集']
        self.assertEqual(sorted(names, key=natural),
                         ['img2', 'img10', 'img_2', 'IMG_10', '第2集', '第10集'],
                         '自然排序应按数值而非字典序')

    def test_empty_string(self):
        self.assertEqual(natural(''), [''], '空字符串应返回单个空串')


class IdentityCase(unittest.TestCase):
    """identity() 的稳定性与截断长度。"""

    def test_known_value(self):
        self.assertEqual(identity('abc'), 'ba7816bf8f01cfea414140de', 'sha256 截断前 24 位应为固定值')

    def test_stable_and_distinct(self):
        self.assertEqual(identity('测试剧目/S01E01'), identity('测试剧目/S01E01'),
                         '同一输入必须得到同一 ID')
        self.assertNotEqual(identity('a'), identity('b'), '不同输入必须得到不同 ID')

    def test_truncated_to_24_hex_chars(self):
        for value in ['x', '中文输入', 'x' * 10000]:
            result = identity(value)
            self.assertEqual(len(result), 24, 'ID 必须截断为 24 位')
            self.assertTrue(all(char in '0123456789abcdef' for char in result),
                            'ID 必须只含小写十六进制字符')


class SafePathCase(unittest.TestCase):
    """safe_path() 的目录围栏行为，只测函数本身。"""

    def setUp(self):
        REPO_TMP.mkdir(exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(prefix='library-pure-safepath-test-', dir=REPO_TMP)
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()

    def test_legal_subpath_resolved(self):
        result = safe_path(self.root, '02_分集制作/S01E01/a.png')
        self.assertEqual(result, (self.root / '02_分集制作/S01E01/a.png').resolve(),
                         '合法子路径应解析为根内路径')
        self.assertEqual(safe_path(self.root, 'a\\b.png'), (self.root / 'a/b.png').resolve(),
                         '反斜杠应按分隔符归一化')
        self.assertEqual(safe_path(self.root, '.'), self.root, '根目录自身合法')

    def test_absolute_path_inside_root_allowed(self):
        raw = str(self.root / 'sub' / 'a.png')
        self.assertEqual(safe_path(self.root, raw), (self.root / 'sub/a.png').resolve(),
                         '根内绝对路径应放行')

    def test_parent_escape_rejected(self):
        for raw in ['../outside.png', 'sub/../../outside.png', '..']:
            with self.assertRaises(ValueError) as ctx:
                safe_path(self.root, raw)
            self.assertIn('文件不在本剧目录内', str(ctx.exception), f'越界路径 {raw} 应被拒绝')

    def test_absolute_outside_rejected(self):
        outside = self.root.parent / '剧外目录一定不存在.png'
        with self.assertRaises(ValueError) as ctx:
            safe_path(self.root, str(outside))
        self.assertIn('文件不在本剧目录内', str(ctx.exception), '根外绝对路径应被拒绝')

    def test_symlink_inside_resolves_and_outside_rejected(self):
        inside = self.root / '真实目录'
        inside.mkdir()
        (inside / 'a.png').write_bytes(b'x')
        outside = tempfile.TemporaryDirectory(prefix='library-pure-outside-test-', dir=REPO_TMP)
        self.addCleanup(outside.cleanup)
        outside_dir = Path(outside.name).resolve()
        link_inside = self.root / '内链'
        link_outside = self.root / '外链'
        if not self._make_link(link_inside, inside) or not self._make_link(link_outside, outside_dir):
            self.skipTest('当前环境不支持创建符号链接或联接点')
        self.assertEqual(safe_path(self.root, '内链/a.png'), (inside / 'a.png').resolve(),
                         '指向根内的链接应解析为真实目标路径')
        with self.assertRaises(ValueError) as ctx:
            safe_path(self.root, '外链/a.png')
        self.assertIn('文件不在本剧目录内', str(ctx.exception), '通过链接逃逸出根目录应被拒绝')

    @staticmethod
    def _make_link(link: Path, target: Path) -> bool:
        """优先创建符号链接；无特权时（Windows）退回目录联接点，两者都是 is_link 认定的链接形态。"""
        try:
            os.symlink(target, link, target_is_directory=True)
            return True
        except (OSError, NotImplementedError):
            pass
        if sys.platform != 'win32':
            return False
        result = subprocess.run(['cmd', '/c', 'mklink', '/J', str(link), str(target)],
                                capture_output=True, encoding='utf-8', errors='replace',
                                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        return result.returncode == 0


class VersionOfCase(unittest.TestCase):
    """version_of() 的 VERSION 正则匹配。"""

    def test_padded_v001(self):
        self.assertEqual(version_of('04_生成素材/视频/v001/成片.mp4'), 'v001', '三位版本应保持编号')

    def test_unpadded_v1(self):
        self.assertEqual(version_of('S01E01_剧本_v1.md'), 'v001', '单位数版本应补齐三位')

    def test_nested_version_last_wins(self):
        self.assertEqual(version_of('a/v1/b/v2/c.mp4'), 'v002', '嵌套多版本应取最后一个')

    def test_backslash_normalized(self):
        self.assertEqual(version_of('02_分集制作\\S01E01\\v2\\out.mp4'), 'v002', 'Windows 反斜杠应先归一化')

    def test_case_insensitive(self):
        self.assertEqual(version_of('V2/shot.mp4'), 'v002', '大写 V 同样计为版本')

    def test_no_version_fallback(self):
        self.assertEqual(version_of('clip.mp4'), '未标版本', '无版本标记应返回未标版本')
        self.assertEqual(version_of('rev2.mp4'), '未标版本', 'rev2 不是版本标记')

    def test_version_boundary_requires_delimiter(self):
        self.assertEqual(version_of('v1v2.mp4'), '未标版本', '版本号后未紧跟分隔符不算版本')
        self.assertEqual(version_of('v10'), 'v010', '整串纯版本名也算版本')


class UnitRegexCase(unittest.TestCase):
    """UNIT 正则的 U01 / SH01 单元提取。"""

    def test_u_unit_extraction(self):
        match = UNIT.search('02_分集制作/S01E01/U01_视频_v001.mp4')
        self.assertIsNotNone(match, '标准单元命名应命中 U 单元')
        self.assertEqual(match.group(1), 'U01', '应提取 U01')

    def test_sh_unit_extraction(self):
        self.assertEqual(UNIT.search('shots/SH02_v001.mp4').group(1), 'SH02', '应提取 SH02')

    def test_lowercase_kept_as_captured(self):
        self.assertEqual(UNIT.search('u03_a.png').group(1), 'u03', '小写单元按原文捕获，由调用方转大写')

    def test_greedy_digits(self):
        self.assertEqual(UNIT.search('U011_a.mp4').group(1), 'U011', '数字段应整体捕获')

    def test_delimiter_required(self):
        self.assertIsNone(UNIT.search('xU01_a.mp4'), '前缀粘连字母不应命中')
        self.assertIsNone(UNIT.search('AU01.png'), '粘连字母不应命中')
        self.assertIsNone(UNIT.search('U_a.png'), 'U 后必须有数字')

    def test_start_and_end_anchors(self):
        self.assertEqual(UNIT.search('U01').group(1), 'U01', '整串单元名应命中')
        self.assertEqual(UNIT.search('U01.mp4').group(1), 'U01', '句点分隔应命中')
        self.assertEqual(UNIT.search('v001_U02.png').group(1), 'U02', '下划线分隔应命中')


if __name__ == '__main__':
    unittest.main()
