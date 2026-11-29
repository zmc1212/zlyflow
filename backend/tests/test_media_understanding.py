from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from backend.app.director_assistant.repository import AssistantConflict, dumps
from backend.app.llm_client import OpenAICompatibleClient
from backend.app.director_assistant.service import AssistantService
from backend.app.media_studio.routers.smart_edit_router import register_smart_edit_routes
from backend.app.media_studio.services.smart_edit_document import empty_document, validate_document
from backend.app.media_studio.services.smart_edit_service import document_id
from backend.app.storage import JobStore
from backend.app.video_analysis import Segment
from backend.tests.app_state_guard import isolated_lifespan_state


def video(key, beat, duration=10):
    return {"id": key, "kind": "video", "name": f"镜头 {key}", "url": f"https://media.example/{key}.mp4",
            "duration": duration, "beat_id": beat}


def beats():
    return [
        {"id": "b1", "sequence": 1, "heading": "开场", "duration_sec": 4,
         "dubbing_lines": [{"text": "你终于来了。", "duration_sec": 1.2}, {"text": "我等你很久了。", "duration_sec": 1.4}]},
        {"id": "b2", "sequence": 2, "heading": "过渡", "action": "他在走廊里缓慢地走过", "duration_sec": 6},
        {"id": "b3", "sequence": 3, "heading": "真相", "action": "冲突爆发，真相揭晓", "duration_sec": 5,
         "dubbing_lines": [{"text": "一切都结束了。", "duration_sec": 1.8}]},
    ]


class FakeVlm:
    def __init__(self, *, available=True, reason=None, fail=()):
        self.available, self.reason, self.fail = available, reason, set(fail)
        self.calls = []

    def availability(self):
        return self.available, self.reason

    def vision_model_name(self):
        return "glm-test"

    def analyze_video_shot(self, *, frames, shot_number, duration_sec, art_style=""):
        self.calls.append({"frames": frames, "shot": shot_number, "duration": duration_sec})
        if shot_number in self.fail:
            raise RuntimeError(f"镜头 {shot_number} 分析失败")
        return {"description": f"镜头 {shot_number} 出现追逐与冲突，人物神情紧张",
                "camera": "中景跟拍", "subjects": [{"name": f"角色{shot_number}", "type": "character"}],
                "promptText": "should not be used when description exists"}


class MediaUnderstandingTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(); self.addCleanup(temp.cleanup)
        self.store = JobStore(Path(temp.name) / "understanding.db")
        self.vlm = FakeVlm()
        self.service = AssistantService(self.store, Mock(), Path(temp.name) / "uploads", self.vlm)
        self.understanding = self.service.understanding
        self.understanding.run_async = False
        self.understanding.downloader = self.download
        self.understanding.probe_media = lambda path: {"duration": 10.0, "has_video": True, "has_audio": True}
        self.understanding.keyframes = self.keyframes
        self.understanding.detect_shots = lambda path, duration: [Segment(0.0, duration)]
        with self.store.connection() as conn:
            conn.execute("CREATE TABLE ai_projects (id TEXT PRIMARY KEY,name TEXT,settings_json TEXT)")
            conn.execute("INSERT INTO ai_projects VALUES ('p','测试工程','{}')")
            conn.execute("CREATE TABLE ai_project_episodes (id TEXT PRIMARY KEY,project_id TEXT)")
            conn.execute("INSERT INTO ai_project_episodes VALUES ('ep','p')")
            conn.execute("CREATE TABLE ai_smart_edit_documents (id TEXT PRIMARY KEY,project_id TEXT,owner_user_id TEXT,sequence_id TEXT,revision INTEGER,document_json TEXT,created_at TEXT,updated_at TEXT)")

    @staticmethod
    def download(asset, destination):
        path = Path(destination).with_suffix(".mp4")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"fake video")
        return path

    @staticmethod
    def keyframes(path, *, times, dest_dir, stem):
        dest_dir.mkdir(parents=True, exist_ok=True)
        files = []
        for index in range(2):
            item = dest_dir / f"{stem}_{index}.jpg"
            item.write_bytes(b"fake jpeg")
            files.append(item)
        return files

    def seed_document(self, owner="alice", sequence="main", assets=None, revision=1):
        doc = empty_document(); doc["assets"] = assets or []
        with self.store.connection() as conn:
            key = document_id("p", owner, sequence)
            conn.execute("DELETE FROM ai_smart_edit_documents WHERE id=?", (key,))
            conn.execute("INSERT INTO ai_smart_edit_documents VALUES (?,?,?,?,?,?,?,?)",
                         (key, "p", owner, sequence, revision, dumps(validate_document(doc)), "now", "now"))

    def episode_context(self, sources):
        return (patch("backend.app.director_assistant.editing.smart_edit_service.project_sources", return_value=sources),
                patch("backend.app.director_assistant.understanding.smart_edit_service.project_sources", return_value=sources),
                patch("backend.app.director_assistant.editing.ProjectDetailService.get_episode_detail", return_value={"beats": beats()}))

    def test_episode_understanding_feeds_editor_and_cut_evidence(self):
        sources = [video("v1", "b1"), video("v2", "b2"), video("v3", "b3")]
        source_patch, understanding_patch, detail_patch = self.episode_context(sources)
        with source_patch, understanding_patch, detail_patch:
            started = self.understanding.start("alice", "p", "ep")
            self.assertEqual(started["status"], "succeeded")
            self.assertEqual(started["summary"], {
                "video_count": 3, "analyzed_count": 3, "failed_count": 0,
                "detected_shot_count": 3, "shot_count": 3, "shot_analyzed_count": 3,
                "shot_failed_count": 0,
            })
            self.assertEqual([item["beat_id"] for item in started["items"]], ["b1", "b2", "b3"])
            self.assertEqual(started["items"][0]["description"], "镜头 1 出现追逐与冲突，人物神情紧张")
            self.assertEqual(started["items"][0]["frames"], 2)
            self.assertEqual(started["items"][0]["detected_count"], 1)
            self.assertEqual(started["items"][0]["sampled_count"], 1)
            self.assertEqual(self.understanding.read("alice", "p", "ep")["status"], "succeeded")
            context = self.service._tool("alice", {"id": "s"}, {"id": "r", "project_id": "p",
                                                                  "context": {"kind": "smart_edit", "sequence_id": "ep"}},
                                         "editor_read", {}, {})
            self.assertEqual(context["analysis"]["understanding"]["status"], "succeeded")
            self.assertEqual(context["analysis"]["understanding"]["visual_analyzed_count"], 3)
            self.assertEqual(context["analysis"]["understanding"]["items"][1]["beat_id"], "b2")
            plan = self.service.editing.preview("alice", "p", "ep", revision=0, operation="hook_cut", strategy="conflict_3s")
        self.assertEqual(plan["understanding"]["used_count"], plan["count"])
        self.assertEqual(plan["understanding"]["shot_used_count"], plan["count"])
        self.assertTrue(any("画面理解" in item.get("reason", "") for item in plan["items"]))
        self.assertEqual(len(self.vlm.calls), 3)
        self.assertTrue(all(call["frames"][0].startswith("data:image/jpeg;base64,") for call in self.vlm.calls))

    def test_shot_json_wrapped_in_model_markers_is_parsed(self):
        client = OpenAICompatibleClient(base_url="http://example.invalid", api_key="test")
        wrapped = '<|begin_of_box|>{"promptText":"A blue frame","camera":"固定机位","description":"纯蓝画面","subjects":[]}<|end_of_box|>'
        with patch.object(client, "chat_completion", return_value=wrapped):
            payload = client.analyze_video_shot(frames=["data:image/jpeg;base64,AA=="], shot_number=1,
                                                duration_sec=2, model="glm-test")
        self.assertEqual(payload["description"], "纯蓝画面")

    def test_empty_timeline_does_not_call_the_model(self):
        sources = []
        source_patch, understanding_patch, detail_patch = self.episode_context(sources)
        with source_patch, understanding_patch, detail_patch:
            result = self.understanding.start("alice", "p", "ep")
        self.assertEqual(result["status"], "empty")
        self.assertEqual(result["summary"]["video_count"], 0)
        self.assertEqual(self.vlm.calls, [])

    def test_unavailable_model_is_reported_without_analysis(self):
        self.vlm.available, self.vlm.reason = False, "视觉模型尚未启用"
        sources = [video("v1", "b1")]
        source_patch, understanding_patch, detail_patch = self.episode_context(sources)
        with source_patch, understanding_patch, detail_patch:
            result = self.understanding.start("alice", "p", "ep")
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["message"], "视觉模型尚未启用")
        self.assertEqual(self.vlm.calls, [])

    def test_partial_failure_is_reported_per_shot(self):
        self.vlm.fail = {2}
        sources = [video("v1", "b1"), video("v2", "b2"), video("v3", "b3")]
        source_patch, understanding_patch, detail_patch = self.episode_context(sources)
        with source_patch, understanding_patch, detail_patch:
            result = self.understanding.start("alice", "p", "ep")
            evidence, meta = self.understanding.evidence("alice", "p", "ep")
        self.assertEqual(result["status"], "partial")
        self.assertEqual((result["summary"]["analyzed_count"], result["summary"]["failed_count"]), (2, 1))
        self.assertEqual((result["summary"]["shot_analyzed_count"], result["summary"]["shot_failed_count"]), (2, 1))
        self.assertEqual(result["items"][1]["status"], "failed")
        self.assertIn("分析失败", result["items"][1]["error"])
        self.assertEqual(result["items"][1]["shots"][0]["status"], "failed")
        # Episode evidence keeps both the storyboard key and the asset alias.
        # The latter is required by clip-level operations such as remove_waste
        # and for free-edit sequences that do not have a beat_id.
        self.assertEqual(set(evidence), {"b1", "b3", "asset:v1", "asset:v3"})
        self.assertIs(evidence["b1"], evidence["asset:v1"])
        self.assertIs(evidence["b3"], evidence["asset:v3"])
        self.assertEqual(meta["status"], "partial")
        self.assertEqual(meta["shot_analyzed_count"], 2)

    def test_internal_shots_are_analyzed_and_aggregated(self):
        self.understanding.detect_shots = lambda path, duration: [
            Segment(0.0, 4.0), Segment(4.0, 10.0)]
        sources = [video("v1", "b1")]
        source_patch, understanding_patch, detail_patch = self.episode_context(sources)
        with source_patch, understanding_patch, detail_patch:
            started = self.understanding.start("alice", "p", "ep")
        item = started["items"][0]
        self.assertEqual((item["detected_count"], item["sampled_count"]), (2, 2))
        self.assertEqual([(shot["start"], shot["end"]) for shot in item["shots"]],
                         [(0.0, 4.0), (4.0, 10.0)])
        self.assertIn("镜头1：", item["description"])
        self.assertIn("镜头2：", item["description"])
        self.assertEqual(item["frames"], 4)
        self.assertEqual(started["summary"]["detected_shot_count"], 2)
        self.assertEqual(started["summary"]["shot_count"], 2)
        self.assertEqual(started["summary"]["shot_analyzed_count"], 2)
        self.assertEqual([call["duration"] for call in self.vlm.calls], [4.0, 6.0])

    def test_detection_failure_falls_back_to_whole_video(self):
        def broken(path, duration):
            raise RuntimeError("scene detector failed")
        self.understanding.detect_shots = broken
        sources = [video("v1", "b1")]
        source_patch, understanding_patch, detail_patch = self.episode_context(sources)
        with source_patch, understanding_patch, detail_patch:
            started = self.understanding.start("alice", "p", "ep")
        item = started["items"][0]
        self.assertEqual(item["status"], "succeeded")
        self.assertEqual(item["detected_count"], 1)
        self.assertIn("scene detector failed", item["detection_error"])
        self.assertEqual(started["summary"]["shot_count"], 1)
        self.assertEqual(len(self.vlm.calls), 1)

    def test_sample_cap_keeps_evenly_spaced_shots(self):
        self.understanding.detect_shots = lambda path, duration: [
            Segment(float(index), float(index + 1)) for index in range(6)]
        sources = [video("v1", "b1")]
        source_patch, understanding_patch, detail_patch = self.episode_context(sources)
        with source_patch, understanding_patch, detail_patch:
            started = self.understanding.start("alice", "p", "ep")
        item = started["items"][0]
        self.assertEqual(item["detected_count"], 6)
        self.assertEqual(item["sampled_count"], 4)
        self.assertEqual([shot["start"] for shot in item["shots"]], [0.0, 2.0, 3.0, 5.0])
        self.assertEqual(started["summary"]["detected_shot_count"], 6)
        self.assertEqual(started["summary"]["shot_count"], 4)
        self.assertEqual(len(self.vlm.calls), 4)

    def test_plan_samples_caps_total_shots(self):
        videos = [{"_segments": [Segment(float(index), float(index + 1)) for index in range(4)]}
                  for _ in range(11)]
        total = self.understanding._plan_samples(videos)
        self.assertEqual(total, 40)
        self.assertTrue(all(len(video["_sample"]) >= 1 for video in videos))

    def test_success_is_reused_and_force_reruns(self):
        sources = [video("v1", "b1")]
        source_patch, understanding_patch, detail_patch = self.episode_context(sources)
        with source_patch, understanding_patch, detail_patch:
            first = self.understanding.start("alice", "p", "ep")
            second = self.understanding.start("alice", "p", "ep")
            self.assertEqual(len(self.vlm.calls), 1)
            forced = self.understanding.start("alice", "p", "ep", force=True)
        self.assertEqual(first["id"], second["id"])
        self.assertEqual(second["finished_at"], first["finished_at"])
        self.assertEqual(forced["status"], "succeeded")
        self.assertEqual(len(self.vlm.calls), 2)

    def test_source_change_invalidates_previous_evidence(self):
        sources = [video("v1", "b1"), video("v2", "b2")]
        source_patch, understanding_patch, detail_patch = self.episode_context(sources)
        with source_patch, understanding_patch, detail_patch:
            self.understanding.start("alice", "p", "ep")
        changed = [video("v1-new", "b1"), video("v2", "b2")]
        source_patch, understanding_patch, detail_patch = self.episode_context(changed)
        with source_patch, understanding_patch, detail_patch:
            read = self.understanding.read("alice", "p", "ep")
            evidence, meta = self.understanding.evidence("alice", "p", "ep")
            summary = self.understanding.summary("alice", "p", "ep")
        self.assertTrue(read["stale"])
        self.assertEqual(evidence, {})
        self.assertEqual(meta["status"], "stale")
        self.assertTrue(summary["stale"])
        self.assertEqual(summary["items"], [])

    def test_running_record_rejects_duplicate_start(self):
        sources = [video("v1", "b1")]
        source_patch, understanding_patch, detail_patch = self.episode_context(sources)
        with source_patch, understanding_patch, detail_patch:
            self.understanding.start("alice", "p", "ep")
        record = self.understanding._existing("alice", "p", "ep")
        self.understanding.repo.update("alice", record, {"run_token": "busy"}, status="running")
        with source_patch, understanding_patch, detail_patch, self.assertRaises(AssistantConflict):
            self.understanding.start("alice", "p", "ep")

    def test_accounts_are_isolated(self):
        sources = [video("v1", "b1")]
        source_patch, understanding_patch, detail_patch = self.episode_context(sources)
        with source_patch, understanding_patch, detail_patch:
            self.understanding.start("alice", "p", "ep")
            self.assertEqual(self.understanding.read("bob", "p", "ep")["status"], "missing")
            bob = self.understanding.start("bob", "p", "ep")
        self.assertEqual(bob["status"], "succeeded")
        self.assertNotEqual(self.understanding._existing("alice", "p", "ep")["id"],
                            self.understanding._existing("bob", "p", "ep")["id"])

    def test_main_sequence_reads_timeline_assets(self):
        self.seed_document(assets=[video("v1", None), {**video("image", None), "kind": "image"}])
        started = self.understanding.start("alice", "p", "main")
        self.assertEqual(started["status"], "succeeded")
        self.assertEqual(started["summary"]["video_count"], 1)
        self.assertEqual(started["items"][0]["asset_id"], "v1")

    def test_http_routes_use_account_scope_and_csrf_dependency(self):
        app = FastAPI(); app.state.director_assistant = self.service
        def current(): return {"id": "alice"}
        def mutation(): return {"id": "alice"}
        register_smart_edit_routes(app, current_user=current, mutating_user=mutation)
        base = "/api/projects/p/smart-edit/ep/understanding"
        with patch("backend.app.director_assistant.understanding.smart_edit_service.project_sources",
                   return_value=[video("v1", "b1")]):
            with isolated_lifespan_state(app), TestClient(app) as client:
                self.assertEqual(client.get(base).json()["status"], "missing")
                started = client.post(base, json={"force": False})
                self.assertEqual(started.status_code, 200)
                self.assertEqual(started.json()["status"], "succeeded")
                self.assertEqual(client.get(base).json()["summary"]["analyzed_count"], 1)
                def denied(): raise HTTPException(403, "CSRF 校验失败")
                app.dependency_overrides[mutation] = denied
                self.assertEqual(client.post(base, json={"force": True}).status_code, 403)

    def test_stale_running_record_is_recovered(self):
        sources = [video("v1", "b1")]
        source_patch, understanding_patch, detail_patch = self.episode_context(sources)
        with source_patch, understanding_patch, detail_patch:
            self.understanding.start("alice", "p", "ep")
        record = self.understanding._existing("alice", "p", "ep")
        self.understanding.repo.update("alice", record, {"run_token": "stale"}, status="running")
        with patch("backend.app.director_assistant.understanding.MediaUnderstanding._stale", return_value=True):
            recovered = self.understanding.read("alice", "p", "ep")
        self.assertEqual(recovered["status"], "failed")
        self.assertIn("中断", recovered["message"])


if __name__ == "__main__":
    unittest.main()
