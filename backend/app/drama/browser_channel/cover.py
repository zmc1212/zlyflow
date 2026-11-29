"""Cover editor driving: AI recommendation, dual-ratio covers and
evidence screenshots."""
from __future__ import annotations

import json
import time
from pathlib import Path
from websockets.exceptions import ConnectionClosed
from ..library import stamp
from .common import AI_COVER_FINISH_TIMEOUT, AI_COVER_TIMEOUT, COVER_CONTROL_SELECTOR, COVER_STEPS, ChannelError, _wait


def _cover_editor_visible(cdp: CDP) -> bool:
    # The form also renders a recommendation strip with recommendDisplay; only the
    # editor modal has the AI生成封面 tab and the ratio preview.
    return bool(cdp.eval("""(() => {
        const shown = el => {
            const rect = el.getBoundingClientRect();
            return !!el.offsetWidth && rect.width > 0 && rect.height > 0 && rect.bottom > 0 && rect.top < innerHeight;
        };
        return [...document.querySelectorAll('.dy-creator-content-modal-wrap')]
            .some(item => shown(item) && /设置[竖横]封面/.test(item.innerText || '')
                && (item.innerText || '').includes('AI生成封面'));
    })()"""))


def _window_id(cdp: CDP):
    try:
        return cdp.call('Browser.getWindowForTarget').get('windowId')
    except ChannelError:
        return None


def _keep_page_awake(cdp: CDP, window_id, last: list):
    """Douyin stops producing the AI cover list while the page is hidden: Chrome freezes
    an occluded or minimized window, so bring the dedicated publish window back rather
    than waiting on a generator that cannot progress."""
    if time.time() - last[0] < 12:
        return
    try:
        if not cdp.eval('document.hidden'):
            return
    except ChannelError:
        return
    last[0] = time.time()
    try:
        if window_id:
            bounds = cdp.call('Browser.getWindowBounds', windowId=window_id).get('bounds') or {}
            if bounds.get('windowState') == 'minimized':
                cdp.call('Browser.setWindowBounds', windowId=window_id, bounds={'windowState': 'normal'})
        cdp.call('Page.bringToFront')
    except ChannelError:
        pass


def _active_cover_step(cdp: CDP) -> str:
    # The creator center reworked cover setting into one modal with a step bar; the
    # active step is the only reliable way to know which ratio is being edited now.
    return str(cdp.eval("""(() => {
        const shown = el => {
            const rect = el.getBoundingClientRect();
            return !!el.offsetWidth && rect.width > 0 && rect.height > 0 && rect.bottom > 0 && rect.top < innerHeight;
        };
        const modal = [...document.querySelectorAll('.dy-creator-content-modal-wrap')].filter(shown).slice(-1)[0];
        const step = [...(modal ? modal.querySelectorAll('[class*=step]') : [])]
            .find(item => /step-active/.test(String(item.className)) && item.offsetWidth);
        return step ? (step.innerText || '').replace(/\\s+/g, '').trim().slice(0, 12) : '';
    })()""") or '')


def _wait_cover_step(cdp: CDP, label: str, timeout: float = 25):
    deadline = time.time() + timeout
    while time.time() < deadline:
        step = _active_cover_step(cdp)
        # An empty step bar is the single-step editor, which cannot be verified by label.
        if _cover_editor_visible(cdp) and step in ('', label):
            return
        time.sleep(0.6)
    raise ChannelError(f'封面编辑器没有进入「{label}」这一步')


def _finish_cover_editor(cdp: CDP, advance_to: str = ''):
    clicked = cdp.eval("""(() => {
        const button = [...document.querySelectorAll('button')]
            .find(item => item.offsetWidth && !item.disabled && item.textContent.trim() === '完成');
        if (!button) return false;
        button.click();
        return true;
    })()""")
    if not clicked:
        raise ChannelError('封面编辑器没有找到可用的完成按钮')
    deadline = time.time() + 90
    while time.time() < deadline:
        # Finishing the portrait cover first shows a landscape cross-sell layer, then a
        # Semi confirm dialog; the editor itself can already be closed behind them.
        step = cdp.eval("""(() => {
            const shown = el => {
                const rect = el.getBoundingClientRect();
                return !!el.offsetWidth && rect.width > 0 && rect.bottom > 0 && rect.top < innerHeight;
            };
            const promo = [...document.querySelectorAll('.dy-creator-content-modal-wrap')]
                .find(item => shown(item) && (item.innerText || '').includes('设置横封面获更多流量'));
            if (promo) {
                const dismiss = [...promo.querySelectorAll('button')].find(item => item.textContent.trim() === '暂不设置');
                if (dismiss) { dismiss.click(); return 'promo'; }
            }
            const dialog = [...document.querySelectorAll('.semi-modal')]
                .find(item => shown(item) && (item.innerText || '').includes('是否确认应用此封面'));
            if (dialog) {
                const confirm = [...dialog.querySelectorAll('button')].find(item => item.textContent.trim() === '确定');
                if (confirm) { confirm.click(); return 'confirm'; }
            }
            return '';
        })()""")
        if step:
            time.sleep(0.7)
            continue
        if advance_to and _active_cover_step(cdp) == advance_to:
            return
        if not _cover_editor_visible(cdp):
            return
        time.sleep(0.8)
    raise ChannelError('封面编辑器没有关闭，请检查页面')


