"""Draft recovery, publish click and publication verification read-back."""
from __future__ import annotations

import json
import time
from pathlib import Path
from websockets.exceptions import ConnectionClosed
from ..library import stamp
from .common import ChannelError, DRAFT_RESUME_TEXTS, DRAFT_SAVED_HINTS, DRAFT_SAVE_TEXTS, MANAGE_URL, SECURITY_HINTS, TITLE_SELECTOR, UnverifiedPublish, _body_text, _normalize, _wait
from .connection import _close_tab, _connect, _list_targets, _new_tab, _wait_creator_origin
from .copywriting import _description_payload, _description_text, _read_description
from .upload_driver import _post_form_present, _wait_form
from .cover import _dismiss_cover_editor


def _wait_text(cdp: CDP, text: str, timeout: float) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            if text in _body_text(cdp):
                return True
        except (ChannelError, ConnectionClosed, OSError):
            return False
        time.sleep(0.8)
    return False


def _same_profile(recorded, current) -> bool:
    if not recorded or not current:
        return False
    try:
        return Path(recorded).resolve() == Path(current).resolve()
    except OSError:
        return False


def _resume_candidate(previous: dict | None, final_sha: str) -> dict:
    """Metadata for continuing a blocked preparation instead of uploading again.

    Returns an empty dict when the previous turn already clicked publish, or when the
    final video changed after the draft was saved (a stale video must never be reused).
    """
    if not previous or previous.get('clickAttemptedAt') or previous.get('publishClickCount'):
        return {}
    if previous.get('state') not in {'preparing', 'failed', 'abandoned'}:
        return {}
    draft = previous.get('draft') or {}
    if draft.get('videoSha256') and final_sha and draft['videoSha256'] != final_sha:
        return {}
    return {**draft, 'targetId': draft.get('targetId') or previous.get('targetId') or '',
            'draftReady': draft.get('state') in {'saved', 'unverified'},
            'preparationId': previous.get('id') or '',
            'accountProfile': previous.get('accountProfile') or ''}


def _draft_button(cdp: CDP) -> dict | None:
    value = cdp.eval(f"""(() => {{
        const texts = {json.dumps(list(DRAFT_SAVE_TEXTS), ensure_ascii=False)};
        const visible = item => {{
            const rect = item.getBoundingClientRect();
            return !!item.offsetWidth && rect.width > 0 && rect.height > 0;
        }};
        // Douyin renders the footer action as a plain div today, so do not limit the
        // lookup to <button>; prefer the deepest matching node and click its center.
        const nodes = [...document.querySelectorAll('button, [role="button"], a, div, span')]
            .filter(item => visible(item) && texts.includes((item.textContent || '').trim()))
            .sort((a, b) => a.querySelectorAll('*').length - b.querySelectorAll('*').length);
        const button = nodes[0];
        if (!button) return null;
        button.scrollIntoView({{block: 'center'}});
        const rect = button.getBoundingClientRect();
        const control = button.closest('button, [role="button"], a') || button;
        return {{text: button.textContent.trim(),
                rect: {{x: rect.x, y: rect.y, width: rect.width, height: rect.height}},
                disabled: !!(control.disabled || control.getAttribute('aria-disabled') === 'true')}};
    }})()""")
    return value if isinstance(value, dict) else None


