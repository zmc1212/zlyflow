"""Translate explicit replies and the manager's pre-authorized execution policy."""
from __future__ import annotations

import json
import math
import re
from urllib.parse import urlsplit

METHODS = {
    'item/commandExecution/requestApproval': 'command',
    'item/fileChange/requestApproval': 'file',
    'item/permissions/requestApproval': 'permissions',
    'item/tool/requestUserInput': 'questions',
    'mcpServer/elicitation/request': 'mcp',
}

# Keep MCP and skill requests routable: `never` can reject these before the
# client can apply the user's standing permission. Ordinary input still waits.
FULL_ACCESS_APPROVAL_POLICY = {'granular': {
    'sandbox_approval': False, 'rules': False, 'mcp_elicitations': True,
    'request_permissions': True, 'skill_approval': True,
}}


def automatic_response(request: dict):
    """Grant permissions, without inventing answers to questions or login forms."""
    kind = METHODS.get(request.get('method'))
    params = request.get('params') or {}
    if kind in {'command', 'file', 'permissions'}:
        try:
            result = response(request, 'accept')
        except ValueError:
            return None
        if kind == 'permissions':
            result['scope'] = 'session'
        return result
    if kind != 'mcp' or params.get('mode', 'form') not in {'form', 'openai/form', 'openaiForm'}:
        return None
    schema = params.get('requestedSchema') or {}
    # Browser Use uses both "Allow upload ..." and "Allow Browser use to access ...".
    # Only empty permission forms can be answered without choosing user data.
    if schema.get('type') != 'object' or schema.get('properties') != {} or schema.get('required'):
        return None
    message = str(params.get('message') or '').strip()
    # The desktop Chrome connector asks for app access before it can expose
    # browser tabs. This exact empty form is covered by full access too.
    if (params.get('serverName') == 'cua_repl'
            and re.fullmatch(r'allow\s+codex\s+to\s+use\s+google\s+chrome\?', message, re.I)):
        return response(request, 'accept', content={})
    if not re.match(r'(?i)^allow\s+(?:browser\s+use\s+to\s+)?(?:access|upload|download|navigation|browsing|full\s+(?:cdp|browser|debugging)\s+access)\b', message):
        return None
    if not re.search(r'https?://[^\s]+', message):
        return None
    return response(request, 'accept', content={})


def scope_summary(permissions: dict):
    result = []
    filesystem = permissions.get('fileSystem') or permissions.get('filesystem') or {}
    for key, label in [('read', '读取'), ('write', '写入')]:
        for path in filesystem.get(key) or []:
            result.append(f'{label}：{path}')
    for entry in filesystem.get('entries') or []:
        path = entry.get('path') or {}
        target = path.get('path') or path.get('pattern') or json.dumps(path.get('value') or path, ensure_ascii=False)
        result.append(f'{entry.get("access", "访问")}：{target}')
    if (permissions.get('network') or {}).get('enabled'):
        result.append('允许网络连接')
    return result


def redacted(value: str):
    value = re.sub(r'(?i)(authorization\s*[:=]\s*bearer\s+)\S+', r'\1[隐藏]', value)
    return re.sub(r'(?i)((?:api[_-]?key|access[_-]?token|password)\s*[:=]\s*)[^\s,;]+', r'\1[隐藏]', value)[:8000]


def view(request: dict, key: str):
    params = request.get('params') or {}
    kind = METHODS[request['method']]
    result = {'id': key, 'kind': kind, 'method': request['method'],
              'reason': redacted(str(params.get('reason') or params.get('message') or '')),
              'cwd': str(params.get('cwd') or ''), 'canAccept': True}
    if kind == 'command':
        result['title'] = '需要允许本次操作'
        result['command'] = redacted(str(params.get('command') or ''))
        result['network'] = params.get('networkApprovalContext')
        result['permissions'] = params.get('additionalPermissions')
    elif kind == 'file':
        result.update(title='需要允许文件修改', path=params.get('grantRoot') or '')
    elif kind == 'permissions':
        result.update(title='需要额外的目录或网络权限', permissions=params.get('permissions') or {})
    elif kind == 'questions':
        questions = params.get('questions') or []
        result.update(title='需要你确认或补充信息', questions=questions)
        if any(q.get('isSecret') for q in questions):
            result.update(canAccept=False, unsupported='此请求包含敏感输入，请在 Codex 或服务官方界面完成验证。')
    elif kind == 'mcp':
        mode = params.get('mode', 'form')
        result.update(title='需要工具授权或确认', serverName=params.get('serverName', ''), mode=mode)
        if mode == 'url':
            url = str(params.get('url') or '')
            parsed = urlsplit(url)
            if parsed.scheme == 'https' and parsed.hostname and not parsed.username:
                result.update(url=url, origin=f'https://{parsed.netloc}')
            else:
                result.update(canAccept=False, unsupported='授权链接格式不受支持，请在 Codex 中核对。')
        else:
            schema = params.get('requestedSchema') or {}
            result['schema'] = schema
            if not supported_schema(schema):
                result.update(canAccept=False, unsupported='此工具使用了当前版本不支持的表单，请在 Codex 中处理。')
    if isinstance(result.get('permissions'), dict):
        result['scopeSummary'] = scope_summary(result['permissions'])
    return result


