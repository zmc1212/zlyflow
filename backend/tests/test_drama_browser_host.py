"""The manager only keeps spending publication turns while a usable browser access host is inherited."""
from __future__ import annotations

import contextlib
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from backend.app.drama import browser_host, publication
from backend.app.drama.library import Library, atomic_json, digest, read_json, stamp
from backend.app.drama.publication_handoff import browser_host_unavailable
from backend.app.drama.runner import WorkflowRunner

HOST_MESSAGE = 'Codex 无法连接浏览器：The browser access host is unavailable'
POLICY_MESSAGE = 'Browsers: Error: Local browser use is disabled in Work settings'
# Verbatim from the live S01E22 v016 turn on 2026-11-04: Codex answers in the session language.
CODEX_CHINESE_MESSAGE = ('S01E22 v016 成片与人工审看快照一致，工作流中没有发布回执。当前执行器的浏览器访问宿主仍不可用，'
                         '无法核验 Chrome 账号或平台状态；本次未上传或提交。需接通本执行器的正常浏览器通道后续跑。')
INSTANCE = '"964c6802-0362-4414-8385-2550a0634378"'
EXECUTORS = {
    'native_plugin': f'[{INSTANCE},"native-browser-plugin"]',
    'user': f'[{INSTANCE},"40841b67-f5b5-4c35-8eae-d55915c7dd21","user-fixture"]',
    'other': f'[{INSTANCE},"40841b67-f5b5-4c35-8eae-d55915c7dd21"]',
}


def access_values(scope: str) -> dict:
    return {browser_host.BROWSER_ACCESS_ENV[0]: EXECUTORS[scope],
            browser_host.BROWSER_ACCESS_ENV[1]: r'\\.\pipe\codex-app-tools-fixture',
            browser_host.BROWSER_ACCESS_ENV[2]: 'fixture-verifying-identity'}


@contextlib.contextmanager
def browser_access_env(scope: str = 'absent'):
    with patch.dict(os.environ, clear=False):
        for key in browser_host.BROWSER_ACCESS_ENV:
            os.environ.pop(key, None)
        if scope != 'absent':
            os.environ.update(access_values(scope))
        yield


class BrowserHostProbeCase(unittest.TestCase):
    def test_a_host_needs_all_three_access_values(self):
        full = access_values('user')
        self.assertEqual(browser_host.browser_access_env(full), full)
        self.assertTrue(browser_host.browser_host_available(full))
        for key in browser_host.BROWSER_ACCESS_ENV:
            with self.subTest(missing=key):
                partial = {**full, key: ''}
                self.assertFalse(browser_host.browser_host_available(partial))
                self.assertEqual(browser_host.missing_browser_access_keys(partial), [key])
        self.assertEqual(browser_host.browser_access_env({}), {})
        self.assertEqual(browser_host.missing_browser_access_keys({}), list(browser_host.BROWSER_ACCESS_ENV))

    def test_the_executor_id_shape_tells_whether_the_grant_is_usable(self):
        for scope in ('native_plugin', 'user', 'other'):
            with self.subTest(scope=scope):
                self.assertEqual(browser_host.executor_scope(access_values(scope)), scope)
        self.assertEqual(browser_host.executor_scope({}), 'absent')
        with browser_access_env('absent'):
            self.assertEqual(browser_host.executor_scope(), 'absent')
            self.assertFalse(browser_host.browser_host_available())
            self.assertEqual(browser_host.missing_browser_access_keys(), list(browser_host.BROWSER_ACCESS_ENV))
        with browser_access_env('native_plugin'):
            self.assertTrue(browser_host.browser_host_available())
            self.assertEqual(browser_host.executor_scope(), 'native_plugin')

    def test_both_blockings_are_recognised_but_login_failure_is_not(self):
        for message in [HOST_MESSAGE, POLICY_MESSAGE, CODEX_CHINESE_MESSAGE]:
            with self.subTest(message=message):
                self.assertTrue(browser_host.browser_channel_blocked(message))
        for message in ['Chrome 需要登录，请完成验证码', 'browser tab not found',
                        '浏览器访问宿主已接通，Chrome 可用', '']:
            with self.subTest(message=message):
                self.assertFalse(browser_host.browser_channel_blocked(message))


