from __future__ import annotations

import csv
import json
import tempfile
import unittest
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from backend.app.styling_assets import build_posewear_catalog, register_styling_asset_routes, resolve_styling_asset


def write_csv(path: Path, headers: list[str], rows: list[dict[str, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=headers)
        writer.writeheader()
        writer.writerows(rows)


def touch(root: Path, relative: str) -> None:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"RIFF0000WEBP")


class StylingCatalogTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        touch(self.root, "posewear-costume/i/spring/SPR-0001.webp")
        touch(self.root, "posewear-costume/t/spring/SPR-0001.webp")
        write_csv(
            self.root / "posewear-costume" / "catalog.csv",
            ["id", "category", "category_en", "title", "zh_prompt", "en_prompt", "keywords",
             "file_t", "file_m", "file_i", "file_o"],
            [{
                "id": "SPR-0001", "category": "春季", "category_en": "spring", "title": "大衣 + 短裙",
                "zh_prompt": "外穿大衣，下身配短裙。", "en_prompt": "coat with a mini skirt",
                "keywords": "coat skirt", "file_t": "t/spring/SPR-0001.webp", "file_m": "m/spring/SPR-0001.webp",
                "file_i": "i/spring/SPR-0001.webp", "file_o": "o/spring/SPR-0001.png",
            }],
        )
        for library, suffix in (("posewear-poses", "webp"), ("posewear-depth", "png")):
            touch(self.root, f"{library}/i/全身/站姿/P001_正面.{suffix}")
            touch(self.root, f"{library}/t/全身/站姿/P001_正面.{suffix}")
            write_csv(
                self.root / library / "catalog.csv",
                ["id", "no", "line", "cat", "angle_zh", "angle_en", "title", "zh", "en", "file_t", "file_i"],
                [{
                    "id": "full_single_P001", "no": "P001", "line": "全身·标准", "cat": "站姿",
                    "angle_zh": "正面", "angle_en": "front view", "title": "",
                    "zh": "自然站姿", "en": "natural standing pose",
                    "file_t": f"t/全身/站姿/P001_正面.{suffix}", "file_i": f"i/全身/站姿/P001_正面.{suffix}",
                }],
            )
        touch(self.root, "posewear-portraits/i/正脸/短发/F001.webp")
        touch(self.root, "posewear-portraits/t/正脸/短发/F001.webp")
        write_csv(
            self.root / "posewear-portraits" / "catalog.csv",
            ["library", "id", "no", "line", "cat", "angle_zh", "angle_en", "title", "zh", "en",
             "keywords", "adult", "file_t", "file_m", "file_i", "file_o"],
            [{
                "library": "portraits", "id": "F001", "no": "F001", "line": "", "cat": "", "angle_zh": "",
                "angle_en": "", "title": "短发 · 正脸", "zh": "短发正面肖像。", "en": "short hair portrait",
                "keywords": "", "adult": "0", "file_t": "t/正脸/短发/F001.webp",
                "file_m": "m/正脸/短发/F001.webp", "file_i": "i/正脸/短发/F001.webp", "file_o": "",
            }],
        )

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_builds_roles_prompts_and_merged_pose_variants(self) -> None:
        entries = build_posewear_catalog(self.root)
        by_role = {}
        for entry in entries:
            by_role.setdefault(entry["role"], []).append(entry)
        self.assertEqual(len(by_role["garment"]), 1)
        self.assertEqual(len(by_role["person"]), 1)
        self.assertEqual(len(by_role["pose"]), 1)
        garment = by_role["garment"][0]
        self.assertEqual(garment["promptZh"], "外穿大衣，下身配短裙。")
        self.assertEqual(garment["category"], "春季")
        self.assertEqual(garment["variants"][0]["image"], "/api/styling/assets/posewear-costume/i/spring/SPR-0001.webp")
        pose = by_role["pose"][0]
        self.assertEqual(len(pose["variants"]), 2)
        self.assertEqual({variant["representation"] for variant in pose["variants"]}, {"line", "depth"})
        self.assertEqual({variant["poseGroup"] for variant in pose["variants"]}, {f"{pose['id']}:正面"})
        portrait = by_role["person"][0]
        self.assertEqual(portrait["category"], "正脸 / 短发")
        self.assertEqual(portrait["title"], "短发 · 正脸")

    def test_asset_resolution_blocks_traversal_and_unknown_libraries(self) -> None:
        resolved = resolve_styling_asset(self.root, "posewear-costume", "i/spring/SPR-0001.webp")
        self.assertTrue(resolved.is_file())
        for library, relative in (
            ("posewear-costume", "../catalog.csv"),
            ("posewear-costume", "i/spring/SPR-0001.txt"),
            ("unknown", "i/spring/SPR-0001.webp"),
        ):
            with self.assertRaises(HTTPException) as raised:
                resolve_styling_asset(self.root, library, relative)
            self.assertEqual(raised.exception.status_code, 404)

    def test_routes_serve_catalog_and_image_with_image_content_type(self) -> None:
        app = FastAPI()
        register_styling_asset_routes(app, current_user=lambda: {"id": "user"}, root=self.root)
        client = TestClient(app)
        catalog = client.get("/api/styling/catalog")
        self.assertEqual(catalog.status_code, 200)
        self.assertEqual(catalog.json()["count"], 3)
        image = client.get("/api/styling/assets/posewear-costume/i/spring/SPR-0001.webp")
        self.assertEqual(image.status_code, 200)
        self.assertEqual(image.headers["content-type"], "image/webp")
        self.assertEqual(client.get("/api/styling/assets/posewear-costume/../catalog.csv").status_code, 404)

    def test_catalog_reports_root_and_etag_revalidation(self) -> None:
        app = FastAPI()
        register_styling_asset_routes(app, current_user=lambda: {"id": "user"}, root=self.root)
        client = TestClient(app)
        first = client.get("/api/styling/catalog")
        self.assertEqual(first.status_code, 200)
        data = first.json()
        self.assertTrue(data["available"])
        self.assertEqual(data["root"], str(self.root))
        etag = first.headers["etag"]
        self.assertEqual(first.headers["cache-control"], "private, no-cache")
        second = client.get("/api/styling/catalog", headers={"If-None-Match": etag})
        self.assertEqual(second.status_code, 304)
        self.assertEqual(second.headers.get("etag"), etag)
        self.assertFalse(second.content)
        modified = client.get("/api/styling/catalog", headers={"If-None-Match": '"stale-etag"'})
        self.assertEqual(modified.status_code, 200)

    def test_catalog_marks_directory_missing_for_guidance(self) -> None:
        app = FastAPI()
        register_styling_asset_routes(app, current_user=lambda: {"id": "user"}, root=self.root / "not-exists")
        client = TestClient(app)
        response = client.get("/api/styling/catalog")
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertFalse(data["available"])
        self.assertEqual(data["count"], 0)
        self.assertEqual(data["entries"], [])
        self.assertTrue(data["root"].endswith("not-exists"))

    def test_zly_uses_rendered_views_and_prompts_without_changing_the_legacy_catalog(self) -> None:
        base = self.root / "zly-styling-library"
        variants = [
            {
                "job_id": f"zly-{kind}-v001", "image": f"images/{kind}/P1.{suffix}",
                "thumbnail": f"thumbnails/{kind}/P1.webp",
                "view": "斜侧", "view_en": "three-quarter", "representation": kind,
            }
            for kind, suffix in (("line", "webp"), ("depth", "png"), ("unavailable", "png"))
        ]
        for view in variants[:2]:
            touch(base, view["image"])
            touch(base, view["thumbnail"])
        (base / "catalog.json").write_text(json.dumps({"entries": [{
            "asset_id": "ZLY-POSE-P1", "title": "坐姿", "role": "pose", "category": "坐姿 / 全身·标准",
            "collection": "姿势线稿", "prompt_zh": "参考图中的肢体位置", "prompt_en": "Match the pose",
            "variants": variants,
        }]}), encoding="utf-8")
        (base / "generation-plan.jsonl").write_text(
            "\n".join(json.dumps({
                "job_id": view["job_id"], "asset_id": "ZLY-POSE-P1", "image": view["image"],
                "source_prompt_zh": f'{view["representation"]} 的参考描述',
                "source_prompt_en": f'{view["representation"]} pose',
                "generation_prompt": f'独立生成 {view["representation"]} 的提示词',
            }) for view in variants),
            encoding="utf-8",
        )

        app = FastAPI()
        register_styling_asset_routes(app, current_user=lambda: {"id": "user"}, root=self.root)
        client = TestClient(app)
        old = client.get("/api/styling/catalog")
        self.assertEqual(old.json()["source"], "PoseWear")
        new = client.get("/api/styling/catalog?source=zly", headers={"If-None-Match": old.headers["etag"]})
        self.assertEqual(new.status_code, 200)
        self.assertEqual(new.json()["variantCount"], 2)
        item, = new.json()["entries"]
        self.assertEqual(item["category"], "全身·标准 / 坐姿")
        line, depth = item["variants"]
        self.assertEqual(line["poseGroup"], depth["poseGroup"])
        self.assertEqual(line["promptZh"], "line 的参考描述。参考图中的肢体位置")
        self.assertEqual(depth["promptEn"], "depth pose. Match the pose")
        self.assertEqual(client.get(depth["image"]).headers["content-type"], "image/png")
        self.assertEqual(client.get(line["thumbnail"]).headers["content-type"], "image/webp")
        self.assertEqual(client.get("/api/styling/prompts/zly/zly-line-v001").json(), {"prompt": "独立生成 line 的提示词"})
        self.assertEqual(client.get("/api/styling/prompts/zly/zly-unavailable-v001").status_code, 404)
        self.assertEqual(client.get("/api/styling/catalog?source=zly", headers={"If-None-Match": new.headers["etag"]}).status_code, 304)
        self.assertEqual(client.get("/api/styling/catalog?source=posewear").json()["count"], old.json()["count"])
        self.assertEqual(client.get("/api/styling/assets/zly-styling-library/catalog.json").status_code, 404)


if __name__ == "__main__":
    unittest.main()
