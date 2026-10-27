from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

VIDEO = {'.mp4', '.mov', '.mkv', '.webm'}
IMAGE = {'.png', '.jpg', '.jpeg', '.webp'}
TEXT = {'.md', '.txt', '.json', '.srt', '.ass'}
EPISODE = re.compile(r'^S\d{2,}E\d{2,}$', re.I)
VERSION = re.compile(r'(?:^|[/_\-])v(\d+)(?=$|[/_.\-])', re.I)
UNIT = re.compile(r'(?:^|[_/])(U\d+|SH\d+)(?=[_./\-]|$)', re.I)
JSON_LOCK = threading.RLock()


def stamp() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec='seconds')


def read_json(path: Path, fallback=None):
    with JSON_LOCK:
        try:
            if path.stat().st_size > 12 * 1024 * 1024:
                return fallback
            return json.loads(path.read_text(encoding='utf-8-sig'))
        except (OSError, ValueError):
            return fallback


def atomic_json(path: Path, value: Any):
    with JSON_LOCK:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(path.name + f'.{uuid.uuid4().hex}.tmp')
        temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')
        try:
            for attempt in range(6):
                try:
                    os.replace(temporary, path)
                    break
                except PermissionError:
                    if attempt == 5:
                        raise
                    time.sleep(.02 * (attempt + 1))
        finally:
            temporary.unlink(missing_ok=True)


def digest(path: Path) -> str:
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest() if hasattr(hashlib, 'file_digest') else _hash_stream(stream)


def _hash_stream(stream) -> str:
    result = hashlib.sha256()
    for chunk in iter(lambda: stream.read(1024 * 1024), b''):
        result.update(chunk)
    return result.hexdigest()


def identity(value: str) -> str:
    return hashlib.sha256(value.encode('utf-8')).hexdigest()[:24]


def natural(value: str):
    return [int(p) if p.isdigit() else p.lower() for p in re.split(r'(\d+)', value)]


def version_of(path: str) -> str:
    matches = VERSION.findall(path.replace('\\', '/'))
    return f'v{int(matches[-1]):03d}' if matches else '未标版本'


def safe_path(root: Path, raw: str) -> Path:
    candidate = Path(raw.replace('\\', '/'))
    path = (candidate if candidate.is_absolute() else root / candidate).resolve()
    if path != root and root not in path.parents:
        raise ValueError('文件不在本剧目录内')
    return path


def walk(root: Path):
    if not root.is_dir():
        return
    for base, dirs, names in os.walk(root, followlinks=False):
        dirs[:] = [d for d in dirs if not d.startswith('.') and d not in {'node_modules', '__pycache__', '99_临时文件'}
                   and not Path(base, d).is_symlink() and not os.path.islink(Path(base, d))]
        for name in sorted(names, key=natural):
            path = Path(base, name)
            if path.is_file() and not path.is_symlink():
                yield path


class Library:
    def __init__(self, data_dir: Path):
        self.data_dir = data_dir
        self.config_path = data_dir / 'drama-library.json'
        self.config = read_json(self.config_path, {})
        self.lock = threading.RLock()
        self.projects: dict[str, Path] = {}
        self.files: dict[str, tuple[Path, Path]] = {}
        self.warnings: list[str] = []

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
            raise ValueError('工作区缺少标准新剧创建工具或 PowerShell，请检查 tools/新建剧集.ps1')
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
                cover = next((p for ep in sorted(episodes, key=lambda x: natural(x.name), reverse=True)
                              for p in walk(ep / '04_生成素材/图片/封面') if p.suffix.lower() in IMAGE), None)
                projects.append({'id': pid, 'name': project.name, 'path': str(project), 'episodeCount': len(episodes),
                                 'cover': self.ref(project, cover, 'image')['url'] if cover else None,
                                 'hasReadme': (project / 'README.md').is_file()})
        return {'workspace': str(root), 'projects': projects}

    def project_detail(self, project_id: str) -> dict:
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
            episodes.append({'id': ep.name, 'title': title, 'scriptCount': len(scripts),
                             'status': current.get('status', '未建工作流'), 'version': current.get('version', ''),
                             'publishedCleaned': bool(current.get('publishedRetention', {}).get('status') in {'cleaned', 'completed'})})
        documents = [self.ref(root, root / 'README.md', 'document')] if (root / 'README.md').is_file() else []
        documents.extend(self.ref(root, p, 'document') for p in walk(root / '00_项目管理') if p.suffix.lower() in TEXT)
        return {'id': project_id, 'name': root.name, 'path': str(root), 'episodes': episodes, 'documents': documents}

    def episode(self, project_id: str, episode: str) -> dict:
        root, ep = self.episode_root(project_id, episode)
        self.warnings = []
        documents, videos, images, workflows = [], {}, [], []
        for folder, category in [('01_剧本', 'script'), ('02_分镜', 'storyboard'), ('03_生成方案', 'prompt'),
                                 ('06_后期工程', 'post'), ('07_质检', 'evidence')]:
            for path in walk(ep / folder):
                if path.suffix.lower() in TEXT:
                    ref = self.ref(root, path, category)
                    documents.append(ref)
                    if path.suffix.lower() == '.json':
                        data = read_json(path)
                        if data is None:
                            self.warnings.append(f'无法解析：{ref["path"]}')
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
                                    self.warnings.append(f'记录中含无法访问的素材路径：{ref["name"]}')
                        if folder == '06_后期工程' and '/工作流/' in path.as_posix():
                            workflows.append({'version': data.get('version'), 'status': data.get('status'),
                                              'qualityHold': data.get('qualityHold'), 'fileId': ref['id'],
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
                'selection': self.selection(project_id, episode), 'warnings': self.warnings}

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
