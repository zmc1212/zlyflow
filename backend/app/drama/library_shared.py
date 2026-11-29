"""library.py 与 deletion.py 共用的文件系统助手与常量。
本模块不得反向导入两者；library.py 顶层 re-export 本模块全部名称，
保持 `from .library import walk, ...` 等既有外部导入路径不变。"""
from __future__ import annotations
import hashlib
import json
import os
import re
import stat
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

# Per-file locks for the JSON primitives, so unrelated files never queue behind one global
# lock. Read-modify-write sections that span several files keep the shared JSON_LOCK, which
# is always acquired before a path lock and never the reverse, keeping their atomicity.
_JSON_PATH_LOCKS: dict[str, threading.RLock] = {}
_JSON_PATH_LOCKS_GUARD = threading.Lock()


def path_lock(path: Path) -> threading.RLock:
    key = str(path)
    with _JSON_PATH_LOCKS_GUARD:
        lock = _JSON_PATH_LOCKS.get(key)
        if lock is None:
            lock = _JSON_PATH_LOCKS[key] = threading.RLock()
        return lock


def stamp() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec='seconds')


def read_json(path: Path, fallback=None):
    with path_lock(path):
        try:
            if path.stat().st_size > 12 * 1024 * 1024:
                return fallback
            return json.loads(path.read_text(encoding='utf-8-sig'))
        except (OSError, ValueError):
            return fallback


def atomic_json(path: Path, value: Any):
    with path_lock(path):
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
    # Deliberately uncached: the review flow detects same-stat content mutation by
    # comparing a freshly computed hash against the recorded one, so a (mtime, size)
    # keyed cache would silently weaken that guarantee.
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


def same_path(root: Path, raw: Any, target: Path) -> bool:
    """True when a recorded project-relative path resolves to the same file."""
    if not isinstance(raw, str) or not raw.strip():
        return False
    try:
        return safe_path(root, raw) == target
    except (ValueError, OSError):
        return False


def is_link(path: Path) -> bool:
    """True for symlinks and Windows junctions (reparse points) that must not be followed."""
    if path.is_symlink():
        return True
    try:
        attributes = path.lstat().st_file_attributes
    except (AttributeError, OSError):
        return False
    return bool(attributes & getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0))


def tree_summary(root: Path) -> dict:
    files = size = 0
    for base, dirs, names in os.walk(root, followlinks=False):
        dirs[:] = [name for name in dirs if not is_link(Path(base, name))]
        for name in names:
            path = Path(base, name)
            if is_link(path) or not path.is_file():
                continue
            try:
                size += path.stat().st_size
                files += 1
            except OSError:
                continue
    return {'files': files, 'bytes': size}


def assert_no_links(root: Path) -> None:
    """Refuse to delete a tree that contains links, so rmtree can never leave the project."""
    if is_link(root):
        raise ValueError('剧目目录是符号链接或联接点，不能删除')
    for base, dirs, names in os.walk(root, followlinks=False):
        for name in [*dirs, *names]:
            path = Path(base, name)
            if is_link(path):
                raise ValueError(f'目录内含符号链接或联接点 {path.relative_to(root).as_posix()}，'
                                 '为避免误删外部文件已停止；请确认后在文件管理器中手工删除')


def walk(root: Path, fail_on_error: bool = False):
    if fail_on_error:
        try:
            root_stat = root.stat()
        except FileNotFoundError:
            return
        except OSError as error:
            raise ValueError(f'无法读取目录：{error.filename or root}') from error
        if not stat.S_ISDIR(root_stat.st_mode):
            raise ValueError(f'无法读取目录：{root}')
    elif not root.is_dir():
        return

    def onerror(error):
        if fail_on_error:
            raise ValueError(f'无法读取目录：{error.filename or root}')

    for base, dirs, names in os.walk(root, followlinks=False, onerror=onerror):
        dirs[:] = [d for d in dirs if not d.startswith('.') and d not in {'node_modules', '__pycache__', '99_临时文件'}
                   and not is_link(Path(base, d))]
        for name in sorted(names, key=natural):
            path = Path(base, name)
            if fail_on_error:
                try:
                    file_stat = path.lstat()
                except OSError as error:
                    raise ValueError(f'无法读取文件：{path}') from error
                if (stat.S_ISLNK(file_stat.st_mode)
                        or getattr(file_stat, 'st_file_attributes', 0) & getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0)):
                    continue
                if stat.S_ISREG(file_stat.st_mode):
                    yield path
            elif path.is_file() and not is_link(path):
                yield path


def collection_cover(project: Path):
    # A generated project cover writes an explicit manifest so it cannot be
    # shadowed by older collection images in differently ordered folders.
    manifest = read_json(project / '00_项目管理/项目封面.json', {})
    raw = ((manifest.get('image') or {}).get('path') if isinstance(manifest, dict) else '')
    if isinstance(raw, str) and raw.strip():
        try:
            explicit = safe_path(project, raw)
            if explicit.is_file() and not explicit.is_symlink() and explicit.suffix.lower() in IMAGE:
                return explicit
        except (ValueError, OSError):
            pass
    tiers: list[list[Path]] = [[], [], []]
    for path in walk(project / '01_公共资产/封面'):
        if path.suffix.lower() not in IMAGE or '参考' in path.stem:
            continue
        if '合集' in path.stem:
            tiers[0].append(path)
        elif project.name in path.stem:
            tiers[1].append(path)
        else:
            tiers[2].append(path)
    return next((tier[-1] for tier in tiers if tier), None)
