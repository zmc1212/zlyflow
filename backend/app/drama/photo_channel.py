"""管理器自有 Chrome 的抖音图文发布通道。

复用 ``browser_channel`` 的专用 Chrome、CDP 连接和登录态，只把上传对象从一条
成片换成有序图片列表。流程与视频通道一致：准备阶段上传、填写并停在发布按钮
前；确认阶段只点击一次，随后在作品管理读取真实状态。任何点击后异常都保留
现场并要求人工核对，不自动重试。
"""
from __future__ import annotations

import hashlib
import json
import time
import uuid
from pathlib import Path

from . import browser_channel
from .library import atomic_json, read_json, safe_path, stamp

UPLOAD_URL = browser_channel.UPLOAD_URL
MANAGE_URL = browser_channel.MANAGE_URL
TITLE_SELECTOR = ('input[placeholder*="作品标题"], textarea[placeholder*="作品标题"], '
                  'input[placeholder*="添加作品标题"], textarea[placeholder*="添加作品标题"]')
DESCRIPTION_SELECTOR = '[data-slate-editor="true"], textarea[placeholder*="作品描述"], textarea[placeholder*="添加作品描述"]'
IMAGE_INPUT_HINT = ('上传图文', '图片格式', '最多支持上传35张图片', '添加图片')
PHOTO_TAB_HINTS = ('发布图文', '发布视频')
UPLOAD_ERRORS = ('上传失败', '图片上传失败', '网络异常，请重试', '图片格式不支持')
SECURITY_HINTS = browser_channel.SECURITY_HINTS
PREPARATION_PREFIX = '图文发布准备'


def _prep_pattern(episode: str) -> str:
    return f'{episode}_{PREPARATION_PREFIX}_*.json'


def latest_preparation(root: Path, episode: str) -> dict:
    directory = safe_path(root, f'02_分集制作/{episode}/07_质检/抖音发布')
    if not directory.is_dir():
        return {}
    paths = sorted(directory.glob(_prep_pattern(episode)), key=lambda path: path.stat().st_mtime, reverse=True)
    return read_json(paths[0], {}) if paths else {}


def has_click(preparation: dict) -> bool:
    return bool(preparation.get('clickAttemptedAt') or preparation.get('publishClickCount'))


def _image_inputs(cdp) -> list[dict]:
    return cdp.eval("""(() => [...document.querySelectorAll('input[type=file]')].map((item, index) => ({
        index, accept: item.accept || '', multiple: !!item.multiple,
        disabled: !!item.disabled, hidden: item.offsetParent === null && getComputedStyle(item).display === 'none'
    })))()""") or []


def _photo_editor_ready(cdp) -> bool:
    """Return True only for the image editor, never the video upload card."""
    text = browser_channel._body_text(cdp)
    if any(hint in text for hint in IMAGE_INPUT_HINT):
        return True
    return bool(cdp.eval("!!document.querySelector('input[type=file][accept*=\"image\"]')"))


def _switch_to_photo_tab(cdp):
    """Click the 发布图文 tab and wait for the image upload area.

    The upload route defaults to 发布视频.  Its card also contains the generic
    text ``点击上传``, so that text cannot be used as the switch-complete signal.
    """
    if _photo_editor_ready(cdp):
        return True
    clicked = cdp.eval("""(() => {
        const candidates = [...document.querySelectorAll('a, button, div, span')]
            .filter(item => item.offsetWidth && (item.innerText || '').trim() === '发布图文');
        const leaf = candidates.find(item => item.children.length === 0) || candidates[0];
        if (!leaf) return false;
        (leaf.closest('a, button, [role=tab]') || leaf).click();
        return true;
    })()""")
    if not clicked:
        return False
    deadline = time.time() + 25
    while time.time() < deadline:
        if _photo_editor_ready(cdp):
            return True
        time.sleep(0.6)
    return False


