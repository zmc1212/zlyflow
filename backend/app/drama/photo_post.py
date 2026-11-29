"""纯图文作品：草稿、配图校验与发布编排。

图文的资产、文案与发布回执都保存在本集目录内，不写工作流数据库：

* 草稿：``02_分集制作/<集号>/06_后期工程/图文作品/<集号>_图文作品.json``
* 发布准备与回执：``02_分集制作/<集号>/07_质检/抖音发布/``

图片按数组顺序发布；每张都会在保存时记录 SHA-256，发布前重新核对，避免
准备完成后草稿或被替换的图片被静默提交。
"""
from __future__ import annotations

import io
import re
import time
from pathlib import Path
from typing import Any

from . import browser_channel, photo_channel, photo_script
from .library import IMAGE, atomic_json, digest, natural, read_json, safe_path, stamp

MAX_IMAGES = 35
MAX_IMAGE_BYTES = 50 * 1024 * 1024
MAX_TITLE = 20
MAX_DESCRIPTION = 1000
MAX_CAPTION = 200
MAX_TAGS = 10
MAX_TAG_LENGTH = 20
DRAFT_SCHEMA = 1
CONFIRMED_STATUSES = {'published', 'reviewing', 'unverified'}


def draft_path(root: Path, episode: str) -> Path:
    return safe_path(root, f'02_分集制作/{episode}/06_后期工程/图文作品/{episode}_图文作品.json')


def evidence_dir(root: Path, episode: str) -> Path:
    return safe_path(root, f'02_分集制作/{episode}/07_质检/抖音发布')


FORMAT_SUFFIX = {'PNG': '.png', 'JPEG': '.jpg', 'WEBP': '.webp'}


def image_folder(root: Path, episode: str) -> Path:
    return safe_path(root, f'03_交付成片/{episode}/图文')


def ensure_image_folder(root: Path, episode: str) -> Path:
    folder = image_folder(root, episode)
    if folder.is_symlink():
        raise ValueError('图文目录是符号链接，不能写入')
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def upload_image(root: Path, episode: str, filename: str, content_type: str, data: bytes) -> dict:
    """Save one user-uploaded image into this episode's 图文 delivery folder.

    The actual decoded format is authoritative, so a mislabelled file is stored
    with the right extension. Names are sanitized and never overwrite an
    existing file; the returned path is project-relative.
    """
    if not data:
        raise ValueError('上传的图片为空')
    if len(data) > MAX_IMAGE_BYTES:
        raise ValueError(f'图片超过 50 MB（{len(data)} 字节），请压缩后重试')
    try:
        from PIL import Image
        with Image.open(io.BytesIO(data)) as probe:
            probe.verify()
        with Image.open(io.BytesIO(data)) as image:
            image.load()
            width, height = int(image.width), int(image.height)
            suffix = FORMAT_SUFFIX.get(str(image.format or '').upper(), '')
    except Exception as error:
        raise ValueError('无法读取这张图片，请使用 png、jpg、jpeg 或 webp 格式') from error
    if suffix not in {'.png', '.jpg', '.webp'}:
        raise ValueError('仅支持 png、jpg、jpeg、webp 图片')
    if width <= 0 or height <= 0:
        raise ValueError('图片尺寸无效')
    stem = Path(str(filename or '')).stem.strip() or '图文图片'
    stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', stem).strip(' .')[:60] or '图文图片'
    directory = ensure_image_folder(root, episode)
    base = f'{stem}_{time.strftime("%Y%m%d_%H%M%S")}'
    path = directory / f'{base}{suffix}'
    counter = 1
    while path.exists():
        path = directory / f'{base}_{counter}{suffix}'
        counter += 1
    try:
        with path.open('xb') as stream:
            stream.write(data)
    except OSError as error:
        path.unlink(missing_ok=True)
        raise ValueError(f'图片保存失败：{error}') from error
    return {'path': path.relative_to(root).as_posix(), 'name': path.name, 'size': len(data),
            'width': width, 'height': height, 'sha256': digest(path)}


