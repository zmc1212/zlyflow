"""Explicit local enrollment of Douyin creator accounts.

The registry never asks the manager to type an account name and never copies or
rewrites Chrome cookies.  Enrollment opens a new profile, waits for the user to
finish the normal Douyin login flow, then reads the creator identity from the
same-origin creator API before persisting a binding.
"""
from __future__ import annotations

import re
import uuid
from pathlib import Path

import requests

from . import browser_channel
from .library import JSON_LOCK, atomic_json, read_json, stamp


ENROLLMENT_FILE = 'publish-chrome-enrollment.json'
ENROLLMENT_PROFILE_PREFIX = 'enrollment-'
_ID_RE = re.compile(r'^[0-9a-f]{32}$')
_ACTIVE_STATES = {'pending', 'failed'}


def _data(data_dir) -> Path:
    return Path(data_dir).resolve()


def _enrollment_path(data_dir) -> Path:
    return _data(data_dir) / ENROLLMENT_FILE


def _read_enrollment(data_dir) -> dict:
    raw = read_json(_enrollment_path(data_dir), {})
    return dict(raw) if isinstance(raw, dict) else {}


def _write_enrollment(data_dir, entry: dict):
    atomic_json(_enrollment_path(data_dir), entry)


def _active(entry: dict) -> bool:
    enrollment_id = str(entry.get('id') or '').strip().lower()
    return bool(_ID_RE.fullmatch(enrollment_id) and str(entry.get('state') or '') in _ACTIVE_STATES)


def _pending_view(entry: dict) -> dict | None:
    if not entry or not _active(entry):
        return None
    return {'id': str(entry.get('id') or '')}


def _legacy_claimed(data_dir, bindings: dict) -> bool:
    legacy = (Path(data_dir) / browser_channel.LEGACY_PROFILE_NAME).resolve()
    for entry in (bindings.get('accounts') or {}).values():
        if not isinstance(entry, dict) or not entry.get('profile'):
            continue
        profile = Path(entry['profile'])
        if not profile.is_absolute():
            profile = Path(data_dir) / profile
        try:
            if profile.resolve() == legacy:
                return True
        except OSError:
            continue
    return False


def _identity(entry: dict) -> dict:
    value = entry.get('identity') if isinstance(entry, dict) else None
    return value if isinstance(value, dict) else {}


def _normalize_identity(value: dict) -> dict:
    identity = dict(value) if isinstance(value, dict) else {}
    profile = identity.get('user_profile')
    if isinstance(profile, dict):
        for key in ('uid', 'sec_uid', 'unique_id', 'nickname', 'nick_name'):
            if identity.get(key) in (None, '') and profile.get(key) not in (None, ''):
                identity[key] = str(profile[key]).strip()
    return identity


def _presentation(entry: dict) -> dict:
    identity = _identity(entry)
    account = str(entry.get('account') or '').strip()
    nickname = str(identity.get('nickname') or identity.get('nick_name') or '').strip()
    douyin_id = str(identity.get('unique_id') or '').strip()
    aliases = []
    for value in (identity.get('unique_id'), identity.get('nickname'), identity.get('nick_name')):
        value = str(value or '').strip()
        if value and value != account and value not in aliases:
            aliases.append(value)
    return {'account': account, 'nickname': nickname, 'douyinId': douyin_id, 'aliases': aliases}


def _accounts(data_dir) -> list[dict]:
    bindings = browser_channel._read_bindings(data_dir)
    result = []
    for entry in (bindings.get('accounts') or {}).values():
        if not isinstance(entry, dict) or entry.get('provisional') or entry.get('enrollmentId'):
            continue
        identity = _identity(entry)
        if not (identity.get('uid') or identity.get('sec_uid')):
            continue
        presentation = _presentation(entry)
        if presentation['account']:
            result.append(presentation)
    result.sort(key=lambda item: item['account'].casefold())
    return result


