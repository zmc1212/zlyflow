from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .library_shared import (
    VIDEO,
    IMAGE,
    TEXT,
    EPISODE,
    VERSION,
    UNIT,
    JSON_LOCK,
    _JSON_PATH_LOCKS,
    _JSON_PATH_LOCKS_GUARD,
    path_lock,
    stamp,
    read_json,
    atomic_json,
    digest,
    _hash_stream,
    identity,
    natural,
    version_of,
    safe_path,
    same_path,
    is_link,
    tree_summary,
    assert_no_links,
    walk,
    collection_cover,
)


from .deletion import LibraryDeletion


# 删除与清理方法在 deletion.py（LibraryDeletion mixin），保持 Library 的既有调用面不变。
class Library(LibraryDeletion):
    def __init__(self, data_dir: Path):
        self.data_dir = data_dir
        self.config_path = data_dir / 'drama-library.json'
        self.config = read_json(self.config_path, {})
        self.lock = threading.RLock()
        self.projects: dict[str, Path] = {}
        self.files: dict[str, tuple[Path, Path]] = {}

    def config_revision(self) -> str:
        """Cheap self-validating version of drama-library.json: (mtime, size). Settings
        saves compare it to reject writes from a stale window; granularity races only
        narrow the guard, never widen it beyond today's no-guard behavior."""
        try:
            stat = self.config_path.stat()
            return f'{stat.st_mtime_ns}-{stat.st_size}'
        except OSError:
            return 'missing'

    @staticmethod
    def _manager_publication_info(root: Path, state: dict) -> tuple[bool, list[dict]]:
        """Expose scoped manager records without weakening the legacy review reason."""
        from . import final_review, manager_publications

        try:
            summaries = manager_publications.summaries(state)
        except (TypeError, ValueError):
            summaries = []
        available = False
        try:
            # Existing primary publication states may still be reused for another account,
            # but only while the exact human-reviewed file remains physically unchanged.
            manager_publications.assert_reviewable(state)
            # Library list/detail reads stay cheap; the manager task rechecks the full SHA-256
            # immediately before opening/uploading the browser page.
            available = final_review.review_matches(root, state)
        except (KeyError, TypeError, ValueError, OSError):
            pass
        return available, summaries

    def create_project(self, name: str) -> dict:
        name = name.strip()
        if not name or len(name) > 80 or re.search(r'[<>:"/\\|?*\x00-\x1f]', name) or name.endswith(('.', ' ')):
            raise ValueError('请使用不含路径分隔符和特殊字符的剧名（最多 80 字）')
        if not self.config.get('workspace'):
            raise ValueError('请先连接多剧工作区')
        root = Path(self.config['workspace']).resolve()
        if not (root / '01_剧集项目').is_dir():
            raise ValueError('单剧模式不能新建其他剧目，请切换到多剧工作区')
        if (root / '01_剧集项目' / name).exists():
            raise ValueError('同名剧目已存在，请直接打开，不会覆盖或自动合并')
        script = safe_path(root, 'tools/新建剧集.ps1')
        executable = shutil.which('pwsh') or shutil.which('powershell')
        if not script.is_file() or not executable:
            hint = ('请安装 PowerShell 7（brew install --cask powershell）后重试' if sys.platform == 'darwin'
                    else '请安装 PowerShell 后重试')
            raise ValueError(f'工作区缺少标准新剧创建工具或 PowerShell，请检查 tools/新建剧集.ps1；{hint}')
        process = subprocess.run([executable, '-NoProfile', '-File', str(script), '-Name', name],
                                 cwd=root, capture_output=True, text=True, encoding='utf-8', errors='replace',
                                 creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0), timeout=60)
        if process.returncode:
            raise ValueError('新建剧目失败：' + (process.stderr or process.stdout)[-1000:])
        return self.list_projects()

    def set_workspace(self, raw: str) -> dict:
        root = Path(raw.strip().strip('"')).expanduser().resolve()
        if not root.is_dir() or not ((root / '01_剧集项目').is_dir() or (root / '02_分集制作').is_dir()):
            raise ValueError('请选择含“01_剧集项目”的工作区，或含“02_分集制作”的单剧目录')
        with self.lock:
            self.config['workspace'] = str(root)
            atomic_json(self.config_path, self.config)
            self.projects.clear()
            self.files.clear()
        return self.list_projects()

    def project(self, project_id: str) -> Path:
        if project_id not in self.projects:
            self.list_projects()
        if project_id not in self.projects:
            raise ValueError('剧目不存在，请刷新资料库')
        root = self.projects[project_id]
        workspace = Path(self.config.get('workspace', '')).resolve()
        if not root.is_dir() or (root != workspace and workspace not in root.parents):
            raise ValueError('剧目目录已变更，请重新选择工作区')
        return root

    def episode_root(self, project_id: str, episode: str):
        if not EPISODE.fullmatch(episode):
            raise ValueError('集号格式应为 S01E01')
        root = self.project(project_id)
        path = safe_path(root, f'02_分集制作/{episode}')
        if not path.is_dir():
            raise ValueError('本集目录不存在')
        return root, path

    def ref(self, root: Path, path: Path, kind: str = '', metadata: dict | None = None) -> dict:
        path = safe_path(root, str(path))
        relative = path.relative_to(root).as_posix()
        file_id = identity(str(root) + '/' + relative)
        self.files[file_id] = (root, path)
        exists = path.is_file()
        info = metadata or {}
        unit = str(info.get('unit') or (UNIT.search(relative).group(1) if UNIT.search(relative) else '未标镜头'))
        return {'id': file_id, 'name': path.name, 'path': relative, 'absolutePath': str(path),
                'kind': kind or ('video' if path.suffix.lower() in VIDEO else 'image' if path.suffix.lower() in IMAGE else 'document'),
                'version': str(info.get('version') or version_of(relative)), 'unit': unit.upper(),
                'take': info.get('take') or (int(m.group(1)) if (m := re.search(r'take(\d+)', relative, re.I)) else None),
                'exists': exists, 'availability': 'local' if exists else 'missing',
                'size': path.stat().st_size if exists else 0,
                'url': f'/api/drama/files/{file_id}/media' if exists else None,
                'assetId': str(info.get('assetId') or info.get('asset_id') or ''),
                'sha256': str(info.get('sha256') or ''),
                'duration': info.get('durationSeconds') or info.get('duration') or 0,
                'promptFile': str(info.get('promptFile') or ''), 'sourceRecord': str(info.get('sourceRecord') or '')}

    def file(self, file_id: str) -> Path:
        item = self.files.get(file_id)
        if not item:
            raise ValueError('文件索引已失效，请重新打开分集')
        root, path = item
        self.project(identity(str(root)))
        path = safe_path(root, str(path))
        if not path.is_file():
            raise ValueError('本地文件不可用；请查看清理记录')
        return path

    def list_projects(self) -> dict:
        raw = self.config.get('workspace')
        if not raw:
            return {'workspace': '', 'projects': []}
        root = Path(raw).resolve()
        if not root.is_dir():
            return {'workspace': str(root), 'projects': [], 'warning': '工作区不在线，请连接磁盘或重新选择目录'}
        parent = root / '01_剧集项目'
        candidates = sorted(parent.iterdir(), key=lambda x: natural(x.name)) if parent.is_dir() else [root]
        projects = []
        with self.lock:
            self.projects.clear()
            for project in candidates:
                if not project.is_dir() or project.is_symlink() or not ((project / '02_分集制作').is_dir() or ((project / '00_项目管理').is_dir() and (project / 'README.md').is_file())):
                    continue
                project = safe_path(root, str(project))
                pid = identity(str(project))
                self.projects[pid] = project
                episodes = [x for x in (project / '02_分集制作').iterdir() if x.is_dir() and EPISODE.fullmatch(x.name)] if (project / '02_分集制作').is_dir() else []
                cover = collection_cover(project)
                if cover is None:
                    cover = next((p for ep in sorted(episodes, key=lambda x: natural(x.name), reverse=True)
                                  for p in walk(ep / '04_生成素材/图片/封面') if p.suffix.lower() in IMAGE), None)
                projects.append({'id': pid, 'name': project.name, 'path': str(project), 'episodeCount': len(episodes),
                                 'cover': self.ref(project, cover, 'image')['url'] if cover else None,
                                 'coverPath': str(cover) if cover else '',
                                 'hasReadme': (project / 'README.md').is_file()})
        return {'workspace': str(root), 'projects': projects}

    def workspace_storage(self) -> dict:
        with self.lock:
            listing = self.list_projects()
            workspace = Path(listing['workspace']) if listing['workspace'] else None
            roots = [(item['id'], Path(item['path'])) for item in listing['projects']]
        projects, failures = [], []
        for project_id, root in roots:
            try:
                summary = tree_summary(root)
                with self.lock:
                    if self.project(project_id) != root or not root.is_dir() or is_link(root):
                        raise ValueError('扫描期间剧目目录或工作区已变更，请刷新后重试')
                projects.append({'projectId': project_id, 'files': summary['files'], 'bytes': summary['bytes'],
                                 'scannedAt': stamp()})
            except (OSError, ValueError) as error:
                failures.append({'projectId': project_id, 'message': str(error)})
        return {'workspace': str(workspace) if workspace else '', 'projects': projects,
                'failures': failures, 'scannedAt': stamp()}

    def project_detail(self, project_id: str) -> dict:
        from .final_review import review_matches
        root = self.project(project_id)
        episodes = []
        for ep in sorted((root / '02_分集制作').iterdir() if (root / '02_分集制作').is_dir() else [], key=lambda p: natural(p.name)):
            if not ep.is_dir() or not EPISODE.fullmatch(ep.name):
                continue
            scripts = [p for p in walk(ep / '01_剧本') if p.suffix.lower() in TEXT]
            workflows = [read_json(p, {}) for p in walk(ep / '06_后期工程/工作流') if p.suffix == '.json']
            current = max(workflows, key=lambda x: natural(str(x.get('version', 'v000'))), default={})
            title = ''
            if scripts:
                try:
                    source = max(scripts, key=lambda p: natural(version_of(p.as_posix()))).read_text(encoding='utf-8-sig')[:1500]
                    title = next((s.strip('# ').strip() for s in source.splitlines() if s.startswith('# ')), '')
                except OSError:
                    pass
            status = current.get('status', '未建工作流')
            if status in {'edited', 'ready_for_review', 'ready_to_publish', 'deferred', 'needs_revision'}:
                if review_matches(root, current):
                    status = 'reviewed'
                elif current.get('humanReview'):
                    status = 'ready_for_review'
            manager_available, current_manager_publications = self._manager_publication_info(root, current)
            # 分集列表的抖音发布标记：任一版本工作流登记过真实发布核验即视为已发布，
            # 审核中/待核对是已提交后的子状态；未登记发布记录的集数不标记。
            publication_statuses = []
            manager_publication_statuses = []
            for workflow in workflows:
                publication = workflow.get('publication')
                if isinstance(publication, dict) and publication.get('status'):
                    publication_statuses.append(str(publication['status']))
                _, manager_records = self._manager_publication_info(root, workflow)
                manager_publication_statuses.extend(str(record.get('status')) for record in manager_records
                                                    if record.get('status'))
            if 'published' in publication_statuses or 'published' in manager_publication_statuses:
                douyin_publication = 'published'
            elif ({'reviewing', 'submitted', 'needs_check'} & set(publication_statuses)
                  or {'reviewing', 'submitted', 'needs_check'} & set(manager_publication_statuses)):
                douyin_publication = 'reviewing'
            else:
                douyin_publication = ''
            episodes.append({'id': ep.name, 'title': title, 'scriptCount': len(scripts),
                             'status': status, 'version': current.get('version', ''),
                             'douyinPublication': douyin_publication,
                             'managerPublishAvailable': manager_available,
                             'managerPublications': current_manager_publications,
                             'publishedCleaned': bool(current.get('publishedRetention', {}).get('status') in {'cleaned', 'completed'})})
        documents = [self.ref(root, root / 'README.md', 'document')] if (root / 'README.md').is_file() else []
        documents.extend(self.ref(root, p, 'document') for p in walk(root / '00_项目管理') if p.suffix.lower() in TEXT)
        return {'id': project_id, 'name': root.name, 'path': str(root), 'episodes': episodes, 'documents': documents}

    def episode(self, project_id: str, episode: str) -> dict:
        from . import final_review
        root, ep = self.episode_root(project_id, episode)
        # Per-request local list: a shared instance attribute would let two concurrent
        # GETs append each other's warnings on this singleton Library.
        warnings: list[str] = []
        documents, videos, images, workflows = [], {}, [], []
        manager_publication_statuses = []
        for folder, category in [('01_剧本', 'script'), ('02_分镜', 'storyboard'), ('03_生成方案', 'prompt'),
                                 ('06_后期工程', 'post'), ('07_质检', 'evidence')]:
            for path in walk(ep / folder):
                if path.suffix.lower() in TEXT:
                    ref = self.ref(root, path, category)
                    documents.append(ref)
                    if path.suffix.lower() == '.json':
                        data = read_json(path)
                        if data is None:
                            warnings.append(f'无法解析：{ref["path"]}')
                            continue
                        if not isinstance(data, dict):
                            continue
                        if folder == '03_生成方案':
                            for output in data.get('outputs', []):
                                if not isinstance(output, dict):
                                    continue
                                raw = output.get('path') or output.get('localPath')
                                if not raw or Path(raw).suffix.lower() not in VIDEO:
                                    continue
                                try:
                                    item = self.ref(root, safe_path(root, raw), 'video',
                                                    {**output, 'version': output.get('version') or version_of(raw),
                                                     'promptFile': data.get('promptFile'), 'sourceRecord': ref['path']})
                                    old = videos.get(item['path'], {})
                                    videos[item['path']] = {**old, **item}
                                except (ValueError, OSError):
                                    warnings.append(f'记录中含无法访问的素材路径：{ref["name"]}')
                        if folder == '06_后期工程' and '/工作流/' in path.as_posix():
                            final_id, review_reason, video_sha = '', '', ''
                            try:
                                final_path = final_review.final_path({'projectRoot': str(root), 'episode': episode,
                                                                     'version': data.get('version')}, data)
                                video_sha = digest(final_path)
                                final = self.ref(root, final_path, 'final', {'version': data.get('version'), 'sha256': video_sha})
                                videos[final['path']] = final
                                final_id = final['id']
                                if data.get('project') != root.name or data.get('episode') != episode:
                                    raise ValueError('工作流归属不符，请核对剧目和集号')
                                final_review.assert_reviewable(data)
                                if (data.get('finalVideo') or {}).get('sha256') and data['finalVideo']['sha256'] != video_sha:
                                    raise ValueError('成片与交付 SHA-256 不符，请先核对素材')
                            except (ValueError, OSError) as error:
                                review_reason = str(error)
                            approved = (final_review.review_matches(root, data)
                                        and (data.get('humanReview') or {}).get('sha256') == video_sha)
                            manager_available, manager_records = self._manager_publication_info(root, data)
                            manager_publication_statuses.extend(str(record.get('status')) for record in manager_records
                                                                if record.get('status'))
                            # The finals page needs the platform submission state to offer manual
                            # confirmation only while a real submission awaits review.
                            publication_state = data.get('publication') if isinstance(data.get('publication'), dict) else {}
                            manual = (publication_state.get('manualConfirmation')
                                      if isinstance(publication_state.get('manualConfirmation'), dict) else {})
                            workflows.append({'version': data.get('version'), 'status': data.get('status'),
                                              'qualityHold': data.get('qualityHold'), 'fileId': ref['id'],
                                              'workflowSha256': digest(path), 'finalFileId': final_id,
                                              'publishingAccount': (data.get('publishing') or {}).get('account') or '',
                                              'publication': {'status': publication_state.get('status') or '',
                                                              'method': publication_state.get('method') or '',
                                                              'publishClickedAt': publication_state.get('publishClickedAt') or '',
                                                              'confirmedAt': manual.get('confirmedAt') or '',
                                                              'url': manual.get('url') or '',
                                                              'note': manual.get('note') or ''},
                                              'managerPublishAvailable': manager_available,
                                              'managerPublications': manager_records,
                                              'humanReview': data.get('humanReview'),
                                              'channels': data.get('channels'),
                                              'reviewState': 'approved' if approved else 'stale' if data.get('humanReview') else 'pending',
                                              'reviewReason': review_reason,
                                              'sourceRetention': data.get('sourceRetention'),
                                              'publishedRetention': data.get('publishedRetention'),
                                              'finalRetention': data.get('finalRetention')})
        for path in walk(ep / '04_生成素材/视频'):
            if path.suffix.lower() in VIDEO:
                ref = self.ref(root, path, 'video')
                videos.setdefault(ref['path'], ref)
        for folder in [ep / '04_生成素材/图片', root / '03_交付成片' / episode]:
            for path in walk(folder):
                if path.suffix.lower() in VIDEO:
                    ref = self.ref(root, path, 'final')
                    videos.setdefault(ref['path'], ref)
                elif path.suffix.lower() in IMAGE:
                    images.append(self.ref(root, path, 'image'))
        receipts = []
        for name in ['成片保留记录.json', '版本保留记录.json', '发布后清理记录.json']:
            file = root / '00_项目管理' / name
            if file.is_file():
                documents.append(self.ref(root, file, 'retention'))
                receipts.append(read_json(file, {}))
        cleaned = set()
        def visit(node):
            if isinstance(node, list):
                for item in node:
                    visit(item)
            elif isinstance(node, dict):
                status = str(node.get('status') or node.get('action') or '').lower()
                if status in {'deleted', 'cleaned', 'removed', 'already_deleted', 'already_cleaned'} or node.get('deleted') is True:
                    for key in ['path', 'source', 'localPath', 'absolutePath', 'file']:
                        if isinstance(node.get(key), str):
                            try:
                                cleaned.add(safe_path(root, node[key]).relative_to(root).as_posix())
                            except ValueError:
                                pass
                for value in node.values():
                    visit(value)
        for receipt in receipts:
            visit(receipt)
        for item in videos.values():
            if not item['exists'] and item['path'] in cleaned:
                item['availability'] = 'cleaned'
        ordered = sorted(videos.values(), key=lambda x: (natural(x['unit']), natural(x['version']), natural(x['name'])))
        return {'projectId': project_id, 'projectName': root.name, 'episode': episode, 'path': str(ep),
                'documents': documents, 'videos': ordered, 'images': images,
                'workflows': sorted(workflows, key=lambda x: natural(str(x['version'] or ''))),
                'selection': self.selection(project_id, episode), 'warnings': warnings}

    def rename_project(self, project_id: str, new_name: str) -> dict:
        """Rename one drama directory in place and keep its recorded project names consistent.

        The directory name is what publishing falls back to when picking the Douyin
        collection, and workflow records are validated against it, so every record
        whose `project` field equals the old name is rewritten after the directory
        rename. Case-only renames (e.g. `Vibe知识大赏` → `vibe知识大赏`) are allowed so a
        project can adopt the exact spelling of its Douyin collection.
        """
        new_name = str(new_name or '').strip()
        if not new_name or len(new_name) > 80 or re.search(r'[<>:"/\\|?*\x00-\x1f]', new_name) or new_name.endswith(('.', ' ')):
            raise ValueError('请使用不含路径分隔符和特殊字符的剧名（最多 80 字）')
        with self.lock:
            root = self.project(project_id)
            if root.parent.name != '01_剧集项目':
                raise ValueError('当前连接的是单剧目录，不能在这里重命名；请改选含“01_剧集项目”的多剧工作区')
            if is_link(root):
                raise ValueError('剧目目录是符号链接或联接点，不能重命名')
            old_name = root.name
            if new_name == old_name:
                raise ValueError('新剧名与当前剧名相同，无需重命名')
            target = root.with_name(new_name)
            # On case-insensitive filesystems a case-only rename “exists” as the same
            # directory; only a genuinely different directory is a conflict.
            if target.exists() and os.path.normcase(str(target.resolve())) != os.path.normcase(str(root.resolve())):
                raise ValueError('同名剧目已存在，请换一个名字，不会覆盖或合并')
            try:
                deadline = time.monotonic() + 1.5
                while True:
                    try:
                        os.rename(root, target)
                        break
                    except PermissionError:
                        if time.monotonic() >= deadline:
                            raise
                        time.sleep(.05)
            except OSError as error:
                raise ValueError('重命名剧目目录失败，请关闭正在播放、预览或编辑本剧文件的窗口后重试：'
                                 f'{error}') from error
            self.projects.clear()
            self.files.clear()
            updated = self._sync_records_after_rename(target, old_name)
            result = {'oldName': old_name, 'name': new_name, 'path': str(target), 'recordsUpdated': updated}
            try:
                receipt_path = target / '00_项目管理/剧目重命名记录.json'
                receipt = read_json(receipt_path, {})
                renames = receipt.get('renames') if isinstance(receipt.get('renames'), list) else []
                atomic_json(receipt_path, {'schemaVersion': 1, 'updatedAt': stamp(),
                                           'renames': [*renames, {'renamedAt': stamp(), 'from': old_name,
                                                                  'to': new_name, 'records': updated}]})
            except OSError as error:
                result['warning'] = f'重命名已完成，但重命名回执写入失败：{error}'
            listing = self.list_projects()
            result['projectId'] = next((item['id'] for item in listing['projects']
                                        if item['path'] == str(target)), '')
            return result

    def _sync_records_after_rename(self, root: Path, old_name: str) -> list[str]:
        """Rewrite the `project` field that live records are validated against.

        Publishing recovery, workflow ownership and the collection fallback all
        compare stored names with the directory name, so a stale name would strand
        publishing and review flows. The rename receipt in 00_项目管理 keeps the
        original spelling traceable; file names on disk are left untouched.
        """
        updated = []
        for path in walk(root):
            if path.suffix.lower() != '.json':
                continue
            data = read_json(path, None)
            if not isinstance(data, dict) or data.get('project') != old_name:
                continue
            data['project'] = root.name
            publishing = data.get('publishing')
            if isinstance(publishing, dict):
                collection = publishing.get('collection')
                if isinstance(collection, dict) and collection.get('name') == old_name:
                    collection['name'] = root.name
            if 'updatedAt' in data:
                data['updatedAt'] = stamp()
            try:
                atomic_json(path, data)
            except OSError:
                continue
            updated.append(path.relative_to(root).as_posix())
        return updated

    def _scrub_episode_records(self, root: Path, episode: str) -> list[str]:
        """Drop this episode's entries from project ledgers without touching human evidence files."""
        prefixes = [f'02_分集制作/{episode}', f'03_交付成片/{episode}']
        changed = []
        directory = root / '00_项目管理'
        if not directory.is_dir():
            return changed
        for path in walk(directory):
            if path.suffix.lower() != '.json' or path.name == '剧集删除记录.json':
                continue
            data = read_json(path, None)
            if not isinstance(data, dict):
                continue
            touched = False
            episodes = data.get('episodes')
            if isinstance(episodes, dict) and episode in episodes:
                episodes.pop(episode, None)
                touched = True
            files = data.get('files')
            if isinstance(files, dict):
                for key in list(files):
                    if not isinstance(key, str):
                        continue
                    normalized = key.replace('\\', '/').lstrip('./')
                    if any(normalized == prefix or normalized.startswith(prefix + '/') for prefix in prefixes):
                        files.pop(key, None)
                        touched = True
            if touched:
                data['updatedAt'] = stamp()
                atomic_json(path, data)
                changed.append(path.relative_to(root).as_posix())
        return changed

    def selection_path(self, project_id: str, episode: str) -> Path:
        _, ep = self.episode_root(project_id, episode)
        return safe_path(self.project(project_id), str(ep / '06_后期工程/选片' / f'{episode}_选片.json'))

    def selection(self, project_id: str, episode: str) -> dict:
        return read_json(self.selection_path(project_id, episode), {'revision': 0, 'items': [], 'edits': {}})

    def save_selection(self, project_id: str, episode: str, revision: int, items: list[dict]) -> dict:
        with self.lock:
            detail = self.episode(project_id, episode)
            previous = detail['selection']
            if previous['revision'] != revision:
                raise FileExistsError('选片已被其他窗口修改，请刷新后重新选择')
            available = {x['id']: x for x in detail['videos'] if x['kind'] == 'video' and x['exists']}
            chosen, units = [], set()
            for item in items:
                file = available.get(item.get('fileId'))
                if not file:
                    raise ValueError('所选原片不在当前分集或已被清理')
                if file['unit'] == '未标镜头' or file['unit'] in units:
                    raise ValueError('每个明确镜头只能选一个 take')
                units.add(file['unit'])
                chosen.append({'fileId': file['id'], 'unit': file['unit'], 'path': file['path'],
                               'version': file['version'], 'assetId': file['assetId'],
                               'sha256': digest(self.file(file['id'])), 'note': str(item.get('note', ''))[:2000]})
            result = {**previous, 'schemaVersion': 1, 'project': detail['projectName'], 'episode': episode,
                      'revision': revision + 1, 'updatedAt': stamp(), 'items': chosen}
            atomic_json(self.selection_path(project_id, episode), result)
            return result

    def import_selection(self, project_id: str, episode: str, revision: int, engine) -> dict:
        from ..standalone import LOCAL_USER
        from ..media_studio.services import smart_edit_service as service
        from ..media_studio.services.smart_edit_document import empty_document
        with self.lock:
            selection = self.selection(project_id, episode)
            if revision != selection['revision']:
                raise FileExistsError('选片已变化，请刷新后再进入剪辑')
            if not selection['items']:
                raise ValueError('请先选择需要采用的原片')
            fingerprint = identity(json.dumps(selection['items'], sort_keys=True, ensure_ascii=False))
            existing = selection.get('edits', {}).get(fingerprint)
            if existing:
                try:
                    engine.get_project(existing)
                    return {'projectId': existing, 'reused': True}
                except ValueError:
                    pass
            root = self.project(project_id)
            paths = []
            for item in selection['items']:
                path = safe_path(root, item['path'])
                if not path.is_file() or digest(path) != item['sha256']:
                    raise ValueError(f'原片缺失或内容已变化，请重新选片：{item["unit"]}')
                paths.append(str(path))
            project = engine.create_project(f'{root.name} {episode} · 选片 r{revision}')
            try:
                imported = engine.import_media(project['id'], paths)
                assets = imported['assets']
                if imported.get('skipped') or len(assets) != len(paths):
                    raise ValueError('部分素材导入失败，未建立不完整时间线')
                doc = empty_document(project['name'])
                doc['assets'] = assets
                if assets and (assets[0].get('height') or 0) > (assets[0].get('width') or 1):
                    doc['settings']['ratio'] = '9:16'
                cursor = 0
                for index, asset in enumerate(assets):
                    duration = round(float(asset.get('duration') or 0) * 24) / 24
                    if duration <= 0:
                        raise ValueError('素材没有可用时长')
                    doc['clips'].append({'id': f'clip-{index}', 'asset_id': asset['id'], 'track': 'video',
                                         'start': cursor, 'duration': duration, 'in_point': 0,
                                         'speed': 1, 'volume': 1, 'effect': 'none'})
                    cursor += duration
                service.save_document(project['id'], LOCAL_USER['id'], 'main', 0, doc)
            except Exception:
                engine.delete_project(project['id'])
                raise
            selection.setdefault('edits', {})[fingerprint] = project['id']
            atomic_json(self.selection_path(project_id, episode), selection)
            return {'projectId': project['id'], 'reused': False}
