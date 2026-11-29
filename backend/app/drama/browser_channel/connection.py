"""Manager-owned Chrome process, per-account profiles, the CDP transport
and the creator-identity checks that gate every publish action."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import unicodedata
import requests
from pathlib import Path
from websockets.exceptions import ConnectionClosed
from websockets.sync.client import connect
from ..library import JSON_LOCK, atomic_json, digest, read_json, stamp
from .common import AccountIdentityError, CHROME_FLAGS, CREATOR_ORIGIN, ChannelError, UPLOAD_URL, _wait


def chrome_candidates() -> list[Path]:
    """Default Chrome install locations the current platform may use."""
    home = Path.home()
    if sys.platform == 'darwin':
        return [
            Path('/Applications/Google Chrome.app/Contents/MacOS/Google Chrome'),
            home / 'Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
        ]
    return [
        Path(os.environ.get('PROGRAMFILES', r'C:\Program Files')) / 'Google/Chrome/Application/chrome.exe',
        Path(os.environ.get('PROGRAMFILES(X86)', r'C:\Program Files (x86)')) / 'Google/Chrome/Application/chrome.exe',
        Path(os.environ.get('LOCALAPPDATA', home / 'AppData/Local')) / 'Google/Chrome/Application/chrome.exe',
    ]


def chrome_path() -> str:
    found = shutil.which('chrome.exe') or shutil.which('google-chrome') or shutil.which('chrome')
    if found:
        return found
    return str(next((path for path in chrome_candidates() if path.is_file()), ''))


LEGACY_PROFILE_NAME = 'publish-chrome'
ACCOUNT_PROFILE_ROOT_NAME = 'publish-chrome-accounts'
ACCOUNT_BINDINGS_NAME = 'publish-chrome-accounts.json'
_PROFILE_LOCK = threading.RLock()


def _account_key(account: str) -> str:
    return unicodedata.normalize('NFKC', str(account or '')).strip().casefold()


def _account_token(account: str) -> str:
    """Return a stable filesystem-safe directory name without exposing the full account."""
    display = unicodedata.normalize('NFKC', str(account or '')).strip()
    canonical = _account_key(display)
    safe = re.sub(r'[^0-9A-Za-z._-]+', '_', canonical).strip('._-')[:48] or 'account'
    token = hashlib.sha256(canonical.encode('utf-8')).hexdigest()[:12]
    return f'{safe}-{token}'


def _legacy_profile_dir(data_dir) -> Path:
    return Path(data_dir) / LEGACY_PROFILE_NAME


def _bindings_path(data_dir) -> Path:
    return Path(data_dir) / ACCOUNT_BINDINGS_NAME


def _read_bindings(data_dir) -> dict:
    raw = read_json(_bindings_path(data_dir), {})
    accounts = raw.get('accounts') if isinstance(raw, dict) else None
    return {'version': 1, 'accounts': dict(accounts) if isinstance(accounts, dict) else {}}


def _binding_for_account(accounts: dict, account: str) -> tuple[str, dict]:
    """Keep existing task labels usable when a profile was registered under its Douyin handle."""
    key = _account_key(account)
    if not key:
        return key, {}
    exact = accounts.get(key)
    if isinstance(exact, dict):
        return key, exact
    matches = []
    for name, item in accounts.items():
        if not isinstance(item, dict) or not item.get('profile') or item.get('provisional'):
            continue
        identity = item.get('identity') or {}
        if not isinstance(identity, dict) or not (identity.get('uid') or identity.get('sec_uid')):
            continue
        if key in {_account_key(value) for value in _identity_values(identity)}:
            matches.append((name, item))
    if len(matches) > 1:
        raise AccountIdentityError('多个已登记账号使用同一名称，请按抖音号选择目标账号', expected=account)
    return matches[0] if matches else (key, {})


def _profile_is_inside(data_dir, profile: Path) -> bool:
    try:
        profile.resolve().relative_to(Path(data_dir).resolve())
        return True
    except (OSError, ValueError):
        return False


def _profile_has_login(profile: Path) -> bool:
    return any((profile / relative).is_file() for relative in (
        Path('Default/Cookies'), Path('Default/Network/Cookies'),
    ))


def _account_profile(data_dir, account: str) -> tuple[Path, bool, bool]:
    """Resolve ``(profile, bound, legacy_candidate)`` for an account.

    The existing legacy profile is selected for the first requested account only.
    It is never copied, moved, or overwritten. The caller binds it only after a
    positive creator-identity check.
    """
    data = Path(data_dir)
    legacy = _legacy_profile_dir(data)
    key = _account_key(account)
    if not key:
        return legacy, False, False
    accounts = _read_bindings(data)['accounts']
    _, item = _binding_for_account(accounts, account)
    if isinstance(item, dict) and isinstance(item.get('profile'), str) and item['profile']:
        profile = Path(item['profile'])
        if not profile.is_absolute():
            profile = data / profile
        if _profile_is_inside(data, profile):
            return profile, bool(item.get('identity')), False
    profile = data / ACCOUNT_PROFILE_ROOT_NAME / _account_token(account)
    # A dedicated profile already present is an explicit user choice. Keep the
    # unclaimed legacy profile available for the first account that actually
    # proves its identity, even when another account already owns a dedicated
    # profile.
    if profile.exists() and _profile_is_inside(data, profile):
        return profile, False, False
    def is_legacy_binding(entry: dict) -> bool:
        raw = entry.get('profile')
        if not raw:
            return False
        path = Path(raw)
        if not path.is_absolute():
            path = data / path
        return str(path.resolve()) == str(legacy.resolve())

    legacy_claimed = any(isinstance(entry, dict) and is_legacy_binding(entry)
                         for entry in accounts.values())
    if _profile_has_login(legacy) and not legacy_claimed:
        return legacy, False, True
    return profile, False, False


def _reserve_account_profile(data_dir, account: str, profile: Path) -> dict:
    """Reserve a dedicated profile after a legacy identity mismatch.

    This is only a routing hint. It carries no creator identity and therefore
    cannot authorize a publish until ``_verify_account_identity`` binds it.
    """
    data = Path(data_dir)
    key = _account_key(account)
    if not key or not _profile_is_inside(data, profile):
        raise AccountIdentityError('无法为该账号创建独立 Chrome 配置，请重试', expected=account)
    with JSON_LOCK:
        bindings = _read_bindings(data)
        accounts = bindings['accounts']
        item = accounts.get(key)
        if isinstance(item, dict) and item.get('profile'):
            return bindings
        accounts[key] = {'account': str(account).strip(), 'profile': str(profile.resolve()),
                         'provisional': True, 'reservedAt': stamp()}
        atomic_json(_bindings_path(data), bindings)
        return bindings


def _bind_account(data_dir, account: str, profile: Path, identity: dict | None = None) -> dict:
    """Persist a profile binding after an exact creator identity match."""
    data = Path(data_dir)
    key = _account_key(account)
    if not key or not _profile_is_inside(data, profile):
        raise AccountIdentityError('无法为该账号绑定 Chrome 配置，请重新登录后重试', expected=account)
    bindings = _read_bindings(data)
    accounts = bindings['accounts']
    resolved = str(profile.resolve())
    key, existing = _binding_for_account(accounts, account)
    if isinstance(existing, dict) and existing.get('profile'):
        existing_profile = Path(existing['profile'])
        if not existing_profile.is_absolute():
            existing_profile = data / existing_profile
        if str(existing_profile.resolve()) != resolved:
            raise AccountIdentityError('该账号已绑定其他 Chrome 配置，请先核对登录环境', expected=account)
        if identity:
            existing['identity'] = _identity_record(identity)
            existing.pop('provisional', None)
            accounts[key] = existing
            atomic_json(_bindings_path(data), bindings)
        return bindings
    for other_key, item in accounts.items():
        if other_key != key and isinstance(item, dict) and item.get('profile'):
            other = Path(item['profile'])
            if not other.is_absolute():
                other = data / other
            if str(other.resolve()) == resolved:
                raise AccountIdentityError('该 Chrome 配置已绑定其他账号，请先核对登录环境', expected=account)
    entry = {'account': str(account).strip(), 'profile': resolved, 'boundAt': stamp()}
    if identity:
        entry['identity'] = _identity_record(identity)
    accounts[key] = entry
    atomic_json(_bindings_path(data), bindings)
    return bindings


def profile_dir(data_dir, account: str = '') -> Path:
    return _account_profile(data_dir, account)[0]


def _profile_suffix(account: str) -> str:
    return _account_token(account) if _account_key(account) else ''


def _storage_account(data_dir, account: str, profile: Path | None = None) -> str:
    profile = profile or _account_profile(data_dir, account)[0]
    # Enrollment profiles begin with a random storage key. Keep that key after
    # binding so an already-running Chrome is never re-keyed underneath CDP.
    try:
        if profile.resolve() == _legacy_profile_dir(data_dir).resolve():
            return ''
    except OSError:
        pass
    _, item = _binding_for_account(_read_bindings(data_dir)['accounts'], account)
    if item.get('profile'):
        registered = Path(data_dir) / item['profile']
        if registered.resolve() == profile.resolve():
            return str(item.get('storageAccount') or item.get('account') or account or '').strip()
    return str(account or '').strip()


def _port_path(data_dir, account: str = '') -> Path:
    suffix = _profile_suffix(account)
    return Path(data_dir) / (f'publish-chrome-{suffix}.cdp-port' if suffix else 'publish-chrome.cdp-port')


def _stored_port(data_dir, account: str = '') -> int:
    try:
        return int(_port_path(data_dir, account).read_text(encoding='utf-8').strip())
    except (OSError, ValueError):
        return 9333 if not _account_key(account) else 0


def _id_path(data_dir, account: str = '') -> Path:
    suffix = _profile_suffix(account)
    return Path(data_dir) / (f'publish-chrome-{suffix}.cdp-id' if suffix else 'publish-chrome.cdp-id')


def _stored_id(data_dir, account: str = '') -> str:
    try:
        return _id_path(data_dir, account).read_text(encoding='utf-8').strip()
    except OSError:
        return ''


def _remember_id(data_dir, version: dict, account: str = ''):
    ws = str(version.get('webSocketDebuggerUrl') or '')
    if not ws:
        return
    try:
        _id_path(data_dir, account).parent.mkdir(parents=True, exist_ok=True)
        _id_path(data_dir, account).write_text(ws, encoding='utf-8')
    except OSError:
        pass


def _own_instance(data_dir, port: int, account: str = '') -> dict:
    """Return the CDP endpoint only when it is the browser this manager launched.

    The debugging port is just a localhost port: another tool on the machine (an
    admin screenshot runner, a leftover headless Chrome) can hold the stored value
    and answer /json/version. Driving that browser would silently act on a foreign
    profile that never logged in to the creator center, so the channel pins the
    browser endpoint id it launched and refuses anything else, including headless
    Chrome, which the channel never starts.
    """
    version = _version(port)
    if not version:
        return {}
    if 'Headless' in str(version.get('User-Agent', '')):
        return {}
    ws = str(version.get('webSocketDebuggerUrl') or '')
    if not ws:
        return {}
    stored = _stored_id(data_dir, account)
    if not stored or stored != ws:
        # A free-standing DevTools endpoint cannot prove which data directory
        # it belongs to. A fresh launch pins the endpoint before using it.
        return {}
    return version


def _port_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(0.3)
        return probe.connect_ex(('127.0.0.1', port)) != 0


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(('127.0.0.1', 0))
        return probe.getsockname()[1]


def _version(port: int) -> dict:
    # Probe the socket first: on Windows a dead localhost port can burn the full
    # requests timeout (proxy/retry), and status() is called on every settings read.
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.settimeout(0.05)
            if probe.connect_ex(('127.0.0.1', port)) != 0:
                return {}
    except OSError:
        return {}
    try:
        response = requests.get(f'http://127.0.0.1:{port}/json/version', timeout=1.2)
        return response.json() if response.ok else {}
    except (requests.RequestException, ValueError):
        return {}


def status(data_dir, account: str = '') -> dict:
    chrome = chrome_path()
    profile, bound, legacy_candidate = _account_profile(data_dir, account)
    file_account = _storage_account(data_dir, account, profile)
    port = _stored_port(data_dir, file_account)
    version = _own_instance(data_dir, port, file_account)
    cookies = [profile / 'Default' / 'Cookies', profile / 'Default' / 'Network' / 'Cookies']
    return {'chrome': chrome, 'chromeReady': bool(chrome and Path(chrome).is_file()),
            'profile': str(profile), 'profileReady': (profile / 'Default').is_dir(),
            'loginRequired': not any(path.is_file() for path in cookies),
            'port': port if version else None, 'running': bool(version),
            'portBusy': bool(not version and port and not _port_free(port)),
            'browser': version.get('Browser', ''), 'account': str(account or '').strip(),
            'accountBound': bound, 'legacyCandidate': legacy_candidate,
            'storageAccount': file_account,
            'identityStatus': 'unverified', 'observedAccount': ''}


def launch(data_dir, account: str = '') -> dict:
    account = str(account or '').strip()
    with _PROFILE_LOCK:
        current = status(data_dir, account)
        opened = _open_profile(data_dir, account, current)
        if not account:
            _activate_any(opened['port'])
            return opened
        checked = _launch_identity_check(data_dir, account, opened)
        if not current['legacyCandidate'] or checked.get('identityStatus') != 'mismatch':
            return checked
        # The old profile cannot be attributed to this account. Leave it in
        # place and offer the requested account's own window for sign-in.
        dedicated = Path(data_dir) / ACCOUNT_PROFILE_ROOT_NAME / _account_token(account)
        _reserve_account_profile(data_dir, account, dedicated)
        opened = _open_profile(data_dir, account, status(data_dir, account))
        return _launch_identity_check(data_dir, account, opened)


def _open_profile(data_dir, account: str, current: dict) -> dict:
    profile = Path(current['profile'])
    if not _profile_is_inside(data_dir, profile):
        raise ChannelError('Chrome 配置目录越界，已停止启动发布浏览器')
    if current['running']:
        return current
    if not current['chromeReady']:
        raise ChannelError('未找到本机 Chrome，请先安装 Google Chrome')
    file_account = current['storageAccount']
    port = _stored_port(data_dir, file_account)
    if not port or not _port_free(port):
        port = _free_port()
    profile.mkdir(parents=True, exist_ok=True)
    _port_path(data_dir, file_account).write_text(str(port), encoding='utf-8')
    _id_path(data_dir, file_account).unlink(missing_ok=True)
    subprocess.Popen([current['chrome'], f'--remote-debugging-port={port}', f'--user-data-dir={profile}',
                      *CHROME_FLAGS, '--window-size=1424,900', UPLOAD_URL],
                     cwd=str(profile), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, close_fds=True)
    deadline = time.monotonic() + 25
    while time.monotonic() < deadline:
        version = _version(port)
        if version and 'Headless' not in str(version.get('User-Agent', '')):
            _remember_id(data_dir, version, file_account)
            return status(data_dir, account)
        time.sleep(0.5)
    raise ChannelError('管理器 Chrome 未能开启调试通道。请关闭该发布 Chrome 窗口后重试。')


def profile_status(data_dir, profile: Path, storage_account: str = '') -> dict:
    """Return status for an isolated profile that is not bound yet."""
    data = Path(data_dir)
    profile = Path(profile)
    if not _profile_is_inside(data, profile):
        raise ChannelError('Chrome 配置目录越界，已停止启动发布浏览器')
    storage_account = str(storage_account or '').strip()
    chrome = chrome_path()
    port = _stored_port(data, storage_account)
    version = _own_instance(data, port, storage_account)
    cookies = [profile / 'Default' / 'Cookies', profile / 'Default' / 'Network' / 'Cookies']
    return {'chrome': chrome, 'chromeReady': bool(chrome and Path(chrome).is_file()),
            'profile': str(profile), 'profileReady': (profile / 'Default').is_dir(),
            'loginRequired': not any(path.is_file() for path in cookies),
            'port': port if version else None, 'running': bool(version),
            'portBusy': bool(not version and port and not _port_free(port)),
            'browser': version.get('Browser', ''), 'storageAccount': storage_account}


def launch_custom_profile(data_dir, profile: Path, storage_account: str = '', url: str = UPLOAD_URL) -> dict:
    """Open an isolated Chrome profile without assuming a creator account.

    Account enrollment is the only caller. Normal publication still goes
    through :func:`launch`, which verifies the live creator identity first.
    """
    data = Path(data_dir)
    profile = Path(profile)
    if not _profile_is_inside(data, profile):
        raise ChannelError('Chrome 配置目录越界，已停止启动发布浏览器')
    storage_account = str(storage_account or '').strip()
    with _PROFILE_LOCK:
        current = profile_status(data, profile, storage_account)
        if current['running']:
            return current
        if not current['chromeReady']:
            raise ChannelError('未找到本机 Chrome，请先安装 Google Chrome')
        port = _stored_port(data, storage_account)
        if not port or not _port_free(port):
            port = _free_port()
        profile.mkdir(parents=True, exist_ok=True)
        _port_path(data, storage_account).write_text(str(port), encoding='utf-8')
        _id_path(data, storage_account).unlink(missing_ok=True)
        subprocess.Popen([current['chrome'], f'--remote-debugging-port={port}',
                          f'--user-data-dir={profile}', *CHROME_FLAGS,
                          '--window-size=1424,900', url],
                         cwd=str(profile), stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         close_fds=True)
        deadline = time.monotonic() + 25
        while time.monotonic() < deadline:
            version = _version(port)
            if version and 'Headless' not in str(version.get('User-Agent', '')):
                _remember_id(data, version, storage_account)
                return profile_status(data, profile, storage_account)
            time.sleep(0.5)
        raise ChannelError('管理器 Chrome 未能开启调试通道。请关闭该发布 Chrome 窗口后重试。')


CREATOR_IDENTITY_ENDPOINTS = (
    '/aweme/v1/creator/pc/user/info/',
    '/aweme/v1/creator/user/info/',
)
CREATOR_DISPLAY_ENDPOINT = '/web/api/media/user/info/?device_platform=web'


def _identity_record(identity: dict) -> dict:
    result = {}
    for key in ('uid', 'sec_uid', 'unique_id', 'nickname', 'nick_name'):
        value = str(identity.get(key) or '').strip()
        if value:
            result[key] = value
    return result


def _identity_values(identity: dict) -> list[str]:
    values = []
    for key in ('unique_id', 'nickname', 'nick_name', 'uid', 'sec_uid'):
        value = str(identity.get(key) or '').strip()
        if value and value not in values:
            values.append(value)
    return values


def _wait_creator_origin(cdp: CDP):
    try:
        _wait(cdp, f'location.origin === {json.dumps(CREATOR_ORIGIN)}', 8, '未打开抖音创作者中心')
    except (ChannelError, OSError, ConnectionClosed) as error:
        raise AccountIdentityError('无法确认抖音创作者中心当前登录身份，请核对浏览器页面后重试') from error


def _merge_creator_display(identity: dict, profile: dict) -> dict:
    if not isinstance(profile, dict) or not _same_creator(identity, profile):
        return identity
    display = _identity_record(profile)
    if not (identity.get('nickname') or identity.get('nick_name')):
        nickname = display.get('nickname') or display.get('nick_name')
        if nickname:
            identity['nickname'] = nickname
    if not identity.get('unique_id') and display.get('unique_id'):
        identity['unique_id'] = display['unique_id']
    return identity


def _read_creator_identity(cdp: CDP) -> dict:
    """Read the authenticated creator identity through same-origin API calls.

    The endpoints are read-only and requests stay on creator.douyin.com. A page
    DOM label is not sufficient because a post title or a suggested account can
    contain arbitrary account-looking text.
    """
    expression = f"""(async () => {{
      if (location.origin !== {json.dumps(CREATOR_ORIGIN)}) return null;
      const endpoints = {json.dumps(list(CREATOR_IDENTITY_ENDPOINTS), ensure_ascii=False)};
      const fields = ['uid', 'sec_uid', 'unique_id', 'nickname', 'nick_name'];
      const read = async (path, timeout = 5500) => {{
        try {{
          const response = await fetch(path, {{credentials: 'same-origin', cache: 'no-store',
            redirect: 'error', signal: AbortSignal.timeout(timeout)}});
          if (!response.ok) return null;
          // Creator IDs can exceed JavaScript's safe integer range.
          return JSON.parse(await response.text(), (key, value, context) => {{
            if (!['uid', 'user_id', 'unique_id'].includes(key) || typeof value !== 'number') return value;
            return context?.source ?? (Number.isSafeInteger(value) ? String(value) : '');
          }});
        }} catch {{ return null; }}
      }};
      const responses = await Promise.all(endpoints.map(path => read(path)));
      if (responses.some(body => body && [4, 8, '4', '8'].includes(body.status_code))) return null;
      const identities = responses.filter(body => body && [0, '0'].includes(body.status_code)).map(body => {{
        const profile = body.user_profile ?? {{}};
        const identity = {{}};
        for (const key of fields) {{
          const value = ['uid', 'sec_uid'].includes(key) ? body[key] || profile[key] : profile[key] || body[key];
          if (typeof value === 'string' && value.trim()) identity[key] = value.trim();
        }}
        return identity;
      }}).filter(identity => identity.uid || identity.sec_uid);
      if (!identities.length) return null;
      const [first, second] = identities;
      if (second) {{
        const ids = ['uid', 'sec_uid'].filter(key => first[key] && second[key]);
        if (!ids.length || ids.some(key => first[key] !== second[key])) return null;
      }}
      const creator = {{status_code: 0, ...first, ...second}};
      if (creator.nickname || creator.nick_name) return JSON.stringify(creator);
      // The creator center also loads this response for the account card.
      const media = await read({json.dumps(CREATOR_DISPLAY_ENDPOINT)}, 2200);
      if (media && [0, '0'].includes(media.status_code) && media.user) {{
        const user = media.user;
        creator.displayProfile = {{
          uid: user.uid || user.user_id, sec_uid: user.sec_uid,
          nickname: user.nickname || user.nick_name, unique_id: user.unique_id
        }};
      }}
      return JSON.stringify(creator);
    }})()"""
    try:
        raw = cdp.eval(expression)
        value = json.loads(raw or '{}') if isinstance(raw, str) else (raw or {})
    except (ChannelError, ValueError, TypeError, OSError, ConnectionClosed) as error:
        raise AccountIdentityError('无法读取抖音当前登录账号，请先在专用 Chrome 完成登录后重试') from error
    if not isinstance(value, dict):
        return {}
    # Keep the helper tolerant of a single-endpoint fixture and of future
    # creator responses that put identity fields only under user_profile.
    profile = value.get('user_profile')
    if isinstance(profile, dict):
        for key in ('uid', 'sec_uid', 'unique_id', 'nickname', 'nick_name'):
            if value.get(key) in (None, '') and profile.get(key) not in (None, ''):
                value[key] = str(profile[key])
    return _merge_creator_display(value, value.pop('displayProfile', {}))


def _bound_identity(data_dir, account: str) -> dict:
    _, item = _binding_for_account(_read_bindings(data_dir)['accounts'], account)
    identity = item.get('identity')
    return identity if isinstance(identity, dict) else {}


def _same_creator(previous: dict, current: dict) -> bool:
    comparable = [key for key in ('uid', 'sec_uid') if previous.get(key) and current.get(key)]
    return bool(comparable) and all(previous[key] == current[key] for key in comparable)


def _verify_account_identity(data_dir, account: str, cdp: CDP, profile: Path | None = None,
                             *, prepared_identity: dict | None = None) -> dict:
    """Fail closed unless the current creator API identity matches the task account."""
    expected = str(account or '').strip()
    if not expected:
        raise AccountIdentityError('发布任务缺少发布账号，无法核对 Chrome 登录身份')
    identity = _read_creator_identity(cdp)
    status_code = identity.get('status_code')
    values = _identity_values(identity)
    if status_code not in (0, '0') or not (identity.get('uid') or identity.get('sec_uid')):
        raise AccountIdentityError('无法确认专用 Chrome 当前登录账号，请扫码登录并重试',
                                   expected=expected, observed=values, status='unverified')
    identity = _identity_record(identity)
    profile = profile or profile_dir(data_dir, expected)
    with JSON_LOCK:
        bound = _bound_identity(data_dir, expected)
        if any(pin and not _same_creator(pin, identity) for pin in (bound, prepared_identity)):
            raise AccountIdentityError(f'「{expected}」的 Chrome 当前登录身份与已核对账号不一致',
                                       expected=expected, observed=values, status='mismatch')
        if not bound and not prepared_identity and not any(_account_key(value) == _account_key(expected) for value in values):
            raise AccountIdentityError(f'Chrome 当前登录身份与任务账号「{expected}」不一致',
                                       expected=expected, observed=values, status='mismatch')
        _bind_account(data_dir, expected, profile, {**bound, **identity})
    return {'status': 'verified', 'expected': expected, 'observed': values,
            'identity': identity, 'profile': str(profile)}


def _launch_identity_check(data_dir, account: str, current: dict) -> dict:
    """Read the creator identity and leave the selected account's page open."""
    if not current.get('port'):
        return {**current, 'identityStatus': 'unverified',
                'message': '管理器 Chrome 调试通道尚未就绪，请稍后重试'}
    target = None
    cdp = None
    try:
        existing = _activate_any(current['port'])
        if not existing:
            target = _new_tab(current['port'], UPLOAD_URL)
        cdp = _connect(current['port'], (existing or target)['id'])
        _wait_creator_origin(cdp)
        identity = _verify_account_identity(data_dir, account, cdp, Path(current['profile']))
        display = identity['identity']
        observed = display.get('nickname') or display.get('nick_name') or next(iter(identity['observed']), account)
        return {**current, 'accountBound': True, 'legacyCandidate': False, 'loginRequired': False,
                'identityStatus': 'verified', 'observedAccount': observed}
    except AccountIdentityError as error:
        return {**current, 'identityStatus': error.identity_status,
                'observedAccount': next(iter(error.observed), ''), 'message': str(error)}
    except (ChannelError, OSError, ConnectionClosed):
        return {**current, 'identityStatus': 'unverified', 'message': '无法读取 Chrome 登录身份，请打开账号页面后重试'}
    finally:
        if cdp is not None:
            cdp.close()
        if target and current.get('legacyCandidate'):
            _close_tab(current['port'], target['id'])


