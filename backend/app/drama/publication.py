"""Read workflow records for publication scheduling and explicit confirmation."""
from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from PIL import Image

from .library import IMAGE, JSON_LOCK, VIDEO, atomic_json, digest, read_json, safe_path, stamp

PENDING_PUBLICATION = {'publishing', 'submitted', 'needs_check', 'reviewing', 'rejected', 'published'}
CoverSource = Literal['local', 'douyin_recommended']
ACCOUNT_REQUIRED = '工作流尚未确定发布账号，请补充账号后继续原会话'
ACCOUNT_REQUIRED_FINALS = '工作流尚未确定发布账号，请在“发布账号”中填写本剧账号后发布'


class AccountRequired(ValueError):
    """The workflow record has no publishing account yet."""


def require_cover_source(value: str = 'local') -> CoverSource:
    if value not in {'local', 'douyin_recommended'}:
        raise ValueError('请选择本地封面或抖音 AI 智能推荐首图')
    return value


def recommended_covers(task: dict | None) -> bool:
    return bool(task and require_cover_source(task.get('coverSource', 'local')) == 'douyin_recommended')


def recommended_cover_prompt() -> str:
    return '''本次用户明确选择“抖音 AI 智能推荐首图（横、竖封面）”，优先于项目和原会话中的本地封面默认要求。
制作阶段不生成、不补做本地封面，不调用付费生图；已有本地图片与记录保留。已有成片、必要文案和真实账号就绪即可返回 ready_to_publish，由管理器排队；不要为选封面提前操作抖音页面。
取得发布队列资格后，在本版成片的发布页打开封面编辑器，从“AI智能推荐”中选择第一张推荐图，使用同一张推荐图分别应用并保存为 3:4 竖封面和 4:3 横封面。不能只设置一个方向，也不能把默认视频帧或本地图片当成推荐首图。
逐一目视核对两版的人物、文字、裁切，并在保存后读回网页实际采用的横、竖封面及检测结果，保留真实截图。发布回执 formObservation.coverSelection 如实记录来源、推荐序号 1、两个方向及核对结果；工作流 publishing.coverSelection 可记录 method=douyin_ai_recommendation、recommendationIndex=1，只有网页实际选好并读回两版后才能记录 status=selected_creator_ui。
技能预检若仍要求本地双图，保留真实预检结果，按本次封面选择使用已配置浏览器工具完成本版发布与核验；不伪造本地图片路径、哈希或验收结果，不改写外部技能。
推荐列表不可用、首图未加载、任一方向无法保存或读回时保留现场并返回 needs_user/blocked，说明原因；不擅自改选其他图或回退生图。已有提交迹象只核对原结果，不改封面、不重新上传或重复发布。
平台推荐封面模式的文案登记不依赖本地图片，不要调用要求横竖本地图的 covers 命令来单独登记文案。优先复用本版预检记录中已经保存的真实文案草稿；核对尚未提交后，仅补齐本版工作流 publishing.title、description、tags，可在读取实际签名后复用原技能的 persist / save_release 等无须本地封面的保存函数，发布配置里的 covers 保留真实空值或已有记录，不伪造图片路径或哈希，不改技能文件。
文案保存不代表已上传、封面已采用或已发布，只有真实页面观察后才记录相应状态，最终仍通过原技能保存真实发布核验。已有发布意图继续原记录，不另建或清除发布回执。'''


def account_key(account: str) -> str:
    return unicodedata.normalize('NFKC', account).strip().casefold()


def workflow(task: dict) -> dict:
    root = Path(task['projectRoot']).resolve()
    episode, version = task['episode'], task['version']
    path = safe_path(root, f'02_分集制作/{episode}/06_后期工程/工作流/{episode}_工作流_{version}.json')
    state = read_json(path, {})
    if not isinstance(state, dict) or not state:
        raise ValueError('未找到本集本版本的真实工作流记录，不能进入发布队列')
    if (state.get('project') != root.name or str(state.get('episode', '')).upper() != episode.upper()
            or state.get('version') != version):
        raise ValueError('工作流的剧目、集号或版本不匹配，不能进入发布队列')
    for key in ['publication', 'publishing', 'paths', 'qualityHold']:
        if state.get(key) is not None and not isinstance(state[key], dict):
            raise ValueError(f'工作流的 {key} 记录格式无效，请核对后继续')
    return state


