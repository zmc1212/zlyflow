"""Small bidirectional stdio client for the locally installed Codex app-server."""
from __future__ import annotations

import json
import re
import subprocess
import threading
from typing import Callable


class CodexSessionBusyError(RuntimeError):
    """A different Codex connection still owns this persistent session."""


class CodexSessionArchivedError(RuntimeError):
    """Resume was rejected because this specific persistent session is archived."""
    def __init__(self, message: str, session_id: str):
        super().__init__(message)
        self.session_id = session_id


def is_session_busy(message: str):
    return 'already has an active writer' in message.lower()


class JsonRpcClient:
    """Shared newline-delimited JSON-RPC transport; execution belongs to adapters."""
    name = 'Agent'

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

    def send(self, message: dict, timeout: float = 10):
        payload = json.dumps(message, ensure_ascii=False) + '\n'
        with self.lock:
            if self.disconnected.is_set():
                raise RuntimeError(f'{self.name} 连接已断开，请核对结果后继续原会话')
            stdin = self.process.stdin
            failures: list[BaseException] = []

            def write():
                try:
                    stdin.write(payload)
                    stdin.flush()
                except BaseException as exc:  # surfaced on the caller's thread below
                    failures.append(exc)

            # A child that stopped reading would block flush forever while we hold this
            # lock; bound the write so one stuck agent cannot stall every caller.
            writer = threading.Thread(target=write, name=f'{self.name}-stdin', daemon=True)
            writer.start()
            writer.join(timeout)
            if writer.is_alive():
                self.disconnected.set()
                raise RuntimeError(f'{self.name} 管道写入超过 {timeout:.0f} 秒未完成，子进程可能已无响应；请停止任务后重试')
            if failures:
                raise failures[0]

    def request(self, method: str, params: dict, timeout: float = 120):
        with self.lock:
            self.sequence += 1
            request_id = f'drama-{self.sequence}'
            waiter = {'event': threading.Event()}
            self.pending[request_id] = waiter
        try:
            self.send({'id': request_id, 'method': method, 'params': params})
            if not waiter['event'].wait(timeout):
                raise RuntimeError(f'{self.name} 接口响应超时：{method}')
            if waiter.get('error'):
                error = waiter['error']
                message = str(error.get('message', error) if isinstance(error, dict) else error)
                if self.name == 'Codex' and is_session_busy(message):
                    raise CodexSessionBusyError(message)
                archived = re.search(r'\b(?:session|thread)\s+([a-zA-Z0-9_-]+)\s+is archived\b', message, re.I)
                if self.name == 'Codex' and archived:
                    raise CodexSessionArchivedError(message, archived.group(1))
                raise RuntimeError(message)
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
                    if not waiter['event'].is_set():
                        waiter['error'] = {'message': self.error or f'{self.name} 连接已关闭'}
                        waiter['event'].set()
            self.finished.set()

    def wait(self, timeout: float | None = None):
        if not self.finished.wait(timeout):
            raise RuntimeError(f'{self.name} 回合等待超过 {timeout:.0f} 秒；已执行的操作需先核对，不能自动重跑。')
        if self.turn is None:
            raise RuntimeError(self.error or f'{self.name} 在回合结束前断开；已执行的操作需先核对，不能自动重跑。')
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

    def interrupt(self):
        if self.process.poll() is None:
            self.process.terminate()


class CodexClient(JsonRpcClient):
    name = 'Codex'

    def initialize(self):
        result = self.request('initialize', {
            'clientInfo': {'name': 'zly_drama_manager', 'title': 'ZLY 漫剧管理', 'version': '1.0.2'},
            'capabilities': {'experimentalApi': True, 'mcpServerOpenaiFormElicitation': True}})
        self.send({'method': 'initialized', 'params': {}})
        return result

    def open_session(self, parameters, resume=False):
        return self.request('thread/resume' if resume else 'thread/start', parameters)

    def start_turn(self, parameters):
        return self.request('turn/start', parameters)

    def close(self):
        if self.thread_id and self.turn is not None and not self.disconnected.is_set():
            try:
                self.request('thread/unsubscribe', {'threadId': self.thread_id}, timeout=3)
            except (RuntimeError, OSError):
                pass
        super().close()
