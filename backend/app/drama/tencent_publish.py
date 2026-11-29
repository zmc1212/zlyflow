"""微信视频号发布通道：复用本机 social-auto-upload（SAU）工具，与抖音发布状态机相互独立。

设计要点：
- 平台隔离：守卫只读本工作流的 `channels.tencent` 记录，不读 `publication`/`status`/
  `publishedRetention` 等抖音字段，因此抖音已发布、待核对或已替代的版本仍可发视频号。
- 执行模型：点击后先同步写入 `channels.tencent.status='publishing'`，再由后台线程
  调用一次 SAU CLI（`tencent upload-video`），完成或失败后写回状态与回执；
  不进入 Codex 任务机，不占用管理器 Chrome 槽位（SAU 使用自己的 patchright 浏览器）。
- 回执：`02_分集制作/<集号>/07_质检/视频号发布/<集号>_视频号发布记录_<版本>_<时间>.json` 与同名日志文件。
- 登录：cookie 失效时可通过 tencent-login 端点弹出 SAU 的可见浏览器窗口扫码登录。
"""
from __future__ import annotations

import subprocess
import threading
import time
import uuid
from pathlib import Path

from PIL import Image

from . import cover_generation, cover_image, final_review, publish_copy
from .library import JSON_LOCK, atomic_json, digest, safe_path, stamp
from .publication import require_cover_source, workflow as read_workflow

TENCENT_SUGGESTED_ACCOUNT = 'wechat_channels'
TENCENT_PUBLISH_TIMEOUT_SECONDS = 900
TENCENT_CHECK_TIMEOUT_SECONDS = 180

_LOGIN_LOCK = threading.Lock()
_LOGIN_PROCS: dict[tuple[str, str], subprocess.Popen] = {}


def resolve_sau_root(root: Path, state: dict, settings: dict | None = None) -> Path:
    """Resolve the SAU tool root: workflow integrations → manager settings →
    bounded search-up from the project root (tools/social-auto-upload)."""
    candidates: list[str] = []
    integration = ((state.get('integrations') or {}).get('publisherRoot') or '').strip()
    if integration:
        candidates.append(integration)
    configured = str((settings or {}).get('tencentPublisherRoot') or '').strip()
    if configured and configured not in candidates:
        candidates.append(configured)
    for candidate in candidates:
        path = Path(candidate).expanduser()
        if (path / 'sau_cli.py').is_file():
            return path
    # 搜索-up：剧目根目录及其父级（限 4 层）下的 tools/social-auto-upload，
    # 让同一资料库下的所有剧集开箱即用，不依赖逐剧配置。
    current = Path(root).resolve()
    for _ in range(5):
        candidate = current / 'tools' / 'social-auto-upload'
        if (candidate / 'sau_cli.py').is_file():
            return candidate
        if current.parent == current:
            break
        current = current.parent
    if not candidates:
        raise ValueError('未找到 social-auto-upload 工具：本版工作流没有 integrations.publisherRoot，'
                         '管理器设置 tencentPublisherRoot 未配置，剧目目录向上也未找到 tools/social-auto-upload')
    raise ValueError(f'social-auto-upload 工具不存在或缺少 sau_cli.py：{candidates[0]}')


def sau_python(sau_root: Path) -> Path:
    """The bundled interpreter inside the SAU virtual environment."""
    windows = sau_root / '.venv' / 'Scripts' / 'python.exe'
    if windows.is_file():
        return windows
    return sau_root / '.venv' / 'bin' / 'python'


def _login_running(sau_root: Path | None, account: str) -> bool:
    if sau_root is None:
        return False
    with _LOGIN_LOCK:
        proc = _LOGIN_PROCS.get((str(sau_root.resolve()), account))
        return bool(proc is not None and proc.poll() is None)


def _tail(text: str, limit: int = 800) -> str:
    cleaned = (text or '').strip()
    return cleaned[-limit:] if len(cleaned) > limit else cleaned