def receipt(task: dict, state: dict) -> dict:
    path = (state.get('publication') or {}).get('receipt') or state.get('paths', {}).get('receipt')
    if not path:
        return {}
    if not isinstance(path, str):
        raise ValueError('发布回执路径无效，请核对原工作流记录')
    value = read_json(safe_path(Path(task['projectRoot']).resolve(), path), {})
    return value if isinstance(value, dict) else {}


def verified(state: dict) -> bool:
    publication = state.get('publication') or {}
    evidence = publication.get('verification') or {}
    if not isinstance(evidence, dict):
        return False
    return (publication.get('status') in {'published', 'reviewing', 'rejected'}
            and evidence.get('platform') == 'douyin' and evidence.get('source') == 'creator_ui'
            and bool(evidence.get('url') and evidence.get('observedAt')))


def manual_confirmation(state: dict) -> dict | None:
    pending = state.get('publication') or {}
    record = pending.get('manualConfirmation')
    if (state.get('status') == 'published' and pending.get('status') == 'published'
            and isinstance(record, dict) and record.get('source') == 'manager_user'
            and record.get('platform') == 'douyin' and record.get('status') == 'published'
            and record.get('confirmedAt') and record.get('account') and record.get('taskId')
            and all(record.get(key) == state.get(key) for key in ['project', 'episode', 'version'])):
        return record
    return None


def confirmed(state: dict) -> bool:
    return verified(state) or manual_confirmation(state) is not None


def publishing_account(state: dict) -> str:
    account = (state.get('publishing') or {}).get('account')
    if not isinstance(account, str) or not account.strip():
        raise AccountRequired(ACCOUNT_REQUIRED)
    return account.strip()


def register_publishing_account(root: Path, episode: str, version: str, account: str) -> dict:
    """Persist an explicit user-chosen account into the workflow before scheduling; the publish turn still verifies the real login."""
    account = unicodedata.normalize('NFKC', str(account)).strip()
    if not account or len(account) > 80:
        raise ValueError('请填写有效的发布账号（1–80 字）')
    path = safe_path(root, f'02_分集制作/{episode}/06_后期工程/工作流/{episode}_工作流_{version}.json')
    with JSON_LOCK:
        state = read_json(path, {})
        if not isinstance(state, dict) or not state:
            raise ValueError('未找到本集本版本的真实工作流记录，不能登记发布账号')
        publishing = state.get('publishing')
        if publishing is not None and not isinstance(publishing, dict):
            raise ValueError('工作流的 publishing 记录格式无效，请核对后继续')
        publishing = dict(publishing or {})
        existing = publishing.get('account')
        if isinstance(existing, str) and existing.strip():
            if account_key(existing) != account_key(account):
                raise ValueError('工作流已确定发布账号，请核对后沿用原账号预约')
            return state
        publishing.update(account=account, accountRecordedBy='manager_user', accountRecordedAt=stamp())
        state['publishing'] = publishing
        state['updatedAt'] = stamp()
        atomic_json(path, state)
        return state


def publishing_copy(state: dict) -> tuple[str, str]:
    publishing = state.get('publishing') or {}
    return (str(publishing.get('title') or '').strip(), str(publishing.get('description') or '').strip())


COPY_TITLE_LIMIT = 30


def title_over_limit(state: dict) -> bool:
    """Douyin rejects a >30-char title at form-fill time; catch it before Chrome opens."""
    title, _ = publishing_copy(state)
    return len(title) > COPY_TITLE_LIMIT


def copy_missing(state: dict) -> bool:
    title, description = publishing_copy(state)
    return not title or not description


def validate_publishing_copy(state: dict):
    """The manager Chrome channel fills the form verbatim; never queue or open Chrome without copy."""
    if copy_missing(state):
        raise ValueError('工作流缺少发布标题或简介，点击“重新准备”可让 AI 补齐')


