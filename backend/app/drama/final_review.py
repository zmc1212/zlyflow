"""Explicit human review of a particular final; publication remains a separate action."""
from __future__ import annotations

import re
from pathlib import Path

from . import publication
from .library import JSON_LOCK, VIDEO, atomic_json, digest, identity, safe_path, stamp, version_of

REVIEWABLE_STATUSES = {'edited', 'ready_for_review', 'ready_to_publish', 'deferred', 'needs_revision'}


def workflow_path(task: dict) -> Path:
    root = Path(task['projectRoot']).resolve()
    return safe_path(root, f"02_分集制作/{task['episode']}/06_后期工程/工作流/{task['episode']}_工作流_{task['version']}.json")


def imported_version(root: Path, episode: str) -> str:
    """Next free version for an externally imported final that has no version in its name."""
    directory = safe_path(root, f'02_分集制作/{episode}/06_后期工程/工作流')
    taken = set()
    if directory.is_dir():
        for path in directory.iterdir():
            if (match := re.fullmatch(rf'{re.escape(episode)}_工作流_v(\d{{3,}})\.json', path.name)):
                taken.add(int(match.group(1)))
    return f'v{max(taken, default=0) + 1:03d}'


def version_for_import(root: Path, episode: str, path: Path) -> str:
    version = version_of(path.name)
    return version if re.fullmatch(r'v\d{3,}', version) else imported_version(root, episode)


def register_imported_final(root: Path, episode: str, path: Path, *, expected_version: str = '') -> tuple[dict, dict, Path, str]:
    """Create a minimal workflow record for an externally imported final so it can be reviewed and published."""
    version = version_for_import(root, episode, path)
    if expected_version and version != expected_version:
        raise ValueError('成片对应版本发生变化，请重新选择')
    task = {'projectRoot': str(root), 'episode': episode, 'version': version}
    state_path = workflow_path(task)
    if state_path.exists():
        raise ValueError('本集该版本已有工作流记录，但未登记本成片；请核对文件版本后重试')
    info = path.stat()
    video_sha256 = digest(path)
    state = {'project': root.name, 'episode': episode, 'version': version, 'status': 'ready_for_review',
             'source': {'type': 'external_import', 'registeredBy': 'manager_user', 'registeredAt': stamp()},
             'finalVideo': {'path': path.relative_to(root).as_posix(), 'sha256': video_sha256,
                            'size': info.st_size, 'mtimeNs': info.st_mtime_ns},
             'publishing': {}, 'covers': {}, 'options': {}, 'updatedAt': stamp()}
    atomic_json(state_path, state)
    return task, state, path, video_sha256


def final_path(task: dict, state: dict) -> Path:
    root = Path(task['projectRoot']).resolve()
    record = state.get('finalVideo') or {}
    if not isinstance(record, dict) or not isinstance(record.get('path'), str):
        raise ValueError('本版尚未登记成片，请先完成制作')
    path = safe_path(root, record['path'])
    directories = [safe_path(root, f"02_分集制作/{task['episode']}"),
                   safe_path(root, f"03_交付成片/{task['episode']}")]
    if path.suffix.lower() not in VIDEO or not any(folder in path.parents for folder in directories):
        raise ValueError('成片路径不属于本集或格式无效')
    if not path.is_file() or not path.stat().st_size:
        raise ValueError('成片不在本地或已清理，请先核对素材')
    return path


def review_matches(root: Path, state: dict, *, hash_files=False) -> bool:
    review = state.get('humanReview')
    if not isinstance(review, dict) or review.get('source') != 'manager_user' or not review.get('reviewedAt'):
        return False
    try:
        task = {'projectRoot': str(root), 'episode': state['episode'], 'version': state['version']}
        path = final_path(task, state)
        info = path.stat()
        record = state['finalVideo']
        matches = (review.get('version') == state['version']
                   and safe_path(root, review['path']) == path
                   and bool(re.fullmatch(r'[a-f0-9]{64}', review.get('sha256', '')))
                   and (not record.get('sha256') or record['sha256'] == review['sha256'])
                   and review.get('size') == info.st_size and review.get('mtimeNs') == info.st_mtime_ns)
        return matches and (not hash_files or digest(path) == review['sha256'])
    except (KeyError, TypeError, ValueError, OSError):
        return False


