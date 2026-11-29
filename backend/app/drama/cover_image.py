"""OpenAI-compatible cover rendering for the local drama manager.

Two execution modes share the same configuration block:

* ``openai_images`` calls OpenAI-compatible image generation and edit endpoints
  directly (default; also used by the Douyin recommendation timeout fallback).
* ``openai_api_skill`` runs the locally installed ``openai-api-image`` skill
  script with the encrypted API key passed only through the child environment.

The browser channel can call :func:`generate_pair` with its fixed fallback prompt
when Douyin's recommendation times out.
"""
from __future__ import annotations

import io
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from PIL import Image

from ..credentials import CredentialManager
from ..llm_client import OpenAICompatibleClient, LlmError

DEFAULT_BASE_URL = "https://api.openai.com/v1"
DEFAULT_MODEL = "gpt-image-1"
DEFAULT_SKILL_MODEL = "gpt-image-2.5-flare"
GENERATION_TIMEOUT = 150.0
SKILL_TIMEOUT = 300.0
PROVIDER_DIRECT = "openai_images"
PROVIDER_SKILL = "openai_api_skill"
PROVIDERS = {PROVIDER_DIRECT, PROVIDER_SKILL}
SKILL_CREDENTIAL_TARGET = "Codex/OpenAI-Image-API"

# gpt-image models emit fixed canvases, so render the nearest tall/wide size and
# center-crop to the exact cover ratio Douyin expects.
_RATIOS = {"portrait": ("1024x1536", (3, 4)), "landscape": ("1536x1024", (4, 3))}
_LABELS = {"portrait": "竖版_3x4", "landscape": "横版_4x3"}
_RATIO_TEXT = {"portrait": "3:4", "landscape": "4:3"}
PROJECT_SIZE = "1024x1024"
PROJECT_RATIO = (1, 1)
PROJECT_RATIO_TEXT = "1:1"
PROJECT_OUTPUT_SIZE = (1080, 1080)
PROJECT_OUTPUT_TEXT = "1080x1080"

# The fixed POV fallback used when Douyin's own recommendation times out.
COVER_PROMPT = (
    "First-person point of view from a seated male programmer looking up at his "
    "female colleague as she leans down toward his desk in a bright modern "
    "open-plan office. She wears a fitted grey business skirt suit over sheer "
    "black stockings; her long legs and heeled feet are prominent in the "
    "foreground with shallow depth of field. Playful comedic-office mood, "
    "natural skin, realistic photography, cubicles and monitors softly blurred "
    "behind her, professional lighting, high detail, no text, no watermark."
)

_SKILL_STATUS_CACHE: dict[str, tuple[float, bool]] = {}


def _skill_candidates() -> list[Path]:
    home = Path.home()
    return [
        home / ".sclaw/agent/skills/openai-api-image/scripts/openai_image.py",
        home / ".codex/skills/openai-api-image/scripts/openai_image.py",
    ]


def default_skill_script() -> Path:
    candidates = _skill_candidates()
    return next((path for path in candidates if path.is_file()), candidates[0])


def resolve_skill_script(config: dict) -> Path:
    raw = str(config.get("skillScript") or "").strip()
    return Path(raw).expanduser() if raw else default_skill_script()


def normalize(raw: dict | None) -> dict:
    raw = raw or {}
    provider = str(raw.get("provider") or PROVIDER_DIRECT).strip().lower()
    if provider not in PROVIDERS:
        provider = PROVIDER_DIRECT
    model_default = DEFAULT_SKILL_MODEL if provider == PROVIDER_SKILL else DEFAULT_MODEL
    return {
        "enabled": bool(raw.get("enabled")),
        "provider": provider,
        "baseUrl": str(raw.get("baseUrl") or DEFAULT_BASE_URL).strip() or DEFAULT_BASE_URL,
        "model": str(raw.get("model") or model_default).strip() or model_default,
        "skillScript": str(raw.get("skillScript") or "").strip(),
        "apiKeyEncrypted": raw.get("apiKeyEncrypted") or None,
    }


def _decrypt(config: dict, credential_key: str | None) -> str | None:
    encrypted = config.get("apiKeyEncrypted")
    if not encrypted:
        return None
    return CredentialManager(credential_key).decrypt(encrypted)


