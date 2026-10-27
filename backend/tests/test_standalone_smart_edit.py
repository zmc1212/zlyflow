from __future__ import annotations

import json
import math
import shutil
import struct
import subprocess
import tempfile
import time
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.app.standalone.api import create_app
from backend.app.standalone.engine import StandaloneEngine


def make_video(path: Path, seconds: float = 2.0) -> None:
    subprocess.run(
        [
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", f"testsrc=size=320x180:rate=24:duration={seconds}",
            "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}",
            "-shortest", "-pix_fmt", "yuv420p", str(path),
        ],
        check=True, capture_output=True, timeout=60,
    )


def make_wav(path: Path, seconds: float = 1.0) -> None:
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(16000)
        frames = (int(6000 * math.sin(2 * math.pi * 440 * index / 16000)) for index in range(int(16000 * seconds)))
        handle.writeframes(b"".join(struct.pack("<h", value) for value in frames))


class StandaloneApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory(prefix="zly-standalone-")
        self.root = Path(self.directory.name)
        self.app = create_app(data_dir=self.root / "data", run_transcription_async=False)
        self.engine = self.app.state.engine
        self.client = TestClient(self.app)

    def tearDown(self) -> None:
        self.engine.close()
        self.directory.cleanup()

    def project(self, name: str = "测试工程") -> str:
        response = self.client.post("/api/standalone/projects", json={"name": name})
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()["id"]

    def imported_video(self, project_id: str) -> dict:
        if not shutil.which("ffmpeg"):
            self.skipTest("ffmpeg 不可用")
        path = self.root / "clip.mp4"
        make_video(path)
        response = self.client.post(
            f"/api/projects/{project_id}/smart-edit/main/import-local",
            json={"path": str(path)},
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(len(response.json()["assets"]), 1)
        return response.json()["assets"][0]

    @staticmethod
    def video_document(asset: dict) -> dict:
        return {
            "version": 1,
            "name": "测试剪辑",
            "settings": {"ratio": "16:9", "fps": 24, "background": "#000000"},
            "assets": [asset],
            "clips": [{"id": "clip-1", "asset_id": asset["id"], "track": "video", "start": 0,
                       "duration": 2, "in_point": 0, "speed": 1}],
        }

    def test_text_layout_api_reports_simultaneous_title_and_wrapped_caption(self):
        document = {"version": 1, "name": "排版", "settings": {"ratio": "9:16", "fps": 24, "background": "#000000"}, "assets": [],
                    "clips": [{"id": "title", "track": "title", "start": 0, "duration": 2, "text": "键名换了，前端全空了", "y": -40},
                              {"id": "caption", "track": "text", "start": 0, "duration": 2, "text": "哦，那个啊。改了，顺手统一了一下。", "font_size": 56 * 1920 / 1080, "y": 29}]}
        response = self.client.post("/api/standalone/text-layout", json={"document": document})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(all(c["inside_frame"] and not c["bad_line_break"] for c in response.json()["clips"]))
        self.assertEqual(response.json()["clips"][1]["lines"], ["哦，那个啊。改了，", "顺手统一了一下。"])
        document["clips"].append({**document["clips"][0], "id": "overlap"})
        self.assertEqual(self.client.post("/api/standalone/text-layout", json={"document": document}).status_code, 400)

    def test_health_and_project_lifecycle(self):
        health = self.client.get("/api/health")
        self.assertEqual(health.status_code, 200)
        self.assertEqual(health.json()["status"], "ok")
        self.assertEqual(health.json()["data_dir"], str(self.engine.data_dir))
        self.assertIn("title_track", health.json()["editing_features"])

        project_id = self.project("第一版")
        listed = self.client.get("/api/standalone/projects").json()
        self.assertEqual([item["id"] for item in listed], [project_id])
        self.assertEqual(listed[0]["document_name"], "第一版 · 剪辑")
        detail = self.client.get(f"/api/standalone/projects/{project_id}")
        self.assertEqual(detail.status_code, 200, detail.text)
        self.assertEqual(detail.json()["name"], "第一版")
        self.assertEqual(detail.json()["asset_count"], 0)
        self.assertEqual(self.client.get("/api/standalone/projects/unknown").status_code, 400)

        document = self.client.get(f"/api/projects/{project_id}/smart-edit/main").json()
        saved = self.client.put(
            f"/api/projects/{project_id}/smart-edit/main",
            json={"revision": 0, "document": document["document"]},
        )
        self.assertEqual(saved.status_code, 200, saved.text)
        renamed = self.client.patch(f"/api/standalone/projects/{project_id}", json={"name": "第二版"})
        self.assertEqual(renamed.status_code, 200, renamed.text)
        self.assertEqual(renamed.json()["document_name"], "第二版 · 剪辑")

        copied = self.client.post(f"/api/standalone/projects/{project_id}/copy")
        self.assertEqual(copied.status_code, 201, copied.text)
        self.assertNotEqual(copied.json()["id"], project_id)
        self.assertEqual(copied.json()["document_name"], "第二版 · 剪辑 副本")
        self.assertEqual(len(self.client.get("/api/standalone/projects").json()), 2)

        copied_document = self.client.get(f"/api/projects/{copied.json()['id']}/smart-edit/main").json()
        self.assertEqual(copied_document["revision"], 1)

        deleted = self.client.delete(f"/api/standalone/projects/{project_id}")
        self.assertEqual(deleted.status_code, 200)
        self.assertEqual([item["id"] for item in self.client.get("/api/standalone/projects").json()], [copied.json()["id"]])
        self.assertEqual(self.client.get(f"/api/projects/{project_id}/smart-edit/main").status_code, 400)

    def test_document_revision_cas_and_validation(self):
        project_id = self.project()
        asset = self.imported_video(project_id)
        document = self.video_document(asset)
        first = self.client.put(
            f"/api/projects/{project_id}/smart-edit/main",
            json={"revision": 0, "document": document},
        )
        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(first.json()["revision"], 1)

        conflict = self.client.put(
            f"/api/projects/{project_id}/smart-edit/main",
            json={"revision": 0, "document": document},
        )
        self.assertEqual(conflict.status_code, 409)

        invalid = json.loads(json.dumps(document))
        invalid["clips"][0]["duration"] = 9
        rejected = self.client.put(
            f"/api/projects/{project_id}/smart-edit/main",
            json={"revision": 1, "document": invalid},
        )
        self.assertEqual(rejected.status_code, 400)

        current = self.client.get(f"/api/projects/{project_id}/smart-edit/main").json()
        self.assertEqual(current["revision"], 1)

    def test_batch_import_preserves_order_and_merges_duplicates(self):
        if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
            self.skipTest("ffmpeg 不可用")
        project_id = self.project()
        first = self.root / "b-roll.mp4"
        second = self.root / "a-roll.mp4"
        make_video(first)
        make_video(second)
        response = self.client.post(
            f"/api/standalone/projects/{project_id}/media",
            json={"paths": [str(first), str(second), str(first)]},
        )
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertEqual(
            [Path(asset["local_path"]).name for asset in payload["assets"]],
            ["b-roll.mp4", "a-roll.mp4"],
        )
        self.assertEqual(len(payload["skipped"]), 1)
        self.assertIn("重复", payload["skipped"][0]["error"])
        rejected = self.client.post(
            "/api/standalone/projects/unknown/media",
            json={"paths": [str(first)]},
        )
        self.assertEqual(rejected.status_code, 400)

    def test_add_text_uses_independent_title_and_caption_lanes(self):
        project_id = self.project()
        title = self.client.post(
            f"/api/standalone/projects/{project_id}/text",
            json={"text": "第一幕", "preset": "title", "start": 0, "duration": 3},
        )
        self.assertEqual(title.status_code, 201, title.text)
        self.assertEqual(title.json()["revision"], 1)
        clip = title.json()["clip"]
        self.assertEqual(clip["track"], "title")
        self.assertEqual((clip["color"], clip["font_size"], clip["y"]), ("#f5c451", 110, -40))
        self.assertEqual((clip["start"], clip["duration"]), (0, 3))

        caption = self.client.post(
            f"/api/standalone/projects/{project_id}/text",
            json={"text": "这一幕的对白", "preset": "subtitle", "start": 0, "duration": 2},
        )
        self.assertEqual(caption.status_code, 201, caption.text)
        self.assertEqual(caption.json()["revision"], 2)
        self.assertEqual(caption.json()["clip"]["track"], "text")
        self.assertEqual(caption.json()["clip"]["color"], "#ffffff")

        overlap = self.client.post(
            f"/api/standalone/projects/{project_id}/text",
            json={"text": "冲突标题", "preset": "title", "start": 2, "duration": 2},
        )
        self.assertEqual(overlap.status_code, 400, overlap.text)
        self.assertIn("标题轨", overlap.json()["detail"])

        custom = self.client.post(
            f"/api/standalone/projects/{project_id}/text",
            json={"text": "片尾", "preset": "subtitle", "start": 3, "duration": 2,
                  "font_size": 60, "color": "#00ff00", "x": 5, "y": 20},
        )
        self.assertEqual(custom.status_code, 201, custom.text)
        self.assertEqual(
            {key: custom.json()["clip"][key] for key in ("font_size", "color", "x", "y")},
            {"font_size": 60, "color": "#00ff00", "x": 5, "y": 20},
        )
        invalid = self.client.post(
            f"/api/standalone/projects/{project_id}/text",
            json={"text": "坏颜色", "preset": "subtitle", "start": 6, "color": "red"},
        )
        self.assertEqual(invalid.status_code, 400, invalid.text)

        timeline = self.client.get(f"/api/projects/{project_id}/smart-edit/main").json()
        self.assertEqual(timeline["revision"], 3)
        self.assertEqual(
            [(item["track"], item["text"]) for item in timeline["document"]["clips"]],
            [("title", "第一幕"), ("text", "这一幕的对白"), ("text", "片尾")],
        )

    def test_action_preview_get_reorder_and_confirm(self):
        if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
            self.skipTest("ffmpeg 不可用")
        project_id = self.project()
        first = self.imported_video(project_id)
        second_path = self.root / "clip-2.mp4"
        shutil.copy(self.root / "clip.mp4", second_path)
        imported = self.client.post(
            f"/api/projects/{project_id}/smart-edit/main/import-local",
            json={"path": str(second_path)},
        )
        self.assertEqual(imported.status_code, 200, imported.text)
        second = imported.json()["assets"][0]
        document = {
            "version": 1,
            "name": "铺轨测试",
            "settings": {"ratio": "16:9", "fps": 24, "background": "#000000"},
            "assets": [first, second],
            "clips": [],
        }
        saved = self.client.put(
            f"/api/projects/{project_id}/smart-edit/main",
            json={"revision": 0, "document": document},
        )
        self.assertEqual(saved.status_code, 200, saved.text)

        preview = self.client.post(
            f"/api/projects/{project_id}/smart-edit/main/actions/preview",
            json={"operation": "video_arrange", "revision": 1,
                  "asset_ids": [second["id"], first["id"]]},
        )
        self.assertEqual(preview.status_code, 200, preview.text)
        proposal = preview.json()
        self.assertEqual(proposal["count"], 2)
        self.assertEqual([item["asset_id"] for item in proposal["items"]], [second["id"], first["id"]])
        action_id = proposal["id"]

        fetched = self.client.get(
            f"/api/projects/{project_id}/smart-edit/main/actions/{action_id}"
        )
        self.assertEqual(fetched.status_code, 200, fetched.text)
        self.assertEqual(fetched.json()["status"], "pending")

        reordered = self.client.post(
            f"/api/projects/{project_id}/smart-edit/main/actions/{action_id}/reorder",
            json={"asset_ids": [first["id"], second["id"]]},
        )
        self.assertEqual(reordered.status_code, 200, reordered.text)
        self.assertEqual(
            [item["asset_id"] for item in reordered.json()["items"]],
            [first["id"], second["id"]],
        )

        conflict = self.client.post(
            f"/api/projects/{project_id}/smart-edit/main/actions/preview",
            json={"operation": "video_arrange", "revision": 99},
        )
        self.assertEqual(conflict.status_code, 409)

        confirmed = self.client.post(
            f"/api/projects/{project_id}/smart-edit/main/actions/{action_id}/confirm"
        )
        self.assertEqual(confirmed.status_code, 200, confirmed.text)
        self.assertEqual(confirmed.json()["status"], "succeeded")
        clips = confirmed.json()["snapshot"]["document"]["clips"]
        self.assertEqual([clip["asset_id"] for clip in clips], [first["id"], second["id"]])
        self.assertEqual(confirmed.json()["snapshot"]["revision"], 2)

        again = self.client.post(
            f"/api/projects/{project_id}/smart-edit/main/actions/{action_id}/confirm"
        )
        self.assertEqual(again.status_code, 200, again.text)
        self.assertEqual(again.json()["snapshot"]["revision"], 2)

    def test_export_writes_mp4_into_preferred_directory(self):
        if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
            self.skipTest("ffmpeg 不可用")
        project_id = self.project()
        asset = self.imported_video(project_id)
        document = self.video_document(asset)
        export_dir = self.root / "exports"
        settings = self.client.put("/api/standalone/settings", json={"export_dir": str(export_dir)})
        self.assertEqual(settings.status_code, 200, settings.text)
        self.assertEqual(Path(settings.json()["export_dir"]), export_dir.resolve())

        started = self.client.post(
            f"/api/projects/{project_id}/smart-edit/exports/mp4",
            json={"document": document, "quality": 720},
        )
        self.assertEqual(started.status_code, 202, started.text)
        job_id = started.json()["id"]
        status = None
        for _ in range(180):
            status = self.client.get(f"/api/projects/{project_id}/smart-edit/exports/{job_id}").json()
            if status["status"] in {"completed", "failed"}:
                break
            time.sleep(.25)
        self.assertEqual(status["status"], "completed", status)
        output = Path(status["output_path"])
        self.assertTrue(output.is_file(), output)
        self.assertEqual(output.parent, export_dir.resolve())
        download = self.client.get(f"/api/projects/{project_id}/smart-edit/exports/{job_id}/file")
        self.assertEqual(download.status_code, 200)
        self.assertGreater(len(download.content), 1000)

    def test_audio_transcription_feeds_subtitle_action(self):
        if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
            self.skipTest("ffmpeg 不可用")
        project_id = self.project()
        wav_path = self.root / "voice.wav"
        make_wav(wav_path)
        imported = self.client.post(
            f"/api/projects/{project_id}/smart-edit/main/import-local",
            json={"path": str(wav_path)},
        )
        self.assertEqual(imported.status_code, 200, imported.text)
        asset = imported.json()["assets"][0]
        self.assertEqual(asset["kind"], "audio")
        document = {
            "version": 1,
            "name": "字幕测试",
            "settings": {"ratio": "16:9", "fps": 24, "background": "#000000"},
            "assets": [asset],
            "clips": [{"id": "audio-1", "asset_id": asset["id"], "track": "audio", "start": 0,
                       "duration": 1, "in_point": 0, "speed": 1}],
        }
        saved = self.client.put(
            f"/api/projects/{project_id}/smart-edit/main",
            json={"revision": 0, "document": document},
        )
        self.assertEqual(saved.status_code, 200, saved.text)

        engine = self.engine
        engine.llm.transcription_availability = lambda: (True, None)
        engine.transcription.transcriber = lambda path: {
            "language": "zh",
            "segments": [{"start": 0.1, "end": 0.9, "text": "你好世界"}],
            "usage_seconds": 1.0,
        }
        started = self.client.post(f"/api/projects/{project_id}/smart-edit/main/transcript", json={"force": True})
        self.assertEqual(started.status_code, 200, started.text)
        self.assertEqual(started.json()["status"], "succeeded", started.json())
        transcript = self.client.get(f"/api/projects/{project_id}/smart-edit/main/transcript").json()
        self.assertEqual(transcript["items"][0]["segments"][0]["text"], "你好世界")

        preview = self.client.post(
            f"/api/projects/{project_id}/smart-edit/main/actions/preview",
            json={"operation": "audio_subtitle", "revision": 1},
        )
        self.assertEqual(preview.status_code, 200, preview.text)
        self.assertEqual(preview.json()["count"], 1)
        confirmed = self.client.post(
            f"/api/projects/{project_id}/smart-edit/main/actions/{preview.json()['id']}/confirm",
        )
        self.assertEqual(confirmed.status_code, 200, confirmed.text)
        captions = [clip for clip in confirmed.json()["snapshot"]["document"]["clips"] if clip["track"] == "text"]
        self.assertEqual([clip["text"] for clip in captions], ["你好世界"])

    def test_llm_settings_encrypt_key_and_probe_connection(self):
        settings = self.client.get("/api/standalone/settings/llm")
        self.assertEqual(settings.status_code, 200)
        self.assertEqual(settings.json()["asr_model"], "XingChenAGI/XingChenASR-V3.2-Ultra")
        self.assertFalse(settings.json()["asr_available"])

        updated = self.client.put(
            "/api/standalone/settings/llm",
            json={
                "enabled": True,
                "base_url": "https://asr.example.com/v1",
                "model": "chat-model",
                "api_key": "sk-secret-123456",
                "asr_model": "vendor/asr-custom",
            },
        )
        self.assertEqual(updated.status_code, 200, updated.text)
        payload = updated.json()
        self.assertTrue(payload["has_api_key"])
        self.assertNotIn("sk-secret-123456", json.dumps(payload))
        self.assertEqual(payload["asr_model"], "vendor/asr-custom")
        self.assertTrue(payload["asr_available"])

        with patch(
            "backend.app.standalone.engine.OpenAICompatibleClient.list_model_catalog",
            return_value={"models": [{"id": "vendor/asr-custom"}], "message": None},
        ) as probe:
            tested = self.client.post(
                "/api/standalone/settings/llm/test",
                json={"base_url": "https://asr.example.com/v1", "api_key": "sk-secret-123456"},
            )
        self.assertEqual(tested.status_code, 200, tested.text)
        self.assertEqual(tested.json()["models"], ["vendor/asr-custom"])
        self.assertTrue(probe.called)

        reset = self.client.put("/api/standalone/settings/llm", json={"asr_model": ""})
        self.assertEqual(reset.status_code, 200)
        self.assertEqual(reset.json()["asr_model"], "XingChenAGI/XingChenASR-V3.2-Ultra")

    def test_active_work_guard_blocks_daemon_shutdown(self):
        from backend.app.media_studio.db import now_str
        self.assertFalse(self.engine.has_active_work())
        stamp = now_str()
        self.engine.execute_sql(
            "INSERT INTO ai_project_jobs (id,project_id,job_type,title,status,created_at,updated_at) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s)",
            ("job-busy", "prj-test", "smart_edit_export", "导出", "running", stamp, stamp),
        )
        self.assertTrue(self.engine.has_active_work())
        refused = self.client.post("/api/daemon/shutdown")
        self.assertEqual(refused.status_code, 409)
        self.engine.execute_sql("DELETE FROM ai_project_jobs WHERE id = %s", ("job-busy",))
        self.assertFalse(self.engine.has_active_work())

    def test_bundle_rejects_remote_assets_and_understanding_is_disabled(self):
        project_id = self.project()
        asset = {"id": "remote", "kind": "video", "name": "远程", "url": "https://cdn.example.com/a.mp4",
                 "duration": 2}
        document = self.video_document(asset)
        bundle = self.client.post(
            f"/api/projects/{project_id}/smart-edit/exports/bundle",
            json={"document": document, "format": "json", "include_media": True},
        )
        self.assertEqual(bundle.status_code, 400)
        self.assertIn("本机素材", bundle.json()["detail"])

        understanding = self.client.post(
            f"/api/projects/{project_id}/smart-edit/main/understanding", json={"force": True},
        )
        self.assertEqual(understanding.status_code, 400)
        self.assertIn("画面理解", understanding.json()["detail"])


class StandaloneStaticTests(unittest.TestCase):
    def test_web_bundle_serves_spa_and_keeps_api_json(self):
        with tempfile.TemporaryDirectory(prefix="zly-standalone-web-") as directory:
            root = Path(directory)
            web = root / "web"
            (web / "assets").mkdir(parents=True)
            (web / "index.html").write_text("<!doctype html><title>standalone</title>", encoding="utf-8")
            (web / "assets" / "app.js").write_text("console.log('standalone')", encoding="utf-8")
            (web / "robots.txt").write_text("User-agent: *", encoding="utf-8")
            app = create_app(data_dir=root / "data", web_dir=web, run_transcription_async=False)
            client = TestClient(app)
            try:
                root_page = client.get("/")
                self.assertEqual(root_page.status_code, 200)
                self.assertIn("standalone", root_page.text)
                self.assertEqual(client.get("/assets/app.js").text, "console.log('standalone')")
                self.assertEqual(client.get("/robots.txt").text, "User-agent: *")
                nested = client.get("/projects/abc/editor")
                self.assertEqual(nested.status_code, 200)
                self.assertIn("standalone", nested.text)
                self.assertEqual(client.get("/api/unknown").status_code, 404)
            finally:
                app.state.engine.close()


if __name__ == "__main__":
    unittest.main()