def _open_cover(cdp: CDP, label: str):
    """Open one cover editor by ratio text instead of list index.

    Douyin lists the landscape control first today (竖/横 order has flipped before),
    so matching 「横封面/竖封面」 keeps the step wait aligned with the entry clicked.
    """
    if _cover_editor_visible(cdp) and _active_cover_step(cdp) == label:
        return
    ratio = label.replace('设置', '')
    opened = cdp.eval(f"""(() => {{
        const control = [...document.querySelectorAll('[class*=coverControl]')]
            .find(item => (item.innerText || '').includes({json.dumps(ratio, ensure_ascii=False)}));
        const entry = (control || document).querySelector('div.cover-Jg3T4p') || control;
        if (!entry) return false;
        entry.click();
        return true;
    }})()""")
    if not opened:
        raise ChannelError(f'没有找到「{label}」设置入口')
    _wait_cover_step(cdp, label)


def _ai_cover_list_expression(pick: bool) -> str:
    """JS for the AI recommendation list inside the shown editor.

    Douyin renames these CSS-module classes on every deploy (the hashed `.aiCover-xxxx`
    this channel used to wait on is already gone), so the list is matched structurally
    and a card only counts as a recommendation once its image actually decoded.
    """
    if pick:
        tail = """
            if (!first) return false;
            first.click();
            return true;"""
        no_modal = 'false'
    else:
        tail = """
            return {total: cards.length, ready: ready.length, hidden: !!document.hidden,
                    generating: (modal.innerText || '').includes('生成中'),
                    hint: (modal.innerText || '').replace(/\\s+/g, ' ').trim().slice(0, 120)};"""
        no_modal = '{modal: false, total: 0, ready: 0, hidden: false, generating: false, hint: ""}'
    return """(() => {
        const shown = el => {
            const rect = el.getBoundingClientRect();
            return !!el.offsetWidth && rect.width > 0 && rect.height > 0 && rect.bottom > 0 && rect.top < innerHeight;
        };
        const modal = [...document.querySelectorAll('.dy-creator-content-modal-wrap')].filter(shown).slice(-1)[0];
        if (!modal) return __NO_MODAL__;
        const cards = [...modal.querySelectorAll('[class*=aiGenCoverListInnerList] > *'),
                       ...modal.querySelectorAll('[class*=aiCover]')];
        // Douyin paints the recommendation as a CSS background, not an <img>, so a card
        // only counts once the face itself carries a decoded picture.
        const face = card => card.matches('[class*=aiCover]') ? card
            : (card.querySelector('[class*=aiCover]') || card);
        const painted = el => {
            const image = el.tagName === 'IMG' ? el : el.querySelector('img');
            if (image) return image.complete && image.naturalWidth > 0;
            return /url\\(/.test(getComputedStyle(el).backgroundImage || '');
        };
        const ready = cards.filter(card => shown(card) && painted(face(card))
            && !/生成中|生成失败|排队|登录|开通/.test((card.innerText || '').trim()));
        const first = ready.length ? face(ready[0]) : null;__TAIL__
    })()""".replace('__NO_MODAL__', no_modal).replace('__TAIL__', tail)


def _cover_finish_ready(cdp: CDP) -> bool:
    """A visible, enabled 完成 button anywhere on the page (the editor's own gate)."""
    return bool(cdp.eval("""(() => {
        return [...document.querySelectorAll('button')].some(item => item.offsetWidth
            && item.textContent.trim() === '完成' && !item.disabled);
    })()"""))


