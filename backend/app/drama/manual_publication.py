"""Explicit user confirmation of a publication completed outside the AI task."""
from __future__ import annotations

import uuid
from pathlib import Path
from urllib.parse import urlsplit

from . import manager_publications, publication
from .final_review import workflow_path
from .library import JSON_LOCK, atomic_json, digest, safe_path, stamp

# Records that may be voided by the user after they removed the work on the platform
# (or confirmed it never went live): voiding frees the account for a fresh publish.
DISCARDABLE_RECORD_STATUSES = {'publishing', 'submitted', 'needs_check', 'reviewing'}


class ManualPublicationMixin:
    def _complete_manual_publication(self, task: dict, state: dict):
        if task.get('managerTargetAccount'):
            entry = manager_publications.entry_for_task(task, state)
            record = entry.get('manualConfirmation') if entry else None
            # Runner recovery passes a scoped publication view (with the account entry
            # projected into `publication`) rather than the raw workflow.
            if not record and not state.get('managerPublications'):
                record = publication.manual_confirmation(state)
            account = (record or {}).get('account') or manager_publications.account_for_task(task, state)
        else:
            record = publication.manual_confirmation(state)
            account = (record or {}).get('account') if record else ''
        if not record:
            raise ValueError('未找到本集本版本的人工发布确认记录')
        queue = task.setdefault('publishQueue', {'account': account})
        queue.setdefault('account', account)
        queue['state'] = 'done'
        for key in ['waitingFor', 'notBefore', 'position', 'releaseReason', 'releasedAt']:
            queue.pop(key, None)
        task.update(status='completed', phase='publication', stage='人工标记已发布',
                    pendingRequestCount=0, manualPublication=dict(record),
                    message='已由你确认本集本版本发布完成，已释放发布队列，后续发布可继续。原会话与发布记录已保留。')

    def mark_published(self, task_id: str, version: str, expected_updated_at: str, url: str = '', note: str = ''):
        url, note = url.strip(), note.strip()
        if len(url) > 2048 or len(note) > 2000:
            raise ValueError('作品链接或备注过长')
        if url:
            parsed = urlsplit(url)
            if (parsed.scheme not in {'http', 'https'} or not parsed.hostname or parsed.username
                    or parsed.password or any(char.isspace() for char in url)):
                raise ValueError('请填写有效的 http 或 https 作品链接，或留空')
        with self.changed, self.library.lock, JSON_LOCK:
            task = self.get(task_id)
            if task.get('target') != 'publish' or not (task.get('phase') == 'publication' or task.get('publishQueue')):
                raise ValueError('仅能手动标记已经进入发布阶段的发布任务')
            if task['version'] != version:
                raise FileExistsError('任务版本已变化，请刷新后核对要标记的版本')
            tasks = self.list_tasks()
            active = {'starting', 'running', 'waiting_for_input', 'stopping', 'queued_for_publish'}
            for other in tasks:
                same_episode = (other.get('projectRoot') == task['projectRoot']
                                and other.get('episode') == task['episode'])
                same_session = (task.get('sessionId') and other.get('sessionId') == task['sessionId']
                                and other.get('settings', {}).get('agentId', 'codex') == task.get('settings', {}).get('agentId', 'codex'))
                if ((other['id'] == task_id or same_episode or same_session)
                        and (other['id'] in self.workers or other['id'] in self.clients or other.get('status') in active)):
                    raise FileExistsError('AI 执行或连接仍在运行，请先停止任务并等待收尾，再手动标记已发布')
            if task.get('sessionCleanup'):
                raise ValueError('本任务已进入发布会话清理，请查看原发布结果')
            root, episode_root = self.library.episode_root(task['projectId'], task['episode'])
            if root.resolve() != Path(task['projectRoot']).resolve():
                raise ValueError('任务与当前剧目目录不一致，请重新连接原工作区')
            path = workflow_path(task)
            if episode_root not in path.parents:
                raise ValueError('工作流路径不属于本集')
            original_sha = digest(path)
            state = publication.workflow(task)
            scoped = bool(task.get('managerTargetAccount'))
            existing_entry = manager_publications.entry_for_task(task, state) if scoped else {}
            if scoped and existing_entry and existing_entry.get('taskId') != task['id']:
                raise ValueError('该账号已有其他任务的发布记录，不能覆盖原账号结果')
            existing = (existing_entry.get('manualConfirmation') if scoped else publication.manual_confirmation(state)) or {}
            if (existing and task.get('manualPublication') == existing
                    and task.get('status') == 'completed' and (task.get('publishQueue') or {}).get('state') == 'done'):
                return task
            if not existing:
                if task.get('updatedAt') != expected_updated_at:
                    raise FileExistsError('任务状态已变化，请刷新后重新核对')
                if scoped:
                    manager_publications.validate_review(task, state)
                    account = manager_publications.account_for_task(task, state)
                else:
                    if state.get('status') == 'superseded' or (state.get('finalRetention') or {}).get('status') == 'superseded':
                        raise ValueError('本版本已被替代，请核对实际发布的版本')
                    account = publication.publishing_account(state)
                reserved = (task.get('publishQueue') or {}).get('account')
                if reserved and publication.account_key(reserved) != publication.account_key(account):
                    raise ValueError('任务发布账号与工作流不一致，请先核对账号')
                suffix = f"_{manager_publications.account_receipt_key(account)}" if scoped else ''
                receipt = safe_path(root, f"02_分集制作/{task['episode']}/07_质检/抖音发布/"
                                    f"{task['episode']}_人工确认发布_{version}{suffix}_{uuid.uuid4().hex}.json")
                if episode_root not in receipt.parents:
                    raise ValueError('人工确认回执路径不属于本集')
                previous_publication = (existing_entry.get('status') if scoped
                                        else (state.get('publication') or {}).get('status'))
                record = {'source': 'manager_user', 'platform': 'douyin', 'status': 'published',
                          'project': root.name, 'episode': task['episode'], 'version': version,
                          'taskId': task_id, 'account': account, 'confirmedAt': stamp(), 'url': url, 'note': note,
                          'receipt': receipt.relative_to(root).as_posix(),
                          'previousStatus': {'task': task['status'], 'workflow': state.get('status'),
                                             'publication': previous_publication}}
                if digest(path) != original_sha:
                    raise FileExistsError('工作流已变化，请刷新后重新核对')
                # Keep the original automatic receipt and verification, including failed evidence.
                atomic_json(receipt, record)
                if digest(path) != original_sha:
                    raise FileExistsError('工作流已变化，请刷新后重新核对')
                if scoped:
                    latest = publication.workflow(task)
                    manager_publications.save_result(task, latest, {
                        'status': 'published', 'method': 'manager_user',
                        'manualConfirmation': record, 'confirmedAt': record['confirmedAt'],
                        'url': record['url'], 'note': record['note'],
                    })
                    state = latest
                else:
                    state['publication'] = {**(state.get('publication') or {}), 'status': 'published', 'manualConfirmation': record}
                    state.update(status='published', updatedAt=record['confirmedAt'])
                atomic_json(path, state)
            self._complete_manual_publication(task, state)
            self._save(task)
            self._reconcile_publication_holders(self.list_tasks())
            self._event(task_id, '用户手动确认本集本版本已发布，发布队列已释放；作品链接与备注记录在人工确认回执中。', 'status')
            self.changed.notify_all()
            return task

    def discard_publication(self, task_id: str, version: str, expected_updated_at: str, note: str = ''):
        """Void a pending publication record after the user removed the work on the platform.

        The original automatic receipt is kept; a voiding receipt records who/when/why.
        A voided record no longer occupies the account, so the same version can be
        published again to the same account.
        """
        note = str(note or '').strip()
        if len(note) > 2000:
            raise ValueError('备注过长')
        with self.changed, self.library.lock, JSON_LOCK:
            task = self.get(task_id)
            if task.get('target') != 'publish' or not (task.get('phase') == 'publication' or task.get('publishQueue')):
                raise ValueError('仅能作废已进入发布阶段的发布任务')
            if task['version'] != version:
                raise FileExistsError('任务版本已变化，请刷新后核对要作废的版本')
            if task['id'] in self.workers or task['id'] in self.clients:
                raise FileExistsError('发布任务仍在运行，请等待收尾后再作废记录')
            active = {'starting', 'running', 'waiting_for_input', 'stopping', 'queued_for_publish'}
            if task.get('status') in active:
                raise FileExistsError('发布任务仍在运行或排队，请等待收尾或先停止任务')
            root, episode_root = self.library.episode_root(task['projectId'], task['episode'])
            if root.resolve() != Path(task['projectRoot']).resolve():
                raise ValueError('任务与当前剧目目录不一致，请重新连接原工作区')
            path = workflow_path(task)
            if episode_root not in path.parents:
                raise ValueError('工作流路径不属于本集')
            state = publication.workflow(task)
            scoped = bool(task.get('managerTargetAccount'))
            if scoped:
                entry = manager_publications.entry_for_task(task, state)
                record_status = (entry or {}).get('status')
                account = (entry or {}).get('account') or manager_publications.account_for_task(task, state)
            else:
                primary = state.get('publication') or {}
                record_status = primary.get('status')
                account = str(primary.get('account') or '').strip() or publication.publishing_account(state)
            if record_status not in DISCARDABLE_RECORD_STATUSES:
                raise ValueError('只有发布中/待核对/审核中的记录才能作废；已发布记录请先在平台核对作品状态')
            if task.get('updatedAt') != expected_updated_at:
                raise FileExistsError('任务状态已变化，请刷新后重新核对')
            suffix = f"_{manager_publications.account_receipt_key(account)}" if scoped else ''
            receipt = safe_path(root, f"02_分集制作/{task['episode']}/07_质检/抖音发布/"
                                f"{task['episode']}_发布记录作废_{version}{suffix}_{uuid.uuid4().hex}.json")
            if episode_root not in receipt.parents:
                raise ValueError('作废回执路径不属于本集')
            record = {'source': 'manager_user', 'platform': 'douyin', 'status': 'cancelled',
                      'project': root.name, 'episode': task['episode'], 'version': version,
                      'taskId': task_id, 'account': account, 'discardedAt': stamp(),
                      'originalStatus': record_status, 'note': note,
                      'receipt': receipt.relative_to(root).as_posix()}
            atomic_json(receipt, record)
            if scoped:
                latest = publication.workflow(task)
                manager_publications.save_result(task, latest, {
                    'status': 'cancelled', 'method': 'manager_user',
                    'discardedAt': record['discardedAt'], 'discardNote': note,
                    'discardReceipt': record['receipt'],
                })
                # A workflow-level reviewing/publishing status keeps synthesizing an account-bound
                # primary record; downgrade it so the freed account stays publishable.
                if latest.get('status') in {'publishing', 'reviewing'}:
                    latest['status'] = 'ready_to_publish'
                    latest['updatedAt'] = record['discardedAt']
                state = latest
            else:
                primary = state.get('publication') or {}
                state['publication'] = {**primary, 'status': 'cancelled', 'account': account,
                                        'discardedAt': record['discardedAt'], 'discardNote': note,
                                        'discardReceipt': record['receipt']}
                state.update(status='ready_to_publish', updatedAt=record['discardedAt'])
            atomic_json(path, state)
            queue = task.setdefault('publishQueue', {})
            queue.update(state='done', attempted=True)
            for key in ['waitingFor', 'notBefore', 'position', 'releaseReason', 'releasedAt']:
                queue.pop(key, None)
            task.update(status='completed', phase='publication', stage='发布记录已作废',
                        pendingRequestCount=0,
                        message=f'已作废账号「{account}」的本条发布记录（平台作品已删除或未实际发布）。'
                                f'原回执与作废回执已保留，该账号现在可以重新发布本版成片。')
            self._save(task)
            self._reconcile_publication_holders(self.list_tasks())
            self._event(task_id, task['message'], 'status')
            self.changed.notify_all()
            return task
