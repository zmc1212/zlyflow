"""ACP client-side file and terminal services, scoped to one task connection."""
from __future__ import annotations

import os
import subprocess
import threading
import uuid
from pathlib import Path

from .agents import process_argv


class AcpHost:
    def __init__(self, cwd, full_access, writable_roots=(), readable_files=()):
        self.cwd = Path(cwd).resolve()
        self.full_access = full_access
        self.roots = [self.cwd, *(Path(p).resolve() for p in writable_roots)]
        self.readable = {Path(p).resolve() for p in readable_files if p}
        self.terminals = {}
        self.lock = threading.RLock()
        self.closed = False

    def path(self, value, write=False):
        path = Path(value)
        if not path.is_absolute():
            raise ValueError('ACP 文件路径必须为绝对路径')
        path = path.resolve()
        if not self.full_access and not any(path == root or root in path.parents for root in self.roots):
            if write or path not in self.readable:
                raise ValueError('文件不在本任务授权目录内')
        return path

    def handle(self, method, params):
        if method == 'fs/read_text_file':
            path = self.path(params['path'])
            if path.stat().st_size > 4 * 1024 * 1024:
                raise ValueError('文本文件超过 4 MiB，请通过 Agent 自带工具读取')
            lines = path.read_text(encoding='utf-8').splitlines(keepends=True)
            start = max(0, int(params.get('line', 1)) - 1)
            limit = max(0, int(params.get('limit', len(lines))))
            return {'content': ''.join(lines[start:start + limit])}
        if method == 'fs/write_text_file':
            path = self.path(params['path'], write=True)
            content = params['content']
            if not isinstance(content, str) or len(content.encode('utf-8')) > 4 * 1024 * 1024:
                raise ValueError('写入内容超过 4 MiB 或不是文本')
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding='utf-8')
            return {}
        if not method.startswith('terminal/') or not self.full_access:
            raise ValueError('当前连接未提供此客户端能力')
        if method == 'terminal/create':
            return self.create(params)
        with self.lock:
            entry = self.terminals.get(params.get('terminalId'))
        if entry is None:
            raise ValueError('终端不存在或已释放')
        process = entry['process']
        if method == 'terminal/wait_for_exit':
            code = process.wait()
            entry['reader'].join(timeout=2)
            return {'exitCode': code}
        if method in {'terminal/kill', 'terminal/release'}:
            self.kill(process)
            if method == 'terminal/release':
                with self.lock:
                    self.terminals.pop(params['terminalId'], None)
                entry['reader'].join(timeout=2)
            return {}
        if method == 'terminal/output':
            with self.lock:
                result = {'output': bytes(entry['output']).decode('utf-8', errors='replace'),
                          'truncated': entry['truncated']}
            if process.poll() is not None:
                result['exitStatus'] = {'exitCode': process.returncode}
            return result
        raise ValueError('不支持的终端方法')

    def create(self, params):
        limit = max(1, min(int(params.get('outputByteLimit', 1024 * 1024)), 4 * 1024 * 1024))
        env = os.environ.copy()
        for item in params.get('env') or []:
            env[item['name']] = item['value']
        cwd = self.path(params.get('cwd') or str(self.cwd))
        with self.lock:
            if self.closed or len(self.terminals) >= 16:
                raise ValueError('终端连接已关闭或已达到 16 个终端上限')
            process = subprocess.Popen(process_argv(params['command'], params.get('args') or []), cwd=str(cwd),
                                       env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                       stderr=subprocess.STDOUT, shell=False,
                                       creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            identifier = uuid.uuid4().hex
            entry = {'process': process, 'output': bytearray(), 'truncated': False}
            def read():
                try:
                    while chunk := process.stdout.read1(8192):
                        with self.lock:
                            entry['output'].extend(chunk)
                            if len(entry['output']) > limit:
                                del entry['output'][:-limit]
                                # Drop continuation bytes at the retained boundary.
                                while entry['output'] and entry['output'][0] & 0xC0 == 0x80:
                                    del entry['output'][0]
                                entry['truncated'] = True
                finally:
                    process.stdout.close()
            entry['reader'] = threading.Thread(target=read, daemon=True, name='drama-acp-terminal')
            self.terminals[identifier] = entry
            entry['reader'].start()
            return {'terminalId': identifier}

    @staticmethod
    def kill(process):
        if process.poll() is None:
            if os.name == 'nt':
                taskkill = str(Path(os.environ.get('SystemRoot', 'C:/Windows')) / 'System32/taskkill.exe')
                subprocess.run([taskkill, '/PID', str(process.pid), '/T', '/F'], stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, timeout=8, creationflags=subprocess.CREATE_NO_WINDOW)
            else:
                process.terminate()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=3)

    def close(self):
        with self.lock:
            self.closed = True
            entries = list(self.terminals.values())
            self.terminals.clear()
        for entry in entries:
            self.kill(entry['process'])
            entry['reader'].join(timeout=2)