def _activate_any(port: int | None) -> dict:
    if not port:
        return {}
    try:
        targets = requests.get(f'http://127.0.0.1:{port}/json/list', timeout=2).json()
        page = next((item for item in targets if item.get('type') == 'page'
                     and item.get('url', '').startswith(CREATOR_ORIGIN + '/')), {})
        if page and page.get('id'):
            requests.get(f"http://127.0.0.1:{port}/json/activate/{page['id']}", timeout=2)
            return page
    except (requests.RequestException, ValueError):
        pass
    return {}


class CDP:
    def __init__(self, ws_url: str, timeout: float = 30):
        self.ws = connect(ws_url, max_size=64 * 1024 * 1024, open_timeout=timeout)
        self.timeout = timeout
        self.ident = 0

    def call(self, method: str, **params):
        self.ident += 1
        ident = self.ident
        self.ws.send(json.dumps({'id': ident, 'method': method, 'params': params}))
        while True:
            message = json.loads(self.ws.recv(timeout=self.timeout))
            if message.get('id') != ident:
                continue
            if 'error' in message:
                raise ChannelError(f"浏览器操作失败：{message['error'].get('message', '未知错误')}")
            return message.get('result', {})

    def eval(self, expression: str):
        result = self.call('Runtime.evaluate', expression=expression, returnByValue=True,
                           awaitPromise=True, userGesture=True)
        details = result.get('exceptionDetails')
        if details:
            # Chrome reports the bare word "Uncaught" in text; the real TypeError/message
            # only exists in exception.description, so never drop it.
            exception = details.get('exception') or {}
            description = str(exception.get('description') or '').splitlines()[0].strip()
            reason = description or str(details.get('text') or '未知错误')
            raise ChannelError(f'页面脚本执行失败：{reason}')
        return result.get('result', {}).get('value')

    def navigate(self, url: str):
        self.call('Page.enable')
        self.call('Page.navigate', url=url)
        self.call('Page.bringToFront')

    def shot(self, path: Path) -> str:
        self.call('Page.bringToFront')
        data = self.call('Page.captureScreenshot', format='png')['data']
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(base64.b64decode(data))
        return digest(path)

    def close(self):
        try:
            self.ws.close()
        except Exception:
            pass


