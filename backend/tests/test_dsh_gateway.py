from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.app import dsh_gateway
from backend.app.auth import AuthStore
from backend.app.db import SqliteDatabase
from backend.app.llm_client import ChatResult
from backend.app.models import UserRole
from backend.app.storage import CreditInsufficientError


class FakeChatClient:
    def __init__(self, result: ChatResult, deltas: list[tuple[str, str]] | None = None) -> None:
        self.result = result
        self.deltas = deltas or []
        self.calls: list[dict] = []

    def chat_completion_result(self, messages, model, *, stream=False, on_delta=None, **kwargs):
        self.calls.append({"messages": messages, "model": model, "stream": stream, **kwargs})
        if stream and on_delta:
            for kind, text in self.deltas:
                on_delta(kind, text)
        return self.result


class FakeLlmProvider:
    def __init__(self, client: FakeChatClient, *, available: bool = True) -> None:
        self.client = client
        self.available = available
        self.upstream_model = "upstream-model"

    def availability(self):
        return (True, None) if self.available else (False, "大模型未配置")

    def assistant_models(self):
        return [self.upstream_model]

    def _chat_client(self):
        return self.client, self.upstream_model


class FakeCredits:
    def __init__(self) -> None:
        self.checked: list[dict] = []
        self.consumed: list[dict] = []
        self.insufficient = False

    def require_call_balance(self, user, kind, call_kind, **kwargs):
        self.checked.append({"user": user["id"], "kind": kind, "call_kind": call_kind, **kwargs})
        if self.insufficient:
            raise CreditInsufficientError(0, 10)

    def consume_call(self, user, kind, call_kind, **kwargs):
        self.consumed.append({"user": user["id"], "kind": kind, "call_kind": call_kind, **kwargs})


class DshGatewayTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.auth = AuthStore(SqliteDatabase(Path(self.temp.name) / "test.db"))
        self.user = self.auth.create_user(
            "zlytester", "测试用户", "ExamplePassword1!", UserRole.EMPLOYEE, must_change_password=False,
        )
        self.result = ChatResult(
            content="你好，我是 ZLY 助手。",
            usage={"prompt_tokens": 12, "completion_tokens": 8, "total_tokens": 20},
            finish_reason="stop",
        )
        self.chat_client = FakeChatClient(self.result)
        self.credits = FakeCredits()
        self.app = FastAPI()
        self.app.state.auth_store = self.auth
        self.app.state.llm_provider = FakeLlmProvider(self.chat_client)
        self.app.state.credits = self.credits
        dsh_gateway.register_dsh_routes(self.app)
        self.client = TestClient(self.app)

    def login_token(self) -> str:
        response = self.client.post(
            "/api/dsh/auth/login", json={"username": self.user["username"], "password": "ExamplePassword1!"},
        )
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["access_token"]

    def bearer(self, token: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {token}"}

    def test_login_me_models_and_logout(self) -> None:
        bad = self.client.post("/api/dsh/auth/login", json={"username": self.user["username"], "password": "wrong"})
        self.assertEqual(bad.status_code, 401)

        token = self.login_token()
        self.assertEqual(self.client.get("/api/dsh/auth/me").status_code, 401)
        me = self.client.get("/api/dsh/auth/me", headers=self.bearer(token))
        self.assertEqual(me.status_code, 200, me.text)
        self.assertEqual(me.json()["user"]["username"], "zlytester")
        self.assertEqual(me.json()["default_model"], dsh_gateway.DSH_CLIENT_MODEL)

        models = self.client.get("/api/dsh/v1/models", headers=self.bearer(token))
        self.assertEqual(models.status_code, 200, models.text)
        self.assertEqual([item["id"] for item in models.json()["data"]], [dsh_gateway.DSH_CLIENT_MODEL])

        logout = self.client.post("/api/dsh/auth/logout", headers=self.bearer(token))
        self.assertEqual(logout.status_code, 200)
        self.assertEqual(self.client.get("/api/dsh/auth/me", headers=self.bearer(token)).status_code, 401)

    def test_chat_completion_uses_platform_model_and_credits(self) -> None:
        token = self.login_token()
        tools = [{"type": "function", "function": {"name": "studio_list_workflows", "parameters": {"type": "object"}}}]
        response = self.client.post(
            "/api/dsh/v1/chat/completions",
            headers=self.bearer(token),
            json={
                "model": dsh_gateway.DSH_CLIENT_MODEL,
                "messages": [{"role": "user", "content": "你好"}],
                "tools": tools,
                "max_tokens": 512,
                "temperature": 0.2,
            },
        )
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["model"], dsh_gateway.DSH_CLIENT_MODEL)
        self.assertEqual(body["choices"][0]["message"]["content"], "你好，我是 ZLY 助手。")
        self.assertEqual(body["choices"][0]["finish_reason"], "stop")
        self.assertEqual(body["usage"], {"prompt_tokens": 12, "completion_tokens": 8, "total_tokens": 20})

        call = self.chat_client.calls[0]
        self.assertEqual(call["model"], "upstream-model")
        self.assertFalse(call["stream"])
        self.assertEqual(call["max_tokens"], 512)
        self.assertEqual(call["tools"], tools)
        self.assertEqual(self.credits.checked[0]["model"], "upstream-model")
        self.assertEqual(self.credits.consumed[0]["model"], "upstream-model")
        self.assertEqual(self.credits.consumed[0]["ref_type"], "dsh_chat")
        self.assertEqual(self.credits.consumed[0]["usage"]["total_tokens"], 20)

    def test_streaming_content_and_usage(self) -> None:
        self.chat_client = FakeChatClient(
            self.result,
            deltas=[("reasoning", "思考"), ("content", "你好，"), ("content", "我是 ZLY 助手。")],
        )
        self.app.state.llm_provider = FakeLlmProvider(self.chat_client)
        token = self.login_token()
        response = self.client.post(
            "/api/dsh/v1/chat/completions",
            headers=self.bearer(token),
            json={"messages": [{"role": "user", "content": "你好"}], "stream": True},
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(response.headers["content-type"].startswith("text/event-stream"))
        events = [
            json.loads(line[6:]) for line in response.text.splitlines()
            if line.startswith("data: ") and line[6:] != "[DONE]"
        ]
        self.assertTrue(response.text.rstrip().endswith("data: [DONE]"))
        deltas = [event["choices"][0]["delta"] for event in events]
        self.assertEqual(deltas[0]["role"], "assistant")
        self.assertEqual(deltas[0]["reasoning_content"], "思考")
        self.assertEqual("".join(item.get("content", "") for item in deltas), "你好，我是 ZLY 助手。")
        self.assertEqual(events[-1]["choices"][0]["finish_reason"], "stop")
        self.assertEqual(events[-1]["usage"]["total_tokens"], 20)
        self.assertTrue(self.chat_client.calls[0]["stream"])
        self.assertEqual(self.credits.consumed[0]["usage"]["total_tokens"], 20)

    def test_streaming_tool_calls(self) -> None:
        tool_result = ChatResult(
            content="",
            tool_calls=[{
                "id": "call_1",
                "type": "function",
                "function": {"name": "studio_list_workflows", "arguments": "{}"},
            }],
            usage={"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
            finish_reason="tool_calls",
        )
        self.chat_client = FakeChatClient(tool_result)
        self.app.state.llm_provider = FakeLlmProvider(self.chat_client)
        token = self.login_token()
        response = self.client.post(
            "/api/dsh/v1/chat/completions",
            headers=self.bearer(token),
            json={"messages": [{"role": "user", "content": "列出工作流"}], "stream": True},
        )
        self.assertEqual(response.status_code, 200, response.text)
        events = [
            json.loads(line[6:]) for line in response.text.splitlines()
            if line.startswith("data: ") and line[6:] != "[DONE]"
        ]
        tool_event = next(event for event in events if event["choices"][0]["delta"].get("tool_calls"))
        tool_delta = tool_event["choices"][0]["delta"]["tool_calls"][0]
        self.assertEqual(tool_delta["function"]["name"], "studio_list_workflows")
        self.assertEqual(tool_delta["function"]["arguments"], "{}")
        self.assertEqual(events[-1]["choices"][0]["finish_reason"], "tool_calls")

    def test_chat_validation_and_balance_errors(self) -> None:
        token = self.login_token()
        self.assertEqual(
            self.client.post("/api/dsh/v1/chat/completions", json={"messages": [{"role": "user", "content": "hi"}]}).status_code,
            401,
        )
        self.assertEqual(
            self.client.post(
                "/api/dsh/v1/chat/completions",
                headers=self.bearer(token),
                json={"messages": []},
            ).status_code,
            400,
        )
        self.assertEqual(
            self.client.post(
                "/api/dsh/v1/chat/completions",
                headers=self.bearer(token),
                json={"model": "unknown", "messages": [{"role": "user", "content": "hi"}]},
            ).status_code,
            404,
        )
        self.credits.insufficient = True
        response = self.client.post(
            "/api/dsh/v1/chat/completions",
            headers=self.bearer(token),
            json={"messages": [{"role": "user", "content": "hi"}]},
        )
        self.assertEqual(response.status_code, 402)
        self.assertEqual(response.json()["error"]["code"], "insufficient_quota")


if __name__ == "__main__":
    unittest.main()