def _skill_status(script: Path) -> bool:
    """Ask the skill whether it can see a credential, without exposing the key."""
    if os.environ.get("OPENAI_API_KEY", "").strip():
        return True
    try:
        key = str(script.resolve())
        mtime = script.stat().st_mtime
    except OSError:
        return False
    cached = _SKILL_STATUS_CACHE.get(key)
    now = time.monotonic()
    if cached and cached[0] == mtime and now - cached[1] < 30:
        return cached[1] is True
    try:
        process = subprocess.run(
            [sys.executable, str(script), "--status"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=15, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        payload = json.loads(process.stdout or "{}") if process.returncode == 0 else {}
        configured = bool(payload.get("configured"))
    except (OSError, ValueError, subprocess.SubprocessError):
        configured = False
    _SKILL_STATUS_CACHE[key] = (mtime, configured)
    return configured


def availability(config: dict, credential_key: str | None) -> tuple[bool, str | None]:
    config = normalize(config)
    if not config.get("enabled"):
        return False, "封面生图未启用，请在 AI 设置中开启。"
    if config["provider"] == PROVIDER_SKILL:
        script = resolve_skill_script(config)
        if not script.is_file():
            return False, f"未找到 openai-api-image 技能脚本：{script}"
        encrypted = config.get("apiKeyEncrypted")
        if encrypted:
            credentials = CredentialManager(credential_key)
            if not credentials.ready:
                return False, credentials.error or "凭证主密钥不可用，无法解密生图 Key。"
            if not _decrypt(config, credential_key):
                return False, "生图 API Key 无法解密，请重新填写。"
        elif not _skill_status(script):
            return False, ("openai-api-image 技能未找到 API Key；"
                           "请先用该技能保存凭据，或在此填写 API Key。")
        return True, None
    if not config.get("apiKeyEncrypted"):
        return False, "尚未配置 OpenAI 生图 API Key。"
    credentials = CredentialManager(credential_key)
    if not credentials.ready:
        return False, credentials.error or "凭证主密钥不可用，无法解密生图 Key。"
    if not _decrypt(config, credential_key):
        return False, "OpenAI 生图 API Key 无法解密，请重新填写。"
    return True, None


def looks_like_image_model(model_id: str) -> bool:
    lowered = (model_id or "").strip().lower()
    if not lowered:
        return False
    return any(marker in lowered for marker in (
        "image", "dall-e", "dalle", "gpt-image", "flux", "stable-diffusion", "sdxl",
        "sd3", "seedream", "seededit", "kolors", "qwen-image", "wanx", "hunyuan-image",
        "ideogram", "recraft", "imagen", "midjourney", "playground-v",
    ))


def list_models(config: dict, credential_key: str | None, *, base_url: str = "", api_key: str = "",
                provider: str = "", timeout: float = 15.0) -> dict[str, Any]:
    """Read image-capable model IDs from an OpenAI-compatible ``/models`` route.

    The manager never persists the temporary key supplied by the settings form;
    callers may test a URL/key before saving it.  A provider that advertises no
    recognizable image names still returns its full catalog so custom proxies
    with opaque model IDs remain usable.
    """
    config = normalize(config)
    selected_provider = (provider or config["provider"]).strip().lower()
    if selected_provider not in PROVIDERS:
        raise ValueError("生图模式无效，请选择直连 API 或 openai-api-image 技能")
    if selected_provider == PROVIDER_SKILL:
        raise ValueError("openai-api-image 技能模式不支持拉取模型，请填写脚本支持的模型名")
    base = (base_url or config["baseUrl"]).strip().rstrip("/")
    if not base.lower().startswith(("http://", "https://")):
        raise ValueError("生图 Base URL 必须是 http 或 https 地址")
    key = (api_key or "").strip()
    if not key:
        key = _decrypt(config, credential_key) or ""
    if not key:
        raise ValueError("请先填写生图 API Key，再拉取模型")
    try:
        rows = OpenAICompatibleClient(base_url=base, api_key=key).list_models(timeout=timeout)
    except LlmError as error:
        raise ValueError(f"拉取生图模型失败：{error}") from error
    all_ids = [str(row.get("id") or "").strip() for row in rows if row.get("id")]
    image_ids = {model for model in all_ids if looks_like_image_model(model)}
    selected = [row for row in rows if str(row.get("id") or "") in image_ids] if image_ids else rows
    message = ("上游未返回模型。" if not all_ids else
               f"已筛选 {len(selected)} 个图片模型（上游共 {len(all_ids)} 个）。" if image_ids else
               f"未识别出明显图片模型，已列出上游全部 {len(all_ids)} 个模型。")
    return {"models": [{"id": str(row["id"]), "label": str(row.get("label") or row["id"]),
                        "image": str(row["id"]) in image_ids} for row in selected],
            "total": len(all_ids), "filtered": bool(image_ids), "message": message}


def public_config(config: dict, credential_key: str | None) -> dict[str, Any]:
    config = normalize(config)
    api_key = _decrypt(config, credential_key)
    masked = None
    if api_key:
        masked = (f"{api_key[:3]}{'*' * max(5, min(16, len(api_key) - 5))}{api_key[-2:]}"
                  if len(api_key) > 5 else "*****")
    available, reason = availability(config, credential_key)
    script = resolve_skill_script(config)
    return {"enabled": config["enabled"], "provider": config["provider"],
            "providerLabel": "OpenAI Images API（直连）" if config["provider"] == PROVIDER_DIRECT
            else "openai-api-image 技能（本机）",
            "baseUrl": config["baseUrl"], "model": config["model"],
            "skillScript": config["skillScript"], "resolvedSkillScript": str(script),
            "skillScriptExists": script.is_file(),
            "defaultSkillScript": str(default_skill_script()),
            "apiKeyMasked": masked, "hasApiKey": bool(config["apiKeyEncrypted"]),
            "available": available, "unavailableReason": reason,
            "defaultPrompt": COVER_PROMPT}


def update(current: dict | None, credential_key: str | None, payload: dict) -> dict:
    """Return the new stored config block from a settings payload (never echoes the key)."""
    config = normalize(current)
    previous_provider = config["provider"]
    if "provider" in payload:
        provider = str(payload.get("provider") or "").strip().lower()
        if provider and provider not in PROVIDERS:
            raise ValueError("生图模式无效，请选择直连 API 或 openai-api-image 技能")
        if provider:
            config["provider"] = provider
    if "enabled" in payload:
        config["enabled"] = bool(payload["enabled"])
    base_url = str(payload.get("baseUrl") or "").strip()
    if base_url:
        if not base_url.lower().startswith(("http://", "https://")):
            raise ValueError("生图 Base URL 必须是 http 或 https 地址")
        config["baseUrl"] = base_url.rstrip("/")
    skill_script = str(payload.get("skillScript") or "").strip()
    if skill_script:
        path = Path(skill_script).expanduser()
        if not path.is_file():
            raise ValueError("openai-api-image 技能脚本不存在，请检查路径")
        if path.suffix.lower() != ".py":
            raise ValueError("技能脚本应为 openai_image.py")
        config["skillScript"] = str(path)
    model = str(payload.get("model") or "").strip()
    if model:
        if config["provider"] == PROVIDER_SKILL and not re.fullmatch(r"[A-Za-z0-9_.-]+", model):
            raise ValueError("技能模式只支持字母、数字、点、下划线和短横线的模型名")
        config["model"] = model
    elif config["provider"] != previous_provider:
        config["model"] = DEFAULT_SKILL_MODEL if config["provider"] == PROVIDER_SKILL else DEFAULT_MODEL
    api_key = str(payload.get("apiKey") or "").strip()
    if api_key:
        credentials = CredentialManager(credential_key)
        if not credentials.ready:
            raise ValueError(credentials.error or "凭证主密钥不可用，无法保存生图 Key")
        lowered = api_key.lower()
        if lowered.startswith("bearer "):
            api_key = api_key[7:].strip()
        config["apiKeyEncrypted"] = credentials.encrypt(api_key)
    elif payload.get("clearApiKey"):
        config["apiKeyEncrypted"] = None
    return config


def _client(config: dict, credential_key: str | None) -> OpenAICompatibleClient:
    api_key = _decrypt(config, credential_key)
    if not api_key:
        raise LlmError("OpenAI 生图 API Key 未配置或无法解密")
    return OpenAICompatibleClient(base_url=config["baseUrl"], api_key=api_key)


def _crop_to_ratio(data: bytes, ratio: tuple[int, int]) -> bytes:
    buffer = io.BytesIO()
    with Image.open(io.BytesIO(data)) as image:
        width, height = image.size
        units = min(width // ratio[0], height // ratio[1])
        if not units:
            raise LlmError("生成图片尺寸太小，无法裁切到封面比例")
        crop_width, crop_height = ratio[0] * units, ratio[1] * units
        left, top = (width - crop_width) // 2, (height - crop_height) // 2
        cropped = image.crop((left, top, left + crop_width, top + crop_height))
        cropped.convert("RGB").save(buffer, format="PNG")
    return buffer.getvalue()


def _resize_to(data: bytes, size: tuple[int, int]) -> bytes:
    image = Image.open(io.BytesIO(data))
    if image.mode != "RGB":
        image = image.convert("RGB")
    if image.size != size:
        image = image.resize(size, Image.Resampling.LANCZOS)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def _orientation_prompt(prompt: str, kind: str) -> str:
    guide = ("竖版 3:4 构图：人物上半身与关键道具居中偏上，顶部预留标题安全区，"
             "底部不要裁掉脸部或关键动作；" if kind == "portrait" else
             "横版 4:3 构图：横向展开人物关系和环境，主体避开画面正中央的平台控件区域，"
             "左右保留标题与人物安全区；")
    return f"{prompt.rstrip()}\n{guide}输出比例 {_RATIO_TEXT[kind]}。"


def _render_direct(config: dict, credential_key: str | None, prompt: str, size: str,
                   timeout: float, reference_image: bytes | None = None) -> bytes:
    reference = {"reference_image": reference_image} if reference_image is not None else {}
    return _client(config, credential_key).generate_image(
        prompt=prompt, model=config["model"], size=size, timeout=timeout, **reference)


def _skill_error(process: subprocess.CompletedProcess) -> str:
    raw = (process.stderr or process.stdout or "").strip()
    try:
        payload = json.loads(raw.splitlines()[-1]) if raw else {}
    except ValueError:
        payload = {}
    if isinstance(payload, dict) and payload.get("error"):
        return str(payload["error"])
    return raw[-800:] or f"openai-api-image 技能退出码 {process.returncode}"


def _render_skill(config: dict, credential_key: str | None, prompt: str, size: str,
                  timeout: float, reference_image: bytes | None = None) -> bytes:
    script = resolve_skill_script(config)
    if not script.is_file():
        raise LlmError(f"未找到 openai-api-image 技能脚本：{script}")
    with tempfile.TemporaryDirectory(prefix="drama-cover-skill-") as temporary:
        directory = Path(temporary)
        prompt_file = directory / "prompt.txt"
        prompt_file.write_text(prompt, encoding="utf-8")
        command = [
            sys.executable, str(script), "--prompt-file", str(prompt_file),
            "--output-dir", str(directory), "--name", "cover", "--model", config["model"],
            "--size", size, "--quality", "medium", "--format", "png",
            "--timeout", str(max(1, int(timeout))),
        ]
        if reference_image is not None:
            reference_file = directory / "reference.png"
            reference_file.write_bytes(reference_image)
            command.extend(["--reference", str(reference_file)])
        env = os.environ.copy()
        key = _decrypt(config, credential_key)
        if key:
            env["OPENAI_API_KEY"] = key
        try:
            process = subprocess.run(
                command, capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=timeout + 45, env=env,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except subprocess.TimeoutExpired as error:
            raise LlmError(f"openai-api-image 技能生图超时（等待 {timeout:.0f} 秒）") from error
        except OSError as error:
            raise LlmError(f"无法启动 openai-api-image 技能：{error}") from error
        if process.returncode:
            raise LlmError(_skill_error(process))
        try:
            payload = json.loads(process.stdout or "{}")
            image = payload["images"][0]
            path = Path(image["path"])
            data = path.read_bytes()
        except (ValueError, KeyError, IndexError, OSError, TypeError) as error:
            raise LlmError("openai-api-image 技能没有返回可读取的图片") from error
        if not data:
            raise LlmError("openai-api-image 技能返回了空图片")
        return data


def generate_pair(config: dict, credential_key: str | None, out_dir, episode: str, version: str,
                  prompt: str = COVER_PROMPT, *, digest_fn=None, stamp_fn=None,
                  name_prefix: str = "", avoid_overwrite: bool = False,
                  timeout: float | None = None, reference_image: bytes | None = None) -> dict:
    """Render portrait and landscape covers into ``out_dir`` and return path/sha records.

    Both orientations are requested concurrently. The caller owns the files; the
    manager/channel decides whether to register them in a workflow.
    """
    config = normalize(config)
    available, reason = availability(config, credential_key)
    if not available:
        raise LlmError(reason or "封面生图不可用")
    out_dir = out_dir if hasattr(out_dir, "mkdir") else Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    wait = float(timeout or (SKILL_TIMEOUT if config["provider"] == PROVIDER_SKILL else GENERATION_TIMEOUT))

    def render(kind: str) -> tuple[str, bytes]:
        size, ratio = _RATIOS[kind]
        renderer = _render_skill if config["provider"] == PROVIDER_SKILL else _render_direct
        data = renderer(config, credential_key, _orientation_prompt(prompt, kind), size, wait, reference_image)
        return kind, _crop_to_ratio(data, ratio)

    with ThreadPoolExecutor(max_workers=2) as pool:
        rendered = dict(pool.map(render, _RATIOS))

    prefix = name_prefix or f"{episode}_管理器回退封面"
    covers: dict[str, dict] = {}
    for kind in ("portrait", "landscape"):
        data = rendered[kind]
        base = f"{prefix}_{_LABELS[kind]}_{version}"
        path = _write_image(out_dir, base, data, avoid_overwrite)
        covers[kind] = {"path": str(path), "sha256": digest_fn(path) if digest_fn else "",
                        "ratio": _RATIO_TEXT[kind],
                        "provider": config["provider"], "model": config["model"],
                        "observedAt": stamp_fn() if stamp_fn else ""}
    return covers


def generate_project_cover(config: dict, credential_key: str | None, out_dir, name: str,
                            prompt: str, *, digest_fn=None, stamp_fn=None,
                            avoid_overwrite: bool = False, timeout: float | None = None) -> dict:
    """Render one 1080-square project collection cover for the project library card."""
    config = normalize(config)
    available, reason = availability(config, credential_key)
    if not available:
        raise LlmError(reason or "项目封面生图不可用")
    out_dir = out_dir if hasattr(out_dir, "mkdir") else Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    wait = float(timeout or (SKILL_TIMEOUT if config["provider"] == PROVIDER_SKILL else GENERATION_TIMEOUT))
    if config["provider"] == PROVIDER_SKILL:
        data = _render_skill(config, credential_key, prompt, PROJECT_SIZE, wait)
    else:
        data = _render_direct(config, credential_key, prompt, PROJECT_SIZE, wait)
    data = _crop_to_ratio(data, PROJECT_RATIO)
    data = _resize_to(data, PROJECT_OUTPUT_SIZE)
    path = _write_image(out_dir, name, data, avoid_overwrite)
    with Image.open(io.BytesIO(data)) as image:
        width, height = image.size
    return {"path": str(path), "sha256": digest_fn(path) if digest_fn else "",
            "ratio": PROJECT_RATIO_TEXT, "width": width, "height": height,
            "outputSize": PROJECT_OUTPUT_TEXT,
            "provider": config["provider"], "model": config["model"],
            "observedAt": stamp_fn() if stamp_fn else ""}


def _write_image(out_dir: Path, base: str, data: bytes, avoid_overwrite: bool) -> Path:
    path = out_dir / f"{base}.png"
    if path.exists() and avoid_overwrite:
        suffix = time.strftime("%Y%m%d%H%M%S")
        path = out_dir / f"{base}_{suffix}.png"
        index = 2
        while path.exists():
            path = out_dir / f"{base}_{suffix}_{index}.png"
            index += 1
    temporary = path.with_name(f".{path.name}.{os.getpid()}.{time.time_ns()}.tmp")
    try:
        temporary.write_bytes(data)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    return path


def _strip_frontmatter(text: str) -> str:
    text = text.lstrip("\ufeff")
    if text.startswith("---"):
        lines = text.splitlines()
        if lines and lines[0].strip() == "---":
            for index in range(1, min(len(lines), 80)):
                if lines[index].strip() in {"---", "..."}:
                    return "\n".join(lines[index + 1:])
    return text


def _clean_title(value: str) -> str:
    value = re.sub(r"^S\d{2,}E\d{2,}\s*[·_\-—:：]?\s*", "", value.strip(), flags=re.I)
    value = re.sub(r"[*_`#>]+", "", value).strip()
    return value[:80]


def script_title(text: str, fallback: str = "") -> str:
    for line in _strip_frontmatter(text).splitlines():
        match = re.match(r"^\s{0,3}#{1,3}\s+(.+?)\s*$", line)
        if match:
            title = _clean_title(match.group(1))
            if title and not re.fullmatch(r"(剧本|分集剧本|script)", title, re.I):
                return title
    cleaned = re.sub(r"[_\-]+", " ", Path(fallback).stem).strip()
    cleaned = re.sub(r"\s*v\d{3,}\s*$", "", cleaned, flags=re.I).strip()
    return _clean_title(cleaned)[:80]


def _script_excerpt(text: str, limit: int = 1600) -> str:
    text = re.sub(r"<!--.*?-->", "", _strip_frontmatter(text), flags=re.S)
    text = re.sub(r"```.*?```", "", text, flags=re.S)
    skip = re.compile(
        r"^\s*(?:角色|人物|服装|道具|BGM|配乐|音乐|时长|片长|版本|集数|文件|路径|"
        r"模型|提示词|生成参数|seed|model|prompt)\s*[:：]", re.I)
    lines: list[str] = []
    for line in text.splitlines():
        line = re.sub(r"^\s{0,3}#{1,6}\s*", "", line)
        line = re.sub(r"^\s*[-*+]\s+", "", line)
        line = re.sub(r"[*_`>]+", "", line).strip()
        if not line or skip.match(line):
            continue
        if line not in lines:
            lines.append(line)
    excerpt = " ".join(lines)
    excerpt = re.sub(r"\s+", " ", excerpt).strip()
    if len(excerpt) > limit:
        cut = max(excerpt.rfind(mark, 0, limit) for mark in "。！？!?")
        excerpt = excerpt[:cut + 1] if cut > limit // 2 else excerpt[:limit].rstrip() + "…"
    return excerpt


def build_script_prompt(text: str, title: str = "", extra: str = "") -> str:
    """Build a deterministic Chinese cover prompt from an episode script."""
    excerpt = _script_excerpt(text)
    if not excerpt:
        raise ValueError("剧本没有可用于封面的正文内容")
    safe_title = _clean_title(title) or "本集"
    prompt = (
        "生成一张抖音漫剧封面，电影级写实摄影与高质量漫剧质感，人物、关系和环境必须来自下列剧本，"
        "不要凭空增加无关角色或改变人物设定。\n"
        f"剧名：{safe_title}\n"
        f"剧情依据：{excerpt}\n"
        "画面：选取本集最有冲突感、悬念感或情绪张力的一刻，突出主要人物的表情、动作、关系与关键道具；"
        "主体明确、光影有层次、背景不过度杂乱，避免廉价拼贴、畸形手指、重复人物、乱码文字和水印。\n"
        f"标题文字：画面只保留“{safe_title}”这一处中文标题，字迹准确清晰；"
        "如模型无法稳定写出中文，则改为无文字纯画面，不要生成乱码。\n"
        "同一画面分别适配 4:3 横版和 3:4 竖版，两个方向都要保留人物脸部与关键道具。"
    )
    extra = str(extra or "").strip()
    if extra:
        prompt += f"\n额外要求：{extra[:1000]}"
    return prompt[:8000]


def build_project_prompt(text: str, title: str = "", extra: str = "") -> str:
    """Build the one-image project collection cover prompt for the library card."""
    excerpt = _script_excerpt(text)
    if not excerpt:
        raise ValueError("剧本没有可用于项目封面的正文内容")
    safe_title = _clean_title(title) or "本剧"
    prompt = (
        "生成一张抖音漫剧项目合集封面，电影级写实摄影与高质量漫剧质感，人物、关系和环境必须来自下列剧本，"
        "不要凭空增加无关角色或改变人物设定。\n"
        f"剧名：{safe_title}\n"
        f"剧情依据：{excerpt}\n"
        "画面：选取最能代表本剧人物关系、核心冲突和情绪气质的一刻，突出主要人物的表情、动作与关键道具；"
        "主体明确、光影有层次、背景不过度杂乱，避免廉价拼贴、畸形手指、重复人物、乱码文字和水印。\n"
        f"标题文字：画面只保留“{safe_title}”这一处中文标题，字迹准确清晰；"
        "如模型无法稳定写出中文，则改为无文字纯画面，不要生成乱码。\n"
        "构图：1080×1080 的 1:1 方形抖音合集封面，主体居中，人物脸部和标题保持在画面中央约 60% 的安全区域，"
        "四周留白，避免项目卡按 16:10 预览时裁掉关键信息；缩到卡片尺寸仍能看清剧名与主角。"
    )
    extra = str(extra or "").strip()
    if extra:
        prompt += f"\n额外要求：{extra[:1000]}"
    return prompt[:8000]
