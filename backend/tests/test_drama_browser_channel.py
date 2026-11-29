"""The manager only drives the Chrome it launched, not whatever owns the stored CDP port."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import ANY, Mock, patch

import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from backend.app.drama import browser_channel, douyin_topics
from backend.app.drama.library import atomic_json, read_json

HEADFUL = {'Browser': 'Chrome/156.0.8078.80', 'User-Agent': 'Mozilla/5.0 Chrome/156.0.8078.80 Safari/537.36'}
HEADLESS = {'Browser': 'Chrome/156.0.8078.80',
            'User-Agent': 'Mozilla/5.0 HeadlessChrome/156.0.0.0 Safari/537.36'}


def endpoint(port: int, ident: str, base: dict | None = None) -> dict:
    return {**(base or HEADFUL), 'webSocketDebuggerUrl': f'ws://127.0.0.1:{port}/devtools/browser/{ident}'}


class ChannelIdentityCase(unittest.TestCase):
    """Live S01E72 on 2026-11-11: a leftover headless screenshot Chrome held port 9333,
    so status() called it "running" and every preparation ran in a temp profile that
    had never logged in, which surfaced as a bogus "尚未登录抖音创作者中心"."""

    def setUp(self):
        temporary_root = Path(__file__).resolve().parents[2] / 'tmp'
        temporary_root.mkdir(exist_ok=True)
        temporary = tempfile.TemporaryDirectory(prefix='browser-channel-test-', dir=temporary_root)
        self.addCleanup(temporary.cleanup)
        self.data = Path(temporary.name)
        (self.data / 'publish-chrome.cdp-port').write_text('9333', encoding='utf-8')
        (self.data / 'publish-chrome/Default').mkdir(parents=True)

    def stored_id(self) -> str:
        path = self.data / 'publish-chrome.cdp-id'
        return path.read_text(encoding='utf-8').strip() if path.is_file() else ''

    def test_a_headless_browser_squatting_the_stored_port_is_not_the_manager(self):
        with patch.object(browser_channel, '_version', return_value=endpoint(9333, 'foreign', HEADLESS)), \
                patch.object(browser_channel, '_port_free', return_value=False):
            current = browser_channel.status(self.data)
        self.assertFalse(current['running'])
        self.assertIsNone(current['port'])
        self.assertTrue(current['portBusy'])
        self.assertEqual(current['profile'], str(self.data / 'publish-chrome'))
        self.assertEqual(self.stored_id(), '')

    def test_a_different_browser_endpoint_is_never_adopted(self):
        (self.data / 'publish-chrome.cdp-id').write_text(
            'ws://127.0.0.1:9333/devtools/browser/ours', encoding='utf-8')
        with patch.object(browser_channel, '_version', return_value=endpoint(9333, 'someone-else')):
            current = browser_channel.status(self.data)
        self.assertFalse(current['running'])
        self.assertEqual(self.stored_id(), 'ws://127.0.0.1:9333/devtools/browser/ours')

    def test_the_launched_browser_is_recognised_by_its_endpoint_id(self):
        (self.data / 'publish-chrome.cdp-id').write_text(
            'ws://127.0.0.1:9333/devtools/browser/ours', encoding='utf-8')
        with patch.object(browser_channel, '_version', return_value=endpoint(9333, 'ours')):
            current = browser_channel.status(self.data)
        self.assertTrue(current['running'])
        self.assertEqual(current['port'], 9333)

    def test_an_unpinned_headful_browser_is_not_adopted(self):
        with patch.object(browser_channel, '_version', return_value=endpoint(9333, 'ours')):
            current = browser_channel.status(self.data)
        self.assertFalse(current['running'])
        self.assertEqual(self.stored_id(), '')

    def test_launch_moves_to_a_free_port_when_the_stored_one_is_held(self):
        chrome = self.data / 'chrome.exe'
        chrome.write_text('', encoding='utf-8')

        def version(port):
            return {} if port == 9333 else endpoint(port, 'ours')

        with patch.object(browser_channel, 'chrome_path', return_value=str(chrome)), \
                patch.object(browser_channel, '_version', side_effect=version), \
                patch.object(browser_channel, '_port_free', return_value=False), \
                patch.object(browser_channel, '_free_port', return_value=9444), \
                patch.object(browser_channel, '_activate_any'), \
                patch.object(browser_channel.subprocess, 'Popen') as popen:
            current = browser_channel.launch(self.data)
        popen.assert_called_once()
        self.assertTrue(current['running'])
        self.assertEqual(current['port'], 9444)
        self.assertEqual((self.data / 'publish-chrome.cdp-port').read_text(encoding='utf-8').strip(), '9444')
        self.assertEqual(self.stored_id(), 'ws://127.0.0.1:9444/devtools/browser/ours')

    def test_a_stale_endpoint_id_is_replaced_on_launch(self):
        chrome = self.data / 'chrome.exe'
        chrome.write_text('', encoding='utf-8')
        (self.data / 'publish-chrome.cdp-id').write_text(
            'ws://127.0.0.1:9333/devtools/browser/gone', encoding='utf-8')

        state = {'launched': False}

        def version(port):
            return endpoint(port, 'fresh') if state['launched'] else {}

        def popen(*args, **kwargs):
            state['launched'] = True

        with patch.object(browser_channel, 'chrome_path', return_value=str(chrome)), \
                patch.object(browser_channel, '_version', side_effect=version), \
                patch.object(browser_channel, '_port_free', return_value=True), \
                patch.object(browser_channel, '_activate_any'), \
                patch.object(browser_channel.subprocess, 'Popen', side_effect=popen):
            current = browser_channel.launch(self.data)
        self.assertTrue(current['running'])
        self.assertEqual(self.stored_id(), 'ws://127.0.0.1:9333/devtools/browser/fresh')

    def test_first_requested_account_reuses_legacy_profile_without_mutating_it(self):
        cookies = self.data / 'publish-chrome/Default/Network/Cookies'
        cookies.parent.mkdir(parents=True, exist_ok=True)
        cookies.write_bytes(b'legacy-cookie-db')
        profile, bound, candidate = browser_channel._account_profile(self.data, 'legacy-account')
        self.assertEqual(profile, self.data / 'publish-chrome')
        self.assertFalse(bound)
        self.assertTrue(candidate)
        self.assertFalse((self.data / 'publish-chrome-accounts.json').exists())
        self.assertEqual(cookies.read_bytes(), b'legacy-cookie-db')

    def test_first_requested_account_with_no_identity_match_gets_its_own_profile(self):
        cookies = self.data / 'publish-chrome/Default/Cookies'
        cookies.write_bytes(b'legacy-cookie-db')
        checked_profiles = []

        def check(data_dir, account, current):
            checked_profiles.append(Path(current['profile']))
            return {**current, 'identityStatus': 'mismatch' if current['legacyCandidate'] else 'unverified'}

        with patch.object(browser_channel, '_open_profile', side_effect=lambda _data, _account, current: current), \
                patch.object(browser_channel, '_launch_identity_check', side_effect=check):
            current = browser_channel.launch(self.data, 'second-account')

        self.assertEqual(checked_profiles, [self.data / 'publish-chrome', Path(current['profile'])])
        self.assertEqual(Path(current['profile']).parent, self.data / 'publish-chrome-accounts')
        self.assertEqual(browser_channel.profile_dir(self.data, 'still-eligible'), self.data / 'publish-chrome')
        self.assertEqual(cookies.read_bytes(), b'legacy-cookie-db')

    def test_account_profiles_are_distinct_and_binding_is_stable(self):
        cookies = self.data / 'publish-chrome/Default/Cookies'
        cookies.parent.mkdir(parents=True, exist_ok=True)
        cookies.write_bytes(b'legacy-cookie-db')
        legacy, _, _ = browser_channel._account_profile(self.data, 'first-account')
        browser_channel._bind_account(self.data, 'first-account', legacy,
                                      {'status_code': 0, 'uid': '101', 'unique_id': 'first-account'})
        second, bound, candidate = browser_channel._account_profile(self.data, 'second-account')
        self.assertNotEqual(second, legacy)
        self.assertFalse(bound)
        self.assertFalse(candidate)
        browser_channel._bind_account(self.data, 'second-account', second,
                                      {'status_code': 0, 'uid': '202', 'unique_id': 'second-account'})
        self.assertEqual(browser_channel._account_profile(self.data, 'second-account')[0], second)
        self.assertEqual(browser_channel._account_profile(self.data, 'SECOND-ACCOUNT')[0], second)
        self.assertNotEqual(browser_channel._account_profile(self.data, 'first-account')[0], second)
        self.assertEqual(cookies.read_bytes(), b'legacy-cookie-db')

    def test_identity_verification_requires_exact_name_and_pinned_uid(self):
        class IdentityCDP:
            def __init__(self, uid='101'):
                self.uid = uid

            def eval(self, expression):
                if 'creator/pc/user/info' not in expression:
                    return None
                return json.dumps({'status_code': 0, 'uid': self.uid,
                                   'user_profile': {'unique_id': 'first-account', 'nick_name': 'First'}})

        profile = self.data / 'publish-chrome-accounts/first'
        result = browser_channel._verify_account_identity(
            self.data, 'first-account', IdentityCDP(), profile)
        self.assertEqual(result['status'], 'verified')
        with self.assertRaises(browser_channel.AccountIdentityError) as error:
            browser_channel._verify_account_identity(
                self.data, 'first-account', IdentityCDP('different-uid'), profile)
        self.assertEqual(error.exception.identity_status, 'mismatch')

    def test_identity_verification_rejects_unrelated_display_text(self):
        class IdentityCDP:
            def eval(self, expression):
                if 'creator/pc/user/info' not in expression:
                    return None
                return json.dumps({'status_code': 0, 'uid': '202',
                                   'user_profile': {'unique_id': 'other-account', 'nick_name': 'Other'}})

        with self.assertRaises(browser_channel.AccountIdentityError) as error:
            browser_channel._verify_account_identity(
                self.data, 'first-account', IdentityCDP(), self.data / 'publish-chrome-accounts/first')
        self.assertEqual(error.exception.identity_status, 'mismatch')

    def test_verified_account_backfills_nickname_without_changing_numeric_binding(self):
        profile = self.data / 'publish-chrome-accounts/numeric'
        browser_channel._bind_account(self.data, '101', profile, {'uid': '101'})
        cdp = Mock()
        cdp.eval.return_value = json.dumps({
            'status_code': 0, 'uid': '101',
            'displayProfile': {'uid': '101', 'nickname': '测试创作者', 'unique_id': 'creator-b'},
        })
        verified = browser_channel._verify_account_identity(self.data, '101', cdp, profile)
        self.assertEqual(verified['identity']['nickname'], '测试创作者')
        accounts = browser_channel._read_bindings(self.data)['accounts']
        self.assertEqual(list(accounts), ['101'])
        self.assertEqual(accounts['101']['identity']['unique_id'], 'creator-b')
        self.assertEqual(browser_channel.profile_dir(self.data, '101'), profile)

    def test_display_metadata_cannot_supply_a_different_creators_nickname(self):
        cdp = Mock()
        cdp.eval.return_value = json.dumps({
            'status_code': 0, 'uid': '101', 'sec_uid': 'expected',
            'displayProfile': {'uid': '101', 'sec_uid': 'different', 'nickname': '错误账号'},
        })
        self.assertEqual(browser_channel._read_creator_identity(cdp), {
            'status_code': 0, 'uid': '101', 'sec_uid': 'expected',
        })

    def test_uninitialized_named_profile_never_adopts_legacy_endpoint(self):
        cookies = self.data / 'publish-chrome/Default/Cookies'
        cookies.write_bytes(b'legacy-cookie-db')
        dedicated = self.data / 'publish-chrome-accounts' / browser_channel._account_token('second-account')
        dedicated.mkdir(parents=True)
        with patch.object(browser_channel, '_version', return_value=endpoint(9333, 'legacy')), \
                patch.object(browser_channel, '_port_free', return_value=False):
            current = browser_channel.status(self.data, 'second-account')
        self.assertEqual(current['profile'], str(dedicated))
        self.assertFalse(current['running'])
        self.assertEqual(current['port'], None)

    def test_named_profile_without_sidecar_uses_fresh_port(self):
        chrome = self.data / 'chrome.exe'
        chrome.write_text('', encoding='utf-8')
        dedicated = self.data / 'publish-chrome-accounts' / browser_channel._account_token('second-account')
        dedicated.mkdir(parents=True)
        state = {'launched': False}

        def version(port):
            return endpoint(port, 'second') if state['launched'] else {}

        def popen(*args, **kwargs):
            state['launched'] = True
            self.assertIn('--user-data-dir=' + str(dedicated), args[0])
            self.assertNotIn('--remote-debugging-port=9333', args[0])

        with patch.object(browser_channel, 'chrome_path', return_value=str(chrome)), \
                patch.object(browser_channel, '_version', side_effect=version), \
                patch.object(browser_channel, '_port_free', return_value=True), \
                patch.object(browser_channel, '_free_port', return_value=9444), \
                patch.object(browser_channel, '_activate_any'), \
                patch.object(browser_channel, '_launch_identity_check', side_effect=lambda data, account, current: current), \
                patch.object(browser_channel.subprocess, 'Popen', side_effect=popen):
            current = browser_channel.launch(self.data, 'second-account')
        self.assertEqual(current['port'], 9444)
        self.assertTrue((self.data / ('publish-chrome-' + browser_channel._account_token('second-account') + '.cdp-port')).is_file())

    def test_abandon_closes_exact_recorded_profile_only(self):
        profile = self.data / 'publish-chrome-accounts' / browser_channel._account_token('second-account')
        profile.mkdir(parents=True)
        account = 'second-account'
        port = 9444
        browser_channel._port_path(self.data, account).write_text(str(port), encoding='utf-8')
        browser_channel._id_path(self.data, account).write_text(
            f'ws://127.0.0.1:{port}/devtools/browser/second', encoding='utf-8')
        preparation = {'account': account, 'accountProfile': str(profile), 'targetId': 'target-second'}
        with patch.object(browser_channel, '_version', return_value=endpoint(port, 'second')), \
                patch.object(browser_channel, '_close_tab') as close:
            browser_channel.abandon(self.data, preparation)
        close.assert_called_once_with(port, 'target-second')


class ScopedPublishCase(unittest.TestCase):
    """An account-scoped resubmission keeps the original account record intact."""

    def setUp(self):
        temporary_root = Path(__file__).resolve().parents[2] / 'tmp'
        temporary_root.mkdir(exist_ok=True)
        temporary = tempfile.TemporaryDirectory(prefix='scoped-browser-publish-', dir=temporary_root)
        self.addCleanup(temporary.cleanup)
        self.data = Path(temporary.name) / 'data'
        self.root = Path(temporary.name) / 'workspace' / 'ScopedPublish'
        self.workflow = self.root / '02_分集制作/S01E01/06_后期工程/工作流/S01E01_工作流_v001.json'
        self.workflow.parent.mkdir(parents=True)
        self.state = {
            'project': self.root.name, 'episode': 'S01E01', 'version': 'v001',
            'status': 'published', 'publishing': {'account': 'account-a', 'title': '标题',
                                                   'description': '简介', 'tags': []},
            'publication': {'status': 'published', 'account': 'account-a', 'receipt': 'legacy.json'},
            'managerPublications': {},
            'humanReview': {'source': 'manager_user', 'reviewedAt': '2026-11-25T01:00:00+08:00',
                            'version': 'v001', 'path': 'final.mp4', 'sha256': 'sha'},
        }
        atomic_json(self.workflow, self.state)
        self.task = {'id': 'scoped-task-b', 'projectRoot': str(self.root), 'episode': 'S01E01',
                     'version': 'v001', 'target': 'publish', 'managerTargetAccount': 'account-b',
                     'reviewedFinal': self.state['humanReview'],
                     'publishQueue': {'account': 'account-b', 'state': 'held'}}
        prep_dir = self.root / '02_分集制作/S01E01/07_质检/抖音发布'
        prep_dir.mkdir(parents=True)
        self.prep_path = prep_dir / 'S01E01_管理器发布准备_scoped_v001.json'
        self.record = {
            'id': 'scoped-prep', 'state': 'awaiting_publish_confirm', 'taskId': self.task['id'],
            'episode': 'S01E01', 'version': 'v001', 'account': 'account-b',
            'accountProfile': str(self.data / 'publish-chrome-accounts/account-b'),
            'accountIdentity': {'identity': {'uid': '202', 'unique_id': 'account-b'}},
            'targetId': 'target-b', 'url': browser_channel.UPLOAD_URL, 'title': '标题', 'description': '简介',
            'tags': [], 'collection': '', 'declaration': '', 'evidence': [
                {'path': '02_分集制作/S01E01/07_质检/抖音发布/pre.png', 'sha256': 'pre'}],
            'coverSelection': {'method': 'douyin_ai_recommendation', 'recommendationIndex': 1},
            'publishClickCount': 0, 'clickAttemptedAt': '', 'publishClickedAt': '',
            'preparationPath': str(self.prep_path.relative_to(self.root)),
        }
        atomic_json(self.prep_path, self.record)

    def test_second_account_writes_scoped_receipt_and_preserves_primary(self):
        class FakePublishCDP:
            def call(self, *args, **kwargs):
                return {}

            def close(self):
                return None

            def shot(self, _path):
                return 'post'

        current = {'running': True, 'port': 9444,
                   'profile': self.record['accountProfile'], 'browser': 'Chrome/156'}
        verification = {'platform': 'douyin', 'source': 'creator_ui', 'recordedAt': 'now'}
        with patch.object(browser_channel, 'status', return_value=current), \
                patch.object(browser_channel, '_target', return_value={'id': 'target-b'}), \
                patch.object(browser_channel, '_connect', return_value=FakePublishCDP()), \
                patch.object(browser_channel, '_ensure_form', return_value={'title': '标题'}), \
                patch.object(browser_channel, '_verify_account_identity', return_value={
                    'status': 'verified', 'identity': {'uid': '202', 'unique_id': 'account-b'},
                    'observed': ['account-b']}), \
                patch.object(browser_channel.manager_publications, 'validate_review'), \
                patch.object(browser_channel.manager_publications, 'record_attempt'), \
                patch.object(browser_channel, '_click_publish'), \
                patch.object(browser_channel, '_wait_submission', return_value='submitted'), \
                patch.object(browser_channel, '_verify_publication', return_value=('published', verification)), \
                patch.object(browser_channel.time, 'sleep'):
            result = browser_channel.publish(self.data, self.task, self.state, self.record)

        self.assertEqual(result['status'], 'published')
        scoped_path = browser_channel._receipt_path(self.task, 'account-b')
        self.assertTrue(scoped_path.is_file())
        latest = read_json(self.workflow)
        self.assertEqual(latest['publication']['account'], 'account-a')
        self.assertEqual(latest['publication']['receipt'], 'legacy.json')
        key = browser_channel.manager_publications.account_receipt_key('account-b')
        self.assertEqual(latest['managerPublications'][key]['account'], 'account-b')
        self.assertEqual(latest['managerPublications'][key]['accountIdentity']['identity']['uid'], '202')

    def test_scoped_duplicate_is_rejected_before_browser_connection(self):
        self.state['managerPublications'] = {
            browser_channel.manager_publications.account_receipt_key('account-b'):
                {'account': 'account-b', 'status': 'published', 'clickAttemptedAt': 'now'}}
        with self.assertRaises(ValueError), \
                patch.object(browser_channel, '_connect') as connect:
            browser_channel.publish(self.data, self.task, self.state, self.record)
        connect.assert_not_called()


class FakeCDP:
    """Minimal CDP stand-in: eval returns scripted values keyed by script content."""

    def __init__(self, ready_after_click=True, button_available=True):
        self.ready = False
        self.ready_after_click = ready_after_click
        self.button_available = button_available
        self.button_clicks = 0
        self.polls = 0

    def eval(self, expression: str):
        if expression.strip() == 'document.hidden':
            return False
        if 'AI生成封面' in expression:
            if not self.button_available:
                return False
            self.button_clicks += 1
            if self.ready_after_click:
                self.ready = True
            return True
        if 'return {total:' in expression:
            self.polls += 1
            if self.ready:
                return {'modal': True, 'total': 2, 'ready': 2, 'hidden': False,
                        'generating': False, 'hint': ''}
            return {'modal': True, 'total': 0, 'ready': 0, 'hidden': False,
                    'generating': False, 'hint': ''}
        if 'first.click()' in expression:
            return True
        if '完成' in expression:
            return True
        return None


class CoverTriggerCase(unittest.TestCase):
    """Douyin only starts the AI recommendation once the editor's 「AI生成封面」 button is
    pressed. The channel must press it once instead of waiting passively for the list to
    populate, which is what made preparation stall for the full AI_COVER_TIMEOUT."""

    def test_select_first_ai_cover_presses_the_ai_generate_button_once(self):
        fake = FakeCDP(ready_after_click=True)
        browser_channel._select_first_ai_cover(fake)
        self.assertEqual(fake.button_clicks, 1)
        self.assertTrue(fake.ready)

    def test_select_first_ai_cover_presses_the_button_only_once_while_still_waiting(self):
        fake = FakeCDP(ready_after_click=False)
        with patch.object(browser_channel, 'AI_COVER_TIMEOUT', 2.5):
            with self.assertRaises(browser_channel.ChannelError):
                browser_channel._select_first_ai_cover(fake)
        self.assertEqual(fake.button_clicks, 1)

    def test_select_first_ai_cover_keeps_waiting_when_the_button_is_not_available(self):
        fake = FakeCDP(ready_after_click=False, button_available=False)
        with patch.object(browser_channel, 'AI_COVER_TIMEOUT', 2.5):
            with self.assertRaises(browser_channel.ChannelError):
                browser_channel._select_first_ai_cover(fake)
        self.assertEqual(fake.button_clicks, 0)


class CoverFinishGateCase(unittest.TestCase):
    """Live S01E01 on 2026-11-25: the editor's 完成 stayed locked past 30s while Douyin was
    still painting the recommendation, which forced an unnecessary OpenAI cover fallback."""

    class GateCDP(FakeCDP):
        def __init__(self, unlock_after):
            super().__init__(ready_after_click=True)
            self.unlock_after = unlock_after
            self.picks = 0
            self.gate_checks = 0
            self.ready_checks = 0

        def eval(self, expression):
            if 'first.click()' in expression:
                self.picks += 1
                return True
            if 'some(item => item.offsetWidth' in expression:
                self.ready_checks += 1
                return False
            if '完成' in expression:
                self.gate_checks += 1
                return self.gate_checks > self.unlock_after
            return super().eval(expression)

    def test_a_locked_finish_gate_gets_one_more_pick_before_failing(self):
        fake = self.GateCDP(unlock_after=1)
        with patch.object(browser_channel, 'AI_COVER_FINISH_TIMEOUT', 0.2):
            browser_channel._select_first_ai_cover(fake)
        self.assertEqual(fake.picks, 2)
        self.assertEqual(fake.gate_checks, 2)

    def test_the_gate_is_not_retried_forever(self):
        fake = self.GateCDP(unlock_after=99)
        with patch.object(browser_channel, 'AI_COVER_FINISH_TIMEOUT', 0.2):
            with self.assertRaises(browser_channel.ChannelError):
                browser_channel._select_first_ai_cover(fake)
        self.assertEqual(fake.picks, 2)
        self.assertEqual(fake.gate_checks, 2)
        self.assertEqual(fake.ready_checks, 1, '超时后只额外确认一次页面上是否有可用的完成按钮')


class CoverEntryCase(unittest.TestCase):
    """Live S01E01 on 2026-11-25: Douyin listed 横封面 first while the channel still opened
    by index and waited for 设置竖封面, so the editor never matched and stayed open."""

    def test_open_cover_targets_the_entry_by_ratio_text(self):
        scripts = []

        class Entries:
            def eval(self, expression):
                scripts.append(expression)
                return True

        with patch.object(browser_channel, '_cover_editor_visible', return_value=False), \
                patch.object(browser_channel, '_wait_cover_step') as wait:
            browser_channel._open_cover(Entries(), '设置横封面')
        self.assertIn('横封面', scripts[0])
        self.assertNotIn('竖封面', scripts[0])
        wait.assert_called_once_with(ANY, '设置横封面')

    def test_eval_reports_the_page_exception_instead_of_the_bare_uncaught(self):
        cdp = object.__new__(browser_channel.CDP)
        cdp.call = Mock(return_value={'exceptionDetails': {
            'text': 'Uncaught',
            'exception': {'className': 'TypeError',
                          'description': 'TypeError: close.click is not a function\n    at <anonymous>:8:20'}}})
        with self.assertRaises(browser_channel.ChannelError) as error:
            cdp.eval('(() => close.click())()')
        self.assertIn('close.click is not a function', str(error.exception))
        self.assertNotIn('Uncaught', str(error.exception))


class PublishTopicCase(unittest.TestCase):
    def test_candidates_use_the_adopted_script_and_vibe_series(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[2] / 'tmp') as directory:
            root = Path(directory) / 'Vibe知识大赏'
            script_dir = root / '02_分集制作/S01E12/01_剧本'
            script_dir.mkdir(parents=True)
            adopted = script_dir / 'v001.md'
            adopted.write_text('宜昌·铁路坝雨巷\n**核心概念：** 定向消失点、空间尺度\n', encoding='utf-8')
            (script_dir / 'v002.md').write_text('关键词：不采用的试稿', encoding='utf-8')
            state = {'episode': 'S01E12', 'script': {'path': adopted.relative_to(root).as_posix()}}
            candidates = douyin_topics.candidates(root, state, '镜头穿过雨巷。', ['上热门', '美妆护肤', '雨巷'])
        self.assertTrue({'透视错觉', 'vibecode', 'vibe知识大赏', '空间尺度'}.issubset(candidates))
        self.assertNotIn('上热门', candidates)
        self.assertNotIn('美妆护肤', candidates)
        self.assertNotIn('不采用的试稿', candidates)

    def test_checks_more_candidates_and_ranks_five_by_the_page_counts(self):
        counts = {'透视错觉': '596万', 'vibecode': '985.8万', 'vibe知识大赏': '100万',
                  '视觉错觉': '1.23亿', '宜昌': '900万', '3D建模': '1000万'}
        queries = ['搜不到', '透视错觉', 'vibecode', 'vibe知识大赏', '视觉错觉', '宜昌', '3D建模']

        def lookup(cdp, query):
            return {'name': query, 'count': counts[query], 'query': query} if query in counts else None

        with patch.object(douyin_topics, 'candidates', return_value=queries), \
             patch.object(browser_channel, '_lookup_topic', side_effect=lookup), \
             patch.object(browser_channel, '_apply_native_topics', return_value=None), \
             patch.object(browser_channel, '_fill_description', return_value='读回') as fill:
            body, tags, editor, selection = browser_channel._prepare_topics(
                None, Path('.'), {}, '描述正文\n#过往话题', ['无热度旧话题'])
        self.assertEqual(body, '描述正文')
        self.assertEqual(tags, ['视觉错觉', '3D建模', 'vibecode', '宜昌', '透视错觉'])
        self.assertEqual((selection['queries'], selection['selected'][2]['count']), (queries, '985.8万'))
        self.assertEqual((editor, selection['input']), ('读回', 'text'))
        fill.assert_called_once_with(None, body, tags)

    def test_native_search_accepts_only_the_matching_label_with_a_positive_count(self):
        cdp = Mock()
        with patch.object(browser_channel, '_clear_description'), \
             patch.object(browser_channel, '_read_description', return_value='#VibeCoding'), \
             patch.object(browser_channel, '_topic_rows', return_value=[
                 {'name': 'Vibe Coding周边', 'count': '1.2亿'},
                 {'name': 'vibe coding', 'count': '985.8万'},
             ]):
            match = browser_channel._lookup_topic(cdp, 'VibeCoding')
        self.assertEqual(match, {'name': 'vibe coding', 'count': '985.8万', 'query': 'VibeCoding'})
        self.assertEqual([call.kwargs['text'] for call in cdp.call.call_args_list], ['#', 'VibeCoding'])

    def test_does_not_read_a_suggestion_until_every_character_is_in_the_editor(self):
        cdp = Mock()
        topic = {'name': '透视错觉', 'count': '596万'}
        with patch.object(browser_channel, '_clear_description'), \
             patch.object(browser_channel, '_read_description', side_effect=['#透视错', '#透视错觉']) as read, \
             patch.object(browser_channel, '_topic_rows', return_value=[topic]) as rows, \
             patch.object(browser_channel.time, 'sleep'):
            self.assertEqual(browser_channel._lookup_topic(cdp, '透视错觉'), {**topic, 'query': '透视错觉'})
        self.assertEqual(read.call_count, 2)
        rows.assert_called_once_with(cdp)

    def test_does_not_click_a_suggestion_if_the_query_loses_its_last_character(self):
        cdp = Mock()
        topic = {'name': '透视错觉', 'query': '透视错觉', 'count': '596万'}
        with patch.object(browser_channel, '_fill_description', return_value='雨巷。'), \
             patch.object(browser_channel, '_lookup_topic', return_value=topic), \
             patch.object(browser_channel, '_topic_rows', return_value={'x': 1, 'y': 2}), \
             patch.object(browser_channel, '_read_description', return_value='雨巷。 #透视错'):
            self.assertIsNone(browser_channel._apply_native_topics(cdp, '雨巷。', [topic]))
        cdp.call.assert_not_called()

    def test_retries_a_clear_that_only_removed_the_last_character(self):
        cdp = Mock()
        with patch.object(browser_channel, '_focus_description') as focus, \
             patch.object(browser_channel, '_read_description', side_effect=['#透视错觉', '#透视错']), \
             patch.object(browser_channel, '_wait_description', side_effect=[None, '']) as wait:
            browser_channel._clear_description(cdp)
        self.assertEqual(focus.call_count, 2)
        self.assertEqual(wait.call_count, 2)
        self.assertEqual([call.kwargs['type'] for call in cdp.call.call_args_list],
                         ['rawKeyDown', 'keyUp', 'rawKeyDown', 'keyUp'])

    def test_final_fill_retries_then_requires_the_exact_text(self):
        expected = '雨巷。\n#透视错觉 '
        for successful in (True, False):
            with self.subTest(successful=successful):
                cdp = Mock()
                reads = ['雨巷。 #透视错', expected.rstrip() if successful else '雨巷。 #透视错']
                with patch.object(browser_channel, '_clear_description') as clear, \
                     patch.object(browser_channel, '_read_description', side_effect=reads), \
                     patch.object(browser_channel.time, 'monotonic', side_effect=[0, 2, 2, 4]):
                    if successful:
                        self.assertEqual(browser_channel._fill_description(cdp, '雨巷。', ['透视错觉']), expected.rstrip())
                    else:
                        with self.assertRaisesRegex(browser_channel.ChannelError, '话题填写不完整'):
                            browser_channel._fill_description(cdp, '雨巷。', ['透视错觉'])
                self.assertEqual(clear.call_count, 2)
                self.assertEqual([call.kwargs['text'] for call in cdp.call.call_args_list], [expected, expected])

    def test_lookup_failure_keeps_at_most_five_unique_original_topics(self):
        with patch.object(douyin_topics, 'candidates', return_value=['vibecode']), \
             patch.object(browser_channel, '_lookup_topic', side_effect=browser_channel.ChannelError('timeout')), \
             patch.object(browser_channel, '_fill_description', return_value='读回') as fill:
            body, tags, _, selection = browser_channel._prepare_topics(
                None, Path('.'), {}, '简介\n#vibecode #错觉',
                ['VibeCode', '街景', '宜昌', '雨巷', '场景', '编程'])
        self.assertEqual(tags, ['vibecode', '错觉', '街景', '宜昌', '雨巷'])
        self.assertEqual(selection['input'], 'existing')
        self.assertEqual(selection['selected'], [])
        fill.assert_called_once_with(None, body, tags)


class PublishCollectionCase(unittest.TestCase):
    """A workflow without a collection defaults to the project-library name."""

    def test_workflow_collection_wins_over_the_project_name(self):
        state = {'publishing': {'collection': {'mode': 'name', 'name': '工位日常'}}}
        self.assertEqual('工位日常', browser_channel._collection_name(state, Path('G:/漫剧/测试剧目')))

    def test_empty_workflow_collection_falls_back_to_the_project_name(self):
        self.assertEqual('测试剧目', browser_channel._collection_name(
            {'publishing': {'collection': {'mode': 'name', 'name': ''}}}, Path('G:/漫剧/测试剧目')))
        self.assertEqual('测试剧目', browser_channel._collection_name({}, Path('G:/漫剧/测试剧目')))


class SubmitAccountGateCase(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.data = Path(temporary.name)
        self.root = self.data / 'project'
        self.profile = self.data / 'publish-chrome-accounts/fixture'
        self.task = {'id': 'fixture', 'projectRoot': str(self.root), 'episode': 'S01E01',
                     'version': 'v001', 'publishQueue': {'account': '账号甲'}}
        self.state = {'publishing': {'account': '账号甲'}}
        self.preparation = {'state': 'awaiting_publish_confirm', 'title': '测试', 'description': '测试',
                            'account': '账号甲', 'preparationPath': 'prep.json', 'targetId': 'prepared-tab',
                            'accountProfile': str(self.profile), 'accountIdentity': {'identity': {'uid': '101'}}}

    def test_live_identity_change_with_same_nickname_stops_before_recording_click(self):
        atomic_json(self.root / 'prep.json', self.preparation)
        current = {'running': True, 'port': 9573, 'profile': str(self.profile)}
        with patch.object(browser_channel.publication, 'workflow', return_value=self.state), \
                patch.object(browser_channel, 'status', return_value=current) as browser, \
                patch.object(browser_channel, '_target', return_value={'id': 'prepared-tab'}), \
                patch.object(browser_channel, '_connect', return_value=Mock()), \
                patch.object(browser_channel, '_ensure_form', return_value={}), \
                patch.object(browser_channel, '_read_creator_identity',
                             return_value={'status_code': 0, 'uid': '202', 'nick_name': '账号甲'}), \
                patch.object(browser_channel, '_click_publish') as click:
            with self.assertRaises(browser_channel.AccountIdentityError):
                browser_channel.publish(self.data, self.task, self.state, self.preparation)
        browser.assert_called_once_with(self.data, '账号甲')
        click.assert_not_called()
        self.assertEqual(self.preparation, read_json(self.root / 'prep.json'))

    def test_legacy_preparation_cannot_submit_without_a_verified_identity(self):
        self.preparation.pop('accountProfile')
        self.preparation.pop('accountIdentity')
        atomic_json(self.root / 'prep.json', self.preparation)
        with patch.object(browser_channel.publication, 'workflow', return_value=self.state), \
                patch.object(browser_channel, '_connect') as connect, \
                patch.object(browser_channel, '_click_publish') as click:
            with self.assertRaises(browser_channel.AccountIdentityError):
                browser_channel.publish(self.data, self.task, self.state, self.preparation)
        connect.assert_not_called()
        click.assert_not_called()

    def test_incomplete_or_leftover_topics_block_submission_before_any_click_attempt(self):
        self.preparation.update(tags=['透视错觉', '场景重建'], topicSelection={'input': 'native'})
        atomic_json(self.root / 'prep.json', self.preparation)
        current = {'running': True, 'port': 9573, 'profile': str(self.profile)}
        for editor in ('测试 #透视错 #场景重建', '测试 #透视错觉 #场景重建 #透视错'):
            with self.subTest(editor=editor), \
                 patch.object(browser_channel.publication, 'workflow', return_value=self.state), \
                 patch.object(browser_channel, 'status', return_value=current), \
                 patch.object(browser_channel, '_target', return_value={'id': 'prepared-tab'}), \
                 patch.object(browser_channel, '_connect', return_value=Mock()), \
                 patch.object(browser_channel, '_verify_account_identity', return_value=self.preparation['accountIdentity']), \
                 patch.object(browser_channel, '_read_form', return_value={'title': '测试', 'editor': editor}), \
                 patch.object(browser_channel, '_click_publish') as click:
                with self.assertRaisesRegex(browser_channel.ChannelError, '话题.*重新准备'):
                    browser_channel.publish(self.data, self.task, self.state, self.preparation)
                click.assert_not_called()
                self.assertEqual(self.preparation, read_json(self.root / 'prep.json'))


if __name__ == '__main__':
    unittest.main()
