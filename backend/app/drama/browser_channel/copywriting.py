"""Description copy and topic search against the Douyin creator editor."""
from __future__ import annotations

import json
import time
from ..library import stamp
from .. import douyin_topics
from .common import ChannelError, EDITOR_SELECTOR, TOPIC_LOOKUP_SECONDS, TOPIC_ROW_SELECTOR, _normalize


def _description_payload(description: str, tags: list[str]) -> str:
    payload = _normalize(description)
    if tags:
        payload += '\n' + ' '.join(f'#{tag}' for tag in tags if tag) + ' '
    return payload


def _focus_description(cdp: CDP, *, select_all: bool = False):
    focused = cdp.eval(f"""(() => {{
        const editor = document.querySelector({json.dumps(EDITOR_SELECTOR)});
        if (!editor) return false;
        editor.focus();
        const range = document.createRange();
        const strings = [...editor.querySelectorAll('[data-string="true"]')];
        const start = strings[0]?.firstChild;
        const end = strings.at(-1)?.lastChild;
        const selectAll = {json.dumps(select_all)};
        if (start?.nodeType === Node.TEXT_NODE && end?.nodeType === Node.TEXT_NODE) {{
            range.setStart(selectAll ? start : end, selectAll ? 0 : end.length);
            range.setEnd(end, end.length);
        }} else {{
            range.selectNodeContents(editor);
            if (!selectAll) range.collapse(false);
        }}
        const selection = document.getSelection();
        selection.removeAllRanges();
        selection.addRange(range);
        return editor.contains(document.activeElement) && editor.contains(selection.anchorNode)
            && editor.contains(selection.focusNode);
    }})()""")
    if not focused:
        raise ChannelError('无法定位作品简介编辑框')


def _read_description(cdp: CDP) -> str:
    text = cdp.eval(f"document.querySelector({json.dumps(EDITOR_SELECTOR)})?.innerText ?? null")
    if text is None:
        raise ChannelError('未能读回作品简介编辑框，请重新准备')
    return _normalize(text)


def _description_text(text: str) -> str:
    return ' '.join(_normalize(text).split())


def _wait_description(cdp: CDP, expected: str, timeout: float = 1.2) -> str | None:
    target = _description_text(expected)
    deadline = time.monotonic() + timeout
    while True:
        actual = _read_description(cdp)
        if _description_text(actual) == target:
            return actual
        if time.monotonic() >= deadline:
            return None
        time.sleep(0.08)


def _clear_description(cdp: CDP):
    for _ in range(2):
        _focus_description(cdp, select_all=True)
        if not _read_description(cdp):
            return
        # Send the edit separately so the editor can consume the new selection.
        for event in ('rawKeyDown', 'keyUp'):
            cdp.call('Input.dispatchKeyEvent', type=event, key='Backspace', code='Backspace',
                     windowsVirtualKeyCode=8)
        if _wait_description(cdp, '', timeout=0.5) is not None:
            return
    raise ChannelError('作品简介编辑框仍有残留文字，已停止填写，请重新准备')


def _fill_description(cdp: CDP, description: str, tags: list[str]):
    payload = _description_payload(description, tags)
    if len(payload) > 1000:
        raise ChannelError(f'作品简介超过抖音 1000 字限制（当前 {len(payload)} 字）')
    for _ in range(2):
        _clear_description(cdp)
        if payload:
            cdp.call('Input.insertText', text=payload)
        actual = _wait_description(cdp, payload)
        if actual is not None:
            return actual
    raise ChannelError('作品简介或话题填写不完整，请重新准备')