def _save_draft(cdp: CDP, timeout: float = 20) -> dict:
    """Click Douyin's 存草稿 so a blocked preparation is not lost with its tab."""
    page_text = _body_text(cdp)
    if any(hint in page_text for hint in SECURITY_HINTS):
        return {'state': 'skipped', 'reason': 'security'}
    try:
        _dismiss_cover_editor(cdp)
    except (ChannelError, ConnectionClosed, OSError):
        pass
    button = None
    deadline = time.time() + 10
    while time.time() < deadline:
        button = _draft_button(cdp)
        if button:
            break
        # The footer action can mount a moment after the cover editor closes.
        time.sleep(1)
    if not button:
        return {'state': 'unavailable', 'reason': 'button_missing'}
    if button.get('disabled'):
        return {'state': 'unavailable', 'reason': 'button_disabled'}
    rect = button['rect']
    x, y = rect['x'] + rect['width'] / 2, rect['y'] + rect['height'] / 2
    covered = cdp.eval(f"""(() => {{
        const element = document.elementFromPoint({x}, {y});
        return element ? (element.textContent || '').trim() : '';
    }})()""")
    if covered != button['text']:
        return {'state': 'unavailable', 'reason': 'button_covered'}
    cdp.call('Page.bringToFront')
    for kind in ('mouseMoved', 'mousePressed', 'mouseReleased'):
        cdp.call('Input.dispatchMouseEvent', type=kind, x=x, y=y, button='left', clickCount=1)
    clicked_at = stamp()
    deadline = time.time() + timeout
    while time.time() < deadline:
        text = _body_text(cdp)
        url = str(cdp.eval('location.href') or '')
        if any(hint in text for hint in DRAFT_SAVED_HINTS):
            return {'state': 'saved', 'savedAt': stamp(), 'clickedAt': clicked_at, 'url': url}
        if '/content/manage' in url or '/content/draft' in url:
            # Saving may jump straight to the draft box instead of showing a toast.
            return {'state': 'saved', 'savedAt': stamp(), 'clickedAt': clicked_at, 'url': url}
        if '/content/post/video' not in url and not _post_form_present(cdp):
            # 暂存离开 returns to the upload entry, where the saved draft now offers
            # 继续编辑; that navigation is the save confirmation.
            return {'state': 'saved', 'savedAt': stamp(), 'clickedAt': clicked_at, 'url': url}
        handled = cdp.eval("""(() => {
            const shown = el => !!el.offsetWidth;
            const modal = [...document.querySelectorAll('.semi-modal-wrap, .dy-creator-content-modal-wrap')]
                .find(item => shown(item) && /草稿|保存/.test(item.innerText || '') && !/删除/.test(item.innerText || ''));
            if (!modal) return false;
            const button = [...modal.querySelectorAll('button')]
                .find(item => ['确定', '确认', '保存'].includes((item.textContent || '').trim()) && !item.disabled);
            if (!button) return false;
            button.click();
            return true;
        })()""")
        time.sleep(0.9 if handled else 0.6)
    return {'state': 'unverified', 'clickedAt': clicked_at,
            'url': str(cdp.eval('location.href') or '')}


def _resumed_draft_matches(cdp: CDP, draft: dict) -> bool:
    """Prove a restored form still carries the copy this task saved before reusing it."""
    try:
        title = str(cdp.eval(f"document.querySelector({json.dumps(TITLE_SELECTOR)})?.value || ''") or '')
        if _normalize(title) != _normalize(draft.get('title')):
            return False
        expected = _description_payload(draft.get('description') or '', draft.get('tags') or [])
        # Douyin marks topic chips with a leading '*' in the restored draft's innerText;
        # that marker is not part of the copy this task wrote.
        actual = _description_text(_read_description(cdp)).replace('*#', '#')
        return actual == _description_text(expected)
    except (ChannelError, ConnectionClosed, OSError):
        return False


def _accept_draft_prompt(cdp: CDP) -> bool:
    try:
        return bool(cdp.eval(f"""(() => {{
            const texts = {json.dumps(list(DRAFT_RESUME_TEXTS), ensure_ascii=False)};
            const leaf = [...document.querySelectorAll('button, [role="button"], a, span, div')]
                .find(item => item.offsetWidth && texts.includes(item.textContent.trim()));
            if (!leaf) return false;
            const control = leaf.closest('button, [role="button"], a') || leaf;
            control.click();
            return true;
        }})()"""))
    except (ChannelError, ConnectionClosed, OSError):
        return False


