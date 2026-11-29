"""Agent isolation, ACP lifecycle and client-side services, entirely offline."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from backend.app.drama.acp_client import AcpClient
from backend.app.drama.acp_host import AcpHost
from backend.app.drama.agents import process_argv
from backend.app.drama.library import Library
from backend.app.drama.runner import WorkflowRunner
from backend.app.drama.session_cleanup import published_session


class AgentCase(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.project = self.root / 'workspace/01_剧集项目/Agent测试'
        (self.project / '02_分集制作/S01E01').mkdir(parents=True)
        self.skill = self.root / 'SKILL.md'
        self.skill.write_text('fixture skill', encoding='utf-8')
        self.fixture = Path(__file__).parent / 'fixtures/acp_agent.py'
        self.calls = self.root / 'calls.jsonl'
        self.library = Library(self.root / 'data')
        self.pid = self.library.set_workspace(str(self.root / 'workspace'))['projects'][0]['id']
        self.runner = WorkflowRunner(self.library)
        self.configure()

    def configure(self, *flags, full_access=True):
        return self.runner.save_settings({'agentId': 'acp', 'skillPath': str(self.skill), 'fullAccess': full_access,
            'model': '', 'agentConfigs': {'acp': {'executable': sys.executable,
                'args': [str(self.fixture), '--calls', str(self.calls), *flags], 'model': ''}}})

    def wait(self, identifier, status=None):
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            task = self.runner.get(identifier)
            if (status and task['status'] == status) or (not status and not self.runner.has_active_work()):
                return task
            time.sleep(.01)
        self.fail('Fixture task did not finish: ' + str(task))

    def start(self):
        return self.runner.start(self.pid, 'S01E01', 'v001', 'review', '')

    def messages(self):
        return [json.loads(line) for line in self.calls.read_text(encoding='utf-8').splitlines()]

    def test_settings_profiles_do_not_mix_agent_models_or_paths(self):
        saved = self.runner.save_settings({'agentId': 'codex', 'codexExe': sys.executable,
            'skillPath': str(self.skill), 'model': 'codex-only'})
        self.assertEqual(saved['agentId'], 'codex')
        self.assertEqual(self.runner.settings('acp')['model'], '')
        self.assertIn('qoder', [a['id'] for a in saved['agents']])
        self.assertEqual(self.runner.settings('acp')['agentArgs'][0], str(self.fixture))
        self.library.config['ai']['agentConfigs']['qoder']['executable'] = ''
        with patch('backend.app.drama.agents.discover', return_value=''), self.assertRaises(ValueError):
            self.runner.start(self.pid, 'S01E01', 'v001', 'review', '', 'qoder')

    def test_handshake_catalog_never_creates_a_session_or_prompt(self):
        result = self.runner.models('acp')
        self.assertTrue(result['connectionVerified'])
        self.assertEqual(result['models'], [])
        self.assertEqual([m.get('method') for m in self.messages()], ['initialize'])

    def test_acp_host_and_original_session_resume_use_task_snapshot(self):
        self.configure('--host', '--fenced')
        task = self.wait(self.start()['id'])
        self.assertEqual(task['status'], 'completed', task['message'])
        self.assertEqual(task['transport'], 'acp')
        self.assertEqual(task['model'], 'fixture/default')
        self.assertTrue((self.project / 'host-probe.txt').is_file())
        old_settings = task['settings']
        self.configure('--invalid')
        task = self.wait(self.runner.resume(task['id'], '', 'fixture/custom')['id'])
        self.assertEqual(task['status'], 'completed', task['message'])
        self.assertEqual(task['sessionId'], 'acp-fixture-session')
        self.assertEqual(task['settings']['agentArgs'], old_settings['agentArgs'])
        self.assertEqual(task['model'], 'fixture/custom')
        methods = [m.get('method') for m in self.messages()]
        self.assertEqual(methods.count('session/new'), 1)
        self.assertEqual(methods.count('session/load'), 1)
        self.assertIn('session/set_config_option', methods)
        self.assertFalse(published_session({**task, 'target': 'publish'}))

    def test_explicit_permission_reply_and_disconnect_require_no_new_session(self):
        self.configure(full_access=False)
        task = self.wait(self.start()['id'], 'waiting_for_input')
        requests = self.runner.pending_requests(task['id'])
        self.assertEqual(len(requests), 1)
        self.runner.reply_request(task['id'], requests[0]['id'], 'accept')
        task = self.wait(task['id'])
        self.assertEqual(task['status'], 'completed', task['message'])

    def test_invalid_final_output_is_not_success(self):
        self.configure('--invalid')
        task = self.wait(self.start()['id'])
        self.assertEqual(task['status'], 'needs_user')
        self.assertFalse((self.runner.directory / task['id'] / 'result.json').exists())

    def test_missing_resume_capability_never_creates_replacement_session(self):
        self.configure('--no-resume')
        task = self.wait(self.start()['id'])
        self.assertEqual(task['status'], 'completed', task['message'])
        self.assertFalse(task['agentCapabilities']['resume'])
        task = self.wait(self.runner.resume(task['id'], '')['id'])
        self.assertEqual(task['status'], 'failed')
        self.assertEqual(sum(m.get('method') == 'session/new' for m in self.messages()), 1)
        self.assertEqual(sum(m.get('method') == 'session/prompt' for m in self.messages()), 1)

    def test_disconnect_retains_session_and_does_not_retry(self):
        self.configure('--disconnect')
        task = self.wait(self.start()['id'])
        self.assertEqual(task['status'], 'failed')
        self.assertEqual(task['sessionId'], 'acp-fixture-session')
        self.assertEqual(sum(m.get('method') == 'session/prompt' for m in self.messages()), 1)

    def test_peer_exit_after_response_keeps_the_completed_result(self):
        self.configure('--exit-after-result')
        task = self.wait(self.start()['id'])
        self.assertEqual(task['status'], 'completed', task['message'])

    def test_persistent_permission_is_never_automatically_granted(self):
        self.configure('--persistent-only')
        task = self.wait(self.start()['id'], 'waiting_for_input')
        request = self.runner.pending_requests(task['id'])[0]
        self.assertFalse(request['canAccept'])
        self.runner.reply_request(task['id'], request['id'], 'cancel')
        self.assertEqual(self.wait(task['id'])['status'], 'completed')
        reply = next(m for m in self.messages() if m.get('id') == 'permission' and 'result' in m)
        self.assertEqual(reply['result']['outcome'], {'outcome': 'cancelled'})

    def test_stop_terminates_the_connection_without_rerunning(self):
        self.configure('--slow')
        task = self.wait(self.start()['id'], 'running')
        self.runner.stop(task['id'])
        task = self.wait(task['id'])
        self.assertEqual(task['status'], 'interrupted')
        self.assertTrue(task['sessionId'])
        self.assertFalse(self.runner.clients)

    def test_version_negotiation_and_restricted_host_boundaries(self):
        self.configure('--wrong-version')
        with self.assertRaises(ValueError):
            self.runner.models('acp')
        host = AcpHost(str(self.project), False, readable_files=[str(self.skill)])
        self.assertEqual(host.handle('fs/read_text_file', {'path': str(self.skill)})['content'], 'fixture skill')
        with self.assertRaises(ValueError):
            host.handle('fs/write_text_file', {'path': str(self.skill), 'content': 'changed'})
        with self.assertRaises(ValueError):
            host.handle('terminal/create', {'command': sys.executable})
        self.assertEqual(self.skill.read_text(encoding='utf-8'), 'fixture skill')

    def test_windows_npm_shims_quote_arguments_and_reject_shell_expansion(self):
        with patch('backend.app.drama.agents.os.name', 'nt'):
            command = process_argv('C:/Agent Tools/qoder.cmd', ['--acp'])
            self.assertTrue(command.endswith(' ""C:/Agent Tools/qoder.cmd" "--acp""'))
            with self.assertRaises(ValueError):
                process_argv('C:/qoder.cmd', ['%TOKEN%'])

    @unittest.skipUnless(os.name == 'nt', 'Windows batch shim execution')
    def test_windows_npm_shim_executes_from_unicode_path_with_spaces(self):
        directory = self.root / '中文 Agent Tools'
        directory.mkdir()
        shim = directory / 'agent test.cmd'
        shim.write_bytes(b'@echo off\r\nif "%~1"=="--acp" if "%~2"=="value with space" echo ACP_SHIM_OK\r\n')
        result = subprocess.run(process_argv(str(shim), ['--acp', 'value with space']), capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), b'ACP_SHIM_OK')