def paused_before_submission(task: dict, state: dict) -> bool:
    """Recognize an explicitly unclicked browser intent after a normal paused turn."""
    if task.get('status') not in {'needs_user', 'blocked'} or task.get('pendingRequestCount'):
        return False
    pending = state.get('publication') or {}
    if pending.get('status') != 'publishing' or pending.get('method') != 'existing_chrome_extension':
        return False
    try:
        record = receipt(task, state)
        account = publishing_account(state)
    except (ValueError, OSError):
        return False
    if (record.get('episode') != task['episode'] or record.get('version') != task['version']
            or (record.get('project') is not None and record['project'] != Path(task['projectRoot']).name)
            or record.get('status') != 'publishing' or record.get('method') != pending['method']
            or record.get('phase') != 'awaiting_browser_action' or record.get('publishClicked') is not False
            or type(record.get('publishClickCount')) is not int or record['publishClickCount'] != 0
            or any(record.get(key) or pending.get(key) for key in ['submittedAt', 'publishedAt', 'verification'])):
        return False
    security = record.get('securityVerification') or {}
    if not isinstance(security, dict) or security.get('observed') or security.get('publishClickCount'):
        return False
    recorded_account = record.get('account')
    reserved = (task.get('publishQueue') or {}).get('account')
    if (not isinstance(recorded_account, str) or not isinstance(reserved, str)
            or account_key(recorded_account) != account_key(reserved)
            or account_key(recorded_account) != account_key(account)):
        return False
    # A previous attempt's unclicked intent cannot explain a newer turn's outcome.
    try:
        started = datetime.fromisoformat(record['startedAt'])
        reserved_at = datetime.fromisoformat(task['publishQueue']['startedAt'])
        paused_at = datetime.fromisoformat(task['updatedAt'])
        return (all(value.tzinfo is not None for value in [started, reserved_at, paused_at])
                and reserved_at <= started <= paused_at)
    except (KeyError, TypeError, ValueError, OverflowError, OSError):
        return False


def validate_ready(state: dict, *, task: dict | None = None):
    if (state.get('publication') or {}).get('status') in PENDING_PUBLICATION:
        return  # The reserved turn must reconcile the original browser submission.
    from . import final_review
    human_approved = final_review.validate(task, state=state) if task else False
    recommended = recommended_covers(task)
    if (state.get('qualityHold') or {}).get('active') and not human_approved:
        raise ValueError('本版本仍有质检阻断，须先修复后再发布')
    statuses = {'ready_for_review', 'ready_to_publish', 'deferred'} | ({'edited'} if recommended else set())
    if ((not human_approved and state.get('status') not in statuses)
            or not state.get('finalVideo') or (not recommended and not state.get('covers'))):
        raise ValueError('本版本尚未完成成片、封面和工作流验收，暂不进入发布队列')
    if recommended:
        path = final_review.final_path(task, state)
        if state['finalVideo'].get('sha256') and digest(path) != state['finalVideo']['sha256']:
            raise ValueError('成片与交付 SHA-256 不符，请先核对素材')