class PublicationGateCase(unittest.TestCase):
    def setUp(self):
        temporary_root = Path(__file__).resolve().parents[2] / 'tmp'
        temporary_root.mkdir(exist_ok=True)
        temporary = tempfile.TemporaryDirectory(prefix='browser-host-test-', dir=temporary_root)
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.root = self.base / 'workspace/01_剧集项目/浏览器宿主夹具'
        self.episode = 'S01E01'
        self.ep = self.root / '02_分集制作' / self.episode
        self.ep.mkdir(parents=True)
        self.final = self.root / '03_交付成片/S01E01/S01E01_成片_v001.mp4'
        self.final.parent.mkdir(parents=True)
        self.final.write_bytes(b'reviewed final never uploaded')
        self.state_path = self.ep / '06_后期工程/工作流/S01E01_工作流_v001.json'
        self.state = {'project': self.root.name, 'episode': self.episode, 'version': 'v001',
                      'status': 'ready_for_review', 'publishing': {'account': 'fixture-account'},
                      'finalVideo': {'path': self.final.relative_to(self.root).as_posix(),
                                     'sha256': digest(self.final)},
                      'covers': {}, 'recommendation': {'covers': [
                          {'url': 'https://fixture.invalid/cover.png', 'orientation': 'landscape'},
                          {'url': 'https://fixture.invalid/cover.png', 'orientation': 'portrait'}]}}
        atomic_json(self.state_path, self.state)
        self.library = Library(self.base / 'data')
        self.pid = self.library.set_workspace(str(self.base / 'workspace'))['projects'][0]['id']
        self.runner = WorkflowRunner(self.library)
        self.skill = self.base / 'SKILL.md'
        self.skill.write_text('offline fixture only', encoding='utf-8')
        self.runner.save_settings({'codexExe': sys.executable, 'skillPath': str(self.skill)})

    def published_task(self):
        detail = self.library.episode(self.pid, self.episode)
        final = next(item for item in detail['videos'] if item['kind'] == 'final')
        self.runner.review_final(self.pid, self.episode, final['id'], detail['workflows'][0]['workflowSha256'],
                                 final['sha256'])
        with patch.object(self.runner, '_launch'):
            task = self.runner.publish_reviewed_final(self.pid, self.episode, final['id'], final['sha256'],
                                                      'douyin_recommended')
        self.assertEqual(publication.missing_covers(task, read_json(self.state_path)), [])
        self.assertTrue(self.runner._enqueue_publication(task))
        return task

    def test_the_first_publication_turn_always_runs(self):
        task = self.published_task()
        self.assertFalse(self.runner.browser_outage_at)
        for scope in ['absent', 'native_plugin', 'user']:
            task['publishQueue']['state'] = 'queued'
            with self.subTest(scope=scope), browser_access_env(scope), patch.object(self.runner, '_launch'):
                self.assertTrue(self.runner._wait_for_publication(task))
            self.assertEqual(task['publishQueue']['state'], 'running')

    def test_only_a_blocked_browser_connection_is_recorded(self):
        for stage, message, expected in [('browser_connection', HOST_MESSAGE, True),
                                         ('browser_connection', POLICY_MESSAGE, True),
                                         ('browser_connection', CODEX_CHINESE_MESSAGE, True),
                                         ('browser_connection', 'Chrome 需要登录，请完成验证码', False),
                                         ('login_required', HOST_MESSAGE, False)]:
            self.runner.browser_outage_at = ''
            with self.subTest(stage=stage, message=message):
                self.runner._note_browser_outage({'stage': stage, 'message': message})
                self.assertEqual(bool(self.runner.browser_outage_at), expected)

    def test_an_armed_gate_holds_the_slot_without_spending_a_turn(self):
        task = self.published_task()
        before = read_json(self.state_path)
        self.runner.browser_outage_at = stamp()
        with browser_access_env('absent'), patch.object(self.runner, '_launch') as launch:
            self.assertFalse(self.runner._wait_for_publication(task))
        launch.assert_not_called()
        self.assertEqual(task['status'], 'blocked')
        self.assertEqual(task['stage'], 'browser_connection')
        self.assertIn('The browser access host is unavailable', task['message'])
        self.assertIn('在 Codex 桌面继续', task['message'])
        self.assertEqual(task['publishQueue']['state'], 'held')
        self.assertFalse(task['publishQueue']['attempted'])
        saved = self.runner.get(task['id'])
        self.assertEqual((saved['status'], saved['stage']), ('blocked', 'browser_connection'))
        self.assertEqual(saved['publishQueue']['state'], 'held')
        self.assertEqual(read_json(self.state_path), before)
        self.assertTrue(browser_host_unavailable(saved))

    def test_a_desktop_denial_holds_the_queue_and_still_offers_the_handoff(self):
        task = self.published_task()
        self.runner._note_browser_outage({'stage': 'browser_connection', 'message': POLICY_MESSAGE})
        self.assertTrue(self.runner.browser_outage_at)
        with browser_access_env('native_plugin'), patch.object(self.runner, '_launch') as launch:
            self.assertFalse(self.runner._wait_for_publication(task))
        launch.assert_not_called()
        self.assertEqual(task['publishQueue']['state'], 'held')
        self.assertTrue(browser_host_unavailable(self.runner.get(task['id'])))

    def test_the_chinese_wording_still_qualifies_for_the_desktop_handoff(self):
        blocked = {'target': 'publish', 'phase': 'publication', 'status': 'blocked',
                   'stage': 'browser_connection', 'message': CODEX_CHINESE_MESSAGE,
                   'settings': {'agentId': 'codex'}, 'sessionId': '01a1a456-d594-7bd1-8b57-36f77881e962',
                   'publishQueue': {'account': 'tiana16919', 'state': 'held'}}
        self.assertTrue(browser_host_unavailable(blocked))
        self.assertFalse(browser_host_unavailable({**blocked, 'publishQueue': {'state': 'queued'}}))

    def test_a_user_scoped_grant_never_holds_the_queue(self):
        task = self.published_task()
        self.runner.browser_outage_at = stamp()
        with browser_access_env('user'), patch.object(self.runner, '_launch'):
            self.assertTrue(self.runner._wait_for_publication(task))
        self.assertEqual(task['publishQueue']['state'], 'running')

    def test_the_gate_only_covers_codex_publication_tasks(self):
        task = self.published_task()
        self.runner.browser_outage_at = stamp()
        with browser_access_env('absent'):
            self.assertTrue(self.runner._browser_host_gate(task))
            for change in [{'target': 'review'}, {'phase': 'production'},
                           {'settings': {**task['settings'], 'agentId': 'qoder'}}]:
                with self.subTest(change=change):
                    self.assertFalse(self.runner._browser_host_gate({**task, **change}))
            self.runner.browser_outage_at = ''
            self.assertFalse(self.runner._browser_host_gate(task))

    def test_settings_report_scope_and_the_recorded_outage(self):
        self.runner.browser_outage_at = stamp()
        with browser_access_env('absent'):
            host = self.runner.settings()['browserHost']
        self.assertFalse(host['available'])
        self.assertEqual(host['scope'], 'absent')
        self.assertEqual(host['missingKeys'], list(browser_host.BROWSER_ACCESS_ENV))
        self.assertTrue(host['outageAt'])
        with browser_access_env('native_plugin'):
            host = self.runner.settings()['browserHost']
        self.assertTrue(host['available'])
        self.assertEqual(host['scope'], 'native_plugin')


if __name__ == '__main__':
    unittest.main()
