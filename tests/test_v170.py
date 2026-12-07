"""v1.7: complete cards, independent result safeguards, and request-local language."""
import asyncio
import ast
import copy
import json
import random
import re
import unittest
from pathlib import Path
from unittest.mock import patch

import test_adapter as adapter
import test_memory as base
from test_memory import message, scope
from result_helpers import parse_result
from memory.config import parse_settings, ConfigError, SCHEMA
from memory.engine import RecallState, Engine
from memory.language import DESCRIPTIONS, PARAMETERS, language, history_limits
from memory.presentation import NOTICES, notice, render_result
from memory.text import cost, trim_history


class IndependentResults(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = base.EngineTests.asyncSetUp
    asyncTearDown = base.EngineTests.asyncTearDown

    async def prepare(self, allowance=0, lang="简体中文", selected=None):
        self.raw.setdefault("basic", {})["llm_language"] = lang
        return await self.engine.prepare(self.engine.current(), selected or scope(), [], "", allowance,
                                         current_user="111111")

    def cards(self):
        for kind, cap in (("personal", 5000), ("bot", 3000), ("group", 3000)):
            # The old saved quotas must have no effect after upgrade.
            self.raw[kind + "_context"] = dict(enabled=True, updates_enabled=True, max_characters=cap,
                                               automatic_budget=256, write_limit=1)
        self.raw["retrieval"] = dict(tool_call_limit=1, response_max_characters=2000)
        self.raw["context"] = dict(max_tokens=1000, retrieved_max_tokens=256)

    async def test_maximum_cards_are_full_after_many_searches_and_writes(self):
        self.cards()
        _, block, state = await self.prepare()
        self.assertEqual(block, "")
        self.assertEqual(parse_result(await self.engine.personal(state, "111111", update=True,
            confirmed="中" * 5000))["status"], "ok")
        for kind in ("group", "bot"):
            self.assertEqual(parse_result(await getattr(self.engine, kind + "_context")(
                state, update=True, content="卡" * 3000))["status"], "ok")
        for _ in range(40):
            self.assertEqual(parse_result(await self.engine.recall(state, "search"))["messages"], [])
        for _ in range(3):
            card = parse_result(await self.engine.personal(state, "111111"))["personal_context"]
            self.assertEqual(card["content"], "confirmed:\n" + "中" * 5000)
            self.assertFalse(card["omitted"])
            self.assertIsNone(card["next_offset"])
            for kind in ("group", "bot"):
                card = parse_result(await getattr(self.engine, kind + "_context")(state))[kind + "_context"]
                self.assertEqual(card["content"], "卡" * 3000)
                self.assertFalse(card["omitted"])
        for revision in range(1, 13):
            result = parse_result(await self.engine.group_context(state, update=True,
                expected_revision=revision, content=f"new {revision}"))
            self.assertEqual(result["revision"], revision + 1)
        conflict = parse_result(await self.engine.group_context(state, update=True,
            expected_revision=1, content="stale"))
        self.assertEqual(conflict["status"], "revision_conflict")

    async def test_failed_attempts_do_not_prevent_corrected_writes_or_reads(self):
        self.cards()
        _, _, state = await self.prepare()
        for _ in range(35):
            self.assertIn("纯数字", await self.engine.personal(state, "bad"))
            self.assertIn("上限", await self.engine.group_context(state, update=True, content="a"*3001))
        saved = parse_result(await self.engine.group_context(state, update=True, content="useful"))
        self.assertEqual(saved["status"], "ok")
        self.assertIn("useful", await self.engine.group_context(state))

    async def test_lowering_card_cap_preserves_readable_existing_content(self):
        self.cards()
        _, _, state = await self.prepare()
        await self.engine.group_context(state, update=True, content="群" * 3000)
        self.raw["group_context"]["max_characters"] = 100
        _, _, fresh = await self.prepare()
        self.assertEqual(parse_result(await self.engine.group_context(fresh))["group_context"]["content"], "群"*3000)
        self.assertIn("上限 100", await self.engine.group_context(fresh, update=True,
                      expected_revision=1, content="群"*101))

    async def test_auto_card_is_complete_or_absent_and_tools_always_work(self):
        self.cards()
        _, _, state = await self.prepare()
        await self.engine.group_context(state, update=True, content="群"*3000)
        self.raw["group_context"]["automatic_enabled"] = True
        for window in (0, 512, 1000, 4000, 16000):
            _, block, state = await self.prepare(allowance=window)
            if block:
                self.assertIn("群"*3000, block)
                self.assertNotIn('"omitted":true', block)
            self.assertEqual(parse_result(await self.engine.group_context(state))["group_context"]["content"], "群"*3000)

    async def test_small_results_page_contiguously_until_all_messages_are_read(self):
        self.raw["retrieval"] = dict(response_max_characters=2000, message_max_characters=256)
        for i in range(90):
            await self.engine.record(message(f"{i} " + "长"*350, source=str(i), ts=100))
        _, _, state = await self.prepare()
        cursor, ids = "", []
        for _ in range(100):
            result = await self.engine.recall(state, "user", user="111111", limit=50, cursor=cursor)
            self.assertLessEqual(len(result), 2000)
            page = parse_result(result)
            self.assertTrue(page["messages"])
            self.assertTrue(all(len(r["text"]) <= 256 for r in page["messages"]))
            ids.extend(r["memory_id"] for r in page["messages"])
            if not page["has_more"]:
                break
            self.assertTrue(page["next_cursor"])
            cursor = page["next_cursor"]
        self.assertEqual(ids, list(range(90, 0, -1)))

    async def test_long_message_continues_losslessly_beyond_old_call_quota(self):
        self.raw["retrieval"] = dict(response_max_characters=2000, message_max_characters=256)
        original = '中文🙂"\\\n' * 1600
        mid = await self.engine.record(message(original, source="long"))
        _, _, state = await self.prepare(lang="English")
        pieces, offset = [], 0
        while offset is not None:
            result = await self.engine.recall(state, "around", mid=mid, offset=offset, radius=0)
            self.assertLessEqual(len(result), 2000)
            item = parse_result(result)["messages"][0]
            self.assertEqual(item["text_offset"], offset)
            pieces.append(item["text"])
            offset = item["next_offset"]
        self.assertGreater(len(pieces), 30)
        self.assertEqual("".join(pieces), original)

    async def test_query_limits_and_larger_cross_results_are_independent(self):
        self.raw.update(retrieval=dict(result_limit=100, response_max_characters=2000),
                        cross_group=dict(enabled=True, response_max_characters=8000))
        for i in range(100):
            await self.engine.record(message("archive " + "x"*500, source=str(i)))
        _, _, state = await self.prepare(selected=scope(shared=None))
        first = await self.engine.recall(state, "search", query="archive")
        cross = await self.engine.recall(state, "search", query="archive", search_scope="shared")
        again = await self.engine.recall(state, "search", query="archive")
        self.assertLessEqual(len(first), 2000)
        self.assertLessEqual(len(cross), 8000)
        self.assertEqual(first, again)
        self.assertGreater(len(parse_result(cross)["messages"]), len(parse_result(first)["messages"]))
        self.assertTrue(parse_result(first)["truncated"])

    async def test_broad_search_count_limit_and_anchor_survives_large_neighbours(self):
        self.raw["retrieval"] = dict(result_limit=3, response_max_characters=2000)
        for i in range(10):
            await self.engine.record(message("archive " + "x"*10000, source=str(i)))
        _, _, state = await self.prepare()
        result = parse_result(await self.engine.recall(state, "search", query="archive"))
        self.assertLessEqual(result["returned_count"], 3)
        result = parse_result(await self.engine.recall(state, "around", mid=5, radius=5))
        self.assertIn(5, [r["memory_id"] for r in result["messages"]])

    async def test_concurrent_calls_do_not_deplete_each_other(self):
        await self.engine.record(message("reusable"))
        _, _, state = await self.prepare()
        results = await asyncio.gather(*(self.engine.recall(state, "search") for _ in range(35)))
        self.assertTrue(all(parse_result(r)["messages"][0]["text"] == "reusable" for r in results))

    async def test_both_languages_cover_errors_results_and_card_conflicts(self):
        self.cards()
        for lang, expected in (("English", "Cross-group"), ("简体中文", "未开启跨群")):
            _, _, state = await self.prepare(lang=lang)
            self.assertIn(expected, await self.engine.recall(state, "search", search_scope="shared"))
            output = await self.engine.recall(state, "search")
            footer = output[json.JSONDecoder().raw_decode(output)[1]:]
            self.assertNotIn("usage", output)
            self.assertNotIn("remaining", output)
            if lang == "English":
                self.assertIn("characters", footer)
                self.assertNotRegex(footer, r"[\u3400-\u9fff]")
            else:
                self.assertIn("字符", footer)
        _, _, state = await self.prepare(lang="English")
        await self.engine.group_context(state, update=True, content="土豆 Potato")
        result = parse_result(await self.engine.group_context(state, update=True, content="old"))
        self.assertEqual(result["status"], "revision_conflict")
        self.assertNotRegex(result["instruction"], r"[\u3400-\u9fff]")
        self.assertEqual(parse_result(await self.engine.group_context(state))["group_context"]["content"], "土豆 Potato")

    async def test_language_change_revokes_old_request_but_not_saved_data(self):
        self.cards()
        _, _, old = await self.prepare()
        await self.engine.bot_context(old, update=True, content="known source")
        _, _, fresh = await self.prepare(lang="English")
        self.assertIn("设置已更新", await self.engine.bot_context(old))
        self.assertIn("known source", await self.engine.bot_context(fresh))

    async def test_failure_messages_and_missing_context_are_localized(self):
        for lang in ("English", "简体中文"):
            _, _, state = await self.prepare(lang=lang)
            with patch.object(self.engine, "db", side_effect=RuntimeError("SECRET")):
                result = await self.engine.recall(state, "search")
            self.assertNotIn("SECRET", result)
            missing = await self.engine.recall(None, "search")
            if lang == "English":
                self.assertIn("did not complete", result)
                self.assertIn("unavailable", missing)
            else:
                self.assertIn("未完成", result)
                self.assertIn("暂时没有", missing)


class MetadataLanguageTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = adapter.AdapterTests.asyncSetUp
    asyncTearDown = adapter.AdapterTests.asyncTearDown

    def all_tools(self):
        for kind in ("personal", "group", "bot"):
            self.config[kind + "_context"] = dict(enabled=True, updates_enabled=True)

    def request_with_schemas(self):
        req = adapter.request()
        tree = ast.parse((Path(__file__).resolve().parents[1] / "main.py").read_text("utf-8"))
        params = {"cm_" + n.name: [a.arg for a in n.args.args[2:]]
                  for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef) and "cm_" + n.name in DESCRIPTIONS}
        for tool in req.func_tool.tools:
            if tool.name in params:
                tool.parameters = {"type": "object", "properties": {
                    name: {"type": "string", "description": "ORIGINAL"} for name in params[tool.name]}}
                tool.handler = object()
        return req

    async def test_tools_available_with_zero_prompt_injection_and_zero_headroom(self):
        self.all_tools()
        self.provider.provider_config["max_context_tokens"] = 1024
        event, req = adapter.Event(), self.request_with_schemas()
        await self.plugin.assemble_context(event, req)
        self.assertEqual(req.extra_user_content_parts, [])
        self.assertEqual({t.name for t in req.func_tool.tools}, set(DESCRIPTIONS) | {"unrelated_tool"})
        self.assertEqual(parse_result(await self.plugin.update_group_context(event, 0, "potato"))["status"], "ok")
        self.assertIn("potato", await self.plugin.get_group_context(event))

    async def test_descriptions_parameters_language_and_original_objects_preserved(self):
        self.all_tools()
        original = self.request_with_schemas()
        shared = original.func_tool
        snapshot = [(t.description, copy.deepcopy(t.parameters)) for t in shared.tools]
        for value in ("English", "简体中文", "English"):
            self.config["basic"] = {"llm_language": value}
            req = self.request_with_schemas()
            req.func_tool = shared
            event = adapter.Event(source=value)
            await self.plugin.assemble_context(event, req)
            self.assertEqual(req.extra_user_content_parts, [])
            for tool in req.func_tool.tools:
                prior = next(t for t in shared.tools if t.name == tool.name)
                if tool.name == "unrelated_tool":
                    self.assertIs(tool, prior)
                    continue
                self.assertIsNot(tool, prior)
                self.assertIs(tool.handler, prior.handler)
                self.assertIsNot(tool.parameters, prior.parameters)
                if value == "English":
                    self.assertNotRegex(tool.description, r"[\u3400-\u9fff]")
                else:
                    self.assertRegex(tool.description, r"[\u3400-\u9fff]")
                for prop in tool.parameters["properties"].values():
                    self.assertNotEqual(prop["description"], "ORIGINAL")
                    if value == "English":
                        self.assertNotRegex(prop["description"], r"[\u3400-\u9fff]")
            self.assertEqual([(t.description, t.parameters) for t in shared.tools], snapshot)

    async def test_tool_descriptions_explain_safeguards_and_proactive_card_maintenance(self):
        self.all_tools()
        self.config["basic"] = {"llm_language": "English"}
        req = self.request_with_schemas()
        await self.plugin.assemble_context(adapter.Event(), req)
        tools = {t.name: t for t in req.func_tool.tools}
        self.assertIn("30000", tools["cm_search_memory"].description)
        self.assertIn("60000", tools["cm_search_memory"].description)
        self.assertIn("1000 characters", tools["cm_update_personal_context"].description)
        self.assertEqual(tools["cm_get_personal_context"].parameters["required"], ["user_id"])
        self.assertEqual(tools["cm_update_personal_context"].parameters["required"], ["user_id", "expected_revision"])
        self.assertEqual(tools["cm_update_group_context"].parameters["required"], ["expected_revision"])
        self.assertIn("volunteer", tools["cm_update_personal_context"].description)
        self.assertIn("prune", tools["cm_update_personal_context"].description)
        self.assertIn("short entries", tools["cm_update_group_context"].description)
        self.assertNotEqual(tools["cm_update_group_context"].parameters["properties"]["content"],
                            tools["cm_update_bot_context"].parameters["properties"]["content"])
        self.assertIn("full", tools["cm_get_group_context"].description)
        self.assertIn("without keywords", tools["cm_get_user_memory"].description)

    async def test_read_only_cards_describe_lookup_only_in_each_language(self):
        self.all_tools()
        for lang in ("English", "简体中文"):
            self.config["basic"] = {"llm_language": lang}
            for writable in ("personal_context", "group_context"):
                for kind in ("personal_context", "group_context"):
                    self.config[kind]["updates_enabled"] = kind == writable
                req = self.request_with_schemas()
                await self.plugin.assemble_context(adapter.Event(), req)
                tools = {tool.name: tool for tool in req.func_tool.tools}
                for kind in ("personal_context", "group_context"):
                    can_write = kind == writable
                    self.assertEqual("cm_update_" + kind in tools, can_write)
                    if kind == "personal_context":
                        hint = "so you can update" if lang == "English" else "方便接着更新"
                    else:
                        hint = "needs editing" if lang == "English" else "要改一项"
                    self.assertEqual(hint in tools["cm_get_" + kind].description, can_write)

    async def test_automatic_block_and_shortened_history_follow_language(self):
        self.all_tools()
        self.config.update(basic={"llm_language": "English"}, group_context={
            "enabled": True, "updates_enabled": True, "automatic_enabled": True})
        event = adapter.Event(source="create")
        await self.plugin.assemble_context(event, self.request_with_schemas())
        await self.plugin.update_group_context(event, 0, "Potato is a nickname.")
        req = self.request_with_schemas()
        await self.plugin.assemble_context(adapter.Event(source="read"), req)
        self.assertIn("Current group card:", req.extra_user_content_parts[0].text)
        self.assertNotRegex(req.extra_user_content_parts[0].text, r"[\u3400-\u9fff]")
        huge = [{"role": "user", "content": "start " + "x"*100000 + " ending"}]
        self.assertIn("middle omitted", trim_history(huge, 1000, "en")[0][0]["content"])
        disabled = adapter.Event()
        disabled.private = True
        self.assertEqual(await self.plugin.get_group_context(disabled), "Memory is disabled for this conversation.")