def _wait_photo_upload_page(cdp, timeout: float = 45):
    deadline = time.time() + timeout
    while time.time() < deadline:
        text = browser_channel._body_text(cdp)
        url = str(cdp.eval('location.href') or '')
        if any(hint in text for hint in browser_channel.LOGIN_HINTS) or '/login' in url:
            raise browser_channel.ChannelError('管理器 Chrome 尚未登录抖音创作者中心。请在弹出的 Chrome 窗口中扫码登录后重试。')
        if any(hint in text for hint in IMAGE_INPUT_HINT):
            return
        # The upload route opens on the video tab for most accounts.  Wait for
        # its tab bar, then ``_switch_to_photo_tab`` performs the actual switch.
        if all(hint in text for hint in PHOTO_TAB_HINTS):
            return
        if cdp.eval("!!document.querySelector('input[type=file][accept*=\"image\"]')"):
            return
        time.sleep(0.7)
    raise browser_channel.ChannelError('没有找到抖音图文上传入口；请确认创作者中心已开放“发布图文”且页面未改版')


def _pick_image_input(cdp) -> int:
    inputs = _image_inputs(cdp)
    if not inputs:
        return -1
    image_inputs = [item for item in inputs if 'image' in str(item.get('accept') or '').lower()]
    return image_inputs[0]['index'] if image_inputs else inputs[-1]['index']


def _set_images(cdp, paths: list[Path]):
    if not paths:
        raise browser_channel.ChannelError('图文作品没有可上传的图片')
    missing = [str(path) for path in paths if not path.is_file()]
    if missing:
        raise browser_channel.ChannelError(f'图片不在本地，无法上传：{missing[0]}')
    if not _switch_to_photo_tab(cdp):
        raise browser_channel.ChannelError(
            '没有找到抖音图文上传入口；请确认创作者中心已开放“发布图文”且页面未改版')
    index = _pick_image_input(cdp)
    if index < 0:
        # Some accounts reveal the file input only after clicking the upload card.
        cdp.eval("""(() => {
            const button = [...document.querySelectorAll('button, div, span')]
                .filter(item => item.offsetWidth && /上传图文|点击上传|添加图片/.test((item.innerText || '').trim()))
                .find(item => item.children.length === 0);
            if (!button) return false;
            (button.closest('button') || button).click();
            return true;
        })()""")
        time.sleep(1)
        index = _pick_image_input(cdp)
    if index < 0:
        raise browser_channel.ChannelError('图文上传页没有可用的文件输入框；请确认已切换到“发布图文”')
    cdp.call('DOM.enable')
    root = cdp.call('DOM.getDocument', depth=1, pierce=True)['root']['nodeId']
    nodes = cdp.call('DOM.querySelectorAll', nodeId=root, selector='input[type=file]').get('nodeIds') or []
    if index >= len(nodes):
        raise browser_channel.ChannelError('图文上传页的文件输入框已变化，请刷新后重试')
    cdp.call('DOM.setFileInputFiles', nodeId=nodes[index], files=[str(path) for path in paths])


def _wait_images_ready(cdp, expected: int, timeout: float = 300) -> dict:
    """Wait until Douyin has accepted the batch and rendered the post form.

    A 35-image batch can take a while. The observable completion signal is the
    title/description form appearing with no upload-in-progress text; thumbnail
    count is reported for the receipt but is not used as a hard gate because the
    editor virtualizes large batches.
    """
    deadline = time.time() + timeout
    observation = {}
    while time.time() < deadline:
        observation = cdp.eval(f"""(() => {{
            const text = document.body?.innerText || '';
            const title = document.querySelector({json.dumps(TITLE_SELECTOR)});
            const description = document.querySelector({json.dumps(DESCRIPTION_SELECTOR)});
            const images = [...document.querySelectorAll('img')].filter(item => {{
                const src = item.src || '';
                return src.startsWith('blob:') || /douyinpic|byteimg|snssdk/.test(src);
            }}).length;
            const busy = /上传中|正在上传|图片处理中|正在处理/.test(text);
            const added = (text.match(/已添加\\s*(\\d+)\\s*张/) || [])[1];
            return {{title: !!title, description: !!description, images,
                     added: added ? Number(added) : 0, busy,
                     error: {json.dumps(list(UPLOAD_ERRORS), ensure_ascii=False)}.find(hint => text.includes(hint)) || ''}};
        }})()""") or {}
        if observation.get('error'):
            raise browser_channel.ChannelError(f'抖音图片上传失败：{observation["error"]}')
        if observation.get('title') and not observation.get('busy'):
            if observation.get('images', 0) >= min(expected, 1) or observation.get('added', 0) >= 1:
                return observation
        time.sleep(1)
    raise browser_channel.ChannelError(
        f'等待抖音图文上传完成超时（已选 {expected} 张，页面显示 {observation.get("added") or observation.get("images", 0)} 张）')


