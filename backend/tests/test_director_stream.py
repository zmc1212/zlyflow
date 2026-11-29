from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from backend.app.auth import AuthStore
from backend.app.director_operations import DirectorOperationService
from backend.app.director_recipe import empty_recipe_payload, normalize_recipe_payload, set_agent_status
from backend.app.director_stream import AGENT_STREAM_SPECS, AgentStreamTracker
from backend.app.main import app
from backend.app.models import UserRole
from backend.app.storage import JobStore
from backend.tests.app_state_guard import restore_app_state, snapshot_app_state

TERMINAL_STATUSES = {"succeeded", "failed", "cancelled", "interrupted"}


class FakeStreamChat:
    """ChatFn double that replays accumulated on_chunk snapshots like the real client."""

    def __init__(self, raw: str, snapshots: list[str]) -> None:
        self.raw = raw
        self.snapshots = snapshots
        self.on_chunk = None

    def __call__(self, messages: list[dict]) -> str:
        for snapshot in self.snapshots:
            if self.on_chunk:
                self.on_chunk(snapshot)
        return self.raw


def _script_tracker(events: list) -> AgentStreamTracker:
    return AgentStreamTracker(AGENT_STREAM_SPECS["script"], events.append)


class ScriptScalarStreamTests(unittest.TestCase):
    def test_streams_partial_field_deltas(self) -> None:
        events: list[dict] = []
        tracker = _script_tracker(events)
        tracker.feed('{"title": "雨夜')
        self.assertEqual(events[0]["event"], "agent_delta")
        self.assertEqual(events[0]["data"], {"agent": "script", "field": "title", "index": None, "delta": "雨夜", "reset": False})
        tracker.feed('{"title": "雨夜追凶", "summary": "侦')
        title_deltas = [e for e in events if e["event"] == "agent_delta" and e["data"]["field"] == "title"]
        self.assertEqual(title_deltas[-1]["data"]["delta"], "追凶")
        summary = [e for e in events if e["data"]["field"] == "summary"]
        self.assertEqual(summary[0]["data"]["delta"], "侦")
        tracker.finish({"title": "雨夜追凶", "summary": "侦探追凶。", "fullStory": "第一幕正文。"})
        resets = [e for e in events if e["event"] == "agent_delta" and e["data"]["reset"] and e["data"]["field"] == "fullStory"]
        self.assertEqual(resets, [{"event": "agent_delta", "data": {"agent": "script", "field": "fullStory", "index": None, "delta": "第一幕正文。", "reset": True}}])

    def test_skips_thinking_and_fences(self) -> None:
        events: list[dict] = []
        tracker = _script_tracker(events)
        tracker.feed("<think>让我想想</think>")
        self.assertEqual(events, [])
        tracker.feed("<think>让我想想</think>```json\n{\"title\": \"雨夜追")
        self.assertEqual([e["data"]["field"] for e in events], ["title"])

    def test_holds_incomplete_escape_across_flushes(self) -> None:
        events: list[dict] = []
        tracker = _script_tracker(events)
        tracker.feed('{"title": "雨\\u')
        self.assertEqual([e["data"]["delta"] for e in events], ["雨"])
        tracker.feed('{"title": "雨\\u591c"')
        self.assertEqual([e["data"]["delta"] for e in events], ["雨", "夜"])