def assert_reviewable(state: dict):
    if ((state.get('publication') or {}).get('status') in publication.PENDING_PUBLICATION
            or state.get('status') in {'published', 'reviewing', 'publishing', 'superseded'}
            or state.get('publishedRetention')
            or (state.get('finalRetention') or {}).get('status') == 'superseded'):
        raise ValueError('本版已有发布、待核对或替代记录，请处理原任务')
    if state.get('status') not in REVIEWABLE_STATUSES:
        raise ValueError('本版尚未完成制作，暂不能标记已审')


def validate(task: dict, *, state: dict | None = None) -> bool:
    """Recheck the exact reviewed video before preparation and before an upload slot."""
    expected = task.get('reviewedFinal')
    if not expected:
        return False
    if expected.get('version') != task['version']:
        raise ValueError('已审成片与任务版本不一致，请回到成片页核对')
    if state is None:
        state = publication.workflow(task)
    if (state.get('publication') or {}).get('status') in publication.PENDING_PUBLICATION:
        return True  # An existing submission must still be reconciled, even if local media was cleaned.
    assert_reviewable(state)
    root = Path(task['projectRoot']).resolve()
    if (not review_matches(root, state, hash_files=True)
            or any(state['humanReview'].get(key) != expected.get(key)
                   for key in ['version', 'path', 'sha256', 'reviewedAt'])):
        raise ValueError('已审成片发生变化，请回到成片页重新审看后再发布')
    return True


