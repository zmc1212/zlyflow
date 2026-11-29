"""ACP v1 adapter for locally installed agents. Never creates replacement sessions."""
from __future__ import annotations

import json
import threading

from .acp_host import AcpHost
from .codex_client import JsonRpcClient


class AcpClient(JsonRpcClient):
    name = 'ACP Agent'

    def __init__(self, argv, cwd, stderr, on_event, on_request, *, full_access=True,
                 writable_roots=(), readable_files=()):
        self.capabilities = {}
        self.permission_requests = {}
        self.agent_event, self.agent_request = on_event, on_request
        self.host = AcpHost(cwd, full_access, writable_roots, readable_files)
        self.text = ''
        self.replaying = False
        self.session_state = {}
        self.prompt_worker = None
        super().__init__(argv, cwd, stderr, self._notification, self._incoming)

    def send(self, message):
        super().send({'jsonrpc': '2.0', **message})

    def initialize(self):
        response = self.request('initialize', {
            'protocolVersion': 1,
            'clientCapabilities': {'fs': {'readTextFile': True, 'writeTextFile': True},
                                   'terminal': self.host.full_access},
            'clientInfo': {'name': 'zly_drama_manager', 'title': 'ZLY 漫剧管理', 'version': '1.0.2'}})
        if response.get('protocolVersion') != 1:
            raise RuntimeError('当前 Agent 未协商到受支持的 ACP v1 协议')
        self.capabilities = response.get('agentCapabilities') or {}
        return response

    def open_session(self, parameters, resume=False):
        params = {'cwd': parameters['cwd'], 'mcpServers': []}
        if resume:
            self.thread_id = parameters['threadId']
            params['sessionId'] = self.thread_id
            if self.supports_resume():
                method = 'session/resume'
            elif self.capabilities.get('loadSession') is True:
                method = 'session/load'
            else:
                raise RuntimeError('此 Agent 未提供原会话续跑能力，已保留原会话；不会另建任务或重复执行')
        else:
            method = 'session/new'
        self.replaying = True
        try:
            state = self.request(method, params)
        finally:
            self.replaying = False
        identifier = params.get('sessionId') if resume else state.get('sessionId')
        if not isinstance(identifier, str) or not identifier:
            raise RuntimeError('Agent 未返回有效的 sessionId')
        if resume and state.get('sessionId', identifier) != identifier:
            raise RuntimeError('Agent 返回了不同的会话 ID，已停止续跑')
        self.thread_id = identifier
        self.session_state = state
        return {'thread': {'id': identifier}, 'model': self.current_model(),
                'capabilities': {'resume': bool(self.capabilities.get('loadSession') or
                                              self.supports_resume())}}

    def supports_resume(self):
        value = self.capabilities.get('sessionCapabilities', {}).get('resume')
        return isinstance(value, dict) or value is True

    def current_model(self):
        field = next((v for v in self.session_state.get('configOptions', []) if v.get('category') == 'model'), None)
        return (field or {}).get('currentValue') or (self.session_state.get('models') or {}).get('currentModelId') or ''

    def select_model(self, model):
        if not model or model == self.current_model():
            return
        field = next((v for v in self.session_state.get('configOptions', []) if v.get('category') == 'model'), None)
        if field:
            self.request('session/set_config_option', {'sessionId': self.thread_id, 'configId': field['id'], 'value': model})
        elif self.session_state.get('models'):
            self.request('session/set_model', {'sessionId': self.thread_id, 'modelId': model})
        else:
            raise RuntimeError('此 Agent 未提供会话模型切换接口，请清空自定义模型并沿用 Agent 配置后继续原会话')

    def start_turn(self, parameters):
        self.select_model(parameters.get('model', ''))
        self.text = ''
        prompt = []
        for item in parameters['input']:
            if item['type'] == 'text':
                prompt.append({'type': 'text', 'text': item['text']})
            elif item['type'] == 'skill':
                prompt.append({'type': 'text', 'text': f"请先读取并遵循现有技能文件 {item['path']}；不要复制、改写或重新安装技能。"})
        schema = parameters['outputSchema']
        prompt.append({'type': 'text', 'text': '本轮最终回复必须是一个符合以下 JSON Schema 的 JSON 对象，'
                       '不要包含 Markdown 标记或额外说明。只报告已完成的真实操作：\n' + json.dumps(schema, ensure_ascii=False)})
        def run():
            try:
                response = self.request('session/prompt', {'sessionId': self.thread_id, 'prompt': prompt}, timeout=7 * 24 * 3600)
                reason = response.get('stopReason')
                text = self.text.strip()
                if text.startswith('```') and text.endswith('```'):
                    text = text.split('\n', 1)[-1].rsplit('```', 1)[0].strip()
                try:
                    result = json.loads(text)
                    valid = (isinstance(result, dict) and set(schema.get('required', [])) <= result.keys()
                             and result.get('status') in schema['properties']['status']['enum']
                             and all(isinstance(result.get(k), str) for k in ['status', 'summary', 'stage']))
                except (ValueError, KeyError):
                    valid = False
                self.agent_event('item/completed', {'threadId': self.thread_id, 'item': {
                    'type': 'agentMessage', 'text': text,
                    'phase': 'final_answer' if valid and reason == 'end_turn' else 'commentary'}})
                self.turn = {'status': 'completed' if reason == 'end_turn' else
                             'interrupted' if reason == 'cancelled' else 'failed',
                             'error': {'message': f'Agent 停止原因：{reason}'}}
            except Exception as error:
                self.error = str(error)
            finally:
                self.finished.set()
        self.prompt_worker = threading.Thread(target=run, name='drama-acp-prompt', daemon=True)
        self.prompt_worker.start()
        return {'turn': {'id': f'acp-{self.sequence}'}}

    def _notification(self, method, params):
        if method != 'session/update' or self.replaying or params.get('sessionId') != self.thread_id:
            return
        update = params.get('update') or {}
        kind = update.get('sessionUpdate')
        member = (update.get('_meta') or {}).get('codebuddy.ai/memberEvent')
        if member:
            if kind == 'agent_message_chunk' and (update.get('content') or {}).get('type') == 'text':
                self.agent_event('item/completed', {'threadId': self.thread_id, 'item': {
                    'type': 'agentMessage', 'text': f'[{member}] ' + update['content'].get('text', ''), 'phase': 'commentary'}})
            return
        if kind == 'agent_message_chunk' and (update.get('content') or {}).get('type') == 'text':
            self.text += update['content'].get('text', '')
            if len(self.text) > 2 * 1024 * 1024:
                raise RuntimeError('Agent 单轮文本超过 2 MiB，已停止连接并保留原会话')
        elif kind in {'tool_call', 'tool_call_update'}:
            if self.text:
                self.agent_event('item/completed', {'threadId': self.thread_id, 'item': {
                    'type': 'agentMessage', 'text': self.text, 'phase': 'commentary'}})
                self.text = ''
            if kind == 'tool_call':
                self.agent_event('item/completed', {'threadId': self.thread_id, 'item': {
                    'type': 'agentMessage', 'text': '正在调用工具：' + str(update.get('title') or update.get('kind') or '工具')[:500],
                    'phase': 'commentary'}})

    def _incoming(self, request):
        params = request.get('params') or {}
        if not self.thread_id or params.get('sessionId') != self.thread_id:
            self.send({'id': request['id'], 'error': {'code': -32602, 'message': '会话 ID 不属于当前任务'}})
            return
        method = request['method']
        if method == 'session/request_permission':
            options = params.get('options') or []
            self.permission_requests[request['id']] = options
            tool = params.get('toolCall') or {}
            # Never turn a one-time approval into a persistent Agent policy change.
            method = ('item/commandExecution/requestApproval' if any(v.get('kind') == 'allow_once' for v in options)
                      else 'acp/unsupported_persistent_permission')
            paths = [str(v.get('path', '')) for v in tool.get('locations') or [] if isinstance(v, dict)]
            self.agent_request({'id': request['id'], 'method': method,
                                'params': {'threadId': self.thread_id, 'command': str(tool.get('title') or tool.get('kind') or 'Agent 工具操作'),
                                           'reason': 'Agent 请求操作许可；仅针对本次工具调用。' + '\n'.join(paths[:10])}})
            return
        if method not in {'fs/read_text_file', 'fs/write_text_file', 'terminal/create', 'terminal/output',
                          'terminal/wait_for_exit', 'terminal/kill', 'terminal/release'}:
            self.reject_unsupported(request['id'])
            return
        # wait_for_exit must never block the JSON-RPC reader or permission responses.
        def handle():
            try:
                self.respond(request['id'], self.host.handle(method, params))
            except Exception:
                if not self.disconnected.is_set():
                    self.send({'id': request['id'], 'error': {'code': -32603, 'message': '客户端操作失败；请检查路径、权限及工具参数'}})
        threading.Thread(target=handle, name='drama-acp-host', daemon=True).start()

    def respond(self, request_id, result):
        if request_id in self.permission_requests:
            options = self.permission_requests.pop(request_id)
            accept = result.get('decision') in {'accept', 'acceptForSession'}
            kinds = ['allow_once'] if accept else ['reject_once']
            option = next((item for kind in kinds for item in options if item.get('kind') == kind), None)
            result = {'outcome': {'outcome': 'selected', 'optionId': option['optionId']} if option else {'outcome': 'cancelled'}}
        super().respond(request_id, result)

    def reject_unsupported(self, request_id):
        if request_id in self.permission_requests:
            self.permission_requests.pop(request_id)
            self.send({'id': request_id, 'result': {'outcome': {'outcome': 'cancelled'}}})
        else:
            super().reject_unsupported(request_id)

    def wait(self):
        # A peer may exit immediately after its prompt response. Drain that
        # already-received response before interpreting EOF as a failed turn.
        if self.prompt_worker:
            self.prompt_worker.join()
        if self.turn is None:
            raise RuntimeError(self.error or 'ACP Agent 在回合结束前断开；请核对原会话，不要自动重跑')
        return self.turn

    def close(self):
        try:
            if self.thread_id and self.turn is None and not self.disconnected.is_set():
                self.send({'method': 'session/cancel', 'params': {'sessionId': self.thread_id}})
            self.host.close()
        finally:
            # Terminate npm shim children as well as the shim process itself.
            self.host.kill(self.process)
            super().close()
            if self.prompt_worker:
                self.prompt_worker.join(timeout=2)

    def interrupt(self):
        if self.thread_id and not self.disconnected.is_set():
            self.send({'method': 'session/cancel', 'params': {'sessionId': self.thread_id}})
        self.host.close()
        self.host.kill(self.process)
