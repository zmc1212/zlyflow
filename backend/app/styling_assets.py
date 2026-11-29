from __future__ import annotations

import csv
import hashlib
import json
import mimetypes
from dataclasses import dataclass
from pathlib import Path
from typing import Callable
from urllib.parse import quote

from typing import Annotated

from fastapi import Depends, HTTPException, Path as ApiPath, Request
from fastapi.responses import FileResponse, Response


@dataclass(frozen=True)
class StylingLibrary:
    folder: str
    role: str
    key: str
    source_url: str


# PoseWear 的 12 个图库映射到造型工作台的 9 个角色。姿势和深度图会在目录里
# 合并成同一条目，通过 variant.representation 区分线稿与深度图。
STYLING_LIBRARIES: tuple[StylingLibrary, ...] = (
    StylingLibrary("posewear-costume", "garment", "costume", "https://posewear.pages.dev/#costume"),
    StylingLibrary("posewear-anime", "garment", "anime", "https://posewear.pages.dev/#anime"),
    StylingLibrary("posewear-dynasties", "garment", "dynasties", "https://posewear.pages.dev/#dyn"),
    StylingLibrary("posewear-poses", "pose", "poses", "https://posewear.pages.dev/#pose"),
    StylingLibrary("posewear-depth", "pose", "depth", "https://posewear.pages.dev/#depth"),
    StylingLibrary("posewear-portraits", "person", "portraits", "https://posewear.pages.dev/#portrait"),
    StylingLibrary("posewear-expressions", "expression", "expressions", "https://posewear.pages.dev/#expr"),
    StylingLibrary("posewear-hair", "hair", "hair", "https://posewear.pages.dev/#hair"),
    StylingLibrary("posewear-scenes", "scene", "scenes", "https://posewear.pages.dev/#scene"),
    StylingLibrary("posewear-lights", "lighting", "lights", "https://posewear.pages.dev/#light"),
    StylingLibrary("posewear-props", "prop", "props", "https://posewear.pages.dev/#prop"),
    StylingLibrary("posewear-furniture", "furniture", "furniture", "https://posewear.pages.dev/#furn"),
)
LIBRARY_BY_FOLDER = {library.folder: library for library in STYLING_LIBRARIES}
IMAGE_SUFFIXES = {".webp", ".jpg", ".jpeg", ".png"}
IMAGE_MEDIA_TYPES = {".webp": "image/webp", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png"}
# 每个素材根目录缓存「签名 → 条目列表 + 序列化后的目录 JSON」，ETag 直接对字节做哈希。
_CATALOG_CACHE: dict[str, tuple[tuple[tuple[int, int], ...], list[dict], bytes]] = {}


def _text(row: dict[str, str], *keys: str) -> str:
    for key in keys:
        value = str(row.get(key) or "").strip()
        if value:
            return value
    return ""


def _image_rel(row: dict[str, str]) -> str:
    return (_text(row, "file_i", "file_m", "file_t")).replace("\\", "/")


def _asset_url(folder: str, relative: str) -> str:
    return f"/api/styling/assets/{folder}/{quote(relative, safe='/')}"


def _category(library: StylingLibrary, row: dict[str, str], image_rel: str) -> str:
    if library.folder in {"posewear-costume", "posewear-anime"}:
        return _text(row, "category", "category_en")
    if library.folder == "posewear-dynasties":
        return _text(row, "line")
    if library.folder == "posewear-portraits":
        parts = image_rel.split("/")[1:-1]
        return " / ".join(part for part in parts if part)
    if library.folder in {"posewear-poses", "posewear-depth"}:
        return " / ".join(part for part in (_text(row, "line"), _text(row, "cat")) if part)
    if library.folder in {"posewear-hair", "posewear-expressions"}:
        return _text(row, "cat")
    return " / ".join(part for part in (_text(row, "cat"), _text(row, "line")) if part)


def _entry_prompt(library: StylingLibrary, row: dict[str, str]) -> tuple[str, str]:
    zh = _text(row, "zh", "zh_prompt")
    en = _text(row, "en", "en_prompt")
    if library.folder == "posewear-dynasties":
        line = _text(row, "line")
        if line:
            zh = f"{zh.rstrip('。.,，')}，{line}" if zh else line
            en = f"{en.rstrip('.,')}, {line}" if en else line
    return zh, en


def _search_text(row: dict[str, str], title: str, category: str) -> str:
    values = [title, category, _text(row, "no"), _text(row, "keywords"), _text(row, "zh", "zh_prompt")]
    return " ".join(dict.fromkeys(value for value in values if value))


def _variant_id(row: dict[str, str], representation: str) -> str:
    angle = _text(row, "angle_zh") or "default"
    return f"{angle}-{representation or 'default'}"


def build_posewear_catalog(root: Path) -> list[dict]:
    """Scan downloads/posewear-*/catalog.csv into a compact, deterministic catalog.

    One entry is one selectable asset (an outfit, portrait, or pose). Pose line and
    depth rows share the same id, so they are merged into one entry with two
    representations. Rows whose large image is missing are skipped.
    """
    entries: dict[str, dict] = {}
    for library in STYLING_LIBRARIES:
        folder = root / library.folder
        catalog_csv = folder / "catalog.csv"
        if not catalog_csv.is_file():
            continue
        with catalog_csv.open("r", encoding="utf-8-sig", newline="") as handle:
            for row in csv.DictReader(handle):
                image_rel = _image_rel(row)
                if not image_rel or not (folder / image_rel).is_file():
                    continue
                raw_id = _text(row, "id", "no")
                if not raw_id:
                    continue
                entry_id = f"posewear-pose-{raw_id}" if library.role == "pose" else f"posewear-{library.key}-{raw_id}"
                representation = "depth" if library.folder == "posewear-depth" else ("line" if library.folder == "posewear-poses" else "")
                angle = _text(row, "angle_zh")
                prompt_zh, prompt_en = _entry_prompt(library, row)
                title = _text(row, "title") or _text(row, "no") or raw_id
                category = _category(library, row, image_rel)
                entry = entries.get(entry_id)
                if entry is None:
                    entry = {
                        "id": entry_id,
                        "role": library.role,
                        "title": title,
                        "category": category,
                        "searchText": _search_text(row, title, category),
                        "source": "PoseWear",
                        "sourceUrl": library.source_url,
                        "collection": library.folder,
                        "promptZh": prompt_zh,
                        "promptEn": prompt_en,
                        "variants": [],
                    }
                    entries[entry_id] = entry
                elif not entry.get("promptZh") and prompt_zh:
                    entry["promptZh"] = prompt_zh
                elif not entry.get("promptEn") and prompt_en:
                    entry["promptEn"] = prompt_en

                variant_id = _variant_id(row, representation)
                if any(variant["id"] == variant_id for variant in entry["variants"]):
                    variant_id = f"{variant_id}-{len(entry['variants']) + 1}"
                thumbnail_rel = _text(row, "file_t") or image_rel
                entry["variants"].append({
                    "id": variant_id,
                    "image": _asset_url(library.folder, image_rel),
                    "thumbnail": _asset_url(library.folder, thumbnail_rel.replace("\\", "/")),
                    "angle": angle,
                    "angleEn": _text(row, "angle_en"),
                    "poseGroup": f"{entry_id}:{angle}" if library.role == "pose" else "",
                    "representation": representation,
                })
    return list(entries.values())


def _catalog_signature(root: Path) -> tuple[tuple[int, int], ...]:
    signature = []
    for library in STYLING_LIBRARIES:
        catalog_csv = root / library.folder / "catalog.csv"
        if catalog_csv.is_file():
            stat = catalog_csv.stat()
            signature.append((stat.st_mtime_ns, stat.st_size))
    return tuple(signature)


def catalog_available(root: Path) -> bool:
    return any((root / library.folder / "catalog.csv").is_file() for library in STYLING_LIBRARIES)


def catalog_payload(root: Path) -> bytes:
    """Serialized `/api/styling/catalog` body, cached next to the entry list.

    The response additionally carries `root`（当前查找的素材目录）和 `available`
    （是否找到任一图库的 catalog.csv），供前端在目录缺失时给出配置指引。
    """
    signature = _catalog_signature(root)
    cached = _CATALOG_CACHE.get(str(root))
    if cached and cached[0] == signature:
        return cached[2]
    entries = build_posewear_catalog(root)
    payload = {
        "source": "PoseWear",
        "count": len(entries),
        "entries": entries,
        "root": str(root),
        "available": catalog_available(root),
    }
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    _CATALOG_CACHE[str(root)] = (signature, entries, body)
    return body


def resolve_styling_asset(root: Path, library: str, relative: str) -> Path:
    spec = LIBRARY_BY_FOLDER.get(library)
    if spec is None:
        raise HTTPException(status_code=404, detail="素材不存在")
    base = (root / spec.folder).resolve()
    target = (base / relative).resolve()
    try:
        target.relative_to(base)
    except ValueError as error:
        raise HTTPException(status_code=404, detail="素材不存在") from error
    if target.suffix.lower() not in IMAGE_SUFFIXES or not target.is_file():
        raise HTTPException(status_code=404, detail="素材不存在")
    return target


def register_styling_asset_routes(app, *, current_user: Callable, root: Path) -> None:
    @app.get(
        "/api/styling/catalog",
        tags=["画布"],
        summary="读取造型工作台的 PoseWear 参考素材目录",
    )
    def styling_catalog(request: Request, user: dict = Depends(current_user)) -> Response:
        body = catalog_payload(root)
        etag = f'"{hashlib.sha256(body).hexdigest()[:32]}"'
        if_none_match = request.headers.get("if-none-match")
        if if_none_match and etag in [tag.strip() for tag in if_none_match.split(",")]:
            return Response(status_code=304, headers={"ETag": etag, "Cache-Control": "private, no-cache"})
        return Response(
            content=body,
            media_type="application/json",
            headers={"ETag": etag, "Cache-Control": "private, no-cache"},
        )

    @app.get(
        "/api/styling/assets/{library}/{relative:path}",
        tags=["画布"],
        summary="读取 PoseWear 本地参考图",
    )
    def styling_asset(
        library: Annotated[str, ApiPath(description="素材库名称，如 posewear-costume。")],
        relative: Annotated[str, ApiPath(description="库内素材的相对路径。")],
        user: dict = Depends(current_user),
    ) -> FileResponse:
        path = resolve_styling_asset(root, library, relative)
        return FileResponse(
            path,
            media_type=IMAGE_MEDIA_TYPES.get(path.suffix.lower()) or mimetypes.guess_type(path.name)[0] or "application/octet-stream",
            headers={"Cache-Control": "private, max-age=604800"},
        )