def _result(data_dir, **extra) -> dict:
    with JSON_LOCK:
        bindings = browser_channel._read_bindings(data_dir)
        enrollment = _read_enrollment(data_dir)
        result = {
            'accounts': _accounts(data_dir),
            'pending': _pending_view(enrollment),
            'legacyAvailable': bool(
                browser_channel._profile_has_login(Path(data_dir) / browser_channel.LEGACY_PROFILE_NAME)
                and not _legacy_claimed(data_dir, bindings)),
        }
    result.update(extra)
    return result


def list_accounts(data_dir) -> dict:
    """List registered accounts and the durable enrollment status."""
    return _result(data_dir)


def _new_id() -> str:
    return uuid.uuid4().hex


def _validate_id(enrollment_id: str) -> str:
    value = str(enrollment_id or '').strip().lower()
    if not _ID_RE.fullmatch(value):
        raise ValueError('账号注册会话标识无效')
    return value


def _pending_for(data_dir, enrollment_id: str) -> dict:
    expected = _validate_id(enrollment_id)
    entry = _read_enrollment(data_dir)
    if str(entry.get('id') or '') != expected:
        raise ValueError('账号注册会话不存在或已被替换')
    return entry


def _profile_for(data_dir, entry: dict) -> Path:
    data = _data(data_dir)
    raw = str(entry.get('profile') or '').strip()
    if not raw:
        raise ValueError('账号注册 Chrome 配置目录缺失')
    profile = Path(raw)
    if not profile.is_absolute():
        profile = data / profile
    if not browser_channel._profile_is_inside(data, profile):
        raise ValueError('账号注册 Chrome 配置目录无效')
    if profile.resolve() == data:
        raise ValueError('账号注册 Chrome 配置不能使用数据目录本身')
    return profile


def _storage_key(entry: dict) -> str:
    value = str(entry.get('storageAccount') or '').strip()
    if not value:
        raise ValueError('账号注册 Chrome 配置缺少调试存储标识')
    return value


def _account_label(identity: dict) -> str:
    value = str(identity.get('unique_id') or identity.get('uid')
                or identity.get('sec_uid') or '').strip()
    if not value or len(value) > 80 or any(ord(char) < 32 for char in value):
        raise ValueError('抖音当前登录身份缺少可用的抖音号')
    return value


def _identity_conflict(bindings: dict, account: str, identity: dict) -> tuple[str, dict] | None:
    key = browser_channel._account_key(account)
    for other_key, entry in (bindings.get('accounts') or {}).items():
        if not isinstance(entry, dict) or entry.get('provisional') or entry.get('enrollmentId'):
            continue
        existing_account = str(entry.get('account') or '').strip()
        existing_identity = _identity(entry)
        if existing_account and browser_channel._account_key(existing_account) == key:
            return 'account', entry
        if existing_identity and browser_channel._same_creator(existing_identity, identity):
            return 'identity', entry
    return None


def _register(data_dir, entry: dict, identity: dict) -> dict:
    data = _data(data_dir)
    profile = _profile_for(data, entry)
    identity = _normalize_identity(identity)
    if identity.get('status_code') not in (0, '0'):
        raise ValueError('抖音当前登录身份尚未验证，不能注册')
    account = _account_label(identity)
    identity = browser_channel._identity_record(identity)
    if not identity.get('uid') and not identity.get('sec_uid'):
        raise ValueError('抖音当前登录身份缺少稳定 UID，不能注册')
    with JSON_LOCK:
        bindings = browser_channel._read_bindings(data)
        conflict = _identity_conflict(bindings, account, identity)
        if conflict:
            return {'conflict': conflict[0], 'existing': _presentation(conflict[1]), 'account': account}
        resolved = str(profile.resolve())
        for existing in (bindings.get('accounts') or {}).values():
            if not isinstance(existing, dict) or not existing.get('profile'):
                continue
            other = Path(existing['profile'])
            if not other.is_absolute():
                other = data / other
            if str(other.resolve()) == resolved:
                return {'conflict': 'profile', 'existing': _presentation(existing), 'account': account}
        accounts = bindings.setdefault('accounts', {})
        key = browser_channel._account_key(account)
        bound = {'account': account, 'profile': resolved,
                 'identity': identity, 'boundAt': stamp(), 'enrolledAt': stamp()}
        storage = str(entry.get('storageAccount') or '').strip()
        if storage:
            bound['storageAccount'] = storage
        accounts[key] = bound
        atomic_json(browser_channel._bindings_path(data), bindings)
        return {'conflict': '', 'account': account, 'entry': bound}


