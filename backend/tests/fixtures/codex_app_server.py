"""Deterministic JSON-RPC fixture. No model, browser or platform is contacted."""
from __future__ import annotations

import json
import hashlib
import re
import sys
import uuid
from pathlib import Path

request_id = 'fixture-permission'
thread_id, turn_id = 'fixture-session', 'fixture-turn'


def send(value):
    print(json.dumps(value, ensure_ascii=False), flush=True)


def main():
    global thread_id
    publication_fixture = None
    full_access = False
    archived = '--archived' in sys.argv
    checks = [
        ('item/commandExecution/requestApproval', {'command': 'fixture-only', 'availableDecisions': ['accept', 'decline']}, {'decision': 'accept'}),
        ('item/fileChange/requestApproval', {'grantRoot': '/fixture'}, {'decision': 'accept'}),
        ('item/permissions/requestApproval', {'permissions': {'network': {'enabled': True}}},
         {'permissions': {'network': {'enabled': True}}, 'scope': 'session'}),
        ('mcpServer/elicitation/request', {'serverName': 'browser', 'mode': 'form',
         'message': 'Allow upload to https://creator.douyin.com/creator-micro/content/post/video?enter_from=publish_page?',
         'requestedSchema': {'type': 'object', 'properties': {}}}, {'action': 'accept', 'content': {}}),
        ('mcpServer/elicitation/request', {'serverName': 'cua_repl', 'mode': 'form',
         'message': 'Allow Codex to use Google Chrome?',
         'requestedSchema': {'type': 'object', 'properties': {}}}, {'action': 'accept', 'content': {}}),
        *[('mcpServer/elicitation/request', {'serverName': 'browser', 'mode': 'form',
            'message': message, 'requestedSchema': {'type': 'object', 'properties': {}}},
           {'action': 'accept', 'content': {}}) for message in [
            'Allow Browser use to access https://creator.douyin.com?',
            'Allow Browser Use to upload to https://creator.douyin.com/video?',
            'Allow Browser use to download from https://creator.douyin.com/video.mp4?',
        ]],
    ]
    check_index = 0
    model = 'fixture-default-model'

    def permission_request(index):
        method, params, _ = checks[index]
        send({'id': f'fixture-auto-{index}', 'method': method,
              'params': {'threadId': thread_id, 'turnId': turn_id, **params}})

    def finish(result):
        send({'method': 'item/completed', 'params': {'threadId': thread_id, 'turnId': turn_id,
              'item': {'type': 'agentMessage', 'id': 'fixture-final', 'phase': 'final_answer', 'text': json.dumps(result, ensure_ascii=False)}}})
        send({'method': 'turn/completed', 'params': {'threadId': thread_id, 'turn': {'id': turn_id, 'status': 'completed'}}})

    for line in sys.stdin:
        item = json.loads(line)
        method, identifier = item.get('method'), item.get('id')
        if method == 'initialize':
            send({'id': identifier, 'result': {'userAgent': 'drama-test-fixture'}})
        elif method == 'model/list':
            if item['params'].get('cursor'):
                data = [{'id': 'entry-terra', 'model': 'gpt-6.1-terra', 'displayName': 'GPT-6.1 Terra'},
                        {'id': 'provider/custom-model', 'displayName': 'Custom model'},
                        {'id': 'fixture-hidden', 'hidden': True}]
                cursor = None
            else:
                data = [{'id': 'entry-terra', 'model': 'gpt-6.1-terra', 'displayName': 'GPT-6.1 Terra', 'isDefault': True}]
                cursor = 'fixture-next'
            send({'id': identifier, 'result': {'data': data, 'nextCursor': cursor}})
        elif method in {'thread/start', 'thread/resume'}:
            params = item['params']
            if '--publish-stages' in sys.argv:
                thread_id = params.get('threadId') or uuid.uuid4().hex
            if method == 'thread/resume' and archived:
                send({'id': identifier, 'error': {'code': -32600,
                      'message': f"session {params['threadId']} is archived. Run `codex unarchive {params['threadId']}` to unarchive it first."}})
                continue
            if (method == 'thread/resume' and '--writer-busy' in sys.argv
                    and not params['threadId'].startswith('fixture-recovery-')):
                send({'id': identifier, 'error': {'code': -32000,
                     'message': f"thread {params['threadId']} already has an active writer"}})
                continue
            full_access = params['sandbox'] == 'danger-full-access'
            model = params.get('model') or model
            policy = {'granular': {'sandbox_approval': False, 'rules': False, 'mcp_elicitations': True,
                                  'request_permissions': True, 'skill_approval': True}} if full_access else 'on-request'
            if params['sandbox'] not in {'danger-full-access', 'workspace-write'} or params['approvalPolicy'] != policy or params['approvalsReviewer'] != 'user':
                send({'id': identifier, 'error': {'message': 'incorrect execution policy'}})
            else:
                send({'id': identifier, 'result': {'thread': {'id': thread_id, 'originator': 'zly_drama_manager'}, **({'model': model} if '--models' in sys.argv else {})}})
        elif method == 'thread/unsubscribe':
            send({'id': identifier, 'result': {'status': 'unsubscribed'}})
        elif method == 'thread/read':
            send({'id': identifier, 'result': {'thread': {'id': item['params']['threadId'],
                  'cwd': str(Path.cwd()), 'originator': 'zly_drama_manager', 'status': {'type': 'notLoaded'}}}})
        elif method == 'thread/turns/list':
            send({'id': identifier, 'result': {'data': [{'id': 'fixture-turn', 'status': 'completed'}], 'nextCursor': None}})
        elif method == 'thread/fork':
            source = item['params']['threadId']
            thread_id = 'fixture-recovery-' + uuid.uuid4().hex
            full_access = item['params']['sandbox'] == 'danger-full-access'
            policy = item['params']['approvalPolicy']
            model = item['params'].get('model') or model
            send({'id': identifier, 'result': {'thread': {'id': thread_id, 'forkedFromId': source,
                  'cwd': str(Path.cwd()), 'originator': 'zly_drama_manager', 'status': {'type': 'idle'}}, 'model': model}})
        elif method == 'thread/unarchive':
            archived = False
            send({'id': identifier, 'result': {'thread': {'id': item['params']['threadId'],
                  'cwd': str(Path.cwd()), 'originator': 'zly_drama_manager', 'status': {'type': 'notLoaded'}}}})
        elif method in {'thread/archive', 'thread/delete'}:
            if method == 'thread/delete' and '--cleanup-delete-fails' in sys.argv:
                send({'id': identifier, 'error': {'code': -32000, 'message': 'fixture deletion unavailable'}})
            else:
                send({'id': identifier, 'result': {}})
        elif method == 'turn/start':
            params = item['params']
            if '--models' in sys.argv and params.get('model') != model:
                send({'id': identifier, 'error': {'message': 'selected model was not passed to turn/start'}})
                continue
            valid = params['sandboxPolicy'] == {'type': 'dangerFullAccess'} if full_access else (
                params['sandboxPolicy']['type'] == 'workspaceWrite' and len(params['sandboxPolicy']['writableRoots']) == 2)
            if not valid or params['approvalPolicy'] != policy:
                send({'id': identifier, 'error': {'message': 'incorrect writable roots'}})
                continue
            send({'id': identifier, 'result': {'turn': {'id': turn_id}}})
            send({'method': 'turn/started', 'params': {'threadId': thread_id, 'turn': {'id': turn_id}}})
            if '--publish-stages' in sys.argv:
                prompt = params['input'][0]['text']
                episode, version = re.search(r'集号：(S\d+E\d+)；版本：(v\d+)。', prompt).groups()
                project = Path.cwd()
                path = project / f'02_分集制作/{episode}/06_后期工程/工作流/{episode}_工作流_{version}.json'
                publishing = '管理器已为本任务取得发布队列执行资格' in prompt
                if '--scheduled-covers' in sys.argv and '管理器定时发布封面准备：' in prompt:
                    from PIL import Image

                    state = json.loads(path.read_text(encoding='utf-8-sig'))
                    directory = project / f'02_分集制作/{episode}/04_生成素材/图片/封面/{version}'
                    directory.mkdir(parents=True, exist_ok=True)
                    first_round = '第 1 轮' in prompt
                    fail = '--scheduled-cover-fails' in sys.argv
                    partial = '--scheduled-cover-retry' in sys.argv and first_round
                    covers = {}
                    for kind, label, size in [('landscape', '横版_4x3', (40, 30)), ('portrait', '竖版_3x4', (30, 40))]:
                        image = directory / f'{episode}_抖音封面_{label}_{version}.png'
                        if not image.exists() and not fail and not (partial and kind == 'portrait'):
                            Image.new('RGB', size, 'green').save(image)
                        if image.exists():
                            covers[kind] = {'path': image.relative_to(project).as_posix()}
                    state['covers'] = covers or None
                    state['status'] = 'edited' if fail or partial else 'ready_for_review'
                    state.setdefault('options', {})['stopBeforePublish'] = True
                    for key, value in [('title', '本地夹具发布标题'), ('description', '本机模拟封面交付，没有访问真实平台')]:
                        if not state['publishing'].get(key):
                            state['publishing'][key] = value
                    path.write_text(json.dumps(state, ensure_ascii=False), encoding='utf-8')
                    finish({'status': 'retryable' if fail or partial else 'ready_to_publish',
                            'stage': 'cover_recovery' if fail or partial else 'scheduled covers ready',
                            'summary': '本机模拟封面补齐；等待管理器设定的发布时间。'})
                    continue
                state = {'project': project.name, 'episode': episode, 'version': version,
                         'status': 'published' if publishing else 'ready_for_review',
                         'publishing': {'account': 'fixture-account'}, 'finalVideo': {'sha256': 'fixture'},
                         'covers': {'landscape': {}, 'portrait': {}}}
                if '--writer-busy' in sys.argv and not publishing:
                    from PIL import Image

                    final = project / f'03_交付成片/{episode}/待核验/{episode}_成片_{version}.mp4'
                    final.parent.mkdir(parents=True, exist_ok=True)
                    final.write_bytes(b'local-protocol-fixture-only')
                    state['finalVideo'] = {'path': final.relative_to(project).as_posix(),
                                           'sha256': hashlib.sha256(final.read_bytes()).hexdigest()}
                    directory = project / f'02_分集制作/{episode}/04_生成素材/图片/封面/{version}'
                    directory.mkdir(parents=True, exist_ok=True)
                    for kind, label, size in [('landscape', '横版_4x3', (40, 30)), ('portrait', '竖版_3x4', (30, 40))]:
                        image = directory / f'{episode}_抖音封面_{label}_{version}.png'
                        Image.new('RGB', size, 'green').save(image)
                        state['covers'][kind] = {'path': image.relative_to(project).as_posix()}
                if '--cover-recovery' in sys.argv and not publishing:
                    from PIL import Image

                    directory = project / f'02_分集制作/{episode}/04_生成素材/图片/封面/{version}'
                    directory.mkdir(parents=True, exist_ok=True)
                    landscape = directory / f'{episode}_抖音封面_横版_4x3_{version}.png'
                    if not landscape.exists():
                        Image.new('RGB', (40, 30), 'blue').save(landscape)
                    state['paths'] = {'coverDir': directory.relative_to(project).as_posix()}
                    recovering = '管理器自动补齐封面：' in prompt
                    if not recovering or '--cover-recovery-fails' in sys.argv:
                        state.update(status='edited', covers=None)
                        path.parent.mkdir(parents=True, exist_ok=True)
                        path.write_text(json.dumps(state), encoding='utf-8')
                        finish({'status': 'needs_user' if '--legacy-recovery' in sys.argv else 'retryable',
                                'stage': '竖版生成已中断' if '--cover-named-stage' in sys.argv else 'cover_recovery',
                                'summary': '竖版原调用无交付，横版保持；这是本机模拟失败。'})
                        continue
                    portrait = directory / f'{episode}_抖音封面_竖版_3x4_{version}.png'
                    if not portrait.exists():
                        Image.new('RGB', (30, 40), 'green').save(portrait)
                    state['covers'] = {kind: {'path': image.relative_to(project).as_posix()}
                                       for kind, image in [('landscape', landscape), ('portrait', portrait)]}
                if publishing:
                    state['publication'] = {'status': 'published', 'verification': {'platform': 'douyin',
                        'source': 'creator_ui', 'url': 'https://fixture.invalid/work/1', 'observedAt': '2026-10-27T10:00:00+08:00'}}
                if publishing and '--publish-wait' in sys.argv:
                    publication_fixture = (path, state.copy())
                    state.update(status='publishing', publication={'status': 'publishing'})
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(json.dumps(state), encoding='utf-8')
                if publication_fixture:
                    send({'id': request_id, 'method': 'item/tool/requestUserInput', 'params': {
                        'threadId': thread_id, 'turnId': turn_id, 'itemId': 'fixture-publication', 'isBlocking': True,
                        'questions': [{'id': 'permission', 'header': '本地队列验证',
                            'question': '这是模拟发布。回复后释放队列，不访问模型或抖音。',
                            'options': [{'label': '允许本次测试', 'description': '完成本机模拟发布并继续下一集'},
                                        {'label': '拒绝测试', 'description': '保留模拟发布现场'}]}]}})
                    continue
                finish({'status': 'completed' if publishing else 'ready_to_publish',
                        'stage': 'fixture publication' if publishing else 'fixture production', 'summary': '仅本地分阶段协议测试'})
                continue
            if '--permissions' in sys.argv:
                permission_request(check_index)
                continue
            send({'id': request_id, 'method': 'item/tool/requestUserInput', 'params': {
                'threadId': thread_id, 'turnId': turn_id, 'itemId': 'fixture-item', 'isBlocking': True,
                'questions': [{'id': 'permission', 'header': '测试确认', 'question': '这是授权界面测试，不访问真实网站。请选择处理方式。',
                               'options': [{'label': '允许本次测试', 'description': '只回复本地测试进程'},
                                           {'label': '拒绝测试', 'description': '验证明确拒绝的处理'}]}]}})
        elif str(identifier).startswith('fixture-auto-') and 'result' in item:
            if item['result'] != checks[check_index][2]:
                finish({'status': 'failed', 'stage': '权限协议验证', 'summary': '许可回复不符合原请求'})
                continue
            send({'method': 'serverRequest/resolved', 'params': {'threadId': thread_id, 'requestId': identifier}})
            check_index += 1
            if check_index < len(checks):
                permission_request(check_index)
            else:
                finish({'status': 'completed', 'stage': '权限协议验证', 'summary': '四种许可已自动处理；未访问真实网站。'})
        elif identifier == request_id and 'result' in item:
            answer = item['result']['answers']['permission']['answers'][0]
            if publication_fixture and answer == '允许本次测试':
                path, state = publication_fixture
                path.write_text(json.dumps(state), encoding='utf-8')
                send({'method': 'serverRequest/resolved', 'params': {'threadId': thread_id, 'requestId': request_id}})
                finish({'status': 'completed', 'stage': '本地发布队列夹具', 'summary': '本机模拟核验结束，没有访问平台。'})
                continue
            result = {'status': 'needs_user', 'stage': '交互验证',
                      'summary': '已收到明确回答：' + answer + '。未访问真实网站，也未生成或发布。'}
            send({'method': 'serverRequest/resolved', 'params': {'threadId': thread_id, 'requestId': request_id}})
            finish(result)


if __name__ == '__main__':
    sys.stdin.reconfigure(encoding='utf-8')
    sys.stdout.reconfigure(encoding='utf-8')
    main()
