"""Conversation preservation and relevance regressions, without real model calls."""
import asyncio
import copy
import json
import random
import time
import unittest
from unittest.mock import AsyncMock, patch

import test_adapter as adapter
import test_memory as memory_tests
from test_memory import message, scope
from memory.config import parse_settings
from memory.text import automatic_match, cost, trim_history


class ConversationQualityTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = memory_tests.EngineTests.asyncSetUp
    asyncTearDown = memory_tests.EngineTests.asyncTearDown

    async def chat_fixture(self):
        history = []
        for i in range(24):
            body = f"第{i+1}条：" + "今晚大家想一起玩星露谷，我更喜欢钓鱼和装饰农场。上次下矿忘记带食物，大家笑了很久。这次记得提醒我。" * 2
            role = "user" if i % 2 == 0 else "assistant"
            history.append({"role": role, "content": body})
            await self.engine.record(message(body, source=str(i), role=role))
        return history

    async def cards(self):
        for group in ("group_context", "bot_context", "personal_context"):
            self.raw[group] = {"enabled": True, "updates_enabled": True, "automatic_enabled": True}
        await self.engine.db("group_card", scope(), time.time(), content="群内经常一起玩星露谷。" * 50, expected_revision=0)
        await self.engine.db("bot_card", scope(), time.time(), content="查资料时优先使用已经核实的网址。" * 35, expected_revision=0)
        await self.engine.db("personal_card", scope(), "111111", time.time(), 14, 90,
                             values={"confirmed": "喜欢钓鱼和装饰农场。" * 80}, expected_revision=0)

    async def prepare(self, history=(), allowance=16000, query="今晚还玩吗"):
        return await self.engine.prepare(self.engine.current(), scope(), list(history), query,
                                         allowance, current_user="111111")

    async def test_all_24_messages_survive_defaults_empty_and_populated_cards(self):
        history = await self.chat_fixture()
        before = copy.deepcopy(history)
        for mode in ("defaults", "empty", "filled", "filled_explicit_auto"):
            if mode == "empty":
                self.raw.update({k: {"enabled": True, "updates_enabled": True, "automatic_enabled": True}
                                 for k in ("group_context", "bot_context", "personal_context")})
            if mode == "filled":
                await self.cards()
            if mode == "filled_explicit_auto":
                self.raw["retrieval"] = {"automatic_enabled": True}
            native, block, state = await self.prepare(history)
            self.assertEqual(native, before, mode)
            self.assertEqual(history, before)
            self.assertLessEqual(sum(cost(m) for m in native) + cost(block), 16000)
            self.assertNotIn("近期群聊", block)  # No duplicate transcript of retained dialogue.

    async def test_disabled_retrieval_reserves_nothing_and_never_searches(self):
        self.raw["retrieval"] = {"tools_enabled": False, "automatic_enabled": False}
        history = await self.chat_fixture()
        with patch.object(self.engine, "search", new_callable=AsyncMock) as search:
            native, block, state = await self.prepare(history)
        search.assert_not_awaited()
        self.assertEqual(native, history)
        self.assertNotIn("本轮记忆工具额度", block)

    async def test_new_group_chatter_gets_space_and_chronological_order(self):
        self.raw["context"] = {"recent_group_enabled": True}
        history = await self.chat_fixture()
        for i in range(3):
            await self.engine.record(message(f"New group exchange {i}", source=f"fresh{i}", user="222222"))
        native, block, state = await self.prepare(history)
        self.assertEqual(native[-2:], history[-2:])
        rows = json.JSONDecoder().raw_decode(block.split("近期群聊（从早到晚）：\n")[1])[0]["messages"]
        self.assertEqual([r["text"] for r in rows if r["user_id"] == "222222"],
                         [f"New group exchange {i}" for i in range(3)])
        self.assertLessEqual(sum(cost(m) for m in native) + cost(block), 16000)

    async def test_weak_match_never_injected_but_explicit_search_remains_available(self):
        self.raw.update(retrieval={"automatic_enabled": True}, context={"recent_message_limit": 1})
        await self.engine.record(message("今天天气真好，准备去公园散步。", source="old"))
        await self.engine.record(message("晚安", source="recent"))
        _, block, _ = await self.prepare(query="好玩吗")
        self.assertNotIn("公园", block)
        self.assertNotIn("可能用得上的旧消息", block)
        self.assertTrue(await self.engine.search(self.engine.current(), scope(), "好玩吗"))

    async def test_informative_auto_recall_capped_and_no_empty_payload(self):
        self.raw.update(retrieval={"automatic_enabled": True}, context={"recent_message_limit": 1})
        for i in range(8):
            await self.engine.record(message(f"星露谷 note {i}", source=f"old{i}"))
        await self.engine.record(message("晚安", source="recent"))
        _, block, state = await self.prepare(query="星露谷")
        rows = json.JSONDecoder().raw_decode(block.split("可能用得上的旧消息：\n")[1])[0]
        self.assertGreater(len(rows["messages"]), 0)
        self.assertLessEqual(len(rows["messages"]), 3)
        self.assertLessEqual(cost(json.dumps(rows, ensure_ascii=False, separators=(",", ":"))), 1024)
        _, empty, fresh = await self.prepare(query="unmatched_keyword")
        self.assertNotIn("可能用得上的旧消息", empty)

    async def test_semantic_only_hit_is_not_forced_into_automatic_context(self):
        self.raw["retrieval"] = {"automatic_enabled": True}
        unrelated = dict(message("No lexical evidence but synthetic high similarity"), id=1)
        with patch.object(self.engine, "search", new_callable=AsyncMock, return_value=[unrelated]) as search:
            _, block, _ = await self.prepare(query="星露谷")
        search.assert_awaited_once()
        self.assertNotIn("synthetic high similarity", block)

    async def test_greeting_does_not_start_automatic_search(self):
        self.raw["retrieval"] = {"automatic_enabled": True}
        with patch.object(self.engine, "search", new_callable=AsyncMock) as search:
            await self.prepare(query="你好")
        search.assert_not_awaited()

    async def test_populated_cards_leave_native_window_independent(self):
        history = await self.chat_fixture()
        await self.cards()
        self.raw["cross_group"] = {"enabled": True}
        for allowance in (0, 100, 512, 1000, 2500, 4000, 8000, 16000, 32000, 64000):
            native, block, state = await self.engine.prepare(self.engine.current(), scope(shared=None), history,
                                                            "星露谷", allowance, allowance * 2, current_user="111111")
            used = sum(cost(m) for m in native)
            self.assertLessEqual(used, allowance)
            for title in ("本群卡片", "LLM 全局卡片", "当前成员的个人卡片"):
                self.assertIn(title, block)

    async def test_automatic_only_mode_uses_separate_result_limit(self):
        self.raw.update(retrieval={"automatic_enabled": True, "tools_enabled": False},
                        context={"recent_message_limit": 1})
        await self.engine.record(message("星露谷 " + "相关消息" * 300, source="old"))
        await self.engine.record(message("晚安", source="recent"))
        for allowance in (1000, 1600, 2000, 2500, 4000):
            native, block, state = await self.prepare(allowance=allowance, query="星露谷")
            self.assertLessEqual(sum(cost(m) for m in native), allowance)


