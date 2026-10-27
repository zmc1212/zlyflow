"""Optional live local-write probe; never opens a browser or runs a drama workflow."""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.drama.codex_client import CodexClient
from app.drama.runner import discover_codex


def main():
    folder = Path(__file__).resolve().parents[2] / 'tmp/codex-permission-probe'
    project, runtime = folder / 'project', folder / 'runtime'
    project.mkdir(parents=True, exist_ok=True)
    runtime.mkdir(parents=True, exist_ok=True)
    for path in [project / 'project-probe.json', runtime / 'runtime-probe.json']:
        path.unlink(missing_ok=True)
    result = {}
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
        raise RuntimeError('探针遇到额外授权请求，未自动批准：' + value['method'])

    with (folder / 'stderr.log').open('w', encoding='utf-8') as stderr:
        client = CodexClient([discover_codex(), 'app-server'], str(project), stderr, event, request)
        try:
            client.request('initialize', {'clientInfo': {'name': 'zly_drama_manager_probe', 'version': '1.0.1'},
                                         'capabilities': {'experimentalApi': True, 'mcpServerOpenaiFormElicitation': True}})
            client.send({'method': 'initialized', 'params': {}})
            thread = client.request('thread/start', {'cwd': str(project), 'sandbox': 'workspace-write',
                                                     'approvalPolicy': 'on-request', 'approvalsReviewer': 'user', 'ephemeral': True})
            client.thread_id = thread['thread']['id']
            client.request('turn/start', {'threadId': client.thread_id, 'cwd': str(project),
                'approvalPolicy': 'on-request', 'approvalsReviewer': 'user',
                'sandboxPolicy': {'type': 'workspaceWrite', 'writableRoots': [str(project), str(runtime)], 'networkAccess': False},
                'input': [{'type': 'text', 'text': f'只验证本机工作区写入权限，不使用浏览器、网络工具或任何制作/发布功能。请实际在当前目录创建 project-probe.json，并在额外获准目录 {runtime} 创建 runtime-probe.json，两者内容均为 {{"ok":true}}。只操作这两个测试文件，完成后返回 JSON {{"status":"completed","summary":"本地写入已验证","stage":"权限探针"}}。'}]})
            turn = client.wait()
            checks = [json.loads(path.read_text(encoding='utf-8-sig')).get('ok') is True
                      for path in [project / 'project-probe.json', runtime / 'runtime-probe.json']]
            if turn.get('status') != 'completed' or not all(checks):
                raise RuntimeError('未通过实际文件写入检查')
            print(json.dumps({'status': 'passed', 'projectWrite': checks[0], 'runtimeWrite': checks[1], 'result': result}, ensure_ascii=False))
        finally:
            client.close()


if __name__ == '__main__':
    main()