def blank_draft(root: Path, episode: str) -> dict:
    now = stamp()
    return {'schemaVersion': DRAFT_SCHEMA, 'project': root.name, 'episode': episode,
            'kind': 'photo', 'scriptId': '', 'scriptPath': '', 'scriptType': '',
            'title': '', 'description': '', 'tags': [], 'collection': {'name': ''},
            'declaration': '', 'account': '', 'images': [], 'revision': 0,
            'status': 'draft', 'createdAt': now, 'updatedAt': now, 'publication': {}}


def _clean(value: Any) -> str:
    return str(value or '').replace('\u200b', '').strip()


def _tags(values: Any) -> list[str]:
    if not isinstance(values, list):
        return []
    result = []
    for raw in values:
        value = _clean(raw).lstrip('#')
        if value and value not in result:
            result.append(value)
    return result


def _default_title(root: Path, episode: str, parsed: dict | None = None) -> str:
    title = _clean((parsed or {}).get('title'))
    if not title:
        name = _clean(root.name)
        candidate = f'{name} {episode}'.strip() if name else episode
        title = candidate if len(candidate) <= MAX_TITLE else (name or episode)
    return title[:MAX_TITLE]


def _default_description(root: Path, episode: str, parsed: dict | None = None) -> str:
    description = photo_script.suggested_description(parsed or {}, MAX_DESCRIPTION)
    if not description:
        description = f'{_clean(root.name)} {episode} 图文作品'.strip()
    return description[:MAX_DESCRIPTION]


def _default_tags(root: Path, parsed: dict | None = None) -> list[str]:
    tags = _tags((parsed or {}).get('tags'))
    if tags:
        return tags[:MAX_TAGS]
    name = _clean(root.name)[:MAX_TAG_LENGTH]
    return [name] if name else []


def _default_collection(root: Path, draft: dict) -> str:
    raw = draft.get('collection')
    name = _clean(raw.get('name') if isinstance(raw, dict) else raw)
    return (name or _clean(root.name))[:40]


def image_dimensions(path: Path) -> tuple[int, int]:
    try:
        from PIL import Image
        with Image.open(path) as image:
            return int(image.width), int(image.height)
    except Exception:
        return 0, 0


def candidate_images(root: Path, episode: str, detail: dict, data_dir: Path | None = None) -> list[dict]:
    """Images already available inside this episode, in a stable order."""
    seen: set[str] = set()
    result = []
    for item in detail.get('images') or []:
        raw = str(item.get('path') or '')
        if not raw or raw in seen:
            continue
        seen.add(raw)
        try:
            path = safe_path(root, raw)
            if not path.is_file() or path.suffix.lower() not in IMAGE:
                continue
            size = path.stat().st_size
            width, height = image_dimensions(path)
        except (ValueError, OSError):
            continue
        result.append({'path': raw, 'name': path.name, 'url': item.get('url'),
                       'size': size, 'width': width, 'height': height,
                       'sha256': item.get('sha256') or '', 'exists': True,
                       'folder': path.parent.relative_to(root).as_posix()})
    result.sort(key=lambda item: (natural(item['folder']), natural(item['name'])))
    return result


def _read_draft(root: Path, episode: str) -> dict:
    raw = read_json(draft_path(root, episode), None)
    base = blank_draft(root, episode)
    if not isinstance(raw, dict):
        return base
    images = []
    for item in raw.get('images') or []:
        if not isinstance(item, dict) or not _clean(item.get('path')):
            continue
        images.append({'path': _clean(item.get('path')), 'caption': _clean(item.get('caption'))[:MAX_CAPTION],
                       'sha256': _clean(item.get('sha256')), 'width': int(item.get('width') or 0),
                       'height': int(item.get('height') or 0), 'size': int(item.get('size') or 0)})
    return {**base, **{key: raw[key] for key in base if key in raw},
            'collection': {**base['collection'], **(raw.get('collection') if isinstance(raw.get('collection'), dict) else {})},
            'images': images[:MAX_IMAGES], 'tags': _tags(raw.get('tags')),
            'publication': raw.get('publication') if isinstance(raw.get('publication'), dict) else {},
            'preparation': raw.get('preparation') if isinstance(raw.get('preparation'), dict) else {},
            'supersededPreparation': raw.get('supersededPreparation') if isinstance(raw.get('supersededPreparation'), dict) else {},
            'revision': int(raw.get('revision') or 0)}


