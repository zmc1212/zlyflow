"""Small bidirectional stdio client for the locally installed Codex app-server."""
from __future__ import annotations

import json
import subprocess
import threading
from typing import Callable


class CodexClient:
    def __init__(self, argv: list[str], cwd: str, stderr, on_event: Callable, on_request: Callable):
        self.on_event, self.on_request = on_event, on_request
        self.lock = threading.RLock()
        self.sequence = 0
        self.pending: dict[str, dict] = {}
        self.finished = threading.Event()
        self.disconnected = threading.Event()
        self.turn = None
        self.thread_id = None
        self.error = None
        self.process = subprocess.Popen(argv, cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=stderr, encoding='utf-8', errors='replace', bufsize=1,
                                        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0), shell=False)
        self.reader = threading.Thread(target=self._read, name='drama-codex-rpc', daemon=True)
        self.reader.start()

    def send(self, message: dict):
        with self.lock:
            if self.disconnected.is_set():
                raise RuntimeError('Codex 连接已断开，请核对结果后继续原会话')
            self.process.stdin.write(json.dumps(message, ensure_ascii=False) + '\n')
            self.process.stdin.flush()

    def request(self, method: str, params: dict, timeout: float = 120):
        with self.lock:
            self.sequence += 1
            request_id = f'drama-{self.sequence}'
            waiter = {'event': threading.Event()}
            self.pending[request_id] = waiter
        try:
            self.send({'id': request_id, 'method': method, 'params': params})
            if not waiter['event'].wait(timeout):
                raise RuntimeError(f'Codex 接口响应超时：{method}')
            if waiter.get('error'):
                error = waiter['error']
                raise RuntimeError(error.get('message', str(error)) if isinstance(error, dict) else str(error))
            return waiter.get('result') or {}
        finally:
            with self.lock:
                self.pending.pop(request_id, None)

    def respond(self, request_id, result: dict):
        self.send({'id': request_id, 'result': result})

    def reject_unsupported(self, request_id):
        self.send({'id': request_id, 'error': {'code': -32601, 'message': '客户端暂不支持此交互，请在 Codex 中完成相应设置。'}})

    def _read(self):
        try:
            for line in self.process.stdout:
                try:
                    message = json.loads(line)
                except ValueError:
                    continue
                if 'id' in message and 'method' not in message:
                    with self.lock:
                        waiter = self.pending.get(message['id'])
                        if waiter is not None:
                            waiter.update(result=message.get('result'), error=message.get('error'))
                            waiter['event'].set()
                    continue
                if 'method' not in message:
                    continue
                if 'id' in message:
                    self.on_request(message)
                else:
                    method, params = message['method'], message.get('params') or {}
                    self.on_event(method, params)
                    if method == 'turn/completed' and (not self.thread_id or params.get('threadId') in {None, self.thread_id}):
                        self.turn = params.get('turn') or {}
                        self.finished.set()
        except Exception as error:
            self.error = str(error)
        finally:
            self.disconnected.set()
            with self.lock:
                for waiter in self.pending.values():
                    waiter['error'] = {'message': self.error or 'Codex 连接已关闭'}
                    waiter['event'].set()
            self.finished.set()

    def wait(self):
        self.finished.wait()
        if self.turn is None:
            raise RuntimeError(self.error or 'Codex 在回合结束前断开；已执行的操作需先核对，不能自动重跑。')
        return self.turn

    def close(self):
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=5)
        self.reader.join(timeout=2)
        self.process.stdin.close()
        self.process.stdout.close()
