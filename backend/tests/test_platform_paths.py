"""Platform path rules for Windows, macOS and Linux; no real user directories are touched."""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from backend.app import platform_paths
from backend.app.drama import agents, browser_channel
from backend.app.standalone import bootstrap

APP = 'com.zly.dramamanager'


class DataDirCase(unittest.TestCase):
    def test_windows_uses_local_app_data(self):
        with patch.object(platform_paths.sys, 'platform', 'win32'), \
                patch.dict(os.environ, {'LOCALAPPDATA': r'C:\Users\me\AppData\Local'}, clear=False):
            self.assertEqual(platform_paths.default_data_dir(),
                             Path(r'C:\Users\me\AppData\Local') / APP)

    def test_windows_without_local_app_data_uses_the_user_profile(self):
        env = {key: value for key, value in os.environ.items() if key not in {'LOCALAPPDATA', 'HOME'}}
        env['USERPROFILE'] = r'C:\Users\me'
        with patch.object(platform_paths.sys, 'platform', 'win32'), patch.dict(os.environ, env, clear=True):
            self.assertEqual(platform_paths.default_data_dir(),
                             Path(r'C:\Users\me') / 'AppData' / 'Local' / APP)

    def test_macos_uses_application_support(self):
        with patch.object(platform_paths.sys, 'platform', 'darwin'), \
                patch.dict(os.environ, {'HOME': '/Users/me'}, clear=True):
            self.assertEqual(platform_paths.default_data_dir(),
                             Path('/Users/me/Library/Application Support') / APP)

    def test_linux_honours_xdg_data_home(self):
        with patch.object(platform_paths.sys, 'platform', 'linux'), \
                patch.dict(os.environ, {'XDG_DATA_HOME': '/data/xdg'}, clear=True):
            self.assertEqual(platform_paths.default_data_dir(), Path('/data/xdg') / APP)

    def test_linux_defaults_to_local_share(self):
        with patch.object(platform_paths.sys, 'platform', 'linux'), \
                patch.dict(os.environ, {'HOME': '/home/me'}, clear=True):
            self.assertEqual(platform_paths.default_data_dir(),
                             Path('/home/me/.local/share') / APP)

    def test_backend_bootstrap_uses_the_same_resolution(self):
        with patch.object(platform_paths.sys, 'platform', 'darwin'), \
                patch.dict(os.environ, {'HOME': '/Users/me'}, clear=True):
            self.assertEqual(bootstrap.default_data_dir(),
                             Path('/Users/me/Library/Application Support') / APP)


class GuiPathCase(unittest.TestCase):
    def test_only_macos_needs_gui_directories(self):
        with patch.object(platform_paths.sys, 'platform', 'win32'):
            self.assertEqual(platform_paths.gui_path_dirs(), ())
            self.assertEqual(platform_paths.ensure_gui_path(), [])

    def test_macos_prepends_existing_directories_once(self):
        with tempfile.TemporaryDirectory() as temporary:
            brew = Path(temporary) / 'homebrew/bin'
            brew.mkdir(parents=True)
            missing = Path(temporary) / 'missing/bin'
            with patch.object(platform_paths.sys, 'platform', 'darwin'), \
                    patch.object(platform_paths, '_DARWIN_GUI_PATHS', (str(brew), str(missing))), \
                    patch.dict(os.environ, {'PATH': '/usr/bin'}, clear=True):
                self.assertEqual(platform_paths.ensure_gui_path(), [brew])
                self.assertEqual(os.environ['PATH'], f'{brew}{os.pathsep}/usr/bin')
                self.assertEqual(platform_paths.ensure_gui_path(), [])


class ChromeCase(unittest.TestCase):
    def test_macos_candidates_point_at_the_application_bundle(self):
        with patch.object(platform_paths.sys, 'platform', 'darwin'), \
                patch.object(browser_channel.Path, 'home', return_value=Path('/Users/me')):
            candidates = browser_channel.chrome_candidates()
        self.assertEqual(candidates[0],
                         Path('/Applications/Google Chrome.app/Contents/MacOS/Google Chrome'))
        self.assertEqual(candidates[1],
                         Path('/Users/me/Applications/Google Chrome.app/Contents/MacOS/Google Chrome'))

    def test_windows_candidates_keep_the_existing_install_locations(self):
        with patch.object(platform_paths.sys, 'platform', 'win32'), \
                patch.dict(os.environ, {'LOCALAPPDATA': r'C:\Users\me\AppData\Local'}, clear=False):
            candidates = browser_channel.chrome_candidates()
        self.assertEqual(len(candidates), 3)
        self.assertTrue(str(candidates[2]).replace('\\', '/').endswith('Local/Google/Chrome/Application/chrome.exe'))


class AgentDiscoveryCase(unittest.TestCase):
    def test_path_hit_wins_over_install_locations(self):
        def which(name):
            return '/opt/homebrew/bin/codex' if name == 'codex' else None
        with patch.object(agents.shutil, 'which', side_effect=which):
            self.assertEqual(agents.discover('codex'), '/opt/homebrew/bin/codex')

    def test_macos_falls_back_to_the_local_codex_bin(self):
        with tempfile.TemporaryDirectory() as temporary:
            cli = Path(temporary) / '.codex/bin/codex'
            cli.parent.mkdir(parents=True)
            cli.write_text('#!/bin/sh\n', encoding='utf-8')
            with patch.object(agents.shutil, 'which', return_value=None), \
                    patch.object(platform_paths.sys, 'platform', 'darwin'), \
                    patch.object(agents.Path, 'home', return_value=Path(temporary)):
                self.assertEqual(agents.discover('codex'), str(cli))

    def test_unknown_agent_stays_rejected(self):
        with self.assertRaises(ValueError):
            agents.discover('nonexistent-agent')


if __name__ == '__main__':
    unittest.main()