def _scripts(detail: dict) -> list[dict]:
    return [item for item in detail.get('documents') or [] if item.get('kind') == 'script']


def _read_script(root: Path, ref: dict) -> str:
    try:
        path = safe_path(root, ref['path'])
        if path.stat().st_size > 2 * 1024 * 1024:
            return ''
        return path.read_text(encoding='utf-8-sig')
    except (OSError, ValueError, UnicodeError):
        return ''


def _latest_preparation(root: Path, episode: str, prepared: dict | None) -> dict:
    if prepared and prepared.get('preparationPath'):
        try:
            record = read_json(safe_path(root, prepared['preparationPath']), {})
            if record:
                return record
        except (ValueError, OSError):
            pass
    return photo_channel.latest_preparation(root, episode)


def _known_accounts(detail: dict, draft: dict) -> list[str]:
    values = {str((item or {}).get('publishingAccount') or '').strip() for item in detail.get('workflows') or []}
    values.discard('')
    account = _clean(draft.get('account'))
    if account:
        values.add(account)
    return sorted(values, key=natural)


def context(data_dir: Path, root: Path, episode: str, detail: dict, script_id: str = '') -> dict:
    draft = _read_draft(root, episode)
    scripts = _scripts(detail)
    selected = None
    wanted = _clean(script_id) or draft.get('scriptId') or ''
    if wanted:
        selected = next((item for item in scripts if item['id'] == wanted), None)
    if selected is None and scripts:
        selected = max(scripts, key=lambda item: natural(str(item.get('version') or '')))
    text = _read_script(root, selected) if selected else ''
    parsed = photo_script.parse_script(text)
    candidates = candidate_images(root, episode, detail, data_dir)
    by_path = {item['path']: item for item in candidates}
    draft_images = []
    for item in draft.get('images') or []:
        candidate = by_path.get(item['path'])
        if candidate is None:
            try:
                path = safe_path(root, item['path'])
                if path.is_file() and path.suffix.lower() in IMAGE:
                    width, height = image_dimensions(path)
                    candidate = {'path': item['path'], 'name': path.name, 'url': '', 'size': path.stat().st_size,
                                 'width': width, 'height': height, 'sha256': item.get('sha256'), 'exists': True,
                                 'folder': path.parent.relative_to(root).as_posix()}
            except (ValueError, OSError):
                candidate = None
        draft_images.append({**item,
                             'name': (candidate or {}).get('name') or Path(item['path']).name,
                             'url': (candidate or {}).get('url') or '',
                             'exists': bool(candidate),
                             'size': (candidate or {}).get('size') or item.get('size') or 0,
                             'width': (candidate or {}).get('width') or item.get('width') or 0,
                             'height': (candidate or {}).get('height') or item.get('height') or 0})
    preparation = _latest_preparation(root, episode, draft.get('preparation') or {})
    channel = browser_channel.status(data_dir)
    reasons = _readiness(episode, draft, draft_images, channel)
    title = _clean(draft.get('title')) or _default_title(root, episode, parsed)
    description = _clean(draft.get('description')) or _default_description(root, episode, parsed)
    suggested_tags = _tags(draft.get('tags')) or _default_tags(root, parsed)
    return {
        'projectId': detail.get('projectId') or '', 'projectName': root.name, 'episode': episode,
        'draftPath': draft_path(root, episode).relative_to(root).as_posix(),
        'imageFolder': f'03_交付成片/{episode}/图文',
        'imageFolderPath': str(image_folder(root, episode)),
        'scripts': [{'id': item['id'], 'name': item['name'], 'version': item.get('version', ''),
                     'path': item['path']} for item in scripts],
        'script': ({'id': selected['id'], 'name': selected['name'], 'path': selected['path'],
                    'version': selected.get('version', '')} if selected else None),
        'scriptType': parsed['kind'], 'isPhoto': parsed['kind'] == 'photo',
        'pages': parsed['pages'], 'scriptTitle': parsed.get('title', ''),
        'suggested': {'title': title[:MAX_TITLE], 'description': description[:MAX_DESCRIPTION],
                      'tags': _tags(suggested_tags)[:MAX_TAGS],
                      'collection': _default_collection(root, draft)},
        'images': candidates, 'draft': {**draft, 'images': draft_images,
                                        'title': draft.get('title', ''), 'description': draft.get('description', '')},
        'limits': {'images': MAX_IMAGES, 'imageBytes': MAX_IMAGE_BYTES, 'title': MAX_TITLE,
                   'description': MAX_DESCRIPTION, 'caption': MAX_CAPTION,
                   'tags': MAX_TAGS, 'tagLength': MAX_TAG_LENGTH},
        'knownAccounts': _known_accounts(detail, draft),
        'channel': {'chrome': channel.get('chrome', ''), 'chromeReady': bool(channel.get('chromeReady')),
                    'running': bool(channel.get('running')), 'loginRequired': bool(channel.get('loginRequired')),
                    'port': channel.get('port'), 'profileReady': bool(channel.get('profileReady'))},
        'preparation': preparation,
        'publishReady': not reasons, 'reasons': reasons,
    }