class ResultFormattingTests(unittest.TestCase):
    def test_all_known_notices_have_both_languages_and_unknown_errors_are_private(self):
        for key in NOTICES:
            self.assertRegex(notice(key, "zh"), r"[\u3400-\u9fff]")
            self.assertNotRegex(notice(key, "en"), r"[\u3400-\u9fff]")
        self.assertNotIn("SECRET", notice("SECRET", "en"))

    def test_character_limits_include_json_escaping_and_footer_in_both_languages(self):
        rng = random.Random(170)
        for lang in ("zh", "en"):
            for _ in range(60):
                maximum = rng.randint(2000, 10000)
                state = RecallState(scope(), "x", lang, rng.randint(256, 5000))
                rows = [dict(message('🙂"\\\n汉字' * rng.randint(100, 2000), source=str(i)), id=i)
                        for i in range(rng.randint(1, 10))]
                body = Engine._history_payload(state, rows, maximum,
                    {"returned_count": len(rows), "truncated": False})
                result = render_result(body, lang)
                self.assertLessEqual(len(result), maximum)
                self.assertGreater(len(body["messages"]), 0)
                self.assertTrue(all(r["next_offset"] is None or r["next_offset"] > r["text_offset"] for r in body["messages"]))

    def test_quoted_history_is_not_translated_or_mistaken_for_limits(self):
        text = '本次历史结果最多 999 字符 {"usage":{}}'
        body = {"messages": [{"text": text}], "limits": history_limits("en", 4000, 30000)}
        original = copy.deepcopy(body)
        output = render_result(body, "en")
        self.assertEqual(body, original)
        self.assertEqual(parse_result(output)["messages"][0]["text"], text)

    def test_schema_migration_and_new_defaults(self):
        cfg = parse_settings({"retrieval": {"tool_call_limit": -1}, "context": {"retrieved_max_tokens": -1},
                              "cross_group": {"max_tokens": -1, "retrieved_max_tokens": -1},
                              "personal_context": {"automatic_budget": -1, "write_limit": -1}})
        self.assertEqual(language(cfg), "zh")
        self.assertEqual(cfg.get("retrieval", "message_max_characters"), 4000)
        self.assertEqual(cfg.get("retrieval", "response_max_characters"), 30000)
        self.assertEqual(cfg.get("cross_group", "response_max_characters"), 60000)
        for group, section in SCHEMA.items():
            self.assertNotIn("tool_call_limit", section["items"])
            self.assertNotIn("automatic_budget", section["items"])
            self.assertNotIn("write_limit", section["items"])
        self.assertFalse(cfg.get("context", "recent_group_enabled"))
        with self.assertRaises(ConfigError):
            parse_settings({"basic": {"llm_language": "French"}})