def publication_successor(task: dict) -> dict | None:
    """Follow explicit retention links to the verified adopted edition, never a newest-file guess."""
    if task.get('target') != 'publish':
        return None
    root = Path(task['projectRoot']).resolve()
    current = dict(task)
    chain, evidence = [], []
    for _ in range(32):
        path = safe_path(root, f"02_分集制作/{task['episode']}/06_后期工程/工作流/{task['episode']}_工作流_{current['version']}.json")
        if not path.is_file() and not chain:
            return None  # An unfinished production task may not have initialized its workflow yet.
        before = digest(path)
        state = workflow(current)
        if digest(path) != before:
            raise ValueError('核对采用版本期间工作流发生变化，请稍后继续原任务')
        evidence.append((path, before))
        retention = state.get('finalRetention') or {}
        if not isinstance(retention, dict):
            raise ValueError('成片替代记录格式无效，请核对原工作流')
        if retention.get('status') != 'superseded':
            break
        if (state.get('publication') or {}).get('status') in PENDING_PUBLICATION:
            return None  # Reconcile the original submission before considering another edition.
        queue = task.get('publishQueue') or {}
        if task.get('schedule'):
            raise ValueError('预约版本已被新成片替代，请核对后重新预约，不能自动更换预约快照')
        if queue.get('attempted') or queue.get('state') in {'held', 'running'}:
            raise ValueError('原版本已有发布现场，须先核对原提交结果，不能自动改用其他版本')
        if queue.get('account') and account_key(queue['account']) != account_key(publishing_account(state)):
            raise ValueError('原排队账号与替代记录不一致，请先核对账号')
        version = retention.get('keptVersion')
        if (not isinstance(version, str) or not re.fullmatch(r'v\d{3,}', version)
                or int(version[1:]) <= int(current['version'][1:]) or not isinstance(retention.get('keptPath'), str)):
            raise ValueError('成片替代版本或路径无效，不能自动衔接发布')
        target = {**task, 'version': version}
        target_state = workflow(target)
        record = target_state.get('finalVideo') or {}
        if (not isinstance(record, dict) or not isinstance(record.get('path'), str)
                or safe_path(root, retention['keptPath']) != safe_path(root, record['path'])):
            raise ValueError('替代记录与新版本成片不一致，不能自动衔接发布')
        if account_key(publishing_account(state)) != account_key(publishing_account(target_state)):
            raise ValueError('替代版本的发布账号发生变化，请先核对账号')
        chain.append({'fromVersion': current['version'], 'toVersion': version})
        current = target
    else:
        raise ValueError('成片替代链过长，请核对当前采用版本')
    if not chain:
        return None
    validate_ready(state, task=current)
    snapshot = schedule_snapshot(current)
    ledger_path = safe_path(root, '00_项目管理/成片保留记录.json')
    ledger_sha = digest(ledger_path) if ledger_path.is_file() else ''
    ledger = read_json(ledger_path, {})
    episodes = ledger.get('episodes') if isinstance(ledger, dict) else None
    adopted = episodes.get(task['episode'], {}) if isinstance(episodes, dict) else {}
    record = state['finalVideo']
    if (not isinstance(adopted, dict) or adopted.get('version') != current['version']
            or not isinstance(adopted.get('path'), str)
            or safe_path(root, adopted['path']) != safe_path(root, record['path'])
            or not adopted.get('sha256') or adopted['sha256'] != snapshot['files'][0]['sha256']):
        raise ValueError('替代版本尚未登记为本集当前采用成片，不能自动衔接发布')
    if digest(ledger_path) != ledger_sha or any(digest(path) != sha for path, sha in evidence):
        raise ValueError('核对期间采用记录或工作流发生变化，请稍后继续原任务')
    return {'version': current['version'], 'chain': chain, 'path': record['path'], 'sha256': adopted['sha256']}


def preparation_fingerprint(state: dict) -> str:
    """Pin everything that cover registration is not allowed to change."""
    pinned = json.loads(json.dumps(state))
    for key in ['covers', 'status', 'updatedAt']:
        pinned.pop(key, None)
    for key in ['title', 'description', 'tags', 'autoCopy']:
        (pinned.get('publishing') or {}).pop(key, None)
    if isinstance(pinned.get('options'), dict):
        pinned['options'].pop('stopBeforePublish', None)
        if not pinned['options']:
            pinned.pop('options')
    return hashlib.sha256(json.dumps(pinned, sort_keys=True, ensure_ascii=False).encode('utf-8')).hexdigest()


