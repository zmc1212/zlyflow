"""Deterministic ACP v1 peer. No network, model calls or user configuration."""
import json
import sys
import time
from pathlib import Path

sys.stdin.reconfigure(encoding='utf-8')
sys.stdout.reconfigure(encoding='utf-8')


def send(message):
    print(json.dumps({'jsonrpc': '2.0', **message}), flush=True)


def ask(identifier, method, params):
    send({'id': identifier, 'method': method, 'params': {'sessionId': session, **params}})


def finish():
    result = {'status': 'completed', 'summary': 'ACP fixture 完成', 'stage': 'fixture'}
    if '--invalid' in sys.argv:
        result['status'] = 'made_up'
    text = json.dumps(result, ensure_ascii=False)
    if '--fenced' in sys.argv:
        text = '```json\n' + text + '\n```'
    if '--register-copy' in sys.argv:
        path = Path(sys.argv[sys.argv.index('--register-copy') + 1])
        state = json.loads(path.read_text(encoding='utf-8'))
        state['publishing'].update(title='补齐标题', description='补齐简介文案')
        path.write_text(json.dumps(state, ensure_ascii=False), encoding='utf-8')
        text = '发布文案已登记并读回核对。\n\n' + text
    if '--slow' in sys.argv:
        time.sleep(30)
    send({'method': 'session/update', 'params': {'sessionId': session,
          'update': {'sessionUpdate': 'agent_message_chunk', '_meta': {'codebuddy.ai/memberEvent': 'fixture-member'},
                     'content': {'type': 'text', 'text': 'Child agent progress is not the final result.'}}}})
    for chunk in [text[:10], text[10:]]:
        send({'method': 'session/update', 'params': {'sessionId': session,
              'update': {'sessionUpdate': 'agent_message_chunk', 'content': {'type': 'text', 'text': chunk}}}})
    send({'id': prompt_id, 'result': {'stopReason': 'end_turn'}})
    if '--exit-after-result' in sys.argv:
        sys.exit(0)


session, cwd, prompt_id = 'acp-fixture-session', '', None
model = 'fixture/default'
for line in sys.stdin:
    message = json.loads(line)
    assert message.get('jsonrpc') == '2.0'
    if '--calls' in sys.argv:
        path = Path(sys.argv[sys.argv.index('--calls') + 1])
        with path.open('a', encoding='utf-8') as stream:
            stream.write(json.dumps(message, ensure_ascii=False) + '\n')
    method, params, identifier = message.get('method'), message.get('params') or {}, message.get('id')
    if method == 'initialize':
        send({'id': identifier, 'result': {'protocolVersion': 2 if '--wrong-version' in sys.argv else 1,
              'agentCapabilities': {'loadSession': '--no-resume' not in sys.argv},
              'agentInfo': {'name': 'fixture', 'version': '1'}}})
    elif method in {'session/new', 'session/load'}:
        cwd = params['cwd']
        state = {'sessionId': params.get('sessionId', session), 'configOptions': [
            {'id': 'fixture-model', 'category': 'model', 'type': 'select', 'currentValue': model,
             'options': [{'value': 'fixture/default', 'name': 'Default'}, {'value': 'fixture/custom', 'name': 'Custom'}]}]}
        if '--no-models' in sys.argv:
            state.pop('configOptions')
        if method == 'session/load':
            # Replayed final answers must never complete the new task turn.
            send({'method': 'session/update', 'params': {'sessionId': session,
                  'update': {'sessionUpdate': 'agent_message_chunk', 'content': {'type': 'text', 'text': 'old history'}}}})
        send({'id': identifier, 'result': state})
    elif method == 'session/set_config_option':
        assert params['configId'] == 'fixture-model'
        model = params['value']
        send({'id': identifier, 'result': {'configOptions': []}})
    elif method == 'session/prompt':
        prompt_id = identifier
        if '--disconnect' in sys.argv:
            sys.exit(0)
        options = [{'optionId': 'yes', 'kind': 'allow_once', 'name': '允许'},
                   {'optionId': 'no', 'kind': 'reject_once', 'name': '拒绝'}]
        if '--persistent-only' in sys.argv:
            options = [{'optionId': 'forever', 'kind': 'allow_always', 'name': '永久允许'}]
        ask('permission', 'session/request_permission', {'toolCall': {'title': 'Fixture tool', 'kind': 'execute'}, 'options': options})
    elif method == 'session/cancel':
        if prompt_id:
            send({'id': prompt_id, 'result': {'stopReason': 'cancelled'}})
    elif method is None and identifier == 'permission':
        expected = {'outcome': 'cancelled'} if '--persistent-only' in sys.argv else {'outcome': 'selected', 'optionId': 'yes'}
        assert message['result']['outcome'] == expected
        if '--host' in sys.argv:
            ask('write', 'fs/write_text_file', {'path': str(Path(cwd) / 'host-probe.txt'), 'content': '测试 ACP'})
        else:
            finish()
    elif method is None and identifier == 'write':
        ask('read', 'fs/read_text_file', {'path': str(Path(cwd) / 'host-probe.txt')})
    elif method is None and identifier == 'read':
        assert message['result']['content'] == '测试 ACP'
        ask('create', 'terminal/create', {'command': sys.executable, 'args': ['-c', 'print("ACP terminal")'], 'cwd': cwd})
    elif method is None and identifier == 'create':
        ask('wait', 'terminal/wait_for_exit', {'terminalId': message['result']['terminalId']})
    elif method is None and identifier == 'wait':
        assert message['result']['exitCode'] == 0
        finish()
    elif identifier is not None:
        send({'id': identifier, 'error': {'code': -32601, 'message': 'Unsupported fixture method'}})
