"""JsonRpcClient pipe-write timeout and wait timeout, driven by fake child processes.

A stuck agent process used to block a flush forever while the client lock was held,
which in turn could hold runner.lock and freeze every task endpoint; these tests pin
the new bounded behaviour."""
from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from backend.app.drama.codex_client import JsonRpcClient


class JsonRpcClientCase(unittest.TestCase):
    def setUp(self):
        temporary_root = Path(__file__).resolve().parents[2] / 'tmp'
        temporary_root.mkdir(exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(prefix='codex-client-test-', dir=temporary_root)
        self.addCleanup(self.temp.cleanup)
        self.base = self.temp.name

    def client(self, script: str) -> JsonRpcClient:
        client = JsonRpcClient([sys.executable, '-I', '-c', script], self.base, subprocess.DEVNULL,
                               on_event=lambda *args: None, on_request=lambda *args: None)
        self.addCleanup(client.close)
        return client

    def test_send_times_out_when_child_never_reads_stdin(self):
        client = self.client('import time; time.sleep(30)')
        with self.assertRaises(RuntimeError) as caught:
            client.send({'method': 'x', 'params': {'blob': 'A' * (1024 * 1024)}}, timeout=0.5)
        self.assertIn('管道写入超过', str(caught.exception))
        self.assertTrue(client.disconnected.is_set())

    def test_send_after_disconnect_fails_fast(self):
        client = self.client('raise SystemExit(0)')
        self.assertTrue(client.disconnected.wait(timeout=5))
        with self.assertRaises(RuntimeError) as caught:
            client.send({'method': 'x'})
        self.assertIn('连接已断开', str(caught.exception))

    def test_wait_honours_optional_timeout(self):
        client = self.client('import time; time.sleep(30)')
        with self.assertRaises(RuntimeError) as caught:
            client.wait(timeout=0.3)
        self.assertIn('回合等待超过', str(caught.exception))

    def test_send_reaches_a_normal_child(self):
        client = self.client('import sys, time; sys.stdin.readline(); time.sleep(5)')
        client.send({'method': 'ping'})
        self.assertFalse(client.disconnected.is_set())


if __name__ == '__main__':
    unittest.main()