def _select_first_ai_cover(cdp: CDP, window_id=None):
    # Portrait and landscape AI covers are generated separately; the form thumbnail
    # strip is not the editor list and selecting it applies the wrong recommendation.
    woke = [0.0]
    deadline = time.time() + AI_COVER_TIMEOUT
    state = {}
    # Douyin only starts the AI recommendation once the editor's 「AI生成封面」 button
    # is pressed; without this trigger the channel waits passively and can stall the
    # whole AI_COVER_TIMEOUT even though a click makes the generator start at once.
    # Press it once as soon as the list is still empty, then keep polling for readiness.
    triggered = False
    while time.time() < deadline:
        _keep_page_awake(cdp, window_id, woke)
        state = cdp.eval(_ai_cover_list_expression(False)) or {}
        if state.get('ready'):
            break
        if not triggered:
            triggered = bool(cdp.eval("""(() => {
                const shown = el => {
                    const rect = el.getBoundingClientRect();
                    return !!el.offsetWidth && rect.width > 0 && rect.height > 0 && rect.bottom > 0 && rect.top < innerHeight;
                };
                const modal = [...document.querySelectorAll('.dy-creator-content-modal-wrap')].filter(shown).slice(-1)[0];
                if (!modal) return false;
                const button = [...modal.querySelectorAll('button')]
                    .find(item => shown(item) && !item.disabled
                        && (item.textContent || '').trim() === 'AI生成封面');
                if (!button) return false;
                button.click();
                return true;
            })()"""))
        time.sleep(1.5)
    else:
        detail = (f'（封面项 {state.get("total", 0)} 张，就绪 {state.get("ready", 0)} 张，'
                  f'生成中={state.get("generating")}，页面可见={not state.get("hidden")}；'
                  f'{str(state.get("hint") or "")[:60]}）'
                  if state.get('modal') else '（封面编辑器已关闭）')
        if state.get('hidden'):
            # The only failure this channel cannot fix from CDP: Windows blocks the focus
            # steal, so a stale publish Chrome (started without the background-throttling
            # switches) keeps the generator frozen until that browser is restarted.
            detail += '（发布窗口被 Chrome 当作后台页，抖音会暂停生成；请关闭该 Chrome 窗口，让通道用最新参数重新打开后再次准备）'
        raise ChannelError(f'抖音 AI 智能推荐封面在 {AI_COVER_TIMEOUT} 秒内没有生成{detail}')
    # The editor's own gate: 完成 only unlocks once the recommendation is applied. Douyin
    # can still be painting or detecting the cover long after 30s, so wait longer and
    # re-apply the first recommendation once before dropping to the OpenAI cover fallback.
    pick = _ai_cover_list_expression(True)
    if not cdp.eval(pick):
        raise ChannelError('没有选中 AI 智能推荐的第一张封面')
    finish_gate = """(() => {
        const shown = el => {
            const rect = el.getBoundingClientRect();
            return !!el.offsetWidth && rect.width > 0 && rect.height > 0 && rect.bottom > 0 && rect.top < innerHeight;
        };
        const modal = [...document.querySelectorAll('.dy-creator-content-modal-wrap')].filter(shown).slice(-1)[0];
        const button = [...(modal ? modal.querySelectorAll('button') : [])]
            .find(item => (item.textContent || '').trim() === '完成');
        return !!button && !button.disabled;
    })()"""
    for attempt in range(2):
        try:
            _wait(cdp, finish_gate, AI_COVER_FINISH_TIMEOUT,
                  '选中 AI 智能推荐封面后，封面编辑器仍然无法完成')
            break
        except ChannelError:
            if not attempt and cdp.eval(pick):
                continue
            # The gate scopes to the last modal wrap; a re-rendered editor can carry its
            # enabled 完成 outside that node while the cover is already applied.  Let the
            # finish step try the real button; the caller re-reads the publish page.
            if _cover_finish_ready(cdp):
                return
            raise
    time.sleep(2.5)


def _cover_state(cdp: CDP) -> dict:
    value = cdp.eval(f"""(() => {{
        const controls = [...document.querySelectorAll({json.dumps(COVER_CONTROL_SELECTOR)})];
        const images = controls.map(item => item.querySelector('img')?.src || '');
        const text = document.body?.innerText || '';
        const lines = text.split('\\n').filter(line => /封面|AI智能推荐/.test(line)).slice(0, 16);
        return {{count: controls.length, images, visible: lines.join(' | ')}};
    }})()""")
    return value if isinstance(value, dict) else {}


def _covers_present(read_back: dict) -> bool:
    return bool(read_back) and read_back.get('count', 0) >= 2 and all(read_back.get('images') or [])