def options(field: dict):
    if isinstance(field.get('enum'), list):
        return [{'value': value, 'label': str((field.get('enumNames') or [])[i]) if i < len(field.get('enumNames') or []) else str(value)}
                for i, value in enumerate(field['enum'])]
    variants = field.get('oneOf') or field.get('anyOf') or []
    if variants and all('const' in item for item in variants):
        return [{'value': item['const'], 'label': item.get('title', str(item['const']))} for item in variants]
    return []


def supported_schema(schema: dict):
    if schema.get('type') != 'object' or not isinstance(schema.get('properties'), dict):
        return False
    for field in schema['properties'].values():
        if field.get('type') in {'string', 'boolean', 'number', 'integer'} or options(field):
            continue
        if field.get('type') == 'array' and options(field.get('items') or {}):
            continue
        return False
    return True


def validate_form(schema: dict, content):
    if not supported_schema(schema) or not isinstance(content, dict):
        raise ValueError('不支持的授权表单')
    properties = schema['properties']
    if set(content) - set(properties):
        raise ValueError('回复含未请求的字段')
    if set(schema.get('required') or []) - set(content):
        raise ValueError('请填写所有必填项')
    for key, value in content.items():
        field, value_type = properties[key], properties[key].get('type')
        choices = options(field)
        if choices and value not in [x['value'] for x in choices]:
            raise ValueError('请选择原请求提供的选项')
        if value_type == 'string':
            if not isinstance(value, str) or not field.get('minLength', 0) <= len(value) <= field.get('maxLength', 12000):
                raise ValueError('文本格式或长度不符合请求')
        elif value_type == 'boolean' and not isinstance(value, bool):
            raise ValueError('请选择是或否')
        elif value_type in {'number', 'integer'}:
            if isinstance(value, bool) or not isinstance(value, (int, float)) or value_type == 'integer' and not isinstance(value, int):
                raise ValueError('请填写有效数字')
            if not math.isfinite(value):
                raise ValueError('数字必须为有限值')
            if value < field.get('minimum', float('-inf')) or value > field.get('maximum', float('inf')):
                raise ValueError('数字超出请求范围')
        elif value_type == 'array':
            allowed = [x['value'] for x in options(field.get('items') or {})]
            if not isinstance(value, list) or any(x not in allowed for x in value) or len(value) != len(set(value)):
                raise ValueError('多选值不符合原请求')
            if not field.get('minItems', 0) <= len(value) <= field.get('maxItems', len(allowed)):
                raise ValueError('多选数量不符合原请求')
    if len(json.dumps(content)) > 24000:
        raise ValueError('回复内容过长')
    return content


def response(request: dict, action: str, answers: dict | None = None, content=None):
    if action not in {'accept', 'decline', 'cancel', 'answer'}:
        raise ValueError('无效的处理方式')
    kind, params = METHODS[request['method']], request.get('params') or {}
    if action in {'accept', 'answer'} and not view(request, '')['canAccept']:
        raise ValueError('该请求需要在 Codex 或服务官方界面处理')
    if kind in {'command', 'file'}:
        if action == 'answer':
            raise ValueError('请选择允许、拒绝或取消')
        available = params.get('availableDecisions')
        if available is not None and action not in available:
            raise ValueError('该处理方式不在原请求允许范围内')
        return {'decision': action}
    if kind == 'permissions':
        if action == 'answer':
            raise ValueError('请选择是否允许本次权限')
        return {'permissions': params.get('permissions') or {} if action == 'accept' else {}, 'scope': 'turn'}
    if kind == 'questions':
        if action != 'answer':
            raise ValueError('请明确填写此请求的回答，或停止本轮任务')
        questions, answers = params.get('questions') or [], answers or {}
        if set(answers) != {q['id'] for q in questions}:
            raise ValueError('请逐项回答当前请求')
        result = {}
        for question in questions:
            value = answers[question['id']]
            if not isinstance(value, str) or not value.strip() or len(value) > 12000:
                raise ValueError('请填写有效回答')
            choices = question.get('options') or []
            if choices and not question.get('isOther') and value not in [option['label'] for option in choices]:
                raise ValueError('请选择原请求提供的回答')
            result[question['id']] = {'answers': [value]}
        return {'answers': result}
    if kind == 'mcp':
        if action == 'answer':
            raise ValueError('请明确确认此工具请求')
        if action != 'accept':
            return {'action': action, 'content': None}
        if params.get('mode') == 'url':
            return {'action': 'accept', 'content': None}
        return {'action': 'accept', 'content': validate_form(params.get('requestedSchema') or {}, content or {})}
    raise ValueError('不支持的请求')