class FinalReviewMixin:
    def _review_context(self, project_id, episode, file_id):
        root, _ = self.library.episode_root(project_id, episode)
        detail = self.library.episode(project_id, episode)
        item = next((item for item in detail['videos'] if item['id'] == file_id and item['kind'] == 'final'), None)
        if not item or not re.fullmatch(r'v\d{3,}', item['version']):
            raise ValueError('请选择本集有明确版本的成片')
        task = {'projectRoot': str(root), 'episode': episode, 'version': item['version']}
        state = publication.workflow(task)
        path = final_path(task, state)
        if identity(str(root) + '/' + path.relative_to(root).as_posix()) != file_id:
            raise ValueError('所选文件不是本版工作流登记的成片，请刷新后核对')
        return task, state, path

    def review_final(self, project_id, episode, file_id, workflow_sha256, video_sha256):
        with self.lock, self.library.lock, JSON_LOCK:
            if workflow_sha256:
                task, state, path = self._review_context(project_id, episode, file_id)
            else:
                task, state, path, video_sha256 = self._register_imported_final(project_id, episode, file_id)
            self._assert_episode_available(Path(task['projectRoot']), project_id, episode)
            assert_reviewable(state)
            state_path = workflow_path(task)
            before = path.stat()
            if (bool(workflow_sha256) and digest(state_path) != workflow_sha256) or digest(path) != video_sha256:
                raise FileExistsError('成片或工作流已变化，请刷新并重新审看')
            if state['finalVideo'].get('sha256') and state['finalVideo']['sha256'] != video_sha256:
                raise ValueError('成片与交付 SHA-256 不符，请先核对素材')
            after = path.stat()
            if ((after.st_size, after.st_mtime_ns, after.st_ino) != (before.st_size, before.st_mtime_ns, before.st_ino)
                    or (bool(workflow_sha256) and digest(state_path) != workflow_sha256)):
                raise FileExistsError('审看保存期间成片或工作流已变化，请刷新重试')
            state['humanReview'] = {'source': 'manager_user', 'reviewedAt': stamp(), 'version': task['version'],
                                    'path': path.relative_to(Path(task['projectRoot'])).as_posix(),
                                    'sha256': video_sha256, 'size': before.st_size, 'mtimeNs': before.st_mtime_ns}
            hold = state.get('qualityHold') or {}
            if hold.get('active') or state.get('status') == 'needs_revision':
                state['humanReview']['qualityOverride'] = {'status': state.get('status'),
                                                          'reason': str(hold.get('reason') or '人工审看后放行待修订成片')}
            state['updatedAt'] = stamp()
            atomic_json(state_path, state)
            return self.library.episode(project_id, episode)

    def _register_imported_final(self, project_id, episode, file_id):
        """Register an externally imported final (no workflow record) and return its review context."""
        root, _ = self.library.episode_root(project_id, episode)
        self._assert_episode_available(root, project_id, episode)
        detail = self.library.episode(project_id, episode)
        item = next((item for item in detail['videos'] if item['id'] == file_id and item['kind'] == 'final'), None)
        if not item or not item['exists']:
            raise ValueError('请选择本集可用的成片')
        if any(workflow.get('finalFileId') == file_id for workflow in detail['workflows']):
            raise ValueError('本版成片已登记工作流，请刷新后按正常流程审看')
        path = final_path({'projectRoot': str(root), 'episode': episode}, {'finalVideo': {'path': item['path']}})
        return register_imported_final(root, episode, path)

    def publish_reviewed_final(self, project_id, episode, file_id, video_sha256, cover_source='local', account=''):
        cover_source = publication.require_cover_source(cover_source)
        with self.lock, self.library.lock:
            candidate, state, path = self._review_context(project_id, episode, file_id)
            root = Path(candidate['projectRoot'])
            self._assert_episode_available(root, project_id, episode)
            assert_reviewable(state)
            review = state.get('humanReview') or {}
            if review.get('sha256') != video_sha256 or not review_matches(root, state, hash_files=True):
                raise FileExistsError('请先审看当前成片并点击“标记已审”')
            # Direct publication from the finals page has no original session to resume, so a missing
            # account must be fillable here, exactly like the scheduling drawer, instead of dead-ending.
            if str(account or '').strip():
                try:
                    publication.register_publishing_account(root, episode, candidate['version'], account)
                except (ValueError, OSError) as error:
                    raise ValueError(str(error)) from error
                state = publication.workflow({'projectRoot': str(root), 'episode': episode,
                                              'version': candidate['version']})
            try:
                publication.publishing_account(state)
            except publication.AccountRequired as error:
                raise publication.AccountRequired(publication.ACCOUNT_REQUIRED_FINALS) from error
            cover_instruction = ('只补齐必要文案，封面在发布页选择抖音 AI 智能推荐第一张图并分别应用为横、竖封面；不生成本地封面。'
                                 if cover_source == 'douyin_recommended' else '只补齐必要封面和文案，再排队发布。')
            instruction = ('用户已人工审看本版成片，并点击“AI 发布”授权发布本版；人工审看决定优先于 AI 质检阻断和待修订结论，原先停在待发布的终点已解除。'
                           '保留质检记录，不再要求修复或重复确认。' + cover_instruction + '不重新剪辑、转写、生视频或更换版本。')
            previous = next((task for task in self.list_tasks()
                             if task.get('projectId') == project_id and task.get('episode') == episode
                             and task.get('version') == candidate['version'] and task.get('target') in {'review', 'publish'}
                             and task.get('sessionId') and not task.get('schedule') and not task.get('sessionCleanup')), None)
            if previous:
                if (previous.get('publishQueue') or {}).get('attempted'):
                    raise FileExistsError('原任务已有发布现场，请到 AI 制作任务继续原会话核对')
                previous['reviewedFinal'] = dict(review)
                previous.setdefault('publicationAuthorization', {'previousTarget': previous['target'],
                                                               'previousInstruction': previous.get('instruction', '')})
                previous['publicationAuthorization']['authorizedAt'] = stamp()
                previous.update(target='publish', phase='production', instruction=instruction, coverSource=cover_source)
                self._save(previous)
                return self.resume(previous['id'], instruction)
            settings = self.settings()
            if not settings['ready']:
                raise ValueError('请先在 AI 设置中配置当前 Agent 和 local-drama-workflow 技能')
            return self._create_task(root, project_id, episode, candidate['version'], 'publish', instruction,
                                     settings, reviewed_final=dict(review), cover_source=cover_source)
