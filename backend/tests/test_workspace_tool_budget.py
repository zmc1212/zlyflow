from __future__ import annotations

import json
import os
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from backend.app.storage import JobStore
from backend.app.workspace_assistant.service import RUN, WorkspaceAssistantService


OWL_PATH = "references/非遗本体.owl"
OWL_TEXT = "<rdf:RDF><owl:Class rdf:about=\"#E12\"/></rdf:RDF>"
RULES_PATH = "references/抽取规则.md"
FINAL_TEXT = "核心知识：缂丝织造使用通经断纬技法。"


def read_reference(path):
    return {"name": "load_skill_reference", "arguments": {"path": path}}


def native_call(call_id, tool):
    return {
        "id": call_id, "type": "function",
        "function": {"name": tool["name"], "arguments": json.dumps(tool["arguments"], ensure_ascii=False)},
    }


class WorkspaceToolBudgetTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        self.llm = Mock()
        self.llm.assistant_models.return_value = ["model-a"]
        self.llm.assistant_capabilities.return_value = {}
        self.llm.availability.return_value = (True, None)
        self.service = WorkspaceAssistantService(JobStore(root / "test.db"), self.llm, root / "uploads")

    def make_skill(self, instructions):
        preview = self.service.preview_package([
            ("knowledge-extraction/SKILL.md", instructions.encode()),
            (f"knowledge-extraction/{RULES_PATH}", "按原文抽取，保留证据。".encode()),
            (f"knowledge-extraction/{OWL_PATH}", OWL_TEXT.encode()),
            ("knowledge-extraction/scripts/ich.py", b"# Prepare local CLI data."),
            ("knowledge-extraction/tests/test_semantics.py", b"# Maintainer tests."),
            ("knowledge-extraction/AGENTS.md", b"# Maintainer instructions."),
            ("knowledge-extraction/assets/icon.svg", b"<svg/>"),
            ("knowledge-extraction/agents/openai.yaml", b"interface: {}"),
        ])
        return self.service.save_resource("alice", {**preview, "scope": "personal"})

    def run_extraction(self, skill=None, **limits):
        if skill is None:
            skill = self.make_skill("根据非遗材料抽取核心知识。")
        session = self.service.create_session("alice", {
            "selections": {"model_id": "model-a", "skill_id": skill["version_id"]},
        })
        attachment = self.service.upload_attachment("alice", "苏州缂丝织造技艺.txt", "缂丝织造使用通经断纬技法。".encode())
        with patch("backend.app.workspace_assistant.service._EXECUTOR.submit"):
            run = self.service.send("alice", session["id"], {
                "text": "请抽取该非遗的核心知识", "client_message_id": "extract-fixture-1",
                "attachment_ids": [attachment["id"]],
            })
        with patch.dict(os.environ, {f"ZLY_AI_VIDEO_STUDIO_ASSISTANT_MAX_{name}": str(limit) for name, limit in limits.items()}):
            self.service.run("alice", run["id"])
        detail = self.service.detail("alice", session["id"])
        return self.service.repo.get("alice", run["id"], RUN), detail["messages"][-1]["parts"]

    def test_declared_references_are_available_for_initial_attachment_reply(self):
        self.llm.assistant_capabilities.return_value = {"native_tools": True}
        self.llm.assistant_chat_with_meta.return_value = SimpleNamespace(content=FINAL_TEXT, tool_calls=[])
        skill = self.make_skill(f"先读 {RULES_PATH}，再依据 {OWL_PATH} 核对。")
        version = self.service.repo.get("alice", skill["version_id"], "resource_version")
        # 模拟旧版导入，OWL 仅保存在原始 ZIP，清单尚未识别其文本类型。
        manifest = [dict(item, kind="binary") if item["path"] == OWL_PATH else item for item in version["package_files"]]
        self.service.repo.update("alice", version, {
            "references": {RULES_PATH: version["references"][RULES_PATH]},
            "package_files": manifest,
        })
        run, parts = self.run_extraction(skill, STEPS=4, TOOL_CALLS=2)

        self.assertEqual(run["status"], "succeeded")
        self.assertIn(FINAL_TEXT, [part.get("text") for part in parts])
        self.assertEqual([part["detail"] for part in parts if part.get("type") == "tool"], [RULES_PATH, OWL_PATH])
        self.llm.assistant_chat_with_meta.assert_called_once()
        messages = self.llm.assistant_chat_with_meta.call_args.args[0]
        self.assertIn("通经断纬", messages[-2]["content"])
        self.assertIn(json.dumps(OWL_TEXT, ensure_ascii=False), messages[-1]["content"])
        self.assertIn("按原文抽取，保留证据。", messages[-1]["content"])

    def test_tool_budget_keeps_owl_and_reserves_final_native_reply(self):
        self.llm.assistant_capabilities.return_value = {"native_tools": True}
        calls = [
            native_call("rules", read_reference(RULES_PATH)),
            native_call("owl", read_reference(OWL_PATH)),
            native_call("extra", {"name": "delegate_task", "arguments": {"task": "再次抽取"}}),
        ]
        requests = []

        def answer(messages, *args, **kwargs):
            requests.append((deepcopy(messages), kwargs["tools"]))
            if len(requests) == 1:
                return SimpleNamespace(content="", tool_calls=calls)
            return SimpleNamespace(content=FINAL_TEXT, tool_calls=[])

        self.llm.assistant_chat_with_meta.side_effect = answer
        run, parts = self.run_extraction(TOOL_CALLS=2, STEPS=4)

        self.assertEqual(run["status"], "succeeded")
        self.assertIn(FINAL_TEXT, [part.get("text") for part in parts])
        self.assertEqual([part["detail"] for part in parts if part.get("type") == "tool"], [RULES_PATH, OWL_PATH])
        self.assertEqual(len(requests), 2)
        initial = requests[0][0][0]["content"]
        self.assertIn(OWL_PATH, initial)
        self.assertIn(RULES_PATH, initial)
        for path in ("package_path", "package_files", "tests/test_semantics.py", "scripts/ich.py", "AGENTS.md", "assets/icon.svg", "agents/openai.yaml"):
            self.assertNotIn(path, initial)
        final_messages, final_tools = requests[1]
        self.assertEqual({tool["function"]["name"] for tool in final_tools}, {"ask_question", "cite_sources"})
        results = {message["tool_call_id"]: message["content"] for message in final_messages if message["role"] == "tool"}
        self.assertEqual(json.loads(results["owl"])["content"], OWL_TEXT)
        self.assertIn("预算", results["extra"])

    def test_repeated_reference_does_not_resend_content_or_continue_reading(self):
        requests = []

        def answer(messages, *args):
            requests.append(deepcopy(messages))
            if len(requests) <= 2:
                path = OWL_PATH if len(requests) == 1 else "./references\\非遗本体.owl"
                return json.dumps({"tool_calls": [read_reference(path)]}, ensure_ascii=False)
            return json.dumps({"text": FINAL_TEXT}, ensure_ascii=False)

        self.llm.assistant_chat.side_effect = answer
        run, parts = self.run_extraction(STEPS=8, TOOL_CALLS=8)

        self.assertEqual(run["status"], "succeeded")
        self.assertEqual([part["detail"] for part in parts if part.get("type") == "tool"], [OWL_PATH])
        self.assertIn(FINAL_TEXT, [part.get("text") for part in parts])
        self.assertEqual(len(requests), 3)
        final_context = "\n".join(message["content"] for message in requests[-1])
        self.assertEqual(final_context.count("owl:Class"), 1)
        self.assertIn("生成最终回复", final_context)

    def test_final_step_ignores_new_tool_requests_in_legacy_reply(self):
        self.service.image_generator = Mock()
        self.llm.assistant_chat.side_effect = [
            json.dumps({"tool_calls": [read_reference(OWL_PATH)]}, ensure_ascii=False),
            json.dumps({"text": FINAL_TEXT, "tool_calls": [{
                "name": "generate_image", "arguments": {"prompt": "额外图片"},
            }]}, ensure_ascii=False),
        ]
        run, parts = self.run_extraction(STEPS=2, TOOL_CALLS=8)

        self.assertEqual(run["status"], "succeeded")
        self.assertIn(FINAL_TEXT, [part.get("text") for part in parts])
        self.service.image_generator.assert_not_called()

    def test_single_attachment_rejects_unneeded_delegation(self):
        self.service.subagents.run = Mock()
        self.llm.assistant_chat.side_effect = [
            json.dumps({"tool_calls": [{"name": "delegate_task", "arguments": {"task": "重复分析"}}]}),
            json.dumps({"text": FINAL_TEXT}),
        ]
        run, _ = self.run_extraction()
        self.assertEqual(run["status"], "succeeded")
        self.service.subagents.run.assert_not_called()

    def test_native_token_pressure_stops_paid_tools(self):
        self.llm.assistant_capabilities.return_value = {"native_tools": True}
        self.service.image_generator = Mock()
        call = native_call("image", {"name": "generate_image", "arguments": {"prompt": "缂丝"}})
        self.llm.assistant_chat_with_meta.side_effect = [
            SimpleNamespace(content="", tool_calls=[call], usage={"total_tokens": 91}),
            SimpleNamespace(content=FINAL_TEXT, tool_calls=[]),
        ]
        run, _ = self.run_extraction(TOKENS=100)
        self.assertEqual(run["status"], "succeeded")
        self.service.image_generator.assert_not_called()
        self.assertEqual({t["function"]["name"] for t in self.llm.assistant_chat_with_meta.call_args.kwargs["tools"]},
                         {"ask_question", "cite_sources"})

    def test_retry_restores_successful_results_without_rebilling_image(self):
        self.service.image_generator = Mock(return_value={"url": "https://example.test/one.png", "job_id": "job1"})
        call = {"name": "generate_image", "arguments": {"prompt": "丝绸"}}
        self.llm.assistant_chat.side_effect = [
            json.dumps({"tool_calls": [read_reference(OWL_PATH), call, call]}),
            TimeoutError("上游超时"),
        ]
        run, _ = self.run_extraction(self.make_skill(f"请先读 {RULES_PATH}"))
        self.assertEqual(run["status"], "failed")
        self.service.image_generator.assert_called_once()
        with patch("backend.app.workspace_assistant.service._EXECUTOR.submit"):
            retry = self.service.retry("alice", run["id"], "retry-workspace-01")
        self.llm.assistant_chat.side_effect = [
            json.dumps({"tool_calls": [{"name": "generate_image", "arguments": {"prompt": "新提示词"}}]}),
            json.dumps({"text": FINAL_TEXT}),
        ]
        self.service.run("alice", retry["id"])
        self.assertEqual(self.service.repo.get("alice", retry["id"], RUN)["status"], "succeeded")
        sent = json.dumps(self.llm.assistant_chat.call_args.args[0], ensure_ascii=False)
        self.assertIn("owl:Class", sent)
        self.assertIn("job1", sent)
        self.assertIn("按原文抽取，保留证据。", sent)
        self.assertIn("由主对话直接分析附件", sent)
        self.service.image_generator.assert_called_once()

    def test_distinct_queries_with_identical_results_stop_exploration(self):
        from backend.app.conversation_runtime.tools import ToolOutcome
        result = {"results": [{"id": "a", "text": "相同片段"}], "total": 1}
        self.service.tools.execute = Mock(return_value=ToolOutcome(True, result, json.dumps(result), 42))
        self.llm.assistant_chat.side_effect = [
            json.dumps({"tool_calls": [{"name": "knowledge_search", "arguments": {"query": str(i)}}]})
            for i in range(4)
        ] + [json.dumps({"text": FINAL_TEXT})]
        run, _ = self.run_extraction()
        self.assertEqual(run["status"], "succeeded")
        self.assertTrue(any("生成最终回复" in msg["content"] for msg in self.llm.assistant_chat.call_args.args[0]))

    def test_multi_attachment_keeps_later_sources_visible(self):
        message = {"parts": [
            {"type": "markdown", "text": "请综合材料"},
            {"type": "attachment", "attachment": {"name": "large.txt"}, "text": "长" * 50000},
            {"type": "attachment", "attachment": {"name": "second.txt"}, "text": "后续重要证据"},
        ]}
        content = self.service._model_history_content(message)
        self.assertIn("后续重要证据", content)
        self.assertIn("未覆盖全文", content)
        self.assertLessEqual(len(content), self.service.assembler.history_chars)
        self.assertEqual(len(message["parts"][1]["text"]), 50000)


