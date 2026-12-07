"""Offline automatic-loading and persisted conversation-cadence regressions."""
import asyncio
import copy
import json
import time
import types
import unittest
from dataclasses import replace
from unittest.mock import AsyncMock, patch

import test_adapter
import test_memory
from test_adapter import Event, PLUGIN, request
from test_memory import message, scope
from test_v140 import response
from memory.config import ConfigError, parse_settings
from memory.store import Store
from memory.text import cost


class AutomaticLoadingTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = test_memory.EngineTests.asyncSetUp
    asyncTearDown = test_memory.EngineTests.asyncTearDown

    async def cards(self):
        for kind in ("personal", "bot", "group"):
            self.raw[kind + "_context"] = {"enabled": True, "automatic_enabled": True}
        await self.engine.db("personal_card", scope(), "111111", time.time(), 14, 90,
                             values={"confirmed": "PERSONAL_NOTE"}, expected_revision=0)
        await self.engine.db("bot_card", scope(), time.time(), content="BOT_NOTE", expected_revision=0)
        await self.engine.db("group_card", scope(), time.time(), content="GROUP_NOTE", expected_revision=0)

    async def prepare(self, history=(), current_scope=None, **kwargs):
        return await self.engine.prepare(self.engine.current(), current_scope or scope(), list(history),
                                         "specifickeyword", 16000, current_user="111111", **kwargs)

    async def test_saturated_native_cannot_starve_any_automatic_source(self):
        await self.cards()
        self.raw["context"] = {"recent_group_enabled": True, "recent_message_limit": 1}
        self.raw["retrieval"] = {"automatic_enabled": True}
        await self.engine.record(message("specifickeyword old evidence", source="old"))
        await self.engine.record(message("NEW_GROUP_MESSAGE", source="new"))
        history = [{"role": "user" if n % 2 == 0 else "assistant", "content": f"{n}:" + "中" * 300} for n in range(80)]
        original = copy.deepcopy(history)
        native, block, state = await self.prepare(history, current_event="[Poke / 戳一戳: 111111 -> 222222]")
        self.assertLessEqual(sum(cost(m) for m in native), 16000)
        self.assertGreater(sum(cost(m) for m in native), 15000)
        self.assertEqual(history, original)
        for text in ("PERSONAL_NOTE", "BOT_NOTE", "GROUP_NOTE", "NEW_GROUP_MESSAGE",
                     "specifickeyword old evidence", "111111 -> 222222"):
            self.assertIn(text, block)

    async def test_huge_recent_transcript_is_bounded_without_displacing_cards(self):
        await self.cards()
        self.raw["context"] = {"recent_group_enabled": True, "recent_message_limit": 3}
        self.raw["retrieval"] = {"response_max_characters": 2000, "message_max_characters": 256}
        for n in range(8):
            await self.engine.record(message(f"ROW{n} " + "长" * 5000, source=str(n)))
        _, block, _ = await self.prepare()
        payload, _ = json.JSONDecoder().raw_decode(block.split("近期群聊（从早到晚）：\n")[1])
        self.assertLessEqual(len(json.dumps(payload, ensure_ascii=False, separators=(",", ":"))), 2000)
        self.assertTrue(payload["truncated"])
        self.assertLessEqual(len(payload["messages"]), 3)
        self.assertIn("ROW7", block)
        self.assertNotIn("ROW0", block)
        self.assertTrue(all(len(row["text"]) <= 256 for row in payload["messages"]))
        for text in ("PERSONAL_NOTE", "BOT_NOTE", "GROUP_NOTE"):
            self.assertIn(text, block)

    async def test_each_source_failure_preserves_other_sources_and_tools(self):
        await self.cards()
        self.raw["context"] = {"recent_group_enabled": True}
        await self.engine.record(message("NEW_GROUP_MESSAGE"))
        original = self.engine.db
        for failed, missing in (("recent", "NEW_GROUP_MESSAGE"), ("bot_card", "BOT_NOTE"),
                                ("group_card", "GROUP_NOTE"), ("personal_card", "PERSONAL_NOTE")):
            async def fail_one(method, *args, **kwargs):
                if method == failed:
                    raise RuntimeError("private diagnostic")
                return await original(method, *args, **kwargs)
            with patch.object(self.engine, "db", side_effect=fail_one):
                _, block, state = await self.prepare()
            self.assertNotIn(missing, block)
            self.assertNotIn("private diagnostic", block)
            for text in ("NEW_GROUP_MESSAGE", "BOT_NOTE", "GROUP_NOTE", "PERSONAL_NOTE"):
                if text != missing:
                    self.assertIn(text, block)
            self.assertIn("BOT_NOTE", await self.engine.bot_context(state))

    async def test_progress_and_automatic_search_failure_do_not_hide_cards(self):
        await self.cards()
        self.raw["retrieval"] = {"automatic_enabled": True}
        original = self.engine.db
        async def fail_progress(method, *args, **kwargs):
            if method == "conversation_progress":
                raise RuntimeError("private failure")
            return await original(method, *args, **kwargs)
        with patch.object(self.engine, "db", side_effect=fail_progress), patch.object(
                self.engine, "search", new_callable=AsyncMock, side_effect=RuntimeError("private failure")):
            _, block, state = await self.prepare(conversation="conv", request_key="r")
        self.assertIn("PERSONAL_NOTE", block)
        self.assertIn("BOT_NOTE", block)
        self.assertEqual(state.automatic["retrieval"], "error")
        self.assertEqual(state.observed_round, 0)

    async def test_boundary_preserves_inflight_messages_and_failed_requests(self):
        self.raw["context"] = {"recent_group_enabled": True}
        await self.engine.record(message("OLD_CHATTER", source="old"))
        trigger = await self.engine.record(message("FIRST_TRIGGER", source="first"))
        _, first_block, first = await self.prepare(current_scope=scope(cutoff=trigger-1),
                                                  conversation="conv", request_key="first")
        self.assertIn("OLD_CHATTER", first_block)
        self.assertNotIn("FIRST_TRIGGER", first_block)
        await self.engine.record(message("DURING_GENERATION", source="during"))
        await self.engine.complete(first)
        await self.engine.record(message("AFTER_REPLY", source="after"))
        await self.engine.record(message("FOREIGN_GROUP", source="foreign", group="200"))
        next_id = await self.engine.record(message("SECOND_TRIGGER", source="second"))
        _, block, _ = await self.prepare(current_scope=scope(cutoff=next_id-1),
                                        conversation="conv", request_key="second")
        for text in ("OLD_CHATTER", "FIRST_TRIGGER", "SECOND_TRIGGER", "FOREIGN_GROUP"):
            self.assertNotIn(text, block)
        self.assertLess(block.index("DURING_GENERATION"), block.index("AFTER_REPLY"))
        retry_id = await self.engine.record(message("RETRY_TRIGGER", source="retry"))
        _, retry, _ = await self.prepare(current_scope=scope(cutoff=retry_id-1),
                                         conversation="conv", request_key="retry")
        self.assertIn("DURING_GENERATION", retry)
        self.assertIn("SECOND_TRIGGER", retry)

    async def test_new_repeated_human_words_survive_after_known_boundary(self):
        self.raw["context"] = {"recent_group_enabled": True}
        trigger = await self.engine.record(message("start", source="start"))
        _, _, first = await self.prepare(current_scope=scope(cutoff=trigger-1), conversation="conv", request_key="start")
        await self.engine.complete(first)
        await self.engine.record(message("same words", source="new"))
        await self.engine.record(message("bot reply", user="999999", role="assistant", source="bot"))
        history = [{"role": "user", "content": "same words"}, {"role": "assistant", "content": "bot reply"}]
        _, block, _ = await self.prepare(history, conversation="conv", request_key="next")
        self.assertIn("same words", block)
        self.assertNotIn("bot reply", block)

    async def test_retention_and_reused_row_id_fall_back_to_recent_window(self):
        self.raw["context"] = {"recent_group_enabled": True}
        trigger = await self.engine.record(message("old trigger", source="old"))
        _, _, first = await self.prepare(current_scope=scope(cutoff=trigger-1), conversation="conv", request_key="old")
        await self.engine.complete(first)
        with self.engine.store.connect() as db:
            db.execute("DELETE FROM messages")
        reused = await self.engine.record(message("NEW_AFTER_RETENTION", source="new"))
        self.assertEqual(reused, trigger)
        _, block, _ = await self.prepare(conversation="conv", request_key="next")
        self.assertIn("NEW_AFTER_RETENTION", block)

    async def test_schema_five_upgrade_preserves_archive_and_cards(self):
        await self.cards()
        mid = await self.engine.record(message("saved message"))
        with self.engine.store.connect() as db:
            db.execute("DROP TABLE personal_load_progress")
            db.execute("DROP TABLE conversation_progress")
            db.execute("PRAGMA user_version=5")
        upgraded = Store(self.engine.path)
        self.assertEqual(upgraded.search(scope(), "", 1)[0]["id"], mid)
        self.assertEqual(upgraded.bot_card(scope(), time.time())["content"], "BOT_NOTE")
        self.assertEqual(upgraded.group_card(scope(), time.time())["content"], "GROUP_NOTE")
        self.assertEqual(upgraded.personal_card(scope(), "111111", time.time(), 14, 90)["sections"]["confirmed"], "PERSONAL_NOTE")
        self.assertEqual(upgraded.conversation_progress(scope(), "conv", "111111"),
                         {"rounds": 0, "loaded_round": None, "recent_after": 0,
                          "card_loaded_rounds": {"bot": None, "group": None}})
        with upgraded.connect() as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 7)


class PersonalCadenceTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = test_adapter.AdapterTests.asyncSetUp
    asyncTearDown = test_adapter.AdapterTests.asyncTearDown

    async def enable(self, interval=20):
        self.config["personal_context"] = {
            "enabled": True, "automatic_enabled": True, "automatic_interval_rounds": interval}
        await self.plugin.engine.db("personal_card", scope(), "111111", time.time(), 14, 90,
                                    values={"confirmed": "PERSONAL_NOTE"}, expected_revision=0)
        self.serial = 0

    async def turn(self, user="111111", group="100", cid="conversation-a", finish=True):
        self.serial += 1
        event = Event(source=str(self.serial), group=group, user=user)
        req = request()
        req.conversation = types.SimpleNamespace(cid=cid)
        await self.plugin.assemble_context(event, req)
        block = "".join(p.text for p in req.extra_user_content_parts)
        if finish:
            await self.plugin.record_llm_response(event, response("Reply " + str(self.serial)))
        return event, req, block

    async def progress(self, event, user="111111"):
        state = event.get_extra(PLUGIN.PREFIX + "recall")
        return await self.plugin.engine.db("conversation_progress", replace(state.scope, cutoff=999999),
                                           state.conversation, user)

    async def test_default_twenty_counts_same_user_without_reset(self):
        await self.enable()
        _, _, block = await self.turn()
        self.assertIn("PERSONAL_NOTE", block)
        for n in range(1, 20):
            event, _, block = await self.turn()
            self.assertNotIn("PERSONAL_NOTE", block, n)
            self.assertEqual((await self.progress(event))["loaded_round"], 0)
        event, _, block = await self.turn()
        self.assertIn("PERSONAL_NOTE", block)
        self.assertEqual((await self.progress(event))["loaded_round"], 20)

    async def test_other_members_advance_count_but_do_not_receive_speakers_card(self):
        await self.enable(2)
        await self.turn()
        event, _, block = await self.turn(user="222222")
        self.assertNotIn("PERSONAL_NOTE", block)
        self.assertEqual((await self.progress(event))["rounds"], 2)
        _, _, block = await self.turn()
        self.assertIn("PERSONAL_NOTE", block)

    async def test_failed_empty_tool_and_chunk_responses_do_not_advance(self):
        await self.enable(2)
        event, _, _ = await self.turn(finish=False)
        for reply in (response(""), response("working", tools_call_name=["tool"]), response("chunk", is_chunk=True)):
            await self.plugin.record_llm_response(event, reply)
        self.assertEqual((await self.progress(event))["rounds"], 0)
        self.assertIsNone((await self.progress(event))["loaded_round"])
        _, _, block = await self.turn(finish=False)
        self.assertIn("PERSONAL_NOTE", block)

    async def test_duplicate_callbacks_and_duplicate_event_count_once(self):
        await self.enable(2)
        event, req, _ = await self.turn()
        for _ in range(3):
            await self.plugin.record_llm_response(event, response("same response"))
        repeated = Event(source=event.message_obj.message_id)
        repeated_req = request()
        repeated_req.conversation = req.conversation
        await self.plugin.assemble_context(repeated, repeated_req)
        await self.plugin.record_llm_response(repeated, response("same response"))
        self.assertEqual((await self.progress(event))["rounds"], 1)
        _, _, block = await self.turn()
        self.assertNotIn("PERSONAL_NOTE", block)

    async def test_every_request_toggle_master_switch_and_on_demand_access(self):
        await self.enable()
        self.config["personal_context"]["automatic_interval_enabled"] = False
        for _ in range(3):
            _, _, block = await self.turn()
            self.assertIn("PERSONAL_NOTE", block)
        self.config["personal_context"]["automatic_enabled"] = False
        event, _, block = await self.turn()
        self.assertNotIn("PERSONAL_NOTE", block)
        self.assertIn("PERSONAL_NOTE", await self.plugin.get_personal_context(event, "111111"))

    async def test_empty_card_does_not_start_interval(self):
        await self.enable()
        for _ in range(2):
            event, _, _ = await self.turn(user="222222")
            self.assertIsNone((await self.progress(event, "222222"))["loaded_round"])
        await self.plugin.engine.db("personal_card", scope(), "222222", time.time(), 14, 90,
                                    values={"confirmed": "NEW_CARD"}, expected_revision=0)
        _, _, block = await self.turn(user="222222")
        self.assertIn("NEW_CARD", block)

    async def test_restart_group_and_conversation_boundaries(self):
        await self.enable(2)
        await self.turn()
        old = self.plugin.engine
        await old.close()
        self.plugin.engine = PLUGIN.Engine(old.path, old.settings, old.embedding, old.warn)
        _, _, block = await self.turn()
        self.assertNotIn("PERSONAL_NOTE", block)
        _, _, block = await self.turn()
        self.assertIn("PERSONAL_NOTE", block)
        for kwargs in ({"group": "200"}, {"cid": "new-conversation"}):
            _, _, block = await self.turn(**kwargs)
            self.assertIn("PERSONAL_NOTE", block)

    async def test_request_keeps_full_automatic_content_prompt_and_unrelated_parts(self):
        await self.enable()
        self.config["context"] = {"recent_group_enabled": True}
        self.config["bot_context"] = {"enabled": True, "automatic_enabled": True}
        await self.plugin.engine.db("bot_card", scope(), time.time(), content="BOT_NOTE", expected_revision=0)
        await self.plugin.record_group_message(Event("NEW_GROUP_CHAT", source="background"))
        history = [{"role": "user", "content": str(n) + "中" * 1000} for n in range(80)]
        event, req = Event(source="trigger-full"), request(history)
        unrelated = PLUGIN.TextPart(text="Other plugin information")
        req.extra_user_content_parts.append(unrelated)
        prompt, system = req.prompt, req.system_prompt
        await self.plugin.assemble_context(event, req)
        await self.plugin.assemble_context(event, req)
        self.assertEqual(len(req.extra_user_content_parts), 2)
        self.assertIs(req.extra_user_content_parts[0], unrelated)
        self.assertEqual((req.prompt, req.system_prompt), (prompt, system))
        self.assertLessEqual(sum(cost(m) for m in req.contexts), 16000)
        for text in ("PERSONAL_NOTE", "BOT_NOTE", "NEW_GROUP_CHAT"):
            self.assertIn(text, req.extra_user_content_parts[1].text)

    async def test_concurrent_completion_is_atomic_and_boundary_does_not_move_back(self):
        await self.enable(2)
        older, _, _ = await self.turn(finish=False)
        newer, _, _ = await self.turn(finish=False)
        await self.plugin.record_llm_response(newer, response("newer"))
        await self.plugin.record_llm_response(older, response("older"))
        state = newer.get_extra(PLUGIN.PREFIX + "recall")
        data = await self.progress(newer)
        self.assertEqual(data["rounds"], 2)
        self.assertEqual(data["recent_after"], state.scope.cutoff + 1)
        await asyncio.gather(*(self.plugin.engine.complete(state) for _ in range(5)))
        self.assertEqual((await self.progress(newer))["rounds"], 2)

    async def test_scope_isolation_and_revoked_completion(self):
        await self.enable()
        event, _, _ = await self.turn(finish=False)
        state = event.get_extra(PLUGIN.PREFIX + "recall")
        self.config["basic"] = {"enabled": False}
        self.assertFalse(await self.plugin.engine.complete(state))
        self.config["basic"]["enabled"] = True
        next_event, _, _ = await self.turn()
        state = next_event.get_extra(PLUGIN.PREFIX + "recall")
        for isolated in (replace(state.scope, bot="888888"), replace(state.scope, platform="adapter-b"),
                         replace(state.scope, group="200")):
            profile = await self.plugin.engine.profile("active", isolated.platform, isolated.bot)
            isolated = replace(isolated, profile=profile["key"], profile_epoch=profile["epoch"])
            data = await self.plugin.engine.db("conversation_progress", isolated, state.conversation, "111111")
            self.assertEqual(data["rounds"], 0)
            self.assertIsNone(data["loaded_round"])


class CadenceConfigurationTests(unittest.TestCase):
    def test_defaults_range_and_saved_values(self):
        cfg = parse_settings({})
        self.assertTrue(cfg.get("personal_context", "automatic_interval_enabled"))
        self.assertEqual(cfg.get("personal_context", "automatic_interval_rounds"), 20)
        for rounds in (2, 100):
            cfg = parse_settings({"personal_context": {"automatic_interval_rounds": rounds}})
            self.assertEqual(cfg.get("personal_context", "automatic_interval_rounds"), rounds)
        for rounds in (1, 101, True, "20"):
            with self.assertRaises(ConfigError):
                parse_settings({"personal_context": {"automatic_interval_rounds": rounds}})
        cfg = parse_settings({"personal_context": {"automatic_enabled": True, "automatic_interval_enabled": False}})
        self.assertTrue(cfg.get("personal_context", "automatic_enabled"))
        self.assertFalse(cfg.get("personal_context", "automatic_interval_enabled"))

