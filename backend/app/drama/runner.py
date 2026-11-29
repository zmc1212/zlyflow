"""Episode-scoped agent runs with a durable publication queue that only excludes a live browser channel."""
from __future__ import annotations

import json
import os
import re
import shutil
import sys
import threading
import time
import uuid
from pathlib import Path

from .library import Library, atomic_json, digest, read_json, safe_path, stamp
from .codex_client import CodexClient, CodexSessionArchivedError, CodexSessionBusyError, is_session_busy
from .acp_client import AcpClient
from . import agents, runner_prompts
from . import approvals, browser_host, publication, model_catalog
from .scheduling import PublishScheduleMixin, SCHEDULE_EDITABLE, SCHEDULE_WAITING
from .session_cleanup import SessionCleanupMixin
from .final_review import FinalReviewMixin
from .manual_publication import ManualPublicationMixin
from .publication_recovery import PublicationRecoveryMixin
from . import publication_recovery
from . import final_review
from .publication_session import PublicationSessionMixin
from .publication_handoff import PublicationHandoffMixin
from .manager_publication import ManagerPublicationMixin
from .photo_post import PhotoPostMixin
from .tencent_publish import TencentPublishMixin
from . import browser_channel
from . import manager_publications
from . import cover_image

ACTIVE = {'starting', 'running', 'waiting_for_input', 'stopping', 'queued_for_publish'}
SESSION_BUSY_MESSAGE = ('原 Codex 会话仍被另一个连接占用，本轮尚未提交新的执行操作。'
                        '任务与会话记录已保留，可在本程序点击继续；发布任务会核对原回合并自动恢复发布连接。')
SESSION_RECOVERY_DELAYS = (1, 2, 4, 8, 15)
COVER_RECOVERY_LIMIT = 1


def discover_codex():
    return agents.discover('codex')


