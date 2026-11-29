"""approvals.response / validate_form 的纯单元边界测试，不触碰文件系统与网络。"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from backend.app.drama import approvals

COMMAND = 'item/commandExecution/requestApproval'
FILE = 'item/fileChange/requestApproval'
PERMISSIONS = 'item/permissions/requestApproval'
QUESTIONS = 'item/tool/requestUserInput'
MCP = 'mcpServer/elicitation/request'


def request(method: str, **params) -> dict:
    return {'method': method, 'params': params}


class ResponseCase(unittest.TestCase):
    """response() 的正常路径、受限动作与异常输入。"""

    def test_command_accept_returns_decision(self):
        result = approvals.response(request(COMMAND, command='ls'), 'accept')
        self.assertEqual(result, {'decision': 'accept'}, '命令请求接受时应返回 accept 决策')

    def test_command_decline_and_cancel_return_decision(self):
        self.assertEqual(approvals.response(request(COMMAND), 'decline'),
                         {'decision': 'decline'}, '命令请求拒绝时应返回 decline 决策')
        self.assertEqual(approvals.response(request(COMMAND), 'cancel'),
                         {'decision': 'cancel'}, '命令请求取消时应返回 cancel 决策')

    def test_file_accept_returns_decision(self):
        result = approvals.response(request(FILE, grantRoot='/tmp/x'), 'accept')
        self.assertEqual(result, {'decision': 'accept'}, '文件请求接受时应返回 accept 决策')

    def test_command_answer_rejected(self):
        with self.assertRaises(ValueError) as ctx:
            approvals.response(request(COMMAND), 'answer', answers={'x': 'y'})
        self.assertIn('请选择允许、拒绝或取消', str(ctx.exception), '命令类请求不接受 answer 动作')

    def test_invalid_action_rejected(self):
        with self.assertRaises(ValueError) as ctx:
            approvals.response(request(COMMAND), 'skip')
        self.assertIn('无效的处理方式', str(ctx.exception), '未知动作应报无效处理方式')

    def test_available_decisions_limits_choices(self):
        limited = request(COMMAND, availableDecisions=['decline'])
        with self.assertRaises(ValueError) as ctx:
            approvals.response(limited, 'accept')
        self.assertIn('该处理方式不在原请求允许范围内', str(ctx.exception),
                      '超出 availableDecisions 的动作应被拒绝')
        self.assertEqual(approvals.response(limited, 'decline'),
                         {'decision': 'decline'}, '允许列表内的动作应放行')

    def test_permissions_accept_returns_permissions_with_turn_scope(self):
        permissions = {'network': {'enabled': True}}
        result = approvals.response(request(PERMISSIONS, permissions=permissions), 'accept')
        self.assertEqual(result, {'permissions': permissions, 'scope': 'turn'},
                         '权限请求接受时应回传权限并标记本回合范围')

    def test_permissions_decline_returns_empty_permissions(self):
        result = approvals.response(request(PERMISSIONS, permissions={'network': {'enabled': True}}), 'decline')
        self.assertEqual(result, {'permissions': {}, 'scope': 'turn'}, '权限请求拒绝时不应携带权限内容')

    def test_permissions_answer_rejected(self):
        with self.assertRaises(ValueError) as ctx:
            approvals.response(request(PERMISSIONS), 'answer', answers={})
        self.assertIn('请选择是否允许本次权限', str(ctx.exception), '权限请求不接受 answer 动作')

    def test_questions_answer_maps_each_id(self):
        questions = [{'id': 'q1', 'options': [{'label': '选项A'}]}, {'id': 'q2'}]
        result = approvals.response(request(QUESTIONS, questions=questions), 'answer',
                                    answers={'q1': '选项A', 'q2': '自由填写'})
        self.assertEqual(result, {'answers': {'q1': {'answers': ['选项A']},
                                              'q2': {'answers': ['自由填写']}}},
                         '回答应按问题 id 逐项映射')

    def test_questions_missing_or_extra_answer_rejected(self):
        questions = [{'id': 'q1'}]
        with self.assertRaises(ValueError) as ctx:
            approvals.response(request(QUESTIONS, questions=questions), 'answer', answers={})
        self.assertIn('请逐项回答当前请求', str(ctx.exception), '缺少回答应被拒绝')
        with self.assertRaises(ValueError) as ctx:
            approvals.response(request(QUESTIONS, questions=questions), 'answer',
                               answers={'q1': 'a', 'q2': 'b'})
        self.assertIn('请逐项回答当前请求', str(ctx.exception), '多余回答应被拒绝')

    def test_questions_empty_answer_rejected(self):
        with self.assertRaises(ValueError) as ctx:
            approvals.response(request(QUESTIONS, questions=[{'id': 'q1'}]), 'answer', answers={'q1': '  '})
        self.assertIn('请填写有效回答', str(ctx.exception), '空白回答应被拒绝')

    def test_questions_non_string_answer_rejected(self):
        with self.assertRaises(ValueError) as ctx:
            approvals.response(request(QUESTIONS, questions=[{'id': 'q1'}]), 'answer', answers={'q1': 5})
        self.assertIn('请填写有效回答', str(ctx.exception), '非字符串回答应被拒绝')

    def test_questions_overlong_answer_rejected(self):
        with self.assertRaises(ValueError) as ctx:
            approvals.response(request(QUESTIONS, questions=[{'id': 'q1'}]), 'answer',
                               answers={'q1': '长' * 12001})
        self.assertIn('请填写有效回答', str(ctx.exception), '超过 12000 字的回答应被拒绝')

    def test_questions_choice_must_match_options(self):
        questions = [{'id': 'q1', 'options': [{'label': '选项A'}, {'label': '选项B'}]}]
        with self.assertRaises(ValueError) as ctx:
            approvals.response(request(QUESTIONS, questions=questions), 'answer', answers={'q1': '选项C'})
        self.assertIn('请选择原请求提供的回答', str(ctx.exception), '非候选回答应被拒绝')
        other = [{**questions[0], 'isOther': True}]
        result = approvals.response(request(QUESTIONS, questions=other), 'answer', answers={'q1': '自定义'})
        self.assertEqual(result['answers']['q1']['answers'], ['自定义'], 'isOther 问题允许自定义回答')

    def test_questions_accept_rejected(self):
        with self.assertRaises(ValueError) as ctx:
            approvals.response(request(QUESTIONS, questions=[{'id': 'q1'}]), 'accept')
        self.assertIn('请明确填写此请求的回答', str(ctx.exception), '问题请求只接受 answer 动作')

    def test_questions_secret_requires_official_ui(self):
        questions = [{'id': 'q1', 'isSecret': True}]
        with self.assertRaises(ValueError) as ctx:
            approvals.response(request(QUESTIONS, questions=questions), 'answer', answers={'q1': 'x'})
        self.assertIn('该请求需要在 Codex 或服务官方界面处理', str(ctx.exception), '敏感问题不能在本地应答')

    def test_mcp_form_accept_returns_content(self):
        schema = {'type': 'object', 'properties': {'n': {'type': 'integer'}}}
        result = approvals.response(request(MCP, requestedSchema=schema), 'accept', content={'n': 3})
        self.assertEqual(result, {'action': 'accept', 'content': {'n': 3}}, '表单授权应回传校验后的内容')

    def test_mcp_form_accept_without_content_defaults_to_empty_dict(self):
        schema = {'type': 'object', 'properties': {}}
        result = approvals.response(request(MCP, requestedSchema=schema), 'accept')
        self.assertEqual(result, {'action': 'accept', 'content': {}}, '缺少内容时按空表单接受')

    def test_mcp_form_accept_validates_content(self):
        schema = {'type': 'object', 'properties': {'n': {'type': 'integer', 'minimum': 1, 'maximum': 5}}}
        with self.assertRaises(ValueError) as ctx:
            approvals.response(request(MCP, requestedSchema=schema), 'accept', content={'n': 9})
        self.assertIn('数字超出请求范围', str(ctx.exception), '表单内容应经过 validate_form 校验')

    def test_mcp_url_accept_returns_null_content(self):
        result = approvals.response(request(MCP, mode='url', url='https://example.com/x'), 'accept')
        self.assertEqual(result, {'action': 'accept', 'content': None}, '链接授权接受时内容为空')

    def test_mcp_decline_and_answer(self):
        schema = {'type': 'object', 'properties': {}}
        self.assertEqual(approvals.response(request(MCP, requestedSchema=schema), 'decline'),
                         {'action': 'decline', 'content': None}, '拒绝应原样返回动作且内容为空')
        with self.assertRaises(ValueError) as ctx:
            approvals.response(request(MCP, requestedSchema=schema), 'answer')
        self.assertIn('请明确确认此工具请求', str(ctx.exception), '工具请求不接受 answer 动作')

    def test_empty_request_raises_key_error(self):
        with self.assertRaises(KeyError) as ctx:
            approvals.response({}, 'accept')
        self.assertIn('method', str(ctx.exception), '缺少 method 字段应以 KeyError 失败')

    def test_none_request_raises_type_error(self):
        with self.assertRaises(TypeError):
            approvals.response(None, 'accept')


class ValidateFormCase(unittest.TestCase):
    """validate_form() 的字段类型、最小/最大边界与异常输入。"""

    def test_valid_content_roundtrip(self):
        schema = {'type': 'object', 'properties': {'name': {'type': 'string'}}}
        content = {'name': '示例'}
        self.assertIs(approvals.validate_form(schema, content), content, '合法内容应原样返回')

    def test_unsupported_schema_rejected(self):
        schemas = [{},
                   {'type': 'string', 'properties': {}},
                   {'type': 'object', 'properties': {'x': {'type': 'object'}}},
                   {'type': 'object', 'properties': {'x': {'type': 'array', 'items': {'type': 'string'}}}}]
        for schema in schemas:
            with self.assertRaises(ValueError) as ctx:
                approvals.validate_form(schema, {})
            self.assertIn('不支持的授权表单', str(ctx.exception), '非对象或不支持的字段类型应拒绝')

    def test_schema_none_raises_attribute_error(self):
        with self.assertRaises(AttributeError):
            approvals.validate_form(None, {})

    def test_content_must_be_dict(self):
        for content in [None, [], 'x']:
            with self.assertRaises(ValueError) as ctx:
                approvals.validate_form({'type': 'object', 'properties': {}}, content)
            self.assertIn('不支持的授权表单', str(ctx.exception), '内容必须是字典')

    def test_extra_field_rejected(self):
        schema = {'type': 'object', 'properties': {'a': {'type': 'string'}}}
        with self.assertRaises(ValueError) as ctx:
            approvals.validate_form(schema, {'a': 'x', 'b': 1})
        self.assertIn('回复含未请求的字段', str(ctx.exception), '未请求的字段应被拒绝')

    def test_missing_required_rejected(self):
        schema = {'type': 'object', 'properties': {'a': {'type': 'string'}, 'b': {'type': 'string'}},
                  'required': ['a', 'b']}
        with self.assertRaises(ValueError) as ctx:
            approvals.validate_form(schema, {'a': 'x'})
        self.assertIn('请填写所有必填项', str(ctx.exception), '缺少必填字段应被拒绝')
        with self.assertRaises(ValueError) as ctx:
            approvals.validate_form(schema, {})
        self.assertIn('请填写所有必填项', str(ctx.exception), '空内容同样缺少必填字段')

    def test_empty_content_without_required_accepted(self):
        self.assertEqual(approvals.validate_form({'type': 'object', 'properties': {}}, {}),
                         {}, '无必填项时空内容合法')

    def test_enum_value_restricted(self):
        schema = {'type': 'object', 'properties': {'c': {'type': 'string', 'enum': ['红', '蓝']}}}
        with self.assertRaises(ValueError) as ctx:
            approvals.validate_form(schema, {'c': '绿'})
        self.assertIn('请选择原请求提供的选项', str(ctx.exception), '非法枚举值应被拒绝')
        self.assertEqual(approvals.validate_form(schema, {'c': '红'}), {'c': '红'}, '合法枚举值应通过')

    def test_enum_names_mapping_labels(self):
        field = {'enum': ['a', 'b'], 'enumNames': ['甲']}
        self.assertEqual(approvals.options(field),
                         [{'value': 'a', 'label': '甲'}, {'value': 'b', 'label': 'b'}],
                         '枚举名不足时应回退为枚举值本身')

    def test_one_of_const_options(self):
        field = {'oneOf': [{'const': 1, 'title': '一'}, {'const': 2}]}
        self.assertEqual(approvals.options(field),
                         [{'value': 1, 'label': '一'}, {'value': 2, 'label': '2'}],
                         'oneOf 常量应映射为选项，缺标题时回退为字符串')
        schema = {'type': 'object', 'properties': {'c': field}}
        self.assertEqual(approvals.validate_form(schema, {'c': 1}), {'c': 1}, 'oneOf 合法值应通过')
        with self.assertRaises(ValueError) as ctx:
            approvals.validate_form(schema, {'c': 3})
        self.assertIn('请选择原请求提供的选项', str(ctx.exception), 'oneOf 之外的值应被拒绝')

    def test_string_length_boundaries(self):
        schema = {'type': 'object', 'properties': {'t': {'type': 'string', 'minLength': 2, 'maxLength': 3}}}
        self.assertEqual(approvals.validate_form(schema, {'t': 'ab'}), {'t': 'ab'}, '等于最小长度应通过')
        self.assertEqual(approvals.validate_form(schema, {'t': 'abc'}), {'t': 'abc'}, '等于最大长度应通过')
        with self.assertRaises(ValueError) as ctx:
            approvals.validate_form(schema, {'t': 'a'})
        self.assertIn('文本格式或长度不符合请求', str(ctx.exception), '低于最小长度应被拒绝')
        with self.assertRaises(ValueError) as ctx:
            approvals.validate_form(schema, {'t': 'abcd'})
        self.assertIn('文本格式或长度不符合请求', str(ctx.exception), '超过最大长度应被拒绝')

    def test_string_type_check(self):
        schema = {'type': 'object', 'properties': {'t': {'type': 'string'}}}
        with self.assertRaises(ValueError) as ctx:
            approvals.validate_form(schema, {'t': 5})
        self.assertIn('文本格式或长度不符合请求', str(ctx.exception), '非字符串应被拒绝')

    def test_boolean_type_check(self):
        schema = {'type': 'object', 'properties': {'f': {'type': 'boolean'}}}
        self.assertEqual(approvals.validate_form(schema, {'f': True}), {'f': True}, '布尔值应通过')
        with self.assertRaises(ValueError) as ctx:
            approvals.validate_form(schema, {'f': 1})
        self.assertIn('请选择是或否', str(ctx.exception), '整数不是布尔值，应被拒绝')

    def test_number_range_boundaries(self):
        schema = {'type': 'object', 'properties': {'v': {'type': 'number', 'minimum': 1, 'maximum': 10}}}
        self.assertEqual(approvals.validate_form(schema, {'v': 1}), {'v': 1}, '等于下界应通过')
        self.assertEqual(approvals.validate_form(schema, {'v': 10}), {'v': 10}, '等于上界应通过')
        with self.assertRaises(ValueError) as ctx:
            approvals.validate_form(schema, {'v': 0.5})
        self.assertIn('数字超出请求范围', str(ctx.exception), '低于下界应被拒绝')
        with self.assertRaises(ValueError) as ctx:
            approvals.validate_form(schema, {'v': 10.5})
        self.assertIn('数字超出请求范围', str(ctx.exception), '高于上界应被拒绝')

    def test_number_must_be_finite(self):
        schema = {'type': 'object', 'properties': {'v': {'type': 'number'}}}
        for value in [float('nan'), float('inf')]:
            with self.assertRaises(ValueError) as ctx:
                approvals.validate_form(schema, {'v': value})
            self.assertIn('数字必须为有限值', str(ctx.exception), 'NaN 与无穷应被拒绝')

    def test_integer_strict_type_check(self):
        schema = {'type': 'object', 'properties': {'v': {'type': 'integer'}}}
        self.assertEqual(approvals.validate_form(schema, {'v': 3}), {'v': 3}, '整数应通过')
        for value in [1.0, True, '3']:
            with self.assertRaises(ValueError) as ctx:
                approvals.validate_form(schema, {'v': value})
            self.assertIn('请填写有效数字', str(ctx.exception), '浮点、布尔与字符串都不是整数')

    def test_array_value_check(self):
        schema = {'type': 'object', 'properties': {'m': {'type': 'array', 'items': {'enum': ['a', 'b']}}}}
        self.assertEqual(approvals.validate_form(schema, {'m': ['a', 'b']}),
                         {'m': ['a', 'b']}, '全部合法多选应通过')
        for content in [{'m': ['a', 'a']}, {'m': ['z']}, {'m': 'ab'}]:
            with self.assertRaises(ValueError) as ctx:
                approvals.validate_form(schema, content)
            self.assertIn('多选值不符合原请求', str(ctx.exception), '重复、越界或非列表多选应被拒绝')

    def test_array_count_boundaries(self):
        schema = {'type': 'object', 'properties': {
            'm': {'type': 'array', 'items': {'enum': ['a', 'b', 'c']}, 'minItems': 2, 'maxItems': 3}}}
        self.assertEqual(approvals.validate_form(schema, {'m': ['a', 'b']}),
                         {'m': ['a', 'b']}, '处于数量区间内应通过')
        with self.assertRaises(ValueError) as ctx:
            approvals.validate_form(schema, {'m': ['a']})
        self.assertIn('多选数量不符合原请求', str(ctx.exception), '低于最小数量应被拒绝')
        wide = {'type': 'object', 'properties': {
            'm': {'type': 'array', 'items': {'enum': ['a', 'b', 'c', 'd']}, 'maxItems': 3}}}
        with self.assertRaises(ValueError) as ctx:
            approvals.validate_form(wide, {'m': ['a', 'b', 'c', 'd']})
        self.assertIn('多选数量不符合原请求', str(ctx.exception), '超过最大数量应被拒绝')

    def test_content_size_limit(self):
        schema = {'type': 'object', 'properties': {'t': {'type': 'string', 'maxLength': 30000}}}
        with self.assertRaises(ValueError) as ctx:
            approvals.validate_form(schema, {'t': 'a' * 24500})
        self.assertIn('回复内容过长', str(ctx.exception), '序列化后超过 24000 字节应被拒绝')


if __name__ == '__main__':
    unittest.main()