class PolicyTests(unittest.TestCase):
    def test_resource_tiers(self):
        from backend.app.workspace_assistant.skill_package import runtime_reference_paths
        paths = ["refs/tests/debug.md", "refs/scripts/test.py", "demo.js", "refs/rules.md", "ontology.owl"]
        self.assertEqual(runtime_reference_paths({"references": dict.fromkeys(paths)}), paths[-2:])

    def test_task_modes(self):
        from backend.app.workspace_assistant.policy import strategy
        for prompt, count, expected in [("你好", 0, "direct"), ("抽取", 1, "single"), ("总结", 2, "batch"),
                                        ("帮我研究", 0, "research"), ("并行处理", 2, "parallel")]:
            parts = [{"type": "markdown", "text": prompt}] + [{"type": "attachment"}] * count
            self.assertEqual(strategy({"parts": parts}), expected)

    def test_canonical_arguments_and_task_dedup(self):
        from backend.app.workspace_assistant.policy import call_key
        self.assertEqual(call_key("test", {"a": [{"x": 1, "y": 2}]}), call_key("test", {"a": [{"y": 2, "x": 1}]}))
        self.assertNotEqual(call_key("test", {"a": [1, 2]}), call_key("test", {"a": [2, 1]}))
        self.assertEqual(call_key("delegate_task", {"task": "核对  证据", "role": "a"}),
                         call_key("delegate_task", {"task": "核对 证据", "role": "b"}))

    def test_time_and_price_pressure(self):
        from backend.app.conversation_runtime import RunState
        from backend.app.workspace_assistant.policy import RunPolicy
        credits = Mock()
        with patch.dict(os.environ, {"ZLY_AI_VIDEO_STUDIO_ASSISTANT_MAX_COST_CNY": "2"}):
            policy = RunPolicy({"parts": [{"type": "markdown", "text": "研究"}]}, RunState(max_seconds=100), credits, "m")
        self.assertTrue(policy.can_delegate(0))
        credits.call_usage_meta.return_value = {"cost_cny": "1.65"}
        policy.account({"total_tokens": 50})
        self.assertFalse(policy.can_delegate(policy.pressure({})))
        policy.state.started_at -= 91
        self.assertTrue(policy.block("knowledge_search", {"query": "a"}, {}))