def _fill_title(cdp, title: str):
    if not title:
        raise browser_channel.ChannelError('图文作品没有作品标题')
    if len(title) > 20:
        raise browser_channel.ChannelError(f'图文作品标题超过抖音 20 字限制（当前 {len(title)} 字）')
    expected = json.dumps(title, ensure_ascii=False)
    ok = cdp.eval(f"""(() => {{
        const input = document.querySelector({json.dumps(TITLE_SELECTOR)});
        if (!input) return false;
        const proto = input.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
        const setter = Object.getOwnPropertyDescriptor(proto, 'value').set;
        setter.call(input, {expected});
        input.dispatchEvent(new Event('input', {{bubbles: true}}));
        input.dispatchEvent(new Event('change', {{bubbles: true}}));
        input.dispatchEvent(new Event('blur', {{bubbles: true}}));
        return input.value === {expected};
    }})()""")
    if not ok:
        raise browser_channel.ChannelError('填写图文作品标题失败')
    time.sleep(0.4)


def _fill_description(cdp, description: str, tags: list[str]):
    payload = browser_channel._normalize(description)
    if tags:
        payload += '\n' + ' '.join(f'#{tag}' for tag in tags if tag) + ' '
    if len(payload) > 1000:
        raise browser_channel.ChannelError(f'图文作品描述超过抖音 1000 字限制（当前 {len(payload)} 字）')
    if cdp.eval(f"!!document.querySelector('[data-slate-editor=\"true\"]')"):
        return browser_channel._fill_description(cdp, description, tags)
    expected = json.dumps(payload, ensure_ascii=False)
    ok = cdp.eval(f"""(() => {{
        const input = document.querySelector({json.dumps(DESCRIPTION_SELECTOR)});
        if (!input) return false;
        if (input.tagName === 'TEXTAREA') {{
            const setter = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set;
            setter.call(input, {expected});
        }} else {{
            input.focus();
            document.execCommand('selectAll', false, null);
            document.execCommand('insertText', false, {expected});
        }}
        input.dispatchEvent(new Event('input', {{bubbles: true}}));
        input.dispatchEvent(new Event('change', {{bubbles: true}}));
        return true;
    }})()""")
    if not ok:
        raise browser_channel.ChannelError('无法填写图文作品描述')
    time.sleep(0.5)
    actual = browser_channel._normalize(cdp.eval(
        f"document.querySelector({json.dumps(DESCRIPTION_SELECTOR)})?.value || "
        f"document.querySelector({json.dumps(DESCRIPTION_SELECTOR)})?.innerText || ''"))
    if browser_channel._normalize(description) not in actual:
        raise browser_channel.ChannelError('图文作品描述写入后读回不一致，请检查抖音页面')
    return actual


def _read_form(cdp) -> dict:
    value = cdp.eval(f"""(() => {{
        const title = document.querySelector({json.dumps(TITLE_SELECTOR)});
        const description = document.querySelector({json.dumps(DESCRIPTION_SELECTOR)});
        const text = document.body?.innerText || '';
        const images = [...document.querySelectorAll('img')].filter(item => {{
            const src = item.src || '';
            return src.startsWith('blob:') || /douyinpic|byteimg|snssdk/.test(src);
        }}).length;
        return {{
            url: location.href,
            title: (title?.value || '').trim(),
            description: ((description?.value ?? description?.innerText) || '').trim(),
            imageCount: images,
            added: Number((text.match(/已添加\\s*(\\d+)\\s*张/) || [])[1] || 0),
            pageText: text.slice(0, 1200)
        }};
    }})()""") or {}
    return value if isinstance(value, dict) else {}


