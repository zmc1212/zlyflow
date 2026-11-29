"""Agent-scoped model discovery. Catalogs never change user configuration."""
from __future__ import annotations

import re
import subprocess
import time
from pathlib import Path

from .codex_client import CodexClient
from .agents import AGENTS, require_agent, process_argv, validate_connection


def codex_models(executable: str, cwd: str):
    if not executable or not Path(executable).is_file():
        raise ValueError('请先指定有效的 Codex 程序路径')
    client = CodexClient([executable, 'app-server'], cwd, subprocess.DEVNULL,
                         lambda *_: None, lambda request: client.reject_unsupported(request['id']))
    deadline = time.monotonic() + 25

    def request(method, params):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise RuntimeError('读取模型目录超时，请稍后刷新')
        return client.request(method, params, timeout=remaining)

    try:
        request('initialize', {'clientInfo': {'name': 'zly_drama_manager', 'title': 'ZLY 漫剧管理', 'version': '1.0.2'}})
        client.send({'method': 'initialized', 'params': {}})
        models, seen, cursors, cursor = [], set(), set(), None
        while True:
            params = {'limit': 100, 'includeHidden': False}
            if cursor:
                params['cursor'] = cursor
            page = request('model/list', params)
            if not isinstance(page.get('data'), list):
                raise RuntimeError('执行器返回的模型目录格式无效')
            for item in page['data']:
                if not isinstance(item, dict) or item.get('hidden'):
                    continue
                identifier = item.get('model') or item.get('id')
                if not isinstance(identifier, str) or not identifier.strip() or len(identifier) > 255 or identifier in seen:
                    continue
                seen.add(identifier)
                models.append({'id': identifier, 'name': item.get('displayName') or identifier,
                               'description': str(item.get('description') or '')[:1000],
                               'isDefault': item.get('isDefault') is True})
            cursor = page.get('nextCursor')
            if not cursor:
                break
            if not isinstance(cursor, str) or cursor in cursors:
                raise RuntimeError('执行器返回了重复或无效的模型分页游标')
            cursors.add(cursor)
        return {'models': models}
    finally:
        client.close()


# CodeBuddy builds this list into its dynamic --help output. Reading --help
# starts no ACP session, runs no prompt and changes no CLI configuration.
HELP_MODELS = re.compile(r'Currently supported:\s*\(([^)]*)\)')


def codebuddy_models(executable: str, cwd: str):
    if not executable or not Path(executable).is_file():
        raise ValueError('请先指定有效的 CodeBuddy 程序路径')
    try:
        completed = subprocess.run(process_argv(executable, ['--help']), cwd=cwd, stdin=subprocess.DEVNULL,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=25)
    except subprocess.TimeoutExpired as error:
        raise RuntimeError('读取模型目录超时，请稍后刷新') from error
    output = (completed.stdout or b'') + b'\n' + (completed.stderr or b'')
    match = HELP_MODELS.search(output.decode('utf-8', 'replace'))
    if not match:
        raise RuntimeError('CodeBuddy CLI 帮助中没有支持的模型列表')
    models, seen = [], set()
    for token in match.group(1).split(','):
        identifier = token.strip()
        if (not identifier or identifier in seen or len(identifier) > 255
                or any(ord(character) < 32 for character in identifier)):
            continue
        seen.add(identifier)
        models.append({'id': identifier, 'name': identifier, 'description': '', 'isDefault': False})
    if not models:
        raise RuntimeError('CodeBuddy CLI 帮助中没有可用的模型')
    return {'models': models,
            'notice': '模型列表只读读取自 CodeBuddy CLI 的 --help；实际可用性以 CodeBuddy 账号为准。'}


# Adding an executor requires its own catalog loader and task transport integration.
# Model IDs are opaque and belong to one agent; no OpenAI model names live here.
CATALOG_LOADERS = {'codex': codex_models, 'codebuddy': codebuddy_models}


def validate_model(model: str):
    model = model.strip()
    if len(model) > 255 or any(ord(character) < 32 for character in model):
        raise ValueError('模型 ID 不能超过 255 字符或包含控制字符')
    return model


def load_models(agent_id: str, executable: str, cwd: str, args=None):
    require_agent(agent_id)
    try:
        if agent_id in CATALOG_LOADERS:
            return {'agentId': agent_id, **CATALOG_LOADERS[agent_id](executable, cwd)}
        if AGENTS[agent_id].get('transport') == 'acp':
            from .acp_client import AcpClient
            executable, args = validate_connection(executable, AGENTS[agent_id]['args'] if args is None else args)
            if not executable:
                raise ValueError('请先指定有效的 Agent 程序路径')
            client = AcpClient(process_argv(executable, args), cwd, subprocess.DEVNULL,
                               lambda *_: None, lambda *_: None, full_access=False)
            try:
                initialized = client.initialize()
                return {'agentId': agent_id, 'models': [], 'connectionVerified': True,
                        'agentInfo': initialized.get('agentInfo') or {},
                        'capabilities': client.capabilities,
                        'notice': 'ACP 连接成功。模型目录由 Agent 在建立任务会话后提供；可留空沿用配置。'}
            finally:
                client.close()
        raise ValueError('该 AI 执行器尚未接入只读模型目录')
    except (RuntimeError, OSError) as error:
        raise ValueError(f'无法读取 {AGENTS[agent_id]["name"]} 模型目录：{error}') from error
