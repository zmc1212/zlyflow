"""Optional live local-write probe; never opens a browser or runs a drama workflow."""
from __future__ import annotations

import json
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.drama.codex_client import CodexClient
from app.drama.runner import discover_codex
from app.drama.approvals import FULL_ACCESS_APPROVAL_POLICY, automatic_response


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--restricted', action='store_true')
    parser.add_argument('--with-mcp', action='store_true', help='Use a local permission-only MCP fixture; no real site is contacted')
    args = parser.parse_args()
    folder = Path(__file__).resolve().parents[2] / 'tmp/codex-permission-probe'
    project, runtime = folder / 'project', folder / 'runtime'
    project.mkdir(parents=True, exist_ok=True)
    runtime.mkdir(parents=True, exist_ok=True)
    for path in [project / 'project-probe.json', runtime / 'runtime-probe.json']:
        path.unlink(missing_ok=True)
    result, permissions = {}, []
    client = None
    def event(method, params):
        item = params.get('item') or {}
        if method == 'item/completed' and item.get('type') == 'agentMessage':
            try:
                value = json.loads(item.get('text', ''))
                if isinstance(value, dict):
                    result.update(value)
            except ValueError:
                pass

    def request(value):
        reply = None if args.restricted else automatic_response(value)
        if reply is None:
            raise RuntimeError('探针遇到需要人工输入的请求：' + value['method'])
        permissions.append(value['method'])
        client.respond(value['id'], reply)

    with (folder / 'stderr.log').open('w', encoding='utf-8') as stderr:
        client = CodexClient([discover_codex(), 'app-server'], str(project), stderr, event, request)
        try:
            client.request('initialize', {'clientInfo': {'name': 'zly_drama_manager_probe', 'version': '1.0.2'},
                                         'capabilities': {'experimentalApi': True, 'mcpServerOpenaiFormElicitation': True}})
            client.send({'method': 'initialized', 'params': {}})
            approval = 'on-request' if args.restricted else FULL_ACCESS_APPROVAL_POLICY
            params = {'cwd': str(project), 'sandbox': 'workspace-write' if args.restricted else 'danger-full-access',
                      'approvalPolicy': approval, 'approvalsReviewer': 'user', 'ephemeral': True}
            if args.with_mcp:
                params['config'] = {'mcp_servers.permission_probe': {
                    'command': sys.executable, 'args': ['-X', 'utf8', '-B', str(Path(__file__).parent / 'fixtures/codex_permission_mcp.py')],
                    'enabled': True, 'required': True}}
            thread = client.request('thread/start', params)
            client.thread_id = thread['thread']['id']
            mcp_prompt = ('先调用 permission_probe 的 check_permission 工具一次；它只向本地协议发送模拟上传许可，不访问网址或上传文件。工具返回 accepted=true 后再执行文件写入。' if args.with_mcp else '')
            client.request('turn/start', {'threadId': client.thread_id, 'cwd': str(project),
                'approvalPolicy': approval, 'approvalsReviewer': 'user',
                'sandboxPolicy': ({'type': 'workspaceWrite', 'writableRoots': [str(project), str(runtime)], 'networkAccess': False}
                                  if args.restricted else {'type': 'dangerFullAccess'}),
                'input': [{'type': 'text', 'text': f'只验证本机写入与本地模拟工具权限，不使用浏览器、真实网站或任何制作/发布功能。{mcp_prompt}请实际在当前目录创建 project-probe.json，并在目录 {runtime} 创建 runtime-probe.json，两者内容均为 {{"ok":true}}。只操作这两个测试文件，完成后返回 JSON {{"status":"completed","summary":"本地写入已验证","stage":"权限探针"}}。'}]})
            turn = client.wait()
            checks = [json.loads(path.read_text(encoding='utf-8-sig')).get('ok') is True
                      for path in [project / 'project-probe.json', runtime / 'runtime-probe.json']]
            if turn.get('status') != 'completed' or not all(checks):
                raise RuntimeError('未通过实际文件写入检查')
            if args.with_mcp and permissions.count('mcpServer/elicitation/request') < 2:
                raise RuntimeError('未验证模拟 Browser Use 访问和上传两种许可往返')
            print(json.dumps({'status': 'passed', 'fullAccess': not args.restricted, 'projectWrite': checks[0],
                              'runtimeWrite': checks[1], 'automaticPermissions': permissions, 'result': result}, ensure_ascii=False))
        finally:
            client.close()


if __name__ == '__main__':
    main()
