"""Model-initiated literal searches against temporary QQ history."""
import json
import unittest
from unittest.mock import AsyncMock, patch

import test_adapter as adapter
from memory.query import parse_query


class ExpressionTests(unittest.TestCase):
    def test_adjacent_slashes_and_group_precedence(self):
        cases = [
            ("A/B", ["a/b"], ["a b", "a"]),
            ("A///B", ["a", "b"], ["a1", "c"]),
            ("A //B", ["a then //b"], ["a b", "a", "b"]),
            ("A// B", ["a// then b"], ["a b", "a", "b"]),
            ("[GPT //Gemini]", ["gpt also //gemini"], ["GPT and Gemini", "Gemini"]),
            ("'A'// 'B C'", ["A// plus b c"], ["A plus b c"]),
            ("A //\"B C\"", ["a and //B C"], ["a and //b c", "A B C"]),
            ("A // B", ["a b //"], ["a b", "//b"]),
            ("(A B)//[C D]", ["a b", "c d"], ["a d", "b c"]),
            ("A//B C//D", ["c a", "b d"], ["a b", "d c"]),
            ("'a/b//c'", ["A/B//C"], ["a/b", "c"]),
            ("'A  B'", ["a  b"], ["a b"]),
            ('"New Game"', ["New Game"], ["new game", "New Games"]),
            ("steam", ["用Steam玩", "steam!" ], ["Steamboat", "steam_id"]),
            ("星露谷", ["聊星露谷联机"], ["星星", "去露营", "谷物"]),
            ("猫//dog", ["dog", "养猫"], ["dogma"]),
            ('"C++"//"C#"', ["C++", "C#"], ["C", "c++"]),
            ("'don\\'t'", ["DON'T"], ["dont"]),
            ("'https://a.b/x'", ["HTTPS://A.B/X"], ["https:", "a.b/x"]),
        ]
        for q, yes, no in cases:
            with self.subTest(query=q):
                expr = parse_query(q)
                for message in yes:
                    self.assertGreaterEqual(expr.find(message), 0, message)
                for message in no:
                    self.assertEqual(expr.find(message), -1, message)


class ToolSearchTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = adapter.AdapterTests.asyncSetUp
    asyncTearDown = adapter.AdapterTests.asyncTearDown

    async def seed(self, texts, **kwargs):
        for i, text in enumerate(texts):
            await self.plugin.record_group_message(adapter.Event(text, source=str(i), **kwargs))

    async def prepare(self):
        self.event = adapter.Event("look up", source="now")
        await self.plugin.assemble_context(self.event, adapter.request())

    async def search(self, q, **kwargs):
        result = await self.plugin.search_memory(self.event, q, **kwargs)
        return json.JSONDecoder().raw_decode(result)[0]

    async def test_gta_example_in_both_real_tool_results(self):
        await self.seed(["GTA 6 发售日期", "发售时间：grand theft auto 6",
                         "GTA6发售日期", "GTA60发售日期", "今天GTA6联机", "GTA 6 发货时间"])
        await self.prepare()
        q = "'GTA 6'//'Grand Theft Auto 6'//GTA6 发售时间//发售日期"
        result = await self.search(q)
        self.assertEqual([m["text"] for m in result["messages"]],
                         ["GTA6发售日期", "发售时间：grand theft auto 6", "GTA 6 发售日期"])
        own = await self.plugin.get_user_memory(self.event, "111111", query=q)
        self.assertEqual(json.JSONDecoder().raw_decode(own)[0], result)
        self.assertEqual((await self.search('"Grand Theft Auto 6"'))["messages"], [])

    async def test_older_true_match_survives_limit_and_missing_subject_is_empty(self):
        self.config["retrieval"] = {"result_limit": 1}
        await self.seed(["星露谷邀请码是 8327", "去年星露谷的邀请码是 42", "谷物麦片",
                         "今晚看星星", "去露营", "手机摔坏了", "聚餐地点是什么"])
        await self.prepare()
        result = await self.search("星露谷 邀请码")
        self.assertEqual([m["text"] for m in result["messages"]], ["去年星露谷的邀请码是 42"])
        self.assertTrue(result["more_matches"])
        for q in ("月球基地", "星露谷 房间码"):
            self.assertEqual((await self.search(q))["messages"], [])

    async def test_nested_conditions_scope_and_long_message_excerpt(self):
        self.config.update(cross_group={"enabled": True}, retrieval={"message_max_characters": 256})
        await self.seed(["irrelevant", "z"*10000 + " (Steam) 邀请码"], group="200", user="222222")
        await self.seed(["星露谷 房间码"])
        await self.prepare()
        q = "[(Steam 邀请码)//(星露谷 房间码)]"
        self.assertEqual((await self.search(q))["returned_count"], 1)
        out = await self.search(q, user_id="222222", search_scope="group", group_id="200")
        self.assertEqual(out["returned_count"], 1)
        self.assertGreater(out["messages"][0]["text_offset"], 0)
        self.assertIn("Steam) 邀请码", out["messages"][0]["text"])

    async def test_invalid_input_uses_localized_status(self):
        for language, expected in (("English", "quotes"), ("简体中文", "引号")):
            self.config["basic"] = {"llm_language": language}
            await self.prepare()
            for q in ("(x]", '"no end', "()", "''", "[]", "[a", "a)"):
                self.assertIn(expected, (await self.search(q))["status"], q)
            self.assertIn("2000", (await self.search("a"*2001))["status"])
            self.assertIn("32", (await self.search("("*33+"x"+")"*33))["status"])

    async def test_embeddings_are_explicit_even_with_a_provider(self):
        self.config["semantic_search"] = {"enabled": True, "provider_id": "embed"}
        await self.seed(["an unrelated phrase"])
        await self.prepare()
        with patch.object(self.plugin.engine, "embed", new_callable=AsyncMock, return_value=[1., 0.]) as embed:
            self.assertEqual((await self.search("星露谷"))["returned_count"], 0)
            embed.assert_not_awaited()
            await self.search("rural game", semantic=True)
            embed.assert_awaited_once()
        self.config["semantic_search"]["enabled"] = False
        await self.prepare()
        self.assertIn("嵌入", (await self.search("rural game", semantic=True))["status"])

    async def test_query_hint_and_semantic_switch_reach_request_schema(self):
        for enabled, lang in ((False, "简体中文"), (True, "English")):
            self.config.update(basic={"llm_language": lang}, semantic_search={"enabled": enabled, "provider_id": "embed"})
            req = adapter.request()
            for tool in req.func_tool.tools:
                if tool.name in {"cm_search_memory", "cm_get_user_memory"}:
                    tool.parameters = {"properties": {"query": {}, "semantic": {}}, "required": ["semantic"]}
            await self.plugin.assemble_context(adapter.Event(source=lang), req)
            for tool in req.func_tool.tools:
                if tool.name in {"cm_search_memory", "cm_get_user_memory"}:
                    props = tool.parameters["properties"]
                    self.assertIn("//", props["query"]["description"])
                    self.assertIn('"', props["query"]["description"])
                    self.assertEqual("semantic" in props, enabled)
                    self.assertNotIn("semantic", tool.parameters["required"])
