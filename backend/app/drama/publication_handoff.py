"""Open the task's existing desktop chat when its external browser host is absent."""
from __future__ import annotations

import os
import subprocess
import sys
import uuid

from . import browser_host, final_review, publication


def browser_host_unavailable(task: dict) -> bool:
    return (task.get('target') == 'publish' and task.get('phase') == 'publication'
            and task.get('status') in {'blocked', 'needs_user', 'failed'}
            and task.get('stage') == 'browser_connection'
            and browser_host.browser_channel_blocked(task.get('message'))
            and task.get('settings', {}).get('agentId', task.get('agentId', 'codex')) == 'codex'
            and not task.get('manualPublication') and not task.get('sessionCleanup')
            and (task.get('publishQueue') or {}).get('state') == 'held')


def open_chat(url: str):
    if sys.platform == 'win32':
        os.startfile(url)
    else:
        subprocess.Popen(['open' if sys.platform == 'darwin' else 'xdg-open', url],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


class PublicationHandoffMixin:
    def publication_handoff(self, task_id: str):
        with self.lock:
            task = self.get(task_id)
            if task_id in self.clients or task_id in self.workers or task.get('pendingRequestCount'):
                raise FileExistsError('原执行连接仍在运行或收尾，请稍后打开桌面接管入口')
            if not browser_host_unavailable(task):
                raise ValueError('仅浏览器访问宿主不可用的 Codex 发布任务可使用桌面接管')
            try:
                session_id = str(uuid.UUID(task.get('sessionId', '')))
            except (ValueError, AttributeError, TypeError) as error:
                raise ValueError('原 Codex 会话 ID 无效，不能打开其他聊天代替发布') from error
            if session_id != task['sessionId']:
                raise ValueError('原 Codex 会话 ID 格式不匹配')
            state = publication.workflow(task)
            if publication.confirmed(state):
                raise ValueError('本版本已有真实发布终态，请刷新任务，不要再次发布')
            final_review.validate(task, state=state)
            publication.validate_ready(state, task=task)
            if publication.account_key(publication.publishing_account(state)) != publication.account_key(task['publishQueue']['account']):
                raise ValueError('原队列账号与本版工作流不一致，不能接管发布')
            holders = [other for other in self.list_tasks() if other['id'] != task_id
                       and (other.get('publishQueue') or {}).get('state') in {'held', 'running'}]
            if holders:
                raise FileExistsError('另一个发布任务仍占用日常 Chrome，请先核对原任务')
            return {'taskId': task_id, 'threadId': session_id,
                    'expectedUpdatedAt': task.get('updatedAt') or task['createdAt'],
                    'url': f'codex://threads/{session_id}',
                    'prompt': self._prompt(task, True, '') + '\n\n管理器的自动发布通道尚未接通，本次请在原聊天完成本版发布：'
                    '\n1) 沿用本会话正常的 Chrome 扩展通道单次提交本版，并按技能登记真实 creator_ui 回执；'
                    '管理器随后刷新核对，不重复提交、不改账号或合集。'
                    '\n2) 若要恢复管理器后台自动发布，取决于 Codex 桌面是否为外部执行器放行本地浏览器使用。'
                    '用 GET /api/drama/ai/settings 的 browserHost.scope 判断：absent 表示后端进程没继承浏览器访问宿主'
                    '（由桌面壳或资源管理器启动就是这种），native_plugin 表示已继承桌面的默认执行器身份，'
                    'user 表示已继承桌面用户级授权、后台可直接用本机 Chrome 完成本版发布与真实核验。'
                    '本机实测在已登录的 Codex 桌面会话终端里重启管理器后端只会得到 native_plugin 身份，'
                    '浏览器服务仍返回 Local browser use is disabled in Work settings，'
                    '且尚未确认桌面侧存在为外部执行器放行的设置入口；未接通前不要在管理器里重复启动发布回合。'
                    '\n不新建或分叉聊天、不与其他执行器进程共用或复制浏览器访问身份、不改用原生窗口绕过网址核验、'
                    '不修改用户技能或全局 Codex 配置。原管理器任务与队列保留；打开聊天本身不代表已执行或已发布。'}

    def open_publication_handoff(self, task_id: str, expected_updated_at: str, session_id: str):
        with self.lock:
            handoff = self.publication_handoff(task_id)
            if handoff['expectedUpdatedAt'] != expected_updated_at or handoff['threadId'] != session_id:
                raise FileExistsError('任务或原会话已变化，请刷新后重新核对接管指令')
            try:
                open_chat(handoff['url'])
            except OSError as error:
                raise ValueError('无法打开 Codex 桌面，请确认已安装并注册 codex:// 链接') from error
            return {'opened': True, 'threadId': session_id}