def _creator_page(port: int) -> dict:
    """Find a creator page without activating/focusing any tab."""
    try:
        targets = requests.get(f'http://127.0.0.1:{port}/json/list', timeout=2).json()
    except (requests.RequestException, ValueError):
        return {}
    return next((item for item in targets
                 if item.get('type') == 'page'
                 and str(item.get('url') or '').startswith(browser_channel.CREATOR_ORIGIN + '/')), {})


def _live_identity(data_dir, entry: dict) -> tuple[dict, str, bool]:
    profile = _profile_for(data_dir, entry)
    storage = _storage_key(entry)
    current = browser_channel.profile_status(data_dir, profile, storage)
    if not current.get('running') or not current.get('port'):
        return {}, '注册 Chrome 已关闭；点击“新增账号”可重新打开原注册窗口后再检查', False
    target = _creator_page(current['port'])
    if not target:
        return {}, '请在新增账号打开的 Chrome 中打开抖音创作者中心并完成登录', True
    cdp = None
    try:
        cdp = browser_channel._connect(current['port'], target['id'])
        browser_channel._wait_creator_origin(cdp)
        return browser_channel._read_creator_identity(cdp), '', True
    except browser_channel.AccountIdentityError as error:
        return {}, str(error), True
    except (browser_channel.ChannelError, OSError):
        return {}, '暂时无法读取抖音当前登录身份，请保持注册 Chrome 打开后重试', True
    finally:
        if cdp is not None:
            cdp.close()


def begin_enrollment(data_dir) -> dict:
    """Create or resume one durable isolated account-login window."""
    data = _data(data_dir)
    data.mkdir(parents=True, exist_ok=True)
    with browser_channel._PROFILE_LOCK:
        existing = _read_enrollment(data)
        if _active(existing):
            try:
                browser_channel.launch_custom_profile(data, _profile_for(data, existing),
                                                      _storage_key(existing))
            except (browser_channel.ChannelError, OSError) as error:
                existing['state'] = 'failed'
                existing['message'] = str(error)
                existing['updatedAt'] = stamp()
                with JSON_LOCK:
                    _write_enrollment(data, existing)
                return _result(data, message=str(error), browserRunning=False)
            return _result(data, message=existing.get('message', ''), browserRunning=True)
        enrollment_id = _new_id()
        profile = data / browser_channel.ACCOUNT_PROFILE_ROOT_NAME / (ENROLLMENT_PROFILE_PREFIX + enrollment_id)
        entry = {'version': 1, 'id': enrollment_id, 'state': 'pending',
                 'profile': str(profile.resolve()),
                 'storageAccount': f'__browser_enrollment_{enrollment_id}',
                 'createdAt': stamp(), 'updatedAt': stamp()}
        with JSON_LOCK:
            _write_enrollment(data, entry)
        try:
            browser_channel.launch_custom_profile(data, profile, entry['storageAccount'])
        except (browser_channel.ChannelError, OSError) as error:
            entry['state'] = 'failed'
            entry['message'] = str(error)
            entry['updatedAt'] = stamp()
            with JSON_LOCK:
                _write_enrollment(data, entry)
            return _result(data, message=str(error), browserRunning=False)
        return _result(data, browserRunning=True)