class DialogueTrimmingTests(unittest.TestCase):
    def test_huge_latest_text_retains_ending_and_preceding_exchange(self):
        history = [{"role": "user", "content": "Which ending did you mean?"},
                   {"role": "assistant", "content": "START:" + "长回复" * 10000 + ":ENDING"}]
        original = copy.deepcopy(history)
        native, used = trim_history(history, 2000)
        self.assertEqual(native[0], history[0])
        self.assertTrue(native[-1]["content"].startswith("START:"))
        self.assertTrue(native[-1]["content"].endswith(":ENDING"))
        self.assertIn("中间已省略", native[-1]["content"])
        self.assertLessEqual(used, 2000)
        self.assertEqual(history, original)

    def test_oversized_tool_exchange_is_atomic_and_does_not_erase_prior_dialogue(self):
        history = [{"role": "user", "content": "A useful recent question"},
                   {"role": "assistant", "tool_calls": [{"id": "other", "function": {"name": "another_tool"}}]},
                   {"role": "tool", "tool_call_id": "other", "content": "large result" * 10000}]
        native, used = trim_history(history, 1000)
        self.assertEqual(native, history[:1])
        self.assertLessEqual(used, 1000)

    def test_complete_tools_and_nontext_messages_are_not_partially_rewritten(self):
        history = [{"role": "user", "content": "question"},
                   {"role": "assistant", "tool_calls": [{"id": "a", "function": {"name": "another_tool"}}]},
                   {"role": "tool", "tool_call_id": "a", "content": "answer"}]
        self.assertEqual(trim_history(history, 2000)[0], history)
        multimodal = {"role": "user", "content": [{"type": "image_url", "image_url": {"url": "x" * 10000}}]}
        self.assertEqual(trim_history([history[0], multimodal], 1000)[0], history[:1])

    def test_excerpt_budget_fuzz_preserves_input_and_valid_unicode(self):
        rng = random.Random(150)
        for _ in range(80):
            history = [{"role": "user", "content": "Hello"},
                       {"role": "assistant", "content": "中文🙂abc" * rng.randint(1, 2000)}]
            original = copy.deepcopy(history)
            allowance = rng.randint(0, 6000)
            native, used = trim_history(history, allowance)
            self.assertLessEqual(used, allowance)
            self.assertEqual(used, sum(cost(m) for m in native))
            self.assertEqual(history, original)

    def test_default_and_saved_auto_recall_and_relevance_gate(self):
        self.assertFalse(parse_settings({}).get("retrieval", "automatic_enabled"))
        self.assertTrue(parse_settings({"retrieval": {"automatic_enabled": True}}).get("retrieval", "automatic_enabled"))
        self.assertFalse(automatic_match("好玩吗", "今天天气真好"))
        self.assertFalse(automatic_match("你觉得这个怎么样", "我们觉得今天天气怎么样"))
        self.assertTrue(automatic_match("今晚玩星露谷吗", "星露谷一起钓鱼"))
        self.assertTrue(automatic_match("原神", "最近玩原神"))


class ConversationAdapterTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = adapter.AdapterTests.asyncSetUp
    asyncTearDown = adapter.AdapterTests.asyncTearDown

    async def test_short_current_query_is_not_expanded_with_other_speakers_topic(self):
        await self.plugin.record_group_message(adapter.Event("Unrelated old topic", "older"))
        event = adapter.Event("原神", "now")
        req = adapter.request()
        original_prompt, persona = req.prompt, req.system_prompt
        with patch.object(self.plugin.engine, "prepare", wraps=self.plugin.engine.prepare) as prepare:
            await self.plugin.assemble_context(event, req)
        self.assertEqual(prepare.await_args.args[3], "原神")
        self.assertEqual((req.prompt, req.system_prompt), (original_prompt, persona))
