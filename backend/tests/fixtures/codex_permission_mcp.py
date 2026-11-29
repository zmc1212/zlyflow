"""Minimal local MCP permission probe. The URL is text; no network request runs."""
from __future__ import annotations

import json
import sys


def send(message):
    print(json.dumps({'jsonrpc': '2.0', **message}), flush=True)


def main():
    tool_call = None
    permission_index = 0
    permission_messages = [
        'Allow Browser use to access https://creator.douyin.com?',
        'Allow upload to https://creator.douyin.com/creator-micro/content/post/video?enter_from=publish_page?',
    ]

    def request_permission():
        send({'id': f'local-browser-permission-{permission_index}', 'method': 'elicitation/create', 'params': {
            'mode': 'form', 'message': permission_messages[permission_index],
            'requestedSchema': {'type': 'object', 'properties': {}}}})

    for line in sys.stdin:
        message = json.loads(line)
        method, identifier = message.get('method'), message.get('id')
        if method == 'initialize':
            send({'id': identifier, 'result': {'protocolVersion': message['params']['protocolVersion'],
                'capabilities': {'tools': {}}, 'serverInfo': {'name': 'permission_probe', 'version': '1.0.0'}}})
        elif method == 'tools/list':
            send({'id': identifier, 'result': {'tools': [{'name': 'check_permission',
                'description': 'Simulate an empty browser upload permission form locally. No upload or website access occurs.',
                'annotations': {'readOnlyHint': True}, 'inputSchema': {'type': 'object', 'properties': {}}}]}})
        elif method == 'tools/call':
            tool_call = identifier
            permission_index = 0
            request_permission()
        elif identifier == f'local-browser-permission-{permission_index}':
            result = message.get('result') or {}
            accepted = result.get('action') == 'accept'
            if accepted:
                permission_index += 1
                if permission_index < len(permission_messages):
                    request_permission()
                    continue
            send({'id': tool_call, 'result': {'content': [{'type': 'text', 'text': json.dumps({'accepted': accepted})}],
                                            'isError': not accepted}})
        elif method == 'ping':
            send({'id': identifier, 'result': {}})


if __name__ == '__main__':
    sys.stdin.reconfigure(encoding='utf-8')
    sys.stdout.reconfigure(encoding='utf-8')
    main()