def _set_recommended_covers(cdp: CDP, episode_dir: Path, prep_id: str, version: str) -> dict:
    window_id = _window_id(cdp)
    warning = ''
    try:
        _open_cover(cdp, COVER_STEPS[0])
        _select_first_ai_cover(cdp, window_id)
        _finish_cover_editor(cdp, advance_to=COVER_STEPS[1])
        _open_cover(cdp, COVER_STEPS[1])
        _select_first_ai_cover(cdp, window_id)
        _finish_cover_editor(cdp)
    except ChannelError as error:
        # Douyin sometimes applies a recommendation and leaves the editor in an
        # unconfirmed state; the page can already show both covers.  Trust the publish
        # page itself instead of hard-failing (and falling into the image fallback).
        warning = str(error)[:300]
        try:
            _dismiss_cover_editor(cdp)
        except (ChannelError, ConnectionClosed, OSError):
            pass
    read_back = _cover_state(cdp)
    if not _covers_present(read_back):
        raise ChannelError(warning or '横竖封面没有同时出现在发布页')
    evidence = episode_dir / f'{episode_dir.name}_管理器发布封面_{prep_id}_{version}.png'
    cdp.eval(f"""(() => {{
        const control = document.querySelector({json.dumps(COVER_CONTROL_SELECTOR)});
        if (!control) return false;
        control.scrollIntoView({{block: 'center'}});
        return true;
    }})()""")
    time.sleep(0.6)
    sha = cdp.shot(evidence)
    result = {'method': 'douyin_ai_recommendation', 'recommendationIndex': 1,
              'status': 'selected_creator_ui' if not warning else 'selected_creator_ui_unconfirmed',
              'portraitRatio': '3:4', 'landscapeRatio': '4:3',
              'sameRecommendationForBoth': True,
              'portrait': {'ratio': '3:4', 'selected': True, 'readBack': True},
              'landscape': {'ratio': '4:3', 'selected': True, 'readBack': True},
              'visibleCheck': read_back.get('visible', ''), 'observedAt': stamp(),
              'evidence': [{'path': str(evidence), 'sha256': sha}]}
    if warning:
        result['warning'] = warning
    return result


def _dismiss_cover_editor(cdp: CDP):
    """Best-effort close of a stuck cover modal before routing to the upload fallback."""
    clicked = cdp.eval("""(() => {
        const shown = el => { const r = el.getBoundingClientRect(); return !!el.offsetWidth && r.width > 0 && r.height > 0; };
        const press = el => {
            if (!el) return false;
            // The X icon is an <svg>; SVGElement has no .click(), so bubble a real event.
            if (typeof el.click === 'function') { el.click(); return true; }
            el.dispatchEvent(new MouseEvent('click', {bubbles: true, cancelable: true, view: window}));
            return true;
        };
        const modal = [...document.querySelectorAll('.dy-creator-content-modal-wrap')].filter(shown).slice(-1)[0];
        if (!modal) return false;
        const cancel = [...modal.querySelectorAll('button')].find(item => ['取消', '关闭'].includes((item.textContent || '').trim()));
        if (cancel) return press(cancel);
        return press(modal.querySelector('[aria-label*=close], [class*=close]'));
    })()""")
    if not clicked:
        return
    time.sleep(0.8)
    # Edited covers ask 「你有未保存的封面编辑效果，是否关闭？」; leaving that dialog up
    # makes the fallback upload open behind it and stall on its own editor.
    cdp.eval("""(() => {
        const shown = el => { const r = el.getBoundingClientRect(); return !!el.offsetWidth && r.width > 0 && r.height > 0; };
        const dialog = [...document.querySelectorAll('.dy-creator-content-modal-wrap')]
            .find(item => shown(item) && (item.innerText || '').includes('未保存的封面编辑效果'));
        if (!dialog) return false;
        const confirm = [...dialog.querySelectorAll('button')]
            .find(item => shown(item) && (item.textContent || '').trim() === '确定');
        if (!confirm) return false;
        confirm.click();
        return true;
    })()""")
    time.sleep(0.6)