class TencentPublishMixin:
    """Mixin composed into WorkflowRunner; relies on FinalReviewMixin helpers."""

    def tencent_channel_status(self, project_id: str, episode: str, file_id: str,
                               account: str = TENCENT_SUGGESTED_ACCOUNT, check: bool = False):
        account = str(account or '').strip() or TENCENT_SUGGESTED_ACCOUNT
        task, state, _ = self._review_context(project_id, episode, file_id)
        root = Path(task['projectRoot'])
        sau_error = ''
        sau_root = None
        python_exe = None
        try:
            sau_root = resolve_sau_root(root, state, self.settings())
            python_exe = sau_python(sau_root)
            sau_ready = (sau_root / 'sau_cli.py').is_file() and python_exe.is_file()
        except ValueError as error:
            sau_ready = False
            sau_error = str(error)
        record = (state.get('channels') or {}).get('tencent') or {}
        result = {'sauRoot': str(sau_root) if sau_root else '', 'sauReady': sau_ready, 'sauError': sau_error,
                  'account': account, 'suggestedAccount': TENCENT_SUGGESTED_ACCOUNT,
                  'loginRunning': _login_running(sau_root, account),
                  'record': record, 'cookieValid': None, 'cookieCheckError': ''}
        if check and sau_ready and sau_root is not None and python_exe is not None:
            try:
                completed = subprocess.run(
                    [str(python_exe), '-X', 'utf8', str(sau_root / 'sau_cli.py'), 'tencent', 'check',
                     '--account', account], cwd=str(sau_root), capture_output=True, text=True,
                    encoding='utf-8', errors='replace', timeout=TENCENT_CHECK_TIMEOUT_SECONDS)
                result['cookieValid'] = bool(completed.returncode == 0 and 'valid' in (completed.stdout or ''))
                if not result['cookieValid']:
                    result['cookieCheckError'] = _tail((completed.stdout or '') + (completed.stderr or ''), 200)
            except (OSError, subprocess.TimeoutExpired, subprocess.SubprocessError) as error:
                result['cookieCheckError'] = str(error)[:200]
        return result

    def start_tencent_login(self, project_id: str, episode: str, file_id: str,
                            account: str = TENCENT_SUGGESTED_ACCOUNT):
        account = str(account or '').strip() or TENCENT_SUGGESTED_ACCOUNT
        task, state, _ = self._review_context(project_id, episode, file_id)
        sau_root = resolve_sau_root(Path(task['projectRoot']), state, self.settings())
        python_exe = sau_python(sau_root)
        if not python_exe.is_file() or not (sau_root / 'sau_cli.py').is_file():
            raise ValueError(f'social-auto-upload 工具不可用：{sau_root}')
        with _LOGIN_LOCK:
            key = (str(sau_root.resolve()), account)
            proc = _LOGIN_PROCS.get(key)
            if proc is not None and proc.poll() is None:
                return {'running': True, 'sauRoot': str(sau_root), 'account': account,
                        'message': '视频号登录已在进行中，请在弹出的浏览器窗口用手机微信扫码'}
            proc = subprocess.Popen(
                [str(python_exe), '-X', 'utf8', str(sau_root / 'sau_cli.py'), 'tencent', 'login',
                 '--account', account, '--headed'], cwd=str(sau_root),
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            _LOGIN_PROCS[key] = proc
        return {'running': True, 'sauRoot': str(sau_root), 'account': account,
                'message': '已打开视频号登录浏览器，请用手机微信扫码；登录成功后即可发布'}

    def publish_final_to_tencent(self, project_id: str, episode: str, file_id: str,
                                 video_sha256: str, account: str = TENCENT_SUGGESTED_ACCOUNT,
                                 draft: bool = False, headed: bool = True,
                                 cover_source: str = 'local'):
        cover_source = require_cover_source(cover_source)
        """Publish (or draft) the reviewed final to WeChat Channels via SAU; returns refreshed detail."""
        account = str(account or '').strip() or TENCENT_SUGGESTED_ACCOUNT
        with self.lock, self.library.lock:
            task, state, path = self._review_context(project_id, episode, file_id)
            root = Path(task['projectRoot'])
            self._assert_episode_available(root, project_id, episode)
            review = state.get('humanReview') or {}
            if not review.get('reviewedAt') or review.get('sha256') != video_sha256:
                raise ValueError('请先审看当前成片并点击“标记已审”')
            if not final_review.review_matches(root, state, hash_files=True):
                raise ValueError('已审成片发生变化，请回到成片页重新审看后再发布')
            if not path.is_file():
                raise ValueError('成片文件不存在，请先核对素材')
            record = (state.get('channels') or {}).get('tencent') or {}
            if record.get('status') == 'publishing':
                raise ValueError('本版视频号发布正在进行中，请等待完成或失败后再操作')
            if record.get('status') == 'published':
                raise ValueError('本版已发布过视频号，不能重复发布；如需重发请使用新的后期版本')
            sau_root = resolve_sau_root(root, state, self.settings())
            python_exe = sau_python(sau_root)
            if not python_exe.is_file() or not (sau_root / 'sau_cli.py').is_file():
                raise ValueError(f'social-auto-upload 工具不可用：{sau_root}')
            publishing = state.get('publishing') or {}
            # 视频号表单必须填标题，但缺少文案不应把用户挡在成片页之外：按合集/剧名、
            # 本集标题、剧本与同集旧版本自动生成，只补空字段并回写工作流。
            copy = publish_copy.ensure_publishing_copy(root, episode, task['version'], state)
            title = copy['title']
            description = copy['description']
            tags = [str(tag).strip() for tag in (publishing.get('tags') or []) if str(tag).strip()]
            mode = 'draft' if draft else 'publish'
            started = stamp()
            self._write_tencent_state(root, task, {'status': 'publishing', 'mode': mode, 'account': account,
                                                   'startedAt': started, 'finishedAt': '', 'receipt': '',
                                                   'lastError': '', 'title': title,
                                                   'copyAutoFilled': list(copy['autoFilled'])})
            thread = threading.Thread(target=self._run_tencent_publish, kwargs=dict(
                root=root, task=task, video=path, title=title, description=description, tags=tags,
                account=account, draft=draft, sau_root=sau_root, python_exe=python_exe,
                started=started, mode=mode, headed=headed, cover_source=cover_source,
                copy_auto_filled=list(copy['autoFilled'])), daemon=True)
            thread.start()
            return self.library.episode(project_id, episode)

    def _write_tencent_state(self, root: Path, task: dict, record: dict) -> None:
        state_path = final_review.workflow_path(task)
        with self.lock, self.library.lock, JSON_LOCK:
            state = read_workflow(task)
            channels = state.setdefault('channels', {})
            channels['tencent'] = {**record}
            state['updatedAt'] = stamp()
            atomic_json(state_path, state)

    def _resolve_tencent_thumbnails(self, root: Path, task: dict,
                                    cover_source: str) -> tuple[dict[str, str], str]:
        """通用封面解析（平台无关）：已登记封面优先；本地封面模式下缺失时 AI 生成并登记。

        生成不可用或失败时不阻塞发布：返回警告文案，改用平台自动选帧。
        """
        state = read_workflow(task)
        thumbnails = self._collect_tencent_thumbnails(root, state)
        if cover_source != 'local':
            return thumbnails, ''
        if thumbnails.get('--thumbnail-landscape') and thumbnails.get('--thumbnail-portrait'):
            return thumbnails, ''
        try:
            generated = self._generate_missing_tencent_covers(root, task)
            for kind, record in (generated or {}).items():
                flag = '--thumbnail-landscape' if kind == 'landscape' else '--thumbnail-portrait'
                if flag in thumbnails:
                    continue
                ratio = (4, 3) if kind == 'landscape' else (3, 4)
                candidate = safe_path(root, record['path'])
                with Image.open(candidate) as picture:
                    width, height = picture.size
                if width * ratio[1] != height * ratio[0]:
                    continue
                thumbnails[flag] = str(candidate)
        except Exception as exc:
            return thumbnails, f'AI 封面生成未完成：{str(exc)[:160]}；已改用平台自动选帧发布'
        return thumbnails, ''

    def _generate_missing_tencent_covers(self, root: Path, task: dict) -> dict:
        """用管理器 AI 封面模块生成本版缺失的横竖版封面并登记（OpenAI API 约定）。"""
        state = read_workflow(task)
        description = str((state.get('publishing') or {}).get('description') or '').strip()
        if len(description) < 20:
            raise ValueError('本版发布配置缺少简介文案（发布描述不足 20 字），无法自动生成封面；请先填写发布文案')
        config = self.cover_image_config()
        credential_key = self._cover_image_credential_key()
        available, reason = cover_image.availability(config, credential_key)
        if not available:
            raise ValueError(reason or '剧本封面生图不可用')
        directory = cover_generation.output_dir(root, task['episode'], task['version'], state)
        covers = cover_image.generate_pair(
            config, credential_key, directory, task['episode'], task['version'], prompt=description,
            digest_fn=digest, stamp_fn=stamp, name_prefix=f"{task['episode']}_视频号封面",
            avoid_overwrite=True)
        for kind, ratio in (('landscape', (4, 3)), ('portrait', (3, 4))):
            record = covers.get(kind) or {}
            if record.get('path'):
                self._crop_exact(safe_path(root, record['path']), ratio)
        try:
            script_rel = str((state.get('script') or {}).get('path') or '')
            cover_generation.register_covers(root, task['episode'], task['version'], covers,
                                             script_path=script_rel, prompt=description,
                                             title=str((state.get('publishing') or {}).get('title') or ''))
        except Exception:
            pass  # 登记失败不阻塞发布；封面文件已在磁盘上随本次命令下发
        return covers

    @staticmethod
    def _crop_exact(path: Path, ratio: tuple[int, int]) -> None:
        """原地裁剪到整数精确比例；竖版偏上保留，横版居中。"""
        with Image.open(path) as picture:
            width, height = picture.size
        rw, rh = ratio
        if width * rh == height * rw:
            return
        th = min(height, width * rh // rw)
        while th > 0 and (th * rw) % rh != 0:
            th -= 1
        tw = th * rw // rh
        if tw <= 0 or th <= 0:
            return
        crop_left = (width - tw) // 2
        crop_top = (height - th) * 2 // 3 if rh > rw else (height - th) // 2
        Image.open(path).crop((crop_left, crop_top, crop_left + tw, crop_top + th)).save(path)

    def _collect_tencent_thumbnails(self, root: Path, state: dict) -> dict[str, str]:
        """从本版 covers 读取已登记封面；比例整数精确匹配才传给 SAU，缺失或比例不符时跳过。"""
        covers = state.get('covers') or {}
        thumbnails: dict[str, str] = {}
        for kind, ratio, flag in (('landscape', (4, 3), '--thumbnail-landscape'),
                                  ('portrait', (3, 4), '--thumbnail-portrait')):
            record = covers.get(kind) or {}
            rel = str(record.get('path') or '').strip()
            if not rel:
                continue
            try:
                candidate = safe_path(root, rel)
            except ValueError:
                continue
            if not candidate.is_file():
                continue
            try:
                with Image.open(candidate) as picture:
                    width, height = picture.size
            except (OSError, ValueError):
                continue
            if width * ratio[1] != height * ratio[0]:
                continue
            thumbnails[flag] = str(candidate)
        return thumbnails

    def _run_tencent_publish(self, *, root: Path, task: dict, video: Path, title: str, description: str,
                             tags: list[str], account: str, draft: bool, sau_root: Path,
                             python_exe: Path, started: str, mode: str,
                             cover_source: str = 'local', headed: bool = True,
                             copy_auto_filled: list[str] | None = None) -> None:
        thumbnails, cover_warning = self._resolve_tencent_thumbnails(root, task, cover_source)
        command = [str(python_exe), '-X', 'utf8', str(sau_root / 'sau_cli.py'), 'tencent', 'upload-video',
                   '--account', account, '--file', str(video), '--title', title, '--desc', description]
        if tags:
            command += ['--tags', ','.join(tags)]
        for flag, thumbnail in (thumbnails or {}).items():
            command += [flag, thumbnail]
        command.append('--headed' if headed else '--headless')
        if draft:
            command.append('--draft')
        receipt_dir = safe_path(root, f"02_分集制作/{task['episode']}/07_质检/视频号发布")
        receipt_dir.mkdir(parents=True, exist_ok=True)
        file_ts = time.strftime('%Y%m%d_%H%M%S') + '_' + uuid.uuid4().hex[:8]
        log_path = receipt_dir / f"{task['episode']}_视频号发布日志_{task['version']}_{file_ts}.log"
        status, exit_code, error_text = 'failed', None, ''
        output = ''
        try:
            completed = subprocess.run(command, cwd=str(sau_root), capture_output=True, text=True,
                                       encoding='utf-8', errors='replace',
                                       timeout=TENCENT_PUBLISH_TIMEOUT_SECONDS)
            exit_code = completed.returncode
            output = (completed.stdout or '') + '\n' + (completed.stderr or '')
            if exit_code == 0:
                status = 'draft_saved' if draft else 'published'
            else:
                error_text = _tail(output)
        except subprocess.TimeoutExpired:
            error_text = 'SAU 发布超时（15 分钟）：请检查网络与视频号后台后重试'
        except OSError as error:
            error_text = f'无法启动 SAU 工具：{error}'
        try:
            log_path.write_text(output or '(无输出)', encoding='utf-8')
        except OSError as error:
            log_path = None
            error_text = error_text or f'发布日志写入失败：{error}'
        finished = stamp()
        receipt = {'platform': 'tencent', 'mode': mode, 'status': status, 'account': account,
                   'project': root.name, 'episode': task['episode'], 'version': task['version'],
                   'title': title, 'description': description, 'tags': tags,
                   'copyAutoFilled': list(copy_auto_filled or []),
                   'command': command, 'exitCode': exit_code, 'startedAt': started, 'finishedAt': finished,
                   'lastError': error_text, 'finalVideoSha256': '', 'coverWarning': cover_warning,
                   'log': log_path.relative_to(root).as_posix() if log_path else ''}
        try:
            state = read_workflow(task)
            receipt['finalVideoSha256'] = (state.get('finalVideo') or {}).get('sha256') or ''
        except (OSError, ValueError):
            pass
        receipt_path = receipt_dir / f"{task['episode']}_视频号发布记录_{task['version']}_{file_ts}.json"
        atomic_json(receipt_path, receipt)
        self._write_tencent_state(root, task, {'status': status, 'mode': mode, 'account': account,
                                               'startedAt': started, 'finishedAt': finished,
                                               'receipt': receipt_path.relative_to(root).as_posix(),
                                               'lastError': error_text, 'coverWarning': cover_warning,
                                               'title': title, 'copyAutoFilled': list(copy_auto_filled or [])})
