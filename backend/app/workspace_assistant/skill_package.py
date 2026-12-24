"""通用 Skill 包解析：支持 ZIP 或文件夹多文件上传。

包结构遵循通用 Agent Skill 约定：一个 SKILL.md 作为入口，同目录/子目录下的
文件都是它的参考资料、脚本或素材。文本文件会进入 references 供模型按需读取，
二进制文件保留在原始压缩包中随导出还原。

ZIP 解析额外处理：GBK/CP437 文件名、加密条目、重复路径、符号链接、路径穿越、
ZIP 炸弹和常见系统垃圾目录；入口清单与导入预览共用同一套分析结果。
"""
from __future__ import annotations

import io
import json
import re
import zipfile
from pathlib import Path, PurePosixPath

from ..skill_packs.yaml_util import parse_yaml

MAX_PACKAGE_BYTES = 40 * 1024 * 1024
MAX_FILES = 1000
MAX_REFERENCE_FILES = 120
MAX_REFERENCE_CHARS = 1_500_000
MAX_SINGLE_TEXT = 512 * 1024
MAX_PATH_CHARS = 500
MAX_PATH_PART_CHARS = 200
MAX_FRONTMATTER_CHARS = 100_000
MAX_INSTRUCTIONS_CHARS = 100_000
TEXT_SUFFIXES = {
    ".md", ".markdown", ".txt", ".json", ".yaml", ".yml", ".csv", ".tsv", ".xml",
    ".owl", ".py", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".vue", ".sh",
    ".ps1", ".bat", ".cmd", ".html", ".htm", ".css", ".scss", ".less", ".sql",
    ".toml", ".ini", ".cfg", ".conf", ".env", ".svg", ".rst", ".tex",
}
TEXT_FILENAMES = {"license", "licence", "dockerfile", "makefile", "readme", "changelog", "notice"}
IGNORED_NAMES = {".ds_store", "thumbs.db", "desktop.ini"}
IGNORED_DIRS = {
    "__MACOSX", ".git", ".svn", ".hg", "node_modules", "__pycache__", ".idea",
    ".vscode", ".pytest_cache", ".mypy_cache", ".ruff_cache",
}


class SkillPackageError(ValueError):
    pass


def safe_path(raw: str) -> str:
    value = str(raw or "").replace("\\", "/").strip()
    if not value:
        raise SkillPackageError("Skill 包包含空文件名")
    if len(value) > MAX_PATH_CHARS:
        raise SkillPackageError("Skill 包包含过长的文件路径")
    path = PurePosixPath(value)
    if path.is_absolute() or ".." in path.parts:
        raise SkillPackageError("Skill 包包含不安全路径")
    parts: list[str] = []
    for part in path.parts:
        if part in {"", "."}:
            continue
        if ":" in part or any(ord(char) < 32 for char in part):
            raise SkillPackageError("Skill 包包含不安全路径")
        if not part.strip():
            raise SkillPackageError("Skill 包包含空文件名")
        if len(part) > MAX_PATH_PART_CHARS:
            raise SkillPackageError("Skill 包包含过长的文件名")
        parts.append(part)
    if not parts:
        raise SkillPackageError("Skill 包包含空文件名")
    result = "/".join(parts)
    if len(result) > MAX_PATH_CHARS:
        raise SkillPackageError("Skill 包包含过长的文件路径")
    return result


def is_ignored(path: str) -> bool:
    parts = path.split("/")
    if any(part in IGNORED_DIRS for part in parts[:-1]):
        return True
    name = parts[-1].lower()
    return name in IGNORED_NAMES or name.startswith("._") or name.startswith("~$")


def is_text(path: str) -> bool:
    suffix = PurePosixPath(path).suffix.lower()
    if suffix in TEXT_SUFFIXES:
        return True
    name = PurePosixPath(path).name.lower()
    return suffix == "" and (name in TEXT_FILENAMES or name.startswith("readme"))


