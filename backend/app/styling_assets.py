from __future__ import annotations

import csv
import hashlib
import json
import mimetypes
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Annotated, Callable, Literal
from urllib.parse import quote

from fastapi import Depends, HTTPException, Path as ApiPath, Query, Request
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
STYLING_ROLES = {library.role for library in STYLING_LIBRARIES}
ZLY_LIBRARY_FOLDER = "zly-styling-library"
ZLY_CATALOG_FILES = ("catalog.json", "generation-plan.jsonl")
IMAGE_SUFFIXES = {".webp", ".jpg", ".jpeg", ".png"}
IMAGE_MEDIA_TYPES = {".webp": "image/webp", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png"}
CatalogSource = Literal["zly", "posewear"]


@dataclass(frozen=True)
class CatalogSnapshot:
    signature: tuple[tuple[Path, int, int], ...]
    body: bytes
    etag: str
    generation_prompts: dict[str, str]


_CATALOG_CACHE: dict[tuple[Path, CatalogSource], CatalogSnapshot] = {}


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


def _image_path(base: Path, relative: str) -> Path | None:
    try:
        target = (base / relative).resolve()
        if target.is_relative_to(base) and target.suffix.lower() in IMAGE_SUFFIXES and target.is_file():
            return target
    except (OSError, ValueError, RuntimeError):
        pass
    return None


def _zly_image_path(base: Path, relative: str, section: str) -> Path | None:
    parts = PurePosixPath(relative).parts
    if len(parts) < 3 or parts[0] != section or ".." in parts or "\\" in relative or ":" in relative:
        return None
    return _image_path(base / section, PurePosixPath(*parts[1:]).as_posix())


def _reference_prompt(description: str, guide: str, *, english: bool = False) -> str:
    separator = ". " if english else "。"
    return separator.join(text.rstrip("。. ") for text in (description, guide) if text)


def build_zly_catalog(base: Path) -> tuple[list[dict], dict[str, str]]:
    base = base.resolve()
    manifest = json.loads((base / ZLY_CATALOG_FILES[0]).read_text(encoding="utf-8"))
    if not isinstance(manifest, dict) or not isinstance(manifest.get("entries"), list):
        raise ValueError("ZLY 图库目录格式无效")
    plan = {}
    with (base / ZLY_CATALOG_FILES[1]).open(encoding="utf-8") as handle:
        for line in handle:
            if line.strip():
                row = json.loads(line)
                if isinstance(row, dict) and (job_id := _text(row, "job_id")):
                    plan[job_id] = row

    entries: list[dict] = []
    prompts: dict[str, str] = {}
    for item in manifest["entries"]:
        if not isinstance(item, dict) or not isinstance(item.get("variants"), list):
            continue
        asset_id, role = _text(item, "asset_id"), _text(item, "role")
        title, category, collection = _text(item, "title"), _text(item, "category"), _text(item, "collection")
        if not asset_id or not title or role not in STYLING_ROLES:
            continue
        if role == "pose":
            category = " / ".join(reversed(category.split(" / ", 1)))
        guide_zh, guide_en = _text(item, "prompt_zh"), _text(item, "prompt_en")
        search = [asset_id, title, category, collection]
        variants = []
        for view in item["variants"]:
            if not isinstance(view, dict):
                continue
            variant_id, image = _text(view, "job_id"), _text(view, "image")
            row = plan.get(variant_id, {})
            prompt = _text(row, "generation_prompt")
            if not prompt or row.get("asset_id") != asset_id or row.get("image") != image:
                continue
            if _zly_image_path(base, image, "images") is None:
                continue
            thumbnail = _text(view, "thumbnail")
            if _zly_image_path(base, thumbnail, "thumbnails") is None:
                thumbnail = image
            angle, representation = _text(view, "view"), _text(view, "representation")
            zh, en = _text(row, "source_prompt_zh"), _text(row, "source_prompt_en")
            search.extend((zh, en))
            variants.append({
                "id": variant_id,
                "image": _asset_url(ZLY_LIBRARY_FOLDER, image),
                "thumbnail": _asset_url(ZLY_LIBRARY_FOLDER, thumbnail),
                "angle": angle,
                "angleEn": _text(view, "view_en"),
                "representation": representation,
                "poseGroup": f"{asset_id}:{angle}" if role == "pose" else "",
                "promptZh": _reference_prompt(zh, guide_zh),
                "promptEn": _reference_prompt(en, guide_en, english=True),
            })
            prompts[variant_id] = prompt
        if variants:
            entries.append({
                "id": asset_id, "role": role, "title": title, "category": category,
                "searchText": " ".join(dict.fromkeys(value for value in search if value)),
                "source": "ZLY 图库", "sourceUrl": "", "collection": collection,
                "variants": variants,
            })
    return entries, prompts


def _catalog_snapshot(root: Path, source: CatalogSource) -> CatalogSnapshot:
    base = root / ZLY_LIBRARY_FOLDER if source == "zly" else root
    paths = (
        [base / name for name in ZLY_CATALOG_FILES] if source == "zly"
        else [base / library.folder / "catalog.csv" for library in STYLING_LIBRARIES]
    )
    files = []
    for path in paths:
        if path.is_file():
            stat = path.stat()
            files.append((path, stat.st_mtime_ns, stat.st_size))
    signature = tuple(files)
    key = (root, source)
    cached = _CATALOG_CACHE.get(key)
    if cached and cached.signature == signature:
        return cached

    available = len(signature) == len(paths) if source == "zly" else bool(signature)
    entries, prompts = [], {}
    if available:
        if source == "zly":
            entries, prompts = build_zly_catalog(base)
        else:
            entries = build_posewear_catalog(base)
    payload = {
        "source": "ZLY 图库" if source == "zly" else "PoseWear",
        "count": len(entries),
        "variantCount": sum(len(entry["variants"]) for entry in entries),
        "entries": entries,
        "root": str(base),
        "available": available,
    }
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    snapshot = CatalogSnapshot(signature, body, f'"{hashlib.sha256(body).hexdigest()[:32]}"', prompts)
    _CATALOG_CACHE[key] = snapshot
    return snapshot


def resolve_styling_asset(root: Path, library: str, relative: str) -> Path:
    target = None
    if library == ZLY_LIBRARY_FOLDER:
        section = relative.partition("/")[0]
        if section in {"images", "thumbnails"}:
            target = _zly_image_path((root / library).resolve(), relative, section)
    elif library in LIBRARY_BY_FOLDER:
        target = _image_path((root / library).resolve(), relative)
    if target is None:
        raise HTTPException(status_code=404, detail="素材不存在")
    return target


def register_styling_asset_routes(app, *, current_user: Callable, root: Path) -> None:
    def snapshot(source: CatalogSource) -> CatalogSnapshot:
        try:
            return _catalog_snapshot(root, source)
        except (OSError, ValueError) as error:
            raise HTTPException(status_code=503, detail="造型图库目录读取失败，请检查素材清单") from error

    @app.get("/api/styling/catalog", tags=["画布"], summary="读取造型工作台的参考素材目录")
    def styling_catalog(
        request: Request,
        source: Annotated[CatalogSource, Query(description="图库来源，zly 为平台图库，posewear 为旧图库")] = "posewear",
        user: dict = Depends(current_user),
    ) -> Response:
        data = snapshot(source)
        headers = {"ETag": data.etag, "Cache-Control": "private, no-cache"}
        if data.etag in [tag.strip() for tag in request.headers.get("if-none-match", "").split(",")]:
            return Response(status_code=304, headers=headers)
        return Response(content=data.body, media_type="application/json", headers=headers)

    @app.get("/api/styling/prompts/zly/{variant_id}", tags=["画布"], summary="读取 ZLY 素材的出图提示词")
    def styling_generation_prompt(
        variant_id: Annotated[str, ApiPath(description="ZLY 素材视图编号")],
        user: dict = Depends(current_user),
    ) -> dict[str, str]:
        prompt = snapshot("zly").generation_prompts.get(variant_id)
        if not prompt:
            raise HTTPException(status_code=404, detail="素材提示词不存在")
        return {"prompt": prompt}

    @app.get(
        "/api/styling/assets/{library}/{relative:path}",
        tags=["画布"],
        summary="读取造型图库的本地参考图",
    )
    def styling_asset(
        library: Annotated[str, ApiPath(description="素材库目录名，如 zly-styling-library 或 posewear-costume")],
        relative: Annotated[str, ApiPath(description="库内素材的相对路径")],
        user: dict = Depends(current_user),
    ) -> FileResponse:
        path = resolve_styling_asset(root, library, relative)
        return FileResponse(
            path,
            media_type=IMAGE_MEDIA_TYPES.get(path.suffix.lower()) or mimetypes.guess_type(path.name)[0] or "application/octet-stream",
            headers={"Cache-Control": "private, max-age=604800"},
        )
