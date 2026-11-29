"""Recover an idle, writer-held publication without replaying an execution turn."""
from __future__ import annotations

from pathlib import Path

from . import final_review, publication
from .library import digest, safe_path, stamp


def completed_turn(client, session_id):
    turns = client.request('thread/turns/list', {
        'threadId': session_id, 'limit': 1, 'sortDirection': 'desc', 'itemsView': 'notLoaded'}, timeout=15)
    rows = turns.get('data') or []
    if not rows or not rows[0].get('id') or rows[0].get('status') != 'completed':
        raise ValueError('原回合尚未确认结束，暂不能恢复发布连接')
    return rows[0]['id']


class PublicationSessionMixin:
    def _validate_publication_session(self, task, client):
        record = task.get('publicationSessionRecovery') or {}
        if not record.get('sessionId') or record['sessionId'] != task['sessionId']:
            return
        source = record['sourceSessionId']
        thread = client.request('thread/read', {'threadId': source, 'includeTurns': False}, timeout=15)['thread']
        if ((thread.get('status') or {}).get('type') not in {'idle', 'notLoaded'}
                or completed_turn(client, source) != record['sourceTurnId']):
            raise ValueError('原会话出现新活动，已暂停以核对原发布结果，未向恢复会话提交执行回合')
        state = publication.workflow(task)
        if (state.get('publication') or {}).get('status') not in publication.PENDING_PUBLICATION:
            for item in (record.get('snapshot') or {}).get('files', []):
                path = safe_path(Path(task['projectRoot']).resolve(), item['path'])
                if not path.is_file() or path.stat().st_size != item['size'] or digest(path) != item['sha256']:
                    raise ValueError('恢复记录对应的交付文件发生变化，已暂停本版发布')

    def _recover_publication_session(self, task, client, parameters):
        if task.get('target') != 'publish' or task.get('phase') != 'publication':
            return None
        source = task['sessionId']
        previous = task.get('publicationSessionRecovery') or {}
        if previous.get('requestedAt'):
            raise RuntimeError('发布连接已恢复过一次，记录已保留；无法确认连接结果时不会重复创建或提交发布。')
        record = task['publicationSessionRecovery'] = {
            'state': 'checking', 'sourceSessionId': source, 'startedAt': stamp()}
        with self.changed:
            if task['id'] in self.cancelled:
                return None
            task.update(stage='正在恢复发布连接', message='正在核对原回合与发布记录，随后在本程序继续本版发布。')
            self._save(task)
            self._event(task['id'], task['message'], 'status')
        try:
            thread = client.request('thread/read', {'threadId': source, 'includeTurns': False}, timeout=15)['thread']
            originators = ({task['sessionOriginator']} if task.get('sessionOriginator') else
                           {'zly_drama_manager', 'Codex Desktop'})
            if (thread.get('id') != source or thread.get('originator') not in originators
                    or not thread.get('cwd') or Path(thread['cwd']).resolve() != Path(task['projectRoot']).resolve()
                    or thread.get('parentThreadId') or thread.get('ephemeral')):
                raise ValueError('无法确认原会话属于本任务的剧目，已保留记录并停止恢复')
            if (thread.get('status') or {}).get('type') not in {'idle', 'notLoaded'}:
                raise ValueError('原会话仍在执行或状态未知，暂不能恢复发布连接')
            if any(other['id'] != task['id'] and other.get('sessionId') == source for other in self.list_tasks()):
                raise ValueError('原会话仍被其他任务引用，暂不能恢复发布连接')

            # A separate app-server can report notLoaded while another writer is
            # executing. Verify persisted turn state as well as runtime metadata.
            anchor = completed_turn(client, source)
            state = publication.workflow(task)
            publication.validate_ready(state, task=task)
            if publication.account_key(publication.publishing_account(state)) != publication.account_key(task['publishQueue']['account']):
                raise ValueError('工作流账号与发布队列不一致，已停止恢复发布连接')
            snapshot = (publication.schedule_snapshot(task) if (state.get('publication') or {}).get('status') not in publication.PENDING_PUBLICATION
                        else {'workflowSha256': digest(final_review.workflow_path(task))})
            with self.changed:
                if task['id'] in self.cancelled:
                    record.update(state='cancelled', completedAt=stamp())
                    self._save(task)
                    return None
                record.update(state='creating', sourceTurnId=anchor, requestedAt=stamp(), snapshot=snapshot)
                self._save(task)  # Persist before the RPC: an uncertain fork is never replayed.
            response = client.request('thread/fork', {
                **parameters, 'threadId': source, 'lastTurnId': anchor,
                'excludeTurns': True, 'deferGoalContinuation': True}, timeout=120)
            restored = response.get('thread') or {}
            session_id = restored.get('id')
            if (not isinstance(session_id, str) or not session_id or session_id == source
                    or restored.get('forkedFromId') != source
                    or not restored.get('cwd') or Path(restored['cwd']).resolve() != Path(task['projectRoot']).resolve()
                    or restored.get('ephemeral') or restored.get('parentThreadId')
                    or (restored.get('status') or {}).get('type') != 'idle'):
                raise ValueError('发布恢复返回的会话信息不匹配，未提交执行回合')
            record.update(sessionId=session_id, state='ready', completedAt=stamp())
            # Keep the new ID even if cancellation arrives immediately after fork.
            # Continuing this task resumes this exact recovery, never forks again.
            task['sessionId'] = client.thread_id = session_id
            task['sessionOriginator'] = restored.get('originator') or task.get('sessionOriginator', '')
            self._save(task)
            if completed_turn(client, source) != anchor:
                raise ValueError('恢复期间原会话出现新回合，已暂停发布以核对原记录')
            current = (publication.schedule_snapshot(task) if 'files' in snapshot
                       else {'workflowSha256': digest(final_review.workflow_path(task))})
            if current != snapshot:
                raise ValueError('恢复期间本版工作流或交付文件发生变化，已暂停发布以核对原记录')
            with self.changed:
                if task['id'] in self.cancelled:
                    record.update(state='cancelled', completedAt=stamp())
                    self._save(task)
                    return None
            self._event(task['id'], '发布连接已恢复；原会话与历史结果保留，接下来先核对原发布状态，再继续同一集同一版。', 'status')
            return response
        except Exception as error:
            record.update(state='failed', completedAt=stamp(), lastError=str(error))
            recovery = task.get('sessionRecovery') or {}
            recovery.update(state='interrupted', completedAt=stamp(), lastError=str(error))
            recovery.pop('nextRetryAt', None)
            task['stage'] = '发布连接恢复未完成'
            self._save(task)
            raise
