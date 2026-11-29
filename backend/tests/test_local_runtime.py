"""Regression coverage for removing the workbench's remote runtime dependencies."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from cryptography.fernet import Fernet

from backend.app.credentials import CredentialManager
from backend.app.llm_client import OpenAICompatibleClient
from backend.app.standalone.engine import StandaloneEngine


class LocalRuntimeTests(unittest.TestCase):
    def test_existing_settings_credentials_and_unknown_tables_survive_reopen(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            key = Fernet.generate_key().decode()
            (root / "credential.key").write_text(key, encoding="utf-8")
            engine = StandaloneEngine(root, run_transcription_async=False)
            encrypted = CredentialManager(key).encrypt("existing-local-key")
            engine.store.update_llm_settings(
                enabled=True, base_url="http://127.0.0.1:9999/v1", model="existing-model",
                api_key_encrypted=encrypted, last_test_status="成功",
            )
            project = engine.create_project("已有剪辑工程")
            with engine.store.connection() as connection:
                connection.execute("CREATE TABLE historical_data (value TEXT)")
                connection.execute("INSERT INTO historical_data VALUES ('keep')")
            engine.close()

            reopened = StandaloneEngine(root, run_transcription_async=False)
            try:
                self.assertEqual(reopened.llm.api_key(), "existing-local-key")
                self.assertEqual(reopened.store.get_llm_settings()["model"], "existing-model")
                self.assertEqual(reopened.store.get_llm_settings()["last_test_status"], "成功")
                self.assertEqual(reopened.get_project(project["id"])["name"], "已有剪辑工程")
                with reopened.store.connection() as connection:
                    self.assertEqual(connection.execute("SELECT value FROM historical_data").fetchone()[0], "keep")
                self.assertEqual((root / "credential.key").read_text(encoding="utf-8"), key)
            finally:
                reopened.close()

    def test_fresh_local_database_does_not_create_workbench_provider_or_director_tables(self):
        with tempfile.TemporaryDirectory() as directory:
            engine = StandaloneEngine(directory, run_transcription_async=False)
            try:
                with engine.store.connection() as connection:
                    tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
                self.assertTrue({"ai_projects", "ai_smart_edit_documents", "llm_provider_settings"} <= tables)
                self.assertFalse({"jobs", "generation_items", "director_projects", "comfy_provider_settings",
                                  "grs_provider_settings", "qiniu_provider_settings", "vlm_provider_settings"} & tables)
            finally:
                engine.close()


class LocalTranscriptionClientTests(unittest.TestCase):
    def test_catalog_keeps_authorization_and_model_ids(self):
        session = Mock()
        session.get.return_value.status_code = 200
        session.get.return_value.json.return_value = {"data": [{"id": "local-transcription-model"}]}
        client = OpenAICompatibleClient("http://127.0.0.1:9999/v1", "local-key", session=session)
        result = client.list_model_catalog(free_only=False)
        self.assertEqual(result["models"][0]["id"], "local-transcription-model")
        self.assertEqual(session.get.call_args.args[0], "http://127.0.0.1:9999/v1/models")
        self.assertEqual(session.get.call_args.kwargs["headers"]["Authorization"], "Bearer local-key")

    def test_transcription_keeps_verbose_segments_and_upload_contract(self):
        session = Mock()
        session.post.return_value.status_code = 200
        session.post.return_value.json.return_value = {
            "text": "你好", "language": "zh", "duration": 1.25,
            "segments": [{"start": 0.25, "end": 1.25, "text": "你好"}],
        }
        with tempfile.TemporaryDirectory() as directory:
            audio = Path(directory) / "音轨.wav"
            audio.write_bytes(b"fixture-audio")
            client = OpenAICompatibleClient("http://127.0.0.1:9999/v1", "local-key", session=session)
            result = client.transcribe(audio_path=audio, model="local-asr", timeout=30)
        self.assertEqual(result["segments"][0]["text"], "你好")
        self.assertEqual(result["segments"][0]["start"], 0.25)
        self.assertEqual(result["segments"][0]["end"], 1.25)
        self.assertEqual(session.post.call_args.kwargs["data"], {"model": "local-asr", "response_format": "verbose_json"})
        self.assertEqual(session.post.call_args.kwargs["files"]["file"][0], "音轨.wav")


if __name__ == "__main__":
    unittest.main()