def poll_enrollment(data_dir, enrollment_id: str) -> dict:
    """Passively check the current creator tab and bind a verified identity."""
    data = _data(data_dir)
    with browser_channel._PROFILE_LOCK:
        with JSON_LOCK:
            entry = _pending_for(data, enrollment_id)
        if entry.get('state') == 'completed':
            return _result(data, addedAccount=_presentation(entry))
        if entry.get('state') == 'cancelled':
            return _result(data, message='账号注册已取消')
        if entry.get('state') == 'duplicate':
            return _result(data, message=entry.get('message') or '该抖音身份已经注册',
                           duplicate=True, existingAccount=entry.get('existingAccount') or None)
        identity, message, browser_running = _live_identity(data, entry)
        if not identity:
            entry['message'] = message or '尚未读到已登录的抖音创作者身份'
            entry['updatedAt'] = stamp()
            with JSON_LOCK:
                # Re-read the id while holding the write lock: cancel cannot win
                # this lock while the passive check is in flight.
                current = _pending_for(data, entry['id'])
                if current.get('state') == 'cancelled':
                    return _result(data, message='账号注册已取消')
                _write_enrollment(data, entry)
            return _result(data, message=entry['message'], browserRunning=browser_running)
        identity = _normalize_identity(identity)
        registration = _register(data, entry, identity)
        if registration.get('conflict'):
            existing = registration.get('existing') or {}
            entry.update(state='duplicate', identity=browser_channel._identity_record(identity),
                         account=registration.get('account', ''),
                         existingAccount=existing,
                         message=('该抖音身份已注册为「%s」，未替换现有 Chrome 配置' %
                                  (existing.get('account') or registration.get('account') or '未知账号')),
                         updatedAt=stamp())
            with JSON_LOCK:
                _write_enrollment(data, entry)
            return _result(data, message=entry['message'], browserRunning=browser_running,
                           duplicate=True, existingAccount=existing)
        entry.update(state='completed', account=registration['account'],
                     identity=browser_channel._identity_record(identity),
                     completedAt=stamp(), updatedAt=stamp(), message='账号已添加')
        with JSON_LOCK:
            _write_enrollment(data, entry)
        return _result(data, addedAccount=_presentation(entry), message='账号已添加', browserRunning=True)


def cancel_enrollment(data_dir, enrollment_id: str) -> dict:
    """Cancel a pending enrollment without deleting its profile or cookies."""
    data = _data(data_dir)
    with browser_channel._PROFILE_LOCK:
        with JSON_LOCK:
            entry = _pending_for(data, enrollment_id)
            if entry.get('state') == 'completed':
                return _result(data, message='账号注册已经完成，不能取消')
            if entry.get('state') == 'cancelled':
                return _result(data, message='账号注册已取消')
            entry.update(state='cancelled', cancelledAt=stamp(), updatedAt=stamp(),
                         message='账号注册已取消')
            _write_enrollment(data, entry)
        return _result(data, message='账号注册已取消')


def import_legacy(data_dir) -> dict:
    """Explicitly register the old ``publish-chrome`` login when it matches."""
    data = _data(data_dir)
    with browser_channel._PROFILE_LOCK:
        bindings = browser_channel._read_bindings(data)
        legacy = data / browser_channel.LEGACY_PROFILE_NAME
        if _legacy_claimed(data, bindings):
            return _result(data, message='原管理器 Chrome 配置已经绑定账号')
        if not browser_channel._profile_has_login(legacy):
            return _result(data, message='未找到可导入的原管理器 Chrome 登录信息')
        try:
            current = browser_channel.launch(data, '')
        except (browser_channel.ChannelError, OSError) as error:
            return _result(data, message=str(error))
        if not current.get('running') or not current.get('port'):
            return _result(data, message='原管理器 Chrome 尚未运行，请重试')
        target = _creator_page(current['port'])
        if not target:
            return _result(data, message='请在原管理器 Chrome 打开抖音创作者中心后重试')
        cdp = None
        try:
            cdp = browser_channel._connect(current['port'], target['id'])
            browser_channel._wait_creator_origin(cdp)
            identity = browser_channel._read_creator_identity(cdp)
        except (browser_channel.AccountIdentityError, browser_channel.ChannelError, OSError) as error:
            return _result(data, message=str(error))
        finally:
            if cdp is not None:
                cdp.close()
        entry = {'profile': str(legacy.resolve())}
        registration = _register(data, entry, identity)
        if registration.get('conflict'):
            existing = registration.get('existing') or {}
            return _result(data, message='该抖音身份已注册为「%s」，未替换现有 Chrome 配置' %
                           (existing.get('account') or registration.get('account') or '未知账号'))
        return _result(data, addedAccount=_presentation(registration['entry']), message='原管理器账号已添加')
