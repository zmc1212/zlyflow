"""Library 的删除与清理逻辑：从 library.py 拆出的 mixin。

通过 Library(LibraryDeletion) 混入；从 .library 顶层导入模块级助手是安全的，
因为 library.py 在全部助手定义之后才导入本模块（无循环）。"""
from __future__ import annotations

from pathlib import Path

import json
import os
import re
import shutil
import time

from .library_shared import EPISODE, stamp, read_json, atomic_json, digest, identity, natural, safe_path, same_path, is_link, tree_summary, assert_no_links, walk


class LibraryDeletion:
    def _prepare_video_deletion(self, root: Path, ep: Path, detail: dict, file_id: str,
                                allowed_kinds: set[str]) -> dict:
        item = next((value for value in detail['videos'] if value['id'] == file_id), None)
        if not item or item['kind'] not in allowed_kinds:
            raise ValueError('请选择本集的原片或成片')
        path = safe_path(root, item['path'])
        video_root = safe_path(root, str(ep / '04_生成素材/视频'))
        delivery_root = safe_path(root, f'03_交付成片/{detail["episode"]}')
        if not any(folder in path.parents for folder in (video_root, delivery_root, ep)):
            raise ValueError('只能删除本集制作目录内的视频')
        if is_link(path) or not path.is_file():
            raise ValueError('视频文件不在本地，无法删除；已清理记录会保留来源信息')
        relative = path.relative_to(root).as_posix()
        final_workflows, input_workflows = [], []
        workflow_dir = safe_path(root, str(ep / '06_后期工程/工作流'))
        for workflow_file in walk(workflow_dir, fail_on_error=True):
            if workflow_file.suffix.lower() != '.json':
                continue
            state = read_json(workflow_file, None)
            if not isinstance(state, dict):
                raise ValueError(f'工作流文件无法读取或格式不正确：{workflow_file.name}')
            final = state.get('finalVideo')
            final_ref = final.get('path') if isinstance(final, dict) else None
            clips = state.get('inputs') if isinstance(state.get('inputs'), list) else []
            references_input = any(isinstance(clip, dict) and same_path(root, clip.get('path'), path)
                                   for clip in clips)
            if same_path(root, final_ref, path):
                final_workflows.append((workflow_file, state))
            elif references_input:
                input_workflows.append((workflow_file, state))
        if input_workflows:
            versions = '、'.join(str(state.get('version') or workflow_file.stem) for workflow_file, state in input_workflows)
            raise ValueError(f'该原片仍被工作流 {versions} 作为剪辑输入引用；请先删除对应成片工作流再删除')
        selection = self.selection(detail['projectId'], detail['episode'])
        items = selection.get('items') if isinstance(selection.get('items'), list) else []
        adopted = [value for value in items if isinstance(value, dict)
                   and (value.get('fileId') == file_id or value.get('path') == relative)]
        edits = selection.get('edits') if isinstance(selection.get('edits'), dict) else {}
        if adopted and identity(json.dumps(items, sort_keys=True, ensure_ascii=False)) in edits:
            raise ValueError('该素材已进入剪辑工程；请先在剪辑工程中处理，再删除素材')
        video_sha256 = digest(path)
        return {'item': item, 'path': path, 'videoRoot': video_root, 'sha256': video_sha256,
                'sizeBytes': path.stat().st_size, 'finalWorkflows': final_workflows,
                'selection': selection, 'adopted': adopted}

    def _commit_video_deletion(self, root: Path, ep: Path, detail: dict, prepared: dict) -> dict:
        item, path = prepared['item'], prepared['path']
        relative = path.relative_to(root).as_posix()
        receipt_path = safe_path(root, str(ep / '06_后期工程/清理' / f'{detail["episode"]}_素材删除记录.json'))
        deadline = time.monotonic() + 1.5
        while True:
            try:
                path.unlink()
                break
            except OSError as error:
                sharing_violation = getattr(error, 'winerror', None) == 32
                if not sharing_violation:
                    raise ValueError(f'视频文件无法删除，请检查文件权限或是否被占用：{error}') from error
                if time.monotonic() >= deadline:
                    raise ValueError('视频文件仍被其他程序占用。请关闭正在播放或预览该文件的播放器、浏览器标签页，等待几秒后重试。') from error
                time.sleep(.05)
        parent = path.parent
        video_root = prepared['videoRoot']
        while parent != video_root and video_root in parent.parents:
            try:
                parent.rmdir()
            except OSError:
                break
            parent = parent.parent
        removed_records, removed_workflows = [], []
        ledger_updated, selection_removed = False, False
        deletion = {'deletedAt': stamp(), 'file': {
                        'path': relative, 'name': path.name, 'kind': item['kind'], 'unit': item['unit'],
                        'version': item['version'], 'take': item['take'], 'assetId': item['assetId'],
                        'sizeBytes': prepared['sizeBytes'], 'sha256': prepared['sha256']},
                    'removed': {'generationOutputs': removed_records, 'workflows': removed_workflows,
                                'selectionItem': selection_removed, 'retentionLedger': ledger_updated}}
        try:
            for record_file in walk(ep / '03_生成方案'):
                if record_file.suffix.lower() != '.json':
                    continue
                data = read_json(record_file, None)
                if not isinstance(data, dict) or not isinstance(data.get('outputs'), list):
                    continue
                kept = [output for output in data['outputs']
                        if not (isinstance(output, dict)
                                and same_path(root, output.get('path') or output.get('localPath'), path))]
                if len(kept) == len(data['outputs']):
                    continue
                data['outputs'] = kept
                data['updatedAt'] = stamp()
                atomic_json(record_file, data)
                removed_records.append(record_file.relative_to(root).as_posix())
            for workflow_file, _ in prepared['finalWorkflows']:
                workflow_file.unlink()
                removed_workflows.append(workflow_file.relative_to(root).as_posix())
            ledger_path = root / '00_项目管理/成片保留记录.json'
            ledger = read_json(ledger_path, None)
            episodes = ledger.get('episodes') if isinstance(ledger, dict) else None
            if isinstance(episodes, dict):
                adopted_final = episodes.get(detail['episode'])
                if isinstance(adopted_final, dict) and same_path(root, adopted_final.get('path'), path):
                    episodes.pop(detail['episode'], None)
                    ledger['updatedAt'] = stamp()
                    atomic_json(ledger_path, ledger)
                    ledger_updated = True
            if prepared['adopted']:
                selection = self.selection(detail['projectId'], detail['episode'])
                items = selection.get('items') if isinstance(selection.get('items'), list) else []
                kept_items = [value for value in items if not (isinstance(value, dict)
                             and (value.get('fileId') == item['id'] or value.get('path') == relative))]
                atomic_json(self.selection_path(detail['projectId'], detail['episode']), {
                    **selection, 'schemaVersion': 1, 'project': detail['projectName'], 'episode': detail['episode'],
                    'revision': int(selection.get('revision') or 0) + 1, 'updatedAt': stamp(),
                    'items': kept_items})
                selection_removed = len(kept_items) != len(items)
        except (OSError, ValueError) as error:
            deletion['cleanupError'] = str(error)
        deletion['removed']['selectionItem'] = selection_removed
        deletion['removed']['retentionLedger'] = ledger_updated
        try:
            receipt = read_json(receipt_path, {})
            deletions = receipt.get('deletions') if isinstance(receipt.get('deletions'), list) else []
            atomic_json(receipt_path, {'schemaVersion': 1, 'project': root.name, 'episode': detail['episode'],
                                       'updatedAt': stamp(), 'deletions': [*deletions, deletion]})
        except (OSError, ValueError) as error:
            deletion['receiptError'] = str(error)
        return deletion

    def delete_video(self, project_id: str, episode: str, file_id: str) -> dict:
        """Delete one episode video plus the records that only describe it.

        The media file is deleted only after every guard passes. Prompt, storyboard, quality and
        publication evidence stay untouched; only generated outputs, the matching workflow record,
        this episode's selection entry and a stale adopted-final ledger entry are removed. Every
        deleted reference is kept in a per-episode deletion receipt for later tracing.
        """
        with self.lock:
            root, ep = self.episode_root(project_id, episode)
            detail = self.episode(project_id, episode)
            prepared = self._prepare_video_deletion(root, ep, detail, file_id, {'video', 'final'})
            deletion = self._commit_video_deletion(root, ep, detail, prepared)
            result = self.episode(project_id, episode)
            result['deletion'] = deletion
            return result

    def delete_finals(self, project_id: str, episode: str, file_ids: list[str], confirm: str = '') -> dict:
        with self.lock:
            normalized = list(dict.fromkeys(str(value or '').strip() for value in file_ids if str(value or '').strip()))
            if not normalized:
                raise ValueError('请选择要删除的成片')
            if len(normalized) > 100:
                raise ValueError('每批最多删除 100 个成片')
            expected = f'删除{len(normalized)}个成片'
            if re.sub(r'\s+', '', str(confirm or '')) != expected:
                raise ValueError(f'请输入“{expected}”确认批量删除成片')
            root, ep = self.episode_root(project_id, episode)
            detail = self.episode(project_id, episode)
            finals = {item['id']: item for item in detail['videos'] if item['kind'] == 'final'}
            prepared = []
            for file_id in normalized:
                if file_id not in finals:
                    raise ValueError('请选择本集可用的成片；原片、缺失文件和未知文件不能批量删除')
                prepared.append(self._prepare_video_deletion(root, ep, detail, file_id, {'final'}))
            deleted, failures = [], []
            for file_id, plan in zip(normalized, prepared):
                try:
                    deletion = self._commit_video_deletion(root, ep, detail, plan)
                    deleted.append({'fileId': file_id, 'name': deletion['file']['name'],
                                    'sizeBytes': deletion['file']['sizeBytes'], 'deletion': deletion})
                except (OSError, ValueError) as error:
                    failures.append({'fileId': file_id, 'name': plan['item']['name'], 'message': str(error)})
            result = self.episode(project_id, episode)
            result['deletions'] = deleted
            result['failures'] = failures
            return result

    def delete_project_finals(self, project_id: str, targets: list[dict], confirm: str = '') -> dict:
        with self.lock:
            normalized, seen = [], set()
            for raw in targets or []:
                if not isinstance(raw, dict):
                    raise ValueError('删除目标格式不正确')
                episode = str(raw.get('episode') or '').strip().upper()
                file_id = str(raw.get('fileId') or '').strip()
                if not episode or not file_id:
                    raise ValueError('每个成片必须包含集号和文件 ID')
                key = (episode, file_id)
                if key not in seen:
                    seen.add(key)
                    normalized.append(key)
            if not normalized:
                raise ValueError('请选择要删除的成片')
            if len(normalized) > 100:
                raise ValueError('每批最多删除 100 个成片')
            expected = f'删除{len(normalized)}个成片'
            if re.sub(r'\s+', '', str(confirm or '')) != expected:
                raise ValueError(f'请输入“{expected}”确认批量删除成片')

            contexts, prepared = {}, []
            for episode, file_id in normalized:
                if episode not in contexts:
                    root, ep = self.episode_root(project_id, episode)
                    detail = self.episode(project_id, episode)
                    finals = {item['id']: item for item in detail['videos'] if item['kind'] == 'final'}
                    contexts[episode] = (root, ep, detail, finals)
                root, ep, detail, finals = contexts[episode]
                if file_id not in finals:
                    raise ValueError(f'{episode} 没有可删除的成片；原片、缺失文件和未知文件不能批量删除')
                try:
                    plan = self._prepare_video_deletion(root, ep, detail, file_id, {'final'})
                except ValueError as error:
                    raise ValueError(f'{episode} · {error}') from error
                prepared.append((episode, file_id, root, ep, detail, plan))

            deleted, failures = [], []
            for episode, file_id, root, ep, detail, plan in prepared:
                try:
                    deletion = self._commit_video_deletion(root, ep, detail, plan)
                    deleted.append({'episode': episode, 'fileId': file_id,
                                    'name': deletion['file']['name'],
                                    'sizeBytes': deletion['file']['sizeBytes'],
                                    'deletion': deletion})
                except (OSError, ValueError) as error:
                    failures.append({'episode': episode, 'fileId': file_id,
                                     'name': plan['item']['name'], 'message': str(error)})
            return {'projectId': project_id, 'deletions': deleted, 'failures': failures}

    def delete_episode(self, project_id: str, episode: str, confirm: str = '', include_project: bool = True) -> dict:
        """Delete every local production file of one episode after an explicit typed confirmation.

        The episode and delivery folders are removed recursively, episode-scoped temporary folders
        are removed, and project-level ledgers drop this episode's entries. The delete receipt in
        `00_项目管理/剧集删除记录.json` keeps counts, workflow versions and ledger names. Completed
        AI task history and independently created edit projects are intentionally kept.
        """
        with self.lock:
            root, ep = self.episode_root(project_id, episode)
            if str(confirm or '').strip().upper() != episode.upper():
                raise ValueError(f'请输入完整集号 {episode} 确认删除整集')
            workflow_versions = self._assert_episode_removable(ep, episode)
            delivery = safe_path(root, f'03_交付成片/{episode}')
            delivery_existed = delivery.is_dir()
            temporary = []
            temp_root = root / '99_临时文件'
            if temp_root.is_dir():
                pattern = re.compile(rf'^{re.escape(episode)}(?:[_\-. ].*)?$', re.I)
                temporary = [child for child in temp_root.iterdir() if pattern.fullmatch(child.name)]
            folders = [folder for folder in [ep, delivery] if folder.exists()]
            summary = {'files': 0, 'bytes': 0}
            for folder in [*folders, *temporary]:
                if folder.is_symlink():
                    continue
                try:
                    if folder.is_file():
                        summary['files'] += 1
                        summary['bytes'] += folder.stat().st_size
                        continue
                    for base, dirs, names in os.walk(folder, followlinks=False):
                        dirs[:] = [name for name in dirs if not Path(base, name).is_symlink()]
                        for name in names:
                            file = Path(base, name)
                            if file.is_file() and not file.is_symlink():
                                summary['files'] += 1
                                summary['bytes'] += file.stat().st_size
                except OSError:
                    continue
            try:
                for folder in folders:
                    if not folder.is_symlink():
                        shutil.rmtree(folder)
                for child in temporary:
                    if child.is_symlink() or child.is_file():
                        child.unlink()
                    elif child.is_dir():
                        shutil.rmtree(child)
            except OSError as error:
                raise ValueError(f'删除整集未完成：{error}') from error
            for file_id, (owner, file) in list(self.files.items()):
                if owner == root and (ep in file.parents or delivery in file.parents):
                    self.files.pop(file_id, None)
            updated_ledgers = self._scrub_episode_records(root, episode)
            deletion = {'deletedAt': stamp(), 'episode': episode, 'path': ep.relative_to(root).as_posix(),
                        'delivery': delivery.relative_to(root).as_posix() if delivery_existed else '',
                        'temporary': [child.name for child in temporary],
                        'summary': summary, 'workflowVersions': sorted(set(workflow_versions)),
                        'updatedLedgers': updated_ledgers}
            warning = ''
            try:
                receipt_path = root / '00_项目管理/剧集删除记录.json'
                receipt = read_json(receipt_path, {})
                deletions = receipt.get('deletions') if isinstance(receipt.get('deletions'), list) else []
                atomic_json(receipt_path, {'schemaVersion': 1, 'updatedAt': stamp(),
                                           'deletions': [*deletions, deletion]})
            except OSError as error:
                warning = f'整集已删除，但删除回执写入失败：{error}'
            result = {'deleted': episode, 'deletion': deletion}
            if include_project:
                result['project'] = self.project_detail(project_id)
            if warning:
                result['warning'] = warning
            return result

    def _assert_episode_removable(self, ep: Path, episode: str) -> list[str]:
        from . import manager_publications
        if ep.is_symlink():
            raise ValueError('本集目录是符号链接，不能删除')
        versions = []
        for workflow_file in walk(ep / '06_后期工程/工作流'):
            if workflow_file.suffix.lower() != '.json':
                continue
            state = read_json(workflow_file, None)
            if not isinstance(state, dict):
                continue
            versions.append(str(state.get('version') or workflow_file.stem))
            publication_state = state.get('publication') if isinstance(state.get('publication'), dict) else {}
            if (publication_state.get('status') in {'publishing', 'submitted', 'needs_check', 'reviewing'}
                    or state.get('status') in {'publishing', 'reviewing'}
                    or manager_publications.has_scoped_publication(state, pending_only=True)):
                raise ValueError(f'本集工作流 {versions[-1]} 正在发布或待核对，请先处理 AI 任务后再删除整集')
        return versions

    def delete_episodes(self, project_id: str, episodes: list[str], confirm: str = '') -> dict:
        """Delete several whole episodes after one count-bound confirmation and a full preflight."""
        with self.lock:
            normalized = []
            for raw in episodes or []:
                episode = str(raw or '').strip().upper()
                if episode and episode not in normalized:
                    normalized.append(episode)
            if not normalized:
                raise ValueError('请选择要删除的集数')
            if len(normalized) > 100:
                raise ValueError('每批最多删除 100 集')
            expected = f'删除{len(normalized)}集'
            if re.sub(r'\s+', '', str(confirm or '')) != expected:
                raise ValueError(f'请输入“{expected}”确认批量删除整集')
            for episode in normalized:
                _, ep = self.episode_root(project_id, episode)
                self._assert_episode_removable(ep, episode)
            deleted, failures = [], []
            for episode in normalized:
                try:
                    self.delete_episode(project_id, episode, episode, include_project=False)
                    deleted.append(episode)
                except (ValueError, OSError) as error:
                    failures.append({'episode': episode, 'message': str(error)})
            return {'deleted': deleted, 'failures': failures,
                    'project': self.project_detail(project_id)}

    def delete_project(self, project_id: str, confirm: str = '') -> dict:
        """Delete one whole drama project, including every local file, after a typed confirmation.

        The workspace root, its `01_剧集项目` fence, links and anything with a publishing or
        review-pending workflow are never touched. A receipt is written into the app data
        directory because the project folder itself is gone afterwards.
        """
        with self.lock:
            root = self.project(project_id)
            workspace = Path(self.config.get('workspace', '')).resolve()
            name = root.name
            if str(confirm or '').strip() != name:
                raise ValueError(f'请输入完整剧名 {name} 确认删除整部剧')
            if root == workspace:
                raise ValueError('当前连接的是单剧目录，不能删除工作区根目录；'
                                 '请改选含“01_剧集项目”的多剧工作区后再删除，或在文件管理器中手工处理')
            if root.parent.name != '01_剧集项目':
                raise ValueError('只允许删除“01_剧集项目”下的剧目录；其他目录请在文件管理器中手工处理')
            if is_link(root):
                raise ValueError('剧目目录是符号链接或联接点，不能删除')
            episodes = []
            if (root / '02_分集制作').is_dir():
                episodes = sorted((item.name for item in (root / '02_分集制作').iterdir()
                                   if item.is_dir() and EPISODE.fullmatch(item.name)), key=natural)
            workflow_versions: list[str] = []
            for episode in episodes:
                workflow_versions.extend(self._assert_episode_removable(root / '02_分集制作' / episode, episode))
            assert_no_links(root)
            summary = tree_summary(root)
            try:
                shutil.rmtree(root)
            except OSError as error:
                raise ValueError(f'删除整部剧未完成，已保留剩余文件：{error}') from error
            for file_id, (owner, _) in list(self.files.items()):
                if owner == root:
                    self.files.pop(file_id, None)
            self.projects.pop(project_id, None)
            deletion = {'deletedAt': stamp(), 'name': name, 'projectId': project_id, 'path': str(root),
                        'episodes': episodes, 'workflowVersions': sorted(set(workflow_versions)),
                        'summary': summary}
            warning = ''
            try:
                receipt_path = self.data_dir / 'project-deletions.json'
                receipt = read_json(receipt_path, {})
                deletions = receipt.get('deletions') if isinstance(receipt.get('deletions'), list) else []
                atomic_json(receipt_path, {'schemaVersion': 1, 'updatedAt': stamp(),
                                           'deletions': [*deletions, deletion]})
            except OSError as error:
                warning = f'整部剧已删除，但删除回执写入失败：{error}'
            result = {'deleted': name, 'projectId': project_id, 'path': str(root),
                      'episodes': episodes, 'summary': summary}
            if warning:
                result['warning'] = warning
            return result
