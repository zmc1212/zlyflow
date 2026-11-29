from pathlib import Path
from unittest.mock import Mock

import pytest
from PIL import Image

from backend.app.cloud_video.base import CloudVideoError, CloudVideoSubmitRequest
from backend.app.cloud_video.dashscope_pixverse import (
    PIXVERSE_C1_I2V,
    PIXVERSE_V56_I2V,
    PIXVERSE_V6_MAX_I2V,
    build_pixverse_request,
)


@pytest.mark.parametrize("model", (PIXVERSE_C1_I2V, PIXVERSE_V6_MAX_I2V, PIXVERSE_V56_I2V))
def test_pixverse_first_frame_uses_signed_url_and_audio_option(tmp_path: Path, model: str) -> None:
    image = tmp_path / "frame.png"
    Image.new("RGB", (320, 320)).save(image)
    media_url = Mock(return_value="https://example.com/frame.png?token=signature")
    payload = build_pixverse_request(CloudVideoSubmitRequest(
        model=model, prompt="缓慢向前移动", first_frame=image, media_url=media_url,
        options={"resolution": "1080p", "duration": 8, "generate_audio": True, "seed": 123},
    ))
    assert payload["model"] == model
    assert payload["input"] == {
        "prompt": "缓慢向前移动",
        "media": [{"type": "image_url", "url": media_url.return_value}],
    }
    assert payload["parameters"] == {"resolution": "1080P", "duration": 8, "audio": True, "seed": 123}
    media_url.assert_called_once_with(image)


def test_pixverse_rejects_unsupported_duration_before_upload(tmp_path: Path) -> None:
    media_url = Mock()
    with pytest.raises(CloudVideoError, match="1080p 支持 5, 8 秒"):
        build_pixverse_request(CloudVideoSubmitRequest(
            model=PIXVERSE_V56_I2V, prompt="缓慢向前移动", first_frame=tmp_path / "frame.png", media_url=media_url,
            options={"resolution": "1080p", "duration": 10, "generate_audio": False, "seed": 123},
        ))
    media_url.assert_not_called()
