from __future__ import annotations

import sys
from pathlib import Path
from typing import Any
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import requests

from backend.app.llm_client import LlmRateLimitError, LlmTemporaryError, OpenAICompatibleClient
from backend.app.provider_limits import (
    ProviderLimitManager,
    ProviderLimitPolicy,
    install_provider_limits,
    llm_pool_key,
)


class FakeResponse:
    def __init__(
        self,
        *,
        status_code: int = 200,
        payload: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        lines: list[bytes] | None = None,
        error: BaseException | None = None,
    ) -> None:
        self.status_code = status_code
        self._payload = payload or {}
        self.headers = headers or {"Content-Type": "application/json"}
        self._lines = lines or []
        self._error = error
        self.closed = False
        self.encoding = None
        self.text = str(self._payload)

    def json(self) -> dict[str, Any]:
        return self._payload

    def iter_lines(self, **_kwargs: Any):
        for line in self._lines:
            yield line
        if self._error is not None:
            raise self._error

    def close(self) -> None:
        self.closed = True


class FakeSession:
    def __init__(self, response: FakeResponse) -> None:
        self.response = response
        self.calls: list[dict[str, Any]] = []

    def post(self, url: str, **kwargs: Any) -> FakeResponse:
        self.calls.append({"url": url, **kwargs})
        return self.response


class LlmClientLimitTests(unittest.TestCase):
    base_url = "https://api-inference.modelscope.cn/v1"
    model = "test-model"

    def setUp(self) -> None:
        self.manager = ProviderLimitManager()
        self.pool = llm_pool_key(self.base_url)
        self.manager.save(
            ProviderLimitPolicy(
                pool=self.pool,
                kind="llm",
                model="",
                enabled=True,
                rpm=100,
                tpm=1000,
                max_concurrency=1,
            )
        )
        self.previous_manager = install_provider_limits(self.manager)
        self.addCleanup(install_provider_limits, self.previous_manager)

    def _client(self, response: FakeResponse) -> tuple[OpenAICompatibleClient, FakeSession]:
        session = FakeSession(response)
        return OpenAICompatibleClient(self.base_url, "key", session=session), session

    def _runtime(self) -> dict[str, Any]:
        runtime = self.manager.snapshot()[1]
        rows = [row for row in runtime if row["pool"] == self.pool and row["kind"] == "llm"]
        self.assertTrue(rows)
        return next(row for row in rows if row["model"] == "")

    def test_text_usage_zero_is_reconciled_and_response_is_closed(self) -> None:
        response = FakeResponse(
            payload={
                "choices": [{"message": {"content": "ok"}}],
                "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
            }
        )
        client, _session = self._client(response)

        result = client.chat_completion_result(
            [{"role": "user", "content": "hello"}],
            self.model,
            stream=False,
            max_tokens=10,
        )

        self.assertEqual("ok", result.content)
        self.assertTrue(response.closed)
        runtime = self._runtime()
        self.assertEqual(0, runtime["inflight"])
        self.assertEqual(0, runtime["tpm"])
        self.assertEqual(100.0, runtime["success_rate"])

    def test_image_request_uses_shared_call_gate_without_text_tpm_reservation(self) -> None:
        response = FakeResponse(
            payload={"choices": [{"message": {"content": "ok"}}], "usage": {"total_tokens": 20}}
        )
        client, _session = self._client(response)
        with patch.object(self.manager, "acquire", wraps=self.manager.acquire) as acquire:
            client.chat_completion_result(
                [
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": "describe"},
                            {"type": "image_url", "image_url": {"url": "https://example.test/a.png"}},
                        ],
                    }
                ],
                self.model,
                max_tokens=20,
            )

        self.assertEqual(0, acquire.call_args.kwargs["tokens"])
        self.assertEqual(0, self._runtime()["tpm"])

    def test_upstream_429_is_typed_and_does_not_retry(self) -> None:
        response = FakeResponse(
            status_code=429,
            headers={"Content-Type": "application/json", "Retry-After": "4"},
            payload={"error": {"message": "quota exceeded"}},
        )
        client, session = self._client(response)

        with self.assertRaises(LlmRateLimitError) as raised:
            client.chat_completion_result(
                [{"role": "user", "content": "hello"}], self.model, max_tokens=10,
            )

        self.assertEqual(4.0, raised.exception.retry_after)
        self.assertFalse(raised.exception.local)
        self.assertEqual(1, len(session.calls))
        runtime = self._runtime()
        self.assertEqual(1, runtime["upstream_429"])
        self.assertEqual(0, runtime["inflight"])

    def test_stream_disconnect_closes_response_and_releases_permit(self) -> None:
        response = FakeResponse(
            headers={"Content-Type": "text/event-stream"},
            lines=[b'data: {"choices":[{"delta":{"content":"a"}}]}'],
            error=requests.exceptions.ConnectionError("socket closed"),
        )
        client, _session = self._client(response)

        with self.assertRaises(LlmTemporaryError):
            client.chat_completion_result(
                [{"role": "user", "content": "hello"}],
                self.model,
                stream=True,
                max_tokens=10,
            )

        self.assertTrue(response.closed)
        runtime = self._runtime()
        self.assertEqual(0, runtime["inflight"])
        self.assertEqual(0.0, runtime["success_rate"])


if __name__ == "__main__":
    unittest.main()
