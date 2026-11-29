from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from .platform_paths import default_data_dir

WORKSPACE_DIR = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class Settings:
    workspace_dir: Path = WORKSPACE_DIR
    data_dir_override: str | None = os.getenv("ZLY_DRAMA_DATA_DIR") or os.getenv("ZLY_SMART_EDIT_DATA_DIR") or os.getenv("ZLY_AI_VIDEO_STUDIO_DATA_DIR")
    credential_key_override: str | None = os.getenv("ZLY_AI_VIDEO_STUDIO_CREDENTIAL_KEY")
    local_media_roots: tuple[str, ...] = tuple(
        part.strip() for part in os.getenv("ZLY_AI_VIDEO_STUDIO_LOCAL_MEDIA_ROOTS", "").split(os.pathsep) if part.strip()
    )

    @property
    def data_dir(self) -> Path:
        if self.data_dir_override:
            return Path(self.data_dir_override).expanduser().resolve()
        return default_data_dir()

    @property
    def credential_key(self) -> str | None:
        if self.credential_key_override:
            return self.credential_key_override
        from .local_credential_key import ensure_local_credential_key
        return ensure_local_credential_key(self.data_dir / "credential.key")

    @property
    def exports_dir(self) -> Path:
        return self.data_dir / "exports"


settings = Settings()