def _new_tab(port: int, url: str) -> dict:
    try:
        response = requests.put(f'http://127.0.0.1:{port}/json/new', timeout=5)
        response.raise_for_status()
        target = response.json()
    except (requests.RequestException, ValueError) as error:
        raise ChannelError('无法打开管理器 Chrome 标签页，请确认浏览器仍在运行') from error
    cdp = CDP(target['webSocketDebuggerUrl'])
    try:
        cdp.navigate(url)
    finally:
        cdp.close()
    return target


def _close_tab(port: int, target_id: str):
    try:
        requests.get(f'http://127.0.0.1:{port}/json/close/{target_id}', timeout=3)
    except requests.RequestException:
        pass


def _target(port: int, target_id: str) -> dict:
    try:
        targets = requests.get(f'http://127.0.0.1:{port}/json/list', timeout=3).json()
    except (requests.RequestException, ValueError) as error:
        raise ChannelError('管理器 Chrome 调试通道已断开，请重新准备') from error
    target = next((item for item in targets if item.get('id') == target_id and item.get('type') == 'page'), None)
    if not target:
        raise ChannelError('发布准备页面已关闭，请重新准备')
    return target


def _connect(port: int, target_id: str) -> CDP:
    return CDP(_target(port, target_id)['webSocketDebuggerUrl'])


def _list_targets(port: int) -> list[dict]:
    try:
        targets = requests.get(f'http://127.0.0.1:{port}/json/list', timeout=3).json()
    except (requests.RequestException, ValueError):
        return []
    return [item for item in targets if item.get('type') == 'page'] if isinstance(targets, list) else []
