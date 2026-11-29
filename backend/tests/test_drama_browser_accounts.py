"""Account enrollment registry tests."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from backend.app.drama import browser_accounts, browser_channel
from backend.app.drama.library import atomic_json, read_json


class BrowserAccountsCase(unittest.TestCase):
    def setUp(self):
        temporary_root = Path(__file__).resolve().parents[2] / 'tmp'
        temporary_root.mkdir(exist_ok=True)
        temporary = tempfile.TemporaryDirectory(prefix='browser-accounts-test-', dir=temporary_root)
        self.addCleanup(temporary.cleanup)
        self.data = Path(temporary.name)

    def _pending(self, enrollment_id='a' * 32):
        profile = self.data / browser_channel.ACCOUNT_PROFILE_ROOT_NAME / ('enrollment-' + enrollment_id)
        entry = {'version': 1, 'id': enrollment_id, 'state': 'pending',
                 'profile': str(profile), 'storageAccount': '__browser_enrollment_' + enrollment_id}
        atomic_json(self.data / browser_accounts.ENROLLMENT_FILE, entry)
        return entry

    def test_list_only_exposes_presentation_fields_and_marks_legacy_available(self):
        profile = self.data / browser_channel.ACCOUNT_PROFILE_ROOT_NAME / 'bound'
        atomic_json(self.data / browser_channel.ACCOUNT_BINDINGS_NAME, {
            'version': 1, 'accounts': {
                'creator-handle': {'account': 'creator-handle', 'profile': str(profile),
                                   'identity': {'uid': '101', 'unique_id': 'creator-handle',
                                                'nick_name': '创作者'}},
                'enrollment': {'account': '', 'profile': str(self.data / 'pending'),
                               'enrollmentId': 'x'},
            },
        })
        legacy_cookies = self.data / browser_channel.LEGACY_PROFILE_NAME / 'Default/Cookies'
        legacy_cookies.parent.mkdir(parents=True)
        legacy_cookies.write_bytes(b'legacy')
        result = browser_accounts.list_accounts(self.data)
        self.assertEqual(result['accounts'], [{'account': 'creator-handle', 'nickname': '创作者',
                                               'douyinId': 'creator-handle', 'aliases': ['创作者']}])
        self.assertIsNone(result['pending'])
        self.assertTrue(result['legacyAvailable'])

    def test_begin_is_durable_and_reopens_the_same_profile(self):
        launched = []
        with patch.object(browser_channel, 'launch_custom_profile',
                          side_effect=lambda data, profile, storage: launched.append(
                              (Path(profile), storage))):
            first = browser_accounts.begin_enrollment(self.data)
            second = browser_accounts.begin_enrollment(self.data)
        self.assertEqual(first['pending']['id'], second['pending']['id'])
        self.assertEqual(len(launched), 2)
        persisted = read_json(self.data / browser_accounts.ENROLLMENT_FILE, {})
        self.assertEqual(persisted['state'], 'pending')
        self.assertEqual(Path(persisted['profile']).parent,
                         self.data / browser_channel.ACCOUNT_PROFILE_ROOT_NAME)

    def test_cancel_keeps_profile_and_cookies_for_recovery(self):
        entry = self._pending()
        cookies = Path(entry['profile']) / 'Default/Cookies'
        cookies.parent.mkdir(parents=True)
        cookies.write_bytes(b'keep')
        result = browser_accounts.cancel_enrollment(self.data, entry['id'])
        self.assertIsNone(result['pending'])
        self.assertEqual(cookies.read_bytes(), b'keep')
        self.assertEqual(read_json(self.data / browser_accounts.ENROLLMENT_FILE, {})['state'], 'cancelled')

    def test_poll_closed_chrome_is_passive_and_keeps_pending_id(self):
        entry = self._pending()
        with patch.object(browser_channel, 'profile_status',
                          return_value={'running': False, 'port': None}), \
                patch.object(browser_channel, 'launch_custom_profile') as launch, \
                patch.object(browser_accounts, '_creator_page') as page:
            result = browser_accounts.poll_enrollment(self.data, entry['id'])
        self.assertFalse(result['browserRunning'])
        self.assertEqual(result['pending']['id'], entry['id'])
        self.assertIn('已关闭', result['message'])
        launch.assert_not_called()
        page.assert_not_called()

    def test_poll_registers_live_identity_and_keeps_enrollment_storage_key(self):
        entry = self._pending()
        current = {'running': True, 'port': 9444}

        class FakeCDP:
            def close(self):
                pass

        with patch.object(browser_channel, 'profile_status', return_value=current), \
                patch.object(browser_accounts, '_creator_page', return_value={
                    'id': 'creator-tab', 'url': browser_channel.CREATOR_ORIGIN + '/creator-micro/content/upload'}), \
                patch.object(browser_channel, '_connect', return_value=FakeCDP()), \
                patch.object(browser_channel, '_wait_creator_origin'), \
                patch.object(browser_channel, '_read_creator_identity', return_value={
                    'status_code': 0, 'uid': '101', 'sec_uid': 'sec-101',
                    'user_profile': {'unique_id': 'creator-handle', 'nick_name': '创作者'}}):
            result = browser_accounts.poll_enrollment(self.data, entry['id'])

        self.assertEqual(result['addedAccount']['account'], 'creator-handle')
        self.assertEqual(result['addedAccount']['nickname'], '创作者')
        self.assertEqual(result['addedAccount']['douyinId'], 'creator-handle')
        self.assertIsNone(result['pending'])
        bindings = read_json(self.data / browser_channel.ACCOUNT_BINDINGS_NAME, {})
        bound = bindings['accounts']['creator-handle']
        self.assertEqual(bound['storageAccount'], entry['storageAccount'])
        self.assertEqual(browser_channel._storage_account(self.data, 'creator-handle'),
                         entry['storageAccount'])
        self.assertEqual(browser_channel.profile_dir(self.data, '创作者'), Path(bound['profile']))
        self.assertEqual(browser_channel._storage_account(self.data, '创作者'), entry['storageAccount'])
        self.assertEqual(browser_channel._bound_identity(self.data, '创作者')['uid'], '101')
        self.assertEqual(read_json(self.data / browser_accounts.ENROLLMENT_FILE, {})['state'], 'completed')

    def test_same_nickname_never_selects_an_arbitrary_registered_profile(self):
        accounts = {}
        for account, uid in (('creator-a', '101'), ('creator-b', '202')):
            profile = self.data / browser_channel.ACCOUNT_PROFILE_ROOT_NAME / account
            accounts[account] = {'account': account, 'profile': str(profile),
                                 'identity': {'uid': uid, 'nick_name': '同名创作者'}}
        atomic_json(self.data / browser_channel.ACCOUNT_BINDINGS_NAME, {'version': 1, 'accounts': accounts})
        with self.assertRaisesRegex(browser_channel.AccountIdentityError, '多个已登记账号'):
            browser_channel.profile_dir(self.data, '同名创作者')
        self.assertEqual(browser_channel._bound_identity(self.data, 'creator-b')['uid'], '202')

    def test_duplicate_identity_does_not_replace_existing_binding(self):
        existing_profile = self.data / browser_channel.ACCOUNT_PROFILE_ROOT_NAME / 'existing'
        atomic_json(self.data / browser_channel.ACCOUNT_BINDINGS_NAME, {
            'version': 1, 'accounts': {'creator-handle': {
                'account': 'creator-handle', 'profile': str(existing_profile),
                'identity': {'uid': '101', 'sec_uid': 'sec-101', 'unique_id': 'creator-handle',
                             'nick_name': '创作者'},
            }},
        })
        entry = self._pending()
        cdp_type = type('Cdp', (), {'close': lambda self: None})
        with patch.object(browser_channel, 'profile_status', return_value={'running': True, 'port': 9444}), \
                patch.object(browser_accounts, '_creator_page', return_value={'id': 'creator-tab'}), \
                patch.object(browser_channel, '_connect', return_value=cdp_type()), \
                patch.object(browser_channel, '_wait_creator_origin'), \
                patch.object(browser_channel, '_read_creator_identity', return_value={
                    'status_code': 0, 'uid': '101', 'sec_uid': 'sec-101',
                    'user_profile': {'unique_id': 'creator-handle', 'nick_name': '创作者'}}):
            result = browser_accounts.poll_enrollment(self.data, entry['id'])

        self.assertNotIn('addedAccount', result)
        self.assertTrue(result.get('duplicate'))
        self.assertIn('已注册', result['message'])
        bindings = read_json(self.data / browser_channel.ACCOUNT_BINDINGS_NAME, {})
        self.assertEqual(bindings['accounts']['creator-handle']['profile'], str(existing_profile))
        self.assertEqual(read_json(self.data / browser_accounts.ENROLLMENT_FILE, {})['state'], 'duplicate')

    def test_import_legacy_requires_live_identity_and_preserves_legacy_profile(self):
        legacy = self.data / browser_channel.LEGACY_PROFILE_NAME
        cookies = legacy / 'Default/Cookies'
        cookies.parent.mkdir(parents=True)
        cookies.write_bytes(b'legacy')

        class FakeCDP:
            def close(self):
                pass

        with patch.object(browser_channel, 'launch', return_value={'running': True, 'port': 9333}), \
                patch.object(browser_accounts, '_creator_page', return_value={'id': 'legacy-tab'}), \
                patch.object(browser_channel, '_connect', return_value=FakeCDP()), \
                patch.object(browser_channel, '_wait_creator_origin'), \
                patch.object(browser_channel, '_read_creator_identity', return_value={
                    'status_code': 0, 'uid': '707', 'unique_id': 'legacy-handle',
                    'nick_name': '旧账号'}):
            result = browser_accounts.import_legacy(self.data)
        self.assertEqual(result['addedAccount']['account'], 'legacy-handle')
        bindings = read_json(self.data / browser_channel.ACCOUNT_BINDINGS_NAME, {})
        self.assertEqual(Path(bindings['accounts']['legacy-handle']['profile']), legacy.resolve())
        self.assertEqual(browser_channel.profile_dir(self.data, '旧账号'), legacy.resolve())
        self.assertEqual(browser_channel._storage_account(self.data, '旧账号'), '')
        self.assertFalse(result['legacyAvailable'])
        self.assertEqual(cookies.read_bytes(), b'legacy')


if __name__ == '__main__':
    unittest.main()
