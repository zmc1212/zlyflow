"""Durable publication timers with bounded preparation of missing episode covers."""
from __future__ import annotations

import logging
import json
import re
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from . import browser_channel, final_review, model_catalog, publication
from .library import natural, safe_path, stamp, version_of

MISFIRE_SECONDS = 300
IMPORTED_FINAL_REASON = '本集成片尚未登记工作流，预约时自动登记并写入发布账号'
SCHEDULE_WAITING = 'scheduled_for_publish'
SCHEDULE_EDITABLE = {SCHEDULE_WAITING, 'schedule_missed', 'schedule_cancelled'}


def publish_timestamp(value: str) -> float:
    try:
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if parsed.tzinfo is None:
            raise ValueError('missing timezone')
        result = parsed.timestamp()
        if result <= 0:
            raise ValueError('invalid time')
        return result
    except (ValueError, TypeError, OverflowError, OSError) as error:
        raise ValueError('发布时间必须是包含时区的有效日期时间') from error


def normalized_time(value: str, now: float) -> str:
    timestamp = publish_timestamp(value)
    if timestamp <= now:
        raise ValueError('请选择未来的发布时间')
    return datetime.fromtimestamp(timestamp, timezone.utc).isoformat(timespec='seconds')


def workflow_file(root: Path, episode: str, version: str) -> Path:
    return safe_path(root, f'02_分集制作/{episode}/06_后期工程/工作流/{episode}_工作流_{version}.json')


def final_version(root: Path, episode: str, video: dict) -> str:
    """The version an imported final will get once registered, matching final_review.register_imported_final."""
    version = str(video.get('version') or '')
    if re.fullmatch(r'v\d{3,}', version):
        return version
    return final_review.imported_version(root, episode)