def _upload_one_cover(cdp: CDP, path: Path):
    if not path.is_file():
        raise ChannelError('回退封面文件不存在，无法上传')
    switched = cdp.eval("""(() => {
        const shown = el => { const r = el.getBoundingClientRect(); return !!el.offsetWidth && r.width > 0 && r.height > 0; };
        const modal = [...document.querySelectorAll('.dy-creator-content-modal-wrap')].filter(shown).slice(-1)[0];
        if (!modal) return 'no-modal';
        const leaf = [...modal.querySelectorAll('*')].filter(el => !el.children.length);
        const tab = leaf.find(el => /上传封面|本地上传|上传自定义封面|自选封面/.test((el.innerText || '').trim()));
        if (tab) { tab.click(); return 'clicked'; }
        return 'no-tab';
    })()""")
    if switched == 'no-modal':
        raise ChannelError('封面编辑器没有打开，无法上传回退封面')
    # The upload panel mounts its own image input only after the tab switch settles.
    deadline = time.time() + 20
    marked = False
    while time.time() < deadline:
        marked = cdp.eval("""(() => {
            const inputs = [...document.querySelectorAll('input[type=file]')];
            if (!inputs.length) return false;
            const image = inputs.filter(i => /image|png|jpe?g/i.test(i.accept || '') || !/video/i.test(i.accept || ''));
            const target = (image.length ? image : inputs).slice(-1)[0];
            target.setAttribute('data-zly-cover-input', '1');
            return true;
        })()""")
        if marked:
            break
        time.sleep(0.6)
    if not marked:
        if switched == 'no-tab':
            raise ChannelError('封面编辑器没有上传入口，请核对抖音页面是否改版')
        raise ChannelError('封面上传入口没有可用的文件选择框')
    cdp.call('DOM.enable')
    root = cdp.call('DOM.getDocument', depth=-1, pierce=True)['root']['nodeId']
    node = cdp.call('DOM.querySelector', nodeId=root, selector='input[data-zly-cover-input="1"]').get('nodeId')
    if not node:
        raise ChannelError('找不到封面上传的文件输入框')
    cdp.call('DOM.setFileInputFiles', nodeId=node, files=[str(path)])
    cdp.eval("document.querySelector('input[data-zly-cover-input=\"1\"]')?.removeAttribute('data-zly-cover-input')")
    # Douyin shows a crop box with its own confirm before the editor's 完成 unlocks.
    deadline = time.time() + 30
    while time.time() < deadline:
        confirmed = cdp.eval("""(() => {
            const shown = el => { const r = el.getBoundingClientRect(); return !!el.offsetWidth && r.width > 0 && r.height > 0; };
            const button = [...document.querySelectorAll('button')]
                .find(item => shown(item) && !item.disabled && ['确定', '确认', '保存'].includes((item.textContent || '').trim()));
            if (!button) return false;
            button.click();
            return true;
        })()""")
        if confirmed:
            break
        time.sleep(0.8)
    time.sleep(1.5)


def _set_uploaded_covers(cdp: CDP, episode_dir: Path, prep_id: str, version: str, covers: dict) -> dict:
    window_id = _window_id(cdp)
    _keep_page_awake(cdp, window_id, [0.0])
    for index, kind in enumerate(('portrait', 'landscape')):
        entry = covers.get(kind) or {}
        path = Path(entry.get('path', ''))
        _open_cover(cdp, COVER_STEPS[index])
        _upload_one_cover(cdp, path)
        _finish_cover_editor(cdp, advance_to=COVER_STEPS[1] if index == 0 else '')
    read_back = cdp.eval(f"""(() => {{
        const controls = [...document.querySelectorAll({json.dumps(COVER_CONTROL_SELECTOR)})];
        const images = controls.map(item => item.querySelector('img')?.src || '');
        const text = document.body?.innerText || '';
        const lines = text.split('\\n').filter(line => /封面/.test(line)).slice(0, 16);
        return {{count: controls.length, images, visible: lines.join(' | ')}};
    }})()""")
    if not read_back or read_back.get('count', 0) < 2 or not all(read_back.get('images') or []):
        raise ChannelError('回退上传的横竖封面没有同时出现在发布页')
    evidence = episode_dir / f'{episode_dir.name}_管理器回退封面_{prep_id}_{version}.png'
    sha = cdp.shot(evidence)
    return {'method': 'openai_generated_upload', 'status': 'uploaded_creator_ui',
            'portraitRatio': '3:4', 'landscapeRatio': '4:3',
            'portrait': {'ratio': '3:4', 'selected': True, 'readBack': True},
            'landscape': {'ratio': '4:3', 'selected': True, 'readBack': True},
            'source': {kind: {'path': (covers.get(kind) or {}).get('path', ''),
                              'sha256': (covers.get(kind) or {}).get('sha256', '')}
                       for kind in ('portrait', 'landscape')},
            'visibleCheck': read_back.get('visible', ''), 'observedAt': stamp(),
            'evidence': [{'path': str(evidence), 'sha256': sha}]}
