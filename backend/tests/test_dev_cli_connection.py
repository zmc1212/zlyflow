import json
import os
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


CLI = os.environ.get("ZLY_TEST_EDIT_CLI")


class HealthServer:
    def __init__(self, data_dir):
        self.health = {
            "status": "ok",
            "app": "ZLY 智能剪辑",
            "product": "ZLY 漫剧管理",
            "version": "1.0.2",
            "data_dir": str(data_dir),
            "pid": os.getpid(),
            "parent_pid": os.getpid(),
            "ffmpeg": True,
        }
        health = self.health

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path != "/api/health":
                    self.send_error(404)
                    return
                body = json.dumps(health, ensure_ascii=False).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    @property
    def port(self):
        return self.server.server_address[1]

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()


@unittest.skipUnless(CLI and Path(CLI).is_file(), "set ZLY_TEST_EDIT_CLI to the built zly-edit executable")
class DevelopmentCliConnectionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self.temp.name)
        self.server = HealthServer(self.data_dir)
        self.environment = os.environ.copy()
        self.environment.update({
            "ZLY_DRAMA_DATA_DIR": str(self.data_dir),
            "ZLY_DRAMA_API_PORT": str(self.server.port),
        })

    def tearDown(self):
        self.server.close()
        self.temp.cleanup()

    def cli(self, *arguments, environment=None):
        return subprocess.run(
            [CLI, "--data-dir", str(self.data_dir), "--json", *arguments],
            env=environment or self.environment,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=15,
        )

    def info(self):
        return json.loads((self.data_dir / "daemon.json").read_text(encoding="utf-8"))

    def test_development_health_uses_same_engine_and_refreshes_pid(self):
        first = self.cli("--no-start", "health")
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(json.loads(first.stdout)["pid"], self.server.health["pid"])
        self.assertEqual(self.info()["development_supervisor_pid"], os.getpid())
        self.server.health["pid"] += 1
        second = self.cli("health")
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(self.info()["pid"], self.server.health["pid"])

    def test_existing_development_info_works_without_environment(self):
        self.assertEqual(self.cli("health").returncode, 0)
        environment = self.environment.copy()
        environment.pop("ZLY_DRAMA_API_PORT")
        environment.pop("ZLY_DRAMA_DATA_DIR")
        result = self.cli("--no-start", "health", environment=environment)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_different_version_or_data_directory_is_rejected(self):
        self.server.health["version"] = "1.0.1"
        self.assertNotEqual(self.cli("health").returncode, 0)
        self.assertFalse((self.data_dir / "daemon.json").exists())
        self.server.health["version"] = "1.0.2"
        with tempfile.TemporaryDirectory() as other:
            self.server.health["data_dir"] = other
            self.assertNotEqual(self.cli("health").returncode, 0)
        self.assertFalse((self.data_dir / "daemon.json").exists())

    def test_live_other_engine_is_not_overwritten(self):
        other = HealthServer(self.data_dir)
        try:
            existing = {
                "port": other.port,
                "pid": os.getpid(),
                "version": "1.0.2",
                "data_dir": str(self.data_dir),
                "started_at": 1,
            }
            (self.data_dir / "daemon.json").write_text(json.dumps(existing), encoding="utf-8")
            self.assertNotEqual(self.cli("health").returncode, 0)
            self.assertEqual(self.info(), existing)
        finally:
            other.close()

    def test_restarted_development_backend_can_replace_stale_info(self):
        previous = {
            "port": self.server.port,
            "pid": 4294967295,
            "version": "1.0.2",
            "data_dir": str(self.data_dir),
            "started_at": 1,
            "development_supervisor_pid": 4294967295,
        }
        (self.data_dir / "daemon.json").write_text(json.dumps(previous), encoding="utf-8")
        result = self.cli("health")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.info()["development_supervisor_pid"], os.getpid())

    def test_cli_cannot_stop_live_development_backend(self):
        self.assertEqual(self.cli("health").returncode, 0)
        result = self.cli("daemon", "stop", "--force")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.info()["port"], self.server.port)


if __name__ == "__main__":
    unittest.main()
