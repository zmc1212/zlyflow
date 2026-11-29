from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from cryptography.fernet import Fernet

from backend.app.cloud_video.dashscope import dashscope_video_base_url
from backend.app.dashscope_video_catalog import DashScopeVideoCatalogService
from backend.app.grs_provider import CredentialManager
from backend.app.storage import JobStore


class _Response:
    def __init__(self, payload: dict, status_code: int = 200) -> None:
        self._payload = payload
        self.status_code = status_code

    def json(self):
        return self._payload


class _Session:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        page_no = (kwargs.get("params") or {}).get("page_no", 1)
        if url.endswith("/models/permissions"):
            return _Response({
                "success": True,
                "output": {
                    "total": 1,
                    "page_no": page_no,
                    "permissions": [
                        {"model": "wan3.0-video", "permissions": {"inference": True}},
                        # Permission response is intentionally absent for the second
                        # model. Absence is recorded and does not block manual enable.
                    ],
                },
            })
        if page_no == 2:
            return _Response({
                "success": True,
                "output": {
                    "total": 2,
                    "page_no": page_no,
                    "models": [{"model": "unknown-video"}],
                },
            })
        return _Response({
            "success": True,
            "output": {
                "total": 2,
                "page_no": page_no,
                "models": [{"model": "wan3.0-video", "prices": [{"type": "silent", "price": 1}]}],
            },
        })

    def close(self):
        return None


class _EmptyAfterFirstSession(_Session):
    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        page_no = (kwargs.get("params") or {}).get("page_no", 1)
        if url.endswith("/models/permissions"):
            return _Response({
                "success": True,
                "output": {"total": 0, "page_no": page_no, "permissions": []},
            })
        if page_no == 1:
            return _Response({
                "success": True,
                "output": {"total": 1, "page_no": page_no, "models": [{"model": "unknown-video"}]},
            })
        return _Response({
            "success": True,
            "output": {"total": 0, "page_no": page_no, "models": []},
        })


class _EmptyCatalogSession(_Session):
    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        page_no = (kwargs.get("params") or {}).get("page_no", 1)
        if url.endswith("/models/permissions"):
            return _Response({
                "success": True,
                "output": {"total": 0, "page_no": page_no, "permissions": []},
            })
        return _Response({
            "success": True,
            "output": {"total": 0, "page_no": page_no, "models": []},
        })