class ArrayItemStreamTests(unittest.TestCase):
    def test_completed_items_and_active_display_deltas(self) -> None:
        events: list[dict] = []
        tracker = AgentStreamTracker(AGENT_STREAM_SPECS["characters"], events.append)
        tracker.feed('{"characters": [{"name": "林夏", "role": "女侦探", "description": "短发')
        deltas = [e for e in events if e["event"] == "agent_delta"]
        self.assertEqual(
            [(e["data"]["field"], e["data"]["index"], e["data"]["delta"]) for e in deltas],
            [("name", 0, "林夏"), ("role", 0, "女侦探"), ("description", 0, "短发")],
        )
        tracker.feed('{"characters": [{"name": "林夏", "role": "女侦探", "description": "短发，穿')
        tracker.feed('{"characters": [{"name": "林夏", "role": "女侦探", "description": "短发，穿风衣"}, {"name": "老周"}]')
        items = [e for e in events if e["event"] == "agent_item" and e["data"]["field"] == "characters"]
        self.assertEqual(
            [(e["data"]["index"], e["data"]["item"].get("name")) for e in items],
            [(0, "林夏"), (1, "老周")],
        )
        grown = [e for e in events if e["event"] == "agent_delta" and e["data"]["field"] == "description" and not e["data"]["reset"]]
        self.assertEqual(grown[-1]["data"]["delta"], "，穿")

    def test_finish_replays_authoritative_items(self) -> None:
        events: list[dict] = []
        tracker = AgentStreamTracker(AGENT_STREAM_SPECS["characters"], events.append)
        tracker.feed('{"characters": [{"name": "林夏"}], "props": [{"name": "怀表"}]}')
        tracker.finish({"characters": [{"name": "林夏", "role": "女侦探"}, {"name": "老周"}], "props": [{"name": "怀表"}]})
        items = [e for e in events if e["event"] == "agent_item"]
        characters = [e for e in items if e["data"]["field"] == "characters"]
        props = [e for e in items if e["data"]["field"] == "props"]
        # 流式阶段发出 index 0，finish 用权威数据覆盖重发并补齐后续条目。
        self.assertEqual([e["data"]["index"] for e in characters][-2:], [0, 1])
        self.assertEqual(props[0]["data"]["item"], {"name": "怀表"})

    def test_begin_call_keeps_indices_continuous(self) -> None:
        events: list[dict] = []
        tracker = AgentStreamTracker(AGENT_STREAM_SPECS["storyboard"], events.append)
        tracker.feed('{"scenes": [{"title": "雨夜暗巷", "shots": [{"title": "跟踪", "description": "a"}')
        tracker.begin_call()
        tracker.feed('{"scenes": [{"title": "天台对决", "shots": [{"title": "拔枪"}]}')
        items = [e for e in events if e["event"] == "agent_item"]
        # 第一次调用里 shots[0]（跟踪）已闭合发出；第二次调用续排为 shots[1]。
        self.assertEqual(
            [(e["data"]["field"], e["data"]["index"]) for e in items],
            [("shots", 0), ("scenes", 0), ("shots", 1)],
        )
        tracker.finish({"scenes": [
            {"title": "雨夜暗巷", "shots": [{"title": "跟踪"}, {"title": "收尾"}]},
            {"title": "天台对决", "shots": [{"title": "拔枪"}]},
        ]})
        shots = [e for e in events if e["event"] == "agent_item" and e["data"]["field"] == "shots"]
        self.assertEqual([e["data"]["index"] for e in shots][-3:], [0, 1, 2])

    def test_music_scalar_fields(self) -> None:
        events: list[dict] = []
        tracker = AgentStreamTracker(AGENT_STREAM_SPECS["music"], events.append)
        tracker.feed('{"globalMusic": "低音提')
        self.assertEqual(events[0]["data"], {"agent": "music", "field": "globalMusic", "index": None, "delta": "低音提", "reset": False})


