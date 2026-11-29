from __future__ import annotations

import json
import socket
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch
from pathlib import Path
import sys
from urllib.request import urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from backend.dev_reloader import (
    DevReloader,
    creation_flags,
    is_python_source,
    kill_process_tree,
    restart_delay,
    snapshot_sources,
)


class DevReloaderHelperTests(unittest.TestCase):
    def test_source_entrypoint_preserves_paths_and_skips_workbench(self) -> None:
        entrypoint = Path("D:/source with spaces/漫剧管理/backend/drama_main.py")
        watch_dir = entrypoint.parent
        reloader = DevReloader("127.0.0.1", 7868, ["--data-dir", "D:/test data/漫剧"],
                               entrypoint=entrypoint, watch_dir=watch_dir)
        with patch("backend.dev_reloader.subprocess.Popen") as popen:
            popen.return_value.stdout = None
            reloader._start()
        command = popen.call_args.args[0]
        self.assertEqual(command, [sys.executable, "-X", "utf8", "-B", str(entrypoint),
                                   "--port", "7868", "--data-dir", "D:/test data/漫剧"])
        self.assertEqual(reloader.watch_dir, watch_dir)
        self.assertNotIn("backend.app.main:app", command)
        self.assertNotIn("--reload", command)

    def test_default_entrypoint_starts_local_drama_manager(self) -> None:
        from backend.dev_reloader import WATCH_DIR

        reloader = DevReloader("0.0.0.0", 7865, [])
        with patch("backend.dev_reloader.subprocess.Popen") as popen:
            popen.return_value.stdout = None
            reloader._start()
        self.assertIn(str(Path(__file__).resolve().parents[1] / "drama_main.py"), popen.call_args.args[0])
        self.assertEqual(reloader.watch_dir, WATCH_DIR)

    def test_python_source_ignores_bytecode(self) -> None:
        self.assertTrue(is_python_source(Path("backend/app/main.py")))
        self.assertFalse(is_python_source(Path("backend/app/__pycache__/main.cpython-310.pyc")))
        self.assertFalse(is_python_source(Path("backend/app/main.pyi")))
        self.assertFalse(is_python_source(Path('backend/tests/test_drama_library.py')))

    def test_snapshot_only_includes_python_sources(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "worker.py").write_text("value = 1\n", encoding="utf-8")
            cached = root / "__pycache__"
            cached.mkdir()
            (cached / "worker.cpython-310.pyc").write_bytes(b"x")
            (root / "notes.txt").write_text("ignore\n", encoding="utf-8")
            tests = root / 'tests'
            tests.mkdir()
            (tests / 'test_worker.py').write_text('value = 2\n', encoding='utf-8')
            snapshot = snapshot_sources(root)
            self.assertEqual(len(snapshot), 1)
            self.assertTrue(any(path.endswith("worker.py") for path in snapshot))

    def test_crash_delay_backs_off_and_caps(self) -> None:
        self.assertEqual(restart_delay(1), 2)
        self.assertEqual(restart_delay(3), 8)
        self.assertEqual(restart_delay(9), 10)

    def test_workspace_dir_contains_backend_app(self) -> None:
        from backend.dev_reloader import WATCH_DIR, WORKSPACE_DIR

        self.assertTrue((WORKSPACE_DIR / "backend" / "dev_reloader.py").is_file())
        self.assertEqual(WATCH_DIR, WORKSPACE_DIR / "backend")

    def test_kill_process_tree_ignores_invalid_pid(self) -> None:
        kill_process_tree(0)
        kill_process_tree(-1)

    def test_windows_child_is_detached_from_console_control(self) -> None:
        if sys.platform != "win32":
            self.assertEqual(creation_flags(), 0)
            return
        import subprocess

        flags = creation_flags()
        self.assertTrue(flags & subprocess.CREATE_NEW_PROCESS_GROUP)
        self.assertTrue(flags & subprocess.CREATE_NO_WINDOW)

    def test_reload_requires_explicit_idle_from_the_same_worker(self):
        reloader = DevReloader('127.0.0.1', 7868, [])
        reloader._child = Mock(pid=123)
        for payload, busy in [
            (b'{"pid":123,"active_work":true}', True),
            (b'{"pid":123,"active_work":false}', False),
            (b'{"pid":456,"parent_pid":123,"active_work":false}', False),
            (b'{"pid":456,"parent_pid":123,"active_work":true}', True),
            (b'{"pid":456,"active_work":false}', True),
            (b'{"pid":123}', True),
            (b'[]', True),
            (b'broken', True),
        ]:
            with self.subTest(payload=payload), patch('backend.dev_reloader.urlopen') as request:
                request.return_value.__enter__.return_value.read.return_value = payload
                self.assertEqual(reloader._backend_has_active_work(), busy)
        with patch('backend.dev_reloader.urlopen', side_effect=OSError('offline')):
            self.assertTrue(reloader._backend_has_active_work())

    def test_pending_reload_waits_without_clearing_the_change(self):
        reloader = DevReloader('127.0.0.1', 7868, [])
        reloader._child = Mock(pid=123)
        reloader._child.poll.return_value = None
        reloader._restart.set()
        with patch.object(reloader, '_backend_has_active_work', side_effect=[True, False]) as busy, \
             patch.object(reloader, '_kill') as kill, \
             patch.object(reloader._stop, 'wait', return_value=False), \
             patch('backend.dev_reloader.time.sleep'), patch('backend.dev_reloader.log') as log:
            reloader._wait_until_restart()
        self.assertEqual(busy.call_count, 2)
        kill.assert_called_once_with(wait=True)
        self.assertFalse(reloader._restart.is_set())
        self.assertTrue(any('waiting for active tasks' in str(call) for call in log.call_args_list))

    def test_real_worker_survives_source_save_until_it_is_idle(self):
        with tempfile.TemporaryDirectory(prefix='drama-reload-') as directory:
            root = Path(directory)
            state = root / 'activity.json'
            state.write_text('true', encoding='utf-8')
            entrypoint = root / 'worker.py'
            source = '''import argparse, json, os
from pathlib import Path
from http.server import BaseHTTPRequestHandler, HTTPServer
parser = argparse.ArgumentParser()
parser.add_argument('--port', type=int)
parser.add_argument('--state')
args = parser.parse_args()
class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        payload = json.dumps({'pid': os.getpid(), 'parent_pid': os.getppid(),
            'active_work': json.loads(Path(args.state).read_text())}).encode()
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.end_headers()
        self.wfile.write(payload)
    def log_message(self, *args):
        pass
HTTPServer(('127.0.0.1', args.port), Handler).serve_forever()
'''
            entrypoint.write_text(source, encoding='utf-8')
            with socket.socket() as reservation:
                reservation.bind(('127.0.0.1', 0))
                port = reservation.getsockname()[1]
            reloader = DevReloader('127.0.0.1', port, ['--state', str(state)],
                                   entrypoint=entrypoint, watch_dir=root)
            deferred = threading.Event()
            watcher = threading.Thread(target=reloader._watch_by_polling, daemon=True)
            monitor = threading.Thread(target=reloader._wait_until_restart, daemon=True)
            children = []

            def health():
                deadline = time.monotonic() + 8
                while time.monotonic() < deadline:
                    try:
                        with urlopen(f'http://127.0.0.1:{port}/api/health', timeout=.5) as reply:
                            return json.loads(reply.read())
                    except OSError:
                        time.sleep(.05)
                self.fail('Temporary worker did not become ready')

            try:
                with patch('backend.dev_reloader.log', side_effect=lambda message:
                           deferred.set() if 'waiting for active tasks' in message else None):
                    reloader._start()
                    child = reloader._child
                    children.append(child)
                    before = health()
                    watcher.start()
                    monitor.start()
                    time.sleep(.1)
                    entrypoint.write_text(source + '\n# Simulate saving a backend source file.\n', encoding='utf-8')
                    self.assertTrue(deferred.wait(8), 'Busy worker must defer a real source change')
                    self.assertIsNone(child.poll())
                    self.assertEqual(health()['pid'], before['pid'])
                    self.assertTrue(reloader._restart.is_set())
                    state.write_text('false', encoding='utf-8')
                    monitor.join(8)
                    self.assertFalse(monitor.is_alive())
                    self.assertIsNotNone(child.poll())
                    reloader._start()
                    children.append(reloader._child)
                    after = health()
                    self.assertNotEqual(after['pid'], before['pid'])
                    self.assertFalse(after['active_work'])
            finally:
                reloader.shutdown_now()
                if watcher.ident:
                    watcher.join(2)
                if monitor.ident:
                    monitor.join(2)
                for child in children:
                    child.wait(timeout=5)
                    if child.stdout:
                        child.stdout.close()



if __name__ == "__main__":
    unittest.main()
