"""Delete only verified published manager sessions through Codex's own protocol."""
from __future__ import annotations

import os
from pathlib import Path

from . import publication
from .library import safe_path, stamp

MANAGER_ORIGINATOR = 'zly_drama_manager'
CACHE_FILES = ('stderr.log', 'result-schema.json', 'result.json', 'events.jsonl')


def published_session(task: dict) -> bool:
    if task.get('settings', {}).get('agentId', task.get('agentId', 'codex')) != 'codex':
        return False
    if task.get('target') != 'publish' or task.get('status') != 'completed' or not task.get('sessionId') or task.get('manualPublication'):
        return False
    try:
        state = publication.workflow(task)
    except (ValueError, OSError):
        return False
    return publication.verified(state) and not publication.manual_confirmation(state) and state['publication']['status'] == 'published'


class SessionCleanupMixin:
    def cleanup_session(self, task_id: str):
        """Retry cleanup or clean an older published task without starting an AI turn."""
        with self.changed:
            task = self.get(task_id)
            if task_id in self.workers or task_id in self.clients:
                raise FileExistsError('任务连接仍在运行或收尾，请稍后清理')
            if (task.get('sessionCleanup') or {}).get('state') == 'completed':
                return task
            if not published_session(task):
                raise ValueError('仅能清理已通过抖音创作者中心核验为已发布的完成任务；审核中或待核对的原会话需保留')
            self.workers.add(task_id)
        try:
            self._cleanup_publication_session(task)
            return self.get(task_id)
        finally:
            with self.changed:
                self.workers.discard(task_id)
                self.changed.notify_all()

    def _cleanup_publication_session(self, task: dict):
        if not published_session(task) or (task.get('sessionCleanup') or {}).get('state') == 'completed':
            return
        client = None
        cleanup = task.setdefault('sessionCleanup', {'sessionId': task['sessionId'], 'startedAt': stamp()})
        cleanup.update(state='running', lastError='')
        self._save(task)
        try:
            if cleanup['sessionId'] != task['sessionId']:
                raise ValueError('清理记录与原会话不匹配，已停止清理')
            if any(other['id'] != task['id'] and other.get('sessionId') == task['sessionId']
                   for other in self.list_tasks()):
                raise ValueError('原会话仍被其他任务引用，已停止清理')
            directory = safe_path(self.directory.resolve(), task['id'])
            if directory.parent != self.directory.resolve():
                raise ValueError('任务缓存目录越界，已停止清理')
            if not cleanup.get('deletedAt'):
                # No thread/start, thread/resume or turn/start: cleanup never invokes a model.
                with open(os.devnull, 'w', encoding='utf-8') as stderr:
                    client = self._session_cleanup_client(task, stderr)
                    client.request('initialize', {'clientInfo': {'name': MANAGER_ORIGINATOR,
                                   'title': 'ZLY 漫剧管理', 'version': '1.0.2'},
                                   'capabilities': {'experimentalApi': True}}, timeout=15)
                    client.send({'method': 'initialized', 'params': {}})
                    params = {'threadId': task['sessionId']}
                    try:
                        thread = client.request('thread/read', {**params, 'includeTurns': False}, timeout=15)['thread']
                    except RuntimeError as error:
                        # The process may have stopped after delete succeeded but before the local save.
                        if not (cleanup.get('deleteRequestedAt') and
                                str(error) in {f"thread not loaded: {task['sessionId']}",
                                               f"thread not found: {task['sessionId']}"}):
                            raise
                        try:
                            client.request('thread/delete', params, timeout=20)
                        except RuntimeError as delete_error:
                            if str(delete_error) != f"no rollout found for thread id {task['sessionId']}":
                                raise
                        thread = None
                    if thread is not None:
                        # Desktop-launched app-server can override clientInfo's originator.
                        # Pin the actual creator on new tasks; older manager tasks used either label.
                        originators = ({task['sessionOriginator']} if task.get('sessionOriginator') else
                                       {MANAGER_ORIGINATOR, 'Codex Desktop'})
                        if (thread.get('id') != task['sessionId'] or thread.get('originator') not in originators
                                or not thread.get('cwd') or Path(thread['cwd']).resolve() != Path(task['projectRoot']).resolve()
                                or thread.get('parentThreadId') or thread.get('ephemeral')):
                            raise ValueError('无法确认原会话由本管理器在本剧目录创建，已停止清理')
                        if (thread.get('status') or {}).get('type') not in {'idle', 'notLoaded'}:
                            raise ValueError('原 Codex 会话仍在运行或状态未知，请结束执行后重试清理')
                        if not cleanup.get('archivedAt'):
                            client.request('thread/archive', params, timeout=20)
                            cleanup['archivedAt'] = stamp()
                            self._save(task)
                        cleanup['deleteRequestedAt'] = stamp()
                        self._save(task)
                        client.request('thread/delete', params, timeout=20)
                    cleanup['deletedAt'] = stamp()
                    self._save(task)
            # Only these task-local execution caches are disposable. Keep task.json as the audit summary.
            for name in CACHE_FILES:
                safe_path(directory, name).unlink(missing_ok=True)
            cleanup.update(state='completed', completedAt=stamp(), lastError='')
            self._save(task)
            self._event(task['id'], '已核验抖音发布成功；Codex 会话已归档并永久删除，执行缓存已清理。任务摘要与发布回执保留。', 'status')
        except Exception as error:
            cleanup.update(state='failed', lastError=str(error))
            self._save(task)
            self._event(task['id'], '发布已完成，Codex 会话清理未完成；可重试清理，不会重新发布。', 'status')
        finally:
            if client is not None:
                try:
                    client.close()
                except (RuntimeError, OSError):
                    pass
