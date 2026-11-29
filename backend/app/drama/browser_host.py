"""Report whether this process inherited a Codex browser access host."""
from __future__ import annotations

import os

BROWSER_ACCESS_ENV = ('BROWSER_USE_ACCESS_EXECUTOR_ID', 'BROWSER_USE_ACCESS_PIPE_PATH',
                      'BROWSER_USE_ACCESS_VERIFYING_IDENTITY')
HOST_UNAVAILABLE_HINTS = ('browser access host is unavailable',
                          'local browser use is disabled',
                          '浏览器访问宿主仍不可用',
                          '浏览器访问宿主不可用',
                          '浏览器访问宿主缺失',
                          '未继承浏览器访问宿主',
                          '拿不到可用的 chrome 浏览器通道')


def browser_channel_blocked(message) -> bool:
    """Recognise any wording that means this process cannot reach a usable Chrome channel.

    Codex answers in the language the session runs in, so the English and the Chinese
    phrasings of the same denial both have to match.
    """
    text = str(message or '').lower()
    return any(hint in text for hint in HOST_UNAVAILABLE_HINTS)


def executor_scope(environ: dict | None = None) -> str:
    """Classify the inherited executor id; only the desktop mints a user-scoped grant."""
    current = os.environ if environ is None else environ
    executor = current.get(BROWSER_ACCESS_ENV[0], '')
    if not executor:
        return 'absent'
    if 'native-browser-plugin' in executor:
        return 'native_plugin'
    if 'user-' in executor:
        return 'user'
    return 'other'


def browser_access_env(environ: dict | None = None) -> dict:
    current = os.environ if environ is None else environ
    return {key: current[key] for key in BROWSER_ACCESS_ENV if current.get(key)}


def browser_host_available(environ: dict | None = None) -> bool:
    return len(browser_access_env(environ)) == len(BROWSER_ACCESS_ENV)


def missing_browser_access_keys(environ: dict | None = None) -> list:
    current = os.environ if environ is None else environ
    return [key for key in BROWSER_ACCESS_ENV if not current.get(key)]