def _ensure_form(cdp, record: dict):
    form = _read_form(cdp)
    if form.get('title') != record.get('title'):
        raise browser_channel.ChannelError('发布页作品标题与准备记录不一致，请重新准备')
    expected = browser_channel._normalize(record.get('description'))
    if expected and expected not in browser_channel._normalize(form.get('description')):
        raise browser_channel.ChannelError('发布页作品描述与准备记录不一致，请重新准备')
    expected_images = len(record.get('images') or [])
    observed = form.get('added') or form.get('imageCount') or 0
    if expected_images and observed < min(expected_images, 1):
        raise browser_channel.ChannelError('发布页没有读到已上传的图片，请重新准备')
    return form


def fingerprint(draft: dict) -> str:
    payload = {'episode': draft.get('episode'), 'title': draft.get('title'),
               'description': draft.get('description'), 'tags': draft.get('tags') or [],
               'images': [{'path': item.get('path'), 'sha256': item.get('sha256')}
                          for item in draft.get('images') or []]}
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode('utf-8')).hexdigest()


def prepare(data_dir, root: Path, draft: dict, paths: list[Path]) -> dict:
    episode = str(draft['episode'])
    prep_id = time.strftime('%Y%m%d_%H%M%S') + '_' + uuid.uuid4().hex[:8]
    directory = safe_path(root, f'02_分集制作/{episode}/07_质检/抖音发布')
    directory.mkdir(parents=True, exist_ok=True)
    prep_path = directory / f'{episode}_{PREPARATION_PREFIX}_{prep_id}.json'
    record = {'id': prep_id, 'state': 'preparing', 'method': 'manager_chrome_cdp_photo',
              'episode': episode, 'revision': int(draft.get('revision') or 0),
              'draftSha256': fingerprint(draft), 'startedAt': stamp(),
              'title': draft.get('title') or '', 'description': draft.get('description') or '',
              'tags': draft.get('tags') or [], 'account': draft.get('account') or '',
              'collection': (draft.get('collection') or {}).get('name') or '',
              'declaration': draft.get('declaration') or '',
              'images': [{'path': item.get('path'), 'sha256': item.get('sha256')}
                         for item in draft.get('images') or []],
              'imageCount': len(paths), 'targetId': '', 'url': UPLOAD_URL,
              'publishClicked': False, 'publishClickCount': 0, 'clickAttemptedAt': '',
              'preparationPath': prep_path.relative_to(root).as_posix()}
    atomic_json(prep_path, record)
    current = browser_channel.status(data_dir)
    if not current.get('chromeReady'):
        raise browser_channel.ChannelError('未找到本机 Google Chrome，请先安装或修复 Chrome 路径')
    if not current.get('running'):
        current = browser_channel.launch(data_dir)
    port = current.get('port')
    if not port:
        raise browser_channel.ChannelError('管理器 Chrome 调试端口不可用，请重启管理器 Chrome')
    target = browser_channel._new_tab(port, UPLOAD_URL)
    record.update(targetId=target['id'], url=UPLOAD_URL)
    atomic_json(prep_path, record)
    cdp = browser_channel._connect(port, target['id'])
    try:
        cdp.call('Page.enable')
        _wait_photo_upload_page(cdp)
        _set_images(cdp, paths)
        upload = _wait_images_ready(cdp, len(paths))
        _fill_title(cdp, record['title'])
        editor_text = _fill_description(cdp, record['description'], record['tags'])
        selected_collection = browser_channel._select_collection(
            cdp, record['collection'], required=False)
        collection_warning = ''
        if record['collection'] and not selected_collection:
            collection_warning = f'账号下没有合集「{record["collection"]}」，本次未选择合集'
        selected_declaration = browser_channel._select_declaration(cdp, record['declaration'])
        cdp.eval('window.scrollTo(0, 0)')
        time.sleep(0.8)
        shot = directory / f'{episode}_图文发布准备_{prep_id}.png'
        shot_sha = cdp.shot(shot)
        form = _read_form(cdp)
        expected = {**record, 'collection': selected_collection, 'declaration': selected_declaration}
        _ensure_form(cdp, expected)
        record.update(state='awaiting_publish_confirm', preparedAt=stamp(),
                      url=form.get('url') or UPLOAD_URL,
                      collection=selected_collection, declaration=selected_declaration,
                      collectionWarning=collection_warning,
                      editorText=editor_text, upload=upload, form=form,
                      evidence=[{'path': shot.relative_to(root).as_posix(), 'sha256': shot_sha}])
        atomic_json(prep_path, record)
        return dict(record)
    except Exception as error:
        record.update(state='failed', lastError=str(error), failedAt=stamp())
        atomic_json(prep_path, record)
        raise
    finally:
        cdp.close()