def decode_text(data: bytes) -> str | None:
    for encoding in ("utf-8-sig", "gb18030"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return None


def _is_cjk(char: str) -> bool:
    return "\u3400" <= char <= "\u9fff" or "\u3040" <= char <= "\u30ff" or "\uac00" <= char <= "\ud7af"


def _looks_like_cjk_bytes(raw: bytes) -> bool:
    for index, byte in enumerate(raw[:-1]):
        if 0x81 <= byte <= 0xFE and 0x40 <= raw[index + 1] <= 0xFE:
            return True
    return False


def decode_zip_name(info: zipfile.ZipInfo) -> str:
    """修复 Windows/中文 ZIP 常见的 CP437→GBK 文件名乱码。"""
    name = info.filename
    if getattr(info, "flag_bits", 0) & 0x800:
        return name
    try:
        raw = name.encode("cp437")
    except UnicodeEncodeError:
        return name
    if all(byte < 0x80 for byte in raw):
        return name
    candidates: list[str] = []
    try:
        candidates.append(raw.decode("utf-8"))
    except UnicodeDecodeError:
        pass
    if _looks_like_cjk_bytes(raw):
        for encoding in ("gb18030", "big5"):
            try:
                candidates.append(raw.decode(encoding))
            except UnicodeDecodeError:
                continue
    for candidate in candidates:
        if any(_is_cjk(char) for char in candidate):
            return candidate
    return name


def _ensure_unique_paths(entries: list[tuple[str, bytes]]) -> None:
    seen: dict[str, str] = {}
    for path, _data in entries:
        key = path.casefold()
        if key in seen:
            raise SkillPackageError(f"Skill 包包含重复文件：{path}")
        seen[key] = path


def read_zip(content: bytes) -> list[tuple[str, bytes]]:
    if len(content) > MAX_PACKAGE_BYTES:
        raise SkillPackageError("Skill 包最大 40MB")
    entries: list[tuple[str, bytes]] = []
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            infos = []
            for info in archive.infolist():
                if info.is_dir():
                    continue
                path = safe_path(decode_zip_name(info))
                # 系统垃圾目录（.git / node_modules 等）不计入文件数与体积上限，避免正常包被拖累拒绝。
                if is_ignored(path):
                    continue
                infos.append((info, path))
            if len(infos) > MAX_FILES:
                raise SkillPackageError(f"Skill 包最多 {MAX_FILES} 个文件")
            total = sum(info.file_size for info, _path in infos)
            if total > MAX_PACKAGE_BYTES:
                raise SkillPackageError("Skill 包解压后最大 40MB")
            actual = 0
            for info, path in infos:
                if getattr(info, "flag_bits", 0) & 0x1:
                    raise SkillPackageError("不支持加密的 ZIP，请解压后重新压缩")
                mode = (info.external_attr >> 16) & 0xFFFF
                if mode & 0o170000 == 0o120000:
                    raise SkillPackageError("Skill 包不能包含符号链接")
                try:
                    with archive.open(info) as source:
                        data = source.read(MAX_PACKAGE_BYTES + 1)
                except NotImplementedError as error:
                    raise SkillPackageError("ZIP 使用了不支持的压缩算法，请改用 ZIP/Deflate") from error
                except (RuntimeError, zipfile.BadZipFile) as error:
                    raise SkillPackageError("无法读取 ZIP 内的文件，请确认压缩包完整且未加密") from error
                if len(data) > MAX_PACKAGE_BYTES:
                    raise SkillPackageError("Skill 包解压后最大 40MB")
                actual += len(data)
                if actual > MAX_PACKAGE_BYTES:
                    raise SkillPackageError("Skill 包解压后最大 40MB")
                entries.append((path, data))
    except zipfile.BadZipFile as error:
        raise SkillPackageError("无法读取 ZIP，请确认文件完整") from error
    if not entries:
        raise SkillPackageError("Skill 包为空")
    _ensure_unique_paths(entries)
    return entries


def build_zip(entries: list[tuple[str, bytes]]) -> bytes:
    _ensure_unique_paths([(safe_path(path), data) for path, data in entries])
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for path, data in entries:
            archive.writestr(safe_path(path), data)
    return buffer.getvalue()


def normalize_entries(entries: list[tuple[str, bytes]]) -> tuple[str, list[tuple[str, bytes]], list[str]]:
    """定位 SKILL.md 并剥掉包根目录，返回 (入口路径, 包内文件, 被忽略文件)。"""
    if not entries:
        raise SkillPackageError("没有可导入的文件")
    mapped: list[tuple[str, bytes]] = []
    for raw_path, data in entries:
        path = safe_path(raw_path)
        if is_ignored(path):
            continue
        mapped.append((path, data))
    if not mapped:
        raise SkillPackageError("没有可导入的文件")
    if len(mapped) > MAX_FILES:
        raise SkillPackageError(f"Skill 包最多 {MAX_FILES} 个文件")
    _ensure_unique_paths(mapped)
    entries_file = [(path, data) for path, data in mapped if PurePosixPath(path).name.lower() == "skill.md"]
    if len(entries_file) > 1:
        raise SkillPackageError("每个 Skill 包只能包含一个 SKILL.md")
    if not entries_file:
        markdown = [(path, data) for path, data in mapped if PurePosixPath(path).suffix.lower() in {".md", ".markdown"}]
        if len(markdown) != 1:
            raise SkillPackageError("Skill 包需要一个 SKILL.md 作为入口")
        entries_file = markdown
    entry_path, _entry_data = entries_file[0]
    root = str(PurePosixPath(entry_path).parent)
    root = "" if root == "." else root + "/"
    package: list[tuple[str, bytes]] = []
    ignored: list[str] = []
    for path, data in mapped:
        if root and not path.startswith(root):
            ignored.append(path)
            continue
        package.append((path[len(root):], data))
    if not package:
        raise SkillPackageError("Skill 包为空")
    _ensure_unique_paths(package)
    total = sum(len(data) for _, data in package)
    if total > MAX_PACKAGE_BYTES:
        raise SkillPackageError("Skill 包解压后最大 40MB")
    return entry_path[len(root):], package, ignored


def _build_analysis(entry_path: str, package: list[tuple[str, bytes]]) -> tuple[dict[str, str], list[dict]]:
    """统一生成 references 与文件清单，供导入预览和已保存资源共用。"""
    references: dict[str, str] = {}
    used = 0
    manifest: list[dict] = []
    for path, data in package:
        if path == entry_path:
            manifest.append({"path": path, "size": len(data), "kind": "entry"})
            continue
        kind, omitted = "binary", False
        if is_text(path):
            kind = "text"
            if len(data) > MAX_SINGLE_TEXT:
                omitted = True
            elif len(references) >= MAX_REFERENCE_FILES or used >= MAX_REFERENCE_CHARS:
                omitted = True
            else:
                text = decode_text(data)
                if text is None:
                    kind = "binary"
                elif used + len(text) > MAX_REFERENCE_CHARS:
                    omitted = True
                else:
                    references[path] = text
                    used += len(text)
        manifest.append({"path": path, "size": len(data), "kind": kind, **({"omitted": True} if omitted else {})})
    return references, manifest


def runtime_reference_paths(skill: dict) -> list[str]:
    """List references to suggest in chat. The full package stays available by path."""
    paths = dict.fromkeys(skill.get("references") or {})
    for item in skill.get("package_files") or []:
        if not isinstance(item, dict):
            continue
        path = item.get("path")
        if (isinstance(path, str) and path and item.get("kind") != "entry" and is_text(path)
                and (item.get("size") or 0) <= MAX_SINGLE_TEXT):
            # An older manifest may label an OWL file as binary. The ZIP reader still supports it.
            paths.setdefault(path)
    references = []
    for path in paths:
        parts = PurePosixPath(path).parts
        if (parts and not any(part.casefold() in {"scripts", "tests", "agents", "assets", "__pycache__", ".git"}
                              for part in parts[:-1])
                and PurePosixPath(path).suffix.casefold() not in {".py", ".sh", ".ps1", ".js", ".ts", ".svg"}
                and parts[-1].casefold() not in {"skill.md", "agents.md"}):
            references.append(path)
    return references


def parse_package(entries: list[tuple[str, bytes]]) -> dict:
    entry_path, package, ignored = normalize_entries(entries)
    entry_data = next((data for path, data in package if path == entry_path), b"")
    entry_text = decode_text(entry_data)
    if entry_text is None:
        raise SkillPackageError("SKILL.md 必须是 UTF-8 或 GB18030 文本")
    meta: dict = {}
    match = re.match(r"\A---\s*\n(.*?)\n---\s*\n", entry_text, re.S)
    if match:
        if len(match.group(1)) > MAX_FRONTMATTER_CHARS:
            raise SkillPackageError("SKILL.md 元信息过长")
        parsed = parse_yaml(match.group(1)) or {}
        if not isinstance(parsed, dict):
            raise SkillPackageError("Skill 元信息必须为对象")
        meta = parsed
        entry_text = entry_text[match.end():]
    instructions = entry_text.strip() or str(meta.get("description") or "按 Skill 参考资料执行。")
    if len(instructions) > MAX_INSTRUCTIONS_CHARS:
        raise SkillPackageError("SKILL.md 正文最多 10 万字")
    references, manifest = _build_analysis(entry_path, package)
    category = str(meta.get("category") or "").strip()[:30]
    return {
        "resource_type": "expert" if meta.get("resource_type") == "expert" else "skill",
        "name": str(meta.get("name") or PurePosixPath(entry_path).stem or "导入的 Skill")[:100],
        "description": str(meta.get("description") or "")[:500],
        "category": category,
        "instructions": instructions,
        "references": references,
        "package_files": manifest[:400],
        "ignored_files": ignored,
        "entry_path": entry_path,
    }


def package_root(upload_dir: Path) -> Path:
    return upload_dir.resolve() / "workspace-assistant"


def save_temp_package(upload_dir: Path, token: str, content: bytes) -> Path:
    if not re.fullmatch(r"[a-f0-9]{32}", token):
        raise SkillPackageError("导入标识无效")
    root = package_root(upload_dir) / "imports"
    root.mkdir(parents=True, exist_ok=True)
    path = root / f"{token}.zip"
    path.write_bytes(content)
    return path


def claim_package(upload_dir: Path, token: str, resource_id: str) -> Path:
    if not re.fullmatch(r"[a-f0-9]{32}", token):
        raise SkillPackageError("导入标识无效")
    temp = package_root(upload_dir) / "imports" / f"{token}.zip"
    if not temp.is_file():
        raise SkillPackageError("导入包已过期，请重新上传")
    target_dir = package_root(upload_dir) / "resources"
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / f"{resource_id}.zip"
    temp.replace(target)
    return target


def package_manifest(package_path: Path) -> list[dict]:
    if not package_path.is_file():
        return []
    try:
        entries = read_zip(package_path.read_bytes())
        entry_path, package, _ignored = normalize_entries(entries)
    except (SkillPackageError, OSError):
        return []
    _references, manifest = _build_analysis(entry_path, package)
    return manifest[:400]


def json_list(raw: str | None) -> list[str]:
    if not raw:
        return []
    try:
        value = json.loads(raw)
    except ValueError as error:
        raise SkillPackageError("文件路径清单格式无效") from error
    if not isinstance(value, list):
        raise SkillPackageError("文件路径清单格式无效")
    return [safe_path(str(item)) for item in value]
