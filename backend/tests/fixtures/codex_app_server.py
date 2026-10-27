"""Deterministic JSON-RPC fixture. No model, browser or platform is contacted."""
from __future__ import annotations

import json
import sys

request_id = 'fixture-permission'
thread_id, turn_id = 'fixture-session', 'fixture-turn'


def send(value):
    print(json.dumps(value, ensure_ascii=False), flush=True)


def main():
    for line in sys.stdin:
        item = json.loads(line)
        method, identifier = item.get('method'), item.get('id')
        if method == 'initialize':
            send({'id': identifier, 'result': {'userAgent': 'drama-test-fixture'}})
        elif method in {'thread/start', 'thread/resume'}:
            params = item['params']
            if params['sandbox'] != 'workspace-write' or params['approvalPolicy'] != 'on-request' or params['approvalsReviewer'] != 'user':
                send({'id': identifier, 'error': {'message': 'incorrect execution policy'}})
            else:
                send({'id': identifier, 'result': {'thread': {'id': thread_id}}})
        elif method == 'turn/start':
            params = item['params']
            if params['sandboxPolicy']['type'] != 'workspaceWrite' or len(params['sandboxPolicy']['writableRoots']) != 2:
                send({'id': identifier, 'error': {'message': 'incorrect writable roots'}})
                continue
            send({'id': identifier, 'result': {'turn': {'id': turn_id}}})
            send({'method': 'turn/started', 'params': {'threadId': thread_id, 'turn': {'id': turn_id}}})
            send({'id': request_id, 'method': 'item/tool/requestUserInput', 'params': {
                'threadId': thread_id, 'turnId': turn_id, 'itemId': 'fixture-item', 'isBlocking': True,
                'questions': [{'id': 'permission', 'header': '测试确认', 'question': '这是授权界面测试，不访问真实网站。请选择处理方式。',
                               'options': [{'label': '允许本次测试', 'description': '只回复本地测试进程'},
                                           {'label': '拒绝测试', 'description': '验证明确拒绝的处理'}]}]}})
        elif identifier == request_id and 'result' in item:
            answer = item['result']['answers']['permission']['answers'][0]
            result = {'status': 'needs_user', 'stage': '交互验证',
                      'summary': '已收到明确回答：' + answer + '。未访问真实网站，也未生成或发布。'}
            send({'method': 'serverRequest/resolved', 'params': {'threadId': thread_id, 'requestId': request_id}})
            send({'method': 'item/completed', 'params': {'threadId': thread_id, 'turnId': turn_id,
                  'item': {'type': 'agentMessage', 'id': 'fixture-final', 'phase': 'final_answer', 'text': json.dumps(result, ensure_ascii=False)}}})
            send({'method': 'turn/completed', 'params': {'threadId': thread_id, 'turn': {'id': turn_id, 'status': 'completed'}}})


if __name__ == '__main__':
    sys.stdin.reconfigure(encoding='utf-8')
    sys.stdout.reconfigure(encoding='utf-8')
    main()
