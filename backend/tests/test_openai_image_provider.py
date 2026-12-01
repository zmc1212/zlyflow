import base64
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cryptography.fernet import Fernet

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from backend.app.openai_image_client import (  # noqa: E402
    OpenAIImageClient, OpenAIImageError, OpenAIImageUncertainError,
)
from backend.app.openai_image_provider import OpenAIImageProviderService  # noqa: E402
from backend.app.storage import JobStore  # noqa: E402
from backend.app.workflow_registry import (  # noqa: E402
    normalize_options, set_openai_catalog_lookup, validate_references, workflow_for,
)

PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"0" * 24


class FakeResponse:
    def __init__(self, payload: dict, status_code: int = 200, headers: dict | None = None) -> None:
        self.payload = payload
        self.status_code = status_code
        self.headers = headers or {}

    def json(self):
        return self.payload


class FakeSession:
    def __init__(self, responses: list[FakeResponse]) -> None:
        self.responses = responses
        self.calls: list[tuple[str, str, dict]] = []

    def post(self, url: str, **kwargs):
        self.calls.append(("POST", url, kwargs))
        return self.responses.pop(0)

    def get(self, url: str, **kwargs):
        self.calls.append(("GET", url, kwargs))
        return self.responses.pop(0)


class OpenAIImageRegistryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.store = JobStore(Path(self.directory.name) / "test.db")
        set_openai_catalog_lookup(self.store.get_openai_image_model)

    def tearDown(self) -> None:
        set_openai_catalog_lookup(None)
        self.directory.cleanup()

    def test_seeds_catalog_and_only_enabled_models_become_workflows(self) -> None:
        service = OpenAIImageProviderService(self.store, Fernet.generate_key().decode())
        models = {item["provider_model"]: item for item in self.store.list_openai_image_models()}
        self.assertEqual(models["gpt-image-1"]["workflow_id"], "openai-image:gpt-image-1")
        self.assertTrue(models["gpt-image-1"]["enabled"])
        self.assertTrue(models["gpt-image-1"]["is_default"])
        self.assertFalse(models["dall-e-3"]["enabled"])
        # 供应商默认关闭，创作页不应出现不可用的空工作流。
        self.assertEqual(service.enabled_image_workflows(), [])
        self.store.update_openai_image_settings(enabled=True)
        self.assertEqual(
            [item.id for item in service.enabled_image_workflows()], ["openai-image:gpt-image-1"],
        )

    def test_workflow_schema_exposes_creative_options_only(self) -> None:
        definition = workflow_for("openai-image:gpt-image-1")
        self.assertEqual(definition.media_type, "image")
        self.assertEqual(definition.executor, "openai_image")
        self.assertEqual((definition.min_references, definition.max_references), (0, 16))
        properties = definition.option_schema["properties"]
        self.assertEqual(properties["size"]["ui_group"], "primary")
        self.assertEqual(properties["size"]["default"], "1024x1024")
        # 与 GRS 共用组合选择器：尺寸仍是像素值，数量作为同伴参数收进同一个弹层。
        self.assertEqual(properties["size"]["ui_control"], "visual-settings")
        self.assertEqual(properties["size"]["ui_companion"], "count")
        self.assertEqual(
            [item["value"] for item in properties["size"]["ui_options"]],
            ["auto", "1024x1024", "1536x1024", "1024x1536"],
        )
        self.assertEqual(
            [item.get("ui_ratio") for item in properties["size"]["ui_options"]],
            [None, "1:1", "3:2", "2:3"],
        )
        self.assertEqual(properties["count"]["ui_group"], "primary")
        self.assertEqual(properties["count"]["maximum"], 4)
        self.assertEqual(properties["quality"]["ui_group"], "advanced")
        self.assertEqual(properties["quality"]["enum"], ["auto", "low", "medium", "high"])
        self.assertEqual(properties["provider_model"]["ui_group"], "internal")

        normalized = normalize_options("openai-image:gpt-image-1", {})
        self.assertEqual(normalized["size"], "1024x1024")
        self.assertEqual(normalized["count"], 1)
        self.assertEqual(normalized["quality"], "auto")
        self.assertEqual(normalized["provider_model"], "gpt-image-1")

        # 组合选择器只改折叠文案，提交值仍是官方像素尺寸。
        normalized = normalize_options("openai-image:gpt-image-1", {"size": "1536x1024", "count": 2})
        self.assertEqual((normalized["size"], normalized["count"]), ("1536x1024", 2))

    def _enable(self, provider_model: str) -> None:
        items = []
        for item in self.store.list_openai_image_models():
            if item["provider_model"] == provider_model:
                item["enabled"] = True
            items.append(item)
        self.store.update_openai_image_models(items)

    def test_dall_e_models_use_their_own_size_quality_and_count(self) -> None:
        self._enable("dall-e-3")
        dalle3 = workflow_for("openai-image:dall-e-3")
        properties = dalle3.option_schema["properties"]
        # DALL·E 3 没有 edits 接口，参考图保持 0。
        self.assertEqual((dalle3.min_references, dalle3.max_references), (0, 0))
        self.assertEqual(properties["count"]["maximum"], 1)
        self.assertEqual(properties["quality"]["enum"], ["standard", "hd"])
        self.assertEqual(properties["quality"]["default"], "standard")
        self.assertEqual(
            [item["value"] for item in properties["size"]["ui_options"]],
            ["1024x1024", "1792x1024", "1024x1792"],
        )
        self.assertEqual(
            [item.get("ui_ratio") for item in properties["size"]["ui_options"]],
            ["1:1", "7:4", "4:7"],
        )

        self._enable("dall-e-2")
        dalle2 = workflow_for("openai-image:dall-e-2")
        properties = dalle2.option_schema["properties"]
        self.assertNotIn("quality", properties)
        self.assertEqual(properties["count"]["maximum"], 10)
        # 三个尺寸都是 1:1，只靠像素标签区分，不强行合并成比例选项。
        self.assertEqual(
            [item.get("ui_ratio") for item in properties["size"]["ui_options"]],
            [None, None, None],
        )
        # DALL·E 2 的 edits 只接受 1 张参考图。
        self.assertEqual((dalle2.min_references, dalle2.max_references), (0, 1))

    def test_reference_limits_are_validated_per_profile(self) -> None:
        validate_references("openai-image:gpt-image-1", ["a.png", "b.png"])
        with self.assertRaises(ValueError) as context:
            validate_references("openai-image:gpt-image-1", [f"{index}.png" for index in range(17)])
        self.assertIn("16", str(context.exception))

        self._enable("dall-e-3")
        self._enable("dall-e-2")
        with self.assertRaises(ValueError):
            validate_references("openai-image:dall-e-3", ["a.png"])
        validate_references("openai-image:dall-e-2", ["a.png"])
        with self.assertRaises(ValueError):
            validate_references("openai-image:dall-e-2", ["a.png", "b.png"])


class OpenAIImageProviderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.store = JobStore(Path(self.directory.name) / "test.db")
        self.key = Fernet.generate_key().decode()
        self.service = OpenAIImageProviderService(self.store, self.key)

    def tearDown(self) -> None:
        self.directory.cleanup()

    def test_availability_requires_switch_and_key(self) -> None:
        available, reason = self.service.availability("openai-image:gpt-image-1")
        self.assertFalse(available)
        self.assertIn("尚未启用", reason or "")

        self.store.update_openai_image_settings(
            enabled=True,
            api_key_encrypted=self.service.credentials.encrypt("sk-test"),
        )
        self.assertEqual(self.service.availability("openai-image:gpt-image-1"), (True, None))

    def test_import_filters_non_image_models(self) -> None:
        fake_client = type("Client", (), {
            "list_models": lambda self: [
                "gpt-image-1", "dall-e-3", "gpt-image-1.5", "gpt-4o", "text-embedding-3-small",
            ],
        })()
        with patch.object(self.service, "client", return_value=fake_client):
            payload = self.service.fetch_platform_models()
        self.assertEqual(payload["total"], 5)
        self.assertEqual(
            [item["provider_model"] for item in payload["models"]],
            ["dall-e-3", "gpt-image-1", "gpt-image-1.5"],
        )
        self.assertEqual(
            [(item["provider_model"], item["in_catalog"]) for item in payload["models"]],
            [("dall-e-3", True), ("gpt-image-1", True), ("gpt-image-1.5", False)],
        )

        imported = self.service.import_platform_models([
            {"provider_model": "gpt-image-1", "enabled": True},
            {"provider_model": "gpt-image-1.5", "enabled": True},
        ])
        self.assertEqual(imported["skipped"], ["gpt-image-1"])
        self.assertEqual(imported["created"], ["openai-image:gpt-image-1.5"])