def _open_draft_box(port: int, draft: dict) -> tuple[dict, CDP] | None:
    """Best-effort reopen of this task's saved Douyin draft from the creator draft box.

    Douyin renames its CSS modules on every deploy, so the draft is located by visible
    text (草稿箱 → 本版标题 → 编辑).  Only a form that still carries the saved copy is
    accepted; anything else returns ``None`` so the caller uploads a fresh page.
    """
    title = str(draft.get('title') or '').strip()
    if not title:
        return None
    hint = title[:12]
    known = {item.get('id') for item in _list_targets(port)}
    target = None
    cdp = None
    try:
        target = _new_tab(port, MANAGE_URL)
        cdp = _connect(port, target['id'])
        cdp.call('Page.enable')
        _wait_creator_origin(cdp)
        if not _wait_text(cdp, '草稿箱', 25):
            raise ChannelError('作品管理页没有找到草稿箱')
        if not cdp.eval("""(() => {
            const leaf = [...document.querySelectorAll('div, span, a, button')]
                .filter(item => item.offsetWidth && item.textContent.trim() === '草稿箱')
                .sort((a, b) => a.textContent.length - b.textContent.length)[0];
            if (!leaf) return false;
            const control = leaf.closest('button, [role="tab"], [role="button"], a') || leaf;
            control.click();
            return true;
        })()"""):
            raise ChannelError('草稿箱入口不可点击')
        if not _wait_text(cdp, hint, 25):
            raise ChannelError('草稿箱没有找到本版草稿')
        if not cdp.eval(f"""(() => {{
            const hint = {json.dumps(hint, ensure_ascii=False)};
            const leaf = [...document.querySelectorAll('div, span, p, a')]
                .find(item => item.children.length === 0 && (item.textContent || '').includes(hint));
            if (!leaf) return false;
            let card = leaf;
            for (let index = 0; index < 8 && card.parentElement; index += 1) {{
                if ((card.innerText || '').includes('编辑')) break;
                card = card.parentElement;
            }}
            const edit = [...card.querySelectorAll('button, [role="button"], a, span, div')]
                .find(item => (item.textContent || '').trim() === '编辑');
            (edit || leaf).click();
            return true;
        }})()"""):
            raise ChannelError('草稿卡没有编辑入口')
        deadline = time.time() + 25
        while time.time() < deadline and not _post_form_present(cdp):
            switched = False
            for item in _list_targets(port):
                if item.get('id') in known or item.get('id') == target['id']:
                    continue
                try:
                    extra = _connect(port, item['id'])
                except (ChannelError, ConnectionClosed, OSError):
                    continue
                try:
                    extra.call('Page.enable')
                    if _wait_form(extra, 5):
                        cdp.close()
                        _close_tab(port, target['id'])
                        cdp, target, switched = extra, item, True
                        break
                finally:
                    if not switched:
                        extra.close()
            if switched:
                break
            time.sleep(0.8)
        if not _post_form_present(cdp) or not _resumed_draft_matches(cdp, draft):
            raise ChannelError('草稿内容与本次准备不一致')
        return target, cdp
    except (ChannelError, OSError, ValueError):
        if cdp is not None:
            cdp.close()
        if target is not None:
            _close_tab(port, target['id'])
        return None


def _publish_button(cdp: CDP) -> dict | None:
    value = cdp.eval("""(() => {
        const button = [...document.querySelectorAll('button')]
            .find(item => item.offsetWidth && item.textContent.trim() === '发布' && item.className.includes('primary'));
        if (!button) return null;
        button.scrollIntoView({block: 'center'});
        const rect = button.getBoundingClientRect();
        return {rect: {x: rect.x, y: rect.y, width: rect.width, height: rect.height},
                disabled: !!(button.disabled || button.getAttribute('aria-disabled') === 'true')};
    })()""")
    return value if isinstance(value, dict) else None


def _click_publish(cdp: CDP):
    button = _publish_button(cdp)
    if not button:
        raise ChannelError('发布页没有找到发布按钮')
    if button.get('disabled'):
        raise ChannelError('发布按钮当前不可用，请检查页面提示')
    rect = button['rect']
    x, y = rect['x'] + rect['width'] / 2, rect['y'] + rect['height'] / 2
    target = cdp.eval(f"""(() => {{
        const element = document.elementFromPoint({x}, {y});
        return element ? (element.closest('button')?.textContent || element.textContent || '').trim() : '';
    }})()""")
    if target != '发布':
        raise ChannelError('发布按钮被其他弹层遮挡，请先在 Chrome 中处理')
    cdp.call('Page.bringToFront')
    for kind in ('mouseMoved', 'mousePressed', 'mouseReleased'):
        cdp.call('Input.dispatchMouseEvent', type=kind, x=x, y=y, button='left', clickCount=1)
    time.sleep(1.5)


