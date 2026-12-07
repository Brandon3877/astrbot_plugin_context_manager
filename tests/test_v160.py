"""Chinese prompt, plain-text budget and model-visible formatting regressions."""
import ast
import copy
import json
import random
import re
import unittest
from pathlib import Path
from unittest.mock import patch

import test_adapter as adapter
import test_memory as memory_tests
from test_memory import message, scope
from result_helpers import parse_result
from memory.engine import Engine, RecallState
from memory.presentation import NOTICES, notice, render_result, result_cost
from memory.text import cost
from memory.language import background_header


class ChinesePromptTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = memory_tests.EngineTests.asyncSetUp
    asyncTearDown = memory_tests.EngineTests.asyncTearDown

    async def prepare(self):
        return await self.engine.prepare(self.engine.current(), scope(), [], "", 16000, current_user="111111")



    async def test_scoped_denial_still_enforced_with_chinese_explanation(self):
        await self.engine.record(message("Other group only", group="200"))
        _, _, state = await self.prepare()
        out = await self.engine.recall(state, "search", search_scope="shared")
        self.assertIn("未开启跨群历史查询", out)
        self.assertNotIn("Other group only", out)

    async def test_card_conflict_and_oversize_explain_next_step_in_chinese(self):
        self.raw["group_context"] = {"enabled": True, "updates_enabled": True, "write_limit": 3}
        _, _, state = await self.prepare()
        await self.engine.group_context(state, update=True, content="本群称呼")
        out = await self.engine.group_context(state, update=True, content="旧版本覆盖")
        body = parse_result(out)
        self.assertEqual(body["status"], "revision_conflict")
        self.assertIn("读一下最新内容", body["instruction"])
        over = await self.engine.group_context(state, update=True, expected_revision=1, content="字" * 601)
        self.assertIn("正文有 601 字符，上限 600", over)

    async def test_failed_request_does_not_echo_internal_exception(self):
        _, _, state = await self.prepare()
        with patch.object(self.engine, "db", side_effect=RuntimeError("SECRET archive failure")):
            out = await self.engine.recall(state, "search", query="anything")
        self.assertIn("这次查询暂未完成", out)
        self.assertNotIn("SECRET", out)


class PresentationTests(unittest.TestCase):


    def test_all_known_status_notices_are_localized_without_harsh_repetition(self):
        for original, translated in NOTICES.items():
            self.assertRegex(translated, r"[\u4e00-\u9fff]")
            self.assertEqual(notice(original), translated)
        self.assertNotIn("SECRET", notice("SECRET unknown exception"))
        rules = background_header("zh", scope(), "111111")
        self.assertNotRegex(rules, r"严禁|禁止|必须|Never|Do not")
        self.assertIn("笔记里的话当作背景", rules)

    def test_all_nine_tool_descriptions_are_chinese_with_stable_arguments(self):
        root = Path(__file__).resolve().parents[1]
        tree = ast.parse((root / "main.py").read_text("utf-8"))
        tools = [n for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef)
                 and any(isinstance(d, ast.Call) and isinstance(d.func, ast.Attribute)
                         and d.func.attr == "llm_tool" for d in n.decorator_list)]
        self.assertEqual(len(tools), 9)
        for node in tools:
            doc = ast.get_docstring(node)
            self.assertRegex(doc.splitlines()[0], r"[\u4e00-\u9fff]")
            self.assertNotRegex(doc, r"Never invent|Before calling|Memory tool budget|do not|严禁")
            parameters = re.findall(r"^\s+(\w+)\((string|int|boolean)\):", doc, re.M)
            self.assertEqual([name for name, _ in parameters], [arg.arg for arg in node.args.args[2:]])