def _readiness(episode: str, draft: dict, images: list[dict], channel: dict) -> list[str]:
    reasons = []
    publication = draft.get('publication') or {}
    if publication.get('status') in {'published', 'reviewing'}:
        return [f'本集图文已{ "发布" if publication.get("status") == "published" else "提交审核"}，不能重复发布']
    if (draft.get('preparation') or {}).get('state') == 'unverified':
        reasons.append('上次发布已点击但结果未核验，请先在创作者中心核对')
    if not images:
        reasons.append('至少需要添加 1 张图片')
    if len(images) > MAX_IMAGES:
        reasons.append(f'抖音图文最多 {MAX_IMAGES} 张图片')
    missing = [item for item in images if not item.get('exists')]
    if missing:
        reasons.append(f'{len(missing)} 张图片已不在本地，请重新选择')
    if not _clean(draft.get('title')):
        reasons.append('需要作品标题')
    elif len(_clean(draft.get('title'))) > MAX_TITLE:
        reasons.append(f'作品标题最多 {MAX_TITLE} 字')
    if not _clean(draft.get('description')):
        reasons.append('需要作品描述')
    elif len(_clean(draft.get('description'))) > MAX_DESCRIPTION:
        reasons.append(f'作品描述最多 {MAX_DESCRIPTION} 字')
    if not channel.get('chromeReady'):
        reasons.append('未找到本机 Google Chrome，请先安装或修复 Chrome 路径')
    preparation = draft.get('preparation') or {}
    if preparation.get('state') == 'awaiting_publish_confirm':
        reasons.append('发布页已准备完成，请先确认或放弃本次准备')
    return reasons


def _validate_image(root: Path, raw: dict, index: int) -> dict:
    path = safe_path(root, str(raw.get('path') or ''))
    if path.suffix.lower() not in IMAGE:
        raise ValueError(f'第 {index} 张不是支持的图片格式（png、jpg、jpeg、webp）')
    if not path.is_file() or path.is_symlink():
        raise ValueError(f'第 {index} 张图片不在本地：{raw.get("path")}')
    size = path.stat().st_size
    if size > MAX_IMAGE_BYTES:
        raise ValueError(f'第 {index} 张图片超过 50 MB（{size} 字节），请先压缩')
    width, height = image_dimensions(path)
    return {'path': path.relative_to(root).as_posix(), 'caption': _clean(raw.get('caption'))[:MAX_CAPTION],
            'sha256': digest(path), 'size': size, 'width': width, 'height': height}


