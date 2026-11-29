"""Shared constants, message templates, channel exceptions and small
CDP/text helpers for the manager browser channel package."""
from __future__ import annotations

import time


CREATOR_ORIGIN = 'https://creator.douyin.com'
UPLOAD_URL = f'{CREATOR_ORIGIN}/creator-micro/content/upload'
MANAGE_URL = f'{CREATOR_ORIGIN}/creator-micro/content/manage?enter_from=publish'
TITLE_SELECTOR = 'input[placeholder*="作品标题"]'
EDITOR_SELECTOR = '[data-slate-editor="true"]'
TOPIC_ROW_SELECTOR = '[class*="mention-suggest-item-container-"]'
TOPIC_LOOKUP_SECONDS = 1.6
COVER_STEPS = ('设置竖封面', '设置横封面')
COVER_CONTROL_SELECTOR = '[class*=coverControl]'
AI_COVER_TIMEOUT = 240
AI_COVER_FINISH_TIMEOUT = 90
CHROME_FLAGS = ('--no-first-run', '--no-default-browser-check', '--disable-session-crashed-bubble',
                '--disable-features=Translate', '--remote-allow-origins=*',
                # The publish window is only ever in the background while you work elsewhere,
                # and Chrome then marks it hidden and freezes the Douyin cover generator with
                # no way back from CDP (Windows blocks the focus steal). Keep it "visible".
                '--disable-backgrounding-occluded-windows', '--disable-background-timer-throttling',
                '--disable-renderer-backgrounding')
LOGIN_HINTS = ('扫码登录', '验证码登录', '密码登录', '登录后即可发布')
UPLOAD_ERRORS = ('上传失败', '视频上传失败', '网络异常，请重试')
SECURITY_HINTS = ('请完成验证', '安全验证', '拖动滑块', '请拖动下方滑块完成拼图')
DRAFT_SAVE_TEXTS = ('暂存离开', '存草稿', '存为草稿', '保存草稿')
DRAFT_SAVED_HINTS = ('草稿保存成功', '保存成功', '已存草稿', '已保存到草稿', '暂存成功', '已暂存')
DRAFT_RESUME_TEXTS = ('继续编辑', '继续上次编辑', '继续未完成', '恢复草稿')


class ChannelError(ValueError):
    """A recoverable manager-channel failure; publish may not have happened."""


class AccountIdentityError(ChannelError):
    """The logged-in creator identity cannot be proven to match the task."""

    def __init__(self, message: str, *, expected: str = '', observed: list[str] | None = None,
                 status: str = 'unverified'):
        super().__init__(message)
        self.expected = expected
        self.observed = list(observed or [])
        self.identity_status = status


class UnverifiedPublish(ChannelError):
    def __init__(self, message: str, *, clicked: bool, evidence: list | None = None):
        super().__init__(message)
        self.clicked = clicked
        self.evidence = evidence or []


def _wait(cdp: CDP, expression: str, timeout: float, message: str, interval: float = 0.8):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        try:
            value = cdp.eval(expression)
            if value:
                return value
            last = value
        except ChannelError as error:
            last = str(error)
        time.sleep(interval)
    raise ChannelError(f'{message}{f"（{str(last)[:120]}）" if last else ""}')


def _body_text(cdp: CDP) -> str:
    return str(cdp.eval("document.body?.innerText || ''") or '')


def _normalize(text: str) -> str:
    return str(text or '').replace('\u200b', '').replace('\r', '').strip()
