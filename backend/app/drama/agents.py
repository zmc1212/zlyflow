"""Agent registrations and per-agent connection settings. No global config writes."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path


AGENTS = {
    'codex': {'id': 'codex', 'name': 'Codex', 'transport': 'app-server', 'commands': ['codex'], 'args': ['app-server']},
    'qoder': {'id': 'qoder', 'name': 'Qoder CLI', 'transport': 'acp', 'commands': ['qoder', 'qodercli'], 'args': ['--acp']},
    'codebuddy': {'id': 'codebuddy', 'name': 'CodeBuddy Code（腾讯 CLI）', 'transport': 'acp', 'commands': ['codebuddy'], 'args': ['--acp']},
    'acp': {'id': 'acp', 'name': '自定义 ACP Agent', 'transport': 'acp', 'commands': [], 'args': []},
}


def require_agent(agent_id):
    if agent_id not in AGENTS:
        raise ValueError('该 AI 执行器尚未接入，请选择已支持的执行器')
    return agent_id


def _cli_fallbacks(agent_id):
    """Install locations that are not always on a GUI process PATH."""
    if agent_id != 'codex':
        return []
    home = Path.home()
    if sys.platform == 'win32':
        local = Path(os.environ.get('LOCALAPPDATA') or home / 'AppData/Local')
        return [local / 'Programs/OpenAI/Codex/bin/codex.exe']
    return [home / '.codex/bin/codex']


def discover(agent_id):
    definition = AGENTS[require_agent(agent_id)]
    for command in definition.get('commands', []):
        for name in (command + '.exe', command + '.cmd', command):
            found = shutil.which(name)
            if found:
                return found
    for path in _cli_fallbacks(agent_id):
        if path.is_file():
            return str(path)
    return ''


def profiles(config):
    saved = config.get('agentConfigs') or {}
    result = {}
    for agent_id, definition in AGENTS.items():
        entry = saved.get(agent_id) or {}
        legacy = config.get('codexExe', '') if agent_id == 'codex' else ''
        result[agent_id] = {
            'executable': entry.get('executable') or legacy or discover(agent_id),
            'args': entry.get('args', definition.get('args', [])),
            'model': entry.get('model', config.get('model', '') if agent_id == config.get('agentId', 'codex') else ''),
        }
    return result


def validate_connection(executable, args, *, check_exists=True):
    if not isinstance(executable, str) or len(executable) > 4096 or any(ord(c) < 32 for c in executable):
        raise ValueError('Agent 程序路径无效')
    if check_exists and executable and not Path(executable).is_file():
        raise ValueError('Agent 程序文件不存在')
    if not isinstance(args, list) or len(args) > 64 or any(
            not isinstance(arg, str) or len(arg) > 4096 or any(ord(c) < 32 for c in arg) for arg in args):
        raise ValueError('启动参数须为最多 64 个字符串，不得包含控制字符')
    return executable.strip(), list(args)


def process_argv(executable, args):
    """Npm's Windows shims need cmd; prompts never enter this command line."""
    argv = [executable, *args]
    if os.name == 'nt' and Path(executable).suffix.lower() in {'.cmd', '.bat'}:
        # cmd expands these characters even inside quoted args. Fail closed.
        if any(re.search(r'[%!^&|<>\r\n"]', value) for value in argv):
            raise ValueError('Windows .cmd 启动路径和参数不能包含引号或 shell 控制字符；请改用直接可执行文件')
        command = ' '.join('"' + value + '"' for value in argv)
        # Popen(list) applies C-runtime quoting, which corrupts cmd's nested
        # quotes. Pass this validated cmd command line verbatim to CreateProcess.
        prefix = subprocess.list2cmdline([os.environ.get('COMSPEC', 'cmd.exe'), '/d', '/s', '/c'])
        return prefix + ' "' + command + '"'
    return argv


def task_connection(settings):
    agent_id = require_agent(settings.get('agentId', 'codex'))
    executable = settings.get('agentExe') or (settings.get('codexExe') if agent_id == 'codex' else '')
    executable, args = validate_connection(executable or '', settings.get('agentArgs', AGENTS[agent_id]['args']))
    if not executable:
        raise ValueError('请先配置当前 Agent 的程序路径')
    return process_argv(executable, args)