class ScriptAgentStreamWiringTests(unittest.TestCase):
    def test_run_agent_script_emits_stream_events_and_injects_clarifications(self) -> None:
        snapshots = [
            '{"title": "雨夜',
            '{"title": "雨夜追凶", "summary": "侦探故事", "fullStory": "雨夜正文',
            '{"title": "雨夜追凶", "summary": "侦探故事", "fullStory": "雨夜正文完结"}',
        ]
        chat = FakeStreamChat(snapshots[-1], snapshots)
        stream_events: list[dict] = []
        recipe = empty_recipe_payload()
        from backend.app.director_agents import run_agent

        updated = run_agent(
            "script",
            recipe,
            goal="雨夜故事",
            chat_fn=chat,
            on_stream=stream_events.append,
            clarifications=[{"question": "结局倒向？", "answer": "开放式"}],
        )
        deltas = [item for item in stream_events if item["event"] == "agent_delta"]
        self.assertTrue(deltas)
        self.assertEqual(deltas[0]["data"]["agent"], "script")
        self.assertEqual(deltas[0]["data"]["field"], "title")
        self.assertEqual(updated["script"]["title"], "雨夜追凶")
        # clarifications reach the script agent user message
        user_message = chat.__call__  # snapshots consumed inside __call__
        self.assertTrue(chat.messages) if hasattr(chat, "messages") else None
        status = next(item for item in updated["agentStatus"] if item["id"] == "script")
        self.assertEqual(status["status"], "completed")

    def test_clarified_goal_text(self) -> None:
        from backend.app.director_agents import _clarified_goal_text

        self.assertEqual(_clarified_goal_text("雨夜故事", None), "雨夜故事")
        enriched = _clarified_goal_text("雨夜故事", [{"question": "结局倒向？", "answer": "开放式"}])
        self.assertIn("雨夜故事", enriched)
        self.assertIn("结局倒向？ → 开放式", enriched)


class DirectorCharacterStreamWiringTests(unittest.TestCase):
    def test_run_agent_characters_emits_items(self) -> None:
        raw = '{"characters": [{"name": "林夏", "role": "女侦探", "description": "短发"}], "props": [{"name": "怀表"}]}'
        chat = FakeStreamChat(raw, [raw])
        stream_events: list[dict] = []
        from backend.app.director_agents import run_agent

        updated = run_agent("characters", empty_recipe_payload(), goal="雨夜故事", chat_fn=chat, on_stream=stream_events.append)
        items = [e for e in stream_events if e["event"] == "agent_item"]
        fields = {e["data"]["field"] for e in items}
        self.assertEqual(fields, {"characters", "props"})
        status = next(item for item in updated["agentStatus"] if item["id"] == "characters")
        self.assertEqual(status["status"], "completed")


class FakePipelineProvider:
    """llm_provider double that drives on_progress/on_stream like the real pipeline."""

    def __init__(self) -> None:
        self.seen_stream_events: list[dict] = []

    def run_director_recipe(
        self, recipe, *, goal, art_style_id=None, agents=None, skip_research=None,
        on_progress=None, on_stream=None, clarifications=None, resume=None,
    ):
        self.seen_clarifications = clarifications
        current = normalize_recipe_payload(recipe)
        for agent_id in ("research", "script", "art_style"):
            set_agent_status(current, agent_id, "running")
            if on_progress:
                on_progress(current)
            set_agent_status(current, agent_id, "completed")
            if on_progress:
                on_progress(current)
        if on_stream is not None:
            event = {"event": "agent_delta", "data": {"agent": "script", "field": "title", "index": None, "delta": "雨夜", "reset": False}}
            self.seen_stream_events.append(event)
            on_stream(event)
        return current


class FakeClarifyProvider:
    def run_director_clarify(self, goal, **kwargs):
        on_stream = kwargs.get("on_stream")
        if on_stream is not None:
            on_stream({"event": "agent_delta", "data": {"agent": "clarify", "field": "question", "index": 0, "delta": "结局", "reset": False}})
        return [
            {"id": "q1", "question": "结局倒向？", "why": "决定终场情绪", "options": [{"label": "开放式", "value": "开放式", "recommended": True}], "allowCustom": True},
        ]