def _wait_submission(cdp: CDP, timeout: float = 45):
    deadline = time.time() + timeout
    while time.time() < deadline:
        text = _body_text(cdp)
        if any(hint in text for hint in SECURITY_HINTS):
            return 'security'
        handled = cdp.eval("""(() => {
            const modal = [...document.querySelectorAll('.semi-modal-wrap, .dy-creator-content-modal-confirm')]
                .find(item => item.offsetWidth && /发布/.test(item.innerText) && !/删除|权限/.test(item.innerText));
            if (!modal) return false;
            const button = [...modal.querySelectorAll('button')]
                .find(item => ['确定', '确认发布'].includes(item.textContent.trim()) && !item.disabled);
            if (!button) return false;
            button.click();
            return true;
        })()""")
        if handled:
            time.sleep(1.5)
            continue
        if any(hint in text for hint in ('发布成功', '作品发布成功', '提交成功', '审核中')):
            return 'submitted'
        url = str(cdp.eval('location.href') or '')
        if '/content/manage' in url or '/content/post/video' not in url:
            return 'submitted'
        time.sleep(1)
    return ''


def _manage_row(cdp: CDP, title: str) -> dict:
    # Douyin renders the title and description in one leaf, so compare by prefix
    # instead of requiring the leaf text to equal the title.
    return cdp.eval(f"""(() => {{
        const title = {json.dumps(title, ensure_ascii=False)};
        const leaves = [...document.querySelectorAll('div, span, p, a')]
            .filter(item => item.children.length === 0);
        const exact = leaves.filter(item => item.textContent.trim() === title);
        const prefix = leaves.filter(item => item.textContent.trim().startsWith(title));
        const fallback = leaves.filter(item => item.textContent.includes(title));
        const leaf = exact[0] || prefix[0] || fallback[0];
        if (!leaf) return {{found: false}};
        let row = leaf;
        for (let index = 0; index < 9 && row.parentElement; index += 1) {{
            const content = row.innerText || '';
            if (/已发布|审核中|未通过|仅自己可见/.test(content) && content.length > title.length) break;
            row = row.parentElement;
        }}
        row.scrollIntoView({{block: 'center'}});
        return {{found: true, text: (row.innerText || leaf.innerText || '').slice(0, 3000)}};
    }})()""") or {'found': False}


def _verify_publication(port: int, episode: str, title: str, collection: str, evidence_dir: Path,
                        prep_id: str, version: str, evidence: list) -> tuple[str, dict]:
    target = _new_tab(port, MANAGE_URL)
    cdp = _connect(port, target['id'])
    try:
        _wait(cdp, "/作品\\s*\\(\\d+\\)/.test(document.body?.innerText || '') || /加载中/.test(document.body?.innerText || '')",
              30, '作品管理页没有加载')
        deadline = time.time() + 120
        row = {'found': False}
        while time.time() < deadline:
            row = _manage_row(cdp, title)
            if row.get('found'):
                break
            time.sleep(3)
        if not row.get('found'):
            shot = evidence_dir / f'{episode}_管理器发布未核验_{prep_id}_{version}.png'
            sha = cdp.shot(shot)
            raise UnverifiedPublish('发布点击后 120 秒内没有在作品管理中找到本集标题，请人工核对；不要重复点击发布。',
                                    clicked=True, evidence=evidence + [{'path': str(shot), 'sha256': sha}])
        text = row.get('text', '')
        if '未通过' in text or '审核不通过' in text:
            status = 'rejected'
        elif '审核中' in text:
            status = 'reviewing'
        elif any(hint in text for hint in ('已发布', '仅自己可见', '公开')):
            status = 'published'
        else:
            shot = evidence_dir / f'{episode}_管理器发布状态待核_{prep_id}_{version}.png'
            sha = cdp.shot(shot)
            raise UnverifiedPublish(f'作品管理中找到标题，但没有可识别的发布状态：{text[:160]}',
                                    clicked=True, evidence=evidence + [{'path': str(shot), 'sha256': sha}])
        shot = evidence_dir / f'{episode}_管理器发布已核验_{prep_id}_{version}.png'
        sha = cdp.shot(shot)
        label = {'published': '已发布', 'reviewing': '审核中', 'rejected': '未通过'}[status]
        verification = {
            'platform': 'douyin', 'source': 'creator_ui', 'url': MANAGE_URL, 'observedAt': stamp(),
            'collectionName': collection, 'visibleStatus': f'作品管理：{label}；标题命中「{title}」',
            'securityVerification': {'observed': False, 'publishClickCount': 1},
            'evidence': evidence + [{'path': str(shot), 'sha256': sha}], 'recordedAt': stamp(),
        }
        return status, verification
    finally:
        cdp.close()
        _close_tab(port, target['id'])