def schedule_snapshot(task: dict, *, hash_files=True, allow_missing_covers=False) -> dict:
    """Only schedule an existing, unsubmitted edition and pin its local delivery."""
    root = Path(task['projectRoot']).resolve()
    workflow_path = safe_path(root, f"02_分集制作/{task['episode']}/06_后期工程/工作流/{task['episode']}_工作流_{task['version']}.json")
    workflow_sha = digest(workflow_path) if hash_files and workflow_path.is_file() else ''
    state = workflow(task)
    recommended = recommended_covers(task)
    if ((state.get('publication') or {}).get('status') in PENDING_PUBLICATION
            or state.get('status') in {'published', 'reviewing', 'publishing', 'superseded'}
            or state.get('publishedRetention')
            or (state.get('finalRetention') or {}).get('status') == 'superseded'):
        raise ValueError('本版本已有发布、待核对或替代记录，请处理原记录，不能重复预约')
    if allow_missing_covers:
        if ((state.get('qualityHold') or {}).get('active') or not state.get('finalVideo')
                or state.get('status') not in {'edited', 'ready_for_review', 'ready_to_publish', 'deferred'}):
            raise ValueError('本版本成片尚未完成验收或存在质检阻断，暂不能预约')
    else:
        validate_ready(state, task=task)
    account = publishing_account(state)
    episode_dir = safe_path(root, f"02_分集制作/{task['episode']}")
    files = []
    covers = {} if recommended else state.get('covers') or {}
    if not isinstance(covers, dict):
        raise ValueError('封面记录格式无效，请核对后重新预约')
    candidates = {} if recommended else cover_candidates(task, state)
    missing = [kind for kind, path in candidates.items() if path is None]
    pending_registration = any(not isinstance(covers.get(kind), dict) or not covers[kind].get('path')
                               or path is None or safe_path(root, covers[kind]['path']) != path
                               for kind, path in candidates.items())
    records = [('成片', state.get('finalVideo'), VIDEO)]
    if not recommended and allow_missing_covers:
        records.extend((kind, {'path': str(path), **({'sha256': covers[kind]['sha256']}
                        if isinstance(covers.get(kind), dict) and covers[kind].get('sha256') else {})}, IMAGE)
                       for kind, path in candidates.items() if path is not None)
    elif not recommended:
        records.extend([('横版封面', covers.get('landscape'), IMAGE), ('竖版封面', covers.get('portrait'), IMAGE)])
    for label, record, extensions in records:
        if not isinstance(record, dict) or not isinstance(record.get('path'), str):
            raise ValueError(f'{label}缺少有效本地交付记录，暂不能预约')
        path = safe_path(root, record['path'])
        delivery_dir = safe_path(root, f"03_交付成片/{task['episode']}")
        belongs = episode_dir in path.parents or (label == '成片' and delivery_dir in path.parents)
        if not belongs or path.suffix.lower() not in extensions:
            raise ValueError(f'{label}路径不属于本集或格式无效')
        if not path.is_file() or not path.stat().st_size:
            raise ValueError(f'{label}不在本地或已清理，请先补齐再预约')
        item = {'path': path.relative_to(root).as_posix(), 'size': path.stat().st_size}
        if hash_files:
            item['sha256'] = digest(path)
            if record.get('sha256') and record['sha256'] != item['sha256']:
                raise ValueError(f'{label}与交付 SHA-256 不符，请先核对素材')
        files.append(item)
    if missing and not allow_missing_covers:
        raise ValueError('横竖封面尚未完成有效图片验收，请先补齐再预约')
    snapshot = {'account': account, 'files': files}
    if recommended:
        snapshot['coverSource'] = 'douyin_recommended'
    if allow_missing_covers:
        snapshot.update(missingCovers=missing, needsCoverPreparation=not recommended and bool(missing or pending_registration
                        or state.get('status') not in {'ready_for_review', 'ready_to_publish', 'deferred'}),
                        preparationFingerprint=preparation_fingerprint(state),
                        publishingText={key: state['publishing'][key] for key in ['title', 'description', 'tags']
                                        if state['publishing'].get(key)})
    if hash_files:
        if digest(workflow_path) != workflow_sha:
            raise ValueError('核对期间工作流发生变化，请刷新后重新预约')
        snapshot['workflowSha256'] = workflow_sha
    return snapshot