def _topic_rows(cdp: CDP, select_name: str = ''):
    return cdp.eval(f"""(() => {{
        const visible = [...document.querySelectorAll({json.dumps(TOPIC_ROW_SELECTOR)})]
            .filter(row => row.getClientRects().length && getComputedStyle(row).visibility === 'visible');
        const rows = visible.map(row => ({{row,
            name: row.querySelector('[class*="tag-hash-view-name-"]')?.innerText.trim(),
            count: row.querySelector('[class*="tag-hash-view-count-"]')?.innerText.trim()
        }})).filter(item => item.name && item.count);
        const pick = {json.dumps(select_name, ensure_ascii=False)};
        if (!pick) return rows.map(({{name, count}}) => ({{name, count}}));
        const row = rows.find(item => item.name === pick)?.row;
        if (!row) return null;
        row.scrollIntoView({{block: 'nearest'}});
        const bounds = row.getBoundingClientRect();
        const x = bounds.left + bounds.width / 2, y = bounds.top + bounds.height / 2;
        return row.contains(document.elementFromPoint(x, y)) ? {{x, y}} : null;
    }})()""")


def _lookup_topic(cdp: CDP, query: str, *, append: bool = False) -> dict | None:
    previous = _read_description(cdp) if append else ''
    if append:
        _focus_description(cdp)
    else:
        _clear_description(cdp)
    cdp.call('Input.insertText', text=' #' if append else '#')
    # Space ends a mention search. A compact spelling can still match the official label.
    compact = query.replace(' ', '')
    cdp.call('Input.insertText', text=compact)
    expected = douyin_topics.topic_key(query)
    editor_text = _description_text(previous + ' #' + compact)
    deadline = time.monotonic() + TOPIC_LOOKUP_SECONDS
    while time.monotonic() < deadline:
        if _description_text(_read_description(cdp)) == editor_text:
            for row in _topic_rows(cdp) or []:
                name, count = row['name'], row['count']
                if douyin_topics.topic_key(name) == expected and douyin_topics.count_value(count) > 0:
                    return {'name': name, 'count': count, 'query': query}
        time.sleep(0.15)
    return None


def _apply_native_topics(cdp: CDP, description: str, matched: list[dict]) -> str | None:
    actual = _fill_description(cdp, description, [])
    applied = []
    for item in matched:
        query_text = _description_text(actual + ' #' + item['query'].replace(' ', ''))
        topic = _lookup_topic(cdp, item['query'], append=True)
        position = _topic_rows(cdp, topic['name']) if topic else None
        if not position or _description_text(_read_description(cdp)) != query_text:
            return None
        for event in ('mousePressed', 'mouseReleased'):
            cdp.call('Input.dispatchMouseEvent', type=event, button='left', clickCount=1, **position)
        applied.append(item['name'])
        expected = _description_text(_description_payload(description, applied))
        deadline = time.monotonic() + 0.9
        while time.monotonic() < deadline:
            actual = _read_description(cdp)
            if _description_text(actual) == expected and not _topic_rows(cdp):
                break
            time.sleep(0.1)
        else:
            return None
    return actual


def _prepare_topics(cdp: CDP, root: Path, state: dict, description: str, tags: list[str]):
    body, existing = douyin_topics.publication_text(description, tags)
    queries = douyin_topics.candidates(root, state, body, existing)
    checked = []
    matches = {}
    for query in queries:
        checked.append(query)
        try:
            match = _lookup_topic(cdp, query)
        except (ChannelError, TimeoutError):
            break  # The final fill still has to pass its original editor checks.
        if match:
            matches[douyin_topics.topic_key(match['name'])] = match
    ranked = sorted(matches.values(), key=lambda topic: douyin_topics.count_value(topic['count']), reverse=True)
    selected = []
    for item in ranked:
        names = [topic['name'] for topic in selected] + [item['name']]
        if len(_description_payload(body, names)) <= 1000:
            selected.append(item)
        if len(selected) == douyin_topics.MAX_TOPICS:
            break
    final_tags = [topic['name'] for topic in selected] or existing[:douyin_topics.MAX_TOPICS]
    observation = {'source': 'creator_ui', 'checkedAt': stamp(), 'queries': checked,
                   'selected': selected, 'input': 'existing'}
    if selected:
        try:
            actual = _apply_native_topics(cdp, body, selected)
        except (ChannelError, TimeoutError):
            actual = None
        if actual is not None:
            return body, final_tags, actual, {**observation, 'input': 'native'}
        observation['input'] = 'text'
    return body, final_tags, _fill_description(cdp, body, final_tags), observation