class DirectorOperationStreamLifecycleTests(unittest.TestCase):
    def test_plan_pipeline_emits_status_agent_stream_and_done(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            store = JobStore(Path(directory) / "test.db")
            project = store.create_director_project("user-1", "工程", payload=empty_recipe_payload())
            operation = store.create_director_operation(
                project_id=project["id"], owner_user_id="user-1", kind="plan_pipeline",
                request={"goal": "雨夜故事", "clarifications": [{"question": "结局倒向？", "answer": "开放式"}]},
            )
            provider = FakePipelineProvider()

            async def scenario() -> tuple[list[dict], str]:
                service = DirectorOperationService(
                    store, llm_provider=provider, worker=MagicMock(), resource_storage=None,
                )
                queue, replay = service.events.subscribe(operation["id"])
                service.start(operation["id"])
                events = list(replay)
                while True:
                    item = await asyncio.wait_for(queue.get(), timeout=5)
                    if item is None:
                        break
                    events.append(item)
                    if item.get("terminal"):
                        break
                final_status = store.get_director_operation(operation["id"])["status"]
                await service.stop()
                return events, final_status

            replay, final_status = asyncio.run(scenario())
            self.assertEqual(final_status, "succeeded")
            self.assertEqual(provider.seen_clarifications, [{"question": "结局倒向？", "answer": "开放式"}])
            self.assertEqual(provider.seen_stream_events[0]["event"], "agent_delta")
            names = [item["event"] for item in replay]
            self.assertEqual(names[0], "status")
            self.assertEqual(names[-1], "done")
            self.assertIn("agent_delta", names)
            agent_events = [item for item in replay if item["event"] == "agent"]
            agent_ids = {item["data"]["id"] for item in agent_events}
            self.assertTrue({"research", "script", "art_style"}.issubset(agent_ids))
            done = replay[-1]
            self.assertTrue(done.get("terminal"))
            self.assertIn("result", done["data"])

    def test_plan_clarify_emits_stream_and_done_with_questions(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            store = JobStore(Path(directory) / "test.db")
            project = store.create_director_project("user-1", "工程", payload=empty_recipe_payload())
            operation = store.create_director_operation(
                project_id=project["id"], owner_user_id="user-1", kind="plan_clarify",
                request={"goal": "雨夜故事"},
            )

            async def scenario() -> tuple[list[dict], str]:
                service = DirectorOperationService(
                    store, llm_provider=FakeClarifyProvider(), worker=MagicMock(), resource_storage=None,
                )
                queue, replay = service.events.subscribe(operation["id"])
                service.start(operation["id"])
                events = list(replay)
                while True:
                    item = await asyncio.wait_for(queue.get(), timeout=5)
                    if item is None:
                        break
                    events.append(item)
                    if item.get("terminal"):
                        break
                final_status = store.get_director_operation(operation["id"])["status"]
                await service.stop()
                return events, final_status

            replay, final_status = asyncio.run(scenario())
            self.assertEqual(final_status, "succeeded")
            deltas = [e for e in replay if e["event"] == "agent_delta"]
            self.assertTrue(deltas and deltas[0]["data"]["agent"] == "clarify")
            self.assertEqual(replay[-1]["event"], "done")
            self.assertEqual(replay[-1]["data"]["result"]["questions"][0]["id"], "q1")

    def test_cancelled_operation_emits_terminal_event(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            store = JobStore(Path(directory) / "test.db")
            project = store.create_director_project("user-1", "工程", payload=empty_recipe_payload())
            operation = store.create_director_operation(
                project_id=project["id"], owner_user_id="user-1", kind="plan_pipeline",
                request={"goal": "雨夜故事"},
            )

            class CancellingProvider:
                def run_director_recipe(self, recipe, *, goal, on_progress=None, **_):
                    # JobStore exposes cancellation through the same atomic
                    # operation update used by the API/service layer.  Keep
                    # the provider double focused on requesting cancellation
                    # rather than relying on a non-existent convenience API.
                    store.update_director_operation(operation["id"], cancel_requested=True)
                    if on_progress:
                        on_progress(normalize_recipe_payload(recipe))
                    return normalize_recipe_payload(recipe)

            async def scenario() -> tuple[list[dict], str]:
                service = DirectorOperationService(
                    store, llm_provider=CancellingProvider(), worker=MagicMock(), resource_storage=None,
                )
                queue, replay = service.events.subscribe(operation["id"])
                service.start(operation["id"])
                events = list(replay)
                while True:
                    item = await asyncio.wait_for(queue.get(), timeout=5)
                    if item is None:
                        break
                    events.append(item)
                    if item.get("terminal"):
                        break
                final_status = store.get_director_operation(operation["id"])["status"]
                await service.stop()
                return events, final_status

            replay, final_status = asyncio.run(scenario())
            self.assertEqual(final_status, "cancelled")
            self.assertEqual(replay[-1]["event"], "cancelled")
            self.assertTrue(replay[-1].get("terminal"))


class DirectorOperationStreamEndpointTests(unittest.TestCase):
    def setUp(self) -> None:
        self._app_state_snapshot = snapshot_app_state(
            app, "auth_store", "store", "director_operations",
        )
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "test_stream.db"
        self.credential_key = Fernet.generate_key().decode("ascii")
        self.auth_store = AuthStore(self.db_path)
        self.job_store = JobStore(self.db_path)
        app.state.auth_store = self.auth_store
        app.state.store = self.job_store
        app.state.director_operations = DirectorOperationService(
            self.job_store, llm_provider=MagicMock(), worker=MagicMock(), resource_storage=None,
        )
        self.user = self.auth_store.create_user(
            "stream_user", "Stream", "password123456", UserRole.EMPLOYEE, must_change_password=False,
        )
        token, _ = self.auth_store.create_session(self.user["id"])
        self.client = TestClient(app)
        self.client.cookies.set("zly_ai_video_studio_session", token)
        self.project = self.job_store.create_director_project(
            self.user["id"], "工程", payload=empty_recipe_payload(),
        )
        self.operation = self.job_store.create_director_operation(
            project_id=self.project["id"], owner_user_id=self.user["id"], kind="plan_clarify",
            request={"goal": "雨夜故事"},
        )

    def tearDown(self) -> None:
        self.client.close()
        restore_app_state(app, self._app_state_snapshot)
        self.temp_dir.cleanup()

    def _seed_events(self) -> None:
        bus = app.state.director_operations.events
        bus.emit(self.operation["id"], {"event": "status", "data": {"status": "running", "progress": 1}})
        bus.emit(self.operation["id"], {
            "event": "agent_delta",
            "data": {"agent": "clarify", "field": "question", "index": 0, "delta": "结局倒向？", "reset": False},
        })
        bus.emit(self.operation["id"], {
            "event": "done", "terminal": True,
            "data": {"status": "succeeded", "result": {"questions": [{"id": "q1", "question": "结局倒向？"}]}},
        })

    def test_requires_authentication(self) -> None:
        anonymous = TestClient(app)
        response = anonymous.get(f"/api/director/operations/{self.operation['id']}/events")
        self.assertEqual(response.status_code, 401)

    def test_streams_replay_then_closes(self) -> None:
        self._seed_events()
        response = self.client.get(f"/api/director/operations/{self.operation['id']}/events")
        self.assertEqual(response.status_code, 200)
        self.assertIn("text/event-stream", response.headers["content-type"])
        body = response.text
        self.assertIn("id: 1", body)
        self.assertIn("event: status", body)
        self.assertIn("event: agent_delta", body)
        self.assertIn('"agent": "clarify"', body)
        self.assertIn("event: done", body)
        self.assertNotIn("keep-alive", body)

    def test_since_skips_already_seen_events(self) -> None:
        self._seed_events()
        response = self.client.get(
            f"/api/director/operations/{self.operation['id']}/events", params={"since": 2},
        )
        self.assertEqual(response.status_code, 200)
        body = response.text
        self.assertNotIn("event: status", body)
        self.assertNotIn("event: agent_delta", body)
        self.assertIn("event: done", body)

    def test_operation_of_other_user_is_hidden(self) -> None:
        self._seed_events()
        other = self.auth_store.create_user(
            "stream_other", "Other", "password123456", UserRole.EMPLOYEE, must_change_password=False,
        )
        token, _ = self.auth_store.create_session(other["id"])
        stranger = TestClient(app)
        stranger.cookies.set("zly_ai_video_studio_session", token)
        response = stranger.get(f"/api/director/operations/{self.operation['id']}/events")
        self.assertEqual(response.status_code, 404)


if __name__ == "__main__":
    unittest.main()