def save_post(data_dir: Path, root: Path, episode: str, detail: dict, payload: dict) -> dict:
    """Persist one ordered 图文 draft with optimistic locking."""
    current = _read_draft(root, episode)
    publication = current.get('publication') or {}
    latest = photo_channel.latest_preparation(root, episode)
    if photo_channel.has_click(latest):
        raise ValueError('本集图文已有发布点击记录，不能修改；请先在创作者中心核对线上结果')
    if publication.get('status') in {'published', 'reviewing', 'unverified'}:
        raise ValueError('本集图文已发布、待核对或结果未核验，不能修改；请先核对线上结果')
    if int(payload.get('revision') or 0) != int(current.get('revision') or 0):
        raise FileExistsError('图文草稿已被修改，请刷新后重新编辑')
    script_id = _clean(payload.get('scriptId')) or current.get('scriptId', '')
    scripts = _scripts(detail)
    script = next((item for item in scripts if item['id'] == script_id), None)
    if script is None and scripts:
        script = max(scripts, key=lambda item: natural(str(item.get('version') or '')))
        script_id = script['id']
    script_path = current.get('scriptPath', '')
    script_type = current.get('scriptType', '')
    script_title = current.get('scriptTitle', '')
    parsed_script = {'kind': 'video', 'title': '', 'tags': [], 'pages': []}
    if script:
        script_path = script['path']
        parsed_script = photo_script.parse_script(_read_script(root, script))
        script_type = parsed_script['kind']
        script_title = parsed_script.get('title', '')
    title = _clean(payload.get('title'))[:MAX_TITLE + 20] or _default_title(root, episode, parsed_script)
    description = (_clean(payload.get('description'))[:MAX_DESCRIPTION + 500]
                   or _default_description(root, episode, parsed_script))
    if len(title) > MAX_TITLE:
        raise ValueError(f'作品标题最多 {MAX_TITLE} 字（当前 {len(title)} 字）')
    if len(description) > MAX_DESCRIPTION:
        raise ValueError(f'作品描述最多 {MAX_DESCRIPTION} 字（当前 {len(description)} 字）')
    tags = _tags(payload.get('tags'))
    if len(tags) > MAX_TAGS:
        raise ValueError(f'话题最多 {MAX_TAGS} 个')
    too_long = next((tag for tag in tags if len(tag) > MAX_TAG_LENGTH), '')
    if too_long:
        raise ValueError(f'话题「{too_long}」超过 {MAX_TAG_LENGTH} 字')
    raw_images = payload.get('images') if isinstance(payload.get('images'), list) else []
    if len(raw_images) > MAX_IMAGES:
        raise ValueError(f'抖音图文最多 {MAX_IMAGES} 张图片（当前 {len(raw_images)} 张）')
    images, seen = [], set()
    for index, raw in enumerate(raw_images, start=1):
        item = _validate_image(root, raw, index)
        if item['path'] in seen:
            raise ValueError(f'第 {index} 张与前面的图片重复')
        seen.add(item['path'])
        images.append(item)
    collection = payload.get('collection')
    collection_name = _clean(collection.get('name') if isinstance(collection, dict) else collection)[:40]
    declaration = _clean(payload.get('declaration'))[:40] or '内容由AI生成'
    saved = {**current, 'schemaVersion': DRAFT_SCHEMA, 'project': root.name, 'episode': episode,
             'kind': 'photo', 'scriptId': script_id, 'scriptPath': script_path,
             'scriptType': script_type, 'scriptTitle': script_title,
             'title': title, 'description': description, 'tags': tags,
             'collection': {'name': collection_name},
             'declaration': declaration,
             'account': _clean(payload.get('account'))[:80],
             'images': images, 'revision': int(current.get('revision') or 0) + 1,
             'status': 'draft', 'updatedAt': stamp(),
             'publication': publication if publication.get('status') == 'rejected' else {},
             'preparation': {}}
    # Keep the stale preparation id around for auditing, never for publishing.
    if current.get('preparation') and (current['preparation'].get('state') in
                                       {'preparing', 'awaiting_publish_confirm', 'failed'}):
        saved['supersededPreparation'] = {**current['preparation'], 'supersededAt': stamp()}
    atomic_json(draft_path(root, episode), saved)
    return context(data_dir, root, episode, detail)


