from __future__ import annotations

import dataclasses
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from backend.app.cloud_video.base import CloudVideoError, CloudVideoSubmitRequest
from backend.app.cloud_video.dashscope import DashScopeVideoClient
from backend.app.cloud_video.dashscope_pixverse import PIXVERSE_C1_I2V, build_pixverse_request
from backend.app.cloud_video.dashscope_profiles import (
    DASHSCOPE_AUDIO_URL_OPTION,
    DASHSCOPE_MEDIA_URLS_OPTION,
    DASHSCOPE_VIDEO_PROFILES,
    HAPPYHORSE_11_I2V,
    HAPPYHORSE_11_R2V,
    WAN27_I2V,
    WAN27_R2V_2026_06_12,
    WAN27_T2V_2026_06_12,
    get_dashscope_profile,
)


class DashScopeProfileTests(unittest.TestCase):
    def test_profiles_are_exact_and_immutable(self) -> None:
        self.assertEqual(HAPPYHORSE_11_I2V.duration_range, (3, 15))
        self.assertEqual(HAPPYHORSE_11_I2V.resolutions, ("480P", "720P", "1080P"))
        self.assertIsNone(HAPPYHORSE_11_I2V.ratios)
        self.assertEqual(HAPPYHORSE_11_R2V.max_reference_images, 9)
        self.assertEqual(WAN27_T2V_2026_06_12.duration_range, (2, 15))
        self.assertEqual(WAN27_R2V_2026_06_12.max_duration_with_video, 10)
        self.assertEqual(WAN27_R2V_2026_06_12.max_duration_without_video, 15)
        self.assertEqual(WAN27_R2V_2026_06_12.prices_cny_per_second["1080P"], 1.0)
        with self.assertRaises(dataclasses.FrozenInstanceError):
            HAPPYHORSE_11_I2V.duration_min = 1  # type: ignore[misc]
        with self.assertRaises(TypeError):
            HAPPYHORSE_11_I2V.prices_cny_per_second["720P"] = 99  # type: ignore[index]

    def test_lookup_is_exact_and_rejects_unknown_model(self) -> None:
        self.assertIs(get_dashscope_profile("wan2.7-r2v-2026-06-12"), WAN27_R2V_2026_06_12)
        self.assertIn("happyhorse-1.1-t2v", DASHSCOPE_VIDEO_PROFILES)
        with self.assertRaisesRegex(KeyError, "未支持的百炼视频模型"):
            get_dashscope_profile("wan2.7-r2v-unknown")


class DashScopeProfileRequestTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def image(self, name: str) -> Path:
        path = Path(self.temp_dir.name) / name
        Image.new("RGB", (512, 512), "red").save(path)
        return path

    def test_happyhorse_i2v_uses_first_frame_and_its_exact_parameters(self) -> None:
        client = DashScopeVideoClient("https://dashscope.aliyuncs.com/api/v1", "key", session=_Session())
        request = CloudVideoSubmitRequest(
            model="happyhorse-1.1-i2v", prompt="猫跑过草地", first_frame=self.image("first.png"),
            options={"resolution": "720p", "duration": 7, "seed": 12},
        )
        client.submit(request)
        body = client.http.session.calls[0][2]["json"]
        self.assertEqual(body["parameters"], {"resolution": "720P", "duration": 7, "seed": 12})
        self.assertEqual(body["input"]["media"][0]["type"], "first_frame")

    def test_happyhorse_image_constraints_match_the_official_protocol(self) -> None:
        small = self.image("hh-small.png")
        Image.new("RGB", (299, 300), "red").save(small)
        client = DashScopeVideoClient("https://dashscope.aliyuncs.com/api/v1", "key", session=_Session())
        with self.assertRaisesRegex(CloudVideoError, "短边至少为 300"):
            client.submit(CloudVideoSubmitRequest(
                model="happyhorse-1.1-i2v", prompt="猫", first_frame=small,
                options={"resolution": "720p", "duration": 5},
            ))

        narrow = self.image("hh-narrow.png")
        Image.new("RGB", (300, 800), "red").save(narrow)
        with self.assertRaisesRegex(CloudVideoError, "长短边之比最多 2.5:1"):
            client.submit(CloudVideoSubmitRequest(
                model="happyhorse-1.1-i2v", prompt="猫", first_frame=narrow,
                options={"resolution": "720p", "duration": 5},
            ))

        reference = self.image("hh-reference.png")
        Image.new("RGB", (399, 399), "red").save(reference)
        with self.assertRaisesRegex(CloudVideoError, "短边至少为 400"):
            client.submit(CloudVideoSubmitRequest(
                model="happyhorse-1.1-r2v", prompt="[Image 1] 猫", references=[reference],
                options={"resolution": "720p", "duration": 5},
            ))

    def test_wan27_r2v_accepts_signed_media_and_normalizes_reference_tokens(self) -> None:
        client = DashScopeVideoClient("https://dashscope.aliyuncs.com/api/v1", "key", session=_Session())
        media = [
            {"type": "reference_image", "url": "https://cdn.test/image.jpg"},
            {"type": "reference_video", "url": "https://cdn.test/clip.mp4", "reference_voice": "https://cdn.test/v.mp3"},
        ]
        request = CloudVideoSubmitRequest(
            model="wan2.7-r2v-2026-06-12", prompt="<Picture 1> 牵着图2", options={
                DASHSCOPE_MEDIA_URLS_OPTION: media, "resolution": "720p", "duration": 10,
            },
        )
        client.submit(request)
        body = client.http.session.calls[0][2]["json"]
        self.assertEqual(body["input"]["prompt"], "Image 1 牵着Image 2")
        self.assertEqual(body["input"]["media"], media)
        self.assertEqual(body["parameters"]["duration"], 10)

    def test_wan27_r2v_rejects_long_duration_when_video_reference_exists(self) -> None:
        client = DashScopeVideoClient("https://dashscope.aliyuncs.com/api/v1", "key", session=_Session())
        request = CloudVideoSubmitRequest(
            model="wan2.7-r2v", prompt="Image 1 走过来", options={
                DASHSCOPE_MEDIA_URLS_OPTION: [{"type": "reference_video", "url": "https://cdn.test/clip.mp4"}],
                "resolution": "720p", "duration": 11,
            },
        )
        with self.assertRaisesRegex(CloudVideoError, "带参考视频时最长 10 秒"):
            client.submit(request)

    def test_wan27_i2v_accepts_first_last_and_driving_audio_together(self) -> None:
        client = DashScopeVideoClient("https://dashscope.aliyuncs.com/api/v1", "key", session=_Session())
        request = CloudVideoSubmitRequest(
            model="wan2.7-i2v", prompt="首尾帧之间平滑运动", options={
                DASHSCOPE_MEDIA_URLS_OPTION: [
                    {"type": "first_frame", "url": "https://cdn.test/first.jpg"},
                    {"type": "last_frame", "url": "https://cdn.test/last.jpg"},
                    {"type": "driving_audio", "url": "https://cdn.test/drive.mp3"},
                ],
                "resolution": "720p", "duration": 6,
            },
        )
        client.submit(request)
        body = client.http.session.calls[0][2]["json"]
        self.assertEqual([item["type"] for item in body["input"]["media"]], [
            "first_frame", "last_frame", "driving_audio",
        ])

    def test_wan27_t2v_puts_audio_in_input_audio_url(self) -> None:
        client = DashScopeVideoClient("https://dashscope.aliyuncs.com/api/v1", "key", session=_Session())
        request = CloudVideoSubmitRequest(
            model="wan2.7-t2v", prompt="一只猫在草地上奔跑", options={
                DASHSCOPE_AUDIO_URL_OPTION: "https://cdn.test/music.mp3",
                "resolution": "720p", "duration": 5,
            },
        )
        client.submit(request)
        body = client.http.session.calls[0][2]["json"]
        self.assertEqual(body["input"]["audio_url"], "https://cdn.test/music.mp3")
        self.assertNotIn("media", body["input"])

    def test_wan27_r2v_does_not_accept_first_frame_without_reference_subject(self) -> None:
        client = DashScopeVideoClient("https://dashscope.aliyuncs.com/api/v1", "key", session=_Session())
        request = CloudVideoSubmitRequest(
            model="wan2.7-r2v", prompt="从首帧继续动作", options={
                DASHSCOPE_MEDIA_URLS_OPTION: [
                    {"type": "first_frame", "url": "https://cdn.test/first.jpg"},
                ],
                "resolution": "720p", "duration": 5,
            },
        )
        with self.assertRaisesRegex(CloudVideoError, "至少需要一张参考图"):
            client.submit(request)

    def test_pixverse_rejects_images_exceeding_the_maximum_side(self) -> None:
        path = Path(self.temp_dir.name) / "too-wide.png"
        Image.new("RGB", (10001, 100), "red").save(path)
        request = CloudVideoSubmitRequest(
            model=PIXVERSE_C1_I2V, prompt="猫走过草地", first_frame=path,
            options={"resolution": "720p", "duration": 5, "generate_audio": False, "seed": None},
            media_url=lambda image: f"https://cdn.test/{image.name}",
        )
        with self.assertRaisesRegex(CloudVideoError, "单边最多为 10000 像素"):
            build_pixverse_request(request)


class _Response:
    status_code = 200

    def __init__(self, payload: dict):
        self.payload = payload

    def json(self) -> dict:
        return self.payload


class _Session:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict]] = []

    def request(self, method: str, url: str, **kwargs):
        self.calls.append((method, url, kwargs))
        return _Response({"output": {"task_id": "test-task"}})

    def post(self, url: str, **kwargs):
        return self.request("post", url, **kwargs)


if __name__ == "__main__":
    unittest.main()
