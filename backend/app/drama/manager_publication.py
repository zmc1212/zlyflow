"""Manager-owned Chrome publication: prepare, explicit confirm, abandon."""
from __future__ import annotations

import threading
import time
import uuid
from pathlib import Path

from . import (browser_channel, collection_copy, cover_generation, cover_image, final_review,
               manager_publications, project_cover, publication, publish_copy)
from .library import atomic_json, digest, read_json, safe_path, stamp
from .scheduling import SCHEDULE_WAITING

ACTIVE_MANAGER_STATUSES = {'starting', 'needs_user', 'blocked', 'interrupted', 'failed', 'queued_for_publish'}
# Statuses where an executor turn is still in flight; mirrors runner.ACTIVE without a circular import.
RUNNING_STATUSES = {'starting', 'running', 'waiting_for_input', 'stopping', 'queued_for_publish'}


def _after_prepare_message(task: dict) -> str:
    return ('准备完成后按原授权自动点击发布一次并核验。' if task.get('autoPublish')
            else '准备完成后等待你确认发布。')


class ManagerPublicationMixin:
    def browser_channel_status(self, account: str = ''):
        return browser_channel.status(self.library.data_dir, account)

    def launch_browser_channel(self, account: str = ''):
        return browser_channel.launch(self.library.data_dir, account)

    def _cover_image_credential_key(self):
        from ..local_credential_key import ensure_local_credential_key
        return ensure_local_credential_key(self.library.data_dir / 'credential.key')

    def cover_image_config(self) -> dict:
        return cover_image.normalize((self.library.config.get('ai', {}) or {}).get('coverImage') or {})

    def cover_models(self, payload: dict):
        return cover_image.list_models(
            self.cover_image_config(), self._cover_image_credential_key(),
            provider=str(payload.get('provider') or ''),
            base_url=str(payload.get('baseUrl') or ''),
            api_key=str(payload.get('apiKey') or ''))

    def cover_context(self, project_id: str, episode: str, script_id: str = '', version: str = ''):
        return cover_generation.cover_context(self.library, self, project_id, episode,
                                              script_id=script_id, version=version)

    def project_cover_context(self, project_id: str, script_id: str = ''):
        return project_cover.context(self.library, self, project_id, script_id=script_id)

    def generate_project_cover(self, project_id: str, payload: dict):
        return project_cover.generate(self.library, self, project_id, payload)

    def collection_copy_context(self, project_id: str):
        """Read-only draft of the project's Douyin collection description."""
        return collection_copy.context(self.library, project_id)

    def generate_collection_copy(self, project_id: str, payload: dict):
        """Rebuild the collection description from local copy; nothing is written."""
        return collection_copy.generate(self.library, project_id, payload)

    def generate_cover(self, project_id: str, episode: str, payload: dict):
        return cover_generation.generate(self.library, self, project_id, episode, payload)

    def _manager_cover_fallback(self, task: dict):
        """Return a callable that renders OpenAI covers into the episode dir, or None when off.

        The browser channel only invokes this after Douyin's own AI recommendation times
        out, so a disabled or unconfigured fallback keeps the original hard-fail behaviour.
        """
        config = self.cover_image_config()
        available, _ = cover_image.availability(config, self._cover_image_credential_key())
        if not available:
            return None

        def fallback(episode_dir):
            # The channel invokes this while _manager_prepare_work still holds browser_lock.
            # The OpenAI round-trips are pure HTTP and must not occupy the single browser
            # slot, or a cover timeout would block every other episode for minutes. Release
            # the (re-entrant) lock for the slow generation and reacquire it before the
            # channel resumes uploading, so other episodes can publish in the meantime.
            self.browser_lock.release()
            try:
                return cover_image.generate_pair(
                    config, self._cover_image_credential_key(), episode_dir,
                    task['episode'], task['version'], digest_fn=digest, stamp_fn=stamp)
            finally:
                self.browser_lock.acquire()
        return fallback

    def _manager_task(self, task_id: str) -> dict:
        task = self.get(task_id)
        if task.get('publishChannel') != 'manager':
            raise ValueError('该任务不是管理器浏览器发布任务')
        return task

    def _manager_preparation(self, task: dict) -> dict:
        record = task.get('browserPreparation') or {}
        path = record.get('preparationPath')
        if path:
            try:
                current = read_json(safe_path(Path(task['projectRoot']).resolve(), path), {})
                if current:
                    return current
            except (OSError, ValueError):
                pass
        return browser_channel.latest_preparation(task)

    def _manager_has_click(self, preparation: dict) -> bool:
        return bool(preparation.get('clickAttemptedAt') or preparation.get('publishClickCount')
                    or preparation.get('state') in {'publishing', 'unverified'})

    def _manager_launch(self, task_id: str, kind: str):
        self.workers.add(task_id)
        target = {'prepare': self._manager_prepare_work, 'publish': self._manager_publish_work,
                  'copy_fill': self._manager_copy_fill_work}[kind]

        def work():
            try:
                target(task_id)
            finally:
                with self.changed:
                    self.workers.discard(task_id)
                    self.cancelled.discard(task_id)
                    self.changed.notify_all()
        try:
            threading.Thread(target=work, daemon=True).start()
        except Exception:
            self.workers.discard(task_id)
            task = self.get(task_id)
            task.update(status='failed', stage='无法启动管理器发布线程',
                        message='无法启动管理器浏览器工作线程，请稍后重试。')
            self._save(task)
            raise

    def _start_manager_publish(self, task: dict, *, auto_publish: bool, account: str) -> bool:
        """Shared entry into the manager Chrome channel for new finals and scheduled or rescue starts.

        Callers hold self.lock; queue placement, task fields, and the prepare worker live here so
        every channel keeps one identical occupation verdict.
        """
        current = browser_channel.status(self.library.data_dir)
        if not current['chromeReady']:
            return False
        tasks = self.list_tasks()
        order = max((item.get('publishQueue', {}).get('order', 0) for item in tasks), default=0) + 1
        occupied = any(item['id'] != task['id'] and (self._holds_publication_channel(item)
                                                     or item.get('status') == 'queued_for_publish')
                       for item in tasks)
        queue = {'account': account, 'order': order, 'queuedAt': stamp(), 'attempted': False,
                 'state': 'queued' if occupied else 'held'}
        task['publishChannel'] = 'manager'
        task['autoPublish'] = bool(auto_publish)
        task['coverSource'] = 'douyin_recommended'
        task['phase'] = 'publication'
        task['publishQueue'] = queue
        task['instruction'] = ('管理器 Chrome 定时发布：上传成片、填写文案、应用抖音 AI 智能推荐首图，'
                               '按预约授权自动点击发布一次并核验。' if auto_publish else
                               '管理器 Chrome 发布通道：上传成片、填写工作流文案，'
                               '使用抖音 AI 智能推荐首张封面设置横竖封面，停在发布按钮前等待用户确认。')
        try:
            state = publication.workflow(task)
        except (ValueError, OSError):
            state = {}
        review = state.get('humanReview') or {}
        if (review.get('version') == task.get('version') and review.get('source') == 'manager_user'
                and not task.get('reviewedFinal')):
            task['reviewedFinal'] = dict(review)
        if auto_publish:
            scheduled = bool(task.get('schedule'))
            stage = '定时管理器发布' if scheduled else '管理器自动发布'
            if queue['state'] == 'held':
                message = ('已到预约时间，管理器正在发布页自动准备；准备完成后将按预约授权自动点击发布一次并核验。'
                           if scheduled else
                           '管理器正在自动准备发布页：上传成片、填写文案并应用抖音 AI 智能推荐首图；'
                           '准备完成后自动点击发布一次并核验。')
            else:
                message = '已到预约时间，管理器发布已排队；轮到后自动准备并自动点击发布。'
        else:
            stage = '准备管理器发布' if queue['state'] == 'held' else '等待发布队列'
            message = ('管理器正在打开发布页：上传成片、填写文案并应用 AI 推荐封面；不会点击发布。'
                       if queue['state'] == 'held' else '管理器发布已排队；管理器一空闲就自动准备本集，不会自动点击发布。')
        task.update(status='starting', stage=stage, message=message, pendingRequestCount=0)
        self._save(task)
        self._event(task['id'], task['message'], 'status')
        # Full-auto manager publish: when the workflow still lacks copy, do NOT dead-end with a
        # blocking error. Register it with one local Agent turn first; the copy-fill worker then
        # re-prepares and, under auto_publish, clicks publish once. No Chrome opens during fill.
        if bool(state) and publication.copy_missing(state):
            if self._begin_manager_copy_fill(task):
                return True
            task.update(status='blocked', stage='等待补齐发布文案', pendingRequestCount=0, copyFillAvailable=True,
                        message='本集工作流缺少发布标题或简介，自动补齐需要本机 Agent 与 local-drama-workflow 技能；'
                                '请先在 AI 设置中配置，再点“重新准备”。')
            self._save(task)
            self._event(task['id'], task['message'], 'status')
            self.changed.notify_all()
            return True
        self._manager_launch(task['id'], 'prepare')
        self.changed.notify_all()
        return True

    def _begin_manager_copy_fill(self, task: dict) -> bool:
        """Register missing publishing copy with one local Agent turn before the manager publish.

        Returns False when no local Agent is ready, so the caller blocks with guidance instead of
        opening Chrome. On success the copy-fill worker re-prepares and, when the task carries
        autoPublish, clicks publish once. Caller holds self.lock; no browser is opened here.
        """
        settings = self.settings(task.get('agentId') or task.get('settings', {}).get('agentId') or 'codex')
        if not settings['ready']:
            return False
        if task.get('settings', {}).get('model'):
            settings['model'] = task['settings']['model']
        task['settings'] = settings
        task.pop('copyFillAvailable', None)
        task.update(status='starting', stage='AI 补齐发布文案', pendingRequestCount=0,
                    copyFill={'state': 'running', 'startedAt': stamp()},
                    message='本集缺少发布标题或简介，AI 正在按剧本与项目规范补齐。补齐后自动准备发布页。'
                            + _after_prepare_message(task))
        atomic_json(self.directory / task['id'] / 'result-schema.json', {
            'type': 'object', 'additionalProperties': False,
            'properties': {'status': {'type': 'string', 'enum': ['completed', 'needs_user', 'blocked', 'failed']},
                           'summary': {'type': 'string'}, 'stage': {'type': 'string'}},
            'required': ['status', 'summary', 'stage']})
        self._save(task)
        self._event(task['id'], task['message'], 'status')
        self._manager_launch(task['id'], 'copy_fill')
        self.changed.notify_all()
        return True

    def use_manager_publication(self, task_id: str, expected_updated_at: str):
        """Rescue a stalled agent publication by switching this same task onto the manager Chrome."""
        with self.lock, self.library.lock:
            task = self.get(task_id)
            if task.get('publishChannel') == 'manager':
                raise ValueError('该任务已在使用管理器 Chrome 发布通道')
            if task.get('target') != 'publish' or task.get('manualPublication') or task.get('sessionCleanup'):
                raise ValueError('只有发布任务可以改用管理器 Chrome 通道')
            if task.get('status') in RUNNING_STATUSES or task_id in self.clients or task_id in self.workers:
                raise FileExistsError('任务正在运行或收尾，请等待当前回合结束后再改用管理器通道')
            if task.get('status') == SCHEDULE_WAITING:
                raise ValueError('预约尚未到点，请等待定时分发或使用管理器发布入口')
            if task.get('status') == 'schedule_cancelled':
                raise ValueError('预约已取消，请重新预约或到成片页发起管理器发布')
            queue = task.get('publishQueue') or {}
            # `attempted` is set the moment an agent publication turn starts, so a browser_connection
            # stall carries it even though the executor never opened Chrome and submitted nothing. Only
            # block the switch when the durable workflow actually shows a submission or a manager click.
            if queue.get('attempted') and not self._turn_proved_no_submission(task):
                raise ValueError('原会话已有发布提交迹象，请先继续原会话核对结果，不能改用管理器通道')
            if task.get('updatedAt') != expected_updated_at:
                raise FileExistsError('任务状态已变化，请刷新后重新操作')
            state = publication.workflow(task)
            final_review.assert_reviewable(state)
            publication.validate_ready(state, task=task)
            # Missing copy is handled inside _start_manager_publish (auto fill-copy chain), so a
            # stalled rescue no longer dead-ends on a blocking copy error.
            if publication.confirmed(state):
                self._manager_complete_existing(task, state)
                return self.get(task_id)
            if not self._start_manager_publish(task, auto_publish=False,
                                               account=publication.publishing_account(state)):
                raise ValueError('未找到本机 Google Chrome，请先安装或修复 Chrome 路径')
            return self.get(task_id)

    def publish_final_with_manager(self, project_id: str, episode: str, file_id: str,
                                   video_sha256: str, cover_source: str = 'douyin_recommended',
                                   auto_publish: bool = True, account: str = ''):
        cover_source = publication.require_cover_source(cover_source)
        if cover_source != 'douyin_recommended':
            raise ValueError('管理器 Chrome 通道当前只支持抖音 AI 智能推荐首图封面')
        with self.lock, self.library.lock:
            candidate, state, _ = self._review_context(project_id, episode, file_id)
            root = Path(candidate['projectRoot'])
            self._assert_episode_available(root, project_id, episode)
            review = state.get('humanReview') or {}
            if review.get('sha256') != video_sha256 or not final_review.review_matches(root, state, hash_files=True):
                raise FileExistsError('请先审看当前成片并点击“标记已审”')
            explicit = manager_publications.requested_account(account) if str(account or '').strip() else ''
            default = str((state.get('publishing') or {}).get('account') or '').strip()
            scoped = bool(explicit and ((default and publication.account_key(explicit) != publication.account_key(default))
                                       or (not default and manager_publications.summaries(state))))
            if not default and explicit and not scoped:
                final_review.assert_reviewable(state)
                state = publication.register_publishing_account(root, episode, candidate['version'], explicit)
            try:
                account = explicit if scoped else publication.publishing_account(state)
            except publication.AccountRequired as error:
                raise publication.AccountRequired(publication.ACCOUNT_REQUIRED_FINALS) from error
            review_copy = dict(review)
            preview = {'projectRoot': candidate['projectRoot'], 'episode': episode, 'version': candidate['version'],
                       'target': 'publish', 'coverSource': cover_source,
                       'reviewedFinal': review_copy}
            if scoped:
                preview['managerTargetAccount'] = account
            self._validate_manager_final(preview, state)
            if scoped and publication.copy_missing(state):
                publish_copy.ensure_publishing_copy(root, episode, candidate['version'], state)
            # Missing copy is no longer a dead-end here: _start_manager_publish auto-fills it with
            # one local Agent turn, then prepares and (under auto_publish) clicks publish once.
            if not browser_channel.status(self.library.data_dir)['chromeReady']:
                raise ValueError('未找到本机 Google Chrome，请先安装或修复 Chrome 路径')
            settings = self.settings()
            task = {'id': uuid.uuid4().hex, 'projectId': project_id,
                    'projectName': root.name, 'projectRoot': str(root), 'episode': episode,
                    'version': candidate['version'], 'target': 'publish',
                    'createdAt': stamp(), 'status': 'starting', 'sessionId': '',
                    'settings': settings, 'model': settings.get('model', ''),
                    'reviewedFinal': review_copy, 'pendingRequestCount': 0}
            if scoped:
                task['managerTargetAccount'] = account
            self._save(task)
            self._start_manager_publish(task, auto_publish=auto_publish, account=account)
            return self.get(task['id'])

    def _manager_wait_slot(self, task_id: str) -> bool:
        with self.changed:
            while True:
                task = self.get(task_id)
                if task.get('status') == 'stopping' or task_id in self.cancelled:
                    return False
                tasks = self.list_tasks()
                self._reconcile_publication_holders(tasks)
                queue = task.get('publishQueue') or {}
                # The episode the user just asked to publish goes as soon as the browser is free;
                # only a live reservation or an earlier waiting episode keeps it in line.
                blocker = self._publication_blocker(tasks, task)
                if blocker:
                    waiting = f"{blocker.get('projectName', '')} {blocker.get('episode', '')}".strip()
                    if queue.get('state') != 'queued' or queue.get('waitingFor') != waiting:
                        queue.update(state='queued', waitingFor=waiting)
                        queue.pop('notBefore', None)
                        task.update(status='queued_for_publish', phase='publication', stage='等待发布队列',
                                    message='管理器空闲后自动准备本集。' + _after_prepare_message(task))
                        self._save(task)
                        self._event(task_id, task['message'], 'status')
                        self.changed.notify_all()
                    self.changed.wait(30)
                    continue
                if queue.get('state') != 'held':
                    queue.update(state='held', attempted=queue.get('attempted', False))
                    for key in ['waitingFor', 'notBefore', 'releaseReason', 'releasedAt']:
                        queue.pop(key, None)
                    task.update(status='starting', phase='publication', stage='准备管理器发布',
                                message='已轮到本集，正在上传成片、填写文案并应用 AI 推荐封面。'
                                        + _after_prepare_message(task))
                    self._save(task)
                    self._event(task_id, task['message'], 'status')
                    self.changed.notify_all()
                return True

    def _manager_stop_before_prepare(self, task_id: str):
        with self.changed:
            task = self.get(task_id)
            queue = task.setdefault('publishQueue', {})
            queue.update(state='cancelled', releaseReason='cancelled', releasedAt=stamp())
            queue.pop('waitingFor', None)
            queue.pop('notBefore', None)
            task.update(status='interrupted', stage='管理器发布准备已取消', pendingRequestCount=0,
                        message='已在你确认前停止管理器发布准备，尚未点击发布；发布队列占用已释放。')
            self._save(task)
            self._event(task_id, task['message'], 'status')
            self.changed.notify_all()

    def _manager_block_account(self, task: dict, error: browser_channel.AccountIdentityError):
        queue = task.setdefault('publishQueue', {})
        queue.update(state='paused', attempted=False, releaseReason='account_unverified', releasedAt=stamp())
        for key in ('waitingFor', 'notBefore', 'position'):
            queue.pop(key, None)
        current = f'当前识别到「{error.observed[0]}」。' if error.observed else ''
        task.update(status='blocked', stage='browser_account', pendingRequestCount=0,
                    copyFillAvailable=False,
                    message=f'{str(error).rstrip("。")}。{current}尚未点击发布。请打开本任务的 Chrome 核对登录后重新准备。')
        self._save(task)
        self._event(task['id'], task['message'], 'status')
        self.changed.notify_all()

    @staticmethod
    def _validate_manager_final(task: dict, state: dict):
        if task.get('managerTargetAccount'):
            manager_publications.validate_review(task, state)
        else:
            final_review.assert_reviewable(state)
            publication.validate_ready(state, task=task)
        manager_publications.assert_can_publish(task, state)

    def _manager_task_confirmed(self, task: dict, state: dict) -> bool:
        if task.get('managerTargetAccount') and manager_publications.entry_for_task(task, state).get('taskId') != task['id']:
            return False
        return bool(publication.confirmed(manager_publications.publication_view(task, state)))

    def _manager_prepare_work(self, task_id: str):
        try:
            if not self._manager_wait_slot(task_id):
                self._manager_stop_before_prepare(task_id)
                return
            with self.browser_lock:
                task = self.get(task_id)
                if task.get('status') == 'stopping' or task_id in self.cancelled:
                    self._manager_stop_before_prepare(task_id)
                    return
                state = publication.workflow(task)
                if self._manager_task_confirmed(task, state):
                    self._manager_complete_existing(task, state)
                    return
                queue = task.get('publishQueue') or {}
                account = task.get('managerTargetAccount') or publication.publishing_account(state)
                if queue.get('account') and publication.account_key(queue['account']) != publication.account_key(account):
                    raise browser_channel.AccountIdentityError('排队期间工作流发布账号发生变化，请核对任务与工作流')
                self._validate_manager_final(task, state)
                publication.validate_publishing_copy(state)
                if publication.cooldown_enabled(task, account):
                    deadline = publication.cooldown_until(task, manager_publications.publication_view(task, state))
                    if deadline > time.time():
                        raise ValueError(f'账号「{account}」仍在发布冷却中，最早 {publication.display_time(deadline)} 可发布')
                previous = self._manager_preparation(task)
                if self._manager_has_click(previous):
                    raise ValueError('本任务已有发布点击记录，不能重新准备；请先核对创作者中心结果')
                task = self.get(task_id)
                if task.get('status') == 'stopping' or task_id in self.cancelled:
                    self._manager_stop_before_prepare(task_id)
                    return
                resume_draft = (previous.get('draft') or {}).get('state') in {'saved', 'unverified'}
                task.update(status='starting', stage='准备管理器发布', pendingRequestCount=0,
                            message=((f'正在打开账号「{account}」的 Chrome，优先续用上次的抖音草稿并刷新文案与封面。'
                                      if resume_draft else
                                      f'正在打开账号「{account}」的 Chrome 并核对身份，随后上传成片、填写文案并设置推荐封面。')
                                     + _after_prepare_message(task)))
                self._save(task)
                self._event(task_id, task['message'], 'status')
                # The previous tab is handed to prepare instead of being abandoned here:
                # prepare reuses it (or Douyin's saved draft) and only closes it when a
                # fresh upload is really needed.
                preparation = browser_channel.prepare(self.library.data_dir, task, state,
                                                       cover_fallback=self._manager_cover_fallback(task),
                                                       previous=previous)
                task = self.get(task_id)
                task['browserPreparation'] = preparation
                if task.get('status') == 'stopping' or task_id in self.cancelled:
                    abandoned = browser_channel.abandon(self.library.data_dir, preparation, root=task['projectRoot'],
                                                        reason='用户取消管理器发布准备')
                    task['browserPreparation'] = abandoned
                    self._manager_stop_before_prepare(task_id)
                    return
                if task.get('autoPublish') and preparation.get('state') == 'awaiting_publish_confirm':
                    # Scheduled authorization: click in this same worker while the task still owns
                    # the slot, instead of parking in needs_user waiting for a human.
                    with self.changed:
                        task.update(status='starting', stage='已确认，正在发布', pendingRequestCount=0,
                                    message='发布页已准备完成；按预约授权自动点击发布一次并读取创作者中心结果。')
                        self._save(task)
                        self._event(task_id, task['message'], 'status')
                        self.changed.notify_all()
                    self._manager_publish_work(task_id)
                    return
                with self.changed:
                    task.update(status='needs_user', stage='等待你确认发布', pendingRequestCount=0,
                                browserPreparation=preparation,
                                message='发布页已准备完成：成片已上传、文案和抖音 AI 智能推荐横竖封面已填写，'
                                        '尚未点击发布。请核对截图与网页后点击“确认发布”。')
                    self._save(task)
                    self._event(task_id, task['message'], 'status')
                    self.changed.notify_all()
        except Exception as error:
            with self.changed:
                task = self.get(task_id)
                preparation = getattr(error, 'preparation', None) or self._manager_preparation(task)
                if task_id in self.cancelled:
                    if preparation and not self._manager_has_click(preparation):
                        preparation = browser_channel.abandon(self.library.data_dir, preparation,
                                                              root=task['projectRoot'], reason='用户取消管理器发布准备')
                    task['browserPreparation'] = preparation
                    self._manager_stop_before_prepare(task_id)
                    return
                task['browserPreparation'] = preparation or task.get('browserPreparation') or {}
                if isinstance(error, browser_channel.AccountIdentityError):
                    self._manager_block_account(task, error)
                    return
                queue = task.setdefault('publishQueue', {})
                queue['state'] = 'held' if queue.get('state') != 'cancelled' else 'paused'
                queue.pop('waitingFor', None)
                queue.pop('notBefore', None)
                draft = preparation.get('draft') or {}
                draft_note = ''
                if draft.get('state') == 'saved':
                    draft_note = '当前填写已存入抖音草稿，重新准备会优先续用该草稿。'
                elif draft.get('state') in {'unverified', 'failed'}:
                    draft_note = '抖音草稿未读到保存确认，重新准备会先尝试续用当前页面。'
                task.update(status='blocked', stage='管理器发布准备失败', pendingRequestCount=0,
                            message=f'{error}。尚未点击发布；本次发布现场已保留，可重新准备或放弃本次准备，'
                                    f'且不会阻塞其他集数的发布。{draft_note}',
                            copyFillAvailable='缺少发布标题或简介' in str(error))
                self._save(task)
                self._event(task_id, task['message'], 'status')
                self.changed.notify_all()

    def _manager_complete_existing(self, task: dict, state: dict):
        with self.changed:
            view = manager_publications.publication_view(task, state)
            if task.get('managerTargetAccount') and publication.manual_confirmation(view):
                self._complete_manual_publication(task, view)
                self._save(task)
                self._event(task['id'], task['message'], 'status')
                self.changed.notify_all()
                return
            queue = task.setdefault('publishQueue', {})
            queue.update(state='done')
            queue.pop('waitingFor', None)
            queue.pop('notBefore', None)
            task.update(status='completed', phase='publication', stage='发布核验完成', pendingRequestCount=0,
                        message='本集本版本已有真实发布核验记录，管理器未重复提交。')
            self._save(task)
            self._event(task['id'], task['message'], 'status')
            self.changed.notify_all()

    def browser_prepare(self, task_id: str, expected_updated_at: str):
        with self.changed:
            task = self._manager_task(task_id)
            if task_id in self.workers or task_id in self.clients:
                raise FileExistsError('管理器发布任务正在运行，请稍后刷新')
            if task.get('updatedAt') != expected_updated_at:
                raise FileExistsError('任务状态已变化，请刷新后重新操作')
            preparation = self._manager_preparation(task)
            if self._manager_has_click(preparation):
                raise ValueError('本任务已有发布点击记录，不能重新准备；请先核对创作者中心结果')
            if task.get('status') == 'needs_user' and preparation.get('state') == 'awaiting_publish_confirm':
                raise ValueError('发布页已准备完成，请直接确认发布或先放弃本次准备')
            if task.get('status') not in ACTIVE_MANAGER_STATUSES:
                raise ValueError('当前任务状态不能重新准备管理器发布')
            state = publication.workflow(task)
            if self._manager_task_confirmed(task, state):
                self._manager_complete_existing(task, state)
                return self.get(task_id)
            self._assert_episode_available(Path(task['projectRoot']), task['projectId'], task['episode'], exclude=task_id)
            account = task.get('managerTargetAccount') or publication.publishing_account(state)
            queue = task.setdefault('publishQueue', {})
            if queue.get('account') and publication.account_key(queue['account']) != publication.account_key(account):
                raise ValueError('工作流发布账号已变化，请核对后从成片页重新发起发布')
            queue['account'] = queue.get('account') or account
            self._validate_manager_final(task, state)
            if publication.copy_missing(state) or publication.title_over_limit(state):
                if not self._begin_manager_copy_fill(task):
                    raise ValueError('工作流缺少发布标题或简介，请先在 AI 设置中配置本机 Agent 和 local-drama-workflow 技能'
                                     if publication.copy_missing(state) else
                                     f'发布标题超过抖音 {publication.COPY_TITLE_LIMIT} 字限制，请先在 AI 设置中配置本机 Agent 和 local-drama-workflow 技能，或手动改短工作流标题')
                return self.get(task_id)
            task.pop('copyFillAvailable', None)
            fill = task.get('copyFill')
            if fill and fill.get('state') != 'completed':
                fill.update(state='completed', completedAt=stamp())
                fill.pop('lastError', None)
            tasks = self.list_tasks()
            # Same single verdict as the queue itself: a finished turn that proved it never
            # submitted must not make "重新准备" flash a bogus 等待发布队列 state first.
            occupied = any(item['id'] != task_id and (self._holds_publication_channel(item)
                                                      or item.get('status') == 'queued_for_publish')
                           for item in tasks)
            queue.update(state='queued' if occupied else 'held', attempted=False, queuedAt=stamp())
            for key in ['waitingFor', 'notBefore', 'releaseReason', 'releasedAt']:
                queue.pop(key, None)
            task.update(status='queued_for_publish' if occupied else 'starting', phase='publication',
                        stage='等待发布队列' if occupied else '准备管理器发布', pendingRequestCount=0,
                        message=('管理器发布已排队，轮到后自动准备本集。' if occupied else
                                 '正在重新准备发布页，上传成片、填写文案并应用 AI 推荐封面。')
                                + _after_prepare_message(task))
            self._save(task)
            self._event(task_id, task['message'], 'status')
            self._manager_launch(task_id, 'prepare')
            self.changed.notify_all()
            return self.get(task_id)

    def fill_copy(self, task_id: str, expected_updated_at: str):
        """One local Agent turn registers the missing publishing copy, then the manager re-prepares."""
        with self.changed:
            task = self._manager_task(task_id)
            if task_id in self.workers or task_id in self.clients:
                raise FileExistsError('管理器发布任务正在运行，请稍后刷新')
            if task.get('updatedAt') != expected_updated_at:
                raise FileExistsError('任务状态已变化，请刷新后重新操作')
            preparation = self._manager_preparation(task)
            if self._manager_has_click(preparation):
                raise ValueError('本任务已有发布点击记录，不能补齐文案；请先核对创作者中心结果')
            if task.get('status') not in ACTIVE_MANAGER_STATUSES or task.get('status') == 'queued_for_publish':
                raise ValueError('当前任务状态不能补齐发布文案')
            state = publication.workflow(task)
            self._validate_manager_final(task, state)
            if not publication.copy_missing(state):
                raise ValueError('发布文案已齐备，请直接点击“重新准备”')
            self._assert_episode_available(Path(task['projectRoot']), task['projectId'], task['episode'], exclude=task_id)
            if not self._begin_manager_copy_fill(task):
                raise ValueError('补齐发布文案需要本机 Agent 和 local-drama-workflow 技能；请先在 AI 设置中配置')
            return self.get(task_id)

    def _manager_copy_fill_work(self, task_id: str):
        try:
            task = self.get(task_id)
            result = self._run_turn(task, False, '')
            with self.changed:
                task = self.get(task_id)
                fill = task.setdefault('copyFill', {})
                # ACP can save the copy and end its turn with prose around its JSON.
                can_check_copy = (task.get('status') == 'completed'
                                  or (task.get('status') == 'needs_user' and result == {}))
                if task_id in self.cancelled or task.get('status') in {'stopping', 'interrupted'}:
                    fill.update(state='cancelled', completedAt=stamp())
                    task.update(status='interrupted', stage='AI 补齐文案已停止', pendingRequestCount=0,
                                message='已停止 AI 补齐发布文案；工作流与发布队列记录保留，尚未点击发布。')
                    reprepare = False
                elif can_check_copy:
                    fresh = publication.workflow(task)
                    if publication.copy_missing(fresh):
                        error = '工作流仍缺少发布标题或简介。'
                        fill.update(state='failed', completedAt=stamp(), lastError=error[:300])
                        task.update(status='blocked', stage='AI 补齐文案未完成', pendingRequestCount=0,
                                    copyFillAvailable=True,
                                    message=f'AI 补齐发布文案未完成。{error} 点击“重新准备”可重试。')
                        reprepare = False
                    elif publication.title_over_limit(fresh):
                        error = (f'AI 拟定的发布标题超过抖音 {publication.COPY_TITLE_LIMIT} 字限制'
                                 f'（当前 {len(publication.publishing_copy(fresh)[0])} 字）。')
                        fill.update(state='failed', completedAt=stamp(), lastError=error)
                        task.update(status='blocked', stage='AI 补齐文案未通过校验', pendingRequestCount=0,
                                    copyFillAvailable=True,
                                    message=f'{error} 点击“重新准备”可按平台字数要求重试。')
                        reprepare = False
                    else:
                        fill.update(state='completed', completedAt=stamp())
                        task.update(status='starting', stage='准备管理器发布', pendingRequestCount=0,
                                    message='已从本版工作流读取发布文案，正在准备发布页。' + _after_prepare_message(task))
                        reprepare = True
                else:
                    error = str(task.get('message') or '')
                    fill.update(state='failed', completedAt=stamp(), lastError=error[:300])
                    task.update(status='blocked', stage='AI 补齐文案未完成', pendingRequestCount=0,
                                copyFillAvailable=True,
                                message=f'AI 补齐发布文案未完成。{error} 点击“重新准备”可重试。')
                    reprepare = False
                self._save(task)
                self._event(task_id, task['message'], 'status')
                self.changed.notify_all()
            # Same worker thread keeps this task marked in self.workers until prepare finishes.
            if reprepare:
                self._manager_prepare_work(task_id)
        except Exception as error:
            with self.changed:
                task = self.get(task_id)
                if task_id in self.cancelled:
                    task.setdefault('copyFill', {}).update(state='cancelled', completedAt=stamp())
                    task.update(status='interrupted', stage='AI 补齐文案已停止', pendingRequestCount=0,
                                message='已停止 AI 补齐发布文案；工作流与发布队列记录保留，尚未点击发布。')
                else:
                    task.setdefault('copyFill', {}).update(state='failed', completedAt=stamp(),
                                                           lastError=str(error)[:300])
                    task.update(status='blocked', stage='AI 补齐文案未完成', pendingRequestCount=0,
                                copyFillAvailable=True,
                                message=f'AI 补齐发布文案未完成。{error} 点击“重新准备”可重试。')
                self._save(task)
                self._event(task_id, task['message'], 'status')
                self.changed.notify_all()

    def browser_confirm(self, task_id: str, expected_updated_at: str):
        with self.changed:
            task = self._manager_task(task_id)
            if task_id in self.workers:
                raise FileExistsError('管理器发布任务正在运行，请稍后刷新')
            if task.get('updatedAt') != expected_updated_at:
                raise FileExistsError('任务状态已变化，请刷新后重新核对')
            if task.get('status') not in ('needs_user', 'blocked'):
                raise ValueError('当前任务不在等待确认发布的状态')
            preparation = self._manager_preparation(task)
            if self._manager_has_click(preparation):
                raise ValueError('本次准备已有发布点击记录，不能重复确认；请人工核对结果')
            if not preparation or preparation.get('state') != 'awaiting_publish_confirm':
                raise ValueError('发布准备不是待确认状态，请重新准备')
            if (task.get('publishQueue') or {}).get('state') != 'held':
                raise FileExistsError('发布队列尚未轮到本任务，请稍后刷新')
            task.update(status='starting', stage='已确认，正在发布', pendingRequestCount=0,
                        message='已收到你的发布确认，正在点击发布并读取创作者中心结果；请勿重复操作。')
            self._save(task)
            self._event(task_id, task['message'], 'status')
            self._manager_launch(task_id, 'publish')
            self.changed.notify_all()
            return self.get(task_id)

    def _manager_publish_work(self, task_id: str):
        try:
            with self.browser_lock:
                task = self.get(task_id)
                if task.get('status') == 'stopping' or task_id in self.cancelled:
                    self._manager_release_unsubmitted(task, 'cancelled')
                    return
                preparation = self._manager_preparation(task)
                if preparation.get('state') != 'awaiting_publish_confirm':
                    raise ValueError('发布准备已变化，请重新准备后再发布')
                state = publication.workflow(task)
                if self._manager_task_confirmed(task, state):
                    self._manager_complete_existing(task, state)
                    return
                queue = task.get('publishQueue') or {}
                if queue.get('state') != 'held':
                    raise FileExistsError('发布队列尚未轮到本任务，请刷新后重试')
                account = task.get('managerTargetAccount') or publication.publishing_account(state)
                if queue.get('account') and publication.account_key(queue['account']) != publication.account_key(account):
                    raise browser_channel.AccountIdentityError('工作流发布账号已变化，请核对任务与工作流')
                self._validate_manager_final(task, state)
                if not task.get('autoPublish') and task.get('stage') != '已确认，正在发布':
                    with self.changed:
                        task.update(status='needs_user', stage='等待你确认发布', pendingRequestCount=0,
                                    message='发布页已准备完成，自动发布授权已关闭；请人工点击“确认发布”。')
                        self._save(task)
                        self._event(task_id, task['message'], 'status')
                        self.changed.notify_all()
                    return
                result = browser_channel.publish(self.library.data_dir, task, state, preparation)
                with self.changed:
                    task = self.get(task_id)
                    task['browserPreparation'] = result['preparation']
                    queue = task.setdefault('publishQueue', {})
                    queue.update(state='done', attempted=True)
                    for key in ['waitingFor', 'notBefore', 'releaseReason', 'releasedAt', 'position']:
                        queue.pop(key, None)
                    labels = {'published': '已发布', 'reviewing': '审核中', 'rejected': '未通过'}
                    label = labels.get(result['status'], result['status'])
                    task.update(status='completed', phase='publication', stage='发布核验完成',
                                pendingRequestCount=0,
                                message=f'已点击发布并读取创作者中心作品管理：{label}。'
                                        f'真实回执与截图已保存，发布队列已释放。')
                    self._save(task)
                    self._event(task_id, task['message'], 'status')
                    self.changed.notify_all()
        except browser_channel.UnverifiedPublish as error:
            with self.changed:
                task = self.get(task_id)
                preparation = self._manager_preparation(task)
                task['browserPreparation'] = preparation
                queue = task.setdefault('publishQueue', {})
                queue.update(state='held', attempted=True)
                task.update(status='needs_user', stage='发布结果待人工核对', pendingRequestCount=0,
                            message=f'{error} 已保留发布现场和证据，不会再次自动点击发布。')
                self._save(task)
                self._event(task_id, task['message'], 'status')
                self.changed.notify_all()
        except Exception as error:
            with self.changed:
                task = self.get(task_id)
                preparation = self._manager_preparation(task)
                if task_id in self.cancelled:
                    if preparation and not self._manager_has_click(preparation):
                        preparation = browser_channel.abandon(self.library.data_dir, preparation,
                                                              root=task['projectRoot'], reason='用户取消管理器发布')
                    task['browserPreparation'] = preparation
                    self._manager_release_unsubmitted(task, 'cancelled')
                    return
                task['browserPreparation'] = preparation or task.get('browserPreparation') or {}
                if isinstance(error, browser_channel.AccountIdentityError) and not self._manager_has_click(preparation):
                    self._manager_block_account(task, error)
                    return
                queue = task.setdefault('publishQueue', {})
                if self._manager_has_click(preparation):
                    queue.update(state='held', attempted=True)
                    task.update(status='needs_user', stage='发布结果待人工核对', pendingRequestCount=0,
                                message=f'{error} 已有发布点击记录，请人工核对创作者中心，不要重复点击发布。')
                else:
                    queue.update(state='held')
                    queue.pop('waitingFor', None)
                    queue.pop('notBefore', None)
                    task.update(status='blocked', stage='发布未提交', pendingRequestCount=0,
                                message=f'{error}。尚未点击发布，可核对后重试确认、重新准备或放弃本次准备。')
                self._save(task)
                self._event(task_id, task['message'], 'status')
                self.changed.notify_all()

    def _manager_release_unsubmitted(self, task: dict, state: str):
        queue = task.setdefault('publishQueue', {})
        queue.update(state=state, releaseReason='not_submitted' if state == 'paused' else 'cancelled',
                     releasedAt=stamp())
        queue.pop('waitingFor', None)
        queue.pop('notBefore', None)
        task.update(status='interrupted' if state == 'cancelled' else 'blocked',
                    stage='管理器发布已取消' if state == 'cancelled' else '已放弃管理器发布',
                    pendingRequestCount=0,
                    message='尚未点击发布；管理器发布准备已停止，发布队列占用已释放，成片与工作流保留。')
        self._save(task)
        self._event(task['id'], task['message'], 'status')
        self.changed.notify_all()

    def browser_abandon(self, task_id: str, expected_updated_at: str, reason: str = ''):
        with self.changed:
            task = self._manager_task(task_id)
            if task_id in self.workers:
                raise FileExistsError('管理器发布任务正在运行，请等待当前步骤结束后再放弃')
            if task.get('updatedAt') != expected_updated_at:
                raise FileExistsError('任务状态已变化，请刷新后重新操作')
            preparation = self._manager_preparation(task)
            if self._manager_has_click(preparation):
                raise ValueError('本次准备已有发布点击记录，不能放弃；请人工核对创作者中心结果')
            if task.get('status') not in ACTIVE_MANAGER_STATUSES:
                raise ValueError('当前任务没有可放弃的管理器发布准备')
            preparation = browser_channel.abandon(self.library.data_dir, preparation, root=task['projectRoot'],
                                                  reason=reason.strip()[:300] or '用户放弃本次管理器发布准备')
            task['browserPreparation'] = preparation
            self._manager_release_unsubmitted(task, 'paused')
            return self.get(task_id)