def _draft_images_for_publish(root: Path, draft: dict) -> list[Path]:
    if not draft.get('images'):
        raise ValueError('图文作品还没有配图，请先添加图片并保存')
    paths = []
    for index, item in enumerate(draft['images'], start=1):
        path = safe_path(root, item['path'])
        if not path.is_file():
            raise ValueError(f'第 {index} 张图片已不在本地：{item["path"]}')
        if item.get('sha256') and digest(path) != item['sha256']:
            raise ValueError(f'第 {index} 张图片在保存后被替换，请重新保存草稿')
        paths.append(path)
    return paths


def prepare_post(runner, project_id: str, episode: str, revision: int, *, account: str = '',
                 auto_publish: bool = False) -> dict:
    with runner.browser_lock:
        root, _ = runner.library.episode_root(project_id, episode)
        detail = runner.library.episode(project_id, episode)
        draft = _read_draft(root, episode)
        if publish_confirmed(draft):
            raise ValueError('本集图文已有真实发布记录，不能重复准备')
        if int(revision) != int(draft.get('revision') or 0):
            raise FileExistsError('图文草稿已被修改，请刷新后重新准备')
        if _clean(account):
            draft['account'] = _clean(account)
        paths = _draft_images_for_publish(root, draft)
        draft_images = [{**item, 'exists': True} for item in draft['images']]
        reasons = _readiness(episode, draft, draft_images, browser_channel.status(runner.library.data_dir))
        reasons = [reason for reason in reasons if '发布页已准备完成' not in reason]
        if reasons:
            raise ValueError('还不能发布：' + '；'.join(reasons))
        runner._assert_episode_available(root, project_id, episode)
        previous = photo_channel.latest_preparation(root, episode)
        if photo_channel.has_click(previous):
            raise ValueError('本集图文已有发布点击记录，不能重新准备；请先核对创作者中心结果')
        if previous:
            photo_channel.abandon(runner.library.data_dir, previous, root=root, reason='重新准备图文发布')
        preparation = photo_channel.prepare(runner.library.data_dir, root, draft, paths)
        draft = _read_draft(root, episode)
        revision = int(draft.get('revision') or 0)
        draft.update(preparation={'id': preparation['id'], 'state': preparation['state'],
                                  'path': preparation['preparationPath'],
                                  'preparationPath': preparation['preparationPath'],
                                  'preparedAt': preparation.get('preparedAt', ''),
                                  'publishClickCount': 0},
                      status='prepared', updatedAt=stamp())
        atomic_json(draft_path(root, episode), draft)
        if auto_publish:
            return confirm_post(runner, project_id, episode, revision, preparation)
        return context(runner.library.data_dir, root, episode, runner.library.episode(project_id, episode))


def publish_confirmed(draft: dict) -> bool:
    publication = draft.get('publication') or {}
    return publication.get('status') in CONFIRMED_STATUSES and bool(
        publication.get('publishClickedAt') or publication.get('receipt'))


def confirm_post(runner, project_id: str, episode: str, revision: int, preparation: dict | None = None) -> dict:
    with runner.browser_lock:
        root, _ = runner.library.episode_root(project_id, episode)
        draft = _read_draft(root, episode)
        if publish_confirmed(draft):
            raise ValueError('本集图文已有真实发布记录，不能重复点击发布')
        preparation = preparation or _latest_preparation(root, episode, draft.get('preparation') or {})
        if not preparation:
            raise ValueError('没有找到图文发布准备记录，请先准备发布页')
        if preparation.get('state') != 'awaiting_publish_confirm':
            raise ValueError('图文发布准备不是待确认状态，请重新准备')
        if int(revision) != int(draft.get('revision') or 0):
            raise FileExistsError('图文草稿已变化，请刷新后重新准备')
        if preparation.get('revision') != int(draft.get('revision') or 0):
            raise ValueError('发布准备对应的是旧版草稿，请重新准备')
        result = photo_channel.publish(runner.library.data_dir, root, draft, preparation)
        draft = _read_draft(root, episode)
        publication = {'status': result['status'], 'method': 'manager_chrome_cdp_photo',
                       'receipt': result['receiptPath'], 'publishClickedAt': result['publishClickedAt'],
                       'publishClickCount': 1, 'verification': result['verification'],
                       'updatedAt': stamp()}
        atomic_json(draft_path(root, episode), {
            **draft, 'status': 'published' if result['status'] == 'published' else 'reviewing',
            'publication': publication, 'preparation': {**draft.get('preparation', {}),
                                                         'state': 'published' if result['status'] == 'published' else 'reviewing'},
            'revision': int(draft.get('revision') or 0) + 1, 'updatedAt': stamp()})
        return context(runner.library.data_dir, root, episode, runner.library.episode(project_id, episode))