class DashScopeVideoCatalogTests(unittest.TestCase):
    def make_service(self):
        directory = tempfile.TemporaryDirectory()
        store = JobStore(Path(directory.name) / "catalog.sqlite")
        key = Fernet.generate_key().decode("ascii")
        service = DashScopeVideoCatalogService(
            store,
            CredentialManager(key),
            connection_resolver=lambda **kwargs: (
                kwargs.get("base_url") or "https://dashscope.aliyuncs.com/api/v1",
                kwargs.get("api_key") or "test-key",
                "cloud_video",
            ),
        )
        return directory, store, service

    def test_sync_is_paginated_and_keeps_history(self) -> None:
        directory, _, service = self.make_service()
        self.addCleanup(directory.cleanup)
        fake_session = _Session()
        with patch("backend.app.dashscope_video_catalog.requests.Session", return_value=fake_session):
            catalog = service.sync()
        self.assertEqual({row["model_id"] for row in catalog["models"]}, {"wan3.0-video", "unknown-video"})
        permission_call = next(call for call in fake_session.calls if call[0].endswith("/models/permissions"))
        self.assertEqual(permission_call[1]["params"]["authorization_scope"], "AUTHORIZED")
        self.assertEqual(permission_call[1]["params"]["action"], "INFERENCE")
        known = next(row for row in catalog["models"] if row["model_id"] == "wan3.0-video")
        self.assertTrue(known["template_known"])
        self.assertTrue(known["authorized"])
        self.assertFalse(next(row for row in catalog["models"] if row["model_id"] == "unknown-video")["template_known"])
        self.assertEqual(len(service.history()), 1)
        self.assertEqual(len(fake_session.calls), 3)

    def test_missing_model_is_marked_and_enabled_read_is_local(self) -> None:
        directory, _, service = self.make_service()
        self.addCleanup(directory.cleanup)
        fake_session = _Session()
        with patch("backend.app.dashscope_video_catalog.requests.Session", return_value=fake_session):
            service.sync()

            def callback(connection, model_id, prices):
                self.assertEqual(model_id, "wan3.0-video")
                self.assertEqual(prices, [{"type": "silent", "price": 1}])

            service.set_enabled("wan3.0-video", True, prices=[{"type": "silent", "price": 1}], before_enable=callback)
            self.assertEqual(service.enabled_dashscope_video_models(), ["wan3.0-video"])
            # A second snapshot no longer returns the known model.
            fake_session.get = lambda url, **kwargs: _Response(
                {
                    "success": True,
                    "output": {
                        "total": 1 if url.endswith("/models") else 0,
                        "page_no": (kwargs.get("params") or {}).get("page_no", 1),
                        "models" if url.endswith("/models") else "permissions": (
                            [{"model": "unknown-video"}] if url.endswith("/models") else []
                        ),
                    },
                },
            )
            service.sync()
        missing = next(row for row in service.catalog()["models"] if row["model_id"] == "wan3.0-video")
        self.assertTrue(missing["is_missing"])
        self.assertEqual(service.enabled_dashscope_video_models(), [])

    def test_unknown_template_cannot_be_enabled(self) -> None:
        directory, _, service = self.make_service()
        self.addCleanup(directory.cleanup)
        fake_session = _Session()
        with patch("backend.app.dashscope_video_catalog.requests.Session", return_value=fake_session):
            service.sync()
        with self.assertRaisesRegex(ValueError, "能力模板"):
            service.set_enabled("unknown-video", True)

    def test_revoked_model_leaves_runtime_and_can_still_be_disabled(self) -> None:
        directory, _, service = self.make_service()
        self.addCleanup(directory.cleanup)
        model = "wan2.7-t2v"
        authorized = True

        def get(url, **kwargs):
            if url.endswith("/models/permissions"):
                field = "permissions"
                rows = [] if authorized is None else [{"model": model, "permissions": {"inference": authorized}}]
            else:
                field, rows = "models", [{"model": model}]
            return _Response({"success": True, "output": {"total": len(rows), "page_no": 1, field: rows}})

        fake_session = _Session()
        fake_session.get = get
        with patch("backend.app.dashscope_video_catalog.requests.Session", return_value=fake_session):
            service.sync()
            service.set_enabled(model, True)
            self.assertEqual(service.enabled_dashscope_video_models(), [model])

            authorized = False
            row = service.sync()["models"][0]
            self.assertFalse(row["authorized"])
            self.assertTrue(row["enabled"])
            self.assertEqual(service.enabled_dashscope_video_models(), [])

            authorized = None
            self.assertFalse(service.sync()["models"][0]["authorized"])
            self.assertFalse(service.set_enabled(model, False)["enabled"])
            create_price_rules = Mock()
            with self.assertRaisesRegex(ValueError, "推理授权"):
                service.set_enabled(model, True, before_enable=create_price_rules)
            create_price_rules.assert_not_called()

            authorized = True
            self.assertTrue(service.sync()["models"][0]["authorized"])
            self.assertEqual(service.enabled_dashscope_video_models(), [])
            self.assertTrue(service.set_enabled(model, True)["enabled"])
            self.assertEqual(service.enabled_dashscope_video_models(), [model])

    def test_empty_model_page_preserves_previous_snapshot(self) -> None:
        directory, _, service = self.make_service()
        self.addCleanup(directory.cleanup)
        initial = _Session()
        with patch("backend.app.dashscope_video_catalog.requests.Session", return_value=initial):
            service.sync()
        with patch(
            "backend.app.dashscope_video_catalog.requests.Session",
            return_value=_EmptyCatalogSession(),
        ):
            catalog = service.sync()
        models = {row["model_id"]: row for row in catalog["models"]}
        self.assertFalse(models["wan3.0-video"]["is_missing"])
        self.assertEqual(catalog["latest_sync"]["status"], "partial")

    def test_dashscope_url_normalization_used_by_catalog_connection(self) -> None:
        self.assertEqual(
            dashscope_video_base_url("https://dashscope.aliyuncs.com/api/v1"),
            "https://dashscope.aliyuncs.com/api/v1",
        )


if __name__ == "__main__":
    unittest.main()