class OpenAIImageClientTests(unittest.TestCase):
    def test_gpt_image_returns_base64_without_response_format(self) -> None:
        session = FakeSession([FakeResponse({
            "data": [{"b64_json": base64.b64encode(PNG_BYTES).decode("ascii")}],
        })])
        client = OpenAIImageClient("https://api.openai.com/v1", "sk-test", session=session)
        images = client.generate(
            model="gpt-image-1", prompt="一只猫", size="1024x1024", quality="auto", count=1,
        )
        self.assertEqual(len(images), 1)
        self.assertEqual(images[0][0], "openai-result-1.png")
        self.assertTrue(images[0][1].startswith(b"\x89PNG"))
        method, url, kwargs = session.calls[0]
        self.assertEqual((method, url), ("POST", "https://api.openai.com/v1/images/generations"))
        self.assertEqual(kwargs["json"], {
            "model": "gpt-image-1", "prompt": "一只猫", "n": 1, "size": "1024x1024", "quality": "auto",
        })
        self.assertNotIn("sk-test", str(kwargs["json"]))

    def test_dall_e_requests_base64_and_surfaces_api_error(self) -> None:
        session = FakeSession([
            FakeResponse({"data": [{"b64_json": base64.b64encode(PNG_BYTES).decode("ascii")}]}),
            FakeResponse({"error": {"message": "Incorrect API key provided"}}, status_code=401),
        ])
        client = OpenAIImageClient("https://api.openai.com/v1", "sk-test", session=session)
        client.generate(
            model="dall-e-3", prompt="一张海报", size="1792x1024", quality="hd", count=1,
            response_format="b64_json",
        )
        self.assertEqual(session.calls[0][2]["json"]["response_format"], "b64_json")
        with self.assertRaises(OpenAIImageError) as context:
            client.generate(
                model="dall-e-3", prompt="一张海报", size="1024x1024", quality="standard", count=1,
                response_format="b64_json",
            )
        self.assertIn("Incorrect API key", str(context.exception))

    def test_references_switch_to_multipart_edits(self) -> None:
        session = FakeSession([
            FakeResponse({"data": [{"b64_json": base64.b64encode(PNG_BYTES).decode("ascii")}]}),
            FakeResponse({"data": [{"b64_json": base64.b64encode(PNG_BYTES).decode("ascii")}]}),
        ])
        client = OpenAIImageClient("https://api.openai.com/v1", "sk-test", session=session)
        client.generate(
            model="gpt-image-1", prompt="把衣服换成红色", size="1024x1024", quality="auto", count=1,
            references=[("a.png", PNG_BYTES), ("b.jpg", b"\xff\xd8\xff" + PNG_BYTES)],
        )
        method, url, kwargs = session.calls[0]
        self.assertEqual((method, url), ("POST", "https://api.openai.com/v1/images/edits"))
        self.assertNotIn("json", kwargs)
        self.assertNotIn("Content-Type", kwargs["headers"])
        self.assertEqual(kwargs["data"], {
            "model": "gpt-image-1", "prompt": "把衣服换成红色", "n": "1",
            "size": "1024x1024", "quality": "auto",
        })
        self.assertEqual([name for name, _file in kwargs["files"]], ["image[]", "image[]"])
        self.assertEqual(kwargs["files"][0][1][2], "image/png")
        self.assertEqual(kwargs["files"][1][1][2], "image/jpeg")

        # 单张参考图使用单数 image 字段。
        client.generate(
            model="gpt-image-1", prompt="改图", size="1024x1024", quality=None, count=1,
            references=[("only.webp", PNG_BYTES)],
        )
        self.assertEqual([name for name, _file in session.calls[1][2]["files"]], ["image"])

    def test_unsupported_reference_type_is_rejected(self) -> None:
        client = OpenAIImageClient("https://api.openai.com/v1", "sk-test", session=FakeSession([]))
        with self.assertRaises(OpenAIImageError) as context:
            client.generate(
                model="gpt-image-1", prompt="改图", size="1024x1024", quality=None, count=1,
                references=[("a.gif", PNG_BYTES)],
            )
        self.assertIn("PNG/JPG/WEBP", str(context.exception))

    def test_read_timeout_is_reported_as_uncertain(self) -> None:
        session = FakeSession([])
        session.post = lambda *_args, **_kwargs: (_ for _ in ()).throw(  # type: ignore[assignment]
            __import__("requests").exceptions.ReadTimeout(),
        )
        client = OpenAIImageClient("https://api.openai.com/v1", "sk-test", session=session)
        with self.assertRaises(OpenAIImageUncertainError):
            client.generate(model="gpt-image-1", prompt="猫", size="1024x1024", quality=None, count=1)


if __name__ == "__main__":
    unittest.main()