def abandon_post(runner, project_id: str, episode: str, expected_updated_at: str = '') -> dict:
    with runner.browser_lock:
        root, _ = runner.library.episode_root(project_id, episode)
        draft = _read_draft(root, episode)
        if expected_updated_at and draft.get('updatedAt') != expected_updated_at:
            raise FileExistsError('图文草稿已变化，请刷新后重试')
        preparation = _latest_preparation(root, episode, draft.get('preparation') or {})
        if photo_channel.has_click(preparation):
            raise ValueError('本集图文已有发布点击记录，不能放弃；请人工核对结果')
        if preparation:
            photo_channel.abandon(runner.library.data_dir, preparation, root=root)
        atomic_json(draft_path(root, episode), {**draft, 'preparation': {}, 'status': 'draft',
                                                'revision': int(draft.get('revision') or 0) + 1,
                                                'updatedAt': stamp()})
        return context(runner.library.data_dir, root, episode, runner.library.episode(project_id, episode))


class PhotoPostMixin:
    """Runner-facing façade; every publish step shares the one browser slot."""

    def photo_post_context(self, project_id: str, episode: str, script_id: str = '') -> dict:
        root, _ = self.library.episode_root(project_id, episode)
        return context(self.library.data_dir, root, episode,
                       self.library.episode(project_id, episode), script_id)

    def save_photo_post(self, project_id: str, episode: str, payload: dict) -> dict:
        with self.library.lock:
            root, _ = self.library.episode_root(project_id, episode)
            detail = self.library.episode(project_id, episode)
            return save_post(self.library.data_dir, root, episode, detail, payload)

    def photo_post_folder(self, project_id: str, episode: str) -> dict:
        with self.library.lock:
            root, _ = self.library.episode_root(project_id, episode)
            folder = ensure_image_folder(root, episode)
            return {'path': str(folder), 'relative': folder.relative_to(root).as_posix()}

    def upload_photo_image(self, project_id: str, episode: str, filename: str,
                           content_type: str, data: bytes) -> dict:
        with self.library.lock:
            root, _ = self.library.episode_root(project_id, episode)
            saved = upload_image(root, episode, filename, content_type, data)
            detail = self.library.episode(project_id, episode)
            value = context(self.library.data_dir, root, episode, detail)
            image = next((item for item in value['images'] if item['path'] == saved['path']), None)
            if image is None:
                image = {**saved, 'url': None, 'exists': True,
                         'folder': Path(saved['path']).parent.as_posix()}
            else:
                image = {**image, 'sha256': saved['sha256'], 'size': saved['size']}
            return {'image': image, 'context': value}

    def prepare_photo_post(self, project_id: str, episode: str, revision: int, *,
                           account: str = '', auto_publish: bool = False) -> dict:
        return prepare_post(self, project_id, episode, revision,
                            account=account, auto_publish=auto_publish)

    def confirm_photo_post(self, project_id: str, episode: str, revision: int) -> dict:
        return confirm_post(self, project_id, episode, revision)

    def abandon_photo_post(self, project_id: str, episode: str, expected_updated_at: str = '') -> dict:
        return abandon_post(self, project_id, episode, expected_updated_at)
