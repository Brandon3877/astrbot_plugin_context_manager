"""Offline independent bot/group auto-load intervals and schema-6 migration."""
import asyncio
import time
import unittest
from dataclasses import replace

import test_adapter
import test_memory
import test_v180
import test_v190
from test_adapter import PLUGIN
from test_memory import message, scope
from test_v140 import response
from memory.config import ConfigError, parse_settings
from memory.store import Store


class ReferenceCadenceTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = test_adapter.AdapterTests.asyncSetUp
    asyncTearDown = test_adapter.AdapterTests.asyncTearDown
    turn = test_v180.PersonalCadenceTests.turn
    progress = test_v180.PersonalCadenceTests.progress

    async def enable(self, seed=True):
        self.serial = 0
        for kind in ("bot", "group"):
            self.config[kind + "_context"] = {"enabled": True, "automatic_enabled": True}
            if seed:
                await self.plugin.engine.db(kind + "_card", scope(), time.time(),
                                            content=kind.upper() + "_NOTE", expected_revision=0)

    def assert_cards(self, block, bot, group):
        for present, text in ((bot, "BOT_NOTE"), (group, "GROUP_NOTE")):
            (self.assertIn if present else self.assertNotIn)(text, block)

    async def test_default_ten_completed_rounds_count_all_members(self):
        await self.enable()
        for n in range(21):
            event, _, block = await self.turn(user="111111" if n % 2 == 0 else "222222")
            self.assert_cards(block, n % 10 == 0, n % 10 == 0)
            progress = await self.progress(event)
            self.assertEqual(progress["rounds"], n + 1)
            self.assertEqual(progress["card_loaded_rounds"], {"bot": n // 10 * 10, "group": n // 10 * 10})

    async def test_independent_bot_group_and_personal_intervals(self):
        await self.enable()
        self.config["bot_context"]["automatic_interval_rounds"] = 2
        self.config["group_context"]["automatic_interval_rounds"] = 3
        self.config["personal_context"] = {"enabled": True, "automatic_enabled": True}
        await self.plugin.engine.db("personal_card", scope(), "111111", time.time(), 14, 90,
                                    values={"confirmed": "PERSONAL_NOTE"}, expected_revision=0)
        for n in range(21):
            _, _, block = await self.turn()
            self.assert_cards(block, n % 2 == 0, n % 3 == 0)
            (self.assertIn if n % 20 == 0 else self.assertNotIn)("PERSONAL_NOTE", block)

    async def test_interval_off_auto_off_and_on_demand_reads(self):
        await self.enable()
        self.config["bot_context"]["automatic_interval_enabled"] = False
        for n in range(3):
            _, _, block = await self.turn()
            self.assert_cards(block, True, n == 0)
        self.config["group_context"]["automatic_interval_enabled"] = False
        self.config["bot_context"]["automatic_enabled"] = False
        for _ in range(2):
            event, _, block = await self.turn()
            self.assert_cards(block, False, True)
            self.assertIn("BOT_NOTE", await self.plugin.get_bot_context(event))
        self.config["group_context"]["automatic_enabled"] = False
        event, _, block = await self.turn()
        self.assert_cards(block, False, False)
        self.assertIn("GROUP_NOTE", await self.plugin.get_group_context(event))

    async def test_failed_empty_tool_and_streaming_replies_retry_load(self):
        await self.enable()
        event, _, block = await self.turn(finish=False)
        self.assert_cards(block, True, True)
        for reply in (response(""), response("working", tools_call_name=["tool"]), response("chunk", is_chunk=True)):
            await self.plugin.record_llm_response(event, reply)
        progress = await self.progress(event)
        self.assertEqual(progress["rounds"], 0)
        self.assertEqual(progress["card_loaded_rounds"], {"bot": None, "group": None})
        _, _, block = await self.turn()
        self.assert_cards(block, True, True)
        _, _, block = await self.turn()
        self.assert_cards(block, False, False)

    async def test_empty_cards_load_immediately_once_created(self):
        await self.enable(seed=False)
        for _ in range(3):
            event, _, _ = await self.turn()
        self.assertEqual((await self.progress(event))["card_loaded_rounds"], {"bot": None, "group": None})
        await self.plugin.engine.db("bot_card", scope(), time.time(), content="BOT_NOTE", expected_revision=0)
        event, _, block = await self.turn()
        self.assert_cards(block, True, False)
        await self.plugin.engine.db("group_card", scope(), time.time(), content="GROUP_NOTE", expected_revision=0)
        event, _, block = await self.turn()
        self.assert_cards(block, False, True)
        self.assertEqual((await self.progress(event))["card_loaded_rounds"], {"bot": 3, "group": 4})

    async def test_on_demand_reads_and_updates_do_not_reset_intervals(self):
        await self.enable()
        for kind in ("bot", "group"):
            self.config[kind + "_context"].update(automatic_interval_rounds=2, updates_enabled=True)
        await self.turn()
        event, _, block = await self.turn()
        self.assert_cards(block, False, False)
        self.assertIn("BOT_NOTE", await self.plugin.get_bot_context(event))
        self.assertIn("GROUP_NOTE", await self.plugin.get_group_context(event))
        await self.plugin.update_bot_context(event, 1, content="UPDATED_BOT_NOTE")
        await self.plugin.update_group_context(event, 1, content="UPDATED_GROUP_NOTE")
        self.assertEqual((await self.progress(event))["card_loaded_rounds"], {"bot": 0, "group": 0})
        _, _, block = await self.turn()
        for text in ("UPDATED_BOT_NOTE", "UPDATED_GROUP_NOTE"):
            self.assertIn(text, block)

    async def test_persistence_and_independent_group_conversation_counters(self):
        await self.enable()
        self.config["bot_context"]["automatic_interval_rounds"] = 2
        self.config["group_context"]["automatic_interval_rounds"] = 2
        await self.turn()
        old = self.plugin.engine
        await old.close()
        self.plugin.engine = PLUGIN.Engine(old.path, old.settings, old.embedding, old.warn)
        await self.plugin.engine.db("group_card", replace(scope(), group="200"), time.time(), content="GROUP_NOTE", expected_revision=0)
        # The same global content is supplied immediately in a different group.
        _, _, block = await self.turn(group="200")
        self.assert_cards(block, True, True)
        _, _, block = await self.turn()
        self.assert_cards(block, False, False)
        _, _, block = await self.turn()
        self.assert_cards(block, True, True)
        _, _, block = await self.turn(cid="new-conversation")
        self.assert_cards(block, True, True)

    async def test_late_completion_and_duplicate_callbacks_keep_newer_markers(self):
        await self.enable()
        for kind in ("bot", "group"):
            self.config[kind + "_context"]["automatic_interval_rounds"] = 2
        older, _, _ = await self.turn(finish=False)
        await self.turn()
        await self.turn()
        newer, _, block = await self.turn()
        self.assert_cards(block, True, True)
        await self.plugin.record_llm_response(older, response("late response"))
        state = newer.get_extra(PLUGIN.PREFIX + "recall")
        await asyncio.gather(*(self.plugin.engine.complete(state) for _ in range(5)))
        progress = await self.progress(newer)
        self.assertEqual(progress["rounds"], 4)
        self.assertEqual(progress["card_loaded_rounds"], {"bot": 2, "group": 2})


class ReferenceCadenceProfileTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = test_v190.ProfileTests.asyncSetUp
    asyncTearDown = test_v190.ProfileTests.asyncTearDown
    active = test_v190.ProfileTests.active
    command = test_v190.ProfileTests.command
    turn = test_v190.ProfileTests.turn
    state = test_v190.ProfileTests.state
    cards = test_v190.ProfileTests.cards

    async def test_profile_switch_restores_card_counters(self):
        first, _ = await self.turn(finish=True)
        await self.cards(first, "OLD_")
        loaded, req = await self.turn(finish=True)
        old_state = self.state(loaded)
        self.assertIn("OLD_BOT", "".join(p.text for p in req.extra_user_content_parts))
        await self.command("cm new")
        fresh, req = await self.turn(finish=True)
        self.assertNotIn("OLD_", "".join(p.text for p in req.extra_user_content_parts))
        await self.cards(fresh, "NEW_")
        fresh, req = await self.turn(finish=True)
        for text in ("NEW_BOT", "NEW_GROUP"):
            self.assertIn(text, "".join(p.text for p in req.extra_user_content_parts))
        await self.command("cm switch default")
        restored, req = await self.turn(finish=True)
        self.assertEqual(self.state(restored).conversation, old_state.conversation)
        block = "".join(p.text for p in req.extra_user_content_parts)
        for text in ("OLD_BOT", "OLD_GROUP", "NEW_BOT", "NEW_GROUP"):
            self.assertNotIn(text, block)
        state = self.state(restored)
        data = await self.plugin.engine.db("conversation_progress", state.scope, state.conversation)
        self.assertEqual(data["rounds"], 3)
        self.assertEqual(data["card_loaded_rounds"], {"bot": 1, "group": 1})


class ReferenceCadenceMigrationTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = test_memory.EngineTests.asyncSetUp
    asyncTearDown = test_memory.EngineTests.asyncTearDown

    async def test_schema_six_preserves_existing_progress_and_memory(self):
        mid = await self.engine.record(message("SAVED_ARCHIVE"))
        await self.engine.db("bot_card", scope(), time.time(), content="BOT_NOTE", expected_revision=0)
        await self.engine.db("group_card", scope(), time.time(), content="GROUP_NOTE", expected_revision=0)
        await self.engine.db("personal_card", scope(), "111111", time.time(), 14, 90,
                             values={"confirmed": "PERSONAL_NOTE"}, expected_revision=0)
        await self.engine.db("complete_round", scope(cutoff=mid-1), "conv", "legacy", 0, "111111")
        with self.engine.store.connect() as db:
            db.execute("ALTER TABLE conversation_progress RENAME TO old_progress")
            db.execute("CREATE TABLE conversation_progress (platform TEXT NOT NULL, bot TEXT NOT NULL, "
                       "group_id TEXT NOT NULL, conversation TEXT NOT NULL, rounds INTEGER NOT NULL DEFAULT 0, "
                       "recent_after INTEGER NOT NULL DEFAULT 0, anchor_source TEXT NOT NULL DEFAULT '', "
                       "completed_keys TEXT NOT NULL DEFAULT '[]', PRIMARY KEY(platform,bot,group_id,conversation))")
            db.execute("INSERT INTO conversation_progress SELECT platform,bot,group_id,conversation,rounds,"
                       "recent_after,anchor_source,completed_keys FROM old_progress")
            db.execute("DROP TABLE old_progress")
            db.execute("PRAGMA user_version=6")
        upgraded = Store(self.engine.path)
        with upgraded.connect() as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 7)
        data = upgraded.conversation_progress(scope(), "conv", "111111")
        self.assertEqual(data, {"rounds": 1, "recent_after": mid, "loaded_round": 0,
                                "card_loaded_rounds": {"bot": None, "group": None}})
        self.assertFalse(upgraded.complete_round(scope(), "conv", "legacy", 1, loaded_cards=("bot", "group")))
        self.assertEqual(upgraded.search(scope(), "", 1)[0]["text"], "SAVED_ARCHIVE")
        self.assertEqual(upgraded.personal_card(scope(), "111111", time.time(), 14, 90)["sections"]["confirmed"], "PERSONAL_NOTE")
        for kind in ("bot", "group"):
            self.raw[kind + "_context"] = {"enabled": True, "automatic_enabled": True}
        _, block, state = await self.engine.prepare(self.engine.current(), scope(), [], "hi", 16000,
                                                   conversation="conv", request_key="next")
        self.assertIn("BOT_NOTE", block)
        self.assertIn("GROUP_NOTE", block)
        await self.engine.complete(state)
        self.assertEqual(upgraded.conversation_progress(scope(), "conv")["card_loaded_rounds"], {"bot": 1, "group": 1})
        # Reopening an already migrated archive leaves markers intact.
        reopened = Store(self.engine.path)
        self.assertEqual(reopened.conversation_progress(scope(), "conv")["rounds"], 2)


class ReferenceCadenceConfigurationTests(unittest.TestCase):
    def test_defaults_ranges_and_existing_auto_preferences(self):
        for section in ("bot_context", "group_context"):
            cfg = parse_settings({})
            self.assertTrue(cfg.get(section, "automatic_interval_enabled"))
            self.assertEqual(cfg.get(section, "automatic_interval_rounds"), 10)
            self.assertFalse(cfg.get(section, "enabled"))
            self.assertFalse(cfg.get(section, "automatic_enabled"))
            for rounds in (2, 100):
                self.assertEqual(parse_settings({section: {"automatic_interval_rounds": rounds}}).get(
                    section, "automatic_interval_rounds"), rounds)
            for rounds in (1, 101, True, "10"):
                with self.assertRaises(ConfigError):
                    parse_settings({section: {"automatic_interval_rounds": rounds}})
            cfg = parse_settings({section: {"automatic_enabled": True, "automatic_interval_enabled": False}})
            self.assertTrue(cfg.get(section, "automatic_enabled"))
            self.assertFalse(cfg.get(section, "automatic_interval_enabled"))