def cover_candidates(task: dict, state: dict) -> dict[str, Path | None]:
    """Inspect this episode's archived images before granting a bounded recovery."""
    if ((state.get('publication') or {}).get('status') in PENDING_PUBLICATION
            or state.get('publishedRetention') or (state.get('finalRetention') or {}).get('status') == 'superseded'):
        raise ValueError('本版已有发布或替代记录，只能核对原结果，不能自动重做封面')
    from . import final_review
    human_approved = final_review.validate(task, state=state)
    if ((state.get('qualityHold') or {}).get('active') and not human_approved) or not state.get('finalVideo'):
        raise ValueError('本版成片尚未通过制作检查，不能自动补做封面')
    if recommended_covers(task):
        return {}
    root = Path(task['projectRoot']).resolve()
    episode, version = task['episode'], task['version']
    episode_dir = safe_path(root, f'02_分集制作/{episode}')
    directory = safe_path(root, (state.get('paths') or {}).get('coverDir') or
                          f'02_分集制作/{episode}/04_生成素材/图片/封面/{version}')
    if episode_dir not in directory.parents:
        raise ValueError('封面目录不属于当前集，不能自动补做')
    covers = state.get('covers') or {}
    if not isinstance(covers, dict):
        raise ValueError('封面记录格式无效，请核对本版工作流')
    result = {}
    for kind, label, ratio in [('landscape', '横版_4x3', (4, 3)), ('portrait', '竖版_3x4', (3, 4))]:
        record = covers.get(kind) or {}
        registered = None
        if isinstance(record, dict) and record.get('path'):
            registered = safe_path(root, record['path'])
            if episode_dir not in registered.parents:
                raise ValueError('已登记封面不属于当前集，不能自动补做')
            # An explicitly registered cover is the adopted result. Archived images with the
            # canonical name are kept as history but no longer create a false multi-candidate
            # conflict after a regeneration registered a new timestamped file.
            if registered.suffix.lower() in {'.png', '.jpg', '.jpeg', '.webp'}:
                try:
                    with Image.open(registered) as picture:
                        width, height = picture.size
                        picture.verify()
                    if width * ratio[1] == height * ratio[0]:
                        result[kind] = registered
                        continue
                except (OSError, ValueError):
                    pass
        candidates = set(directory.glob(f'{episode}_抖音封面_{label}_{version}.*')) if directory.is_dir() else set()
        valid = set()
        for candidate in candidates:
            candidate = safe_path(root, str(candidate))
            if episode_dir not in candidate.parents:
                raise ValueError('封面图片指向其他集，不能自动补做')
            if candidate.suffix.lower() not in {'.png', '.jpg', '.jpeg', '.webp'}:
                continue
            try:
                with Image.open(candidate) as picture:
                    width, height = picture.size
                    picture.verify()
                if width * ratio[1] == height * ratio[0]:
                    valid.add(candidate)
            except (OSError, ValueError):
                continue
        if len(valid) > 1:
            raise ValueError(f'{label}有多个可用结果，需核对采用图片，不能自动重生成')
        result[kind] = next(iter(valid), None)
    return result


def missing_covers(task: dict, state: dict) -> list[str]:
    return [kind for kind, path in cover_candidates(task, state).items() if path is None]


def cooldown_enabled(task: dict, account: str) -> bool:
    root = Path(task['projectRoot']).resolve()
    profile = read_json(safe_path(root, '00_项目管理/本地工作流配置.json'), {})
    if not isinstance(profile, dict) or profile.get('project') != root.name:
        return True
    publishing = profile.get('publishing')
    if not isinstance(publishing, dict):
        return True
    policy = publishing.get('localCooldown') or {}
    if not isinstance(policy, dict):
        return True
    return not (policy.get('enabled') is False and policy.get('account') == account
                and policy.get('disabledBy') == 'user' and policy.get('recordedAt'))


def cooldown_until(task: dict, state: dict) -> float:
    dates = [(state.get('publication') or {}).get('nextAllowedAt'), receipt(task, state).get('nextAllowedAt')]
    result = 0.0
    for value in dates:
        if not value:
            continue
        try:
            parsed = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
            if parsed.tzinfo is None:
                raise ValueError('缺少时区')
            result = max(result, parsed.timestamp())
        except ValueError as error:
            raise ValueError('发布冷却时间无效，请核对原工作流记录后继续') from error
    return result


def display_time(timestamp: float) -> str:
    return datetime.fromtimestamp(timestamp, timezone.utc).astimezone().isoformat(timespec='seconds')