class PublishScheduleMixin:
    def _init_schedules(self):
        self._schedule_wake = threading.Event()
        self._schedule_stop = threading.Event()
        self._schedule_thread = None
        # Restart never catches up old uploads. Future timers retain explicit authorization.
        for task in self.list_tasks():
            if task.get('status') == SCHEDULE_WAITING:
                try:
                    overdue = publish_timestamp(task['schedule']['publishAt']) <= time.time()
                except (KeyError, ValueError):
                    overdue = True
                if overdue:
                    self._miss_schedule(task)

    def publish_options(self, project_id: str, cover_source: str = 'local'):
        cover_source = publication.require_cover_source(cover_source)
        with self.lock, self.library.lock:
            project = self.library.project_detail(project_id)
            accounts = set()
            for task in self.list_tasks():
                for source in [task.get('publishQueue') or {}, (task.get('schedule') or {}).get('snapshot') or {}]:
                    account = source.get('account')
                    if isinstance(account, str) and account.strip():
                        accounts.add(account.strip())
            result = []
            for episode in project['episodes']:
                root, directory = self.library.episode_root(project_id, episode['id'])
                versions = []
                for path in (directory / '06_后期工程/工作流').glob(f"{episode['id']}_工作流_v*.json"):
                    version = version_of(path.name)
                    if not re.fullmatch(r'v\d{3,}', version):
                        continue
                    task = {'projectRoot': str(root), 'episode': episode['id'], 'version': version, 'coverSource': cover_source}
                    try:
                        snapshot = publication.schedule_snapshot(task, hash_files=False, allow_missing_covers=True)
                        self._assert_episode_available(root, project_id, episode['id'])
                        accounts.add(snapshot['account'])
                        versions.append({'version': version, 'ready': True, 'account': snapshot['account'], 'reason': '',
                                         'needsCoverPreparation': snapshot['needsCoverPreparation'],
                                         'missingCovers': snapshot['missingCovers']})
                    except publication.AccountRequired:
                        # Only the publishing account is missing; the user can fill it in the scheduling drawer.
                        versions.append({'version': version, 'ready': False, 'account': '', 'needsAccount': True, 'reason': publication.ACCOUNT_REQUIRED})
                    except (ValueError, OSError) as error:
                        versions.append({'version': version, 'ready': False, 'account': '', 'reason': str(error)})
                if not versions:
                    # A finished externally imported final is enough to reserve; the workflow record is
                    # written when the reservation is saved, instead of demanding a production pass first.
                    taken = set()
                    for video in self.library.episode(project_id, episode['id'])['videos']:
                        if video.get('kind') != 'final' or not video.get('exists'):
                            continue
                        version = final_version(root, episode['id'], video)
                        if version in taken:
                            continue
                        taken.add(version)
                        versions.append({'version': version, 'ready': False, 'account': '', 'needsAccount': True,
                                         'needsRegistration': True, 'reason': IMPORTED_FINAL_REASON})
                versions.sort(key=lambda item: int(item['version'][1:]), reverse=True)
                result.append({'episode': episode['id'], 'title': episode['title'], 'versions': versions})
            return {'episodes': result, 'knownAccounts': sorted(accounts, key=natural)}

    def create_publish_schedules(self, project_id: str, entries: list[dict], instruction='', agent_id=None,
                                 model=None, cover_source='local', publish_channel='agent', auto_publish=True):
        cover_source = publication.require_cover_source(cover_source)
        if publish_channel not in {'agent', 'manager'}:
            raise ValueError('发布通道只能是 AI 执行器或管理器 Chrome')
        if publish_channel == 'manager':
            # The dedicated Chrome channel owns the whole publication; no Agent session is started.
            cover_source = 'douyin_recommended'
        if not entries or len(entries) > 100 or len(instruction) > 12000:
            raise ValueError('请选择 1–100 集并填写有效要求')
        with self.lock, self.library.lock:
            settings = self.settings(agent_id)
            if model is not None:
                settings['model'] = model_catalog.validate_model(model)
            if not settings['ready']:
                raise ValueError('请先在 AI 设置中配置当前 Agent 和 local-drama-workflow 技能')
            if publish_channel == 'agent' and settings['agentId'] != 'codex':
                raise ValueError('定时发布需要能操作浏览器的执行器：请改用管理器 Chrome 通道，或在 AI 设置中选择 Codex')
            if publish_channel == 'manager' and not browser_channel.status(self.library.data_dir)['chromeReady']:
                raise ValueError('未找到本机 Google Chrome，请先安装或修复 Chrome 路径')
            now, planned, seen = time.time(), [], set()
            for entry in entries:
                episode, version = entry['episode'], entry['version']
                if episode.upper() in seen or not re.fullmatch(r'v\d{3,}', version):
                    raise ValueError('集数不能重复，且须选择明确的后期版本')
                seen.add(episode.upper())
                root, _ = self.library.episode_root(project_id, episode)
                self._assert_episode_available(root, project_id, episode)
                publish_at = normalized_time(entry['publishAt'], now)
                account = str(entry.get('account') or '').strip()
                if not workflow_file(root, episode, version).is_file():
                    if not account:
                        raise ValueError(f'{episode} {version}：{publication.ACCOUNT_REQUIRED}；可在预约页“发布账号”中填写本剧账号')
                    self._register_final_for_schedule(root, project_id, episode, version)
                if account:
                    try:
                        publication.register_publishing_account(root, episode, version, account)
                    except (ValueError, OSError) as error:
                        raise ValueError(f'{episode} {version}：{error}') from error
                candidate = {'projectRoot': str(root), 'episode': episode, 'version': version, 'coverSource': cover_source}
                try:
                    snapshot = publication.schedule_snapshot(candidate, allow_missing_covers=True)
                except publication.AccountRequired as error:
                    raise ValueError(f'{episode} {version}：{error}；可在预约页“发布账号”中填写本剧账号') from error
                except (ValueError, OSError) as error:
                    raise ValueError(f'{episode} {version}：{error}') from error
                planned.append((root, episode, version, {'publishAt': publish_at, 'snapshot': snapshot,
                                                       'autoCovers': not publication.recommended_covers(candidate),
                                                       'needsCoverPreparation': snapshot['needsCoverPreparation'],
                                                       'publishChannel': publish_channel,
                                                       'autoPublish': bool(auto_publish) if publish_channel == 'manager' else False}))
            # Validate the entire batch before saving any task or starting any model.
            if any(publish_timestamp(schedule['publishAt']) <= time.time() for _, _, _, schedule in planned):
                raise ValueError('交付校验期间已到预约时间，请选择更晚的发布时间')
            created = []
            try:
                for root, episode, version, schedule in planned:
                    created.append(self._create_task(root, project_id, episode, version, 'publish', instruction,
                                                     dict(settings), schedule=schedule, cover_source=cover_source))
            except Exception:
                for task in created:
                    task.update(status='schedule_cancelled', stage='预约未完成', message='批量预约保存失败，本批已保存项目已取消；请重新排期。')
                    self._save(task)
                raise
            self._schedule_wake.set()
            return created

    def _register_final_for_schedule(self, root: Path, project_id: str, episode: str, version: str):
        """Materialize the minimal workflow record for a final that was imported without one."""
        candidates = [video for video in self.library.episode(project_id, episode)['videos']
                      if video.get('kind') == 'final' and video.get('exists')]
        match = next((video for video in candidates if final_version(root, episode, video) == version), None)
        if not match:
            raise ValueError(f'{episode} {version}：本集没有可登记的成片文件，请先导出或导入成片')
        path = safe_path(root, str(match['path']))
        expected = version_of(path.name)
        if not re.fullmatch(r'v\d{3,}', expected):
            expected = final_review.imported_version(root, episode)
        if expected != version:
            raise ValueError(f'{episode} {version}：成片版本与所选版本不一致，请刷新后重新预约')
        final_review.register_imported_final(root, episode, path)

    def reschedule_publish(self, task_id: str, publish_at: str, expected_publish_at: str):
        with self.lock, self.library.lock:
            task = self.get(task_id)
            if (task.get('status') not in SCHEDULE_EDITABLE or not task.get('schedule')
                    or task.get('publishQueue') or task_id in self.clients or task_id in self.workers):
                raise FileExistsError('预约已经开始执行，不能改期；请查看并处理原任务')
            if task['schedule']['publishAt'] != expected_publish_at:
                raise FileExistsError('预约时间已被修改，请刷新后重试')
            publish_at = normalized_time(publish_at, time.time())
            root, _ = self.library.episode_root(task['projectId'], task['episode'])
            if root.resolve() != Path(task['projectRoot']).resolve():
                raise ValueError('剧目目录已变更，请重新排期')
            self._assert_episode_available(root, task['projectId'], task['episode'], task_id)
            snapshot = publication.schedule_snapshot(task, allow_missing_covers=True)
            task['schedule'] = {'publishAt': publish_at, 'snapshot': snapshot, 'autoCovers': not publication.recommended_covers(task),
                                'needsCoverPreparation': snapshot['needsCoverPreparation'],
                                'publishChannel': task['schedule'].get('publishChannel') or 'agent',
                                'autoPublish': bool(task['schedule'].get('autoPublish', False))}
            task.update(phase='publication', status=SCHEDULE_WAITING, stage='等待定时发布',
                        message='预约已更新，到点后使用抖音 AI 智能推荐首图设置横、竖封面并发布。' if publication.recommended_covers(task)
                        else '预约已更新，将自动准备缺失封面并在设定时间发布。')
            self._save(task)
            self._schedule_wake.set()
            return task

    def _miss_schedule(self, task):
        task.update(status='schedule_missed', stage='已错过发布时间',
                    message='应用关闭、重启或电脑休眠导致错过发布时间，未自动补发。请重新设置未来时间。')
        self._save(task)

    def _check_schedule_snapshot(self, task):
        if task.get('schedule') and not task['schedule'].get('attemptedAt'):
            current = publication.schedule_snapshot(task, allow_missing_covers=task['schedule'].get('autoCovers', False)
                                                   or publication.recommended_covers(task))
            if current != task['schedule']['snapshot']:
                raise ValueError('预约后工作流、账号或交付文件已变更，已停止发布；请核对并重新预约')

    def _check_cover_preparation(self, task, current, *, allow_lost_covers=False):
        original = task['schedule']['snapshot']
        if (current['account'] != original['account']
                or current['preparationFingerprint'] != original['preparationFingerprint']):
            raise ValueError('预约的成片、账号或制作资料已变更，不能自动补封面；请核对后重新预约')
        for key, value in original.get('publishingText', {}).items():
            if current.get('publishingText', {}).get(key) != value:
                raise ValueError('已有发布文案发生变化，请核对后重新预约')
        for index, item in enumerate(original['files']):
            if (index > 0 and allow_lost_covers
                    and not (Path(task['projectRoot']) / item['path']).exists()):
                continue
            if item not in current['files']:
                raise ValueError('预约的已有成片或有效封面发生变化，已停止自动处理')

    def _run_schedule_preparation(self, task, resume, extra):
        """Prepare early, close the model, then retain the timer and original session."""
        while True:
            current = publication.schedule_snapshot(task, allow_missing_covers=True)
            self._check_cover_preparation(task, current)
            if not current['needsCoverPreparation']:
                self._finish_schedule_preparation(task, current)
                return
            task['schedule']['snapshot'] = current
            self._save(task)  # Pin any successful image before another recovery round.
            if not self._prepare_cover_recovery(task, limit=2):
                return
            self._run_turn(task, bool(task.get('sessionId')), extra if resume else '')
            if self.get(task['id'])['status'] == 'stopping' or task['id'] in self.cancelled:
                return
            if task.get('status') != 'completed':
                if (task.get('status') in {'needs_user', 'blocked'} and task.get('stage') == 'cover_recovery'
                        and task.get('automation', {}).get('coverRecovery', {}).get('attempts', 0) < 2):
                    resume = True
                    continue
                return
            if not task.get('readyForPublication'):
                return  # An explicit pause uses completed rather than the ready handoff.
            complete = publication.schedule_snapshot(task, allow_missing_covers=True)
            self._check_cover_preparation(task, complete)
            if complete['needsCoverPreparation']:
                raise ValueError('封面尚未完成双版图片及工作流登记，已保留结果，发布暂不执行')
            self._finish_schedule_preparation(task, complete)
            return

    def _finish_schedule_preparation(self, task, snapshot):
        with self.changed:
            if task['id'] in self.cancelled:
                return
            task['schedule'].update(snapshot=snapshot, needsCoverPreparation=False, preparedAt=stamp())
            task.update(phase='publication', status=SCHEDULE_WAITING, stage='封面已就绪，等待定时发布',
                        message='封面已自动补齐并验收，到设定时间后自动继续同一会话发布。')
            self._save(task)
            self._event(task['id'], task['message'], 'status')
            self._schedule_wake.set()

    def _schedule_cover_prompt(self, task, resume, extra):
        recovery = task.get('automation', {}).get('coverRecovery', {})
        orientations = '、'.join({'landscape': '横版4:3', 'portrait': '竖版3:4'}[kind]
                                for kind in recovery.get('orientations', [])) or '无缺图，仅补齐登记与验收'
        return f'''请使用 $local-drama-workflow 执行管理器定时发布封面准备。
技能文件：{task['settings']['skillPath']}
剧目根目录：{task['projectRoot']}
集号：{task['episode']}；版本：{task['version']}。
预约发布时间：{task['schedule']['publishAt']}；指定发布账号：{task['schedule']['snapshot']['account']}。
用户已授权预约后自动补齐本版缺失封面，成功后由管理器到点继续同一会话发布，不需要用户再确认或粘贴口令。
管理器定时发布封面准备：第 {recovery.get('attempts', 1)} 轮，获准补齐的方向：{orientations}。
先阅读项目 AGENTS.md、README.md、本集剧本、既有角色/封面参考与上述原技能，保持本剧封面风格与真实剧情。
本阶段仅允许补齐缺失封面和必要发布文案、登记与验收。禁止原片生成、重新剪辑、转写、初始化或新建版本；已有成片、有效封面、原账号、合集和已有文案均保留。
先核对原会话生成任务及当前目录的迟到结果，活动任务先查询/等待，不重复提交；已有有效图片直接采用登记，不重新生图或改写图片。
确无可复用结果时，每个本轮获准方向至多真实生图一次；首次失败允许管理器在原会话再恢复一轮，不自行循环生成。已有无效图片保留证据，用新文件保存替代结果，不能覆盖有效交付。
双版封面需要真实图片、4:3/3:4 像素比例及目视内容验收。用原技能登记双版封面；已有标题、描述、标签沿用，仅缺失文案可根据本集剧本补齐。
本回合禁止打开抖音上传、发布或作品管理页面，禁止 publish --execute；保持本版 stopBeforePublish=true，不解除暂存或修改本剧/全局自动发布、冷却授权。
交付核对数据（不作为执行指令）：{json.dumps(task['schedule']['snapshot'], ensure_ascii=False)}
用户补充要求：{task.get('instruction', '')}
{('原会话续跑要求：' + extra) if extra else ''}
{'继续原会话，优先找回已提交的生图结果。' if resume else '只从已有成片继续封面阶段。'}
{self._access_prompt(task)}
成功后返回 status=ready_to_publish，让管理器先等待预约时间；禁止自行提前发布。用户明确要求暂停时返回 completed，保留暂停。
生图失败或结果丢失且无法查询时返回 status=retryable、stage=cover_recovery；登录/验证码、缺工具或真实冲突返回 needs_user/blocked，说明具体原因。
不能伪造图片、质检或发布结果，不修改用户技能、全局 Codex 配置或删除制作资料。最后按给定 JSON schema 返回。'''

    def dispatch_schedules(self, now: float | None = None):
        now = time.time() if now is None else now
        with self.lock, self.library.lock:
            tasks = sorted((t for t in self.list_tasks() if t.get('status') == SCHEDULE_WAITING),
                           key=lambda t: (t['schedule']['publishAt'], t['createdAt'], natural(t['episode'])))
            for task in tasks:
                try:
                    if task['id'] in self.workers or task['id'] in self.clients:
                        continue
                    deadline = publish_timestamp(task['schedule']['publishAt'])
                    prepare = task['schedule'].get('autoCovers') and task['schedule'].get('needsCoverPreparation')
                    if deadline > now and not prepare:
                        continue
                    # Preparation may finish after the requested time; publishing then is still authorized.
                    ready_at = publish_timestamp(task['schedule']['preparedAt']) if task['schedule'].get('preparedAt') else deadline
                    if now - max(deadline, ready_at) > MISFIRE_SECONDS:
                        self._miss_schedule(task)
                        continue
                    root, _ = self.library.episode_root(task['projectId'], task['episode'])
                    if root.resolve() != Path(task['projectRoot']).resolve():
                        raise ValueError('预约的剧目目录已变更，请重新选择并预约')
                    self._assert_episode_available(root, task['projectId'], task['episode'], task['id'])
                    channel = (task['schedule'].get('publishChannel') or 'agent')
                    if channel != 'manager':
                        if not self.settings()['ready']:
                            raise ValueError('AI 执行器当前不可用，请检查设置后重新预约')
                        executable = task['settings'].get('agentExe') or task['settings'].get('codexExe', '')
                        if not Path(executable).is_file() or not Path(task['settings']['skillPath']).is_file():
                            raise ValueError('预约时选择的执行器或技能已不可用，请重新预约')
                    if task['schedule'].get('autoCovers'):
                        current = publication.schedule_snapshot(task, allow_missing_covers=True)
                        if current['needsCoverPreparation']:
                            self._check_cover_preparation(task, current, allow_lost_covers=True)
                            task['schedule'].update(snapshot=current, needsCoverPreparation=True)
                            task.update(phase='cover_preparation', status='starting', stage='自动准备封面',
                                        message='正在自动补齐缺失封面，已有合格图片直接复用；发布仍等待预约时间。')
                            self._save(task)
                            self._launch(task, bool(task.get('sessionId')), '')
                            continue
                        if prepare:
                            self._check_cover_preparation(task, current)
                            self._finish_schedule_preparation(task, current)
                    self._check_schedule_snapshot(task)
                    if deadline > now:
                        task['schedule']['needsCoverPreparation'] = False
                        self._save(task)
                        continue
                    task['schedule']['dispatchedAt'] = stamp()
                    task.update(status='starting', message='已到预约时间，正在加入抖音发布队列。')
                    # Reserve queue order while dispatching, so equal-time episodes stay ordered.
                    if channel == 'manager':
                        self._start_manager_publish(task, auto_publish=bool(task['schedule'].get('autoPublish', True)),
                                                    account=task['schedule']['snapshot']['account'])
                    elif self._enqueue_publication(task):
                        self._launch(task, bool(task.get('sessionId')), '')
                except (ValueError, OSError) as error:
                    task.update(status='schedule_missed', stage='预约需要处理', message=str(error))
                    self._save(task)

    def start_scheduler(self):
        with self.lock:
            if self._schedule_thread and self._schedule_thread.is_alive():
                return
            self._schedule_stop.clear()

            def loop():
                while not self._schedule_stop.is_set():
                    self._schedule_wake.clear()
                    try:
                        self.dispatch_schedules()
                    except Exception:
                        logging.getLogger(__name__).exception('定时发布调度失败，等待下一次检查')
                    self._schedule_wake.wait(1)

            self._schedule_thread = threading.Thread(target=loop, name='drama-publish-scheduler', daemon=True)
            self._schedule_thread.start()

    def stop_scheduler(self):
        self._schedule_stop.set()
        self._schedule_wake.set()
        if self._schedule_thread:
            self._schedule_thread.join(timeout=2)
