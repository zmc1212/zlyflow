"""Douyin upload/post-form interaction: video, title, collection,
declaration and form read-back."""
from __future__ import annotations

import json
import time
from websockets.exceptions import ConnectionClosed
from .. import douyin_topics
from .common import AccountIdentityError, ChannelError, EDITOR_SELECTOR, LOGIN_HINTS, SECURITY_HINTS, TITLE_SELECTOR, UPLOAD_ERRORS, _body_text, _normalize, _wait
from .copywriting import _description_payload, _description_text


def _wait_upload_page(cdp: CDP, timeout: float = 40) -> str:
    """Wait for the upload entry; returns 'upload' or 'form' when Douyin restores a draft."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        text = _body_text(cdp)
        url = str(cdp.eval('location.href') or '')
        if any(hint in text for hint in LOGIN_HINTS) or '/login' in url:
            raise AccountIdentityError('管理器 Chrome 尚未登录抖音创作者中心，请扫码登录后重试')
        # A restored draft already shows the post form and may still keep the hidden file
        # input; report 'form' first so prepare never uploads a second video into it.
        if _post_form_present(cdp):
            return 'form'
        if cdp.eval("!!document.querySelector('input[type=file]')"):
            return 'upload'
        time.sleep(0.8)
    raise ChannelError('没有找到抖音上传入口，请确认管理器 Chrome 已登录且网络可用')


def _set_video(cdp: CDP, path: Path):
    if not path.is_file():
        raise ChannelError('成片不在本地，无法上传')
    cdp.call('DOM.enable')
    root = cdp.call('DOM.getDocument', depth=1, pierce=True)['root']['nodeId']
    node = cdp.call('DOM.querySelector', nodeId=root, selector='input[type=file]').get('nodeId')
    if not node:
        raise ChannelError('上传页没有可用的文件输入框')
    cdp.call('DOM.setFileInputFiles', nodeId=node, files=[str(path)])


def _wait_post_form(cdp: CDP, timeout: float = 300):
    _wait(cdp, f"""(() => {{
        const text = document.body?.innerText || '';
        if ({json.dumps(list(UPLOAD_ERRORS), ensure_ascii=False)}.some(hint => text.includes(hint))) return 'error';
        return !!(document.querySelector({json.dumps(TITLE_SELECTOR)}) && document.querySelector({json.dumps(EDITOR_SELECTOR)}));
    }})()""", timeout, '等待抖音上传完成时超时')
    text = _body_text(cdp)
    errors = [hint for hint in UPLOAD_ERRORS if hint in text]
    if errors:
        raise ChannelError(f'抖音上传失败：{errors[0]}')


def _wait_video_ready(cdp: CDP, timeout: float = 15):
    # Douyin only loads the preview on demand, so readyState may stay 0 after
    # "上传成功"; the post form appearing is the real upload-complete signal.
    deadline = time.time() + timeout
    info = None
    while time.time() < deadline:
        info = cdp.eval("""(() => {
            const video = document.querySelector('video');
            if (!video) return false;
            return {readyState: video.readyState, duration: Number.isFinite(video.duration) ? video.duration : 0};
        })()""")
        if info and info.get('readyState', 0) >= 2 and info.get('duration'):
            break
        time.sleep(0.8)
    return info or {}


def _fill_title(cdp: CDP, title: str):
    if not title:
        raise ChannelError('工作流没有发布标题')
    if len(title) > 30:
        raise ChannelError(f'发布标题超过抖音 30 字限制（当前 {len(title)} 字），请先修改工作流标题')
    expected = json.dumps(title, ensure_ascii=False)
    ok = cdp.eval(f"""(() => {{
        const input = document.querySelector({json.dumps(TITLE_SELECTOR)});
        if (!input) return false;
        const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
        setter.call(input, {expected});
        input.dispatchEvent(new Event('input', {{bubbles: true}}));
        input.dispatchEvent(new Event('change', {{bubbles: true}}));
        return input.value === {expected};
    }})()""")
    if not ok:
        raise ChannelError('填写作品标题失败')
    time.sleep(0.5)


def _collection_name(state: dict, root: Path) -> str:
    """Workflow collection wins; otherwise default to the project-library name."""
    publishing = state.get('publishing') or {}
    registered = str((publishing.get('collection') or {}).get('name') or '').strip()
    return registered or root.name.strip()


def _collection_select_js() -> str:
    """Locate the collection value select on both video and image editors."""
    return """(() => {
        const direct = document.querySelector('[class*=select-collection]');
        if (direct) return direct;
        const label = [...document.querySelectorAll('span, div')]
            .find(item => item.offsetWidth && item.children.length === 0
                && (item.textContent || '').trim() === '添加合集');
        const container = label?.closest('[class*=content-obt4oA]') || label?.parentElement?.parentElement;
        if (!container) return null;
        return [...container.querySelectorAll('.semi-select')]
            .find(item => item.offsetWidth && !String(item.className).includes('select-mix-type')) || null;
    })()"""


def _select_collection(cdp: CDP, name: str, *, required: bool = True):
    if not name:
        return ''
    select_js = _collection_select_js()
    current = str(cdp.eval(f"({select_js})?.innerText || ''") or '')
    # Collection names are matched case-insensitively: the project-library name is the
    # fallback and may differ from the Douyin collection only in letter casing.
    if _normalize(current).lower().startswith(name.lower()):
        return _normalize(current).splitlines()[0]
    opened = cdp.eval(f"""(() => {{
        const select = {select_js};
        if (!select) return false;
        select.click();
        return true;
    }})()""")
    if not opened:
        if not required:
            return ''
        raise ChannelError('没有找到合集选择框')
    _wait(cdp, "!!document.querySelector('[role=option]')", 8, '合集列表没有展开')
    picked = cdp.eval(f"""(() => {{
        const name = {json.dumps(name, ensure_ascii=False)};
        const wanted = name.toLowerCase();
        const options = [...document.querySelectorAll('[role=option]')];
        const line = item => item.innerText.trim().split('\\n')[0].trim();
        const exact = options.find(item => line(item).toLowerCase() === wanted);
        const prefixed = options.filter(item => line(item).toLowerCase().startsWith(wanted));
        const option = exact || (prefixed.length === 1 ? prefixed[0] : null);
        if (!option) return false;
        option.click();
        return true;
    }})()""")
    if not picked:
        cdp.eval("document.body.click()")
        if not required:
            return ''
        raise ChannelError(f'抖音账号下没有合集「{name}」，请先在创作者中心创建或修改工作流合集')
    time.sleep(0.8)
    current = str(cdp.eval(f"({select_js})?.innerText || ''") or '')
    if not _normalize(current).lower().startswith(name.lower()):
        raise ChannelError(f'选择合集「{name}」后未能读回相同值')
    cdp.eval("document.body.click()")
    time.sleep(0.4)
    return _normalize(current).splitlines()[0]


def _select_declaration(cdp: CDP, declaration: str):
    if not declaration:
        return ''
    current = str(cdp.eval("document.querySelector('.selectBox-buZRzi')?.innerText || ''") or '')
    if _normalize(current) == declaration:
        return declaration
    opened = cdp.eval("""(() => {
        const select = document.querySelector('.selectBox-buZRzi');
        if (!select) return false;
        select.click();
        return true;
    })()""")
    if not opened:
        raise ChannelError('没有找到自主声明选择框')
    _wait(cdp, "!![...document.querySelectorAll('.semi-modal-wrap')].find(m => m.offsetWidth && m.innerText.includes('声明'))",
          8, '自主声明弹层没有打开')
    picked = cdp.eval(f"""(() => {{
        const radio = [...document.querySelectorAll('.semi-radio')]
            .find(item => item.offsetWidth && item.innerText.trim() === {json.dumps(declaration, ensure_ascii=False)});
        if (!radio) return false;
        radio.click();
        return true;
    }})()""")
    if not picked:
        raise ChannelError(f'自主声明中没有「{declaration}」选项')
    time.sleep(0.4)
    confirmed = cdp.eval("""(() => {
        const modal = [...document.querySelectorAll('.semi-modal-wrap')]
            .find(item => item.offsetWidth && item.innerText.includes('声明'));
        if (!modal) return false;
        const button = [...modal.querySelectorAll('button')].find(item => item.textContent.trim() === '确定' && !item.disabled);
        if (!button) return false;
        button.click();
        return true;
    })()""")
    if not confirmed:
        raise ChannelError('自主声明弹层中没有可用的确定按钮')
    time.sleep(0.8)
    current = str(cdp.eval("document.querySelector('.selectBox-buZRzi')?.innerText || ''") or '')
    if _normalize(current) != declaration:
        raise ChannelError(f'选择自主声明「{declaration}」后未能读回相同值')
    return declaration


def _read_form(cdp: CDP) -> dict:
    value = cdp.eval("""(() => {
        const text = element => (element?.innerText || '').replace(/\\u200b/g, '').trim();
        const editor = document.querySelector('[data-slate-editor="true"]');
        const video = document.querySelector('video');
        return JSON.stringify({
            url: location.href,
            title: document.querySelector('input[placeholder*="作品标题"]')?.value || '',
            editor: text(editor),
            collection: text(document.querySelector('[class*=select-collection]')).split('\\n')[0] || '',
            declaration: text(document.querySelector('.selectBox-buZRzi')),
            cover: [...document.querySelectorAll('[class*=coverControl]')].map(item => ({
                label: text(item), image: !!item.querySelector('img')
            })),
            coverText: (document.body?.innerText || '').split('\\n').filter(line => /封面/.test(line)).slice(0, 12).join(' | '),
            readyState: video?.readyState ?? 0,
            duration: Number.isFinite(video?.duration) ? video.duration : 0
        });
    })()""")
    try:
        return json.loads(value or '{}')
    except ValueError as error:
        raise ChannelError('读取发布页表单失败') from error


def _ensure_form(cdp: CDP, expected: dict, *, require_covers: bool):
    form = _read_form(cdp)
    if _normalize(form.get('title')) != _normalize(expected['title']):
        raise ChannelError('发布页标题与工作流不一致，请重新准备')
    editor = _normalize(form.get('editor'))
    tags = expected.get('tags') or []
    checked_topics = expected.get('topicSelection')
    missing = [tag for tag in tags if tag
               and not (douyin_topics.has_topic(editor, tag) if checked_topics else f'#{tag}' in editor)]
    if missing:
        raise ChannelError(f'发布页缺少完整话题：{"、".join(missing)}，请重新准备')
    if checked_topics:
        if _description_text(editor) != _description_text(_description_payload(expected['description'], tags)):
            raise ChannelError('发布页简介或话题与准备结果不一致，请重新准备')
        if len(douyin_topics.HASHTAG.findall(editor)) > douyin_topics.MAX_TOPICS:
            raise ChannelError('发布页话题超过 5 个，请核对后再发布')
    elif _normalize(expected['description']) not in editor:
        raise ChannelError('发布页简介与工作流不一致，请重新准备')
    if expected.get('collection') and _normalize(form.get('collection')).lower() != _normalize(expected['collection']).lower():
        raise ChannelError('发布页合集与工作流不一致，请重新准备')
    if expected.get('declaration') and _normalize(form.get('declaration')) != _normalize(expected['declaration']):
        raise ChannelError('发布页自主声明与工作流不一致，请重新准备')
    if require_covers and (len(form.get('cover') or []) < 2 or not all(item.get('image') for item in form.get('cover') or [])):
        raise ChannelError('发布页横竖封面尚未设置完成，请重新准备')
    text = _body_text(cdp)
    security = [hint for hint in SECURITY_HINTS if hint in text]
    if security:
        raise ChannelError(f'发布页出现安全验证（{security[0]}），已停止自动发布，请在 Chrome 中手动完成')
    return form


def _post_form_present(cdp: CDP) -> bool:
    try:
        return bool(cdp.eval(f"!!(document.querySelector({json.dumps(TITLE_SELECTOR)}) "
                             f"&& document.querySelector({json.dumps(EDITOR_SELECTOR)}))"))
    except (ChannelError, ConnectionClosed, OSError):
        return False


def _wait_form(cdp: CDP, timeout: float = 15) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if _post_form_present(cdp):
            return True
        time.sleep(0.8)
    return False
