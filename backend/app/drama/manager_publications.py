"""Account-specific submissions for a reviewed final with an existing workflow."""
from __future__ import annotations

import hashlib
import unicodedata
from pathlib import Path

from . import publication
from .library import JSON_LOCK, atomic_json, stamp


def requested_account(account: str) -> str:
    name = unicodedata.normalize('NFKC', str(account or '')).strip()
    if not name or len(name) > 80:
        raise ValueError('请填写有效的抖音发布账号（1–80 字）')
    return name


def account_receipt_key(account: str) -> str:
    return hashlib.sha256(publication.account_key(account).encode('utf-8')).hexdigest()[:24]


def account_for_task(task: dict, state: dict) -> str:
    account = task.get('managerTargetAccount') or publication.publishing_account(state)
    queued = (task.get('publishQueue') or {}).get('account')
    if queued and publication.account_key(queued) != publication.account_key(account):
        raise ValueError('发布队列账号与任务指定账号不一致')
    return account


def _is_submission(record: dict) -> bool:
    if record.get('status') == 'cancelled':
        return False  # 用户作废（平台已删除/未发布成功）后不再占用账号，也不作为发布证据保护本地成片
    return (record.get('status') in publication.PENDING_PUBLICATION
            or bool(record.get('clickAttemptedAt') or record.get('publishClickCount')))


def _primary(state: dict, task: dict | None = None) -> dict:
    primary = state.get('publication') or {}
    status = primary.get('status')
    if not _is_submission(primary):
        if state.get('status') in {'publishing', 'reviewing', 'published'}:
            status = state['status']
        elif state.get('publishedRetention'):
            status = 'published'
        else:
            return {}
    receipt = publication.receipt(task, state) if task else {}
    manual = primary.get('manualConfirmation') or {}
    account = (manual.get('account') or receipt.get('account') or primary.get('account')
               or (state.get('publishing') or {}).get('account') or '')
    return {**primary, 'account': str(account).strip(), 'status': status or 'needs_check',
            'accountIdentity': primary.get('accountIdentity') or receipt.get('accountIdentity'),
            'taskId': manual.get('taskId') or primary.get('taskId'),
            'confirmedAt': manual.get('confirmedAt') or primary.get('confirmedAt'),
            'url': manual.get('url') or primary.get('url')}


def _accounts(state: dict) -> dict:
    records = state.get('managerPublications')
    if records is None:
        return {}
    if not isinstance(records, dict) or any(not isinstance(value, dict) for value in records.values()):
        raise ValueError('分账号发布记录格式无效，请核对原记录')
    return records


def has_scoped_publication(state: dict, *, pending_only: bool = False) -> bool:
    try:
        return any(_is_submission(record) and (not pending_only or record.get('status') not in {'published', 'rejected'})
                   for record in _accounts(state).values())
    except ValueError:
        return True  # Unknown publication evidence must protect the local final.


def summaries(state: dict) -> list[dict]:
    try:
        records = [_primary(state), *_accounts(state).values()]
    except ValueError:
        return []
    return [{key: record[key] for key in ('account', 'status', 'confirmedAt', 'taskId', 'url') if record.get(key)}
            for record in records if _is_submission(record)]


def assert_reviewable(state: dict):
    from .final_review import REVIEWABLE_STATUSES

    if state.get('status') == 'superseded' or (state.get('finalRetention') or {}).get('status') == 'superseded':
        raise ValueError('本版成片已被替代，请选择当前采用的成片')
    if state.get('status') not in REVIEWABLE_STATUSES | {'publishing', 'reviewing', 'published', 'rejected'}:
        raise ValueError('本版尚未完成制作，暂不能使用管理器发布')
    records = [_primary(state), *_accounts(state).values()]
    if any(_is_submission(record) and not record.get('account') for record in records):
        raise ValueError('本版已有无法确认所属账号的发布记录，请先核对原回执')


def validate_review(task: dict, state: dict):
    from . import final_review

    assert_reviewable(state)
    review = task.get('reviewedFinal') or {}
    if (not review or not final_review.review_matches(Path(task['projectRoot']), state, hash_files=True)
            or any(state['humanReview'].get(key) != review.get(key)
                   for key in ('version', 'path', 'sha256', 'reviewedAt'))):
        raise ValueError('已审成片发生变化，请回到成片页核对')


def _identity_matches(record: dict, identity: dict) -> bool:
    observed = record.get('accountIdentity') or {}
    if not isinstance(observed, dict):
        observed = {}
    observed = observed.get('identity') or observed
    if isinstance(observed, dict) and any(observed.get(key) and observed[key] == identity.get(key)
                                         for key in ('uid', 'sec_uid')):
        return True
    labels = {publication.account_key(str(identity[key])) for key in
              ('uid', 'sec_uid', 'unique_id', 'nickname', 'nick_name') if identity.get(key)}
    return publication.account_key(str(record.get('account') or '')) in labels


def assert_can_publish(task: dict, state: dict, *, identity: dict | None = None):
    account = account_for_task(task, state)
    records = list(_accounts(state).values())
    if task.get('managerTargetAccount'):
        records.append(_primary(state, task))
    for record in records:
        if not _is_submission(record):
            continue
        if not record.get('account'):
            raise ValueError('本版已有无法确认所属账号的发布记录，请先核对原回执')
        if (publication.account_key(str(record['account'])) == publication.account_key(account)
                or (identity and _identity_matches(record, identity))):
            raise ValueError(f'账号「{record["account"]}」已有本版发布或待核对记录，不能重复提交')


def entry_for_task(task: dict, state: dict) -> dict:
    account = task.get('managerTargetAccount')
    if not account:
        return state.get('publication') or {}
    return _accounts(state).get(account_receipt_key(account), {})


def publication_view(task: dict, state: dict) -> dict:
    if not task.get('managerTargetAccount'):
        return state
    entry = entry_for_task(task, state)
    paths = {key: value for key, value in (state.get('paths') or {}).items() if key != 'receipt'}
    return {**state, 'publication': entry, 'status': entry.get('status'), 'paths': paths}


def save_result(task: dict, state: dict, facts: dict):
    account = account_for_task(task, state)
    key = account_receipt_key(account)
    records = _accounts(state)
    existing = records.get(key) or {}
    if existing and (existing.get('taskId') != task['id']
                     or publication.account_key(str(existing.get('account') or '')) != publication.account_key(account)):
        raise ValueError('该账号已有其他任务的发布记录')
    state['managerPublications'] = {**records, key: {**existing, **facts, 'account': account, 'taskId': task['id']}}
    state['updatedAt'] = stamp()


def record_attempt(task: dict, state: dict, preparation: dict):
    from .final_review import workflow_path

    with JSON_LOCK:
        latest = publication.workflow(task)
        validate_review(task, latest)
        prepared_video = state.get('finalVideo') or {}
        if any(latest['finalVideo'].get(key) != prepared_video.get(key) for key in ('path', 'sha256')):
            raise ValueError('核对期间成片交付记录已变化，请重新准备')
        identity = preparation.get('accountIdentity') or {}
        assert_can_publish(task, latest, identity=identity.get('identity'))
        save_result(task, latest, {'status': 'publishing', 'method': 'manager_chrome_cdp',
                                  'clickAttemptedAt': preparation['clickAttemptedAt'],
                                  'accountIdentity': identity, 'preparationPath': preparation['preparationPath']})
        atomic_json(workflow_path(task), latest)