class WorkflowRunner(PublishScheduleMixin, SessionCleanupMixin, FinalReviewMixin, ManualPublicationMixin, PublicationRecoveryMixin, PublicationSessionMixin, PublicationHandoffMixin, ManagerPublicationMixin, PhotoPostMixin, TencentPublishMixin):
    def __init__(self, library: Library):
        self.library = library
        self.directory = library.data_dir / 'ai-tasks'
        self.directory.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.changed = threading.Condition(self.lock)
        # Reentrant: the one-click auto-publish path runs publish inline from the prepare worker
        # (prepare -> publish must keep the browser slot continuously), so the same thread
        # re-acquires this lock; distinct threads are still serialized one Chrome operation at a time.
        self.browser_lock = threading.RLock()
        self.workers: set[str] = set()
        self.cover_generations: set[tuple[Path, str]] = set()
        self.cancelled: set[str] = set()
        self.clients: dict[str, CodexClient] = {}
        self.requests: dict[str, dict[str, dict]] = {}
        self.browser_outage_at = ''
        # Event-log cache: polling reads append-only logs incrementally instead of the
        # whole file each time. Task listing stays uncached on purpose — task.json files
        # are small and two rapid rewrites can land on the same Windows mtime tick.
        self._events_cache: dict[str, dict] = {}
        for path in self.directory.glob('*/task.json'):
            task = read_json(path, {})
            cleanup = task.get('sessionCleanup') or {}
            if cleanup.get('state') == 'running':
                cleanup.update(state='failed', lastError='会话清理曾中断，请重试清理；不会重新发布。')
                atomic_json(path, task)
            if task.get('status') in ACTIVE and task.get('publishChannel') == 'manager':
                queue = task.get('publishQueue', {})
                preparation = browser_channel.latest_preparation(task)
                clicked = bool(preparation.get('clickAttemptedAt') or preparation.get('publishClickCount'))
                if not clicked and task.get('managerTargetAccount'):
                    try:
                        candidate = manager_publications.entry_for_task(task, publication.workflow(task))
                        clicked = candidate.get('taskId') == task['id'] and bool(candidate.get('clickAttemptedAt'))
                    except (KeyError, ValueError, OSError):
                        pass
                if clicked:
                    queue.update(state='held', attempted=True)
                    task.update(status='needs_user', stage='发布结果待核对', pendingRequestCount=0,
                                updatedAt=stamp(),
                                message='管理器发布曾在点击发布后中断；请先核对创作者中心作品管理，'
                                        '不要重复点击发布。回执与准备记录已保留。')
                else:
                    queue['state'] = 'held' if queue.get('state') == 'held' else 'cancelled'
                    task.update(status='interrupted', stage='管理器发布准备曾中断', pendingRequestCount=0,
                                updatedAt=stamp(),
                                message='应用曾在管理器发布准备期间中断，尚未点击发布；'
                                        '请核对 Chrome 草稿后重新准备或放弃本次准备。')
                atomic_json(path, task)
            elif task.get('status') in ACTIVE:
                publication_session = task.get('publicationSessionRecovery') or {}
                if publication_session.get('state') in {'checking', 'creating'}:
                    publication_session.update(state='interrupted', completedAt=stamp())
                recovery = task.get('sessionRecovery') or {}
                if recovery.get('state') == 'waiting':
                    recovery.update(state='interrupted', completedAt=stamp())
                    recovery.pop('nextRetryAt', None)
                    if recovery.get('unarchive', {}).get('state') == 'running':
                        recovery['unarchive'].update(state='interrupted', completedAt=stamp())
                queue = task.get('publishQueue', {})
                if queue.get('state') == 'running':
                    queue['state'] = 'held'
                elif queue.get('state') == 'queued':
                    queue['state'] = 'cancelled'
                task.update(status='interrupted', pendingRequestCount=0, updatedAt=stamp(), message='应用曾中断，原授权请求已失效；请先核对工作流后继续原会话')
                atomic_json(path, task)
            elif task.get('status') == 'failed' and is_session_busy(str(task.get('message', ''))):
                task.update(status='blocked', stage='等待释放原会话', sessionConflict=True,
                            pendingRequestCount=0, updatedAt=stamp(), message=SESSION_BUSY_MESSAGE)
                atomic_json(path, task)
            if (task.get('sessionConflict') and task.get('status') == 'blocked'
                    and task.get('target') == 'publish' and task.get('phase') == 'publication'):
                task.update(stage='发布连接待恢复',
                            message='点击“继续发布”，管理器会核对原回合并自动恢复发布连接，继续本集本版本的发布与核验。')
                atomic_json(path, task)
            queue = task.get('publishQueue', {})
            if queue.get('state') == 'running':
                queue['state'] = 'held'
                task.update(status='interrupted', pendingRequestCount=0, updatedAt=stamp(),
                            message='发布连接曾中断，已保留发布现场；请继续原会话核对，后续发布正在等待。')
                atomic_json(path, task)
            if task.get('target') == 'publish' and not queue:
                try:
                    state = publication.workflow(task)
                    if publication.manual_confirmation(state):
                        self._complete_manual_publication(task, state)
                        atomic_json(path, task)
                    elif ((state.get('publication') or {}).get('status') in publication.PENDING_PUBLICATION
                            and not publication.confirmed(state)):
                        account = publication.publishing_account(state)
                        task.update(phase='publication', publishQueue={'account': account, 'order': 0, 'state': 'held', 'attempted': True})
                        if task.get('schedule') and task.get('status') == SCHEDULE_WAITING:
                            task.update(status='needs_user', stage='等待发布核对',
                                        message='本预约已有外部提交迹象，已保留发布现场；请继续原会话核对，不能重新预约或上传。')
                        atomic_json(path, task)
                except (KeyError, ValueError):
                    pass
        self._init_schedules()
        self._reconcile_publication_holders(self.list_tasks())

    def settings(self, agent_id=None):
        config = self.library.config.get('ai', {})
        agent_id = agents.require_agent(agent_id or config.get('agentId', 'codex'))
        connections = agents.profiles(config)
        connection = connections[agent_id]
        home = Path(os.environ.get('CODEX_HOME', Path.home() / '.codex'))
        skill = config.get('skillPath') or str(home / 'skills/local-drama-workflow/SKILL.md')
        exe = connection['executable']
        shot_skills = [Path(skill).parent.parent / 'workrally-shotlist-video/SKILL.md',
                       home / 'skills/workrally-shotlist-video/SKILL.md']
        shot_skill = next((str(path) for path in shot_skills if path.is_file()), '')
        return {'codexExe': connections['codex']['executable'], 'skillPath': skill, 'model': connection['model'],
                'agentId': agent_id, 'agentExe': exe, 'agentArgs': connection['args'], 'agentConfigs': connections,
                'tencentPublisherRoot': str(config.get('tencentPublisherRoot') or ''),
                'revision': self.library.config_revision(),
                'agents': [{'id': key, 'name': value['name'], 'transport': value.get('transport', 'app-server'),
                            'ready': bool(connections[key]['executable'] and Path(connections[key]['executable']).is_file() and Path(skill).is_file())}
                           for key, value in agents.AGENTS.items()],
                'multiAgentSupported': True,
                'modelSelectionSupported': True,
                'publishSchedulingSupported': True,
                'publishCoverPreparationSupported': True,
                'coverSourceSelectionSupported': True,
                'coverImageFallbackSupported': True,
                'coverGenerationSupported': True,
                'coverImage': cover_image.public_config(self.cover_image_config(),
                                                        self._cover_image_credential_key()),
                'publicationVersionHandoffSupported': True,
                'publicationSessionRecoverySupported': True,
                'finalReviewSupported': True,
                'managerPublishSupported': True,
                'managerAccountProfilesSupported': True,
                'managerMultiAccountSameFinalSupported': True,
                'managerAccountSettingsSupported': True,
                'photoPostSupported': True,
                'scheduledManagerPublishSupported': True,
                'browserChannel': browser_channel.status(self.library.data_dir),
                'fullAccess': config.get('fullAccess', True) is True,
                'ready': bool(exe and Path(exe).is_file() and Path(skill).is_file()),
                'shotSkillPath': shot_skill, 'shotReady': bool(exe and Path(exe).is_file() and shot_skill),
                'downloadSupported': True,
                'browserHost': {'available': browser_host.browser_host_available(),
                                'scope': browser_host.executor_scope(),
                                'missingKeys': browser_host.missing_browser_access_keys(),
                                'outageAt': self.browser_outage_at},
                'provider': f'{agents.AGENTS[agent_id]["name"]} 当前配置（沿用该工具的登录状态与工具配置）'}

    def editing_cli(self):
        executable = Path(sys.executable).resolve()
        candidates = [directory / 'zly-edit.exe' for directory in list(executable.parents)[:3]]
        source_root = Path(__file__).resolve().parents[3]
        candidates.extend([source_root / 'desktop-drama-manager/tmp/target-build/release/zly-edit.exe',
                           source_root / 'desktop-drama-manager/src-tauri/target/release/zly-edit.exe'])
        return str(next((path for path in candidates if path.is_file()), ''))

    def save_settings(self, values):
        expected = str(values.get('expectedRevision') or '')
        if expected and expected != self.library.config_revision():
            raise FileExistsError('AI 设置刚被其他窗口修改，请刷新设置页后重试')
        agent_id = model_catalog.require_agent(values.get('agentId') or self.settings()['agentId'])
        model = model_catalog.validate_model(str(values.get('model') or ''))
        for key in (['skillPath'] if values.get('agentConfigs') else ['codexExe', 'skillPath']):
            value = str(values.get(key) or '').strip()
            if value and not Path(value).is_file():
                raise ValueError(f'文件不存在：{key}')
        with self.library.lock:
            previous = self.library.config.get('ai', {})
            connections = agents.profiles(previous)
            for key, entry in (values.get('agentConfigs') or {}).items():
                agents.require_agent(key)
                executable, args = agents.validate_connection(entry.get('executable', ''), entry.get('args', agents.AGENTS[key]['args']),
                                                              check_exists=key == agent_id)
                connections[key] = {'executable': executable, 'args': args,
                                    'model': model_catalog.validate_model(str(entry.get('model') or ''))}
            if not values.get('agentConfigs') and values.get('codexExe'):
                connections['codex']['executable'] = values['codexExe'].strip()
            connections[agent_id]['model'] = model
            self.library.config['ai'] = {**previous, 'codexExe': connections['codex']['executable'],
                'skillPath': str(values.get('skillPath') or '').strip(), 'model': model,
                'fullAccess': values.get('fullAccess', previous.get('fullAccess', True)) is True,
                'agentId': agent_id, 'agentConfigs': connections,
                'tencentPublisherRoot': str(values.get('tencentPublisherRoot') or previous.get('tencentPublisherRoot') or '').strip()}
            atomic_json(self.library.config_path, self.library.config)
        return self.settings()

    def save_cover_image_settings(self, values):
        expected = str(values.get('expectedRevision') or '')
        if expected and expected != self.library.config_revision():
            raise FileExistsError('封面生图设置刚被其他窗口修改，请刷新设置页后重试')
        with self.library.lock:
            ai = self.library.config.setdefault('ai', {})
            ai['coverImage'] = cover_image.update(ai.get('coverImage'),
                                                  self._cover_image_credential_key(), values or {})
            atomic_json(self.library.config_path, self.library.config)
        return cover_image.public_config(ai['coverImage'], self._cover_image_credential_key())

    def models(self, agent_id: str | None = None, executable: str | None = None, agent_exe=None, agent_args=None):
        settings = self.settings(agent_id)
        return model_catalog.load_models(agent_id or settings['agentId'],
                                         (agent_exe if agent_exe is not None else executable if executable is not None and settings['agentId'] == 'codex'
                                          else settings['agentExe']).strip(),
                                         str(self.library.data_dir), settings['agentArgs'] if agent_args is None else agent_args)

    def list_tasks(self):
        with self.lock:
            tasks = [read_json(p, {}) for p in self.directory.glob('*/task.json')]
            queued = sorted((t for t in tasks if t.get('status') == 'queued_for_publish'),
                            key=lambda t: t.get('publishQueue', {}).get('order', 0))
            for index, task in enumerate(queued, 1):
                task.setdefault('publishQueue', {})['position'] = index
            return sorted(tasks, key=lambda x: x.get('createdAt', ''), reverse=True)

    def refresh_tasks(self):
        with self.changed:
            self._reconcile_publication_holders(self.list_tasks())
            return self.list_tasks()

    def tasks_for_ui(self):
        """Task list carrying the very channel verdict the queue itself uses, so the interface
        never re-derives occupancy from the raw `held` flag and re-locks a released episode."""
        return [self._present(task) for task in self.refresh_tasks()]

    def _present(self, task: dict) -> dict:
        shown = dict(task)
        queue = task.get('publishQueue')
        if isinstance(queue, dict):
            shown['publishQueue'] = {**queue, 'holdsChannel': self._holds_publication_channel(task)}
        return shown

    def get(self, task_id: str):
        if not re.fullmatch(r'[a-f0-9]{32}', task_id):
            raise ValueError('任务 ID 无效')
        task = read_json(self.directory / task_id / 'task.json')
        if not task:
            raise ValueError('任务不存在')
        return task

    def _event_lines(self, task_id: str, path: Path) -> dict:
        """Cumulative complete lines, read incrementally so polling never re-reads the whole
        log. Only bytes up to the last newline are consumed; a shrunk file resets the cache.
        `skipped` counts lines evicted once the buffer passes its budget, keeping the
        `after` cursor aligned with the file's own line numbering."""
        cached = self._events_cache.get(task_id)
        try:
            stat = path.stat()
        except OSError:
            return cached or {'consumed': 0, 'skipped': 0, 'lines': []}
        if cached is None or stat.st_size < cached['consumed']:
            cached = {'consumed': 0, 'skipped': 0, 'lines': []}
            self._events_cache[task_id] = cached
        if stat.st_size > cached['consumed']:
            try:
                with path.open('rb') as stream:
                    stream.seek(cached['consumed'])
                    chunk = stream.read()
            except OSError:
                return cached
            complete, _, _ = chunk.rpartition(b'\n')
            if complete:
                cached['lines'].extend(complete.decode('utf-8', errors='replace').split('\n'))
                cached['consumed'] += len(complete) + 1
            budget = 8 * 1024 * 1024
            total = sum(len(line) for line in cached['lines'])
            while cached['lines'] and total > budget:
                total -= len(cached['lines'].pop(0))
                cached['skipped'] += 1
        return cached

    def events(self, task_id: str, after: int):
        self.get(task_id)
        state = self._event_lines(task_id, self.directory / task_id / 'events.jsonl')
        after = max(0, after)
        window = state['lines'][max(0, after - state['skipped']): max(0, after - state['skipped']) + 100]
        result = []
        for line in window:
            try:
                result.append(json.loads(line))
            except ValueError:
                pass
        return {'events': result, 'cursor': min(state['skipped'] + len(state['lines']), after + 100)}

    def _save(self, task):
        with self.lock:
            if task['id'] in self.cancelled and task.get('status') not in {'interrupted', 'schedule_cancelled'}:
                task['status'] = 'stopping'
            task['updatedAt'] = stamp()
            task['logPath'] = str(self.directory / task['id'])
            atomic_json(self.directory / task['id'] / 'task.json', task)

    def _event(self, task_id: str, text: str, kind='message'):
        # Only display agent messages and status; command outputs can contain credentials.
        with (self.directory / task_id / 'events.jsonl').open('a', encoding='utf-8') as stream:
            stream.write(json.dumps({'at': stamp(), 'kind': kind, 'text': text[:16000]}, ensure_ascii=False) + '\n')

    def start(self, project_id: str, episode: str, version: str, target: str, instruction: str,
              agent_id: str | None = None, model: str | None = None, cover_source: str = 'local'):
        cover_source = publication.require_cover_source(cover_source)
        root, _ = self.library.episode_root(project_id, episode)
        if not re.fullmatch(r'v\d{3,}', version) or target not in {'review', 'publish'}:
            raise ValueError('请选择明确的版本和执行终点')
        if len(instruction) > 12000:
            raise ValueError('补充要求过长')
        settings = self.settings(agent_id)
        if model is not None:
            settings['model'] = model_catalog.validate_model(model)
        if not settings['ready']:
            raise ValueError('请先在 AI 设置中指定当前 Agent 的程序路径和有效的 local-drama-workflow 技能')
        return self._create_task(root, project_id, episode, version, target, instruction, settings, cover_source=cover_source)

    def revise_shot(self, project_id: str, episode: str, file_id: str, instruction: str):
        instruction = instruction.strip()
        if not instruction or len(instruction) > 12000:
            raise ValueError('请填写 1–12000 字的镜头返修要求')
        with self.lock, self.library.lock:
            root, ep = self.library.episode_root(project_id, episode)
            detail = self.library.episode(project_id, episode)
            source = next((item for item in detail['videos'] if item['id'] == file_id and item['kind'] == 'video'), None)
            if not source:
                raise ValueError('返修原片不在当前分集，请重新选择镜头')
            path = safe_path(root, source['path'])
            if ep not in path.parents or not re.fullmatch(r'(?:U|SH)\d+', source['unit']):
                raise ValueError('请选择本集内带明确镜号的原片')
            if not source['exists'] and not source['assetId']:
                raise ValueError('原片不在本地且没有可追溯的资产 ID，无法返修')
            settings = self.settings()
            if not settings['shotReady']:
                raise ValueError('单镜头返修需要当前 Agent 和 workrally-shotlist-video 技能；请检查 AI 设置及技能安装')
            tasks = [task for task in self.list_tasks() if task.get('projectId') == project_id and task.get('episode') == episode]
            versions = [item.get('version', '') for item in detail['videos'] + detail['documents'] + detail['images'] + detail['workflows'] + tasks]
            number = max((int(match.group(1)) for version in versions if (match := re.fullmatch(r'v(\d+)', str(version), re.I))), default=0) + 1
            shot = {key: source[key] for key in ['id', 'unit', 'version', 'take', 'path', 'assetId', 'promptFile', 'sourceRecord', 'availability']}
            shot['sha256'] = digest(path) if source['exists'] else source['sha256']
            return self._create_task(root, project_id, episode, f'v{number:03d}', 'shot_revision', instruction,
                                     {**settings, 'skillPath': settings['shotSkillPath']}, shot=shot)

    def download_videos(self, project_id: str, episode: str, version: str = 'all', file_id: str | None = None):
        if version != 'all' and not re.fullmatch(r'v\d{3,}', version):
            raise ValueError('请选择全部或明确的原片版本')
        with self.lock, self.library.lock:
            root, ep = self.library.episode_root(project_id, episode)
            detail = self.library.episode(project_id, episode)
            items = [item for item in detail['videos'] if item['kind'] == 'video'
                     and (version == 'all' or item['version'] == version)]
            if file_id:
                items = [item for item in items if item['id'] == file_id]
                if not items or not items[0]['assetId']:
                    raise ValueError('请选择本集有资产 ID 的原片；来源不明确时无法单独补下载')
                version = items[0]['version']
            sources = []
            directory = safe_path(root, str(ep / '04_生成素材/视频'))
            for item in items:
                path = safe_path(root, item['path'])
                if ep not in path.parents or directory not in path.parents:
                    raise ValueError('下载记录中的原片路径不属于本集视频目录')
                for key in ['promptFile', 'sourceRecord']:
                    if item[key] and ep not in safe_path(root, item[key]).parents:
                        raise ValueError('下载记录中的来源文件不属于本集')
                sources.append({key: item[key] for key in ['id', 'unit', 'version', 'take', 'path', 'assetId',
                                                           'sha256', 'promptFile', 'sourceRecord', 'availability']})
            settings = self.settings()
            if not settings['shotReady']:
                raise ValueError('下载原片需要当前 Agent 和 workrally-shotlist-video 技能；请检查 AI 设置及技能安装')
            return self._create_task(root, project_id, episode, version, 'download', '',
                                     {**settings, 'skillPath': settings['shotSkillPath']},
                                     download={'scope': 'file' if file_id else 'episode', 'items': sources})

    def delete_video(self, project_id: str, episode: str, file_id: str):
        with self.lock, self.library.lock:
            root, _ = self.library.episode_root(project_id, episode)
            self._assert_episode_available(root, project_id, episode)
            return self.library.delete_video(project_id, episode, file_id)

    def delete_finals(self, project_id: str, episode: str, file_ids, confirm: str = ''):
        with self.lock, self.library.lock:
            root, _ = self.library.episode_root(project_id, episode)
            self._assert_episode_available(root, project_id, episode)
            return self.library.delete_finals(project_id, episode, file_ids, confirm)

    def delete_project_finals(self, project_id: str, targets, confirm: str = ''):
        with self.lock, self.library.lock:
            root = self.library.project(project_id)
            episodes = []
            for raw in targets or []:
                if not isinstance(raw, dict):
                    continue
                episode = str(raw.get('episode') or '').strip().upper()
                if episode and episode not in episodes:
                    episodes.append(episode)
            for episode in episodes:
                self.library.episode_root(project_id, episode)
                self._assert_episode_available(root, project_id, episode)
            return self.library.delete_project_finals(project_id, targets, confirm)

    def delete_episode(self, project_id: str, episode: str, confirm: str = ''):
        with self.lock, self.library.lock:
            root, _ = self.library.episode_root(project_id, episode)
            self._assert_episode_available(root, project_id, episode)
            return self.library.delete_episode(project_id, episode, confirm)

    def delete_episodes(self, project_id: str, episodes, confirm: str = ''):
        with self.lock, self.library.lock:
            for raw in episodes or []:
                episode = str(raw or '').strip().upper()
                if not episode:
                    continue
                root, _ = self.library.episode_root(project_id, episode)
                self._assert_episode_available(root, project_id, episode)
            return self.library.delete_episodes(project_id, episodes, confirm)

    def _task_belongs_to(self, task: dict, project_id: str, root: Path) -> bool:
        """Match a task by recorded project id, falling back to its recorded project root."""
        if task.get('projectId') == project_id:
            return True
        recorded = task.get('projectRoot')
        if not isinstance(recorded, str) or not recorded.strip():
            return False
        try:
            return Path(recorded).resolve() == root.resolve()
        except (OSError, ValueError):
            return False

    def _purge_project_tasks(self, root: Path, project_id: str) -> tuple[int, list[str]]:
        """Remove this project's finished AI task records and logs; active ones are refused earlier."""
        removed, failed = 0, []
        for path in sorted(self.directory.glob('*/task.json')):
            task = read_json(path, {})
            if not isinstance(task, dict) or not self._task_belongs_to(task, project_id, root):
                continue
            task_id = str(task.get('id') or path.parent.name)
            try:
                shutil.rmtree(path.parent)
            except OSError as error:
                failed.append(f'{task_id}：{error}')
                continue
            removed += 1
            self.cancelled.discard(task_id)
            self.clients.pop(task_id, None)
            self.workers.discard(task_id)
            self.requests.pop(task_id, None)
        return removed, failed

    def delete_project(self, project_id: str, confirm: str = ''):
        """Delete one whole project only when no task of it is occupied, then drop its task records."""
        with self.lock, self.library.lock:
            root = self.library.project(project_id)
            if any(project_root == root for project_root, _ in self.cover_generations):
                raise FileExistsError('本剧正在生成封面，请稍后再删除剧目')
            occupied = []
            for task in self.list_tasks():
                if not self._task_belongs_to(task, project_id, root):
                    continue
                if (task.get('status') in ACTIVE | {SCHEDULE_WAITING} or task.get('id') in self.clients
                        or task.get('id') in self.workers or self._holds_publication_channel(task)):
                    occupied.append(str(task.get('id') or ''))
            if occupied:
                raise FileExistsError(f'本剧还有 {len(occupied)} 个 AI 任务正在运行、等待回答或等待定时发布；'
                                      '请先在“AI 制作任务”里处理完再删除整部剧')
            result = self.library.delete_project(project_id, confirm)
            removed, failed = self._purge_project_tasks(root, project_id)
            result['tasksRemoved'] = removed
            if failed:
                note = f'部分任务记录未能清理：{"；".join(failed[:3])}'
                result['warning'] = f'{result["warning"]}；{note}' if result.get('warning') else note
            return result

    def rename_project(self, project_id: str, new_name: str) -> dict:
        """Rename one project only when no task of it is occupied, then re-point its task records.

        Task records store the project id, name and absolute root; renaming changes all
        three, so the records are updated in place and older AI tasks stay resumable and
        attributable after the rename.
        """
        with self.lock, self.library.lock:
            root = self.library.project(project_id)
            if any(project_root == root for project_root, _ in self.cover_generations):
                raise FileExistsError('本剧正在生成封面，请稍后再重命名剧目')
            occupied = []
            for task in self.list_tasks():
                if not self._task_belongs_to(task, project_id, root):
                    continue
                if (task.get('status') in ACTIVE | {SCHEDULE_WAITING} or task.get('id') in self.clients
                        or task.get('id') in self.workers or self._holds_publication_channel(task)):
                    occupied.append(str(task.get('id') or ''))
            if occupied:
                raise FileExistsError(f'本剧还有 {len(occupied)} 个 AI 任务正在运行、等待回答或等待定时发布；'
                                      '请先在“AI 制作任务”里处理完再重命名剧目')
            result = self.library.rename_project(project_id, new_name)
            new_root = Path(result['path'])
            updated_tasks = []
            for path in sorted(self.directory.glob('*/task.json')):
                task = read_json(path, {})
                if not isinstance(task, dict) or not self._task_belongs_to(task, project_id, root):
                    continue
                if result.get('projectId'):
                    task['projectId'] = result['projectId']
                task['projectName'] = result['name']
                task['projectRoot'] = str(new_root)
                atomic_json(path, task)
                updated_tasks.append(str(task.get('id') or path.parent.name))
            result['tasksUpdated'] = updated_tasks
            return result

    def _create_task(self, root: Path, project_id: str, episode: str, version: str, target: str,
                     instruction: str, settings: dict, *, shot: dict | None = None, download: dict | None = None,
                     schedule: dict | None = None, reviewed_final: dict | None = None, cover_source: str = 'local'):
        cover_source = publication.require_cover_source(cover_source)
        with self.lock:
            self._assert_episode_available(root, project_id, episode)
            task = {'id': uuid.uuid4().hex, 'projectId': project_id, 'projectName': root.name,
                    'projectRoot': str(root), 'episode': episode, 'version': version, 'target': target,
                    'instruction': instruction, 'createdAt': stamp(), 'status': 'starting', 'sessionId': '',
                    'message': '正在启动本机 Agent', 'settings': settings, 'phase': 'production',
                    'agentId': settings.get('agentId', 'codex'), 'model': settings.get('model', '')}
            if shot is not None:
                task.update(shot=shot, skillName='workrally-shotlist-video', message=f"正在启动 {shot['unit']} 的单镜头返修")
            if download is not None:
                task.update(download=download, skillName='workrally-shotlist-video', message='正在启动已有原片下载')
            if schedule is not None:
                task.update(schedule=schedule, status=SCHEDULE_WAITING, phase='publication', stage='等待定时发布',
                            message='已预约抖音发布，将自动准备缺失封面并在设定时间发布已有成片。')
            if reviewed_final is not None:
                task['reviewedFinal'] = reviewed_final
            if target in {'review', 'publish'}:
                task['coverSource'] = cover_source
                if schedule is not None and publication.recommended_covers(task):
                    task['message'] = '已预约抖音发布，到点后使用 AI 智能推荐首图设置横、竖封面。'
            task['editingCli'] = self.editing_cli()
            task['editingDataDir'] = str(self.library.data_dir)
            atomic_json(self.directory / task['id'] / 'result-schema.json', {
                'type': 'object', 'additionalProperties': False,
                'properties': {'status': {'type': 'string', 'enum': (['completed', 'needs_user', 'blocked', 'failed'] if download is not None
                                                                  else ['completed', 'ready_to_publish', 'needs_user', 'blocked', 'failed'])},
                               'summary': {'type': 'string'}, 'stage': {'type': 'string'}},
                'required': ['status', 'summary', 'stage']})
            self._save(task)
            if schedule is None:
                self._launch(task, False, '')
            return self.get(task['id'])

    def _assert_episode_available(self, root: Path, project_id: str, episode: str, exclude='', *, allow_cover_generation=False):
        if not allow_cover_generation and (root.resolve(), episode.upper()) in self.cover_generations:
            raise FileExistsError(f'{root.name} {episode} 正在生成封面，请稍后重试')
        for other in self.list_tasks():
            if other.get('id') == exclude:
                continue
            occupied = (other.get('status') in ACTIVE | {SCHEDULE_WAITING} or other.get('id') in self.clients
                        or other.get('id') in self.workers or self._holds_publication_channel(other))
            same_project = (other.get('projectId') == project_id or
                            (other.get('projectRoot') and Path(other['projectRoot']).resolve() == root.resolve()))
            if occupied and same_project and str(other.get('episode', '')).upper() == episode.upper():
                raise FileExistsError(f'{root.name} {episode} 已有 AI 任务运行、排队或等待发布核对；请先处理该集原任务。其他集数可并行制作')

    def _launch(self, task: dict, resume: bool, instruction: str):
        self.workers.add(task['id'])
        def work():
            try:
                self._run(task, resume, instruction)
            finally:
                with self.changed:
                    self.workers.discard(task['id'])
                    self.cancelled.discard(task['id'])
                    self.changed.notify_all()
        try:
            threading.Thread(target=work, daemon=True).start()
        except Exception:
            self.workers.discard(task['id'])
            task.update(status='failed', message='无法启动 AI 执行线程，请继续原任务')
            self._save(task)
            raise

    def resume(self, task_id: str, instruction: str, model: str | None = None, cover_source: str | None = None):
        with self.lock:
            task = self.get(task_id)
            if task.get('publishChannel') == 'manager':
                raise ValueError('管理器浏览器发布任务不使用 AI 会话续跑；请使用确认发布、重新准备或放弃本次准备')
            if task.get('manualPublication'):
                raise ValueError('本集本版本已人工标记发布完成，不能再次续跑发布')
            if task.get('sessionCleanup'):
                raise ValueError('发布已完成并已进入会话清理，请使用清理入口重试，不能继续发布会话')
            if task.get('schedule') and task.get('status') in SCHEDULE_EDITABLE:
                raise ValueError('预约尚未开始发布，请使用改期或重新预约，不要提前续跑发布')
            model_catalog.require_agent(task.get('settings', {}).get('agentId', 'codex'))
            if task_id in self.clients or task_id in self.workers:
                raise FileExistsError('Agent 执行连接仍在运行或收尾，请稍后继续原会话')
            if not task.get('sessionId') or task['status'] in ACTIVE:
                raise ValueError('当前任务不能续跑；请查看任务结果')
            root, _ = self.library.episode_root(task['projectId'], task['episode'])
            if task.get('target') == 'publish':
                try:
                    manually_published = publication.manual_confirmation(publication.workflow(task))
                except (ValueError, OSError):
                    manually_published = None
                if manually_published:
                    raise ValueError('本集本版本已人工标记发布完成，不能再次续跑发布')
            self._assert_episode_available(root, task['projectId'], task['episode'], task_id)
            if any(t.get('id') != task_id and t.get('sessionId') == task['sessionId']
                   and t.get('settings', {}).get('agentId', 'codex') == task['settings'].get('agentId', 'codex')
                   and (t.get('status') in ACTIVE or t.get('id') in self.clients or t.get('id') in self.workers)
                   for t in self.list_tasks()):
                raise FileExistsError('原 Agent 会话仍由另一任务使用，请先处理原任务')
            if cover_source is not None:
                cover_source = publication.require_cover_source(cover_source)
                if cover_source != task.get('coverSource', 'local'):
                    if task.get('schedule') or task.get('target') not in {'review', 'publish'}:
                        raise ValueError('当前任务不能更改封面来源；定时预约请取消后重新选择')
                    state = publication.workflow(task) if final_review.workflow_path(task).is_file() else {}
                    if ((task.get('publishQueue') or {}).get('attempted')
                            or (state.get('publication') or {}).get('status') in publication.PENDING_PUBLICATION):
                        raise ValueError('本任务已有发布现场，请先核对原提交结果，不能更改封面来源')
                    task['coverSource'] = cover_source
            if model is not None and model.strip():
                task['settings']['model'] = model_catalog.validate_model(model)
                task['model'] = task['settings']['model']
            task.update(status='starting', message='正在继续原 Agent 会话')
            self._save(task)
            self._launch(task, True, instruction[:12000])
            return self.get(task['id'])

    def stop(self, task_id: str):
        with self.lock:
            task = self.get(task_id)
            if task.get('status') == SCHEDULE_WAITING:
                task.update(status='schedule_cancelled', stage='预约已取消', message='已取消定时发布，成片、封面与工作流保留。')
                self._save(task)
                self._schedule_wake.set()
                return task
            client = self.clients.get(task_id)
            if task['status'] not in ACTIVE or (not client and task_id not in self.workers):
                raise ValueError('任务当前没有运行')
            queued = task['status'] == 'queued_for_publish'
            self.cancelled.add(task_id)
            if task.get('publishChannel') == 'manager':
                message = '正在停止 AI 补齐发布文案' if (task.get('copyFill') or {}).get('state') == 'running' \
                    else '正在停止管理器发布准备，发布尚未点击'
            else:
                message = '正在取消发布排队，制作结果与原会话保留' if queued else '正在停止 AI；已提交的平台任务仍需核对'
            task.update(status='stopping', message=message)
            self._save(task)
            self.changed.notify_all()
            if client:
                client.interrupt()
            return task

    def pending_requests(self, task_id: str):
        self.get(task_id)
        with self.lock:
            requests = self.requests.get(task_id, {})
            result = []
            for key, request in requests.items():
                if request['method'] in approvals.METHODS:
                    result.append(approvals.view(request, key))
                else:
                    result.append({'id': key, 'kind': 'unsupported', 'method': request['method'],
                                   'title': '需要在原 Agent 中处理的交互', 'canAccept': False,
                                   'reason': ('此 Agent 只提供永久授权选项；管理器不会修改永久规则，可取消本请求并在原工具中检查权限配置。' if request['method'] == 'acp/unsupported_persistent_permission' else '当前管理端尚不支持此请求。可结束此请求并查看执行结果，或停止任务后在原 Agent 中继续。')})
            return result

    def reply_request(self, task_id: str, request_id: str, action: str, answers=None, content=None):
        # Snapshot and validate under the lock, but write to the child pipe outside of it:
        # a hung agent process blocks the pipe write and must not stall every runner
        # endpoint or the scheduler behind runner.lock.
        with self.lock:
            task = self.get(task_id)
            client = self.clients.get(task_id)
            request = self.requests.get(task_id, {}).get(request_id)
            if not client or client.disconnected.is_set() or not request or task['status'] not in ACTIVE:
                raise FileExistsError('此授权请求已经结束或失效，请刷新任务状态')
            if request['method'] not in approvals.METHODS:
                if action not in {'decline', 'cancel'}:
                    raise ValueError('当前版本不支持批准此请求')
            else:
                reply = approvals.response(request, action, answers, content)
        if request['method'] not in approvals.METHODS:
            client.reject_unsupported(request['id'])
        else:
            client.respond(request['id'], reply)
        with self.lock:
            if self.requests.get(task_id, {}).get(request_id) is not request:
                return {'submitted': True}
            self.requests[task_id].pop(request_id, None)
            task = self.get(task_id)
            task['pendingRequestCount'] = len(self.requests[task_id])
            if task['status'] in ACTIVE:
                task.update(status='waiting_for_input' if task['pendingRequestCount'] else 'running',
                            message='正在等待你的其他回复' if task['pendingRequestCount'] else '已提交你的回复，Agent 正在继续原任务')
            self._save(task)
            self._event(task_id, '已提交用户回复。授权只针对原请求，不记录回复正文。', 'status')
            return {'submitted': True}

    def _on_request(self, task: dict, request: dict):
        # The full-access auto reply writes to the child pipe outside of runner.lock: the
        # reader thread calling this runs for every agent event, and a blocked pipe write
        # under the lock would freeze the whole task surface.
        auto_reply, client = None, None
        with self.lock:
            if self.get(task['id']).get('status') == 'stopping':
                return
            if task.get('sessionId') and (request.get('params') or {}).get('threadId') not in {None, task['sessionId']}:
                return
            if task.get('execution', {}).get('fullAccess'):
                auto_reply = approvals.automatic_response(request)
                client = self.clients.get(task['id'])
                if auto_reply is None or not client or client.disconnected.is_set():
                    auto_reply, client = None, None
            if auto_reply is None:
                key = uuid.uuid4().hex
                self.requests.setdefault(task['id'], {})[key] = request
                task.update(status='waiting_for_input', pendingRequestCount=len(self.requests[task['id']]),
                            message='Agent 需要你的授权或回答；请在下方处理，等待不会视为拒绝。')
                self._save(task)
                self._event(task['id'], '收到交互请求，等待用户明确处理。', 'status')
        if auto_reply is not None and client is not None:
            client.respond(request['id'], auto_reply)
            self._event(task['id'], '已按完全访问设置允许当前操作，Agent 正在继续。', 'status')

    def _on_event(self, task: dict, method: str, params: dict, result: dict):
        if task.get('sessionId') and params.get('threadId') and params['threadId'] != task['sessionId'] and method != 'serverRequest/resolved':
            return
        if method == 'item/completed':
            item = params.get('item') or {}
            if item.get('type') == 'agentMessage':
                text = str(item.get('text') or '')
                self._event(task['id'], text)
                if item.get('phase') in {None, 'final_answer'}:
                    try:
                        parsed = json.loads(text)
                        if isinstance(parsed, dict) and {'status', 'summary', 'stage'} <= set(parsed):
                            result.update(parsed)
                    except ValueError:
                        pass
            elif item.get('type') == 'mcpToolCall' and item.get('status') == 'failed':
                raw = json.dumps(item.get('result') or item.get('error') or {}, ensure_ascii=False)
                if 'origin approval gate' in raw or 'declined permission' in raw:
                    origins = re.findall(r'https://[A-Za-z0-9.-]+(?::\d+)?', raw)
                    with self.lock:
                        task['permissionIssue'] = {'kind': 'browser', 'origins': list(dict.fromkeys(origins)),
                                                   'message': '浏览器权限未获批准；此结果不证明你点击过拒绝。需通过正常授权界面处理后继续。'}
                        self._save(task)
        elif method == 'serverRequest/resolved':
            with self.lock:
                pending = self.requests.get(task['id'], {})
                for key, request in list(pending.items()):
                    if request['id'] == params.get('requestId'):
                        pending.pop(key, None)
                task['pendingRequestCount'] = len(pending)
                if task.get('status') == 'waiting_for_input' and not pending:
                    task.update(status='running', message='交互请求已结束，Agent 正在继续')
                self._save(task)
        elif method == 'error':
            self._event(task['id'], approvals.redacted(str((params.get('error') or {}).get('message') or 'Codex 执行出错')), 'status')

    def _prompt(self, task, resume: bool, extra: str):
        return runner_prompts.prompt(task, resume, extra, self.library,
                                     schedule_cover_prompt=self._schedule_cover_prompt)

    @staticmethod
    def _automation_prompt(task: dict):
        return runner_prompts.automation_prompt(task)

    @staticmethod
    def _access_prompt(task: dict):
        return runner_prompts.access_prompt(task)

    def _fill_copy_prompt(self, task: dict, resume: bool, extra: str):
        return runner_prompts.fill_copy_prompt(task, resume, extra)

    def _shot_prompt(self, task: dict, resume: bool, extra: str):
        return runner_prompts.shot_prompt(task, resume, extra)

    def _download_prompt(self, task: dict, resume: bool, extra: str):
        return runner_prompts.download_prompt(task, resume, extra)

    def _adopt_publication_successor(self, task: dict):
        if task.get('reviewedFinal'):
            return False
        with self.changed:
            if task['id'] in self.cancelled:
                return False
            successor = publication.publication_successor(task)
            if not successor:
                return False
            self._assert_episode_available(Path(task['projectRoot']).resolve(), task['projectId'], task['episode'], task['id'])
            previous = task['version']
            task.setdefault('versionTransitions', []).extend(
                {**step, 'at': stamp(), 'reason': 'verified_replacement',
                 'finalVideoPath': successor['path'], 'finalVideoSha256': successor['sha256']}
                for step in successor['chain'])
            task.update(version=successor['version'], readyForPublication=True, stage='已衔接采用成片',
                        message=f"{previous} 已由 {successor['version']} 正式替代，原任务将继续发布当前采用成片。")
            self._save(task)
            self._event(task['id'], task['message'], 'status')
            return True

    def _enqueue_publication(self, task: dict):
        final_review.validate(task)
        self._adopt_publication_successor(task)
        state = publication.workflow(task)
        if publication.confirmed(state):
            if publication.manual_confirmation(state):
                self._complete_manual_publication(task, state)
            else:
                task.update(status='completed', stage='发布核验完成', message='本版本已有真实发布核验记录，本轮未重复提交。')
            self._save(task)
            return False
        publication.validate_ready(state, task=task)
        account = publication.publishing_account(state)
        with self.changed:
            if self.get(task['id']).get('status') == 'stopping':
                return False
            queue = task.get('publishQueue', {})
            held = queue.get('state') == 'held'
            if held and publication.account_key(queue.get('account', '')) != publication.account_key(account):
                raise ValueError('原发布现场的账号与当前工作流不一致，请先核对原发布记录')
            order = queue.get('order') if held or queue.get('state') == 'queued' else None
            if not order:
                order = max((t.get('publishQueue', {}).get('order', 0) for t in self.list_tasks()), default=0) + 1
            queue.pop('waitingFor', None)
            queue.pop('notBefore', None)
            queue.pop('releaseReason', None)
            queue.pop('releasedAt', None)
            task.update(phase='publication', status='queued_for_publish', stage='等待发布',
                        message=f'制作已完成，账号「{account}」正在排队；轮到后自动继续原会话发布。',
                        publishQueue={**queue, 'account': account, 'order': order, 'queuedAt': queue.get('queuedAt') if held else stamp(),
                                      'state': 'held' if held else 'queued', 'attempted': queue.get('attempted', False) if held else False})
            self._save(task)
            self._event(task['id'], task['message'], 'status')
            self.changed.notify_all()
            return True

    def _publication_deadline(self, task: dict, state: dict, tasks: list[dict]):
        account = task['publishQueue']['account']
        if not publication.cooldown_enabled(task, account):
            return 0.0
        deadline = publication.cooldown_until(task, manager_publications.publication_view(task, state))
        for other in tasks:
            if other['id'] == task['id'] or publication.account_key(other.get('publishQueue', {}).get('account', '')) != publication.account_key(account):
                continue
            other_state = publication.workflow(other)
            deadline = max(deadline, publication.cooldown_until(other, manager_publications.publication_view(other, other_state)))
        return deadline

    # Preparation states that keep a real Douyin publish tab open in the shared Chrome.
    LIVE_PREPARATION_STATES = {'preparing', 'awaiting_publish_confirm', 'publishing', 'unverified'}

    def _turn_proved_no_submission(self, other: dict) -> bool:
        """True when the durable workflow shows nothing was ever submitted for this edition."""
        if other.get('status') not in {'blocked', 'needs_user'} or other.get('pendingRequestCount'):
            return False
        try:
            state = publication.workflow(other)
        except (KeyError, ValueError, OSError):
            return False
        # The workflow skill persists the publishing intent before it drives Chrome, so an empty
        # publication record is disk evidence that no submit ran. A turn that actually submitted
        # always leaves `publication.status` behind, even when the receipt never came back.
        if manager_publications.entry_for_task(other, state).get('status'):
            return False
        try:
            preparation = self._manager_preparation(other)
        except (KeyError, ValueError, OSError):
            return False
        return not self._manager_has_click(preparation)

    def _holds_publication_channel(self, other: dict) -> bool:
        """True only while another episode is genuinely holding the shared publish channel."""
        if other.get('target') != 'publish':
            return False
        queue = other.get('publishQueue') or {}
        if queue.get('state') == 'running':
            return True
        if queue.get('state') != 'held':
            return False
        other_id = other.get('id')
        if other_id in self.workers or other_id in self.clients:
            return True
        # A submitted publication turn with no receipt yet must keep the channel: releasing it
        # would let the next episode publish while this one may already be live on the platform.
        # An ended turn whose workflow carries no publish intent proved that nothing submitted.
        if queue.get('attempted') and not self._turn_proved_no_submission(other):
            return True
        # Never-submitted wreckage only reserves Chrome while a publish tab is actually open.
        if other.get('publishChannel') != 'manager':
            return False
        try:
            preparation = self._manager_preparation(other)
        except (KeyError, ValueError, OSError):
            return False
        return preparation.get('state') in self.LIVE_PREPARATION_STATES

    def _publication_blocker(self, tasks: list[dict], task: dict) -> dict | None:
        """The live channel holder, if any; otherwise the earliest episode still in line."""
        blocker = next((other for other in tasks
                        if other.get('id') != task.get('id') and self._holds_publication_channel(other)), None)
        if blocker:
            return blocker
        # Nobody is holding the browser: keep fair order between episodes that are all waiting.
        queue = task.get('publishQueue') or {}
        if queue.get('state') == 'held':
            return None
        order = queue.get('order', 0)
        return next((other for other in tasks if other.get('id') != task.get('id')
                     and other.get('status') == 'queued_for_publish'
                     and (other.get('publishQueue') or {}).get('order', 0) < order), None)

    def _reconcile_publication_holders(self, tasks: list[dict]):
        """Release idle verified editions and explicitly unsubmitted paused intents."""
        with self.changed:
            busy = self.workers | self.clients.keys()
            busy_sessions = {(task.get('settings', {}).get('agentId', 'codex'), task.get('sessionId'))
                             for task in tasks if task['id'] in busy}
            released = False
            for task in tasks:
                queue = task.get('publishQueue') or {}
                if (task.get('target') != 'publish' or queue.get('state') != 'held'
                        or task['id'] in busy
                        or (task.get('sessionId') and (task.get('settings', {}).get('agentId', 'codex'), task['sessionId']) in busy_sessions)):
                    continue
                try:
                    state = publication.workflow(task)
                    scoped = task.get('managerTargetAccount')
                    view = manager_publications.publication_view(task, state)
                    if (self._manager_task_confirmed(task, state) if scoped else publication.confirmed(state)):
                        if publication.manual_confirmation(view):
                            self._complete_manual_publication(task, view)
                        else:
                            queue['state'] = 'done'
                            task.update(status='completed', stage='发布核验完成', pendingRequestCount=0,
                                        message='本版本已有真实 creator_ui 发布终态，已释放旧任务的发布队列占用；未重复提交。')
                    elif publication.paused_before_submission(task, view):
                        self._yield_unsubmitted_publication(task)
                    else:
                        continue
                except (KeyError, ValueError, OSError):
                    continue  # Missing or invalid evidence must keep the browser reserved.
                queue.pop('waitingFor', None)
                queue.pop('notBefore', None)
                self._save(task)
                self._event(task['id'], '回执明确记录尚未点击发布，已释放发布队列占用；原任务仍待处理，原会话和草稿保留。'
                            if queue.get('releaseReason') == 'not_submitted' else task['message'], 'status')
                released = True
            if released:
                self.changed.notify_all()

    def _note_browser_outage(self, task: dict):
        """Remember a turn that proved this process cannot reach Chrome, so the queue stops re-trying."""
        if task.get('stage') == 'browser_connection' and browser_host.browser_channel_blocked(task.get('message')):
            self.browser_outage_at = stamp()

    def _browser_host_gate(self, task: dict):
        """Hold the slot instead of spending another turn on a channel this process already proved absent."""
        if task['target'] != 'publish' or task.get('phase', 'production') != 'publication':
            return False
        if task.get('settings', {}).get('agentId', task.get('agentId', 'codex')) != 'codex':
            return False
        return bool(self.browser_outage_at) and browser_host.executor_scope() != 'user'

    def _wait_for_publication(self, task: dict):
        with self.changed:
            while self.get(task['id']).get('status') != 'stopping':
                tasks = self.list_tasks()
                self._reconcile_publication_holders(tasks)
                queue = task['publishQueue']
                # Publish as soon as the shared Chrome is free. Never-submitted holds left by
                # failed turns no longer hold this episode back; waiting episodes keep their order.
                blocker = self._publication_blocker(tasks, task)
                if blocker:
                    waiting_for = f"{blocker.get('projectName', '')} {blocker.get('episode', '')}"
                    if queue.get('waitingFor') != waiting_for:
                        queue['waitingFor'] = waiting_for
                        self._save(task)
                    self.changed.wait(30)
                    continue
                queue.pop('waitingFor', None)
                # Re-read immediately before granting the slot: files may change while queued.
                self._adopt_publication_successor(task)
                state = publication.workflow(task)
                if publication.confirmed(state):
                    if publication.manual_confirmation(state):
                        self._complete_manual_publication(task, state)
                    else:
                        task.update(status='completed', stage='发布核验完成', message='本版本已完成真实发布核验，无需再次提交。')
                    queue['state'] = 'done'
                    self._save(task)
                    return False
                publication.validate_ready(state, task=task)
                final_review.validate(task)
                self._check_schedule_snapshot(task)
                if publication.account_key(publication.publishing_account(state)) != publication.account_key(queue['account']):
                    raise ValueError('排队期间发布账号发生变化，请核对账号后继续原会话')
                pending = (state.get('publication') or {}).get('status') in publication.PENDING_PUBLICATION
                deadline = 0 if pending or queue['state'] == 'held' else self._publication_deadline(task, state, tasks)
                if deadline > time.time():
                    queue['notBefore'] = publication.display_time(deadline)
                    self._save(task)
                    self.changed.wait(max(.01, min(30, deadline - time.time())))
                    continue
                queue.pop('notBefore', None)
                if self._browser_host_gate(task):
                    queue['state'] = 'held'
                    task.update(status='blocked', stage='browser_connection',
                                message='本集本版尚未发布。本管理器进程已确认拿不到可用的 Chrome 浏览器通道'
                                        '（The browser access host is unavailable），队列中的后续任务不再重复启动'
                                        '发布回合、不上传或提交。请对本任务点「在 Codex 桌面继续」，由已授权的桌面'
                                        '会话完成本版发布并记录真实回执；原会话、发布队列与人工审看记录均已保留。')
                    self._save(task)
                    self._event(task['id'], task['message'], 'status')
                    return False
                queue.update(state='running', startedAt=stamp())
                task.update(status='starting', stage='发布中', message=f"已轮到账号「{queue['account']}」，正在继续原会话发布。")
                self._save(task)
                self._event(task['id'], task['message'], 'status')
                return True
            return False

    def _yield_unsubmitted_publication(self, task: dict):
        queue = task['publishQueue']
        queue.update(state='paused', releaseReason='not_submitted', releasedAt=stamp())
        queue.pop('waitingFor', None)
        queue.pop('notBefore', None)

    def _finish_publication(self, task: dict):
        queue = task.get('publishQueue')
        if not queue:
            return
        try:
            state = publication.workflow(task)
        except ValueError:
            state = {}
        if publication.confirmed(state):
            if publication.manual_confirmation(state):
                self._complete_manual_publication(task, state)
            else:
                queue['state'] = 'done'
        elif publication.paused_before_submission(task, state):
            self._yield_unsubmitted_publication(task)
        elif queue.get('attempted') or (state.get('publication') or {}).get('status') in publication.PENDING_PUBLICATION:
            queue['state'] = 'held'
            if task.get('status') == 'completed':
                task.update(status='needs_user', stage='等待发布核对', message='缺少真实 creator_ui 发布核验记录；已保留发布现场，请继续原会话核对，后续发布正在等待。')
        else:
            queue['state'] = 'cancelled' if task.get('status') == 'stopping' else 'paused'
        self._save(task)

    def _prepare_cover_recovery(self, task: dict, *, limit=COVER_RECOVERY_LIMIT):
        if publication.recommended_covers(task):
            return False
        state = publication.workflow(task)
        missing = publication.missing_covers(task, state)
        with self.lock:
            if self.get(task['id']).get('status') == 'stopping':
                return False
            recovery = task.setdefault('automation', {}).setdefault('coverRecovery', {'attempts': 0})
            previous = read_json(self.directory / task['id'] / 'result.json', {})
            recovery['lastError'] = str(previous.get('summary') or task.get('message', ''))
            if recovery['attempts'] >= limit and missing:
                recovery['state'] = 'exhausted'
                task.update(status='blocked', stage='封面自动恢复未完成',
                            message=('封面已自动准备并恢复一次，仍未完成。' if task.get('schedule') else '封面已自动恢复一次，仍未完成。')
                                    + '已保留成片、封面与失败原因，请在本程序查看日志或补充已有结果；不会循环生图或重复发布。')
                self._save(task)
                self._event(task['id'], task['message'], 'status')
                return False
            recovery.update(attempts=recovery['attempts'] + 1, state='running',
                            orientations=missing, startedAt=stamp())
            task.update(status='starting', stage='自动补齐封面',
                        message=('正在自动补齐缺失封面，完成后等待设定时间并继续原会话发布。' if task.get('schedule') else
                                 '正在原会话自动补齐缺失封面，完成后将自动排队发布，无需补充续跑口令。'))
            self._save(task)
            self._event(task['id'], task['message'], 'status')
            return True

    def _run_production(self, task: dict, resume: bool, extra: str):
        recover = (resume and task['target'] == 'publish' and task.get('stage') == 'cover_recovery'
                   and not extra.strip() and not publication.recommended_covers(task))
        while True:
            if recover and not self._prepare_cover_recovery(task):
                return
            self._run_turn(task, resume, extra)
            if task['target'] == 'download' and task.get('status') == 'completed':
                self._verify_download(task)
            if (task['target'] != 'publish' or publication.recommended_covers(task) or task.get('stage') != 'cover_recovery'
                    or task.get('status') not in {'needs_user', 'blocked'}):
                return
            # This exact stage is also returned by older cover-recovery turns.
            # Never infer authorization from a general question or a login failure.
            recover, resume = True, True

    def _verify_download(self, task: dict):
        """A finished AI turn alone cannot prove that the requested files arrived."""
        root, ep = self.library.episode_root(task['projectId'], task['episode'])
        directory = safe_path(root, str(ep / '04_生成素材/视频'))
        sources = task['download']['items']
        local_ids = {item['id'] for item in sources if item['availability'] == 'local'}
        delivered = []
        for item in self.library.episode(task['projectId'], task['episode'])['videos']:
            if (item['kind'] != 'video' or not item['exists'] or not item['size']
                    or (task['version'] != 'all' and item['version'] != task['version'])):
                continue
            path = safe_path(root, item['path'])
            if ep not in path.parents or directory not in path.parents:
                continue
            if item['sha256']:
                if digest(path) != item['sha256']:
                    continue
            elif item['id'] not in local_ids:
                continue
            delivered.append(item)
        missing = [source for source in sources if not any(
            (item['id'] == source['id'] or (source['assetId'] and item['assetId'] == source['assetId']
                                           and item['version'] == source['version']))
            and (not source['sha256'] or digest(safe_path(root, item['path'])) == source['sha256'])
            for item in delivered)]
        if missing or not delivered:
            reason = (f'{len(missing)} 条登记原片尚未在本地核验' if missing else
                      '没有找到带有效 SHA-256 交付记录的本地原片')
            task.update(status='blocked', stage='下载尚未完成',
                        message=f'本轮下载交付检查未通过：{reason}；'
                                '请查看下载日志并继续原会话补齐。已有文件与记录已保留。')
            self._save(task)

    def _run(self, task: dict, resume: bool, extra: str):
        try:
            if (resume and task['target'] == 'publish' and task.get('phase', 'production') == 'production'
                    and self._adopt_publication_successor(task) and not extra.strip()):
                task['phase'] = 'publication'
                self._save(task)
            if task.get('schedule') and task.get('phase') == 'cover_preparation':
                self._run_schedule_preparation(task, resume, extra)
                return
            if task['target'] != 'publish' or task.get('phase', 'production') == 'production':
                self._run_production(task, resume, extra)
                if task['target'] != 'publish' or task.get('status') != 'completed':
                    return
                if not task.get('readyForPublication'):
                    return
            if not self._enqueue_publication(task):
                return
            while self._wait_for_publication(task):
                while True:
                    self._run_turn(task, bool(task.get('sessionId')), extra if resume else '')
                    if extra.strip() or not self._prepare_publication_recovery(task):
                        break
                state = publication.workflow(task)
                recovery = task.get('automation', {}).get('publicationRecovery') or {}
                if recovery.get('state') == 'running':
                    recovery.update(state='completed' if publication.confirmed(state) else 'paused', completedAt=stamp())
                    self._save(task)
                # A recorded cooldown queues automatically; never retry a browser submission.
                if ((state.get('publication') or {}).get('status') == 'deferred'
                        and publication.cooldown_enabled(task, task['publishQueue']['account'])
                        and publication.cooldown_until(task, state) > time.time()
                        and self.get(task['id']).get('status') != 'stopping'):
                    with self.changed:
                        task['publishQueue'].update(state='queued', attempted=False)
                        task.update(status='queued_for_publish', stage='等待发布', message='原工作流记录了账号冷却，届时自动继续原会话。')
                        self._save(task)
                        self.changed.notify_all()
                    continue
                break
        except Exception as error:
            with self.lock:
                if self.get(task['id']).get('status') != 'stopping':
                    task.update(status='blocked', stage='下载交付核验失败' if task['target'] == 'download' else '等待发布处理', message=str(error))
                    self._save(task)
        finally:
            with self.changed:
                if (task.get('schedule') and task.get('phase') == 'cover_preparation'
                        and task['id'] in self.cancelled):
                    task.update(status='schedule_cancelled', stage='预约已取消',
                                message='已取消预约并停止补封面，已有成片、封面结果和原会话保留，不会自动发布。')
                    self._save(task)
                if self.get(task['id']).get('status') == 'stopping':
                    task['status'] = 'stopping'
                self._finish_publication(task)
                if self.get(task['id']).get('status') == 'stopping':
                    task.update(status='interrupted',
                                message='自动恢复已停止，原会话与上次结果已保留；本轮尚未提交新的执行回合。'
                                if task.get('sessionRecovery', {}).get('state') == 'cancelled' else
                                '已停止本任务，制作结果与原会话保留；已提交的发布结果仍需核对。')
                    self._save(task)
                self.changed.notify_all()

            self._cleanup_publication_session(task)

    def _session_cleanup_client(self, task, stderr):
        return CodexClient([task['settings']['codexExe'], 'app-server'], task['projectRoot'], stderr,
                           lambda method, params: None, lambda request: None)

    def _restore_archived_session(self, task, client, error, recovery):
        """Unarchive only the task's own idle session, without submitting a turn."""
        if error.session_id != task['sessionId']:
            raise ValueError('归档错误中的会话与本任务不匹配，已停止自动恢复')
        with self.changed:
            if task['id'] in self.cancelled:
                return False
            archive = recovery['unarchive'] = {'sessionId': task['sessionId'], 'state': 'running', 'startedAt': stamp()}
            task.update(status='starting', stage='正在恢复归档的原会话',
                        message='检测到原会话已归档，正在核对会话并自动解除归档，随后继续本次任务。')
            self._save(task)
            self._event(task['id'], task['message'], 'status')
        try:
            params = {'threadId': task['sessionId']}
            thread = client.request('thread/read', {**params, 'includeTurns': False}, timeout=15)['thread']
            originators = ({task['sessionOriginator']} if task.get('sessionOriginator') else
                           {'zly_drama_manager', 'Codex Desktop'})
            if (thread.get('id') != task['sessionId'] or thread.get('originator') not in originators
                    or not thread.get('cwd') or Path(thread['cwd']).resolve() != Path(task['projectRoot']).resolve()
                    or thread.get('parentThreadId') or thread.get('ephemeral')):
                raise ValueError('无法确认归档会话属于本任务的原剧目，已停止自动恢复')
            if (thread.get('status') or {}).get('type') not in {'idle', 'notLoaded'}:
                raise ValueError('原会话仍在执行或状态未知，已停止解除归档')
            with self.changed:
                if task['id'] in self.cancelled:
                    archive.update(state='cancelled', completedAt=stamp())
                    return False
            response = client.request('thread/unarchive', params, timeout=20)
            if response.get('thread', {}).get('id') != task['sessionId']:
                raise ValueError('解除归档返回了不同的会话，已停止续跑')
            archive.update(state='restored', completedAt=stamp())
            self._save(task)
            self._event(task['id'], '原会话已解除归档，正在继续同一会话；尚未提交新的执行回合。', 'status')
            return True
        except Exception as failure:
            with self.changed:
                if task['id'] in self.cancelled:
                    archive.update(state='cancelled', completedAt=stamp())
                    return False
            archive.update(state='failed', completedAt=stamp(), lastError=str(failure))
            recovery.update(state='interrupted', completedAt=stamp(), lastError=str(failure))
            task['stage'] = '原会话归档恢复未完成'
            self._save(task)
            raise RuntimeError(f'原会话已归档，自动解除归档未完成：{failure}。原会话与上次结果已保留，请稍后继续原任务。') from failure

    def _connect_task_session(self, task, resume, parameters, result, stderr):
        """Restore archived sessions once; retry writer conflicts before submitting a turn."""
        recovery = None
        unarchived = False
        for attempt in range(len(SESSION_RECOVERY_DELAYS) + 1):
            with self.changed:
                if task['id'] in self.cancelled:
                    return None, None
            argv = agents.task_connection(task['settings'])
            callbacks = (lambda method, params: self._on_event(task, method, params, result),
                         lambda request: self._on_request(task, request))
            client = (CodexClient(argv, task['projectRoot'], stderr, *callbacks) if task['transport'] == 'app-server' else
                      AcpClient(argv, task['projectRoot'], stderr, *callbacks,
                                full_access=task['execution']['fullAccess'], writable_roots=[str(self.library.data_dir)],
                                readable_files=[task['settings']['skillPath']]))
            connected = False
            try:
                with self.changed:
                    self.clients[task['id']] = client
                    self.requests.setdefault(task['id'], {})
                    if task['id'] in self.cancelled:
                        return None, None
                client.initialize()
                try:
                    while True:
                        try:
                            response = client.open_session(parameters, resume)
                            break
                        except CodexSessionArchivedError as error:
                            if not resume or task['transport'] != 'app-server':
                                raise
                            if unarchived:
                                raise RuntimeError('原会话被再次归档，已停止自动恢复，请核对其他客户端的操作') from error
                            if recovery is None:
                                recovery = {'state': 'waiting', 'startedAt': stamp(), 'attempts': attempt,
                                            'maxAttempts': len(SESSION_RECOVERY_DELAYS)}
                                task['sessionRecovery'] = recovery
                            if not self._restore_archived_session(task, client, error, recovery):
                                return None, None
                            unarchived = True
                            with self.changed:
                                if task['id'] in self.cancelled:
                                    return None, None
                except CodexSessionBusyError as error:
                    if not resume or task['transport'] != 'app-server':
                        raise
                    if attempt == len(SESSION_RECOVERY_DELAYS):
                        response = self._recover_publication_session(task, client, parameters)
                        if response is not None:
                            if recovery is not None:
                                recovery.update(state='recovered', attempts=attempt, completedAt=stamp())
                                recovery.pop('nextRetryAt', None)
                            task.pop('sessionConflict', None)
                            task.pop('stage', None)
                            task.update(status='starting', message='发布连接已恢复，正在继续本版发布与核验')
                            self._save(task)
                            connected = True
                            return client, response
                    conflict = error
                else:
                    if resume and response.get('thread', {}).get('id') != task['sessionId']:
                        raise RuntimeError('Agent 返回了不同的会话，已停止续跑，请核对原会话')
                    client.thread_id = response['thread']['id']
                    if recovery is not None:
                        recovery.update(state='recovered', attempts=attempt, completedAt=stamp())
                        recovery.pop('nextRetryAt', None)
                        task.pop('sessionConflict', None)
                        task.pop('stage', None)
                        task.update(status='starting', message='原会话连接已恢复，正在继续本次任务')
                        self._save(task)
                        self._event(task['id'], task['message'], 'status')
                    connected = True
                    return client, response
            finally:
                if not connected:
                    try:
                        client.close()
                    finally:
                        with self.changed:
                            if self.clients.get(task['id']) is client:
                                self.clients.pop(task['id'], None)
                            self.requests.pop(task['id'], None)
            with self.changed:
                if task['id'] in self.cancelled:
                    return None, None
                if recovery is None:
                    recovery = {'state': 'waiting', 'startedAt': stamp(),
                                'maxAttempts': len(SESSION_RECOVERY_DELAYS)}
                    task['sessionRecovery'] = recovery
                recovery.update(attempts=attempt, lastError=str(conflict))
                if attempt == len(SESSION_RECOVERY_DELAYS):
                    recovery.update(state='exhausted', completedAt=stamp())
                    recovery.pop('nextRetryAt', None)
                    raise conflict
                delay = SESSION_RECOVERY_DELAYS[attempt]
                recovery['nextRetryAt'] = publication.display_time(time.time() + delay)
                task.update(status='starting', stage='正在自动恢复原会话', sessionConflict=True,
                            message=f'原会话连接暂被占用，将在 {delay:g} 秒后自动重连（{attempt + 1}/{len(SESSION_RECOVERY_DELAYS)}）。'
                                    '连接释放后会继续本次任务，期间可停止自动恢复。')
                self._save(task)
                self._event(task['id'], task['message'], 'status')
                if self.changed.wait_for(lambda: task['id'] in self.cancelled, timeout=delay):
                    return None, None

    def _run_turn(self, task: dict, resume: bool, extra: str) -> dict | None:
        final_review.validate(task)
        directory = self.directory / task['id']
        result_file = directory / 'result.json'
        client, result = None, {}
        task.pop('readyForPublication', None)
        task.pop('permissionIssue', None)
        if task.pop('sessionConflict', False):
            task.pop('stage', None)
        if resume:
            task['settings']['fullAccess'] = self.settings()['fullAccess']
        full_access = task['settings'].get('fullAccess', True) is True
        agent_id = agents.require_agent(task['settings'].get('agentId', 'codex'))
        transport = agents.AGENTS[agent_id]['transport']
        agent_name = agents.AGENTS[agent_id]['name']
        task.update(transport=transport, pendingRequestCount=0,
                    execution={'fullAccess': full_access, 'sandbox': ('danger-full-access' if full_access else 'workspace-write') if transport == 'app-server' else 'agent-managed',
                               'approvalPolicy': approvals.FULL_ACCESS_APPROVAL_POLICY if full_access else 'on-request',
                               'networkAccess': full_access,
                               'writableRoots': [] if full_access else [str(Path(task['projectRoot']).resolve()), str(self.library.data_dir.resolve())]})
        self._save(task)
        try:
            with self.lock:
                if self.get(task['id']).get('status') == 'stopping':
                    return
            with (directory / 'stderr.log').open('a', encoding='utf-8') as stderr:
                parameters = {'cwd': task['projectRoot'], 'sandbox': task['execution']['sandbox'],
                              'approvalPolicy': task['execution']['approvalPolicy'], 'approvalsReviewer': 'user'}
                if task['settings'].get('model'):
                    parameters['model'] = task['settings']['model']
                if resume:
                    parameters['threadId'] = task['sessionId']
                client, response = self._connect_task_session(task, resume, parameters, result, stderr)
                if client is None:
                    return
                task['sessionId'] = response['thread']['id']
                if response.get('capabilities') is not None:
                    task['agentCapabilities'] = response['capabilities']
                if not resume and response['thread'].get('originator'):
                    task['sessionOriginator'] = response['thread']['originator']
                # Pin the actual default for automatic publication and later resumes.
                effective_model = ((task['settings'].get('model') or response.get('model', '')) if transport == 'acp'
                                   else response.get('model') or task['settings'].get('model', ''))
                task['settings']['model'] = effective_model
                task.update(agentId=task['settings'].get('agentId', 'codex'), model=effective_model)
                client.thread_id = task['sessionId']
                self._save(task)
                if task['target'] == 'publish' and task.get('publishChannel') != 'manager' \
                        and task.get('agentCapabilities', {}).get('resume') is False:
                    raise RuntimeError('当前 Agent 不支持原会话续跑，无法自动衔接制作与发布；本轮未执行制作或发布操作')
                policy = ({'type': 'dangerFullAccess'} if full_access else
                          {'type': 'workspaceWrite', 'writableRoots': task['execution']['writableRoots'], 'networkAccess': False})
                with self.lock:
                    if self.get(task['id']).get('status') == 'stopping':
                        return
                    if task.get('phase') == 'publication' and task.get('publishChannel') != 'manager':
                        # The manager copy-fill turn registers copy only; it is not a publish attempt.
                        task['publishQueue']['attempted'] = True
                        if task.get('schedule'):
                            task['schedule']['attemptedAt'] = stamp()
                        self._save(task)
                schema = read_json(directory / 'result-schema.json')
                if task['target'] == 'publish' and task.get('phase', 'production') in {'production', 'cover_preparation'}:
                    values = schema['properties']['status']['enum']
                    for value in ['ready_to_publish', 'retryable']:
                        if value not in values:
                            values.append(value)
                self._validate_publication_session(task, client)
                response = client.start_turn({
                    'threadId': task['sessionId'], 'cwd': task['projectRoot'], 'approvalPolicy': task['execution']['approvalPolicy'],
                    **({'model': effective_model} if effective_model else {}),
                    'approvalsReviewer': 'user', 'sandboxPolicy': policy,
                    'input': [{'type': 'text', 'text': self._prompt(task, resume, extra)},
                              {'type': 'skill', 'name': task.get('skillName', 'local-drama-workflow'), 'path': task['settings']['skillPath']}],
                    'outputSchema': schema})
                result_file.unlink(missing_ok=True)
                with self.lock:
                    task['turnId'] = response['turn']['id']
                    waiting = bool(self.requests.get(task['id']))
                    task.update(status='waiting_for_input' if waiting else 'running',
                                message='等待你补充信息或处理请求' if waiting else
                                f'{agent_name} 正在以完全访问模式执行' if full_access else f'{agent_name} 正在执行；需要授权时将在本任务内显示')
                    self._save(task)
                turn = client.wait()
                if result:
                    atomic_json(result_file, result)
                with self.lock:
                    current = self.get(task['id'])
                    if current.get('status') == 'stopping' or turn.get('status') == 'interrupted':
                        task.update(status='interrupted', message='AI 已停止。平台提交结果仍需核对，续跑前先读取原状态。')
                    elif turn.get('status') == 'failed':
                        task.update(status='failed', message=str((turn.get('error') or {}).get('message') or 'Agent 执行失败，请查看日志'))
                    elif result.get('status') in {'completed', 'ready_to_publish', 'retryable', 'needs_user', 'blocked', 'failed'}:
                        task['readyForPublication'] = (result['status'] == 'ready_to_publish'
                                                       and task['target'] == 'publish' and task.get('phase', 'production') in {'production', 'cover_preparation'})
                        task.update(status='completed' if result['status'] == 'ready_to_publish' else
                                    'blocked' if result['status'] == 'retryable' else result['status'],
                                    message=str(result.get('summary', '')), stage=result.get('stage', ''))
                        self._note_browser_outage(task)
                        if (result['status'] == 'retryable' and task['target'] == 'publish'
                                and task.get('phase', 'production') in {'production', 'cover_preparation'}):
                            task['stage'] = 'cover_recovery'
                        recovery = task.get('automation', {}).get('coverRecovery', {})
                        if recovery.get('state') == 'running' and result.get('status') == 'ready_to_publish':
                            recovery.update(state='completed', completedAt=stamp())
                        elif recovery.get('state') == 'running' and result.get('status') in {'blocked', 'needs_user', 'failed', 'retryable'}:
                            recovery.update(state='failed', lastError=str(result.get('summary', '')))
                    else:
                        task.update(status='needs_user', message='本轮已结束但缺少结构化结果，请核对工作流记录后继续原会话。')
                    self._save(task)
                return result
        except CodexSessionBusyError:
            with self.lock:
                stopping = self.get(task['id']).get('status') == 'stopping'
                if stopping:
                    task.update(status='interrupted', message='AI 已停止，未向占用中的会话提交新回合。')
                else:
                    task.update(status='blocked', stage='等待释放原会话', sessionConflict=True,
                                message=(f"已自动重连 {task['sessionRecovery']['attempts']} 次，仍未恢复。"
                                         if task.get('sessionRecovery', {}).get('state') == 'exhausted' else '') + SESSION_BUSY_MESSAGE)
                self._save(task)
                self._event(task['id'], task['message'], 'status')
        except Exception as error:
            with self.lock:
                stopping = self.get(task['id']).get('status') == 'stopping'
                task.update(status='interrupted' if stopping else 'failed',
                            message='AI 已停止，已提交的平台操作需先核对。' if stopping else f'无法运行 {agent_name}：{error}')
                self._save(task)
        finally:
            try:
                if client is not None:
                    client.close()
            finally:
                with self.lock:
                    recovery = task.get('sessionRecovery') or {}
                    if recovery.get('state') == 'waiting':
                        recovery.update(state='cancelled' if task['id'] in self.cancelled else 'interrupted',
                                        completedAt=stamp())
                        recovery.pop('nextRetryAt', None)
                        task['stage'] = '自动恢复已停止' if task['id'] in self.cancelled else '原会话自动恢复中断'
                    if self.clients.get(task['id']) is client:
                        self.clients.pop(task['id'], None)
                    self.requests.pop(task['id'], None)
                    task['pendingRequestCount'] = 0
                    self._save(task)

    def has_active_work(self):
        with self.lock:
            return bool(self.clients or self.workers or self.cover_generations)