def _wait_submission(cdp, timeout: float = 60) -> str:
    deadline = time.time() + timeout
    while time.time() < deadline:
        text = browser_channel._body_text(cdp)
        url = str(cdp.eval('location.href') or '')
        if any(hint in text for hint in SECURITY_HINTS):
            return 'security'
        if any(hint in text for hint in ('发布失败', '提交失败', '图片违规')):
            return 'failed'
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
        if '/content/manage' in url:
            return 'submitted'
        time.sleep(1)
    return ''


def _receipt_path(root: Path, episode: str, prep_id: str) -> Path:
    return safe_path(root, f'02_分集制作/{episode}/07_质检/抖音发布/'
                            f'{episode}_图文发布记录_{prep_id}.json')


def publish(data_dir, root: Path, draft: dict, preparation: dict) -> dict:
    episode = str(draft['episode'])
    prep_path = safe_path(root, preparation['preparationPath'])
    record = read_json(prep_path, {})
    if not record or record.get('state') != 'awaiting_publish_confirm':
        raise browser_channel.ChannelError('图文发布准备记录不是待确认状态，已停止重复提交')
    if has_click(record):
        raise browser_channel.ChannelError('本次图文发布已有点击记录，不能再次点击；请人工核对结果')
    if record.get('revision') != int(draft.get('revision') or 0):
        raise browser_channel.ChannelError('图文草稿在准备后已修改，请重新准备后再发布')
    if record.get('draftSha256') != fingerprint(draft):
        raise browser_channel.ChannelError('图文作品内容或图片在准备后已变化，请重新准备后再发布')
    receipt_path = _receipt_path(root, episode, record['id'])
    if receipt_path.is_file():
        raise browser_channel.ChannelError('本集本次图文已有发布记录，不能重复发布')
    current = browser_channel.status(data_dir)
    if not current.get('running'):
        raise browser_channel.ChannelError('管理器 Chrome 已关闭，请重新准备后再发布')
    port = current.get('port')
    target = browser_channel._target(port, record['targetId'])
    cdp = browser_channel._connect(port, target['id'])
    clicked_at = stamp()
    try:
        cdp.call('Page.enable')
        form = _ensure_form(cdp, record)
        record.update(state='publishing', clickAttemptedAt=clicked_at, publishClickCount=1,
                      clickForm=form, publishClickedAt='')
        atomic_json(prep_path, record)
        browser_channel._click_publish(cdp)
        clicked_at = stamp()
        record['publishClickedAt'] = clicked_at
        atomic_json(prep_path, record)
        time.sleep(1)
        shot = safe_path(root, record['evidence'][0]['path'])
        post_shot = shot.parent / f'{shot.stem}_点击后{shot.suffix}'
        post_sha = cdp.shot(post_shot)
        evidence = list(record.get('evidence') or [])
        evidence.append({'path': post_shot.relative_to(root).as_posix(), 'sha256': post_sha})
        outcome = _wait_submission(cdp)
        if outcome == 'security':
            raise browser_channel.UnverifiedPublish(
                '点击发布后出现安全验证，请在该 Chrome 中手动完成并核对结果；不要重复点击发布。',
                clicked=True, evidence=evidence)
        if outcome == 'failed':
            raise browser_channel.UnverifiedPublish(
                '抖音提示发布失败，请在该 Chrome 中查看原因并核对是否已生成作品；不要直接重复点击。',
                clicked=True, evidence=evidence)
        publish_status, verification = browser_channel._verify_publication(
            port, episode, record['title'], record.get('collection') or '',
            prep_path.parent, record['id'], '图文', evidence)
        receipt = {
            'episode': episode, 'kind': 'photo', 'status': publish_status,
            'startedAt': record.get('startedAt') or clicked_at, 'finishedAt': stamp(),
            'method': 'manager_chrome_cdp_photo',
            'images': record.get('images') or [], 'imageCount': record.get('imageCount') or 0,
            'title': record['title'], 'description': record['description'],
            'tags': record.get('tags') or [], 'collection': record.get('collection') or '',
            'declaration': record.get('declaration') or '',
            'account': record.get('account') or '',
            'phase': 'complete', 'publishClicked': True, 'publishClickCount': 1,
            'browser': {'name': 'Chrome', 'connection': 'cdp',
                        'profile': str(browser_channel.profile_dir(data_dir)),
                        'browserId': str(current.get('browser') or ''),
                        'tabId': record['targetId'], 'url': record.get('url') or UPLOAD_URL},
            'formObservation': {**form, 'observedAt': stamp()},
            'prePublishEvidence': record.get('evidence') or [],
            'publishClickedAt': clicked_at, 'verification': verification,
            'executionSource': 'manager_chrome_cdp_photo',
        }
        atomic_json(receipt_path, receipt)
        record.update(state='published' if publish_status == 'published' else 'reviewing',
                      verification=verification, receiptPath=receipt_path.relative_to(root).as_posix(),
                      finishedAt=stamp(), clickAttemptedAt=clicked_at)
        atomic_json(prep_path, record)
        return {'preparation': record, 'receiptPath': receipt_path.relative_to(root).as_posix(),
                'verification': verification, 'status': publish_status, 'publishClickedAt': clicked_at}
    except browser_channel.UnverifiedPublish:
        record.update(state='unverified', lastError='图文发布后未能自动核验，请人工核对',
                      clickAttemptedAt=clicked_at)
        atomic_json(prep_path, record)
        raise
    except Exception as error:
        if record.get('publishClickedAt') or record.get('state') == 'publishing':
            record.update(state='unverified', lastError=str(error), clickAttemptedAt=clicked_at)
            atomic_json(prep_path, record)
            raise browser_channel.UnverifiedPublish(
                f'发布按钮已点击但核验未完成：{error}。请人工核对，不要重复点击发布。',
                clicked=True, evidence=record.get('evidence') or []) from error
        raise
    finally:
        cdp.close()


def abandon(data_dir, preparation: dict, root: Path | None = None,
            reason: str = '用户放弃本次图文发布准备'):
    if has_click(preparation):
        raise browser_channel.ChannelError('本次图文发布已有点击记录，不能放弃；请人工核对结果')
    current = browser_channel.status(data_dir)
    if current.get('port') and preparation.get('targetId'):
        browser_channel._close_tab(current['port'], preparation['targetId'])
    if root and preparation.get('preparationPath'):
        try:
            path = safe_path(Path(root).resolve(), preparation['preparationPath'])
            record = read_json(path, {})
            if record and record.get('state') in {'preparing', 'failed', 'awaiting_publish_confirm'}:
                record.update(state='abandoned', abandonedAt=stamp(), abandonReason=reason)
                atomic_json(path, record)
                return record
        except (OSError, ValueError):
            pass
    return preparation
